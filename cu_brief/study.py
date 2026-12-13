"""Private study checklists and explicitly first-person Time commitments."""

import hashlib
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from . import promises as commitments
from .archive import FILE_KINDS, VISIBLE_RECORD
from .common import Problem
from .entry import PREVIEW_CHARS, assignment_instructions, lesson_resources
from .readiness import deliverable, instructions, matching_briefs
from .submission_evidence import assignment_material, submission_evidence, task_parts

BASE_FIELDS = "id,title,channel,due,state"


def assignments(archive):
    return [
        dict(r)
        for r in archive.db.execute(
            f"""SELECT {BASE_FIELDS} FROM records WHERE source='lms' AND kind='assignment'
        ORDER BY CASE state WHEN 'inProgress' THEN 0 WHEN 'backlog' THEN 0
        WHEN 'failed' THEN 1 WHEN 'archived' THEN 3 ELSE 2 END,
        CASE WHEN state IN ('backlog','inProgress') THEN nullif(due,'') END ASC,
        due DESC,title"""
        )
    ]


def _mark_key(row, key):
    return (row["source"], row["scope"], row["key"], key)


def _marks(archive, row):
    path = archive.folder / "study.sqlite3"
    if not path.is_file():
        return set()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return {
            r[0]
            for r in db.execute(
                "SELECT item FROM marks WHERE source=? AND scope=? AND record_key=?",
                _mark_key(row, "")[:3],
            )
        }


def _item(row, text):
    return {
        "source_id": row["id"],
        "text": text,
        "key": hashlib.sha256(
            (
                row["source"] + "\0" + row["scope"] + "\0" + row["key"] + "\0" + text
            ).encode()
        ).hexdigest(),
    }


def _numeric_field(row, name):
    m = re.search(r"^" + name + r": id: (\d+)$", row["body"], re.MULTILINE)
    return m[1] if m else None


def _prepared_files(title):
    # Only match a distinctive exact assignment title in the user's coursework.
    stem = re.sub(
        r"^(?:Кейс|ДЗ|Задание|Проект)\s*\d+[.:\s–-]*", "", title, flags=re.IGNORECASE
    ).strip()
    if len(stem) < 8 or not re.fullmatch(r"[\w ()–.,-]+", stem):
        return []
    configured = os.getenv("CU_COURSEWORK_HOME")
    if not configured:
        return []
    root = Path(configured).expanduser()
    if not root.is_dir():
        return []
    results = []
    for base, dirs, files in os.walk(root, followlinks=False):
        folder = Path(base)
        dirs[:] = [
            d
            for d in dirs
            if not d.startswith(".")
            and not (folder / d).is_symlink()
            and len(folder.relative_to(root).parts) < 4
        ]
        for name in sorted(files):
            f = folder / name
            if (
                f.stem.casefold() == stem.casefold()
                and not f.is_symlink()
                and f.is_file()
                and f.suffix.lower()
                in {".pdf", ".pptx", ".ipynb", ".docx", ".xlsx", ".py", ".zip", ".md"}
            ):
                results.append(str(f.relative_to(root)))
    return sorted(results)


def _lesson_context(archive, row, material):
    instructions = assignment_instructions(task_parts(row["body"])[0], material)
    lessons = lesson_resources(archive, row)
    # Keep neighbouring handouts discoverable without treating a different
    # lesson's classroom instructions as requirements for this submission.
    groups = []
    for group in lessons[:6]:
        files = group["files"]
        notes = group["notes"]
        groups.append(
            {
                "id": group["id"],
                "title": group["title"],
                "current": group["current"],
                "notes": notes[:4],
                "more_notes": max(0, len(notes) - 4),
                "files": [
                    {k: f[k] for k in ("id", "title", "coverage", "saved")}
                    for f in files[:8]
                ],
                "more_files": max(0, len(files) - 8),
            }
        )
    return {
        "instructions": instructions[:PREVIEW_CHARS],
        "instructions_truncated": len(instructions) > PREVIEW_CHARS,
        "lesson_materials": groups,
        "more_lessons": len(lessons) - len(groups),
    }


