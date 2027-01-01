"""Price Watch checker for Cappd.

Reads your watches (data/watches.json) and settings (data/price-watch-settings.json),
asks each listing source for listings, keeps the ones whose landed cost in S$
(price + shipping to Singapore + fees) is at or under the watch's max buy price,
and writes the results to data/price-watch.json, which the app reads.

It never buys anything and never scrapes. eBay is read through the official
Browse API with keys from env vars (EBAY_CLIENT_ID / EBAY_CLIENT_SECRET), which
only exist in GitHub Actions secrets. Carousell has no public API, so it only
gets a search link to check by hand.

Run:
  python3 scripts/price_watch.py                 # a scheduled run (skips if the last check is newer than the interval)
  python3 scripts/price_watch.py --force         # "Check now"
  python3 scripts/price_watch.py --fixtures tests/fixtures/price-watch --dry-run   # whole flow, no keys
  python3 scripts/price_watch.py --demo          # writes data/price-watch-demo.json for the app's demo mode
"""
import argparse, base64, datetime as dt, json, os, pathlib, re, sys, time, unicodedata
import urllib.error, urllib.parse, urllib.request
from decimal import Decimal, ROUND_HALF_UP

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / 'data'
WATCHES = DATA / 'watches.json'
SETTINGS = DATA / 'price-watch-settings.json'
STATE = DATA / 'price-watch.json'
UA = 'CappdPriceWatch/0.1 (+https://github.com/belipede/slabfolio-web)'
SGT = dt.timezone(dt.timedelta(hours=8))

DEFAULT_SETTINGS = {
    'interval_minutes': 120,           # 30 to 1440
    'quiet_hours': {'start': '23:00', 'end': '08:00'},   # SGT; alerts wait for the morning digest
    'fx_refresh_hours': 24,
    'fx_stale_hours': 48,
    'max_results': 20,
    'daily_call_budget': 4500,         # eBay's default Browse limit is 5,000 a day
    'price_drop_realert': 0.10,        # alert again when the same listing drops 10% or more
    'max_pushes_per_run': 10,
    'default_exclude_keywords': ['lot', 'reprint', 'custom', 'digital', 'proxy', 'you pick', 'choose'],
    'sources': {
        'ebay': {'enabled': True, 'marketplaces': ['EBAY_GB'], 'fee_pct': 0, 'fee_flat_sgd': 0},
        'carousell_manual': {'enabled': True},
    },
    'telegram': {'enabled': False},
}

# ---------------------------------------------------------------- money + FX

CENT = Decimal('0.01')


def d(x):
    return Decimal(str(x))


def r2(x):
    return float(d(x).quantize(CENT, rounding=ROUND_HALF_UP))


def to_sgd(amount, currency, rates):
    """Convert an amount to S$ with rates = {'GBP': 1.72, ...} (S$ per 1 unit). None if the currency is unknown."""
    if amount is None or not currency:
        return None
    currency = currency.upper()
    if currency == 'SGD':
        return r2(amount)
    if currency not in rates or not rates[currency]:
        return None
    return r2(d(amount) * d(rates[currency]))


def from_sgd(amount_sgd, currency, rates):
    if currency.upper() == 'SGD':
        return r2(amount_sgd)
    return r2(d(amount_sgd) / d(rates[currency.upper()]))


def landed_cost(price_sgd, shipping_sgd, include_shipping=True, fee_pct=0, fee_flat_sgd=0):
    """landed = price + shipping (if counted) + fees. fee_pct is a percent of the item price, e.g. 3 for 3%.
    Returns (fees_sgd, landed_sgd). shipping_sgd None means unknown: landed is then None."""
    fees = (d(price_sgd) * d(fee_pct) / 100 + d(fee_flat_sgd)).quantize(CENT, rounding=ROUND_HALF_UP)
    if include_shipping:
        if shipping_sgd is None:
            return float(fees), None
        total = d(price_sgd) + d(shipping_sgd) + fees
    else:
        total = d(price_sgd) + fees
    return float(fees), r2(total)


def fx_age_hours(fx, now):
    if not fx or not fx.get('fetched_at'):
        return None
    return (now - parse_t(fx['fetched_at'])).total_seconds() / 3600


def refresh_fx(fx, now, settings, fetch=None, log=print):
    """Keep the cached rates unless they're older than fx_refresh_hours. A failed fetch keeps the last rates."""
    age = fx_age_hours(fx, now)
    if age is not None and age < settings['fx_refresh_hours']:
        pass
    else:
        try:
            got = (fetch or fetch_fx)()
            fx = {'rates': got, 'fetched_at': iso(now), 'source': 'Frankfurter (ECB reference rates)'}
        except Exception as e:  # keep the last value
            log(f'FX refresh failed, keeping cached rates: {e}')
    fx = dict(fx or {'rates': {}})
    age = fx_age_hours(fx, now)
    fx['stale'] = age is None or age > settings['fx_stale_hours']
    return fx


