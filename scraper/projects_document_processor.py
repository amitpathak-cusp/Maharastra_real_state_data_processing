"""
Download every document listed on the MahaRERA 'View Details' project page
(both the per-document-type-group "eye icon" tabs and the migrated/legacy
documents section).

Reverse-engineered from the live API against an authenticated session (see
scraper/session.py):
  - getUploadedDocuments({"projectId", "documentTypeGroupId"}) and
    getMigratedDocuments({"projectId"}) both 401 without the session's JWT
    bearer token - the earlier plain-`requests` version of this script was
    calling them unauthenticated and getting nothing back.
  - Each document record carries a DMS ref id + a file name, not a
    "folderName" - getUploadedDocuments uses documentDmsRefNo /
    documentFileName, getMigratedDocuments uses userDocumentDMSRefNo /
    documentFileName.
  - The actual download call is
    maha-rera-dms-service/batch-job/downloadDocumentForPublicView with
    {"fileName": ..., "documentId": <ref id>} - the same public-view PDF
    download endpoint MahaRERA's own site uses for the application PDF.
    There is no "projectregistartion/downloadDocument" endpoint (404).

Usage:
    venv/bin/python -m scraper.projects_document_processor --reg P51800000165 P52100000001
    venv/bin/python -m scraper.projects_document_processor --all

Edit the PINCODES constant below to scrape every registration number in the
listing for a set of postal codes (uncapped); it's used whenever --reg/--all
aren't passed.
"""

import argparse
import csv
import logging
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scraper import session as session_mod
from scraper import utils

logger = logging.getLogger(__name__)

API_BASE = "https://maharerait.maharashtra.gov.in/api"
REG_SVC = (
    "maha-rera-public-view-project-registration-service/public/projectregistartion"
)
DOWNLOAD_URL = (
    f"{API_BASE}/maha-rera-dms-service/batch-job/downloadDocumentForPublicView"
)
DOCUMENT_GROUPS = range(1, 8)

# Postal codes to filter registration numbers by (used unless --reg/--all is
# passed). Every matching registration number in the listing is scraped.
PINCODES: list[str] = ["40054"]


