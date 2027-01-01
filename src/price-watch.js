// ---------- price watch ----------
// Watches and results live in the repo (data/watches.json, data/price-watch.json), written by the Price Watch GitHub Action,
// which holds the eBay keys. The app only reads them. A change from here opens a pre-filled GitHub issue; the Action applies it.
// Dismiss / seen are kept on this phone only. Demo mode uses data/price-watch-demo.json and applies changes on this phone.
let PW = { watches: null, state: null, settings: null, demo: null, loaded: false };
S.pw = S.pw || { local: {}, pending: [] };
const PW_ACTIONS = `https://github.com/${REPO}/actions/workflows/price-watch.yml`;
const PW_EXCLUDE = ['lot', 'reprint', 'custom', 'digital', 'proxy', 'you pick', 'choose'];
const sgt = t => t ? new Date(t).toLocaleString('en-SG', { timeZone: 'Asia/Singapore', day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' }) : '–';
const CUR_SYM = { GBP: '£', USD: 'US$', EUR: '€', AUD: 'A$' };
const moneyPair = (s, o, cur) => s === null || s === undefined ? '?' : sgd(s) + (cur && cur !== 'SGD' && o !== null && o !== undefined ? ` (${CUR_SYM[cur] || cur + ' '}${(+o).toFixed(2)})` : '');
const pwDemo = () => !!S.pw.demo;

async function loadPW(){
  const get = f => fetch(`data/${f}?t=${Math.floor(Date.now() / 6e4)}`, { cache: 'no-cache' }).then(r => r.ok ? r.json() : null).catch(() => null);
  if (pwDemo()){
    if (!PW.demo){ const d = await get('price-watch-demo.json'); if (d) PW.demo = { state: d, watches: d.demo_watches || { watches: [] } }; }
    PW.loaded = true; return true;
  }
  const [w, s, st] = await Promise.all([get('watches.json'), get('price-watch-settings.json'), get('price-watch.json')]);
  const changed = JSON.stringify([w, s, st]) !== JSON.stringify([PW.watches, PW.settings, PW.state]);
  if (w) PW.watches = w; if (s) PW.settings = s; if (st) PW.state = st;
  // a sent change is done once watches.json is newer than it
  const upd = w && w.updated_at ? Date.parse(w.updated_at) : 0;
  const before = S.pw.pending.length; S.pw.pending = S.pw.pending.filter(p => p.at > upd && Date.now() - p.at < 3 * DAY);
  if (S.pw.pending.length !== before) save(true);
  PW.loaded = true; return changed;
}
const pwDoc = () => pwDemo() ? (PW.demo || {}).watches || { watches: [] } : PW.watches || { watches: [] };
const pwState = () => (pwDemo() ? (PW.demo || {}).state : PW.state) || { matches: {}, watches: {}, needs_checking: [], alerts: [], fx: { rates: {} } };
const pwSettings = () => pwDemo() ? { interval_minutes: 120, quiet_hours: { start: '23:00', end: '08:00' }, fx_refresh_hours: 24, default_exclude_keywords: PW_EXCLUDE, sources: { ebay: { enabled: true, marketplaces: ['EBAY_GB'], fee_pct: 0, fee_flat_sgd: 0 }, carousell_manual: { enabled: true } }, telegram: { enabled: false } } : PW.settings || {};
const pwWatches = () => pwDoc().watches || [];
const pwWatch = id => pwWatches().find(w => w.id === id);
const pwLabel = w => [w.set_name, w.card_number ? '#' + String(w.card_number).replace(/^#/, '') : '', w.player_name, w.variant && w.variant.toLowerCase() !== 'base' ? w.variant : '', w.grade && !/^raw$/i.test(w.grade) ? w.grade : ''].filter(Boolean).join(' ');
const pwQuery = w => w.search_query || [w.set_name, w.card_number, w.player_name, w.variant && w.variant.toLowerCase() !== 'base' ? w.variant : '', w.grade && !/^raw$/i.test(w.grade) ? w.grade : ''].filter(Boolean).join(' ').replace(/\b(\d{2})\/(\d{2})\b/g, '$1-$2');
const pwCarousell = w => (pwState().carousell || {})[w.id] || 'https://www.carousell.sg/search/' + encodeURIComponent(pwQuery(w)) + '?sort_by=3';
const pwLocal = id => S.pw.local[id];
function pwMatches(){
  return Object.values(pwState().matches || {}).filter(m => !['gone', 'bought'].includes(m.status) && !['dismissed', 'bought'].includes(pwLocal(m.id)) && pwWatch(m.watch_id) && !pwWatch(m.watch_id).closed_at)
    .map(m => { const w = pwWatch(m.watch_id), mx = +w.max_buy_sgd; return { ...m, w, mx, under: mx - m.landed_sgd, underPct: mx ? (mx - m.landed_sgd) / mx * 100 : 0 }; })
    .sort((a, b) => b.underPct - a.underPct);
}
const pwUnseen = () => pwMatches().filter(m => !pwLocal(m.id)).length;
function pwStatus(w){
  const st = (pwState().watches || {})[w.id] || {};
  if (w.closed_at) return ['bought', 'Bought', 'g'];
  if (!w.active) return ['off', 'Off', ''];
  if (w.paused_until && Date.parse(w.paused_until) > Date.now()) return ['paused', 'Paused', 'o'];
  if (st.last_error) return ['error', 'Error', 'rd'];
  if (pwMatches().some(m => m.watch_id === w.id)) return ['match', 'Match found', 'g'];
  return ['watching', 'Watching', 'pu'];
}
// latest real sales for this card in your collection's comps, if any
function compAvg(w){
  const p = fold(w.player_name || ''); if (!p) return null;
  const word = fold(w.set_name || '').split(/\s+/).find(x => x.length > 3 && !['topps', 'panini'].includes(x)) || '';
  const ps = S.cards.filter(c => fold(c.player) === p && (!word || fold(c.line + ' ' + c.desc).includes(word))).flatMap(c => (S.comps[c.id] || []).slice(-3).map(x => x.p));
  return ps.length ? ps.reduce((a, b) => a + b, 0) / ps.length : null;
}
const fold = s => String(s || '').normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().trim();

// ---- sending changes ----
function pwIssueUrl(cmd, label){
  const body = `<!-- cappd-watch -->\nPrice Watch change from the Cappd app: **${label}**\n\n\`\`\`json\n${JSON.stringify(cmd)}\n\`\`\`\n\nSubmit this issue to apply it. Only issues you open count, and the Price Watch workflow closes it once it's done.`;
  const url = `https://github.com/${REPO}/issues/new?title=${encodeURIComponent('Price Watch: ' + label)}&body=${encodeURIComponent(body)}`;
  return { url, body };
}
async function pwSend(cmd, label){
  if (pwDemo()){ pwApplyDemo(cmd); toast(`Demo: ${label}. Applied on this phone only.`); render(); return; }
  const { url, body } = pwIssueUrl(cmd, label);
  S.pw.pending.push({ at: Date.now(), label }); save(true);
  if (url.length < 7500){ window.open(url, '_blank'); toast('Tap Submit on GitHub to apply it'); }
  else {   // too long for a link: copy the text and open an empty issue
    try { await navigator.clipboard.writeText(body); } catch (e) {}
    window.open(`https://github.com/${REPO}/issues/new?title=${encodeURIComponent('Price Watch: ' + label)}`, '_blank');
    openSheet(`<h2>Paste this into the issue</h2><div class="hint" style="margin-top:0">It was too long for a link, so it's copied. Paste it as the issue text and submit.</div><textarea class="inp" style="min-height:220px">${esc(body)}</textarea>`);
  }
  render();
}
function pwApplyDemo(cmd){   // the same rules as scripts/price_watch_cmds.py, for demo mode
  const doc = PW.demo.watches, now = new Date().toISOString(), ids = cmd.ids || (cmd.id ? [cmd.id] : []);
  const find = id => doc.watches.find(w => w.id === id);
  if (cmd.cmd === 'add') for (const r of cmd.watches){
    const key = w => [fold(w.set_name), String(w.card_number || '').replace(/^#?0*/, ''), fold(w.variant || 'base'), fold(w.grade || 'raw')].join('|');
    const old = doc.watches.find(w => !w.closed_at && key(w) === key(r));
    if (old){ old.max_buy_sgd = +r.max_buy_sgd; continue; }
    const n = Math.max(0, ...doc.watches.map(w => +w.id.slice(1) || 0)) + 1;
    doc.watches.push({ ...r, id: 'W' + String(n).padStart(3, '0'), created_at: now, updated_at: now, variant: r.variant || 'base', sources: ['ebay', 'carousell_manual'] });
  }
  else if (cmd.cmd === 'update') Object.assign(find(cmd.id), cmd.fields);
  else if (cmd.cmd === 'activate') ids.forEach(id => Object.assign(find(id), { active: true, paused_until: null }));
  else if (cmd.cmd === 'deactivate') ids.forEach(id => find(id).active = false);
  else if (cmd.cmd === 'pause') ids.forEach(id => find(id).paused_until = new Date(Date.now() + (cmd.days || 7) * DAY).toISOString());
  else if (cmd.cmd === 'resume') ids.forEach(id => find(id).paused_until = null);
  else if (cmd.cmd === 'delete') doc.watches = doc.watches.filter(w => !ids.includes(w.id));
  else if (cmd.cmd === 'bought') Object.assign(find(cmd.id), { active: false, closed_at: now, bought: { price_sgd: cmd.price_sgd, match_id: cmd.match_id, at: now } });
}

// ---- screens ----
function renderWatch(){
  if (!PW.loaded){ loadPW().then(() => { if (view.tab === 'watch') render(); }); return `<header class="top"><button class="back" data-go="me">‹ Me</button></header><h1 style="margin:0">Price Watch</h1><div class="empty">Loading…</div>`; }
  const st = pwState(), fx = st.fx || {}, run = st.last_run || {}, ms = pwMatches(), ws = pwWatches(), seg = view.pw || (ms.length ? 'matches' : 'watches');
  const nc = (st.needs_checking || []).filter(c => pwWatch(c.watch_id) && !pwWatch(c.watch_id).closed_at && pwLocal(c.id) !== 'dismissed');
  let h = `<header class="top"><button class="back" data-go="me">‹ Me</button>${pwDemo() ? '<span class="chip">DEMO DATA</span>' : ''}</header>
  <h1 style="margin:0 0 4px;font-size:22px">Price Watch</h1>
  <div class="sub">Tells you when a card's landed cost (price + shipping to Singapore + fees) is at or under your max. Never buys anything.</div>
  <div class="prof" style="padding:12px;margin-top:12px"><div class="pl"><span>Last check</span><b>${sgt(run.at)}</b></div>
  <div class="pl" style="margin-top:4px"><span>Rates</span><b>${Object.entries(fx.rates || {}).filter(([k]) => ['GBP', 'USD'].includes(k)).map(([k, v]) => `${CUR_SYM[k]}1 = S$${(+v).toFixed(2)}`).join(' · ') || 'not fetched yet'}</b></div>
  ${fx.stale ? `<div class="hint o">Rates may be stale (last fetched ${sgt(fx.fetched_at)}).</div>` : ''}
  <div class="btns"><a class="btn ghost" href="${PW_ACTIONS}" target="_blank" rel="noopener" style="text-align:center;text-decoration:none" ${pwDemo() ? 'data-act="pwdemo-check"' : ''}>Check now ↗</a><button class="btn ghost" data-act="pwreload">Refresh</button></div>
  <div class="hint">Check now opens the Price Watch workflow on GitHub: tap Run workflow. Results show here a few minutes later.</div></div>`;
  if (run.errors && run.errors.length) h += `<div class="item warn"><b>Last check had problems</b><div class="sub">${run.errors.slice(0, 3).map(esc).join('<br>')}</div><div class="hint">Watches keep their last results. It tries again next run, and it won't send a flood of alerts when it recovers.</div></div>`;
  if (S.pw.pending.length) h += `<div class="banner">${S.pw.pending.length} change${S.pw.pending.length > 1 ? 's' : ''} sent to GitHub (${esc(S.pw.pending.map(p => p.label).slice(-2).join('; '))}). Once you've submitted the issue, it shows here within a few minutes. <button class="mini" data-act="pwclearpending">Clear</button></div>`;
  h += `<div class="seg wide" style="margin:12px 0">${[['matches', `Matches${ms.length ? ' ' + ms.length : ''}`], ['watches', `Watches ${ws.filter(w => !w.closed_at).length}`], ['check', `To check${nc.length ? ' ' + nc.length : ''}`], ['settings', 'Settings']].map(([k, n]) => `<button data-pwseg="${k}" class="${seg === k ? 'on' : ''}">${n}</button>`).join('')}</div>`;
  if (seg === 'matches') h += pwMatchesHtml(ms);
  else if (seg === 'watches') h += pwWatchesHtml(ws);
  else if (seg === 'check') h += nc.length ? nc.map(c => { const w = pwWatch(c.watch_id); return `<div class="item"><div class="t">${esc(pwLabel(w))}</div><div class="sub" style="margin:4px 0">${esc(c.title)}</div>
      <div class="sub">${moneyPair(c.price_sgd, c.price_original, c.currency_original)} + shipping to SG unknown · ${esc(c.seller_name || '?')}</div>
      <div class="links" style="margin-top:8px"><a href="${esc(c.url)}" target="_blank" rel="noopener">Open listing ↗</a><button class="mini" data-pwdismiss="${esc(c.id)}">Dismiss</button></div></div>`; }).join('')
      + `<p class="sub">These fit your max on price, but the seller didn't quote shipping to Singapore (or doesn't ship here). They never send an alert. Check by hand, or message the seller.</p>`
    : `<div class="empty">Nothing to check by hand.</div>`;
  else h += pwSettingsHtml();
  h += `<div class="switch" style="margin-top:12px"><span>Demo data<br><span class="sub">Sample listings, so you can try every button without eBay keys</span></span><button class="tog ${pwDemo() ? 'on' : ''}" data-act="pwdemo" role="switch" aria-checked="${pwDemo()}" aria-label="Demo data"></button></div>`;
  return h + `<p class="sub">Listings come from eBay's official API. Carousell has no public API, so each watch has a search link to check it yourself. Times are SGT.</p>`;
}
function pwMatchesHtml(ms){
  if (!ms.length) return `<div class="empty">No listings at or under your max right now.${pwWatches().some(w => w.active) ? '' : ' Turn on a watch in Watches.'}</div>`;
  const bySeller = {}; ms.forEach(m => (bySeller[m.seller_name] = bySeller[m.seller_name] || []).push(m));
  return ms.map(m => {
    const hist = m.price_history || [], dropped = hist.length > 1 && hist[hist.length - 1].landed_sgd < hist[0].landed_sgd;
    const left = m.listing_type === 'auction' && m.ends_at ? Math.max(0, (Date.parse(m.ends_at) - Date.now()) / 36e5) : null;
    const same = (bySeller[m.seller_name] || []).length > 1;
    return `<div class="item pwm ${pwLocal(m.id) ? '' : 'new'}" data-pwm="${esc(m.id)}">
    <div style="display:flex;gap:12px">${m.image_url ? `<img src="${esc(m.image_url)}" alt="" loading="lazy" referrerpolicy="no-referrer" class="pwimg">` : ''}
    <div style="flex:1;min-width:0"><div class="t">${esc(pwLabel(m.w))}</div>
    <div style="margin:4px 0"><b class="g" style="font-size:20px">${sgd(m.landed_sgd)}</b> <span class="sub">landed vs max ${sgd(m.mx)}</span></div>
    <div class="g" style="font-size:13px;font-weight:600">${sgd(m.under)} under (${Math.round(m.underPct)}%)</div>
    <div style="margin-top:6px">${pwLocal(m.id) ? '' : '<span class="tag pwnew">NEW</span>'}${dropped ? '<span class="tag">PRICE DROP</span>' : ''}${same ? '<span class="tag">SAME SELLER</span>' : ''}<span class="tag">${esc(m.listing_type)}</span>${left !== null ? `<span class="tag">${left < 1 ? Math.round(left * 60) + 'm' : Math.round(left) + 'h'} left</span>` : ''}</div></div></div>
    <dl class="kv"><dt>Price</dt><dd>${moneyPair(m.price_sgd, m.price_original, m.currency_original)}</dd><dt>Shipping to SG</dt><dd>${moneyPair(m.shipping_sgd, m.shipping_original, m.currency_original)}</dd><dt>Fees</dt><dd>${sgd(m.fees_sgd)}</dd>
    <dt>Seller</dt><dd>${esc(m.seller_name || '?')}${m.seller_feedback_pct ? ` · ${m.seller_feedback_pct}%` : ''}${m.seller_country ? ` · ${esc(m.seller_country)}` : ''}</dd><dt>First seen</dt><dd>${sgt(m.first_seen_at)}</dd></dl>
    ${same ? `<div class="hint o">Same seller has ${bySeller[m.seller_name].length} of your cards: ask for combined shipping.</div>` : ''}
    <div class="sub" style="margin-top:6px;font-size:12px">${esc(m.title)}</div>
    <a class="btn" href="${esc(m.url)}" target="_blank" rel="noopener" style="text-align:center;text-decoration:none" data-pwopen="${esc(m.id)}">Open listing ↗</a>
    <div class="links" style="margin-top:10px"><button class="mini acc" data-pwbought="${esc(m.id)}">Mark bought</button><button class="mini" data-pwdismiss="${esc(m.id)}">Dismiss</button><button class="mini" data-pwmax="${esc(m.watch_id)}">Change max</button><button class="mini" data-pwpause="${esc(m.watch_id)}">Pause 7 days</button></div></div>`;
  }).join('');
}
function pwWatchesHtml(ws){
  const st = pwState().watches || {}, open = ws.filter(w => !w.closed_at), off = open.filter(w => !w.active);
  let h = `<div class="btns" style="margin-top:0"><button class="btn" data-act="pwadd" style="margin-top:0">Add watch</button><button class="btn ghost" data-act="pwcsv" style="margin-top:0">Import CSV</button></div>`;
  if (off.length > 1) h += `<button class="btn ghost" data-act="pwallon">Turn on all ${off.length} that are off</button>`;
  if (!ws.length) return h + `<div class="empty">No watches yet. Add one, or import your chase list as a CSV.</div>`;
  return h + `<div style="margin-top:12px">` + ws.slice().sort((a, b) => !!a.closed_at - !!b.closed_at).map(w => {
    const s = st[w.id] || {}, [k, label, cls] = pwStatus(w);
    return `<div class="item" data-pww="${esc(w.id)}"><div style="display:flex;gap:8px;align-items:flex-start"><div style="flex:1"><div class="t">${esc(pwLabel(w))}</div>
      <div class="sub">Max ${sgd(+w.max_buy_sgd)} · best now ${s.best_landed_sgd !== undefined && s.best_landed_sgd !== null ? sgd(s.best_landed_sgd) : '–'} · checked ${sgt(s.last_checked_at)}</div>
      ${s.last_error ? `<div class="hint rd">${esc(s.last_error)}</div>` : ''}</div><span class="badge pwst ${cls}">${label}</span></div>
      <div class="links" style="margin-top:8px"><a href="${esc(pwCarousell(w))}" target="_blank" rel="noopener">Carousell ↗</a><button class="mini" data-pwedit="${esc(w.id)}">Edit</button>
      ${w.closed_at ? '' : w.active ? `<button class="mini" data-pwoff="${esc(w.id)}">Turn off</button>` : `<button class="mini" data-pwon="${esc(w.id)}">Turn on</button>`}</div></div>`;
  }).join('') + `</div>`;
}
function pwSettingsHtml(){
  const s = pwSettings(), q = s.quiet_hours || {}, eb = (s.sources || {}).ebay || {}, ca = (s.sources || {}).carousell_manual || {};
  const iv = [[30, '30 min'], [60, '1 hour'], [120, '2 hours'], [240, '4 hours'], [360, '6 hours'], [720, '12 hours'], [1440, '24 hours']];
  return `<form id="pwset" class="prof"><b>Settings</b><div class="hint" style="margin-top:4px">Saved in the repo, so changes go through GitHub like everything else.</div>
  <label class="f">Check every</label><select class="inp" name="iv">${iv.map(([v, n]) => `<option value="${v}" ${+s.interval_minutes === v ? 'selected' : ''}>${n}</option>`).join('')}</select>
  <div class="hint">Only once you turn the schedule on in the workflow file. Until then, use Check now.</div>
  <div class="btns"><div style="flex:1"><label class="f">Quiet from (SGT)</label><input class="inp" name="qs" type="time" value="${esc(q.start || '23:00')}"></div><div style="flex:1"><label class="f">Until</label><input class="inp" name="qe" type="time" value="${esc(q.end || '08:00')}"></div></div>
  <div class="hint">Alerts found in quiet hours arrive as one morning digest.</div>
  <label class="f">Refresh exchange rates every (hours)</label><input class="inp" name="fx" inputmode="numeric" value="${esc(s.fx_refresh_hours || 24)}">
  <div class="switch"><span>eBay (official API)</span><button type="button" class="tog ${eb.enabled !== false ? 'on' : ''}" data-tog="eb" role="switch" aria-checked="${eb.enabled !== false}" aria-label="eBay"></button></div>
  <div class="btns"><label class="pill"><input type="checkbox" name="gb" ${(eb.marketplaces || ['EBAY_GB']).includes('EBAY_GB') ? 'checked' : ''}> eBay UK</label><label class="pill"><input type="checkbox" name="us" ${(eb.marketplaces || []).includes('EBAY_US') ? 'checked' : ''}> eBay US</label></div>
  <div class="btns"><div style="flex:1"><label class="f">eBay fees %</label><input class="inp" name="fp" inputmode="decimal" value="${esc(eb.fee_pct || 0)}"></div><div style="flex:1"><label class="f">Flat fee S$</label><input class="inp" name="ff" inputmode="decimal" value="${esc(eb.fee_flat_sgd || 0)}"></div></div>
  <div class="hint">eBay prices already include GST for Singapore buyers, so fees start at 0.</div>
  <div class="switch"><span>Carousell search links</span><button type="button" class="tog ${ca.enabled !== false ? 'on' : ''}" data-tog="ca" role="switch" aria-checked="${ca.enabled !== false}" aria-label="Carousell links"></button></div>
  <div class="switch"><span>Telegram alerts<br><span class="sub">Needs the bot token and chat id secrets</span></span><button type="button" class="tog ${(s.telegram || {}).enabled ? 'on' : ''}" data-tog="tg" role="switch" aria-checked="${!!(s.telegram || {}).enabled}" aria-label="Telegram alerts"></button></div>
  <label class="f">Skip listings with these words</label><input class="inp" name="ex" value="${esc((s.default_exclude_keywords || PW_EXCLUDE).join(', '))}">
  <button class="btn">Save settings</button></form>`;
}

// ---- sheets ----
function pwWatchForm(w, title){
  w = w || { variant: 'base', include_shipping: true, active: false, auctions: false };
  return `<h2>${title}</h2><form id="pwf">
  <label class="f">Set</label><input class="inp" name="set_name" required value="${esc(w.set_name || '')}" placeholder="e.g. Topps Merlin 25/26">
  <div class="btns"><div style="flex:1"><label class="f">Card #</label><input class="inp" name="card_number" value="${esc(w.card_number || '')}" placeholder="24"></div><div style="flex:2"><label class="f">Player (optional)</label><input class="inp" name="player_name" value="${esc(w.player_name || '')}"></div></div>
  <div class="btns"><div style="flex:1"><label class="f">Variant</label><input class="inp" name="variant" value="${esc(w.variant || 'base')}"></div><div style="flex:1"><label class="f">Grade</label><input class="inp" name="grade" value="${esc(w.grade || '')}" placeholder="Raw, or PSA 10"></div></div>
  <label class="f">Max buy, landed (S$)</label><input class="inp" name="max_buy_sgd" inputmode="decimal" required value="${esc(w.max_buy_sgd || '')}" placeholder="3.00">
  <div id="pwwarn"></div>
  <label class="f">eBay search</label><input class="inp" name="search_query" value="${esc(w.search_query || '')}" placeholder="Built from the fields above">
  <label class="f">Skip listings with these words</label><input class="inp" name="exclude_keywords" value="${esc((w.exclude_keywords || pwSettings().default_exclude_keywords || PW_EXCLUDE).join(', '))}">
  <div class="switch"><span>Count shipping</span><button type="button" class="tog ${w.include_shipping !== false ? 'on' : ''}" data-tog="include_shipping" role="switch" aria-label="Count shipping"></button></div>
  <div class="switch"><span>Auctions<br><span class="sub">Only alerts in the last 12 hours</span></span><button type="button" class="tog ${w.auctions ? 'on' : ''}" data-tog="auctions" role="switch" aria-label="Auctions"></button></div>
  <div class="switch"><span>Watching</span><button type="button" class="tog ${w.active ? 'on' : ''}" data-tog="active" role="switch" aria-label="Watching"></button></div>
  <button class="btn">${w.id ? 'Save changes' : 'Add watch'}</button>${w.id ? `<button type="button" class="btn ghost red" data-act="pwdel">Delete watch</button>` : ''}</form>`;
}
function bindTogs(root){ root.querySelectorAll('[data-tog]').forEach(b => b.onclick = () => { b.classList.toggle('on'); b.setAttribute('aria-checked', b.classList.contains('on')); }); }
const togOn = (root, k) => root.querySelector(`[data-tog="${k}"]`).classList.contains('on');
function pwReadForm(f){
  const r = { set_name: f.set_name.value.trim(), card_number: f.card_number.value.trim().replace(/^#/, ''), player_name: f.player_name.value.trim(), variant: f.variant.value.trim() || 'base',
    grade: f.grade.value.trim() && !/^raw$/i.test(f.grade.value.trim()) ? f.grade.value.trim() : null, max_buy_sgd: money(f.max_buy_sgd.value),
    include_shipping: togOn(f, 'include_shipping'), auctions: togOn(f, 'auctions'), active: togOn(f, 'active'),
    exclude_keywords: f.exclude_keywords.value.split(',').map(x => x.trim()).filter(Boolean) };
  if (f.search_query.value.trim()) r.search_query = f.search_query.value.trim();
  return r;
}
function pwMaxWarn(f){
  const r = { player_name: f.player_name.value, set_name: f.set_name.value }, avg = compAvg(r), mx = money(f.max_buy_sgd.value), el = $('#pwwarn');
  el.innerHTML = avg && mx && mx > avg * 3 ? `<div class="hint o">That's over 3× the recent sold average (${sgd(avg)}) in your comps. Sure?</div>` : '';
}
function pwValid(r){
  if (!r.max_buy_sgd || r.max_buy_sgd <= 0){ toast('Max buy price must be more than S$0'); return false; }
  if (!r.set_name || !(r.card_number || r.player_name)){ toast('Add the set and a card number or player'); return false; }
  return true;
}
function openPWAdd(){
  const opts = SETS.map(s => `<option value="${s.id}">${esc(short(s.name))}</option>`).join('');
  openSheet(`<h2>Add a watch</h2><div class="seg wide" style="margin-bottom:8px"><button class="on" data-pwaddmode="hand">By hand</button><button data-pwaddmode="list">From a checklist</button></div><div id="pwaddbody"></div>`);
  const body = $('#pwaddbody');
  const hand = () => { body.innerHTML = pwWatchForm(null, '').replace('<h2></h2>', ''); bindPWForm(null); };
  const list = () => {
    body.innerHTML = `<label class="f">Set</label><select class="inp" id="pwset2">${opts}</select><label class="f">Base card</label><select class="inp" id="pwcard"></select>
    <label class="f">Max buy, landed (S$)</label><input class="inp" id="pwmx" inputmode="decimal" placeholder="3.00"><button class="btn" id="pwone">Watch this card</button>
    <div class="prof" style="margin-top:16px"><b>Watch all missing cards in this set</b><div class="sub" id="pwmiss" style="margin-top:4px"></div><button class="btn ghost" id="pwall">Watch all missing, at this max</button><div class="hint">They're added turned off. Turn them on in Watches when you're ready.</div></div>
    <div class="hint">Only the sets in Card Finder have checklists so far. For Flagship and Disney Neon, add by hand or import a CSV.</div>`;
    const sel = $('#pwset2'), card = $('#pwcard');
    const fill = () => { const s = setById(sel.value), g = s.groups[0], miss = pwMissing(s);
      card.innerHTML = g.cards.map(c => `<option value="${esc(c[0])}">#${esc(c[0])} ${esc(c[1])}</option>`).join('');
      $('#pwmiss').textContent = `${miss.length} of ${g.cards.length} base cards aren't in your collection.`; };
    sel.onchange = fill; fill();
    const season = s => (/(\d{2})(\d{2})-(\d{2})/.exec(s.name) || []).slice(2).join('/');
    const mk = (s, c, mx, active) => ({ set_name: 'Topps ' + short(s.name).replace(/ (Premier League|UEFA Club Competitions)$/, '').trim() + ' ' + season(s), card_number: c[0], player_name: c[1], variant: 'base', grade: null,
      max_buy_sgd: mx, include_shipping: true, auctions: false, active, card_ref: `${s.id}|${s.groups[0].n}|${c[0]}` });
    $('#pwone').onclick = () => { const s = setById(sel.value), c = s.groups[0].cards.find(x => x[0] === card.value), mx = money($('#pwmx').value);
      if (!mx || mx <= 0) return toast('Max buy price must be more than S$0'); closeSheet(); pwSend({ cmd: 'add', watches: [mk(s, c, mx, false)] }, `add ${short(s.name)} #${c[0]}`); };
    $('#pwall').onclick = () => { const s = setById(sel.value), mx = money($('#pwmx').value), miss = pwMissing(s);
      if (!mx || mx <= 0) return toast('Type a max buy price first'); if (!miss.length) return toast('Nothing missing in this set');
      closeSheet(); pwSend({ cmd: 'add', watches: miss.map(c => mk(s, c, mx, false)) }, `add ${miss.length} missing ${short(s.name)} cards`); };
  };
  document.querySelectorAll('[data-pwaddmode]').forEach(b => b.onclick = () => { document.querySelectorAll('[data-pwaddmode]').forEach(x => x.classList.toggle('on', x === b)); b.dataset.pwaddmode === 'hand' ? hand() : list(); });
  hand();
}
// base cards in a checklist with no matching card (same player, same product line) in your collection
function pwMissing(s){
  const word = fold(short(s.name).split(' ')[0]);
  const have = new Set(S.cards.filter(c => owned(c) && fold(c.line + ' ' + c.desc).includes(word) && !c.serial && !/refractor|parallel|auto|\/\d+/i.test(c.desc || '')).map(c => fold(c.player)));
  const watched = new Set(pwWatches().filter(w => !w.closed_at).map(w => w.card_ref).filter(Boolean));
  return s.groups[0].cards.filter(c => !have.has(fold(c[1])) && !watched.has(`${s.id}|${s.groups[0].n}|${c[0]}`));
}
function bindPWForm(w){
  const f = $('#pwf'); bindTogs(f);
  f.max_buy_sgd.oninput = () => pwMaxWarn(f); pwMaxWarn(f);
  f.onsubmit = e => { e.preventDefault(); const r = pwReadForm(f); if (!pwValid(r)) return;
    closeSheet();
    if (w) pwSend({ cmd: 'update', id: w.id, fields: r }, `edit ${w.id} ${pwLabel(r)}`);
    else pwSend({ cmd: 'add', watches: [r] }, `add ${pwLabel(r)}`); };
  const del = f.querySelector('[data-act=pwdel]'); if (del) del.onclick = () => { if (!del.dataset.armed){ del.dataset.armed = 1; del.textContent = 'Tap again to delete'; return; } closeSheet(); pwSend({ cmd: 'delete', id: w.id }, `delete ${w.id}`); };
}
function openPWEdit(id){ const w = pwWatch(id); openSheet(pwWatchForm(w, 'Edit watch') + `<div class="links" style="margin-top:12px"><a href="${esc(pwCarousell(w))}" target="_blank" rel="noopener">Search Carousell ↗</a></div>`); bindPWForm(w); }
function openPWMax(id){
  const w = pwWatch(id);
  openSheet(`<h2>Change max</h2><div class="sub">${esc(pwLabel(w))}</div><form id="pwmf"><label class="f">Max buy, landed (S$)</label><input class="inp" name="mx" inputmode="decimal" value="${esc(w.max_buy_sgd)}"><div id="pwwarn"></div><button class="btn">Save</button></form>`);
  const f = $('#pwmf'), warn = () => { const avg = compAvg(w), mx = money(f.mx.value); $('#pwwarn').innerHTML = avg && mx > avg * 3 ? `<div class="hint o">Over 3× the recent sold average (${sgd(avg)}).</div>` : ''; };
  f.mx.oninput = warn; warn();
  f.onsubmit = e => { e.preventDefault(); const mx = money(f.mx.value); if (!mx || mx <= 0) return toast('Max buy price must be more than S$0'); closeSheet(); pwSend({ cmd: 'update', id, fields: { max_buy_sgd: mx } }, `${id} max to ${sgd(mx)}`); };
}
function openPWBought(mid){
  const m = pwMatches().find(x => x.id === mid) || pwState().matches[mid], w = pwWatch(m.watch_id);
  openSheet(`<h2>Mark bought</h2><div class="sub">${esc(pwLabel(w))}</div><form id="pwbf"><label class="f">What you paid, landed (S$)</label><input class="inp" name="p" inputmode="decimal" value="${esc(m.landed_sgd)}">
  <div class="hint">Closes the watch and adds the card to your collection at this cost.</div><button class="btn">Mark bought</button></form>`);
  const f = $('#pwbf'); f.onsubmit = e => { e.preventDefault(); const p = money(f.p.value); if (!p || p <= 0) return toast('Type what you paid');
    const grade = w.grade && !/^raw$/i.test(w.grade) ? w.grade : 'Raw';
    S.cards.unshift({ id: 'A' + Date.now().toString(36).toUpperCase(), status: 'Held', player: w.player_name || `${w.set_name} #${w.card_number}`, line: w.set_name,
      desc: (w.variant && w.variant.toLowerCase() !== 'base' ? w.variant : 'Base') + (w.card_number ? ' #' + w.card_number : ''), serial: '', run: '', grade, stage: grade === 'Raw' ? 'Raw' : 'Graded', qty: 1, cost: p, ask: null,
      notes: `Bought via Price Watch ${new Date().toLocaleDateString('en-SG')}: ${m.url || ''}`, pw: w.id });
    S.pw.local[mid] = 'bought'; save(); closeSheet();
    pwSend({ cmd: 'bought', id: w.id, price_sgd: p, match_id: mid, url: m.url }, `bought ${pwLabel(w)} at ${sgd(p)}`); toast('Added to your collection'); };
}
function openPWCsv(){
  openSheet(`<h2>Import watches</h2><div class="hint" style="margin-top:0">CSV columns: <b>set, card_no, player, variant, grade, max_buy_sgd, include_shipping, active</b>. Rows without <b>active</b> are added turned off.</div>
  <input class="inp" id="pwcsvf" type="file" accept=".csv,.tsv,text/csv,text/plain" style="margin-top:8px"><textarea class="inp" id="pwcsvt" style="margin-top:8px;min-height:140px" placeholder="set,card_no,player,variant,grade,max_buy_sgd,include_shipping,active
Topps Merlin 25/26,24,,base,,3.00,true,false"></textarea><div id="pwcsvmsg"></div><button class="btn" id="pwcsvgo">Import</button>`);
  const go = text => {
    const rows = parseCSV(text); if (rows.length < 2) return toast('No rows found');
    const head = rows[0].map(x => fold(x).replace(/\s+/g, '_')), col = (r, ...ks) => { for (const k of ks){ const i = head.indexOf(k); if (i >= 0) return (r[i] || '').trim(); } return ''; };
    const yes = v => /^(true|yes|y|1|on)$/i.test(v);
    const out = [], bad = [];
    rows.slice(1).forEach((r, i) => { const w = { set_name: col(r, 'set', 'set_name'), card_number: col(r, 'card_no', 'card_number', 'card').replace(/^#/, ''), player_name: col(r, 'player', 'player_name'),
      variant: col(r, 'variant') || 'base', grade: col(r, 'grade') && !/^raw$/i.test(col(r, 'grade')) ? col(r, 'grade') : null, max_buy_sgd: money(col(r, 'max_buy_sgd', 'max')),
      include_shipping: col(r, 'include_shipping') ? yes(col(r, 'include_shipping')) : true, active: yes(col(r, 'active')), auctions: false };
      if (!w.max_buy_sgd || w.max_buy_sgd <= 0 || !w.set_name || !(w.card_number || w.player_name)) bad.push(i + 2); else out.push(w); });
    if (!out.length) return toast('No valid rows. Each needs a set, a card number and a max over S$0.');
    closeSheet(); if (bad.length) toast(`Skipped row${bad.length > 1 ? 's' : ''} ${bad.join(', ')} (missing set, card or max)`);
    pwSend({ cmd: 'add', watches: out }, `import ${out.length} watches`);
  };
  $('#pwcsvgo').onclick = () => { const fl = $('#pwcsvf').files[0]; if (fl){ const fr = new FileReader(); fr.onload = () => go(fr.result); fr.readAsText(fl); } else if ($('#pwcsvt').value.trim()) go($('#pwcsvt').value); else toast('Pick a CSV file or paste the text'); };
}
function bindWatch(a){
  a.querySelectorAll('[data-pwseg]').forEach(el => el.onclick = () => { view.pw = el.dataset.pwseg; render(); });
  a.querySelectorAll('[data-act=pwreload]').forEach(el => el.onclick = async () => { PW.demo = pwDemo() ? null : PW.demo; await loadPW(); render(); toast('Up to date'); });
  a.querySelectorAll('[data-act=pwdemo-check]').forEach(el => el.onclick = e => { e.preventDefault(); toast('Demo mode: the results shown come from saved sample listings'); });
  a.querySelectorAll('[data-act=pwdemo]').forEach(el => el.onclick = async () => { S.pw.demo = !S.pw.demo; save(true); PW.loaded = false; await loadPW(); view.pw = null; render(); });
  a.querySelectorAll('[data-act=pwclearpending]').forEach(el => el.onclick = () => { S.pw.pending = []; save(true); render(); });
  a.querySelectorAll('[data-act=pwadd]').forEach(el => el.onclick = openPWAdd);
  a.querySelectorAll('[data-act=pwcsv]').forEach(el => el.onclick = openPWCsv);
  a.querySelectorAll('[data-act=pwallon]').forEach(el => el.onclick = () => { const ids = pwWatches().filter(w => !w.closed_at && !w.active).map(w => w.id); pwSend({ cmd: 'activate', ids }, `turn on ${ids.length} watches`); });
  a.querySelectorAll('[data-pwedit]').forEach(el => el.onclick = () => openPWEdit(el.dataset.pwedit));
  a.querySelectorAll('[data-pwon]').forEach(el => el.onclick = () => pwSend({ cmd: 'activate', id: el.dataset.pwon }, `turn on ${el.dataset.pwon}`));
  a.querySelectorAll('[data-pwoff]').forEach(el => el.onclick = () => pwSend({ cmd: 'deactivate', id: el.dataset.pwoff }, `turn off ${el.dataset.pwoff}`));
  a.querySelectorAll('[data-pwmax]').forEach(el => el.onclick = () => openPWMax(el.dataset.pwmax));
  a.querySelectorAll('[data-pwpause]').forEach(el => el.onclick = () => pwSend({ cmd: 'pause', id: el.dataset.pwpause, days: 7 }, `pause ${el.dataset.pwpause} for 7 days`));
  a.querySelectorAll('[data-pwbought]').forEach(el => el.onclick = () => openPWBought(el.dataset.pwbought));
  a.querySelectorAll('[data-pwdismiss]').forEach(el => el.onclick = () => { S.pw.local[el.dataset.pwdismiss] = 'dismissed'; save(true); render(); });
  a.querySelectorAll('[data-pwopen]').forEach(el => el.addEventListener('click', () => { if (!pwLocal(el.dataset.pwopen)){ S.pw.local[el.dataset.pwopen] = 'seen'; save(true); setTimeout(render, 300); } }));
  const f = a.querySelector('#pwset'); if (f){ bindTogs(f); f.onsubmit = e => { e.preventDefault();
    const iv = +f.iv.value, fxh = Math.max(1, parseInt(f.fx.value) || 24), mk = [f.gb.checked && 'EBAY_GB', f.us.checked && 'EBAY_US'].filter(Boolean);
    if (!mk.length) return toast('Pick at least one eBay site');
    const fields = { interval_minutes: iv, quiet_hours: { start: f.qs.value || '23:00', end: f.qe.value || '08:00' }, fx_refresh_hours: fxh,
      sources: { ebay: { enabled: togOn(f, 'eb'), marketplaces: mk, fee_pct: money(f.fp.value) || 0, fee_flat_sgd: money(f.ff.value) || 0 }, carousell_manual: { enabled: togOn(f, 'ca') } },
      telegram: { enabled: togOn(f, 'tg') }, default_exclude_keywords: f.ex.value.split(',').map(x => x.trim()).filter(Boolean) };
    if (pwDemo()) return toast('Demo mode: settings are not saved');
    pwSend({ cmd: 'settings', fields }, 'settings'); }; }
}
loadPW().then(ch => { if (ch && (view.tab === 'watch' || view.tab === 'home')) render(); });
