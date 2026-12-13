"""A bounded, read-only view of a Time discussion already in the archive."""

import re

from .archive import TIME_MEMBER_RECORD, VISIBLE_RECORD

MAX_PAGE = 20
PREVIEW = 200
POST = "id,key,author,published,url,state,substr(body,1,?) AS body"
REPLIES = """FROM records INDEXED BY by_parent
             WHERE source='time' AND parent=? AND scope=? AND kind='reply'"""
CHAT = """WHERE source='time' AND scope=? AND kind IN ('message','reply')"""

# Time appends flattened, structured metadata to the original post. Only fold
# recognizable fields in the preview. The full archive text stays accessible.
_EXTRAS = re.compile(
    r"(?:^|\n)(?:metadata: (?:files|reactions|embeds|images|emojis|priority|acknowledgements):"
    r"|props: [\w.-]+:|hashtags: #|type: (?:system_|custom_))"
)


def message_preview(body, limit):
    match = _EXTRAS.search(body)
    text = body[: match.start()] if match else body
    return text[:limit].rstrip(), bool(match) or len(text) > limit


def _anchor(db, record_id):
    if type(record_id) is not int or not 1 <= record_id <= 2**63 - 1:
        return None
    post = db.execute(
        f"""SELECT id,scope,key,parent,kind,published,channel FROM records r
            WHERE id=? AND source='time' AND {VISIBLE_RECORD}""",
        (record_id,),
    ).fetchone()
    if post and post["kind"] in ("attachment", "linked attachment"):
        post = db.execute(
            """SELECT id,scope,key,parent,kind,published,channel FROM records
               WHERE source='time' AND scope=? AND key=?""",
            (post["scope"], post["parent"]),
        ).fetchone()
    return post if post and post["kind"] in ("message", "reply") else None


def _post(row):
    preview, truncated = message_preview(row["body"], PREVIEW)
    return {
        "id": row["id"],
        "author": row["author"],
        "own": row["state"] == "own",
        "published": row["published"],
        "url": row["url"],
        "preview": preview,
        "truncated": truncated,
        "file_count": 0,
        "files": [],
    }


def _files(db, scope, posts):
    if not posts:
        return
    marks = ",".join("?" for _ in posts)
    for row in db.execute(
        f"""SELECT parent,id,substr(title,1,160) title,coverage
            FROM records INDEXED BY by_parent
            WHERE source='time' AND parent IN ({marks}) AND scope=?
            AND kind IN ('attachment','linked attachment') ORDER BY id""",
        (*posts, scope),
    ):
        post = posts[row["parent"]]
        post["file_count"] += 1
        if len(post["files"]) < 4:
            post["files"].append({k: row[k] for k in ("id", "title", "coverage")})


def _chat_index(db):
    # Older archives can otherwise walk posts from every room via a date
    # index. Use the existing scope lookup until the next writable upgrade.
    indexed = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name='by_chat_post'"
    ).fetchone()
    return "by_chat_post" if indexed else "by_scope"


def nearby_anchor(db, anchor_id):
    """Offer the timeline only for dated posts with another saved neighbour."""
    row = db.execute(
        f"""SELECT id FROM records r WHERE id=? AND source='time'
            AND published>'' AND {TIME_MEMBER_RECORD}
            AND EXISTS (SELECT 1 FROM records n INDEXED BY {_chat_index(db)} WHERE n.source='time'
                AND n.scope=r.scope AND n.kind IN ('message','reply')
                AND n.published>'' AND n.id!=r.id)""",
        (anchor_id,),
    ).fetchone()
    return row[0] if row else None


def _side(db, index, scope, pivot, earlier, count):
    # Seek from the boundary in by_chat_post, including tied timestamps. A
    # newly imported post elsewhere in the chat cannot shift an offset.
    op, order = ("<", "DESC") if earlier else (">", "ASC")
    # A second lower bound on forward pages can make SQLite start at the
    # beginning of the room. A dated pivot already excludes undated rows.
    dated = "AND published>''" if earlier else ""
    return db.execute(
        f"""SELECT {POST},kind FROM records INDEXED BY {index}
            {CHAT} {dated} AND (published,id) {op} (?,?)
            ORDER BY published {order},id {order} LIMIT ?""",
        (PREVIEW + 1, scope, pivot["published"], pivot["id"], count),
    ).fetchall()


