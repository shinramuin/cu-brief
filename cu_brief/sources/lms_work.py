"""One definition of task metadata for the course import and deadline check."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime

from ..attention import CLOSED
from ..common import Problem, clean, now, render, stamp


def task_id(value):
    if not re.fullmatch(r"[1-9][0-9]{0,18}", str(value)):
        raise Problem("Unexpected LMS task identifier")
    return int(value)


def inventory(db):
    # The short prefix contains top-level scores from pre-fingerprint archives.
    return {
        int(r["scope"][5:]): r
        for r in db.execute(
            """SELECT scope,title,url,channel,due,state,coverage,version,
               CASE WHEN version='' THEN substr(body,1,512) END AS header
               FROM records WHERE source='lms' AND scope GLOB 'task/[0-9]*'
               AND key='task' AND kind='assignment'"""
        )
        if r["scope"][5:].isdecimal()
    }


@dataclass(frozen=True)
class Assignment:
    id: int
    task: dict
    deadline: dict
    title: str
    url: str
    channel: str
    due: str
    state: str

    @classmethod
    def from_feed(cls, base, tid, task, deadline, link=None):
        def entity(key):
            return task.get(key) or deadline.get(key) or {}

        exercise, course, lesson = (
            entity("exercise"),
            entity("course"),
            entity("longread"),
        )
        url, channel = link or (
            base
            + (
                f"/learn/longreads/{lesson['id']}"
                if lesson.get("id")
                else "/learn/tasks"
            ),
            course.get("name", ""),
        )
        title = exercise.get("name") or task.get("name") or f"Assignment {tid}"
        state = (
            "archived"
            if course.get("isArchived")
            else task.get("state") or deadline.get("state", "")
        )
        due = (
            deadline.get("deadline") or task.get("deadline") or exercise.get("deadline")
        )
        return cls(tid, task, deadline, title, url, channel, stamp(due), state)

    @property
    def scope(self):
        return f"task/{self.id}"

    @property
    def score(self):
        return self.task.get("score", self.deadline.get("score"))

    @property
    def fingerprint(self):
        # A detail may supply a more current state than the feed. Remember
        # which feed values were checked without storing a second task body.
        metadata = self.title, self.due, self.state, self.score
        return "work:" + hashlib.sha256(json.dumps(metadata).encode()).hexdigest()[:32]

    def changed(self, old):
        if old["version"].startswith("work:"):
            return old["version"] != self.fingerprint
        header = (old["header"] or "").partition("\nexercise:")[0]
        score = re.search(r"^score: ([^\n]+)", header, re.MULTILINE)
        return bool(
            (self.due and self.due != old["due"])
            or (self.state and self.state != old["state"])
            or (
                self.title != f"Assignment {self.id}"
                and clean(self.title) != old["title"]
            )
            or (score[1] if score else "")
            != ("" if self.score is None else str(self.score))
        )

    def validate(self):
        if (
            not isinstance(self.state, str)
            or not self.state
            or not isinstance(self.title, str)
            or not self.title.strip()
            or (not self.due and self.title == f"Assignment {self.id}")
        ):
            raise Problem("Incomplete LMS task status")
        if self.due:
            try:
                datetime.fromisoformat(self.due)
            except ValueError:
                raise Problem("Unexpected LMS task deadline") from None

    def write(self, scan, detail=None, *, pending=False):
        title, state, due = self.title, self.state, self.due
        if detail is None:
            body = render({"task": self.task, "deadline": self.deadline})
        else:
            if not isinstance(detail, dict) or (
                "id" in detail and str(detail["id"]) != str(self.id)
            ):
                raise Problem("Unexpected LMS task detail")
            exercise = (
                detail.get("exercise")
                or self.task.get("exercise")
                or self.deadline.get("exercise")
                or {}
            )
            title = exercise.get("name") or title
            due = due or detail.get("deadline") or exercise.get("deadline")
            if (detail.get("course") or {}).get("isArchived"):
                state = "archived"
            elif state != "archived":
                state = detail.get("state") or state
            body = render(
                {"task": detail}
                if self.task is detail
                else {"task": detail, "listing": self.task, "deadline": self.deadline}
            )
        scan.put(
            self.scope,
            "task",
            "assignment",
            title,
            body,
            self.url,
            channel=self.channel,
            due=due,
            state=state,
            coverage="partial" if detail is None or pending else "text",
            version=self.fingerprint,
        )


def save_check(db, checked, *, changed=0, previous=None):
    """Report what was compared independently of the last successful source pull."""
    missing = sum(
        1
        for tid, row in (previous or {}).items()
        if tid not in checked
        and row["due"]
        and row["state"].lower() not in CLOSED
        and row["state"].lower() != "failed"
    )
    pending = pending_count(db)
    db.execute(
        """INSERT OR REPLACE INTO lms_deadlines(singleton,checked,total,changed,missing,pending)
           VALUES(1,?,?,?,?,?)""",
        (now(), len(checked), changed, missing, pending),
    )
    return missing


def pending_count(db):
    return db.execute(
        """SELECT count(*) FROM records WHERE source='lms' AND kind='assignment'
           AND coverage='partial' AND coverage NOT IN ('text','directory')"""
    ).fetchone()[0]
