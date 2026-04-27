# CLAUDE.md

Instructions for Claude Code when working on this project.

## What this project is

A **fully-free** CLI tool that finds B2B outreach leads by mining competitor backlink profiles. Users enter competitor domains (e.g., `ringcentral.com`, `callhippo.com`) and get back a scored, enriched lead list ready for cold outreach.

**Key constraint: NO paid APIs.** Not Ahrefs. Not Hunter. Not Apollo. The tool must work with $0/month recurring cost.

## Core principles — do not violate

1. **Never fabricate emails.** If an email is not found on a public page, the lead's email field is `null`. Do not pattern-guess. Do not write `info@domain.com` because it probably exists. Bounced emails destroy sender reputation — this is the single most important rule.

2. **Be a good citizen of the web.** Respect `robots.txt`. Honor `Retry-After`. Rate-limit aggressively. Identify yourself in User-Agent. We are scraping, and scraping politely is the only sustainable way.

3. **Cache everything.** Common Crawl queries are fast but produce big responses. Scraped contact pages change rarely. Cache to `.cache/` with sensible TTLs (Common Crawl: 30 days, scraped pages: 30 days).

4. **Fail loudly, recover gracefully.** Log the exact URL + status + error when something fails. Retry with exponential backoff (3 attempts). After 3 failures, skip that lead and continue — never let one bad site kill the whole job.

5. **No placeholder values in outputs.** If a field is unknown, it's `null` in the DB and blank in the spreadsheet. Never "TBD" or "unknown" or "—".

## Tech stack (do not change without asking)

- **Language:** Python 3.11+
- **CLI:** Click
- **HTTP:** httpx (async, supports HTTP/2)
- **HTML parsing:** selectolax (faster than BeautifulSoup)
- **Database:** SQLite via SQLAlchemy 2.0
- **Excel:** openpyxl
- **WHOIS:** python-whois
- **Dashboard (Phase 2):** FastAPI + HTMX
- **Testing:** pytest + pytest-asyncio + vcrpy
- **Linting:** ruff
- **Type checking:** mypy (strict mode)

## Data sources — all free

### 1. Common Crawl Index API
- Endpoint pattern: `https://index.commoncrawl.org/{index-name}-index?url=*.competitor.com&output=json`
- Index names look like `CC-MAIN-2024-10` — there's a new one every ~month
- No auth required, generous rate limits
- Returns lines of JSON, one per match
- For backlinks we use the **Columnar Index** (better for "who links to X" queries) via the CDX API
- Docs: https://commoncrawl.org/get-started

### 2. Bing search scraping
- Query format: `site:* "competitorname" "alternatives"` or `"competitor.com" "review"`
- No key, but aggressive rate limiting is essential (1 request per 5 seconds minimum)
- Parse results with selectolax
- Used as a supplement when Common Crawl is sparse
- Fallback: DuckDuckGo HTML results page (no JavaScript needed)

### 3. Direct website scraping (for emails)
- Fetch these paths in order, stop at first 200: `/contact`, `/contact-us`, `/about`, `/about-us`, `/team`, `/our-team`, `/write-for-us`, `/press`, `/press-media`, `/partners`, `/partnerships`
- Extract emails via regex `[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}`
- Score each email by prefix (see `src/providers/scraper.py` PREFERRED_PREFIXES)

### 4. WHOIS for domain age
- Use python-whois library
- Domain age = (today − creation_date) in days
- Our proxy for "domain authority" since we don't have Ahrefs DR

## File structure

```
src/
├── cli.py                    # Click commands
├── config.py                 # Settings via pydantic-settings
├── providers/
│   ├── __init__.py           # BacklinkProvider Protocol
│   ├── common_crawl.py       # Common Crawl CDX API
│   ├── bing_search.py        # Bing SERP scraper
│   └── scraper.py            # Contact-page email extractor
├── pipeline/
│   ├── fetch.py              # Orchestrate backlink discovery
│   ├── filter.py             # Remove spam/parked/irrelevant
│   ├── classify.py           # Detect article intent
│   ├── enrich.py             # Scrape emails + WHOIS
│   ├── score.py              # P1/P2/P3 assignment
│   └── known_sites.py        # Curated high-quality VoIP/SMB sites
├── storage/
│   ├── db.py                 # SQLAlchemy session
│   └── models.py             # Competitor, Lead, Backlink models
├── export/
│   ├── excel.py              # openpyxl writer
│   └── csv.py                # csv writer
├── dashboard/
│   └── app.py                # FastAPI (Phase 2)
└── utils/
    ├── rate_limit.py         # Per-host concurrency + delay
    ├── robots.py             # robots.txt checker
    └── cache.py              # file-based response cache
tests/
├── unit/
├── integration/              # VCR.py cassettes
└── fixtures/
```

## Data model

**Competitor** — a domain whose backlinks we mine
- `id`, `domain`, `added_at`, `last_scraped_at`

