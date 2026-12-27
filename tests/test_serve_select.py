import json
import os
import plistlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import MagicMock, patch

from code_exec.core.settings import saved_projects
from code_exec.runtime import autostart, picker, setup_page
from code_exec.runtime import serve as serve_module
from tests import test_serve_access


class SelectProjectTests(test_serve_access.BridgeAccessTests):
    """The folder window, against a running bridge."""

    def health(self):
        return json.loads(self.request("GET", "/health")[1])

    def select(self, **pick):
        with patch.object(serve_module, "pick_folder", **pick):
            self.assertEqual(self.request("POST", "/select-project", body="{}")[0], 202)
            for _ in range(100):
                data = self.health()
                if data["picker"]["state"] != "open":
                    return data
                time.sleep(0.02)
        self.fail("the picker never finished")

    def test_a_chosen_folder_becomes_the_active_project(self):
        other = (self.root.parent / "other").resolve()
        other.mkdir()
        data = self.select(return_value=other)
        self.assertEqual((data["picker"]["state"], data["root"]), ("selected", str(other)))
        self.assertIn(str(other), data["roots"])
        self.assertEqual(saved_projects(), [other])

    def test_cancel_and_errors_keep_the_project(self):
        before = self.health()["root"]
        self.assertEqual(self.select(return_value=None)["picker"]["state"], "cancelled")
        data = self.select(side_effect=picker.PickerError("no window"))
        self.assertEqual((data["picker"]["error"], data["root"]), ("no window", before))
        data = self.select(return_value=Path.home().resolve())
        self.assertEqual((data["picker"]["state"], data["root"]), ("error", before))

    def test_a_web_page_cannot_open_the_window_or_switch(self):
        page = {"Origin": "https://gemini.google.com"}
        with patch.object(serve_module, "pick_folder") as pick:
            self.assertEqual(self.request("POST", "/select-project", body="{}", headers=page)[0], 403)
        pick.assert_not_called()

    def test_health_tells_whether_the_extension_asked(self):
        plain = {"X-Code-Exec-Client": ""}
        self.assertEqual(json.loads(self.request("GET", "/health", headers=plain)[1])["extension_seen"], 0.0)
        self.assertGreater(self.health()["extension_seen"], 0)

    def test_a_server_started_in_a_terminal_cannot_be_shut_down(self):
        self.assertEqual(self.request("POST", "/shutdown", body="{}")[0], 409)

    def test_only_a_chosen_folder_can_be_activated(self):
        body = json.dumps({"root": str(self.root.parent), "activate": True})
        self.assertEqual(self.request("POST", "/roots", body=body)[0], 409)


class PickerTests(unittest.TestCase):
    def run_picker(self, platform, code, out="", err="", tools=("zenity",)):
        done = subprocess.CompletedProcess([], code, out, err)
        with patch.object(sys, "platform", platform), \
                patch.object(picker, "_session_env", return_value={"DISPLAY": ":0"}), \
                patch.object(picker.shutil, "which", lambda name: name if name in tools else None), \
                patch.object(picker.subprocess, "run", return_value=done):
            return picker.pick_folder()

    def test_choice_cancel_and_failure_on_both_systems(self):
        folder = str(Path(tempfile.gettempdir()).resolve())
        for platform, cancel in (("darwin", "User canceled. (-128)"), ("linux", "")):
            self.assertEqual(self.run_picker(platform, 0, folder + "\n"), Path(folder))
            self.assertIsNone(self.run_picker(platform, 1, err=cancel))
            with self.assertRaises(picker.PickerError):
                self.run_picker(platform, 1, err="cannot open display")

    def test_choice_cancel_and_failure_on_windows(self):
        folder = str(Path(tempfile.gettempdir()).resolve())
        self.assertEqual(self.run_picker("win32", 0, folder), Path(folder))
        self.assertIsNone(self.run_picker("win32", 2))
        with self.assertRaises(picker.PickerError):
            self.run_picker("win32", 1, err="boom")

    def test_linux_without_a_dialog_program_says_what_to_install(self):
        with self.assertRaisesRegex(picker.PickerError, "zenity"):
            self.run_picker("linux", 0, tools=())


class AutostartTests(unittest.TestCase):
    def install(self, platform):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = {"HOME": temp.name, "USERPROFILE": temp.name, "CODE_EXEC_CONFIG_DIR": temp.name + "/config", "XDG_CONFIG_HOME": ""}
        done = subprocess.CompletedProcess([], 0, "", "")
        with patch.dict(os.environ, env), patch.object(sys, "platform", platform), \
                patch.object(autostart.shutil, "which", return_value="systemctl"), \
                patch.object(autostart.subprocess, "run", return_value=done), \
                patch.object(os, "getuid", return_value=501, create=True):
            path = autostart.install(8765)
            content = path.read_bytes()
            self.assertTrue(autostart.uninstall())
            self.assertFalse(path.exists())
        return content

    def test_macos_writes_a_launch_agent(self):
        plist = plistlib.loads(self.install("darwin"))
        self.assertEqual(plist["ProgramArguments"][-4:], ["serve", "--background", "--port", "8765"])
        self.assertIn("PATH", plist["EnvironmentVariables"])

    def test_linux_writes_a_user_service(self):
        unit = self.install("linux").decode()
        self.assertIn('"serve" "--background" "--port" "8765"', unit)
        self.assertIn("WantedBy=default.target", unit)


class WindowsAutostartTests(unittest.TestCase):
    def test_the_run_key_starts_the_background_server(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        winreg = MagicMock()
        with patch.dict(sys.modules, {"winreg": winreg}), patch.object(sys, "platform", "win32"), \
                patch.dict(os.environ, {"CODE_EXEC_CONFIG_DIR": temp.name}), \
                patch.object(autostart, "_ask_server", return_value=False), \
                patch.object(autostart.subprocess, "Popen") as popen:
            autostart.install(8765)
        saved = winreg.SetValueEx.call_args.args[-1]
        self.assertTrue(saved.endswith("serve --background --port 8765"), saved)
        self.assertIn("--background", popen.call_args.args[0])


class SetupPageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {"CODE_EXEC_CONFIG_DIR": temp.name})
        env.start()
        self.addCleanup(env.stop)
        status = patch.object(autostart, "status", return_value="not installed")
        status.start()
        self.addCleanup(status.stop)
        server = setup_page.create_server(1, "secret")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]

    def get(self, path, key="", host=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request("GET", path, headers={"Host": host or f"127.0.0.1:{self.port}", "X-Setup-Key": key})
            response = connection.getresponse()
            return response.status, response.read().decode("utf-8")
        finally:
            connection.close()

    def test_the_token_needs_the_key_and_the_local_host(self):
        self.assertEqual(self.get("/")[0], 200)
        self.assertEqual(self.get("/api/state")[0], 403)
        self.assertEqual(self.get("/api/state", "secret", host="evil.example")[0], 403)
        status, body = self.get("/api/state", "secret")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["token"])


if __name__ == "__main__":
    unittest.main()
