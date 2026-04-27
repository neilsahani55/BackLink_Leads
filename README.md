# BackLink Leads

> Discover high-quality B2B outreach leads automatically — using the backlink method, fully free, no API keys required.

---

## What is the Backlink Method?

The backlink method works by identifying websites that already publish content in your niche — reviews, comparisons, "best of" lists, and alternative roundups. These sites have an engaged, purchase-intent audience actively looking for product recommendations.

That makes them significantly warmer prospects than generic cold contact lists.

**BackLink Leads automates this entire process** — from discovery to enriched, prioritized, export-ready spreadsheets.

---

## Key Features

- **Zero cost** — built entirely on free, public data sources. No Ahrefs, no Hunter, no paid APIs
- **Real emails only** — scraped directly from public contact/about/team pages. No guessing, no pattern-matching
- **Automatic scoring** — leads are ranked P1 / P2 / P3 based on domain authority signals and article intent
- **Export-ready** — outputs a clean `.xlsx` spreadsheet you can open directly in Excel or Google Sheets
- **Ethical by design** — respects `robots.txt`, rate-limits all requests, never accesses anything behind a login

---

## How It Works

```
Web Discovery  ──►  Filter  ──►  Classify  ──►  Enrich Emails  ──►  Score  ──►  Export
```

| Stage | What happens |
|-------|-------------|
| **Discovery** | Queries the [Common Crawl Index](https://index.commoncrawl.org/) and search results to find sites publishing editorial content in your niche |
| **Filter** | Removes spam, parked domains, social media, and irrelevant sites automatically |
| **Classify** | Tags each article as Alternatives, Review, Comparison, or Best-Of based on URL and title signals |
| **Enrich** | Fetches `/contact`, `/about`, `/team`, `/press`, `/write-for-us` pages to extract verified public emails |
| **Score** | Assigns P1 / P2 / P3 priority using domain age, article intent, and contact availability |
| **Export** | Writes a clean spreadsheet ready for your outreach workflow |

---

## Lead Priority Tiers

| Tier | Criteria |
|------|----------|
| **P1** — Hot | Domain age 5+ years · verified email found · high-intent article (alternatives, best-of, comparison) |
| **P2** — Warm | Verified email or contact form · editorial content · domain age 2+ years |
| **P3** — Cold | Passes all filters but missing one or more P1/P2 signals |

---

## Quick Start

```bash
# 1. Install dependencies (Python 3.11+ required)
pip install -r requirements.txt

# 2. Copy the settings file (no keys needed — just configure your email for the User-Agent)
cp .env.example .env

# 3. Run your first lead generation job
python -m src.cli run --competitors yourtarget.com --out leads.xlsx

# 4. Open leads.xlsx and start outreaching
```

---

## Commands

```bash
# Run the full pipeline — discovery, enrichment, scoring, export
python -m src.cli run --competitors <domain> --out leads.xlsx

# Scrape contact details for a single domain you already know
python -m src.cli scrape --domain example.com

# Browse and filter leads stored in the local database
python -m src.cli leads --priority P1 --has-email

# Re-enrich leads that are missing email addresses
python -m src.cli enrich --missing-emails-only
```

---

## Output Spreadsheet Columns

| Column | Description |
|--------|-------------|
| Domain | The lead's website |
| Priority | P1 / P2 / P3 |
| Lead Type | ReviewSite, SaaSBlog, Directory, GuestPostSite, etc. |
| Verified Email | Real email found on a public page |
| Email Source | The URL where the email was discovered |
| Contact Form | Contact form URL (when no email is available) |
| Domain Age | How long the domain has been registered |
| Article Intent | Alternatives / Review / Comparison / BestOf |
| Article URL | The specific article linking to your niche |

---

## Ethical and Legal

This tool is built to operate responsibly:

- Only accesses **public pages** — contact, about, team, press, write-for-us
- Checks and respects `robots.txt` before scraping any domain
- Honors `Retry-After` response headers and rate-limits all requests per host
- Identifies itself via a transparent User-Agent string including a contact email
- **Never guesses or fabricates emails** — if an email isn't on a public page, the field is left blank
- Does not access LinkedIn, Facebook, or any page behind authentication

Your outreach campaigns remain your responsibility to keep CAN-SPAM and GDPR compliant.

---

## Project Structure

```
src/
├── cli.py               # CLI entry point
├── config.py            # Environment settings
├── providers/
│   ├── common_crawl.py  # Common Crawl Index API
│   ├── bing_search.py   # Search result scraping
│   └── scraper.py       # Contact-page email extraction
├── pipeline/
│   ├── fetch.py         # Discover niche-relevant sites
│   ├── filter.py        # Remove irrelevant and spam domains
│   ├── classify.py      # Detect article intent
│   ├── enrich.py        # Scrape emails and domain age
│   └── score.py         # Assign P1 / P2 / P3
├── storage/             # SQLite database (no setup required)
├── export/              # Excel and CSV export writers
└── utils/
    ├── rate_limit.py    # Per-host concurrency and throttling
    ├── robots.py        # robots.txt compliance checker
    └── cache.py         # Response cache with 30-day TTL
```

---

## Development

```bash
pytest             # Run the test suite
mypy src           # Type check
ruff check src     # Lint
ruff format src    # Format
```
