import tempfile
import unittest
from contextlib import nullcontext
from unittest.mock import MagicMock, Mock, patch

from cu_brief.archive import Archive
from cu_brief.cli import sync
from cu_brief.common import Problem
from cu_brief.sources import lms, time, yandex


class Router:
    def __init__(self, base, responses):
        self.base = base
        self.responses = responses
        self.http = Mock()
        self.requests = []

    def json(self, path, **params):
        self.requests.append((path, params))
        response = self.responses[path]
        return response(params) if callable(response) else response


class ConnectorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.archive = Archive(temp.name)
        self.addCleanup(self.archive.db.close)

    def test_lms_course_to_task_comment(self):
        base = "https://my.cu.ru"
        task = {"id": 5, "exercise": {"name": "Vectors"}, "state": "reworking"}
        routes = {
            "/students/me": {"id": 1},
            "/courses/student": {"items": [{"id": 2, "name": "Algebra"}]},
            "/courses/2/overview": {
                "themes": [
                    {
                        "id": 3,
                        "name": "Unit",
                        "longreads": [{"id": 4, "name": "Week one"}],
                    }
                ]
            },
            "/themes/3": {"id": 3},
            "/longreads/4/materials": {
                "items": [
                    {
                        "id": 6,
                        "taskId": 5,
                        "viewContent": '{"value":"<p>Vector space</p>"}',
                    }
                ]
            },
            "/tasks/student": [task],
            "/deadlines": [
                {"id": 5, "deadline": "2030-01-03", "exercise": {"name": "Vectors"}}
            ],
            "/tasks/5": task,
            "/tasks/5/comments": [{"id": 7, "text": "Revise the proof"}],
        }
        for path in (
            "/courses/2",
            "/courses/2/student-performance",
            "/courses/2/exercises",
            "/courses/2/activities",
            "/students/me/timetables",
            "/performance/student",
        ):
            routes[path] = {}
        api = Router(base, {lms.ROOT + k: v for k, v in routes.items()})
        scan = self.archive.start("lms")
        with patch.object(lms, "Api", return_value=api):
            lms.sync(scan, {"base": base})
        self.assertTrue(scan.finish())
        task = self.archive.search("Vectors")[0]
        self.assertEqual(task["due"], "2030-01-03")
        self.assertIn("themes/3/longreads/4", task["url"])
        self.assertEqual(self.archive.related(task["id"])[0]["kind"], "comment")
        self.assertEqual(self.archive.search("Vector space")[0]["kind"], "material")

    def test_time_default_reads_joined_channels_and_all_personal_chats(self):
        names = {
            "class": ("O", "class"),
            "private": ("P", "private"),
            "hidden-dm": ("D", "me__student"),
            "muted-group": ("G", "study-group"),
            "archived": ("O", "archived"),
            "directory": ("O", "directory"),
        }
        channels = {
            key: {"id": key, "type": kind, "name": name, "team_id": "team"}
            for key, (kind, name) in names.items()
        }
        channels["archived"]["delete_at"] = 1
        members = [c for key, c in channels.items() if key != "directory"]
        routes = {
            "/users/me": {"id": "me", "username": "student"},
            "/users/student": {"username": "classmate"},
            "/users/me/teams": [{"id": "team", "name": "cu"}],
            "/users/me/channels": members,
            "/teams/team/channels": [channels["directory"]],
        }
        for cid in channels:
            routes[f"/channels/{cid}/posts"] = lambda params, key=cid: (
                {"posts": {}, "order": []}
                if params.get("before")
                else {"posts": {"p": {"message": f"Reference {key}"}}, "order": ["p"]}
            )
        db = self.archive.db
        db.execute("INSERT INTO channels VALUES ('directory', 0)")
        old = self.archive.start("time")
        old.put("directory", "old", "message", "Reference directory archive")
        api = Router(time.TIME, {time.ROOT + k: v for k, v in routes.items()})
        with patch.object(time, "Api", return_value=api):
            scan = self.archive.start("time", new_only=True)
            time.sync(scan, {})
            self.assertTrue(scan.finish())
            self.assertNotIn(
                (time.ROOT + "/teams/team/channels", {"page": 0, "per_page": 200}),
                api.requests,
            )
            allowed = {"class", "private", "hidden-dm", "muted-group"}
            paths = [path for path, _ in api.requests if path.endswith("/posts")]
            self.assertEqual({path.split("/")[-2] for path in paths}, allowed)
            self.assertEqual(
                {r["scope"] for r in self.archive.search("Reference")}, allowed
            )
            self.assertEqual(self.archive.status()["time"]["discovered_channels"], 4)

            db.executescript(
                """CREATE TEMP TABLE writes (channel TEXT, joined INTEGER);
                CREATE TEMP TRIGGER changed AFTER UPDATE ON channels
                BEGIN INSERT INTO writes VALUES(new.id,new.joined); END;
                CREATE TEMP TRIGGER added AFTER INSERT ON channels
                BEGIN INSERT INTO writes VALUES(new.id,new.joined); END;"""
            )
            members[:] = [c for c in members if c["id"] != "class"]
            scan = self.archive.start("time", new_only=True)
            time.sync(scan, {})
            self.assertTrue(scan.finish())
            self.assertEqual(
                list(map(tuple, db.execute("SELECT * FROM writes"))), [("class", 0)]
            )
            self.assertEqual(
                {r["scope"] for r in self.archive.search("Reference")},
                allowed - {"class"},
            )
            rid = db.execute(
                "SELECT id FROM records WHERE scope='class' AND kind='message'"
            ).fetchone()[0]
            self.assertIsNotNone(self.archive.read(rid))
            db.execute("DELETE FROM writes")
            for _ in range(2):
                scan = self.archive.start("time", new_only=True)
                time.sync(scan, {}, only_channels=set())
                self.assertTrue(scan.finish())
            self.assertFalse(db.execute("SELECT * FROM writes").fetchall())
            members.append(channels["class"])
            scan = self.archive.start("time", new_only=True)
            time.sync(scan, {}, only_channels=set())
            self.assertTrue(scan.finish())
            self.assertEqual(
                list(map(tuple, db.execute("SELECT * FROM writes"))), [("class", 1)]
            )

    def test_time_membership_failure_keeps_previous_scope_without_reading_history(self):
        def missing_membership(_params):
            raise Problem("Time membership unavailable")

        api = Router(
            time.TIME,
            {
                "/api/v4/users/me": {"id": "me", "username": "student"},
                "/api/v4/users/me/teams": [{"id": "team", "name": "cu"}],
                "/api/v4/users/me/channels": missing_membership,
            },
        )
        db = self.archive.db
        db.execute("INSERT INTO channels VALUES ('previous',1)")
        progress = []
        with (
            patch("cu_brief.jobs.credentials", return_value={}),
            patch("cu_brief.jobs.collect_links") as files,
            patch.object(time, "Api", return_value=api),
        ):
            self.assertFalse(sync(self.archive, ["time"], progress=progress.append))
            files.assert_not_called()
        self.assertEqual(api.requests[-1][0], "/api/v4/users/me/channels")
        self.assertEqual(self.archive.status()["time"]["discovered_channels"], 1)
        self.assertEqual(progress[-1]["stage"], "failed")

    def test_time_full_read_includes_thread_file_and_edit(self):
        root = {
            "id": "p",
            "message": "First post",
            "user_id": "me",
            "reply_count": 1,
            "create_at": 100000,
        }
        reply = {
            "id": "r",
            "message": "Send essay",
            "user_id": "u",
            "root_id": "p",
            "create_at": 110000,
            "file_ids": ["f"],
            "metadata": {
                "files": [{"id": "f", "name": "spec.txt", "mime_type": "text/plain"}]
            },
        }
        routes = {
            "/users/me": {"id": "me", "username": "student"},
            "/users/me/teams": [{"id": "team", "name": "cu"}],
            "/users/me/channels": [
                {"id": "dm", "type": "D", "display_name": "", "name": "me__u"}
            ],
            "/teams/team/channels": [],
            "/users/u": {"username": "lecturer"},
            "/channels/dm/posts": lambda params: (
                {"posts": {}, "order": []}
                if params.get("before")
                else {"posts": {"p": root}, "order": ["p"]}
            ),
            "/posts/p/thread": {"posts": {"p": root, "r": reply}},
        }
        api = Router(time.TIME, {time.ROOT + k: v for k, v in routes.items()})
        response = MagicMock(headers={})
        response.__enter__.return_value = response
        response.iter_content.return_value = [b"Required appendix B"]
        api.request = Mock(return_value=response)
        with patch.object(time, "Api", return_value=api):
            scan = self.archive.start("time")
            time.sync(scan, {})
            self.assertTrue(scan.finish())
            item = self.archive.search("appendix")[0]
            self.assertEqual(item["channel"], "DM · lecturer")
            self.assertEqual(self.archive.related(item["id"])[0]["kind"], "reply")
            self.assertEqual(
                self.archive.search("essay")[0]["url"], "https://time.cu.ru/cu/pl/r"
            )
            root["message"] = "Updated deadline"
            scan = self.archive.start("time")
            time.sync(scan, {})
            self.assertTrue(scan.finish())
            self.assertEqual(
                len(
                    [
                        r
                        for r in self.archive.search("updated")
                        if r["kind"] == "message"
                    ]
                ),
                1,
            )

    def test_caldav_discovery_and_resource_report(self):
        def multi(prop, href):
            return f'<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response><d:href>{href}</d:href><d:propstat><d:prop>{prop}</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response></d:multistatus>'

        content = "BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\nUID:one\nSUMMARY:Past seminar\nDTSTART:20200102T180000Z\nEND:VEVENT\nEND:VCALENDAR"
        payloads = [
            multi(
                "<c:calendar-home-set><d:href>/home/</d:href></c:calendar-home-set>",
                "/principal/",
            ),
            multi(
                "<d:resourcetype><c:calendar/></d:resourcetype><d:displayname>CU group</d:displayname>",
                "/home/cu/",
            ),
            multi(
                "<c:calendar-data>" + content + "</c:calendar-data>", "/home/cu/one.ics"
            ),
        ]
        api = Mock()
        api.request.side_effect = [
            nullcontext(Mock(content=p.encode())) for p in payloads
        ]
        with patch.object(yandex, "dav_client", return_value=api):
            scan = self.archive.start("yandex")
            yandex.sync(scan, {"username": "fixture@example.org"})
            self.assertTrue(scan.finish())
        self.assertEqual(self.archive.search("past seminar")[0]["channel"], "CU group")
        self.assertEqual(
            [x.args[0] for x in api.request.call_args_list],
            ["PROPFIND", "PROPFIND", "REPORT"],
        )
