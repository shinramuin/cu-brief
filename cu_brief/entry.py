"""Resolve one dashboard entry from the local archive, without fetching a source."""

import os
import re
import subprocess
import sys
from urllib.parse import urlsplit

from .archive import VISIBLE_RECORD
from .attachments import archived_files, can_open, file_info, set_original
from .catalog import record_path
from .common import Problem
from .discussion import message_preview, nearby_anchor, thread_page
from .library import original_path
from .mail_view import MAX_BODY, mail_preview
from .submission_evidence import (
    assignment_assets,
    assignment_location,
    assignment_material,
    task_parts,
)

FIELD = re.compile(r"^([a-zA-Z][\w.-]*):(?: |$)(.*)")
PREVIEW_CHARS = 3500
PROSE = {
    "description",
    "viewContent",
    "text",
    "content",
    "markdown",
    "instruction",
    "instructions",
}


def prose(body, names, *, ical=False):
    """Recover multiline text from the collector's flattened field format."""
    parts, active = [], None
    for line in body.splitlines():
        field = FIELD.match(line)
        # iCal uses uppercase properties. CU JSON uses lower camel case.
        # Keep prose such as "Note: ..." inside a multiline LMS description.
        if field and (
            field[1] in names or (field[1].isupper() if ical else field[1][0].islower())
        ):
            name, value = field.groups()
            if name in names:
                while (nested := FIELD.match(value)) and nested[1] in PROSE | {"value"}:
                    value = nested[2]
                active = [value]
                parts.append(active)
            else:
                active = None
        elif active is not None:
            active.append(line)
    return list(dict.fromkeys(t for lines in parts if (t := "\n".join(lines).strip())))


def calendar_value(value):
    return re.sub(
        r"\\([nN,;\\])", lambda m: "\n" if m[1].lower() == "n" else m[1], value
    )


def fields(body):
    result = {}
    for line in body.splitlines():
        if m := FIELD.match(line):
            result.setdefault(m[1], m[2])
    return result


def theme_key(lesson):
    # Older archive rows store the topic relationship in their canonical LMS URL.
    if re.fullmatch(r"theme/\d+", lesson["parent"]):
        return lesson["parent"]
    match = re.search(r"/themes/(\d+)/longreads/(\d+)/?$", urlsplit(lesson["url"]).path)
    if match and lesson["key"] == f"lesson/{match[2]}":
        return f"theme/{match[1]}"
    return None


def lesson_blocks(archive, scope, lesson_key):
    parents = [(scope, lesson_key)]
    notes = []
    for m in archive.db.execute(
        """SELECT id,key,substr(body,1,4096) body FROM records
           WHERE source='lms' AND scope=? AND parent=? AND kind='material' ORDER BY id""",
        (scope, lesson_key),
    ):
        # Presentation, media and text blocks belong to the lesson. Other graded
        # exercises and their submissions belong to their own assignment.
        data = fields(m["body"])
        if data.get("discriminator") not in {
            "markdown",
            "file",
            "audio",
            "video",
            "videoPlatform",
            "image",
        }:
            continue
        parents.append((scope, m["key"]))
        if data.get("discriminator") == "markdown":
            text = "\n\n".join(
                prose(m["body"], {"viewContent", "description", "text", "markdown"})
            )
            if text:
                notes.append(
                    {
                        "id": m["id"],
                        "preview": text[:320] + ("…" if len(text) > 320 else ""),
                    }
                )
    return parents, notes


def lesson_resources(archive, task):
    course, lesson, _ = assignment_location(task)
    if not course or not lesson:
        return []
    scope = f"course/{course}"
    current = f"lesson/{lesson}"
    lessons = archive.db.execute(
        """SELECT id,key,title,parent,url FROM records WHERE source='lms' AND scope=?
           AND kind='lesson' ORDER BY id""",
        (scope,),
    ).fetchall()
    topic = next((theme_key(r) for r in lessons if r["key"] == current), None)
    groups = []
    for r in lessons:
        if r["key"] != current and (not topic or theme_key(r) != topic):
            continue
        parents, notes = lesson_blocks(archive, scope, r["key"])
        files = archived_files(archive, "lms", parents)
        if notes or files:
            groups.append(
                {
                    "id": r["id"],
                    "title": r["title"],
                    "current": r["key"] == current,
                    "notes": notes,
                    "files": files,
                }
            )
    return sorted(groups, key=lambda group: not group["current"])


