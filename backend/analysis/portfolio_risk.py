"""Portfolio risk from the holdings' own price history.

Adapted from the pack's risk module, with its hand-typed stress coefficients
("-16% x beta if the sector is Cloud") replaced by what each holding really did
in those periods.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

EPISODES = [
    ("covid", "Covid crash", "2020-02-19", "2020-03-23"),
    ("bear22", "2022 bear market", "2022-01-03", "2022-10-12"),
    ("tariff25", "April 2025 tariff sell-off", "2025-02-19", "2025-04-08"),
]


def _closes(bars: List[Dict[str, Any]]) -> pd.Series:
    s = pd.Series({b["d"]: b["c"] for b in bars if b.get("c")}, dtype=float)
    return s[~s.index.duplicated(keep="last")].sort_index()


def _span_return(s: pd.Series, start: str, end: str) -> Optional[float]:
    """Return over a window, only if the series really covers its start."""
    w = s[(s.index >= start) & (s.index <= end)]
    if s.empty or s.index[0] > start or len(w) < 5:
        return None
    return float(w.iloc[-1] / w.iloc[0] - 1)


def analyze(positions: List[Dict[str, Any]], bars: Dict[str, List[Dict]],
            spy_bars: List[Dict]) -> Dict[str, Any]:
    """`positions` need ticker and value; `bars` should reach back past 2020."""
    closes = {p["ticker"]: _closes(bars.get(p["ticker"]) or []) for p in positions}
    spy = _closes(spy_bars)
    used = [p for p in positions if len(closes[p["ticker"]]) >= 126 and p["value"] > 0]
    if not used or len(spy) < 126:
        return {"ok": False, "reason": "Not enough price history to measure risk."}

    names = [p["ticker"] for p in used]
    total = float(sum(p["value"] for p in used))
    w = np.array([p["value"] / total for p in used])
    px = pd.DataFrame({t: closes[t] for t in names}).join(spy.rename("_SPY"), how="inner")
    rets = px.pct_change(fill_method=None).tail(252).dropna()
    if len(rets) < 60:
        return {"ok": False, "reason": "The holdings share fewer than 60 trading days of history."}
    r, m = rets[names].to_numpy(), rets["_SPY"].to_numpy()
    cov = np.atleast_2d(np.cov(r, rowvar=False))
    port = r @ w
    vol = float(np.sqrt(w @ cov @ w))
    share = w * (cov @ w) / vol ** 2                    # sums to 1 by construction
    var95 = float(np.percentile(port, 5))
    beta = float(np.cov(port, m)[0, 1] / np.var(m, ddof=1))

    corr = np.corrcoef(r, rowvar=False) if len(names) > 1 else np.array([[1.0]])
    top = [int(i) for i in np.argsort(-w)[:12]]
    pairs = [(corr[i, j], names[i], names[j]) for i in range(len(names)) for j in range(i)]
    big = max(pairs) if pairs else None
    # Correlation-weighted count: 10 names that move as one are closer to 1 position.
    spread = float(w @ corr @ w)

    episodes = []
    for key, label, a, b in EPISODES:
        market = _span_return(spy, a, b)
        if market is None:
            continue
        total_ret, assumed = 0.0, []
        for p, wi in zip(used, w):
            x = _span_return(closes[p["ticker"]], a, b)
            if x is None:                                # not listed yet: use its beta instead
                own = rets[p["ticker"]].to_numpy()
                x = max(-0.95, float(np.cov(own, m)[0, 1] / np.var(m, ddof=1)) * market)
                assumed.append(p["ticker"])
            total_ret += wi * x
        episodes.append({"id": key, "label": label, "from": a, "to": b,
                         "portfolio_pct": round(total_ret * 100, 1), "loss": round(total_ret * total, 0),
                         "market_pct": round(market * 100, 1), "assumed": assumed})

    return {
        "ok": True, "days": len(rets), "value": round(total, 2),
        "vol_annual": round(vol * np.sqrt(252) * 100, 1),
        "market_vol": round(float(np.std(m, ddof=1)) * np.sqrt(252) * 100, 1),
        "beta": round(beta, 2),
        "var95": round(-var95 * total, 0), "var95_pct": round(-var95 * 100, 2),
        "cvar95": round(-float(port[port <= var95].mean()) * total, 0),
        "worst_day_pct": round(float(port.min()) * 100, 2), "worst_day": str(rets.index[int(port.argmin())]),
        "effective_positions": round(1 / spread, 1) if spread > 0 else None,
        "contribution": sorted(
            [{"ticker": t, "weight": round(float(a) * 100, 1), "risk": round(float(b) * 100, 1)}
             for t, a, b in zip(names, w, share)], key=lambda x: -x["risk"]),
        "correlation": {"tickers": [names[i] for i in top],
                        "matrix": [[round(float(corr[i, j]), 2) for j in top] for i in top]},
        "closest_pair": {"a": big[1], "b": big[2], "corr": round(float(big[0]), 2)} if big else None,
        "episodes": episodes,
        "left_out": [p["ticker"] for p in positions if p["ticker"] not in names],
    }
