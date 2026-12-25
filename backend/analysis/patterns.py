"""Candlestick and chart-pattern detection.

Two families, deliberately kept apart because they answer different questions:

* **Candlestick patterns** (1-3 bars) are timing signals. They only mean anything
  in context, so every detector here requires a prior trend to reverse — a
  "bullish engulfing" in the middle of a grinding uptrend is noise, not a signal.
* **Chart patterns** (weeks to months) are structural. They are built from the
  same fractal swing points the support/resistance engine uses, and each one
  reports a neckline, a trigger, a measured target and an invalidation level.

Confidence is never binary. Each detector scores geometry quality, volume
confirmation and trend context, so the UI can rank a textbook formation above a
loose one instead of treating every hit as equal.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from .indicators import atr, sma


def _f(x, nd: int = 2) -> Optional[float]:
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(v) or math.isinf(v)) else round(v, nd)


def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, v))


# ==========================================================================
# bar geometry
# ==========================================================================

class Bars:
    """Vectorised bar metrics, computed once and shared by every detector."""

    def __init__(self, df: pd.DataFrame):
        self.df = df
        self.o = df["Open"].values.astype(float)
        self.h = df["High"].values.astype(float)
        self.l = df["Low"].values.astype(float)
        self.c = df["Close"].values.astype(float)
        self.v = df["Volume"].values.astype(float)
        self.n = len(df)
        self.dates = [t.strftime("%Y-%m-%d") for t in df.index]

        self.body = np.abs(self.c - self.o)
        self.rng = np.maximum(self.h - self.l, 1e-9)
        self.upper = self.h - np.maximum(self.o, self.c)
        self.lower = np.minimum(self.o, self.c) - self.l
        self.bull = self.c > self.o
        self.bear = self.c < self.o
        self.mid = (self.o + self.c) / 2

        a = atr(df, 14)
        self.atr = a.bfill().fillna(df["Close"] * 0.02).values.astype(float)
        self.avg_vol = df["Volume"].rolling(20, min_periods=5).mean().bfill().values.astype(float)
        self.sma20 = sma(df["Close"], 20).bfill().values.astype(float)

    # -- helpers ----------------------------------------------------------
    def body_ratio(self, i: int) -> float:
        """Body size as a fraction of the bar's full range."""
        return float(self.body[i] / self.rng[i])

    def body_vs_atr(self, i: int) -> float:
        return float(self.body[i] / max(self.atr[i], 1e-9))

    def vol_ratio(self, i: int) -> float:
        av = self.avg_vol[i]
        return float(self.v[i] / av) if av and av > 0 else 1.0

    def prior_trend(self, i: int, span: int = 10) -> float:
        """Percent move over the `span` bars ending just before bar i.

        This is the context gate: reversal patterns require something to reverse.
        """
        j = i - 1
        k = j - span
        if k < 0 or self.c[k] <= 0:
            return 0.0
        return float((self.c[j] / self.c[k] - 1) * 100)

    def is_doji(self, i: int, thresh: float = 0.1) -> bool:
        return self.body_ratio(i) <= thresh

    def is_small_body(self, i: int, thresh: float = 0.35) -> bool:
        return self.body_ratio(i) <= thresh

    def is_long_body(self, i: int, atr_mult: float = 0.75) -> bool:
        return self.body_vs_atr(i) >= atr_mult and self.body_ratio(i) >= 0.55


# ==========================================================================
# candlestick detectors
# ==========================================================================

def _cs(name: str, slug: str, direction: str, i: int, b: Bars,
        confidence: float, note: str, extra: Optional[Dict] = None) -> Dict[str, Any]:
    bars_ago = b.n - 1 - i
    entry = {
        "name": name, "slug": slug, "kind": "candlestick", "direction": direction,
        "date": b.dates[i], "index": i, "bars_ago": bars_ago,
        "confidence": int(round(_clamp(confidence))),
        "status": "confirmed" if bars_ago >= 1 else "just formed",
        "note": note,
        "volume_ratio": _f(b.vol_ratio(i)),
        "levels": {
            "trigger": _f(b.h[i]) if direction == "bullish" else _f(b.l[i]),
            "invalidation": _f(b.l[i]) if direction == "bullish" else _f(b.h[i]),
        },
    }
    if extra:
        entry.update(extra)
    return entry


