"""Market data: prices, quotes, profiles, fundamentals, analysts, insiders, options.

yfinance is the keyless backbone; Stooq is a pure-CSV fallback for price history
so the scanner still charts something if Yahoo throttles us. Keyed providers
(Finnhub/FMP) register the same categories and are picked up automatically by
the fallback chain once a key is present.
"""
from __future__ import annotations

import io
import math
import random
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
import yfinance as yf

from .. import cache
from ..caller import http_get, provides
from ..config import get_key

# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _clean(x: Any) -> Any:
    """NaN/inf -> None so the value survives JSON serialisation."""
    if x is None:
        return None
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.floating, float)):
        f = float(x)
        return None if (math.isnan(f) or math.isinf(f)) else f
    if isinstance(x, (np.bool_, bool)):
        return bool(x)
    if isinstance(x, pd.Timestamp):
        return x.isoformat()
    return x


def frame_to_bars(df: pd.DataFrame) -> List[Dict[str, Any]]:
    """OHLCV DataFrame -> list of bar dicts with epoch-second timestamps."""
    if df is None or df.empty:
        return []
    df = df.dropna(subset=["Close"])
    bars = []
    for ts, row in df.iterrows():
        t = ts.to_pydatetime()
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        bars.append({
            "t": int(t.timestamp()),
            "d": t.strftime("%Y-%m-%d"),
            "o": _clean(row.get("Open")), "h": _clean(row.get("High")),
            "l": _clean(row.get("Low")),  "c": _clean(row.get("Close")),
            "v": int(row.get("Volume") or 0),
        })
    return bars


def bars_to_frame(bars: List[Dict[str, Any]]) -> pd.DataFrame:
    if not bars:
        return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])
    df = pd.DataFrame(bars)
    df.index = pd.to_datetime(df["t"], unit="s", utc=True)
    out = df[["o", "h", "l", "c", "v"]].copy()
    out.columns = ["Open", "High", "Low", "Close", "Volume"]
    return out.astype(float)


# --------------------------------------------------------------------------
# price history
# --------------------------------------------------------------------------

@provides("yfinance", "price_history")
def yf_price_history(ticker: str, period: str = "2y", interval: str = "1d") -> List[Dict]:
    df = yf.Ticker(ticker).history(period=period, interval=interval,
                                   auto_adjust=False, actions=False, timeout=25)
    return frame_to_bars(df)


@provides("stooq", "price_history")
def stooq_price_history(ticker: str, period: str = "2y", interval: str = "1d") -> List[Dict]:
    if interval != "1d":
        raise ValueError("stooq serves daily bars only")
    r = http_get(f"https://stooq.com/q/d/l/?s={ticker.lower()}.us&i=d", provider="stooq", timeout=20)
    df = pd.read_csv(io.StringIO(r.text))
    if df.empty or "Close" not in df.columns:
        raise ValueError("stooq returned no rows")
    df["Date"] = pd.to_datetime(df["Date"], utc=True)
    df = df.set_index("Date")
    years = {"6mo": 0.5, "1y": 1, "2y": 2, "5y": 5, "10y": 10, "max": 50}.get(period, 2)
    cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=int(365 * years))
    return frame_to_bars(df[df.index >= cutoff])


def get_history(ticker: str, period: str = "2y", interval: str = "1d") -> List[Dict]:
    """Cached price history through the fallback chain."""
    from ..caller import call_with_fallback
    cat = "price_intraday" if interval != "1d" else "price_daily"
    key = f"hist:{ticker}:{period}:{interval}"
    def produce():
        for attempt in range(2):
            res = call_with_fallback("price_history", ticker=ticker, period=period, interval=interval)
            if res["ok"] and res["data"]:
                return res["data"]
            if attempt == 0:          # Yahoo sometimes answers a valid ticker with zero rows
                time.sleep(1.2)
        return None
    return cache.get_or_set(key, cache.ttl_for(cat), produce) or []


