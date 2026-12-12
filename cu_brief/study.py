"""Private study checklists and explicitly first-person Time commitments."""

import hashlib
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from . import promises as commitments
from .archive import VISIBLE_RECORD
from .common import Problem
from .readiness import deliverable, instructions, matching_briefs
from .submission_evidence import assignment_material, submission_evidence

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


def checklist(archive, record_id):
    row = archive.db.execute(
        "SELECT * FROM records WHERE id=? AND source='lms' AND kind='assignment'",
        (record_id,),
    ).fetchone()
    if not row:
        raise ValueError("Unknown assignment")
    course = _numeric_field(row, "course")
    sources = [row]
    materials = []
    material = assignment_material(archive, row)
    if material:
        sources.append(material)
        materials = list(
            archive.db.execute(
                "SELECT * FROM records WHERE source='lms' AND scope=? AND parent=? AND kind='attachment'",
                (material["scope"], material["key"]),
            )
        )
        sources.extend(materials)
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
                "SELECT * FROM records WHERE id=?", (rid,)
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
    row = archive.db.execute("SELECT * FROM records WHERE id=?", (rid,)).fetchone()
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
    tracked = archive.db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='file_originals'"
    ).fetchone()
    coverage = {
        r[0]: {"available": 0, "indexed": r[1]}
        for r in archive.db.execute(
            f"SELECT source,count(*) FROM records r WHERE {VISIBLE_RECORD} AND kind IN ('attachment','linked attachment') GROUP BY source"
        )
    }
    # Handlog files are discovered from article links before download records exist.
    # Include known pending relationships in its denominator during the first import.
    from .handlog_files import resources

    handbook = archive.db.execute(
        "SELECT body FROM records WHERE source='handlog' AND kind='handbook article' AND (instr(body,'/attachments/') OR instr(body,'static.centraluniversity.ru'))"
    )
    known_links = sum(len(resources(article[0])) for article in handbook)
    if known_links:
        group = coverage.setdefault("handlog", {"available": 0, "indexed": 0})
        group["indexed"] = max(known_links, group["indexed"])
    if not tracked:
        return coverage
    for s, n in archive.db.execute(
        f"""SELECT r.source,count(*) FROM file_originals f JOIN records r USING(source,scope,key,version)
        WHERE {VISIBLE_RECORD} AND r.kind IN ('attachment','linked attachment') GROUP BY r.source"""
    ):
        coverage[s]["available"] = n
    return coverage


def originals(archive, term="", source="", offset=0):
    if len(term) > 180 or offset < 0:
        raise ValueError
    coverage = file_coverage(archive)
    if not any(item["available"] for item in coverage.values()):
        return {"files": [], "total": 0, "offset": offset, "coverage": coverage}
    archive.db.create_function("fold", 1, str.casefold, deterministic=True)
    where = f"{VISIBLE_RECORD} AND r.kind IN ('attachment','linked attachment') AND (?='' OR r.source=?) AND (instr(fold(r.title),fold(?)) OR instr(fold(r.channel),fold(?)) OR ?='')"
    args = (source, source, term, term, term)
    query = (
        " FROM file_originals f JOIN records r USING(source,scope,key,version) WHERE "
        + where
    )
    rows = archive.db.execute(
        "SELECT r.id,r.title,r.source,r.channel,f.path,f.size"
        + query
        + " ORDER BY r.source,r.channel,r.title,r.id LIMIT 40 OFFSET ?",
        (*args, offset),
    )
    return {
        "files": [dict(r) for r in rows],
        "total": archive.db.execute("SELECT count(*)" + query, args).fetchone()[0],
        "offset": offset,
        "coverage": coverage,
    }


def file_path(archive, rid):
    from .library import original_path

    r = archive.db.execute(
        "SELECT source,scope,key,version,title FROM records WHERE id=? AND kind IN ('attachment','linked attachment')",
        (rid,),
    ).fetchone()
    if not r:
        raise Problem("Запись файла не найдена.")
    path = original_path(archive, *tuple(r)[:4])
    if not path:
        raise Problem("Оригинал ещё не сохранён.")
    return path, r["title"]
