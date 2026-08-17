"""
Bootstraps and caches an authenticated session for the MahaRERA public-view
API by solving the project-view CAPTCHA once via a real browser, then lets
callers reuse the resulting session cookie + JWT access token for fast,
browser-free `requests` calls.

A genuine CAPTCHA solve still happens every time the session needs
(re-)establishing - nothing here bypasses or forges a credential. It just
carries a legitimately-earned session forward so dozens of follow-up API
calls per project don't each need a fresh browser round-trip. Any valid
project's CAPTCHA unlocks the same session for every other project, so one
solve is enough to bootstrap - see BOOTSTRAP_DETAIL_ID.
"""

import base64
import json
import logging
import time
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

from scraper import utils

logger = logging.getLogger(__name__)

SESSION_CACHE_PATH = utils.SCRATCH_DIR / "session_cache.json"
BOOTSTRAP_DETAIL_ID = "1"
TOKEN_EXPIRY_BUFFER_SECONDS = 120

COMMON_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
}


class AuthSession:
    def __init__(self, cookies: list[dict], access_token: str, expires_at: float, user_agent: str):
        self.cookies = cookies
        self.access_token = access_token
        self.expires_at = expires_at
        self.user_agent = user_agent

    def is_valid(self) -> bool:
        return time.time() < (self.expires_at - TOKEN_EXPIRY_BUFFER_SECONDS)

    def requests_session(self) -> requests.Session:
        sess = requests.Session()
        for c in self.cookies:
            sess.cookies.set(c["name"], c["value"], domain=c.get("domain"), path=c.get("path", "/"))
        sess.headers.update(COMMON_HEADERS)
        sess.headers["User-Agent"] = self.user_agent
        sess.headers["Authorization"] = f"Bearer {self.access_token}"
        return sess

    def to_dict(self) -> dict:
        return {
            "cookies": self.cookies,
            "access_token": self.access_token,
            "expires_at": self.expires_at,
            "user_agent": self.user_agent,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "AuthSession":
        return cls(data["cookies"], data["access_token"], data["expires_at"], data["user_agent"])


def _decode_jwt_exp(token: str) -> float:
    payload_b64 = token.split(".")[1]
    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    payload = json.loads(base64.urlsafe_b64decode(padded))
    return float(payload["exp"])


def bootstrap_session() -> AuthSession:
    """Solves the gate CAPTCHA once via a real browser and returns a fresh
    AuthSession. Raises RuntimeError if the captcha can't be solved or the
    login response wasn't captured."""
    url = utils.VIEW_URL_TEMPLATE.format(detail_id=BOOTSTRAP_DETAIL_ID)
    auth_body: dict = {}

    with sync_playwright() as p:
        browser, context, page = utils.launch_browser(p)
        try:
            page.on(
                "response",
                lambda res: auth_body.update(body=res.json())
                if "authenticatePublic" in res.url
                else None,
            )

            logger.info("Bootstrapping session via captcha solve...")
            page.goto(url, wait_until="domcontentloaded", timeout=utils.NAV_TIMEOUT_MS)
            page.wait_for_timeout(1_000)

            downloads = utils.SimpleNamespace(count=0)
            if not utils.solve_gate_captcha(page, downloads):
                raise RuntimeError(
                    f"Could not solve bootstrap captcha after {utils.MAX_CAPTCHA_ATTEMPTS} tries"
                )

            page.wait_for_load_state("networkidle", timeout=utils.NETWORKIDLE_TIMEOUT_MS)

            if "body" not in auth_body:
                raise RuntimeError("Captcha solved but no authenticatePublic response was captured")

            access_token = auth_body["body"]["responseObject"]["accessToken"]
            cookies = context.cookies()
            user_agent = page.evaluate("() => navigator.userAgent")
        finally:
            browser.close()

    expires_at = _decode_jwt_exp(access_token)
    logger.info("Session bootstrapped, valid for %.0f more seconds", expires_at - time.time())
    return AuthSession(cookies, access_token, expires_at, user_agent)


def get_session(force_refresh: bool = False) -> AuthSession:
    """Loads a cached session from disk if still valid, else bootstraps a
    fresh one and caches it for the next run."""
    if not force_refresh and SESSION_CACHE_PATH.exists():
        try:
            cached = AuthSession.from_dict(json.loads(SESSION_CACHE_PATH.read_text()))
            if cached.is_valid():
                logger.info(
                    "Reusing cached session (valid for %.0f more seconds)",
                    cached.expires_at - time.time(),
                )
                return cached
        except Exception:
            logger.warning("Could not load cached session, bootstrapping a fresh one")

    session = bootstrap_session()
    save_session(session)
    return session


def save_session(session: AuthSession) -> None:
    SESSION_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    SESSION_CACHE_PATH.write_text(json.dumps(session.to_dict()))


def api_call(auth: AuthSession, url: str, payload: dict, max_retries: int = 3) -> tuple[dict, AuthSession]:
    """POSTs to a MahaRERA API endpoint using the given session. If the
    session has been invalidated server-side (a 401), transparently
    re-bootstraps once and retries. Returns (response_json, current_auth) -
    callers should keep using the returned auth for subsequent calls, since
    it may have been refreshed."""
    last_exc: Exception | None = None
    for attempt in range(1, max_retries + 1):
        sess = auth.requests_session()
        try:
            resp = sess.post(url, json=payload, timeout=30)
            if resp.status_code == 401:
                logger.warning("Session rejected (401), re-bootstrapping")
                auth = bootstrap_session()
                save_session(auth)
                continue
            resp.raise_for_status()
            return resp.json(), auth
        except requests.RequestException as exc:
            last_exc = exc
            time.sleep(2 * attempt)
    raise RuntimeError(f"API call to {url} failed after {max_retries} attempts: {last_exc}")
