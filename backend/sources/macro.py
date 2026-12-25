"""Market-wide sentiment and valuation gauges.

Three independent readings that describe the market rather than any one name:

* **CNN Fear & Greed** — a 0-100 composite of seven sub-indicators, updated
  through the session. Contrarian by construction: extremes mark turning points.
* **AAII Bull/Bear** — the weekly retail investor survey. The bull-bear spread
  is the number worth watching, not the raw bull percentage.
* **Shiller PE (CAPE)** — inflation-adjusted price over ten-year average
  earnings. Useless for timing, but it frames how much you are paying for the
  index relative to 145 years of history.

All three are keyless scrapes of public pages, so each is wrapped in its own
try/except and returns ``ok: False`` rather than taking the Market tab down.
"""
from __future__ import annotations

import csv
import io
import math
import re
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

from .. import cache
from ..caller import http_get

# CNN's dataviz host returns HTTP 418 to anything that does not look like a
# browser tab on their own site, so the Referer/Origin pair is mandatory.
CNN_URL = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
CNN_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://edition.cnn.com/",
    "Origin": "https://edition.cnn.com",
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "cross-site",
}
MULTPL_URL = "https://www.multpl.com/shiller-pe"
MULTPL_TABLE_URL = "https://www.multpl.com/shiller-pe/table/by-month"
AAII_URL = "https://www.aaii.com/sentimentsurvey/sent_results"

TTL_FEAR_GREED = 1800     # refreshes through the session
TTL_SHILLER = 21600       # daily print
TTL_AAII = 21600          # weekly survey, published Thursdays


def _f(x, nd: int = 2) -> Optional[float]:
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(v) or math.isinf(v)) else round(v, nd)


def _cached(key: str, ttl: int, produce) -> Dict[str, Any]:
    """Cache successes for the full TTL and failures for two minutes.

    `get_or_set` keeps any non-empty value, so an {"ok": False} from one dropped
    connection used to blank a gauge for up to six hours. When a refresh fails
    the last good reading is served instead, marked stale.
    """
    hit = cache.get(key)
    if hit is not None:
        return hit
    fresh = produce()
    if fresh.get("ok"):
        cache.set(key, fresh, ttl)
        cache.set(f"{key}:good", fresh, 30 * 86400)
        return fresh
    last = cache.get(f"{key}:good", allow_stale=True) or cache.get(key, allow_stale=True) or {}
    out = {**last, "stale": True} if last.get("ok") else fresh
    cache.set(key, out, 120)
    return out


def _band(score: Optional[float]) -> str:
    """CNN's own five-band labelling, applied consistently to any 0-100 gauge."""
    if score is None:
        return "unknown"
    if score < 25:
        return "extreme fear"
    if score < 45:
        return "fear"
    if score <= 55:
        return "neutral"
    if score <= 75:
        return "greed"
    return "extreme greed"


# --------------------------------------------------------------------------
# CNN Fear & Greed
# --------------------------------------------------------------------------

COMPONENT_LABELS = [
    ("market_momentum_sp500", "Market momentum", "S&P 500 vs its 125-day average"),
    ("stock_price_strength", "Price strength", "52-week highs vs lows on the NYSE"),
    ("stock_price_breadth", "Price breadth", "McClellan volume summation"),
    ("put_call_options", "Put/call ratio", "5-day average of options volume"),
    ("market_volatility_vix", "Volatility", "VIX vs its 50-day average"),
    ("junk_bond_demand", "Junk bond demand", "High-yield vs investment-grade spread"),
    ("safe_haven_demand", "Safe haven demand", "Stock returns vs Treasury returns"),
]


def get_fear_greed() -> Dict[str, Any]:
    def produce() -> Dict[str, Any]:
        try:
            j = http_get(CNN_URL, provider="rss", timeout=25, headers=CNN_HEADERS).json()
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:160]}

        main = j.get("fear_and_greed") or {}
        score = _f(main.get("score"), 1)
        if score is None:
            return {"ok": False, "error": "no score in CNN payload"}

        hist_raw = ((j.get("fear_and_greed_historical") or {}).get("data")) or []
        history = [{"t": int(p["x"] / 1000), "v": _f(p["y"], 1)}
                   for p in hist_raw[-120:] if p.get("y") is not None]

        components = []
        for key, label, detail in COMPONENT_LABELS:
            node = j.get(key) or {}
            s = _f(node.get("score"), 1)
            if s is None:
                continue
            components.append({
                "key": key, "label": label, "detail": detail,
                "score": s, "rating": node.get("rating") or _band(s),
            })

        return {
            "ok": True,
            "score": score,
            "rating": main.get("rating") or _band(score),
            "as_of": main.get("timestamp"),
            "previous": {
                "close": _f(main.get("previous_close"), 1),
                "week": _f(main.get("previous_1_week"), 1),
                "month": _f(main.get("previous_1_month"), 1),
                "year": _f(main.get("previous_1_year"), 1),
            },
            "components": components,
            "history": history,
            "source": "CNN Business",
            "source_url": "https://edition.cnn.com/markets/fear-and-greed",
        }
    return _cached("macro:fear_greed", TTL_FEAR_GREED, produce)


