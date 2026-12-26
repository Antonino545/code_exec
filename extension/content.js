(() => {
  const MOUNTED_ATTR = "data-ce-bridge-mounted";
  const OPEN_DELIM = "\x3c\x3c\x3c";
  const CLOSE_DELIM = "\x3e\x3e\x3e";
  const PLAN_RE = /^(CREATE|EDIT|EDIT_RANGE|REPLACE_SYMBOL|REPLACE_ALL|INSERT_BEFORE|INSERT_AFTER|APPEND|PREPEND|DELETE|MKDIR|MOVE|COPY|RENAME|PATCH|TOUCH|CHMOD|FETCH|RUN|COMMIT)\s+/m;
  const OP_LINE_RE = /^(CREATE|EDIT|EDIT_RANGE|REPLACE_SYMBOL|REPLACE_ALL|INSERT_BEFORE|INSERT_AFTER|APPEND|PREPEND|DELETE|MKDIR|MOVE|COPY|RENAME|PATCH|TOUCH|CHMOD|FETCH|RUN|COMMIT)\s+(.*)$/;
  const ANSI_RE = /\x1b\[[0-9;]*[A-Za-z]/g;

  let settings = { enabled: true, autoSend: false, port: 8765 };

  function stripAnsi(str) {
    return (str || "").replace(ANSI_RE, "");
  }

  function loadSettings() {
    return new Promise((resolve) => {
      if (typeof chrome === "undefined" || !chrome.runtime || !chrome.runtime.id) {
        resolve(settings);
        return;
      }
      try {
        chrome.storage.local.get({ enabled: true, autoSend: false, port: 8765 }, (data) => {
          settings = data;
          resolve(data);
        });
      } catch (_) {
        resolve(settings);
      }
    });
  }

  function isCodeExecBlock(pre) {
    const code = pre.querySelector("code");
    if (!code) return false;
    const cls = (pre.className + " " + code.className).toLowerCase();
    if (cls.includes("code_exec")) return true;
    const parentText = (pre.parentElement && pre.parentElement.firstElementChild && pre.parentElement.firstElementChild.textContent || "").trim().toLowerCase();
    if (parentText === "code_exec") return true;
    const text = code.textContent || "";
    return PLAN_RE.test(text) && (text.includes("SEARCH") || text.includes(OPEN_DELIM) || /^(FETCH|RUN|DELETE|CREATE)\s+/m.test(text));
  }

  function parsePlanPreview(text) {
    const lines = (text || "").split("\n");
    const ops = [];
    let current = null;
    let inBlock = null;
    let blockLines = 0;

    function finishBlock() {
      if (!current || !inBlock) return;
      if (inBlock === "SEARCH") current.removed += blockLines;
      else if (inBlock === "REPLACE" || inBlock === "CREATE" || inBlock === "CONTENT") current.added += blockLines;
      inBlock = null;
      blockLines = 0;
    }

    for (let i = 0; i < lines.length; i++) {
      const raw = lines[i];
      const trimmed = raw.trim();

      if (inBlock) {
        if (trimmed === CLOSE_DELIM || trimmed === "END_OF_FILE") {
          finishBlock();
        } else {
          blockLines += 1;
        }
        continue;
      }

      if (trimmed === OPEN_DELIM) {
        if (current && current.cmd === "CREATE") {
          inBlock = "CREATE";
          blockLines = 0;
        }
        continue;
      }
      if (trimmed === "SEARCH " + OPEN_DELIM || trimmed === "SEARCH") {
        inBlock = "SEARCH";
        blockLines = 0;
        continue;
      }
      if (trimmed === "REPLACE " + OPEN_DELIM || trimmed === "REPLACE") {
        inBlock = "REPLACE";
        blockLines = 0;
        continue;
      }
      if (trimmed.startsWith("CONTENT " + OPEN_DELIM)) {
        inBlock = "CONTENT";
        blockLines = 0;
        continue;
      }

      const m = OP_LINE_RE.exec(trimmed);
      if (m) {
        if (current) ops.push(current);
        current = { cmd: m[1], target: m[2].trim(), added: 0, removed: 0 };
      }
    }

    if (inBlock) finishBlock();
    if (current) ops.push(current);
    return { ops: ops, openBlock: Boolean(inBlock) };
  }

  function badgeClass(cmd) {
    if (cmd === "CREATE" || cmd === "MKDIR" || cmd === "TOUCH") return "ce-op-create";
    if (cmd === "DELETE") return "ce-op-delete";
    if (cmd === "RUN") return "ce-op-run";
    if (cmd === "FETCH") return "ce-op-fetch";
    return "ce-op-edit";
  }

  function renderPreview(previewEl, text) {
    const parsed = parsePlanPreview(text);
    previewEl.textContent = "";

    if (!parsed.ops.length) {
      const empty = document.createElement("div");
      empty.className = "ce-bridge-empty";
      empty.textContent = "In attesa delle operazioni...";
      previewEl.appendChild(empty);
      return parsed;
    }

    parsed.ops.forEach((op, i) => {
      const row = document.createElement("div");
      row.className = "ce-bridge-op";

      const idx = document.createElement("span");
      idx.className = "ce-bridge-idx";
      idx.textContent = String(i + 1);

      const badge = document.createElement("span");
      badge.className = "ce-bridge-badge " + badgeClass(op.cmd);
      badge.textContent = op.cmd;

      const target = document.createElement("span");
      target.className = "ce-bridge-target";
      target.textContent = op.target;
      target.title = op.target;

      const stats = document.createElement("span");
      stats.className = "ce-bridge-stats";
      if (op.added > 0) {
        const addEl = document.createElement("span");
        addEl.className = "ce-stat-add";
        addEl.textContent = "+" + op.added;
        stats.appendChild(addEl);
      }
      if (op.removed > 0) {
        const delEl = document.createElement("span");
        delEl.className = "ce-stat-del";
        delEl.textContent = "−" + op.removed;
        stats.appendChild(delEl);
      }

      row.append(idx, badge, target, stats);
      previewEl.appendChild(row);
    });

    return parsed;
  }

  function sendToGemini(text) {
    if (!text || !text.trim()) return false;
    const editor =
      document.querySelector("rich-textarea div[contenteditable='true']") ||
      document.querySelector("div.ql-editor[contenteditable='true']") ||
      document.querySelector("div[contenteditable='true'][role='textbox']");
    if (!editor) return false;

    editor.focus();
    try {
      document.execCommand("selectAll", false, null);
      document.execCommand("insertText", false, text);
    } catch (_) {
      editor.textContent = text;
      editor.dispatchEvent(new InputEvent("input", { bubbles: true }));
    }

    setTimeout(() => {
      const sendBtn =
        document.querySelector("button.send-button") ||
        document.querySelector("button[aria-label*='Invia' i]") ||
        document.querySelector("button[aria-label*='Send' i]") ||
        document.querySelector("button[mattooltip*='Invia' i]") ||
        document.querySelector("button[mattooltip*='Send' i]");
      if (sendBtn && !sendBtn.disabled) sendBtn.click();
    }, 150);
    return true;
  }

  function formatOutputForGemini(mode, isOk, rawOutput, fetchedContext) {
    if (fetchedContext && fetchedContext.trim()) {
      return fetchedContext.trim();
    }
    const clean = stripAnsi(rawOutput).trim();
    const header = "code-exec (" + mode + "): " + (isOk ? "OK" : "ERROR");
    if (!clean) return header;
    return header + "\n\n```\n" + clean + "\n```";
  }

  async function runPlan(planText, mode, logEl, statusEl, sendBtn, copyBtn, buttons) {
    await loadSettings();
    const base = "http://127.0.0.1:" + (settings.port || 8765);
    logEl.textContent = "";
    logEl.classList.add("open");
    copyBtn.style.display = "none";
    copyBtn.dataset.payload = "";
    sendBtn.style.display = "none";
    sendBtn.dataset.payload = "";
    statusEl.textContent = "running...";
    statusEl.className = "ce-bridge-status-stream";
    buttons.forEach((b) => (b.disabled = true));

    let fetchedContext = "";

    try {
      const resp = await fetch(base + "/plan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ plan: planText, mode: mode }),
      });
      const init = await resp.json();
      if (!resp.ok) throw new Error(init.error || "HTTP " + resp.status);

      const evResp = await fetch(base + "/events/" + init.job_id);
      if (!evResp.ok || !evResp.body) throw new Error("Stream HTTP " + evResp.status);

      const reader = evResp.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const frames = buf.split("\n\n");
        buf = frames.pop() || "";
        for (const frame of frames) {
          let event = "message";
          let dataLine = "";
          for (const line of frame.split("\n")) {
            if (line.startsWith("event:")) event = line.slice(6).trim();
            else if (line.startsWith("data:")) dataLine += line.slice(5).trim();
          }
          if (!dataLine) continue;
          const payload = JSON.parse(dataLine);
          if (event === "preflight") {
            logEl.textContent += "[preflight] " + payload.operations.length + " op(s)\n";
            if (payload.diff) logEl.textContent += stripAnsi(payload.diff) + "\n";
          } else if (event === "log") {
            logEl.textContent += stripAnsi(payload.text);
          } else if (event === "done") {
            statusEl.textContent = "OK";
            statusEl.className = "ce-bridge-status-ok";
            if (payload.message) logEl.textContent += "\n" + stripAnsi(payload.message) + "\n";
            if (payload.fetched_context) {
              fetchedContext = payload.fetched_context;
              copyBtn.dataset.payload = fetchedContext;
              copyBtn.style.display = "inline-block";
            }
            const toSend = formatOutputForGemini(mode, true, logEl.textContent, fetchedContext);
            sendBtn.dataset.payload = toSend;
            sendBtn.style.display = "inline-block";
            if (settings.autoSend && mode !== "dry_run") {
              const sent = sendToGemini(toSend);
              if (sent) {
                sendBtn.textContent = "Inviato!";
                setTimeout(() => (sendBtn.textContent = "Invia a Gemini"), 1500);
              }
            }
          } else if (event === "error") {
            statusEl.textContent = "error";
            statusEl.className = "ce-bridge-status-err";
            logEl.textContent += "\n[error] " + stripAnsi(payload.message) + "\n";
            const toSend = formatOutputForGemini(mode, false, logEl.textContent, "");
            sendBtn.dataset.payload = toSend;
            sendBtn.style.display = "inline-block";
          }
          logEl.scrollTop = logEl.scrollHeight;
        }
      }
    } catch (err) {
      statusEl.textContent = "error";
      statusEl.className = "ce-bridge-status-err";
      logEl.textContent += "\n" + err.message + "\n";
      sendBtn.dataset.payload = formatOutputForGemini(mode, false, logEl.textContent, "");
      sendBtn.style.display = "inline-block";
    } finally {
      buttons.forEach((b) => (b.disabled = false));
    }
  }

  function mountToolbar(pre) {
    if (pre.hasAttribute(MOUNTED_ATTR)) {
      if (typeof pre._ceUpdate === "function") pre._ceUpdate();
      return;
    }
    if (!isCodeExecBlock(pre)) return;
    pre.setAttribute(MOUNTED_ATTR, "1");
    pre.classList.add("ce-bridge-hidden-pre");

    const code = pre.querySelector("code");
    const getPlan = () => (code && code.textContent) || "";

    const wrap = document.createElement("div");
    wrap.className = "ce-bridge-wrap";

    const bar = document.createElement("div");
    bar.className = "ce-bridge-bar";

    const label = document.createElement("span");
    label.className = "ce-bridge-label";
    const dot = document.createElement("span");
    dot.className = "ce-bridge-dot";
    const labelText = document.createElement("span");
    labelText.textContent = "code-exec";
    label.append(dot, labelText);

    const status = document.createElement("span");

    const toggleCodeBtn = document.createElement("button");
    toggleCodeBtn.className = "ce-bridge-btn";
    toggleCodeBtn.textContent = "Codice";

    const dryBtn = document.createElement("button");
    dryBtn.className = "ce-bridge-btn";
    dryBtn.textContent = "Dry run";

    const applyBtn = document.createElement("button");
    applyBtn.className = "ce-bridge-btn ce-bridge-btn-apply";
    applyBtn.textContent = "Applica";

    const undoBtn = document.createElement("button");
    undoBtn.className = "ce-bridge-btn";
    undoBtn.textContent = "Undo";

    const sendBtn = document.createElement("button");
    sendBtn.className = "ce-bridge-btn ce-bridge-btn-apply";
    sendBtn.textContent = "Invia a Gemini";
    sendBtn.style.display = "none";

    const copyBtn = document.createElement("button");
    copyBtn.className = "ce-bridge-btn";
    copyBtn.textContent = "Copia FETCH";
    copyBtn.style.display = "none";

    const progress = document.createElement("div");
    progress.className = "ce-bridge-progress";
    const progressBar = document.createElement("div");
    progressBar.className = "ce-bridge-progress-bar";
    progress.appendChild(progressBar);

    const previewEl = document.createElement("div");
    previewEl.className = "ce-bridge-preview";

    const logEl = document.createElement("pre");
    logEl.className = "ce-bridge-log";

    let lastLen = -1;
    let streamTimer = null;

    pre._ceUpdate = () => {
      const txt = getPlan();
      if (txt.length === lastLen) return;
      lastLen = txt.length;
      const parsed = renderPreview(previewEl, txt);
      wrap.classList.add("is-streaming");
      if (!status.textContent || status.className === "ce-bridge-status-stream") {
        status.textContent = "Scrittura…";
        status.className = "ce-bridge-status-stream";
      }
      if (streamTimer) clearTimeout(streamTimer);
      streamTimer = setTimeout(() => {
        if (!parsed.openBlock) {
          wrap.classList.remove("is-streaming");
          if (status.textContent === "Scrittura…") {
            status.textContent = parsed.ops.length + " op(s)";
            status.className = "";
          }
        }
      }, 900);
    };

    toggleCodeBtn.addEventListener("click", () => {
      const hidden = pre.classList.toggle("ce-bridge-hidden-pre");
      toggleCodeBtn.textContent = hidden ? "Codice" : "Nascondi";
    });

    const actionBtns = [dryBtn, applyBtn, undoBtn];
    dryBtn.addEventListener("click", () => runPlan(getPlan(), "dry_run", logEl, status, sendBtn, copyBtn, actionBtns));
    applyBtn.addEventListener("click", () => runPlan(getPlan(), "apply", logEl, status, sendBtn, copyBtn, actionBtns));
    undoBtn.addEventListener("click", () => runPlan("", "undo", logEl, status, sendBtn, copyBtn, actionBtns));
    sendBtn.addEventListener("click", () => {
      const ok = sendToGemini(sendBtn.dataset.payload || "");
      sendBtn.textContent = ok ? "Inviato!" : "Composer non trovato";
      setTimeout(() => (sendBtn.textContent = "Invia a Gemini"), 1500);
    });
    copyBtn.addEventListener("click", async () => {
      await navigator.clipboard.writeText(copyBtn.dataset.payload || "");
      copyBtn.textContent = "Copiato!";
      setTimeout(() => (copyBtn.textContent = "Copia FETCH"), 1200);
    });

    bar.append(label, status, toggleCodeBtn, dryBtn, applyBtn, undoBtn, sendBtn, copyBtn);
    wrap.append(bar, progress, previewEl, logEl);
    if (pre.parentElement) pre.parentElement.insertBefore(wrap, pre);
    pre._ceUpdate();
  }

  function scan() {
    if (!settings.enabled) return;
    document.querySelectorAll("pre").forEach(mountToolbar);
  }

  loadSettings().then(() => {
    scan();
    const obs = new MutationObserver(() => scan());
    obs.observe(document.body, { childList: true, subtree: true, characterData: true });
  });

  chrome.storage.onChanged.addListener(() => {
    loadSettings().then(scan);
  });
})();