def fetch_fx():
    """Free, keyless ECB rates. Returns S$ per 1 unit of each currency."""
    url = 'https://api.frankfurter.dev/v1/latest?base=SGD&symbols=GBP,USD,EUR,AUD'
    data = http_json(url)
    return {k: float((Decimal(1) / d(v)).quantize(Decimal('0.0001'))) for k, v in data['rates'].items()}

# ---------------------------------------------------------------- time helpers


def iso(t):
    return t.astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def parse_t(s):
    return dt.datetime.fromisoformat(s.replace('Z', '+00:00'))


def hm(s):
    h, m = s.split(':')
    return int(h) * 60 + int(m)


def in_quiet_hours(now, quiet):
    if not quiet:
        return False
    t = now.astimezone(SGT)
    mins, start, end = t.hour * 60 + t.minute, hm(quiet['start']), hm(quiet['end'])
    return (mins >= start or mins < end) if start > end else (start <= mins < end)

# ---------------------------------------------------------------- title matcher

PARALLEL_WORDS = ['refractor', 'gold', 'silver', 'orange', 'black', 'red', 'blue', 'green', 'purple', 'pink', 'yellow', 'aqua',
                  'mojo', 'superfractor', 'prizm', 'wave', 'foil', 'sapphire', 'parallel', 'numbered', 'variation', 'printing plate',
                  'plate', 'auto', 'autograph', 'signed', 'patch', 'relic', 'ssp', 'short print', 'case hit', 'rainbow', 'shimmer',
                  'speckle', 'lava', 'x-fractor', 'xfractor', 'atomic', 'holo', 'sp']
SAFE_PHRASES = ['red bull', 'blue moon', 'black forest', 'red star', 'young boys']   # team names that contain colours
PARALLEL_RUNS = {1, 2, 3, 5, 10, 15, 20, 25, 30, 35, 49, 50, 75, 99, 125, 150, 175, 199, 249, 250, 275, 299, 399, 499, 999}
GRADERS = ['psa', 'bgs', 'cgc', 'sgc', 'beckett', 'tag', 'ace']
SET_ALIASES = {   # set word -> any of these in the title counts
    'flagship': ['flagship', 'club competitions', 'ucc', 'uefa club'],
    'merlin': ['merlin'],
    'disney': ['disney'],
    'neon': ['neon'],
    'chrome': ['chrome'],
    'finest': ['finest'],
    'pristine': ['pristine'],
    'inception': ['inception'],
    'museum': ['museum'],
    'royalty': ['royalty'],
}
SET_STOP = {'topps', 'panini', 'base', 'set', 'card', 'cards', 'the', 'of', 'and', 'league', 'premier', 'uefa', 'soccer', 'football'}


def fold(s):
    return unicodedata.normalize('NFD', s or '').encode('ascii', 'ignore').decode().lower()


def norm(s):
    s = fold(s)
    s = re.sub(r'[^a-z0-9#/\.\- ]+', ' ', s)
    return re.sub(r'\s+', ' ', s).strip()


def has_word(text, phrase):
    return re.search(r'(?<![a-z0-9])' + re.escape(phrase) + r'(?![a-z0-9])', text) is not None


SEASON_RE = re.compile(r'(?<!\d)(?:20)?(\d{2})\s*[/\-]\s*(?:20)?(\d{2})(?!\d)')


def seasons_in(text):
    """Season pairs like 25/26, 2025-26, 2025/2026 -> {(25, 26)}."""
    out = set()
    for a, b in SEASON_RE.findall(text):
        a, b = int(a), int(b)
        if b == (a + 1) % 100:
            out.add((a, b))
    return out


def set_keywords(set_name):
    """Keyword groups for a set name: every group must match, any alternative in a group counts."""
    words = [w for w in re.findall(r'[a-z]+', fold(set_name)) if w not in SET_STOP and len(w) > 1]
    return [SET_ALIASES.get(w, [w]) for w in words]


def number_forms(text, num, set_size=None, allow_bare=False):
    """True if the card number appears as #24, No. 24, Card 24, Base 24, 24/200 (checklist size), or bare 24 when allowed."""
    n = str(int(num)) if str(num).isdigit() else re.escape(str(num).lower())
    z = r'0*' + n if str(num).isdigit() else n
    pats = [r'#\s*' + z + r'(?![0-9a-z])', r'\bno\.?\s*' + z + r'(?![0-9a-z])', r'\b(?:card|base|number|num)\s*#?\s*' + z + r'(?![0-9a-z/])']
    if any(re.search(p, text) for p in pats):
        return True
    for m in re.finditer(r'(?<![0-9/])' + z + r'\s*/\s*(\d+)', text):
        total = int(m.group(1))
        if str(num).isdigit() and total == (int(num) + 1) % 100:   # that's a season, e.g. 25/26
            continue
        if (set_size and total == set_size) or (total >= 100 and total not in PARALLEL_RUNS):
            return True
    if allow_bare:
        for m in re.finditer(r'(?<![0-9/#\-\.])' + z + r'(?![0-9/\-\.a-z])', text):
            return True
    return False


