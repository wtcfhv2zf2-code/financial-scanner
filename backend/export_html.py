"""Write the scanner as one self-contained HTML file.

    python -m backend.export_html                 # latest saved scan
    python -m backend.export_html --fresh         # run a new scan first
    python -m backend.export_html --out page.html --tickers TSM,NVDA

The file is a snapshot. A web page cannot do the scanning itself: none of the
data sources send the CORS header that would let another site's page read them,
so the Python engine gathers everything here and the page only displays it.

Holdings, the watchlist, API keys and the settings page are never included.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from fastapi.encoders import jsonable_encoder

from . import app as web
from . import workflows
from .config import load_config

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"

# Answers the app's own API calls from the embedded data, so the page needs no
# changes to its code to run without a server.
SHIM = """
const SNAP = (async () => {
  const raw = Uint8Array.from(atob(document.getElementById('snapshot').textContent), c => c.charCodeAt(0));
  const text = await new Response(new Blob([raw]).stream().pipeThrough(new DecompressionStream('gzip'))).text();
  return JSON.parse(text);
})();
const reply = (body, status = 200) => new Response(
  status === 204 ? null : typeof body === 'string' ? body : JSON.stringify(body), { status });
window.fetch = async (url, options = {}) => {
  const snap = await SNAP;
  if (options.method === 'POST') return reply('This page is a snapshot, so it cannot run anything new.', 405);
  const [path, query = ''] = String(url).split('?');
  const ticker = path.match(/^\\/api\\/ticker\\/([^/]+)$/);
  if (ticker) {
    const hit = snap.tickers[decodeURIComponent(ticker[1]).toUpperCase()];
    return hit ? reply(hit) : reply(`This snapshot has full details for ${Object.keys(snap.tickers).length} stocks, and this is not one of them.`, 404);
  }
  if (path === '/api/search') {
    const q = (new URLSearchParams(query).get('q') || '').toUpperCase();
    return reply(Object.keys(snap.tickers).filter(t => t.startsWith(q)).slice(0, 12)
      .map(t => ({ ticker: t, name: snap.tickers[t].profile?.shortName || '' })));
  }
  return path in snap.api ? reply(snap.api[path]) : reply('', 204);
};
"""

HIDE = """
[data-view="portfolio"], [data-view="deepdive"], [data-view="settings"],
#runScan, #refreshMarket, #drawerDeepDive, #brandSub { display: none !important; }
.snapshot-bar { padding: 7px 18px; font-size: 12px; color: var(--text-dim);
  background: var(--bg-elev); border-bottom: 1px solid var(--border); }
