"""Shared transport and content normalization. API credentials are origin-bound."""

import json
import os
import re
from datetime import UTC, date, datetime
from typing import Literal
from urllib.parse import urljoin, urlsplit, urlunsplit

from .progress import checkpoint

SOURCES = ("lms", "time", "telegram", "yandex", "mail", "handlog")
# Parsing offline CLI options must not initialize a calendar or timezone database.
AgendaView = Literal["all", "events", "deadlines", "assessments"]
ReviewSource = Literal["all", "lms", "time", "mail", "telegram"]
DisplayZone = Literal[
    "desktop",
    "Europe/Moscow",
    "UTC",
    "Europe/London",
    "Asia/Yekaterinburg",
    "Asia/Novosibirsk",
]

PROXY = os.environ.get("CU_PROXY", "")
LMS_HOSTS = {"my.cu.ru", "my.centraluniversity.ru"}
TIME = "https://time.cu.ru"
YANDEX = "https://caldav.yandex.ru"


class Problem(Exception):
    """An error safe for local status reports."""


class MissingCredentials(Problem):
    """No usable account is stored for this source."""


class UnreadableCredentials(MissingCredentials):
    def __init__(self):
        super().__init__("The saved sign-in is incomplete. Reconnect this account.")


class SessionExpired(Problem):
    """Only for confirmed sign-in failures from an authenticated service."""


def yandex_sign_in(url):
    location = urlsplit(url)
    return location.scheme == "https" and (
        location.netloc == "passport.yandex.ru"
        or (location.netloc == "id.yandex.ru" and location.path.rstrip("/") == "/auth")
    )


class HttpProblem(Problem):
    """Safe HTTP diagnostic with a machine-readable status code."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def record_number(query: str) -> int | None:
    """Parse a local #ID. None means text, 0 an out-of-range reference."""
    digits = query[1:] if query.startswith("#") else ""
    if not digits.isascii() or not digits.isdecimal():
        return None
    digits = digits.lstrip("0")
    if not digits or len(digits) > 19:
        return 0
    number = int(digits)
    return number if number < 2**63 else 0


def stamp(value):
    if not value:
        return ""
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, UTC).isoformat()
    return value.isoformat() if isinstance(value, (date, datetime)) else str(value)


_PRIVATE_PATH = re.compile(r"/(?:joinchat/|\+|export/|feed/|private/)", re.IGNORECASE)
_LINK = re.compile(r"https?://[^\s<>\]\"']+", re.IGNORECASE)
_PAIRS = re.compile(
    r"\b(bff\.cookie|mmauthtoken|access_token|refresh_token|authorization|set-cookie)"
    r"\s*[:=]\s*(?:(?:bearer|basic)\s+)?[^\s,;]+",
    re.IGNORECASE,
)
_BEARER = re.compile(r"\b(bearer)\s+[^\s,;]+", re.IGNORECASE)


def safe_url(url):
    if not url:
        return ""
    try:
        parts = urlsplit(str(url))
        host = parts.hostname
        if parts.scheme != "https" or not host or "@" in parts.netloc:
            return ""
        if _PRIVATE_PATH.search(parts.path):
            return ""
        query = ""
        if host == "t.me" and re.fullmatch(r"comment=[0-9]+", parts.query):
            query = parts.query
        if host == "calendar.yandex.ru" and re.fullmatch(
            r"date=\d{4}-\d{2}-\d{2}", parts.query
        ):
            query = parts.query
        fragment = (
            parts.fragment
            if host == "mail.yandex.ru" and re.fullmatch(r"message/\d+", parts.fragment)
            else ""
        )
        return urlunsplit((parts.scheme, parts.netloc, parts.path, query, fragment))
    except ValueError:
        return ""


def clean(text):
    text = str(text)
    # Most short titles, authors and ordinary messages have none of these
    # delimiters. Avoid running multiple regular expressions on every field.
    if "://" in text:
        text = _LINK.sub(lambda m: safe_url(m[0]) or "[private link]", text)
    if ":" in text or "=" in text:
        text = redact_pairs(text)
    if "b" in text or "B" in text:
        text = _BEARER.sub(r"\1 [redacted]", text)
    return text


