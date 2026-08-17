"""
Download the Certificate and Extension Certificate PDFs shown on each
project's listing card (the eye-icon links).

Clicking those icons on the site fires an AJAX call to
`{base_url}project-document?id=<project_id>&type=<doc_type>`, which returns
an HTML snippet with the PDF embedded as a base64 data URI. This module
calls that endpoint directly and decodes the PDF out of the response.

Usage:
    Downloads certificates for every project found in
    dumping_zone/projects_info/maharera_projects_listing.csv (resumable):
        venv/bin/python -m scraper.certificate_scraper

    Restrict to specific postal codes:
        venv/bin/python -m scraper.certificate_scraper --pincode 441108 440001

Edit the PINCODES constant below to scrape every project in the listing for
a set of postal codes by default; it's used whenever --pincode isn't passed.
"""

import argparse
import base64
import csv
import logging
import re
import time
from pathlib import Path

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger(__name__)

BASE_URL = "https://maharera.maharashtra.gov.in/"
DOCUMENT_ENDPOINT = "https://maharera.maharashtra.gov.in/project-document"

DOC_TYPES = {
    "certificate": "DocProjectCert",
    "extension_certificate": "DocProjectExtCert",
}

PDF_DATA_URI_RE = re.compile(r"data:application/pdf;base64,([A-Za-z0-9+/=]+)")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": "https://maharera.maharashtra.gov.in/projects-search-result",
    "X-Requested-With": "XMLHttpRequest",
}

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DUMPING_ZONE = PROJECT_ROOT / "dumping_zone"
LISTING_CSV = DUMPING_ZONE / "projects_info" / "maharera_projects_listing.csv"
FAILED_CSV = DUMPING_ZONE / "projects_info" / "maharera_failed_certificates.csv"

REQUEST_DELAY_SECONDS = 1.0
MAX_RETRIES = 3

# Postal codes to filter projects by (used unless --pincode is passed).
PINCODES: list[str] = ["40054"]


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(HEADERS)
    session.get(BASE_URL, verify=False, timeout=20)
    return session


def fetch_document_html(
    session: requests.Session, project_id: str, doc_type: str
) -> str:
    last_exc = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = session.get(
                DOCUMENT_ENDPOINT,
                params={"id": project_id, "type": doc_type},
                verify=False,
                timeout=30,
            )
            if resp.status_code == 200:
                return resp.text
            last_exc = f"HTTP {resp.status_code}"
        except requests.RequestException as exc:
            last_exc = str(exc)
        time.sleep(2 * attempt)
    raise RuntimeError(
        f"project {project_id} ({doc_type}) failed after {MAX_RETRIES} attempts: {last_exc}"
    )


def extract_pdf_bytes(html: str) -> bytes | None:
    match = PDF_DATA_URI_RE.search(html)
    if not match:
        return None
    return base64.b64decode(match.group(1))


def download_one(
    session: requests.Session, project_id: str, doc_key: str, out_path: Path
) -> bool:
    """Fetch one document type for one project. Returns True if a PDF was saved."""
    doc_type = DOC_TYPES[doc_key]
    html = fetch_document_html(session, project_id, doc_type)
    pdf_bytes = extract_pdf_bytes(html)
    if pdf_bytes is None:
        return False
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(pdf_bytes)
    return True


def sanitize_folder_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', "_", name).strip() or "unknown"


def projects_from_listing(pincodes: list[str] | None = None) -> list[dict]:
    """Unique projects from the listing CSV, in listing order.

    If pincodes is given, only projects whose pincode column matches are
    returned.
    """
    if not LISTING_CSV.exists():
        raise RuntimeError(f"{LISTING_CSV} not found — run listing_scraper first")
    pincode_set = set(pincodes) if pincodes else None
    seen = set()
    projects = []
    with open(LISTING_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            project_id = (row.get("detail_id") or "").strip()
            reg_number = (row.get("registration_number") or "").strip()
            if not project_id or project_id in seen:
                continue
            if (
                pincode_set is not None
                and (row.get("pincode") or "").strip() not in pincode_set
            ):
                continue
            seen.add(project_id)
            projects.append(
                {
                    "project_id": project_id,
                    "registration_number": reg_number or project_id,
                }
            )
    return projects


def already_done_project_ids() -> set[str]:
    if not DUMPING_ZONE.exists():
        return set()
    done = set()
    for folder in DUMPING_ZONE.iterdir():
        if folder.is_dir() and (folder / "certificate" / "certificate.pdf").exists():
            done.add(folder.name)
    return done


def append_failed(registration_number: str, doc_key: str, reason: str) -> None:
    write_header = not FAILED_CSV.exists()
    with open(FAILED_CSV, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f, fieldnames=["registration_number", "document", "reason"]
        )
        if write_header:
            writer.writeheader()
        writer.writerow(
            {
                "registration_number": registration_number,
                "document": doc_key,
                "reason": reason,
            }
        )


def scrape_project(
    session: requests.Session, project_id: str, registration_number: str
) -> dict:
    folder_name = sanitize_folder_name(registration_number)
    out_dir = DUMPING_ZONE / folder_name / "certificate"
    results = {}
    for doc_key in DOC_TYPES:
        out_path = out_dir / f"{doc_key}.pdf"
        try:
            results[doc_key] = download_one(session, project_id, doc_key, out_path)
        except Exception as exc:
            logger.error("%s (%s): %s", registration_number, doc_key, exc)
            append_failed(registration_number, doc_key, str(exc))
            results[doc_key] = None
    return results


def scrape_all(limit: int | None = None, pincodes: list[str] | None = None) -> None:
    DUMPING_ZONE.mkdir(parents=True, exist_ok=True)
    projects = projects_from_listing(pincodes=pincodes)
    done = already_done_project_ids()
    logger.info(
        "%d projects in listing, %d already have a certificate downloaded",
        len(projects),
        len(done),
    )

    session = make_session()
    processed = 0
    for idx, project in enumerate(projects, start=1):
        folder_name = sanitize_folder_name(project["registration_number"])
        if folder_name in done:
            continue
        if limit and processed >= limit:
            logger.info("Reached --limit %d new project(s), stopping", limit)
            break
        results = scrape_project(
            session, project["project_id"], project["registration_number"]
        )
        summary = ", ".join(
            f"{k}={'saved' if v else ('n/a' if v is False else 'FAILED')}"
            for k, v in results.items()
        )
        logger.info(
            "[%d/%d] %s: %s",
            idx,
            len(projects),
            project["registration_number"],
            summary,
        )
        processed += 1
        time.sleep(REQUEST_DELAY_SECONDS)
    logger.info("Done.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Cap on how many new (not-already-done) projects to process this run "
        "(applies within the --pincode/PINCODES filter too, if set)",
    )
    parser.add_argument(
        "--pincode",
        nargs="+",
        metavar="PINCODE",
        help="Restrict to projects in these postal codes (overrides the PINCODES constant)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    pincodes = args.pincode or PINCODES or None
    scrape_all(limit=args.limit, pincodes=pincodes)


if __name__ == "__main__":
    main()
