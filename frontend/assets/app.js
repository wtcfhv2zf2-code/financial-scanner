import {
  fmt, scoreColor, heatColor, dirClass, sparkline, scoreBar, radialGauge, donut, donutPalette,
  pillarBars, factorList, formatRaw, confDots, ladder, volumeProfile,
  fearGreedDial, fgColor, sentimentBar, percentileBar, divergingBar,
  candleChart, indicatorPane, disposeCharts,
} from './charts.js';
import {
  setEvidence, getEvidence, setupChip, setupKeys, recordText, rsCell, setupsPanel, trackRecord,
  replayPanel, timeframesPanel, impliedPanel, regimeCard, ratesCard, riskPanel,
} from './insight.js';

/* ========================================================================== */
/* API                                                                        */
/* ========================================================================== */

const api = {
  async get(path) {
    const r = await fetch(path);
    if (r.status === 204) return null;
    if (!r.ok) throw new Error((await r.text().catch(() => '')) || `${r.status} ${r.statusText}`);
    return r.json();
  },
  async post(path, body) {
    const r = await fetch(path, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body ?? {}),
    });
    if (!r.ok) throw new Error((await r.text().catch(() => '')) || `${r.status} ${r.statusText}`);
    return r.json();
  },
};

const state = {
  view: 'scanner',
  scan: null,
  scanList: 'portfolio_adds',
  scanSort: { key: 'score', dir: -1 },
  setupFilter: null,
  portfolio: null,
  holdings: [],
  config: null,
  market: null,
  deepDive: null,
  drawerTicker: null,
};

/* ========================================================================== */
/* utilities                                                                  */
/* ========================================================================== */

const $ = sel => document.querySelector(sel);
const $$ = sel => Array.from(document.querySelectorAll(sel));

let toastTimer;
function toast(msg, isError = false) {
  const el = $('#toast');
  el.textContent = msg;
  el.classList.toggle('err', isError);
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), isError ? 6000 : 3200);
}

function progressHTML(job) {
  return `<div class="panel" style="margin-bottom:14px"><div class="progress-wrap">
    <div class="progress-phase">${fmt.esc(job.phase || 'working')}
      <span class="spinner" style="margin-left:6px;vertical-align:-2px"></span></div>
    <div class="progress-track"><div class="progress-fill" style="width:${job.pct || 0}%"></div></div>
    <div class="progress-detail">${fmt.esc(job.detail || '')} · ${(job.pct || 0).toFixed(0)}% · ${job.elapsed || 0}s</div>
    <button class="btn sm danger" style="margin-top:12px" data-cancel="${job.id}">Cancel</button>
  </div></div>`;
}

/** Polls a job to completion, streaming progress into `mount`. */
async function runJob(kind, path, body, mount, onDone) {
  const el = typeof mount === 'string' ? $(mount) : mount;
  let jobId;
  try {
    ({ job_id: jobId } = await api.post(path, body));
  } catch (e) {
    toast(`Could not start ${kind}: ${e.message}`, true);
    return;
  }
  el.innerHTML = progressHTML({ id: jobId, phase: 'queued', pct: 0 });
  el.querySelector('[data-cancel]')?.addEventListener('click', () => {
    api.post(`/api/jobs/${jobId}/cancel`).catch(() => {});
    toast('Cancelling…');
  });

  for (;;) {
    await new Promise(r => setTimeout(r, 900));
    let job;
    try {
      job = await api.get(`/api/jobs/${jobId}`);
    } catch (e) {
      el.innerHTML = '';
      toast(`Lost track of the ${kind} job: ${e.message}`, true);
      return;
    }
    if (job.status === 'running' || job.status === 'queued') {
      el.innerHTML = progressHTML(job);
      el.querySelector('[data-cancel]')?.addEventListener('click', () => {
        api.post(`/api/jobs/${jobId}/cancel`).catch(() => {});
      });
      continue;
    }
    el.innerHTML = '';
    if (job.status === 'done') {
      const result = await api.get(`/api/jobs/${jobId}/result`);
      onDone(result);
      return;
    }
    if (job.status === 'cancelled') { toast(`${kind} cancelled`); return; }
    toast(`${kind} failed: ${job.error || 'unknown error'}`, true);
    console.error(job.traceback || job.error);
    return;
  }
}

function statTile(label, value, meta, cls = '') {
  return `<div class="stat"><span class="label">${fmt.esc(label)}</span>
    <span class="value ${cls}">${value}</span>
    <span class="meta">${meta ?? ''}</span></div>`;
}

const ratingChip = r => `<span class="rating" data-r="${r?.slug || 'nodata'}">${fmt.esc(r?.label || 'NO DATA')}</span>`;

/* ========================================================================== */
/* routing                                                                    */
/* ========================================================================== */

function setView(name) {
  state.view = name;
  $$('#tabs button').forEach(b => b.classList.toggle('active', b.dataset.view === name));
  $$('.view').forEach(v => v.classList.toggle('active', v.id === `view-${name}`));
  if (name === 'market' && !state.market) loadMarket();
  if (name === 'settings') loadSettings();
  if (name === 'track') $('#trackBody').innerHTML = trackRecord();
  if (name === 'portfolio' && !state.holdings.length) renderHoldingRows();
}

$('#tabs').addEventListener('click', e => {
  const btn = e.target.closest('button[data-view]');
  if (btn) setView(btn.dataset.view);
});

$('#themeBtn').addEventListener('click', () => {
  const root = document.documentElement;
  const next = root.dataset.theme === 'dark' ? 'light' : 'dark';
  root.dataset.theme = next;
  localStorage.setItem('finscan-theme', next);
  // Charts bake in colours at construction time, so re-render whatever is open.
  if (state.drawerTicker) openDrawer(state.drawerTicker);
  if (state.view === 'deepdive' && state.deepDive) renderDeepDive(state.deepDive);
});

/* ========================================================================== */
/* SCANNER                                                                    */
/* ========================================================================== */

const SCAN_COLUMNS = [
  { key: 'ticker', label: 'Ticker', sortable: true },
  { key: 'score', label: 'Score', num: true, sortable: true },
  { key: 'rating', label: 'Rating', sortable: true },
  { key: 'rs', label: 'RS', num: true, sortable: true },
  { key: 'price', label: 'Price', num: true, sortable: true },
  { key: 'change_pct', label: 'Day', num: true, sortable: true },
  { key: 'spark', label: '60d', sortable: false },
  { key: 'risk_reward', label: 'R:R', num: true, sortable: true },
  { key: 'entry', label: 'Entry', num: true, sortable: false },
  { key: 'stop', label: 'Stop', num: true, sortable: false },
  { key: 'target', label: 'T2', num: true, sortable: false },
  { key: 'rsi', label: 'RSI', num: true, sortable: true },
  { key: 'atr_pct', label: 'ATR%', num: true, sortable: true },
  { key: 'buzz', label: 'Buzz', num: true, sortable: true },
  { key: 'sector', label: 'Sector', sortable: true },
];

const SETUP_COLUMNS = [
  { key: 'ticker', label: 'Ticker', sortable: true },
  { key: 'rs', label: 'RS', num: true, sortable: true },
  { key: 'setups', label: 'Setups', sortable: false },
  { key: 'price', label: 'Price', num: true, sortable: true },
  { key: 'change_pct', label: 'Day', num: true, sortable: true },
  { key: 'month', label: '1 month', num: true, sortable: true },
  { key: 'spark', label: '60d', sortable: false },
  { key: 'from_high', label: 'From high', num: true, sortable: true },
  { key: 'template_met', label: 'Template', num: true, sortable: true },
  { key: 'rsi', label: 'RSI', num: true, sortable: true },
  { key: 'atr_pct', label: 'ATR%', num: true, sortable: true },
  { key: 'sector', label: 'Sector', sortable: true },
];

function setupRow(r) {
  return `<tr data-ticker="${r.ticker}">
    <td><div class="tk">${r.ticker}</div><div class="nm">${fmt.esc(r.name || '')}</div></td>
    <td class="num-col">${rsCell(r.rs)}</td>
    <td style="white-space:nowrap">${r.setups.map(k => setupChip(k)).join('')}</td>
    <td class="num-col num">${fmt.money(r.price)}</td>
    <td class="num-col num ${dirClass(r.change_pct)}">${fmt.pct(r.change_pct)}</td>
    <td class="num-col num ${dirClass(r.month)}">${fmt.pct(r.month)}</td>
    <td>${sparkline(r.sparkline, { w: 68, h: 22 })}</td>
    <td class="num-col num dim">${fmt.pct(r.from_high)}</td>
    <td class="num-col num dim">${r.template_met}/${r.template_of}</td>
    <td class="num-col num">${r.rsi ? r.rsi.toFixed(0) : '—'}</td>
    <td class="num-col num dim">${r.atr_pct ? r.atr_pct.toFixed(1) : '—'}</td>
    <td class="dim" style="font-size:11.5px">${fmt.esc(r.sector || '—')}</td></tr>`;
}

/** One chip per setup with today's count; picking one shows how it has done. */
function renderSetupFilter(show) {
  const box = $('#setupFilter');
  box.hidden = !show;
  if (!show) return;
  const pick = state.setupFilter;
  box.innerHTML = setupKeys().map(k => setupChip(k, {
    active: k === pick, count: state.scan.setup_counts?.[k] ?? 0, button: true })).join('') +
    `<div class="faint">${pick
      ? `${fmt.esc(getEvidence().definitions[pick].rule)} <strong>${fmt.esc(recordText(pick))}.</strong>`
      : 'Pick a setup to filter. These describe the chart; in testing they did not predict returns. See Track Record.'}</div>`;
  $$('#setupFilter [data-setup]').forEach(b => b.addEventListener('click', () => {
    state.setupFilter = state.setupFilter === b.dataset.setup ? null : b.dataset.setup;
    renderScanTable();
  }));
}

function sortRows(rows, { key, dir }) {
  const get = r => {
    switch (key) {
      case 'rating': return r.score ?? -1;
      case 'ticker': return r.ticker;
      case 'sector': return r.sector || '';
      default: return r[key] ?? -Infinity;
    }
  };
  return [...rows].sort((a, b) => {
    const av = get(a), bv = get(b);
    if (typeof av === 'string' || typeof bv === 'string') {
      return String(av).localeCompare(String(bv)) * dir;
    }
    return (av - bv) * dir;
  });
}

function renderScan(result) {
  state.scan = result;
  const s = result;
  $('#scanMeta').innerHTML =
    `Ran ${fmt.date(s.as_of)} · ${s.universe_size} in universe → ${s.passed_liquidity} liquid →
     ${s.prescreened} prescreened → <strong>${s.analyzed} fully analyzed</strong> · ${s.elapsed_sec}s`;

  const tone = s.market?.tone || {};
  $('#scanStats').innerHTML = [
    statTile('Portfolio Adds', s.portfolio_adds.length,
      `R:R ≥ ${s.min_risk_reward} · position horizon`),
    statTile('Swing Trades', s.swing_trades.length, 'days to weeks · technical-weighted'),
    statTile('News Tone', tone.score_0_100 != null ? `${tone.score_0_100.toFixed(0)}` : '—',
      `${tone.positive || 0} positive / ${tone.negative || 0} negative of ${tone.articles || 0}`,
      tone.score_0_100 >= 55 ? 'pos' : tone.score_0_100 <= 45 ? 'neg' : ''),
    s.breadth?.above_200 != null
      ? statTile('Above 200-day', `${Math.round(s.breadth.above_200)}%`,
        `of ${s.breadth.names} stocks · ${s.breadth.new_highs} new highs, ${s.breadth.new_lows} new lows`)
      : statTile('Feeds Live', `${s.market?.feeds_ok ?? 0}/${s.market?.feeds_total ?? 0}`,
        `${s.market?.top_mentions?.length || 0} tickers mentioned`),
  ].join('');

  renderScanTable();
}

