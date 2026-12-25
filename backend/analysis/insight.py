"""Deep-dive context: timeframes, anchored VWAPs, chart events, plan replay and
what growth the share price already assumes.

Descriptive only. Nothing in this module feeds the composite score.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .indicators import _f, ema, rsi, sma


# --------------------------------------------------------------------------
# timeframes
# --------------------------------------------------------------------------

def timeframes(df: pd.DataFrame) -> List[Dict[str, Any]]:
    """Is the trend the same way up on the daily, weekly and monthly chart?"""
    agg = {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
    frames = [("Daily", df, 10, 20), ("Weekly", df.resample("W-FRI").agg(agg).dropna(), 10, 20),
              # Two years is only ~24 monthly bars, so the monthly read uses shorter averages.
              ("Monthly", df.resample("ME").agg(agg).dropna(), 5, 10)]
    out = []
    for label, d, fast, slow in frames:
        if len(d) < slow + 2:
            continue
        c = d["Close"]
        f, s = float(ema(c, fast).iloc[-1]), float(ema(c, slow).iloc[-1])
        last = float(c.iloc[-1])
        trend = "up" if last > s and f > s else "down" if last < s and f < s else "mixed"
        r = rsi(c)
        out.append({"label": label, "trend": trend, "fast": fast, "slow": slow,
                    "vs_slow_pct": _f((last / s - 1) * 100), "rsi": _f(r.iloc[-1]),
                    "closes": [round(float(x), 2) for x in c.tail(40)]})
    return out


# --------------------------------------------------------------------------
# anchored VWAP
# --------------------------------------------------------------------------

def anchored_vwaps(df: pd.DataFrame, tail: int = 260) -> Dict[str, Any]:
    """Average price paid, weighted by volume, since three dates that matter."""
    year = df.tail(252)
    this_year = df[df.index.year == df.index[-1].year]
    anchors = [("ytd", "Start of year", this_year.index[0]),
               ("low", "52-week low", year["Low"].idxmin()),
               ("high", "52-week high", year["High"].idxmax())]
    tp = (df["High"] + df["Low"] + df["Close"]) / 3
    last = float(df["Close"].iloc[-1])
    idx = df.index[-tail:]
    lines = {}
    for key, label, start in anchors:
        v = df["Volume"].loc[start:].clip(lower=1)
        line = (tp.loc[start:] * v).cumsum() / v.cumsum()
        value = float(line.iloc[-1])
        lines[key] = {
            "label": label, "anchor": start.strftime("%Y-%m-%d"), "value": _f(value),
            "dist_pct": _f((last / value - 1) * 100),
            "series": [{"time": t.strftime("%Y-%m-%d"), "value": round(float(x), 2)}
                       for t, x in line.items() if t >= idx[0]],
        }
    above = sum(1 for x in lines.values() if x["dist_pct"] is not None and x["dist_pct"] > 0)
    return {"lines": lines, "above": above}


# --------------------------------------------------------------------------
# chart events
# --------------------------------------------------------------------------

def chart_events(df: pd.DataFrame, tail: int = 260, limit: int = 14) -> List[Dict[str, Any]]:
    """Days worth marking on the chart, judged only on what was known that day.

    The pack also marked swing highs and lows, but it confirmed them with the
    following 11 sessions, so they looked prescient in a way no live signal can be.
    """
    c, o = df["Close"], df["Open"]
    vr = df["Volume"] / df["Volume"].shift(1).rolling(20, min_periods=20).mean()
    chg = c.pct_change() * 100
    hi20, lo20 = df["High"].shift(1).rolling(20).max(), df["Low"].shift(1).rolling(20).min()
    s50, s200 = sma(c, 50), c.rolling(200, min_periods=200).mean()
    prev = c.shift(1)
    rules = [
        ("breakout", "BO", "up", (c > hi20) & (prev <= hi20.shift(1)) & (vr >= 1.5) & (chg >= 1),
         "Closed above its 20-day high"),
        ("breakdown", "BD", "down", (c < lo20) & (prev >= lo20.shift(1)) & (vr >= 1.5) & (chg <= -1),
         "Closed below its 20-day low"),
        ("heavy_up", "V+", "up", (vr >= 2) & (chg >= 2) & (c > o), "Heavy-volume advance"),
        ("heavy_down", "V-", "down", (vr >= 2) & (chg <= -2) & (c < o), "Heavy-volume decline"),
        ("golden", "GC", "up", (s50 > s200) & (s50.shift(1) <= s200.shift(1)) & s200.shift(1).notna(),
         "50-day average crossed above the 200-day"),
        ("death", "DC", "down", (s50 < s200) & (s50.shift(1) >= s200.shift(1)) & s200.shift(1).notna(),
         "50-day average crossed below the 200-day"),
    ]
    first = max(0, len(df) - tail)
    found = []
    for kind, tag, side, mask, text in rules:
        for i in np.flatnonzero(mask.fillna(False).to_numpy()):
            if i < first:
                continue
            v = float(vr.iloc[i]) if np.isfinite(vr.iloc[i]) else None
            weight = 5.0 if kind in ("golden", "death") else (v or 0) + abs(float(chg.iloc[i])) / 3
            found.append({"i": int(i), "date": df.index[i].strftime("%Y-%m-%d"), "kind": kind,
                          "tag": tag, "side": side, "text": text, "change_pct": _f(chg.iloc[i]),
                          "volume_x": _f(v), "weight": weight})
    found.sort(key=lambda e: -e["weight"])
    kept: List[Dict[str, Any]] = []
    for e in found:                         # biggest first, never two labels on top of each other
        if len(kept) >= limit:
            break
        if all(abs(e["i"] - k["i"]) >= 4 for k in kept):
            kept.append(e)
    kept.sort(key=lambda e: e["i"])
    for e in kept:
        e.pop("i"), e.pop("weight")
    return kept


# --------------------------------------------------------------------------
# plan replay
# --------------------------------------------------------------------------

REPLAY_BARS = {"swing": 20, "position": 60}


def replay_plan(df: pd.DataFrame, plan: Dict[str, Any], paths: int = 10_000,
                seed: int = 19) -> Optional[Dict[str, Any]]:
    """How often would this stop and these targets have been hit, and which first?

    Two answers. `model` shuffles the stock's own daily bars from the past year
    into 10,000 new futures with the average drift taken out. The pack left the
    drift in, so any stock that had risen looked like a good trade and any that
    had fallen looked like a bad one. `history` opens the same percentage bracket
    on every past day in the data. The stop is assumed to fill first when a single
    bar covers both.
    """
    horizon = REPLAY_BARS.get(plan.get("horizon"), 20)
    entry, stop = plan["entries"][0]["price"], plan["stop"]["price"]
    if not entry or not stop or stop >= entry or len(df) < 120:
        return None
    risk = (entry - stop) / entry
    c, h, lo = (df[k].to_numpy(dtype=float) for k in ("Close", "High", "Low"))
    pc = c[:-1]
    rh, rl, rc = (x[1:][-252:] / pc[-252:] for x in (h, lo, c))
    drift = math.exp(float(np.mean(np.log(rc))))
    rh, rl, rc = rh / drift, rl / drift, rc / drift
    # Zero average log-return still leaves a small upward drift in price terms;
    # remove it so the model is a fair game with no built-in winner.
    m = float(np.mean(rc))
    rh, rl, rc = rh / m, rl / m, rc / m

    pick = np.random.default_rng(seed).integers(0, len(rc), size=(paths, horizon))
    base = np.cumprod(np.concatenate([np.ones((paths, 1)), rc[pick]], axis=1), axis=1)
    sim_hi, sim_lo = base[:, :-1] * rh[pick], base[:, :-1] * rl[pick]
    n = len(c) - horizon
    win = np.arange(1, horizon + 1)[None, :] + np.arange(n)[:, None]
    his_hi, his_lo = h[win] / c[:n, None], lo[win] / c[:n, None]

    def race(hi: np.ndarray, low: np.ndarray, gain: float) -> Dict[str, float]:
        s, t = low <= 1 - risk, hi >= 1 + gain
        never = hi.shape[1] + 1
        fs = np.where(s.any(1), s.argmax(1), never)
        ft = np.where(t.any(1), t.argmax(1), never)
        hit, stopped = (ft < fs), (fs <= ft) & (fs < never)
        return {"target": round(float(hit.mean()) * 100, 1), "stop": round(float(stopped.mean()) * 100, 1),
                "neither": round(float((~hit & ~stopped).mean()) * 100, 1)}

    legs = []
    for t in plan["targets"][:2]:
        gain = t["price"] / entry - 1
        if gain <= 0:
            continue
        legs.append({"tier": t["tier"], "price": t["price"], "gain_pct": round(gain * 100, 1),
                     "rr": round(gain / risk, 2), "break_even_pct": round(100 / (1 + gain / risk), 1),
                     "model": race(sim_hi, sim_lo, gain), "history": race(his_hi, his_lo, gain)})
    return {"horizon": plan.get("horizon"), "bars": horizon, "risk_pct": round(risk * 100, 1),
            "paths": paths, "history_days": int(n), "independent": max(1, n // horizon), "legs": legs}


# --------------------------------------------------------------------------
# what the price assumes
# --------------------------------------------------------------------------

EQUITY_PREMIUM = 5.0
TERMINAL_GROWTH = 3.0
GROWTH_YEARS = 10


def _multiple(growth: float, rate: float) -> float:
    g, r, gt = growth / 100, rate / 100, TERMINAL_GROWTH / 100
    q = (1 + g) / (1 + r)
    pv = sum(q ** t for t in range(1, GROWTH_YEARS + 1))
    return pv + q ** GROWTH_YEARS * (1 + gt) / (r - gt)


def _solve(pe: float, rate: float) -> float:
    lo, hi = -40.0, 80.0
    for _ in range(50):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if _multiple(mid, rate) < pe else (lo, mid)
    return round((lo + hi) / 2, 1)


def implied_growth(profile: Dict[str, Any], fundamentals: Dict[str, Any],
                   ten_year: Optional[float]) -> Dict[str, Any]:
    """Reverse DCF: solve for the earnings growth that justifies today's P/E.

    Stops at the implied figure. The pack went on to a "fair value" from
    0.85 x revenue growth + 0.12 x (ROE - 15), which has no basis, so it is not
    reproduced here.
    """
    pe = profile.get("trailingPE")
    if not pe or pe <= 0:
        return {"ok": False, "reason": "No trailing earnings, so there is no P/E to work back from."}
    if ten_year is None:
        return {"ok": False, "reason": "The 10-year Treasury yield is unavailable right now."}
    beta = profile.get("beta")
    b = min(2.0, max(0.5, beta)) if beta else 1.0
    rate = ten_year + b * EQUITY_PREMIUM
    if rate < TERMINAL_GROWTH + 2:
        return {"ok": False, "reason": "Discount rate is too close to long-run growth to solve reliably."}

    if not _multiple(-20, rate) < pe < _multiple(60, rate):
        # Outside this range the solver only reports its own limits, not a finding.
        why = "very small" if pe > 50 else "unusually large"
        return {"ok": False, "reason": f"The P/E is {pe:,.0f} because last year's earnings were {why}. "
                                       "Working back from it would not mean anything."}

    actual = []
    rev = [x for x in ((fundamentals.get("annual") or {}).get("revenue") or [])]
    years = [x for x in rev if x]
    if len(years) >= 3 and years[-1] > 0:
        n = len(years) - 1                     # newest first
        actual.append({"label": f"Revenue, last {n} years",
                       "value": round(((years[0] / years[-1]) ** (1 / n) - 1) * 100, 1)})
    eps = [x for x in ((fundamentals.get("annual") or {}).get("eps") or []) if x is not None]
    if len(eps) >= 3 and eps[0] > 0 and eps[-1] > 0:
        n = len(eps) - 1
        actual.append({"label": f"Earnings per share, last {n} years",
                       "value": round(((eps[0] / eps[-1]) ** (1 / n) - 1) * 100, 1)})
    if profile.get("revenueGrowth") is not None:
        actual.append({"label": "Revenue, latest quarter vs a year ago",
                       "value": round(profile["revenueGrowth"] * 100, 1)})
    return {"ok": True, "pe": round(pe, 1), "implied": _solve(pe, rate),
            "low": _solve(pe, rate - 1), "high": _solve(pe, rate + 1),
            "rate": round(rate, 1), "ten_year": ten_year, "beta": round(b, 2),
            "premium": EQUITY_PREMIUM, "terminal": TERMINAL_GROWTH, "years": GROWTH_YEARS,
            "actual": actual}
