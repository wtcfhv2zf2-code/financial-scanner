"""The three workflows: opportunity scan, portfolio review, and deep dive.

All three share `analyze_ticker`, which fans out to the data sources at one of
three depths. Depth is what separates a 500-name prescreen (technicals only,
from one bulk price download) from a full report on a single name (~25 calls).
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from . import cache, universe
from .analysis import (indicators, insight, levels, patterns as pattern_engine, portfolio_risk,
                       scoring, setups)
from .config import load_config
from .jobs import Progress
from .sources import edgar, feeds, macro, market
from .sources import sentiment as sent_src

DEPTH_QUICK, DEPTH_STANDARD, DEPTH_FULL = "quick", "standard", "full"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# RS ratings are a rank, so they need a crowd. The last broad scan's distribution
# is kept so a deep dive on one ticker, or a scan of 30, can be ranked against it.
RS_KEY = "rs:reference"
RS_MIN_NAMES = 100


def _rs_reference() -> Dict[str, Any]:
    return cache.get(RS_KEY, allow_stale=True) or {}


def _insight(ticker: str, df, out: Dict[str, Any], fundamentals: Dict[str, Any]) -> Dict[str, Any]:
    """The deep-dive panels that describe rather than score. One failing panel is
    dropped on its own; it must not cost the user the whole report."""
    def safe(fn):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"[:160]}

    def setup_panel():
        ref = _rs_reference()
        f = setups.features(df)
        raw = float(f["rs_raw"].iloc[-1])
        snap = setups.snapshot(df, setups.rs_rating_against(raw, ref.get("raw") or []), f=f)
        return {**snap, "rs_as_of": ref.get("as_of"), "rs_names": len(ref.get("raw") or [])}

    return {
        "setups": safe(setup_panel),
        "timeframes": safe(lambda: insight.timeframes(df)),
        "avwap": safe(lambda: insight.anchored_vwaps(df)),
        "events": safe(lambda: insight.chart_events(df)),
        "replay": {hz: safe(lambda p=p: insight.replay_plan(df, p)) for hz, p in out["plans"].items()},
        "implied": safe(lambda: insight.implied_growth(out.get("profile") or {}, fundamentals,
                                                       macro.ten_year_yield())),
        "option_levels": safe(lambda: market.get_option_levels(ticker, out["price"])),
    }


# --------------------------------------------------------------------------
# shared per-ticker analysis
# --------------------------------------------------------------------------

def analyze_ticker(ticker: str, depth: str = DEPTH_STANDARD,
                   bars: Optional[List[Dict]] = None,
                   context: Optional[Dict[str, Any]] = None,
                   horizons: tuple = ("position", "swing")) -> Dict[str, Any]:
    """One ticker, scored on both horizons, with the trade plan for each.

    `context` carries scan-wide data already gathered in bulk (RSS mentions,
    Reddit trending) so a 200-name scan does not refetch it per name.
    """
    context = context or {}
    out: Dict[str, Any] = {"ticker": ticker, "as_of": _now(), "depth": depth}

    if bars is None:
        bars = market.get_history(ticker, "2y" if depth == DEPTH_FULL else "1y", "1d")
    if not bars or len(bars) < 30:
        return {**out, "ok": False, "error": f"insufficient price history ({len(bars or [])} bars)"}

    df = market.bars_to_frame(bars)
    ind = indicators.compute_all(df, light=(depth == DEPTH_QUICK))
    if not ind.get("ok"):
        return {**out, "ok": False, "error": ind.get("reason", "indicator failure")}
    out["indicators"] = ind
    out["price"] = ind["price"]

    profile = fundamentals = earnings = analysts = insiders = options = {}
    news = {}
    social: Dict[str, Any] = {}

    if depth in (DEPTH_STANDARD, DEPTH_FULL):
        profile = market.get_profile(ticker) or {}
        analysts = market.get_analysts(ticker) or {}
        out["profile"] = profile
        out["analysts"] = analysts

    if depth == DEPTH_FULL:
        fundamentals = market.get_fundamentals(ticker) or {}
        earnings = market.get_earnings_info(ticker) or {}
        insiders = market.get_insiders(ticker) or {}
        options = market.get_options_summary(ticker) or {}
        out["fundamentals"] = fundamentals
        out["earnings"] = earnings
        out["insiders"] = insiders
        out["institutions"] = market.get_institutions(ticker) or {}
        out["options"] = options
        out["filings"] = edgar.recent_filings(ticker, limit=12)
        out["xbrl_revenue"] = edgar.cross_check_revenue(ticker)
        # Candlestick + chart formations. Display-only: the composite score is
        # deliberately left untouched so pattern reads can be judged separately
        # from the fundamental/technical/sentiment model.
        out["patterns"] = pattern_engine.analyze(df)

    # news + social: per-ticker at depth, otherwise from the scan-wide context
    if depth == DEPTH_FULL:
        news = feeds.score_headlines(
            feeds.ticker_news(ticker, company=(profile or {}).get("shortName")))
        st = sent_src.get_stocktwits(ticker) or {}
        social["stocktwits_bull_pct"] = st.get("bull_pct")
        social["stocktwits_messages"] = st.get("messages")
        social["stocktwits_watchers"] = st.get("watchlist_count")
        mspr = sent_src.get_finnhub_insider_sentiment(ticker) or {}
        if mspr.get("avg_mspr") is not None:
            social["mspr"] = mspr["avg_mspr"]
        out["stocktwits"] = st
    else:
        mentions = (context.get("mentions") or {}).get(ticker) or {}
        news = context.get("news_by_ticker", {}).get(ticker) or \
            {"score_0_100": None, "articles": len(mentions.get("headlines", []))}

    reddit = (context.get("reddit") or {}).get(ticker)
    if reddit:
        social["reddit_mentions"] = reddit.get("mentions")
        social["reddit_velocity"] = reddit.get("velocity_pct")
        social["reddit_rank"] = reddit.get("rank")
    out["news"] = news
    out["social"] = social
    out["headlines"] = (context.get("mentions", {}).get(ticker, {}) or {}).get("headlines", []) \
        or (news.get("items") or [])[:5]

    # --- scoring ---
    fund_pillar = scoring.fundamental_score(profile, fundamentals, earnings)
    sent_pillar = scoring.sentiment_score(analysts, insiders, social, news, profile, options)
    out["pillars"] = {"fundamental": fund_pillar, "sentiment": sent_pillar}

    conf = levels.confluence(df, ind["price"])
    if depth != DEPTH_QUICK:
        out["levels"] = conf
    else:
        out["levels"] = {"supports": conf["supports"][:3], "resistances": conf["resistances"][:3]}

    out["scores"] = {}
    out["plans"] = {}
    for hz in horizons:
        tech_pillar = scoring.technical_score(ind, horizon=hz)
        comp = scoring.composite(fund_pillar, tech_pillar, sent_pillar, horizon=hz)
        plan = levels.build_plan(df, ind["price"], conf, horizon=hz)
        out["scores"][hz] = comp
        out["plans"][hz] = plan
        if hz == "position":
            out["pillars"]["technical"] = tech_pillar
        else:
            out["pillars"]["technical_swing"] = tech_pillar

    if depth == DEPTH_FULL:
        out["insight"] = _insight(ticker, df, out, fundamentals)

    primary = "position" if "position" in horizons else horizons[0]
    out["score"] = out["scores"][primary]["score"]
    out["rating"] = out["scores"][primary]["rating"]
    out["confidence"] = out["scores"][primary]["confidence"]
    out["risk_reward"] = out["plans"][primary].get("risk_reward")

    factors = scoring.top_factors(
        [fund_pillar, out["pillars"].get("technical", {}), sent_pillar], n=5)
    out["catalysts"] = [{"label": f["label"], "note": f["note"], "raw": f["raw"],
                         "fmt": f["fmt"], "pillar": f["pillar"]} for f in factors["catalysts"]]
    out["risks"] = [{"label": f["label"], "note": f["note"], "raw": f["raw"],
                     "fmt": f["fmt"], "pillar": f["pillar"]} for f in factors["risks"]]
    out["ok"] = True
    return out


def _parallel(fn, items: List[Any], workers: int, progress: Optional[Progress] = None,
              base_pct: float = 0.0, span_pct: float = 0.0,
              phase: str = "") -> List[Any]:
    results, done = [], 0
    total = max(len(items), 1)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = {ex.submit(fn, it): it for it in items}
        for fut in as_completed(futures):
            done += 1
            try:
                res = fut.result()
                if res is not None:
                    results.append(res)
            except Exception:
                pass
            if progress:
                progress.update(pct=base_pct + span_pct * done / total,
                                detail=f"{phase} {done}/{total}", done=done, total=total)
            if progress and progress.cancelled():
                break
    return results


# --------------------------------------------------------------------------
# workflow 1 — opportunity scanner
# --------------------------------------------------------------------------

def run_scan(progress: Progress, preset: Optional[str] = None,
             exclude: Optional[List[str]] = None) -> Dict[str, Any]:
    cfg = load_config()
    scan_cfg = cfg.get("scan", {})
    uni_cfg = cfg.get("universe", {})
    workers = int(scan_cfg.get("max_workers", 8))
    exclude = {t.upper() for t in (exclude or [])}
    started = time.time()

    # --- Phase A: what the market is talking about -------------------------
    progress.update(phase="Aggregating news & social", pct=2,
                    detail="scanning RSS feeds")
    tickers = universe.resolve(preset=preset)
    known = set(tickers)

    feed_results = feeds.scan_feeds(tiers=(1, 2), workers=10)
    items = [i for f in feed_results if f.get("ok") for i in f["items"]]
    mentions = feeds.extract_tickers(items, known=known)
    market_tone = feeds.score_headlines(items)

    progress.update(pct=8, detail="reddit + stocktwits")
    reddit_raw = sent_src.get_reddit_trending() or {}
    reddit = {r["ticker"]: r for r in (reddit_raw.get("results") or [])}
    st_trending = set(sent_src.get_stocktwits_trending() or [])

    context = {"mentions": mentions, "reddit": reddit, "market_tone": market_tone}

    # --- Phase B: bulk price pull + technical prescreen ---------------------
    progress.update(phase="Downloading price history", pct=12,
                    detail=f"{len(tickers)} tickers")
    # Two years, not one: a 200-day average and a 12-month RS rating need more
    # than 252 bars, and the deep dive already reads two.
    hist = market.batch_history(tickers, period="2y", interval="1d", workers=workers)
    progress.update(pct=34, detail=f"{len(hist)} price series retrieved")

    if progress.cancelled():
        return {"cancelled": True}

    progress.update(phase="Technical prescreen", pct=36)
    min_price = float(uni_cfg.get("min_price", 5))
    max_price = float(uni_cfg.get("max_price", 100000))
    min_vol = float(uni_cfg.get("min_avg_volume", 500000))

    frames = {tk: market.bars_to_frame(bars) for tk, bars in hist.items() if len(bars) >= 60}
    feats = {tk: setups.features(df) for tk, df in frames.items()}
    raw = {tk: float(f["rs_raw"].iloc[-1]) for tk, f in feats.items()}
    ranked = [v for v in raw.values() if v == v]
    if len(ranked) >= RS_MIN_NAMES:
        ratings: Dict[str, Optional[int]] = dict(setups.rs_ratings(raw))
        cache.set(RS_KEY, {"as_of": _now(), "raw": [round(v, 5) for v in ranked]}, 30 * 86400)
    else:
        ref = _rs_reference().get("raw") or []
        ratings = {tk: setups.rs_rating_against(v, ref) for tk, v in raw.items()}
    snaps = {tk: setups.snapshot(frames[tk], ratings.get(tk), f=feats[tk]) for tk in frames}
    breadth = setups.breadth(feats)
    if len(frames) >= RS_MIN_NAMES:
        cache.set("breadth:latest", {**breadth, "as_of": _now()}, 7 * 86400)
    feats.clear()

    prescreen: List[Dict[str, Any]] = []
    for tk, bars in hist.items():
        if tk in exclude or tk not in frames:
            continue
        df = frames[tk]
        ind = indicators.compute_all(df, light=True)
        if not ind.get("ok"):
            continue
        price, avg_vol = ind["price"], ind.get("avg_volume_20") or 0
        if not (min_price <= price <= max_price) or avg_vol < min_vol:
            continue
        tech_pos = scoring.technical_score(ind, "position")
        tech_swing = scoring.technical_score(ind, "swing")
        buzz = mentions.get(tk, {}).get("mentions", 0)
        rd = reddit.get(tk, {})
        prescreen.append({
            "ticker": tk, "indicators": ind, "bars": bars,
            "tech_position": tech_pos["score"] or 0,
            "tech_swing": tech_swing["score"] or 0,
            "buzz": buzz,
            "reddit_mentions": rd.get("mentions", 0),
            "reddit_velocity": rd.get("velocity_pct"),
            "stocktwits_trending": tk in st_trending,
            "dollar_volume": price * avg_vol,
        })

    # Rank on the better of the two technical reads, nudged by attention so a
    # name with a live catalyst survives a thin technical edge.
    def prescreen_rank(r: Dict[str, Any]) -> float:
        attention = min(12.0, r["buzz"] * 1.5 + (3 if r["stocktwits_trending"] else 0)
                        + min(6, (r["reddit_mentions"] or 0) / 25))
        return max(r["tech_position"], r["tech_swing"]) + attention

    prescreen.sort(key=prescreen_rank, reverse=True)
    keep = int(scan_cfg.get("prescreen_size", 220))
    survivors = prescreen[:keep]
    progress.update(pct=44,
                    detail=f"{len(prescreen)} passed liquidity, {len(survivors)} advance")

    # --- Phase C: enrich the survivors -------------------------------------
    deep_n = int(scan_cfg.get("deep_size", 45))
    deep_set = survivors[:deep_n]
    progress.update(phase="Fundamentals & analysts", pct=46,
                    detail=f"enriching {len(deep_set)} names")

    def enrich(row: Dict[str, Any]) -> Dict[str, Any]:
        return analyze_ticker(row["ticker"], depth=DEPTH_STANDARD,
                              bars=row["bars"], context=context)

    analyzed = _parallel(enrich, deep_set, workers, progress,
                         base_pct=46, span_pct=38, phase="analyzed")
    analyzed = [a for a in analyzed if a.get("ok")]

    if progress.cancelled():
        return {"cancelled": True}

    # --- Phase D: rank, gate on risk:reward, split by horizon ---------------
    progress.update(phase="Ranking & building trade plans", pct=86)
    min_rr = float((cfg.get("scoring") or {}).get("min_risk_reward", 2.0))
    n_out = int(scan_cfg.get("results_size", 12))

    def package(a: Dict[str, Any], hz: str) -> Dict[str, Any]:
        comp, plan = a["scores"][hz], a["plans"][hz]
        prof = a.get("profile") or {}
        ind = a["indicators"]
        mention = mentions.get(a["ticker"], {})
        return {
            "ticker": a["ticker"],
            "name": prof.get("shortName") or a["ticker"],
            "sector": prof.get("sector"),
            "industry": prof.get("industry"),
            "price": a["price"],
            "change_pct": (ind.get("returns") or {}).get("1d"),
            "market_cap": prof.get("marketCap"),
            "score": comp["score"],
            "rating": comp["rating"],
            "confidence": comp["confidence"],
            "pillars": comp.get("pillar_scores"),
            "coverage": comp.get("coverage"),
            "plan": plan,
            "risk_reward": plan.get("risk_reward"),
            "rr_blended": plan.get("risk_reward_blended"),
            "trend": ind.get("trend", {}).get("label"),
            "rsi": ind.get("rsi"),
            "adx": ind.get("adx"),
            "atr_pct": ind.get("atr_pct"),
            "rel_volume": ind.get("rel_volume"),
            "range_position": ind.get("range_position"),
            "rs": ratings.get(a["ticker"]),
            "setups": snaps[a["ticker"]]["active"] if a["ticker"] in snaps else [],
            "returns": ind.get("returns"),
            "sparkline": [b["c"] for b in a.get("_bars", [])][-60:] or None,
            "catalysts": a.get("catalysts", [])[:4],
            "risks": a.get("risks", [])[:4],
            "buzz": mention.get("mentions", 0),
            "headlines": (mention.get("headlines") or [])[:3],
            "reddit": reddit.get(a["ticker"]),
            "analysts": {
                "bullish_pct": (a.get("analysts") or {}).get("bullish_pct"),
                "total": (a.get("analysts") or {}).get("total"),
                "target_mean": ((a.get("analysts") or {}).get("target") or {}).get("mean"),
            },
        }

    for a in analyzed:
        row = next((r for r in deep_set if r["ticker"] == a["ticker"]), None)
        a["_bars"] = row["bars"] if row else []

    # An "add" must clear both gates: a rating of ACCUMULATE or better (>=56),
    # and the configured risk:reward. Falling back to whatever scored above 44
    # put HOLD-rated names in a list captioned as buy ideas.
    MIN_ADD_SCORE = 56

    def build_list(hz: str) -> List[Dict[str, Any]]:
        rows = [package(a, hz) for a in analyzed]
        qualified = [r for r in rows
                     if (r["risk_reward"] or 0) >= min_rr and (r["score"] or 0) >= MIN_ADD_SCORE]
        qualified.sort(key=lambda r: (-(r["score"] or 0), -(r["risk_reward"] or 0)))
        return qualified[:n_out]

    def near_misses(hz: str) -> List[Dict[str, Any]]:
        """High scores held back only by the risk:reward gate — shown so a good
        name blocked by an extended entry is visible rather than silently gone."""
        rows = [package(a, hz) for a in analyzed]
        held = [{**r, "blocked_by": f"R:R {r['risk_reward']} < {min_rr}"}
                for r in rows
                if (r["score"] or 0) >= MIN_ADD_SCORE and (r["risk_reward"] or 0) < min_rr]
        held.sort(key=lambda r: -(r["score"] or 0))
        return held[:8]

    adds = build_list("position")
    swings = build_list("swing")
    held_back = near_misses("position")

    all_rows = [package(a, "position") for a in analyzed]
    all_rows.sort(key=lambda r: -(r["score"] or 0))

    # Every liquid name showing a setup, not just the ones that were enriched.
    board = []
    sec_names = edgar.company_names()
    for r in prescreen:
        snap = snaps.get(r["ticker"])
        if not snap or not snap["active"]:
            continue
        ind = r["indicators"]
        prof = cache.get(f"profile:{r['ticker']}", allow_stale=True) or {}
        board.append({
            "ticker": r["ticker"], "name": prof.get("shortName") or sec_names.get(r["ticker"], ""),
            "sector": prof.get("sector"), "rs": snap["rs"], "setups": snap["active"], "template_met": snap["template"]["met"],
            "template_of": snap["template"]["of"], "price": ind["price"],
            "change_pct": (ind.get("returns") or {}).get("1d"), "month": (ind.get("returns") or {}).get("1m"),
            "from_high": ind.get("pct_from_52w_high"), "rsi": ind.get("rsi"), "atr_pct": ind.get("atr_pct"),
            "sparkline": [b["c"] for b in r["bars"]][-60:],
        })
    board.sort(key=lambda r: -(r["rs"] or 0))
    setup_counts = {k: sum(k in r["setups"] for r in board) for k in setups.SETUPS}

    sector_counts: Dict[str, int] = {}
    for r in all_rows:
        if r.get("sector"):
            sector_counts[r["sector"]] = sector_counts.get(r["sector"], 0) + 1

    result = {
        "kind": "scan",
        "as_of": _now(),
        "elapsed_sec": round(time.time() - started, 1),
        "universe_size": len(tickers),
        "priced": len(hist),
        "passed_liquidity": len(prescreen),
        "prescreened": len(survivors),
        "analyzed": len(analyzed),
        "min_risk_reward": min_rr,
        "min_add_score": MIN_ADD_SCORE,
        "portfolio_adds": adds,
        "swing_trades": swings,
        "held_back": held_back,
        "all_ranked": all_rows,
        "setups_board": board,
        "setup_counts": setup_counts,
        "breadth": breadth,
        "market": {
            "tone": market_tone,
            "feeds_ok": sum(1 for f in feed_results if f.get("ok")),
            "feeds_total": len(feed_results),
            "headlines": [
                {"title": i["title"], "link": i.get("link"), "published": i.get("published")}
                for i in sorted(items, key=lambda x: x.get("published") or "", reverse=True)[:25]
            ],
            "top_mentions": sorted(
                ({"ticker": k, **v} for k, v in mentions.items()),
                key=lambda r: -r["mentions"])[:15],
            "reddit_top": (reddit_raw.get("results") or [])[:15],
            "sector_distribution": sorted(sector_counts.items(), key=lambda kv: -kv[1]),
        },
    }
    progress.update(phase="complete", pct=100,
                    detail=f"{len(adds)} adds, {len(swings)} swings")
    return result


# --------------------------------------------------------------------------
# workflow 2 — portfolio review
# --------------------------------------------------------------------------

def run_portfolio(progress: Progress, holdings: Optional[List[Dict]] = None) -> Dict[str, Any]:
    cfg = load_config()
    holdings = holdings if holdings is not None else (cfg.get("holdings") or [])
    holdings = [h for h in holdings if (h.get("ticker") or "").strip()]
    if not holdings:
        return {"kind": "portfolio", "as_of": _now(), "positions": [],
                "error": "No holdings configured"}

    workers = int((cfg.get("scan") or {}).get("max_workers", 8))
    progress.update(phase="Loading market context", pct=4)
    feed_results = feeds.scan_feeds(tiers=(1, 2), workers=10)
    items = [i for f in feed_results if f.get("ok") for i in f["items"]]
    tickers = [h["ticker"].strip().upper() for h in holdings]
    mentions = feeds.extract_tickers(items, known=set(tickers))
    reddit_raw = sent_src.get_reddit_trending() or {}
    context = {"mentions": mentions,
               "reddit": {r["ticker"]: r for r in (reddit_raw.get("results") or [])}}

    progress.update(phase="Analyzing holdings", pct=12, total=len(holdings))

    def one(h: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        tk = h["ticker"].strip().upper()
        a = analyze_ticker(tk, depth=DEPTH_FULL, context=context)
        if not a.get("ok"):
            return {"ticker": tk, "ok": False, "error": a.get("error"),
                    "shares": h.get("shares"), "cost_basis": h.get("cost_basis")}
        shares = float(h.get("shares") or 0)
        cost = float(h.get("cost_basis") or 0)
        price = a["price"]
        value = shares * price
        invested = shares * cost
        pnl = value - invested if cost else None
        prof = a.get("profile") or {}
        comp = a["scores"]["position"]
        plan = a["plans"]["position"]

        # An open position is judged on more than the standalone score: an
        # already-large gain against a weakening score is a trim, not a hold.
        action = _position_action(comp["score"], pnl, invested, a, plan)
        return {
            "ticker": tk, "ok": True,
            "name": prof.get("shortName") or tk,
            "sector": prof.get("sector"),
            "shares": shares, "cost_basis": cost or None,
            "price": price, "value": round(value, 2),
            "invested": round(invested, 2) if invested else None,
            "pnl": round(pnl, 2) if pnl is not None else None,
            "pnl_pct": round(pnl / invested * 100, 2) if (pnl is not None and invested) else None,
            "score": comp["score"], "rating": comp["rating"],
            "confidence": comp["confidence"], "pillars": comp.get("pillar_scores"),
            "action": action,
            "plan": plan,
            "swing_plan": a["plans"].get("swing"),
            "risk_reward": plan.get("risk_reward"),
            "trend": a["indicators"].get("trend", {}).get("label"),
            "rsi": a["indicators"].get("rsi"),
            "returns": a["indicators"].get("returns"),
            "atr_pct": a["indicators"].get("atr_pct"),
            "catalysts": a.get("catalysts", [])[:4],
            "risks": a.get("risks", [])[:4],
            "analysts": a.get("analysts", {}),
            "earnings": a.get("earnings", {}),
            "insiders": {k: v for k, v in (a.get("insiders") or {}).items() if k != "transactions"},
            "headlines": a.get("headlines", [])[:4],
            "sparkline": [b["c"] for b in market.get_history(tk, "1y", "1d")][-60:],
        }

    positions = _parallel(one, holdings, workers, progress,
                          base_pct=12, span_pct=76, phase="holdings")
    positions = [p for p in positions if p]
    positions.sort(key=lambda p: -(p.get("value") or 0))

    progress.update(phase="Aggregating portfolio", pct=92)
    ok_positions = [p for p in positions if p.get("ok")]
    total_value = sum(p["value"] for p in ok_positions)
    total_invested = sum(p["invested"] or 0 for p in ok_positions)
    total_pnl = sum(p["pnl"] or 0 for p in ok_positions if p.get("pnl") is not None)

    by_sector: Dict[str, float] = {}
    for p in ok_positions:
        by_sector[p.get("sector") or "Unknown"] = by_sector.get(p.get("sector") or "Unknown", 0) + p["value"]

    actions: Dict[str, int] = {}
    for p in ok_positions:
        actions[p["action"]["label"]] = actions.get(p["action"]["label"], 0) + 1

    scores = [p["score"] for p in ok_positions if p.get("score") is not None]
    weighted = (sum(p["score"] * p["value"] for p in ok_positions if p.get("score"))
                / total_value) if total_value else None

    result = {
        "kind": "portfolio",
        "as_of": _now(),
        "positions": positions,
        "summary": {
            "positions": len(ok_positions),
            "total_value": round(total_value, 2),
            "total_invested": round(total_invested, 2) if total_invested else None,
            "total_pnl": round(total_pnl, 2) if total_invested else None,
            "total_pnl_pct": round(total_pnl / total_invested * 100, 2) if total_invested else None,
            "avg_score": round(sum(scores) / len(scores), 1) if scores else None,
            "weighted_score": round(weighted, 1) if weighted else None,
            "actions": actions,
            "by_sector": sorted(
                [{"sector": k, "value": round(v, 2),
                  "weight": round(v / total_value * 100, 1) if total_value else 0}
                 for k, v in by_sector.items()], key=lambda r: -r["value"]),
            "concentration": round(
                max((p["value"] for p in ok_positions), default=0) / total_value * 100, 1)
            if total_value else None,
        },
        "market": {"tone": feeds.score_headlines(items),
                   "feeds_ok": sum(1 for f in feed_results if f.get("ok")),
                   "feeds_total": len(feed_results)},
    }
    progress.update(phase="Measuring portfolio risk", pct=95)
    try:
        names = [p["ticker"] for p in ok_positions]
        long_bars = dict(zip(names, ThreadPoolExecutor(max_workers=workers).map(
            lambda t: market.get_history(t, "10y", "1d"), names)))
        result["risk"] = portfolio_risk.analyze(ok_positions, long_bars, market.get_history("SPY", "10y", "1d"))
    except Exception as exc:  # noqa: BLE001 - the review is still useful without this panel
        result["risk"] = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"[:160]}
    progress.update(phase="complete", pct=100)
    return result


def _position_action(score: Optional[float], pnl: Optional[float],
                     invested: float, analysis: Dict[str, Any],
                     plan: Dict[str, Any]) -> Dict[str, Any]:
    """Buy / Add / Hold / Trim / Sell for an *existing* position."""
    if score is None:
        return {"label": "HOLD", "slug": "hold", "reason": "Insufficient data to re-rate"}
    ind = analysis.get("indicators", {})
    price = analysis.get("price") or 0
    stop = (plan.get("stop") or {}).get("price")
    gain_pct = (pnl / invested * 100) if (pnl is not None and invested) else None
    below_stop = bool(stop and price < stop)
    reasons = []

    if below_stop:
        return {"label": "SELL", "slug": "sell",
                "reason": f"Price {price} is below the {stop} stop level"}
    if score >= 72:
        label, slug = "ADD", "buy"
        reasons.append(f"Composite {score} with {ind.get('trend', {}).get('label', 'constructive trend').lower()}")
    elif score >= 56:
        label, slug = "HOLD", "hold"
        reasons.append(f"Composite {score} — thesis intact, no new capital indicated")
    elif score >= 40:
        label, slug = "HOLD", "hold"
        reasons.append(f"Composite {score} — watch closely, momentum fading")
    elif score >= 30:
        label, slug = "TRIM", "trim"
        reasons.append(f"Composite {score} — reduce exposure")
    else:
        label, slug = "SELL", "sell"
        reasons.append(f"Composite {score} — thesis broken")

    if gain_pct is not None and gain_pct > 40 and score < 60:
        label, slug = "TRIM", "trim"
        reasons.append(f"Up {gain_pct:.0f}% while the score has decayed — take some off")
    if gain_pct is not None and gain_pct < -18 and score < 45:
        label, slug = "SELL", "sell"
        reasons.append(f"Down {gain_pct:.0f}% with a weak score — cut the loss")
    return {"label": label, "slug": slug, "reason": "; ".join(reasons)}


# --------------------------------------------------------------------------
# workflow 3 — deep dive
# --------------------------------------------------------------------------

def run_deep_dive(progress: Progress, tickers: List[str]) -> Dict[str, Any]:
    tickers = [t.strip().upper() for t in tickers if t.strip()][:10]
    if not tickers:
        return {"kind": "deep_dive", "as_of": _now(), "reports": [],
                "error": "No tickers supplied"}

    progress.update(phase="Market context", pct=4, total=len(tickers))
    feed_results = feeds.scan_feeds(tiers=(1, 2), workers=10)
    items = [i for f in feed_results if f.get("ok") for i in f["items"]]
    context = {"mentions": feeds.extract_tickers(items, known=set(tickers)),
               "reddit": {r["ticker"]: r for r in
                          ((sent_src.get_reddit_trending() or {}).get("results") or [])}}

    reports = []
    for i, tk in enumerate(tickers):
        progress.update(phase=f"Deep dive: {tk}", pct=8 + 88 * i / len(tickers),
                        detail=f"{i + 1}/{len(tickers)}", done=i, total=len(tickers))
        try:
            a = analyze_ticker(tk, depth=DEPTH_FULL, context=context)
        except Exception as exc:  # noqa: BLE001
            a = {"ticker": tk, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
        if a.get("ok"):
            a["bars"] = market.get_history(tk, "2y", "1d")
            a["peers"] = _peers(a.get("profile") or {}, tk)
        reports.append(a)
        if progress.cancelled():
            break

    progress.update(phase="complete", pct=100)
    return {"kind": "deep_dive", "as_of": _now(), "tickers": tickers, "reports": reports}


def _peers(profile: Dict[str, Any], ticker: str) -> List[Dict[str, Any]]:
    """Same-sector comparables drawn from the resolved universe, ranked by how
    close their market cap is — a rough but honest peer set without a paid API."""
    sector = profile.get("sector")
    mcap = profile.get("marketCap")
    if not sector or not mcap:
        return []
    key = f"peers:{sector}"
    cached = cache.get(key)
    if cached is None:
        pool = []
        for tk in universe.resolve()[:400]:
            p = cache.get(f"profile:{tk}")
            if p and p.get("sector") == sector and p.get("marketCap"):
                pool.append({"ticker": tk, "name": p.get("shortName"),
                             "market_cap": p["marketCap"], "pe": p.get("trailingPE"),
                             "ps": p.get("priceToSalesTrailing12Months"),
                             "margin": p.get("profitMargins"),
                             "growth": p.get("revenueGrowth")})
        cache.set(key, pool, 43200)
        cached = pool
    peers = [p for p in cached if p["ticker"] != ticker]
    peers.sort(key=lambda p: abs((p["market_cap"] or 0) - mcap))
    return peers[:6]
