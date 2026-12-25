"""Resilient multi-provider caller.

`call_with_fallback('price_history', ticker='AAPL')` walks that category's chain,
skipping providers that are unconfigured or rate-limited, and returns the first
success. Every attempt is timed and logged so the Data Health panel can show
exactly which provider served each category.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, List, Optional

import requests

from . import usage
from .config import (API_REGISTRY, BROWSER_UA, FALLBACK_CHAINS, available_providers,
                     sec_headers)

log = logging.getLogger("finscan.caller")

# provider -> {category -> handler}. Populated by @provides decorators in sources/.
REGISTRY: Dict[str, Dict[str, Callable[..., Any]]] = {}


def provides(provider: str, category: str):
    """Register a handler as the implementation of `category` for `provider`."""
    def deco(fn):
        REGISTRY.setdefault(provider, {})[category] = fn
        return fn
    return deco


class AllProvidersFailed(Exception):
    def __init__(self, category: str, attempts: List[Dict[str, Any]]):
        self.category = category
        self.attempts = attempts
        detail = "; ".join(f"{a['provider']}: {a['error']}" for a in attempts) or "no provider available"
        super().__init__(f"{category} — every provider failed ({detail})")


_session: Optional[requests.Session] = None


def session() -> requests.Session:
    global _session
    if _session is None:
        s = requests.Session()
        s.headers.update({"User-Agent": BROWSER_UA, "Accept": "*/*"})
        adapter = requests.adapters.HTTPAdapter(pool_connections=24, pool_maxsize=24, max_retries=0)
        s.mount("https://", adapter)
        s.mount("http://", adapter)
        _session = s
    return _session


def http_get(url: str, provider: str = "rss", timeout: int = 20, **kw) -> requests.Response:
    """GET with provider-appropriate headers and pacing. Raises on HTTP error."""
    usage.wait_slot(provider)
    headers = dict(kw.pop("headers", {}) or {})
    if "sec.gov" in url:
        headers.update(sec_headers())
        if "data.sec.gov" not in url:
            headers.pop("Host", None)
    r = session().get(url, timeout=timeout, headers=headers or None, **kw)
    r.raise_for_status()
    return r


def call_with_fallback(category: str, chain: Optional[List[str]] = None,
                       required: bool = False, **kwargs) -> Dict[str, Any]:
    """Try each provider in the category chain.

    Returns {'ok', 'provider', 'data', 'attempts'}. When nothing succeeds it
    returns ok=False (rather than raising) unless required=True, so a scan can
    carry on with a partial picture.
    """
    chain = chain or FALLBACK_CHAINS.get(category, [])
    availability = available_providers()
    attempts: List[Dict[str, Any]] = []

    for provider in chain:
        handler = REGISTRY.get(provider, {}).get(category)
        if handler is None:
            continue
        if not availability.get(provider, False):
            attempts.append({"provider": provider, "error": "not configured", "skipped": True})
            continue
        allowed, why = usage.can_call(provider)
        if not allowed and all(a.get("skipped") for a in attempts):
            # The preferred source is only busy, so wait for it. Skipping ahead used
            # to leave stocks scored on half their data with nothing to show why.
            allowed = usage.wait_for_minute(provider)
        if not allowed:
            attempts.append({"provider": provider, "error": why, "skipped": True})
            continue

        started = time.time()
        try:
            data = handler(**kwargs)
            elapsed = (time.time() - started) * 1000
            if data is None or (isinstance(data, (list, dict)) and len(data) == 0):
                usage.record(provider, category, False, elapsed, "empty response")
                attempts.append({"provider": provider, "error": "empty response", "ms": round(elapsed)})
                continue
            usage.record(provider, category, True, elapsed)
            attempts.append({"provider": provider, "error": None, "ms": round(elapsed)})
            return {"ok": True, "provider": provider, "data": data, "attempts": attempts}
        except Exception as exc:  # noqa: BLE001 - any provider failure rolls to the next
            elapsed = (time.time() - started) * 1000
            msg = f"{type(exc).__name__}: {exc}"[:200]
            usage.record(provider, category, False, elapsed, msg)
            attempts.append({"provider": provider, "error": msg, "ms": round(elapsed)})
            log.debug("%s/%s failed: %s", provider, category, msg)

    if required:
        raise AllProvidersFailed(category, attempts)
    return {"ok": False, "provider": None, "data": None, "attempts": attempts}


def chain_status() -> List[Dict[str, Any]]:
    """What the Data Health panel renders: each category and who can serve it."""
    availability = available_providers()
    rows = []
    for category, chain in FALLBACK_CHAINS.items():
        entries = []
        for p in chain:
            implemented = category in REGISTRY.get(p, {})
            entries.append({
                "provider": p,
                "label": API_REGISTRY.get(p, {}).get("label", p),
                "implemented": implemented,
                "available": bool(availability.get(p)) and implemented,
                "keyless": API_REGISTRY.get(p, {}).get("keyless", False),
            })
        rows.append({
            "category": category,
            "providers": entries,
            "healthy": any(e["available"] for e in entries),
        })
    return rows