_warm = threading.Event()
_warm_lock = threading.Lock()


def warm_up_yahoo() -> None:
    """Make one Yahoo request alone before any parallel ones.

    yfinance fetches a session token and creates its cache folder on first use.
    When eight threads did that together, some were refused with "Invalid Crumb".
    """
    if _warm.is_set():
        return
    with _warm_lock:
        if not _warm.is_set():
            try:
                yf.Ticker("SPY").info
            except Exception:  # noqa: BLE001 - the real calls report their own errors
                pass
            _warm.set()


def batch_history(tickers: List[str], period: str = "1y", interval: str = "1d",
                  workers: int = 8) -> Dict[str, List[Dict]]:
    """Bulk price download. One Yahoo request for the whole batch beats N requests
    by roughly an order of magnitude, which is what makes a 200-name scan viable."""
    out: Dict[str, List[Dict]] = {}
    missing: List[str] = []
    for t in tickers:
        hit = cache.get(f"hist:{t}:{period}:{interval}")
        if hit:
            out[t] = hit
        else:
            missing.append(t)
    if not missing:
        return out

    warm_up_yahoo()
    chunks = [missing[i:i + 60] for i in range(0, len(missing), 60)]
    for n, chunk in enumerate(chunks + [None]):
        if chunk is None:                 # second try for the odd one that dropped out
            chunk = [t for t in missing if t not in out][:60]
            if not chunk:
                break
        try:
            raw = yf.download(chunk, period=period, interval=interval, auto_adjust=False,
                              actions=False, progress=False, threads=workers,
                              group_by="ticker", timeout=40)
        except Exception:
            raw = None
        if raw is None or raw.empty:
            continue
        for t in chunk:
            try:
                sub = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
                bars = frame_to_bars(sub)
            except (KeyError, TypeError):
                bars = []
            if bars:
                out[t] = bars
                cache.set(f"hist:{t}:{period}:{interval}", bars,
                          cache.ttl_for("price_daily" if interval == "1d" else "price_intraday"))
    return out


# --------------------------------------------------------------------------
# quote + profile
# --------------------------------------------------------------------------

@provides("yfinance", "quote")
def yf_quote(ticker: str) -> Dict[str, Any]:
    fi = yf.Ticker(ticker).fast_info
    def g(k):
        try:
            return _clean(fi.get(k))
        except Exception:
            return None
    price = g("lastPrice")
    prev = g("previousClose")
    if price is None:
        raise ValueError("no last price")
    chg = (price - prev) if (price is not None and prev) else None
    return {
        "ticker": ticker, "price": price, "prev_close": prev,
        "change": _clean(chg),
        "change_pct": _clean((chg / prev * 100) if (chg is not None and prev) else None),
        "day_high": g("dayHigh"), "day_low": g("dayLow"), "open": g("open"),
        "volume": g("lastVolume"), "avg_volume": g("threeMonthAverageVolume"),
        "market_cap": g("marketCap"), "shares": g("shares"),
        "year_high": g("yearHigh"), "year_low": g("yearLow"),
        "currency": g("currency") or "USD",
        "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


@provides("finnhub", "quote")
def finnhub_quote(ticker: str) -> Dict[str, Any]:
    key = get_key("finnhub")
    j = http_get(f"https://finnhub.io/api/v1/quote?symbol={ticker}&token={key}",
                 provider="finnhub").json()
    if not j.get("c"):
        raise ValueError("finnhub empty quote")
    return {"ticker": ticker, "price": j["c"], "prev_close": j.get("pc"),
            "change": j.get("d"), "change_pct": j.get("dp"),
            "day_high": j.get("h"), "day_low": j.get("l"), "open": j.get("o"),
            "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds")}