def other_numbers(text, num):
    """Explicit #N card numbers in the title that aren't ours (a multi-card listing)."""
    nums = {int(x) for x in re.findall(r'#\s*(\d{1,3})(?!\d)', text)}
    return {x for x in nums if not str(num).isdigit() or x != int(num)}


def grade_parts(grade):
    if not grade or fold(grade).strip() in ('', 'raw', 'ungraded'):
        return None
    m = re.match(r'\s*([a-zA-Z]+)\s*([0-9]+(?:\.5)?)\s*$', grade)
    return (m.group(1).lower(), m.group(2)) if m else (grade.lower(), '')


def match_title(title, watch, set_size=None):
    """Returns (ok, reason). Reasons are short so they can show in logs and the app."""
    t = norm(title)
    t_chk = t
    for safe in SAFE_PHRASES:
        t_chk = t_chk.replace(safe, ' ')
    for kw in watch.get('exclude_keywords') or []:
        if kw and has_word(t, norm(kw)):
            return False, f'excluded word "{kw}"'
    groups = watch.get('set_keywords') or set_keywords(watch.get('set_name', ''))
    for g in groups:
        if not any(has_word(t, norm(a)) for a in g):
            return False, f'set word missing ({"/".join(g)})'
    want = seasons_in(norm(watch.get('set_name', '')))
    got = seasons_in(t)
    if want and got and not (want & got):
        return False, 'different season'
    player = norm(watch.get('player_name') or '')
    surname = player.split(' ')[-1] if player else ''
    if surname and not has_word(t, surname):
        return False, 'player missing'
    num = str(watch.get('card_number') or '').strip().lstrip('#')
    if num:
        if not number_forms(t, num, set_size, allow_bare=bool(surname)):
            return False, 'card number missing'
        if other_numbers(t, num):
            return False, 'other card numbers in title'
    # parallels: only when the watch asks for one
    variant = norm(watch.get('variant') or 'base')
    set_words = {a for g in groups for a in g}
    if variant in ('', 'base'):
        for w in PARALLEL_WORDS:
            if w in set_words:
                continue
            if has_word(t_chk, w):
                return False, f'parallel ({w})'
        for a, b in re.findall(r'(?<![0-9])(\d{1,4})\s*/\s*(\d{1,3})(?![0-9])', t):
            if int(b) == (int(a) + 1) % 100:   # a season like 24/25
                continue
            if int(b) in PARALLEL_RUNS:
                return False, f'numbered parallel (/{b})'
    else:
        for w in variant.split():
            if w not in ('/', '-') and not has_word(t, w.strip('/')) and not (w.startswith('/') and w in t.replace(' ', '')):
                return False, f'variant word missing ({w})'
    # grading
    gp = grade_parts(watch.get('grade'))
    graded_in_title = re.search(r'\b(?:' + '|'.join(GRADERS) + r')\s*(?:gem\s*(?:mint|mt)\s*)?(?:pristine\s*)?\d', t) or has_word(t, 'graded') or has_word(t, 'slab')
    if gp:
        grader, g = gp
        if not re.search(r'\b' + re.escape(grader) + r'\s*(?:gem\s*(?:mint|mt)\s*|mint\s*|pristine\s*)?' + re.escape(g) + r'(?![0-9\.])', t):
            return False, f'grade missing ({grader.upper()} {g})'
    elif graded_in_title:
        return False, 'graded card (watch is raw)'
    return True, 'ok'

# ---------------------------------------------------------------- watches


def build_query(w):
    parts = [w.get('set_name', '')]
    if w.get('card_number'):
        parts.append(str(w['card_number']).lstrip('#'))
    if w.get('player_name'):
        parts.append(w['player_name'])
    if w.get('variant') and norm(w['variant']) != 'base':
        parts.append(w['variant'])
    if w.get('grade') and grade_parts(w['grade']):
        parts.append(w['grade'])
    q = ' '.join(p for p in parts if p)
    q = re.sub(r'\b(\d{2})/(\d{2})\b', r'\1-\2', q)   # eBay search treats "/" oddly
    return re.sub(r'\s+', ' ', q).strip()


def carousell_link(w):
    q = w.get('search_query') or build_query(w)
    return 'https://www.carousell.sg/search/' + urllib.parse.quote(q, safe='') + '?sort_by=3'


def watch_live(w, now):
    if not w.get('active') or w.get('closed_at'):
        return False
    if w.get('paused_until') and parse_t(w['paused_until']) > now:
        return False
    return True

# ---------------------------------------------------------------- sources