def detect_candlesticks(b: Bars, lookback: int = 60) -> List[Dict[str, Any]]:
    """Scan recent bars for classical one-to-three bar reversal patterns."""
    out: List[Dict[str, Any]] = []
    start = max(3, b.n - lookback)

    for i in range(start, b.n):
        p, pp = i - 1, i - 2
        trend = b.prior_trend(i)
        vol = b.vol_ratio(i)
        atr_i = max(b.atr[i], 1e-9)

        # ---- Bullish Engulfing --------------------------------------------
        if (b.bear[p] and b.bull[i]
                and b.c[i] > b.o[p] and b.o[i] < b.c[p]
                and b.body[i] > b.body[p] * 1.05
                and b.body_vs_atr(i) >= 0.5
                and b.body_vs_atr(p) >= 0.25):   # engulfing a doji is not engulfing
            if trend <= -1.5:   # needs a pullback to reverse
                engulf = (b.body[i] / max(b.body[p], 1e-9))
                conf = 46 + min(18, (engulf - 1) * 14) + min(16, (vol - 1) * 16) \
                    + min(12, abs(trend) * 0.8)
                out.append(_cs(
                    "Bullish Engulfing", "bullish_engulfing", "bullish", i, b, conf,
                    f"Body engulfs the prior down bar by {engulf:.1f}x after a "
                    f"{trend:.1f}% pullback."))

        # ---- Bearish Engulfing --------------------------------------------
        if (b.bull[p] and b.bear[i]
                and b.c[i] < b.o[p] and b.o[i] > b.c[p]
                and b.body[i] > b.body[p] * 1.05
                and b.body_vs_atr(i) >= 0.5
                and b.body_vs_atr(p) >= 0.25):
            if trend >= 1.5:
                engulf = (b.body[i] / max(b.body[p], 1e-9))
                conf = 46 + min(18, (engulf - 1) * 14) + min(16, (vol - 1) * 16) \
                    + min(12, trend * 0.8)
                out.append(_cs(
                    "Bearish Engulfing", "bearish_engulfing", "bearish", i, b, conf,
                    f"Body engulfs the prior up bar by {engulf:.1f}x after a "
                    f"{trend:.1f}% run."))

        # ---- Morning Star (3 bars) ----------------------------------------
        if i >= 2:
            star_gap_dn = max(b.o[p], b.c[p]) < b.c[pp]
            if (b.bear[pp] and b.is_long_body(pp)
                    and b.is_small_body(p, 0.4) and star_gap_dn
                    and b.bull[i]
                    and b.c[i] > (b.o[pp] + b.c[pp]) / 2      # closes into bar-1 body
                    and b.body_vs_atr(i) >= 0.5
                    and trend <= -2.0):
                penetration = (b.c[i] - b.c[pp]) / max(b.o[pp] - b.c[pp], 1e-9)
                gap_quality = 12 if max(b.o[p], b.c[p]) < b.c[pp] * 0.998 else 4
                conf = 52 + min(16, penetration * 16) + gap_quality \
                    + min(12, (vol - 1) * 12) + min(8, abs(trend) * 0.4)
                out.append(_cs(
                    "Morning Star", "morning_star", "bullish", i, b, conf,
                    f"Three-bar bottom: long down bar, indecision star, then a "
                    f"close {penetration * 100:.0f}% back into the first body.",
                    {"span": {"start": b.dates[pp], "end": b.dates[i]}}))

        # ---- Evening Star (3 bars) ----------------------------------------
        if i >= 2:
            star_gap_up = min(b.o[p], b.c[p]) > b.c[pp]
            if (b.bull[pp] and b.is_long_body(pp)
                    and b.is_small_body(p, 0.4) and star_gap_up
                    and b.bear[i]
                    and b.c[i] < (b.o[pp] + b.c[pp]) / 2
                    and b.body_vs_atr(i) >= 0.5
                    and trend >= 2.0):
                penetration = (b.c[pp] - b.c[i]) / max(b.c[pp] - b.o[pp], 1e-9)
                gap_quality = 12 if min(b.o[p], b.c[p]) > b.c[pp] * 1.002 else 4
                conf = 52 + min(16, penetration * 16) + gap_quality \
                    + min(12, (vol - 1) * 12) + min(8, trend * 0.4)
                out.append(_cs(
                    "Evening Star", "evening_star", "bearish", i, b, conf,
                    f"Three-bar top: long up bar, indecision star, then a close "
                    f"{penetration * 100:.0f}% back into the first body.",
                    {"span": {"start": b.dates[pp], "end": b.dates[i]}}))

        # ---- Hammer / Shooting Star ---------------------------------------
        if (b.lower[i] >= b.body[i] * 2 and b.upper[i] <= b.body[i] * 0.8
                and b.body_ratio(i) <= 0.4 and trend <= -3.0
                and b.lower[i] / atr_i >= 0.6):
            conf = 44 + min(16, (b.lower[i] / max(b.body[i], 1e-9)) * 3) \
                + min(14, (vol - 1) * 14) + min(10, abs(trend) * 0.5)
            out.append(_cs("Hammer", "hammer", "bullish", i, b, conf,
                           f"Lower wick {b.lower[i] / atr_i:.1f}x ATR rejected the lows "
                           f"after a {trend:.1f}% decline."))

        if (b.upper[i] >= b.body[i] * 2 and b.lower[i] <= b.body[i] * 0.8
                and b.body_ratio(i) <= 0.4 and trend >= 3.0
                and b.upper[i] / atr_i >= 0.6):
            conf = 44 + min(16, (b.upper[i] / max(b.body[i], 1e-9)) * 3) \
                + min(14, (vol - 1) * 14) + min(10, trend * 0.5)
            out.append(_cs("Shooting Star", "shooting_star", "bearish", i, b, conf,
                           f"Upper wick {b.upper[i] / atr_i:.1f}x ATR rejected the highs "
                           f"after a {trend:.1f}% advance."))

        # ---- Piercing Line / Dark Cloud Cover -----------------------------
        if (b.bear[p] and b.bull[i] and b.is_long_body(p)
                and b.o[i] < b.l[p] and b.c[i] > (b.o[p] + b.c[p]) / 2
                and b.c[i] < b.o[p] and trend <= -2.0):
            pen = (b.c[i] - b.c[p]) / max(b.o[p] - b.c[p], 1e-9)
            out.append(_cs("Piercing Line", "piercing_line", "bullish", i, b,
                           44 + pen * 26 + min(12, (vol - 1) * 12),
                           f"Opened below the prior low and closed {pen * 100:.0f}% back "
                           f"into the prior body."))

        if (b.bull[p] and b.bear[i] and b.is_long_body(p)
                and b.o[i] > b.h[p] and b.c[i] < (b.o[p] + b.c[p]) / 2
                and b.c[i] > b.o[p] and trend >= 2.0):
            pen = (b.c[p] - b.c[i]) / max(b.c[p] - b.o[p], 1e-9)
            out.append(_cs("Dark Cloud Cover", "dark_cloud_cover", "bearish", i, b,
                           44 + pen * 26 + min(12, (vol - 1) * 12),
                           f"Opened above the prior high and closed {pen * 100:.0f}% back "
                           f"into the prior body."))

        # ---- Harami --------------------------------------------------------
        if (b.is_long_body(p) and b.body_ratio(i) < 0.5
                and max(b.o[i], b.c[i]) < max(b.o[p], b.c[p])
                and min(b.o[i], b.c[i]) > min(b.o[p], b.c[p])):
            if b.bear[p] and b.bull[i] and trend <= -2.0:
                out.append(_cs("Bullish Harami", "bullish_harami", "bullish", i, b,
                               40 + min(14, abs(trend) * 0.7) + min(10, (vol - 1) * 10),
                               "Small up bar held inside the prior long down bar — "
                               "selling pressure stalling."))
            elif b.bull[p] and b.bear[i] and trend >= 2.0:
                out.append(_cs("Bearish Harami", "bearish_harami", "bearish", i, b,
                               40 + min(14, trend * 0.7) + min(10, (vol - 1) * 10),
                               "Small down bar held inside the prior long up bar — "
                               "buying pressure stalling."))

        # ---- Three White Soldiers / Three Black Crows ----------------------
        if i >= 2:
            if (all(b.bull[j] for j in (pp, p, i))
                    and all(b.body_vs_atr(j) >= 0.5 for j in (pp, p, i))
                    and b.c[pp] < b.c[p] < b.c[i]
                    and b.o[p] > b.o[pp] and b.o[i] > b.o[p]
                    and all(b.upper[j] < b.body[j] * 0.6 for j in (pp, p, i))):
                out.append(_cs("Three White Soldiers", "three_white_soldiers", "bullish", i, b,
                               58 + min(14, (vol - 1) * 14),
                               "Three strong up bars with rising opens and closes — "
                               "sustained accumulation.",
                               {"span": {"start": b.dates[pp], "end": b.dates[i]}}))
            if (all(b.bear[j] for j in (pp, p, i))
                    and all(b.body_vs_atr(j) >= 0.5 for j in (pp, p, i))
                    and b.c[pp] > b.c[p] > b.c[i]
                    and b.o[p] < b.o[pp] and b.o[i] < b.o[p]
                    and all(b.lower[j] < b.body[j] * 0.6 for j in (pp, p, i))):
                out.append(_cs("Three Black Crows", "three_black_crows", "bearish", i, b,
                               58 + min(14, (vol - 1) * 14),
                               "Three strong down bars with falling opens and closes — "
                               "sustained distribution.",
                               {"span": {"start": b.dates[pp], "end": b.dates[i]}}))

    # Multi-bar patterns overlap by construction — a three-bar rally trips
    # "Three White Soldiers" on consecutive days — so collapse each slug to its
    # strongest instance within a cooldown window. Without this one swing is
    # counted three or four times and skews the net bias.
    COOLDOWN = 5
    out.sort(key=lambda p: (-p["confidence"], -p["index"]))
    kept: List[Dict[str, Any]] = []
    for p in out:
        if any(q["slug"] == p["slug"] and abs(q["index"] - p["index"]) < COOLDOWN for q in kept):
            continue
        kept.append(p)
    kept.sort(key=lambda p: (-p["index"], -p["confidence"]))
    return kept