@provides("yfinance", "profile")
def yf_profile(ticker: str) -> Dict[str, Any]:
    # Yahoo throttles .info hard under parallel load. One backoff retry recovers
    # the large majority of failures and costs nothing when the first call works.
    warm_up_yahoo()
    info: Dict[str, Any] = {}
    for attempt in range(2):
        try:
            info = yf.Ticker(ticker).info or {}
        except Exception:
            info = {}
        if info.get("symbol") or info.get("shortName"):
            break
        if attempt == 0:
            time.sleep(0.6 + random.random() * 0.9)
    if not info.get("symbol") and not info.get("shortName"):
        raise ValueError("no profile")
    keep = [
        "shortName", "longName", "sector", "industry", "country", "website",
        "longBusinessSummary", "fullTimeEmployees", "marketCap", "enterpriseValue",
        "trailingPE", "forwardPE", "priceToBook", "priceToSalesTrailing12Months",
        "enterpriseToEbitda", "pegRatio", "trailingPegRatio", "profitMargins",
        "grossMargins", "operatingMargins", "ebitdaMargins", "returnOnEquity",
        "returnOnAssets", "revenueGrowth", "earningsGrowth", "earningsQuarterlyGrowth",
        "debtToEquity", "currentRatio", "quickRatio", "totalCash", "totalDebt",
        "freeCashflow", "operatingCashflow", "totalRevenue", "revenuePerShare",
        "beta", "dividendYield", "dividendRate", "payoutRatio", "fiveYearAvgDividendYield",
        "shortPercentOfFloat", "shortRatio", "heldPercentInstitutions", "heldPercentInsiders",
        "targetMeanPrice", "targetHighPrice", "targetLowPrice", "targetMedianPrice",
        "recommendationKey", "recommendationMean", "numberOfAnalystOpinions",
        "fiftyTwoWeekHigh", "fiftyTwoWeekLow", "fiftyDayAverage", "twoHundredDayAverage",
        "averageVolume", "averageVolume10days", "floatShares", "sharesOutstanding",
        "trailingEps", "forwardEps", "bookValue", "currentPrice",
    ]
    out = {k: _clean(info.get(k)) for k in keep}
    out["ticker"] = ticker
    summary = out.pop("longBusinessSummary", None)
    out["business_summary"] = (summary[:900] if summary else None)
    return out


def get_profile(ticker: str) -> Dict[str, Any]:
    from ..caller import call_with_fallback
    def produce():
        res = call_with_fallback("profile", ticker=ticker)
        return res["data"] if res["ok"] else None
    return cache.get_or_set(f"profile:{ticker}", cache.ttl_for("profile"), produce) or {}


def get_quote(ticker: str) -> Dict[str, Any]:
    from ..caller import call_with_fallback
    def produce():
        res = call_with_fallback("quote", ticker=ticker)
        return res["data"] if res["ok"] else None
    return cache.get_or_set(f"quote:{ticker}", 300, produce) or {}


# --------------------------------------------------------------------------
# fundamentals
# --------------------------------------------------------------------------

def _row(df: pd.DataFrame, *names: str) -> List[Optional[float]]:
    """Pull a labelled statement row, tolerating Yahoo's naming drift."""
    if df is None or df.empty:
        return []
    idx = {str(i).lower().replace(" ", ""): i for i in df.index}
    for n in names:
        k = n.lower().replace(" ", "")
        if k in idx:
            return [_clean(v) for v in df.loc[idx[k]].tolist()]
    return []


