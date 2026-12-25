"""Three-pillar scoring: fundamental, technical, sentiment -> composite -> rating.

Every pillar returns not just a number but the factor breakdown that produced it,
so the dashboard can show *why* a name scored what it did rather than asking the
user to trust an opaque 0-100. Missing inputs are skipped and the pillar is
renormalised over the factors that were actually available, with `coverage`
reporting how much of the model had data behind it.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from ..config import load_config

RATING_BANDS = [
    (80, "STRONG BUY", "strong-buy"),
    (68, "BUY", "buy"),
    (56, "ACCUMULATE", "accumulate"),
    (44, "HOLD", "hold"),
    (32, "TRIM", "trim"),
    (0,  "SELL", "sell"),
]


def _num(x) -> Optional[float]:
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(v) or math.isinf(v)) else v


def _band(value: Optional[float], thresholds: List[tuple], reverse: bool = False) -> Optional[float]:
    """Map a raw metric to 0-1 via ordered (cutoff, score) pairs.

    thresholds are given best-first; reverse=True means lower values are better.
    """
    v = _num(value)
    if v is None:
        return None
    for cutoff, score in thresholds:
        if (v <= cutoff) if reverse else (v >= cutoff):
            return score
    return 0.0


class Pillar:
    """Accumulates weighted factors and renormalises over what was available."""

    def __init__(self, name: str):
        self.name = name
        self.factors: List[Dict[str, Any]] = []

    def add(self, label: str, raw: Any, score: Optional[float], weight: float,
            note: str = "", fmt: str = "") -> None:
        self.factors.append({
            "label": label, "raw": _num(raw) if isinstance(raw, (int, float)) else raw,
            "score": None if score is None else round(score, 3),
            "weight": weight, "note": note, "fmt": fmt,
            "points": None if score is None else round(score * weight * 100, 1),
            "max_points": round(weight * 100, 1),
        })

    def result(self) -> Dict[str, Any]:
        live = [f for f in self.factors if f["score"] is not None]
        total_w = sum(f["weight"] for f in live)
        possible = sum(f["weight"] for f in self.factors)
        score = (sum(f["score"] * f["weight"] for f in live) / total_w * 100) if total_w else None
        return {
            "pillar": self.name,
            "score": round(score, 1) if score is not None else None,
            "coverage": round(total_w / possible, 2) if possible else 0.0,
            "factors_available": len(live),
            "factors_total": len(self.factors),
            "factors": self.factors,
        }


# --------------------------------------------------------------------------
# fundamental
# --------------------------------------------------------------------------

def fundamental_score(profile: Dict[str, Any], fundamentals: Dict[str, Any],
                      earnings: Dict[str, Any]) -> Dict[str, Any]:
    p = Pillar("fundamental")
    prof = profile or {}

    rev_growth = _num(prof.get("revenueGrowth"))
    if rev_growth is not None:
        rev_growth *= 100
    p.add("Revenue growth (YoY)", rev_growth,
          _band(rev_growth, [(30, 1.0), (20, 0.88), (12, 0.72), (6, 0.55), (2, 0.38), (0, 0.22)]),
          0.16, "Top line expansion", "pct")

    earn_growth = _num(prof.get("earningsGrowth"))
    if earn_growth is not None:
        earn_growth *= 100
    p.add("Earnings growth (YoY)", earn_growth,
          _band(earn_growth, [(30, 1.0), (18, 0.85), (10, 0.68), (4, 0.5), (0, 0.32)]),
          0.12, "Bottom line expansion", "pct")

    gross = _num(prof.get("grossMargins"))
    if gross is not None:
        gross *= 100
    p.add("Gross margin", gross,
          _band(gross, [(60, 1.0), (45, 0.85), (33, 0.68), (22, 0.5), (12, 0.3)]),
          0.09, "Pricing power", "pct")

    op = _num(prof.get("operatingMargins"))
    if op is not None:
        op *= 100
    p.add("Operating margin", op,
          _band(op, [(28, 1.0), (18, 0.85), (11, 0.66), (5, 0.45), (0, 0.25)]),
          0.10, "Operating efficiency", "pct")

    roe = _num(prof.get("returnOnEquity"))
    if roe is not None:
        roe *= 100
    p.add("Return on equity", roe,
          _band(roe, [(25, 1.0), (18, 0.86), (12, 0.7), (7, 0.5), (0, 0.28)]),
          0.09, "Capital productivity", "pct")

    # FCF yield beats a raw FCF number: it is comparable across market caps.
    fcf, mcap = _num(prof.get("freeCashflow")), _num(prof.get("marketCap"))
    fcf_yield = (fcf / mcap * 100) if (fcf and mcap) else None
    p.add("FCF yield", fcf_yield,
          _band(fcf_yield, [(6, 1.0), (4, 0.86), (2.5, 0.7), (1, 0.52), (0, 0.32)]),
          0.11, "Cash generation vs price", "pct")

    de = _num(prof.get("debtToEquity"))
    p.add("Debt / equity", de,
          _band(de, [(30, 1.0), (60, 0.85), (100, 0.68), (170, 0.45), (260, 0.25)], reverse=True),
          0.08, "Balance sheet leverage", "ratio")

    cr = _num(prof.get("currentRatio"))
    p.add("Current ratio", cr,
          _band(cr, [(2.2, 1.0), (1.6, 0.85), (1.2, 0.66), (1.0, 0.48), (0.7, 0.28)]),
          0.05, "Short-term solvency", "ratio")

    pe = _num(prof.get("trailingPE")) or _num(prof.get("forwardPE"))
    p.add("P/E", pe,
          _band(pe, [(12, 1.0), (18, 0.85), (26, 0.68), (40, 0.48), (65, 0.28)], reverse=True)
          if (pe and pe > 0) else (0.15 if pe is not None else None),
          0.09, "Earnings valuation", "ratio")

    peg = _num(prof.get("trailingPegRatio")) or _num(prof.get("pegRatio"))
    p.add("PEG ratio", peg,
          _band(peg, [(1.0, 1.0), (1.5, 0.82), (2.0, 0.62), (3.0, 0.4), (4.5, 0.2)], reverse=True)
          if (peg and peg > 0) else None,
          0.06, "Growth-adjusted valuation", "ratio")

    ps = _num(prof.get("priceToSalesTrailing12Months"))
    p.add("Price / sales", ps,
          _band(ps, [(1.5, 1.0), (3, 0.84), (6, 0.65), (11, 0.42), (20, 0.2)], reverse=True)
          if (ps and ps > 0) else None,
          0.05, "Revenue valuation", "ratio")

    beat = _num((earnings or {}).get("beat_rate"))
    p.add("Earnings beat rate", beat,
          _band(beat, [(85, 1.0), (70, 0.85), (55, 0.65), (40, 0.45), (0, 0.25)]),
          0.05, "Execution vs consensus", "pct")

    # Quarterly revenue trajectory from the filed statements: a direct read on
    # acceleration that the summary profile fields do not carry.
    q = ((fundamentals or {}).get("quarterly") or {}).get("revenue") or []
    q = [v for v in q if _num(v)]
    accel = None
    if len(q) >= 5:
        recent = (q[0] / q[1] - 1) * 100 if q[1] else None
        prior = (q[1] / q[2] - 1) * 100 if q[2] else None
        year_ago = (q[0] / q[4] - 1) * 100 if q[4] else None
        if recent is not None and prior is not None:
            accel = recent - prior
        if year_ago is not None:
            p.add("Revenue YoY (filed)", year_ago,
                  _band(year_ago, [(30, 1.0), (18, 0.85), (10, 0.68), (3, 0.48), (0, 0.28)]),
                  0.08, "From quarterly statements", "pct")
    p.add("Revenue acceleration", accel,
          _band(accel, [(5, 1.0), (1, 0.8), (-1, 0.6), (-5, 0.4), (-15, 0.2)]),
          0.06, "QoQ growth vs prior quarter", "pp")

    return p.result()


# --------------------------------------------------------------------------
# technical
# --------------------------------------------------------------------------

def technical_score(ind: Dict[str, Any], horizon: str = "position") -> Dict[str, Any]:
    p = Pillar("technical")
    if not ind or not ind.get("ok"):
        return p.result()

    price = ind["price"]
    sma, trend = ind.get("sma", {}), ind.get("trend", {})
    swing = horizon == "swing"

    stack = 0.5
    if trend.get("stacked_bullish"):
        stack = 1.0
    elif trend.get("stacked_bearish"):
        stack = 0.0
    elif trend.get("above_200dma"):
        stack = 0.7
    elif sma.get("sma200"):
        stack = 0.3
    p.add("MA stack", trend.get("label"), stack, 0.15 if not swing else 0.13,
          "Price vs 20/50/200-day", "text")

    s200 = _num(sma.get("sma200"))
    dist200 = ((price / s200 - 1) * 100) if s200 else None
    p.add("Distance to 200-day", dist200,
          _band(dist200, [(3, 1.0), (0, 0.82), (-5, 0.55), (-12, 0.32), (-25, 0.15)]),
          0.08, "Long-term trend position", "pct")

    p.add("Golden cross", trend.get("golden_cross"),
          1.0 if trend.get("golden_cross") else 0.25, 0.05,
          "50-day above 200-day", "bool")

    rsi = _num(ind.get("rsi"))
    # Mid-to-upper RSI is the constructive zone; overbought and oversold both
    # score down, for different reasons.
    rsi_score = None
    if rsi is not None:
        if rsi >= 80:
            rsi_score = 0.25
        elif rsi >= 70:
            rsi_score = 0.55
        elif rsi >= 55:
            rsi_score = 1.0
        elif rsi >= 45:
            rsi_score = 0.75
        elif rsi >= 35:
            rsi_score = 0.5
        elif rsi >= 25:
            rsi_score = 0.35
        else:
            rsi_score = 0.45   # washed out: poor trend, but a bounce candidate
    p.add("RSI (14)", rsi, rsi_score, 0.12 if swing else 0.10, "Momentum zone", "num")

    hist, hist_prev = _num(ind.get("macd_hist")), _num(ind.get("macd_hist_prev"))
    macd_score = None
    if hist is not None:
        rising = hist_prev is not None and hist > hist_prev
        if hist > 0:
            macd_score = 1.0 if rising else 0.75
        else:
            macd_score = 0.45 if rising else 0.18
    p.add("MACD histogram", hist, macd_score, 0.12 if swing else 0.09,
          "Momentum direction", "num")

    adx = _num(ind.get("adx"))
    plus_di, minus_di = _num(ind.get("plus_di")), _num(ind.get("minus_di"))
    adx_score = None
    if adx is not None:
        bullish_di = (plus_di or 0) > (minus_di or 0)
        strength = _band(adx, [(35, 1.0), (25, 0.85), (20, 0.6), (15, 0.4), (0, 0.25)]) or 0.25
        adx_score = strength if bullish_di else (1 - strength) * 0.6
    p.add("ADX / directional", adx, adx_score, 0.09,
          "Trend strength and direction", "num")

    rng = _num(ind.get("range_position"))
    # Upper range is strength, but the very top is extended; the bottom decile is
    # where broken names live.
    rng_score = None
    if rng is not None:
        if rng >= 92:
            rng_score = 0.72
        elif rng >= 70:
            rng_score = 1.0
        elif rng >= 50:
            rng_score = 0.78
        elif rng >= 30:
            rng_score = 0.5
        elif rng >= 12:
            rng_score = 0.32
        else:
            rng_score = 0.2
    p.add("52-week range position", rng, rng_score, 0.10,
          "Where price sits in its year", "pct")

    relvol = _num(ind.get("rel_volume"))
    p.add("Relative volume", relvol,
          _band(relvol, [(2.0, 1.0), (1.3, 0.85), (0.9, 0.62), (0.6, 0.42), (0, 0.28)]),
          0.07 if swing else 0.05, "Today vs 20-day average", "x")

    obv = _num(ind.get("obv_slope_20"))
    p.add("OBV slope (20d)", obv,
          _band(obv, [(8, 1.0), (2, 0.82), (-2, 0.55), (-8, 0.32), (-20, 0.15)]),
          0.07, "Volume-weighted accumulation", "pct")

    r = ind.get("returns", {})
    mom = _num(r.get("3m"))
    p.add("3-month return", mom,
          _band(mom, [(25, 1.0), (12, 0.86), (4, 0.68), (-3, 0.48), (-15, 0.25)]),
          0.09 if swing else 0.08, "Intermediate momentum", "pct")

    mom1 = _num(r.get("1m"))
    p.add("1-month return", mom1,
          _band(mom1, [(12, 1.0), (5, 0.85), (0, 0.65), (-6, 0.42), (-15, 0.2)]),
          0.08 if swing else 0.05, "Short-term momentum", "pct")

    bbp = _num(ind.get("bb_pct"))
    bb_score = None
    if bbp is not None:
        if bbp >= 100:
            bb_score = 0.4          # riding the upper band: extended
        elif bbp >= 60:
            bb_score = 0.9
        elif bbp >= 40:
            bb_score = 0.7
        elif bbp >= 15:
            bb_score = 0.45
        else:
            bb_score = 0.35
    p.add("Bollinger %B", bbp, bb_score, 0.05, "Position in the band", "pct")

    atrp = _num(ind.get("atr_pct"))
    p.add("ATR %", atrp,
          _band(atrp, [(1.5, 1.0), (2.5, 0.85), (4, 0.62), (6, 0.4), (9, 0.2)], reverse=True),
          0.04, "Daily volatility (lower is calmer)", "pct")

    return p.result()


# --------------------------------------------------------------------------
# sentiment
# --------------------------------------------------------------------------

def sentiment_score(analysts: Dict[str, Any], insiders: Dict[str, Any],
                    social: Dict[str, Any], news: Dict[str, Any],
                    profile: Dict[str, Any], options: Dict[str, Any]) -> Dict[str, Any]:
    p = Pillar("sentiment")
    a, prof = analysts or {}, profile or {}

    bullish = _num(a.get("bullish_pct"))
    p.add("Analyst bullish %", bullish,
          _band(bullish, [(80, 1.0), (65, 0.85), (50, 0.65), (35, 0.42), (0, 0.2)]),
          0.18, f"{a.get('total') or 0} analysts covering", "pct")

    target = (a.get("target") or {}).get("mean") or prof.get("targetMeanPrice")
    price = _num(prof.get("currentPrice")) or _num((a.get("target") or {}).get("current"))
    upside = ((_num(target) / price - 1) * 100) if (_num(target) and price) else None
    p.add("Price target upside", upside,
          _band(upside, [(30, 1.0), (18, 0.88), (10, 0.72), (2, 0.52), (-8, 0.28)]),
          0.16, "Consensus target vs spot", "pct")

    # Recent rating actions carry more information than a stale consensus count.
    actions = a.get("actions") or []
    net_action = None
    if actions:
        ups = sum(1 for x in actions[:8] if (x.get("action") or "").lower() in ("up", "init")
                  or "upgrade" in (x.get("action") or "").lower())
        downs = sum(1 for x in actions[:8] if "down" in (x.get("action") or "").lower())
        net_action = ups - downs
    p.add("Recent rating actions", net_action,
          _band(net_action, [(3, 1.0), (1, 0.8), (0, 0.6), (-2, 0.35), (-5, 0.15)]),
          0.08, "Upgrades minus downgrades", "num")

    ins = insiders or {}
    net_val = _num(ins.get("net_value"))
    ins_score = None
    if net_val is not None and (ins.get("buy_count") or ins.get("sell_count")):
        total_val = abs(_num(ins.get("buy_value")) or 0) + abs(_num(ins.get("sell_value")) or 0)
        ratio = (net_val / total_val) if total_val else 0
        ins_score = min(1.0, max(0.0, 0.5 + ratio * 0.5))
    p.add("Insider net flow", net_val, ins_score, 0.13,
          f"{ins.get('buy_count', 0)} buys / {ins.get('sell_count', 0)} sells", "usd")

    mspr = _num((social or {}).get("mspr"))
    p.add("Insider MSPR", mspr,
          _band(mspr, [(40, 1.0), (10, 0.8), (0, 0.6), (-20, 0.35), (-50, 0.15)]),
          0.05, "Finnhub monthly purchase ratio", "num")

    reddit_vel = _num((social or {}).get("reddit_velocity"))
    reddit_mentions = _num((social or {}).get("reddit_mentions"))
    # Attention is a real signal but a weak one, and a parabolic mention spike is
    # as often a top as a start — hence the capped upper band.
    vel_score = None
    if reddit_vel is not None:
        if reddit_vel >= 200:
            vel_score = 0.7
        elif reddit_vel >= 60:
            vel_score = 1.0
        elif reddit_vel >= 10:
            vel_score = 0.8
        elif reddit_vel >= -20:
            vel_score = 0.6
        else:
            vel_score = 0.4
    p.add("Reddit mention velocity", reddit_vel, vel_score, 0.07,
          f"{int(reddit_mentions)} mentions/24h" if reddit_mentions else "Retail attention", "pct")

    st_bull = _num((social or {}).get("stocktwits_bull_pct"))
    p.add("StockTwits bull %", st_bull,
          _band(st_bull, [(75, 1.0), (60, 0.82), (45, 0.6), (30, 0.4), (0, 0.22)]),
          0.07, "Tagged message tone", "pct")

    news_score = _num((news or {}).get("score_0_100"))
    p.add("News tone", news_score,
          _band(news_score, [(75, 1.0), (60, 0.82), (45, 0.6), (30, 0.4), (0, 0.22)]),
          0.10, f"{(news or {}).get('articles', 0)} headlines scanned", "pct")

    short = _num(prof.get("shortPercentOfFloat"))
    if short is not None:
        short *= 100
    # Mild contrarian read: heavy short interest is a risk, but a modest float
    # short in an uptrend is fuel.
    p.add("Short interest (% float)", short,
          _band(short, [(2, 0.8), (5, 1.0), (10, 0.7), (18, 0.4), (30, 0.2)], reverse=True),
          0.06, "Bearish positioning", "pct")

    pc = _num((options or {}).get("put_call_oi"))
    p.add("Put/call OI", pc,
          _band(pc, [(0.6, 1.0), (0.9, 0.8), (1.2, 0.58), (1.8, 0.35), (3, 0.18)], reverse=True),
          0.06, "Front-month options skew", "ratio")

    inst = _num(prof.get("heldPercentInstitutions"))
    if inst is not None:
        inst *= 100
    p.add("Institutional ownership", inst,
          _band(inst, [(70, 1.0), (55, 0.85), (40, 0.68), (20, 0.45), (0, 0.25)]),
          0.04, "Professional sponsorship", "pct")

    return p.result()


# --------------------------------------------------------------------------
# composite
# --------------------------------------------------------------------------

def rating_for(score: Optional[float]) -> Dict[str, str]:
    if score is None:
        return {"label": "NO DATA", "slug": "nodata"}
    for cutoff, label, slug in RATING_BANDS:
        if score >= cutoff:
            return {"label": label, "slug": slug}
    return {"label": "SELL", "slug": "sell"}


def composite(fund: Dict[str, Any], tech: Dict[str, Any], sent: Dict[str, Any],
              horizon: str = "position") -> Dict[str, Any]:
    weights = (load_config().get("scoring") or {}).get(horizon) \
        or {"fundamental": 0.40, "technical": 0.30, "sentiment": 0.30}

    parts = {"fundamental": fund, "technical": tech, "sentiment": sent}
    live = {k: v for k, v in parts.items() if v.get("score") is not None}
    if not live:
        return {"score": None, "rating": rating_for(None), "horizon": horizon,
                "weights": weights, "confidence": {"label": "None", "level": 0},
                "coverage": 0.0, "effective_coverage": 0.0}

    total_w = sum(weights.get(k, 0) for k in live)
    all_w = sum(weights.values()) or 1.0
    raw = sum(live[k]["score"] * weights.get(k, 0) for k in live) / total_w if total_w else None

    scores = [v["score"] for v in live.values()]
    spread = (max(scores) - min(scores)) if len(scores) > 1 else 0
    avg_coverage = sum(v.get("coverage", 0) for v in live.values()) / len(live)

    # Effective coverage combines two kinds of missingness: whole pillars that
    # produced nothing, and factors missing inside the pillars that did.
    pillar_coverage = total_w / all_w
    effective = pillar_coverage * avg_coverage

    # Shrink toward the neutral midpoint in proportion to what we could not see.
    # Without this a name whose fundamentals failed to load is scored on
    # technicals and sentiment alone and outranks fully-covered peers — the
    # model rewards absence rather than quality.
    shrink = 0.55 + 0.45 * effective
    score = 50 + (raw - 50) * shrink if raw is not None else None

    # Confidence is agreement between pillars, discounted by coverage. Bands are
    # calibrated to the observed spread distribution across a full scan (median
    # spread ~30 across three independent 0-100 pillars), not to an assumption
    # that independent models should agree closely.
    if len(live) < 2 or effective < 0.40:
        conf_label, conf_level = "Weak", 1
    elif spread <= 20 and len(live) == 3 and effective >= 0.70:
        conf_label, conf_level = "Strong", 3
    elif spread <= 35 and effective >= 0.55:
        conf_label, conf_level = "Moderate", 2
    else:
        conf_label, conf_level = "Weak", 1

    return {
        "score": round(score, 1) if score is not None else None,
        "raw_score": round(raw, 1) if raw is not None else None,
        "rating": rating_for(score),
        "horizon": horizon,
        "weights": weights,
        "pillar_scores": {k: v.get("score") for k, v in parts.items()},
        "pillar_coverage": {k: v.get("coverage") for k, v in parts.items()},
        "missing_pillars": [k for k in parts if k not in live],
        "spread": round(spread, 1),
        "coverage": round(avg_coverage, 2),
        "effective_coverage": round(effective, 2),
        "shrink": round(shrink, 3),
        "confidence": {"label": conf_label, "level": conf_level},
    }


def top_factors(pillars: List[Dict[str, Any]], n: int = 5) -> Dict[str, List[Dict]]:
    """The factors that actually moved the score — the UI's catalysts and risks."""
    scored = []
    for pil in pillars:
        for f in pil.get("factors", []):
            if f.get("score") is None:
                continue
            scored.append({**f, "pillar": pil["pillar"],
                           "impact": (f["score"] - 0.5) * f["weight"]})
    bulls = sorted([f for f in scored if f["impact"] > 0], key=lambda f: -f["impact"])[:n]
    bears = sorted([f for f in scored if f["impact"] < 0], key=lambda f: f["impact"])[:n]
    return {"catalysts": bulls, "risks": bears}