class Source:
    """A listing source. search(watch) returns a list of Listing dicts:
    external_id, title, url, image_url, price, currency, shipping (None = unknown / doesn't ship to SG),
    shipping_currency, seller_name, seller_feedback_pct, seller_country, listing_type (BIN / Best Offer / auction),
    ends_at (ISO, auctions), marketplace."""
    name = 'base'
    automatic = True

    def search(self, watch, max_price_sgd, rates):
        raise NotImplementedError


class CarousellManual(Source):
    """No public API and scraping breaks Carousell's terms: only a deep link for checking by hand."""
    name = 'carousell_manual'
    automatic = False

    def search(self, watch, max_price_sgd, rates):
        return []


class RateLimited(Exception):
    pass


def http_json(url, data=None, headers=None, tries=4, sleep=time.sleep):
    """GET/POST JSON with retries and exponential backoff on 429/5xx/network errors."""
    h = {'User-Agent': UA, 'Accept': 'application/json'}
    h.update(headers or {})
    delay = 2
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=h)
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 400, 404) or attempt == tries - 1:
                body = e.read().decode(errors='replace')[:300]
                err = RateLimited if e.code == 429 else RuntimeError
                raise err(f'HTTP {e.code}: {body}') from None
            wait = int(e.headers.get('Retry-After') or delay) if e.code == 429 else delay
            sleep(min(wait, 60))
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == tries - 1:
                raise RuntimeError(f'network error: {e}') from None
            sleep(delay)
        delay *= 2


EBAY_CURRENCY = {'EBAY_GB': 'GBP', 'EBAY_US': 'USD', 'EBAY_AU': 'AUD', 'EBAY_DE': 'EUR', 'EBAY_SG': 'SGD'}


class EbayBrowse(Source):
    """Official eBay Browse API (item_summary/search), application token via client credentials."""
    name = 'ebay'
    API = 'https://api.ebay.com'

    def __init__(self, client_id, client_secret, marketplaces=('EBAY_GB',), max_results=20, fetch=http_json):
        self.id, self.secret, self.markets, self.max, self.fetch = client_id, client_secret, list(marketplaces), max_results, fetch
        self.token, self.token_exp, self.calls = None, 0, 0

    def _token(self):
        if self.token and time.time() < self.token_exp - 60:
            return self.token
        auth = base64.b64encode(f'{self.id}:{self.secret}'.encode()).decode()
        body = urllib.parse.urlencode({'grant_type': 'client_credentials', 'scope': 'https://api.ebay.com/oauth/api_scope'}).encode()
        data = self.fetch(self.API + '/identity/v1/oauth2/token', data=body,
                          headers={'Authorization': 'Basic ' + auth, 'Content-Type': 'application/x-www-form-urlencoded'})
        self.token, self.token_exp = data['access_token'], time.time() + int(data.get('expires_in', 7200))
        return self.token

    def search(self, watch, max_price_sgd, rates):
        out = []
        for mk in self.markets:
            cur = EBAY_CURRENCY.get(mk, 'USD')
            if cur != 'SGD' and cur not in rates:
                continue
            ceiling = from_sgd(max_price_sgd, cur, rates)   # the item price alone can't be above the max
            opts = 'FIXED_PRICE|BEST_OFFER' + ('|AUCTION' if watch.get('auctions') else '')
            params = {'q': watch.get('search_query') or build_query(watch), 'limit': str(self.max), 'sort': 'price',
                      'filter': f'price:[..{ceiling}],priceCurrency:{cur},buyingOptions:{{{opts}}}'}
            url = self.API + '/buy/browse/v1/item_summary/search?' + urllib.parse.urlencode(params)
            hdr = {'X-EBAY-C-MARKETPLACE-ID': mk, 'X-EBAY-C-ENDUSERCTX': 'contextualLocation=country%3DSG'}
            try:
                hdr['Authorization'] = 'Bearer ' + self._token()
                data = self.fetch(url, headers=hdr)
            except RuntimeError as e:
                if 'HTTP 401' not in str(e):
                    raise
                self.token = None   # token expired: get a new one, try once more
                hdr['Authorization'] = 'Bearer ' + self._token()
                data = self.fetch(url, headers=hdr)
            self.calls += 1
            out += [parse_ebay_item(it, mk) for it in data.get('itemSummaries', [])]
        return out