# ==========================================================================
# chart patterns — built on an alternating zigzag of swing pivots
# ==========================================================================

def zigzag(b: Bars, window: int = 5, min_move_pct: float = 3.0) -> List[Dict[str, Any]]:
    """Alternating high/low pivots.

    Fractal extremes first, then two passes: enforce alternation (keeping the
    more extreme of any same-type run) and drop legs too small to be structural.
    Without both passes the H&S matcher trips over noise pivots.
    """
    piv: List[Dict[str, Any]] = []
    for i in range(window, b.n - window):
        win_h = b.h[i - window:i + window + 1]
        win_l = b.l[i - window:i + window + 1]
        if b.h[i] == win_h.max() and (win_h == b.h[i]).sum() == 1:
            piv.append({"i": i, "type": "H", "price": float(b.h[i]), "date": b.dates[i]})
        elif b.l[i] == win_l.min() and (win_l == b.l[i]).sum() == 1:
            piv.append({"i": i, "type": "L", "price": float(b.l[i]), "date": b.dates[i]})
    if not piv:
        return []
    piv.sort(key=lambda p: p["i"])

    # pass 1 — alternation
    alt: List[Dict[str, Any]] = [piv[0]]
    for p in piv[1:]:
        last = alt[-1]
        if p["type"] == last["type"]:
            better = (p["price"] > last["price"]) if p["type"] == "H" else (p["price"] < last["price"])
            if better:
                alt[-1] = p
        else:
            alt.append(p)

    # pass 2 — drop legs below the minimum swing size, then re-alternate
    pruned: List[Dict[str, Any]] = [alt[0]]
    for p in alt[1:]:
        prev = pruned[-1]
        move = abs(p["price"] - prev["price"]) / max(prev["price"], 1e-9) * 100
        if move < min_move_pct:
            better = (p["price"] > prev["price"]) if p["type"] == prev["type"] else False
            if p["type"] == prev["type"] and better:
                pruned[-1] = p
            continue
        pruned.append(p)
    return pruned


