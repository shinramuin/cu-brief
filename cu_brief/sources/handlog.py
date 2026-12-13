"""Import the published CU Handlog mirror and its article directory."""

from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, nullcontext
from threading import Lock, local
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, SoupStrainer

from ..common import Problem, checked, reason, safe_url, session
from ..progress import checkpoint, submit_read, track
from ..sync_modes import known
from .handlog_model import ARTICLE, BASE, READER, SCOPE, SEED, Entry


def fetch(path, client=None):
    if not ARTICLE.fullmatch(path):
        raise Problem("Unexpected handbook article path")
    checkpoint()
    with (
        session() if client is None else nullcontext(client) as http,
        http.get(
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


def _article_reads(pool, load, queue, workers):
    """Keep only the active reads outstanding so stopping joins at most one batch."""
    pending = {}
    while queue or pending:
        while queue and len(pending) < workers:
            checkpoint()
            entry = queue.popleft()
            pending[submit_read(pool, load, entry)] = entry
        ready, _ = wait(pending, return_when=FIRST_COMPLETED)
        for future in ready:
            yield pending.pop(future), future


def sync(scan, creds, full=False):
    seed = fetch(SEED)
    if seed is None:
        from . import handlog_reader

        entries = handlog_reader.directory()
    else:
        entries = catalog(seed)
    failed_paths = {
        row[0]
        for row in scan.db.execute(
            "SELECT DISTINCT scope FROM issues WHERE source='handlog'"
        )
        if ARTICLE.fullmatch(row[0])
    }
    unavailable = 0
    failures = 0
    children = {}
    if seed is None:
        for entry in entries:
            children.setdefault(entry.parent, []).append(entry)

    worker = local()
    opening = Lock()

    def connection():
        # Reuse the transport only. Each active thread owns its own anonymous
        # session and no response cookies carry into the next article.
        if not hasattr(worker, "client"):
            with opening:
                worker.client = clients.enter_context(session())
        worker.client.cookies.clear()
        return worker.client

    def load(entry):
        if seed is None:
            title, text, coverage = handlog_reader.read(entry.path, connection())
            if not text and entry.path in children:
                body = "\n".join(
                    f"{e.title} ({READER}{e.path})" for e in children[entry.path]
                )
                return title, body, "directory"
            return title, text, coverage
        return read_article(
            entry.path, seed if entry.path == SEED else fetch(entry.path, connection())
        )

    workers = 3
    # Exit the pool (including outstanding reads on Stop) before the clients.
    with ExitStack() as clients, ThreadPoolExecutor(max_workers=workers) as pool:
        queue = deque()
        for entry in entries:
            checkpoint()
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
                queue.append(entry)
        scan.db.commit()
        completed = track(
            "articles", _article_reads(pool, load, queue, workers), total=len(queue)
        )
        for count, (entry, future) in enumerate(completed, 1):
            try:
                title, body, coverage = future.result()
            except Exception as exc:  # noqa: BLE001 - collect independent article worker failures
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
            if entry.path in failed_paths:
                # A successful re-read resolves this page even on a new-only
                # scan or when a different article is still unavailable.
                scan.db.execute(
                    "DELETE FROM issues WHERE source='handlog' AND scope=?",
                    (entry.path,),
                )
            if count % 12 == 0:
                scan.db.commit()
        scan.db.commit()
    from ..handlog_files import preserve_current

    files = preserve_current(scan, force=full)
    if not failures:
        # Even the incremental pass checks files linked by previously seen articles.
        # Retire the older aggregate only when its scope has been checked.
        scan.previous_issues.update(
            (SCOPE, row[0])
            for row in scan.db.execute(
                """SELECT detail FROM issues WHERE source='handlog' AND scope=?
                   AND detail GLOB '[0-9]* linked handbook files could not be saved.'""",
                (SCOPE,),
            )
        )
    if files["failed"]:
        scan.issue(
            SCOPE, f"{files['failed']} linked handbook files could not be saved."
        )
    if not failures:
        scan.complete(SCOPE)
        if not scan.new_only:
            scan.db.execute(
                """DELETE FROM handlog_file_retries WHERE version NOT IN (
                     SELECT version FROM records WHERE source='handlog' AND kind='attachment'
                     AND coverage='unavailable' AND coverage NOT IN ('text','directory'))"""
            )
    if unavailable:
        scan.issue(
            SCOPE,
            f"The mirror lists {unavailable} unavailable articles. Their titles and links are indexed.",
        )
