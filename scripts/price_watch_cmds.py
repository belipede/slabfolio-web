"""Apply Price Watch changes sent from the app as GitHub issues.

The app is a static page, so it can't write to the repo. Instead, a change
(add watches, change a max, pause, mark bought, settings) opens a pre-filled
issue with the marker "cappd-watch" and a JSON block. The Price Watch workflow
runs this script on that issue: it checks the author is the repo owner, applies
the change to data/watches.json (or data/price-watch-settings.json), comments
what happened and closes the issue.

Bulk adds can also be a ```csv block with the columns
set,card_no,player,variant,grade,max_buy_sgd,include_shipping,active

Run:
  python3 scripts/price_watch_cmds.py --event "$GITHUB_EVENT_PATH"     # in the workflow
  python3 scripts/price_watch_cmds.py --body-file cmd.md --dry-run     # by hand
"""
import argparse, csv, datetime as dt, io, json, os, pathlib, re, sys, urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from price_watch import (DEFAULT_SETTINGS, SETTINGS, WATCHES, build_query, iso, load_json, merged_settings, norm, parse_t)  # noqa: E402

MARKER = 'cappd-watch'
EDITABLE = {'max_buy_sgd', 'include_shipping', 'active', 'auctions', 'search_query', 'exclude_keywords', 'player_name', 'variant', 'grade',
            'sources', 'set_name', 'card_number', 'card_ref', 'paused_until'}
TRUE = {'true', 'yes', 'y', '1', 'on'}


class Bad(Exception):
    pass


def parse_body(body):
    if MARKER not in (body or ''):
        raise Bad('not a Price Watch issue')
    m = re.search(r'```json\s*(.*?)```', body, re.S)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError as e:
            raise Bad(f'the JSON block could not be read ({e})')
    m = re.search(r'```csv\s*(.*?)```', body, re.S)
    if m:
        return {'cmd': 'add', 'watches': csv_rows(m.group(1))}
    raise Bad('no ```json or ```csv block found')


def csv_rows(text):
    rows = list(csv.DictReader(io.StringIO(text.strip())))
    out = []
    for r in rows:
        r = {(k or '').strip().lower(): (v or '').strip() for k, v in r.items()}
        out.append({'set_name': r.get('set') or r.get('set_name', ''), 'card_number': r.get('card_no') or r.get('card_number', ''),
                    'player_name': r.get('player', ''), 'variant': r.get('variant') or 'base', 'grade': r.get('grade') or None,
                    'max_buy_sgd': r.get('max_buy_sgd', ''), 'include_shipping': (r.get('include_shipping') or 'true').lower() in TRUE,
                    'active': (r.get('active') or 'false').lower() in TRUE})
    return out


def money(x):
    try:
        v = round(float(str(x).replace('S$', '').replace('$', '').strip()), 2)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def same_card_key(w):
    g = norm(w.get('grade') or 'raw')
    return (norm(w.get('set_name')), str(w.get('card_number') or '').lstrip('#').lstrip('0'), norm(w.get('variant') or 'base'), 'raw' if g in ('', 'raw') else g)


def next_id(doc):
    n = max([int(w['id'][1:]) for w in doc['watches'] if re.match(r'W\d+$', w['id'])] + [0]) + 1
    return f'W{n:03d}'


def find(doc, wid):
    for w in doc['watches']:
        if w['id'] == wid:
            return w
    raise Bad(f'no watch {wid}')


def ids_of(cmd):
    ids = cmd.get('ids') or ([cmd['id']] if cmd.get('id') else [])
    if not ids:
        raise Bad('no watch id given')
    return ids


