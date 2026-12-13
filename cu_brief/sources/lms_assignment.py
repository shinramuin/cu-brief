"""Read one existing personal assignment without reconciling its course or history."""

import re

from ..common import Problem
from ..file_io import download_batch
from ..progress import checkpoint, track
from ..read_ahead import read_ahead
from ..submission_evidence import assignment_location
from . import lms
from .lms_work import Assignment, pending_count, task_id


def lookup(archive, record_id):
    row = archive.db.execute(
        """SELECT scope,url,body,channel FROM records WHERE source='lms' AND id=?
           AND key='task' AND kind='assignment' AND scope GLOB 'task/[0-9]*'""",
        (record_id,),
    ).fetchone()
    if not row:
        raise Problem("Select a saved LMS assignment")
    task_id(row["scope"][5:])
    return row


def _check_owner(row, tid):
    linked = row.get("taskId") or (row.get("task") or {}).get("id")
    if linked is not None and task_id(linked) != tid:
        raise Problem("LMS returned material or feedback for another task")


def _fetch(api, stored, ahead):
    tid = task_id(stored["scope"][5:])
    # Both reads use the locally verified personal task ID. Only follow a
    # lesson link after checking the response against the archived location.
    path = f"/tasks/{tid}/comments"
    pending = ahead(lms.ROOT + path, offset=0, limit=lms.PAGE)
    task = api.json(lms.ROOT + f"/tasks/{tid}")
    checkpoint()
    if not isinstance(task, dict) or task_id(task.get("id")) != tid:
        raise Problem("Unexpected LMS assignment")
    ids = tuple(
        task_id((task.get(k) or {}).get("id"))
        for k in ("course", "longread", "exercise")
    )
    if any(
        old and int(old) != new
        for old, new in zip(assignment_location(stored), ids, strict=True)
    ):
        raise Problem("LMS assignment location changed. Use a full LMS import")
    cid, lid, eid = ids
    theme = (task.get("theme") or {}).get("id")
    url = stored["url"] or api.base + f"/learn/longreads/{lid}"
    if theme is not None:
        url = (
            api.base
            + f"/learn/courses/view/actual/{cid}/themes/{task_id(theme)}/longreads/{lid}"
        )
    name = task["course"].get("name") or stored["channel"]
    item = Assignment.from_feed(api.base, tid, task, {}, (url, name))
    item.validate()
    if not task["exercise"].get("name"):
        raise Problem("Incomplete LMS exercise")
    comments = list(lms.listing(api, path, pending=pending))
    for comment in comments:
        _check_owner(comment, tid)
        # Current LMS comments have UUIDs. Early imports used numbers.
        if "id" in comment and not re.fullmatch(
            r"[a-zA-Z0-9_-]{1,128}", str(comment["id"])
        ):
            raise Problem("Unexpected LMS comment identifier")
    exercise = None
    for block in lms.listing(api, f"/longreads/{lid}/materials"):
        if str(block.get("id")) == str(eid):
            _check_owner(block, tid)
            exercise = block
    return item, comments, exercise, f"course/{cid}", f"lesson/{lid}"


@download_batch()
def refresh(scan, stored, creds, report):
    api = lms._client(creds)
    try:
        # Validate all paginated responses before changing saved records.
        with read_ahead(lambda: lms._client(creds)) as ahead:
            item, comments, exercise, course, lesson = _fetch(api, stored, ahead)
        checkpoint()
        refs = [(item.scope, "task", item.task)]
        with scan.db:
            scan.db.execute("BEGIN IMMEDIATE")
            if exercise:
                key = lms.material_record(
                    scan, course, lesson, exercise, item.url, item.channel, item.title
                )
                refs.append((course, key, exercise))
            for i, comment in enumerate(comments):
                key = lms.comment_record(scan, item, i, comment)
                refs.append((item.scope, key, comment))
            # An interrupted transfer must remain eligible for a regular append.
            pending = [
                (scope, key, f)
                for scope, key, record in refs
                for f in lms.files(record)
            ]
            item.write(scan, item.task, pending=bool(pending))
            for scope, key, file in pending:
                lms.reserve_file(scan, scope, key, file, item.url, item.channel)
            scan.db.execute(
                "UPDATE lms_deadlines SET pending=?", (pending_count(scan.db),)
            )
            checkpoint()
        if pending:
            report.stage("files")
            for scope, key, f in track("files", pending):
                lms.store_file(scan, api, scope, key, f, item.url, item.channel)
            if not scan.problem_count:
                with scan.db:
                    scan.db.execute("BEGIN IMMEDIATE")
                    scan.db.execute(
                        "UPDATE records SET coverage='text' WHERE source='lms' AND scope=? AND key='task' AND seen=?",
                        (item.scope, scan.tag),
                    )
                    scan.db.execute(
                        "UPDATE lms_deadlines SET pending=?", (pending_count(scan.db),)
                    )
    finally:
        api.http.close()
