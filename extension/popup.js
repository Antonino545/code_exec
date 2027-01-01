const enabledEl = document.getElementById("enabled");
const autoSendEl = document.getElementById("autoSend");
const portEl = document.getElementById("port");
const tokenEl = document.getElementById("token");
const statusEl = document.getElementById("status");
const statusMessageEl = document.getElementById("status-message");
const headerStatusEl = document.getElementById("header-status");
const headerStatusTextEl = document.getElementById("header-status-text");
const mascotEl = document.getElementById("mascot");
const saveBtn = document.getElementById("save");

const projectNameEl = document.getElementById("project-name");
const projectPathEl = document.getElementById("project-path");
const projectMessageEl = document.getElementById("project-message");
const recentFieldEl = document.getElementById("recent-field");
const recentEl = document.getElementById("recent");
const selectProjectBtn = document.getElementById("select-project");
const settingsEl = document.getElementById("settings");
let connection = { port: 8765, token: "" };
let pickerTimer = 0;

function setStatus(message, state = "") {
  statusMessageEl.textContent = message;
  statusEl.dataset.state = state;
  if (headerStatusEl && headerStatusTextEl) {
    headerStatusEl.dataset.state = state || "pending";
    headerStatusTextEl.textContent = state === "ok" ? "Online" : state === "error" ? "Offline" : "Checking";
  }
}

const baseName = (path) => path.split(/[\\/]/).filter(Boolean).pop() || path;

async function callServer(path, body, wait = 4000) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), wait);
  try {
    const resp = await fetch("http://127.0.0.1:" + connection.port + path, {
      method: body ? "POST" : "GET",
      cache: "no-store",
      signal: controller.signal,
      headers: {
        Authorization: "Bearer " + connection.token,
        "Content-Type": "application/json",
        "X-Code-Exec-Client": "extension",
      },
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data.error === "Not found" ? "Restart code-exec serve: this version is too old." : data.error || "HTTP " + resp.status);
    }
    return data;
  } finally {
    clearTimeout(timeout);
  }
}

function showProject(data) {
  const root = data && data.root ? data.root : "";
  projectNameEl.textContent = root ? baseName(root) : "No project selected";
  projectPathEl.textContent = root;
  projectPathEl.title = root;
  const roots = data && Array.isArray(data.roots) ? data.roots : [];
  recentFieldEl.hidden = !data || !data.picker || roots.length < 2;
  recentEl.replaceChildren(...roots.map((path) => {
    const option = new Option(baseName(path), path, false, path === root);
    option.title = path;
    return option;
  }));

  const picker = data && data.picker;
  const open = Boolean(picker && picker.state === "open");
  selectProjectBtn.disabled = !picker || open;
  clearTimeout(pickerTimer);
  if (!data) {
    projectMessageEl.textContent = connection.token
      ? "Check Settings below, or run: code-exec setup"
      : "Run code-exec setup, then paste the token in Settings below.";
  } else if (!picker) {
    projectMessageEl.textContent = "Update and restart code-exec serve to choose folders here.";
  } else if (open) {
    projectMessageEl.textContent = "Choose a folder in the window that opened.";
    pickerTimer = setTimeout(() => checkHealth(), 1000);
  } else {
    // The result stays on the server, so it is still here if the window closed this popup.
    const recent = Date.now() / 1000 - picker.at < 60;
    projectMessageEl.textContent = !recent ? ""
      : picker.state === "cancelled" ? "Selection cancelled: the project did not change."
        : picker.state === "error" ? picker.error : "";
  }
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

async function checkHealth() {
  try {
    const data = await callServer("/health");
    if (!data || data.ok !== true) throw new Error("Invalid server response.");
    setStatus("Server connected", "ok");
    showProject(data);
  } catch (error) {
    const message = error.name === "AbortError"
      ? "Timed out: the server did not respond."
      : "Server unavailable: " + error.message;
    setStatus(message, "error");
    // The port and token that fix this are in there.
    settingsEl.open = true;
    showProject(null);
  }
}

selectProjectBtn.addEventListener("click", async () => {
  selectProjectBtn.disabled = true;
  try {
    await callServer("/select-project", {});
    await checkHealth();
  } catch (error) {
    selectProjectBtn.disabled = false;
    projectMessageEl.textContent = error.message;
  }
});

recentEl.addEventListener("change", async () => {
  try {
    await callServer("/roots", { root: recentEl.value, activate: true });
    await checkHealth();
  } catch (error) {
    await checkHealth();
    projectMessageEl.textContent = error.message;
  }
});

async function initialize() {
  saveBtn.disabled = true;
  try {
    const data = await storageGet({ enabled: true, autoSend: false, mascot: true, port: 8765, token: "" });
    enabledEl.checked = Boolean(data.enabled);
    autoSendEl.checked = Boolean(data.autoSend);
    mascotEl.checked = Boolean(data.mascot);
    portEl.value = String(data.port);
    tokenEl.value = data.token;
    connection = { port: data.port, token: data.token };
    await checkHealth();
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
    connection = { port, token };
    setStatus("Checking connection…", "pending");
    await checkHealth();
  } catch (error) {
    setStatus("Could not save settings: " + error.message, "error");
  } finally {
    saveBtn.disabled = false;
    saveBtn.textContent = "Save and check";
  }
});

const updateBtn = document.getElementById("update");
const updateMessageEl = document.getElementById("update-message");

updateBtn.addEventListener("click", async () => {
  updateBtn.disabled = true;
  updateMessageEl.textContent = "Updating…";
  try {
    const data = await callServer("/update", {}, 200000);
    updateMessageEl.textContent = data.message + " Restarting…";
    // The background script reloads the Gemini tabs once the new version is running.
    await storageSet({ reloadGemini: true });
    setTimeout(() => chrome.runtime.reload(), 1500);
  } catch (error) {
    updateBtn.disabled = false;
    updateMessageEl.textContent = error.name === "AbortError" ? "The update timed out." : error.message;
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
