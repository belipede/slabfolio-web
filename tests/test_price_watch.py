"""Unit tests for Price Watch. Run: python3 -m unittest tests/test_price_watch.py -v"""
import copy, datetime as dt, json, pathlib, sys, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
import price_watch as pw  # noqa: E402
import price_watch_cmds as cmds  # noqa: E402

FIX = ROOT / 'tests' / 'fixtures' / 'price-watch'
RATES = {'GBP': 1.72, 'USD': 1.34}
UTC = dt.timezone.utc


def t(s):
    return dt.datetime.fromisoformat(s).replace(tzinfo=UTC)


def watch(**kw):
    w = {'id': 'W001', 'set_name': 'Topps Merlin 25/26', 'card_number': '24', 'player_name': '', 'variant': 'base', 'grade': None,
         'max_buy_sgd': 3.0, 'include_shipping': True, 'sources': ['ebay'], 'auctions': False, 'active': True,
         'exclude_keywords': pw.DEFAULT_SETTINGS['default_exclude_keywords']}
    w.update(kw)
    return w


def listing(i, title='Topps Merlin 2025/26 Base #24 Amadou Onana', price=1.0, cur='GBP', ship=0.5, seller='s1', ltype='BIN', ends=None):
    return {'external_id': str(i), 'title': title, 'url': f'https://ebay/{i}', 'image_url': None, 'price': price, 'currency': cur,
            'shipping': ship, 'shipping_currency': cur, 'seller_name': seller, 'seller_feedback_pct': 99.5, 'seller_country': 'GB',
            'listing_type': ltype, 'ends_at': ends, 'marketplace': 'EBAY_GB'}


class ListSource(pw.Source):
    name = 'ebay'

    def __init__(self, items):
        self.items, self.calls = items, 0

    def search(self, w, mx, rates):
        self.calls += 1
        return copy.deepcopy(self.items)


class FailingSource(pw.Source):
    name = 'ebay'
    calls = 0

    def search(self, w, mx, rates):
        raise RuntimeError('HTTP 503: eBay down')


def settings(**kw):
    s = pw.merged_settings({})
    s.update(kw)
    return s


def no_push(*a, **k):
    return True


class LandedCost(unittest.TestCase):
    def test_price_plus_shipping(self):
        self.assertEqual(pw.landed_cost(1.72, 1.29), (0.0, 3.01))

    def test_shipping_not_counted(self):
        self.assertEqual(pw.landed_cost(1.72, 1.29, include_shipping=False), (0.0, 1.72))

    def test_percent_and_flat_fees(self):
        fees, landed = pw.landed_cost(10.00, 2.00, fee_pct=3, fee_flat_sgd=0.50)
        self.assertEqual(fees, 0.80)
        self.assertEqual(landed, 12.80)

    def test_unknown_shipping_has_no_landed_cost(self):
        self.assertEqual(pw.landed_cost(1.00, None), (0.0, None))

    def test_cheap_item_with_big_shipping_is_over(self):
        w = watch()
        kind, why = pw.evaluate(listing(1, price=0.40, ship=4.50), w, RATES, {}, t('2026-12-16T04:00:00'))
        self.assertEqual((kind, why), ('reject', 'over max'))

    def test_rounding_is_to_the_cent(self):
        self.assertEqual(pw.landed_cost(0.1, 0.2), (0.0, 0.3))


