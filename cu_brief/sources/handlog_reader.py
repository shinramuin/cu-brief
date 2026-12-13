"""Read the public directory and editor documents served by the Handlog reader."""

import json
from contextlib import nullcontext
from urllib.parse import urljoin

from requests import Timeout

from ..common import Problem, checked, safe_url, session
from ..progress import checkpoint
from .handlog_model import ARTICLE, READER, SEED, Entry


def search_page(page, client=None):
    query = {
        "articles": {
            "__filter": {"__text": {"query": ""}},
            "__pagination": {"page": page, "per_page": 100},
        }
    }
    # This POST is a read-only search. Retry a transient read timeout once.
    with session() if client is None else nullcontext(client) as http:
        for attempt in range(2):
            checkpoint()
            http.cookies.clear()
            try:
                with http.post(
                    READER + "/api/v1/wiki/ql",
                    json={"query": query},
                    allow_redirects=False,
                    timeout=(10, 25),
                ) as response:
                    return checked(response).json()
            except Timeout:
                if attempt:
                    raise


def path_for(space, article):
    path = f"/space/{space}/article/{article}"
    if not ARTICLE.fullmatch(path):
        raise Problem("Invalid Handlog directory entry")
    return path


def directory():
    with session() as client:
        return _directory(client)


def _directory(client):
    # Only a complete, stable snapshot can authorize reconciling removed entries.
    entries = {}
    page = 1
    expected = None
    while True:
        checkpoint()
        batch = search_page(page, client)["articles"]
        meta = batch["paginate"]
        total = meta["total"]
        pages = meta["last_page"]
        if (
            meta["current_page"] != page
            or pages < page
            or (expected is not None and expected != (total, pages))
            or not batch["data"]
        ):
            raise Problem("Handlog returned an incomplete directory")
        expected = total, pages
        for row in batch["data"]:
            path = path_for(row["space_id"], row["id"])
            crumbs = [c for c in row["breadcrumbs"] if c.get("sourceId") != row["id"]]
            parent = (
                path_for(
                    crumbs[-1].get("spaceId") or row["space_id"], crumbs[-1]["sourceId"]
                )
                if crumbs
                else ""
            )
            section = " / ".join(c["title"] for c in crumbs) or "Хендбуки ЦУ"
            entries[path] = Entry(path, row["title"], parent, section, False)
        if page == pages:
            break
        page += 1
    if len(entries) != total or SEED not in entries:
        raise Problem("Handlog directory count or root did not match")
    return list(entries.values())


def article_data(ident, client=None):
    checkpoint()
    with (
        session() if client is None else nullcontext(client) as http,
        http.get(
            READER + "/api/v1/wiki/articles/" + ident,
            allow_redirects=False,
            timeout=(10, 25),
        ) as response,
    ):
        return checked(response).json()


def link_url(value):
    if not isinstance(value, str) or not value:
        return ""
    return safe_url(urljoin(READER + "/", value))


def node_text(node):
    kind = node.get("type")
    attrs = node.get("attrs") or {}
    if kind == "text":
        text = node["text"]
        for mark in node.get("marks", []):
            if mark.get("type") == "link":
                values = mark.get("attrs") or {}
                link = values.get("link") or {}
                url = link_url(
                    link.get("url") if isinstance(link, dict) else link
                ) or link_url(values.get("href"))
                if url and url != text:
                    text += " (" + url + ")"
        return text
    if kind in {"hardBreak", "hard_break"}:
        return "\n"
    if kind == "media":
        name = (attrs.get("_meta") or {}).get("title") or attrs.get("alt") or ""
        url = link_url(attrs.get("src"))
        return f"\n📎 {name} ({url})\n" if url else name
    parts = [node_text(child) for child in node.get("content", [])]
    if kind in {"table_row", "tableRow"}:
        return "\n" + " | ".join(part.strip() for part in parts) + "\n"
    text = "".join(parts)
    if not text:
        url = link_url(attrs.get("src") or attrs.get("href") or attrs.get("url"))
        text = " ".join(filter(None, (attrs.get("title") or attrs.get("label"), url)))
    return "\n" + text + "\n" if text else ""


def read(path, client=None):
    if not ARTICLE.fullmatch(path):
        raise Problem("Invalid Handlog article path")
    ident = path.rsplit("/", 1)[1]
    item = article_data(ident, client)
    if path_for(item["spaceId"], item["id"]) != path:
        raise Problem("Handlog returned a different article")
    document = json.loads(item["editorContentObject"]["content"])
    # The reader omits "content" entirely for a title-only page. Accept
    # precisely this empty shape, never silently consume a new editor format.
    if document == {"type": "doc"}:
        return item["title"]["text"], "", "empty"
    if (
        not isinstance(document, dict)
        or document.get("type") != "doc"
        or not isinstance(document.get("content"), list)
    ):
        raise Problem("Unrecognized Handlog article format")
    text = "\n".join(
        line.strip() for line in node_text(document).splitlines() if line.strip()
    )
    return item["title"]["text"], text, "text" if text else "empty"
