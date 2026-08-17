"""
Solve the CAPTCHA gate on the MahaRERA 'View Original Application' project-
view page (?isOriginal=true) and save the PDF under
dumping_zone/<reg_number>/project_application/.

Once the CAPTCHA is solved the site surfaces the PDF one of three ways
depending on the project: as a native browser download (download handler),
opened inline in a new tab (a blob: URL page), or opened in a new popup
window (also a blob: URL page, just with window chrome) - the last two are
indistinguishable to Playwright, both arrive as a new Page on the same
browser context.

Some projects genuinely have no original-application PDF on file - for
those, this falls back to the full project-detail extraction from
scraper/project_details_scraper.py so the project isn't left with nothing,
still saving under this scraper's own
dumping_zone/<reg_number>/project_application/ folder.

Usage:
    Specific registration numbers:
        venv/bin/python -m scraper.project_application_scraper --reg P50500000005 P52100000001

    First N (unprocessed) registration numbers in the listing (default):
        venv/bin/python -m scraper.project_application_scraper --limit 20

    Every registration number in the listing (resumable - skips projects
    that already have a PDF):
        venv/bin/python -m scraper.project_application_scraper --all

Edit the PINCODES constant below to scrape every registration number in the
listing for a set of postal codes (uncapped); it's used whenever --reg/--all
aren't passed.
"""

import argparse
import base64
import csv
import logging
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

# Allow `python3 project_application_scraper.py` directly (not just
# `python3 -m scraper.project_application_scraper`) by putting the
# project root on sys.path so `from scraper import utils` resolves either way.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scraper import session as session_mod
from scraper import project_details_scraper as details_scraper
from scraper import utils

logger = logging.getLogger(__name__)