function renderScanTable() {
  const s = state.scan;
  if (!s) return;
  const board = state.scanList === 'setups_board';
  const columns = board ? SETUP_COLUMNS : SCAN_COLUMNS;
  const pick = board ? state.setupFilter : null;
  // Score is not a column on the setups list, so fall back to strength there.
  const sort = columns.some(c => c.key === state.scanSort.key) ? state.scanSort : { key: 'rs', dir: -1 };
  const rows = sortRows((s[state.scanList] || []).filter(r => !pick || r.setups.includes(pick)), sort);
  renderSetupFilter(board && !!s.setups_board && !!getEvidence());
  const titles = {
    portfolio_adds: 'Portfolio Adds', swing_trades: 'Swing Trades',
    held_back: 'Held Back', all_ranked: 'All Ranked', setups_board: 'Setups',
  };
  const subs = {
    portfolio_adds: `Weeks to months · score ≥ ${s.min_add_score ?? 56} and R:R ≥ ${s.min_risk_reward}`,
    swing_trades: `Days to weeks · technical-weighted · R:R ≥ ${s.min_risk_reward}`,
    held_back: `Scored well but blocked by the R:R gate — entry is too extended relative to the stop`,
    all_ranked: 'Every fully analyzed name, unfiltered',
    setups_board: 'Every liquid stock with a recognised setup today, strongest first',
  };
  $('#scanListTitle').textContent = titles[state.scanList];
  $('#scanListSub').textContent = `${rows.length} names · ${subs[state.scanList]}`;

  if (board && !s.setups_board) {
    $('#scanTableWrap').innerHTML = `<div class="empty"><h3>Not in this scan</h3>
      <p>This scan was saved before setups were added. Run a new scan to see them.</p></div>`;
    return;
  }
  if (!rows.length) {
    $('#scanTableWrap').innerHTML =
      `<div class="empty"><h3>Nothing qualified</h3>
        <p>${board ? 'No stock shows this setup today.'
    : 'No name cleared the score and risk:reward gates in this list.'}</p></div>`;
    return;
  }

  const head = columns.map(c => {
    const sorted = sort.key === c.key;
    return `<th class="${c.num ? 'num-col' : ''} ${sorted ? 'sorted' : ''}"
      ${c.sortable ? `data-sort="${c.key}"` : ''}>${c.label}${
      sorted ? (sort.dir === -1 ? ' ↓' : ' ↑') : ''}</th>`;
  }).join('');

  const body = board ? rows.map(setupRow).join('') : rows.map(r => {
    const plan = r.plan || {};
    const e1 = plan.entries?.[1]?.price ?? plan.entries?.[0]?.price;
    const t2 = plan.targets?.[1]?.price;
    return `<tr data-ticker="${r.ticker}">
      <td><div class="tk">${r.ticker}</div><div class="nm">${fmt.esc(r.name || '')}</div></td>
      <td class="num-col">${scoreBar(r.score)}</td>
      <td class="rating-cell">${ratingChip(r.rating)} ${confDots(r.confidence?.level)}${
        (r.coverage ?? 1) < 0.7 ? `<span class="pill warn" style="font-size:9.5px;margin-left:4px"
          title="Scored on partial data — the composite is shrunk toward neutral">${
          Math.round((r.coverage ?? 0) * 100)}% data</span>` : ''}${
        r.setups?.length ? `<div style="margin-top:4px">${r.setups.map(k => setupChip(k)).join('')}</div>` : ''}</td>
      <td class="num-col">${rsCell(r.rs)}</td>
      <td class="num-col num">${fmt.money(r.price)}</td>
      <td class="num-col num ${dirClass(r.change_pct)}">${fmt.pct(r.change_pct)}</td>
      <td>${sparkline(r.sparkline, { w: 68, h: 22 })}</td>
      <td class="num-col num" style="color:${(r.risk_reward || 0) >= 2 ? 'var(--up)' : 'var(--text-dim)'}">
        ${r.risk_reward ? r.risk_reward.toFixed(1) : '—'}</td>
      <td class="num-col num dim">${fmt.num(e1)}</td>
      <td class="num-col num neg">${fmt.num(plan.stop?.price)}</td>
      <td class="num-col num pos">${fmt.num(t2)}</td>
      <td class="num-col num">${r.rsi ? r.rsi.toFixed(0) : '—'}</td>
      <td class="num-col num dim">${r.atr_pct ? r.atr_pct.toFixed(1) : '—'}</td>
      <td class="num-col num ${r.buzz > 0 ? 'accent' : 'dim'}"
        style="${r.buzz > 0 ? 'color:var(--accent)' : ''}">${r.buzz || '—'}</td>
      <td class="dim" style="font-size:11.5px">${fmt.esc(r.sector || '—')}</td>
    </tr>`;
  }).join('');

  $('#scanTableWrap').innerHTML =
    `<table class="tbl"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;

  $$('#scanTableWrap th[data-sort]').forEach(th => th.addEventListener('click', () => {
    const key = th.dataset.sort;
    state.scanSort = sort.key === key
      ? { key, dir: -sort.dir }
      : { key, dir: key === 'ticker' || key === 'sector' ? 1 : -1 };
    renderScanTable();
  }));
  $$('#scanTableWrap tbody tr').forEach(tr => tr.addEventListener('click', () => {
    $$('#scanTableWrap tbody tr').forEach(x => x.classList.remove('selected'));
    tr.classList.add('selected');
    openDrawer(tr.dataset.ticker);
  }));
}

$('#scanListToggle').addEventListener('click', e => {
  const btn = e.target.closest('button[data-list]');
  if (!btn) return;
  $$('#scanListToggle button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  state.scanList = btn.dataset.list;
  renderScanTable();
});

$('#runScan').addEventListener('click', () => {
  $('#runScan').disabled = true;
  runJob('scan', '/api/scan', {}, '#scanProgress', result => {
    $('#runScan').disabled = false;
    if (result?.cancelled) return;
    renderScan(result);
    toast(`Scan complete — ${result.analyzed} names analyzed in ${result.elapsed_sec}s`);
  }).finally(() => { $('#runScan').disabled = false; });
});

/* ========================================================================== */
/* DRILL-DOWN DRAWER                                                          */
/* ========================================================================== */

function closeDrawer() {
  $('#drawer').classList.remove('open');
  $('#scrim').classList.remove('open');
  disposeCharts($('#drawerBody'));
  state.drawerTicker = null;
}
$('#drawerClose').addEventListener('click', closeDrawer);
$('#scrim').addEventListener('click', closeDrawer);
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeDrawer(); });
$('#drawerDeepDive').addEventListener('click', () => {
  if (!state.drawerTicker) return;
  $('#ddInput').value = state.drawerTicker;
  closeDrawer();
  setView('deepdive');
  $('#runDeepDive').click();
});

async function openDrawer(ticker) {
  state.drawerTicker = ticker;
  $('#drawer').classList.add('open');
  $('#scrim').classList.add('open');
  $('#drawerTitle').innerHTML = `<div class="row"><span class="tk num"
    style="font-size:17px;font-weight:700">${ticker}</span>
    <span class="spinner"></span></div>`;
  $('#drawerBody').innerHTML = '<div class="empty"><span class="spinner"></span><p style="margin-top:12px">Pulling every source…</p></div>';

  let rep;
  try {
    rep = await api.get(`/api/ticker/${ticker}?depth=full`);
  } catch (e) {
    $('#drawerBody').innerHTML = `<div class="empty"><h3>Could not analyze ${ticker}</h3>
      <p>${fmt.esc(e.message)}</p></div>`;
    return;
  }
  if (state.drawerTicker !== ticker) return;   // user moved on while we fetched
  renderReport(rep, $('#drawerBody'), $('#drawerTitle'));
}

/** Shared renderer for the drawer and the deep-dive view. */
function renderReport(rep, bodyEl, titleEl) {
  const prof = rep.profile || {};
  const pos = rep.scores?.position || {};
  const swing = rep.scores?.swing || {};
  const planPos = rep.plans?.position;
  const planSwing = rep.plans?.swing;
  const ind = rep.indicators || {};
  const ret = ind.returns || {};
  const chartId = `chart-${rep.ticker}-${Math.random().toString(36).slice(2, 7)}`;

  if (titleEl) {
    titleEl.innerHTML = `<div class="row" style="min-width:0">
      <span class="num" style="font-size:17px;font-weight:700">${rep.ticker}</span>
      <span class="dim" style="font-size:12.5px;overflow:hidden;text-overflow:ellipsis;
        white-space:nowrap">${fmt.esc(prof.shortName || '')}</span>
      <span class="num" style="font-size:15px;font-weight:650">${fmt.money(rep.price)}</span>
      <span class="num ${dirClass(ret['1d'])}" style="font-size:12.5px">${fmt.pct(ret['1d'])}</span>
      ${ratingChip(pos.rating)}
    </div>`;
  }

  bodyEl.innerHTML = `
    <!-- headline scores -->
    <div class="grid" style="grid-template-columns:auto 1fr auto;gap:16px;align-items:center;
      background:var(--bg-panel);border:1px solid var(--border);border-radius:var(--radius);
      padding:14px 16px;margin-bottom:14px">
      <div style="text-align:center">
        ${radialGauge(pos.score, 'Composite', { size: 118 })}
        <div style="margin-top:4px">${ratingChip(pos.rating)}</div>
      </div>
      <div>
        <div class="sec-title">Pillars · position horizon</div>
        ${pillarBars(pos.pillar_scores, pos.weights)}
        <div class="row" style="margin-top:10px;gap:14px;font-size:11.5px" class="dim">
          <span class="dim">Confidence ${confDots(pos.confidence?.level)}
            <strong style="color:var(--text)">${fmt.esc(pos.confidence?.label || '—')}</strong></span>
          <span class="dim">Coverage <strong style="color:${
            (pos.effective_coverage ?? 1) < 0.7 ? 'var(--warn)' : 'var(--text)'}">${
            pos.effective_coverage != null ? Math.round(pos.effective_coverage * 100) + '%' : '—'}</strong></span>
          ${pos.raw_score != null && Math.abs(pos.raw_score - pos.score) >= 1
            ? `<span class="dim" title="Shrunk toward neutral because part of the model had no data">
                Raw <strong style="color:var(--text)">${pos.raw_score}</strong> → ${pos.score}</span>` : ''}
          ${pos.missing_pillars?.length
            ? `<span class="pill warn" style="font-size:10px">no ${
                pos.missing_pillars.join(', ')} data</span>` : ''}
          <span class="dim">Pillar spread <strong style="color:var(--text)">${pos.spread ?? '—'}</strong></span>
        </div>
      </div>
      <div style="text-align:center;border-left:1px solid var(--border);padding-left:16px">
        <div class="sec-title">Swing</div>
        ${radialGauge(swing.score, 'Swing', { size: 88, thickness: 7 })}
        <div style="margin-top:2px">${ratingChip(swing.rating)}</div>
      </div>
    </div>

    <!-- chart -->
    <div class="panel" style="margin-bottom:14px">
      <div class="panel-head">
        <h3>Price &amp; trade plan</h3>
        <span class="sub">${fmt.esc(ind.trend?.label || '')} · ADX ${
          ind.adx ? ind.adx.toFixed(0) : '—'} · RSI ${ind.rsi ? ind.rsi.toFixed(0) : '—'}</span>
        <span class="spacer"></span>
        <div class="row" style="gap:4px" id="ovl-${chartId}">
          <button class="btn sm" data-ovl="sma20">MA20</button>
          <button class="btn sm active" data-ovl="sma50">MA50</button>
          <button class="btn sm active" data-ovl="sma200">MA200</button>
          <button class="btn sm" data-ovl="bb">Bands</button>
          <button class="btn sm active" data-ovl="levels">S/R</button>
          ${rep.insight?.avwap?.lines ? `<button class="btn sm" data-ovl="avwap"
            title="Average price paid since the start of the year, the 52-week low and the 52-week high">AVWAP</button>` : ''}
          ${rep.insight?.events?.length ? '<button class="btn sm active" data-ovl="events">Events</button>' : ''}
        </div>
      </div>
      <div id="${chartId}" style="height:340px"></div>
      <div class="row" style="gap:0;border-top:1px solid var(--border)">
        <div id="${chartId}-rsi" style="height:96px;flex:1"></div>
        <div id="${chartId}-macd" style="height:96px;flex:1;border-left:1px solid var(--border)"></div>
      </div>
      ${rep.insight?.events?.length ? `<div class="event-key">${[
        ['BO', 'breakout'], ['BD', 'breakdown'], ['V+', 'heavy buying'], ['V-', 'heavy selling'],
        ['GC', '50-day crosses above 200-day'], ['DC', '50-day crosses below 200-day'],
      ].filter(([t]) => rep.insight.events.some(e => e.tag === t))
        .map(([t, d]) => `<span><b>${t}</b>${d}</span>`).join('')}</div>` : ''}
    </div>

    <!-- plans -->
    <div class="grid g2" style="margin-bottom:14px">
      ${planCard('Position plan · weeks to months', planPos, rep.price)}
      ${planCard('Swing plan · days to weeks', planSwing, rep.price)}
    </div>

    ${rep.insight ? `<div class="grid g2" style="margin-bottom:14px;align-items:start">
      <div class="grid">${replayPanel(rep.insight.replay)}${impliedPanel(rep.insight.implied)}</div>
      <div class="grid">${setupsPanel(rep.insight.setups)}${
        timeframesPanel(rep.insight.timeframes, rep.insight.avwap)}</div>
    </div>` : ''}

    <!-- pattern analyser -->
    ${patternsPanel(rep)}

    <!-- catalysts / risks -->
    <div class="grid g2" style="margin-bottom:14px">
      <div class="panel"><div class="panel-head"><h3 style="color:var(--up)">Top catalysts</h3></div>
        <div class="panel-body">${bulletList(rep.catalysts, 'up')}</div></div>
      <div class="panel"><div class="panel-head"><h3 style="color:var(--down)">Top risks</h3></div>
        <div class="panel-body">${bulletList(rep.risks, 'down')}</div></div>
    </div>

    <!-- factor breakdown -->
    <div class="grid g3" style="margin-bottom:14px">
      ${['fundamental', 'technical', 'sentiment'].map(k => {
        const pil = rep.pillars?.[k];
        return `<div class="panel"><div class="panel-head">
          <h3 style="text-transform:capitalize">${k}</h3>
          <span class="spacer"></span>
          <span class="num" style="color:${scoreColor(pil?.score)};font-weight:650">${
            pil?.score?.toFixed(1) ?? '—'}</span></div>
          <div class="panel-body">${factorList(pil)}
          <div class="faint" style="font-size:10.5px;margin-top:8px">${
            pil?.factors_available ?? 0}/${pil?.factors_total ?? 0} factors had data</div></div></div>`;
      }).join('')}
    </div>

    <!-- key stats + levels + volume profile -->
    <div class="grid" style="grid-template-columns:1fr 1fr 200px;margin-bottom:14px">
      <div class="panel"><div class="panel-head"><h3>Key statistics</h3></div>
        <div class="panel-body">${keyStats(prof, ind, rep)}</div></div>
      <div class="panel"><div class="panel-head"><h3>Support &amp; resistance</h3>
        <span class="sub">strength = agreeing methods</span></div>
        <div class="panel-body">${levelsTable(rep.levels, rep.price)}</div></div>
      <div class="panel"><div class="panel-head"><h3>Volume profile</h3></div>
        <div class="panel-body" style="display:grid;place-items:center">
          ${volumeProfile(rep.levels?.volume_profile, { w: 168, h: 200 })}
          <div class="faint" style="font-size:10.5px;margin-top:6px;text-align:center">
            POC ${fmt.num(rep.levels?.volume_profile?.poc)}<br>
            VA ${fmt.num(rep.levels?.volume_profile?.value_area_low)}–${
              fmt.num(rep.levels?.volume_profile?.value_area_high)}</div></div></div>
    </div>

    <!-- analysts / insiders / options -->
    <div class="grid g3" style="margin-bottom:14px">
      ${analystCard(rep.analysts, rep.price)}
      ${insiderCard(rep.insiders, rep.institutions)}
      ${flowCard(rep.options, rep.stocktwits, rep.social, rep.earnings, rep.insight?.option_levels)}
    </div>

    <!-- peers -->
    ${rep.peers?.length ? `<div class="panel" style="margin-bottom:14px">
      <div class="panel-head"><h3>Sector peers</h3>
        <span class="sub">${fmt.esc(prof.sector || '')} · nearest by market cap</span></div>
      <div class="panel-body" style="padding:0"><table class="tbl">
        <thead><tr><th>Ticker</th><th class="num-col">Mkt cap</th><th class="num-col">P/E</th>
          <th class="num-col">P/S</th><th class="num-col">Margin</th><th class="num-col">Rev growth</th></tr></thead>
        <tbody>${rep.peers.map(p => `<tr data-peer="${p.ticker}">
          <td><span class="tk">${p.ticker}</span> <span class="nm">${fmt.esc(p.name || '')}</span></td>
          <td class="num-col num">${fmt.cap(p.market_cap)}</td>
          <td class="num-col num">${p.pe ? p.pe.toFixed(1) : '—'}</td>
          <td class="num-col num">${p.ps ? p.ps.toFixed(1) : '—'}</td>
          <td class="num-col num">${p.margin ? (p.margin * 100).toFixed(1) + '%' : '—'}</td>
          <td class="num-col num ${dirClass(p.growth)}">${p.growth ? fmt.pct(p.growth * 100) : '—'}</td>
        </tr>`).join('')}</tbody></table></div></div>` : ''}

    <!-- news + filings -->
    <div class="grid g2">
      <div class="panel"><div class="panel-head"><h3>Recent headlines</h3>
        <span class="spacer"></span><span class="sub">tone ${
          rep.news?.score_0_100 != null ? rep.news.score_0_100.toFixed(0) : '—'}/100</span></div>
        <div class="panel-body">${newsList(rep.headlines)}</div></div>
      <div class="panel"><div class="panel-head"><h3>SEC filings</h3>
        <span class="sub">EDGAR</span></div>
        <div class="panel-body">${filingList(rep.filings)}</div></div>
    </div>`;

  // charts must be built after the markup lands
  const overlays = { sma50: true, sma200: true, levels: true, plan: true, events: true };
  const draw = () => candleChart(document.getElementById(chartId), {
    bars: rep.bars, indicators: ind, levels: rep.levels, plan: planPos, overlays,
    avwap: rep.insight?.avwap, events: rep.insight?.events,
  });
  requestAnimationFrame(() => {
    draw();
    indicatorPane(document.getElementById(`${chartId}-rsi`), ind, 'rsi');
    indicatorPane(document.getElementById(`${chartId}-macd`), ind, 'macd');
  });

  const ovlBar = document.getElementById(`ovl-${chartId}`);
  ovlBar?.addEventListener('click', e => {
    const b = e.target.closest('button[data-ovl]');
    if (!b) return;
    const k = b.dataset.ovl;
    if (k === 'bb') { overlays.bb_upper = !overlays.bb_upper; overlays.bb_lower = overlays.bb_upper; }
    else overlays[k] = !overlays[k];
    b.classList.toggle('active');
    b.style.borderColor = b.classList.contains('active') ? 'var(--accent)' : '';
    draw();
  });
  $$(`#${CSS.escape(chartId)} ~ * [data-peer], [data-peer]`).forEach(tr =>
    tr.addEventListener('click', () => openDrawer(tr.dataset.peer)));
}

