const enabledEl = document.getElementById("enabled");
const autoSendEl = document.getElementById("autoSend");
const portEl = document.getElementById("port");
const statusEl = document.getElementById("status");
const saveBtn = document.getElementById("save");

async function checkHealth(port) {
  statusEl.textContent = "Controllo connessione...";
  statusEl.className = "";
  try {
    const resp = await fetch("http://127.0.0.1:" + port + "/health");
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || "HTTP " + resp.status);
    statusEl.textContent = "Connesso · " + data.mode + " · " + data.root;
    statusEl.className = "ok";
  } catch (err) {
    statusEl.textContent = "Non connesso: " + err.message;
    statusEl.className = "err";
  }
}

chrome.storage.local.get({ enabled: true, autoSend: false, port: 8765 }, (data) => {
  enabledEl.checked = data.enabled;
  autoSendEl.checked = data.autoSend;
  portEl.value = data.port;
  checkHealth(data.port);
});

saveBtn.addEventListener("click", () => {
  const payload = {
    enabled: enabledEl.checked,
    autoSend: autoSendEl.checked,
    port: Number(portEl.value) || 8765,
  };
  chrome.storage.local.set(payload, () => checkHealth(payload.port));
});
