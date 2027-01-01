"""
src/code_exec/runtime/serve.py - Local authenticated HTTP + SSE bridge for the browser extension.
"""
from __future__ import annotations

import hmac
import json
import queue
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

from code_exec._version import __version__
from code_exec.core.host import use_project_root
from code_exec.runtime.execution import apply_plan, generate_plan_diff, preflight
from code_exec.io.fs import clear_thread_stop, is_thread_stopped, stop_thread_commands, undo_last_run
from code_exec.io.git import perform_git_commit, uncommitted_paths
from code_exec.plan.parser import extract_plan, parse_operations
from code_exec.runtime.picker import PickerError, folder_problem, pick_folder
from code_exec.runtime.policy import assess
from code_exec.runtime.sandbox import sandbox_available
from code_exec.core.settings import (
    allowed_commands, allowed_ssh_hosts, bridge_token, remember_commands, remember_project, saved_projects,
)
from code_exec.core.types import OpError, ROOT
from code_exec.ui.banner import print_banner
from code_exec.ui.mascot import Mascot


_ALLOWED_ORIGINS = ("https://gemini.google.com", "chrome-extension://")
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
    """Forwards writes and progress events to an SSE queue without echoing normal output to the server terminal."""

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
        return len(s)

    def flush(self) -> None:
        pass

    def __getattr__(self, name: str) -> Any:
        return getattr(self._orig, name)


def _is_allowed_origin(origin: str) -> bool:
    if not origin:
        return False
    return origin == "https://gemini.google.com" or origin.startswith("chrome-extension://")


def _is_local_host(host: str, port: int) -> bool:
    """A DNS-rebinding page reaches this server under its own host name."""
    return host.lower() in {f"127.0.0.1:{port}", f"localhost:{port}"}


def _has_token(authorization: str, token: str) -> bool:
    return hmac.compare_digest(authorization.encode("utf-8"), f"Bearer {token}".encode("utf-8"))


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


def _build_project_context(root: Path, lock: threading.Lock | None = None) -> str:
    """Create a fresh bundle, as `code-exec bundle` does, and return it."""
    from code_exec.plan.export import create_plan_bundle

    if lock is not None:
        with lock, use_project_root(root):
            create_plan_bundle(root=root)
    else:
        with use_project_root(root):
            create_plan_bundle(root=root)
    return _read_project_context(root)