/* ========================================================================== */
/* Pattern analyser                                                           */
/* ========================================================================== */

const PATTERN_STATUS = {
  'forming':     { cls: 'accent', label: 'Forming' },
  'broken out':  { cls: 'up',     label: 'Broken out' },
  'target met':  { cls: 'muted',  label: 'Target met' },
  'failed':      { cls: 'warn',   label: 'Failed' },
  'confirmed':   { cls: 'up',     label: 'Confirmed' },
  'just formed': { cls: 'accent', label: 'Just formed' },
};

function statusPill(status, direction) {
  const meta = PATTERN_STATUS[status] || { cls: 'muted', label: status || '—' };
  // A confirmed bearish break should read red, not green.
  let cls = meta.cls;
  if ((status === 'broken out' || status === 'confirmed') && direction === 'bearish') cls = 'down';
  return `<span class="pill ${cls}" style="font-size:9.5px">${fmt.esc(meta.label)}</span>`;
}

function confMeter(conf) {
  const c = conf >= 75 ? 'var(--up)' : conf >= 55 ? 'var(--accent)' : 'var(--text-faint)';
  return `<div class="pat-conf" title="Detection confidence ${conf}/100">
    <div class="pat-conf-track"><div class="pat-conf-fill" style="width:${conf}%;background:${c}"></div></div>
    <span class="num" style="font-size:10px;color:${c}">${conf}</span></div>`;
}

/** Multi-week formations: neckline, trigger, measured move, invalidation. */
function chartPatternRows(list, price) {
  if (!list || !list.length) {
    return `<div class="faint" style="padding:10px 0;font-size:11.5px">
      No active chart formation in the last 12 months.</div>`;
  }
  return list.map(p => {
    const L = p.levels || {};
    const dir = p.direction === 'bullish' ? 'up' : 'down';
    const arrow = p.direction === 'bullish' ? '▲' : '▼';
    const away = (L.trigger && price) ? ((L.trigger / price - 1) * 100) : null;
    const pts = (p.points || []).map(pt =>
      `<span class="pat-pt"><span class="dim">${fmt.esc(pt.role)}</span> ${fmt.num(pt.price)}</span>`).join('');
    return `<div class="pat-row">
      <div class="pat-head">
        <span class="${dir}" style="font-size:10px">${arrow}</span>
        <strong>${fmt.esc(p.name)}</strong>
        ${statusPill(p.status, p.direction)}
        <span class="spacer"></span>
        ${confMeter(p.confidence)}
      </div>
      <div class="pat-levels">
        <div><span class="dim">Trigger</span><span class="num">${fmt.num(L.trigger)}</span>
          ${away !== null ? `<span class="faint" style="font-size:10px"> (${fmt.pct(away)})</span>` : ''}</div>
        <div><span class="dim">Target</span><span class="num ${dir}">${fmt.num(L.target)}</span></div>
        <div><span class="dim">Invalid ${p.direction === 'bullish' ? 'below' : 'above'}</span><span class="num">${fmt.num(L.invalidation)}</span></div>
      </div>
      ${pts ? `<div class="pat-points">${pts}</div>` : ''}
      <div class="pat-note">${fmt.esc(p.note || p.description || '')}</div>
    </div>`;
  }).join('');
}