def apply(cmd, doc, settings_raw, now):
    """Change doc / settings_raw in place. Returns a list of result lines for the issue comment."""
    c, out = cmd.get('cmd'), []
    if c == 'add':
        rows = cmd.get('watches') or []
        if not rows:
            raise Bad('no watches to add')
        keys = {same_card_key(w): w for w in doc['watches'] if not w.get('closed_at')}
        for r in rows:
            mx = money(r.get('max_buy_sgd'))
            label = f'{r.get("set_name", "?")} #{r.get("card_number", "?")}'
            if mx is None:
                out.append(f'Skipped {label}: max buy price must be more than S$0.')
                continue
            if not r.get('set_name') or not (r.get('card_number') or r.get('player_name')):
                out.append(f'Skipped {label}: needs a set and a card number or player.')
                continue
            w = {'set_name': r['set_name'].strip(), 'card_number': str(r.get('card_number') or '').strip().lstrip('#'),
                 'player_name': (r.get('player_name') or '').strip(), 'variant': (r.get('variant') or 'base').strip(),
                 'grade': (r.get('grade') or None), 'max_buy_sgd': mx, 'include_shipping': r.get('include_shipping', True) is not False,
                 'auctions': bool(r.get('auctions', False)), 'active': bool(r.get('active', False)), 'card_ref': r.get('card_ref'),
                 'sources': r.get('sources') or ['ebay', 'carousell_manual'], 'paused_until': None}
            if r.get('exclude_keywords'):
                w['exclude_keywords'] = r['exclude_keywords']
            w['search_query'] = (r.get('search_query') or '').strip() or build_query(w)
            k = same_card_key(w)
            if k in keys:   # same card watched twice: merge into the existing watch
                old = keys[k]
                old.update({'max_buy_sgd': mx, 'updated_at': iso(now)})
                out.append(f'Merged {label} into {old["id"]} (already watched), max now S${mx:.2f}.')
                continue
            w.update({'id': next_id(doc), 'created_at': iso(now), 'updated_at': iso(now)})
            doc['watches'].append(w)
            keys[k] = w
            out.append(f'Added {w["id"]} {label}, max S${mx:.2f}, {"active" if w["active"] else "inactive"}.')
    elif c == 'update':
        w = find(doc, cmd['id'])
        f = {k: v for k, v in (cmd.get('fields') or {}).items() if k in EDITABLE}
        if 'max_buy_sgd' in f:
            if money(f['max_buy_sgd']) is None:
                raise Bad('max buy price must be more than S$0')
            f['max_buy_sgd'] = money(f['max_buy_sgd'])
        w.update(f, updated_at=iso(now))
        if {'set_name', 'card_number', 'player_name', 'variant', 'grade'} & set(f) and 'search_query' not in f:
            w['search_query'] = build_query(w)
        out.append(f'Updated {w["id"]}: ' + ', '.join(f'{k} = {v}' for k, v in f.items()))
    elif c in ('activate', 'deactivate'):
        on = c == 'activate' if 'active' not in cmd else bool(cmd['active'])
        for wid in ids_of(cmd):
            w = find(doc, wid)
            w.update(active=on, updated_at=iso(now))
            if on:
                w['paused_until'] = None
        out.append(f'{"Turned on" if on else "Turned off"}: {", ".join(ids_of(cmd))}.')
    elif c == 'pause':
        days = int(cmd.get('days') or 7)
        until = iso(now + dt.timedelta(days=days))
        for wid in ids_of(cmd):
            find(doc, wid).update(paused_until=until, updated_at=iso(now))
        out.append(f'Paused {", ".join(ids_of(cmd))} for {days} days.')
    elif c == 'resume':
        for wid in ids_of(cmd):
            find(doc, wid).update(paused_until=None, updated_at=iso(now))
        out.append(f'Resumed {", ".join(ids_of(cmd))}.')
    elif c == 'delete':
        gone = set(ids_of(cmd))
        doc['watches'] = [w for w in doc['watches'] if w['id'] not in gone]
        out.append(f'Deleted {", ".join(sorted(gone))}.')
    elif c == 'bought':
        w = find(doc, cmd['id'])
        price = money(cmd.get('price_sgd'))
        w.update(active=False, closed_at=iso(now), updated_at=iso(now),
                 bought={'price_sgd': price, 'match_id': cmd.get('match_id'), 'at': cmd.get('at') or iso(now), 'url': cmd.get('url')})
        out.append(f'Marked {w["id"]} bought' + (f' at S${price:.2f}' if price else '') + '. The watch is closed.')
    elif c == 'settings':
        f = cmd.get('fields') or {}
        allowed = set(DEFAULT_SETTINGS) | {'allowed_users'}
        bad = set(f) - allowed
        if bad:
            raise Bad(f'unknown settings: {", ".join(sorted(bad))}')
        if 'interval_minutes' in f and not 30 <= int(f['interval_minutes']) <= 1440:
            raise Bad('check interval must be 30 minutes to 24 hours')
        for k, v in f.items():
            if isinstance(v, dict) and isinstance(settings_raw.get(k), dict):
                settings_raw[k].update(v)
            else:
                settings_raw[k] = v
        merged_settings(settings_raw)   # throws if something's off
        out.append('Settings updated: ' + ', '.join(sorted(f)))
    else:
        raise Bad(f'unknown command "{c}"')
    doc['updated_at'] = iso(now)
    return out


def gh(method, path, token, body=None):
    req = urllib.request.Request('https://api.github.com' + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json', 'User-Agent': 'cappd-price-watch'})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--event', help='GitHub event JSON (issues: opened)')
    ap.add_argument('--body-file', help='an issue body saved as a file, for testing by hand')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args(argv)
    now = dt.datetime.now(dt.timezone.utc)
    doc = load_json(WATCHES, {'version': 1, 'watches': []})
    settings_raw = load_json(SETTINGS, {})
    issue, repo = None, os.environ.get('GITHUB_REPOSITORY', '')
    if a.event:
        issue = json.loads(pathlib.Path(a.event).read_text())['issue']
        body, author = issue.get('body') or '', issue['user']['login']
        allowed = {repo.split('/')[0].lower()} | {u.lower() for u in merged_settings(settings_raw).get('allowed_users', [])}
        if author.lower() not in allowed:
            print(f'Ignored: {author} is not allowed to change watches.')
            return 0
    else:
        body = pathlib.Path(a.body_file).read_text()
    try:
        lines = apply(parse_body(body), doc, settings_raw, now)
        ok = True
    except (Bad, KeyError, ValueError) as e:
        lines, ok = [f'Nothing changed: {e}'], False
    msg = '\n'.join('- ' + l for l in lines)
    print(msg)
    if not a.dry_run and ok:
        WATCHES.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + '\n')
        SETTINGS.write_text(json.dumps(settings_raw, ensure_ascii=False, indent=1) + '\n')
    token = os.environ.get('GITHUB_TOKEN')
    if issue and token and not a.dry_run:
        n = issue['number']
        foot = '\n\nThe app picks this up within a few minutes. Run **Price Watch › Run workflow** in Actions to check now.' if ok else ''
        gh('POST', f'/repos/{repo}/issues/{n}/comments', token, {'body': msg + foot + '\n\n---\n_Applied by the Cappd Price Watch workflow_'})
        gh('PATCH', f'/repos/{repo}/issues/{n}', token, {'state': 'closed', 'state_reason': 'completed' if ok else 'not_planned'})
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