def parse_ebay_item(it, marketplace):
    price = it.get('price') or {}
    if 'AUCTION' in (it.get('buyingOptions') or []) and 'FIXED_PRICE' not in (it.get('buyingOptions') or []):
        price = it.get('currentBidPrice') or price
        ltype = 'auction'
    elif 'BEST_OFFER' in (it.get('buyingOptions') or []):
        ltype = 'Best Offer'
    else:
        ltype = 'BIN'
    ship, ship_cur = None, None
    for o in it.get('shippingOptions') or []:
        c = o.get('shippingCost')
        if c and c.get('value') is not None:
            v = float(c['value'])
            if ship is None or v < ship:
                ship, ship_cur = v, c.get('currency')
    ext = it.get('legacyItemId') or (it.get('itemId') or '').split('|')[1 if '|' in (it.get('itemId') or '') else 0]
    seller = it.get('seller') or {}
    return {
        'external_id': str(ext), 'title': it.get('title', ''), 'url': it.get('itemWebUrl', ''),
        'image_url': (it.get('image') or {}).get('imageUrl') or ((it.get('thumbnailImages') or [{}])[0].get('imageUrl')),
        'price': float(price['value']) if price.get('value') is not None else None, 'currency': price.get('currency'),
        'shipping': ship, 'shipping_currency': ship_cur or price.get('currency'),
        'seller_name': seller.get('username'), 'seller_feedback_pct': float(seller['feedbackPercentage']) if seller.get('feedbackPercentage') else None,
        'seller_country': (it.get('itemLocation') or {}).get('country'), 'listing_type': ltype,
        'ends_at': it.get('itemEndDate'), 'marketplace': marketplace,
    }


class FixtureEbay(Source):
    """Saved eBay-shaped responses, so the whole flow runs without keys (tests and demo mode)."""
    name = 'ebay'

    def __init__(self, path, marketplaces=('EBAY_GB',)):
        self.data = json.loads(pathlib.Path(path).read_text())
        self.markets, self.calls = list(marketplaces), 0

    def search(self, watch, max_price_sgd, rates):
        out = []
        key = watch.get('fixture_key') or watch['id']
        for mk in self.markets:
            self.calls += 1
            for it in self.data.get(key, {}).get(mk, []):
                out.append(parse_ebay_item(it, mk))
        return out

# ---------------------------------------------------------------- one check


def dedupe(listings):
    """Same item seen on two eBay sites (or twice in one response) counts once."""
    seen, out = set(), []
    for l in listings:
        k = l['external_id']
        if k in seen:
            continue
        seen.add(k)
        out.append(l)
    return out


def evaluate(listing, watch, rates, fees, now, set_size=None):
    """Turn a raw listing into a priced result. Returns (kind, match_or_reason):
    kind = 'match' (alertable), 'check' (Needs checking), 'reject' (with reason)."""
    ok, why = match_title(listing['title'], watch, set_size)
    if not ok:
        return 'reject', why
    price_sgd = to_sgd(listing['price'], listing['currency'], rates)
    if price_sgd is None:
        return 'reject', f'unknown currency {listing.get("currency")}'
    ship_sgd = None if listing['shipping'] is None else to_sgd(listing['shipping'], listing['shipping_currency'], rates)
    fees_sgd, landed = landed_cost(price_sgd, ship_sgd, watch.get('include_shipping', True), fees.get('fee_pct', 0), fees.get('fee_flat_sgd', 0))
    m = dict(listing)
    m.update({'price_original': listing['price'], 'currency_original': (listing['currency'] or '').upper(),
              'shipping_original': listing['shipping'], 'price_sgd': price_sgd, 'shipping_sgd': ship_sgd,
              'fees_sgd': fees_sgd, 'landed_sgd': landed})
    for k in ('price', 'currency', 'shipping', 'shipping_currency'):
        m.pop(k, None)
    mx = float(watch['max_buy_sgd'])
    if listing['listing_type'] == 'auction':
        if not watch.get('auctions'):
            return 'reject', 'auction (auctions off for this watch)'
        if not listing.get('ends_at') or (parse_t(listing['ends_at']) - now).total_seconds() > 12 * 3600:
            return 'reject', 'auction ends in more than 12h'
    if landed is None:
        if price_sgd + fees_sgd <= mx:
            return 'check', m   # price fits, but shipping to SG is unknown
        return 'reject', 'over max'
    if landed > mx:
        return 'reject', 'over max'
    return 'match', m