/** One-to-three bar timing signals, newest first. */
function candlePatternRows(list) {
  if (!list || !list.length) {
    return `<div class="faint" style="padding:10px 0;font-size:11.5px">
      No candlestick reversal signals in the last 70 sessions.</div>`;
  }
  return list.map(p => {
    const dir = p.direction === 'bullish' ? 'up' : 'down';
    const arrow = p.direction === 'bullish' ? '▲' : '▼';
    const ago = p.bars_ago === 0 ? 'today' : `${p.bars_ago}d ago`;
    const vol = p.volume_ratio;
    return `<div class="pat-candle" title="${fmt.esc(p.description || '')}">
      <span class="${dir}" style="font-size:9px;width:10px">${arrow}</span>
      <div style="min-width:0;flex:1">
        <div class="pat-candle-name">${fmt.esc(p.name)}</div>
        <div class="pat-note" style="margin:1px 0 0">${fmt.esc(p.note || '')}</div>
      </div>
      <div style="text-align:right;flex-shrink:0">
        <div class="faint" style="font-size:10px">${p.date} · ${ago}</div>
        ${vol ? `<div class="faint" style="font-size:9.5px">vol ${vol.toFixed(1)}×</div>` : ''}
      </div>
      ${confMeter(p.confidence)}
    </div>`;
  }).join('');
}

function patternsPanel(rep) {
  const pat = rep.patterns;
  if (!pat || !pat.ok) {
    return `<div class="panel" style="margin-bottom:14px">
      <div class="panel-head"><h3>Pattern analyser</h3></div>
      <div class="panel-body faint" style="font-size:11.5px">
        ${fmt.esc(pat?.reason || 'Not enough price history to detect patterns.')}</div></div>`;
  }
  const b = pat.bias || {};
  const score = b.score || 0;
  const tone = score >= 12 ? 'up' : score <= -12 ? 'down' : 'muted';
  const col = score >= 12 ? 'var(--up)' : score <= -12 ? 'var(--down)' : 'var(--text-dim)';
  // Bias meter: centre is neutral, the bar grows toward the dominant side.
  const half = Math.min(Math.abs(score), 100) / 2;
  const left = score >= 0 ? 50 : 50 - half;

  return `<div class="panel" style="margin-bottom:14px">
    <div class="panel-head">
      <h3>Pattern analyser</h3>
      <span class="sub">${pat.counts?.chart || 0} formations · ${pat.counts?.candlestick || 0} candlestick signals</span>
      <span class="spacer"></span>
      <span class="pill ${tone}">${fmt.esc(b.label || '—')} ${score > 0 ? '+' : ''}${score}</span>
    </div>
    <div class="panel-body">
      <div class="pat-bias">
        <div class="pat-bias-track">
          <div class="pat-bias-mid"></div>
          <div class="pat-bias-fill" style="left:${left}%;width:${half}%;background:${col}"></div>
        </div>
        <div class="row" style="justify-content:space-between;margin-top:3px">
          <span class="faint" style="font-size:10px">Bearish</span>
          <span class="faint" style="font-size:10px">
            ${fmt.esc(pat.summary || '')}${b.conviction < 0.5
              ? ` · thin evidence (${(b.conviction * 100).toFixed(0)}% conviction)` : ''}</span>
          <span class="faint" style="font-size:10px">Bullish</span>
        </div>
      </div>
      <div class="pat-grid">
        <div>
          <div class="pat-section">Chart formations
            <span class="faint">· ${(pat.chart || []).length || 'none'} active</span></div>
          ${chartPatternRows(pat.chart, rep.price)}
        </div>
        <div class="pat-col-candles">
          <div class="pat-section">Candlestick signals
            <span class="faint">· ${(pat.candlestick || []).length || 'none'} in 70 sessions</span></div>
          ${candlePatternRows(pat.candlestick)}
        </div>
      </div>
    </div></div>`;
}

function planCard(title, plan, price) {
  if (!plan) return '';
  const rr = plan.risk_reward;
  const rrColor = (rr || 0) >= 2 ? 'var(--up)' : (rr || 0) >= 1 ? 'var(--warn)' : 'var(--down)';
  return `<div class="panel"><div class="panel-head"><h3>${title}</h3>
    <span class="spacer"></span>
    <span class="pill" style="color:${rrColor};border-color:${rrColor}">
      R:R ${rr ? rr.toFixed(2) : '—'}</span></div>
    <div class="panel-body" style="padding:8px">
      ${ladder(plan, price)}
      <div class="row wrap" style="gap:14px;margin-top:10px;padding:0 10px;font-size:11.5px">
        <span class="dim">Risk/share <strong class="num" style="color:var(--text)">${
          fmt.money(plan.risk_per_share)}</strong></span>
        <span class="dim">ATR <strong class="num" style="color:var(--text)">${
          fmt.num(plan.atr)} (${plan.atr_pct}%)</strong></span>
        <span class="dim">Size @1% of 100k <strong class="num" style="color:var(--text)">${
          plan.shares_per_1pct_risk_100k} sh</strong></span>
        <span class="dim">Blended R:R <strong class="num" style="color:var(--text)">${
          plan.risk_reward_blended ?? '—'}</strong></span>
      </div></div></div>`;
}

function bulletList(items, tone) {
  if (!items?.length) return '<div class="faint" style="font-size:12px">Nothing stands out.</div>';
  const c = tone === 'up' ? 'var(--up)' : 'var(--down)';
  return `<div style="display:flex;flex-direction:column;gap:8px">${items.map(i => `
    <div class="row" style="align-items:flex-start;gap:8px">
      <span style="color:${c};font-size:15px;line-height:1;margin-top:1px">•</span>
      <div style="min-width:0">
        <div style="font-size:12.5px;font-weight:550">${fmt.esc(i.label)}
          <span class="num" style="color:${c};margin-left:5px">${formatRaw(i.raw, i.fmt)}</span></div>
        <div class="faint" style="font-size:11px">${fmt.esc(i.note || '')}</div>
      </div></div>`).join('')}</div>`;
}

function keyStats(prof, ind, rep) {
  const ret = ind.returns || {};
  const rows = [
    ['Market cap', fmt.cap(prof.marketCap)],
    ['P/E (trailing)', prof.trailingPE ? prof.trailingPE.toFixed(1) : '—'],
    ['P/E (forward)', prof.forwardPE ? prof.forwardPE.toFixed(1) : '—'],
    ['P/S', prof.priceToSalesTrailing12Months ? prof.priceToSalesTrailing12Months.toFixed(1) : '—'],
    ['EV/EBITDA', prof.enterpriseToEbitda ? prof.enterpriseToEbitda.toFixed(1) : '—'],
    ['Revenue growth', prof.revenueGrowth ? fmt.pct(prof.revenueGrowth * 100) : '—'],
    ['Gross margin', prof.grossMargins ? (prof.grossMargins * 100).toFixed(1) + '%' : '—'],
    ['Operating margin', prof.operatingMargins ? (prof.operatingMargins * 100).toFixed(1) + '%' : '—'],
    ['ROE', prof.returnOnEquity ? (prof.returnOnEquity * 100).toFixed(1) + '%' : '—'],
    ['Debt/equity', prof.debtToEquity ? prof.debtToEquity.toFixed(0) : '—'],
    ['Free cash flow', fmt.cap(prof.freeCashflow)],
    ['Dividend yield', prof.dividendYield ? prof.dividendYield.toFixed(2) + '%' : '—'],
    ['Beta', prof.beta ? prof.beta.toFixed(2) : '—'],
    ['Short % float', prof.shortPercentOfFloat ? (prof.shortPercentOfFloat * 100).toFixed(1) + '%' : '—'],
    ['52w range pos', ind.range_position ? ind.range_position.toFixed(0) + '%' : '—'],
    ['1m / 3m / 1y', `${fmt.pct(ret['1m'], 0)} · ${fmt.pct(ret['3m'], 0)} · ${fmt.pct(ret['1y'], 0)}`],
  ];
  return `<div class="factors">${rows.map(([k, v]) => `
    <div class="row" style="justify-content:space-between;font-size:12px;padding:2px 0">
      <span class="dim">${k}</span><span class="num">${v}</span></div>`).join('')}</div>`;
}

function levelsTable(levels, price) {
  const res = (levels?.resistances || []).slice(0, 4).reverse();
  const sup = (levels?.supports || []).slice(0, 4);
  const row = (z, kind) => `<div class="row" style="justify-content:space-between;font-size:12px;
    padding:3px 0;border-bottom:1px solid var(--border-soft)">
    <span class="num" style="color:${kind === 'r' ? 'var(--down)' : 'var(--up)'};width:64px">
      ${fmt.num(z.price)}</span>
    <span class="faint" style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;
      font-size:11px">${fmt.esc(z.labels?.[0] || '')}</span>
    <span class="pill" style="font-size:10px">${z.strength}×</span>
    <span class="num dim" style="width:52px;text-align:right;font-size:11px">${fmt.pct(z.distance_pct)}</span>
  </div>`;
  return `${res.map(z => row(z, 'r')).join('')}
    <div class="row" style="justify-content:center;padding:5px 0;background:var(--bg-active);
      border-radius:4px;margin:4px 0"><span class="num" style="font-weight:650">
      ← ${fmt.money(price)} spot</span></div>
    ${sup.map(z => row(z, 's')).join('')}`;
}

function analystCard(a, price) {
  const t = a?.target || {};
  const upside = t.mean && price ? (t.mean / price - 1) * 100 : null;
  const counts = [['Strong buy', a?.strong_buy, 'var(--r-strong-buy)'], ['Buy', a?.buy, 'var(--r-buy)'],
    ['Hold', a?.hold, 'var(--r-hold)'], ['Sell', a?.sell, 'var(--r-trim)'],
    ['Strong sell', a?.strong_sell, 'var(--r-sell)']];
  const total = a?.total || 0;
  return `<div class="panel"><div class="panel-head"><h3>Analyst consensus</h3>
    <span class="spacer"></span><span class="sub">${total} covering</span></div>
    <div class="panel-body">
      ${total ? `<div style="display:flex;height:8px;border-radius:4px;overflow:hidden;margin-bottom:10px">
        ${counts.map(([, n, c]) => n ? `<div style="width:${n / total * 100}%;background:${c}"
          title="${n}"></div>` : '').join('')}</div>
      <div class="factors" style="margin-bottom:10px">${counts.map(([l, n, c]) => `
        <div class="row" style="justify-content:space-between;font-size:11.5px">
          <span class="dim"><span style="display:inline-block;width:7px;height:7px;border-radius:2px;
            background:${c};margin-right:6px"></span>${l}</span>
          <span class="num">${n || 0}</span></div>`).join('')}</div>` : ''}
      <div class="divider" style="margin:8px 0"></div>
      <div class="row" style="justify-content:space-between;font-size:12px">
        <span class="dim">Mean target</span><span class="num">${fmt.money(t.mean)}</span></div>
      <div class="row" style="justify-content:space-between;font-size:12px">
        <span class="dim">Implied upside</span>
        <span class="num ${dirClass(upside)}">${fmt.pct(upside)}</span></div>
      <div class="row" style="justify-content:space-between;font-size:12px">
        <span class="dim">Range</span><span class="num dim">${fmt.num(t.low)} – ${fmt.num(t.high)}</span></div>
      ${a?.actions?.length ? `<div class="divider" style="margin:8px 0"></div>
        <div class="sec-title">Recent actions</div>
        ${a.actions.slice(0, 4).map(x => `<div class="row" style="justify-content:space-between;
          font-size:11px;padding:2px 0"><span class="faint">${fmt.esc(x.firm || '')}</span>
          <span class="dim">${fmt.esc(x.to || '')}</span></div>`).join('')}` : ''}
    </div></div>`;
}

