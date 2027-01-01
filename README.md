# Cappd web prototype

A one-page test version of Cappd (formerly Slabfolio) for trying on iPhone Safari. Published with GitHub Pages at https://belipede.github.io/slabfolio-web/.
It opens with a sample collection; import your own sheet from Me. Your collection is stored only in the browser (localStorage); use Export in the app to back it up.
Report bugs and ideas as issues.

The app was renamed from Slabfolio to Cappd in November 2026. The repository name, the live URL, the saved-data key (`slabfolio-web-v1`) and the `slabfolio-find` marker in registry issues keep the old name on purpose, so existing installs, saved collections, bio links and shared finds keep working.

## Editing the app

The app source is `src/app.js` and `src/head.html`; data lives in `data/`. After changing either, rebuild `index.html`:

    python3 scripts/build.py

## News

`data/news.json` is refreshed every 6 hours by the **Refresh news** workflow (`scripts/update_news.py`), from the publisher feeds listed in `data/news-feeds.json`.
Only the headline, publisher, link and date are kept, plus name-like words used to match headlines to the players in each person's collection on their phone.
Article text is never stored. Run it by hand from Actions › Refresh news › Run workflow.

## Card Finder public registry

**Share on the public registry** in the app opens a pre-filled GitHub issue. The reporter adds photos and posts it.
The **Update shared finds** workflow (`scripts/update_finds.py`) turns these issues into `data/finds.json`, which every copy of the app loads.

To moderate, open the issue and add a label:

- `verified`: the proof checks out. The first verified report of each numbered copy earns points.
- `rejected`: not good enough, or a duplicate. It disappears from the registry.
- `fake`: a fake report. It disappears and costs the reporter 50 points.

Open issues with no label show as pending. Once a find is published as verified its card details are locked, so later edits to the issue can't move it.

## Price Watch

Tells you when a card's **landed cost** (price + shipping to Singapore + fees, in S$) is at or under your max buy price. It never buys anything and never scrapes.

- `scripts/price_watch.py` checks eBay through the official Browse API (`EBAY_GB` by default, shipping quoted to SG) and writes `data/price-watch.json`, which the app's **Price Watch** screen (Me › Tools) reads. Carousell has no public API, so each watch only gets a Carousell search link.
- Your watches live in `data/watches.json` and settings in `data/price-watch-settings.json`. Changes from the app open a pre-filled issue with the `cappd-watch` marker; the **Price Watch** workflow applies it (only issues from the repo owner count), comments and closes it.
- **Secrets** (Settings › Secrets and variables › Actions): `EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET` (eBay developer production keyset). Optional: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` for push alerts. FX rates come from Frankfurter (ECB) with no key.
- **Check now**: Actions › Price Watch › Run workflow. The schedule is off; to turn it on, uncomment the `schedule` lines in `.github/workflows/price-watch.yml`.
- Quiet hours (default 11 PM to 8 AM SGT) hold alerts for one morning digest. A listing alerts once, and again only if it drops 10% or more.
- No keys needed to try it: `python3 scripts/price_watch.py --fixtures tests/fixtures/price-watch --dry-run`, or turn on **Demo data** in the app (`--demo` rebuilds `data/price-watch-demo.json`).
- Tests: `python3 -m unittest tests/test_price_watch.py -v`
