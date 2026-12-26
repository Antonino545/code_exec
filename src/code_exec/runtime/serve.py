"""
src/code_exec/runtime/serve.py - Local authenticated HTTP + SSE bridge for the browser extension.
"""
from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import uuid
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from code_exec.runtime.execution import apply_plan, generate_plan_diff, preflight
from code_exec.io.fs import clear_thread_stop, is_thread_stopped, stop_thread_commands, undo_last_run
from code_exec.io.git import perform_git_commit, uncommitted_paths
from code_exec.plan.parser import extract_plan, parse_operations
from code_exec.runtime.policy import assess
from code_exec.runtime.sandbox import sandbox_available
from code_exec.core.settings import allowed_commands, remember_commands
from code_exec.core.types import OpError, ROOT


_ALLOWED_ORIGINS = ("https://gemini.google.com", "chrome-extension://")
_EXEC_LOCK = threading.Lock()
_MAX_PROJECT_CONTEXT_BYTES = 5 * 1024 * 1024
_APPROVAL_TIMEOUT = 600  # seconds to answer before the plan is dropped
_MAX_COMMITTABLE_JOBS = 50


class _Approval:
    """One question to the browser. The job waits here; the first answer counts."""

    ANSWERS = ("once", "always", "no")

    def __init__(self) -> None:
        self._answered = threading.Event()
        self._lock = threading.Lock()
        self._answer = ""
        self.waiting = False

    def answer(self, value: str) -> bool:
        with self._lock:
            if not self.waiting or self._answer or value not in self.ANSWERS:
                return False
            self._answer = value
        self._answered.set()
        return True

    def wait(self, timeout: float = _APPROVAL_TIMEOUT) -> str:
        """Return the answer, or "" when nobody answered in time."""
        self._answered.wait(timeout)
        with self._lock:
            self.waiting = False
            return self._answer


