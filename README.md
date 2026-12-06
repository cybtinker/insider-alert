# Insider Alert

A daily web app of SEC insider trades (Form 4) and 5% ownership filings (Schedule 13D/13G), for every symbol. It works on desktop and can be added to an iPhone or Android home screen.

## How it works

- `collector.py` downloads each business day's EDGAR form index, then fetches and parses every Form 4 and 13D/13G into `insider.db` (SQLite). It stays under the SEC's 10 requests per second limit.
- `congress.py` downloads the House Clerk's yearly disclosure index and parses each e-filed Periodic Transaction Report (PDF) into `congress_trades`. Scanned paper filings are kept as links. The Senate's eFD site refuses cloud servers, so `senate.py` runs on a home PC instead.
- `senate.py` (run daily on your own computer by `setup-senate.ps1`) accepts the Senate eFD terms for personal use, downloads new PTRs, saves `data/senate.json` and pushes it. That push rebuilds the site.
- `committees.py` loads each member's committee seats (from the public congress-legislators dataset), committee hearings and markups with the bills they took up (from the Congress.gov API), and the SEC industry code of every ticker members traded.
- `oge.py` reads the executive branch's stock trades from the U.S. Office of Government Ethics. OGE's public JSON API lists every report it holds; for the President, the Vice President and many Senate-confirmed officials the OGE Form 278-T (trades) and 278e (annual holdings) are public PDFs, which it parses and matches to tickers by company name. Everyone else's reports, including most White House staff, are released only to a person who signs an OGE Form 201 request, so they are listed on the page as request-only rather than fetched. The President's reports are scanned paper, so those rows are read by OCR and marked.
- The **Officials** tab (formerly the Congress and Buys & sells tabs; old `#congress` and `#trades` links still open it) puts Congress and the Administration on one page, with member and official search and follow, committee timing, who members trade alongside and late filers, plus: most bought and most sold tickers (by number of different people), executive officials with their listed holdings, and every trade, with CSV/PDF export.
- `report.py` ranks the trades (open-market buys, CEO/CFO buys, several insiders buying together, sales over $10M) and builds `site/`: `index.html`, `data.json`, and the install files. It also adds three things competitors don't combine: cross-signals (a ticker where insiders, 13D filers and members of Congress moved the same way in 30 days), committee timing flags (a member traded within 30 days before, or 7 after, a meeting of their own committee that oversees the company's industry), and late-filing flags (trades disclosed more than 45 days after they were made).
- The **Network** tab (`network.json`, built by `build_network` in `report.py`) draws members of Congress, company insiders, 13D funds and the companies they traded as an interactive graph. A dashed line joins a member and an insider who traded the same stock in the same direction within 30 days; a dotted line marks a company the member's committee oversees. Solid blue lines are campaign contributions from an insider to a member, which `fec.py` finds in FEC Schedule A records (name and employer must both match). The Congress tab uses the same data to show who each member traded alongside. It shows overlap in public filings, not personal ties.
- The **Rules** tab (`rules.json`, built by `rules.py`) measures how the 11 SPDR sector funds moved versus SPY after significant federal rules (Federal Register API, no key), matched to the sectors each agency regulates: next day, 5 and 20 trading days, compared with what each fund normally does. It is the first step toward the event-graph model for sector moves. Prices come from Yahoo Finance with Stooq as a fallback.
- The top of the Rules tab asks whether rules and bills predict industry moves. `policy.py` labels each rule and bill **Stimulus** (funding, approvals, tax credits, relief, deregulation), **Restrictive** (bans, limits, requirements, penalties, taxes, tariffs), **Mixed** or **Unclear** from transparent word lists, tags the industries it names (32 industries, each measured with its own fund: KBE, XOP, SMH, ...), and flips the direction for the side that benefits (vehicle emission limits restrict automakers and help clean energy). `bills.py` collects bills that were reported, passed a chamber, became law or were vetoed (Congress.gov API, with CRS subjects and summaries, `CONGRESS_API_KEY`), a capped number of requests per run. `predict.py` tests every pattern (direction, stage, industry and their combinations) against the same events moved to 300 random dates, finds patterns on the first two thirds of the history and re-checks them on the last third, and corrects for testing many patterns at once. Only patterns that held up feed the **Early warnings now** cards, which flag recent rules and bills whose pattern historically came with more big moves than the normal 5%.
- `.github/workflows/daily.yml` runs both on GitHub Actions on weekday nights and mornings, and publishes `site/` to GitHub Pages. The database is kept between runs in the Actions cache. If the cache is lost, the next run downloads the recent days again.

## One-time setup

1. Settings → Pages → Source: **GitHub Actions**.
2. Settings → Secrets and variables → Actions → Secrets → New repository secret (a secret, so it stays out of the public run logs):
   `SEC_USER_AGENT` = `InsiderAlert your-email@example.com` (the SEC requires a contact email).
   `FEC_API_KEY` = a free key from https://api.data.gov/signup/ (for campaign donations from insiders to members; without it the Network tab shows trades only).
   `CONGRESS_API_KEY` = a free key from https://api.congress.gov/sign-up/ (for committee meeting dates; without it the report only shows industry overlap).
3. Actions → Daily insider report → Run workflow (the first run backfills about two weeks; run it once with days = 95 to fill three months).

## Run locally

```
SEC_USER_AGENT="InsiderAlert you@example.com" python collector.py --days 14
python report.py
python -m http.server -d site 8000
```
