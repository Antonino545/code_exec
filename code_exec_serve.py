"""
code_exec_serve.py - Local authenticated HTTP + SSE bridge for the browser extension.
"""
from __future__ import annotations

import json
import queue
import secrets
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from code_exec_execution import apply_plan, generate_plan_diff, preflight
from code_exec_fs import undo_last_run
from code_exec_parser import extract_plan, parse_operations
from code_exec_policy import assess
from code_exec_sandbox import sandbox_available
from code_exec_settings import allowed_commands
from code_exec_types import OpError, ROOT


_ALLOWED_ORIGINS = ("https://gemini.google.com", "chrome-extension://")
_EXEC_LOCK = threading.Lock()


class _StreamForwarder:
    """Forwards writes line-by-line to an SSE queue while keeping original stdout."""

    def __init__(self, orig, q: queue.Queue):
        self._orig = orig
        self._q = q

    def write(self, s: str) -> int:
        if s:
            self._q.put(("log", {"text": s}))
        return self._orig.write(s)

    def flush(self) -> None:
        self._orig.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._orig, name)


def _is_allowed_origin(origin: str) -> bool:
    if not origin:
        return False
    return origin == "https://gemini.google.com" or origin.startswith("chrome-extension://")


def _run_job(
    job_q: queue.Queue,
    plan_text_raw: str,
    action_mode: str,
    root: Path,
    cli_mode: str,
    timeout: int,
) -> None:
    try:
        if action_mode == "undo":
            ok, msg = undo_last_run()
            if ok:
                job_q.put(("done", {"ok": True, "action": "undo", "message": msg}))
            else:
                job_q.put(("error", {"message": msg}))
            return

        if not plan_text_raw.strip():
            job_q.put(("error", {"message": "Empty plan text."}))
            return

        plan_text = extract_plan(plan_text_raw)
        operations = parse_operations(plan_text)
        if not operations:
            job_q.put(("error", {"message": "No operations found."}))
            return

        reason, deferred, match_cache = preflight(operations)
        sandbox_ok = cli_mode != "auto" or sandbox_available(root)
        remembered = allowed_commands(root)
        needs = assess(operations, root, cli_mode, remembered, sandbox_ok)

        diff_text = generate_plan_diff(operations, _match_cache=match_cache)
        job_q.put((
            "preflight",
            {
                "operations": [f"{op.command} {' '.join(op.args)}" for op in operations],
                "reason": reason,
                "deferred": deferred,
                "diff": diff_text,
                "needs_approval": bool(needs.asks),
                "asks": [{"cmd": c, "why": w} for c, w in needs.asks],
            },
        ))

        if action_mode == "dry_run":
            job_q.put(("done", {"ok": True, "action": "dry_run", "message": "Dry run complete."}))
            return

        is_pure_fetch = all(op.command == "FETCH" for op in operations)
        if not is_pure_fetch and needs.asks:
            asks_str = "; ".join(f"{c} ({w})" for c, w in needs.asks)
            job_q.put((
                "error",
                {
                    "message": f"Approval required in terminal before running: {asks_str}",
                    "approval_required": True,
                },
            ))
            return

        with _EXEC_LOCK:
            orig_stdout = sys.stdout
            sys.stdout = _StreamForwarder(orig_stdout, job_q)
            try:
                rc = apply_plan(
                    operations,
                    timeout=timeout,
                    no_commit=True,
                    ask_commit=False,
                    dry_run=False,
                    match_cache=match_cache,
                    mode=cli_mode,
                    approved=frozenset(),
                    remembered=remembered,
                )
            finally:
                sys.stdout = orig_stdout

        fetched_context = ""
        if any(op.command == "FETCH" for op in operations):
            fetched_file = root / ".code_exec" / "context" / "FETCHED_CONTEXT.md"
            if fetched_file.is_file():
                fetched_context = fetched_file.read_text(encoding="utf-8")

        if rc == 0:
            job_q.put((
                "done",
                {
                    "ok": True,
                    "action": "apply",
                    "exit_code": rc,
                    "fetched_context": fetched_context,
                },
            ))
        else:
            job_q.put(("error", {"message": f"Plan failed with exit code {rc}.", "exit_code": rc}))
    except OpError as exc:
        job_q.put(("error", {"message": str(exc)}))
    except Exception as exc:
        job_q.put(("error", {"message": f"{type(exc).__name__}: {exc}"}))
    finally:
        job_q.put(("_end", {}))


def serve(root: Path | None = None, port: int = 8765, mode: str = "ask", timeout: int = 120) -> int:
    active_root = (root or ROOT).resolve()
    token = secrets.token_urlsafe(32)
    jobs: dict[str, queue.Queue] = {}
    jobs_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _set_cors(self) -> None:
            origin = self.headers.get("Origin", "")
            if _is_allowed_origin(origin):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self._set_cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            origin = self.headers.get("Origin", "")
            if not origin or _is_allowed_origin(origin):
                return True
            self._send_json(403, {"error": "Forbidden origin"})
            return False

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._set_cors()
            self.end_headers()

        def do_GET(self) -> None:
            if not self._authorized():
                return
            if self.path == "/health":
                self._send_json(200, {
                    "ok": True,
                    "version": "1.3.0",
                    "root": str(active_root),
                    "mode": mode,
                })
                return
            if self.path.startswith("/events/"):
                job_id = self.path.split("/events/", 1)[1].split("?", 1)[0].strip()
                with jobs_lock:
                    q = jobs.get(job_id)
                if q is None:
                    self._send_json(404, {"error": "Job not found"})
                    return
                self.send_response(200)
                self._set_cors()
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                try:
                    while True:
                        try:
                            event, data = q.get(timeout=15)
                        except queue.Empty:
                            self.wfile.write(b": keep-alive\n\n")
                            self.wfile.flush()
                            continue
                        if event == "_end":
                            break
                        frame = f"event: {event}\ndata: {json.dumps(data)}\n\n".encode("utf-8")
                        self.wfile.write(frame)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    with jobs_lock:
                        jobs.pop(job_id, None)
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            if not self._authorized():
                return
            if self.path != "/plan":
                self._send_json(404, {"error": "Not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                payload = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                self._send_json(400, {"error": f"Invalid JSON: {exc}"})
                return

            action_mode = str(payload.get("mode", "dry_run")).strip().lower()
            if action_mode not in {"dry_run", "apply", "undo"}:
                self._send_json(400, {"error": f"Unsupported mode: {action_mode}"})
                return

            plan_text = str(payload.get("plan", ""))
            job_id = uuid.uuid4().hex
            q: queue.Queue = queue.Queue()
            with jobs_lock:
                jobs[job_id] = q

            t = threading.Thread(
                target=_run_job,
                args=(q, plan_text, action_mode, active_root, mode, timeout),
                daemon=True,
            )
            t.start()
            self._send_json(202, {"job_id": job_id})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"\n  code-exec bridge listening on http://127.0.0.1:{port}")
    print(f"  Project : {active_root}")
    print(f"  Mode    : {mode}")
    print("  Auth    : local origin check (no token required)")
    print("  Press Ctrl+C to stop.\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Bridge stopped.\n")
    finally:
        server.server_close()
    return 0
