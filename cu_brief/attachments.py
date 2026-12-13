"""Resolve archived file aliases, extracted text and versioned originals together."""

import json
import os
import sqlite3

from .library import manifest_path

TEXT_QUALITY = {"text": 2, "partial": 1}
# Only document and media formats are opened directly. Scripts and unknown file
# types can still be located in the user's file manager.
VIEWABLE = {
    ".pdf",
    ".txt",
    ".md",
    ".csv",
    ".ipynb",
    ".docx",
    ".xlsx",
    ".pptx",
    ".odt",
    ".ods",
    ".odp",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".mp3",
    ".wav",
    ".mp4",
    ".webm",
}


def can_open(path):
    return path.suffix.lower() in VIEWABLE and (
        os.name == "nt" or not os.access(path, os.X_OK)
    )


def file_info(row, parent):
    return {
        "id": row["id"],
        "title": row["title"],
        "coverage": row["coverage"],
        "saved": False,
        "viewable": False,
        "original_id": None,
        "comment": parent.startswith("comment/"),
    }


def set_original(info, record_id, path):
    if path:
        info.update(saved=True, original_id=record_id, viewable=can_open(path))


def _attachments(db, source, parents, earlier):
    types = ("archived attachment",) if earlier else ("attachment", "linked attachment")
    placeholders = ",".join("?" for _ in types)

    # The array key preserves the exercise → task → comment order. Look up
    # every file in a section and its exact original version in a single pass.
    def rows(path, join=""):
        return db.execute(
            f"""SELECT r.id,r.scope,r.key,r.title,r.parent,r.version,r.coverage,{path} AS original
                FROM json_each(?) w CROSS JOIN records r
                {join}
                WHERE r.source=? AND r.scope=json_extract(w.value,'$[0]')
                  AND r.parent=json_extract(w.value,'$[1]') AND r.kind IN ({placeholders})
                ORDER BY w.key,r.id""",
            (json.dumps(list(dict.fromkeys(parents))), source, *types),
        )

    try:
        return rows(
            "f.path",
            """LEFT JOIN file_originals f ON f.source=r.source
            AND f.scope=r.scope AND f.key=r.key AND f.version=r.version""",
        )
    except sqlite3.OperationalError as exc:
        # The manifest is created lazily after the first original is saved.
        if "no such table: file_originals" not in str(exc):
            raise
        return rows("NULL")


def archived_files(archive, source, parents, shared=(), *, earlier=False, role_of=None):
    files = {}
    for f in _attachments(archive.db, source, parents, earlier):
        parent = f["parent"]
        role = role_of(f) if role_of else None
        identity = f["id"]
        if shared and (f["scope"], parent) in shared and "/file/" in f["key"]:
            # A personal submission must stay separate even if an exercise
            # happens to point at the same version of the same file.
            identity = (
                f["key"].rsplit("/file/", 1)[1],
                f["version"],
                role == "submission",
            )
        info = files.setdefault(identity, file_info(f, parent))
        if role and info.get("role", "other") == "other":
            info["role"] = role
        if TEXT_QUALITY.get(f["coverage"], 0) > TEXT_QUALITY.get(info["coverage"], 0):
            info.update(id=f["id"], coverage=f["coverage"])
        if not info["saved"]:
            set_original(info, f["id"], manifest_path(archive, f["original"]))
    return list(files.values())
