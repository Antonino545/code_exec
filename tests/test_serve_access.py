import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from code_exec.core.settings import bridge_token
from code_exec.runtime import serve as serve_module


class BridgeAccessTests(unittest.TestCase):
    """Real requests against a running bridge."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        (self.root / ".code_exec").mkdir(parents=True)
        (self.root / ".code_exec" / "PROJECT_CONTEXT.md").write_text("# secret source", encoding="utf-8")
        env = patch.dict(os.environ, {"CODE_EXEC_CONFIG_DIR": str(Path(temp.name) / "config")})
        env.start()
        self.addCleanup(env.stop)
        self.token = bridge_token()

        started = threading.Event()
        servers = []

        class Server(serve_module.ThreadingHTTPServer):
            def serve_forever(self, *args, **kwargs):
                servers.append(self)
                started.set()
                super().serve_forever(*args, **kwargs)

        def run():
            with patch.object(serve_module, "ThreadingHTTPServer", Server), redirect_stdout(io.StringIO()):
                serve_module.serve(root=self.root, port=0)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.assertTrue(started.wait(10))
        self.server = servers[0]
        self.port = self.server.server_address[1]

        def stop():
            self.server.shutdown()
            thread.join(10)

        self.addCleanup(stop)

    def request(self, method, path, body=None, headers=None, token=True, host=None):
        sent = {"Host": host or f"127.0.0.1:{self.port}", "X-Code-Exec-Client": "extension"}
        if token:
            sent["Authorization"] = f"Bearer {self.token}"
        sent.update(headers or {})
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request(method, path, body=body, headers=sent)
            response = connection.getresponse()
            return response.status, response.read().decode("utf-8")
        finally:
            connection.close()

    def test_the_token_opens_the_bridge(self):
        self.assertEqual(self.request("GET", "/health")[0], 200)
        self.assertEqual(self.request("GET", "/context"), (200, "# secret source"))
        self.assertEqual(self.request("GET", "/health", host=f"localhost:{self.port}")[0], 200)

    def test_a_foreign_host_is_refused_even_with_the_token(self):
        for path in ("/health", "/context", "/events/x"):
            status, body = self.request("GET", path, host=f"evil.example:{self.port}")
            self.assertEqual(status, 403, path)
            self.assertNotIn("secret source", body)
        self.assertEqual(self.request("OPTIONS", "/plan", host="evil.example")[0], 403)

    def test_every_request_needs_the_token(self):
        for path in ("/health", "/context", "/events/x"):
            self.assertEqual(self.request("GET", path, token=False)[0], 401, path)
        plan = json.dumps({"mode": "apply", "plan": "CREATE probe.txt <<<\nhello\n>>>"})
        for path in ("/plan", "/context", "/roots", "/approve", "/commit", "/stop"):
            status, _ = self.request("POST", path, body=plan, token=False,
                                     headers={"Origin": "https://gemini.google.com"})
            self.assertEqual(status, 401, path)
        self.assertFalse((self.root / "probe.txt").exists())
        wrong = {"Authorization": "Bearer nope"}
        self.assertEqual(self.request("GET", "/health", token=False, headers=wrong)[0], 401)

    def test_preflight_needs_no_token(self):
        headers = {"Origin": "https://gemini.google.com"}
        self.assertEqual(self.request("OPTIONS", "/plan", token=False, headers=headers)[0], 204)

    def test_a_second_serve_registers_with_the_token(self):
        other = self.root.parent / "other"
        other.mkdir()
        roots = serve_module._register_with_existing_server(self.port, [other.resolve()], self.token)
        self.assertIn(str(other.resolve()), roots)

    def test_the_token_is_stable_and_private(self):
        self.assertEqual(bridge_token(), self.token)
        if os.name == "posix":
            path = Path(os.environ["CODE_EXEC_CONFIG_DIR"]) / "bridge_token"
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
