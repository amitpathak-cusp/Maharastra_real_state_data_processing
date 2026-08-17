"""
Shared helpers for the MahaRERA CAPTCHA-gated project-view scrapers
(project_application_scraper.py, and the session bootstrap in session.py
used by project_details_scraper.py / projects_document_processor.py).
"""

import csv
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytesseract
from PIL import Image, ImageEnhance
from playwright.sync_api import Page

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger(__name__)

pytesseract.pytesseract.tesseract_cmd = r"/usr/bin/tesseract"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DUMPING_ZONE = PROJECT_ROOT / "dumping_zone"
LISTING_CSV = DUMPING_ZONE / "projects_info" / "maharera_projects_listing.csv"
FAILED_CSV = DUMPING_ZONE / "projects_info" / "maharera_failed_applications.csv"

# Scratch space for the in-progress captcha screenshot - not a deliverable,
# so it stays out of dumping_zone.
SCRATCH_DIR = Path("maharera_data")
CAPTCHA_PATH = SCRATCH_DIR / "captcha_temp.png"

VIEW_URL_TEMPLATE = (
    "https://maharerait.maharashtra.gov.in/public/project/view/{detail_id}"
)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:127.0) Gecko/20100101 Firefox/127.0"
)
ALERT_OK_SELECTOR = "#verticalycentered button:has-text('Ok')"

DEFAULT_LIMIT = 10
MAX_CAPTCHA_ATTEMPTS = 15
CAPTCHA_MIN_LENGTH = 4
NAV_TIMEOUT_MS = 60_000
NETWORKIDLE_TIMEOUT_MS = 30_000
SUBMIT_CLICK_TIMEOUT_MS = 5_000
SHORT_WAIT_MS = 500
POST_SUBMIT_WAIT_MS = 1_500


def sanitize_folder_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', "_", name).strip() or "unknown"


def project_dir(reg_number: str, category: str) -> Path:
    """dumping_zone/<reg_number>/<category>/ - the shared per-registration
    output layout (certificate, project_documents, project_application,
    project_details)."""
    return DUMPING_ZONE / sanitize_folder_name(reg_number) / category


def append_failed(reg_number: str, target: str, reason: str) -> None:
    write_header = not FAILED_CSV.exists()
    with open(FAILED_CSV, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f, fieldnames=["registration_number", "target", "reason"]
        )
        if write_header:
            writer.writeheader()
        writer.writerow(
            {"registration_number": reg_number, "target": target, "reason": reason}
        )


def solve_captcha(page: Page) -> str:
    """Screenshot the captcha canvas and OCR it: 3x scaling + high-contrast
    binarization, restricted to the site's alphanumeric charset."""
    try:
        alert = page.locator(ALERT_OK_SELECTOR)
        if alert.count() and alert.is_visible():
            alert.click()
            page.wait_for_timeout(SHORT_WAIT_MS)

        canvas = page.locator("#captcahCanvas")
        canvas.wait_for(state="visible", timeout=10_000)
        canvas.screenshot(path=str(CAPTCHA_PATH))

        img = Image.open(CAPTCHA_PATH).convert("L")
        img = img.resize((img.width * 3, img.height * 3), Image.Resampling.LANCZOS)
        img = ImageEnhance.Contrast(img).enhance(4)
        img = img.point(lambda p: 255 if p > 150 else 0)

        text = pytesseract.image_to_string(
            img,
            config="--oem 3 --psm 7 -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
        )
        return "".join(filter(str.isalnum, text))
    except Exception:
        logger.exception("OCR failed while solving captcha")
        return ""


def solve_gate_captcha(page: Page, downloads: SimpleNamespace) -> bool:
    """The project view page (both plain and ?isOriginal=true) is gated by a
    CAPTCHA that blocks all content until solved - it appears immediately on
    load, not after clicking anything, and the submit button reads 'Submit'.

    On the plain view page, #validateCaptcha disappears once solved. On the
    ?isOriginal=true page it never disappears (it stays in the DOM, visible)
    even though the submit already worked - so a new download firing is
    treated as an equally valid success signal there, to avoid resubmitting
    (and re-downloading the same PDF) MAX_CAPTCHA_ATTEMPTS times over. Pass a
    SimpleNamespace(count=0) that never gets incremented for pages with no
    downloads to trigger - the #validateCaptcha check still applies there."""
    starting_downloads = downloads.count
    for attempt in range(1, MAX_CAPTCHA_ATTEMPTS + 1):
        code = solve_captcha(page)
        if len(code) < CAPTCHA_MIN_LENGTH:
            page.locator(".cpt-btn").click()
            page.wait_for_timeout(SHORT_WAIT_MS)
            continue

        logger.info("Attempt %d: OCR -> %s", attempt, code)
        page.locator("input[name='captcha']").fill(code)
        try:
            page.locator("button:has-text('Submit')").click(
                timeout=SUBMIT_CLICK_TIMEOUT_MS
            )
        except Exception as exc:
            # The app's own loading overlay sometimes still intercepts the
            # click right after a page load - just retry the attempt.
            logger.warning("Submit click failed, retrying: %s", exc)
            page.wait_for_timeout(1_000)
            continue
        page.wait_for_timeout(POST_SUBMIT_WAIT_MS)

        alert = page.locator(ALERT_OK_SELECTOR)
        if alert.count() and alert.is_visible():
            alert.click()
            page.locator(".cpt-btn").click()
            page.wait_for_timeout(SHORT_WAIT_MS)
            continue

        if downloads.count > starting_downloads:
            return True

        if (
            page.locator("#validateCaptcha").count() == 0
            or not page.locator("#validateCaptcha").is_visible()
        ):
            return True

    return False


def launch_browser(playwright):
    """Firefox, non-headless, with slow_mo - stays under the site's anti-bot
    radar. Returns (browser, context, page); caller is responsible for
    browser.close() (use try/finally)."""
    browser = playwright.firefox.launch(headless=True, slow_mo=400)
    context = browser.new_context(user_agent=USER_AGENT, accept_downloads=True)
    page = context.new_page()
    return browser, context, page


def ensure_dirs(*dirs: Path) -> None:
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)
