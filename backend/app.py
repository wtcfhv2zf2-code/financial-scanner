"""FastAPI application: JSON API for the dashboard, plus static file serving."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import cache, jobs, store, universe, usage, workflows
from .caller import chain_status
from .config import API_REGISTRY, HOME, available_providers, load_config, save_config
from .sources import feeds, macro, market
from .sources import sentiment as sent_src

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("finscan")

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"

app = FastAPI(title="Financial Scanner", version="1.0",
              description="Multi-source US equity scanner: ratings, targets, entry/exit levels")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

INDEX_ETFS = [("SPY", "S&P 500"), ("QQQ", "Nasdaq 100"), ("DIA", "Dow 30"),
              ("IWM", "Russell 2000")]
SECTOR_ETFS = [("XLK", "Technology"), ("XLF", "Financials"), ("XLV", "Health Care"),
               ("XLY", "Cons. Discretionary"), ("XLP", "Cons. Staples"), ("XLE", "Energy"),
               ("XLI", "Industrials"), ("XLB", "Materials"), ("XLU", "Utilities"),
               ("XLRE", "Real Estate"), ("XLC", "Communication")]


# --------------------------------------------------------------------------
# models
# --------------------------------------------------------------------------

class Holding(BaseModel):
    ticker: str
    shares: float = 0
    cost_basis: Optional[float] = None


class ScanRequest(BaseModel):
    preset: Optional[str] = None
    exclude: List[str] = Field(default_factory=list)


class PortfolioRequest(BaseModel):
    holdings: Optional[List[Holding]] = None


class DeepDiveRequest(BaseModel):
    tickers: List[str]


class ConfigPatch(BaseModel):
    api_keys: Optional[Dict[str, str]] = None
    sec_contact_email: Optional[str] = None
    universe: Optional[Dict[str, Any]] = None
    scoring: Optional[Dict[str, Any]] = None
    scan: Optional[Dict[str, Any]] = None
    cache_ttl: Optional[Dict[str, int]] = None
    holdings: Optional[List[Holding]] = None
    watchlist: Optional[List[str]] = None


# --------------------------------------------------------------------------
# meta
# --------------------------------------------------------------------------

@app.get("/api/health")
def health() -> Dict[str, Any]:
    providers = available_providers()
    return {
        "ok": True,
        "home": str(HOME),
        "providers_available": sum(1 for v in providers.values() if v),
        "providers_total": len(providers),
        "keyless_ready": True,
        "cache": cache.stats(),
        "jobs_running": sum(1 for j in jobs.recent(limit=40) if j["status"] == "running"),
    }


@app.get("/api/config")
def get_config() -> Dict[str, Any]:
    cfg = dict(load_config())
    # Never ship raw keys to the browser; report presence only.
    cfg["api_keys"] = {k: ("configured" if v else "") for k, v in (cfg.get("api_keys") or {}).items()}
    return cfg


@app.post("/api/config")
def post_config(patch: ConfigPatch) -> Dict[str, Any]:
    body = patch.dict(exclude_none=True)
    if "holdings" in body:
        body["holdings"] = [h if isinstance(h, dict) else h.dict() for h in body["holdings"]]
    if "api_keys" in body:
        # An empty string means "leave as is"; users clear a key with a literal "-".
        current = (load_config().get("api_keys") or {}).copy()
        for k, v in body["api_keys"].items():
            if v == "-":
                current[k] = ""
            elif v and v != "configured":
                current[k] = v
        body["api_keys"] = current
    save_config(body)
    load_config(force=True)
    return get_config()


@app.get("/api/providers")
def providers() -> Dict[str, Any]:
    avail = available_providers()
    return {
        "registry": [
            {"provider": k, **v, "available": avail.get(k, False)}
            for k, v in API_REGISTRY.items()
        ],
        "chains": chain_status(),
        "usage": usage.report(),
    }


@app.get("/api/universe")
def get_universe() -> Dict[str, Any]:
    return universe.universe_info()


@app.get("/api/cache/stats")
def cache_stats() -> Dict[str, Any]:
    return cache.stats()


@app.post("/api/cache/clear")
def cache_clear(prefix: str = Query("")) -> Dict[str, Any]:
    return {"cleared": cache.clear(prefix), "stats": cache.stats()}


# --------------------------------------------------------------------------
# jobs
# --------------------------------------------------------------------------

@app.post("/api/scan")
def start_scan(req: ScanRequest) -> Dict[str, str]:
    job_id = jobs.submit("scan", workflows.run_scan,
                         params={"preset": req.preset, "exclude": req.exclude},
                         preset=req.preset, exclude=req.exclude)
    return {"job_id": job_id}


@app.post("/api/portfolio")
def start_portfolio(req: PortfolioRequest) -> Dict[str, str]:
    holdings = [h.dict() for h in req.holdings] if req.holdings is not None else None
    job_id = jobs.submit("portfolio", workflows.run_portfolio,
                         params={"n": len(holdings) if holdings else None},
                         holdings=holdings)
    return {"job_id": job_id}


@app.post("/api/deepdive")
def start_deep_dive(req: DeepDiveRequest) -> Dict[str, str]:
    if not req.tickers:
        raise HTTPException(400, "at least one ticker required")
    job_id = jobs.submit("deep_dive", workflows.run_deep_dive,
                         params={"tickers": req.tickers}, tickers=req.tickers)
    return {"job_id": job_id}


@app.get("/api/jobs")
def list_jobs(kind: Optional[str] = None, limit: int = 12) -> List[Dict[str, Any]]:
    return jobs.recent(kind=kind, limit=limit)


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str) -> Dict[str, Any]:
    st = jobs.status(job_id)
    if not st:
        raise HTTPException(404, "unknown job")
    return st


@app.get("/api/jobs/{job_id}/result")
def job_result(job_id: str) -> Any:
    st = jobs.status(job_id)
    if not st:
        raise HTTPException(404, "unknown job")
    if st["status"] != "done":
        return JSONResponse({"status": st["status"], "pct": st["pct"],
                             "phase": st.get("phase"), "error": st.get("error")},
                            status_code=202)
    return jobs.result(job_id)


@app.post("/api/jobs/{job_id}/cancel")
def job_cancel(job_id: str) -> Dict[str, bool]:
    return {"cancelled": jobs.cancel(job_id)}


@app.get("/api/latest/{kind}")
def latest(kind: str) -> Any:
    """Most recent completed result of a kind — what the UI loads on open.

    Falls back to the on-disk copy so a server restart does not discard a scan
    that took minutes and a chunk of the day's rate limits to produce.
    """
    job = jobs.latest_done(kind)
    if job and job.get("result") is not None:
        return job["result"]
    saved = store.load(kind)
    if saved is None:
        return Response(status_code=204)
    return saved


@app.get("/api/history/{kind}")
def history(kind: str) -> List[Dict[str, Any]]:
    return store.history(kind)


@app.get("/api/history/{kind}/{stamp}")
def history_item(kind: str, stamp: str) -> Any:
    res = store.load_stamp(kind, stamp)
    if res is None:
        raise HTTPException(404, "no such saved run")
    return res


# --------------------------------------------------------------------------
# ticker
# --------------------------------------------------------------------------

@app.get("/api/ticker/{ticker}")
def ticker_report(ticker: str, depth: str = Query("full")) -> Dict[str, Any]:
    ticker = ticker.strip().upper()
    report = workflows.analyze_ticker(ticker, depth=depth)
    if not report.get("ok"):
        raise HTTPException(404, report.get("error", "analysis failed"))
    report["bars"] = market.get_history(ticker, "2y", "1d")
    report["peers"] = workflows._peers(report.get("profile") or {}, ticker)
    return report


@app.get("/api/ticker/{ticker}/chart")
def ticker_chart(ticker: str, period: str = "1y", interval: str = "1d") -> Dict[str, Any]:
    ticker = ticker.strip().upper()
    bars = market.get_history(ticker, period, interval)
    if not bars:
        raise HTTPException(404, f"no price history for {ticker}")
    from .analysis import indicators, levels
    df = market.bars_to_frame(bars)
    ind = indicators.compute_all(df)
    conf = levels.confluence(df, ind["price"]) if ind.get("ok") else {}
    return {"ticker": ticker, "period": period, "interval": interval,
            "bars": bars, "indicators": ind, "levels": conf}


@app.get("/api/ticker/{ticker}/news")
def ticker_news(ticker: str) -> Dict[str, Any]:
    ticker = ticker.strip().upper()
    prof = market.get_profile(ticker) or {}
    items = feeds.ticker_news(ticker, company=prof.get("shortName"))
    return {"ticker": ticker, "items": items, "sentiment": feeds.score_headlines(items)}


@app.get("/api/search")
def search(q: str = Query(..., min_length=1)) -> List[Dict[str, str]]:
    """Ticker lookup across the resolved universe and the EDGAR ticker map."""
    from .sources import edgar
    q = q.strip().upper()
    hits: List[Dict[str, str]] = []
    names = edgar.company_names()
    seen = set()
    for tk in universe.resolve():
        if tk.startswith(q) and tk not in seen:
            seen.add(tk)
            prof = cache.get(f"profile:{tk}") or {}
            hits.append({"ticker": tk, "name": prof.get("shortName") or names.get(tk, "")})
        if len(hits) >= 12:
            break
    if len(hits) < 12:
        for tk in edgar.cik_map():
            if tk.startswith(q) and tk not in seen:
                seen.add(tk)
                hits.append({"ticker": tk, "name": names.get(tk, "")})
            if len(hits) >= 12:
                break
    return hits


# --------------------------------------------------------------------------
# track record of the setups
# --------------------------------------------------------------------------

EVIDENCE = Path(__file__).resolve().parent / "data" / "setup_evidence.json"


@app.get("/api/evidence")
def evidence() -> Dict[str, Any]:
    """Setup definitions plus how each one has actually done (backtest/setups_test.py)."""
    from .analysis import setups
    measured = json.loads(EVIDENCE.read_text()) if EVIDENCE.exists() else {}
    score = EVIDENCE.with_name("score_evidence.json")
    return {"definitions": setups.SETUPS, "measured": measured,
            "score_rule": json.loads(score.read_text()) if score.exists() else None}


# --------------------------------------------------------------------------
# market overview
# --------------------------------------------------------------------------

@app.get("/api/market")
def market_overview() -> Dict[str, Any]:
    history: Dict[str, List[float]] = {}

    def snapshot(sym: str, label: str) -> Dict[str, Any]:
        bars = market.get_history(sym, "1y", "1d")
        if not bars:
            return {"ticker": sym, "label": label, "ok": False}
        closes = [b["c"] for b in bars if b["c"]]
        last = closes[-1]
        year = bars[-1]["d"][:4]          # base YTD on the last close of the prior year
        start = next((b["c"] for b in reversed(bars) if b["d"][:4] < year and b["c"]), None)
        history[sym] = closes
        def chg(n: int):
            return round((last / closes[-1 - n] - 1) * 100, 2) if len(closes) > n else None
        return {"ticker": sym, "label": label, "ok": True, "price": round(last, 2),
                "change_pct": chg(1), "week": chg(5), "month": chg(21),
                "ytd": round((last / start - 1) * 100, 2) if start else None, "year": chg(min(len(closes) - 1, 252)),
                "spark": [round(c, 2) for c in closes[-60:]]}

    indices = [snapshot(s, l) for s, l in INDEX_ETFS]
    sectors = [snapshot(s, l) for s, l in SECTOR_ETFS]
    sectors_ok = [s for s in sectors if s.get("ok")]
    sectors_ok.sort(key=lambda s: -(s.get("month") or -999))

    feed_results = feeds.scan_feeds(tiers=(1, 2), workers=10)
    items = [i for f in feed_results if f.get("ok") for i in f["items"]]
    tone = feeds.score_headlines(items)
    reddit = sent_src.get_reddit_trending() or {}

    macro_feeds = [f for f in feeds.scan_feeds(tiers=(3,), workers=4) if f.get("ok")]
    macro_items = [i for f in macro_feeds for i in f["items"]][:12]
    gauges = macro.market_gauges()
    vix_bars = market.get_history("^VIX", "1y", "1d")
    breadth = cache.get("breadth:latest", allow_stale=True)
    regime = macro.regime(history, vix_bars[-1]["c"] if vix_bars else None, breadth)

    return {
        "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "indices": indices,
        "sectors": sectors_ok,
        "tone": tone,
        "feeds": [{"id": f["id"], "name": f["name"], "tier": f["tier"], "cat": f["cat"],
                   "ok": f.get("ok"), "count": f.get("count", 0), "error": f.get("error")}
                  for f in feed_results],
        "headlines": sorted(items, key=lambda x: x.get("published") or "", reverse=True)[:30],
        "macro": macro_items,
        "reddit_top": (reddit.get("results") or [])[:20],
        "gauges": gauges,
        "regime": {**regime, "vix_history": [b["c"] for b in vix_bars[-120:]]},
        "breadth": breadth,
        "usage": usage.report(),
    }


# --------------------------------------------------------------------------
# static frontend
# --------------------------------------------------------------------------

if FRONTEND.exists():

    @app.middleware("http")
    async def revalidate_assets(request, call_next):
        """Force the browser to revalidate the frontend bundle.

        StaticFiles sends etag/last-modified but no Cache-Control, so browsers
        fall back to heuristic caching and can serve a stale app.js for hours
        after an edit — the page looks unchanged even though the server is
        current. 'no-cache' still allows a 304, so this costs one conditional
        request, not a re-download.
        """
        response = await call_next(request)
        path = request.url.path
        if path.startswith("/assets") or path in ("/", "/index.html"):
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response

    app.mount("/assets", StaticFiles(directory=str(FRONTEND / "assets")), name="assets")

    @app.get("/")
    def index():
        return FileResponse(str(FRONTEND / "index.html"))

    @app.get("/{path:path}")
    def spa(path: str):
        target = FRONTEND / path
        if target.is_file():
            return FileResponse(str(target))
        return FileResponse(str(FRONTEND / "index.html"))