function insiderCard(ins, inst) {
  const buys = ins?.buy_count || 0, sells = ins?.sell_count || 0;
  const net = ins?.net_value;
  return `<div class="panel"><div class="panel-head"><h3>Insiders &amp; institutions</h3></div>
    <div class="panel-body">
      <div class="row" style="justify-content:space-between;font-size:12px">
        <span class="dim">Insider buys / sells</span>
        <span class="num"><span class="pos">${buys}</span> / <span class="neg">${sells}</span></span></div>
      <div class="row" style="justify-content:space-between;font-size:12px">
        <span class="dim">Net insider flow</span>
        <span class="num ${dirClass(net)}">${net != null ? fmt.cap(net) : '—'}</span></div>
      <div class="row" style="justify-content:space-between;font-size:12px">
        <span class="dim">Form 4 filings (120d)</span>
        <span class="num">${ins?.form4_count ?? '—'}</span></div>
      ${inst?.summary ? Object.entries(inst.summary).slice(0, 3).map(([k, v]) => `
        <div class="row" style="justify-content:space-between;font-size:12px">
          <span class="dim">${fmt.esc(k.replace(/([A-Z])/g, ' $1').replace(/^./, s => s.toUpperCase()))}</span>
          <span class="num">${typeof v === 'number' ? (v * 100).toFixed(1) + '%' : fmt.esc(v)}</span></div>`).join('') : ''}
      ${inst?.holders?.length ? `<div class="divider" style="margin:8px 0"></div>
        <div class="sec-title">Top holders</div>
        ${inst.holders.slice(0, 5).map(h => `<div class="row" style="justify-content:space-between;
          font-size:11px;padding:1px 0"><span class="faint" style="overflow:hidden;
          text-overflow:ellipsis;white-space:nowrap;max-width:150px">${fmt.esc(h.holder)}</span>
          <span class="num dim">${h.pct ? (h.pct * 100).toFixed(2) + '%' : '—'}</span></div>`).join('')}` : ''}
      ${ins?.transactions?.length ? `<div class="divider" style="margin:8px 0"></div>
        <div class="sec-title">Recent Form 4</div>
        ${ins.transactions.slice(0, 4).map(t => `<div class="row" style="justify-content:space-between;
          font-size:11px;padding:1px 0">
          <span class="faint" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;
            max-width:130px">${fmt.esc(t.insider || '')}</span>
          <span class="num ${t.kind === 'buy' ? 'pos' : t.kind === 'sell' ? 'neg' : 'dim'}">
            ${t.kind} ${fmt.cap(t.value)}</span></div>`).join('')}` : ''}
    </div></div>`;
}

function flowCard(opt, st, social, earn, lv) {
  return `<div class="panel"><div class="panel-head"><h3>Positioning &amp; catalysts</h3></div>
    <div class="panel-body">
      <div class="row" style="justify-content:space-between;font-size:12px">
        <span class="dim">Put/call OI</span><span class="num">${opt?.put_call_oi ?? '—'}</span></div>
      <div class="row" style="justify-content:space-between;font-size:12px">
        <span class="dim">Put/call volume</span><span class="num">${opt?.put_call_volume ?? '—'}</span></div>
      <div class="row" style="justify-content:space-between;font-size:12px">
        <span class="dim">Median IV</span>
        <span class="num">${opt?.median_iv ? (opt.median_iv * 100).toFixed(1) + '%' : '—'}</span></div>
      <div class="row" style="justify-content:space-between;font-size:12px">
        <span class="dim">Front expiry</span><span class="num dim">${fmt.esc(opt?.expiry || '—')}</span></div>
      ${lv?.expected_move_pct ? `<div class="row" style="justify-content:space-between;font-size:12px"
          title="Cost of the at-the-money call plus put: the move options are pricing in by ${lv.expiry}">
        <span class="dim">Expected move, ${lv.days} days</span>
        <span class="num">±${lv.expected_move_pct}%</span></div>` : ''}
      ${lv?.max_pain ? `<div class="row" style="justify-content:space-between;font-size:12px"
          title="Strike where option holders collect the least at the ${lv.expiry} expiry. A weak magnet at best.">
        <span class="dim">Max pain</span><span class="num">${fmt.money(lv.max_pain)}</span></div>` : ''}
      <div class="divider" style="margin:8px 0"></div>
      <div class="row" style="justify-content:space-between;font-size:12px">
        <span class="dim">StockTwits bull %</span>
        <span class="num">${st?.bull_pct != null ? st.bull_pct + '%' : '—'}</span></div>
      <div class="row" style="justify-content:space-between;font-size:12px">
        <span class="dim">StockTwits watchers</span><span class="num">${fmt.vol(st?.watchlist_count)}</span></div>
      <div class="row" style="justify-content:space-between;font-size:12px">
        <span class="dim">Reddit mentions</span>
        <span class="num">${social?.reddit_mentions ?? '—'}${
          social?.reddit_velocity != null ? ` <span class="${dirClass(social.reddit_velocity)}">(${
            fmt.pct(social.reddit_velocity, 0)})</span>` : ''}</span></div>
      <div class="divider" style="margin:8px 0"></div>
      <div class="row" style="justify-content:space-between;font-size:12px">
        <span class="dim">Next earnings</span>
        <span class="num">${fmt.esc(earn?.next_earnings || '—')}</span></div>
      <div class="row" style="justify-content:space-between;font-size:12px">
        <span class="dim">Beat rate</span>
        <span class="num">${earn?.beat_rate != null ? earn.beat_rate + '%' : '—'}</span></div>
    </div></div>`;
}

function newsList(items) {
  if (!items?.length) return '<div class="faint" style="font-size:12px">No headlines found.</div>';
  return `<div class="news-list">${items.slice(0, 8).map(i => {
    const tone = i.tone === 'positive' ? 'var(--up)' : i.tone === 'negative' ? 'var(--down)' : 'var(--border)';
    return `<a class="news-item" href="${fmt.esc(i.link || '#')}" target="_blank" rel="noopener">
      <span class="dot" style="background:${tone}"></span>
      <span style="min-width:0"><div class="nt">${fmt.esc(i.title)}</div>
      <div class="nm">${fmt.esc(i.source || '')} ${i.published ? '· ' + fmt.date(i.published) : ''}</div></span>
    </a>`;
  }).join('')}</div>`;
}

function filingList(filings) {
  if (!filings?.length) return '<div class="faint" style="font-size:12px">No recent filings.</div>';
  return `<div class="news-list">${filings.slice(0, 9).map(f => `
    <a class="news-item" href="${fmt.esc(f.url)}" target="_blank" rel="noopener">
      <span class="pill" style="font-size:10px;min-width:44px;justify-content:center">${fmt.esc(f.form)}</span>
      <span style="min-width:0"><div class="nt">${fmt.esc(f.description || f.form)}</div>
      <div class="nm">Filed ${fmt.esc(f.filed)}${f.period ? ` · period ${fmt.esc(f.period)}` : ''}</div></span>
    </a>`).join('')}</div>`;
}

/* ========================================================================== */
/* PORTFOLIO                                                                  */
/* ========================================================================== */

function renderHoldingRows() {
  const rows = state.holdings.length ? state.holdings : [{ ticker: '', shares: '', cost_basis: '' }];
  $('#holdingRows').innerHTML = rows.map((h, i) => `
    <div class="row" style="gap:8px;margin-bottom:7px" data-hrow="${i}">
      <input placeholder="TICKER" value="${fmt.esc(h.ticker || '')}" data-f="ticker"
        style="width:100px;text-transform:uppercase;background:var(--bg);border:1px solid var(--border);
        border-radius:6px;padding:7px 10px;outline:none;font-family:var(--mono)">
      <input placeholder="shares" value="${h.shares ?? ''}" data-f="shares" type="number" step="any"
        style="width:110px;background:var(--bg);border:1px solid var(--border);border-radius:6px;
        padding:7px 10px;outline:none;font-family:var(--mono)">
      <input placeholder="cost basis" value="${h.cost_basis ?? ''}" data-f="cost_basis" type="number" step="any"
        style="width:130px;background:var(--bg);border:1px solid var(--border);border-radius:6px;
        padding:7px 10px;outline:none;font-family:var(--mono)">
      <button class="icon-btn" data-del="${i}" title="Remove">✕</button>
    </div>`).join('');
  $$('#holdingRows [data-del]').forEach(b => b.addEventListener('click', () => {
    collectHoldings();
    state.holdings.splice(Number(b.dataset.del), 1);
    renderHoldingRows();
  }));
}

function collectHoldings() {
  state.holdings = $$('#holdingRows [data-hrow]').map(row => ({
    ticker: (row.querySelector('[data-f="ticker"]').value || '').trim().toUpperCase(),
    shares: parseFloat(row.querySelector('[data-f="shares"]').value) || 0,
    cost_basis: parseFloat(row.querySelector('[data-f="cost_basis"]').value) || null,
  })).filter(h => h.ticker);
  return state.holdings;
}

$('#editHoldings').addEventListener('click', () => {
  const ed = $('#holdingsEditor');
  ed.hidden = !ed.hidden;
  if (!ed.hidden) renderHoldingRows();
});
$('#addHolding').addEventListener('click', () => {
  collectHoldings();
  state.holdings.push({ ticker: '', shares: '', cost_basis: '' });
  renderHoldingRows();
});
$('#pasteHoldings').addEventListener('click', () => {
  const txt = prompt('Paste CSV — one per line: TICKER,shares,cost_basis');
  if (!txt) return;
  const parsed = txt.split(/[\n\r]+/).map(line => {
    const [t, s, c] = line.split(/[,\t;]/).map(x => (x || '').trim());
    if (!t || !/^[A-Za-z.\-]{1,6}$/.test(t)) return null;
    return { ticker: t.toUpperCase(), shares: parseFloat(s) || 0, cost_basis: parseFloat(c) || null };
  }).filter(Boolean);
  if (!parsed.length) { toast('Nothing parseable in that paste', true); return; }
  collectHoldings();
  state.holdings = [...state.holdings, ...parsed];
  renderHoldingRows();
  toast(`Added ${parsed.length} holdings`);
});
$('#saveHoldings').addEventListener('click', async () => {
  const holdings = collectHoldings();
  try {
    await api.post('/api/config', { holdings });
    toast(`Saved ${holdings.length} holdings`);
    $('#holdingsEditor').hidden = true;
  } catch (e) { toast(`Save failed: ${e.message}`, true); }
});

$('#runPortfolio').addEventListener('click', () => {
  const holdings = $('#holdingsEditor').hidden ? state.holdings : collectHoldings();
  if (!holdings.length) {
    toast('Add at least one holding first', true);
    $('#holdingsEditor').hidden = false;
    renderHoldingRows();
    return;
  }
  runJob('portfolio review', '/api/portfolio', { holdings }, '#pfProgress', result => {
    if (result?.error) { toast(result.error, true); return; }
    renderPortfolio(result);
    toast('Portfolio review complete');
  });
});

