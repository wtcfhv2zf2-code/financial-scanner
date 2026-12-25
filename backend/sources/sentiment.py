"""Social sentiment: Reddit mention velocity (ApeWisdom) and StockTwits message tone."""
from __future__ import annotations

import html

from typing import Any, Dict, List

from .. import cache
from ..caller import http_get, provides
from ..config import get_key


@provides("apewisdom", "social")
def apewisdom_trending(pages: int = 2) -> Dict[str, Any]:
    """Reddit mention counts across the investing subs, with 24h velocity."""
    rows: List[Dict[str, Any]] = []
    for page in range(1, pages + 1):
        j = http_get(f"https://apewisdom.io/api/v1.0/filter/all-stocks/page/{page}",
                     provider="apewisdom", timeout=20).json()
        for r in j.get("results", []):
            mentions = int(r.get("mentions") or 0)
            prev = int(r.get("mentions_24h_ago") or 0)
            rows.append({
                "ticker": (r.get("ticker") or "").upper(),
                "name": html.unescape(r.get("name") or ""),
                "rank": int(r.get("rank") or 0),
                "mentions": mentions,
                "mentions_prev": prev,
                "velocity_pct": round((mentions - prev) / prev * 100, 1) if prev else None,
                "upvotes": int(r.get("upvotes") or 0),
            })
    if not rows:
        raise ValueError("apewisdom empty")
    return {"source": "apewisdom", "results": rows}


def get_reddit_trending() -> Dict[str, Any]:
    from ..caller import call_with_fallback
    def produce():
        res = call_with_fallback("social", chain=["apewisdom"])
        return res["data"] if res["ok"] else None
    return cache.get_or_set("social:reddit_trending", cache.ttl_for("social"), produce) or {}


def stocktwits_symbol(ticker: str) -> Dict[str, Any]:
    """Bull/bear tags on the last ~30 messages for a symbol."""
    j = http_get(f"https://api.stocktwits.com/api/2/streams/symbol/{ticker}.json",
                 provider="stocktwits", timeout=20).json()
    msgs = j.get("messages", []) or []
    bull = bear = 0
    for m in msgs:
        ent = (m.get("entities") or {}).get("sentiment") or {}
        basic = (ent.get("basic") or "").lower()
        if basic == "bullish":
            bull += 1
        elif basic == "bearish":
            bear += 1
    tagged = bull + bear
    return {
        "ticker": ticker, "messages": len(msgs), "bullish": bull, "bearish": bear,
        "tagged": tagged,
        "bull_pct": round(bull / tagged * 100, 1) if tagged else None,
        "watchlist_count": ((j.get("symbol") or {}).get("watchlist_count")),
    }


def get_stocktwits(ticker: str) -> Dict[str, Any]:
    def produce():
        try:
            return stocktwits_symbol(ticker)
        except Exception:
            return None
    return cache.get_or_set(f"social:st:{ticker}", cache.ttl_for("social"), produce) or {}


def get_stocktwits_trending() -> List[str]:
    def produce():
        try:
            j = http_get("https://api.stocktwits.com/api/2/streams/trending.json",
                         provider="stocktwits", timeout=20).json()
            return [s.get("symbol") for s in (j.get("symbols") or []) if s.get("symbol")]
        except Exception:
            return []
    return cache.get_or_set("social:st_trending", cache.ttl_for("social"), produce) or []


def get_finnhub_insider_sentiment(ticker: str) -> Dict[str, Any]:
    """MSPR (monthly share purchase ratio). Keyed — silently absent without Finnhub."""
    key = get_key("finnhub")
    if not key:
        return {}
    def produce():
        try:
            from datetime import date, timedelta
            frm = (date.today() - timedelta(days=180)).isoformat()
            j = http_get(
                f"https://finnhub.io/api/v1/stock/insider-sentiment?symbol={ticker}"
                f"&from={frm}&to={date.today().isoformat()}&token={key}",
                provider="finnhub").json()
            data = j.get("data") or []
            if not data:
                return {}
            mspr = [d.get("mspr") for d in data if d.get("mspr") is not None]
            return {"months": data[-6:],
                    "avg_mspr": round(sum(mspr) / len(mspr), 2) if mspr else None,
                    "net_change": sum(d.get("change") or 0 for d in data)}
        except Exception:
            return {}
    return cache.get_or_set(f"social:mspr:{ticker}", cache.ttl_for("insiders"), produce) or {}