@provides("yfinance", "fundamentals")
def yf_fundamentals(ticker: str) -> Dict[str, Any]:
    names = ("quarterly_income_stmt", "income_stmt", "balance_sheet", "cashflow")
    got = {n: None for n in names}
    for attempt in range(2):
        # Under load Yahoo returns the odd statement empty without an error, so ask
        # again for those. An accepted gap would sit in the cache for hours.
        empty = [n for n in names if got[n] is None or got[n].empty]
        if not empty:
            break
        if attempt:
            time.sleep(0.8 + random.random() * 0.8)
        t = yf.Ticker(ticker)
        for n in empty:
            got[n] = getattr(t, n)
    qi, ai, bs, cf = (got[n] for n in names)
    if (qi is None or qi.empty) and (ai is None or ai.empty):
        raise ValueError("no statements")

    def periods(df):
        return [str(c)[:10] for c in df.columns] if df is not None and not df.empty else []

    data = {
        "ticker": ticker,
        "quarterly": {
            "periods": periods(qi),
            "revenue": _row(qi, "Total Revenue", "OperatingRevenue"),
            "gross_profit": _row(qi, "Gross Profit"),
            "operating_income": _row(qi, "Operating Income", "EBIT"),
            "net_income": _row(qi, "Net Income", "NetIncomeCommonStockholders"),
            "eps": _row(qi, "Diluted EPS", "Basic EPS"),
        },
        "annual": {
            "periods": periods(ai),
            "revenue": _row(ai, "Total Revenue", "OperatingRevenue"),
            "gross_profit": _row(ai, "Gross Profit"),
            "operating_income": _row(ai, "Operating Income", "EBIT"),
            "net_income": _row(ai, "Net Income", "NetIncomeCommonStockholders"),
            "eps": _row(ai, "Diluted EPS", "Basic EPS"),
        },
        "balance": {
            "periods": periods(bs),
            "total_assets": _row(bs, "Total Assets"),
            "total_debt": _row(bs, "Total Debt"),
            "cash": _row(bs, "Cash And Cash Equivalents", "CashCashEquivalentsAndShortTermInvestments"),
            "equity": _row(bs, "Stockholders Equity", "Total Equity Gross Minority Interest"),
            "current_assets": _row(bs, "Current Assets"),
            "current_liabilities": _row(bs, "Current Liabilities"),
        },
        "cashflow": {
            "periods": periods(cf),
            "operating_cf": _row(cf, "Operating Cash Flow", "CashFlowFromContinuingOperatingActivities"),
            "capex": _row(cf, "Capital Expenditure"),
            "free_cf": _row(cf, "Free Cash Flow"),
            "buybacks": _row(cf, "Repurchase Of Capital Stock"),
        },
    }
    return data


def get_fundamentals(ticker: str) -> Dict[str, Any]:
    from ..caller import call_with_fallback
    def produce():
        res = call_with_fallback("fundamentals", ticker=ticker)
        return res["data"] if res["ok"] else None
    return cache.get_or_set(f"fund:{ticker}", cache.ttl_for("fundamentals"), produce) or {}


# --------------------------------------------------------------------------
# analysts
# --------------------------------------------------------------------------

@provides("yfinance", "analyst_ratings")
def yf_analyst_ratings(ticker: str) -> Dict[str, Any]:
    t = yf.Ticker(ticker)
    rec = t.recommendations
    out: Dict[str, Any] = {"ticker": ticker}
    if rec is not None and not rec.empty:
        cur = rec.iloc[0]
        sb, b = int(cur.get("strongBuy", 0)), int(cur.get("buy", 0))
        h, s = int(cur.get("hold", 0)), int(cur.get("sell", 0))
        ss = int(cur.get("strongSell", 0))
        total = sb + b + h + s + ss
        out.update({"strong_buy": sb, "buy": b, "hold": h, "sell": s,
                    "strong_sell": ss, "total": total,
                    "bullish_pct": round((sb + b) / total * 100, 1) if total else None})
        hist = []
        for _, r in rec.iterrows():
            hist.append({"period": str(r.get("period")), "strong_buy": int(r.get("strongBuy", 0)),
                         "buy": int(r.get("buy", 0)), "hold": int(r.get("hold", 0)),
                         "sell": int(r.get("sell", 0)), "strong_sell": int(r.get("strongSell", 0))})
        out["history"] = hist
    try:
        pt = t.analyst_price_targets or {}
        out["target"] = {k: _clean(pt.get(k)) for k in ("current", "low", "mean", "median", "high")}
    except Exception:
        out["target"] = {}
    try:
        ud = t.upgrades_downgrades
        if ud is not None and not ud.empty:
            recent = ud.head(12).reset_index()
            out["actions"] = [{
                "date": str(r.get("GradeDate", ""))[:10], "firm": r.get("Firm"),
                "to": r.get("ToGrade"), "from": r.get("FromGrade"), "action": r.get("Action"),
            } for _, r in recent.iterrows()]
    except Exception:
        out["actions"] = []
    if out.get("total") is None and not out.get("target"):
        raise ValueError("no analyst data")
    return out