def checklist(archive, record_id):
    row = archive.db.execute(
        "SELECT * FROM records WHERE id=? AND source='lms' AND kind='assignment'",
        (record_id,),
    ).fetchone()
    if not row:
        raise ValueError("Unknown assignment")
    course = _numeric_field(row, "course")
    sources = [row]
    material = assignment_material(archive, row)
    if material:
        sources.append(material)
    comments = list(
        archive.db.execute(
            "SELECT * FROM records WHERE source='lms' AND scope=? AND kind='comment' ORDER BY published,id",
            (row["scope"],),
        )
    )
    sources.extend(comments)
    official = submission_evidence(archive, row)
    existing_ids = {s["id"] for s in sources}
    for ref in official["reference_files"] + official["linked_messages"]:
        rid = ref.get("record_id") or ref.get("id")
        if rid and rid not in existing_ids:
            s = archive.db.execute(
                f"SELECT * FROM records r WHERE r.id=? AND {VISIBLE_RECORD}", (rid,)
            ).fetchone()
            if s:
                sources.append(s)
                existing_ids.add(rid)
    for source in matching_briefs(archive, course, row["title"]):
        if source["id"] not in existing_ids:
            sources.append(source)
            existing_ids.add(source["id"])
    local_files = _prepared_files(row["title"])
    marked = _marks(archive, row)
    reqs = {}
    for source in sources:
        for text in instructions(source):
            req = _item(source, text)
            reqs.setdefault(
                text,
                {**req, **deliverable(text, local_files), "done": req["key"] in marked},
            )
    return {
        **{k: row[k] for k in ("id", "title", "channel", "state", "due")},
        "official": official,
        **_lesson_context(archive, row, material),
        "requirements": list(reqs.values()),
        "course_guidance": [],
        "sources": [
            {"id": s["id"], "title": s["title"], "kind": s["kind"]} for s in sources
        ],
        "local_files": local_files,
    }


def promises(archive):
    return commitments.promises(archive, _marks)


def mark(archive, kind, rid, key, done):
    if type(rid) is not int or type(done) is not bool or not isinstance(key, str):
        raise ValueError
    row = archive.db.execute(
        f"SELECT * FROM records r WHERE r.id=? AND {VISIBLE_RECORD}", (rid,)
    ).fetchone()
    if row is None:
        raise ValueError
    if kind == "promise":
        if (
            row["source"] != "time"
            or row["kind"] not in ("message", "reply")
            or row["state"] != "own"
            or not commitments.promise_text(row)
        ):
            raise ValueError
        key = "promise"
    elif kind == "requirement":
        data = checklist(archive, rid)
        if key not in {
            r["key"] for r in data["requirements"] + data["course_guidance"]
        }:
            raise ValueError
    else:
        raise ValueError
    path = archive.folder / "study.sqlite3"
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        path.chmod(0o600)
        db.execute("""CREATE TABLE IF NOT EXISTS marks(source TEXT,scope TEXT,record_key TEXT,item TEXT,
                   PRIMARY KEY(source,scope,record_key,item))""")
        if done:
            db.execute(
                "INSERT OR IGNORE INTO marks VALUES(?,?,?,?)", _mark_key(row, key)
            )
        else:
            db.execute(
                "DELETE FROM marks WHERE source=? AND scope=? AND record_key=? AND item=?",
                _mark_key(row, key),
            )