def _register_with_existing_server(port: int, roots: list[Path], token: str) -> list[str] | None:
    """If a code-exec bridge is already listening on `port`, register `roots` with it."""
    base = f"http://127.0.0.1:{port}"
    try:
        health_request = Request(f"{base}/health", headers={"Authorization": f"Bearer {token}"})
        with urlopen(health_request, timeout=2) as resp:
            if resp.status != 200:
                return None
            health = json.loads(resp.read().decode("utf-8"))
            if not isinstance(health, dict) or not health.get("ok") or "root" not in health:
                return None
    except (OSError, URLError, ValueError):
        return None

    updated_roots: list[str] = list(health.get("roots") or [health["root"]])
    for target in roots:
        body = json.dumps({"root": str(target)}).encode("utf-8")
        req = Request(
            f"{base}/roots",
            data=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "X-Code-Exec-Client": "extension",
            },
            method="POST",
        )
        try:
            with urlopen(req, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if resp.status == 200 and isinstance(data, dict) and isinstance(data.get("roots"), list):
                    updated_roots = data["roots"]
        except (OSError, URLError, ValueError):
            return None
    return updated_roots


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
    root_lock: threading.Lock | None = None,
) -> None:
    from code_exec.io.fs import clear_thread_stdin, enable_thread_stdin

    tid = worker_tid if worker_tid is not None else threading.get_ident()
    clear_thread_stop(tid)
    enable_thread_stdin(tid)
    try:
        if action_mode == "undo":
            if root_lock is not None:
                with root_lock, use_project_root(root):
                    ok, msg = undo_last_run()
            else:
                with use_project_root(root):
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

        with use_project_root(root):
            reason, deferred, match_cache = preflight(operations)
            sandbox_ok = sandbox_available(root)
            remembered = allowed_commands(root)
            ssh_hosts = allowed_ssh_hosts(root)
            needs = assess(operations, root, remembered, sandbox_ok, allowed_ssh_hosts=ssh_hosts)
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
        has_ssh = any(op.command == "SSH" for op in operations)
        has_elevated_ssh = any(op.command == "SSH" and len(op.args) >= 2 and bool(op.args[1]) for op in operations)
        approved: frozenset[str] = frozenset()
        if not is_pure_fetch and needs.asks:
            answer = ""
            if approval is not None:
                approval.waiting = True
                job_q.put((
                    "approval",
                    {
                        "asks": [{"what": what, "why": why} for what, why in needs.asks],
                        "can_remember": bool(needs.rememberable) and not has_ssh,
                        "has_elevated_ssh": has_elevated_ssh,
                    },
                ))
                answer = approval.wait()
            if answer not in {"once", "always"}:
                message = "You chose not to run it." if answer == "no" else "Nobody approved it in time."
                job_q.put(("error", {"message": f"{message} Nothing was changed.", "declined": True}))
                return
            approved = frozenset(needs.commands)
            if answer == "always" and needs.rememberable and not has_ssh and not remember_commands(root, needs.rememberable):
                job_q.put(("step", {"text": "Approved, but the choice could not be saved: you will be asked again."}))

        exec_guard = root_lock if root_lock is not None else threading.Lock()
        with exec_guard, use_project_root(root):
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
            err_msg = "Command stopped." if stopped else (forwarder.failure or f"Plan failed with exit code {rc}.")
            if not stopped:
                sys.stderr.write(f"[code-exec error] {err_msg}\n")
                sys.stderr.flush()
            job_q.put(("error", {
                "message": err_msg,
                "exit_code": rc,
                "stopped": stopped,
            }))
    except OpError as exc:
        stopped = is_thread_stopped(tid)
        if not stopped:
            sys.stderr.write(f"[code-exec error] {exc}\n")
            sys.stderr.flush()
        job_q.put(("error", {"message": str(exc), "stopped": stopped}))
    except Exception as exc:
        stopped = is_thread_stopped(tid)
        err_msg = f"{type(exc).__name__}: {exc}"
        if not stopped:
            sys.stderr.write(f"[code-exec error] {err_msg}\n")
            sys.stderr.flush()
        job_q.put(("error", {"message": err_msg, "stopped": stopped}))
    finally:
        clear_thread_stdin(tid)
        clear_thread_stop(tid)
        job_q.put(("_end", {}))