def check_watch(watch, sources, state, settings, rates, now, log=print):
    """Run every automatic source for one watch and merge the results into state. Returns new alert dicts."""
    wid, alerts = watch['id'], []
    wst = state['watches'].setdefault(wid, {})
    prev_ok = wst.get('last_ok_at')
    outage = bool(wst.get('last_error')) or (prev_ok and (now - parse_t(prev_ok)).total_seconds() > 3 * settings['interval_minutes'] * 60)
    found, checks = {}, {}
    try:
        for src in sources:
            if not src.automatic or src.name not in (watch.get('sources') or ['ebay']):
                continue
            fees = settings['sources'].get(src.name, {})
            for l in dedupe(src.search(watch, float(watch['max_buy_sgd']), rates)):
                kind, res = evaluate(l, watch, rates, fees, now)
                key = f'{src.name}:{l["external_id"]}'
                if kind == 'match':
                    res['source'] = src.name
                    found[key] = res
                elif kind == 'check':
                    res['source'] = src.name
                    checks[key] = res
                elif res.startswith('unknown currency'):
                    log(f'{wid}: skipped {key}: {res}')
    except Exception as e:
        wst['last_error'] = str(e)[:300]
        wst['last_checked_at'] = iso(now)
        log(f'{wid}: {e}')
        return []
    wst.update({'last_checked_at': iso(now), 'last_ok_at': iso(now), 'last_error': None})
    matches = state['matches']
    drop = settings['price_drop_realert']
    for key, m in found.items():
        mid = f'{wid}|{key}'
        old = matches.get(mid)
        point = {'at': iso(now), 'price_sgd': m['price_sgd'], 'landed_sgd': m['landed_sgd']}
        if old:
            if old['status'] == 'gone':   # back under the same id: same listing, so no new alert unless it got cheaper
                old['status'] = 'new'
                old.pop('gone_at', None)
            hist = old.get('price_history', [])
            if not hist or hist[-1]['landed_sgd'] != m['landed_sgd']:
                hist.append(point)
            old.update({k: v for k, v in m.items() if k not in ('first_seen_at',)})
            old['price_history'] = hist[-30:]
            old['last_seen_at'] = iso(now)
            last_alert = old.get('alerted_landed_sgd')
            if old['status'] not in ('bought',) and last_alert and m['landed_sgd'] <= last_alert * (1 - drop) + 1e-9:
                old['alerted_landed_sgd'] = m['landed_sgd']
                alerts.append(make_alert(old, watch, now, 'price_drop', prev=last_alert, catchup=outage))
            continue
        rec = dict(m, id=mid, watch_id=wid, first_seen_at=iso(now), last_seen_at=iso(now), status='new',
                   price_history=[point], alerted_landed_sgd=m['landed_sgd'])
        matches[mid] = rec
        alerts.append(make_alert(rec, watch, now, 'new', catchup=outage))
    # listings we knew about that the source no longer returns: ended, sold, relisted or now over max
    for mid, old in matches.items():
        if old['watch_id'] == wid and old['status'] in ('new', 'seen') and mid.split('|', 1)[1] not in found:
            old['status'], old['gone_at'] = 'gone', iso(now)
    state['needs_checking'] = [c for c in state.get('needs_checking', []) if c['watch_id'] != wid] + [
        dict(c, id=f'{wid}|{k}', watch_id=wid, seen_at=iso(now)) for k, c in checks.items()]
    best = min([m['landed_sgd'] for m in found.values()], default=None)
    wst.update({'best_landed_sgd': best, 'matches': len(found), 'needs_checking': len(checks)})
    return alerts


def make_alert(m, watch, now, kind, prev=None, catchup=False):
    mx = float(watch['max_buy_sgd'])
    return {'id': f'{m["id"]}|{iso(now)}', 'match_id': m['id'], 'watch_id': watch['id'], 'kind': kind, 'at': iso(now),
            'landed_sgd': m['landed_sgd'], 'max_buy_sgd': mx, 'under_sgd': r2(mx - m['landed_sgd']),
            'under_pct': round((mx - m['landed_sgd']) / mx * 100, 1) if mx else 0, 'prev_landed_sgd': prev,
            'seller_name': m.get('seller_name'), 'catchup': bool(catchup), 'pushed_at': None, 'digest': False}

# ---------------------------------------------------------------- alerts out


def card_label(w):
    bits = [w.get('set_name', ''), '#' + str(w['card_number']).lstrip('#') if w.get('card_number') else '', w.get('player_name') or '']
    if w.get('variant') and norm(w['variant']) != 'base':
        bits.append(w['variant'])
    if w.get('grade') and grade_parts(w['grade']):
        bits.append(w['grade'])
    return ' '.join(b for b in bits if b)


def money_pair(sgd, orig, cur):
    if orig is None:
        return '?'
    s = f'S${sgd:.2f}'
    if cur and cur != 'SGD':
        sym = {'GBP': '£', 'USD': 'US$', 'EUR': '€', 'AUD': 'A$'}.get(cur, cur + ' ')
        s += f' ({sym}{orig:.2f})'
    return s


