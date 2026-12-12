"""Read personal LMS results, activity settings and the linked course syllabus."""

import re
from collections import defaultdict
from urllib.parse import urlsplit


def _fields(text):
    return dict(line.split(": ", 1) for line in text.splitlines() if ": " in line)


def _groups(text, start):
    """Split the LMS text renderer's repeated top-level objects."""
    blocks = re.split(r"(?m)^(?=" + re.escape(start) + r": )", text)
    return [_fields(block) for block in blocks if block.startswith(start + ": ")]


def _number(value):
    if value is None or not re.fullmatch(r"-?\d+(?:[.,]\d+)?", str(value)):
        return None
    return float(str(value).replace(",", "."))


def _integer(value):
    return int(value) if value is not None and value.isdigit() else None


def _flag(value):
    return {"True": True, "False": False}.get(value)


def _summary(fields):
    return {
        "total": _number(fields.get("total")),
        "activities_blocked": _flag(fields.get("activitiesBlockerTriggered")),
        "course_blocked": _flag(fields.get("courseBlockerTriggered")),
        "blocker_enabled": _flag(fields.get("blockerEnabled")),
        "blocker_score": _number(fields.get("blockerScore")),
    }


def courses(archive):
    """List enrolled and listener courses using stable LMS course identifiers."""
    overview = archive.db.execute(
        "SELECT body FROM records WHERE source='lms' AND key='/performance/student'"
    ).fetchone()
    results = {}
    if overview:
        results = {
            _integer(fields["id"]): fields
            for fields in _groups(overview["body"].removeprefix("courses: "), "id")
        }
    items = []
    for row in archive.db.execute(
        "SELECT id,scope,title FROM records WHERE source='lms' AND kind='course' ORDER BY title,id"
    ):
        match = re.fullmatch(r"course/(\d+)", row["scope"])
        if not match:
            continue
        identifier = int(match[1])
        fields = results.get(identifier, {})
        items.append(
            {
                "id": identifier,
                "title": row["title"],
                "record_id": row["id"],
                **_summary(fields),
                "enrollment": fields.get("courseStudentsStatus"),
            }
        )
    return {"courses": items}


def _personal_assessments(archive, performance):
    by_activity = defaultdict(dict)
    if not performance:
        return by_activity
    tasks = performance["body"].partition("\nblockers:")[0].removeprefix("tasks: ")
    for task in _groups(tasks, "id"):
        task_id = _integer(task["id"])
        activity = task.get("activity", "").removeprefix("id: ")
        if task_id is None or not activity.isdigit():
            continue
        row = archive.db.execute(
            "SELECT id,title FROM records WHERE source='lms' AND scope=? AND key='task' AND kind='assignment'",
            (f"task/{task_id}",),
        ).fetchone()
        by_activity[activity][task_id] = {
            "task_id": task_id,
            "exercise_id": _integer(task.get("exerciseId")),
            "title": row["title"] if row else f"Задание LMS №{task_id}",
            "state": task.get("state"),
            "score": _number(task.get("score")),
            "max_score": _number(task.get("maxScore")),
            "normalized_score": _number(task.get("normalizedScore")),
            "record_id": row["id"] if row else None,
            "source_id": row["id"] if row else performance["id"],
        }
    return by_activity


def _activities(settings, performance, personal):
    result = []
    for fields in _groups(settings, "exercisesCount"):
        activity = fields.get("id")
        if not activity:
            continue
        assessments = list(personal[activity].values())
        scores = [
            item["normalized_score"]
            for item in assessments
            if item["state"] in {"evaluated", "failed"}
        ]
        values = [value for value in scores if value is not None]
        average = sum(values) / len(values) if values else None
        requirements = []
        count = _integer(fields.get("atLeastScoreBlocker", "").removeprefix("count: "))
        threshold = _number(fields.get("threshold"))
        incomplete = not performance.startswith("tasks: ") or None in scores
        if count is not None and threshold is not None:
            achieved = sum(value >= threshold for value in values)
            status = (
                "met"
                if achieved >= count
                else "unknown"
                if incomplete or not values
                else "unmet"
            )
            requirements.append(
                {
                    "kind": "count",
                    "threshold": threshold,
                    "needed": count,
                    "achieved": None if incomplete and not values else achieved,
                    "status": status,
                }
            )
        threshold = _number(fields.get("averageScoreThreshold"))
        expected = _integer(fields.get("maxExercisesCount"))
        if threshold is not None:
            status = "unknown"
            if average is not None and expected == len(values) and not incomplete:
                status = "met" if average >= threshold else "unmet"
            requirements.append(
                {
                    "kind": "average",
                    "threshold": threshold,
                    "needed": None,
                    "achieved": average,
                    "status": status,
                }
            )
        result.append(
            {
                "id": _integer(activity),
                "name": fields.get("name", ""),
                "weight": _number(fields.get("weight")),
                "weight_scope": "activity",
                "assessments": assessments,
                "expected": expected,
                "best_count": _integer(fields.get("bestScoresCount")),
                "graded": len(values) if performance.startswith("tasks: ") else None,
                "average": average,
                "requirements": requirements,
            }
        )
    return result


def _syllabus(archive, record):
    url = _fields(record["body"]).get("syllabusUrl", "")
    path = urlsplit(url).path
    if not re.fullmatch(r"/space/[\w-]+/article/[\w-]+", path):
        return None
    return archive.db.execute(
        "SELECT id,body FROM records WHERE source='handlog' AND key=?", (path,)
    ).fetchone()