# --------------------------------------------------------------------------
# Shiller PE (CAPE)
# --------------------------------------------------------------------------

# multpl renders the value as "<td> &#x2002; 40.98 </td>" — the en-space entity
# sits between the tag and the number, so it cannot be matched greedily.
CAPE_ROW = re.compile(
    r"<tr[^>]*>\s*<td[^>]*>\s*([A-Z][a-z]{2}\s+\d{1,2},\s*\d{4})\s*</td>\s*"
    r"<td[^>]*>[\s &#x;a-z0-9]*?([0-9]+\.[0-9]+)\s*</td>",
    re.I,
)
CAPE_CURRENT = re.compile(r"Current Shiller PE Ratio[^0-9\-]*([0-9]+\.[0-9]+)", re.I)
CAPE_CHANGE = re.compile(
    r'class="(neg|pos)"[^>]*>\s*([+-]?[0-9.]+)\s*\(([+-]?[0-9.]+)%\)', re.I)


def get_shiller_pe() -> Dict[str, Any]:
    def produce() -> Dict[str, Any]:
        try:
            page = http_get(MULTPL_URL, provider="rss", timeout=25).text
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:160]}

        m = CAPE_CURRENT.search(page)
        if not m:
            return {"ok": False, "error": "could not read current CAPE from multpl"}
        current = _f(m.group(1))

        change = change_pct = None
        cm = CAPE_CHANGE.search(page)
        if cm:
            change, change_pct = _f(cm.group(2)), _f(cm.group(3))

        history: List[Dict[str, Any]] = []
        percentile = median = lo = hi = None
        sample_size = 0
        span_from = span_to = None
        try:
            table = http_get(MULTPL_TABLE_URL, provider="rss", timeout=30).text
            rows = CAPE_ROW.findall(table)
            series = [(d, float(v)) for d, v in rows]
            if series:
                values = [v for _, v in series]
                # Percentile, median and range come from the *entire* series
                # (monthly back to 1871); `history` is only the charting window.
                sample_size = len(values)
                span_from, span_to = series[-1][0], series[0][0]
                percentile = round(sum(1 for v in values if v < current) / sample_size * 100, 1)
                median, lo, hi = _f(statistics.median(values)), _f(min(values)), _f(max(values))
                history = [{"d": d, "v": _f(v)} for d, v in reversed(series[:360])]
        except Exception:
            pass   # the headline number is still useful without the history

        return {
            "ok": True,
            "value": current,
            "change": change,
            "change_pct": change_pct,
            "percentile": percentile,
            "median": median, "min": lo, "max": hi,
            "history": history,
            "history_points": len(history),
            "sample_size": sample_size,
            "span": {"from": span_from, "to": span_to},
            "band": _cape_band(current, percentile),
            "source": "multpl.com (Robert Shiller data)",
            "source_url": "https://www.multpl.com/shiller-pe",
        }
    return _cached("macro:shiller_pe", TTL_SHILLER, produce)


def _cape_band(value: Optional[float], percentile: Optional[float]) -> str:
    if value is None:
        return "unknown"
    if percentile is not None:
        if percentile >= 95:
            return "extremely expensive"
        if percentile >= 80:
            return "expensive"
        if percentile >= 55:
            return "above average"
        if percentile >= 30:
            return "around average"
        return "cheap"
    return "unknown"


# --------------------------------------------------------------------------
# AAII bull/bear survey
# --------------------------------------------------------------------------

AAII_ROW = re.compile(
    r"([A-Z][a-z]{2}\s+\d{1,2})\s+([0-9.]+)%\s+([0-9.]+)%\s+([0-9.]+)%")

# AAII's own long-run averages, published with the survey. Used to say whether
# this week's reading is unusual rather than just reporting the raw number.
AAII_AVG = {"bullish": 37.5, "neutral": 31.5, "bearish": 31.0, "spread": 6.5}


