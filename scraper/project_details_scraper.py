"""
Direct API scrape of MahaRERA 'View Details' project data - registration
numbers are pulled from dumping_zone/projects_info/maharera_projects_listing.csv
(the project's own detail_id is looked up from the same file, since the API
is keyed by that numeric id, not the registration number).

Most of these endpoints 401 without the session's JWT bearer token (verified
live - only a couple like getProjectGeneralDetailsByProjectId and
getComplaintDetailsByProjectId are public), so calls go through the
authenticated session from scraper/session.py rather than plain `requests`.

Usage:
    venv/bin/python -m scraper.project_details_scraper --reg P51800000165 P52100000001
    venv/bin/python -m scraper.project_details_scraper --limit 20
    venv/bin/python -m scraper.project_details_scraper --all

Edit the PINCODES constant below to scrape every registration number in the
listing for a set of postal codes (uncapped); it's used whenever --reg/--all
aren't passed.
"""

import argparse
import csv
import json
import logging
import sys
from pathlib import Path

import pandas as pd

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scraper import session as session_mod
from scraper import utils

logger = logging.getLogger(__name__)

API_BASE = "https://maharerait.maharashtra.gov.in/api"

REG_SVC = (
    "maha-rera-public-view-project-registration-service/public/projectregistartion"
)
COMP_SVC = "maha-rera-complaint-management-service/complaint"
APP_SVC = "maha-rera-appeal-service/reatappeal"
PROM_SVC = "maha-rera-promoter-management-service/promoter"

PROJECT_ID_ENDPOINTS = [
    (REG_SVC, "getProjectGeneralDetailsByProjectId"),
    (REG_SVC, "getStatusForProjectPreview"),
    (REG_SVC, "getProjectAndAssociatedPromoterDetails"),
    (REG_SVC, "getProjectCurrentStatus"),
    (REG_SVC, "getProjectLandHeaderDetails"),
    (REG_SVC, "getProjectLandAddressDetails"),
    (REG_SVC, "getProjectLandCCDetailsResponse"),
    (REG_SVC, "getMigratedDocuments"),
    (REG_SVC, "getBuildingWingUnitSummary"),
    (REG_SVC, "getBuildingFloorSummaryByFloorType"),
    (REG_SVC, "getProjectNAPlotDetails"),
    (REG_SVC, "getBuildingWingsActivityDetails"),
    (REG_SVC, "getBuildingWingsCostEstimation"),
    (REG_SVC, "getComplaintDetailsByProjectId"),
    (REG_SVC, "getAgentByProjectId"),
    (REG_SVC, "getProjectLitigationDetails"),
    (REG_SVC, "getLegalInvestorDetails"),
    (REG_SVC, "getProjectGeneralPlanSummary"),
    (REG_SVC, "getProjectPreviousExtensionDetails"),
    (REG_SVC, "getBlankBuildingWingsParkingDetails"),
    (REG_SVC, "getProjectLandOwnerDetails"),
    (REG_SVC, "getMigratedBuildingDetails"),
    (REG_SVC, "fetchProjectEncumbranceDeclarationDetails"),
    (REG_SVC, "getProjectLegalGeoTaggingDetailByProjectId"),
    (REG_SVC, "getProjectPromoterBankDetails"),
    (REG_SVC, "getProjectPhase"),
    (REG_SVC, "getProjectMCGMDocuments"),
    (REG_SVC, "getProjectSpocMapping"),
    (REG_SVC, "getPromoterSpocDetails"),
    (REG_SVC, "getQPRDocsForAdmin"),
    (COMP_SVC, "getComplaintByProjectId"),
    (APP_SVC, "getAppealDetailsPublicView"),
]

USER_PROFILE_ENDPOINTS = [
    (REG_SVC, "fetchPromoterGeneralDetails"),
    (REG_SVC, "getPromoterAddressDetails"),
    (REG_SVC, "getProjectSroDetails"),
    (PROM_SVC, "getPromoterPastExpProject"),
]

DOCUMENT_GROUPS = range(1, 8)

# Postal codes to filter registration numbers by (used unless --reg/--all is
# passed). Every matching registration number in the listing is scraped, no
# --limit cap applied.
PINCODES = ["40054"]


