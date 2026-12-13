"""Resolve Time authors without storing profiles or making a request under a lock."""

import hashlib
import re
import time

from requests import RequestException

from ..common import Problem, SessionExpired
from ..read_ahead import pairs

MAX_NAMES = 4096
MAX_AGE = 24 * 60 * 60
_HANDLE = re.compile(r"[\w.-]{1,64}")


def _valid(name):
    return isinstance(name, str) and _HANDLE.fullmatch(name) is not None


class Authors:
    def __init__(self, me, fetch, *, db=None, reuse=False, prepare=None):
        self.owner = me["id"]
        self.names = {self.owner: me["username"]}
        self.fetch = fetch
        self.db = db
        self.reuse = reuse
        self.prepare = prepare
        self.pending = {}

    def _key(self, uid):
        # The archive already stores handles. Avoid saving an additional
        # directory of user IDs, and never reuse a name under another login.
        return hashlib.sha256(f"{self.owner}\0{uid}".encode()).digest()

    def __call__(self, uid):
        if not isinstance(uid, str) or not uid:
            return ""
        if uid not in self.names:
            self.names[uid] = self._resolve(uid)
        return self.names[uid]

    def posts(self, posts):
        """Only full passes can use the second session for new senders.

        Collect each result when its first post is due. If a later session
        error stops the pass, earlier posts are still flushed in input order.
        """
        if self.prepare is None:
            yield from posts.items()
            return

        def needs_profile(post):
            uid = post.get("user_id")
            return (
                not post.get("delete_at")
                and isinstance(uid, str)
                and uid
                and uid not in self.names
            )

        senders = dict.fromkeys(
            post["user_id"] for post in posts.values() if needs_profile(post)
        )
        lookups = pairs(senders, self.prepare)
        for pid, post in posts.items():
            if needs_profile(post):
                uid, future = next(lookups)
                self.names[uid] = self._resolve(uid, future)
            yield pid, post

    def _resolve(self, uid, future=None):
        key = self._key(uid)
        checked = int(time.time())
        if self.db is not None and self.reuse:
            row = self.db.execute(
                "SELECT username FROM time_authors WHERE digest=? AND checked>? AND checked<=?",
                (key, checked - MAX_AGE, checked),
            ).fetchone()
            if row and _valid(row[0]):
                return row[0]
        try:
            profile = future.result() if future is not None else self.fetch(uid)
        except SessionExpired:
            raise
        except (Problem, RequestException, KeyError, TypeError):
            return uid
        if not isinstance(profile, dict) or profile.get("id", uid) != uid:
            return uid
        name = profile.get("username")
        if not _valid(name):
            return uid
        if self.db is not None and profile.get("id") == uid:
            self.pending[key] = (name, checked)
        return name

    def flush(self):
        """One short transaction, after network reads. Hits never extend the TTL."""
        now = int(time.time())
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.executemany(
                """INSERT INTO time_authors VALUES(?,?,?)
                ON CONFLICT(digest) DO UPDATE SET username=excluded.username,
                  checked=excluded.checked
                WHERE excluded.checked >= time_authors.checked OR time_authors.checked > ?""",
                (
                    (key, name, checked, now)
                    for key, (name, checked) in self.pending.items()
                ),
            )
            self.db.execute(
                "DELETE FROM time_authors WHERE checked<=? OR checked>?",
                (now - MAX_AGE, now),
            )
            self.db.execute(
                """DELETE FROM time_authors WHERE digest IN (
                    SELECT digest FROM time_authors ORDER BY checked DESC,digest LIMIT -1 OFFSET ?
                )""",
                (MAX_NAMES,),
            )
        self.pending.clear()
