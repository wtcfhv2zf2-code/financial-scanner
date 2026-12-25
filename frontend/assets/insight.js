/* ==========================================================================
   Panels that describe rather than score: setups and their track record, plan
   replay, timeframes, implied growth, market backdrop and portfolio risk.
   Each function returns markup; none of them feeds the composite score.
   ========================================================================== */
import { fmt, dirClass, sparkline } from './charts.js';

let evidence = null;
export const setEvidence = e => { evidence = e; };
export const getEvidence = () => evidence;

const def = k => evidence?.definitions?.[k] || { label: k, short: k, rule: '' };
const rec = k => evidence?.measured?.setups?.[k];
const usd = v => `${v < 0 ? '−' : ''}$${Math.round(Math.abs(v)).toLocaleString('en-US')}`;
const signed = (v, d = 2) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(d)}`;

const panel = (title, sub, body, extra = '') => `<div class="panel ins">
  <div class="panel-head"><h3>${title}</h3>${sub ? `<span class="sub">${sub}</span>` : ''}
    <span class="spacer"></span>${extra}</div><div class="panel-body">${body}</div></div>`;
const missing = (title, why) => panel(title, '', `<div class="faint ins-note">${fmt.esc(why)}</div>`);

/* ---------- setups ---------- */

const VERDICT = {
  edge: 'Beat the average stock', worse: 'Lagged the average stock',
  none: 'No measurable edge', 'too few': 'Too few signals to judge',
};

export function recordText(k) {
  const r = rec(k);
  if (!r?.n) return 'Not tested yet';
  return `${VERDICT[r.verdict]}: ${signed(r.edge)}% over ${r.hold} sessions, ${r.n.toLocaleString()} past signals`;
}

export function setupChip(k, { active = false, count = null, button = false } = {}) {
  const d = def(k);
  const tag = button ? 'button' : 'span';
  return `<${tag} class="setup-chip ${d.side === 'warning' ? 'warnside' : ''} ${active ? 'on' : ''}"
    ${button ? `data-setup="${k}" aria-pressed="${active}"` : ''}
    title="${fmt.esc(`${d.label}\n${d.rule}\n${recordText(k)}`)}">${
    d.side === 'warning' ? '⚠ ' : ''}${fmt.esc(d.short)}${
    count !== null ? ` <b>${count}</b>` : ''}</${tag}>`;
}

export const setupKeys = () => Object.keys(evidence?.definitions || {});

export function rsCell(rs) {
  if (rs === null || rs === undefined) return '<span class="faint">—</span>';
  return `<span class="rs" title="Stronger than ${rs}% of the scanned stocks over 12 months">
    <i style="width:${(rs * 0.36).toFixed(1)}px"></i><b>${rs}</b></span>`;
}

const tickList = checks => `<ul class="ticks">${checks.map(c => `<li class="${c.ok ? 'y' : c.ok === null ? 'na' : 'n'}">
  <span aria-hidden="true">${c.ok ? '✓' : c.ok === null ? '–' : '✕'}</span>${fmt.esc(c.label)}
  <span class="sr">${c.ok ? 'yes' : c.ok === null ? 'no data' : 'no'}</span></li>`).join('')}</ul>`;

export function setupsPanel(s) {
  if (!s || s.ok === false) return missing('Setups and strength', s?.reason || 'No data.');
  const b = s.base || {};
  const active = s.active.length
    ? s.active.map(k => `<div class="setup-row">${setupChip(k)}
        <div><div>${fmt.esc(def(k).rule)}</div><div class="faint">${fmt.esc(recordText(k))}</div></div></div>`).join('')
    : '<div class="faint ins-note">None of the eight setups is present today.</div>';
  return panel('Setups and strength', 'not part of the score', `
    <div class="ins-lead"><div><span class="ins-big">${s.rs ?? '—'}</span>
        <span class="dim"> RS rating</span></div>
      <div class="faint">${s.rs === null || s.rs === undefined
        ? (s.rs_names ? 'Needs a full year of price history.' : 'Run a scan first. The rating ranks this stock against the others.')
        : `Stronger than ${s.rs}% of ${s.rs_names} stocks over 12 months, ranked ${fmt.date(s.rs_as_of)}`}</div></div>
    ${active}
    <div class="ins-h">Trend template <span class="faint">${s.template.met} of ${s.template.of}</span></div>
    ${tickList(s.template.checks)}
    ${b.depths?.length ? `<div class="faint ins-note">Pullbacks in this base: ${b.depths.map(d => `${d}%`).join(' → ')}.
      ${b.contracting ? 'Getting shallower.' : 'Not consistently shallower.'}
      Volume is ${b.dryup ?? '—'}× its 50-day average; pivot ${fmt.num(b.pivot)}.</div>` : ''}`);
}

/* ---------- track record page ---------- */

/** Dot and error bar per setup; the centre line is "same as the average stock". */
function edgePlot(rows) {
  const lim = Math.ceil(Math.max(...rows.map(r => Math.abs(r.edge) + 2 * r.se)) * 2) / 2;
  const x = v => `${((v + lim) / (2 * lim) * 100).toFixed(2)}%`;
  const ticks = [-lim, -lim / 2, 0, lim / 2, lim];
  const lines = ticks.map(t => `<u class="${t ? '' : 'zero'}" style="left:${x(t)}"></u>`).join('');
  return `<div class="edge-plot">${rows.map(r => {
    const lo = r.edge - 2 * r.se, hi = r.edge + 2 * r.se;
    return `<div class="edge-row ${r.verdict}" title="${fmt.esc(r.label)}: ${signed(r.edge)}% on average, likely between ${signed(lo)}% and ${signed(hi)}%">
      <span>${fmt.esc(r.label)}</span>
      <div class="edge-track">${lines}<s style="left:${x(lo)};width:calc(${x(hi)} - ${x(lo)})"></s><i style="left:${x(r.edge)}"></i></div>
      <span class="num">${signed(r.edge)}%</span></div>`;
  }).join('')}
  <div class="edge-row axis"><span></span><div class="edge-track">${ticks.map(t =>
    `<em style="left:${x(t)}">${t === 0 ? 'same' : `${signed(t, 1)}%`}</em>`).join('')}</div><span></span></div></div>`;
}

export function trackRecord() {
  const m = evidence?.measured;
  if (!m?.setups) return '<div class="empty"><h3>No test results</h3><p>Run backtest/setups_test.py to measure the setups.</p></div>';
  const rows = setupKeys().map(k => ({ k, ...def(k), ...m.setups[k] })).filter(r => r.n);
  const good = rows.filter(r => r.verdict === 'edge').length;
  const score = evidence.score_rule;
  return `
    <div class="panel" style="margin-bottom:14px"><div class="panel-body">
      <div class="ins-headline">${good ? `${good} of ${rows.length} setups beat the average stock`
        : `None of the ${rows.length} setups showed a reliable edge`}</div>
      <p class="dim ins-p">Each setup was replayed on ${m.names} stocks from ${m.from} to ${m.to}: buy at the next open,
        sell after the holding period, and compare with buying the average stock on the same days.
        Use the setups to describe what a chart is doing, not as a reason to buy. They do not affect any score.</p>
    </div></div>
    <div class="panel" style="margin-bottom:14px">
      <div class="panel-head"><h3>Return compared with the average stock</h3>
        <span class="sub">dot = average, line = likely range</span></div>
      <div class="panel-body">${edgePlot(rows)}</div>
      <div class="table-scroll" style="max-height:none"><table class="tbl static"><thead><tr><th>Setup</th>
        <th class="num-col">Signals</th><th class="num-col">Held</th><th class="num-col">Won</th>
        <th class="num-col">Average stock won</th><th class="num-col">Return</th>
        <th class="num-col">Average stock</th><th class="num-col">Difference</th><th>Result</th></tr></thead>
        <tbody>${rows.map(r => `<tr><td>${fmt.esc(r.label)}<div class="faint track-rule">${fmt.esc(r.rule)}</div></td>
          <td class="num-col num">${r.n.toLocaleString()}</td><td class="num-col num">${r.hold}d</td>
          <td class="num-col num">${r.win}%</td><td class="num-col num">${r.win_ctrl}%</td>
          <td class="num-col num">${signed(r.avg)}%</td><td class="num-col num">${signed(r.avg_ctrl)}%</td>
          <td class="num-col num">${signed(r.edge)}%</td>
          <td class="track-result">${VERDICT[r.verdict]}${r.side === 'warning' && r.verdict === 'none'
            ? '<div class="faint">These stocks did not go on to lag</div>' : ''}</td></tr>`).join('')}</tbody></table></div></div>
    ${score ? `<div class="panel" style="margin-bottom:14px"><div class="panel-head"><h3>The scanner's own technical score</h3>
        <span class="sub">${fmt.esc(score.from)} to ${fmt.esc(score.to)}</span></div>
      <div class="panel-body"><p class="dim ins-p" style="margin-top:0">${fmt.esc(score.note)}</p>
        <table class="tbl static"><thead><tr><th>Rule</th><th class="num-col">Trades</th><th class="num-col">Won</th>
          <th class="num-col">Average trade</th><th class="num-col">Holding the same stock</th>
          <th class="num-col">Difference</th></tr></thead><tbody>${score.rows.map(r => `<tr><td>${fmt.esc(r.label)}</td>
          <td class="num-col num">${r.trades.toLocaleString()}</td><td class="num-col num">${r.win}%</td>
          <td class="num-col num">${signed(r.avg)}%</td><td class="num-col num">${signed(r.hold)}%</td>
          <td class="num-col num">${signed(r.avg - r.hold)} pts</td></tr>`).join('')}</tbody></table></div></div>` : ''}
    <div class="panel"><div class="panel-head"><h3>Limits of this test</h3></div><div class="panel-body dim ins-p">
      The stocks are today's index members, so companies that failed or were dropped are missing. No commissions,
      spreads or taxes are charged. With ${rows.length} setups tested, one looking unusual by chance is likely.
      Measured ${fmt.esc((m.generated || '').slice(0, 10))}.</div></div>`;
}

/* ---------- plan replay ---------- */

function raceBar(r, label) {
  const seg = (v, cls, name) => v > 0 ? `<i class="${cls}" style="flex:${v}" title="${name}: ${v}%">${v >= 12 ? `${Math.round(v)}%` : ''}</i>` : '';
  return `<div class="race"><span class="dim">${label}</span>
    <div class="race-bar">${seg(r.target, 't', 'Target first')}${seg(r.neither, 'n', 'Neither')}${seg(r.stop, 's', 'Stop first')}</div></div>`;
}

export function replayPanel(rp) {
  const plans = [['position', 'Position plan'], ['swing', 'Swing plan']]
    .filter(([k]) => rp?.[k]?.legs?.length);
  if (!plans.length) return missing('Target or stop first?', 'Not enough price history to replay the plans.');
  return panel('Target or stop first?', '', `
    <div class="legend"><span><i class="t"></i>Target first</span><span><i class="n"></i>Neither</span>
      <span><i class="s"></i>Stop first</span></div>
    ${plans.map(([k, name]) => {
      const p = rp[k];
      return `<div class="ins-h">${name} <span class="faint">within ${p.bars} sessions, risking ${p.risk_pct}%</span></div>
        ${p.legs.map(l => `<div class="race-leg"><div><b class="num">${l.tier}</b>
            <span class="num">${fmt.money(l.price)}</span> <span class="faint">+${l.gain_pct}%, breaks even if it
            wins ${Math.round(l.break_even_pct)}% of decided trades</span></div>
          ${raceBar(l.model, 'No trend')}${raceBar(l.history, 'Past 2 years')}</div>`).join('')}`;
    }).join('')}
    <div class="faint ins-note">“No trend” shuffles this stock's own daily moves into 10,000 paths with its average
      drift removed. “Past 2 years” opens the same plan on every past day, which is only about
      ${plans.map(([k]) => `${rp[k].independent} separate ${rp[k].bars}-session periods`).join(' and ')},
      so read it as a story, not a probability.</div>`);
}

/* ---------- timeframes ---------- */

const TREND = { up: ['▲', 'Up', 'up'], down: ['▼', 'Down', 'down'], mixed: ['◆', 'Mixed', ''] };

export function timeframesPanel(tf, av) {
  if (!Array.isArray(tf) || !tf.length) return missing('Trend by timeframe', 'Not enough price history.');
  const same = tf.length === 3 && tf.every(t => t.trend === tf[0].trend) && tf[0].trend !== 'mixed';
  const lines = av?.lines ? Object.values(av.lines) : [];
  return panel('Trend by timeframe', same ? `all three point ${tf[0].trend}` : 'timeframes disagree', `
    <div class="tf-row">${tf.map(t => {
      const [icon, word, cls] = TREND[t.trend];
      return `<div class="tf"><div class="faint">${t.label}</div>
        <div class="tf-t"><span class="pill ${cls}">${icon} ${word}</span></div>
        ${sparkline(t.closes, { w: 110, h: 34, stroke: 'var(--text-dim)' })}
        <div class="faint">${fmt.pct(t.vs_slow_pct)} vs ${t.slow}-bar average<br>RSI ${t.rsi ? Math.round(t.rsi) : '—'}</div></div>`;
    }).join('')}</div>
    ${lines.length ? `<div class="ins-h">Average price paid since</div>
      ${lines.map(l => `<div class="kv"><span class="dim">${l.label} <span class="faint">${l.anchor}</span></span>
        <span class="num">${fmt.money(l.value)}</span><span class="num ${dirClass(l.dist_pct)}">${fmt.pct(l.dist_pct)}</span></div>`).join('')}
      <div class="faint ins-note">Volume-weighted. Above the line, the average buyer since that date is in profit.
        Turn on AVWAP above the chart to see all three.</div>` : ''}`);
}

/* ---------- implied growth ---------- */

export function impliedPanel(g) {
  if (!g || !g.ok) return missing('What the price assumes', g?.reason || 'No data.');
  const rows = [...g.actual];
  const all = [g.low, g.high, 0, ...rows.map(r => Math.min(60, Math.max(-20, r.value)))];
  const lo = Math.floor((Math.min(...all) - 2) / 5) * 5, hi = Math.ceil((Math.max(...all) + 2) / 5) * 5;
  const x = v => `${(Math.min(hi, Math.max(lo, v)) - lo) / (hi - lo) * 100}%`;
  const line = (label, v, range) => `<div class="ig-row"><span class="${range ? '' : 'dim'}">${fmt.esc(label)}</span>
    <div class="ig-track" title="${fmt.esc(label)}: ${v}% a year"><u style="left:${x(0)}"></u>
      ${range ? `<s style="left:${x(range[0])};width:calc(${x(range[1])} - ${x(range[0])})"></s>` : ''}
      <i class="${range ? 'main' : ''}" style="left:${x(v)}"></i></div>
    <span class="num">${v > hi || v < lo ? (v > hi ? '› ' : '‹ ') : ''}${signed(v, 1)}%</span></div>`;
  return panel('What the price assumes', `P/E ${g.pe}`, `
    <div class="ins-lead"><div><span class="ins-big">${signed(g.implied, 1)}%</span>
      <span class="dim"> a year for ${g.years} years</span></div>
      <div class="faint">The earnings growth needed to justify today's price</div></div>
    ${line('Needed', g.implied, [g.low, g.high])}
    ${rows.map(r => line(r.label, r.value)).join('')}
    <div class="faint ins-note">Assumes a ${g.rate}% required return (${g.ten_year}% Treasury yield plus
      ${g.beta} beta × ${g.premium}%), then ${g.terminal}% growth forever. The band shows the answer with a
      return 1 point lower or higher. One bad or unusually good earnings year distorts it.</div>`);
}

/* ---------- market backdrop ---------- */

export function regimeCard(r, b) {
  if (!r?.checks) return '';
  const cls = r.label === 'Supportive' ? 'up' : r.label === 'Defensive' ? 'down' : r.label === 'Mixed' ? 'warn' : 'muted';
  const bar = (label, v) => v === null || v === undefined ? '' : `<div class="kvbar"><span class="dim">${label}</span>
    <div class="race-bar thin" title="${v}% of stocks"><i class="t" style="flex:${v}"></i><i class="n" style="flex:${100 - v}"></i></div>
    <span class="num">${Math.round(v)}%</span></div>`;
  return `<div class="panel gauge-card ins"><div class="panel-head"><h3>Market backdrop</h3><span class="spacer"></span>
      <span class="pill ${cls}">${r.label} · ${r.met} of ${r.of}</span></div>
    <div class="panel-body">${tickList(r.checks)}
      <div class="kv"><span class="dim">VIX</span><span>${sparkline(r.vix_history, { w: 90, h: 22, stroke: 'var(--text-dim)' })}</span>
        <span class="num">${fmt.num(r.vix, 1)}</span></div>
      ${b ? `<div class="ins-h">Stocks above their average <span class="faint">${b.names} scanned, ${fmt.date(b.as_of)}</span></div>
        ${bar('50-day', b.above_50)}${bar('200-day', b.above_200)}
        <div class="kv"><span class="dim">52-week highs / lows that day</span><span></span>
          <span class="num">${b.new_highs} / ${b.new_lows}</span></div>`
        : '<div class="faint ins-note">Run a scan to add how many stocks are above their averages.</div>'}
    </div></div>`;
}

export function ratesCard(r) {
  if (!r?.ok) return `<div class="panel gauge-card"><div class="panel-head"><h3>Rates and economy</h3></div>
    <div class="panel-body gauge-empty"><div class="faint">FRED and the US Treasury did not respond at the last update.</div></div></div>`;
  const row = (label, value, date, hist) => `<div class="kv"><span><span class="dim">${label}</span>
      <span class="faint kv-date">${fmt.esc(date || '')}</span></span>
    <span>${hist?.length > 2 ? sparkline(hist, { w: 90, h: 22, stroke: 'var(--accent)' }) : ''}</span>
    <span class="num">${value}</span></div>`;
  const month = d => d ? new Date(`${d}T12:00:00`).toLocaleDateString('en-US', { month: 'short', year: 'numeric' }) : '';
  const f = r.fed;
  return `<div class="panel gauge-card ins"><div class="panel-head"><h3>Rates and economy</h3><span class="spacer"></span>
      <span class="sub">${fmt.esc(r.via || 'FRED')}${r.stale ? ' · last good reading' : ''}</span></div>
    <div class="panel-body">
      ${f ? row('Fed funds target', `${f.low.toFixed(2)}–${f.high.toFixed(2)}%`,
        f.last_move ? `last move ${signed(f.last_move)} pts` : '') : ''}
      ${r.ten_year ? row('10-year Treasury', `${r.ten_year.value.toFixed(2)}%`, r.ten_year.date, r.ten_year.history) : ''}
      ${r.two_year ? row('2-year Treasury', `${r.two_year.value.toFixed(2)}%`, r.two_year.date, r.two_year.history) : ''}
      ${r.curve ? row('10-year minus 2-year', `${signed(r.curve.bps / 100)} pts`,
        r.curve.inverted ? 'inverted' : 'normal slope', r.curve.history) : ''}
      ${r.cpi ? row('Inflation (CPI)', `${r.cpi.value.toFixed(1)}%`, month(r.cpi.date), r.cpi.history) : ''}
      ${r.unemployment ? row('Unemployment', `${r.unemployment.value.toFixed(1)}%`, month(r.unemployment.date), r.unemployment.history) : ''}
      ${r.payrolls ? row('Jobs added', `${signed(r.payrolls.value, 0)}k`, month(r.payrolls.date), r.payrolls.history) : ''}
    </div></div>`;
}

/* ---------- portfolio risk ---------- */

export function riskPanel(k) {
  if (!k) return '';
  if (!k.ok) return missing('Portfolio risk', k.reason || 'No data.');
  const stat = (label, value, note) => `<div class="rk"><div class="faint">${label}</div>
    <div class="ins-big">${value}</div><div class="faint">${note}</div></div>`;
  const maxC = Math.max(...k.contribution.flatMap(c => [c.weight, c.risk]), 1);
  const t = k.correlation.tickers;
  const worst = Math.max(...k.episodes.map(e => Math.max(Math.abs(e.portfolio_pct), Math.abs(e.market_pct))), 1);
  const est = [...new Set(k.episodes.flatMap(e => e.assumed))];
  return `<div class="panel ins" style="margin-top:14px"><div class="panel-head"><h2>Portfolio risk</h2>
      <span class="sub">from the last ${k.days} trading days</span></div>
    <div class="panel-body">
      <div class="rk-row">
        ${stat('Bad day', usd(k.var95), `or worse about 1 day in 20 (${k.var95_pct}%)`)}
        ${stat('Beta', k.beta.toFixed(2), k.beta > 1.1 ? 'moves more than the S&P 500' : k.beta < 0.9 ? 'moves less than the S&P 500' : 'moves with the S&P 500')}
        ${stat('Volatility', `${k.vol_annual}%`, `a year; the S&P 500 is ${k.market_vol}%`)}
        ${stat('Acts like', `${k.effective_positions ?? '—'}`, `independent positions, from ${k.contribution.length} held`)}
      </div>
      <div class="grid g3 rk-grid">
        <div><div class="ins-h">Where the risk comes from</div>
          <div class="legend"><span><i class="w"></i>Share of value</span><span><i class="r"></i>Share of risk</span></div>
          ${k.contribution.map(c => `<div class="cr" title="${c.ticker}: ${c.weight}% of value, ${c.risk}% of risk"><b class="num">${c.ticker}</b>
            <div><i class="w" style="width:${Math.max(1, c.weight / maxC * 100)}%"></i>
              <i class="r" style="width:${Math.max(1, Math.max(0, c.risk) / maxC * 100)}%"></i></div>
            <span class="num">${c.weight.toFixed(0)}% <span class="faint">→</span> ${c.risk.toFixed(0)}%</span></div>`).join('')}</div>
        <div><div class="ins-h">How closely they move together</div>
          ${t.length > 1 ? `<div class="corr" style="grid-template-columns:auto repeat(${t.length},1fr)"><span></span>
            ${t.map(a => `<b>${a}</b>`).join('')}
            ${t.map((a, i) => `<b>${a}</b>${t.map((b, j) => i === j ? '<span class="self"></span>'
              : `<span title="${a} and ${b}: ${k.correlation.matrix[i][j]}" style="background:color-mix(in srgb, var(--accent) ${
                Math.round(Math.max(0, k.correlation.matrix[i][j]) * 70)}%, transparent)">${
                k.correlation.matrix[i][j].toFixed(1).replace('0.', '.').replace('-', '−')}</span>`).join('')}`).join('')}</div>
            <div class="faint ins-note">1 means they always move together.
              ${k.closest_pair ? `Closest: ${k.closest_pair.a} and ${k.closest_pair.b} at ${k.closest_pair.corr}.` : ''}</div>`
            : '<div class="faint ins-note">Needs at least two holdings.</div>'}</div>
        <div><div class="ins-h">If it happened again</div>
          <div class="legend"><span><i class="r"></i>These holdings</span><span><i class="w"></i>S&amp;P 500</span></div>
          ${k.episodes.map(e => `<div class="ep" title="${e.from} to ${e.to}"><div><span>${fmt.esc(e.label)}</span>
              <span class="num">${fmt.pct(e.portfolio_pct)} <span class="faint">${usd(e.loss)}</span></span></div>
            <i class="r" style="width:${Math.abs(e.portfolio_pct) / worst * 100}%"></i>
            <i class="w" style="width:${Math.abs(e.market_pct) / worst * 100}%"></i></div>`).join('')}
          <div class="faint ins-note">What today's holdings did over those dates, at today's sizes.
            ${est.length ? `${est.join(', ')} had not listed yet for at least one, so its beta was used.` : ''}</div></div>
      </div>
      ${k.left_out.length ? `<div class="faint ins-note">Left out for lack of history: ${k.left_out.join(', ')}.</div>` : ''}
    </div></div>`;
}