function renderPortfolio(result) {
  state.portfolio = result;
  const s = result.summary || {};
  $('#pfMeta').textContent = `Reviewed ${fmt.date(result.as_of)} · ${s.positions} positions`;

  $('#pfStats').innerHTML = [
    statTile('Market Value', fmt.cap(s.total_value), `${s.positions} positions`),
    statTile('Unrealised P/L', s.total_pnl != null ? fmt.cap(s.total_pnl) : '—',
      s.total_pnl_pct != null ? fmt.pct(s.total_pnl_pct) : 'no cost basis entered',
      s.total_pnl > 0 ? 'pos' : s.total_pnl < 0 ? 'neg' : ''),
    statTile('Weighted Score', s.weighted_score ?? '—',
      `simple average ${s.avg_score ?? '—'}`),
    statTile('Concentration', s.concentration != null ? `${s.concentration}%` : '—',
      'largest single position'),
  ].join('');

  const rows = result.positions.filter(p => p.ok);
  const failed = result.positions.filter(p => !p.ok);

  $('#pfTableWrap').innerHTML = `<table class="tbl">
    <thead><tr>
      <th>Ticker</th><th class="num-col">Score</th><th>Action</th><th class="num-col">Price</th>
      <th class="num-col">Value</th><th class="num-col">P/L</th><th class="num-col">P/L %</th>
      <th>60d</th><th class="num-col">Stop</th><th class="num-col">T2</th><th class="num-col">R:R</th>
    </tr></thead>
    <tbody>${rows.map(p => `<tr data-ticker="${p.ticker}">
      <td><div class="tk">${p.ticker}</div><div class="nm">${fmt.esc(p.name || '')}</div></td>
      <td class="num-col">${scoreBar(p.score)}</td>
      <td class="rating-cell">${ratingChip(p.action)}</td>
      <td class="num-col num">${fmt.money(p.price)}</td>
      <td class="num-col num">${fmt.cap(p.value)}</td>
      <td class="num-col num ${dirClass(p.pnl)}">${p.pnl != null ? fmt.cap(p.pnl) : '—'}</td>
      <td class="num-col num ${dirClass(p.pnl_pct)}">${fmt.pct(p.pnl_pct)}</td>
      <td>${sparkline(p.sparkline, { w: 66, h: 22 })}</td>
      <td class="num-col num neg">${fmt.num(p.plan?.stop?.price)}</td>
      <td class="num-col num pos">${fmt.num(p.plan?.targets?.[1]?.price)}</td>
      <td class="num-col num">${p.risk_reward ? p.risk_reward.toFixed(1) : '—'}</td>
    </tr>`).join('')}</tbody></table>
    ${failed.length ? `<div class="panel-body faint" style="font-size:11.5px">
      Could not analyze: ${failed.map(f => `${f.ticker} (${fmt.esc(f.error || 'unknown')})`).join(', ')}</div>` : ''}`;

  $$('#pfTableWrap tbody tr').forEach(tr =>
    tr.addEventListener('click', () => openDrawer(tr.dataset.ticker)));

  // side rail: allocation donut, action mix, per-position reasoning
  const sectors = s.by_sector || [];
  const actions = Object.entries(s.actions || {});
  $('#pfSide').innerHTML = `
    <div class="panel" style="margin-bottom:14px">
      <div class="panel-head"><h3>Sector allocation</h3></div>
      <div class="panel-body" style="display:grid;place-items:center;gap:10px">
        ${donut(sectors.map(x => ({ label: x.sector, value: x.value })), { size: 148 })}
        <div style="width:100%">${sectors.map((x, i) => `
          <div class="row" style="justify-content:space-between;font-size:11.5px;padding:1px 0">
            <span class="dim"><span style="display:inline-block;width:8px;height:8px;border-radius:2px;
              background:${donutPalette[i % donutPalette.length]};margin-right:6px"></span>${
              fmt.esc(x.sector)}</span>
            <span class="num">${x.weight}%</span></div>`).join('')}</div>
      </div></div>
    <div class="panel" style="margin-bottom:14px">
      <div class="panel-head"><h3>Recommended actions</h3></div>
      <div class="panel-body">${actions.map(([label, n]) => `
        <div class="row" style="justify-content:space-between;padding:3px 0">
          <span class="rating" data-r="${label.toLowerCase().replace(/\s+/g, '-')}">${label}</span>
          <span class="num">${n}</span></div>`).join('') ||
        '<div class="faint" style="font-size:12px">—</div>'}</div></div>
    <div class="panel">
      <div class="panel-head"><h3>Why</h3></div>
      <div class="panel-body" style="display:flex;flex-direction:column;gap:9px">
        ${rows.slice(0, 12).map(p => `<div>
          <div class="row" style="gap:6px"><span class="tk num" style="font-size:12px">${p.ticker}</span>
            ${ratingChip(p.action)}</div>
          <div class="faint" style="font-size:11px;margin-top:2px">${fmt.esc(p.action?.reason || '')}</div>
        </div>`).join('')}</div></div>`;
  $('#pfRisk').innerHTML = riskPanel(result.risk);
}

/* ========================================================================== */
/* DEEP DIVE                                                                  */
/* ========================================================================== */

$('#runDeepDive').addEventListener('click', () => {
  const tickers = $('#ddInput').value.split(/[\s,;]+/).map(t => t.trim().toUpperCase()).filter(Boolean);
  if (!tickers.length) { toast('Enter at least one ticker', true); return; }
  runJob('deep dive', '/api/deepdive', { tickers }, '#ddProgress', result => {
    state.deepDive = result;
    renderDeepDive(result);
    toast(`Deep dive complete — ${result.reports.filter(r => r.ok).length} reports`);
  });
});
$('#ddInput').addEventListener('keydown', e => { if (e.key === 'Enter') $('#runDeepDive').click(); });

function renderDeepDive(result) {
  disposeCharts($('#ddResults'));
  const ok = result.reports.filter(r => r.ok);
  const bad = result.reports.filter(r => !r.ok);
  if (!ok.length) {
    $('#ddResults').innerHTML = `<div class="empty"><h3>No reports produced</h3>
      <p>${bad.map(b => `${b.ticker}: ${fmt.esc(b.error || 'failed')}`).join('<br>')}</p></div>`;
    return;
  }
  $('#ddResults').innerHTML = ok.map((r, i) =>
    `<div class="panel" style="margin-bottom:18px">
      <div class="panel-head" id="ddhead-${i}"></div>
      <div style="padding:14px" id="ddbody-${i}"></div>
    </div>`).join('') +
    (bad.length ? `<div class="faint" style="font-size:12px">Failed: ${
      bad.map(b => `${b.ticker} (${fmt.esc(b.error || '')})`).join(', ')}</div>` : '');
  ok.forEach((r, i) => renderReport(r, $(`#ddbody-${i}`), $(`#ddhead-${i}`)));
}

function renderWatchlist() {
  const wl = state.config?.watchlist || [];
  $('#ddWatchlist').innerHTML = wl.length
    ? `<span class="faint" style="font-size:11.5px;margin-right:4px">Watchlist:</span>` +
      wl.map(t => `<button class="btn sm" data-wl="${t}">${t}</button>`).join('')
    : '';
  $$('#ddWatchlist [data-wl]').forEach(b => b.addEventListener('click', () => {
    $('#ddInput').value = b.dataset.wl;
    $('#runDeepDive').click();
  }));
}

/* ========================================================================== */
/* MARKET                                                                     */
/* ========================================================================== */

$('#refreshMarket').addEventListener('click', () => loadMarket(true));

/* ========================================================================== */
/* MARKET GAUGES — Fear & Greed, AAII bull/bear, Shiller PE                   */
/* ========================================================================== */

function gaugeUnavailable(title, note, err) {
  return `<div class="panel gauge-card">
    <div class="panel-head"><h3>${fmt.esc(title)}</h3></div>
    <div class="panel-body gauge-empty">
      <div class="faint">${fmt.esc(note)}</div>
      ${err ? `<div class="faint" style="font-size:10px;margin-top:6px">${fmt.esc(err)}</div>` : ''}
    </div></div>`;
}

function fearGreedCard(fg) {
  if (!fg || !fg.ok) {
    return gaugeUnavailable('Fear & Greed', 'CNN gauge unavailable.', fg?.error);
  }
  const prev = fg.previous || {};
  const chip = (label, v) => {
    if (v === null || v === undefined) return '';
    return `<div class="fg-chip"><span class="faint">${label}</span>
      <span class="num" style="color:${fgColor(v)}">${Math.round(v)}</span></div>`;
  };
  const comps = (fg.components || []).map(c => `
    <div class="fg-comp" title="${fmt.esc(c.detail)}">
      <span class="fg-comp-label">${fmt.esc(c.label)}</span>
      <div class="fg-comp-track"><div class="fg-comp-fill"
        style="width:${Math.max(2, Math.min(100, c.score))}%;background:${fgColor(c.score)}"></div></div>
      <span class="num fg-comp-val" style="color:${fgColor(c.score)}">${Math.round(c.score)}</span>
    </div>`).join('');

  return `<div class="panel gauge-card">
    <div class="panel-head"><h3>Fear &amp; Greed</h3>
      <span class="spacer"></span>
      <span class="sub">CNN${fg.stale ? ' · last good reading' : ''} · ${fg.as_of ? fmt.esc(fg.as_of.slice(0, 10)) : ''}</span></div>
    <div class="panel-body">
      <div class="gauge-dial">${fearGreedDial(fg.score, fg.rating, { size: 208 })}</div>
      <div class="fg-chips">
        ${chip('Prev close', prev.close)}${chip('1 week', prev.week)}
        ${chip('1 month', prev.month)}${chip('1 year', prev.year)}
      </div>
      <div class="gauge-divider"></div>
      <div class="fg-comps">${comps}</div>
    </div></div>`;
}

function aaiiCard(a) {
  if (!a || !a.ok) {
    return gaugeUnavailable('Bull / Bear', 'AAII survey unavailable.', a?.error);
  }
  const sig = a.signal || {};
  const vs = a.vs_average || {};
  const range = Math.max(Math.abs(a.spread_range?.min || 25), Math.abs(a.spread_range?.max || 25));
  const spreadCol = a.spread >= 0 ? 'var(--up)' : 'var(--down)';
  const hist = (a.history || []).map(w => w.spread);

  return `<div class="panel gauge-card">
    <div class="panel-head"><h3>Bull / Bear</h3>
      <span class="spacer"></span>
      <span class="sub">AAII${a.stale ? ' · last good reading' : ''} · week of ${fmt.esc(a.date || '')}</span></div>
    <div class="panel-body">
      <div class="aaii-spread">
        <span class="aaii-spread-val" style="color:${spreadCol}">${a.spread > 0 ? '+' : ''}${fmt.num(a.spread, 1)}</span>
        <span class="faint">bull−bear spread</span>
      </div>
      ${divergingBar(a.spread, range, { w: 300, h: 22 })}
      <div class="gauge-divider"></div>
      ${sentimentBar(a.bullish, a.neutral, a.bearish, { w: 300, h: 30 })}
      <div class="aaii-legend">
        <span><i style="background:var(--up)"></i>Bullish ${fmt.num(a.bullish, 1)}%
          <span class="faint">(${vs.bullish > 0 ? '+' : ''}${fmt.num(vs.bullish, 1)} vs avg)</span></span>
        <span><i style="background:var(--down)"></i>Bearish ${fmt.num(a.bearish, 1)}%
          <span class="faint">(${vs.bearish > 0 ? '+' : ''}${fmt.num(vs.bearish, 1)} vs avg)</span></span>
      </div>
      <div class="gauge-divider"></div>
      <div class="row" style="justify-content:space-between;align-items:center">
        <span class="pill ${sig.tone === 'up' ? 'up' : sig.tone === 'down' ? 'down' : ''}">${fmt.esc(sig.label || '')}</span>
        ${sparkline(hist, { w: 96, h: 26 })}
      </div>
      <div class="gauge-note">${fmt.esc(sig.note || '')}</div>
    </div></div>`;
}

