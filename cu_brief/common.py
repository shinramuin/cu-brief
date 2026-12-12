"""Shared transport and content normalization. API credentials are origin-bound."""

import json
import os
import re
from datetime import UTC, date, datetime
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

SOURCES = ("lms", "time", "telegram", "yandex", "mail", "handlog")
PROXY = os.environ.get("CU_PROXY", "")
LMS_HOSTS = {"my.cu.ru", "my.centraluniversity.ru"}
TIME = "https://time.cu.ru"
YANDEX = "https://caldav.yandex.ru"


class Problem(Exception):
    """An error safe for local status reports."""


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def stamp(value):
    if not value:
        return ""
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, UTC).isoformat()
    return value.isoformat() if isinstance(value, (date, datetime)) else str(value)


def safe_url(url):
    try:
        parts = urlsplit(str(url))
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username
            or parts.password
        ):
            return ""
        if re.search(
            r"/(?:joinchat/|\+|export/|feed/|private/)", parts.path, re.IGNORECASE
        ):
            return ""
        query = ""
        if parts.hostname == "t.me" and re.fullmatch(r"comment=[0-9]+", parts.query):
            query = parts.query
        if parts.hostname == "calendar.yandex.ru" and re.fullmatch(
            r"date=\d{4}-\d{2}-\d{2}", parts.query
        ):
            query = parts.query
        fragment = (
            parts.fragment
            if parts.hostname == "mail.yandex.ru"
            and re.fullmatch(r"message/\d+", parts.fragment)
            else ""
        )
        return urlunsplit((parts.scheme, parts.netloc, parts.path, query, fragment))
    except ValueError:
        return ""


def clean(text):
    text = re.sub(
        r"https?://[^\s<>\]\"']+",
        lambda m: safe_url(m[0]) or "[private link]",
        str(text),
    )
    text = redact_pairs(text)
    return re.sub(r"(?i)\b(bearer)\s+[^\s,;]+", r"\1 [redacted]", text)


def redact_pairs(text):
    return re.sub(
        r"(?i)\b(bff\.cookie|mmauthtoken|access_token|refresh_token|authorization|set-cookie)\s*[:=]\s*(?:bearer\s+)?[^\s,;]+",
        r"\1=[redacted]",
        text,
    )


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
        raise Problem(
            f"Access denied (HTTP {response.status_code}). Check account access or reconnect"
        )
    if 300 <= response.status_code < 400:
        response.close()
        raise Problem(
            "Redirect received. Reconnect in the browser if your session expired"
        )
    if not response.ok:
        response.close()
        raise Problem(f"Source returned HTTP {response.status_code}")
    return response


class Api:
    def __init__(self, base, credentials=None):
        self.base = base
        self.http = session()
        if credentials:
            self.http.headers.update(
                {"Cookie": credentials["cookie"], "User-Agent": credentials["agent"]}
            )

    def request(self, method, path, **kwargs):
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
            if self.base == TIME and path.startswith("/api/v4/"):
                endpoint = re.sub(r"/[a-z0-9]{26}(?=/|$)", "/{id}", path)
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
