"""Central configuration: paths, user settings, API registry and fallback chains.

Everything the scanner needs to know about *where* data comes from lives here.
User-editable state (API keys, universe, weights, holdings) is stored outside the
repo in ~/.financial-scanner/ so it survives a git pull.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, List

HOME = Path(os.environ.get("FINSCAN_HOME", Path.home() / ".financial-scanner"))
CONFIG_PATH = HOME / "config.json"
CACHE_DIR = HOME / "cache"
LOG_DIR = HOME / "logs"
for _d in (HOME, CACHE_DIR, LOG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# SEC requires a descriptive User-Agent with contact info on every request.
# SEC rejects (403) any User-Agent without an email-shaped contact token, so the
# default carries a placeholder the user can replace in Settings.
DEFAULT_SEC_EMAIL = "finscan-user@example.com"
USER_AGENT = f"FinancialScanner/1.0 ({DEFAULT_SEC_EMAIL})"
BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

DEFAULTS: Dict[str, Any] = {
    "api_keys": {
        "finnhub": "",
        "alpha_vantage": "",
        "fmp": "",
        "polygon": "",
        "marketstack": "",
        "twelvedata": "",
    },
    "sec_contact_email": "",
    "universe": {
        "preset": "sp500_ndx",          # sp500_ndx | sp500 | ndx | dow | custom
        "custom_tickers": [],
        "min_market_cap": 500_000_000,
        "min_avg_volume": 500_000,
        "min_price": 5.0,
        "max_price": 100_000.0,
        "exclude_sectors": [],
    },
    "scoring": {
        # Composite weights per horizon profile. Must sum to 1.0 each.
        "position": {"fundamental": 0.40, "technical": 0.30, "sentiment": 0.30},
        "swing": {"fundamental": 0.15, "technical": 0.60, "sentiment": 0.25},
        "min_risk_reward": 2.0,
        "atr_stop_multiple": 1.5,
    },
    "scan": {
        "max_workers": 8,
        "prescreen_size": 220,     # names surviving the cheap liquidity/momentum filter
        "deep_size": 45,           # names getting full fundamentals + sentiment
        "results_size": 12,        # names shown per list
    },
    "cache_ttl": {
        "price_daily": 3600,
        "price_intraday": 900,
        "fundamentals": 43200,
        "profile": 86400,
        "analysts": 21600,
        "insiders": 43200,
        "social": 1800,
        "feeds": 900,
        "universe": 604800,
    },
    "holdings": [],   # [{ticker, shares, cost_basis}]
    "watchlist": ["NVDA", "MSFT", "AAPL", "AMD", "GOOGL"],
}

_lock = threading.RLock()
_cfg_cache: Dict[str, Any] | None = None


def _deep_merge(base: Dict[str, Any], over: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(force: bool = False) -> Dict[str, Any]:
    global _cfg_cache
    with _lock:
        if _cfg_cache is not None and not force:
            return _cfg_cache
        user: Dict[str, Any] = {}
        if CONFIG_PATH.exists():
            try:
                user = json.loads(CONFIG_PATH.read_text())
            except (json.JSONDecodeError, OSError):
                user = {}
        _cfg_cache = _deep_merge(DEFAULTS, user)
        return _cfg_cache


def save_config(patch: Dict[str, Any]) -> Dict[str, Any]:
    global _cfg_cache
    with _lock:
        current = load_config()
        merged = _deep_merge(current, patch)
        CONFIG_PATH.write_text(json.dumps(merged, indent=2))
        _cfg_cache = merged
        return merged


def get_key(name: str) -> str:
    """API key from config, falling back to environment (FINNHUB_KEY etc)."""
    cfg = load_config()
    key = (cfg.get("api_keys", {}) or {}).get(name, "") or ""
    if not key:
        key = os.environ.get(f"{name.upper()}_KEY", "") or os.environ.get(name.upper(), "")
    return key.strip()


def sec_headers() -> Dict[str, str]:
    email = (load_config().get("sec_contact_email") or "").strip() or DEFAULT_SEC_EMAIL
    return {"User-Agent": f"FinancialScanner/1.0 ({email})",
            "Accept-Encoding": "gzip, deflate",
            "Host": "data.sec.gov"}


# --------------------------------------------------------------------------
# API registry. `keyless` sources always work; keyed ones activate when a key
# is present. Limits are the documented free-tier ceilings.
# --------------------------------------------------------------------------
API_REGISTRY: Dict[str, Dict[str, Any]] = {
    "yfinance":      {"keyless": True,  "limit_per_min": 60,  "limit_per_day": None, "label": "Yahoo Finance"},
    "stooq":         {"keyless": True,  "limit_per_min": 30,  "limit_per_day": None, "label": "Stooq"},
    "sec_edgar":     {"keyless": True,  "limit_per_min": 600, "limit_per_day": None, "label": "SEC EDGAR"},
    "apewisdom":     {"keyless": True,  "limit_per_min": 30,  "limit_per_day": None, "label": "ApeWisdom"},
    "stocktwits":    {"keyless": True,  "limit_per_min": 60,  "limit_per_day": 2000, "label": "StockTwits"},
    "rss":           {"keyless": True,  "limit_per_min": 120, "limit_per_day": None, "label": "RSS feeds"},
    "finnhub":       {"keyless": False, "limit_per_min": 60,  "limit_per_day": None, "label": "Finnhub"},
    "alpha_vantage": {"keyless": False, "limit_per_min": 5,   "limit_per_day": 25,   "label": "Alpha Vantage"},
    "fmp":           {"keyless": False, "limit_per_min": 30,  "limit_per_day": 250,  "label": "FMP"},
    "polygon":       {"keyless": False, "limit_per_min": 5,   "limit_per_day": None, "label": "Polygon"},
    "marketstack":   {"keyless": False, "limit_per_min": 20,  "limit_per_day": 333,  "label": "Marketstack"},
    "twelvedata":    {"keyless": False, "limit_per_min": 8,   "limit_per_day": 800,  "label": "Twelve Data"},
}

# Ordered preference per data category. The caller walks the chain and stops at
# the first provider that is configured, under its rate limit, and succeeds.
FALLBACK_CHAINS: Dict[str, List[str]] = {
    "price_history":   ["yfinance", "stooq", "polygon", "twelvedata", "alpha_vantage", "fmp"],
    "quote":           ["yfinance", "finnhub", "fmp", "twelvedata"],
    "profile":         ["yfinance", "finnhub", "fmp"],
    "fundamentals":    ["yfinance", "sec_edgar", "fmp", "finnhub"],
    # Price targets ride along inside analyst_ratings rather than getting their
    # own chain — listing a category no provider implements made the health
    # panel report a permanent failure for data that was actually arriving.
    "analyst_ratings": ["yfinance", "finnhub", "fmp"],
    "insider_trades":  ["yfinance", "sec_edgar", "finnhub", "fmp"],
    "insider_sentiment": ["finnhub"],
    "earnings":        ["yfinance", "finnhub", "fmp"],
    "news":            ["rss", "finnhub", "alpha_vantage"],
    "social":          ["apewisdom", "stocktwits"],
    "options":         ["yfinance"],
}


def available_providers() -> Dict[str, bool]:
    """Which providers are usable right now (keyless, or key present)."""
    out = {}
    for name, meta in API_REGISTRY.items():
        out[name] = True if meta["keyless"] else bool(get_key(name))
    return out