def registration_numbers_from_listing(
    limit: int | None = None, pincodes: list[str] | None = None
) -> list[str]:
    """Unique registration numbers from projects_info, in listing order.

    If pincodes is given, every matching registration number is returned
    (limit is ignored) rather than capping the result.
    """
    pincode_set = set(pincodes) if pincodes else None
    seen = set()
    reg_numbers = []
    with open(utils.LISTING_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            reg = (row.get("registration_number") or "").strip()
            if not reg or reg in seen:
                continue
            if pincode_set is not None:
                if (row.get("pincode") or "").strip() not in pincode_set:
                    continue
            else:
                if limit and len(reg_numbers) >= limit:
                    break
            seen.add(reg)
            reg_numbers.append(reg)
    return reg_numbers


def lookup_detail_id(reg_number: str) -> str | None:
    """The API is keyed by the internal numeric detail_id, not the
    registration number - see utils.LISTING_CSV."""
    with open(utils.LISTING_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("registration_number") == reg_number:
                return row.get("detail_id")
    return None


def already_done(reg_number: str) -> bool:
    out_path = (
        utils.project_dir(reg_number, "project_details")
        / f"{reg_number}_direct_data.csv"
    )
    return out_path.exists()


def flatten(prefix, value, out):
    if isinstance(value, dict):
        for k, v in value.items():
            flatten(f"{prefix}_{k}", v, out)
    elif isinstance(value, list):
        out[prefix] = json.dumps(value, default=str) if value else ""
    else:
        out[prefix] = value


def call(auth, service: str, endpoint: str, payload: dict):
    url = f"{API_BASE}/{service}/{endpoint}"
    return session_mod.api_call(auth, url, payload)


def scrape_project_data(auth: session_mod.AuthSession, reg_number: str, detail_id: str):
    """Returns (row, auth) - auth may have been refreshed if the session
    was rejected mid-fetch."""
    logger.info("Direct API scraping for %s (id: %s)", reg_number, detail_id)
    all_data = {"registration_number": reg_number, "detail_id": detail_id}
    status_report = []

    service, endpoint = REG_SVC, "getProjectGeneralDetailsByProjectId"
    try:
        body, auth = call(auth, service, endpoint, {"projectId": detail_id})
        status_report.append((endpoint, "SUCCESS"))
    except Exception as exc:
        status_report.append((endpoint, f"FAILED: {exc}"))
        body = {}

    data = body.get("responseObject")
    upid = None
    if data:
        flatten("base", data, all_data)
        upid = data.get("userProfileId")

    for svc, ep in PROJECT_ID_ENDPOINTS:
        if ep == "getProjectGeneralDetailsByProjectId":
            continue
        try:
            body, auth = call(auth, svc, ep, {"projectId": detail_id})
            status_report.append((ep, "SUCCESS"))
        except Exception as exc:
            status_report.append((ep, f"FAILED: {exc}"))
            continue
        flatten(ep, body.get("responseObject"), all_data)

    if upid:
        for svc, ep in USER_PROFILE_ENDPOINTS:
            payload = (
                {"projectId": detail_id, "userProfileId": upid}
                if svc == REG_SVC
                else {"userProfileId": upid}
            )
            try:
                body, auth = call(auth, svc, ep, payload)
                status_report.append((ep, "SUCCESS"))
            except Exception as exc:
                status_report.append((ep, f"FAILED: {exc}"))
                continue
            flatten(ep, body.get("responseObject"), all_data)

    for group in DOCUMENT_GROUPS:
        ep_name = f"getUploadedDocuments_Group{group}"
        try:
            body, auth = call(
                auth,
                REG_SVC,
                "getUploadedDocuments",
                {"projectId": detail_id, "documentTypeGroupId": group},
            )
            status_report.append((ep_name, "SUCCESS"))
        except Exception as exc:
            status_report.append((ep_name, f"FAILED: {exc}"))
            continue
        flatten(ep_name, body.get("responseObject"), all_data)

    print("\n" + "=" * 60)
    print(f"REPORT: {reg_number}")
    print("=" * 60)
    for ep, status in status_report:
        print(f"{ep:<45} | {status}")
    print("=" * 60 + "\n")

    return all_data, auth


def scrape_and_save(
    auth: session_mod.AuthSession, reg_number: str
) -> session_mod.AuthSession:
    detail_id = lookup_detail_id(reg_number)
    if not detail_id:
        logger.error(
            "No detail_id found for %s in %s, skipping",
            reg_number,
            utils.LISTING_CSV.name,
        )
        return auth

    row, auth = scrape_project_data(auth, reg_number, detail_id)

    out_dir = utils.project_dir(reg_number, "project_details")
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"{reg_number}_direct_data.csv"
    pd.DataFrame([row]).to_csv(csv_path, index=False)
    logger.info("Saved %s", csv_path)
    return auth


def scrape_reg_numbers(
    reg_numbers: list[str], auth: session_mod.AuthSession | None = None
) -> session_mod.AuthSession | None:
    """Shared driving loop over already_done()/scrape_and_save(), reused by
    both this script's main() and scraper/pipeline.py. auth is bootstrapped
    lazily (only once there's confirmed work to do) unless the caller
    already has one to reuse."""
    reg_numbers = [r for r in reg_numbers if not already_done(r)]
    logger.info("Processing %d registration number(s)", len(reg_numbers))
    if not reg_numbers:
        logger.info("Nothing to do.")
        return auth

    if auth is None:
        auth = session_mod.get_session()
    for reg_number in reg_numbers:
        try:
            auth = scrape_and_save(auth, reg_number)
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
        help="Scrape specific registration numbers",
    )
    group.add_argument(
        "--all",
        action="store_true",
        help="Scrape every registration number in the listing",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Cap on registration numbers pulled from the listing (default: 50); "
        "ignored with --reg, --all, or the PINCODES constant",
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
        reg_numbers = registration_numbers_from_listing(limit=args.limit)

    scrape_reg_numbers(reg_numbers)

    logger.info(
        "Extraction complete. Check each registration's project_details/ "
        "subfolder under '%s'.",
        utils.DUMPING_ZONE,
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    main()
