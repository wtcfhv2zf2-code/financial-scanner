"""Rate-limit enforcement and API usage accounting.

Two jobs: refuse a call that would breach a documented free-tier ceiling, and
keep a rolling ledger so the dashboard can show which provider is near its cap.
"""
from __future__ import annotations

import json
import threading
import random
import time
from collections import defaultdict, deque
from datetime import date, datetime
from typing import Any, Deque, Dict, List

from .config import API_REGISTRY, LOG_DIR

_lock = threading.RLock()
_calls: Dict[str, Deque[float]] = defaultdict(lambda: deque(maxlen=5000))
_daily: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
_errors: Deque[Dict[str, Any]] = deque(maxlen=400)
_last_call_at: Dict[str, float] = defaultdict(float)

USAGE_LOG = LOG_DIR / "api_usage.jsonl"
ERROR_LOG = LOG_DIR / "errors.jsonl"

# Minimum spacing between consecutive calls to the same host, in seconds.
MIN_SPACING = {
    "sec_edgar": 0.11,      # SEC asks for <=10 req/s
    "alpha_vantage": 12.5,  # 5/min free tier
    "polygon": 12.5,
    "apewisdom": 1.0,
    "stocktwits": 1.0,
    "yfinance": 0.0,
}


def _today() -> str:
    return date.today().isoformat()


def can_call(provider: str) -> tuple[bool, str]:
    meta = API_REGISTRY.get(provider, {})
    now = time.time()
    with _lock:
        per_min = meta.get("limit_per_min")
        if per_min:
            recent = sum(1 for t in _calls[provider] if now - t < 60)
            if recent >= per_min:
                return False, f"{provider}: {recent}/{per_min} per-minute limit reached"
        per_day = meta.get("limit_per_day")
        if per_day:
            used = _daily[_today()][provider]
            if used >= per_day:
                return False, f"{provider}: {used}/{per_day} daily limit reached"
    return True, ""


def wait_for_minute(provider: str, timeout: float = 75.0) -> bool:
    """Wait until the per-minute limit has room again. False on a daily limit."""
    deadline = time.time() + timeout
    while True:
        allowed, why = can_call(provider)
        if allowed:
            return True
        if "daily" in why or time.time() >= deadline:
            return False
        time.sleep(0.4 + random.random() * 0.4)


def wait_slot(provider: str) -> None:
    """Sleep just long enough to honour the provider's minimum call spacing."""
    gap = MIN_SPACING.get(provider, 0.0)
    if gap <= 0:
        return
    with _lock:
        last = _last_call_at[provider]
        delta = time.time() - last
        sleep_for = gap - delta
        _last_call_at[provider] = max(time.time(), last + gap)
    if sleep_for > 0:
        time.sleep(min(sleep_for, 15.0))


def record(provider: str, category: str, ok: bool, ms: float, detail: str = "") -> None:
    now = time.time()
    with _lock:
        _calls[provider].append(now)
        _daily[_today()][provider] += 1
        if not ok:
            _errors.append({
                "ts": datetime.now().isoformat(timespec="seconds"),
                "provider": provider, "category": category, "detail": detail[:300],
            })
    try:
        with USAGE_LOG.open("a") as fh:
            fh.write(json.dumps({
                "ts": now, "provider": provider, "category": category,
                "ok": ok, "ms": round(ms, 1),
            }) + "\n")
        if not ok:
            with ERROR_LOG.open("a") as fh:
                fh.write(json.dumps({
                    "ts": now, "provider": provider, "category": category,
                    "detail": detail[:500],
                }) + "\n")
    except OSError:
        pass


def report() -> Dict[str, Any]:
    """Per-provider usage with a pressure ratio the UI colours on."""
    now = time.time()
    out: List[Dict[str, Any]] = []
    with _lock:
        today = dict(_daily[_today()])
        for name, meta in API_REGISTRY.items():
            used_day = today.get(name, 0)
            used_min = sum(1 for t in _calls[name] if now - t < 60)
            per_day = meta.get("limit_per_day")
            per_min = meta.get("limit_per_min")
            pressure = 0.0
            if per_day:
                pressure = max(pressure, used_day / per_day)
            if per_min:
                pressure = max(pressure, used_min / per_min)
            out.append({
                "provider": name, "label": meta["label"], "keyless": meta["keyless"],
                "calls_today": used_day, "calls_last_min": used_min,
                "limit_per_day": per_day, "limit_per_min": per_min,
                "pressure": round(pressure, 3),
                "recommend_paid": bool(per_day and used_day / per_day > 0.70),
            })
        errs = list(_errors)[-40:]
    out.sort(key=lambda r: (-r["calls_today"], r["provider"]))
    return {"providers": out, "recent_errors": errs, "date": _today()}
