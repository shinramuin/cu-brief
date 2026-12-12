"""Resolve one dashboard entry from the local archive, without fetching a source."""

import os
import re
import subprocess
import sys
from urllib.parse import urlsplit

from .common import Problem
from .library import original_path
from .study import file_path
from .submission_evidence import assignment_location, assignment_material

FIELD = re.compile(r"^([a-zA-Z][\w.-]*):(?: |$)(.*)")
TEXT_QUALITY = {"text": 2, "partial": 1}
PROSE = {
    "description",
    "viewContent",
    "text",
    "content",
    "markdown",
    "instruction",
    "instructions",
}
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


def archived_files(archive, source, parents, shared=()):
    files = {}
    for s, k in dict.fromkeys(parents):
        for f in archive.db.execute(
            """SELECT id,key,title,version,coverage FROM records
                WHERE source=? AND scope=? AND parent=? AND kind IN ('attachment','linked attachment')
                ORDER BY id""",
            (source, s, k),
        ):
            identity = f["id"]
            if (s, k) in shared and "/file/" in f["key"]:
                identity = (f["key"].rsplit("/file/", 1)[1], f["version"])
            info = files.setdefault(
                identity,
                {
                    "id": f["id"],
                    "title": f["title"],
                    "coverage": f["coverage"],
                    "saved": False,
                    "viewable": False,
                    "original_id": None,
                    "comment": k.startswith("comment/"),
                },
            )
            if TEXT_QUALITY.get(f["coverage"], 0) > TEXT_QUALITY.get(
                info["coverage"], 0
            ):
                info.update(id=f["id"], coverage=f["coverage"])
            if not info["saved"]:
                path = original_path(archive, source, s, f["key"], f["version"])
                if path:
                    info.update(
                        saved=True,
                        original_id=f["id"],
                        viewable=can_open(path),
                    )
    return list(files.values())


def theme_key(lesson):
    # Older archive rows store the topic relationship in their canonical LMS URL.
    if re.fullmatch(r"theme/\d+", lesson["parent"]):
        return lesson["parent"]
    match = re.search(r"/themes/(\d+)/longreads/(\d+)/?$", urlsplit(lesson["url"]).path)
    if match and lesson["key"] == f"lesson/{match[2]}":
        return f"theme/{match[1]}"
    return None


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
        parents = [(scope, r["key"])]
        notes = []
        for m in archive.db.execute(
            """SELECT id,key,substr(body,1,4096) body FROM records
               WHERE source='lms' AND scope=? AND parent=? AND kind='material' ORDER BY id""",
            (scope, r["key"]),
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


def activity_name(body):
    # The LMS grades tasks by activity. Its exercise discriminator selects a form renderer.
    match = re.search(r"(?:^|\n)activity: (?:id: \d+\n)?name: ([^\n]+)", body)
    return match[1].strip() if match else None


def entry_details(archive, record_id):
    row = archive.db.execute(
        "SELECT * FROM records WHERE id=?", (record_id,)
    ).fetchone()
    if not row:
        raise Problem("Archive record not found")
    source, scope, key = (row[k] for k in ("source", "scope", "key"))
    descriptions, facts, comments = [], {}, []
    parents = [(scope, key)]
    material = None
    if source == "lms" and row["kind"] == "assignment":
        material = assignment_material(archive, row)
        body = re.split(r"\n(?:listing|deadline): id: ", row["body"], maxsplit=1)[0]
        if material:
            parents.append((material["scope"], material["key"]))
            descriptions.extend(prose(material["body"], PROSE))
        # A submitted answer is separate from the task instructions.
        instructions = body.partition("\nsolution:")[0]
        descriptions.extend(prose(instructions, PROSE))
        data = fields(instructions)
        if not data and instructions.strip():
            descriptions.append(instructions.strip())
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
        theme = re.search(r"^theme: id: \d+\nname: ([^\n]+)", body, re.MULTILINE)
        if theme:
            facts["theme"] = theme[1]
        for c in archive.db.execute(
            """SELECT id,key,body,author,published FROM records INDEXED BY by_scope
                WHERE source='lms' AND scope=? AND parent=? AND kind='comment' ORDER BY published,id""",
            (scope, key),
        ):
            parents.append((scope, c["key"]))
            comments.append(
                {
                    "id": c["id"],
                    "author": c["author"] or fields(c["body"]).get("name", ""),
                    "published": c["published"],
                    "text": "\n\n".join(prose(c["body"], {"content", "text"}))[:800],
                }
            )
    elif source == "yandex":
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
    else:
        descriptions = [row["body"]]
    if row["state"]:
        facts["state"] = row["state"]

    shared = {(scope, key), (material["scope"], material["key"])} if material else ()
    return {
        "description": "\n\n".join(dict.fromkeys(descriptions)),
        "facts": facts,
        "comments": comments,
        "files": archived_files(archive, source, parents, shared),
        "lessons": lesson_resources(archive, row)
        if source == "lms" and row["kind"] == "assignment"
        else [],
        "material_id": material["id"] if material else None,
    }


def can_open(path):
    return path.suffix.lower() in VIEWABLE and (
        os.name == "nt" or not os.access(path, os.X_OK)
    )


def open_original(archive, record_id, *, folder=False):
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
