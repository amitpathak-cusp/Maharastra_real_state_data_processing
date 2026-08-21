# MahaRERA Scraper

Scrapes project data from the [MahaRERA](https://maharera.maharashtra.gov.in/) portal.

## Structure

```
scraper/
  utils.py                          # shared CAPTCHA-solving, listing lookup, and browser-launch helpers
  session.py                        # bootstraps + caches an authenticated session (one CAPTCHA solve) for the API-based scripts
  listed_projects_scraper.py        # BROKEN: its backend (maharerait.mahaonline.gov.in) is decommissioned
  certificate_scraper.py            # downloads Certificate / Extension Certificate PDFs -> dumping_zone/<reg_number>/certificate/
  project_application_scraper.py    # browser+OCR per project -> dumping_zone/<reg_number>/project_application/ (Original Application PDF), falling back to full detail extraction when no PDF exists
  project_details_scraper.py        # one bootstrap solve + direct API calls -> dumping_zone/<reg_number>/project_details/ (full "View Details" data as one CSV)
  projects_document_processor.py    # one bootstrap solve + direct API calls -> dumping_zone/<reg_number>/project_documents/ (every uploaded/migrated document PDF)
  pipeline.py                       # runs certificate/project_details_scraper/projects_document_processor/project_application scrapers together for a set of pincodes
dumping_zone/                     # all scraper output (gitignored), one folder per registration number plus:
  projects_info/                    # project listing CSV + per-scraper failure logs
  <reg_number>/certificate/            # Certificate / Extension Certificate PDFs
  <reg_number>/project_application/    # "View Original Application" PDF (or a fallback details CSV)
  <reg_number>/project_details/        # full "View Details" data as one CSV (project_details_scraper.py)
  <reg_number>/project_documents/      # every uploaded/migrated document PDF (projects_document_processor.py)
logs/                     # run logs (gitignored)
pyproject.toml / uv.lock  # uv-managed dependencies (recommended setup)
requirements.txt          # dependencies for the plain venv/pip setup (alternative)
venv/ / .venv/            # local virtualenvs (gitignored)
```

## Setup

Recommended: [uv](https://docs.astral.sh/uv/) manages the Python version and
dependencies from `pyproject.toml`/`uv.lock`, in a `.venv/` it creates itself:

```bash
uv sync
uv run playwright install firefox   # needed by project_application_scraper.py and the session bootstrap
```

Then run any script as `uv run python -m scraper.<name>` in place of
`venv/bin/python -m scraper.<name>` in the examples below - e.g.:

First you have to scrap the project info from home page:
```bash
venv/bin/python -m scraper.project_info_scraper
```
then you have to run the following commands to scrap the detailed data of the indivisual projects

```bash
uv run python -m scraper.certificate_scraper --pincode 441108
uv run python -m scraper.project_details_scraper --reg P50500000005
uv run python -m scraper.project_application_scraper --all
uv run python -m scraper.projects_document_processor --all
```

Alternative: plain `venv` + `pip`, from `requirements.txt`:

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.txt
venv/bin/python -m playwright install firefox   # needed by project_application_scraper.py and the session bootstrap
```

## Usage

Everything below reads from `dumping_zone/projects_info/maharera_projects_listing.csv`
(registration numbers, pincodes, and each project's numeric `detail_id`).
There is currently no script in this repo that generates that file - it
needs to already exist (e.g. from a prior run, or obtained separately)
before running anything else here.

Fetch construction-progress tables for a single project:

```bash
venv/bin/python -m scraper.listed_projects_scraper P52100000001
```

Or for every project in `dumping_zone/projects_info/maharera_projects_listing.csv`
(resumable — skips registration numbers that already have output under
`dumping_zone/projects_info/construction_details/`; failures are logged to
`dumping_zone/projects_info/maharera_failed_reg_numbers.csv`):

```bash
venv/bin/python -m scraper.listed_projects_scraper --all
```

**Note:** `listed_projects_scraper.py` calls `https://maharerait.mahaonline.gov.in/PrintProjectDetails`,
which now refuses connections — the site has fully moved to the Angular app at
`maharerait.maharashtra.gov.in`. This script needs a replacement data source
before it will work again.

Download Certificate / Extension Certificate PDFs for every project in the
listing CSV (resumable — skips projects that already have
`dumping_zone/<reg_number>/certificate/certificate.pdf`; failures are
logged to `dumping_zone/projects_info/maharera_failed_certificates.csv`).
Without `--pincode`, it falls back to the `PINCODES` constant in the script
rather than truly scraping everything - edit that constant, or pass
`--pincode`, to control scope:

```bash
venv/bin/python -m scraper.certificate_scraper --pincode 441108
```

Cap how many new projects to process in one run (useful for testing):

```bash
venv/bin/python -m scraper.certificate_scraper --pincode 441108 --limit 5
```

### "View Details" / "View Original Application"

These two links on each project card open an Angular single-page app
(`maharerait.maharashtra.gov.in/public/project/view/<id>`) that is gated by a
CAPTCHA before any content loads. Both destinations resolve through the
numeric `detail_id` looked up from
`dumping_zone/projects_info/maharera_projects_listing.csv` — the registration
number alone isn't a valid URL parameter for this endpoint. Failures (per
registration number and target) are logged to
`dumping_zone/projects_info/maharera_failed_applications.csv`.

Three scripts cover this, and all three take the same `--reg` / `--all`
flags (falling back to the `PINCODES` constant in the script - edit it, or
pass `--reg`/`--all` - when neither is given):

```bash
venv/bin/python -m scraper.project_application_scraper --reg P50500000005 P52100000001
venv/bin/python -m scraper.project_details_scraper --reg P50500000005 P52100000001
venv/bin/python -m scraper.projects_document_processor --reg P50500000005 P52100000001
```

```bash
venv/bin/python -m scraper.project_application_scraper --all   # every registration number, resumable
venv/bin/python -m scraper.project_details_scraper --all
venv/bin/python -m scraper.projects_document_processor --all
```

**`project_application_scraper.py`** solves the gate CAPTCHA with OCR
(3x-scaled, high-contrast, whitelisted-charset Tesseract) via a real browser,
once per project, then auto-triggers the original application PDF as a
browser download and saves it to
`dumping_zone/<reg_number>/project_application/`. Resumable — skips projects
that already have a PDF. If a project genuinely has no original-application
PDF on file, it falls back to the full project-detail extraction below
(`project_details_scraper.py`'s `scrape_project_data`), saved as
`<reg_number>_direct_data.csv` in that same `project_application/` folder so
the project isn't left with nothing.

**`project_details_scraper.py`** and **`projects_document_processor.py`** skip
the per-project browser/CAPTCHA entirely. The CAPTCHA only gates the Angular
UI's own routing - once solved once, the resulting session cookie + JWT are
valid for *any* project's data, not just the one whose CAPTCHA was solved.
`scraper/session.py` bootstraps that session via one real OCR-solved browser
CAPTCHA (cached to disk under `maharera_data/session_cache.json` until the
JWT expires, ~100 minutes), and both scripts reuse it via plain `requests` -
no browser, no per-project CAPTCHA solve, much faster per project.

- **`project_details_scraper.py`** calls a curated set of ~30 endpoints
  (project, promoter, land/address, building/unit/floor, complaint, appeal,
  litigation, bank details) and flattens the result into one row, saved as
  `dumping_zone/<reg_number>/project_details/<reg_number>_direct_data.csv`.
  Resumable — skips registration numbers that already have that CSV.
- **`projects_document_processor.py`** downloads every document listed for
  the project (both the per-document-type-group "eye icon" tabs and the
  migrated/legacy documents section) to
  `dumping_zone/<reg_number>/project_documents/`. Resumable — skips
  registration numbers that already have any PDF there.

### Running everything for a set of pincodes: `pipeline.py`

Runs `certificate_scraper.py`, `project_details_scraper.py`,
`projects_document_processor.py`, and `project_application_scraper.py`
back-to-back for a given list of postal codes - the same four scripts
described above, in that order, sharing one bootstrapped session across the
three API-based steps. `listed_projects_scraper.py` isn't part of this pipeline
(broken - see above). It requires
`dumping_zone/projects_info/maharera_projects_listing.csv` to already exist.
Falls back to the `PINCODES` constant in the script when `--pincode` isn't
passed, same as the four scripts it runs:

```bash
venv/bin/python -m scraper.pipeline --pincode 441108
venv/bin/python -m scraper.pipeline --pincode 441108 440001
venv/bin/python -m scraper.pipeline                     # uses the PINCODES constant
```