def serve(
    root: Path | None = None,
    port: int = 8765,
    timeout: int = 120,
    roots: list[Path] | None = None,
    background: bool = False,
) -> int:
    # A server started at login has no meaningful current folder: it serves only chosen ones.
    if background:
        initial = [p.resolve() for p in saved_projects() if p.is_dir()]
    else:
        initial = [(root or ROOT).resolve()]
    active_root = initial[0] if initial else None
    registered_roots: list[Path] = list(initial)
    for extra in (roots or []):
        resolved_extra = Path(extra).resolve()
        if resolved_extra.is_dir() and resolved_extra not in registered_roots:
            registered_roots.append(resolved_extra)
    root_locks: dict[Path, threading.Lock] = {r: threading.Lock() for r in registered_roots}
    jobs: dict[str, queue.Queue] = {}
    approvals: dict[str, _Approval] = {}
    job_threads: dict[str, int] = {}
    committable: OrderedDict[str, tuple[Path, list[str]]] = OrderedDict()  # job id -> (root, files it changed)
    jobs_lock = threading.Lock()
    token = bridge_token()
    mascot = Mascot(busy=lambda: bool(job_threads))
    picker: dict[str, Any] = {"state": "idle", "error": "", "at": 0.0}
    extension_seen = 0.0  # Last time the popup asked how the server is.

    def _add_root(candidate: Path) -> list[str]:
        with jobs_lock:
            if candidate not in registered_roots:
                registered_roots.append(candidate)
                root_locks[candidate] = threading.Lock()
            return [str(r) for r in registered_roots]

    def _activate(candidate: Path) -> None:
        nonlocal active_root
        _add_root(candidate)
        with jobs_lock:
            active_root = candidate
        remember_project(candidate)

    def _choose_folder() -> None:
        state, error = "error", ""
        try:
            chosen = pick_folder()
            if chosen is None:
                state = "cancelled"
            else:
                error = folder_problem(chosen)
                if not error:
                    _activate(chosen)
                    state = "selected"
        except PickerError as exc:
            error = str(exc)
        except Exception as exc:
            error = f"Could not select the folder: {exc}"
        finally:
            with jobs_lock:
                picker.update(state=state, error=error, at=time.time())

    def _no_root(requested: Any) -> str:
        if requested:
            return f"Unknown project root: {requested}"
        return "No project selected. Click Select Project in the extension popup."

    def _lock_for(target: Path) -> threading.Lock:
        with jobs_lock:
            lock = root_locks.get(target)
            if lock is None:
                lock = threading.Lock()
                root_locks[target] = lock
            return lock

    def _resolve_request_root(raw_root: Any) -> Path | None:
        if not raw_root:
            return active_root
        candidate = Path(str(raw_root)).resolve()
        with jobs_lock:
            if candidate in registered_roots:
                return candidate
        return None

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

        def _local_and_allowed_origin(self) -> bool:
            if not _is_local_host(self.headers.get("Host", ""), self.server.server_address[1]):
                self._send_json(403, {"error": "Forbidden host"})
                return False
            origin = self.headers.get("Origin", "")
            if origin and not _is_allowed_origin(origin):
                self._send_json(403, {"error": "Forbidden origin"})
                return False
            return True

        def _authorized(self) -> bool:
            if not self._local_and_allowed_origin():
                return False
            if _has_token(self.headers.get("Authorization", ""), token):
                return True
            self._send_json(401, {
                "error": "Wrong or missing token. Copy it from the `code-exec serve` terminal into the extension popup.",
            })
            return False

        def _from_extension(self) -> bool:
            """Answers, commits and the context are for the extension, never for a page's own scripts."""
            if _is_extension_request(self.headers.get("Origin", ""), self.headers.get("X-Code-Exec-Client", "")):
                return True
            self._send_json(403, {"error": "This is available only to the browser extension."})
            return False

        def _send_context(self, read: Callable[[Path], str], target_root: Path | None = None) -> None:
            resolved_target = target_root or active_root
            try:
                content = read(resolved_target).encode("utf-8")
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

        def _send_stdin(self, payload: dict[str, Any]) -> None:
            from code_exec.io.fs import send_thread_input

            job_id = str(payload.get("job_id", ""))
            text = str(payload.get("text", ""))
            with jobs_lock:
                tid = job_threads.get(job_id)
            if tid is None:
                self._send_json(404, {"error": "Job is not running."})
                return
            if not send_thread_input(tid, text):
                self._send_json(409, {"error": "No running command is accepting input."})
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
            with jobs_lock:
                entry = committable.get(job_id)
            if not entry:
                self._send_json(409, {"error": "These changes can no longer be committed from here."})
                return
            commit_root, paths = entry
            with _lock_for(commit_root), use_project_root(commit_root), mascot.paused():
                ok, output = perform_git_commit(message, paths)
                if ok:
                    with jobs_lock:
                        committable.pop(job_id, None)
            if ok:
                self._send_json(200, {"ok": True, "message": output})
            else:
                self._send_json(409, {"error": output})

        def do_OPTIONS(self) -> None:
            # A preflight carries no token, only the Host and Origin checks apply.
            if not self._local_and_allowed_origin():
                return
            self.send_response(204)
            self._set_cors()
            self.end_headers()

        def do_GET(self) -> None:
            nonlocal extension_seen
            if not self._authorized():
                return
            if self.path == "/health":
                if _is_extension_request(self.headers.get("Origin", ""), self.headers.get("X-Code-Exec-Client", "")):
                    extension_seen = time.time()
                with jobs_lock:
                    roots_list = [str(r) for r in registered_roots]
                    current = str(active_root) if active_root else ""
                    picker_now = dict(picker)
                self._send_json(200, {
                    "ok": True,
                    "version": __version__,
                    "root": current,
                    "roots": roots_list,
                    "picker": picker_now,
                    "extension_seen": extension_seen,
                })
                return
            if self.path.split("?", 1)[0] == "/context":
                if self._from_extension():
                    qs = parse_qs(urlsplit(self.path).query)
                    requested = qs.get("root", [""])[0]
                    target_root = _resolve_request_root(requested)
                    if target_root is None:
                        self._send_json(404, {"error": _no_root(requested)})
                        return
                    self._send_context(_read_project_context, target_root)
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
            if self.path in {"/context", "/roots", "/select-project", "/approve", "/commit", "/stop", "/stdin", "/shutdown"} and not self._from_extension():
                return
            if self.path not in {"/plan", "/select-project", "/context", "/roots", "/approve", "/commit", "/stop", "/stdin", "/shutdown"}:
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

            if self.path == "/roots":
                raw_root = str(payload.get("root", "")).strip()
                if not raw_root:
                    self._send_json(400, {"error": "Missing root path."})
                    return
                candidate = Path(raw_root).resolve()
                if not candidate.is_dir():
                    self._send_json(400, {"error": f"Directory does not exist: {raw_root}"})
                    return
                if payload.get("activate"):
                    # Switching is for folders already chosen; a new one goes through the folder window.
                    with jobs_lock:
                        known = candidate in registered_roots
                    error = folder_problem(candidate) if known else _no_root(raw_root)
                    if error:
                        self._send_json(409, {"error": error})
                        return
                    _activate(candidate)
                roots_list = _add_root(candidate)
                self._send_json(200, {"ok": True, "root": str(candidate), "roots": roots_list})
                return

            if self.path == "/shutdown":
                # Windows has no service manager to stop the server started at login.
                if not background:
                    self._send_json(409, {"error": "Stop this server from its terminal."})
                    return
                self._send_json(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return

            if self.path == "/select-project":
                # Answers at once: the popup closes when the window takes the focus, and reads /health later.
                with jobs_lock:
                    already_open = picker["state"] == "open"
                    picker.update(state="open", error="", at=time.time())
                if not already_open:
                    threading.Thread(target=_choose_folder, daemon=True).start()
                self._send_json(202, {"ok": True})
                return

            if self.path == "/context":
                target_root = _resolve_request_root(payload.get("root"))
                if target_root is None:
                    self._send_json(404, {"error": _no_root(payload.get("root"))})
                    return
                lock = _lock_for(target_root)
                self._send_context(lambda r: _build_project_context(r, lock), target_root)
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
            if self.path == "/stdin":
                self._send_stdin(payload)
                return

            action_mode = str(payload.get("mode", "dry_run")).strip().lower()
            if action_mode not in {"dry_run", "apply", "undo"}:
                self._send_json(400, {"error": f"Unsupported mode: {action_mode}"})
                return

            target_root = _resolve_request_root(payload.get("root"))
            if target_root is None:
                self._send_json(404, {"error": _no_root(payload.get("root"))})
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
                    committable[job_id] = (target_root, paths)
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
                    _run_job(
                        q,
                        plan_text,
                        action_mode,
                        target_root,
                        timeout,
                        approval,
                        remember_changes,
                        worker_tid=tid,
                        root_lock=_lock_for(target_root),
                    )
                finally:
                    with jobs_lock:
                        approvals.pop(job_id, None)
                        job_threads.pop(job_id, None)

            t = threading.Thread(target=run, daemon=True)
            t.start()
            started_evt.wait(timeout=2)
            self._send_json(202, {"job_id": job_id})

    def _print_token() -> None:
        print(f"  Extension token (paste it into the popup once): {token}\n", flush=True)

    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        updated_roots = _register_with_existing_server(port, registered_roots, token)
        if updated_roots is not None:
            print_banner(port, "attached", registered_roots, active_count=len(updated_roots))
            if not background:
                _print_token()
            return 0
        raise
    print_banner(port, "ready", registered_roots)
    # The background server's output is a log file: the token does not belong there.
    if not background:
        _print_token()
    try:
        with mascot:
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
