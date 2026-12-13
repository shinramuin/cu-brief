"""Find explicit commitments in the student's own Time posts and cite local context."""

import re

from .archive import VISIBLE_RECORD

_COMMITMENT = re.compile(
    r"\b(?:донесу|принесу|отнесу|заберу|передам|скину|пришлю|отправлю|вышлю|"
    r"перешлю|закину|загружу|прикреплю|выложу|сделаю|доделаю|подготовлю|"
    r"закончу|завершу|исправлю|доработаю|заполню|оформлю|решу|сдам|подпишу|"
    r"напишу|отвечу|сообщу|уточню|узнаю|проверю|посмотрю|приду|подойду|"
    r"схожу|зайду|позвоню|созвонюсь|свяжусь|оплачу|добавлю|"
    r"i(?:['’]ll| will)\s+(?:send|submit|finish|upload|bring|check|prepare|ask|share|deliver|attach|call|confirm|correct))\b",
    re.IGNORECASE,
)
_UNCERTAIN = re.compile(
    r"\b(?:если|может быть|возможно|наверное|постараюсь|попробую|"
    r"вряд ли|не уверен[а]?|не знаю|не факт|не обещаю|не могу обещать|не смогу|"
    r"передумал[а]?|(?:сказал[аи]?|написал[аи]?|думал[аи]?|спросил[аи]?|считал[аи]?)\s*,?\s*(?:что|когда)|"
    r"if|might|maybe|probably|unless)\b",
    re.IGNORECASE,
)
_QUOTED = re.compile(
    r'«[^»]*(?:»|$)|“[^”]*(?:”|$)|„[^“]*(?:“|$)|"[^"]*(?:"|$)|`[^`]*(?:`|$)'
)


def promise_text(row):
    raw = re.split(
        r"^(?:props|metadata|type|hashtags):",
        row["body"],
        maxsplit=1,
        flags=re.MULTILINE,
    )[0]
    fenced = False
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced or stripped.startswith(">"):
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", stripped):
            visible = _QUOTED.sub(" ", sentence)
            if "?" in visible or _UNCERTAIN.search(visible):
                continue
            for match in _COMMITMENT.finditer(visible):
                if not re.search(
                    r"\bне\s+(?:\w+\s+){0,2}$", visible[: match.start()], re.IGNORECASE
                ):
                    return sentence
    return None


def _context(archive, row):
    root = row["parent"] or row["key"]
    if (
        row["parent"]
        or archive.db.execute(
            "SELECT 1 FROM records WHERE source='time' AND scope=? AND parent=? AND kind='reply' LIMIT 1",
            (row["scope"], root),
        ).fetchone()
    ):
        return "thread", "(key=:root OR parent=:root)"
    channel = archive.db.execute(
        "SELECT body FROM records WHERE source='time' AND scope=? AND key='channel' AND kind='channel'",
        (row["scope"],),
    ).fetchone()
    channel_type = (
        re.search(r"^type: ([DOIPG])$", channel["body"], re.MULTILINE)
        if channel
        else None
    )
    direct = (
        channel_type[1] == "D"
        if channel_type
        else (row["channel"] == "DM" or row["channel"].startswith("DM · "))
    )
    if row["published"] and direct:
        return (
            "nearby_dm",
            """parent='' AND kind='message' AND
            abs(julianday(published)-julianday(:posted))<=1""",
        )
    return "post", "key=:root"


def _evidence(archive, row, offset, limit):
    context, match = _context(archive, row)
    args = {
        "scope": row["scope"],
        "root": row["parent"] or row["key"],
        "promise": row["id"],
        "posted": row["published"],
        "offset": offset,
        "limit": limit,
    }
    query = f"""WITH posts AS (
        SELECT id,key,title,kind,published FROM records
        WHERE source='time' AND scope=:scope AND kind IN ('message','reply') AND ({match})
    ), evidence AS (
        SELECT id,title,kind,published,id post_id,0 is_file FROM posts WHERE id!=:promise
        UNION ALL
        SELECT f.id,f.title,f.kind,p.published,p.id,1 FROM records f
        JOIN posts p ON p.key=f.parent WHERE f.source='time' AND f.scope=:scope
            AND f.kind IN ('attachment','linked attachment')
    ) """
    total = archive.db.execute(
        query + "SELECT count(*) FROM evidence", args
    ).fetchone()[0]
    rows = archive.db.execute(
        query
        + """SELECT id,title,kind,published,post_id,is_file FROM evidence
        ORDER BY julianday(published),post_id,is_file,id LIMIT :limit OFFSET :offset""",
        args,
    )
    items = []
    for item in rows:
        items.append(
            {
                "id": item["id"],
                "title": item["title"],
                "kind": item["kind"],
                "published": item["published"],
                "post_id": item["post_id"],
                "relation": "file" if item["is_file"] else context,
            }
        )
    return {
        "context_type": context,
        "items": items,
        "total": total,
        "offset": offset,
        "limit": limit,
    }


def promise_evidence(archive, record_id, *, offset=0, limit=20):
    if offset < 0 or not 1 <= limit <= 100:
        raise ValueError("Invalid evidence page")
    row = archive.db.execute(
        f"""SELECT id,key,scope,parent,channel,published,body FROM records r
        WHERE id=? AND {VISIBLE_RECORD} AND source='time' AND state='own' AND kind IN ('message','reply')""",
        (record_id,),
    ).fetchone()
    if not row or not promise_text(row):
        raise ValueError("Unknown promise")
    return _evidence(archive, row, offset, limit)


def promises(archive, marks_reader):
    result = []
    for row in archive.db.execute(f"""SELECT id,source,key,scope,parent,channel,published,body FROM records r
       WHERE {VISIBLE_RECORD} AND source='time' AND state='own' AND kind IN ('message','reply')
       ORDER BY published DESC,id DESC"""):
        text = promise_text(row)
        if text:
            evidence = _evidence(archive, row, 0, 8)
            result.append(
                {
                    "id": row["id"],
                    "text": text,
                    "channel": row["channel"],
                    "published": row["published"],
                    "done": "promise" in marks_reader(archive, row),
                    "followups": evidence["items"],
                    "context_type": evidence["context_type"],
                    "followups_total": evidence["total"],
                }
            )
    return result