**Lead** — a referring domain that links to a competitor
- `id`, `domain`
- `domain_age_days` (int, from WHOIS)
- `lead_type` (enum: ReviewSite, Competitor, SaaSBlog, Directory, GuestPostSite, Unknown)
- `priority` (P1/P2/P3)
- `verified_email` (nullable)
- `email_source` (nullable — URL where email was found)
- `contact_form_url` (nullable)
- `notes` (text)
- `first_seen_at`, `last_checked_at`

**Backlink** — the specific article linking competitor → lead's domain
- `id`, `lead_id`, `competitor_id`, `url_from`, `url_to`
- `anchor` (text, nullable)
- `title` (text, nullable — HTML <title> of the linking page)
- `article_intent` (enum: Alternatives, Review, VersusComparison, BestOf, Other)
- `first_seen`

## Pipeline stages (each in src/pipeline/)

### 1. fetch.py — get referring pages
```python
async def find_referring_pages(competitor: str, limit: int = 500) -> list[BacklinkRecord]:
    # Query Common Crawl for pages mentioning the competitor
    # Supplement with Bing search for editorial content
    # Dedupe by referring domain
```

### 2. filter.py
- Remove the competitor's own subdomains
- Remove obvious non-leads: google.com, apple.com, wikipedia.org, youtube.com, facebook.com, twitter.com, linkedin.com, reddit.com, pinterest.com, quora.com, amazon.com
- Remove parked domains (use a short blocklist in `known_sites.py`)
- Keep only pages whose URL contains one of: `alternative`, `review`, `vs`, `best-`, `compare`, `comparison`, `top-` (configurable)

### 3. classify.py — determine article intent
- `Alternatives` — URL/title contains "alternatives"
- `Review` — URL/title contains "review"
- `VersusComparison` — URL contains "vs-" or " vs "
- `BestOf` — URL starts with "best-" or contains "top-10"
- `Other` — catchall

### 4. enrich.py — get emails + domain age
For each unique referring domain:
- WHOIS lookup → `domain_age_days`
- Fetch contact pages in order until one returns 200
- Extract emails, filter by prefix rules
- Record `verified_email` + `email_source`

### 5. score.py — priority assignment
Since we don't have real DR, the scoring heuristic is:

- **P1:**
  - Domain age >= 5 years
  - Has verified email
  - Article intent in {Alternatives, BestOf, VersusComparison}
  - Domain in `KNOWN_HIGH_VALUE_SITES` list (curated in `known_sites.py`)
- **P2:**
  - Has verified email OR contact form URL
  - Article intent is editorial
  - Domain age >= 2 years
- **P3:** Everything else passing filters

## Testing strategy

- **Unit tests** for pure functions: classifier, filter, email regex, score calculator
- **Integration tests** use VCR.py cassettes — record real HTTP once, replay forever
- **Never make live calls in tests** — breaks CI, annoys Common Crawl

## Environment variables (.env)

All optional — defaults work:
```
DATABASE_URL=sqlite:///leads.db
MIN_DOMAIN_AGE_DAYS=365
CACHE_TTL_HOURS=720           # 30 days
USER_AGENT=BacklinkLeadApp/1.0 (your-email@domain.com)
REQUEST_TIMEOUT_SECONDS=15
MAX_CONCURRENT_REQUESTS=2
REQUESTS_PER_SECOND_PER_HOST=1
```

## Commands exposed via Click

```
python -m src.cli run --competitors <d1,d2> [--out leads.xlsx] [--limit 500]
python -m src.cli scrape --domain getvoip.com
python -m src.cli leads [--priority P1] [--has-email]
python -m src.cli enrich [--missing-emails-only]
python -m src.cli dashboard [--port 8000]
```

## When implementing a feature

1. Read this file + the affected pipeline stage
2. Write failing test first (TDD)
3. Implement
4. `pytest` — all pass
5. `mypy src` — no errors
6. `ruff check src` — no warnings

## When adding a new backlink data source

New sources go in `src/providers/`. Implement the `BacklinkProvider` Protocol defined in `src/providers/__init__.py`. This is how Common Crawl and Bing are already swappable.

## Ethical and legal

- Only public pages (contact, about, team, write-for-us, press)
- Respect `robots.txt` via `urllib.robotparser`
- Honor `Retry-After` headers
- Identify via User-Agent including contact email
- Maintain `src/pipeline/scrape_blocklist.txt` for sites that asked us to stop
- Outreach templates in Phase 3 will include CAN-SPAM/GDPR helpers

## What NOT to do

- No paid API integrations in Phase 1 (this version is free forever)
- No Selenium/Playwright unless a specific target genuinely requires JS
- No SaaS/multi-tenant infrastructure (single-user local CLI)
- Do not commit `.env`, `.cache/`, `*.db`, `*.xlsx`
- No premature Docker/CI

## Current status

Scaffolding complete. Implement in order:
1. `src/providers/common_crawl.py` — the core data engine
2. `src/providers/scraper.py` — email extraction
3. `src/pipeline/*` — the stages
4. `src/export/excel.py` — the spreadsheet writer
5. `src/cli.py run` command wires it all together

Ship a working CLI that produces `leads.xlsx` before any dashboard work.
