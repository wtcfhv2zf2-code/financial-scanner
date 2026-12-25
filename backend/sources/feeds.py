"""RSS aggregation across 24 market feeds, plus ticker extraction from headlines.

The catalog is tiered: Tier 1 is broad market/wire coverage that always runs;
Tier 2 is thematic (upgrades, earnings, M&A) used by the scanner to surface
catalysts; Tier 3 is per-ticker and parameterised at call time.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import feedparser

from .. import cache
from ..caller import http_get, provides

FEEDS: List[Dict[str, Any]] = [
    # tier 1 — broad market
    {"id": "yahoo_finance",   "name": "Yahoo Finance",        "tier": 1, "cat": "market",
     "url": "https://finance.yahoo.com/news/rssindex"},
    {"id": "cnbc_top",        "name": "CNBC Top News",        "tier": 1, "cat": "market",
     "url": "https://www.cnbc.com/id/100003114/device/rss/rss.html"},
    {"id": "cnbc_markets",    "name": "CNBC Markets",         "tier": 1, "cat": "market",
     "url": "https://www.cnbc.com/id/20910258/device/rss/rss.html"},
    {"id": "cnbc_earnings",   "name": "CNBC Earnings",        "tier": 1, "cat": "earnings",
     "url": "https://www.cnbc.com/id/15839135/device/rss/rss.html"},
    {"id": "mw_top",          "name": "MarketWatch Top",      "tier": 1, "cat": "market",
     "url": "https://feeds.content.dowjones.io/public/rss/mw_topstories"},
    {"id": "mw_realtime",     "name": "MarketWatch Realtime", "tier": 1, "cat": "market",
     "url": "https://feeds.content.dowjones.io/public/rss/mw_realtimeheadlines"},
    {"id": "mw_marketpulse",  "name": "MarketWatch Pulse",    "tier": 1, "cat": "market",
     "url": "https://feeds.content.dowjones.io/public/rss/mw_marketpulse"},
    {"id": "mw_bulletins",    "name": "MarketWatch Bulletins","tier": 1, "cat": "market",
     "url": "https://feeds.content.dowjones.io/public/rss/mw_bulletins"},
    {"id": "sa_currents",     "name": "Seeking Alpha Currents","tier": 1, "cat": "analysis",
     "url": "https://seekingalpha.com/market_currents.xml"},
    {"id": "sa_all",          "name": "Seeking Alpha All",    "tier": 1, "cat": "analysis",
     "url": "https://seekingalpha.com/feed.xml"},
    {"id": "ft_markets",      "name": "FT Markets",           "tier": 1, "cat": "market",
     "url": "https://www.ft.com/markets?format=rss"},
    {"id": "investing_news",  "name": "Investing.com News",   "tier": 1, "cat": "market",
     "url": "https://www.investing.com/rss/news_25.rss"},
    {"id": "investing_stock", "name": "Investing.com Stocks", "tier": 1, "cat": "market",
     "url": "https://www.investing.com/rss/news_285.rss"},
    # tier 2 — thematic / catalyst hunting
    {"id": "gnews_stocks",    "name": "Google News: Market",  "tier": 2, "cat": "market",
     "url": "https://news.google.com/rss/search?q=stock+market+when:1d&hl=en-US&gl=US&ceid=US:en"},
    {"id": "gnews_upgrades",  "name": "Google News: Upgrades","tier": 2, "cat": "analyst",
     "url": "https://news.google.com/rss/search?q=analyst+upgrade+OR+downgrade+price+target+when:2d&hl=en-US&gl=US&ceid=US:en"},
    {"id": "gnews_earnings",  "name": "Google News: Earnings","tier": 2, "cat": "earnings",
     "url": "https://news.google.com/rss/search?q=earnings+beat+OR+miss+guidance+when:2d&hl=en-US&gl=US&ceid=US:en"},
    {"id": "gnews_ma",        "name": "Google News: M&A/IPO", "tier": 2, "cat": "corporate",
     "url": "https://news.google.com/rss/search?q=IPO+OR+merger+OR+acquisition+stock+when:2d&hl=en-US&gl=US&ceid=US:en"},
    {"id": "investing_earn",  "name": "Investing.com Earnings","tier": 2, "cat": "earnings",
     "url": "https://www.investing.com/rss/news_1064.rss"},
    {"id": "globenews_earn",  "name": "GlobeNewswire Earnings","tier": 2, "cat": "earnings",
     "url": "https://www.globenewswire.com/RssFeed/subjectcode/23-Earnings%20Releases%20And%20Operating%20Results/feedTitle/GlobeNewswire%20-%20Earnings"},
    {"id": "prnews_fin",      "name": "PR Newswire Financial","tier": 2, "cat": "corporate",
     "url": "https://www.prnewswire.com/rss/financial-services-latest-news/financial-services-latest-news-list.rss"},
    {"id": "reddit_wsb",      "name": "r/wallstreetbets",     "tier": 2, "cat": "social",
     "url": "https://www.reddit.com/r/wallstreetbets/hot/.rss"},
    # tier 3 — macro
    {"id": "fed_press",       "name": "Federal Reserve",      "tier": 3, "cat": "macro",
     "url": "https://www.federalreserve.gov/feeds/press_all.xml"},
    {"id": "bls_news",        "name": "BLS Indicators",       "tier": 3, "cat": "macro",
     "url": "https://www.bls.gov/feed/bls_latest.rss"},
    {"id": "yh_ticker",       "name": "Yahoo per-ticker",     "tier": 3, "cat": "ticker",
     "url": "https://feeds.finance.yahoo.com/rss/2.0/headline?s={ticker}&region=US&lang=en-US",
     "parameterised": True},
]

CASHTAG = re.compile(r"\$([A-Z]{1,5})(?:[^A-Za-z0-9]|$)")
PAREN_TICKER = re.compile(r"\((?:NYSE|NASDAQ|NYSEARCA|AMEX|OTC)[:\s]+([A-Z]{1,5})\)")
BARE_TICKER = re.compile(r"\b([A-Z]{2,5})\b")

# Words that look like tickers in a headline but are not the ones we mean.
STOPWORDS = {
    "CEO", "CFO", "COO", "CTO", "IPO", "ETF", "GDP", "CPI", "PPI", "FED", "FOMC", "SEC",
    "USA", "US", "UK", "EU", "AI", "EPS", "PE", "ROI", "YOY", "QOQ", "USD", "EUR", "API",
    "NEWS", "THE", "AND", "FOR", "NOT", "NEW", "TOP", "BUY", "SELL", "HOLD", "UP", "DOWN",
    "Q1", "Q2", "Q3", "Q4", "FY", "ATH", "IMO", "DD", "YOLO", "WSB", "OPEC", "NATO", "IRS",
    "ITS", "WHY", "HOW", "ALL", "ONE", "TWO", "OUT", "OFF", "WAS", "HAS", "ARE", "CAN",
    "MAY", "NOW", "SAY", "SAYS", "WILL", "THIS", "THAT", "WITH", "FROM", "WHAT", "MORE",
    "BEST", "AFTER", "OVER", "INTO", "JUST", "LIKE", "THAN", "THEN", "THEY", "BEEN",
}


def _parse(url: str, timeout: int = 15) -> List[Dict[str, Any]]:
    r = http_get(url, provider="rss", timeout=timeout)
    d = feedparser.parse(r.content)
    out = []
    for e in d.entries[:60]:
        published = None
        for attr in ("published_parsed", "updated_parsed"):
            tm = getattr(e, attr, None)
            if tm:
                published = datetime(*tm[:6], tzinfo=timezone.utc).isoformat(timespec="seconds")
                break
        out.append({
            "title": (getattr(e, "title", "") or "").strip(),
            "link": getattr(e, "link", ""),
            "summary": re.sub(r"<[^>]+>", " ", (getattr(e, "summary", "") or ""))[:400].strip(),
            "published": published,
        })
    return out


def fetch_feed(feed: Dict[str, Any], ticker: Optional[str] = None) -> Dict[str, Any]:
    url = feed["url"].format(ticker=ticker) if feed.get("parameterised") else feed["url"]
    key = f"feed:{feed['id']}:{ticker or '-'}"
    def produce():
        try:
            return {"ok": True, "items": _parse(url)}
        except Exception as exc:
            return {"ok": False, "items": [], "error": f"{type(exc).__name__}: {exc}"[:140]}
    res = cache.get_or_set(key, cache.ttl_for("feeds"), produce) or {"ok": False, "items": []}
    return {**feed, **res, "count": len(res.get("items", []))}


def scan_feeds(tiers: tuple = (1, 2), workers: int = 10) -> List[Dict[str, Any]]:
    """Pull every non-parameterised feed in the given tiers, in parallel."""
    targets = [f for f in FEEDS if f["tier"] in tiers and not f.get("parameterised")]
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(fetch_feed, targets))


def _yf_news(ticker: str) -> List[Dict[str, Any]]:
    """yfinance's own news payload — structured, and not rate-limited the way
    Yahoo's per-ticker RSS endpoint is."""
    import yfinance as yf
    out = []
    for n in (yf.Ticker(ticker).news or []):
        c = n.get("content") or n
        url = ((c.get("canonicalUrl") or {}).get("url")
               or (c.get("clickThroughUrl") or {}).get("url") or "")
        out.append({
            "title": (c.get("title") or "").strip(),
            "link": url,
            "summary": (c.get("summary") or c.get("description") or "")[:400],
            "published": c.get("pubDate") or c.get("displayTime"),
            "source": (c.get("provider") or {}).get("displayName"),
        })
    return [i for i in out if i["title"]]


