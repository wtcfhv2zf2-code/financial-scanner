"""SEC EDGAR: CIK resolution, recent filings, Form 4 insider activity, XBRL facts.

EDGAR is keyless and authoritative, which makes it the primary source for
insider trades and a cross-check on Yahoo's fundamentals.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from .. import cache
from ..caller import http_get, provides

TICKER_MAP_URL = "https://www.sec.gov/files/company_tickers.json"


def cik_map() -> Dict[str, str]:
    def produce():
        j = http_get(TICKER_MAP_URL, provider="sec_edgar", timeout=30).json()
        return {v["ticker"].upper(): str(v["cik_str"]).zfill(10) for v in j.values()}
    return cache.get_or_set("edgar:cikmap", 604800, produce) or {}


def company_names() -> Dict[str, str]:
    """Ticker to company name for every SEC registrant, so lists can show a name
    without a profile request per stock."""
    def produce():
        j = http_get(TICKER_MAP_URL, provider="sec_edgar", timeout=30).json()
        return {v["ticker"].upper(): v["title"] for v in j.values()}
    try:
        return cache.get_or_set("edgar:names", 604800, produce) or {}
    except Exception:
        return {}


def cik_for(ticker: str) -> Optional[str]:
    return cik_map().get(ticker.upper())


def submissions(ticker: str) -> Dict[str, Any]:
    cik = cik_for(ticker)
    if not cik:
        raise ValueError(f"no CIK for {ticker}")
    def produce():
        return http_get(f"https://data.sec.gov/submissions/CIK{cik}.json",
                        provider="sec_edgar", timeout=30).json()
    return cache.get_or_set(f"edgar:sub:{ticker}", cache.ttl_for("insiders"), produce) or {}


def recent_filings(ticker: str, forms: tuple = ("8-K", "10-Q", "10-K", "4", "S-1", "13D", "13G"),
                   limit: int = 25) -> List[Dict[str, Any]]:
    try:
        sub = submissions(ticker)
    except Exception:
        return []
    rec = (sub.get("filings") or {}).get("recent") or {}
    cik = cik_for(ticker) or ""
    out = []
    n = len(rec.get("form", []))
    for i in range(n):
        form = rec["form"][i]
        if forms and form not in forms:
            continue
        acc = rec["accessionNumber"][i].replace("-", "")
        out.append({
            "form": form,
            "filed": rec["filingDate"][i],
            "period": rec.get("reportDate", [None] * n)[i],
            "description": rec.get("primaryDocDescription", [""] * n)[i],
            "url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/"
                   f"{rec.get('primaryDocument', [''] * n)[i]}",
        })
        if len(out) >= limit:
            break
    return out


@provides("sec_edgar", "insider_trades")
def edgar_insider_trades(ticker: str, days: int = 120) -> Dict[str, Any]:
    """Form 4 filing cadence. EDGAR gives us filings reliably; the per-transaction
    dollar detail lives in the XML, so we report filer counts and defer values to
    the Yahoo chain when it is available."""
    sub = submissions(ticker)
    rec = (sub.get("filings") or {}).get("recent") or {}
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    cik = cik_for(ticker) or ""
    rows = []
    for i, form in enumerate(rec.get("form", [])):
        if form != "4":
            continue
        filed = rec["filingDate"][i]
        if filed < cutoff:
            break
        acc = rec["accessionNumber"][i].replace("-", "")
        rows.append({
            "filed": filed,
            "url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/"
                   f"{rec.get('primaryDocument', [''] * len(rec['form']))[i]}",
        })
    if not rows:
        raise ValueError("no Form 4 filings in window")
    return {"ticker": ticker, "form4_count": len(rows), "window_days": days,
            "filings": rows[:30], "transactions": [], "source": "sec_edgar"}


def company_facts(ticker: str) -> Dict[str, Any]:
    cik = cik_for(ticker)
    if not cik:
        return {}
    def produce():
        try:
            return http_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json",
                            provider="sec_edgar", timeout=40).json()
        except Exception:
            return {}
    return cache.get_or_set(f"edgar:facts:{ticker}", cache.ttl_for("fundamentals"), produce) or {}


def xbrl_series(ticker: str, concept: str, unit: str = "USD",
                form: str = "10-Q") -> List[Dict[str, Any]]:
    """A single XBRL concept as a clean time series — used to cross-validate
    Yahoo's revenue/net-income against what the company actually filed."""
    facts = company_facts(ticker)
    node = ((facts.get("facts") or {}).get("us-gaap") or {}).get(concept)
    if not node:
        return []
    entries = (node.get("units") or {}).get(unit) or []
    seen, out = set(), []
    for e in entries:
        if form and e.get("form") != form:
            continue
        end = e.get("end")
        if not end or end in seen:
            continue
        seen.add(end)
        out.append({"end": end, "value": e.get("val"), "fy": e.get("fy"), "fp": e.get("fp")})
    return sorted(out, key=lambda r: r["end"])[-16:]


def cross_check_revenue(ticker: str) -> Dict[str, Any]:
    for concept in ("RevenueFromContractWithCustomerExcludingAssessedTax",
                    "Revenues", "SalesRevenueNet"):
        series = xbrl_series(ticker, concept, form="10-Q")
        if len(series) >= 4:
            return {"concept": concept, "series": series}
    return {}
