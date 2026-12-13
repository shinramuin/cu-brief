"""Filename and suffix filters shared by desktop, terminal and agent search."""

import json
import re
from functools import cache
from pathlib import Path
from typing import Literal, get_args

from .common import Problem

FILE_KINDS = "('attachment','linked attachment','archived attachment')"

FileType = Literal[
    "all",
    "pdf",
    "documents",
    "slides",
    "tables",
    "code",
    "archives",
    "images",
    "media",
    "calendars",
]


@cache
def _groups():
    try:
        groups = json.loads(
            Path(__file__).with_name("file_formats.json").read_text(encoding="utf-8")
        )
        if set(groups) != set(get_args(FileType)[1:]):
            raise ValueError
        seen = set()
        for extensions in groups.values():
            if not isinstance(extensions, list) or not extensions:
                raise ValueError
            for ext in extensions:
                if not re.fullmatch(r"[a-z0-9]{1,12}", ext) or ext in seen:
                    raise ValueError
                seen.add(ext)
        return groups
    except (OSError, ValueError, TypeError, AttributeError) as error:
        raise Problem("Reinstall CU Brief to restore file format filters") from error


def extensions(file_type, name_only):
    if file_type not in get_args(FileType) or type(name_only) is not bool:
        raise Problem("Invalid file filter")
    return _groups()[file_type] if file_type != "all" else ()


def title_terms(suffixes):
    """Use the existing title index to bound an otherwise unscoped file browse."""
    return "title:(" + " OR ".join(f'"{ext}"' for ext in suffixes) + ")"


def suffix_predicate(suffixes):
    # A title can contain ".pdf" but end in ".zip". Always verify the suffix.
    sql = "(" + " OR ".join("lower(rtrim(r.title)) GLOB ?" for _ in suffixes) + ")"
    return sql, ["*." + ext for ext in suffixes]


def matching_ids(db, ids, suffixes):
    """Keep local LMS directory totals exact before LIMIT and OFFSET."""
    if not ids or not suffixes:
        return ids
    clause, values = suffix_predicate(suffixes)
    return [
        r[0]
        for r in db.execute(
            f"SELECT r.id FROM records r WHERE r.id IN (SELECT value FROM json_each(?)) AND {clause}",
            [json.dumps(ids), *values],
        )
    ]


def has_name_index(db):
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='file_names'"
        ).fetchone()
        is not None
    )


def ensure_name_index(db):
    """Install a small, transactional index over filenames, without copying bodies.

    The main FTS dictionary includes every document word, even for a title:
    prefix. A separate dictionary makes single letters and numbers affordable.
    Membership is still checked against current records at query time.
    """
    if has_name_index(db):
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        # A concurrent importer may have finished the upgrade while we waited.
        if has_name_index(db):
            return
        db.execute(f"""CREATE VIEW file_titles AS
            SELECT id,title FROM records WHERE kind IN {FILE_KINDS}""")
        db.execute("""CREATE VIRTUAL TABLE file_names USING fts5(
            title,content='file_titles',content_rowid='id',prefix='1')""")
        db.execute("INSERT INTO file_names(file_names) VALUES('rebuild')")
        db.execute(f"""CREATE TRIGGER file_name_added AFTER INSERT ON records
            WHEN new.kind IN {FILE_KINDS} BEGIN
              INSERT INTO file_names(rowid,title) VALUES(new.id,new.title);
            END""")
        db.execute(f"""CREATE TRIGGER file_name_removed AFTER DELETE ON records
            WHEN old.kind IN {FILE_KINDS} BEGIN
              INSERT INTO file_names(file_names,rowid,title) VALUES('delete',old.id,old.title);
            END""")
        db.execute(f"""CREATE TRIGGER file_name_edited AFTER UPDATE OF title,kind,id ON records
            WHEN (new.kind IN {FILE_KINDS} OR old.kind IN {FILE_KINDS})
              AND (old.kind,old.title,old.id) IS NOT (new.kind,new.title,new.id) BEGIN
              INSERT INTO file_names(file_names,rowid,title)
                SELECT 'delete',old.id,old.title WHERE old.kind IN {FILE_KINDS};
              INSERT INTO file_names(rowid,title)
                SELECT new.id,new.title WHERE new.kind IN {FILE_KINDS};
            END""")