def get_aaii_sentiment() -> Dict[str, Any]:
    def produce() -> Dict[str, Any]:
        try:
            page = http_get(AAII_URL, provider="rss", timeout=25).text
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:160]}

        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page))
        rows = AAII_ROW.findall(text)
        if not rows:
            return {"ok": False, "error": "could not read the AAII survey table"}

        weeks = [{"date": d, "bullish": _f(b, 1), "neutral": _f(n, 1), "bearish": _f(br, 1),
                  "spread": _f(float(b) - float(br), 1)}
                 for d, b, n, br in rows]
        latest = weeks[0]
        spreads = [w["spread"] for w in weeks if w["spread"] is not None]

        return {
            "ok": True,
            "date": latest["date"],
            "bullish": latest["bullish"],
            "neutral": latest["neutral"],
            "bearish": latest["bearish"],
            "spread": latest["spread"],
            "vs_average": {
                "bullish": _f((latest["bullish"] or 0) - AAII_AVG["bullish"], 1),
                "bearish": _f((latest["bearish"] or 0) - AAII_AVG["bearish"], 1),
                "spread": _f((latest["spread"] or 0) - AAII_AVG["spread"], 1),
            },
            "averages": AAII_AVG,
            "history": list(reversed(weeks)),      # oldest first for charting
            "weeks": len(weeks),
            "spread_range": {"min": _f(min(spreads), 1) if spreads else None,
                             "max": _f(max(spreads), 1) if spreads else None},
            "signal": _aaii_signal(latest["spread"]),
            "source": "AAII Sentiment Survey",
            "source_url": "https://www.aaii.com/sentimentsurvey",
        }
    return _cached("macro:aaii", TTL_AAII, produce)


def _aaii_signal(spread: Optional[float]) -> Dict[str, str]:
    """AAII is read contrarian — crowded bearishness has historically preceded
    better forward returns than crowded bullishness."""
    if spread is None:
        return {"label": "unknown", "tone": "flat", "note": ""}
    if spread <= -20:
        return {"label": "Extreme bearishness", "tone": "up",
                "note": "Crowded bearish readings have historically been a contrarian positive."}
    if spread <= -10:
        return {"label": "Bearish", "tone": "up",
                "note": "Retail sentiment is washed out relative to the long-run average."}
    if spread >= 20:
        return {"label": "Extreme bullishness", "tone": "down",
                "note": "Crowded bullish readings have historically preceded weaker returns."}
    if spread >= 10:
        return {"label": "Bullish", "tone": "down",
                "note": "Retail optimism is running above the long-run average."}
    return {"label": "Balanced", "tone": "flat",
            "note": "Spread is near its long-run average — no contrarian signal."}


# --------------------------------------------------------------------------
# rates and the economy (FRED, keyless CSV)
# --------------------------------------------------------------------------

FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={}&cosd={}"
# FRED stalls on browser User-Agents and, from cloud servers, drops unknown ones.
# It answers the honest default of the library making the request.
FRED_HEADERS = {"User-Agent": requests.utils.default_user_agent(), "Accept": "text/csv"}
TREASURY_URL = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                "daily-treasury-rates.csv/{0}/all?type=daily_treasury_yield_curve"
                "&field_tdr_date_value={0}&_format=csv")
FRED_SERIES = ("DFEDTARL", "DFEDTARU", "DGS10", "DGS2", "CPIAUCSL", "UNRATE", "PAYEMS")
TTL_RATES = 10800


def _fred(series: str) -> List[List[Any]]:
    since = f"{datetime.now(timezone.utc).year - 3}-01-01"
    text = http_get(FRED_URL.format(series, since), provider="rss", timeout=20, headers=FRED_HEADERS).text
    rows = []
    for line in text.splitlines()[1:]:
        d, _, v = line.partition(",")
        try:
            rows.append([d, float(v)])
        except ValueError:            # holidays are published as "."
            continue
    return rows


def _treasury() -> Dict[str, List[List[Any]]]:
    """2- and 10-year yields from the Treasury itself, for when FRED is down."""
    out: Dict[str, List[List[Any]]] = {"DGS10": [], "DGS2": []}
    this_year = datetime.now(timezone.utc).year
    for year in (this_year - 1, this_year):
        text = http_get(TREASURY_URL.format(year), provider="rss", timeout=20, headers=FRED_HEADERS).text
        for row in reversed(list(csv.DictReader(io.StringIO(text)))):      # newest first in the file
            m, d, y = row["Date"].split("/")
            for sid, col in (("DGS10", "10 Yr"), ("DGS2", "2 Yr")):
                if row.get(col):
                    out[sid].append([f"{y}-{m}-{d}", float(row[col])])
    return out


