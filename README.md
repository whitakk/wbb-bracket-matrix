# wbb-bracket-matrix

Women's college basketball "bracket matrix" aggregator. This project scrapes public bracketology pages, normalizes team names, builds a merged seed matrix, renders a static web page, and stores timestamped snapshots.

## 2026–27 season
The active season, tournament year (`2027`), minimum source update date, field size (`76`),
and opening-round allocation (`12` automatic qualifiers and `12` at-large teams) are set in
`config/settings.json`. Latest outputs and manual Athletic captures are scoped to the season;
historical snapshots and 2025–26 latest files are retained.

Sources with missing/old dates or incomplete fields are marked `unavailable` and excluded.
Unavailable sources do not reduce bracket inclusion percentages. NCAA NET/WAB pages are
checked against their “Through Games” dates before being used. Auto-bid winners remain empty
until a verified 2027 article is set in `analytics_ncaa_auto_bids_url`; last year's winners
must not be reused. Bart rankings and conference mappings use the explicit 2027 CSV.

See [the provider audit](docs/season-2026-27-audit.md) for live results and remaining dependencies.
At rollover, update settings, source article URLs/manual capture paths, and refresh conferences.

## Live Site
<https://whitakk.github.io/wbb-bracket-matrix/>

## Sources
- Her Hoop Stats: <https://herhoopstats.com/bracketology/>
- ESPN: <https://www.espn.com/espn/feature/story/_/id/30423107/ncaa-women-bracketology-2027-women-college-basketball-projections>
- College Sports Madness: <https://www.collegesportsmadness.com/womens-basketball/bracketology>
- The IX: <https://www.theixsports.com/category/the-ix-basketball-newsroom/ncaa-basketball/bracketology/>
- CBS Sports: <https://www.cbssports.com/womens-college-basketball/>
- USA Today: <https://www.usatoday.com/sports/ncaaw/ncaa-womens-basketball-tournament/>
- The Athletic: <https://www.nytimes.com/athletic/tag/bracketcentral/>

## Requirements
- Python 3.11
- Dependencies in `requirements.txt`
- Tesseract OCR on the system PATH for image-only IX articles
- Optional: `OPENAI_API_KEY` to use OpenAI vision extraction for image-only IX articles
- Optional: `OPENAI_MODEL` (defaults to `gpt-4.1`, then falls back to `gpt-4o` and `gpt-4o-mini`)

## Install
```bash
python -m pip install --upgrade pip
pip install -r requirements.txt
pip install -e .
python -m playwright install chromium
```

To enable OpenAI extraction for The IX, copy `.env.example` to `.env` and set `OPENAI_API_KEY`.

For The IX, the scraper reads the embedded bracket PDF directly with `pypdf`.
It uses the outer columns for the four regions and the opening-round key for both
teams in each split slot. It checks for 76 distinct teams and 12 opening-round
games with matching seeds. The article supplies the first and next four out.
This path requires neither OCR nor an API key. A malformed bracket PDF fails
validation instead of sending unrelated article photos to image extraction.

If Chromium install permissions are restricted, set a local browser path first:
```bash
export PLAYWRIGHT_BROWSERS_PATH=./data/playwright-browsers
# PowerShell: $env:PLAYWRIGHT_BROWSERS_PATH = "./data/playwright-browsers"
python -m playwright install chromium
```

## CLI
```bash
python -m bracket_matrix scrape
python -m bracket_matrix build
python -m bracket_matrix publish
python -m bracket_matrix run-all
python -m bracket_matrix refresh-conferences --season 2027
python -m bracket_matrix auth-login --source the_athletic
python -m bracket_matrix check-athletic-update --notify-email you@example.com
```

Optional flags:
```bash
python -m bracket_matrix scrape --disable-playwright-fallback
python -m bracket_matrix run-all --disable-playwright-fallback --retention-days 365
```

The Athletic authentication (optional, for subscriber-only pages):
```bash
# 1) Run interactive browser login once (saves to data/the_athletic_storage_state.json by default).
# Optional: use local Chrome instead of bundled Chromium.
# export BRACKET_MATRIX_PLAYWRIGHT_CHANNEL=chrome
python -m bracket_matrix auth-login --source the_athletic

# 2) Reuse that state in scrapes.
export BRACKET_MATRIX_PLAYWRIGHT_STORAGE_STATE=data/the_athletic_storage_state.json

# Optional: run Playwright in headed mode for tougher anti-bot pages.
# export BRACKET_MATRIX_PLAYWRIGHT_HEADLESS=false
python -m bracket_matrix scrape
```