function shillerCard(sp) {
  if (!sp || !sp.ok) {
    return gaugeUnavailable('Shiller PE (CAPE)', 'multpl.com did not respond at the last update.');
  }
  const pct = sp.percentile;
  const col = pct >= 90 ? 'var(--down)' : pct >= 70 ? 'var(--warn, #e8a33d)' : 'var(--up)';
  const hist = (sp.history || []).map(h => h.v);
  const ord = n => {
    if (n === null || n === undefined) return '';
    const i = Math.round(n), j = i % 10, k = i % 100;
    if (j === 1 && k !== 11) return `${i}st`;
    if (j === 2 && k !== 12) return `${i}nd`;
    if (j === 3 && k !== 13) return `${i}rd`;
    return `${i}th`;
  };

  return `<div class="panel gauge-card">
    <div class="panel-head"><h3>Shiller PE (CAPE)</h3>
      <span class="spacer"></span>
      <span class="sub">${sp.stale ? 'last good reading' : 'S&amp;P 500 · 10-yr real earnings'}</span></div>
    <div class="panel-body">
      <div class="cape-head">
        <span class="cape-val" style="color:${col}">${fmt.num(sp.value, 2)}</span>
        ${sp.change !== null && sp.change !== undefined
          ? `<span class="num ${dirClass(sp.change)}" style="font-size:12px">
              ${sp.change > 0 ? '+' : ''}${fmt.num(sp.change, 2)}
              (${fmt.pct(sp.change_pct, 2)})</span>` : ''}
      </div>
      <div class="cape-band" style="color:${col}">${fmt.esc(sp.band || '')}</div>
      ${percentileBar(sp.value, sp.min, sp.max, sp.median, { w: 300, h: 34 })}
      <div class="gauge-note" style="margin-top:2px">
        <strong style="color:${col}">${ord(pct)} percentile</strong> of
        ${(sp.sample_size || 0).toLocaleString()} monthly readings${
          sp.span?.from ? ` since ${fmt.esc(sp.span.from.slice(-4))}` : ''} ·
        median ${fmt.num(sp.median, 1)}, range ${fmt.num(sp.min, 1)}–${fmt.num(sp.max, 1)}
      </div>
      <div class="gauge-divider"></div>
      <div class="row" style="justify-content:space-between;align-items:center">
        <span class="faint" style="font-size:10.5px">30-year history</span>
        ${sparkline(hist, { w: 150, h: 30 })}
      </div>
      <div class="gauge-note">A valuation frame, not a timing signal — CAPE has
        stayed elevated for years at a time.</div>
    </div></div>`;
}

function marketGauges(g, extra = '') {
  if (!g) return '';
  return `<div class="gauge-row">
    ${fearGreedCard(g.fear_greed)}
    ${aaiiCard(g.aaii)}
    ${shillerCard(g.shiller_pe)}
    ${extra}
  </div>`;
}

async function loadMarket(force = false) {
  if (state.market && !force) return;
  $('#marketBody').innerHTML = '<div class="empty"><span class="spinner"></span><p style="margin-top:12px">Loading indices, sectors and the news tape…</p></div>';
  try {
    state.market = await api.get('/api/market');
  } catch (e) {
    $('#marketBody').innerHTML = `<div class="empty"><h3>Could not load market data</h3>
      <p>${fmt.esc(e.message)}</p></div>`;
    return;
  }
  const m = state.market;
  $('#mktMeta').textContent = `${m.feeds.filter(f => f.ok).length}/${m.feeds.length} feeds live · updated ${fmt.date(m.as_of)}`;

  $('#marketBody').innerHTML = `
    <div class="grid g4" style="margin-bottom:14px">
      ${m.indices.filter(i => i.ok).map(i => `<div class="stat">
        <span class="label">${fmt.esc(i.label)} · ${i.ticker}</span>
        <div class="row" style="justify-content:space-between;align-items:flex-end">
          <span class="value">${fmt.num(i.price)}</span>${sparkline(i.spark, { w: 76, h: 30 })}</div>
        <span class="meta"><span class="${dirClass(i.change_pct)}">${fmt.pct(i.change_pct)}</span> today ·
          <span class="${dirClass(i.month)}">${fmt.pct(i.month)}</span> 1m ·
          <span class="${dirClass(i.year)}">${fmt.pct(i.year)}</span> 1y</span></div>`).join('')}
    </div>

    ${marketGauges(m.gauges, regimeCard(m.regime, m.breadth) + ratesCard(m.gauges?.rates))}

    <div class="grid" style="grid-template-columns:1fr 380px;align-items:start">
      <div>
        <div class="panel" style="margin-bottom:14px">
          <div class="panel-head"><h2>Sector heatmap</h2>
            <span class="sub">1-month change · sector SPDR ETFs</span></div>
          <div class="panel-body"><div class="heat">
            ${m.sectors.map(s => `<div class="heat-cell" style="background:${heatColor(s.month, 6)}">
              <span class="hl">${fmt.esc(s.label)}</span>
              <span class="hv ${dirClass(s.month)}">${fmt.pct(s.month, 1)}</span>
              <span class="hs">${s.ticker} · ${fmt.pct(s.change_pct, 1)} today</span></div>`).join('')}
          </div></div></div>

        <div class="panel" style="margin-bottom:14px">
          <div class="panel-head"><h2>News tape</h2>
            <span class="spacer"></span>
            <span class="pill ${m.tone.score_0_100 >= 55 ? 'up' : m.tone.score_0_100 <= 45 ? 'down' : ''}">
              tone ${m.tone.score_0_100?.toFixed(0) ?? '—'}/100</span>
            <span class="sub">${m.tone.articles} headlines</span></div>
          <div class="panel-body" style="max-height:420px;overflow-y:auto">${newsList(
            m.headlines.map(h => ({ ...h, tone: undefined })))}</div></div>

        <div class="panel">
          <div class="panel-head"><h2>Macro &amp; policy</h2>
            <span class="sub">Federal Reserve · BLS</span></div>
          <div class="panel-body">${newsList(m.macro)}</div></div>
      </div>

      <div>
        <div class="panel" style="margin-bottom:14px">
          <div class="panel-head"><h2>Reddit trending</h2>
            <span class="sub">mentions / 24h</span></div>
          <div class="panel-body" style="padding:6px 10px;max-height:360px;overflow-y:auto">
            ${m.reddit_top.map(r => `<div class="row" style="justify-content:space-between;
              font-size:12px;padding:4px 0;border-bottom:1px solid var(--border-soft);cursor:pointer"
              data-ticker="${r.ticker}">
              <span><span class="tk">${r.ticker}</span>
                <span class="nm" style="display:inline;margin-left:6px">${fmt.esc((r.name || '').slice(0, 20))}</span></span>
              <span><span class="num">${r.mentions}</span>
                ${r.velocity_pct != null ? `<span class="num ${dirClass(r.velocity_pct)}"
                  style="font-size:11px;margin-left:6px">${fmt.pct(r.velocity_pct, 0)}</span>` : ''}</span>
            </div>`).join('')}</div></div>

        <div class="panel">
          <div class="panel-head"><h2>Feed health</h2>
            <span class="sub">${m.feeds.filter(f => f.ok).length}/${m.feeds.length} live</span></div>
          <div class="panel-body" style="padding:8px 12px">
            ${m.feeds.map(f => `<div class="row" style="justify-content:space-between;font-size:11.5px;
              padding:2px 0"><span class="dim"><span class="hdot ${f.ok ? 'ok' : 'bad'}"
              style="margin-right:7px"></span>${fmt.esc(f.name)}</span>
              <span class="num faint">${f.ok ? f.count : (f.error || 'failed').slice(0, 22)}</span></div>`).join('')}
          </div></div>
      </div>
    </div>`;

  $$('#marketBody [data-ticker]').forEach(el =>
    el.addEventListener('click', () => openDrawer(el.dataset.ticker)));
}

/* ========================================================================== */
/* SETTINGS                                                                   */
/* ========================================================================== */

const KEY_INFO = {
  finnhub: ['Finnhub', 'https://finnhub.io/register', 'Analyst ratings, insider MSPR, news sentiment'],
  alpha_vantage: ['Alpha Vantage', 'https://www.alphavantage.co/support/#api-key', 'AI news sentiment, indicator cross-check (25/day)'],
  fmp: ['FMP', 'https://site.financialmodelingprep.com/developer/docs', 'Statements, ratios, analyst estimates (250/day)'],
  polygon: ['Polygon', 'https://polygon.io/dashboard/signup', 'Price history fallback (5/min)'],
  marketstack: ['Marketstack', 'https://marketstack.com/signup/free', 'EOD price fallback (333/mo)'],
  twelvedata: ['Twelve Data', 'https://twelvedata.com/pricing', 'Price + indicators (800/day)'],
};