def alert_text(alerts, state, watches):
    """One message for a batch of alerts, grouped by seller so combined shipping stands out."""
    by_seller = {}
    for a in alerts:
        by_seller.setdefault(a.get('seller_name') or '?', []).append(a)
    lines = []
    catchup = [a for a in alerts if a.get('catchup')]
    if catchup:
        lines.append(f'Catching up after a gap in checks: {len(catchup)} listing(s) found while checks were down.')
    for seller, group in by_seller.items():
        if len(group) > 1:
            lines.append(f'\nSame seller ({seller}), ask for combined shipping:')
        for a in group:
            m, w = state['matches'][a['match_id']], watches[a['watch_id']]
            ends = ''
            if m.get('listing_type') == 'auction' and m.get('ends_at'):
                hrs = (parse_t(m['ends_at']) - parse_t(a['at'])).total_seconds() / 3600
                ends = f', ends in {hrs:.0f}h'
            drop = f' (was S${a["prev_landed_sgd"]:.2f})' if a['kind'] == 'price_drop' else ''
            lines.append(f'• {card_label(w)}: S${a["landed_sgd"]:.2f} landed{drop} vs max S${a["max_buy_sgd"]:.2f}, S${a["under_sgd"]:.2f} under\n'
                         f'  {money_pair(m["price_sgd"], m["price_original"], m["currency_original"])} + ship '
                         f'{money_pair(m["shipping_sgd"], m["shipping_original"], m["currency_original"])} + fees S${m["fees_sgd"]:.2f}'
                         f' · {m.get("seller_name")} ({m.get("seller_feedback_pct") or "?"}%) · {m.get("listing_type")}{ends}\n  {m["url"]}')
    return '\n'.join(lines).strip()


def send_telegram(text, settings, log=print):
    token, chat = os.environ.get('TELEGRAM_BOT_TOKEN'), os.environ.get('TELEGRAM_CHAT_ID')
    if not (settings.get('telegram', {}).get('enabled') and token and chat):
        return False
    body = urllib.parse.urlencode({'chat_id': chat, 'text': text[:4000], 'disable_web_page_preview': 'true'}).encode()
    try:
        http_json(f'https://api.telegram.org/bot{token}/sendMessage', data=body)
        return True
    except Exception as e:
        log(f'Telegram send failed: {e}')
        return False


def deliver(state, watches, settings, now, push=send_telegram, log=print):
    """Push alerts that haven't been pushed yet, unless it's quiet hours. The first run after quiet hours sends them all as one digest."""
    pending = [a for a in state['alerts'] if not a.get('pushed_at')]
    if not pending or in_quiet_hours(now, settings.get('quiet_hours')):
        return None
    digest = any(in_quiet_hours(parse_t(a['at']), settings.get('quiet_hours')) for a in pending)
    head = f'Cappd Price Watch morning digest: {len(pending)} alert(s)' if digest else f'Cappd Price Watch: {len(pending)} new'
    # never flood the phone (e.g. after an outage): list the best few, the rest wait in the app
    cap = max(1, settings['max_pushes_per_run'])
    shown = sorted(pending, key=lambda a: -a['under_pct'])[:cap]
    text = head + '\n\n' + alert_text(shown, state, watches)
    if len(pending) > cap:
        text += f'\n\n+{len(pending) - cap} more in the app (Price Watch tab).'
    push(text, settings, log)
    for a in pending:
        a['pushed_at'], a['digest'] = iso(now), digest
    return {'at': iso(now), 'digest': digest, 'count': len(pending), 'text': text}

# ---------------------------------------------------------------- run