def _nearby(db, record_id, anchor, before, after, limit):
    scope = anchor["scope"]
    # Individually archived threads can be read without recorded membership.
    # Never expand those into an entire chat.
    if (
        not anchor["published"]
        or not db.execute(
            "SELECT 1 FROM channels WHERE id=? AND joined=1", (scope,)
        ).fetchone()
    ):
        return None
    cursor = before or after
    pivot = db.execute(
        f"SELECT {POST},kind FROM records {CHAT} AND id=? AND published!=''",
        (PREVIEW + 1, scope, cursor or anchor["id"]),
    ).fetchone()
    if not pivot:
        return None
    index = _chat_index(db)
    if cursor:
        side = _side(db, index, scope, pivot, bool(before), limit + 1)
        if not side:
            return None
        rows = side[:limit]
        if before:
            rows.reverse()
        earlier = bool(after) or len(side) > limit
        later = bool(before) or len(side) > limit
    else:
        left = _side(db, index, scope, pivot, True, limit)
        right = _side(db, index, scope, pivot, False, limit)
        # Near either edge, fill the spare places from the opposite side.
        n = min(len(left), max(limit // 2, limit - 1 - len(right)))
        m = limit - 1 - n
        rows = [*reversed(left[:n]), pivot, *right[:m]]
        earlier, later = len(left) > n, len(right) > m
    posts = {r["key"]: {**_post(r), "reply": r["kind"] == "reply"} for r in rows}
    _files(db, scope, posts)
    return {
        "record_id": record_id,
        "anchor_id": anchor["id"],
        "channel": anchor["channel"],
        "posts": list(posts.values()),
        "limit": limit,
        "earlier": rows[0]["id"] if earlier else None,
        "later": rows[-1]["id"] if later else None,
    }


def thread_page(
    archive, record_id, offset=None, limit=6, *, nearby=False, before=None, after=None
):
    """Resolve a saved post, then read its thread or a window in its joined chat."""
    if type(limit) is not int or not 1 <= limit <= MAX_PAGE:
        raise ValueError(f"limit must be between 1 and {MAX_PAGE}")
    if offset is not None and (type(offset) is not int or not 0 <= offset < 2**31):
        raise ValueError("invalid reply offset")
    if type(nearby) is not bool or any(
        v is not None and (type(v) is not int or not 1 <= v < 2**63)
        for v in (before, after)
    ):
        raise ValueError("invalid nearby message boundary")
    if (before and after) or (offset is not None and (nearby or before or after)):
        raise ValueError("choose a single timeline direction or a reply offset")
    db = archive.db
    anchor = _anchor(db, record_id)
    if not anchor:
        return None
    if nearby or before or after:
        return _nearby(db, record_id, anchor, before, after, limit)
    scope = anchor["scope"]
    is_reply = anchor["kind"] == "reply"
    key = anchor["parent"] if is_reply else anchor["key"]
    if not key:
        return None
    total, preceding = db.execute(
        f"SELECT count(*),coalesce(sum((published,id) < (?,?)),0) {REPLIES}",
        (anchor["published"], anchor["id"], key, scope),
    ).fetchone()
    selected = (preceding // limit) * limit if is_reply else 0
    if offset is None:
        offset = selected
    root = db.execute(
        f"SELECT {POST} FROM records WHERE source='time' AND scope=? AND key=? AND kind='message'",
        (PREVIEW + 1, scope, key),
    ).fetchone()
    replies = db.execute(
        f"SELECT {POST} {REPLIES} ORDER BY published,id LIMIT ? OFFSET ?",
        (PREVIEW + 1, key, scope, limit, offset),
    ).fetchall()
    posts = {r["key"]: _post(r) for r in replies}
    if root:
        posts[key] = _post(root)
    _files(db, scope, posts)
    gap = db.execute(
        "SELECT 1 FROM issues WHERE source='time' AND scope=? LIMIT 1",
        (f"{scope}/thread/{key}",),
    ).fetchone()
    return {
        "record_id": record_id,
        "anchor_id": anchor["id"],
        "channel": anchor["channel"],
        "root": posts.get(key),
        "replies": [posts[r["key"]] for r in replies],
        "total": total,
        "offset": offset,
        "limit": limit,
        "anchor_offset": selected,
        "incomplete": not root or bool(gap),
    }
