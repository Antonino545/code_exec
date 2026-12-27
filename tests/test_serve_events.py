import io
import queue
import sys
import unittest

from code_exec.runtime.serve import _StreamForwarder
from code_exec.ui.terminal import emit_event


class ServeEventTests(unittest.TestCase):
    def setUp(self):
        self.stdout = sys.stdout

    def tearDown(self):
        sys.stdout = self.stdout

    def test_events_reach_the_browser_and_not_the_terminal(self):
        terminal = io.StringIO()
        events = queue.Queue()
        sys.stdout = forwarder = _StreamForwarder(terminal, events)
        print("hello")
        emit_event("command_end", exit_code=1)
        emit_event("failure", message="Command failed (exit 1)", state="retained")
        sys.stdout = self.stdout

        self.assertEqual(terminal.getvalue(), "")
        received = []
        while not events.empty():
            received.append(events.get())
        self.assertIn(("log", {"text": "hello"}), received)
        self.assertIn(("command_end", {"exit_code": 1}), received)
        self.assertEqual(forwarder.failure, "Command failed (exit 1)")

    def test_events_are_ignored_by_a_plain_terminal(self):
        sys.stdout = io.StringIO()
        emit_event("step", text="Edited a.py")
        self.assertEqual(sys.stdout.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
