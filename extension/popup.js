const enabledEl = document.getElementById("enabled");
const autoSendEl = document.getElementById("autoSend");
const portEl = document.getElementById("port");
const tokenEl = document.getElementById("token");
const statusEl = document.getElementById("status");
const statusMessageEl = document.getElementById("status-message");
const serverRootEl = document.getElementById("server-root");
const mascotEl = document.getElementById("mascot");
const saveBtn = document.getElementById("save");

function setStatus(message, state = "", root = "") {
  statusMessageEl.textContent = message;
  statusEl.dataset.state = state;
  serverRootEl.textContent = root;
  serverRootEl.title = root;
}

function storageGet(defaults) {
  return new Promise((resolve, reject) => {
    chrome.storage.local.get(defaults, (data) => {
      const error = chrome.runtime.lastError;
      if (error) reject(new Error(error.message));
      else resolve(data);
    });
  });
}

function storageSet(data) {
  return new Promise((resolve, reject) => {
    chrome.storage.local.set(data, () => {
      const error = chrome.runtime.lastError;
      if (error) reject(new Error(error.message));
      else resolve();
    });
  });
}

async function checkHealth(port, token) {
  setStatus("Checking connection…", "pending");
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 4000);
  try {
    const resp = await fetch("http://127.0.0.1:" + port + "/health", {
      signal: controller.signal,
      headers: { Authorization: "Bearer " + token },
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || "HTTP " + resp.status);
    if (!data || data.ok !== true) throw new Error("Invalid server response.");
    setStatus("Server connected", "ok", data.root || "");
  } catch (error) {
    const message = error.name === "AbortError"
      ? "Timed out: the server did not respond."
      : "Server unavailable: " + error.message;
    setStatus(message, "error");
  } finally {
    clearTimeout(timeout);
  }
}

async function initialize() {
  saveBtn.disabled = true;
  try {
    const data = await storageGet({ enabled: true, autoSend: false, mascot: true, port: 8765, token: "" });
    enabledEl.checked = Boolean(data.enabled);
    autoSendEl.checked = Boolean(data.autoSend);
    mascotEl.checked = Boolean(data.mascot);
    portEl.value = String(data.port);
    tokenEl.value = data.token;
    await checkHealth(data.port, data.token);
  } catch (error) {
    setStatus("Could not load settings: " + error.message, "error");
  } finally {
    saveBtn.disabled = false;
  }
}

// Only a matter of looks: it applies at once, without "Save and check".
mascotEl.addEventListener("change", () => {
  storageSet({ mascot: mascotEl.checked })
    .catch((error) => setStatus("Could not save settings: " + error.message, "error"));
});

saveBtn.addEventListener("click", async () => {
  const port = Number(portEl.value);
  const token = tokenEl.value.trim();
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    setStatus("Enter a whole port number from 1 to 65535.", "error");
    portEl.focus();
    return;
  }

  saveBtn.disabled = true;
  saveBtn.textContent = "Saving…";
  setStatus("Saving settings…", "pending");
  try {
    await storageSet({
      enabled: enabledEl.checked,
      autoSend: autoSendEl.checked,
      port,
      token,
    });
    await checkHealth(port, token);
  } catch (error) {
    setStatus("Could not save settings: " + error.message, "error");
  } finally {
    saveBtn.disabled = false;
    saveBtn.textContent = "Save and check";
  }
});

initialize();

const historyEl = document.getElementById("history");
const historyEmptyEl = document.getElementById("history-empty");
const clearHistoryBtn = document.getElementById("clear-history");

function createHistoryRow(run) {
  const state = run.state === "started" ? "Started" : run.state === "declined" ? "Not run" : run.state === "error" ? "Failed"
    : run.mode === "undo" ? "Undone" : "Done";
  const link = document.createElement("a");
  link.href = "https://gemini.google.com" + run.path;
  link.target = "_blank";
  link.rel = "noopener";
  link.dataset.state = run.state;
  const title = document.createElement("span");
  title.className = "ce-history-title";
  title.textContent = run.title;
  title.title = run.title;
  const detail = document.createElement("span");
  detail.className = "ce-history-detail";
  const folder = run.root.split(/[\\/]/).filter(Boolean).pop();
  const when = new Date(run.at).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  detail.textContent = [state, folder, when].filter(Boolean).join(" · ");
  detail.title = run.root;
  link.append(title, detail);
  const row = document.createElement("li");
  row.append(link);
  return row;
}

async function showHistory() {
  try {
    const runs = await globalThis.CodeExecHistory.listRuns();
    historyEl.replaceChildren(...runs.map(createHistoryRow));
    historyEmptyEl.hidden = runs.length > 0;
    clearHistoryBtn.hidden = !runs.length;
  } catch (error) {
    historyEmptyEl.hidden = false;
    historyEmptyEl.textContent = "Could not load recent runs: " + error.message;
  }
}

clearHistoryBtn.addEventListener("click", async () => {
  await globalThis.CodeExecHistory.clearRuns();
  await showHistory();
});

showHistory();
