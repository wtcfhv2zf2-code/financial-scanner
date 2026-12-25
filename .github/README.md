# Financial Scanner

A US stock scanner that publishes a one-page snapshot after each trading day.

A scheduled job ([daily.yml](workflows/daily.yml)) scans the S&P 500 and Nasdaq-100,
builds a single HTML file and publishes it with GitHub Pages. If too little data comes
back, the job fails and the previous page stays up.

To update the page by hand, open **Actions → Daily snapshot → Run workflow**.

GitHub pauses scheduled jobs in public repositories after 60 days without a commit or
other activity. Re-enable it from the Actions tab.

To build the page on your own computer:

```bash
pip install -r requirements.txt
python -m backend.export_html --fresh --out page.html
```

This is a research tool, not investment advice. Prices come from free sources and may be
late or wrong.
