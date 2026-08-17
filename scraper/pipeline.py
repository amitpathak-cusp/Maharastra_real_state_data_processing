"""
Run the MahaRERA scrapers back-to-back for a set of postal codes:
  1. certificate_scraper          - Certificate / Extension Certificate PDFs
  2. project_details_scraper      - full "View Details" data as one CSV per project
  3. projects_document_processor  - every uploaded/migrated document PDF
  4. project_application_scraper  - Original Application PDF, CAPTCHA-gated
                                     browser flow, falling back to full detail
                                     extraction when no PDF exists

Steps 2-4 all reuse one bootstrapped session (see scraper/session.py) - only
the first of them to actually need it pays for the real CAPTCHA solve; the
rest reuse the same in-memory AuthSession.

listed_projects_scraper.py is NOT part of this pipeline - its data source
(maharerait.mahaonline.gov.in) is decommissioned and it has no working
replacement in this repo (see its own module docstring).

This pipeline does not scrape the project listing itself - it relies on
dumping_zone/projects_info/maharera_projects_listing.csv already existing,
and errors out if it doesn't.

Usage:
    venv/bin/python -m scraper.pipeline --pincode 441108
    venv/bin/python -m scraper.pipeline --pincode 441108 440001

Edit the PINCODES constant below to run for a fixed set of postal codes by
default; it's used whenever --pincode isn't passed.
"""

import argparse
import logging

from scraper import certificate_scraper, utils
from scraper import projects_document_processor as documents_scraper
from scraper import session as session_mod
from scraper import project_details_scraper as details_scraper
from scraper import project_application_scraper as application_scraper

logger = logging.getLogger(__name__)

# Postal codes to run the pipeline for (used unless --pincode is passed).
PINCODES: list[str] = ["40054"]


def run_pipeline(pincodes: list[str]) -> None:
    if not utils.LISTING_CSV.exists():
        raise RuntimeError(f"{utils.LISTING_CSV} not found - scrape the listing first")

    logger.info("Step 1/4: certificate_scraper for pincode(s) %s", pincodes)
    certificate_scraper.scrape_all(pincodes=pincodes)

    utils.ensure_dirs(utils.SCRATCH_DIR)
    auth = None

    logger.info("Step 2/4: project_details_scraper for pincode(s) %s", pincodes)
    reg_numbers = details_scraper.registration_numbers_from_listing(pincodes=pincodes)
    auth = details_scraper.scrape_reg_numbers(reg_numbers, auth)

    logger.info("Step 3/4: projects_document_processor for pincode(s) %s", pincodes)
    reg_numbers = documents_scraper.registration_numbers_from_listing(pincodes=pincodes)
    auth = documents_scraper.scrape_reg_numbers(reg_numbers, auth)

    logger.info(
        "Step 4/4: project_application_scraper for pincode(s) %s", pincodes
    )
    reg_numbers = application_scraper.registration_numbers_from_listing(
        pincodes=pincodes
    )
    auth = auth or session_mod.get_session()
    application_scraper.scrape_reg_numbers(reg_numbers, auth)

    logger.info("Pipeline complete for pincode(s) %s. Check dumping_zone/.", pincodes)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--pincode",
        nargs="+",
        metavar="PINCODE",
        help="Postal code(s) to run the whole pipeline for (overrides the "
        "PINCODES constant)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    pincodes = args.pincode or PINCODES
    if not pincodes:
        raise SystemExit(
            "No pincodes given: pass --pincode or set the PINCODES constant"
        )
    run_pipeline(pincodes)


if __name__ == "__main__":
    main()