@provides("finnhub", "analyst_ratings")
def finnhub_analyst_ratings(ticker: str) -> Dict[str, Any]:
    key = get_key("finnhub")
    arr = http_get(f"https://finnhub.io/api/v1/stock/recommendation?symbol={ticker}&token={key}",
                   provider="finnhub").json()
    if not arr:
        raise ValueError("finnhub no recommendations")
    cur = arr[0]
    sb, b = cur.get("strongBuy", 0), cur.get("buy", 0)
    h, s, ss = cur.get("hold", 0), cur.get("sell", 0), cur.get("strongSell", 0)
    total = sb + b + h + s + ss
    return {"ticker": ticker, "strong_buy": sb, "buy": b, "hold": h, "sell": s,
            "strong_sell": ss, "total": total,
            "bullish_pct": round((sb + b) / total * 100, 1) if total else None,
            "history": [{"period": r.get("period"), "strong_buy": r.get("strongBuy", 0),
                         "buy": r.get("buy", 0), "hold": r.get("hold", 0),
                         "sell": r.get("sell", 0), "strong_sell": r.get("strongSell", 0)}
                        for r in arr[:6]]}


def get_analysts(ticker: str) -> Dict[str, Any]:
    from ..caller import call_with_fallback
    def produce():
        res = call_with_fallback("analyst_ratings", ticker=ticker)
        return res["data"] if res["ok"] else None
    return cache.get_or_set(f"analysts:{ticker}", cache.ttl_for("analysts"), produce) or {}


# --------------------------------------------------------------------------
# insiders / institutions / options / earnings
# --------------------------------------------------------------------------

@provides("yfinance", "insider_trades")
def yf_insiders(ticker: str) -> Dict[str, Any]:
    t = yf.Ticker(ticker)
    tx = t.insider_transactions
    rows = []
    if tx is not None and not tx.empty:
        for _, r in tx.head(40).iterrows():
            text = str(r.get("Text", "") or "")
            rows.append({
                "insider": r.get("Insider"), "position": r.get("Position"),
                "date": str(r.get("Start Date", ""))[:10],
                "shares": _clean(r.get("Shares")), "value": _clean(r.get("Value")),
                "kind": "buy" if "purchase" in text.lower() else
                        ("sell" if ("sale" in text.lower() or "disposition" in text.lower()) else "other"),
                "text": text[:80],
            })
    buys = sum(1 for r in rows if r["kind"] == "buy")
    sells = sum(1 for r in rows if r["kind"] == "sell")
    buy_val = sum((r["value"] or 0) for r in rows if r["kind"] == "buy")
    sell_val = sum((r["value"] or 0) for r in rows if r["kind"] == "sell")
    if not rows:
        raise ValueError("no insider rows")
    return {"ticker": ticker, "transactions": rows, "buy_count": buys, "sell_count": sells,
            "buy_value": buy_val, "sell_value": sell_val,
            "net_value": buy_val - sell_val,
            "buy_sell_ratio": round(buys / sells, 2) if sells else (float(buys) if buys else 0.0)}


