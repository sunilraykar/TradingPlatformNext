import json
import logging
import os
from pathlib import Path
from threading import RLock

import requests
from dotenv import load_dotenv
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from selenium.common.exceptions import TimeoutException

load_dotenv()

logger = logging.getLogger(__name__)


def _safe_response_excerpt(response, limit: int = 400) -> str:
    """Return a bounded response excerpt with common credential/token fields redacted."""
    import re

    text = str(getattr(response, "text", "") or "").replace("\n", " ").replace("\r", " ")
    pattern = r"(?i)(authcookie|cookie|token|password|authorization|access_token|refresh_token)(\s*[:=]\s*)[^\s,;}]+"
    return re.sub(pattern, r"\1\2[REDACTED]", text)[:limit]


LOGIN_URL = "https://theautotrender.com/login"
API_BASE_URL = "https://api.theautotrender.com:5959"
SESSION_VALIDATION_ENDPOINTS = (
    "/api/telegram",
    "/api/market-summary",
    "/api/index-price",
    "/api/sectors",
    "/api/announcement",
    "/api/tickers",
    "/api/menu",
)
SESSION_FILE = Path(__file__).resolve().parents[3] / "runtime" / "autotrender" / "session.json"


class AutoTrenderAuth:
    """Authenticate to AutoTrender via its login page and retain its authcookie."""

    def __init__(self) -> None:
        self.session = requests.Session()
        self.authenticated = False
        self._last_validation_all_rejected = False
        self._lock = RLock()
        self._instance_id = f"{os.getpid()}-{id(self):x}"
        logger.info(
            "AutoTrender auth instance created: instance_id=%s session_file=%s",
            self._instance_id,
            SESSION_FILE,
        )

    def login(self) -> dict[str, object]:
        with self._lock:
            if self._restore_saved_cookie():
                if self._validate_session():
                    return {"authenticated": True, "message": "Saved AutoTrender session restored."}
                if self.session.cookies.get("authcookie"):
                    raise RuntimeError(
                        "Unable to verify the saved AutoTrender session because all validation "
                        "endpoints are unavailable. The saved cookie was retained; retry later."
                    )
            username = os.getenv("AUTOTRENDER_USERNAME", "").strip()
            password = os.getenv("AUTOTRENDER_PASSWORD", "")
            if not username or not password:
                raise RuntimeError(
                    "Set AUTOTRENDER_USERNAME and AUTOTRENDER_PASSWORD in backend/.env."
                )

            options = Options()
            options.add_argument("--headless=new")
            options.page_load_strategy = "eager"
            options.add_argument("--window-size=1920,1080")
            options.add_argument("--no-first-run")
            options.add_argument("--no-default-browser-check")
            options.add_argument("--disable-gpu")
            options.add_argument("--no-sandbox")
            options.add_argument("--disable-dev-shm-usage")
            driver = None
            stage = "chrome_startup"
            try:
                logger.info("AutoTrender auth diagnostic: starting headless Chrome login")
                driver = webdriver.Chrome(options=options)
                driver.set_page_load_timeout(20)
                logger.info("AutoTrender auth diagnostic: Chrome started successfully")
                stage = "login_page_navigation"
                try:
                    driver.get(LOGIN_URL)
                except TimeoutException:
                    # The site may continue loading third-party resources after the login form is available.
                    # Stop the load and inspect the page instead of blocking the worker indefinitely.
                    logger.warning("AutoTrender login page navigation exceeded 20s; stopping page load and checking readiness")
                    try:
                        driver.execute_script("window.stop();")
                    except Exception:  # noqa: BLE001
                        pass
                logger.info(
                    "AutoTrender auth diagnostic: login URL navigation completed; "
                    "final_url=%s page_title=%r",
                    driver.current_url,
                    driver.title,
                )
                wait = WebDriverWait(driver, 30)
                stage = "login_page_readiness"

                def page_ready(browser):
                    if "/dashboard" in browser.current_url:
                        return "dashboard"
                    # The current AutoTrender login form uses an email field,
                    # not the legacy "username" field.
                    if browser.find_elements(By.NAME, "email"):
                        return "login"
                    return False

                state = wait.until(page_ready)
                logger.info(
                    "AutoTrender auth diagnostic: login page ready; page_state=%s "
                    "final_url=%s page_title=%r",
                    state,
                    driver.current_url,
                    driver.title,
                )
                if state == "login":
                    stage = "login_form_detection"
                    email_field = wait.until(
                        EC.presence_of_element_located((By.NAME, "email"))
                    )
                    password_field = wait.until(
                        EC.presence_of_element_located((By.NAME, "password"))
                    )
                    logger.info("AutoTrender auth diagnostic: email and password fields detected")
                    stage = "credential_submission"
                    email_field.clear()
                    email_field.send_keys(username)
                    password_field.clear()
                    password_field.send_keys(password)
                    try:
                        terms = driver.find_element(By.NAME, "terms")
                        if not terms.is_selected():
                            driver.execute_script("arguments[0].click();", terms)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("Optional terms checkbox interaction failed: %s", exc)
                    stage = "login_submit"
                    wait.until(
                        EC.element_to_be_clickable((By.CSS_SELECTOR, "button[type='submit']"))
                    ).click()
                    wait.until(lambda browser: "/login" not in browser.current_url)
                    logger.info(
                        "AutoTrender auth diagnostic: submit completed; final_url=%s page_title=%r",
                        driver.current_url,
                        driver.title,
                    )

                stage = "cookie_extraction"
                cookies = driver.execute_cdp_cmd("Network.getAllCookies", {}).get("cookies", [])
                cookie = next((item for item in cookies if item.get("name") == "authcookie"), None)
                if not cookie:
                    raise RuntimeError(
                        "AutoTrender login did not provide authcookie. Check account access or CAPTCHA."
                    )

                logger.info(
                    "AutoTrender auth diagnostic: authcookie captured; domain=%s path=%s "
                    "secure=%s http_only=%s expiry_present=%s",
                    cookie.get("domain"),
                    cookie.get("path", "/"),
                    cookie.get("secure"),
                    cookie.get("httpOnly"),
                    bool(cookie.get("expires")),
                )
                self.session.cookies.clear()
                self.session.cookies.set(
                    "authcookie",
                    cookie["value"],
                    domain=cookie.get("domain"),
                    path=cookie.get("path", "/"),
                )
                self._save_cookie(cookie["value"])
                logger.info(
                    "AutoTrender auth diagnostic: authcookie saved to session store; path=%s",
                    SESSION_FILE,
                )
                self.authenticated = True
                stage = "session_validation"
                if not self._validate_session():
                    if self._last_validation_all_rejected:
                        raise RuntimeError(
                            "AutoTrender rejected the newly captured session on all configured "
                            "validation endpoints. Check backend logs for diagnostics."
                        )
                    raise RuntimeError(
                        "AutoTrender validation endpoints are unavailable. The newly captured "
                        "session cookie was retained; retry validation later."
                    )
                return {"authenticated": True, "message": "AutoTrender login successful."}
            except Exception as exc:
                self.authenticated = False
                logger.exception(
                    "AutoTrender auth diagnostic: login failed at stage=%s "
                    "exception_type=%s current_url=%s page_title=%r",
                    stage,
                    type(exc).__name__,
                    getattr(driver, "current_url", "<browser-not-started>") if driver is not None else "<browser-not-started>",
                    getattr(driver, "title", "<unavailable>") if driver is not None else "<unavailable>",
                )
                if isinstance(exc, RuntimeError):
                    raise
                raise RuntimeError(
                    f"AutoTrender login failed at stage '{stage}': {type(exc).__name__}: {exc}"
                ) from exc
            finally:
                if driver is not None:
                    try:
                        driver.quit()
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("Browser cleanup failed: %s", exc)

    @staticmethod
    def _session_rejection_reason(response) -> str | None:
        """Return the exact classifier rule that considers a response unauthenticated."""
        if response.status_code in (401, 403, 419, 440):
            return f"http_status_{response.status_code}"

        content_type = response.headers.get("Content-Type", "").lower()
        if "text/html" in content_type:
            return "html_content_type"

        # AutoTrender can return an application-level rejection in a successful
        # HTTP response. Do not mistake that payload for an authenticated session.
        try:
            payload = response.json()
        except (ValueError, TypeError):
            payload = None
        if isinstance(payload, dict):
            message = " ".join(
                str(payload.get(key, "")) for key in ("message", "detail", "error", "status")
            ).lower()
            rejection_terms = (
                "session cookie", "invalid session", "session expired",
                "unauthorized", "not authenticated", "authentication required",
                "login required", "invalid token",
            )
            matched_terms = [term for term in rejection_terms if term in message]
            if matched_terms:
                return "json_auth_message:" + ",".join(matched_terms)

        response_url = str(getattr(response, "url", "")).lower()
        if "/login" in response_url:
            return "final_url_contains_login"
        return None

    @staticmethod
    def _response_rejects_session(response) -> bool:
        """Identify explicit upstream authentication failures, including JSON errors."""
        return AutoTrenderAuth._session_rejection_reason(response) is not None

    def get(self, endpoint: str, **kwargs):
        """Fetch an API endpoint, clearing rejected cookies and retrying login once."""
        url = endpoint if endpoint.startswith("http") else API_BASE_URL + endpoint

        # Serialize authentication and requests. Concurrent API calls must not
        # race to restore, delete, or replace the shared captured session cookie.
        with self._lock:
            if not self.authenticated:
                restored = self._restore_saved_cookie()
                if not restored:
                    logger.info("AutoTrender session unavailable; attempting automatic login")
                    self.login()
                elif not self._validate_session():
                    if self.session.cookies.get("authcookie"):
                        raise RuntimeError(
                            "AutoTrender session could not be verified because its validation "
                            "endpoints are unavailable. The saved cookie was retained; retry later."
                        )
                    logger.info("AutoTrender rejected the saved session; attempting automatic login")
                    self.login()

            kwargs.setdefault("timeout", 30)
            response = self.session.get(url, **kwargs)
            rejection_reason = self._session_rejection_reason(response)
            if rejection_reason:
                logger.warning(
                    "AutoTrender rejected the session; clearing cookie and logging in again: "
                    "instance_id=%s pid=%s endpoint=%s status=%s content_type=%s "
                    "final_url=%s reason=%s response_excerpt=%r",
                    self._instance_id,
                    os.getpid(),
                    endpoint,
                    response.status_code,
                    response.headers.get("Content-Type", ""),
                    getattr(response, "url", ""),
                    rejection_reason,
                    _safe_response_excerpt(response),
                )
                self.clear_saved_cookie()
                self.login()
                response = self.session.get(url, **kwargs)
                if self._response_rejects_session(response):
                    self.clear_saved_cookie()
                    raise RuntimeError(
                        "AutoTrender rejected the new session after re-login. "
                        "The captured session cookie was cleared; check AutoTrender credentials or account access."
                    )

            return response

    def is_authenticated(self) -> bool:
        # Status checks share the same lifecycle lock as login, cookie restoration,
        # validation, and API requests. A status poll must not race cookie mutation.
        with self._lock:
            return bool(self.authenticated and self._validate_session())

    def _validate_session(self) -> bool:
        """Validate the saved cookie against sequential AutoTrender API fallbacks."""
        if not self.authenticated and not self.session.cookies.get("authcookie"):
            return False

        self._last_validation_all_rejected = False
        headers = {
            "Accept": "*/*",
            "Origin": "https://theautotrender.com",
            "Referer": "https://theautotrender.com/",
        }
        explicit_rejections = 0

        for endpoint in SESSION_VALIDATION_ENDPOINTS:
            try:
                response = self.session.get(
                    API_BASE_URL + endpoint,
                    headers=headers,
                    timeout=15,
                )
                rejected = self._response_rejects_session(response)
                valid = 200 <= response.status_code < 300 and not rejected
                logger.info(
                    "AutoTrender auth diagnostic: validation endpoint=%s status=%s "
                    "content_type=%s final_url=%s rejected=%s response_excerpt=%r",
                    endpoint,
                    response.status_code,
                    response.headers.get("Content-Type", ""),
                    getattr(response, "url", ""),
                    rejected,
                    _safe_response_excerpt(response),
                )

                if valid:
                    self.authenticated = True
                    logger.info(
                        "AutoTrender session validated successfully using %s",
                        endpoint,
                    )
                    return True

                if rejected:
                    explicit_rejections += 1
            except requests.RequestException as exc:
                logger.warning(
                    "AutoTrender auth diagnostic: validation endpoint=%s request_failed=%s",
                    endpoint,
                    type(exc).__name__,
                )

        self.authenticated = False
        self._last_validation_all_rejected = (
            explicit_rejections == len(SESSION_VALIDATION_ENDPOINTS)
        )
        if self._last_validation_all_rejected:
            logger.warning(
                "All AutoTrender validation endpoints explicitly rejected the saved session; clearing cookie"
            )
            self.clear_saved_cookie()
        else:
            logger.warning(
                "AutoTrender session validation unavailable: all %s endpoints failed; "
                "saved cookie retained because authentication rejection was not confirmed",
                len(SESSION_VALIDATION_ENDPOINTS),
            )
        return False

    def _restore_saved_cookie(self) -> bool:
        try:
            value = json.loads(SESSION_FILE.read_text(encoding="utf-8")).get("authcookie")
            if not value:
                return False
            self.session.cookies.clear()
            self.session.cookies.set("authcookie", value)
            self.authenticated = True
            return True
        except (OSError, ValueError, AttributeError):
            self.authenticated = False
            return False

    def _save_cookie(self, value: str) -> None:
        SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        SESSION_FILE.write_text(json.dumps({"authcookie": value}), encoding="utf-8")

    def clear_saved_cookie(self) -> None:
        self.authenticated = False
        self.session.cookies.clear()
        try:
            SESSION_FILE.unlink(missing_ok=True)
        except OSError:
            pass

    def shutdown(self) -> None:
        self.authenticated = False
        self.session.close()