def redact_pairs(text):
    return _PAIRS.sub(r"\1=[redacted]", text)


def render(data):
    """Readable structured content, preserving the field names and all text."""
    if isinstance(data, dict):
        data = {
            k: v
            for k, v in data.items()
            if not re.search(
                r"(?i)authorization|cookie|token|password|signature|secret|access_hash|file_reference|invite_link|subscription_url",
                k,
            )
        }
        return "\n".join(
            f"{key}: {render(value)}"
            for key, value in data.items()
            if value is not None
        )
    if isinstance(data, (tuple, list)):
        return "\n".join(render(item) for item in data)
    if isinstance(data, str) and data.lstrip().startswith(("{", "[")):
        try:
            return render(json.loads(data))
        except (ValueError, RecursionError):
            pass
    if isinstance(data, str) and re.search(
        r"<(?:p|div|span|br|h[1-6]|html|li)\b", data, re.IGNORECASE
    ):
        from bs4 import BeautifulSoup

        return clean(BeautifulSoup(data, "html.parser").get_text("\n", strip=True))
    return clean(data) if data is not None else ""


def reason(exc):
    if isinstance(exc, Problem):
        return str(exc)
    return type(
        exc
    ).__name__  # Remote exceptions can contain signed URLs or login details.


def same_origin(base, path):
    url = urljoin(base + "/", path)
    if urlsplit(url).scheme != "https" or urlsplit(url).netloc != urlsplit(base).netloc:
        raise Problem("Unexpected origin in source response")
    return url


def session():
    # Keep local entry reads independent of transport and HTML parser startup.
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

    s = requests.Session()
    s.trust_env = False
    s.proxies = {"http": PROXY, "https": PROXY} if PROXY else {}
    retry = Retry(
        total=3,
        backoff_factor=0.5,
        status_forcelist=(429, 502, 503, 504),
        allowed_methods={"GET", "PROPFIND", "REPORT"},
        retry_after_max=60,
    )
    s.mount("https://", HTTPAdapter(max_retries=retry))
    return s


def checked(response):
    if response.status_code in (401, 403):
        response.close()
        raise HttpProblem(
            response.status_code,
            f"Access denied (HTTP {response.status_code}). Check account access or reconnect",
        )
    if 300 <= response.status_code < 400:
        response.close()
        raise Problem(
            "Redirect received. Reconnect in the browser if your session expired"
        )
    if not response.ok:
        response.close()
        raise HttpProblem(
            response.status_code, f"Source returned HTTP {response.status_code}"
        )
    return response


class Api:
    def __init__(self, base, credentials=None):
        self.base = base
        self.authenticated = bool(credentials)
        self.http = session()
        if credentials:
            self.http.headers.update(
                {"Cookie": credentials["cookie"], "User-Agent": credentials["agent"]}
            )

    def request(self, method, path, **kwargs):
        checkpoint()
        response = self.http.request(
            method,
            same_origin(self.base, path),
            timeout=(12, 60),
            allow_redirects=False,
            **kwargs,
        )
        try:
            return checked(response)
        except Problem as exc:
            # 403 can be a single restricted resource. A public file host or
            # a signed download URL never determines the CU account state.
            if self.authenticated:
                if isinstance(exc, HttpProblem) and exc.status == 401:
                    raise SessionExpired(
                        "Session expired (HTTP 401). Sign in again"
                    ) from None
                if (
                    self.base
                    in ("https://mail.yandex.ru", "https://calendar.yandex.ru")
                    and response.is_redirect
                    and yandex_sign_in(response.headers.get("Location", ""))
                ):
                    raise SessionExpired(
                        "Yandex session expired. Sign in again"
                    ) from None
            if self.base == TIME and path.startswith("/api/v4/"):
                endpoint = re.sub(r"/[a-z0-9]{26}(?=/|$)", "/{id}", path)
                if isinstance(exc, HttpProblem):
                    raise HttpProblem(exc.status, f"{endpoint}: {exc}") from None
                raise Problem(f"{endpoint}: {exc}") from None
            raise

    def json(self, path, **params):
        with self.request("GET", path, params=params) as r:
            try:
                return r.json()
            except ValueError:
                raise Problem(
                    "Expected JSON. Reconnect if this is a sign-in page"
                ) from None
