"""The desktop query pipe handles only local reads, with no shared snapshots."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.discussion import thread_page
from cu_brief.entry import entry_details
from cu_brief.standing import scorebook


class LocalReader(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        env = patch.dict(os.environ, {"CU_BRIEF_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.a = Archive(tmp.name)
        self.addCleanup(self.a.db.close)
        scan = self.a.start("time")
        scan.put("chat", "p", "message", "Лекция", "Теория\nНачало в 10:00")
        scan.put("chat", "r", "reply", "", "Уточнение", parent="p")
        scan.finish()
        self.a.db.execute(
            "INSERT OR REPLACE INTO channels(id,joined) VALUES ('chat',1)"
        )

    def exchange(self, lines):
        from cu_brief.local_reader import serve

        out = io.BytesIO()
        serve(io.BytesIO(b"".join(line + b"\n" for line in lines)), out)
        hello, *responses = out.getvalue().splitlines()
        self.assertEqual(hello, b"CU-READER/1")
        return responses

    def test_only_exact_local_actions_are_allowed_and_a_bad_frame_does_not_spoil_the_next(
        self,
    ):
        denied = [
            b'["sync"]',
            b'["open-original","1"]',
            b'["connect","cu"]',
            b'["scores","--course","1"]',
            b'["entry","-1"]',
            b'["entry","1","--flag"]',
            b'["entry",true]',
            b'["time-thread","1","--offset","0","--limit","999"]',
            b'["time-thread","1","--nearby","--limit","0"]',
            b'["time-thread","1","--after",true,"--limit","7"]',
            b'["time-thread","1","--before","0","--limit","7"]',
            b'["time-thread","1","--before","2","--after","4","--limit","7"]',
            b'["entry","9223372036854775808"]',
            b'["entry","sensitive"]',
            b'{"0":"entry","1":"1"}',
            b'["entry","999"]',
            b"bad",
            b"\xff",
        ]
        lines = self.exchange([*denied, b'["entry","1"]'])
        self.assertEqual(lines[:-1], [b"!"] * len(denied))
        self.assertEqual(json.loads(lines[-1]), entry_details(self.a, 1))

    def test_score_and_paged_time_contracts_unchanged(self):
        results = self.exchange(
            [b'["scores"]', b'["time-thread","1","--offset","0","--limit","6"]']
        )
        self.assertEqual(json.loads(results[0]), scorebook(self.a))
        self.assertEqual(json.loads(results[1]), thread_page(self.a, 1, 0, 6))

    def test_oversized_input_closes_the_protocol_and_big_results_use_one_shot(self):
        self.assertEqual(self.exchange([b"x" * 4096, b'["scores"]']), [b"!"])
        with patch("cu_brief.local_reader.MAX_REPLY", 12):
            self.assertEqual(self.exchange([b'["entry","1"]']), [b"~"])

    def test_one_process_sees_edits_and_revoked_membership_and_does_not_hold_wal(self):
        p = subprocess.Popen(
            [sys.executable, "-S", "-m", "cu_brief.cli", "local-reader"],
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, "PYTHONPATH": ""},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        with p:
            try:
                self.assertEqual(p.stdout.readline(), b"CU-READER/1\n")

                def call():
                    p.stdin.write(b'["entry","1"]\n')
                    p.stdin.flush()
                    return p.stdout.readline()

                self.assertIn("Теория", json.loads(call())["description"])
                self.a.db.execute("UPDATE records SET body='New text' WHERE id=1")
                self.assertEqual(json.loads(call())["description"], "New text")
                self.a.db.execute("PRAGMA busy_timeout=1000")
                self.assertEqual(
                    self.a.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0],
                    0,
                )
                self.a.db.execute("UPDATE channels SET joined=0 WHERE id='chat'")
                self.assertEqual(call(), b"!\n")
            finally:
                p.stdin.close()
                p.wait(timeout=10)
        self.assertEqual(p.returncode, 0)