class FX(unittest.TestCase):
    def test_gbp_to_sgd(self):
        self.assertEqual(pw.to_sgd(2.50, 'GBP', RATES), 4.30)

    def test_lowercase_currency_and_sgd_passthrough(self):
        self.assertEqual(pw.to_sgd(2.0, 'usd', RATES), 2.68)
        self.assertEqual(pw.to_sgd(3.333, 'SGD', RATES), 3.33)

    def test_unknown_currency_is_none(self):
        self.assertIsNone(pw.to_sgd(100, 'JPY', RATES))
        self.assertIsNone(pw.to_sgd(1, None, RATES))

    def test_from_sgd(self):
        self.assertEqual(pw.from_sgd(3.00, 'GBP', RATES), 1.74)

    def test_cached_rates_kept_when_fresh(self):
        fx = {'rates': {'GBP': 1.7}, 'fetched_at': '2026-12-16T00:00:00Z'}
        out = pw.refresh_fx(fx, t('2026-12-16T10:00:00'), settings(), fetch=lambda: self.fail('should not fetch'))
        self.assertEqual(out['rates'], {'GBP': 1.7})
        self.assertFalse(out['stale'])

    def test_failed_refresh_keeps_last_and_marks_stale_after_48h(self):
        fx = {'rates': {'GBP': 1.7}, 'fetched_at': '2026-12-13T00:00:00Z'}

        def boom():
            raise RuntimeError('down')
        out = pw.refresh_fx(fx, t('2026-12-16T01:00:00'), settings(), fetch=boom, log=lambda *a: None)
        self.assertEqual(out['rates'], {'GBP': 1.7})
        self.assertTrue(out['stale'])

    def test_old_rates_are_refreshed(self):
        fx = {'rates': {'GBP': 1.7}, 'fetched_at': '2026-12-14T00:00:00Z'}
        out = pw.refresh_fx(fx, t('2026-12-16T01:00:00'), settings(), fetch=lambda: {'GBP': 1.75})
        self.assertEqual(out['rates'], {'GBP': 1.75})
        self.assertFalse(out['stale'])


class TitleMatcher(unittest.TestCase):
    merlin = watch()
    merlin_player = watch(card_number='39', player_name='Nathan Collins')
    flagship = watch(set_name='Topps Flagship 25/26', card_number='111')
    disney = watch(set_name='Topps Disney Neon', card_number='39')
    slab = watch(set_name='Topps Chrome UCC 24/25', card_number='170', player_name='Archie Gray', grade='PSA 10', max_buy_sgd=120)
    orange = watch(variant='Orange Refractor')

    def ok(self, w, title):
        res = pw.match_title(title, w, set_size=200)
        self.assertTrue(res[0], f'{title!r} rejected: {res[1]}')

    def bad(self, w, title, why=None):
        res = pw.match_title(title, w, set_size=200)
        self.assertFalse(res[0], f'{title!r} should be rejected')
        if why:
            self.assertIn(why, res[1])

    # good titles
    def test_good_hash_number(self):
        self.ok(self.merlin, 'Topps Merlin Premier League 2025/26 Base #24 Amadou Onana Aston Villa')

    def test_good_no_dot(self):
        self.ok(self.merlin, 'Topps Merlin 2025-26 Amadou Onana Base Card No. 24')

    def test_good_checklist_total(self):
        self.ok(self.merlin, '2025/26 Topps Merlin Amadou Onana 24/200 Aston Villa')

    def test_good_bare_number_with_player(self):
        self.ok(self.merlin_player, 'Topps Merlin 25/26 Nathan Collins Brentford 39')

    def test_good_flagship_listed_as_ucc(self):
        self.ok(self.flagship, 'Topps UEFA Club Competitions 2025-26 Flagship Base #111')

    def test_good_disney(self):
        self.ok(self.disney, 'Topps Disney Neon #39 Base Card')

    def test_good_slab(self):
        self.ok(self.slab, '2024-25 Topps Chrome UCC Archie Gray #170 Rookie PSA 10 Gem Mint')

    def test_good_parallel_when_asked(self):
        self.ok(self.orange, '2025-26 Topps Merlin #24 Amadou Onana Orange Refractor /25')

    def test_good_red_bull_team_is_not_a_parallel(self):
        self.ok(watch(set_name='Topps Flagship 25/26', card_number='150'), 'Topps UCC 2025-26 #150 Red Bull Salzburg Base')

    # bad titles
    def test_bad_parallel(self):
        self.bad(self.merlin, '2025-26 Topps Merlin #24 Amadou Onana Orange Refractor /25', 'parallel')

    def test_bad_numbered_only(self):
        self.bad(self.flagship, 'Topps UCC 2025/26 Base Card 111 /99', 'numbered parallel')

    def test_bad_you_pick(self):
        self.bad(self.merlin, 'Topps Merlin 25/26 Base Cards You Pick Choose #24', 'excluded')

    def test_bad_lot(self):
        self.bad(self.disney, 'Topps Disney Neon Lot of 10 inc #39 #40 #71', 'excluded')

    def test_bad_multi_card_numbers(self):
        self.bad(self.disney, 'Topps Disney Neon #39 #40 #71 base cards', 'other card numbers')

    def test_bad_wrong_season(self):
        self.bad(self.merlin_player, 'Topps Merlin 2024/25 Nathan Collins #39 Base', 'season')

    def test_bad_wrong_set(self):
        self.bad(self.merlin, 'Topps Chrome UCC 2025/26 #24 Amadou Onana', 'set word')

    def test_bad_wrong_number(self):
        self.bad(self.merlin, 'Topps Merlin 2025/26 Base #124 Morgan Rogers', 'card number')

    def test_bad_season_is_not_a_card_number(self):
        self.bad(watch(card_number='25'), 'Topps Merlin 25/26 Base Card Bukayo Saka', 'card number')

    def test_bad_wrong_grade(self):
        self.bad(self.slab, '2024-25 Topps Chrome UCC Archie Gray #170 Rookie PSA 9', 'grade')

    def test_bad_raw_watch_gets_slab(self):
        self.bad(self.merlin, 'Topps Merlin 2025/26 #24 Amadou Onana PSA 10', 'graded')

    def test_bad_reprint(self):
        self.bad(self.merlin, 'Topps Merlin 25/26 #24 Onana reprint', 'excluded')

    def test_bad_missing_player(self):
        self.bad(self.slab, '2024-25 Topps Chrome UCC #170 Rookie PSA 10', 'player')


