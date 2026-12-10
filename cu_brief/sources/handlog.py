"""Import the published CU Handlog mirror and its article directory."""

import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, SoupStrainer

from ..sync_modes import known
from ..common import Problem, checked, reason, safe_url, session

BASE = "https://cuhandlog.ru"
READER = "https://note.cuhandlog.ru"
SEED = "/space/e5dfbae9-cb93-4db7-a067-729cb706d49b/article/36b29d9f-a4ed-4395-9f20-15b62af6d819"
UUID = r"[\da-fA-F]{8}(?:-[\da-fA-F]{4}){3}-[\da-fA-F]{12}"
ARTICLE = re.compile(rf"/space/{UUID}/article/{UUID}")
SCOPE = "handbook"


@dataclass(frozen=True)
class Entry:
    path: str
    title: str
    parent: str
    section: str
    unavailable: bool


def fetch(path):
    if not ARTICLE.fullmatch(path):
        raise Problem("Unexpected handbook article path")
    with (
        session() as client,
        client.get(
            BASE + path,
            headers={"User-Agent": "CU-Brief-Handbook/0.1"},
            timeout=(10, 25),
            allow_redirects=False,
        ) as response,
    ):
        if (
            path == SEED
            and response.status_code in (301, 302, 307, 308)
            and urljoin(BASE + path, response.headers.get("Location", ""))
            == READER + path
        ):
            return None
        checked(response)
        if "html" not in response.headers.get("Content-Type", ""):
            raise Problem("Expected a handbook HTML page")
        return response.content


def catalog(document):
    soup = BeautifulSoup(
        document.decode("utf-8"), "html.parser", parse_only=SoupStrainer("nav")
    )
    tree = soup.select_one("ul.tree")
    if not tree:
        raise Problem("Handbook directory missing")
    entries = {}
    for link in tree.find_parent("nav").select("a[href]"):
        url = urlsplit(urljoin(BASE, link["href"]))
        if (
            url.scheme != "https"
            or url.netloc != "cuhandlog.ru"
            or not ARTICLE.fullmatch(url.path)
        ):
            continue
        badge = link.select_one(".availability-badge")
        unavailable = bool(badge and "недоступ" in badge.get_text(strip=True).lower())
        if badge:
            badge.extract()
        title = link.get_text(" ", strip=True)
        ancestors = []
        for folder in link.find_parents("details"):
            summary = folder.find("summary", recursive=False)
            parent = summary.find("a", href=True) if summary else None
            if parent and parent is not link:
                parent_path = urlsplit(urljoin(BASE, parent["href"])).path
                if parent_path in entries:
                    ancestors.append(entries[parent_path])
        entries.setdefault(
            url.path,
            Entry(
                url.path,
                title,
                ancestors[0].path if ancestors else "",
                " / ".join(a.title for a in reversed(ancestors)) or "Хендбуки ЦУ",
                unavailable,
            ),
        )
    if SEED not in entries:
        raise Problem("Handbook directory does not contain its root article")
    return entries.values()


def read_article(path, document):
    main = BeautifulSoup(
        document.decode("utf-8"), "html.parser", parse_only=SoupStrainer("main")
    )
    article, heading = main.find("article"), main.find("h1")
    if article is None or heading is None:
        raise Problem("Article body missing from mirror response")
    coverage = "text"
    if not article.get_text(strip=True) and not article.select_one(
        "img, a[href], video, iframe, source"
    ):
        children = main.select_one("section.children")
        if children:
            article = children
            coverage = "directory"
    for node in article.select("script, style, template"):
        node.decompose()
    for media in article.select("iframe[src], video[src], source[src]"):
        media.replace_with(safe_url(urljoin(BASE + path, media["src"])))
    for link in article.select("a[href]"):
        url = safe_url(urljoin(BASE + path, link["href"]))
        if url and not link["href"].startswith("#"):
            link.append(" (" + url + ")")
    for img in article.select("img"):
        img.replace_with(
            " ".join(
                filter(
                    None,
                    (
                        img.get("alt"),
                        safe_url(urljoin(BASE + path, img.get("src", "")))
                        if img.get("src")
                        else "",
                    ),
                )
            )
        )
    for row in article.select("tr"):
        row.replace_with(
            "\n"
            + " | ".join(
                cell.get_text(" ", strip=True)
                for cell in row.find_all(["td", "th"], recursive=False)
            )
            + "\n"
        )
    for block in article.select(
        "p, li, div, section, h1, h2, h3, h4, h5, h6, br, blockquote, pre"
    ):
        block.insert_before("\n")
        block.insert_after("\n")
    lines = [line.strip() for line in article.get_text().splitlines() if line.strip()]
    return (
        heading.get_text(" ", strip=True),
        "\n".join(lines),
        coverage if lines else "empty",
    )


def sync(scan, creds, full=False):
    seed = fetch(SEED)
    if seed is None:
        from . import handlog_reader

        entries = handlog_reader.directory()
    else:
        entries = catalog(seed)
    unavailable = 0
    failures = 0
    children = {}
    if seed is None:
        for entry in entries:
            children.setdefault(entry.parent, []).append(entry)

    def load(entry):
        if seed is None:
            title, text, coverage = handlog_reader.read(entry.path)
            if not text and entry.path in children:
                body = "\n".join(
                    f"{e.title} ({READER}{e.path})" for e in children[entry.path]
                )
                return title, body, "directory"
            return title, text, coverage
        return read_article(
            entry.path, seed if entry.path == SEED else fetch(entry.path)
        )

    with ThreadPoolExecutor(max_workers=3) as pool:
        future_entries = {}
        for entry in entries:
            if known(scan, SCOPE, entry.path):
                continue
            if entry.unavailable:
                unavailable += 1
                if scan.db.execute(
                    """UPDATE records SET seen=? WHERE source='handlog' AND scope=? AND key=?
                       AND coverage IN ('text','directory')""",
                    (scan.tag, SCOPE, entry.path),
                ).rowcount:
                    continue
                scan.put(
                    SCOPE,
                    entry.path,
                    "handbook article",
                    entry.title,
                    "Зеркало помечает статью как недоступную.",
                    BASE + entry.path,
                    channel=entry.section,
                    parent=entry.parent,
                    coverage="unavailable",
                )
            else:
                future_entries[pool.submit(load, entry)] = entry
        scan.db.commit()
        for count, future in enumerate(as_completed(future_entries), 1):
            entry = future_entries[future]
            try:
                title, body, coverage = future.result()
            except Exception as exc:
                failures += 1
                scan.issue(entry.path, reason(exc))
                continue
            scan.put(
                SCOPE,
                entry.path,
                "handbook article",
                title,
                body,
                BASE + entry.path,
                channel=entry.section,
                parent=entry.parent,
                coverage=coverage,
            )
            if count % 12 == 0:
                scan.db.commit()
        scan.db.commit()
    from ..handlog_files import preserve_current

    files = preserve_current(scan)
    if files["failed"]:
        scan.issue(
            SCOPE, f"{files['failed']} linked handbook files could not be saved."
        )
    if not failures:
        scan.complete(SCOPE)
        if seed is None:
            scan.db.execute(
                "DELETE FROM issues WHERE source='handlog' AND scope='account' AND detail=?",
                (
                    "Redirect received. Reconnect in the browser if your session expired",
                ),
            )
    if unavailable:
        scan.issue(
            SCOPE,
            f"The mirror lists {unavailable} unavailable articles. Their titles and links are indexed.",
        )