def _official_blockers(performance):
    if performance is None:
        return None, {}
    marker = re.search(r"^blockers:[ \t]*", performance["body"], re.MULTILINE)
    if not marker:
        return None, {}
    text = performance["body"][marker.end() :]
    blockers = []
    for fields in _groups(text, "activityId"):
        blockers.append(
            {
                "activity_id": _integer(fields["activityId"]),
                "name": fields.get("activityName"),
                "needed": _integer(
                    fields.get("atLeastScoreBlocker", "").removeprefix("count: ")
                ),
                "threshold": _number(fields.get("threshold")),
                "average_threshold": _number(fields.get("averageScoreThreshold")),
                "record_id": performance["id"],
            }
        )
    return blockers, _summary(_fields(text))


def _recovery(syllabus):
    guidance = []
    if syllabus:
        for line in syllabus["body"].splitlines():
            if line.startswith(("Пересдача —", "Retake is ", "Retake\xa0is ")):
                guidance.append(
                    {
                        "text": line.split("Подробнее")[0]
                        .split("More details")[0]
                        .strip(),
                        "record_id": syllabus["id"],
                    }
                )
    return guidance


def _next_steps(activities, blockers):
    steps = []
    by_id = {a["id"]: a for a in activities}
    for blocker in blockers or []:
        activity = by_id.get(blocker["activity_id"], {})
        threshold = blocker["threshold"]
        below = [
            x
            for x in activity.get("assessments", [])
            if x["normalized_score"] is not None
            and threshold is not None
            and x["normalized_score"] < threshold
        ]
        records = [blocker["record_id"], *(x["source_id"] for x in below)]
        text = f"Уточни у команды курса, какие работы по активности «{blocker['name']}» ещё можно закрыть и в какие сроки."
        steps.append(
            {
                "activity_id": blocker["activity_id"],
                "text": text,
                "record_ids": list(dict.fromkeys(records)),
                "personal_eligibility": None,
                "personal_retake_date": None,
            }
        )
    return steps


def course(archive, identifier):
    """Detail one course. An absent score, rule or threshold stays unknown."""
    identifier = str(identifier).removeprefix("course/")
    if not identifier.isdigit():
        return None
    detail = next(
        (item for item in courses(archive)["courses"] if item["id"] == int(identifier)),
        None,
    )
    if detail is None:
        return None
    scope = f"course/{detail['id']}"
    records = {
        row["key"]: row
        for row in archive.db.execute(
            """SELECT id,key,body FROM records WHERE source='lms' AND scope=?
        AND key IN (?, 'details','details/activities','details/student-performance')""",
            (scope, scope),
        )
    }
    sources = {"course": detail["record_id"]}
    overview = archive.db.execute(
        "SELECT id FROM records WHERE source='lms' AND key='/performance/student'"
    ).fetchone()
    if overview:
        sources["overview"] = overview["id"]
    performance = records.get("details/student-performance")
    settings = records.get("details/activities")
    syllabus = _syllabus(archive, records.get("details") or records[scope])
    for key, row in (
        ("performance", performance),
        ("activities", settings),
        ("syllabus", syllabus),
    ):
        if row:
            sources[key] = row["id"]
    performance_text = performance["body"] if performance else ""
    official_blockers, summary = _official_blockers(performance)
    summary_sources = {
        key: sources.get("overview") for key in _summary({}) if detail[key] is not None
    }
    for key, value in summary.items():
        if value is not None:
            detail[key] = value
            summary_sources[key] = performance["id"]
    rules = []
    threshold = None
    if syllabus:
        section = re.search(
            r"^(?:Система оценивания и блокеры|Блокеры|Completion Requirements)[ \t]*\n"
            r"(.*?)(?=^(?:Формат пересдач|Retake and Resubmission|Resubmission Policy)|\Z)",
            syllabus["body"],
            re.DOTALL | re.MULTILINE | re.IGNORECASE,
        )
        if section:
            rules = [line.strip() for line in section[1].splitlines() if line.strip()]
            match = re.search(
                r"(?:Чтобы сдать курс, (?:тебе )?нужно набрать не менее |"
                r"To pass the course, you must achieve a (?:minimum score of |total score of at least ))"
                r"(\d+(?:[.,]\d+)?)",
                " ".join(rules),
                re.IGNORECASE,
            )
            if match and "Блокеры" not in rules:
                threshold = _number(match[1])
    activities = _activities(
        settings["body"] if settings else "",
        performance_text,
        _personal_assessments(archive, performance),
    )
    gaps = []
    if not activities:
        gaps.append("В архиве нет настроек активностей LMS.")
    if not performance_text.startswith("tasks: "):
        gaps.append("В архиве нет списка личных результатов LMS.")
    if threshold is None:
        gaps.append("Проходной балл по формуле курса не подтверждён.")
    recovery = _recovery(syllabus)
    return {
        **detail,
        "activities": activities,
        "pass_threshold": threshold,
        "official_blockers": official_blockers,
        "summary_sources": summary_sources,
        "recovery_guidance": recovery,
        "next_steps": _next_steps(activities, official_blockers),
        "syllabus_rules": rules,
        "sources": sources,
        "gaps": gaps,
    }