def load_json(p, default):
    try:
        return json.loads(pathlib.Path(p).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def merged_settings(raw):
    s = json.loads(json.dumps(DEFAULT_SETTINGS))
    for k, v in (raw or {}).items():
        if isinstance(v, dict) and isinstance(s.get(k), dict):
            for k2, v2 in v.items():
                if isinstance(v2, dict) and isinstance(s[k].get(k2), dict):
                    s[k][k2].update(v2)
                else:
                    s[k][k2] = v2
        else:
            s[k] = v
    s['interval_minutes'] = min(1440, max(30, int(s['interval_minutes'])))
    return s


def empty_state():
    return {'updated_at': None, 'fx': {'rates': {}}, 'last_run': None, 'watches': {}, 'matches': {}, 'needs_checking': [], 'alerts': [], 'deliveries': [], 'calls': {}}


def run(watches_doc, settings, state, sources, now, fx_fetch=None, force=False, push=send_telegram, log=print):
    state = state or empty_state()
    for k, v in empty_state().items():
        state.setdefault(k, v)
    last = state.get('last_run') or {}
    due = force or not last.get('at') or (now - parse_t(last['at'])).total_seconds() >= settings['interval_minutes'] * 60 - 120
    watches = {w['id']: w for w in watches_doc.get('watches', [])}
    for w in watches.values():
        w.setdefault('exclude_keywords', settings['default_exclude_keywords'])
        w['search_query'] = w.get('search_query') or build_query(w)
    new_alerts, errors = [], []
    if due:
        state['fx'] = refresh_fx(state.get('fx'), now, settings, fx_fetch, log)
        rates = state['fx'].get('rates', {})
        day = now.astimezone(dt.timezone.utc).strftime('%Y-%m-%d')
        state['calls'] = {day: state.get('calls', {}).get(day, 0)}
        live = [w for w in watches.values() if watch_live(w, now)]
        if not rates and any('ebay' in (w.get('sources') or ['ebay']) for w in live):
            errors.append('No FX rates yet, so nothing could be priced. Checks will retry next run.')
            live = []
        for w in live:
            if state['calls'][day] >= settings['daily_call_budget']:
                errors.append('Daily eBay call budget used up; remaining watches wait for tomorrow.')
                break
            before = sum(getattr(s, 'calls', 0) for s in sources)
            new_alerts += check_watch(w, sources, state, settings, rates, now, log)
            state['calls'][day] += sum(getattr(s, 'calls', 0) for s in sources) - before
            if state['watches'][w['id']].get('last_error'):
                errors.append(f'{w["id"]}: {state["watches"][w["id"]]["last_error"]}')
        # bought matches come from the app via data/watches.json
        for w in watches.values():
            b = w.get('bought') or {}
            if b.get('match_id') and b['match_id'] in state['matches']:
                state['matches'][b['match_id']]['status'] = 'bought'
        state['alerts'] = (state['alerts'] + new_alerts)[-300:]
        state['last_run'] = {'at': iso(now), 'ok': not errors, 'errors': errors[:20], 'checked': len(live), 'new_alerts': len(new_alerts)}
    # watches that were deleted drop out of the results
    state['matches'] = {k: v for k, v in state['matches'].items() if v['watch_id'] in watches}
    state['watches'] = {k: v for k, v in state['watches'].items() if k in watches}
    state['needs_checking'] = [c for c in state['needs_checking'] if c['watch_id'] in watches]
    state['carousell'] = {wid: carousell_link(w) for wid, w in watches.items()}
    sent = deliver(state, watches, settings, now, push, log)
    if sent:
        state['deliveries'] = (state['deliveries'] + [sent])[-30:]
    if due or sent:   # a run that wasn't due and sent nothing leaves the file alone (no empty commits)
        state['updated_at'] = iso(now)
    return state, new_alerts, sent


def make_sources(settings, fixtures=None):
    srcs = []
    eb = settings['sources'].get('ebay', {})
    if eb.get('enabled'):
        mk = eb.get('marketplaces') or ['EBAY_GB']
        if fixtures:
            srcs.append(FixtureEbay(pathlib.Path(fixtures) / 'ebay.json', mk))
        else:
            cid, sec = os.environ.get('EBAY_CLIENT_ID'), os.environ.get('EBAY_CLIENT_SECRET')
            if cid and sec:
                srcs.append(EbayBrowse(cid, sec, mk, settings['max_results']))
            else:
                print('EBAY_CLIENT_ID / EBAY_CLIENT_SECRET not set: eBay is skipped. Use --fixtures for a demo run.')
    if settings['sources'].get('carousell_manual', {}).get('enabled'):
        srcs.append(CarousellManual())
    return srcs


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--force', action='store_true', help='check now, even if the last check is recent')
    ap.add_argument('--dry-run', action='store_true', help="print a summary, don't write files or send pushes")
    ap.add_argument('--fixtures', help='folder with ebay.json + fx.json (+ optional watches.json) for a run without keys')
    ap.add_argument('--demo', action='store_true', help='fixture run that writes data/price-watch-demo.json for the app')
    ap.add_argument('--now', help='pretend the time is this ISO time (tests, demos)')
    a = ap.parse_args(argv)
    if a.demo:
        a.fixtures = a.fixtures or str(ROOT / 'tests' / 'fixtures' / 'price-watch')
    now = parse_t(a.now) if a.now else dt.datetime.now(dt.timezone.utc)
    settings = merged_settings(load_json(SETTINGS, {}))
    watches_doc = load_json(WATCHES, {'watches': []})
    state_path, state = STATE, load_json(STATE, None)
    fx_fetch, push = None, send_telegram
    if a.fixtures:
        fx_file = pathlib.Path(a.fixtures) / 'fx.json'
        fx_fetch = lambda: json.loads(fx_file.read_text())   # noqa: E731
        if (pathlib.Path(a.fixtures) / 'watches.json').exists():
            watches_doc = load_json(pathlib.Path(a.fixtures) / 'watches.json', watches_doc)
        state, push = None, (lambda text, s, log=print: print('--- push (not sent in fixture mode) ---\n' + text) or True)
        settings['telegram'] = {'enabled': False}
        a.force = True
    if a.demo:
        state_path = DATA / 'price-watch-demo.json'
    state, alerts, sent = run(watches_doc, settings, state, make_sources(settings, a.fixtures), now, fx_fetch, a.force, push)
    print(f'{len(state["matches"])} matches, {len(state["needs_checking"])} need checking, {len(alerts)} new alerts, '
          f'errors: {state["last_run"]["errors"] if state.get("last_run") else "-"}')
    if a.demo:
        state['demo'] = True
        state['demo_watches'] = watches_doc
    if not a.dry_run:
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1) + '\n')
        print('wrote', state_path.relative_to(ROOT))
    return state


if __name__ == '__main__':
    main()