def file_coverage(archive):
    schema = {
        r[0]
        for r in archive.db.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('file_originals','by_file_version')"
        )
    }
    tracked = "file_originals" in schema
    # Older archives can be opened read-only before their first sync upgrades
    # the schema. Without this hint SQLite may prefer the general kind index.
    index = "INDEXED BY by_file_version" if "by_file_version" in schema else ""
    # File versions must match the current record. Count all sources with
    # one sparse index pass even when originals have not been initialized yet.
    join = (
        "LEFT JOIN file_originals f USING(source,scope,key,version)" if tracked else ""
    )
    saved = "count(f.version)" if tracked else "0"
    coverage = {}
    for source, historical, count, available in archive.db.execute(
        f"""SELECT r.source, r.kind='archived attachment', count(*), {saved}
            FROM records r {index} {join}
            WHERE r.kind IN {FILE_KINDS} AND {VISIBLE_RECORD}
            GROUP BY r.source, r.kind='archived attachment'"""
    ):
        group = coverage.setdefault(source, {"available": 0, "indexed": 0})
        if historical:
            group["retained"] = available
        else:
            group.update(indexed=count, available=available)
    # Handlog files are discovered from article links before download records exist.
    # Include known pending relationships in its denominator during the first import.
    from .sources.handlog_model import RESOURCE_MATCH, resources

    handbook = archive.db.execute(
        """SELECT r.body FROM idx CROSS JOIN records r ON r.id=idx.rowid
           WHERE idx MATCH ? AND r.source='handlog' AND r.kind='handbook article'""",
        (RESOURCE_MATCH,),
    )
    known_links = sum(len(resources(article[0])) for article in handbook)
    if known_links:
        group = coverage.setdefault("handlog", {"available": 0, "indexed": 0})
        group["indexed"] = max(known_links, group["indexed"])
    return coverage


def originals(archive, term="", source="", offset=0):
    if len(term) > 180 or offset < 0:
        raise ValueError
    coverage = file_coverage(archive)
    total = sum(
        item["available"] + item.get("retained", 0)
        for key, item in coverage.items()
        if not source or key == source
    )
    result = {"files": [], "total": total, "offset": offset, "coverage": coverage}
    if not total:
        return result

    # Start with the narrow manifest and reject hidden conversations before
    # opening any large record. Only fold names when there is a search term.
    filters = [VISIBLE_RECORD, f"doc.kind IN {FILE_KINDS}"]
    args = []
    if source:
        filters.append("r.source=?")
        args.append(source)
    if term:
        archive.db.create_function("fold", 1, str.casefold, deterministic=True)
        filters.append("(instr(fold(doc.title),?) OR instr(fold(doc.channel),?))")
        args += [term.casefold()] * 2
    query = (
        " FROM file_originals r CROSS JOIN records doc USING(source,scope,key,version) WHERE "
        + " AND ".join(filters)
    )
    columns = "doc.id,doc.title,r.source,doc.kind,doc.channel,r.path,r.size"
    if term:
        columns += ",count(*) OVER () AS matches"
    rows = archive.db.execute(
        "SELECT "
        + columns
        + query
        + " ORDER BY r.source,doc.channel,doc.title,doc.id LIMIT 40 OFFSET ?",
        (*args, offset),
    )
    files = [dict(row) for row in rows]
    if term:
        if files:
            result["total"] = files[0]["matches"]
            for file in files:
                del file["matches"]
        elif offset:
            # There is no window row to carry the count on an out-of-range page.
            result["total"] = archive.db.execute(
                "SELECT count(*)" + query, args
            ).fetchone()[0]
        else:
            result["total"] = 0
    result["files"] = files
    return result


def file_path(archive, rid):
    from .library import original_path

    r = archive.db.execute(
        f"SELECT source,scope,key,version,title FROM records r WHERE r.id=? AND {VISIBLE_RECORD} AND kind IN {FILE_KINDS}",
        (rid,),
    ).fetchone()
    if not r:
        raise Problem("Запись файла не найдена.")
    path = original_path(archive, *tuple(r)[:4])
    if not path:
        raise Problem("Оригинал ещё не сохранён.")
    return path, r["title"]
