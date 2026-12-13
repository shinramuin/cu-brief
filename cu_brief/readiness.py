"""Find submission instructions in an assignment or its named course materials."""

import re
from urllib.parse import unquote, urlsplit

from .archive import VISIBLE_RECORD
from .submission_evidence import task_parts

DIRECTIVE = re.compile(
    r"\b(?:загрузи(?:те|ть)?|приложи(?:те|ть)?|прикрепи(?:те|ть)?|заполни(?:те|ть)?|"
    r"сдайте|сдай|сдать|сда[её]тся|представьте|подготовь(?:те)?|назови(?:те)?|сохрани(?:те)?|"
    r"реализуйте|решите|укажите|покажите|постройте|вычислите|объясните|докажите|"
    r"submit|attach|include|upload|implement|provide|must)\b",
    re.IGNORECASE,
)
HEADING = re.compile(
    r"^(?:что (?:нужно )?сда(?:ва)?ть|что сда[её]м|what to submit|deliverables|submission requirements)\s*[:.]?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
END = re.compile(
    r"^(?:когда сдавать|сроки сдачи|deadline|due date)\b", re.IGNORECASE | re.MULTILINE
)
STRIP_TITLE = re.compile(
    r"^(?:кейс|дз|задание|проект|case|assignment)\s*\d+[.:\s–-]+", re.IGNORECASE
)


def matching_briefs(archive, course, title):
    """Require the named course channel and an exact document heading for the named assignment."""
    topic = STRIP_TITLE.sub("", title).strip()
    tokens = re.findall(r"[^\W_]+", topic, re.UNICODE)
    if not course or len(tokens) < 2 or len(topic) < 8:
        return []
    info = archive.db.execute(
        "SELECT body FROM records WHERE source='lms' AND scope=? AND key='details'",
        ("course/" + course,),
    ).fetchone()
    link = (
        re.search(r"^timeChannelUrl: (\S+)$", info[0], re.MULTILINE) if info else None
    )
    if not link:
        return []
    uri = urlsplit(link[1])
    if uri.hostname != "time.cu.ru" or "/channels/" not in uri.path:
        return []
    channel = unquote(uri.path.rstrip("/").rsplit("/", 1)[-1]).casefold()
    query = " AND ".join('"' + t + '"' for t in tokens)
    rows = archive.db.execute(
        f"""SELECT r.* FROM idx JOIN records r ON r.id=idx.rowid
         WHERE idx MATCH ? AND r.source='time' AND {VISIBLE_RECORD} AND r.kind IN ('attachment','linked attachment')""",
        (query,),
    )
    return [
        r
        for r in rows
        if r["channel"].casefold() == channel
        and any(
            line.strip(' «»"“”:\t').casefold() == topic.casefold()
            for line in r["body"].splitlines()[:5]
        )
    ]


def _deliverables(section):
    current = ""
    for line in section.splitlines():
        line = line.strip()
        if not line or line.isdigit():
            continue
        if current and line.startswith(("•", "- ", "* ")):
            yield current
            current = ""
        current = (current + " " + line.lstrip("•*- ")).strip()
        if current.endswith((".", ";", "!")):
            yield current
            current = ""
    if current:
        yield current


def instructions(row):
    raw = row["body"]
    if row["source"] == "time" and row["kind"] in ("reply", "message"):
        raw = re.split(r"\n(?:metadata|props):", raw, maxsplit=1)[0]
    elif row["kind"] == "assignment":
        raw, _ = task_parts(raw)
    section = HEADING.search(raw)
    if section and row["kind"] in (
        "material",
        "attachment",
        "linked attachment",
        "assignment",
    ):
        yield from _deliverables(END.split(raw[section.end() :], maxsplit=1)[0])
        return
    if row["kind"] in ("attachment", "linked attachment"):
        # Arbitrary PDF line breaks can cut a sentence in half. Keep the reference
        # available and only promote an explicit, intact direction to the checklist.
        lines = [
            line for line in raw.splitlines() if line.rstrip().endswith((".", "!"))
        ]
    else:
        lines = raw.splitlines()
    alternatives = []
    for line in lines:
        line = re.sub(
            r"^(?:(?:viewContent|description|content|text|value|markdown|instruction):\s*)+",
            "",
            line.strip(),
        ).strip("*• ")
        if re.match(r"^(?:Вариант|Option)\s+\d+\b", line, re.IGNORECASE):
            alternatives.append(line)
            continue
        if alternatives:
            yield "\n".join(alternatives)
            alternatives = []
        if re.match(r"^(?:[A-Za-z][\w.-]*:|https?://|>)", line) or line.endswith(":"):
            continue
        for sentence in re.split(r"(?<=[.!?])\s+(?=[А-ЯA-Z])", line):
            if 8 <= len(sentence) <= 1400 and DIRECTIVE.search(sentence):
                yield sentence
    if alternatives:
        yield "\n".join(alternatives)


def deliverable(text, paths):
    folded = text.casefold()
    compact = re.sub(r"\s+", "", folded)
    fmt = ""
    if ("ссылк" in folded or "link" in folded) and (
        "colab" in compact or "чтени" in compact or "read" in compact
    ):
        fmt = "readable_link"
    elif "ipynb" in folded:
        fmt = "ipynb"
    elif "pdf" in folded:
        fmt = "pdf"
    return {
        "format": fmt,
        "candidates": [
            p
            for p in paths
            if fmt in ("pdf", "ipynb") and p.casefold().endswith("." + fmt)
        ],
    }
