import tempfile
import unittest
from contextlib import nullcontext
from unittest.mock import patch, Mock, MagicMock

from cu_brief.archive import Archive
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