class _StreamForwarder:
    """Forwards writes and progress events to an SSE queue while keeping original stdout."""

    def __init__(self, orig, q: queue.Queue):
        self._orig = orig
        self._q = q
        self.failure = ""
        self.changed: dict[str, Any] = {}

    def emit_event(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "failure":
            self.failure = str(data.get("message", ""))
        elif kind == "changed":
            self.changed = data
            return
        self._q.put((kind, data))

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


def _is_extension_request(origin: str, client: str) -> bool:
    """Chrome omits Origin on extension GETs, so the extension also sends a custom header.

    A web page cannot send it: the header forces a CORS preflight that only extension origins pass.
    """
    if origin:
        return origin.startswith("chrome-extension://")
    return client == "extension"


def _read_project_context(root: Path) -> str:
    project_root = root.resolve()
    bundle = project_root / ".code_exec" / "PROJECT_CONTEXT.md"
    try:
        bundle_path = bundle.resolve(strict=True)
    except FileNotFoundError as exc:
        raise FileNotFoundError("No project context bundle found. Run `code-exec bundle` first.") from exc
    try:
        bundle_path.relative_to(project_root)
    except ValueError as exc:
        raise PermissionError("Project context bundle must be inside the project root.") from exc
    if not bundle_path.is_file():
        raise FileNotFoundError("No project context bundle found. Run `code-exec bundle` first.")
    if bundle_path.stat().st_size > _MAX_PROJECT_CONTEXT_BYTES:
        raise ValueError("Project context bundle exceeds the 5 MiB transfer limit. Regenerate a compact bundle.")
    return bundle_path.read_text(encoding="utf-8")


def _build_project_context(root: Path) -> str:
    """Create a fresh bundle, as `code-exec bundle` does, and return it."""
    from code_exec.plan.export import create_plan_bundle

    with _EXEC_LOCK:
        create_plan_bundle(root=root)
    return _read_project_context(root)


def _in_git_repo(root: Path) -> bool:
    try:
        result = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=root, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _run_job(
    job_q: queue.Queue,
    plan_text_raw: str,
    action_mode: str,
    root: Path,
    timeout: int,
    approval: _Approval | None = None,
    on_changed: Callable[[list[str]], None] | None = None,
    worker_tid: int | None = None,
) -> None:
    tid = worker_tid if worker_tid is not None else threading.get_ident()
    clear_thread_stop(tid)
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
        sandbox_ok = sandbox_available(root)
        remembered = allowed_commands(root)
        needs = assess(operations, root, remembered, sandbox_ok)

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
        approved: frozenset[str] = frozenset()
        if not is_pure_fetch and needs.asks:
            answer = ""
            if approval is not None:
                approval.waiting = True
                job_q.put((
                    "approval",
                    {
                        "asks": [{"what": what, "why": why} for what, why in needs.asks],
                        "can_remember": bool(needs.rememberable),
                    },
                ))
                answer = approval.wait()
            if answer not in {"once", "always"}:
                message = "You chose not to run it." if answer == "no" else "Nobody approved it in time."
                job_q.put(("error", {"message": f"{message} Nothing was changed.", "declined": True}))
                return
            approved = frozenset(needs.commands)
            if answer == "always" and not remember_commands(root, needs.rememberable):
                job_q.put(("step", {"text": "Approved, but the choice could not be saved: you will be asked again."}))

        with _EXEC_LOCK:
            orig_stdout = sys.stdout
            forwarder = _StreamForwarder(orig_stdout, job_q)
            sys.stdout = forwarder
            try:
                rc = apply_plan(
                    operations,
                    timeout=timeout,
                    no_commit=True,
                    ask_commit=False,
                    dry_run=False,
                    match_cache=match_cache,
                    approved=approved,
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
            paths = forwarder.changed.get("paths", [])
            commit = None
            asked = next((op.args[0] for op in operations if op.command == "COMMIT"), "")
            # A plan that only commits is about the changes that are already there.
            whole_project = bool(asked) and not paths
            if (paths or whole_project) and _in_git_repo(root):
                if whole_project:
                    paths = uncommitted_paths()
                commit = {"message": asked, "paths": paths, "whole_project": whole_project}
                if on_changed and paths:
                    on_changed(paths)
            job_q.put((
                "done",
                {
                    "ok": True,
                    "action": "apply",
                    "exit_code": rc,
                    "fetched_context": fetched_context,
                    "commit": commit,
                },
            ))
        else:
            stopped = is_thread_stopped(tid)
            job_q.put(("error", {
                "message": "Command stopped." if stopped else (forwarder.failure or f"Plan failed with exit code {rc}."),
                "exit_code": rc,
                "stopped": stopped,
            }))
    except OpError as exc:
        stopped = is_thread_stopped(tid)
        job_q.put(("error", {"message": str(exc), "stopped": stopped}))
    except Exception as exc:
        stopped = is_thread_stopped(tid)
        job_q.put(("error", {"message": f"{type(exc).__name__}: {exc}", "stopped": stopped}))
    finally:
        clear_thread_stop(tid)
        job_q.put(("_end", {}))


def serve(root: Path | None = None, port: int = 8765, timeout: int = 120) -> int:
    active_root = (root or ROOT).resolve()
    jobs: dict[str, queue.Queue] = {}
    approvals: dict[str, _Approval] = {}
    job_threads: dict[str, int] = {}
    committable: OrderedDict[str, list[str]] = OrderedDict()  # job id -> files it changed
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
            allowed_headers = "Authorization, Content-Type"
            if origin.startswith("chrome-extension://"):
                allowed_headers += ", X-Code-Exec-Client"
            self.send_header("Access-Control-Allow-Headers", allowed_headers)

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

        def _from_extension(self) -> bool:
            """Answers, commits and the context are for the extension, never for a page's own scripts."""
            if _is_extension_request(self.headers.get("Origin", ""), self.headers.get("X-Code-Exec-Client", "")):
                return True
            self._send_json(403, {"error": "This is available only to the browser extension."})
            return False

        def _send_context(self, read: Callable[[Path], str]) -> None:
            try:
                content = read(active_root).encode("utf-8")
            except FileNotFoundError as exc:
                self._send_json(404, {"error": str(exc)})
            except PermissionError as exc:
                self._send_json(403, {"error": str(exc)})
            except ValueError as exc:
                self._send_json(413, {"error": str(exc)})
            except Exception as exc:
                self._send_json(500, {"error": f"Could not prepare the project context: {exc}"})
            else:
                self.send_response(200)
                self._set_cors()
                self.send_header("Content-Type", "text/markdown; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Disposition", 'attachment; filename="PROJECT_CONTEXT.md"')
                self.end_headers()
                self.wfile.write(content)

        def _answer_approval(self, payload: dict[str, Any]) -> None:
            with jobs_lock:
                approval = approvals.get(str(payload.get("job_id", "")))
            if approval is None or not approval.answer(str(payload.get("answer", ""))):
                self._send_json(409, {"error": "This plan is no longer waiting for an answer."})
                return
            self._send_json(200, {"ok": True})

        def _stop_job(self, payload: dict[str, Any]) -> None:
            job_id = str(payload.get("job_id", ""))
            with jobs_lock:
                tid = job_threads.get(job_id)
                approval = approvals.get(job_id)
            if tid is None:
                self._send_json(404, {"error": "Job is not running."})
                return
            if approval is not None:
                approval.answer("no")
            stop_thread_commands(tid)
            self._send_json(200, {"ok": True})

        def _commit(self, payload: dict[str, Any]) -> None:
            job_id = str(payload.get("job_id", ""))
            message = str(payload.get("message", "")).strip()
            if not message:
                self._send_json(400, {"error": "Write a commit message."})
                return
            with _EXEC_LOCK:
                with jobs_lock:
                    paths = committable.get(job_id)
                if not paths:
                    self._send_json(409, {"error": "These changes can no longer be committed from here."})
                    return
                ok, output = perform_git_commit(message, paths)
                if ok:
                    with jobs_lock:
                        committable.pop(job_id, None)
            if ok:
                self._send_json(200, {"ok": True, "message": output})
            else:
                self._send_json(409, {"error": output})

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
                })
                return
            if self.path.split("?", 1)[0] == "/context":
                if self._from_extension():
                    self._send_context(_read_project_context)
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
                # The end of the connection is how the browser knows the run is over.
                self.send_header("Connection", "close")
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
            if self.path in {"/context", "/approve", "/commit", "/stop"} and not self._from_extension():
                return
            if self.path == "/context":
                self._send_context(_build_project_context)
                return
            if self.path not in {"/plan", "/approve", "/commit", "/stop"}:
                self._send_json(404, {"error": "Not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                payload = json.loads(raw.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("expected an object")
            except Exception as exc:
                self._send_json(400, {"error": f"Invalid JSON: {exc}"})
                return

            if self.path == "/approve":
                self._answer_approval(payload)
                return
            if self.path == "/commit":
                self._commit(payload)
                return
            if self.path == "/stop":
                self._stop_job(payload)
                return

            action_mode = str(payload.get("mode", "dry_run")).strip().lower()
            if action_mode not in {"dry_run", "apply", "undo"}:
                self._send_json(400, {"error": f"Unsupported mode: {action_mode}"})
                return

            plan_text = str(payload.get("plan", ""))
            job_id = uuid.uuid4().hex
            q: queue.Queue = queue.Queue()
            approval = _Approval()
            with jobs_lock:
                jobs[job_id] = q
                approvals[job_id] = approval

            def remember_changes(paths: list[str]) -> None:
                with jobs_lock:
                    committable[job_id] = paths
                    while len(committable) > _MAX_COMMITTABLE_JOBS:
                        committable.popitem(last=False)

            started_evt = threading.Event()
            worker_holder: dict[str, int] = {}

            def run() -> None:
                tid = threading.get_ident()
                worker_holder["tid"] = tid
                with jobs_lock:
                    job_threads[job_id] = tid
                started_evt.set()
                try:
                    _run_job(q, plan_text, action_mode, active_root, timeout, approval, remember_changes, worker_tid=tid)
                finally:
                    with jobs_lock:
                        approvals.pop(job_id, None)
                        job_threads.pop(job_id, None)

            t = threading.Thread(target=run, daemon=True)
            t.start()
            started_evt.wait(timeout=2)
            self._send_json(202, {"job_id": job_id})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"\n  code-exec bridge listening on http://127.0.0.1:{port}")
    print(f"  Project : {active_root}")
    print("  Auth    : local origin check (no token required)")
    print("  Press Ctrl+C to stop.\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Bridge stopped.\n")
    finally:
        server.server_close()
    return 0
