"""Background job runner with progress reporting.

A full scan touches hundreds of tickers and takes minutes, which is far too long
to hold an HTTP request open. Jobs run on a thread pool; the UI polls
/api/jobs/{id} for a progress percentage and phase label, then fetches the result.
"""
from __future__ import annotations

import logging
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional

log = logging.getLogger("finscan.jobs")

_lock = threading.RLock()
_jobs: Dict[str, Dict[str, Any]] = {}
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="finscan-job")
MAX_JOBS = 40


class Progress:
    """Handle passed into a job so it can report where it is."""

    def __init__(self, job_id: str):
        self.job_id = job_id

    def update(self, *, phase: Optional[str] = None, pct: Optional[float] = None,
               detail: Optional[str] = None, done: Optional[int] = None,
               total: Optional[int] = None) -> None:
        with _lock:
            job = _jobs.get(self.job_id)
            if not job:
                return
            if phase is not None:
                job["phase"] = phase
                job["log"].append({"t": time.time(), "phase": phase, "detail": detail or ""})
                job["log"] = job["log"][-40:]
            if pct is not None:
                job["pct"] = max(0.0, min(100.0, round(pct, 1)))
            if detail is not None:
                job["detail"] = detail
            if done is not None:
                job["done"] = done
            if total is not None:
                job["total"] = total
            job["updated"] = time.time()

    def cancelled(self) -> bool:
        with _lock:
            return bool(_jobs.get(self.job_id, {}).get("cancel"))


def submit(kind: str, fn: Callable[..., Any], params: Dict[str, Any] | None = None,
           **kwargs) -> str:
    job_id = uuid.uuid4().hex[:12]
    now = time.time()
    with _lock:
        _jobs[job_id] = {
            "id": job_id, "kind": kind, "status": "queued", "pct": 0.0,
            "phase": "queued", "detail": "", "done": 0, "total": 0,
            "params": params or {}, "created": now, "updated": now,
            "result": None, "error": None, "log": [], "cancel": False,
        }
        if len(_jobs) > MAX_JOBS:
            for old in sorted(_jobs.values(), key=lambda j: j["created"])[:len(_jobs) - MAX_JOBS]:
                if old["status"] in ("done", "error", "cancelled"):
                    _jobs.pop(old["id"], None)

    def runner():
        with _lock:
            _jobs[job_id]["status"] = "running"
            _jobs[job_id]["started"] = time.time()
        persist = None
        try:
            result = fn(Progress(job_id), **kwargs)
            with _lock:
                job = _jobs[job_id]
                if job["cancel"]:
                    job["status"] = "cancelled"
                else:
                    job["status"] = "done"
                    job["result"] = result
                    job["pct"] = 100.0
                    job["phase"] = "complete"
                    persist = result
                job["finished"] = time.time()
            # Written outside the lock: a scan result is large and serialising it
            # while holding the job lock would stall every status poll.
            if persist is not None and not (isinstance(persist, dict) and persist.get("cancelled")):
                try:
                    from . import store
                    store.save(kind, persist)
                except Exception:
                    log.warning("could not persist %s result", kind, exc_info=True)
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI, not swallowed
            with _lock:
                job = _jobs[job_id]
                job["status"] = "error"
                job["error"] = f"{type(exc).__name__}: {exc}"
                job["traceback"] = traceback.format_exc()[-2500:]
                job["finished"] = time.time()

    _pool.submit(runner)
    return job_id


def status(job_id: str, include_result: bool = False) -> Optional[Dict[str, Any]]:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return None
        out = {k: v for k, v in job.items() if k not in ("result", "traceback")}
        started = job.get("started") or job["created"]
        out["elapsed"] = round((job.get("finished") or time.time()) - started, 1)
        if include_result:
            out["result"] = job.get("result")
        if job.get("error"):
            out["traceback"] = job.get("traceback")
        return out


def result(job_id: str) -> Optional[Any]:
    with _lock:
        job = _jobs.get(job_id)
        return job.get("result") if job else None


def cancel(job_id: str) -> bool:
    with _lock:
        job = _jobs.get(job_id)
        if not job or job["status"] in ("done", "error", "cancelled"):
            return False
        job["cancel"] = True
        return True


def recent(kind: Optional[str] = None, limit: int = 12) -> List[Dict[str, Any]]:
    with _lock:
        jobs = [j for j in _jobs.values() if (kind is None or j["kind"] == kind)]
    jobs.sort(key=lambda j: j["created"], reverse=True)
    return [{k: v for k, v in j.items() if k not in ("result", "traceback", "log")}
            for j in jobs[:limit]]


def latest_done(kind: str) -> Optional[Dict[str, Any]]:
    with _lock:
        jobs = [j for j in _jobs.values() if j["kind"] == kind and j["status"] == "done"]
    if not jobs:
        return None
    return max(jobs, key=lambda j: j.get("finished", 0))
