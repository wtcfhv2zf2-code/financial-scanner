"""Durable storage for the most recent completed result of each workflow.

Jobs live in memory, so without this a server restart wipes the last scan — and
a scan is a minutes-long, rate-limit-consuming operation that should survive one.
Results are written atomically so a crash mid-write cannot leave a truncated file.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import HOME

RESULTS_DIR = HOME / "results"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)
_lock = threading.Lock()
KINDS = ("scan", "portfolio", "deep_dive")
HISTORY_LIMIT = 10


def _path(kind: str, stamp: Optional[str] = None) -> Path:
    return RESULTS_DIR / (f"{kind}-{stamp}.json" if stamp else f"{kind}-latest.json")


def save(kind: str, result: Any) -> None:
    if kind not in KINDS or result is None:
        return
    stamp = time.strftime("%Y%m%d-%H%M%S")
    payload = {"kind": kind, "saved_at": time.time(), "stamp": stamp, "result": result}
    blob = json.dumps(payload, default=str)
    with _lock:
        for target in (_path(kind, stamp), _path(kind)):
            # Write to a temp file in the same directory, then rename — os.replace
            # is atomic, so a reader never sees a half-written file.
            fd, tmp = tempfile.mkstemp(dir=str(RESULTS_DIR), suffix=".tmp")
            try:
                with os.fdopen(fd, "w") as fh:
                    fh.write(blob)
                os.replace(tmp, target)
            except OSError:
                Path(tmp).unlink(missing_ok=True)
        _prune(kind)


def _prune(kind: str) -> None:
    snaps = sorted(RESULTS_DIR.glob(f"{kind}-2*.json"), reverse=True)
    for old in snaps[HISTORY_LIMIT:]:
        old.unlink(missing_ok=True)


def load(kind: str) -> Optional[Any]:
    p = _path(kind)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text()).get("result")
    except (json.JSONDecodeError, OSError):
        return None


def history(kind: str) -> List[Dict[str, Any]]:
    out = []
    for p in sorted(RESULTS_DIR.glob(f"{kind}-2*.json"), reverse=True):
        try:
            meta = json.loads(p.read_text())
            res = meta.get("result") or {}
            out.append({
                "stamp": meta.get("stamp"),
                "saved_at": meta.get("saved_at"),
                "as_of": res.get("as_of"),
                "summary": _summarise(kind, res),
            })
        except (json.JSONDecodeError, OSError):
            continue
    return out


def load_stamp(kind: str, stamp: str) -> Optional[Any]:
    p = _path(kind, stamp)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text()).get("result")
    except (json.JSONDecodeError, OSError):
        return None


def _summarise(kind: str, res: Dict[str, Any]) -> str:
    if kind == "scan":
        return (f"{res.get('analyzed', 0)} analyzed · "
                f"{len(res.get('portfolio_adds') or [])} adds · "
                f"{len(res.get('swing_trades') or [])} swings")
    if kind == "portfolio":
        s = res.get("summary") or {}
        return f"{s.get('positions', 0)} positions · weighted score {s.get('weighted_score')}"
    return f"{len(res.get('reports') or [])} reports"