class Dedupe(unittest.TestCase):
    def test_same_item_counts_once(self):
        out = pw.dedupe([listing(1), listing(2), listing(1)])
        self.assertEqual([l['external_id'] for l in out], ['1', '2'])

    def test_ebay_item_ids_dedupe_across_sites(self):
        it = {'itemId': 'v1|3001|0', 'legacyItemId': '3001', 'title': 'x', 'price': {'value': '1.00', 'currency': 'GBP'}}
        a, b = pw.parse_ebay_item(it, 'EBAY_GB'), pw.parse_ebay_item(dict(it, price={'value': '1.30', 'currency': 'USD'}), 'EBAY_US')
        self.assertEqual(len(pw.dedupe([a, b])), 1)

    def test_item_id_without_legacy_id(self):
        it = {'itemId': 'v1|555|0', 'title': 'x', 'price': {'value': '1.00', 'currency': 'GBP'}}
        self.assertEqual(pw.parse_ebay_item(it, 'EBAY_GB')['external_id'], '555')


class Flow(unittest.TestCase):
    def setUp(self):
        self.s = settings(quiet_hours={'start': '23:00', 'end': '08:00'})
        self.fx = {'rates': RATES, 'fetched_at': '2026-12-16T00:00:00Z'}

    def go(self, items, now, state=None, watches=None, src=None, push=no_push):
        doc = {'watches': watches or [watch()]}
        st = state or dict(pw.empty_state(), fx=dict(self.fx))
        st['fx']['fetched_at'] = pw.iso(t(now))
        return pw.run(doc, self.s, st, [src or ListSource(items)], t(now), force=True, push=push, log=lambda *a: None)

    def test_only_cheap_good_listings_alert(self):
        st, alerts, _ = self.go([listing(1, price=0.99, ship=0.75), listing(2, price=1.5, ship=0.75),
                                 listing(3, title='Topps Merlin 25/26 #24 Gold /50')], '2026-12-16T04:00:00')
        self.assertEqual([a['match_id'] for a in alerts], ['W001|ebay:1'])
        self.assertEqual(alerts[0]['landed_sgd'], 2.99)
        self.assertEqual(alerts[0]['under_sgd'], 0.01)

    def test_rerun_does_not_realert(self):
        st, a1, _ = self.go([listing(1, price=1.0)], '2026-12-16T04:00:00')
        st, a2, _ = self.go([listing(1, price=1.0)], '2026-12-16T06:00:00', st)
        self.assertEqual((len(a1), len(a2)), (1, 0))

    def test_small_drop_no_alert_big_drop_alerts(self):
        st, _, _ = self.go([listing(1, price=1.2, ship=0.5)], '2026-12-16T04:00:00')   # S$2.92
        st, a2, _ = self.go([listing(1, price=1.1, ship=0.5)], '2026-12-16T06:00:00', st)   # S$2.75, -6%
        st, a3, _ = self.go([listing(1, price=1.0, ship=0.4)], '2026-12-16T08:00:00', st)   # S$2.41, -17% vs last alert
        self.assertEqual(len(a2), 0)
        self.assertEqual([a['kind'] for a in a3], ['price_drop'])
        self.assertEqual(a3[0]['prev_landed_sgd'], 2.92)
        self.assertEqual(len(st['matches']['W001|ebay:1']['price_history']), 3)

    def test_unknown_shipping_goes_to_needs_checking_never_alerts(self):
        st, alerts, _ = self.go([listing(1, price=1.0, ship=None)], '2026-12-16T04:00:00')
        self.assertEqual(alerts, [])
        self.assertEqual([c['id'] for c in st['needs_checking']], ['W001|ebay:1'])

    def test_unknown_currency_skipped(self):
        st, alerts, _ = self.go([listing(1, cur='JPY')], '2026-12-16T04:00:00')
        self.assertEqual((alerts, st['matches']), ([], {}))

    def test_listing_that_disappears_is_gone_and_relist_is_new(self):
        st, _, _ = self.go([listing(1)], '2026-12-16T04:00:00')
        st, _, _ = self.go([], '2026-12-16T06:00:00', st)
        self.assertEqual(st['matches']['W001|ebay:1']['status'], 'gone')
        st, a, _ = self.go([listing(2)], '2026-12-16T08:00:00', st)
        self.assertEqual([x['match_id'] for x in a], ['W001|ebay:2'])

    def test_same_listing_back_does_not_realert(self):
        st, _, _ = self.go([listing(1)], '2026-12-16T04:00:00')
        st, _, _ = self.go([], '2026-12-16T06:00:00', st)
        st, a, _ = self.go([listing(1)], '2026-12-16T08:00:00', st)
        self.assertEqual(a, [])
        self.assertEqual(st['matches']['W001|ebay:1']['status'], 'new')

    def test_quiet_hours_hold_pushes_then_one_morning_digest(self):
        pushes = []

        def push(text, s, log=None):
            pushes.append(text)
        st, _, sent = self.go([listing(1)], '2026-12-15T16:00:00', push=push)            # 00:00 SGT
        st, _, sent2 = self.go([listing(1), listing(2, seller='s1')], '2026-12-15T20:00:00', st, push=push)   # 04:00 SGT
        self.assertEqual((sent, sent2, pushes), (None, None, []))
        st, _, sent3 = self.go([listing(1), listing(2)], '2026-12-16T00:00:00', st, push=push)  # 08:00 SGT
        self.assertEqual(len(pushes), 1)
        self.assertTrue(sent3['digest'])
        self.assertIn('morning digest: 2', pushes[0])
        self.assertIn('ask for combined shipping', pushes[0])
        st, _, sent4 = self.go([listing(1), listing(2)], '2026-12-16T02:00:00', st, push=push)
        self.assertIsNone(sent4)

    def test_quiet_hours_window(self):
        q = {'start': '23:00', 'end': '08:00'}
        self.assertTrue(pw.in_quiet_hours(t('2026-12-16T15:00:00'), q))    # 23:00 SGT
        self.assertTrue(pw.in_quiet_hours(t('2026-12-15T23:59:00'), q))    # 07:59 SGT
        self.assertFalse(pw.in_quiet_hours(t('2026-12-16T00:00:00'), q))   # 08:00 SGT
        self.assertFalse(pw.in_quiet_hours(t('2026-12-16T14:59:00'), q))   # 22:59 SGT

    def test_outage_sets_error_and_never_floods(self):
        st, _, _ = self.go([listing(1)], '2026-12-16T04:00:00')
        st, a, _ = self.go([], '2026-12-16T06:00:00', st, src=FailingSource())
        self.assertIn('503', st['watches']['W001']['last_error'])
        self.assertFalse(st['last_run']['ok'])
        self.assertEqual(st['matches']['W001|ebay:1']['status'], 'new')   # not marked gone on a failed check
        pushes = []
        many = [listing(i, seller=f's{i}') for i in range(10, 40)]
        st, a, sent = self.go(many, '2026-12-16T08:00:00', st, push=lambda text, s, log=None: pushes.append(text))
        self.assertTrue(all(x['catchup'] for x in a))
        self.assertEqual(len(pushes), 1)
        self.assertIn('+20 more in the app', pushes[0])
        self.assertIsNone(st['watches']['W001']['last_error'])

    def test_auctions(self):
        w = watch(auctions=True)
        soon = listing(1, ltype='auction', ends='2026-12-16T10:00:00Z')
        late = listing(2, ltype='auction', ends='2026-12-18T10:00:00Z')
        st, a, _ = self.go([soon, late], '2026-12-16T04:00:00', watches=[w])
        self.assertEqual([x['match_id'] for x in a], ['W001|ebay:1'])
        st, a, _ = self.go([soon], '2026-12-16T04:00:00', watches=[watch()])
        self.assertEqual(a, [])

    def test_inactive_and_paused_watches_are_not_checked(self):
        src = ListSource([listing(1)])
        self.go([], '2026-12-16T04:00:00', watches=[watch(active=False), watch(id='W002', paused_until='2026-12-20T00:00:00Z')], src=src)
        self.assertEqual(src.calls, 0)

    def test_interval_gate(self):
        st, _, _ = self.go([listing(1)], '2026-12-16T04:00:00')
        src = ListSource([listing(1)])
        pw.run({'watches': [watch()]}, self.s, st, [src], t('2026-12-16T05:00:00'), log=lambda *a: None, push=no_push)
        self.assertEqual(src.calls, 0)

    def test_carousell_link(self):
        link = pw.carousell_link(watch())
        self.assertEqual(link, 'https://www.carousell.sg/search/Topps%20Merlin%2025-26%2024?sort_by=3')

    def test_fixture_run_without_keys(self):
        doc = json.loads((FIX / 'watches.json').read_text())
        st, alerts, _ = pw.run(doc, self.s, None, [pw.FixtureEbay(FIX / 'ebay.json')], t('2026-12-16T04:00:00'),
                               fx_fetch=lambda: json.loads((FIX / 'fx.json').read_text()), force=True, push=no_push, log=lambda *a: None)
        self.assertEqual(sorted(a['watch_id'] for a in alerts), ['W001', 'W002', 'W004', 'W007', 'W016', 'W016'])
        self.assertTrue(all(a['landed_sgd'] <= a['max_buy_sgd'] for a in alerts))
        self.assertEqual(len(st['needs_checking']), 1)
        self.assertEqual(len(st['carousell']), 16)