async function loadSettings() {
  let cfg, prov, uni;
  try {
    [cfg, prov, uni] = await Promise.all([
      api.get('/api/config'), api.get('/api/providers'), api.get('/api/universe'),
    ]);
  } catch (e) {
    $('#settingsBody').innerHTML = `<div class="empty"><h3>Could not load settings</h3>
      <p>${fmt.esc(e.message)}</p></div>`;
    return;
  }
  state.config = cfg;
  state.holdings = cfg.holdings || [];
  renderWatchlist();

  const u = cfg.universe || {};
  const sc = cfg.scoring || {};
  const scan = cfg.scan || {};

  $('#settingsBody').innerHTML = `
  <div class="grid" style="grid-template-columns:1fr 1fr;align-items:start">
    <div>
      <div class="panel" style="margin-bottom:14px">
        <div class="panel-head"><h2>API keys</h2>
          <span class="sub">optional — the scanner runs keyless</span></div>
        <div class="panel-body">
          ${Object.entries(KEY_INFO).map(([k, [name, url, what]]) => `
            <div class="field">
              <label>${name} <span class="faint">· ${what}</span>
                ${cfg.api_keys?.[k] === 'configured'
                  ? '<span class="pill up" style="margin-left:6px">configured</span>' : ''}</label>
              <div class="row">
                <input type="password" data-key="${k}" placeholder="${
                  cfg.api_keys?.[k] === 'configured' ? '•••••••• (leave blank to keep)' : 'paste key'}">
                <a class="btn sm" href="${url}" target="_blank" rel="noopener">Get key</a>
              </div>
            </div>`).join('')}
          <div class="field">
            <label>SEC contact email <span class="faint">· EDGAR rejects requests without one</span></label>
            <input data-cfg="sec_contact_email" value="${fmt.esc(cfg.sec_contact_email || '')}"
              placeholder="you@example.com">
            <span class="hint">Currently sending a placeholder. SEC asks that automated
              requests identify a real contact.</span>
          </div>
          <button class="btn primary" id="saveKeys">Save keys</button>
        </div></div>

      <div class="panel" style="margin-bottom:14px">
        <div class="panel-head"><h2>Universe</h2>
          <span class="sub">${uni.size} tickers resolved</span></div>
        <div class="panel-body">
          <div class="field"><label>Preset</label>
            <select data-uni="preset">
              ${[['sp500_ndx', 'S&P 500 + Nasdaq 100'], ['sp500', 'S&P 500 only'],
                 ['ndx', 'Nasdaq 100 only'], ['dow', 'Dow 30'], ['custom', 'Custom list only']]
                .map(([v, l]) => `<option value="${v}" ${u.preset === v ? 'selected' : ''}>${l}</option>`).join('')}
            </select></div>
          <div class="grid g2" style="gap:10px">
            <div class="field"><label>Min market cap ($)</label>
              <input type="number" data-uni="min_market_cap" value="${u.min_market_cap ?? ''}"></div>
            <div class="field"><label>Min avg volume</label>
              <input type="number" data-uni="min_avg_volume" value="${u.min_avg_volume ?? ''}"></div>
            <div class="field"><label>Min price ($)</label>
              <input type="number" data-uni="min_price" value="${u.min_price ?? ''}"></div>
            <div class="field"><label>Max price ($)</label>
              <input type="number" data-uni="max_price" value="${u.max_price ?? ''}"></div>
          </div>
          <div class="field"><label>Extra tickers (comma separated)</label>
            <input data-uni="custom_tickers" value="${fmt.esc((u.custom_tickers || []).join(', '))}"
              placeholder="ARM, PDD, RDDT"></div>
          <div class="field"><label>Watchlist</label>
            <input data-cfg="watchlist" value="${fmt.esc((cfg.watchlist || []).join(', '))}"></div>
          <div style="font-size:11.5px" class="faint">
            ${Object.entries(uni.sources || {}).map(([k, v]) =>
              `${k.toUpperCase()}: ${v.count} <span class="pill ${v.kind === 'live' ? 'up' : 'warn'}"
                style="font-size:9.5px;padding:1px 6px">${v.kind}${
                v.vintage ? ' ' + v.vintage : ''}</span>`).join(' &nbsp; ')}
            <div style="margin-top:5px">Wikipedia no longer exposes a machine-readable
              Nasdaq-100 or Dow table, so those two ship as static lists. Add anything missing
              under extra tickers.</div>
          </div>
          <button class="btn primary" id="saveUniverse" style="margin-top:8px">Save universe</button>
        </div></div>
    </div>

    <div>
      <div class="panel" style="margin-bottom:14px">
        <div class="panel-head"><h2>Scoring weights</h2>
          <span class="sub">must total 100% per horizon</span></div>
        <div class="panel-body">
          ${['position', 'swing'].map(hz => `
            <div class="sec-title" style="margin-top:${hz === 'swing' ? '14px' : '0'}">${hz}</div>
            <div class="grid g3" style="gap:8px">
              ${['fundamental', 'technical', 'sentiment'].map(p => `
                <div class="field" style="margin-bottom:4px"><label>${p.slice(0, 4)}</label>
                  <input type="number" step="0.05" min="0" max="1"
                    data-w="${hz}.${p}" value="${sc[hz]?.[p] ?? ''}"></div>`).join('')}
            </div>`).join('')}
          <div class="grid g2" style="gap:10px;margin-top:10px">
            <div class="field"><label>Min risk:reward</label>
              <input type="number" step="0.25" data-sc="min_risk_reward" value="${sc.min_risk_reward ?? 2}"></div>
            <div class="field"><label>ATR stop multiple</label>
              <input type="number" step="0.25" data-sc="atr_stop_multiple" value="${sc.atr_stop_multiple ?? 1.5}"></div>
            <div class="field"><label>Prescreen size</label>
              <input type="number" data-scan="prescreen_size" value="${scan.prescreen_size ?? 220}"></div>
            <div class="field"><label>Deep analysis size</label>
              <input type="number" data-scan="deep_size" value="${scan.deep_size ?? 45}"></div>
            <div class="field"><label>Results per list</label>
              <input type="number" data-scan="results_size" value="${scan.results_size ?? 12}"></div>
            <div class="field"><label>Parallel workers</label>
              <input type="number" data-scan="max_workers" value="${scan.max_workers ?? 8}"></div>
          </div>
          <button class="btn primary" id="saveScoring">Save scoring</button>
        </div></div>

      <div class="panel" style="margin-bottom:14px">
        <div class="panel-head"><h2>Data health</h2>
          <span class="sub">fallback chain per category</span></div>
        <div class="panel-body" style="padding:8px 12px">
          ${prov.chains.map(c => `<div style="padding:5px 0;border-bottom:1px solid var(--border-soft)">
            <div class="row" style="gap:7px">
              <span class="hdot ${c.healthy ? 'ok' : 'bad'}"></span>
              <span style="font-size:12px;font-weight:600">${c.category.replace(/_/g, ' ')}</span></div>
            <div class="row wrap" style="gap:4px;margin-top:3px;margin-left:15px">
              ${c.providers.map(p => `<span class="pill" style="font-size:10px;${
                p.available ? 'color:var(--up);border-color:var(--up)' :
                p.implemented ? 'opacity:.45' : 'opacity:.25'}"
                title="${p.implemented ? (p.available ? 'ready' : 'needs API key') : 'not implemented'}">
                ${fmt.esc(p.label)}</span>`).join('')}</div></div>`).join('')}
        </div></div>

      <div class="panel">
        <div class="panel-head"><h2>API usage today</h2>
          <span class="spacer"></span>
          <button class="btn sm" id="clearCache">Clear cache</button></div>
        <div class="panel-body" style="padding:8px 12px">
          ${prov.usage.providers.filter(p => p.calls_today > 0).map(p => `
            <div style="padding:4px 0">
              <div class="row" style="justify-content:space-between;font-size:11.5px">
                <span class="dim">${fmt.esc(p.label)}</span>
                <span class="num">${p.calls_today}${p.limit_per_day ? ` / ${p.limit_per_day}` : ''}</span></div>
              ${p.limit_per_day ? `<div class="fbar" style="height:4px;border-radius:2px;
                background:var(--border-soft);overflow:hidden;margin-top:2px">
                <i style="display:block;height:100%;width:${Math.min(100, p.pressure * 100)}%;
                  background:${p.pressure > 0.7 ? 'var(--down)' : p.pressure > 0.4 ? 'var(--warn)' : 'var(--up)'}"></i>
              </div>` : ''}
              ${p.recommend_paid ? '<div class="faint" style="font-size:10.5px;color:var(--warn)">Over 70% of the free tier — consider upgrading</div>' : ''}
            </div>`).join('') || '<div class="faint" style="font-size:12px">No API calls yet today.</div>'}
          ${prov.usage.recent_errors.length ? `<div class="divider"></div>
            <div class="sec-title">Recent errors</div>
            ${prov.usage.recent_errors.slice(-6).reverse().map(e => `
              <div class="faint" style="font-size:10.5px;padding:1px 0">
                <span style="color:var(--down)">${fmt.esc(e.provider)}</span>
                ${fmt.esc(e.category)} — ${fmt.esc((e.detail || '').slice(0, 70))}</div>`).join('')}` : ''}
        </div></div>
    </div>
  </div>`;

  $('#saveKeys').addEventListener('click', async () => {
    const keys = {};
    $$('[data-key]').forEach(i => { if (i.value.trim()) keys[i.dataset.key] = i.value.trim(); });
    const email = $('[data-cfg="sec_contact_email"]').value.trim();
    try {
      await api.post('/api/config', { api_keys: keys, sec_contact_email: email });
      toast('Saved. New providers are live immediately.');
      loadSettings();
    } catch (e) { toast(`Save failed: ${e.message}`, true); }
  });

  $('#saveUniverse').addEventListener('click', async () => {
    const uniPatch = {};
    $$('[data-uni]').forEach(i => {
      const k = i.dataset.uni;
      uniPatch[k] = k === 'custom_tickers'
        ? i.value.split(/[\s,;]+/).map(x => x.trim().toUpperCase()).filter(Boolean)
        : (i.type === 'number' ? parseFloat(i.value) || 0 : i.value);
    });
    const watchlist = $('[data-cfg="watchlist"]').value
      .split(/[\s,;]+/).map(x => x.trim().toUpperCase()).filter(Boolean);
    try {
      await api.post('/api/config', { universe: uniPatch, watchlist });
      toast('Universe saved');
      loadSettings();
    } catch (e) { toast(`Save failed: ${e.message}`, true); }
  });

  $('#saveScoring').addEventListener('click', async () => {
    const scoring = { position: {}, swing: {} };
    $$('[data-w]').forEach(i => {
      const [hz, p] = i.dataset.w.split('.');
      scoring[hz][p] = parseFloat(i.value) || 0;
    });
    for (const hz of ['position', 'swing']) {
      const sum = Object.values(scoring[hz]).reduce((a, b) => a + b, 0);
      if (Math.abs(sum - 1) > 0.011) {
        toast(`${hz} weights total ${sum.toFixed(2)}, not 1.00`, true);
        return;
      }
    }
    $$('[data-sc]').forEach(i => { scoring[i.dataset.sc] = parseFloat(i.value) || 0; });
    const scanPatch = {};
    $$('[data-scan]').forEach(i => { scanPatch[i.dataset.scan] = parseInt(i.value, 10) || 0; });
    try {
      await api.post('/api/config', { scoring, scan: scanPatch });
      toast('Scoring saved');
    } catch (e) { toast(`Save failed: ${e.message}`, true); }
  });

  $('#clearCache').addEventListener('click', async () => {
    const r = await api.post('/api/cache/clear?prefix=');
    toast(`Cleared ${r.cleared} cache entries`);
    loadSettings();
  });
}

/* ========================================================================== */
/* SEARCH                                                                     */
/* ========================================================================== */

let searchTimer;
$('#search').addEventListener('input', e => {
  clearTimeout(searchTimer);
  const q = e.target.value.trim();
  if (q.length < 1) { $('#searchResults').hidden = true; return; }
  searchTimer = setTimeout(async () => {
    try {
      const hits = await api.get(`/api/search?q=${encodeURIComponent(q)}`);
      const box = $('#searchResults');
      if (!hits.length) { box.hidden = true; return; }
      box.innerHTML = hits.map(h =>
        `<div data-ticker="${h.ticker}"><span class="t">${h.ticker}</span>
         <span class="n">${fmt.esc(h.name || '')}</span></div>`).join('');
      box.hidden = false;
      $$('#searchResults [data-ticker]').forEach(el => el.addEventListener('click', () => {
        box.hidden = true;
        $('#search').value = '';
        openDrawer(el.dataset.ticker);
      }));
    } catch (e) { /* search is best-effort */ }
  }, 220);
});
$('#search').addEventListener('keydown', e => {
  if (e.key === 'Enter') {
    const t = e.target.value.trim().toUpperCase();
    if (t) { $('#searchResults').hidden = true; e.target.value = ''; openDrawer(t); }
  }
  if (e.key === 'Escape') $('#searchResults').hidden = true;
});
document.addEventListener('click', e => {
  if (!e.target.closest('.search-wrap')) $('#searchResults').hidden = true;
});

/* ========================================================================== */
/* INIT                                                                       */
/* ========================================================================== */

(async function init() {
  document.documentElement.dataset.theme = localStorage.getItem('finscan-theme') || 'dark';

  try {
    const health = await api.get('/api/health');
    $('#brandSub').textContent =
      `US equities · ${health.providers_available}/${health.providers_total} providers · ${health.cache.live} cached`;
  } catch (e) {
    toast('Backend unreachable — is the server running?', true);
  }

  try {
    state.config = await api.get('/api/config');
    state.holdings = state.config.holdings || [];
    renderWatchlist();
    if (state.holdings.length) {
      $('#pfMeta').textContent = `${state.holdings.length} holdings saved — run a review`;
    }
  } catch (e) { /* settings tab will surface it */ }

  // Setup names and their measured record; the lists below use them.
  try { setEvidence(await api.get('/api/evidence')); } catch (e) { /* chips fall back to keys */ }

  // Restore the last completed run of each kind so a reopened tab is not empty.
  for (const [kind, render] of [['scan', renderScan], ['portfolio', renderPortfolio]]) {
    try {
      const prev = await api.get(`/api/latest/${kind}`);
      if (prev) render(prev);
    } catch (e) { /* nothing cached yet */ }
  }
})();