def _google_news(ticker: str, company: Optional[str] = None) -> List[Dict[str, Any]]:
    import urllib.parse
    terms = f'"{company}" OR "{ticker} stock"' if company else f'"{ticker} stock"'
    q = urllib.parse.quote(f"{terms} when:7d")
    items = _parse(f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en")
    return items[:30]


@provides("rss", "news")
def rss_ticker_news(ticker: str, company: Optional[str] = None) -> List[Dict[str, Any]]:
    """Registered so the Data Health panel reflects that RSS really does serve
    per-ticker news — it previously showed the category as dead because this
    implementation bypassed the fallback caller entirely."""
    for fn in (lambda: _yf_news(ticker), lambda: _google_news(ticker, company)):
        try:
            items = fn()
            if items:
                return items
        except Exception:
            continue
    raise ValueError("no news from any RSS source")


def ticker_news(ticker: str, company: Optional[str] = None) -> List[Dict[str, Any]]:
    """Per-ticker headlines through a fallback chain.

    Yahoo's per-ticker RSS endpoint returns 429 under any real load, so it is
    last rather than first.
    """
    from ..caller import call_with_fallback
    def produce():
        res = call_with_fallback("news", ticker=ticker, company=company)
        if res["ok"]:
            return res["data"]
        try:   # last resort: Yahoo's per-ticker RSS, which rate-limits under load
            return fetch_feed(next(f for f in FEEDS if f["id"] == "yh_ticker"),
                              ticker=ticker).get("items", []) or None
        except Exception:
            return None
    return cache.get_or_set(f"news:ticker:{ticker}", cache.ttl_for("feeds"), produce) or []


def extract_tickers(items: List[Dict[str, Any]], known: Optional[set] = None) -> Dict[str, Dict]:
    """Count ticker mentions across headlines.

    Cashtags and exchange-qualified parentheticals are trusted outright; bare
    uppercase words only count when they match the known universe, which keeps
    'CEO SAYS AI' from minting three tickers.
    """
    counts: Dict[str, Dict[str, Any]] = {}

    def bump(sym: str, item: Dict[str, Any], weight: float) -> None:
        sym = sym.upper()
        if sym in STOPWORDS or not (1 <= len(sym) <= 5):
            return
        rec = counts.setdefault(sym, {"ticker": sym, "mentions": 0.0, "headlines": []})
        rec["mentions"] += weight
        if len(rec["headlines"]) < 6:
            rec["headlines"].append({"title": item["title"][:150], "link": item.get("link"),
                                     "published": item.get("published")})

    for it in items:
        text = f"{it.get('title','')} {it.get('summary','')}"
        for m in PAREN_TICKER.findall(text):
            bump(m, it, 1.5)
        for m in CASHTAG.findall(text):
            bump(m, it, 1.2)
        if known:
            for m in set(BARE_TICKER.findall(it.get("title", ""))):
                if m in known:
                    bump(m, it, 1.0)
    for rec in counts.values():
        rec["mentions"] = round(rec["mentions"], 1)
    return counts


POSITIVE = {"beat", "beats", "surge", "surges", "soar", "soars", "jump", "jumps", "rally",
            "rallies", "upgrade", "upgrades", "raise", "raises", "raised", "record", "strong",
            "growth", "outperform", "buy", "bullish", "gain", "gains", "top", "tops", "boost",
            "boosts", "climb", "climbs", "beat.", "profit", "wins", "win", "expand", "expands",
            "approval", "approved", "breakthrough", "beats.", "high", "higher", "optimistic"}
NEGATIVE = {"miss", "misses", "plunge", "plunges", "drop", "drops", "fall", "falls", "slump",
            "slumps", "downgrade", "downgrades", "cut", "cuts", "warn", "warns", "warning",
            "weak", "loss", "losses", "underperform", "sell", "bearish", "decline", "declines",
            "slide", "slides", "sink", "sinks", "lawsuit", "probe", "investigation", "recall",
            "bankruptcy", "layoff", "layoffs", "halt", "halted", "fraud", "delay", "delays",
            "lower", "risk", "concern", "concerns", "tumble", "tumbles", "slash", "slashes"}


def score_headlines(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Lexicon sentiment over headlines: cheap, transparent, and good enough to
    rank names relatively — it is one input to the sentiment score, not the whole."""
    pos = neg = 0
    scored = []
    for it in items:
        words = re.findall(r"[a-z']+", (it.get("title") or "").lower())
        p = sum(1 for w in words if w in POSITIVE)
        n = sum(1 for w in words if w in NEGATIVE)
        pos += p
        neg += n
        if p or n:
            scored.append({**it, "tone": "positive" if p > n else ("negative" if n > p else "neutral"),
                           "tone_score": p - n})
    total = pos + neg
    return {
        "positive": pos, "negative": neg, "articles": len(items),
        "net": pos - neg,
        "score_0_100": round((pos / total) * 100, 1) if total else None,
        "items": scored[:12],
    }