class Commands(unittest.TestCase):
    NOW = t('2026-12-16T04:00:00')
    CSV = """```csv
set,card_no,player,variant,grade,max_buy_sgd,include_shipping,active
Topps Flagship 25/26,111,,base,,3.00,true,false
Topps Flagship 25/26,187,,base,,3.00,true,false
Topps Flagship 25/26,191,,base,,3.00,true,false
Topps Merlin 25/26,24,Amadou Onana,base,,3.00,true,false
Topps Merlin 25/26,39,Nathan Collins,base,,3.00,true,false
Topps Merlin 25/26,71,Daniel Munoz,base,,3.00,true,false
Topps Disney Neon,39,,base,,3.00,true,false
Topps Disney Neon,40,,base,,3.00,true,false
Topps Disney Neon,71,,base,,3.00,true,false
Topps Disney Neon,77,,base,,3.00,true,false
Topps Disney Neon,78,,base,,3.00,true,false
Topps Disney Neon,103,,base,,3.00,true,false
Topps Disney Neon,160,,base,,3.00,true,false
Topps Disney Neon,173,,base,,3.00,true,false
Topps Disney Neon,197,,base,,3.00,true,false
```"""

    def body(self, cmd):
        return '<!-- cappd-watch -->\n```json\n' + json.dumps(cmd) + '\n```'

    def test_bulk_add_15_inactive(self):
        doc = {'watches': []}
        cmds.apply(cmds.parse_body('<!-- cappd-watch -->\n' + self.CSV), doc, {}, self.NOW)
        self.assertEqual(len(doc['watches']), 15)
        self.assertTrue(all(not w['active'] and w['max_buy_sgd'] == 3.0 for w in doc['watches']))
        self.assertEqual(doc['watches'][0]['id'], 'W001')
        self.assertEqual(doc['watches'][-1]['id'], 'W015')

    def test_duplicate_is_merged(self):
        doc = {'watches': []}
        cmds.apply({'cmd': 'add', 'watches': [{'set_name': 'Topps Merlin 25/26', 'card_number': '24', 'max_buy_sgd': 3}]}, doc, {}, self.NOW)
        out = cmds.apply({'cmd': 'add', 'watches': [{'set_name': 'topps merlin 25/26', 'card_number': '#024', 'max_buy_sgd': 2.5}]}, doc, {}, self.NOW)
        self.assertEqual(len(doc['watches']), 1)
        self.assertEqual(doc['watches'][0]['max_buy_sgd'], 2.5)
        self.assertIn('Merged', out[0])

    def test_zero_or_empty_max_refused(self):
        doc = {'watches': []}
        out = cmds.apply({'cmd': 'add', 'watches': [{'set_name': 'X', 'card_number': '1', 'max_buy_sgd': 0},
                                                    {'set_name': 'X', 'card_number': '2', 'max_buy_sgd': ''}]}, doc, {}, self.NOW)
        self.assertEqual(doc['watches'], [])
        self.assertTrue(all('Skipped' in l for l in out))
        doc = {'watches': [watch()]}
        with self.assertRaises(cmds.Bad):
            cmds.apply({'cmd': 'update', 'id': 'W001', 'fields': {'max_buy_sgd': 0}}, doc, {}, self.NOW)

    def test_bought_closes_watch(self):
        doc = {'watches': [watch()]}
        cmds.apply(cmds.parse_body(self.body({'cmd': 'bought', 'id': 'W001', 'price_sgd': 2.99, 'match_id': 'W001|ebay:1'})), doc, {}, self.NOW)
        w = doc['watches'][0]
        self.assertFalse(w['active'])
        self.assertTrue(w['closed_at'])
        self.assertEqual(w['bought']['price_sgd'], 2.99)
        st = dict(pw.empty_state(), fx={'rates': RATES, 'fetched_at': pw.iso(self.NOW)})
        st['matches']['W001|ebay:1'] = {'id': 'W001|ebay:1', 'watch_id': 'W001', 'status': 'new'}
        src = ListSource([listing(1)])
        st, a, _ = pw.run(doc, settings(), st, [src], self.NOW, force=True, push=no_push, log=lambda *a: None)
        self.assertEqual(src.calls, 0)
        self.assertEqual(st['matches']['W001|ebay:1']['status'], 'bought')

    def test_pause_and_settings(self):
        doc = {'watches': [watch()]}
        cmds.apply({'cmd': 'pause', 'id': 'W001', 'days': 7}, doc, {}, self.NOW)
        self.assertEqual(doc['watches'][0]['paused_until'], '2026-12-23T04:00:00Z')
        raw = {}
        cmds.apply({'cmd': 'settings', 'fields': {'interval_minutes': 60}}, doc, raw, self.NOW)
        self.assertEqual(raw['interval_minutes'], 60)
        with self.assertRaises(cmds.Bad):
            cmds.apply({'cmd': 'settings', 'fields': {'interval_minutes': 10}}, doc, raw, self.NOW)

    def test_not_a_watch_issue(self):
        with self.assertRaises(cmds.Bad):
            cmds.parse_body('Found a Yamal 1/1 <!-- slabfolio-find -->')


if __name__ == '__main__':
    unittest.main()