def _neckline(p1: Dict, p2: Dict) -> Tuple[float, float]:
    """Slope/intercept of the line through two pivots, in (bar index, price)."""
    dx = max(p2["i"] - p1["i"], 1)
    slope = (p2["price"] - p1["price"]) / dx
    return slope, p1["price"] - slope * p1["i"]


def _line_at(slope: float, intercept: float, i: int) -> float:
    return slope * i + intercept


def _break_after(b: Bars, start_i: int, slope: float, intercept: float,
                 direction: str) -> Optional[Dict[str, Any]]:
    """First close through a sloped neckline after `start_i`."""
    for j in range(start_i + 1, b.n):
        line = _line_at(slope, intercept, j)
        if direction == "down" and b.c[j] < line:
            return {"index": j, "date": b.dates[j], "price": _f(b.c[j]),
                    "neckline": _f(line), "bars_ago": b.n - 1 - j,
                    "volume_ratio": _f(b.vol_ratio(j))}
        if direction == "up" and b.c[j] > line:
            return {"index": j, "date": b.dates[j], "price": _f(b.c[j]),
                    "neckline": _f(line), "bars_ago": b.n - 1 - j,
                    "volume_ratio": _f(b.vol_ratio(j))}
    return None


def _dedupe_overlaps(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep the strongest formation among any that share calendar span.

    The zigzag yields many overlapping pivot triples, so without this every
    oscillation reports two or three near-identical patterns.
    """
    items = sorted(items, key=lambda p: (-p["confidence"], p["bars_ago"]))
    kept: List[Dict[str, Any]] = []
    for p in items:
        overlap = any(
            not (p["span"]["end"] < q["span"]["start"] or p["span"]["start"] > q["span"]["end"])
            for q in kept if q["slug"] == p["slug"]
        )
        if not overlap:
            kept.append(p)
    return kept


def detect_head_shoulders(b: Bars, piv: List[Dict], top: bool = True) -> List[Dict[str, Any]]:
    """Head and Shoulders Top (top=True) or Bottom/inverse (top=False)."""
    out: List[Dict[str, Any]] = []
    want = "H" if top else "L"
    other = "L" if top else "H"

    for k in range(len(piv) - 4):
        seq = piv[k:k + 5]
        if [p["type"] for p in seq] != [want, other, want, other, want]:
            continue
        ls, t1, head, t2, rs = seq

        if top:
            if not (head["price"] > ls["price"] and head["price"] > rs["price"]):
                continue
            prominence = (head["price"] - max(ls["price"], rs["price"])) / head["price"]
        else:
            if not (head["price"] < ls["price"] and head["price"] < rs["price"]):
                continue
            prominence = (min(ls["price"], rs["price"]) - head["price"]) / max(head["price"], 1e-9)
        if prominence < 0.015:
            continue

        # shoulders should be near-equal, and the neckline near-level
        sym = abs(ls["price"] - rs["price"]) / max(head["price"], 1e-9)
        if sym > 0.08:
            continue
        neck_tilt = abs(t1["price"] - t2["price"]) / max((t1["price"] + t2["price"]) / 2, 1e-9)
        if neck_tilt > 0.08:
            continue

        left_span = head["i"] - ls["i"]
        right_span = rs["i"] - head["i"]
        if left_span < 3 or right_span < 3:
            continue
        time_ratio = left_span / right_span
        if not (0.35 <= time_ratio <= 2.9):
            continue

        slope, intercept = _neckline(t1, t2)
        neck_at_head = _line_at(slope, intercept, head["i"])
        height = abs(head["price"] - neck_at_head)
        brk = _break_after(b, rs["i"], slope, intercept, "down" if top else "up")

        # Extrapolating a sloped neckline far past the pattern yields absurd
        # levels, so hold it at the right shoulder once the formation is old.
        neck_now = _line_at(slope, intercept, min(b.n - 1, rs["i"] + 40))
        if brk:
            target = brk["neckline"] - height if top else brk["neckline"] + height
            status = "broken out"
        else:
            target = neck_now - height if top else neck_now + height
            status = "forming"

        # volume should fade from left shoulder to right in a textbook formation
        def avg_vol(a: int, z: int) -> float:
            seg = b.v[max(a, 0):max(z, a + 1)]
            return float(seg.mean()) if len(seg) else 0.0
        v_left = avg_vol(ls["i"] - 3, ls["i"] + 4)
        v_right = avg_vol(rs["i"] - 3, rs["i"] + 4)
        vol_fade = v_left > 0 and v_right < v_left

        # Budget sums to ~95 for a textbook, fully-confirmed formation so the
        # top of the scale stays meaningful instead of everything clipping at 100.
        conf = 28
        conf += (1 - min(sym / 0.08, 1)) * 15          # shoulder symmetry
        conf += (1 - min(neck_tilt / 0.08, 1)) * 9     # level neckline
        conf += (1 - min(abs(math.log(time_ratio)) / 1.1, 1)) * 9    # time symmetry
        conf += min(prominence / 0.10, 1) * 12         # head stands clear
        conf += 5 if vol_fade else 0
        if brk:
            conf += 12
            if (brk["volume_ratio"] or 1) > 1.2:
                conf += 5

        name = "Head and Shoulders Top" if top else "Head and Shoulders Bottom"
        slug = "head_shoulders_top" if top else "head_shoulders_bottom"
        direction = "bearish" if top else "bullish"
        recency = b.n - 1 - (brk["index"] if brk else rs["i"])

        out.append({
            "name": name, "slug": slug, "kind": "chart", "direction": direction,
            "confidence": int(round(_clamp(conf))),
            "status": status,
            "date": brk["date"] if brk else rs["date"],
            "bars_ago": recency,
            "span": {"start": ls["date"], "end": (brk or rs)["date"]},
            "points": [
                {"role": "Left shoulder", "date": ls["date"], "price": _f(ls["price"])},
                {"role": "Trough 1" if top else "Peak 1", "date": t1["date"], "price": _f(t1["price"])},
                {"role": "Head", "date": head["date"], "price": _f(head["price"])},
                {"role": "Trough 2" if top else "Peak 2", "date": t2["date"], "price": _f(t2["price"])},
                {"role": "Right shoulder", "date": rs["date"], "price": _f(rs["price"])},
            ],
            "levels": {
                "neckline": _f(neck_now),
                "trigger": _f(neck_now),
                "target": _f(target),
                "invalidation": _f(head["price"]),
                "height": _f(height),
            },
            "breakout": brk,
            "_last_i": rs["i"],
            "_invalidate_above": head["price"] if top else None,
            "_invalidate_below": None if top else head["price"],
            "metrics": {"shoulder_symmetry_pct": _f(sym * 100), "neckline_tilt_pct": _f(neck_tilt * 100),
                        "time_ratio": _f(time_ratio), "volume_fade": vol_fade},
            "note": (f"{'Broken below' if top else 'Broken above'} the neckline on "
                     f"{brk['date']}; measured move {_f(target)}."
                     if brk else
                     f"Right shoulder in place; {'a close below' if top else 'a close above'} "
                     f"{_f(neck_now)} completes it."),
        })
    return _dedupe_overlaps(out)


def detect_double(b: Bars, piv: List[Dict], top: bool = True) -> List[Dict[str, Any]]:
    """Double Top / Double Bottom — the two-peak cousin of H&S."""
    out: List[Dict[str, Any]] = []
    want = "H" if top else "L"
    other = "L" if top else "H"
    for k in range(len(piv) - 2):
        p1, mid, p2 = piv[k:k + 3]
        if [p["type"] for p in (p1, mid, p2)] != [want, other, want]:
            continue
        equality = abs(p1["price"] - p2["price"]) / max(p1["price"], 1e-9)
        if equality > 0.035:
            continue
        depth = abs(((p1["price"] + p2["price"]) / 2) - mid["price"]) / max(p1["price"], 1e-9)
        if depth < 0.07:
            continue
        if p2["i"] - p1["i"] < 20:
            continue

        # Both peaks must be genuine local extremes over a wide window, not just
        # zigzag pivots — otherwise every oscillation reports a double.
        def prominent(p: Dict, win: int = 25) -> bool:
            a, z = max(p["i"] - win, 0), min(p["i"] + win + 1, b.n)
            return (b.h[a:z].max() <= p["price"] * 1.005) if top else \
                   (b.l[a:z].min() >= p["price"] * 0.995)
        if not (prominent(p1) and prominent(p2)):
            continue

        slope, intercept = 0.0, mid["price"]     # flat neckline at the middle pivot
        brk = _break_after(b, p2["i"], slope, intercept, "down" if top else "up")
        height = abs(((p1["price"] + p2["price"]) / 2) - mid["price"])
        target = (mid["price"] - height) if top else (mid["price"] + height)

        conf = 34 + (1 - min(equality / 0.035, 1)) * 18 + min(depth / 0.18, 1) * 16
        if brk:
            conf += 14
            if (brk["volume_ratio"] or 1) > 1.2:
                conf += 4
        out.append({
            "name": "Double Top" if top else "Double Bottom",
            "slug": "double_top" if top else "double_bottom",
            "kind": "chart", "direction": "bearish" if top else "bullish",
            "confidence": int(round(_clamp(conf))),
            "status": "broken out" if brk else "forming",
            "date": brk["date"] if brk else p2["date"],
            "bars_ago": b.n - 1 - (brk["index"] if brk else p2["i"]),
            "span": {"start": p1["date"], "end": (brk or p2)["date"]},
            "points": [
                {"role": "Peak 1" if top else "Low 1", "date": p1["date"], "price": _f(p1["price"])},
                {"role": "Neckline", "date": mid["date"], "price": _f(mid["price"])},
                {"role": "Peak 2" if top else "Low 2", "date": p2["date"], "price": _f(p2["price"])},
            ],
            "levels": {"neckline": _f(mid["price"]), "trigger": _f(mid["price"]),
                       "target": _f(target), "invalidation": _f(max(p1["price"], p2["price"]) if top
                                                               else min(p1["price"], p2["price"])),
                       "height": _f(height)},
            "breakout": brk,
            "_last_i": p2["i"],
            "_invalidate_above": max(p1["price"], p2["price"]) if top else None,
            "_invalidate_below": None if top else min(p1["price"], p2["price"]),
            "metrics": {"peak_equality_pct": _f(equality * 100), "depth_pct": _f(depth * 100)},
            "note": (f"Neckline {'lost' if top else 'reclaimed'} on {brk['date']}; "
                     f"measured move {_f(target)}." if brk else
                     f"Two {'peaks' if top else 'lows'} within {equality * 100:.1f}%; "
                     f"{'a close below' if top else 'a close above'} {_f(mid['price'])} confirms."),
        })
    return _dedupe_overlaps(out)


def detect_cup_and_handle(b: Bars, piv: List[Dict]) -> List[Dict[str, Any]]:
    """Cup and Handle.

    The hard part is rejecting V-bottoms, which are common and look superficially
    similar. The roundedness test measures how much of the cup's time is spent in
    its lower half: a true cup basins out and lingers; a V spikes through.
    """
    out: List[Dict[str, Any]] = []
    highs = [p for p in piv if p["type"] == "H"]

    for left in highs:
        li = left["i"]
        # candidate right rims: later highs within 8% of the left rim
        for right in highs:
            ri = right["i"]
            dur = ri - li
            if not (25 <= dur <= 260):
                continue
            rim_diff = abs(right["price"] - left["price"]) / max(left["price"], 1e-9)
            if rim_diff > 0.08:
                continue

            seg_low_i = int(li + np.argmin(b.l[li:ri + 1]))
            low = float(b.l[seg_low_i])
            rim = (left["price"] + right["price"]) / 2
            depth = (rim - low) / max(rim, 1e-9)
            if not (0.10 <= depth <= 0.55):
                continue

            # the bottom must sit in the middle of the cup, not at either lip
            pos = (seg_low_i - li) / max(dur, 1)
            if not (0.25 <= pos <= 0.75):
                continue

            # roundedness: share of cup bars closing in the lower half of its range
            seg_c = b.c[li:ri + 1]
            lower_half = rim - depth * rim * 0.5
            round_share = float((seg_c <= lower_half).mean())
            if round_share < 0.30:      # a V barely dwells near the low
                continue

            # ---- handle: a shallow drift after the right rim ----------------
            handle_end = min(ri + 60, b.n - 1)
            if handle_end - ri < 3:
                continue
            hseg_l = b.l[ri:handle_end + 1]
            hseg_h = b.h[ri:handle_end + 1]
            h_low_off = int(np.argmin(hseg_l))
            h_low = float(hseg_l[h_low_off])
            handle_depth = (right["price"] - h_low) / max(right["price"], 1e-9)
            if handle_depth <= 0.01 or handle_depth > min(0.18, depth * 0.55):
                continue
            if h_low < rim - depth * rim * 0.55:     # handle must stay in the upper half
                continue
            h_low_i = ri + h_low_off
            handle_len = h_low_i - ri
            if not (3 <= handle_len <= 55):
                continue

            trigger = float(max(hseg_h[:h_low_off + 1].max(), right["price"]))
            brk = None
            for j in range(h_low_i + 1, b.n):
                if b.c[j] > trigger:
                    brk = {"index": j, "date": b.dates[j], "price": _f(b.c[j]),
                           "bars_ago": b.n - 1 - j, "volume_ratio": _f(b.vol_ratio(j))}
                    break
            target = trigger + (rim - low)

            conf = 30
            conf += min(round_share / 0.55, 1) * 16                     # cup shape
            conf += (1 - min(rim_diff / 0.08, 1)) * 11                  # even rims
            conf += (1 - min(abs(pos - 0.5) / 0.25, 1)) * 8             # centred bottom
            conf += min(handle_depth / (depth * 0.4 + 1e-9), 1) * 6     # real handle
            conf += 5 if 0.12 <= depth <= 0.35 else 0                   # classic depth
            if brk:
                conf += 13
                if (brk["volume_ratio"] or 1) > 1.3:
                    conf += 6

            out.append({
                "name": "Cup and Handle", "slug": "cup_and_handle",
                "kind": "chart", "direction": "bullish",
                "confidence": int(round(_clamp(conf))),
                "status": "broken out" if brk else "forming",
                "date": brk["date"] if brk else b.dates[h_low_i],
                "bars_ago": b.n - 1 - (brk["index"] if brk else h_low_i),
                "span": {"start": left["date"], "end": (brk["date"] if brk else b.dates[handle_end])},
                "points": [
                    {"role": "Left rim", "date": left["date"], "price": _f(left["price"])},
                    {"role": "Cup low", "date": b.dates[seg_low_i], "price": _f(low)},
                    {"role": "Right rim", "date": right["date"], "price": _f(right["price"])},
                    {"role": "Handle low", "date": b.dates[h_low_i], "price": _f(h_low)},
                ],
                "levels": {"trigger": _f(trigger), "target": _f(target),
                           "invalidation": _f(h_low), "height": _f(rim - low),
                           "neckline": _f(trigger)},
                "breakout": brk,
                "_last_i": h_low_i,
                "_invalidate_above": None,
                "_invalidate_below": h_low,
                "metrics": {"cup_depth_pct": _f(depth * 100), "handle_depth_pct": _f(handle_depth * 100),
                            "cup_bars": dur, "handle_bars": handle_len,
                            "roundedness": _f(round_share * 100), "rim_diff_pct": _f(rim_diff * 100)},
                "note": (f"Broke the {_f(trigger)} rim on {brk['date']}; measured move "
                         f"{_f(target)}." if brk else
                         f"{depth * 100:.0f}% cup over {dur} bars with a "
                         f"{handle_depth * 100:.0f}% handle; trigger {_f(trigger)}."),
            })

    return _dedupe_overlaps(out)


# ==========================================================================
# top-level entry point
# ==========================================================================

CATALOG = {
    "bullish_engulfing": "Two bars: a down bar fully swallowed by the next up bar. Buyers took control.",
    "bearish_engulfing": "Two bars: an up bar fully swallowed by the next down bar. Sellers took control.",
    "morning_star": "Three bars at a low: capitulation, indecision, then strong recovery.",
    "evening_star": "Three bars at a high: strength, indecision, then a decisive reversal down.",
    "hammer": "Long lower wick after a decline — the low was rejected.",
    "shooting_star": "Long upper wick after an advance — the high was rejected.",
    "piercing_line": "Gap down, then a close back above the midpoint of the prior down bar.",
    "dark_cloud_cover": "Gap up, then a close back below the midpoint of the prior up bar.",
    "bullish_harami": "A small up bar contained by the prior long down bar — downside momentum stalling.",
    "bearish_harami": "A small down bar contained by the prior long up bar — upside momentum stalling.",
    "three_white_soldiers": "Three consecutive strong up bars with rising opens and closes.",
    "three_black_crows": "Three consecutive strong down bars with falling opens and closes.",
    "head_shoulders_top": "Three peaks, the middle highest, over a level neckline. Bearish once the neckline breaks.",
    "head_shoulders_bottom": "Three troughs, the middle lowest, under a level neckline. Bullish once the neckline breaks.",
    "cup_and_handle": "A rounded base, a recovery to the old high, then a shallow drift before breakout.",
    "double_top": "Two peaks at the same level separated by a trough. Bearish below the trough.",
    "double_bottom": "Two lows at the same level separated by a peak. Bullish above the peak.",
}


FORMING_SHELF_LIFE = 65     # bars a formation may sit unconfirmed before it is stale
MAX_TRIGGER_DISTANCE = 0.20 # a trigger further than this from spot is not a setup


def _resolve_status(b: Bars, p: Dict[str, Any]) -> Dict[str, Any]:
    """Decide whether an unconfirmed formation is still live.

    A pattern that never triggered and has since been overrun — price above the
    head of an H&S top, below the handle low of a cup — is dead, not "forming".
    Without this the UI reports a neckline hundreds of points from spot.
    """
    if p.get("breakout"):
        target = (p.get("levels") or {}).get("target")
        if target:
            after_h = b.h[p["breakout"]["index"]:]
            after_l = b.l[p["breakout"]["index"]:]
            hit = (len(after_h) and float(after_h.max()) >= target) if p["direction"] == "bullish" \
                else (len(after_l) and float(after_l.min()) <= target)
            if hit:
                p["status"] = "target met"
                p["note"] = (f"Broke out {p['breakout']['date']} and reached the {target} "
                             "measured move — played out.")
                return p
        # Broke out, then came back: closing 3% on the wrong side of the trigger
        # means the move failed. It used to stay "broken out" for months and keep
        # adding to the bias.
        trigger = (p.get("levels") or {}).get("trigger")
        spot = float(b.c[-1])
        if trigger and (spot < trigger * 0.97 if p["direction"] == "bullish" else spot > trigger * 1.03):
            p["status"] = "failed"
            p["note"] = (f"Broke out {p['breakout']['date']} but price is back at {_f(spot)}, the wrong "
                         f"side of the {trigger} trigger — the breakout failed.")
        return p

    last_i = p.get("_last_i")
    if last_i is None:
        return p

    after_h = b.h[last_i + 1:]
    after_l = b.l[last_i + 1:]

    inv_above = p.get("_invalidate_above")
    inv_below = p.get("_invalidate_below")
    invalidated = False
    if inv_above is not None and len(after_h) and float(after_h.max()) > inv_above:
        invalidated = True
    if inv_below is not None and len(after_l) and float(after_l.min()) < inv_below:
        invalidated = True

    # A neckline 30% from spot is arithmetic, not a setup you can act on.
    trigger = (p.get("levels") or {}).get("trigger")
    spot = float(b.c[-1])
    if (not invalidated and trigger
            and abs(trigger / spot - 1) > MAX_TRIGGER_DISTANCE):
        p["status"] = "distant"
        p["note"] = (f"Trigger {trigger} sits {abs(trigger / spot - 1) * 100:.0f}% from "
                     f"the current {_f(spot)} — structurally intact but not actionable here.")
        return p

    age = b.n - 1 - last_i
    if invalidated:
        p["status"] = "invalidated"
        p["note"] = ("Price moved through the "
                     f"{'head' if 'shoulders' in p['slug'] else 'invalidation'} level "
                     f"({_f(inv_above if inv_above is not None else inv_below)}) "
                     "without the neckline breaking — formation void.")
    elif age > FORMING_SHELF_LIFE:
        p["status"] = "expired"
        p["note"] = (f"Right side completed {age} bars ago and never triggered; "
                     "treat as stale structure, not an active setup.")
    return p


def analyze(df: pd.DataFrame,
            lookback_candles: int = 70,
            chart_recency: int = 220,
            max_candles: int = 8,
            max_chart: int = 6) -> Dict[str, Any]:
    """Full pattern read for one ticker.

    Returns the recent candlestick signals, the active chart formations, and a
    net bias that weights every hit by confidence and how long ago it fired.
    """
    if df is None or len(df) < 40:
        return {"ok": False, "reason": f"need >=40 bars, got {0 if df is None else len(df)}"}

    b = Bars(df)
    candles = detect_candlesticks(b, lookback=lookback_candles)[:max_candles]

    piv = zigzag(b)
    chart: List[Dict[str, Any]] = []
    if len(piv) >= 3:
        chart += detect_head_shoulders(b, piv, top=True)
        chart += detect_head_shoulders(b, piv, top=False)
        chart += detect_double(b, piv, top=True)
        chart += detect_double(b, piv, top=False)
        chart += detect_cup_and_handle(b, piv)

    # Resolve unconfirmed formations before ranking, then drop the dead ones.
    chart = [_resolve_status(b, c) for c in chart]
    dead = ("invalidated", "expired", "distant")
    chart = [c for c in chart if c["bars_ago"] <= chart_recency and c["status"] not in dead]
    # A completed move older than a quarter is history, not context.
    chart = [c for c in chart if not (c["status"] in ("target met", "failed") and c["bars_ago"] > 60)]

    # Live setups first, then recent confirmations; strength breaks ties.
    order = {"forming": 0, "broken out": 1, "target met": 2, "failed": 3}
    chart.sort(key=lambda c: (order.get(c["status"], 2),
                              c["bars_ago"] - c["confidence"] * 0.5))
    chart = chart[:max_chart]
    for c in chart:
        for k in ("_last_i", "_invalidate_above", "_invalidate_below"):
            c.pop(k, None)

    for p in candles + chart:
        p["description"] = CATALOG.get(p["slug"], "")

    # --- net bias: confidence x recency decay, chart patterns weigh heavier ---
    bull = bear = 0.0
    for p in candles:
        w = (p["confidence"] / 100) * math.exp(-p["bars_ago"] / 25.0)
        bull += w if p["direction"] == "bullish" else 0
        bear += w if p["direction"] == "bearish" else 0
    for p in chart:
        if p["status"] in ("target met", "failed"):
            continue                    # the move is over either way; it is not a forecast
        w = (p["confidence"] / 100) * math.exp(-p["bars_ago"] / 90.0) * 1.8
        bull += w if p["direction"] == "bullish" else 0
        bear += w if p["direction"] == "bearish" else 0

    total = bull + bear
    # Direction is the ratio; magnitude is scaled by how much evidence there is,
    # so one stale candlestick cannot produce a maximal reading.
    ratio = (bull - bear) / total if total > 1e-6 else 0.0
    conviction = min(1.0, total / 0.9)
    bias_score = round(ratio * conviction * 100, 1)
    if bias_score >= 35:
        label = "Bullish"
    elif bias_score >= 12:
        label = "Leaning bullish"
    elif bias_score <= -35:
        label = "Bearish"
    elif bias_score <= -12:
        label = "Leaning bearish"
    else:
        label = "Neutral / mixed"

    active = [c for c in chart if c["status"] == "forming"]
    fresh = [c for c in candles if c["bars_ago"] <= 5]
    bits = []
    if active:
        bits.append(f"{active[0]['name']} forming (trigger {active[0]['levels'].get('trigger')})")
    if fresh:
        bits.append(f"{fresh[0]['name']} {fresh[0]['bars_ago']} bars ago")
    if not bits:
        bits.append("no active formation" if not chart else f"{chart[0]['name']} {chart[0]['status']}")

    return {
        "ok": True,
        "candlestick": candles,
        "chart": chart,
        "counts": {"candlestick": len(candles), "chart": len(chart),
                   "bullish": sum(1 for p in candles + chart if p["direction"] == "bullish"),
                   "bearish": sum(1 for p in candles + chart if p["direction"] == "bearish")},
        "bias": {"score": bias_score, "label": label,
                 "conviction": round(conviction, 2),
                 "bullish_weight": round(bull, 2), "bearish_weight": round(bear, 2)},
        "summary": "; ".join(bits),
        "pivots": [{"date": p["date"], "type": p["type"], "price": _f(p["price"])} for p in piv[-24:]],
    }
