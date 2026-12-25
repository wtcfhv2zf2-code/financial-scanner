"""Named trade setups, relative-strength ratings and the trend template.

Ideas ported from the Meridian Quant pack, re-implemented on pandas so that one
function serves both the live scan and the historical test. Every detector
returns a boolean *series* - "was this setup present at each close?" - using only
data up to that bar. The scanner reads the last value; `backtest/setups_test.py`
reads all of them. If the two ever used different code the measured hit rates
shown in the UI would describe something the scanner does not do.

What was deliberately not ported: anything in the pack that substitutes a formula
or a hash of the ticker for data it could not fetch (insider "desks", earnings
dates, the put/call proxy, short-selling ratios).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .indicators import atr as _atr
from .indicators import macd as _macd
from .indicators import rsi as _rsi

# Order matters: this is display order in the UI.
SETUPS: Dict[str, Dict[str, Any]] = {
    "vcp": {
        "label": "Volatility contraction (VCP)", "short": "VCP", "side": "long", "hold": 20,
        "rule": "Passes the trend template, pullbacks are getting shallower, and volume is drying up.",
    },
    "trend_template": {
        "label": "Trend template leader", "short": "Leader", "side": "long", "hold": 20,
        "rule": "Price above rising 50/150/200-day averages, within 15% of the 52-week high, "
                "30%+ off the low, RS rating above 85.",
    },
    "squeeze": {
        "label": "Volatility squeeze", "short": "Squeeze", "side": "long", "hold": 20,
        "rule": "Bollinger Bands no wider than 13% of price while holding above the 50-day EMA "
                "with momentum not falling.",
    },
    "ema20_pullback": {
        "label": "Pullback to the 20-day EMA", "short": "EMA20 dip", "side": "long", "hold": 10,
        "rule": "20 > 50 > 200-day EMAs, price back at the 20-day, RSI 38-58, and an up day.",
    },
    "rsi2_pullback": {
        "label": "RSI-2 pullback", "short": "RSI-2", "side": "long", "hold": 5,
        "rule": "Above the 200-day average with 2-day RSI at 18 or lower, or three straight down closes.",
    },
    "ibs_reversion": {
        "label": "Weak close in an uptrend (IBS)", "short": "IBS", "side": "long", "hold": 5,
        "rule": "Above the 200-day average, closed in the bottom quarter of the day's range, "
                "below the 5-day average.",
    },
    "bb_bounce": {
        "label": "Lower Bollinger Band bounce", "short": "BB low", "side": "long", "hold": 10,
        "rule": "Near or above the 200-day average, at the lower band, and no longer falling hard.",
    },
    "stage4": {
        "label": "Stage 4 breakdown", "short": "Stage 4", "side": "warning", "hold": 20,
        "rule": "At least 6 of 7: below the 50 and 200-day, bearish average stack, RS 38 or lower, "
                "15%+ below the high, negative MACD without being oversold.",
    },
}


# --------------------------------------------------------------------------
# relative strength
# --------------------------------------------------------------------------

def rs_raw(close: pd.Series) -> pd.Series:
    """Weighted 12-month performance: 40% on the last quarter, 20% on each earlier one.

    NaN until a full year of history exists. The pack fell back to whatever
    history was available, which let a recent IPO's three-month gain be ranked
    against everyone else's twelve-month one.
    """
    def roc(n: int) -> pd.Series:
        return close / close.shift(n) - 1
    return 0.4 * roc(63) + 0.2 * roc(126) + 0.2 * roc(189) + 0.2 * roc(250)


def rs_ratings(raw: Dict[str, Optional[float]]) -> Dict[str, int]:
    """Percentile-rank raw scores into 1..99 across the names supplied."""
    s = pd.Series({k: v for k, v in raw.items() if v is not None and np.isfinite(v)}, dtype=float)
    if len(s) < 20:          # a percentile of a handful of names means nothing
        return {}
    pct = (s.rank(method="average") - 1) / (len(s) - 1)
    return {k: int(round(1 + v * 98)) for k, v in pct.items()}


def rs_rating_against(raw: Optional[float], reference: List[float]) -> Optional[int]:
    """Where one name sits against an already-computed reference distribution."""
    if raw is None or not np.isfinite(raw) or len(reference) < 20:
        return None
    ref = np.sort(np.asarray(reference, dtype=float))
    return int(round(1 + np.searchsorted(ref, raw) / len(ref) * 98))


# --------------------------------------------------------------------------
# base contraction
# --------------------------------------------------------------------------

def contractions(high: np.ndarray, low: np.ndarray, vol: np.ndarray,
                 lookback: int = 70, reversal_pct: float = 4.0) -> Dict[str, Any]:
    """Successive pullback depths from the highest point of the current base."""
    h, lo = high[-lookback:].tolist(), low[-lookback:].tolist()
    if len(h) < 15:
        return {"depths": [], "contracting": False, "pivot": None, "dryup": None}

    start = int(np.argmax(h[:max(1, len(h) - 5)]))
    piv: List[List[Any]] = [["H", h[start]]]
    up, down = 1 + reversal_pct / 100, 1 - reversal_pct / 100
    seek_low, ext = True, lo[start]
    for i in range(start + 1, len(h)):
        if seek_low:
            if h[i] > piv[-1][1]:                 # higher high: extend the swing
                piv[-1][1], ext = h[i], lo[i]
                continue
            ext = min(ext, lo[i])
            if h[i] >= ext * up:
                piv.append(["L", ext])
                seek_low, ext = False, h[i]
        else:
            if lo[i] < piv[-1][1]:                # lower low: extend the swing
                piv[-1][1], ext = lo[i], h[i]
                continue
            ext = max(ext, h[i])
            if lo[i] <= ext * down:
                piv.append(["H", ext])
                seek_low, ext = True, lo[i]
    if seek_low and ext < piv[-1][1] * 0.99:      # close the leg still in progress
        piv.append(["L", ext])
    elif not seek_low and ext > piv[-1][1]:
        piv.append(["H", ext])

    depths = [round((a[1] - b[1]) / a[1] * 100, 1)
              for a, b in zip(piv, piv[1:]) if a[0] == "H" and b[0] == "L"]
    v50 = float(np.mean(vol[-50:])) if len(vol) else 0.0
    dry = float(np.mean(vol[-10:])) / v50 if v50 > 0 else None
    return {
        "depths": depths[-5:],
        "contracting": len(depths) >= 2 and all(b < a * 1.05 for a, b in zip(depths, depths[1:])),
        "pivot": round([p[1] for p in piv if p[0] == "H"][-1], 2),
        "dryup": round(dry, 2) if dry is not None else None,
    }


# --------------------------------------------------------------------------
# detectors
# --------------------------------------------------------------------------

def _sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()     # strict: no half-formed averages


def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def features(df: pd.DataFrame) -> Dict[str, pd.Series]:
    c, o, h, lo, v = df["Close"], df["Open"], df["High"], df["Low"], df["Volume"]
    f: Dict[str, pd.Series] = {f"s{n}": _sma(c, n) for n in (5, 10, 20, 21, 50, 150, 200)}
    f.update({f"e{n}": _ema(c, n) for n in (20, 50, 200)})
    d = c.diff()
    gain, loss = d.clip(lower=0).rolling(2).mean(), (-d.clip(upper=0)).rolling(2).mean()
    # Flat closes give 0/0; treat as neutral rather than as an extreme reading.
    f["rsi2"] = (100 * gain / (gain + loss).replace(0, np.nan)).fillna(50.0).where(gain.notna())
    f["rsi14"] = _rsi(c)
    f["macd_hist"] = _macd(c)[2]
    f["atr"] = _atr(df)
    rng = (h - lo).replace(0, np.nan)
    f["ibs"] = ((c - lo) / rng).fillna(0.5)
    sd = c.rolling(20, min_periods=20).std(ddof=0)
    f["bb_pct"] = ((c - (f["s20"] - 2 * sd)) / (4 * sd).replace(0, np.nan))
    f["bb_width"] = 4 * sd / f["s20"] * 100
    f["hi52"] = h.rolling(252, min_periods=250).max()
    f["lo52"] = lo.rolling(252, min_periods=250).min()
    f["vol50"] = v.rolling(50, min_periods=50).mean()
    f["vol_ratio"] = v / v.shift(1).rolling(20, min_periods=20).mean()
    f["rs_raw"] = rs_raw(c)
    f["down3"] = (c < c.shift(1)) & (c.shift(1) < c.shift(2)) & (c.shift(2) < c.shift(3))
    f["o"], f["h"], f["l"], f["c"], f["v"] = o, h, lo, c, v
    return f


def template_checks(f: Dict[str, pd.Series], rs: Optional[pd.Series]) -> Dict[str, pd.Series]:
    """The eight price-based trend-template conditions, one boolean series each.

    The pack's ninth (sales accelerating two quarters running) is left out: free
    sources give about five quarters, enough only for quarter-on-quarter growth,
    and that mostly measures seasonality.
    """
    c = f["c"]
    return {
        "Above 50, 150 and 200-day averages": (c > f["s50"]) & (c > f["s150"]) & (c > f["s200"]),
        "10 > 21 > 50-day averages": (f["s10"] > f["s21"]) & (f["s21"] > f["s50"]),
        "50 > 150 > 200-day averages": (f["s50"] > f["s150"]) & (f["s150"] > f["s200"]),
        "30%+ above the 52-week low": c >= f["lo52"] * 1.30,
        "Within 15% of the 52-week high": c >= f["hi52"] * 0.85,
        "RS rating above 85": (rs > 85) if rs is not None else pd.Series(False, index=c.index),
        "Price above $20": c > 20,
        "50-day volume above 25,000": f["vol50"] > 25_000,
    }


def stage4_checks(f: Dict[str, pd.Series], rs: Optional[pd.Series]) -> Dict[str, pd.Series]:
    c = f["c"]
    return {
        "Below 50 and 200-day averages": (c < f["s50"]) & (c < f["s200"]),
        "Bearish average stack": ((f["s10"] < f["s21"]) & (f["s21"] < f["s50"]))
                                 | ((f["s50"] < f["s150"]) & (f["s150"] < f["s200"])),
        "RS rating 38 or lower": (rs <= 38) if rs is not None else pd.Series(False, index=c.index),
        "15%+ below the 52-week high": c <= f["hi52"] * 0.85,
        "MACD negative, not oversold": (f["macd_hist"] < 0) & f["rsi14"].between(26, 52),
        "Below 20-day EMA or heavy selling": (c < f["e20"])
                                             | ((f["vol_ratio"] >= 1.1) & (c < c.shift(1))),
        "50-day volume above 50,000": f["vol50"] > 50_000,
    }


def detect(df: pd.DataFrame, rs: Optional[pd.Series] = None, last_only: bool = False,
           f: Optional[Dict[str, pd.Series]] = None) -> pd.DataFrame:
    """Boolean frame: one column per setup, one row per bar.

    `rs` is the 1-99 rating for each bar; without it the setups that need it stay
    False. `last_only` limits the slow base-contraction walk to the final bar.
    """
    f = f or features(df)
    c, up = f["c"], f["c"] > f["s200"]
    out = pd.DataFrame(index=df.index)
    tmpl = pd.concat(template_checks(f, rs).values(), axis=1).all(axis=1)

    vcp = np.zeros(len(df), dtype=bool)
    where = np.flatnonzero(tmpl.to_numpy())
    if last_only:
        where = where[where == len(df) - 1]
    if len(where):
        h, lo, v = df["High"].to_numpy(), df["Low"].to_numpy(), df["Volume"].to_numpy()
        for i in where:
            a = max(0, i - 69)
            k = contractions(h[a:i + 1], lo[a:i + 1], v[a:i + 1])
            vcp[i] = k["contracting"] and k["dryup"] is not None and k["dryup"] < 0.85

    out["vcp"] = vcp
    out["trend_template"] = tmpl
    out["squeeze"] = (f["bb_width"] <= 13) & (c >= f["e50"]) & (f["macd_hist"] / c >= -0.001)
    dist = (c / f["e20"] - 1) * 100
    out["ema20_pullback"] = ((f["e20"] > f["e50"]) & (f["e50"] > f["e200"]) & dist.between(-2.8, 2.2)
                             & f["rsi14"].between(38, 58) & (c > c.shift(1)) & (c >= f["o"]))
    out["rsi2_pullback"] = up & ((f["rsi2"] <= 18) | f["down3"])
    out["ibs_reversion"] = up & (f["ibs"] <= 0.24) & (c < f["s5"])
    out["bb_bounce"] = ((c > f["s200"] * 0.98) & (f["bb_pct"] <= 0.22)
                        & ((c >= c.shift(1) * 0.995) | (f["ibs"] >= 0.35)))
    out["stage4"] = pd.concat(stage4_checks(f, rs).values(), axis=1).sum(axis=1) >= 6
    return out.fillna(False).astype(bool)


def snapshot(df: pd.DataFrame, rating: Optional[int] = None,
             f: Optional[Dict[str, pd.Series]] = None) -> Dict[str, Any]:
    """Today's setups and checklists for one name, ready for JSON."""
    f = f or features(df)
    rs = pd.Series(np.nan, index=df.index)
    if rating is not None:
        rs.iloc[-1] = rating
    last = detect(df, rs, last_only=True, f=f).iloc[-1]
    active = [k for k in SETUPS if bool(last[k])]
    if "vcp" in active:                       # a VCP is by definition also a leader
        active.remove("trend_template")

    def tick(checks: Dict[str, pd.Series]) -> Dict[str, Any]:
        rows = [{"label": k, "ok": bool(v.iloc[-1])} for k, v in checks.items()]
        return {"checks": rows, "met": sum(r["ok"] for r in rows), "of": len(rows)}

    base = contractions(df["High"].to_numpy(), df["Low"].to_numpy(), df["Volume"].to_numpy())
    return {"rs": rating, "active": active, "template": tick(template_checks(f, rs)),
            "stage4": tick(stage4_checks(f, rs)), "base": base,
            "rsi2": round(float(f["rsi2"].iloc[-1]), 1) if np.isfinite(f["rsi2"].iloc[-1]) else None,
            "ibs": round(float(f["ibs"].iloc[-1]), 2)}


def breadth(frames: Dict[str, Dict[str, pd.Series]]) -> Dict[str, Any]:
    """How many stocks are taking part, from the features of every priced name."""
    def share(test) -> Optional[float]:
        got = [r for r in (test(f) for f in frames.values()) if r is not None]
        return round(100 * sum(got) / len(got), 1) if len(got) >= 20 else None

    def over(key: str):
        return lambda f: None if not np.isfinite(f[key].iloc[-1]) else bool(f["c"].iloc[-1] > f[key].iloc[-1])
    highs = lows = ups = downs = 0
    for f in frames.values():
        c = f["c"]
        if np.isfinite(f["hi52"].iloc[-1]):
            highs += bool(f["h"].iloc[-1] >= f["hi52"].iloc[-1])
            lows += bool(f["l"].iloc[-1] <= f["lo52"].iloc[-1])
        if len(c) > 1:
            ups += bool(c.iloc[-1] > c.iloc[-2])
            downs += bool(c.iloc[-1] < c.iloc[-2])
    return {"names": len(frames), "above_50": share(over("s50")), "above_200": share(over("s200")),
            "new_highs": highs, "new_lows": lows, "advancing": ups, "declining": downs}
