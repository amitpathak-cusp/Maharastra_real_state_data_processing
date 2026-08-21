import csv
import logging
import random
import time
from pathlib import Path

import requests
import urllib3
from bs4 import BeautifulSoup

# Disable SSL warnings (Site has certificate issues frequently)
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger(__name__)

# Constants
BASE_URL = "https://maharera.maharashtra.gov.in/projects-search-result"
SEARCH_PAGE = "https://maharera.maharashtra.gov.in/projects-search"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "dumping_zone" / "projects_info"
OUTPUT_CSV = DATA_DIR / "maharera_projects_listing.csv"

FIELDNAMES = [
    "page",
    "registration_number",
    "project_name",
    "promoter_name",
    "district",
    "pincode",
    "state",
    "last_modified",
    "detail_url",
]


def make_session():
    """Creates a fresh session and establishes basic cookies."""
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Referer": SEARCH_PAGE,
        }
    )
    try:
        session.get("https://maharera.maharashtra.gov.in/", timeout=20, verify=False)
        session.get(SEARCH_PAGE, timeout=20, verify=False)
    except Exception as e:
        logger.warning(f"Initial connection hiccup: {e}")
    return session


def init_search(session, state_id=27):
    """Crucial: Forces the server to register a 'Search Result' in the session state."""
    params = {"project_name": "", "project_state": state_id, "page": 1, "op": "Search"}
    try:
        session.get(BASE_URL, params=params, verify=False, timeout=30)
        time.sleep(2)  # Give the backend a second to index the search
    except:
        pass


def fetch_page(session, page, state_id=27):
    """Fetches a specific page. Returns None if 0 rows or error."""
    params = {"project_state": state_id, "page": page, "op": "Search"}
    try:
        resp = session.get(BASE_URL, params=params, timeout=45, verify=False)
        if resp.status_code != 200:
            return None

        soup = BeautifulSoup(resp.text, "lxml")
        cards = soup.select(".row.shadow.p-3.mb-5.bg-body.rounded")

        # If no cards and no pagination span, the session is definitely broken
        if not cards and not soup.select_one("span.pagesCount"):
            return None

        rows = []
        for card in cards:
            reg_tag = card.select_one("p.p-0")
            name_tag = card.select_one("h4.title4 strong")
            promoter_tag = card.select_one("p.darkBlue.bold")
            detail_link = card.select_one("a.click-projectmodal.viewLink")

            # Map labels (District, Pincode, etc)
            labels = {
                g.get_text(strip=True): g.find_next_sibling().get_text(strip=True)
                for g in card.select(".greyColor")
                if g.find_next_sibling()
            }

            rows.append(
                {
                    "page": page,
                    "registration_number": (
                        reg_tag.get_text(strip=True).replace("#", "") if reg_tag else ""
                    ),
                    "project_name": name_tag.get_text(strip=True) if name_tag else "",
                    "promoter_name": (
                        promoter_tag.get_text(strip=True) if promoter_tag else ""
                    ),
                    "district": labels.get("District", ""),
                    "pincode": labels.get("Pincode", ""),
                    "state": labels.get("State", ""),
                    "last_modified": labels.get("Last Modified", ""),
                    "detail_url": detail_link.get("href", "") if detail_link else "",
                }
            )
        return rows
    except Exception:
        return None


def get_missing_pages(total_expected_pages):
    """Reads CSV and returns a list of page numbers that are NOT yet recorded."""
    if not OUTPUT_CSV.exists():
        return list(range(1, total_expected_pages + 1))

    with open(OUTPUT_CSV, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        scraped = {int(row["page"]) for row in reader if row.get("page")}

    all_pages = set(range(1, total_expected_pages + 1))
    return sorted(list(all_pages - scraped))


def main():
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Get the current total page count
    session = make_session()
    init_search(session)
    resp = session.get(
        BASE_URL, params={"project_state": 27, "page": 1, "op": "Search"}, verify=False
    )
    soup = BeautifulSoup(resp.text, "lxml")
    tag = soup.select_one("span.pagesCount")
    total_pages = -(-int(tag["data-total"]) // 10) if tag else 4910

    # 2. Identify gaps
    missing = get_missing_pages(total_pages)
    if not missing:
        logger.info("Database is complete! No gaps found.")
        return

    logger.info(f"Detected {len(missing)} missing pages. Starting Gap-Fill...")

    # 3. Targeted extraction with aggressive session resets
    for page in missing:
        success = False
        for attempt in range(1, 4):  # 3 attempts per missing page
            # Fresh session for every retry to break server-side cache fragmentation
            if attempt > 1:
                session = make_session()
                init_search(session)

            rows = fetch_page(session, page)

            if rows is not None and len(rows) > 0:
                # Write to CSV
                write_header = not OUTPUT_CSV.exists()
                with open(OUTPUT_CSV, "a", newline="", encoding="utf-8") as f:
                    writer = csv.DictWriter(
                        f, fieldnames=FIELDNAMES, extrasaction="ignore"
                    )
                    if write_header:
                        writer.writeheader()
                    writer.writerows(rows)

                logger.info(f"Page {page}/{total_pages}: FIXED (Attempt {attempt})")
                success = True
                break
            else:
                logger.warning(
                    f"Page {page}/{total_pages}: Still failing (Attempt {attempt})"
                )
                time.sleep(2)

        if not success:
            logger.error(f"Page {page}: Could not be recovered in this pass.")

        # Standard delay to prevent IP ban
        time.sleep(random.uniform(1.0, 2.5))


if __name__ == "__main__":
    main()