The Athletic update alert check (no full scrape required):
```bash
# Compare tag-page latest URL against your manual in-use URL file.
python -m bracket_matrix check-athletic-update

# Notify when manual in-use URL is behind latest URL.
python -m bracket_matrix check-athletic-update --notify-email you@example.com

# Optional: fetch tag page with Playwright instead of requests.
python -m bracket_matrix check-athletic-update --use-playwright
```

Manual Athletic HTML fallback for blocked scraping:
```bash
# Save latest article page HTML here:
data/manual/2026-27/the_athletic_latest.html
```

The pipeline derives the article URL from saved HTML (via `<meta property="og:url">`
or canonical link) and uses that for Athletic source attribution.

When `data/manual/2026-27/the_athletic_latest.html` exists, the `the_athletic` source uses it during
`scrape` / `run-all` instead of fetching the tag page or article URL.

The update checker compares the latest tag-page URL against your manual HTML URL when available.

`run-all` now also performs this Athletic update check automatically when `the_athletic`
is present in `config/sources.json`.

## Manual source update steps

### The Athletic (`the_athletic`)
1. Open the latest women’s bracket article on The Athletic.
2. Save full page HTML to `data/manual/2026-27/the_athletic_latest.html`.
3. Run:

```bash
python -m bracket_matrix scrape
python -m bracket_matrix build
python -m bracket_matrix publish
```

### NCAA (`ncaa`)
`ncaa` is disabled pending a verified 2027 article. It uses a direct article URL in
`config/sources.json` (`source_key: ncaa`) because
Google result pages are bot-protected and can be unreliable in automation.

When NCAA posts a new bracket predictions article:
1. Set the `ncaa` `source_url` to the new NCAA article URL and set `enabled` to `true`.
2. Run:

```bash
python -m bracket_matrix scrape
python -m bracket_matrix build
python -m bracket_matrix publish
```

Quick validation after scrape:
- `ncaa` should usually produce `76` seeded rows (plus any bubble teams) in `data/latest/2026-27/source_rows_latest.csv`.
- If a new URL is not newer than the previously captured NCAA update time, prior NCAA rows are kept.

Optional env vars for `run-all` Athletic update notifications:
- `BRACKET_MATRIX_CHECK_ATHLETIC_USE_PLAYWRIGHT` (`true`/`false` for tag page fetch mode)

Gmail env vars for email notification (simple mode):
- `GMAIL_USER` (your Gmail address)
- `GMAIL_APP_PASSWORD` (Google app password)
- `GMAIL_TO` (default recipient; optional if you pass `--notify-email`)

For GitHub Actions, set `GMAIL_USER`, `GMAIL_APP_PASSWORD`, and `GMAIL_TO` as repository secrets.

## Data outputs
- Latest artifacts: `data/latest/2026-27/`
- Snapshot history: `data/snapshots/`
- Static site output: `site/index.html`

Key files:
- `data/latest/2026-27/source_rows_latest.csv`
- `data/latest/2026-27/source_status_latest.csv`
- `data/latest/2026-27/resolved_rows_latest.csv`
- `data/latest/2026-27/matrix_latest.csv`
- `data/latest/2026-27/unresolved_matches_latest.csv`
- `data/team_conferences_2027.csv`

## Config
- Sources: `config/sources.json`
- Pipeline settings: `config/settings.json`
- Alias overrides: `data/aliases.csv`

## Conference mapping
- Team conference mapping is read from the static file `data/team_conferences_2027.csv` during `build`.
- It is not fetched automatically in `run-all` so runs stay deterministic and fast.
- Refresh it manually at season rollover with:

```bash
python -m bracket_matrix refresh-conferences --season 2027
```

If a team is missing a conference in `matrix_latest.csv`, it is usually a naming mismatch
between source team labels and Bart Torvik names. Add/adjust aliases in `data/aliases.csv`,
then rerun:

```bash
python -m bracket_matrix refresh-conferences --season 2027
python -m bracket_matrix build
python -m bracket_matrix publish
```

## Site presentation rules
- The main table is split into `Projected Field` (76 teams) and `Other Candidates`.
- `Projected Field` selection first takes one plurality winner per conference (tiebreakers:
  lower avg seed, then alphabetical), then fills remaining spots by appearances, then avg seed.
- Both sections are displayed sorted by avg seed (ascending).
- Source columns (left-to-right) and source status rows (top-to-bottom) are ordered by most
  recent `source_updated_at_iso`.
- Source `Latest Update` is shown in compact month/day format (for example, `3/9`).

## GitHub Actions
- CI tests: `.github/workflows/ci.yml`
- Scheduled publish once daily at 12:17 UTC (7:17 a.m. EST / 8:17 a.m. EDT): `.github/workflows/publish.yml`

The publish workflow runs the full pipeline, commits updated snapshots/latest data, and deploys `site/` to GitHub Pages.
