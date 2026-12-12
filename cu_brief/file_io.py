"""Bounded file reads shared by connectors, local storage and text decoders."""

import os

from .common import Problem, checked, session


def max_bytes():
    return int(os.environ.get("CU_FILE_MIB", "128")) * 1024 * 1024


def read_response(response):
    with response:
        limit = max_bytes()
        chunks = bytearray()
        for part in response.iter_content(65536):
            if len(chunks) + len(part) > limit:
                raise Problem("File exceeds CU_FILE_MIB")
            chunks.extend(part)
        return bytes(chunks)


def download_file(url, origin):
    """Fetch a direct link after the source has checked its specific URL policy."""
    with (
        session() as client,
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
