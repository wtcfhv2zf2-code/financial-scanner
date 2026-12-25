/* ==========================================================================
   Visual components: inline SVG builders + the lightweight-charts wrapper.
   Everything here returns markup strings (or draws into a supplied element)
   so the render layer stays declarative.
   ========================================================================== */

const CSSVar = (n, fallback) => {
  const v = getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  return v || fallback;
};

export const fmt = {
  num(v, d = 2) {
    if (v === null || v === undefined || Number.isNaN(v)) return '—';
    return Number(v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
  },
  pct(v, d = 1) {
    if (v === null || v === undefined || Number.isNaN(v)) return '—';
    return `${v > 0 ? '+' : ''}${Number(v).toFixed(d)}%`;
  },
  money(v) {
    if (v === null || v === undefined || Number.isNaN(v)) return '—';
    return `$${Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  },
  cap(v) {
    if (!v) return '—';
    const a = Math.abs(v);
    if (a >= 1e12) return `$${(v / 1e12).toFixed(2)}T`;
    if (a >= 1e9) return `$${(v / 1e9).toFixed(1)}B`;
    if (a >= 1e6) return `$${(v / 1e6).toFixed(1)}M`;
    return `$${v.toFixed(0)}`;
  },
  vol(v) {
    if (!v) return '—';
    if (v >= 1e9) return `${(v / 1e9).toFixed(2)}B`;
    if (v >= 1e6) return `${(v / 1e6).toFixed(1)}M`;
    if (v >= 1e3) return `${(v / 1e3).toFixed(0)}K`;
    return String(Math.round(v));
  },
  signed(v, d = 2) {
    if (v === null || v === undefined || Number.isNaN(v)) return '—';
    return `${v > 0 ? '+' : ''}${Number(v).toFixed(d)}`;
  },
  date(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso).slice(0, 10);
    const now = Date.now();
    const mins = Math.round((now - d.getTime()) / 60000);
    if (mins < 60) return `${Math.max(mins, 1)}m ago`;
    if (mins < 1440) return `${Math.round(mins / 60)}h ago`;
    if (mins < 10080) return `${Math.round(mins / 1440)}d ago`;
    return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
  },
  esc(s) {
    return String(s ?? '').replace(/[&<>"']/g, c =>
      ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  },
};

/* ---------- colour helpers ---------- */

export function scoreColor(score) {
  if (score === null || score === undefined) return CSSVar('--r-nodata', '#5f6b80');
  if (score >= 80) return CSSVar('--r-strong-buy', '#10e08a');
  if (score >= 68) return CSSVar('--r-buy', '#38d47c');
  if (score >= 56) return CSSVar('--r-accumulate', '#7fd66a');
  if (score >= 44) return CSSVar('--r-hold', '#ffc65c');
  if (score >= 32) return CSSVar('--r-trim', '#ff9345');
  return CSSVar('--r-sell', '#ff5c72');
}

/** Diverging red→green ramp centred on zero, used by the sector heatmap. */
export function heatColor(pct, scale = 4) {
  if (pct === null || pct === undefined) return 'rgba(125,138,158,.16)';
  const t = Math.max(-1, Math.min(1, pct / scale));
  const a = 0.14 + Math.abs(t) * 0.55;
  return t >= 0 ? `rgba(34, 211, 154, ${a.toFixed(3)})` : `rgba(255, 92, 114, ${a.toFixed(3)})`;
}

export const dirClass = v => (v > 0 ? 'pos' : v < 0 ? 'neg' : 'dim');

/* ---------- sparkline ---------- */

export function sparkline(values, { w = 76, h = 24, stroke = null, fill = true } = {}) {
  const vals = (values || []).filter(v => typeof v === 'number' && !Number.isNaN(v));
  if (vals.length < 2) return `<svg width="${w}" height="${h}"></svg>`;
  const min = Math.min(...vals), max = Math.max(...vals);
  const span = max - min || 1;
  const step = w / (vals.length - 1);
  const pts = vals.map((v, i) => [i * step, h - 2 - ((v - min) / span) * (h - 4)]);
  const d = pts.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join('');
  const up = vals[vals.length - 1] >= vals[0];
  const c = stroke || (up ? CSSVar('--up', '#22d39a') : CSSVar('--down', '#ff5c72'));
  const id = `sg${Math.random().toString(36).slice(2, 8)}`;
  const area = fill
    ? `<defs><linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1">
         <stop offset="0%" stop-color="${c}" stop-opacity=".28"/>
         <stop offset="100%" stop-color="${c}" stop-opacity="0"/></linearGradient></defs>
       <path d="${d}L${w},${h}L0,${h}Z" fill="url(#${id})"/>` : '';
  return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" style="display:block">
    ${area}<path d="${d}" fill="none" stroke="${c}" stroke-width="1.5"
      stroke-linejoin="round" stroke-linecap="round"/></svg>`;
}

/* ---------- score bar ---------- */

export function scoreBar(score, { width = null } = {}) {
  const c = scoreColor(score);
  const pct = score === null || score === undefined ? 0 : Math.max(0, Math.min(100, score));
  return `<div class="scorebar" ${width ? `style="min-width:${width}px"` : ''}>
    <div class="track"><div class="fill" style="width:${pct}%;background:linear-gradient(90deg,${c}99,${c})"></div></div>
    <span class="val" style="color:${c}">${score === null || score === undefined ? '—' : Math.round(score)}</span>
  </div>`;
}

/* ---------- radial gauge ---------- */

export function radialGauge(score, label, { size = 120, thickness = 9 } = {}) {
  const c = scoreColor(score);
  const r = (size - thickness) / 2;
  const cx = size / 2;
  const circ = 2 * Math.PI * r;
  // 270° sweep starting bottom-left, leaving a gap at the base for the label.
  const sweep = 0.75;
  const pct = score === null || score === undefined ? 0 : Math.max(0, Math.min(100, score)) / 100;
  const track = circ * sweep;
  return `<svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}">
    <g transform="rotate(135 ${cx} ${cx})">
      <circle cx="${cx}" cy="${cx}" r="${r}" fill="none" stroke="${CSSVar('--border-soft', '#1a2130')}"
        stroke-width="${thickness}" stroke-linecap="round"
        stroke-dasharray="${track} ${circ}"/>
      <circle cx="${cx}" cy="${cx}" r="${r}" fill="none" stroke="${c}"
        stroke-width="${thickness}" stroke-linecap="round"
        stroke-dasharray="${(track * pct).toFixed(2)} ${circ}"/>
    </g>
    <text x="${cx}" y="${cx - 2}" text-anchor="middle" fill="${c}"
      font-family="${CSSVar('--mono', 'monospace')}" font-size="${size * 0.27}" font-weight="650">
      ${score === null || score === undefined ? '—' : Math.round(score)}</text>
    <text x="${cx}" y="${cx + size * 0.16}" text-anchor="middle" fill="${CSSVar('--text-faint', '#5f6b80')}"
      font-family="${CSSVar('--sans', 'sans-serif')}" font-size="${size * 0.093}"
      font-weight="600" letter-spacing="0.6">${fmt.esc(label).toUpperCase()}</text>
  </svg>`;
}

/* ---------- donut ---------- */

export function donut(segments, { size = 150, thickness = 26 } = {}) {
  const total = segments.reduce((s, x) => s + (x.value || 0), 0);
  if (!total) return `<svg width="${size}" height="${size}"></svg>`;
  const r = (size - thickness) / 2, cx = size / 2, circ = 2 * Math.PI * r;
  const palette = ['#4da3ff', '#22d39a', '#a78bfa', '#ffb545', '#ff5c72', '#4dd0e1',
    '#f06292', '#9ccc65', '#ffa726', '#7986cb', '#4db6ac'];
  let offset = 0;
  const arcs = segments.map((s, i) => {
    const frac = s.value / total;
    const len = circ * frac;
    const el = `<circle cx="${cx}" cy="${cx}" r="${r}" fill="none"
      stroke="${s.color || palette[i % palette.length]}" stroke-width="${thickness}"
      stroke-dasharray="${len.toFixed(2)} ${(circ - len).toFixed(2)}"
      stroke-dashoffset="${(-offset).toFixed(2)}"><title>${fmt.esc(s.label)}: ${(frac * 100).toFixed(1)}%</title></circle>`;
    offset += len;
    return el;
  }).join('');
  return `<svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}">
    <g transform="rotate(-90 ${cx} ${cx})">${arcs}</g></svg>`;
}

export const donutPalette = ['#4da3ff', '#22d39a', '#a78bfa', '#ffb545', '#ff5c72', '#4dd0e1',
  '#f06292', '#9ccc65', '#ffa726', '#7986cb', '#4db6ac'];

/* ---------- pillar + factor bars ---------- */

export function pillarBars(pillarScores, weights) {
  const names = [['fundamental', 'Fundamental'], ['technical', 'Technical'], ['sentiment', 'Sentiment']];
  return `<div class="factors">${names.map(([k, label]) => {
    const v = pillarScores?.[k];
    const c = scoreColor(v);
    const w = weights?.[k] ? ` · ${Math.round(weights[k] * 100)}%` : '';
    return `<div class="factor">
      <span class="fl">${label}<span class="faint">${w}</span></span>
      <span class="fbar"><i style="width:${v ?? 0}%;background:${c}"></i></span>
      <span class="fv" style="color:${c}">${v == null ? '—' : v.toFixed(1)}</span>
    </div>`;
  }).join('')}</div>`;
}

/** Renders a pillar's factor list: bar length is the score, colour is direction. */
export function factorList(pillar, { limit = 20 } = {}) {
  const live = (pillar?.factors || []).filter(f => f.score !== null && f.score !== undefined);
  if (!live.length) return '<div class="faint" style="font-size:12px">No factor data available.</div>';
  return `<div class="factors">${live.slice(0, limit).map(f => {
    const pct = Math.round(f.score * 100);
    const c = f.score >= 0.65 ? CSSVar('--up', '#22d39a')
      : f.score >= 0.45 ? CSSVar('--warn', '#ffb545') : CSSVar('--down', '#ff5c72');
    return `<div class="factor" title="${fmt.esc(f.note || '')} · weight ${(f.weight * 100).toFixed(0)}%">
      <span class="fl">${fmt.esc(f.label)}</span>
      <span class="fbar"><i style="width:${pct}%;background:${c}"></i></span>
      <span class="fv">${formatRaw(f.raw, f.fmt)}</span>
    </div>`;
  }).join('')}</div>`;
}

export function formatRaw(raw, kind) {
  if (raw === null || raw === undefined) return '—';
  if (typeof raw === 'string') return fmt.esc(raw.length > 16 ? raw.slice(0, 15) + '…' : raw);
  if (typeof raw === 'boolean') return raw ? 'Yes' : 'No';
  switch (kind) {
    case 'pct': return `${raw.toFixed(1)}%`;
    case 'pp': return `${raw > 0 ? '+' : ''}${raw.toFixed(1)}pp`;
    case 'usd': return fmt.cap(raw);
    case 'x': return `${raw.toFixed(2)}x`;
    case 'ratio': return raw.toFixed(2);
    default: return raw.toFixed(2);
  }
}

/* ---------- confidence dots ---------- */

export function confDots(level) {
  return `<span class="conf-dots">${[1, 2, 3].map(i =>
    `<i class="${i <= (level || 0) ? 'on' : ''}"></i>`).join('')}</span>`;
}

/* ---------- entry/exit ladder ---------- */

export function ladder(plan, price) {
  if (!plan) return '';
  const rows = [];
  [...plan.targets].reverse().forEach(t => rows.push({
    cls: 'target', tier: t.tier, note: t.note, px: t.price,
    right: fmt.pct(t.gain_pct), rightCls: 'pos', rr: t.rr,
  }));
  rows.push({ cls: 'spot', tier: '●', note: 'Current price', px: price, right: '', rightCls: 'dim' });
  plan.entries.slice(1).forEach(e => rows.push({
    cls: 'entry', tier: e.tier, note: e.note, px: e.price,
    right: fmt.pct(e.depth_pct), rightCls: 'dim',
  }));
  rows.push({
    cls: 'stop', tier: 'SL', note: plan.stop.basis, px: plan.stop.price,
    right: fmt.pct(plan.stop.loss_pct), rightCls: 'neg',
  });
  return `<div class="ladder">${rows.map(r => `
    <div class="ladder-row ${r.cls}">
      <span class="tier">${r.tier}</span>
      <span class="note" title="${fmt.esc(r.note || '')}">${fmt.esc(r.note || '')}${
        r.rr ? ` <span class="faint">· ${r.rr}R</span>` : ''}</span>
      <span class="px">${fmt.money(r.px)}</span>
      <span class="pct ${r.rightCls}">${r.right}</span>
    </div>`).join('')}</div>`;
}

/* ---------- volume profile ---------- */

export function volumeProfile(vp, { w = 150, h = 190 } = {}) {
  const hist = vp?.histogram || [];
  if (!hist.length) return '';
  const max = Math.max(...hist.map(b => b.share)) || 1;
  const rowH = h / hist.length;
  const accent = CSSVar('--accent', '#4da3ff');
  const bars = hist.map((b, i) => {
    const bw = (b.share / max) * (w - 44);
    const inVA = vp.value_area_low <= b.price && b.price <= vp.value_area_high;
    const isPOC = Math.abs(b.price - vp.poc) < 1e-9;
    const y = h - (i + 1) * rowH;
    return `<rect x="42" y="${y.toFixed(1)}" width="${Math.max(bw, 0.5).toFixed(1)}"
      height="${Math.max(rowH - 1, 1).toFixed(1)}" rx="1"
      fill="${isPOC ? accent : inVA ? accent : CSSVar('--text-faint', '#5f6b80')}"
      opacity="${isPOC ? 1 : inVA ? 0.55 : 0.25}"><title>$${b.price} · ${b.share}%</title></rect>`;
  }).join('');
  const labels = [hist[0], hist[Math.floor(hist.length / 2)], hist[hist.length - 1]]
    .map((b, i) => `<text x="38" y="${[h - 3, h / 2, 9][i]}" text-anchor="end"
      fill="${CSSVar('--text-faint', '#5f6b80')}" font-size="9"
      font-family="${CSSVar('--mono', 'monospace')}">${b.price}</text>`).join('');
  return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">${bars}${labels}</svg>`;
}

/* ---------- candlestick chart ---------- */

let chartRegistry = new Map();

const DASH = { ytd: 0, low: 2, high: 1 };   // solid, dashed, dotted

export function candleChart(el, { bars, indicators, levels, plan, avwap, events, overlays = {} }) {
  if (!el || !window.LightweightCharts) return null;
  const prev = chartRegistry.get(el);
  if (prev) { try { prev.remove(); } catch (e) { /* already disposed */ } chartRegistry.delete(el); }
  el.innerHTML = '';

  const text = CSSVar('--text-dim', '#97a3b8');
  const grid = CSSVar('--border-soft', '#1a2130');
  const chart = window.LightweightCharts.createChart(el, {
    width: el.clientWidth, height: el.clientHeight || 380,
    layout: { background: { color: 'transparent' }, textColor: text, fontSize: 11,
      fontFamily: CSSVar('--mono', 'monospace') },
    grid: { vertLines: { color: grid }, horzLines: { color: grid } },
    rightPriceScale: { borderColor: CSSVar('--border', '#232c3d'), scaleMargins: { top: 0.08, bottom: 0.26 } },
    timeScale: { borderColor: CSSVar('--border', '#232c3d'), timeVisible: false, rightOffset: 6 },
    crosshair: { mode: 1, vertLine: { color: CSSVar('--accent', '#4da3ff'), width: 1, style: 3 },
      horzLine: { color: CSSVar('--accent', '#4da3ff'), width: 1, style: 3 } },
    handleScroll: true, handleScale: true,
  });

  const up = CSSVar('--up', '#22d39a'), down = CSSVar('--down', '#ff5c72');
  const candles = chart.addCandlestickSeries({
    upColor: up, downColor: down, borderUpColor: up, borderDownColor: down,
    wickUpColor: up, wickDownColor: down,
  });
  const data = (bars || []).filter(b => b.c != null).map(b => ({
    time: b.d, open: b.o, high: b.h, low: b.l, close: b.c,
  }));
  candles.setData(data);

  const volSeries = chart.addHistogramSeries({
    priceFormat: { type: 'volume' }, priceScaleId: 'vol',
    color: 'rgba(125,138,158,.4)',
  });
  chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
  volSeries.setData((bars || []).filter(b => b.c != null).map(b => ({
    time: b.d, value: b.v,
    color: b.c >= b.o ? 'rgba(34,211,154,.32)' : 'rgba(255,92,114,.32)',
  })));

  // Moving-average overlays, aligned to the indicator series timestamps.
  const s = indicators?.series;
  if (s?.t) {
    const dates = s.t.map(t => new Date(t * 1000).toISOString().slice(0, 10));
    const addLine = (key, color, width = 1.5) => {
      if (!overlays[key] || !s[key]) return;
      const line = chart.addLineSeries({ color, lineWidth: width, priceLineVisible: false,
        lastValueVisible: false, crosshairMarkerVisible: false });
      line.setData(dates.map((d, i) => ({ time: d, value: s[key][i] }))
        .filter(p => p.value != null));
    };
    addLine('sma20', '#4da3ff');
    addLine('sma50', '#ffb545');
    addLine('sma200', '#a78bfa', 2);
    addLine('bb_upper', 'rgba(125,138,158,.5)', 1);
    addLine('bb_lower', 'rgba(125,138,158,.5)', 1);
    addLine('vwap', '#4dd0e1', 1);
  }

  // One colour, three dash styles, each named at its right-hand end.
  if (overlays.avwap && avwap?.lines) {
    Object.entries(avwap.lines).forEach(([k, l]) => {
      const line = chart.addLineSeries({ color: '#4dd0e1', lineWidth: 2, lineStyle: DASH[k],
        priceLineVisible: false, lastValueVisible: true, crosshairMarkerVisible: false,
        title: { ytd: 'AVWAP YTD', low: 'AVWAP low', high: 'AVWAP high' }[k] });
      line.setData(l.series);
    });
  }
  if (overlays.events && events?.length) {
    candles.setMarkers(events.map(e => ({
      time: e.date, position: e.side === 'up' ? 'belowBar' : 'aboveBar',
      shape: e.side === 'up' ? 'arrowUp' : 'arrowDown', color: e.side === 'up' ? up : down, text: e.tag,
    })));
  }

  // Trade plan drawn as price lines: entries, targets, stop.
  if (plan && overlays.plan !== false) {
    const lines = [
      ...plan.targets.map(t => ({ price: t.price, color: up, title: `${t.tier} ${t.price}`, style: 2 })),
      ...plan.entries.slice(1).map(e => ({ price: e.price, color: CSSVar('--accent', '#4da3ff'),
        title: `${e.tier} ${e.price}`, style: 2 })),
      { price: plan.stop.price, color: down, title: `STOP ${plan.stop.price}`, style: 0 },
    ];
    lines.forEach(l => candles.createPriceLine({
      price: l.price, color: l.color, lineWidth: 1, lineStyle: l.style,
      axisLabelVisible: true, title: l.title,
    }));
  }

  // Support/resistance zones, capped to the strongest few so the chart stays readable.
  if (levels && overlays.levels) {
    const zones = [...(levels.supports || []).slice(0, 3), ...(levels.resistances || []).slice(0, 3)]
      .filter(z => z.strength >= 2);
    zones.forEach(z => candles.createPriceLine({
      price: z.price, color: z.kind === 'support' ? 'rgba(34,211,154,.45)' : 'rgba(255,92,114,.45)',
      lineWidth: 1, lineStyle: 3, axisLabelVisible: false,
      title: `${z.kind === 'support' ? 'S' : 'R'} ${z.strength}×`,
    }));
  }

  chart.timeScale().fitContent();
  const ro = new ResizeObserver(() => chart.applyOptions({ width: el.clientWidth }));
  ro.observe(el);
  chartRegistry.set(el, { remove: () => { ro.disconnect(); chart.remove(); } });
  return chart;
}

/** Small standalone RSI / MACD pane under the main chart. */
export function indicatorPane(el, indicators, kind = 'rsi') {
  if (!el || !window.LightweightCharts || !indicators?.series?.t) return;
  const prev = chartRegistry.get(el);
  if (prev) { try { prev.remove(); } catch (e) { /* disposed */ } chartRegistry.delete(el); }
  el.innerHTML = '';
  const s = indicators.series;
  const dates = s.t.map(t => new Date(t * 1000).toISOString().slice(0, 10));
  const chart = window.LightweightCharts.createChart(el, {
    width: el.clientWidth, height: el.clientHeight || 110,
    layout: { background: { color: 'transparent' }, textColor: CSSVar('--text-faint', '#5f6b80'),
      fontSize: 10, fontFamily: CSSVar('--mono', 'monospace') },
    grid: { vertLines: { color: 'transparent' }, horzLines: { color: CSSVar('--border-soft', '#1a2130') } },
    rightPriceScale: { borderColor: CSSVar('--border', '#232c3d') },
    timeScale: { visible: false, borderColor: CSSVar('--border', '#232c3d') },
    crosshair: { mode: 1 },
  });
  if (kind === 'rsi') {
    const line = chart.addLineSeries({ color: '#a78bfa', lineWidth: 1.5, priceLineVisible: false });
    line.setData(dates.map((d, i) => ({ time: d, value: s.rsi[i] })).filter(p => p.value != null));
    [30, 70].forEach(lvl => line.createPriceLine({
      price: lvl, color: lvl === 70 ? 'rgba(255,92,114,.4)' : 'rgba(34,211,154,.4)',
      lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: String(lvl) }));
  } else {
    const hist = chart.addHistogramSeries({ priceLineVisible: false });
    hist.setData(dates.map((d, i) => ({
      time: d, value: s.macd_hist[i],
      color: s.macd_hist[i] >= 0 ? 'rgba(34,211,154,.65)' : 'rgba(255,92,114,.65)',
    })).filter(p => p.value != null));
    const ml = chart.addLineSeries({ color: '#4da3ff', lineWidth: 1.5, priceLineVisible: false });
    ml.setData(dates.map((d, i) => ({ time: d, value: s.macd[i] })).filter(p => p.value != null));
    const sl = chart.addLineSeries({ color: '#ffb545', lineWidth: 1.5, priceLineVisible: false });
    sl.setData(dates.map((d, i) => ({ time: d, value: s.macd_signal[i] })).filter(p => p.value != null));
  }
  chart.timeScale().fitContent();
  const ro = new ResizeObserver(() => chart.applyOptions({ width: el.clientWidth }));
  ro.observe(el);
  chartRegistry.set(el, { remove: () => { ro.disconnect(); chart.remove(); } });
}

export function disposeCharts(root) {
  chartRegistry.forEach((c, el) => {
    if (!root || root.contains(el)) {
      try { c.remove(); } catch (e) { /* disposed */ }
      chartRegistry.delete(el);
    }
  });
}

/* ---------- market gauges ---------- */

// Fear & Greed uses its own palette rather than scoreColor(): on this scale a
// low reading is fear (red) and a high reading is greed (green), but *both*
// extremes are warnings, so the ends are saturated and the middle is neutral.
const FG_BANDS = [
  { to: 25,  color: '#e0484f', label: 'Extreme fear' },
  { to: 45,  color: '#e8834a', label: 'Fear' },
  { to: 55,  color: '#8a93a6', label: 'Neutral' },
  { to: 75,  color: '#4cb87a', label: 'Greed' },
  { to: 100, color: '#26d07c', label: 'Extreme greed' },
];

export function fgColor(score) {
  if (score === null || score === undefined) return CSSVar('--text-faint', '#5f6b80');
  return (FG_BANDS.find(b => score <= b.to) || FG_BANDS[4]).color;
}

/** Semicircular dial, 180° sweep, five coloured bands and a needle. */
export function fearGreedDial(score, rating, { size = 210 } = {}) {
  const w = size, h = size * 0.60;
  const cx = w / 2, cy = h - 6;
  const r = w * 0.40, thickness = size * 0.075;
  const has = score !== null && score !== undefined;
  const val = has ? Math.max(0, Math.min(100, score)) : 0;

  // 0 -> 180° (left), 100 -> 0° (right)
  const angle = v => Math.PI * (1 - v / 100);
  const pt = (v, rad) => [cx + rad * Math.cos(angle(v)), cy - rad * Math.sin(angle(v))];

  let from = 0;
  const arcs = FG_BANDS.map(b => {
    const [x0, y0] = pt(from, r);
    const [x1, y1] = pt(b.to, r);
    const large = (b.to - from) > 50 ? 1 : 0;
    from = b.to;
    return `<path d="M ${x0} ${y0} A ${r} ${r} 0 ${large} 1 ${x1} ${y1}"
      fill="none" stroke="${b.color}" stroke-width="${thickness}" stroke-linecap="butt" opacity="0.9"/>`;
  }).join('');

  const [nx, ny] = pt(val, r - thickness * 0.7);
  const [hx, hy] = pt(val, r * 0.78);
  const col = fgColor(has ? val : null);

  // tick labels at the band boundaries
  const ticks = [0, 25, 50, 75, 100].map(v => {
    const [tx, ty] = pt(v, r + thickness * 0.85);
    return `<text x="${tx}" y="${ty}" text-anchor="middle" dominant-baseline="middle"
      fill="${CSSVar('--text-faint', '#5f6b80')}" font-family="${CSSVar('--mono', 'monospace')}"
      font-size="${size * 0.045}">${v}</text>`;
  }).join('');

  return `<svg width="${w}" height="${h + size * 0.19}" viewBox="0 0 ${w} ${h + size * 0.19}"
      role="img" aria-label="Fear and Greed ${has ? Math.round(val) : 'unavailable'}">
    ${arcs}${ticks}
    ${has ? `<line x1="${hx}" y1="${hy}" x2="${nx}" y2="${ny}" stroke="${col}"
      stroke-width="${size * 0.022}" stroke-linecap="round"/>` : ''}
    <text x="${cx}" y="${cy - size * 0.10}" text-anchor="middle" fill="${col}"
      font-family="${CSSVar('--mono', 'monospace')}" font-size="${size * 0.20}" font-weight="700">
      ${has ? Math.round(val) : '—'}</text>
    <text x="${cx}" y="${cy + size * 0.115}" text-anchor="middle" fill="${col}"
      font-family="${CSSVar('--sans', 'sans-serif')}" font-size="${size * 0.062}"
      font-weight="650" letter-spacing="0.7">${fmt.esc(rating || '').toUpperCase()}</text>
  </svg>`;
}

/** Bull / neutral / bear as one proportional bar. */
export function sentimentBar(bull, neutral, bear, { w = 300, h = 30 } = {}) {
  const total = (bull || 0) + (neutral || 0) + (bear || 0);
  if (!total) return `<svg width="${w}" height="${h}"></svg>`;
  const segs = [
    { v: bull, color: CSSVar('--up', '#26d07c'), label: 'Bull' },
    { v: neutral, color: CSSVar('--text-faint', '#5f6b80'), label: 'Neutral' },
    { v: bear, color: CSSVar('--down', '#e0484f'), label: 'Bear' },
  ];
  let x = 0;
  const parts = segs.map(s => {
    const sw = ((s.v || 0) / total) * w;
    const el = `<g><rect x="${x}" y="0" width="${Math.max(sw - 1.5, 0)}" height="${h}" rx="3"
      fill="${s.color}" opacity="0.85"/>
      ${sw > 44 ? `<text x="${x + sw / 2}" y="${h / 2}" text-anchor="middle" dominant-baseline="middle"
        fill="#fff" font-family="${CSSVar('--mono', 'monospace')}" font-size="11"
        font-weight="650">${(s.v || 0).toFixed(1)}%</text>` : ''}</g>`;
    x += sw;
    return el;
  }).join('');
  return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">${parts}</svg>`;
}

/**
 * Where a value sits inside its own historical range.
 * Log-scaled because CAPE's distribution is heavily right-skewed — on a linear
 * axis 145 years of readings bunch into the left third and the marker is
 * unreadable.
 */
export function percentileBar(value, min, max, median, { w = 300, h = 34, logScale = true } = {}) {
  if (value === null || value === undefined || min === null || max === null || max <= min) {
    return `<svg width="${w}" height="${h}"></svg>`;
  }
  const f = v => (logScale && v > 0 ? Math.log(v) : v);
  const lo = f(min), hi = f(max);
  const pos = v => ((f(Math.max(v, min)) - lo) / (hi - lo || 1)) * (w - 4) + 2;
  const barY = h - 14, barH = 7;
  const x = pos(value), mx = median != null ? pos(median) : null;

  return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">
    <defs><linearGradient id="pctg" x1="0" x2="1">
      <stop offset="0" stop-color="${CSSVar('--up', '#26d07c')}" stop-opacity="0.55"/>
      <stop offset="0.5" stop-color="${CSSVar('--text-faint', '#5f6b80')}" stop-opacity="0.45"/>
      <stop offset="1" stop-color="${CSSVar('--down', '#e0484f')}" stop-opacity="0.75"/>
    </linearGradient></defs>
    <rect x="2" y="${barY}" width="${w - 4}" height="${barH}" rx="3.5" fill="url(#pctg)"/>
    ${mx !== null ? `<line x1="${mx}" y1="${barY - 3}" x2="${mx}" y2="${barY + barH + 3}"
      stroke="${CSSVar('--text-faint', '#5f6b80')}" stroke-width="1.5" stroke-dasharray="2 2"/>
      <text x="${mx}" y="${h - 1}" text-anchor="middle" fill="${CSSVar('--text-faint', '#5f6b80')}"
        font-family="${CSSVar('--mono', 'monospace')}" font-size="8.5">med ${fmt.num(median, 1)}</text>` : ''}
    <polygon points="${x},${barY - 4} ${x - 4.5},${barY - 11} ${x + 4.5},${barY - 11}"
      fill="${CSSVar('--text', '#e6ecf5')}"/>
    <text x="2" y="9" fill="${CSSVar('--text-faint', '#5f6b80')}"
      font-family="${CSSVar('--mono', 'monospace')}" font-size="8.5">${fmt.num(min, 1)}</text>
    <text x="${w - 2}" y="9" text-anchor="end" fill="${CSSVar('--text-faint', '#5f6b80')}"
      font-family="${CSSVar('--mono', 'monospace')}" font-size="8.5">${fmt.num(max, 1)}</text>
  </svg>`;
}

/** Zero-centred bar for a signed value such as the AAII bull-bear spread. */
export function divergingBar(value, range, { w = 300, h = 22 } = {}) {
  const lim = Math.max(Math.abs(range || 30), Math.abs(value || 0), 5);
  const mid = w / 2;
  const half = (Math.min(Math.abs(value || 0), lim) / lim) * (mid - 2);
  const pos = (value || 0) >= 0;
  const col = pos ? CSSVar('--up', '#26d07c') : CSSVar('--down', '#e0484f');
  return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">
    <rect x="2" y="${h / 2 - 4}" width="${w - 4}" height="8" rx="4"
      fill="${CSSVar('--bg-active', '#161b26')}"/>
    <rect x="${pos ? mid : mid - half}" y="${h / 2 - 4}" width="${half}" height="8" rx="4" fill="${col}"/>
    <line x1="${mid}" y1="2" x2="${mid}" y2="${h - 2}"
      stroke="${CSSVar('--text-faint', '#5f6b80')}" stroke-width="1"/>
  </svg>`;
}
