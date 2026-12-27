"""
src/code_exec/runtime/setup_page.py - `code-exec setup`: a short guided setup in the browser.

The page is served to this computer only, for as long as the command runs. Its data
(including the bridge token) needs the random key that is in the address opened.
"""
from __future__ import annotations

import hmac
import json
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

from code_exec.core.settings import bridge_token
from code_exec.runtime import autostart

_LIFETIME = 30 * 60

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>code-exec setup</title>
<style>
:root { color-scheme: light dark; --bg:#f8f9fa; --card:#fff; --line:#dadce0; --muted:#5f6368; --accent:#4f46e5; --on:#fff; --good:#137333; }
@media (prefers-color-scheme: dark) { :root { --bg:#131314; --card:#1e1f20; --line:#3c4043; --muted:#bdc1c6; --accent:#a8c7fa; --on:#062e6f; --good:#81c995; } }
body { font: 15px/1.5 system-ui, sans-serif; background: var(--bg); max-width: 560px; margin: 32px auto; padding: 0 16px; }
section { background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 16px 20px; margin: 12px 0; }
h1 { font-size: 22px; } h2 { font-size: 16px; margin: 0 0 8px; }
h2 span { display: inline-block; width: 1.6em; color: var(--muted); }
section.done h2 span { color: var(--good); }
code { word-break: break-all; }
button { font: inherit; font-weight: 600; background: var(--accent); color: var(--on); border: 0; border-radius: 20px; padding: 7px 18px; cursor: pointer; }
.note { color: var(--muted); font-size: 13px; }
</style></head><body>
<h1>Set up code-exec</h1>
<section id="s1"><h2><span>1</span>Add the extension to Chrome</h2>
<ol><li>Open <code>chrome://extensions</code> and turn on <b>Developer mode</b>.</li>
<li>Click <b>Load unpacked</b> and choose this folder:<br><code id="folder"></code></li></ol>
<button data-copy="folder">Copy folder path</button>
<p class="note">In the folder window, paste it after Cmd+Shift+G (Mac) or Ctrl+L (Windows, Linux).</p></section>
<section id="s2"><h2><span>2</span>Start the server at login</h2>
<p id="server" class="note"></p><button id="enable">Turn on</button></section>
<section id="s3"><h2><span>3</span>Connect the extension</h2>
<p>Open the extension popup, paste the token under <b>Settings</b>, click <b>Save and check</b>, then <b>Select Project</b>.</p>
<button data-copy="token">Copy token</button><p id="connected" class="note"></p></section>
<p><button id="finish">Finish</button></p>
<p id="message" class="note" role="status"></p>
<script>
const key = location.hash.slice(1);
const $ = (id) => document.getElementById(id);
let state = {};
let finished = false;
async function api(path, post) {
  const response = await fetch(path, { method: post ? "POST" : "GET", headers: { "X-Setup-Key": key }, cache: "no-store" });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "HTTP " + response.status);
  return data;
}
function done(number, yes) {
  $("s" + number).classList.toggle("done", yes);
  $("s" + number).querySelector("span").textContent = yes ? "\\u2713" : number;
}
async function refresh() {
  if (finished) return;
  try {
    state = await api("/api/state");
    $("folder").textContent = state.folder || "Not in this installation: clone the repository to get the extension folder.";
    $("server").textContent = "Automatic start: " + state.autostart + (state.server ? " (server answering)" : "");
    $("enable").hidden = state.autostart === "running";
    $("connected").textContent = state.extension ? "The extension is connected." : "Waiting for the extension\\u2026";
    done(1, state.extension);
    done(2, state.autostart === "running");
    done(3, state.extension);
  } catch (error) {
    $("message").textContent = "The setup command is no longer running: " + error.message;
  }
  setTimeout(refresh, 2000);
}
document.querySelectorAll("[data-copy]").forEach((button) => button.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(state[button.dataset.copy]);
    $("message").textContent = "Copied.";
  } catch (error) {
    $("message").textContent = "Could not copy: " + state[button.dataset.copy];
  }
}));
$("enable").addEventListener("click", async () => {
  $("message").textContent = "Turning on\\u2026";
  try { await api("/api/autostart", true); $("message").textContent = "Done."; }
  catch (error) { $("message").textContent = error.message; }
});
$("finish").addEventListener("click", async () => {
  finished = true;
  await api("/api/done", true).catch(() => {});
  $("message").textContent = "Setup closed. You can close this tab.";
});
refresh();
</script></body></html>
"""


def extension_folder() -> str:
    folder = Path(__file__).resolve().parents[3] / "extension"
    return str(folder) if (folder / "manifest.json").is_file() else ""


def _state(port: int) -> dict:
    token = bridge_token()
    health: dict = {}
    try:
        request = Request(f"http://127.0.0.1:{port}/health", headers={"Authorization": f"Bearer {token}"})
        with urlopen(request, timeout=2) as response:
            health = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError):
        pass
    try:
        status = autostart.status()
    except (autostart.AutostartError, OSError) as exc:
        status = str(exc)
    return {
        "folder": extension_folder(),
        "token": token,
        "autostart": status,
        "server": bool(health.get("ok")),
        "extension": time.time() - float(health.get("extension_seen") or 0) < 600,
    }


def create_server(port: int, key: str) -> ThreadingHTTPServer:
    """The setup web server for the bridge on `port`."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args) -> None:
            return

        def _send(self, code: int, body: bytes, kind: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, data: dict) -> None:
            self._send(code, json.dumps(data).encode("utf-8"))

        def _local(self) -> bool:
            # A DNS-rebinding page reaches this server under its own host name.
            own = self.server.server_address[1]
            if self.headers.get("Host", "").lower() in {f"127.0.0.1:{own}", f"localhost:{own}"}:
                return True
            self._json(403, {"error": "Forbidden host"})
            return False

        def _keyed(self) -> bool:
            if hmac.compare_digest(self.headers.get("X-Setup-Key", "").encode(), key.encode()):
                return True
            self._json(403, {"error": "Open the address printed by code-exec setup."})
            return False

        def do_GET(self) -> None:
            if not self._local():
                return
            if self.path == "/":
                self._send(200, PAGE.encode("utf-8"), "text/html")
            elif self.path == "/api/state":
                if self._keyed():
                    self._json(200, _state(port))
            else:
                self._json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            if not self._local() or not self._keyed():
                return
            if self.path == "/api/autostart":
                try:
                    autostart.install(port)
                except (autostart.AutostartError, OSError) as exc:
                    self._json(500, {"error": str(exc)})
                else:
                    self._json(200, {"ok": True})
            elif self.path == "/api/done":
                self._json(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                self._json(404, {"error": "Not found"})

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def run(port: int) -> int:
    key = secrets.token_urlsafe(24)
    server = create_server(port, key)
    url = f"http://127.0.0.1:{server.server_address[1]}/#{key}"
    print(f"Setup page: {url}\nClick Finish on the page, or press Ctrl+C, when you are done.")
    timer = threading.Timer(_LIFETIME, server.shutdown)
    timer.daemon = True
    timer.start()
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        timer.cancel()
        server.server_close()
    return 0
