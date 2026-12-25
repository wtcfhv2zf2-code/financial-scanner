"""The scan universe: which tickers the scanner is allowed to consider.

Constituents come from Wikipedia (cached a week) with a hardcoded large-cap
fallback so a scan never dies because a page moved. The liquidity prescreen then
trims the list before any expensive per-name work happens.
"""
from __future__ import annotations

import io
import re
from typing import Any, Dict, List, Optional, Set

import pandas as pd

from . import cache
from .caller import http_get
from .config import load_config

TICKER_RE = re.compile(r"^[A-Z][A-Z.\-]{0,5}$")

# Only the S&P 500 page still exposes a constituents table pandas can read.
# Wikipedia restructured the Nasdaq-100 and Dow pages, and Slickcharts renders
# client-side, so those two ship as static lists with a visible vintage.
SOURCES = {
    "sp500": ("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
              ("Symbol", "Ticker", "Ticker symbol")),
}

STATIC_VINTAGE = "2026-09"

STATIC_LISTS = {
    "ndx": [
        "AAPL","ABNB","ADBE","ADI","ADP","ADSK","AEP","AMAT","AMD","AMGN","AMZN","ANSS","APP",
        "ARM","ASML","AVGO","AXON","AZN","BIIB","BKNG","BKR","CCEP","CDNS","CDW","CEG","CHTR",
        "CMCSA","COST","CPRT","CRWD","CSCO","CSGP","CSX","CTAS","CTSH","DASH","DDOG","DXCM",
        "EA","EXC","FANG","FAST","FTNT","GEHC","GFS","GILD","GOOG","GOOGL","HON","IDXX","ILMN",
        "INTC","INTU","ISRG","KDP","KHC","KLAC","LIN","LRCX","LULU","MAR","MCHP","MDB","MDLZ",
        "MELI","META","MNST","MRVL","MSFT","MSTR","MU","NFLX","NVDA","NXPI","ODFL","ON","ORLY",
        "PANW","PAYX","PCAR","PDD","PEP","PLTR","PYPL","QCOM","REGN","ROP","ROST","SBUX","SNPS",
        "TEAM","TMUS","TSLA","TTD","TTWO","TXN","VRSK","VRTX","WBD","WDAY","XEL","ZS",
    ],
    "dow": [
        "AAPL","AMGN","AMZN","AXP","BA","CAT","CRM","CSCO","CVX","DIS","GS","HD","HON","IBM",
        "JNJ","JPM","KO","MCD","MMM","MRK","MSFT","NKE","NVDA","PG","SHW","TRV","UNH","V",
        "VZ","WMT",
    ],
}

# Fallback if Wikipedia's layout changes: liquid US large/mega caps across sectors.
FALLBACK = [
    "AAPL","MSFT","NVDA","GOOGL","AMZN","META","AVGO","TSLA","BRK-B","LLY","JPM","V","XOM",
    "UNH","MA","COST","JNJ","HD","PG","WMT","ABBV","NFLX","BAC","CRM","ORCL","CVX","KO","AMD",
    "MRK","PEP","ADBE","TMO","LIN","ACN","MCD","CSCO","ABT","WFC","PM","DHR","IBM","GE","QCOM",
    "NOW","TXN","CAT","VZ","INTU","AMGN","DIS","CMCSA","PFE","UBER","AXP","SPGI","MS","RTX",
    "NEE","LOW","AMAT","GS","T","HON","UNP","BLK","ETN","PGR","BKNG","SYK","LMT","TJX","C",
    "MU","ADI","VRTX","BSX","MDT","REGN","PANW","LRCX","KLAC","SNPS","CDNS","MRVL","INTC",
    "PLTR","SMCI","ANET","CRWD","DDOG","SNOW","ABNB","SHOP","SQ","COIN","MSTR","ASTS","RBLX",
    "SBUX","NKE","F","GM","DAL","AAL","CCL","MAR","CVS","CI","ELV","GILD","BMY","MRNA","ZTS",
    "SO","DUK","D","AEP","SLB","COP","EOG","PSX","MPC","OXY","VLO","KMI","WMB","OKE","DELL",
    "HPQ","WDC","STX","ON","NXPI","TER","SWKS","MCHP","ZS","NET","MDB","TEAM","WDAY","ADSK",
]


def _extract(url: str, col_names: tuple) -> List[str]:
    r = http_get(url, provider="rss", timeout=30)
    tables = pd.read_html(io.StringIO(r.text))
    best: List[str] = []
    for t in tables:
        cols = {str(c).strip(): c for c in t.columns}
        for want in col_names:
            if want in cols:
                vals = [str(v).strip().upper().replace(".", "-") for v in t[cols[want]].tolist()]
                vals = [v for v in vals if TICKER_RE.match(v)]
                if len(vals) > len(best):
                    best = vals
    # Some pages label the column differently; fall back to any column whose
    # values overwhelmingly look like tickers.
    if len(best) < 20:
        for t in tables:
            for c in t.columns:
                vals = [str(v).strip().upper().replace(".", "-") for v in t[c].tolist()]
                good = [v for v in vals if TICKER_RE.match(v) and not v.isdigit()]
                if len(good) >= 25 and len(good) / max(len(vals), 1) > 0.85 and len(good) > len(best):
                    best = good
    return sorted(set(best))


def constituents(name: str) -> List[str]:
    """Live-fetch where a readable source exists, else the static list."""
    if name in SOURCES:
        def produce():
            try:
                out = _extract(*SOURCES[name])
                return out if len(out) >= 20 else []
            except Exception:
                return []
        got = cache.get_or_set(f"universe:{name}", cache.ttl_for("universe"), produce) or []
        if got:
            return got
    return sorted(STATIC_LISTS.get(name, []))


def source_kind(name: str) -> str:
    if name in SOURCES and cache.get(f"universe:{name}"):
        return "live"
    return "static" if name in STATIC_LISTS else "unavailable"


def resolve(preset: Optional[str] = None, custom: Optional[List[str]] = None) -> List[str]:
    cfg = load_config().get("universe", {})
    preset = preset or cfg.get("preset", "sp500_ndx")
    custom = custom if custom is not None else (cfg.get("custom_tickers") or [])

    if preset == "custom":
        return sorted({t.strip().upper() for t in custom if t.strip()})

    parts: Set[str] = set()
    if preset in ("sp500", "sp500_ndx"):
        parts.update(constituents("sp500"))
    if preset in ("ndx", "sp500_ndx"):
        parts.update(constituents("ndx"))
    if preset == "dow":
        parts.update(constituents("dow"))
    parts.update(t.strip().upper() for t in custom if t.strip())

    if len(parts) < 30:
        parts.update(FALLBACK)
    return sorted(parts)


def universe_info() -> Dict[str, Any]:
    cfg = load_config().get("universe", {})
    tickers = resolve()
    return {
        "preset": cfg.get("preset"),
        "size": len(tickers),
        "tickers": tickers,
        "filters": {k: cfg.get(k) for k in
                    ("min_market_cap", "min_avg_volume", "min_price", "max_price", "exclude_sectors")},
        "sources": {
            n: {"count": len(constituents(n)), "kind": source_kind(n),
                "vintage": None if source_kind(n) == "live" else STATIC_VINTAGE}
            for n in ("sp500", "ndx", "dow")
        },
    }
