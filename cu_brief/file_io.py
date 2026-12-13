"""Bounded file reads shared by connectors, local storage and text decoders."""

import os
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from threading import get_ident
from urllib.parse import urlsplit

from .common import HttpProblem, Problem, checked, session
from .progress import checkpoint

_batch = ContextVar("cu_brief_downloads", default=None)


@contextmanager
def download_batch():
    """Keep anonymous connections for one serial file pass. No client on a cache hit."""
    with ExitStack() as cleanup:
        owner = get_ident()
        clients = {}

        def borrow(origin):
            # Never transfer a session to a worker. Bound the number of open
            # transports even if a provider rotates file origins on each URL.
            if get_ident() != owner or (origin not in clients and len(clients) >= 4):
                return session()
            if origin not in clients:
                clients[origin] = cleanup.enter_context(session())
            client = clients[origin]
            client.cookies.clear()
            return nullcontext(client)

        token = _batch.set(borrow)
        try:
            yield
        finally:
            _batch.reset(token)


def download_session(url):
    """Borrow by origin only. Signed URLs are never stored as pool keys."""
    checkpoint()
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None:
        raise Problem("Invalid file download URL")
    borrow = _batch.get()
    return borrow(parts.netloc.lower()) if borrow else session()


def public_file_refusal(url, exc):
    """Only these public file responses can be isolated from source health."""
    if (
        isinstance(exc, HttpProblem)
        and exc.status in (403, 404, 410)
        and urlsplit(url).hostname == "static.centraluniversity.ru"
    ):
        return exc.status
    return None


def max_bytes():
    return int(os.environ.get("CU_FILE_MIB", "128")) * 1024 * 1024


def read_response(response):
    with response:
        limit = max_bytes()
        chunks = bytearray()
        for part in response.iter_content(65536):
            checkpoint()
            if len(chunks) + len(part) > limit:
                raise Problem("File exceeds CU_FILE_MIB")
            chunks.extend(part)
        return bytes(chunks)


def download_file(url, origin):
    """Fetch a direct link after the source has checked its specific URL policy."""
    with (
        download_session(url) as client,
        client.get(
            url, stream=True, allow_redirects=False, timeout=(10, 40)
        ) as response,
    ):
        checked(response)
        mime = (
            response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        )
        if mime in ("text/html", "application/xhtml+xml"):
            raise Problem(f"{origin} returned an HTML page for a file")
        data = read_response(response)
        if not data or data[:512].lstrip().lower().startswith(
            (b"<!doctype html", b"<html")
        ):
            raise Problem(f"{origin} returned an empty file or an HTML page")
        return data