def get_insiders(ticker: str) -> Dict[str, Any]:
    """Insider activity, merging two complementary views.

    Yahoo carries per-transaction share counts and dollar values; EDGAR carries
    the authoritative Form 4 filing cadence but not the parsed amounts. Taking
    only the first chain hit loses whichever half that provider lacks, so both
    are merged.
    """
    from ..caller import call_with_fallback
    from . import edgar

    def produce():
        res = call_with_fallback("insider_trades", ticker=ticker)
        data = dict(res["data"]) if res["ok"] else {}
        if res.get("provider") != "sec_edgar":
            try:
                filings = edgar.edgar_insider_trades(ticker)
                data.setdefault("form4_count", filings.get("form4_count"))
                data.setdefault("filings", filings.get("filings", [])[:10])
            except Exception:
                pass
        return data
    return cache.get_or_set(f"insiders:{ticker}", cache.ttl_for("insiders"), produce) or {}


def get_institutions(ticker: str) -> Dict[str, Any]:
    def produce():
        try:
            t = yf.Ticker(ticker)
            ih, mh = t.institutional_holders, t.major_holders
            holders = []
            if ih is not None and not ih.empty:
                for _, r in ih.head(10).iterrows():
                    holders.append({"holder": r.get("Holder"), "shares": _clean(r.get("Shares")),
                                    "value": _clean(r.get("Value")), "pct": _clean(r.get("pctHeld")),
                                    "date": str(r.get("Date Reported", ""))[:10]})
            pct = {}
            if mh is not None and not mh.empty and "Value" in mh.columns:
                pct = {str(i): _clean(v) for i, v in mh["Value"].items()}
            return {"holders": holders, "summary": pct} or None
        except Exception:
            return None
    return cache.get_or_set(f"inst:{ticker}", cache.ttl_for("insiders"), produce) or {}


@provides("yfinance", "options")
def yf_options(ticker: str) -> Dict[str, Any]:
    t = yf.Ticker(ticker)
    expiries = list(t.options or [])
    if not expiries:
        raise ValueError("no option expiries")
    chain = t.option_chain(expiries[0])
    calls, puts = chain.calls, chain.puts
    call_oi = int(calls["openInterest"].fillna(0).sum())
    put_oi = int(puts["openInterest"].fillna(0).sum())
    call_vol = int(calls["volume"].fillna(0).sum())
    put_vol = int(puts["volume"].fillna(0).sum())
    iv = _clean(pd.concat([calls["impliedVolatility"], puts["impliedVolatility"]]).median())
    return {"expiry": expiries[0], "expiries": expiries[:8],
            "call_oi": call_oi, "put_oi": put_oi,
            "call_volume": call_vol, "put_volume": put_vol,
            "put_call_oi": round(put_oi / call_oi, 3) if call_oi else None,
            "put_call_volume": round(put_vol / call_vol, 3) if call_vol else None,
            "median_iv": iv}