def lookup_detail_id(reg_number: str) -> str | None:
    """The project view page (and its APIs) is keyed by the internal numeric
    detail_id, not the registration number - see utils.LISTING_CSV."""
    with open(utils.LISTING_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("registration_number") == reg_number:
                return row.get("detail_id")
    return None


def registration_numbers_from_listing(
    pincodes: list[str] | None = None,
) -> list[str]:
    """Unique registration numbers from projects_info, in listing order.

    If pincodes is given, only matching registration numbers are returned.
    """
    pincode_set = set(pincodes) if pincodes else None
    seen = set()
    reg_numbers = []
    with open(utils.LISTING_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            reg = (row.get("registration_number") or "").strip()
            if not reg or reg in seen:
                continue
            if (
                pincode_set is not None
                and (row.get("pincode") or "").strip() not in pincode_set
            ):
                continue
            seen.add(reg)
            reg_numbers.append(reg)
    return reg_numbers


def already_done(reg_number: str) -> bool:
    out_dir = utils.project_dir(reg_number, "project_documents")
    return out_dir.is_dir() and any(out_dir.glob("*.pdf"))


def download_pdf(auth, document_id, file_name, output_dir):
    safe_name = "".join(
        c for c in file_name if c.isalnum() or c in (" ", ".", "_", "-")
    ).rstrip()
    if not safe_name.lower().endswith(".pdf"):
        safe_name += ".pdf"

    save_path = output_dir / safe_name
    if save_path.exists():
        return "ALREADY_EXISTS", auth

    sess = auth.requests_session()
    try:
        response = sess.post(
            DOWNLOAD_URL,
            json={"fileName": file_name, "documentId": document_id},
            timeout=30,
        )
        if response.status_code == 401:
            logger.warning("Session rejected (401), re-bootstrapping")
            auth = session_mod.bootstrap_session()
            session_mod.save_session(auth)
            sess = auth.requests_session()
            response = sess.post(
                DOWNLOAD_URL,
                json={"fileName": file_name, "documentId": document_id},
                timeout=30,
            )
        response.raise_for_status()
    except Exception as e:
        return f"ERROR: {e}", auth

    if response.content[:4] != b"%PDF":
        return f"NOT_A_PDF ({response.content[:60]!r})", auth

    save_path.write_bytes(response.content)
    return "DOWNLOADED", auth


def collect_documents(auth, detail_id):
    """Returns (list of (document_id, file_name), auth)."""
    docs = []
    seen_ids = set()

    for group in DOCUMENT_GROUPS:
        try:
            body, auth = session_mod.api_call(
                auth,
                f"{API_BASE}/{REG_SVC}/getUploadedDocuments",
                {"projectId": int(detail_id), "documentTypeGroupId": group},
            )
        except Exception as exc:
            logger.warning("getUploadedDocuments(group=%d) failed: %s", group, exc)
            continue
        for doc in body.get("responseObject") or []:
            doc_id = doc.get("documentDmsRefNo")
            file_name = doc.get("documentFileName")
            if doc_id and file_name and doc_id not in seen_ids:
                seen_ids.add(doc_id)
                docs.append((doc_id, file_name))

    try:
        body, auth = session_mod.api_call(
            auth,
            f"{API_BASE}/{REG_SVC}/getMigratedDocuments",
            {"projectId": int(detail_id)},
        )
    except Exception as exc:
        logger.warning("getMigratedDocuments failed: %s", exc)
        body = {}
    for doc in body.get("responseObject") or []:
        doc_id = doc.get("userDocumentDMSRefNo")
        file_name = doc.get("documentFileName")
        if doc_id and file_name and doc_id not in seen_ids:
            seen_ids.add(doc_id)
            docs.append((doc_id, file_name))

    return docs, auth


def scrape_and_download(
    reg_number, detail_id, auth: session_mod.AuthSession
) -> session_mod.AuthSession:
    """Returns the (possibly refreshed) auth session for the caller to reuse."""
    out_dir = utils.project_dir(reg_number, "project_documents")
    out_dir.mkdir(parents=True, exist_ok=True)

    logger.info("Searching for documents in %s...", reg_number)
    docs, auth = collect_documents(auth, detail_id)

    logger.info("Found %d document(s). Starting download...", len(docs))
    dl_report = []
    for doc_id, file_name in docs:
        status, auth = download_pdf(auth, doc_id, file_name, out_dir)
        dl_report.append((file_name, status))
        logger.info("  %s: %s", status, file_name)

    print("\n" + "=" * 60)
    print(f"DOWNLOAD REPORT: {reg_number}")
    print("=" * 60)
    for name, stat in dl_report:
        print(f"{name[:45]:<45} | {stat}")
    print("=" * 60 + "\n")

    return auth


def scrape_reg_numbers(
    reg_numbers: list[str], auth: session_mod.AuthSession | None = None
) -> session_mod.AuthSession | None:
    """Shared driving loop over already_done()/scrape_and_download(),
    reused by both this script's main() and scraper/pipeline.py. auth is
    bootstrapped lazily (only once there's confirmed work to do) unless the
    caller already has one to reuse."""
    reg_numbers = [r for r in reg_numbers if not already_done(r)]
    logger.info("Processing %d registration number(s)", len(reg_numbers))
    if not reg_numbers:
        logger.info("Nothing to do.")
        return auth

    if auth is None:
        auth = session_mod.get_session()
    for reg_number in reg_numbers:
        detail_id = lookup_detail_id(reg_number)
        if not detail_id:
            logger.error(
                "No detail_id found for %s in %s, skipping",
                reg_number,
                utils.LISTING_CSV.name,
            )
            continue
        try:
            auth = scrape_and_download(reg_number, detail_id, auth)
        except Exception:
            logger.exception("Unhandled error scraping %s", reg_number)
    return auth


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--reg",
        nargs="+",
        metavar="REG_NUMBER",
        help="Download documents for specific registration numbers",
    )
    group.add_argument(
        "--all",
        action="store_true",
        help="Download documents for every registration number in the listing",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.reg:
        reg_numbers = args.reg
    elif args.all:
        reg_numbers = registration_numbers_from_listing()
    elif PINCODES:
        reg_numbers = registration_numbers_from_listing(pincodes=PINCODES)
    else:
        reg_numbers = registration_numbers_from_listing()

    scrape_reg_numbers(reg_numbers)

    logger.info(
        "Extraction complete. Check each registration's project_documents/ "
        "subfolder under '%s'.",
        utils.DUMPING_ZONE,
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    main()
