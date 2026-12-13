"""Browse distinct, currently visible conversations in the saved Time archive."""

import re
from functools import cache
from pathlib import Path
from typing import Literal, get_args

from .common import Problem

Category = Literal["all", "direct", "groups", "channels"]
TYPES = {"D": "direct", "P": "private", "O": "public", "G": "group"}
CATEGORIES = {
    "direct": ("direct",),
    "groups": ("group",),
    "channels": ("private", "public"),
}


@cache
def _directory_sql():
    # CLI help and unrelated commands must also work in a partial installation.
    try:
        return Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise Problem(
            "Reinstall CU Brief to restore the Time conversation reader"
        ) from error


def _chat(row):
    match = re.search(r"^type: ([DGPO])$", row["metadata"], re.MULTILINE)
    return {
        "id": row["id"],
        "name": row["name"],
        "type": TYPES[match[1]] if match else "unknown",
        "last_message_at": row["last_message_at"] or None,
        "messages": row["messages"],
    }


def _fold(value):
    return value.lower().replace("ё", "е")


def browse_time(
    archive,
    *,
    chat_record=0,
    category="all",
    query="",
    files_only=False,
    phrase=False,
    whole_numbers=False,
    file_type="all",
    name_only=False,
    added_first=False,
    offset=0,
    limit=20,
):
    """Use a visible record ID as the scope anchor even for identically named rooms."""
    if (
        type(chat_record) is not int
        or not 0 <= chat_record < 2**63
        or category not in get_args(Category)
        or (chat_record and category != "all")
        or type(files_only) is not bool
        or type(phrase) is not bool
        or type(whole_numbers) is not bool
        or type(name_only) is not bool
        or type(added_first) is not bool
        or (
            not chat_record
            and (
                files_only
                or phrase
                or whole_numbers
                or name_only
                or added_first
                or file_type != "all"
            )
        )
        or type(limit) is not int
        or not 1 <= limit <= 50
        or type(offset) is not int
        or not 0 <= offset < 2**31
        or not isinstance(query, str)
        or len(query) > 320
    ):
        raise Problem("Invalid Time conversation filter or page")
    query = query.strip()
    rows = archive.db.execute(_directory_sql(), (chat_record,))
    response = {"next_offset": None}
    if not chat_record:
        words = _fold(query).split()
        chats = [
            c
            for c in map(_chat, rows)
            if (category == "all" or c["type"] in CATEGORIES[category])
            and all(term in _fold(c["name"]) for term in words)
        ]
        response["total"] = len(chats)
        items = chats[offset : offset + limit + 1]
    else:
        row = rows.fetchone()
        if not row:
            raise Problem("Time conversation unavailable in this archive")
        response["conversation"] = _chat(row)
        if len(re.findall(r"[^\W_]+", query)) > 32:
            raise Problem("Limit search to 32 words")
        items = archive.search(
            query,
            offset=offset,
            limit=limit + 1,
            time_scope=row["scope"],
            files_only=files_only,
            phrase=phrase,
            whole_numbers=whole_numbers,
            file_type=file_type,
            name_only=name_only,
            added_first=added_first,
        )
    if len(items) > limit:
        response["next_offset"] = offset + limit
    response["items"] = items[:limit]
    return response
