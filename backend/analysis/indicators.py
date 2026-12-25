"""Technical indicators, implemented directly on pandas/numpy.

Deliberately not pandas-ta: that package is unmaintained and breaks against
numpy 2.x, and every indicator here is a dozen lines anyway. Each function takes
an OHLCV DataFrame and returns plain Python floats/lists ready for JSON.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd


def _f(x: Any) -> Optional[float]:
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(v) or math.isinf(v)) else round(v, 4)


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=max(2, n // 2)).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=max(2, n // 2)).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    # Wilder smoothing
    avg_gain = gain.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    avg_loss = loss.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    out = 100 - (100 / (1 + rs))
    return out.fillna(100.0).where(avg_loss.notna(), np.nan)


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9):
    line = ema(close, fast) - ema(close, slow)
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return line, sig, line - sig


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0):
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=max(2, n // 2)).std()
    return mid + k * sd, mid, mid - k * sd, sd


def true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["Close"].shift(1)
    return pd.concat([
        df["High"] - df["Low"],
        (df["High"] - prev_close).abs(),
        (df["Low"] - prev_close).abs(),
    ], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return true_range(df).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def adx(df: pd.DataFrame, n: int = 14):
    up = df["High"].diff()
    down = -df["Low"].diff()
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    tr = true_range(df).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    plus_di = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / n, adjust=False, min_periods=n).mean() / tr
    minus_di = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / n, adjust=False, min_periods=n).mean() / tr
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False, min_periods=n).mean(), plus_di, minus_di


def stochastic(df: pd.DataFrame, n: int = 14, d: int = 3):
    low_n = df["Low"].rolling(n, min_periods=n // 2).min()
    high_n = df["High"].rolling(n, min_periods=n // 2).max()
    k = 100 * (df["Close"] - low_n) / (high_n - low_n).replace(0, np.nan)
    return k, k.rolling(d, min_periods=1).mean()


def obv(df: pd.DataFrame) -> pd.Series:
    direction = np.sign(df["Close"].diff().fillna(0.0))
    return (direction * df["Volume"]).cumsum()


def vwap(df: pd.DataFrame, n: int = 20) -> pd.Series:
    tp = (df["High"] + df["Low"] + df["Close"]) / 3
    pv = (tp * df["Volume"]).rolling(n, min_periods=2).sum()
    vol = df["Volume"].rolling(n, min_periods=2).sum().replace(0, np.nan)
    return pv / vol


def ichimoku(df: pd.DataFrame):
    def mid(n):
        return (df["High"].rolling(n, min_periods=n // 2).max()
                + df["Low"].rolling(n, min_periods=n // 2).min()) / 2
    tenkan, kijun = mid(9), mid(26)
    span_a = ((tenkan + kijun) / 2).shift(26)
    span_b = mid(52).shift(26)
    return tenkan, kijun, span_a, span_b


def compute_all(df: pd.DataFrame, light: bool = False) -> Dict[str, Any]:
    """Full indicator snapshot plus the series the chart overlays need.

    `light=True` skips the overlay series, which is what a 500-name prescreen
    wants: the scalar snapshot is the part the score reads, and building 13
    aligned 260-point arrays per name is pure waste when nothing will chart them.
    """
    if df is None or len(df) < 30:
        return {"ok": False, "reason": f"need >=30 bars, got {0 if df is None else len(df)}"}

    close, high, low, vol = df["Close"], df["High"], df["Low"], df["Volume"]
    last = float(close.iloc[-1])

    mas = {f"sma{n}": sma(close, n) for n in (10, 20, 50, 100, 200)}
    mas.update({f"ema{n}": ema(close, n) for n in (9, 21, 50)})
    r = rsi(close)
    macd_line, macd_sig, macd_hist = macd(close)
    bb_up, bb_mid, bb_low, bb_sd = bollinger(close)
    adx_v, plus_di, minus_di = adx(df)
    k, d = stochastic(df)
    atr_v = atr(df)
    obv_v = obv(df)
    vwap_v = vwap(df)
    tenkan, kijun, span_a, span_b = ichimoku(df)

    avg_vol_20 = float(vol.rolling(20, min_periods=5).mean().iloc[-1] or 0)
    avg_vol_60 = float(vol.rolling(60, min_periods=10).mean().iloc[-1] or 0)
    last_vol = float(vol.iloc[-1] or 0)

    def ret(days: int) -> Optional[float]:
        if len(close) <= days:
            return None
        base = float(close.iloc[-1 - days])
        return _f((last / base - 1) * 100) if base else None

    window = close.tail(252)
    hi_52 = float(window.max()) if len(window) else None
    lo_52 = float(window.min()) if len(window) else None

    daily_ret = close.pct_change().dropna()
    vol_ann = _f(float(daily_ret.tail(60).std()) * math.sqrt(252) * 100) if len(daily_ret) > 20 else None

    snapshot = {
        "ok": True,
        "price": _f(last),
        "sma": {k2: _f(v.iloc[-1]) for k2, v in mas.items()},
        "rsi": _f(r.iloc[-1]),
        "rsi_prev": _f(r.iloc[-6]) if len(r) > 6 else None,
        "macd": _f(macd_line.iloc[-1]),
        "macd_signal": _f(macd_sig.iloc[-1]),
        "macd_hist": _f(macd_hist.iloc[-1]),
        "macd_hist_prev": _f(macd_hist.iloc[-2]) if len(macd_hist) > 2 else None,
        "bb_upper": _f(bb_up.iloc[-1]), "bb_mid": _f(bb_mid.iloc[-1]), "bb_lower": _f(bb_low.iloc[-1]),
        "bb_pct": _f((last - bb_low.iloc[-1]) / (bb_up.iloc[-1] - bb_low.iloc[-1]) * 100)
                  if _f(bb_up.iloc[-1]) and _f(bb_low.iloc[-1]) and bb_up.iloc[-1] != bb_low.iloc[-1] else None,
        "bb_width": _f((bb_up.iloc[-1] - bb_low.iloc[-1]) / bb_mid.iloc[-1] * 100) if _f(bb_mid.iloc[-1]) else None,
        "adx": _f(adx_v.iloc[-1]), "plus_di": _f(plus_di.iloc[-1]), "minus_di": _f(minus_di.iloc[-1]),
        "stoch_k": _f(k.iloc[-1]), "stoch_d": _f(d.iloc[-1]),
        "atr": _f(atr_v.iloc[-1]),
        "atr_pct": _f(atr_v.iloc[-1] / last * 100) if last else None,
        "obv": _f(obv_v.iloc[-1]),
        "obv_slope_20": _f((obv_v.iloc[-1] - obv_v.iloc[-21]) / abs(obv_v.iloc[-21]) * 100)
                        if len(obv_v) > 21 and obv_v.iloc[-21] else None,
        "vwap20": _f(vwap_v.iloc[-1]),
        "ichimoku": {"tenkan": _f(tenkan.iloc[-1]), "kijun": _f(kijun.iloc[-1]),
                     "span_a": _f(span_a.iloc[-1]), "span_b": _f(span_b.iloc[-1])},
        "volume": last_vol, "avg_volume_20": avg_vol_20, "avg_volume_60": avg_vol_60,
        "rel_volume": _f(last_vol / avg_vol_20) if avg_vol_20 else None,
        "returns": {"1d": ret(1), "5d": ret(5), "1m": ret(21), "3m": ret(63),
                    "6m": ret(126), "1y": ret(252)},
        "high_52w": _f(hi_52), "low_52w": _f(lo_52),
        "pct_from_52w_high": _f((last / hi_52 - 1) * 100) if hi_52 else None,
        "pct_off_52w_low": _f((last / lo_52 - 1) * 100) if lo_52 else None,
        "range_position": _f((last - lo_52) / (hi_52 - lo_52) * 100) if hi_52 and lo_52 and hi_52 != lo_52 else None,
        "volatility_ann": vol_ann,
        "bars": len(df),
    }
    if not light:
        snapshot["series"] = _overlay_series(df, mas, r, macd_line, macd_sig, macd_hist,
                                             bb_up, bb_mid, bb_low, vwap_v)
    snapshot["trend"] = _trend_label(snapshot)
    return snapshot


def _overlay_series(df, mas, r, macd_line, macd_sig, macd_hist, bb_up, bb_mid, bb_low, vwap_v,
                    tail: int = 260) -> Dict[str, List]:
    """Indicator series aligned to bar timestamps, trimmed for chart payload size."""
    idx = df.index[-tail:]
    ts = [int(t.timestamp()) for t in idx]
    def col(s):
        return [_f(v) for v in s.reindex(idx).tolist()]
    return {
        "t": ts,
        "sma20": col(mas["sma20"]), "sma50": col(mas["sma50"]),
        "sma200": col(mas["sma200"]), "ema21": col(mas["ema21"]),
        "rsi": col(r),
        "macd": col(macd_line), "macd_signal": col(macd_sig), "macd_hist": col(macd_hist),
        "bb_upper": col(bb_up), "bb_mid": col(bb_mid), "bb_lower": col(bb_low),
        "vwap": col(vwap_v),
    }


def _trend_label(s: Dict[str, Any]) -> Dict[str, Any]:
    """Human-readable trend read, plus the stack test the score reuses."""
    price = s["price"]
    sma = s["sma"]
    s20, s50, s200 = sma.get("sma20"), sma.get("sma50"), sma.get("sma200")
    stacked_up = all(v is not None for v in (s20, s50, s200)) and price > s20 > s50 > s200
    stacked_dn = all(v is not None for v in (s20, s50, s200)) and price < s20 < s50 < s200
    adx_v = s.get("adx") or 0

    if stacked_up:
        label = "Strong uptrend"
    elif s50 and s200 and price > s50 and price > s200:
        label = "Uptrend"
    elif stacked_dn:
        label = "Strong downtrend"
    elif s50 and s200 and price < s50 and price < s200:
        label = "Downtrend"
    else:
        label = "Range / transition"

    return {
        "label": label,
        "stacked_bullish": stacked_up,
        "stacked_bearish": stacked_dn,
        "adx_strength": "strong" if adx_v >= 25 else ("moderate" if adx_v >= 20 else "weak"),
        "above_200dma": bool(s200 and price > s200),
        "golden_cross": bool(s50 and s200 and s50 > s200),
    }
