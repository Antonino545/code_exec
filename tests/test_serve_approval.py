import json
import os
import queue
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import code_exec.runtime.serve as code_exec_serve
from code_exec.core.settings import bridge_token
from code_exec.runtime.serve import _Approval, _run_job

PLAN = "RUN mytool --go\n"


class ApprovalJobTests(unittest.TestCase):
    """The job stops at the question, and only a yes lets apply_plan run."""

    def run_job(self, answer):
        events = queue.Queue()
        approval = _Approval()
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(code_exec_serve, "apply_plan", return_value=0) as apply_plan, \
                patch.object(code_exec_serve, "allowed_commands", return_value=frozenset()), \
                patch.object(code_exec_serve, "remember_commands", return_value=True) as remember:
            thread = threading.Thread(target=_run_job, args=(events, PLAN, "apply", Path(folder), 5, approval))
            thread.start()
            received = []
            while not received or received[-1][0] not in {"approval", "_end"}:
                received.append(events.get(timeout=5))
            self.assertEqual(received[-1][0], "approval")
            apply_plan.assert_not_called()
            self.assertFalse(approval.answer("maybe"))
            self.assertTrue(approval.answer(answer))
            self.assertFalse(approval.answer("once"), "only the first answer counts")
            thread.join(5)
            while not events.empty():
                received.append(events.get())
        return dict(received), apply_plan, remember

    def test_no_changes_nothing(self):
        events, apply_plan, _ = self.run_job("no")
        apply_plan.assert_not_called()
        self.assertTrue(events["error"]["declined"])

    def test_yes_approves_only_the_commands_that_were_shown(self):
        events, apply_plan, remember = self.run_job("once")
        self.assertEqual(events["approval"]["asks"][0]["what"], "RUN mytool --go")
        self.assertEqual(apply_plan.call_args.kwargs["approved"], frozenset({"mytool --go"}))
        remember.assert_not_called()

    def test_always_saves_the_command(self):
        _, _, remember = self.run_job("always")
        self.assertEqual(remember.call_args.args[1], ["mytool --go"])

    def test_no_answer_is_a_no(self):
        approval = _Approval()
        approval.waiting = True
        self.assertEqual(approval.wait(timeout=0.01), "")
        self.assertFalse(approval.answer("once"))

    def test_forbidden_commands_are_never_offered(self):
        events = queue.Queue()
        with tempfile.TemporaryDirectory() as folder, patch.object(code_exec_serve, "apply_plan") as apply_plan:
            _run_job(events, "RUN sudo rm -rf /\n", "apply", Path(folder), 5, _Approval())
            apply_plan.assert_not_called()
        kinds = []
        while not events.empty():
            kinds.append(events.get()[0])
        self.assertIn("error", kinds)
        self.assertNotIn("approval", kinds)


class ServerAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name).resolve()
        (cls.root / "app.py").write_text("def hello():\n    return 1\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=cls.root, check=True)
        config = tempfile.TemporaryDirectory()
        cls.addClassCleanup(config.cleanup)
        env = patch.dict(os.environ, {"CODE_EXEC_CONFIG_DIR": config.name})
        env.start()
        cls.addClassCleanup(env.stop)
        cls.token = bridge_token()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            cls.port = probe.getsockname()[1]
        with patch("builtins.print"):
            threading.Thread(target=code_exec_serve.serve, args=(cls.root, cls.port), daemon=True).start()
            for _ in range(100):
                try:
                    socket.create_connection(("127.0.0.1", cls.port), 0.1).close()
                    break
                except PermissionError:
                    cls.temp.cleanup()
                    raise unittest.SkipTest("no network here, for example inside code-exec's own sandbox")
                except OSError:
                    time.sleep(0.02)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def post(self, path, payload, **headers):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", json.dumps(payload).encode(),
            {"Content-Type": "application/json", "Authorization": f"Bearer {self.token}", **headers}, method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()

    def test_page_scripts_cannot_answer_commit_or_read_the_context(self):
        for path in ("/approve", "/commit", "/context"):
            for headers in ({}, {"Origin": "https://gemini.google.com", "X-Code-Exec-Client": "extension"}):
                with self.subTest(path=path, headers=headers):
                    self.assertEqual(self.post(path, {}, **headers)[0], 403)

    def test_extension_gets_a_fresh_context_without_the_terminal(self):
        status, body = self.post("/context", {}, Origin="chrome-extension://abc")
        self.assertEqual(status, 200)
        self.assertIn("app.py", body)

    def test_event_stream_closes_when_the_run_is_over(self):
        _, body = self.post("/plan", {"plan": "", "mode": "apply"})
        with socket.create_connection(("127.0.0.1", self.port), 5) as client:
            client.sendall(f"GET /events/{json.loads(body)['job_id']} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                           f"Authorization: Bearer {self.token}\r\n\r\n".encode())
            received = b""
            while chunk := client.recv(4096):  # times out if the server keeps it open
                received += chunk
        self.assertIn(b"event: error", received)

    def test_unknown_jobs_are_refused(self):
        origin = {"Origin": "chrome-extension://abc"}
        self.assertEqual(self.post("/approve", {"job_id": "x", "answer": "once"}, **origin)[0], 409)
        self.assertEqual(self.post("/commit", {"job_id": "x", "message": "hi"}, **origin)[0], 409)


if __name__ == "__main__":
    unittest.main()