def get_rates() -> Dict[str, Any]:
    """Policy rate, Treasury yields, inflation and jobs. Missing series stay missing."""
    def produce() -> Dict[str, Any]:
        def safe(k: str):
            for attempt in range(2):
                try:
                    return _fred(k)
                except Exception:
                    time.sleep(1.5 * (1 - attempt))
            return []
        with ThreadPoolExecutor(max_workers=4) as ex:
            d = dict(zip(FRED_SERIES, ex.map(safe, FRED_SERIES)))
        out: Dict[str, Any] = {"source": "FRED, Federal Reserve Bank of St. Louis",
                               "source_url": "https://fred.stlouisfed.org", "via": "FRED"}
        if not d["DGS10"] or not d["DGS2"]:
            try:
                d.update(_treasury())
                out["via"] = "US Treasury" if not d["CPIAUCSL"] else "FRED, US Treasury"
            except Exception:
                pass
        if d["DFEDTARL"] and d["DFEDTARU"]:
            hi = d["DFEDTARU"]
            before = next((v for _, v in reversed(hi) if v != hi[-1][1]), None)
            out["fed"] = {"low": d["DFEDTARL"][-1][1], "high": hi[-1][1], "date": hi[-1][0],
                          "last_move": round(hi[-1][1] - before, 2) if before is not None else None}
        for key, sid in (("ten_year", "DGS10"), ("two_year", "DGS2")):
            if d[sid]:
                out[key] = {"value": d[sid][-1][1], "date": d[sid][-1][0],
                            "history": [v for _, v in d[sid][-250:]]}
        two = dict(map(tuple, d["DGS2"]))
        curve = [round((v - two[k]) * 100) for k, v in d["DGS10"] if k in two]
        if curve:
            out["curve"] = {"bps": curve[-1], "history": curve[-500:], "inverted": curve[-1] < 0}
        cpi = dict(map(tuple, d["CPIAUCSL"]))
        yoy = []
        for k, v in d["CPIAUCSL"]:       # match on date: a skipped release must not shift the base
            base = cpi.get(f"{int(k[:4]) - 1}{k[4:]}")
            if base:
                yoy.append([k, round((v / base - 1) * 100, 1)])
        if yoy:
            out["cpi"] = {"value": yoy[-1][1], "date": yoy[-1][0], "history": [v for _, v in yoy]}
        if d["UNRATE"]:
            out["unemployment"] = {"value": d["UNRATE"][-1][1], "date": d["UNRATE"][-1][0],
                                   "history": [v for _, v in d["UNRATE"][-24:]]}
        if len(d["PAYEMS"]) > 1:
            jobs = [round(b[1] - a[1]) for a, b in zip(d["PAYEMS"], d["PAYEMS"][1:])]
            out["payrolls"] = {"value": jobs[-1], "date": d["PAYEMS"][-1][0], "history": jobs[-24:]}
        out["ok"] = "ten_year" in out
        if not out["ok"]:
            out["error"] = "FRED did not return the 10-year yield"
        return out
    return _cached("macro:rates", TTL_RATES, produce)


def ten_year_yield() -> Optional[float]:
    return (get_rates().get("ten_year") or {}).get("value")


def regime(closes: Dict[str, List[float]], vix: Optional[float],
           breadth: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A checklist, not a score.

    The pack blended these into one 0-100 number with hand-picked weights. The
    count of conditions says the same thing and can be checked by eye.
    """
    def above(sym: str, n: int) -> Optional[bool]:
        c = closes.get(sym) or []
        return c[-1] > sum(c[-n:]) / n if len(c) >= n else None
    checks = [
        ("S&P 500 above its 200-day average", above("SPY", 200)),
        ("S&P 500 above its 50-day average", above("SPY", 50)),
        ("Nasdaq 100 above its 50-day average", above("QQQ", 50)),
        ("Small caps above their 50-day average", above("IWM", 50)),
        ("VIX below 20", vix < 20 if vix is not None else None),
    ]
    if breadth and breadth.get("above_200") is not None:
        checks.append(("Over half of scanned stocks above their 200-day", breadth["above_200"] > 50))
    known = [ok for _, ok in checks if ok is not None]
    n = sum(known)
    label = "Not enough data" if len(known) < 4 else "Supportive" if n >= len(known) - 1 else \
        "Defensive" if n <= 1 else "Mixed"
    return {"checks": [{"label": a, "ok": b} for a, b in checks], "met": n, "of": len(known),
            "label": label, "vix": vix}


# --------------------------------------------------------------------------

def market_gauges() -> Dict[str, Any]:
    """All gauges plus rates, fetched in parallel. Never raises."""
    jobs = {"fear_greed": get_fear_greed, "shiller_pe": get_shiller_pe, "aaii": get_aaii_sentiment,
            "rates": get_rates}
    out: Dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        futures = {k: ex.submit(fn) for k, fn in jobs.items()}
        for k, fut in futures.items():
            try:
                out[k] = fut.result(timeout=45)
            except Exception as exc:
                out[k] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:160]}
    out["fetched_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return out