def assignment_instructions(exercise, material):
    """Keep uploaded answers out of the exercise and the agent's task briefing."""
    parts = prose(material["body"], PROSE) if material else []
    parts.extend(prose(exercise, PROSE))
    if not fields(exercise) and exercise.strip():
        parts.append(exercise.strip())
    return "\n\n".join(dict.fromkeys(parts))


def activity_name(body):
    # The LMS grades tasks by activity. Its exercise discriminator selects a form renderer.
    match = re.search(r"(?:^|\n)activity: (?:id: \d+\n)?name: ([^\n]+)", body)
    return match[1].strip() if match else None


def entry_details(archive, record_id):
    row = archive.db.execute(
        f"""SELECT id,source,scope,key,parent,title,channel,kind,version,coverage,state,due,url,
                  CASE WHEN (source='lms' AND kind='assignment')
                         OR (source='yandex' AND kind NOT IN ('attachment','linked attachment'))
                       THEN body
                       WHEN source='mail' AND (kind='email' OR
                            (kind='attachment' AND lower(title) LIKE '%.ics'))
                       THEN substr(body,1,?) ELSE substr(body,1,?) END AS body
             FROM records r WHERE r.id=? AND {VISIBLE_RECORD}""",
        (MAX_BODY + 1, PREVIEW_CHARS + 1, record_id),
    ).fetchone()
    if not row:
        raise Problem("Archive record not found")
    source, scope, key = (row[k] for k in ("source", "scope", "key"))
    descriptions, facts, comments = [], {}, []
    parents = [(scope, key)]
    material = file = mail = submission = task_files = None
    notes = []
    truncated = False
    if row["kind"] in ("attachment", "linked attachment", "archived attachment"):
        file = file_info(row, row["parent"])
        set_original(
            file, row["id"], original_path(archive, source, scope, key, row["version"])
        )
    if source == "lms" and row["kind"] == "assignment":
        material = assignment_material(archive, row)
        instructions, _ = task_parts(row["body"])
        descriptions.append(assignment_instructions(instructions, material))
        task_files, evidence = assignment_assets(archive, row, material)
        submission = {
            "recorded": evidence["submission_status"] == "recorded",
            "submitted_at": evidence["submitted_at"],
            "missing_uploads": sum(
                f["record_id"] is None for f in evidence["uploaded_files"]
            ),
            "material_due": next(
                (
                    d["due"]
                    for d in evidence["deadlines"]
                    if d["kind"] == "material" and evidence["deadline_conflict"]
                ),
                None,
            ),
        }
        data = fields(instructions)
        material_fields = fields(material["body"]) if material else {}
        if name := activity_name(instructions) or (
            material and activity_name(material["body"])
        ):
            facts["activity"] = name
        for field in ("maxScore", "isLateDaysEnabled"):
            if value := data.get(field) or material_fields.get(field):
                facts[field] = value
        score = re.search(
            r"^score: ([^\n]+)", instructions.partition("\nexercise:")[0], re.MULTILINE
        )
        if score:
            facts["score"] = score[1]
        theme = re.search(
            r"^theme: id: \d+\nname: ([^\n]+)", instructions, re.MULTILINE
        )
        if theme:
            facts["theme"] = theme[1]
        for c in archive.db.execute(
            """SELECT id,key,body,author,published FROM records INDEXED BY by_scope
                WHERE source='lms' AND scope=? AND parent=? AND kind='comment' ORDER BY published,id""",
            (scope, key),
        ):
            comments.append(
                {
                    "id": c["id"],
                    "author": c["author"] or fields(c["body"]).get("name", ""),
                    "published": c["published"],
                    "text": "\n\n".join(prose(c["body"], {"content", "text"}))[:800],
                }
            )
    elif (
        source == "lms"
        and file is None
        and row["kind"] in {"material", "lesson", "theme", "course", "comment"}
    ):
        body = row["body"][:PREVIEW_CHARS]
        truncated = len(row["body"]) > PREVIEW_CHARS
        descriptions = [
            text
            for text in prose(body, PROSE)
            if not text.startswith(("id: ", "name: ", "filename: ", "type: ", "url: "))
        ]
        if not descriptions and not fields(body) and body.strip():
            descriptions = [body.strip()]
        if row["kind"] == "lesson":
            parents, notes = lesson_blocks(archive, scope, key)
        elif row["kind"] == "material" and (maximum := fields(body).get("maxScore")):
            facts["maxScore"] = maximum
    elif source == "yandex" and file is None:
        data = fields(row["body"])
        if any(k in data for k in ("DTSTART", "SUMMARY", "DESCRIPTION", "UID")):
            descriptions = [
                calendar_value(v)
                for v in prose(row["body"], {"DESCRIPTION"}, ical=True)
            ]
            facts = {
                k: calendar_value(data[k]).removeprefix("mailto:")
                for k in ("LOCATION", "ORGANIZER")
                if data.get(k)
            }
        else:
            # Shared Yandex calendars can use the web reader's JSON representation.
            descriptions = prose(row["body"], {"description"})
            if location := data.get("location"):
                facts["LOCATION"] = location
        if key.startswith("occurrence/"):
            # Generated occurrences refer to either a detached exception or its master.
            instance = key.removeprefix("occurrence/").rsplit("/", 1)[0]
            master = instance.rsplit("/", 1)[0] + "/"
            exception = archive.db.execute(
                "SELECT 1 FROM records WHERE source=? AND scope=? AND key=?",
                (source, scope, instance),
            ).fetchone()
            parents.append((scope, instance if exception else master))
    elif source == "mail" and (
        row["kind"] == "email"
        or (row["kind"] == "attachment" and row["title"].lower().endswith(".ics"))
    ):
        mail, text, truncated = mail_preview(
            row["body"],
            partial=row["coverage"] == "partial",
            attachment=file is not None,
        )
        if file and not mail["notice"]:
            mail = None
            text = row["body"][:PREVIEW_CHARS]
            truncated = len(row["body"]) > PREVIEW_CHARS
        descriptions = [text]
    elif source == "time" and row["kind"] in ("message", "reply"):
        text, truncated = message_preview(row["body"], PREVIEW_CHARS)
        descriptions = [text]
    else:
        truncated = len(row["body"]) > PREVIEW_CHARS
        descriptions = [row["body"][:PREVIEW_CHARS]]
    if row["state"] and source != "time":
        facts["state"] = row["state"]

    discussion = thread_page(archive, record_id) if source == "time" else None
    nearby = nearby_anchor(archive.db, discussion["anchor_id"]) if discussion else None
    if discussion and not (discussion["total"] or discussion["incomplete"] or file):
        discussion = None
    return {
        "submission": submission,
        "lms_path": record_path(archive, row) if source == "lms" else None,
        "notes": notes,
        "mail": mail,
        "discussion": discussion,
        "nearby_anchor": nearby,
        "assignment_header": {k: row[k] for k in ("title", "due", "channel")}
        if source == "lms" and row["kind"] == "assignment"
        else None,
        "assignment_preview": source == "lms"
        and row["kind"] == "assignment"
        and row["coverage"] == "partial",
        "description": "\n\n".join(dict.fromkeys(descriptions)),
        "truncated": truncated,
        "file": file,
        "facts": facts,
        "comments": comments,
        "files": task_files
        if task_files is not None
        else archived_files(archive, source, parents),
        "earlier_files": archived_files(archive, source, parents, earlier=True)
        if source == "handlog" and row["kind"] == "handbook article"
        else [],
        "lessons": lesson_resources(archive, row)
        if source == "lms" and row["kind"] == "assignment"
        else [],
        "material_id": material["id"] if material else None,
    }


def open_original(archive, record_id, *, folder=False):
    from .study import file_path

    path, _ = file_path(archive, record_id)
    if folder:
        path = path.parent
    elif not can_open(path):
        raise Problem("Open the containing folder for this file type")
    if sys.platform == "win32":
        os.startfile(path)
    else:
        subprocess.run(
            ["open" if sys.platform == "darwin" else "xdg-open", str(path)],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