# Postal codes to filter registration numbers by (used unless --reg/--all is
# passed). Every matching registration number in the listing is scraped, no
# --limit cap applied.
PINCODES: list[str] = ["40054"]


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
    """The project view URL is keyed by the internal numeric detail_id, not
    the registration number - using the reg number directly makes the
    backend's getStatusForProjectPreview call fail with a 400/500."""
    with open(utils.LISTING_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("registration_number") == reg_number:
                return row.get("detail_id")
    return None


POST_DOWNLOAD_TRIGGER_WAIT_MS = 5_000


def make_pdf_download_handler(reg_number: str, downloads: SimpleNamespace):
    """This page auto-triggers its PDFs as blob: downloads once the gate
    CAPTCHA is solved - they never show up as a network response with a pdf
    content-type, so they must be caught via the download event instead of
    sniffing responses."""

    def handler(download):
        try:
            out_dir = utils.project_dir(reg_number, "project_application")
            out_dir.mkdir(parents=True, exist_ok=True)
            filename = f"{int(time.time() * 1000)}.pdf"
            download.save_as(out_dir / filename)
            downloads.count += 1
            logger.info("Saved PDF: %s", filename)
        except Exception:
            logger.exception("Failed to save a triggered PDF download")

    return handler


def make_new_tab_handler(reg_number: str, downloads: SimpleNamespace):
    """Some projects surface the PDF as an inline blob: URL in a new tab or
    popup window instead of a native download - Playwright reports both the
    same way, as a new Page on the browser context, so grab the PDF bytes
    directly via fetch() inside that page rather than waiting for a download
    event that will never fire for an inline view."""

    def handler(new_page):
        try:
            new_page.wait_for_load_state("domcontentloaded", timeout=15_000)
        except Exception:
            pass

        try:
            url = new_page.url
            # window.open() often creates the tab as about:blank and
            # navigates it to the real blob: URL a beat later (or the site
            # closes the placeholder itself if it decided to use a plain
            # download instead) - give it a little extra time before
            # concluding there's nothing there.
            for _ in range(10):
                if new_page.is_closed() or url not in ("", "about:blank"):
                    break
                new_page.wait_for_timeout(300)
                url = new_page.url

            if new_page.is_closed() or url in ("", "about:blank"):
                logger.debug(
                    "New tab/window opened for %s never navigated anywhere "
                    "(likely a throwaway popup)",
                    reg_number,
                )
                return

            if url.startswith("blob:"):
                b64 = new_page.evaluate(
                    """async (url) => {
                        const res = await fetch(url);
                        const buf = await res.arrayBuffer();
                        const bytes = new Uint8Array(buf);
                        let binary = '';
                        const chunkSize = 0x8000;
                        for (let i = 0; i < bytes.length; i += chunkSize) {
                            binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize));
                        }
                        return btoa(binary);
                    }""",
                    url,
                )
                pdf_bytes = base64.b64decode(b64)
            elif url.startswith("http"):
                resp = new_page.context.request.get(url)
                pdf_bytes = resp.body() if resp.ok else b""
            else:
                pdf_bytes = b""

            if pdf_bytes[:4] != b"%PDF":
                logger.warning(
                    "New tab/window opened for %s but no PDF found (url=%s)",
                    reg_number,
                    url,
                )
                return

            out_dir = utils.project_dir(reg_number, "project_application")
            out_dir.mkdir(parents=True, exist_ok=True)
            filename = f"{int(time.time() * 1000)}.pdf"
            (out_dir / filename).write_bytes(pdf_bytes)
            downloads.count += 1
            logger.info("Saved PDF from new tab/window: %s", filename)
        except PlaywrightError:
            # The placeholder popup closed itself mid-poll (the site fell
            # back to a plain download instead) - not a real failure.
            logger.debug(
                "New tab/window for %s closed before it could be read", reg_number
            )
        except Exception:
            logger.exception("Failed to save PDF opened in a new tab/window")
        finally:
            try:
                new_page.close()
            except Exception:
                pass

    return handler


def already_done(reg_number: str) -> bool:
    out_dir = utils.project_dir(reg_number, "project_application")
    if not out_dir.is_dir():
        return False
    if any(out_dir.glob("*.pdf")):
        return True
    # Projects with no original-application PDF fall back to the full
    # detail extraction instead - recognize that artifact too.
    return (out_dir / f"{reg_number}_direct_data.csv").exists()


def save_full_details_as_fallback(
    auth: session_mod.AuthSession, reg_number: str, detail_id: str
) -> session_mod.AuthSession:
    """No original-application PDF exists for this project - extract the
    full project details instead (same data project_details_scraper.py
    produces) so the project isn't left with nothing, but keep it under this
    scraper's own project_application/ folder rather than project_details/."""
    row, auth = details_scraper.scrape_project_data(auth, reg_number, detail_id)

    out_dir = utils.project_dir(reg_number, "project_application")
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"{reg_number}_direct_data.csv"
    pd.DataFrame([row]).to_csv(csv_path, index=False)
    logger.info("Saved %s", csv_path)
    return auth


def scrape_original_application(
    reg_number: str, auth: session_mod.AuthSession
) -> session_mod.AuthSession:
    detail_id = lookup_detail_id(reg_number)
    if not detail_id:
        logger.error(
            "No detail_id found for %s in %s", reg_number, utils.LISTING_CSV.name
        )
        utils.append_failed(
            reg_number, "View Original Application", "no detail_id in listing CSV"
        )
        return auth

    url = f"{utils.VIEW_URL_TEMPLATE.format(detail_id=detail_id)}?isOriginal=true"
    downloads = SimpleNamespace(count=0)

    with sync_playwright() as p:
        browser, context, page = utils.launch_browser(p)
        try:
            page.on("download", make_pdf_download_handler(reg_number, downloads))
            context.on("page", make_new_tab_handler(reg_number, downloads))

            logger.info(
                "Starting registration %s (detail_id=%s)", reg_number, detail_id
            )
            try:
                page.goto(
                    url, wait_until="domcontentloaded", timeout=utils.NAV_TIMEOUT_MS
                )
            except Exception as exc:
                logger.error("Navigation failed: %s", exc)
                utils.append_failed(
                    reg_number, "View Original Application", f"navigation failed: {exc}"
                )
                return auth

            page.wait_for_timeout(1_000)

            if not utils.solve_gate_captcha(page, downloads):
                logger.error(
                    "Failed to solve captcha after %d tries", utils.MAX_CAPTCHA_ATTEMPTS
                )
                utils.append_failed(
                    reg_number, "View Original Application", "captcha not solved"
                )
                return auth

            logger.info("CAPTCHA solved")
            try:
                page.wait_for_load_state(
                    "networkidle", timeout=utils.NETWORKIDLE_TIMEOUT_MS
                )
            except Exception:
                pass

            # Give any auto-triggered PDF downloads time to fire.
            page.wait_for_timeout(POST_DOWNLOAD_TRIGGER_WAIT_MS)
        finally:
            browser.close()

    if downloads.count == 0:
        logger.warning(
            "No PDF download fired for %s, falling back to full detail extraction",
            reg_number,
        )
        utils.append_failed(
            reg_number, "View Original Application", "no PDF download fired"
        )
        auth = save_full_details_as_fallback(auth, reg_number, detail_id)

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
        default=utils.DEFAULT_LIMIT,
        help=f"Cap on registration numbers pulled from the listing (default: {utils.DEFAULT_LIMIT}); "
        "ignored with --reg, --all, or the PINCODES constant",
    )
    return parser.parse_args()


def scrape_reg_numbers(
    reg_numbers: list[str], auth: session_mod.AuthSession
) -> session_mod.AuthSession:
    """Shared driving loop over already_done()/scrape_original_application(),
    reused by both this script's main() and scraper/pipeline.py."""
    for reg_number in reg_numbers:
        if already_done(reg_number):
            logger.info("Skipping %s (already scraped)", reg_number)
            continue
        try:
            auth = scrape_original_application(reg_number, auth)
        except Exception:
            logger.exception("Unhandled error scraping %s", reg_number)
            utils.append_failed(
                reg_number, "View Original Application", "unhandled exception, see log"
            )
    return auth


def main() -> None:
    utils.ensure_dirs(utils.SCRATCH_DIR)

    args = parse_args()
    if args.reg:
        reg_numbers = args.reg
    elif args.all:
        reg_numbers = registration_numbers_from_listing()
    elif PINCODES:
        reg_numbers = registration_numbers_from_listing(pincodes=PINCODES)
    else:
        reg_numbers = registration_numbers_from_listing(limit=args.limit)

    logger.info("Processing %d registration number(s)", len(reg_numbers))

    auth = session_mod.get_session()
    auth = scrape_reg_numbers(reg_numbers, auth)

    logger.info(
        "Extraction complete. Check each registration's project_application/ "
        "subfolder under '%s'.",
        utils.DUMPING_ZONE,
    )


if __name__ == "__main__":
    # RUN ON SERVER: xvfb-run python3 -m scraper.project_application_scraper
    main()
