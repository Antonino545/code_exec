// Requests the server accepts only from the extension: a script in the Gemini page cannot make them.
const REQUESTS = {
  // Builds a fresh bundle, so there is no need to run `code-exec bundle` first.
  CODE_EXEC_GET_PROJECT_CONTEXT: { path: "/context", timeout: 60000, body: (message) => (message.root ? { root: String(message.root) } : {}) },
  CODE_EXEC_ANSWER: {
    path: "/approve",
    timeout: 8000,
    body: (message) => ({ job_id: String(message.jobId), answer: String(message.answer) }),
  },
  CODE_EXEC_STOP: {
    path: "/stop",
    timeout: 8000,
    body: (message) => ({ job_id: String(message.jobId) }),
  },
  CODE_EXEC_STDIN: {
    path: "/stdin",
    timeout: 8000,
    body: (message) => ({ job_id: String(message.jobId), text: String(message.text ?? "") }),
  },
};

function readConnection() {
  return new Promise((resolve, reject) => {
    chrome.storage.local.get({ port: 8765, token: "" }, (settings) => {
      const storageError = chrome.runtime.lastError;
      if (storageError) {
        reject(new Error("Could not load extension settings: " + storageError.message));
        return;
      }
      const port = Number(settings.port);
      if (Number.isInteger(port) && port > 0 && port < 65536) resolve({ port, token: String(settings.token || "") });
      else reject(new Error("The local server port is invalid."));
    });
  });
}

async function callServer(request, message) {
  const { port, token } = await readConnection();
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), request.timeout);
  try {
    const response = await fetch("http://127.0.0.1:" + port + request.path, {
      method: "POST",
      cache: "no-store",
      headers: {
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "X-Code-Exec-Client": "extension",
      },
      body: JSON.stringify(request.body(message)),
      signal: controller.signal,
    });
    const content = await response.text();
    if (response.ok) return content;
    let error = content;
    try {
      error = JSON.parse(content).error || content;
    } catch (_) {
      // Not JSON: show the answer as it is.
    }
    if (error === "Not found") error = "Restart code-exec serve: this version is too old.";
    throw new Error(error || "HTTP " + response.status);
  } catch (error) {
    if (error.name === "AbortError") throw new Error("The local server request timed out.");
    throw error;
  } finally {
    clearTimeout(timeout);
  }
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  const request = message && Object.hasOwn(REQUESTS, message.type) ? REQUESTS[message.type] : null;
  if (!request) return false;
  if (
    sender.id !== chrome.runtime.id ||
    !sender.tab ||
    !/^https:\/\/gemini\.google\.com(?:\/|$)/.test(sender.url || "")
  ) {
    sendResponse({ ok: false, error: "This can only be requested from a Gemini chat." });
    return false;
  }
  callServer(request, message)
    .then((content) => sendResponse({ ok: true, filename: "PROJECT_CONTEXT.md", content }))
    .catch((error) => sendResponse({ ok: false, error: error.message || String(error) }));
  return true;
});

// After "Update and restart", open Gemini tabs still run the old content scripts.
chrome.storage?.local.get({ reloadGemini: false }, ({ reloadGemini }) => {
  if (!reloadGemini) return;
  chrome.storage.local.remove("reloadGemini");
  chrome.tabs.query({ url: "https://gemini.google.com/*" }, (tabs) => {
    for (const tab of tabs) chrome.tabs.reload(tab.id);
  });
});