@provides("yfinance", "earnings")
def yf_earnings(ticker: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    t = yf.Ticker(ticker)
    try:
        cal = t.calendar or {}
        ed = cal.get("Earnings Date")
        if isinstance(ed, list) and ed:
            out["next_earnings"] = str(ed[0])[:10]
        elif ed:
            out["next_earnings"] = str(ed)[:10]
        for k, name in (("Earnings Average", "eps_estimate"),
                        ("Revenue Average", "revenue_estimate")):
            if cal.get(k) is not None:
                out[name] = _clean(cal.get(k))
    except Exception:
        pass
    try:
        hist = t.earnings_history
        if hist is not None and not hist.empty:
            rows = []
            for idx, r in hist.tail(8).iterrows():
                rows.append({"date": str(idx)[:10], "eps_actual": _clean(r.get("epsActual")),
                             "eps_estimate": _clean(r.get("epsEstimate")),
                             "surprise_pct": _clean(r.get("surprisePercent"))})
            out["history"] = rows
            beats = [r for r in rows if (r["eps_actual"] or 0) > (r["eps_estimate"] or 0)]
            out["beat_rate"] = round(len(beats) / len(rows) * 100) if rows else None
    except Exception:
        pass
    if not out:
        raise ValueError("no earnings data")
    return out


def get_options_summary(ticker: str) -> Dict[str, Any]:
    """Front-month put/call skew — a cheap read on positioning."""
    def produce():
        try:
            t = yf.Ticker(ticker)
            expiries = list(t.options or [])
            if not expiries:
                return None
            chain = t.option_chain(expiries[0])
            calls, puts = chain.calls, chain.puts
            call_oi = int(calls["openInterest"].fillna(0).sum())
            put_oi = int(puts["openInterest"].fillna(0).sum())
            call_vol = int(calls["volume"].fillna(0).sum())
            put_vol = int(puts["volume"].fillna(0).sum())
            iv = _clean(pd.concat([calls["impliedVolatility"], puts["impliedVolatility"]]).median())
            return {"expiry": expiries[0], "expiries": expiries[:8],
                    "call_oi": call_oi, "put_oi": put_oi,
                    "call_volume": call_vol, "put_volume": put_vol,
                    "put_call_oi": round(put_oi / call_oi, 3) if call_oi else None,
                    "put_call_volume": round(put_vol / call_vol, 3) if call_vol else None,
                    "median_iv": iv}
        except Exception:
            return None
    return cache.get_or_set(f"opt:{ticker}", 3600, produce) or {}


def get_option_levels(ticker: str, price: float) -> Dict[str, Any]:
    """Expected move, at-the-money IV and max pain from the expiry nearest 30 days.

    A separate expiry from the put/call summary on purpose: the front one is often
    two or three days out, where these three numbers are mostly noise.
    """
    def produce():
        try:
            t = yf.Ticker(ticker)
            today = datetime.now(timezone.utc).date()
            exp = [(abs((datetime.strptime(e, "%Y-%m-%d").date() - today).days - 30), e)
                   for e in (t.options or [])]
            if not exp:
                return None
            expiry = min(exp)[1]
            chain = t.option_chain(expiry)
        except Exception:
            return None
        cols = ["strike", "bid", "ask", "lastPrice", "impliedVolatility", "openInterest"]
        c, p = (x[cols].fillna(0.0).set_index("strike") for x in (chain.calls, chain.puts))
        both = c.index.intersection(p.index)
        if len(both) < 3:
            return None
        k = float(min(both, key=lambda s: abs(s - price)))

        def mid(row) -> float:
            return (row["bid"] + row["ask"]) / 2 if row["bid"] > 0 and row["ask"] > 0 else row["lastPrice"]
        straddle = mid(c.loc[k]) + mid(p.loc[k])
        ivs = [v for v in (c.loc[k, "impliedVolatility"], p.loc[k, "impliedVolatility"]) if v > 0.01]
        oi = float(c["openInterest"].sum() + p["openInterest"].sum())
        pain = None
        if oi >= 1000:                # a handful of open contracts does not define a level
            ks = np.array(sorted(set(c.index) | set(p.index)))
            cs, co = c.index.to_numpy(float), c["openInterest"].to_numpy(float)
            ps, po = p.index.to_numpy(float), p["openInterest"].to_numpy(float)
            cost = [float((np.maximum(s - cs, 0) * co).sum() + (np.maximum(ps - s, 0) * po).sum()) for s in ks]
            pain = float(ks[int(np.argmin(cost))])
        return {"expiry": expiry,
                "days": (datetime.strptime(expiry, "%Y-%m-%d").date() - today).days,
                "atm_iv": _clean(np.mean(ivs)) if ivs else None,
                "expected_move": round(straddle, 2) if straddle > 0 else None,
                "expected_move_pct": round(straddle / price * 100, 1) if straddle > 0 else None,
                "max_pain": pain, "open_interest": int(oi)}
    return cache.get_or_set(f"optlv:{ticker}", 3600, produce) or {}


def get_earnings_info(ticker: str) -> Dict[str, Any]:
    from ..caller import call_with_fallback
    def produce():
        res = call_with_fallback("earnings", ticker=ticker)
        return res["data"] if res["ok"] else None
    return cache.get_or_set(f"earn:{ticker}", cache.ttl_for("fundamentals"), produce) or {}
