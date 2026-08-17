"""
Fetch MahaRERA project detail pages and pull out any construction-progress
tables (percentage complete, sanctioned work, etc).

BROKEN: DETAIL_URL_TEMPLATE points at maharerait.mahaonline.gov.in, which
now refuses connections - the site has fully moved to the Angular app at
maharerait.maharashtra.gov.in. This script needs a replacement data source
before it will work again; see scraper/application_scraper1.py for the
current construction/task-activity table extraction against the live site.

Usage:
    Single project:
        venv/bin/python -m scraper.listed_projects_scraper P52100000001

    Every project found in dumping_zone/projects_info/maharera_projects_listing.csv
    (resumable):
        venv/bin/python -m scraper.listed_projects_scraper --all
"""

import argparse
import csv
import logging
import time
from pathlib import Path

import pandas as pd
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

MAIN_PORTAL = "https://maharera.maharashtra.gov.in/"
DETAIL_URL_TEMPLATE = "https://maharerait.mahaonline.gov.in/PrintProjectDetails?regNumber={reg_number}"
CONSTRUCTION_TABLE_KEYS = ["tasks", "percentage", "work done", "sanctioned"]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
    "Referer": MAIN_PORTAL,
}

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "dumping_zone" / "projects_info"
LISTING_CSV = DATA_DIR / "maharera_projects_listing.csv"
CONSTRUCTION_DIR = DATA_DIR / "construction_details"
FAILED_REG_CSV = DATA_DIR / "maharera_failed_reg_numbers.csv"

REQUEST_DELAY_SECONDS = 1.0
MAX_RETRIES = 3


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(HEADERS)
    session.get(MAIN_PORTAL, verify=False, timeout=20)
    return session


def fetch_detail_html(session: requests.Session, reg_number: str) -> str:
    detail_url = DETAIL_URL_TEMPLATE.format(reg_number=reg_number)
    last_exc = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = session.get(detail_url, verify=False, timeout=30)
            if resp.status_code == 200:
                return resp.text
            last_exc = f"HTTP {resp.status_code}"
        except requests.RequestException as exc:
            last_exc = str(exc)
        time.sleep(2 * attempt)
    raise RuntimeError(f"{reg_number} failed after {MAX_RETRIES} attempts: {last_exc}")


def extract_construction_tables(html: str) -> list[pd.DataFrame]:
    # MahaRERA detail pages contain 40+ tables; keep the ones that look like
    # civil-construction progress tables.
    all_tables = pd.read_html(html)
    construction_dfs = []
    for df in all_tables:
        cols = [str(c).lower() for c in df.columns.tolist()]
        if any(key in cols for key in CONSTRUCTION_TABLE_KEYS):
            construction_dfs.append(df)
    return construction_dfs


def save_tables(tables: list[pd.DataFrame], reg_number: str) -> list[Path]:
    out_dir = CONSTRUCTION_DIR / reg_number
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for i, df in enumerate(tables):
        out_path = out_dir / f"table_{i}.csv"
        df.to_csv(out_path, index=False)
        paths.append(out_path)
    return paths


def scrape_one(session: requests.Session, reg_number: str) -> list[Path]:
    html = fetch_detail_html(session, reg_number)
    tables = extract_construction_tables(html)
    if not tables:
        return []
    return save_tables(tables, reg_number)


def registration_numbers_from_listing() -> list[str]:
    if not LISTING_CSV.exists():
        raise RuntimeError(f"{LISTING_CSV} not found — run listing_scraper first")
    seen = set()
    reg_numbers = []
    with open(LISTING_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            reg = (row.get("registration_number") or "").strip()
            if reg and reg not in seen:
                seen.add(reg)
                reg_numbers.append(reg)
    return reg_numbers


def already_done_reg_numbers() -> set[str]:
    if not CONSTRUCTION_DIR.exists():
        return set()
    return {p.name for p in CONSTRUCTION_DIR.iterdir() if p.is_dir()}


def append_failed_reg(reg_number: str, reason: str) -> None:
    write_header = not FAILED_REG_CSV.exists()
    with open(FAILED_REG_CSV, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["registration_number", "reason"])
        if write_header:
            writer.writeheader()
        writer.writerow({"registration_number": reg_number, "reason": reason})


def scrape_all() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    reg_numbers = registration_numbers_from_listing()
    done = already_done_reg_numbers()
    logger.info("%d projects in listing, %d already scraped", len(reg_numbers), len(done))

    session = make_session()
    for idx, reg_number in enumerate(reg_numbers, start=1):
        if reg_number in done:
            continue
        try:
            paths = scrape_one(session, reg_number)
            logger.info("[%d/%d] %s: %d table(s)", idx, len(reg_numbers), reg_number, len(paths))
        except Exception as exc:
            logger.error("[%d/%d] %s: FAILED - %s", idx, len(reg_numbers), reg_number, exc)
            append_failed_reg(reg_number, str(exc))
        time.sleep(REQUEST_DELAY_SECONDS)
    logger.info("Done.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reg_number", nargs="?", help="MahaRERA registration number, e.g. P52100000001")
    parser.add_argument(
        "--all",
        action="store_true",
        help="Scrape every registration number found in the listing CSV",
    )
    args = parser.parse_args()
    if not args.all and not args.reg_number:
        parser.error("provide a reg_number, or pass --all to scrape every project in the listing CSV")
    return args


def main() -> None:
    args = parse_args()

    if args.all:
        scrape_all()
        return

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    session = make_session()
    try:
        paths = scrape_one(session, args.reg_number)
    except Exception as exc:
        logger.error("FAILED - %s", exc)
        return

    if not paths:
        logger.info("Could not retrieve any construction tables for this project.")
        return
    for path in paths:
        logger.info("Saved %s", path)


if __name__ == "__main__":
    main()