"""


def _module(name: str, src: str) -> str:
    """Turn one ES module into a function that returns its exports, so several
    can share a single inline script without their private names colliding."""
    names = re.findall(r"^export (?:async )?(?:function|const|class) (\w+)", src, re.M)
    src = re.sub(r"^export ", "", src, flags=re.M)
    src = re.sub(r"^import (\{.*?\}) from '\./(\w+)\.js';",
                 lambda m: f"const {m.group(1)} = MOD_{m.group(2)};", src, flags=re.M | re.S)
    return f"const MOD_{name} = (() => {{\n{src}\nreturn {{ {', '.join(names)} }};\n}})();\n"


def _private_values() -> List[str]:
    """Strings that must never reach a file someone might publish."""
    cfg = load_config()
    values = [str(v) for v in (cfg.get("api_keys") or {}).values() if v]
    values += [cfg.get("sec_contact_email") or "", str(Path.home())]
    return [v for v in values if len(v) >= 6]


def _check(scan: Dict[str, Any], tickers: Dict[str, Any]) -> None:
    """Refuse to replace a good public page with a thin one."""
    rows = scan.get("all_ranked") or []
    cover = sorted(r.get("coverage") or 0 for r in rows)
    median = cover[len(cover) // 2] if cover else 0
    found = f"{scan.get('priced')} priced, {len(tickers)} with details, {median:.0%} typical data coverage"
    print(f"Data check: {found}")
    if (scan.get("priced") or 0) < 400 or len(tickers) < 30 or median < 0.7:
        raise SystemExit("Stopped: too little data came back to publish "
                         "(needs 400 priced, 30 with details, 70% coverage).")


def build(scan: Dict[str, Any], extra: List[str], workers: int = 6, strict: bool = False) -> str:
    wanted = list(dict.fromkeys([r["ticker"] for r in scan.get("all_ranked") or []] + extra))

    def report(tk: str):
        try:
            return tk, web.ticker_report(tk, depth="full")
        except Exception as exc:  # noqa: BLE001 - one bad ticker must not stop the export
            print(f"  skipped {tk}: {exc}", file=sys.stderr)
            return tk, None

    with ThreadPoolExecutor(max_workers=workers) as ex:
        tickers = {tk: rep for tk, rep in ex.map(report, wanted) if rep}
    if strict:
        _check(scan, tickers)
    market = {k: v for k, v in web.market_overview().items() if k != "usage"}
    health = web.health()                 # its data-folder path stays behind
    health = {"providers_available": health["providers_available"],
              "providers_total": health["providers_total"], "cache": {"live": len(tickers)}}
    made = datetime.now().astimezone()
    data = {
        "tickers": tickers,
        "api": {
            "/api/health": health, "/api/market": market, "/api/evidence": web.evidence(),
            "/api/latest/scan": scan, "/api/config": {"holdings": [], "watchlist": []},
        },
    }
    text = json.dumps(jsonable_encoder(data), allow_nan=False, separators=(",", ":"))
    if any(v in text for v in _private_values()):
        raise SystemExit("Stopped: the snapshot contained an API key, email or home-folder path.")

    html = (FRONTEND / "index.html").read_text()
    css = (FRONTEND / "assets/styles.css").read_text()
    vendor = (FRONTEND / "assets/vendor/lightweight-charts.js").read_text()
    code = "".join(_module(n, (FRONTEND / f"assets/{n}.js").read_text()) for n in ("charts", "insight", "app"))
    blob = base64.b64encode(gzip.compress(text.encode("utf-8"), 9)).decode("ascii")
    zone = f"{made:%z}"
    stamp = f"{made:%d %b %Y, %H:%M} (UTC{zone[:3]}:{zone[3:]})"
    swaps = [
        ('<link rel="stylesheet" href="/assets/styles.css">', f"<style>{css}\n{HIDE}</style>"),
        ('<script src="/assets/vendor/lightweight-charts.js"></script>', f"<script>{vendor}</script>"),
        ('</header>', f'</header>\n<div class="snapshot-bar">Snapshot from {stamp}. '
                                    'Prices and scores do not update. Not investment advice.</div>'),
        ('<script type="module" src="/assets/app.js"></script>',
         f'<script id="snapshot" type="application/octet-stream">{blob}</script>\n'
         f'<script type="module">{SHIM}{code}</script>'),
    ]
    for old, new in swaps:
        if html.count(old) != 1:
            raise SystemExit(f"index.html has changed; expected exactly one: {old[:60]}")
        html = html.replace(old, new)
    return html


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "scanner-snapshot.html"))
    ap.add_argument("--fresh", action="store_true", help="run a new scan first")
    ap.add_argument("--tickers", default="", help="extra tickers to include, comma separated")
    ap.add_argument("--strict", action="store_true", help="fail if too little data came back")
    args = ap.parse_args()

    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)

    scan = None if args.fresh else web.latest("scan")
    if not isinstance(scan, dict) or not scan.get("setups_board"):
        print("Running a scan…")
        scan = workflows.run_scan(_Quiet())
    print("Collecting full details for each stock…")
    page = build(scan, [t.strip().upper() for t in args.tickers.split(",") if t.strip()],
                 strict=args.strict)
    out.write_text(page, encoding="utf-8")
    print(f"Wrote {out} ({out.stat().st_size / 1e6:.1f} MB)")


class _Quiet:
    """Stands in for the job progress object when there is no UI watching."""
    def update(self, **_: Any) -> None: ...
    def cancelled(self) -> bool: return False


if __name__ == "__main__":
    main()
