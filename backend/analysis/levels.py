"""Support/resistance discovery and the entry/exit ladder.

Levels come from four independent methods — swing pivots, Fibonacci projections
from the dominant swing, classic floor-trader pivots, and volume-profile nodes.
Agreement between methods is what makes a level worth trading, so `confluence`
clusters them and scores each zone by how many methods land on it.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from .indicators import atr


def _f(x) -> Optional[float]:
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(v) or math.isinf(v)) else round(v, 2)


# --------------------------------------------------------------------------
# swings
# --------------------------------------------------------------------------

def swing_points(df: pd.DataFrame, left: int = 5, right: int = 5) -> Dict[str, List[Dict]]:
    """Fractal swing highs/lows: a bar that is the extreme of its +/- window."""
    highs, lows = [], []
    h, l = df["High"].values, df["Low"].values
    n = len(df)
    for i in range(left, n - right):
        win_h = h[i - left:i + right + 1]
        win_l = l[i - left:i + right + 1]
        if h[i] == win_h.max() and (win_h == h[i]).sum() == 1:
            highs.append({"i": i, "date": df.index[i].strftime("%Y-%m-%d"), "price": _f(h[i])})
        if l[i] == win_l.min() and (win_l == l[i]).sum() == 1:
            lows.append({"i": i, "date": df.index[i].strftime("%Y-%m-%d"), "price": _f(l[i])})
    return {"highs": highs, "lows": lows}


def dominant_swing(df: pd.DataFrame, lookback: int = 120) -> Dict[str, Any]:
    """The most recent meaningful leg, used as the Fibonacci anchor."""
    sub = df.tail(lookback)
    if len(sub) < 20:
        return {}
    hi_idx = sub["High"].idxmax()
    lo_idx = sub["Low"].idxmin()
    hi, lo = float(sub["High"].max()), float(sub["Low"].min())
    up = lo_idx < hi_idx   # low came first -> the leg is upward
    return {
        "high": _f(hi), "low": _f(lo),
        "high_date": hi_idx.strftime("%Y-%m-%d"), "low_date": lo_idx.strftime("%Y-%m-%d"),
        "direction": "up" if up else "down",
        "range": _f(hi - lo),
        "range_pct": _f((hi - lo) / lo * 100) if lo else None,
    }


# --------------------------------------------------------------------------
# level generators
# --------------------------------------------------------------------------

FIB_RETRACE = [0.236, 0.382, 0.5, 0.618, 0.786]
FIB_EXTEND = [1.272, 1.618, 2.0, 2.618]


def fib_levels(swing: Dict[str, Any]) -> Dict[str, List[Dict]]:
    if not swing or swing.get("high") is None:
        return {"retracements": [], "extensions": []}
    hi, lo = swing["high"], swing["low"]
    rng = hi - lo
    up = swing["direction"] == "up"
    retr = [{"label": f"Fib {r:.1%}".replace(".0%", "%"),
             "ratio": r,
             "price": _f(hi - rng * r) if up else _f(lo + rng * r)}
            for r in FIB_RETRACE]
    ext = [{"label": f"Fib ext {e:.1%}".replace(".0%", "%"),
            "ratio": e,
            "price": _f(lo + rng * e) if up else _f(hi - rng * e)}
           for e in FIB_EXTEND]
    return {"retracements": retr, "extensions": ext}


def pivot_points(df: pd.DataFrame, kind: str = "classic") -> Dict[str, Optional[float]]:
    """Floor-trader pivots off the last complete month of trade."""
    if len(df) < 21:
        return {}
    period = df.tail(21)
    h, l, c = float(period["High"].max()), float(period["Low"].min()), float(period["Close"].iloc[-1])
    p = (h + l + c) / 3
    rng = h - l
    if kind == "fibonacci":
        return {"P": _f(p),
                "R1": _f(p + 0.382 * rng), "R2": _f(p + 0.618 * rng), "R3": _f(p + rng),
                "S1": _f(p - 0.382 * rng), "S2": _f(p - 0.618 * rng), "S3": _f(p - rng)}
    return {"P": _f(p),
            "R1": _f(2 * p - l), "R2": _f(p + rng), "R3": _f(h + 2 * (p - l)),
            "S1": _f(2 * p - h), "S2": _f(p - rng), "S3": _f(l - 2 * (h - p))}


def volume_profile(df: pd.DataFrame, bins: int = 40, lookback: int = 180) -> Dict[str, Any]:
    """Where the volume actually traded — high-volume nodes act as magnets,
    low-volume gaps as fast-travel zones."""
    sub = df.tail(lookback)
    if len(sub) < 20:
        return {}
    lo, hi = float(sub["Low"].min()), float(sub["High"].max())
    if hi <= lo:
        return {}
    edges = np.linspace(lo, hi, bins + 1)
    centers = (edges[:-1] + edges[1:]) / 2
    hist = np.zeros(bins)
    typical = ((sub["High"] + sub["Low"] + sub["Close"]) / 3).values
    volumes = sub["Volume"].values
    idxs = np.clip(np.digitize(typical, edges) - 1, 0, bins - 1)
    for i, v in zip(idxs, volumes):
        hist[i] += v
    total = hist.sum()
    if total <= 0:
        return {}
    poc_i = int(hist.argmax())

    # Value area: expand from POC until 70% of volume is enclosed.
    order = np.argsort(hist)[::-1]
    acc, chosen = 0.0, []
    for i in order:
        acc += hist[i]
        chosen.append(int(i))
        if acc / total >= 0.70:
            break
    va_lo, va_hi = centers[min(chosen)], centers[max(chosen)]

    nodes = sorted(
        [{"price": _f(centers[i]), "volume": float(hist[i]),
          "share": round(hist[i] / total * 100, 2)} for i in range(bins)],
        key=lambda r: -r["volume"])[:8]
    return {
        "poc": _f(centers[poc_i]),
        "value_area_low": _f(va_lo), "value_area_high": _f(va_hi),
        "nodes": nodes,
        "histogram": [{"price": _f(c), "share": round(h / total * 100, 2)}
                      for c, h in zip(centers, hist)],
    }


# --------------------------------------------------------------------------
# confluence
# --------------------------------------------------------------------------

def confluence(df: pd.DataFrame, price: float, tolerance_pct: float = 1.2) -> Dict[str, Any]:
    """Merge every candidate level into support/resistance zones.

    A zone's strength is the number of *distinct methods* that produced a level
    inside it, so a price where a swing low, a Fib 61.8% and the POC all agree
    outranks three swing lows sitting on top of each other.
    """
    swings = swing_points(df)
    swing = dominant_swing(df)
    fib = fib_levels(swing)
    piv = pivot_points(df, "classic")
    fpiv = pivot_points(df, "fibonacci")
    vp = volume_profile(df)

    candidates: List[Tuple[float, str, str]] = []   # (price, method, label)

    for s in swings["highs"][-14:]:
        candidates.append((s["price"], "swing", f"Swing high {s['date']}"))
    for s in swings["lows"][-14:]:
        candidates.append((s["price"], "swing", f"Swing low {s['date']}"))
    for r in fib["retracements"]:
        if r["price"]:
            candidates.append((r["price"], "fib", r["label"]))
    for r in fib["extensions"]:
        if r["price"]:
            candidates.append((r["price"], "fib_ext", r["label"]))
    for name, v in list(piv.items()):
        if v:
            candidates.append((v, "pivot", f"Pivot {name}"))
    for name, v in list(fpiv.items()):
        if v and name != "P":
            candidates.append((v, "fib_pivot", f"Fib pivot {name}"))
    if vp.get("poc"):
        candidates.append((vp["poc"], "volume", "Volume POC"))
    for n in (vp.get("nodes") or [])[:4]:
        if n["price"]:
            candidates.append((n["price"], "volume", f"HVN {n['share']:.1f}%"))
    candidates = [c for c in candidates if c[0] and c[0] > 0]
    candidates.sort(key=lambda c: c[0])

    zones: List[Dict[str, Any]] = []
    for p, method, label in candidates:
        placed = False
        for z in zones:
            if abs(p - z["price"]) / z["price"] * 100 <= tolerance_pct:
                z["members"].append({"price": p, "method": method, "label": label})
                z["price"] = round(sum(m["price"] for m in z["members"]) / len(z["members"]), 2)
                placed = True
                break
        if not placed:
            zones.append({"price": p, "members": [{"price": p, "method": method, "label": label}]})

    out = []
    for z in zones:
        methods = {m["method"] for m in z["members"]}
        out.append({
            "price": z["price"],
            "kind": "support" if z["price"] < price else "resistance",
            "distance_pct": _f((z["price"] / price - 1) * 100),
            "strength": len(methods),
            "touches": len(z["members"]),
            "methods": sorted(methods),
            "labels": [m["label"] for m in z["members"]][:5],
        })
    out.sort(key=lambda z: abs(z["distance_pct"] or 999))

    supports = sorted([z for z in out if z["kind"] == "support"],
                      key=lambda z: -z["price"])
    resistances = sorted([z for z in out if z["kind"] == "resistance"],
                         key=lambda z: z["price"])
    return {
        "zones": out[:24],
        "supports": supports[:6],
        "resistances": resistances[:6],
        "swing": swing, "fib": fib, "pivots": piv, "fib_pivots": fpiv,
        "volume_profile": vp,
        "swing_points": {"highs": swings["highs"][-30:], "lows": swings["lows"][-30:]},
    }


# --------------------------------------------------------------------------
# entry / exit ladder
# --------------------------------------------------------------------------

# Horizon governs how much room the trade is given: a swing trade that needs a
# 15% stop is not a swing trade, and a position target 2% away is not a target.
HORIZON_RULES = {
    "swing":    {"stop_atr": 1.5, "max_stop_pct": 8.0,  "target_atr": (1.5, 3.0, 5.0),
                 "max_entry_depth_pct": 5.0},
    "position": {"stop_atr": 2.5, "max_stop_pct": 15.0, "target_atr": (3.0, 6.0, 10.0),
                 "max_entry_depth_pct": 10.0},
}


def _snap(zones: List[Dict], floor: float, fallback: Optional[float],
          price: float, stretch: float = 1.8) -> float:
    """Nearest structure at or above `floor`, but never absurdly far past it.

    A name at all-time highs has no overhead resistance, so the only candidates
    left are distant Fibonacci extensions. Snapping to one of those produces a
    "first target" 50% away, which is not a target anyone trades. When the
    nearest structure sits more than `stretch` times the floor distance beyond
    spot, the ATR-derived floor is the more honest number.
    """
    candidates = [z["price"] for z in zones if z["price"] >= floor]
    if fallback is not None and fallback >= floor:
        candidates.append(fallback)
    if not candidates:
        return round(floor, 2)
    best = min(candidates)
    ceiling = price + (floor - price) * stretch
    return round(best if best <= ceiling else floor, 2)


def _snap_down(zones: List[Dict], ceiling: float, fallback: float) -> float:
    """Highest zone at or below `ceiling`, else the fallback projection."""
    below = [z for z in zones if z["price"] <= ceiling]
    if below:
        return max(below, key=lambda z: z["price"])["price"]
    return round(fallback, 2)


def build_plan(df: pd.DataFrame, price: float, conf: Dict[str, Any],
               horizon: str = "position", atr_mult: Optional[float] = None) -> Dict[str, Any]:
    """Three entries, three targets, a stop, and the resulting risk:reward.

    Entries walk down through support, targets up through resistance, but both
    are constrained by ATR so the ladder stays proportionate to how much this
    name actually moves. Without those floors a name in a tight range produces
    targets 2% away against a stop 15% away — an unusable plan.
    """
    rules = HORIZON_RULES.get(horizon, HORIZON_RULES["position"])
    a = float(atr(df).iloc[-1] or 0)
    if not a or a <= 0:
        a = price * 0.02
    stop_atr = atr_mult if atr_mult is not None else rules["stop_atr"]

    sups = sorted([z for z in conf["supports"] if z["price"] < price * 0.999],
                  key=lambda z: -z["price"])
    res = sorted([z for z in conf["resistances"] if z["price"] > price * 1.001],
                 key=lambda z: z["price"])

    # --- entries: at market, then two pullback tiers bounded by entry depth ---
    e1 = round(price, 2)
    floor_price = price * (1 - rules["max_entry_depth_pct"] / 100)
    e2 = _snap_down([z for z in sups if z["price"] >= floor_price],
                    price - 0.5 * a, price - 0.75 * a)
    e2 = min(e2, round(price - 0.25 * a, 2))
    e3_zones = [z for z in sups if z["price"] < e2 * 0.995 and z["price"] >= floor_price]
    e3 = _snap_down(e3_zones, e2 - 0.5 * a, min(e2 - a, price - 1.75 * a))
    e3 = max(e3, round(floor_price, 2))

    # --- targets: snap to resistance at or beyond ATR-scaled floors ---
    fib_ext = sorted(x["price"] for x in (conf.get("fib", {}).get("extensions") or [])
                     if x["price"] and x["price"] > price * 1.01)
    m1, m2, m3 = rules["target_atr"]
    t1 = _snap(res, price + m1 * a, fib_ext[0] if fib_ext else None, price)
    t2 = _snap([z for z in res if z["price"] > t1 * 1.005], max(price + m2 * a, t1 * 1.02),
               fib_ext[1] if len(fib_ext) > 1 else None, price)
    t3 = _snap([z for z in res if z["price"] > t2 * 1.005], max(price + m3 * a, t2 * 1.02),
               fib_ext[2] if len(fib_ext) > 2 else None, price)
    t2 = max(t2, round(t1 * 1.02, 2))
    t3 = max(t3, round(t2 * 1.02, 2))

    # --- stop: ATR below the deepest entry, tightened to the nearest swing low,
    #     then hard-capped so the risk stays proportionate to the horizon ---
    lows = (conf.get("swing_points") or {}).get("lows") or []
    below = [x["price"] for x in lows if x["price"] < e3]
    nearest_swing_low = max(below) if below else None

    stop = e3 - stop_atr * a
    if nearest_swing_low is not None:
        stop = min(stop, nearest_swing_low - 0.25 * a)
    hard_floor = price * (1 - rules["max_stop_pct"] / 100)
    stop = round(max(stop, hard_floor), 2)
    stop = min(stop, round(e3 - 0.25 * a, 2))
    stop = max(stop, 0.01)

    risk = e1 - stop
    def rr(t):
        return round((t - e1) / risk, 2) if risk > 0 else None

    # Blended R:R across the ladder — what you actually realise if you scale out
    # a third at each target rather than holding everything to T3.
    blended = round(((t1 + t2 + t3) / 3 - e1) / risk, 2) if risk > 0 else None

    return {
        "horizon": horizon,
        "atr": round(a, 2),
        "atr_pct": round(a / price * 100, 2),
        "entries": [
            {"tier": "E1", "style": "Aggressive", "price": e1,
             "depth_pct": 0.0, "note": "At market — full conviction, start small"},
            {"tier": "E2", "style": "Moderate", "price": e2,
             "depth_pct": _f((e2 / price - 1) * 100),
             "note": _zone_note(sups, e2, "First support / 0.5x ATR pullback")},
            {"tier": "E3", "style": "Conservative", "price": e3,
             "depth_pct": _f((e3 / price - 1) * 100),
             "note": _zone_note(sups, e3, "Deeper support")},
        ],
        "targets": [
            {"tier": "T1", "price": t1, "gain_pct": _f((t1 / e1 - 1) * 100), "rr": rr(t1),
             "note": _zone_note(res, t1, f"{m1}x ATR / first resistance")},
            {"tier": "T2", "price": t2, "gain_pct": _f((t2 / e1 - 1) * 100), "rr": rr(t2),
             "note": _zone_note(res, t2, f"{m2}x ATR / major resistance")},
            {"tier": "T3", "price": t3, "gain_pct": _f((t3 / e1 - 1) * 100), "rr": rr(t3),
             "note": _zone_note(res, t3, f"{m3}x ATR / extension")},
        ],
        "stop": {"price": stop, "loss_pct": _f((stop / e1 - 1) * 100),
                 "basis": f"{stop_atr}x ATR below E3"
                          + (", tightened to swing low" if nearest_swing_low else "")
                          + (f", capped at -{rules['max_stop_pct']}%" if stop == round(hard_floor, 2) else "")},
        "risk_per_share": round(risk, 2),
        "risk_reward": rr(t2),
        "risk_reward_t1": rr(t1),
        "risk_reward_blended": blended,
        "shares_per_1pct_risk_100k": int(1000 / risk) if risk > 0 else 0,
    }


def _zone_note(zones: List[Dict], price: float, default: str) -> str:
    for z in zones:
        if abs(z["price"] - price) < 0.01:
            labels = ", ".join(z["labels"][:2])
            return f"{labels} ({z['strength']} methods)" if labels else default
    return default
