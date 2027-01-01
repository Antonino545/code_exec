(() => {
  const { askBackground, createIcon, createIconButton, createLogo, textElement } = globalThis.CodeExecUi;
  const { renderPreview } = globalThis.CodeExecPlanView;
  const { askUser, createAskItem, formatWhen, renderCommit, renderRun } = globalThis.CodeExecRunView;
  const MOUNTED_ATTR = "data-ce-bridge-mounted";
  const OPEN_DELIM = "\x3c\x3c\x3c";
  const PLAN_RE = /^(CREATE|EDIT|EDIT_RANGE|REPLACE_SYMBOL|REPLACE_ALL|INSERT_BEFORE|INSERT_AFTER|APPEND|PREPEND|DELETE|MKDIR|MOVE|COPY|RENAME|PATCH|TOUCH|CHMOD|FETCH|RUN|SSH|COMMIT)\s+/m;
  const ANSI_RE = /\x1b\[[0-9;]*[A-Za-z]/g;
  const MAX_FETCH_CLIPBOARD_BYTES = 75 * 1024;
  const MAX_FETCH_CLIPBOARD_CHARS = 18000;

  let settings = { enabled: true, autoSend: false, mascot: true, port: 8765 };
  let projectStatus = { root: "", roots: [], error: "", checking: true };
  let projectStatusRequestId = 0;
  let savedRuns = [];
  let chatFolders = {};
  const SERVER_POLL_MS = 5000;

  function stripAnsi(str) {
    return (str || "").replace(ANSI_RE, "");
  }

  function formatOperationCount(count) {
    return count === 1 ? "1 operation" : count + " operations";
  }

  function isLargeFetch(text) {
    return text.length > MAX_FETCH_CLIPBOARD_CHARS ||
      new TextEncoder().encode(text).byteLength > MAX_FETCH_CLIPBOARD_BYTES;
  }

  function loadSettings() {
    return new Promise((resolve) => {
      if (typeof chrome === "undefined" || !chrome.runtime || !chrome.runtime.id) {
        resolve(settings);
        return;
      }
      try {
        chrome.storage.local.get({ enabled: true, autoSend: false, mascot: true, port: 8765, token: "" }, (data) => {
          settings = data;
          resolve(data);
        });
      } catch (_) {
        resolve(settings);
      }
    });
  }

  function authHeaders(extra = {}) {
    return { ...extra, Authorization: "Bearer " + (settings.token || "") };
  }

  // The connected folder is in the bar at the top; a plan only says when there is no server.
  function updateProjectIndicators() {
    refreshServerBar();
    refreshFolderChip();
    refreshMascot();
    document.querySelectorAll(".ce-bridge-project").forEach((indicator) => {
      const offline = !projectStatus.root && !projectStatus.checking;
      indicator.hidden = !offline;
      const noProject = projectStatus.error.startsWith("No project selected");
      indicator.textContent = offline ? (noProject ? "No project selected" : "Server not connected") : "";
      indicator.title = !offline ? "" : noProject ? projectStatus.error : "Run code-exec serve in your project. " + projectStatus.error;
    });
  }

  async function refreshProjectStatus() {
    const requestId = ++projectStatusRequestId;
    const previous = projectStatus;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 4000);
    try {
      const response = await fetch("http://127.0.0.1:" + (settings.port || 8765) + "/health", {
        signal: controller.signal,
        headers: authHeaders(),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "HTTP " + response.status);
      if (data && data.root === "") {
        throw new Error("No project selected. Click Select Project in the extension popup.");
      }
      if (!data || typeof data.root !== "string" || !data.root.trim()) {
        throw new Error("The server did not report a project folder.");
      }
      if (requestId !== projectStatusRequestId) return;
      const roots = Array.isArray(data.roots) && data.roots.length ? data.roots : [data.root];
      projectStatus = { root: data.root, roots, error: "", checking: false };
    } catch (error) {
      if (requestId !== projectStatusRequestId) return;
      projectStatus = {
        root: "",
        roots: [],
        error: error instanceof Error ? error.message : String(error),
        checking: false,
      };
    } finally {
      clearTimeout(timeout);
      const changed = previous.root !== projectStatus.root ||
        previous.roots.join("\n") !== projectStatus.roots.join("\n") ||
        previous.error !== projectStatus.error ||
        previous.checking !== projectStatus.checking;
      if (requestId === projectStatusRequestId && changed) updateProjectIndicators();
    }
  }

  function isCodeExecBlock(pre) {
    const code = pre.querySelector("code");
    if (!code) return false;
    const cls = (pre.className + " " + code.className).toLowerCase();
    if (cls.includes("code_exec")) return true;
    const parentText = (pre.parentElement && pre.parentElement.firstElementChild && pre.parentElement.firstElementChild.textContent || "").trim().toLowerCase();
    if (parentText === "code_exec") return true;
    const text = code.textContent || "";
    // A plan can be only a commit. "type: message" tells it from SQL's COMMIT.
    if (/^\s*COMMIT\s+\w+(\([^)\n]*\))?!?:\s*\S/.test(text)) return true;
    return PLAN_RE.test(text) && (text.includes("SEARCH") || text.includes(OPEN_DELIM) || /^(FETCH|RUN|SSH|DELETE|CREATE)\s+/m.test(text));
  }

  // Gemini's whole code block, "Code snippet" header included: our widget takes its place.
  function findCodeBlockHost(pre) {
    const block = pre.closest("code-block");
    if (block) return block;
    let ancestor = pre.parentElement;
    for (let depth = 0; ancestor && depth < 8; depth += 1, ancestor = ancestor.parentElement) {
      if (ancestor.querySelectorAll("pre").length > 1) break;
      const hasTitle = Array.from(ancestor.querySelectorAll("*")).some((element) =>
        element.children.length === 0 &&
        /^(code snippet|frammento di codice|snippet di codice)$/i.test((element.textContent || "").trim())
      );
      if (hasTitle) return ancestor;
    }
    return pre;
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

  async function sendOutputToGemini(text, sendBtn, statusEl) {
    if (sendBtn.dataset.busy === "true") return;
    sendBtn.dataset.busy = "true";
    sendBtn.disabled = true;
    sendBtn.textContent = "Sending…";
    try {
      const result = sendBtn.dataset.fileAttachment === "true"
        ? await globalThis.CodeExecGemini.sendFileToGemini("FETCHED_CONTEXT.md", sendBtn._filePayload)
        : await globalThis.CodeExecGemini.sendToGemini(text);
      if (result.sent) {
        sendBtn.textContent = result.attached ? "File sent" : "Sent";
        statusEl.textContent = result.message;
        statusEl.className = "ce-bridge-status ce-bridge-status-ok";
      } else {
        sendBtn.textContent = result.inserted || result.attached ? "Retry send" : "Send to Gemini";
        statusEl.textContent = result.message;
        statusEl.className = "ce-bridge-status ce-bridge-status-err";
      }
    } catch (error) {
      sendBtn.textContent = "Retry send";
      statusEl.textContent = "Send failed: " + error.message;
      statusEl.className = "ce-bridge-status ce-bridge-status-err";
    } finally {
      sendBtn.dataset.busy = "false";
      sendBtn.disabled = false;
      setTimeout(() => {
        if (!sendBtn.isConnected) return;
        sendBtn.textContent = sendBtn.dataset.fileAttachment === "true" ? "Send attachment" : "Send to Gemini";
      }, 1800);
    }
  }

  async function copyToClipboard(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try {
        await navigator.clipboard.writeText(text);
        return;
      } catch (_) {
        // Try the user-initiated document copy fallback below.
      }
    }

    const field = document.createElement("textarea");
    field.value = text;
    field.setAttribute("readonly", "");
    field.style.position = "fixed";
    field.style.opacity = "0";
    document.body.appendChild(field);
    field.select();
    let copied = false;
    try {
      copied = document.execCommand("copy");
    } finally {
      field.remove();
    }
    if (!copied) throw new Error("The browser denied clipboard access.");
  }

  function findStaleRangeFix(planText, errorText) {
    if (!planText || !errorText) return null;
    const stale = /ERR\|STALE_RANGE\|([^|\n]+)\|current lines (\d+)-(\d+) differ from EXPECT/.exec(errorText);
    const hint = /The EXPECT lines are unchanged but now at (\d+)-(\d+): use EDIT_RANGE (\S+) (\d+)-(\d+)/.exec(errorText);
    if (!stale || !hint || stale[1] !== hint[3]) return null;
    const path = stale[1];
    const oldRange = stale[2] + "-" + stale[3];
    const newRange = hint[1] + "-" + hint[2];
    const escapedPath = path.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const lineRe = new RegExp("^(EDIT_RANGE\\s+" + escapedPath + "\\s+)" + stale[2] + "-" + stale[3] + "(?=\\s|$)", "gm");
    const matches = planText.match(lineRe);
    if (!matches || matches.length !== 1) return null;
    return {
      path,
      oldRange,
      newRange,
      fixedPlan: planText.replace(lineRe, "$1" + newRange),
    };
  }

  // `plan` is { key, title }: where to remember the result. `askEl` and `commitEl` are its boxes.
  async function runPlan(planText, mode, logEl, statusEl, sendBtn, copyBtn, stopBtn, retryBtn, buttons, plan, askEl, commitEl, targetRoot) {
    await loadSettings();
    const base = "http://127.0.0.1:" + (settings.port || 8765);
    void refreshProjectStatus();
    const run = { items: [], diff: "", message: "", error: "", active: true };
    let command = null; // The command that is running now.
    let jobId = "";
    let stopRequested = false;
    const startedAt = Date.now();
    // Saved at the start too: if the page closes meanwhile, the chat still says it was started.
    const remember = (state, payload = "") => {
      const { items, diff, message, error } = run;
      globalThis.CodeExecHistory.saveRun({
        id: plan.key + "@" + startedAt, key: plan.key, title: plan.title, at: startedAt, mode, state,
        root: targetRoot, path: window.location.pathname, items, diff, message, error, payload,
        commit: run.commit || null,
      }).catch((error) => {
        if (!/Extension context invalidated/i.test(String(error))) {
          console.warn("code-exec: could not save this run.", error);
        }
      });
    };
    let rawOutput = ""; // The complete text, for Copy and Send.
    let renderTimer = null;
    const drawRun = () => {
      clearTimeout(renderTimer);
      renderTimer = null;
      renderRun(logEl, run);
    };
    logEl.textContent = "";
    logEl.classList.add("open");
    renderCommit(commitEl, null);
    copyBtn.hidden = true;
    copyBtn.dataset.payload = "";
    sendBtn.hidden = true;
    sendBtn.dataset.payload = "";
    sendBtn.dataset.fileAttachment = "false";
    sendBtn._filePayload = "";
    if (retryBtn) {
      retryBtn.hidden = true;
      retryBtn._fixedPlan = "";
    }
    statusEl.textContent = "Running…";
    statusEl.className = "ce-bridge-status ce-bridge-status-stream";
    buttons.forEach((b) => (b.disabled = true));
    if (stopBtn) {
      stopBtn.hidden = false;
      stopBtn.disabled = false;
      stopBtn.textContent = "Stop";
      stopBtn._ceJobId = "";
      stopBtn._ceOnStop = () => {
        stopRequested = true;
        statusEl.textContent = "Stopping…";
      };
    }
    remember("started");

    let fetchedContext = "";

    try {
      const body = { plan: planText, mode: mode };
      if (targetRoot) body.root = targetRoot;
      const resp = await fetch(base + "/plan", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify(body),
      });
      const init = await resp.json();
      if (!resp.ok) throw new Error(init.error || "HTTP " + resp.status);

      jobId = init.job_id;
      run.jobId = jobId;
      if (stopBtn) stopBtn._ceJobId = jobId;
      const evResp = await fetch(base + "/events/" + init.job_id, { headers: authHeaders() });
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
            run.diff = stripAnsi(payload.diff);
            rawOutput += "[preflight] " + formatOperationCount(payload.operations.length) + "\n";
            if (run.diff) rawOutput += run.diff + "\n";
            drawRun();
          } else if (event === "log") {
            const text = stripAnsi(payload.text);
            rawOutput += text;
            // Outside a command this is the terminal version of the events below.
            if (command) {
              command.output += text;
              if (!renderTimer) renderTimer = setTimeout(drawRun, 100);
            }
          } else if (event === "step") {
            run.items.push({ type: "step", text: stripAnsi(payload.text) });
            drawRun();
          } else if (event === "approval") {
            statusEl.textContent = "Waiting for you";
            const count = payload.asks.length;
            const hasElevatedSsh = Boolean(payload.has_elevated_ssh);
            void askUser(askEl, count === 1 ? "Allow this?" : "Allow these " + count + " actions?", payload.asks.map(createAskItem), [
              { value: "once", label: "Yes, run it", primary: true },
              ...(payload.can_remember
                ? [{ value: "always", label: "Yes, don't ask again", hint: "Remembers this exact command for this project." }] : []),
              { value: "no", label: "No" },
            ], { hasElevatedSsh }).then(async (answer) => {
              statusEl.textContent = "Running…";
              try {
                await askBackground({ type: "CODE_EXEC_ANSWER", jobId, answer });
              } catch (error) {
                run.message = error.message;
                drawRun();
              }
            });
          } else if (event === "command") {
            command = { type: "command", command: payload.command, output: "", ended: false, exitCode: null };
            run.items.push(command);
            drawRun();
          } else if (event === "command_end") {
            if (command) Object.assign(command, { ended: true, exitCode: payload.exit_code });
            command = null;
            drawRun();
          } else if (event === "done") {
            statusEl.textContent = "Complete";
            statusEl.className = "ce-bridge-status ce-bridge-status-ok";
            run.active = false;
            run.message = stripAnsi(payload.message);
            if (run.message) rawOutput += "\n" + run.message + "\n";
            if (mode === "apply" && !run.items.length) {
              run.message = "Done. Restart code-exec serve to see the details here.";
            }
            drawRun();
            mascotReact("party");
            if (payload.fetched_context) {
              fetchedContext = payload.fetched_context;
            }
            const largeFetch = isLargeFetch(fetchedContext);
            const toSend = largeFetch
              ? ""
              : formatOutputForGemini(mode, true, rawOutput, fetchedContext);
            sendBtn.dataset.payload = toSend;
            sendBtn.dataset.fileAttachment = String(largeFetch);
            sendBtn._filePayload = largeFetch ? fetchedContext : "";
            copyBtn.dataset.payload = toSend;
            sendBtn.textContent = largeFetch ? "Send attachment" : "Send to Gemini";
            copyBtn.hidden = largeFetch;
            sendBtn.hidden = false;
            if (!largeFetch) copyBtn.hidden = false;
            if (largeFetch) {
              statusEl.textContent = "Large FETCH · ready to attach";
            }
            if (payload.commit) run.commit = { ...payload.commit, jobId, done: false };
            const saveResult = () => remember("ok", fetchedContext ? "" : toSend);
            renderCommit(commitEl, run.commit, saveResult);
            saveResult();
            if (settings.autoSend && mode !== "dry_run") {
              await sendOutputToGemini(toSend, sendBtn, statusEl);
            }
          } else if (event === "error" && payload.declined) {
            statusEl.textContent = "Not run";
            statusEl.className = "ce-bridge-status";
            run.active = false;
            run.diff = "";
            run.message = payload.message;
            drawRun();
            remember("declined");
          } else if (event === "error" && (payload.stopped || stopRequested)) {
            statusEl.textContent = "Stopped";
            statusEl.className = "ce-bridge-status";
            run.active = false;
            run.message = stripAnsi(payload.message) || "Stopped.";
            drawRun();
            remember("error", "");
          } else if (event === "error") {
            statusEl.textContent = "Error";
            statusEl.className = "ce-bridge-status ce-bridge-status-err";
            run.active = false;
            run.error = stripAnsi(payload.message);
            rawOutput += "\n[error] " + run.error + "\n";
            drawRun();
            mascotReact("oops");
            const fix = mode === "apply" ? findStaleRangeFix(planText, run.error) : null;
            if (retryBtn && fix) {
              retryBtn._fixedPlan = fix.fixedPlan;
              retryBtn.textContent = "Retry at " + fix.newRange;
              retryBtn.title = "Replace EDIT_RANGE " + fix.path + " " + fix.oldRange + " with " + fix.newRange + " and apply again";
              retryBtn.hidden = false;
            }
            const toSend = formatOutputForGemini(mode, false, rawOutput, "");
            sendBtn.dataset.payload = toSend;
            copyBtn.dataset.payload = toSend;
            sendBtn.hidden = false;
            copyBtn.hidden = false;
            remember("error", toSend);
          }
        }
      }
    } catch (err) {
      if (stopRequested) {
        statusEl.textContent = "Stopped";
        statusEl.className = "ce-bridge-status";
        run.active = false;
        run.message = "Stopped.";
        drawRun();
        remember("error", "");
      } else {
        statusEl.textContent = "Error";
        statusEl.className = "ce-bridge-status ce-bridge-status-err";
        run.active = false;
        run.error = err.message;
        rawOutput += "\n" + err.message + "\n";
        drawRun();
        mascotReact("oops");
        const toSend = formatOutputForGemini(mode, false, rawOutput, "");
        sendBtn.dataset.payload = toSend;
        copyBtn.dataset.payload = toSend;
        sendBtn.hidden = false;
        copyBtn.hidden = false;
        remember("error", toSend);
      }
    } finally {
      askEl.replaceChildren(); // The question is over, also when nobody answered.
      askEl.hidden = true;
      if (stopBtn) {
        stopBtn.hidden = true;
        stopBtn.disabled = true;
        stopBtn._ceJobId = "";
        stopBtn._ceOnStop = null;
      }
      buttons.forEach((b) => (b.disabled = false));
      void refreshProjectStatus();
    }
  }

  function unmountToolbar(pre) {
    if (pre._ceWrap) pre._ceWrap.remove();
    if (pre._ceHost) pre._ceHost.classList.remove("ce-bridge-hidden-pre");
    pre.removeAttribute(MOUNTED_ATTR);
    delete pre._ceWrap;
    delete pre._ceHost;
    delete pre._ceUpdate;
  }

  function mountToolbar(pre) {
    if (pre.hasAttribute(MOUNTED_ATTR)) {
      const { _ceWrap: mountedWrap, _ceHost: mountedHost } = pre;
      // Gemini reuses code blocks when switching chats and drops the nodes we added.
      if (mountedWrap && mountedWrap.nextElementSibling !== mountedHost) mountedHost.before(mountedWrap);
      if (typeof pre._ceUpdate === "function") pre._ceUpdate();
      return;
    }
    if (!isCodeExecBlock(pre)) return;
    const host = findCodeBlockHost(pre);
    pre.setAttribute(MOUNTED_ATTR, "1");
    host.classList.add("ce-bridge-hidden-pre");

    const code = pre.querySelector("code");
    const getPlan = () => (code && code.textContent) || "";

    const wrap = document.createElement("div");
    wrap.className = "ce-bridge-wrap";

    const bar = document.createElement("div");
    bar.className = "ce-bridge-bar";

    const label = document.createElement("span");
    label.className = "ce-bridge-label";
    const labelText = document.createElement("span");
    labelText.textContent = "code-exec";
    label.append(createLogo(), labelText);

    const status = document.createElement("span");
    status.className = "ce-bridge-status";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");

    const project = document.createElement("span");
    project.className = "ce-bridge-project";
    project.setAttribute("role", "status");
    project.setAttribute("aria-live", "polite");

    const toggleCodeBtn = createIconButton("code", "Show code");
    toggleCodeBtn.setAttribute("aria-expanded", "false");

    const applyBtn = document.createElement("button");
    applyBtn.className = "ce-bridge-btn ce-bridge-btn-apply";
    applyBtn.textContent = "Apply";
    applyBtn.type = "button";
    applyBtn.hidden = true;

    const stopBtn = document.createElement("button");
    stopBtn.className = "ce-bridge-btn";
    stopBtn.textContent = "Stop";
    stopBtn.type = "button";
    stopBtn.hidden = true;
    stopBtn.disabled = true;

    const undoBtn = createIconButton("undo", "Undo last run");

    const sendBtn = document.createElement("button");
    sendBtn.className = "ce-bridge-btn ce-bridge-btn-apply";
    sendBtn.textContent = "Send to Gemini";
    sendBtn.type = "button";
    sendBtn.hidden = true;

    const retryBtn = document.createElement("button");
    retryBtn.className = "ce-bridge-btn ce-bridge-btn-apply";
    retryBtn.textContent = "Retry";
    retryBtn.type = "button";
    retryBtn.hidden = true;

    const copyBtn = document.createElement("button");
    copyBtn.className = "ce-bridge-btn";
    copyBtn.textContent = "Copy for Gemini";
    copyBtn.type = "button";
    copyBtn.hidden = true;

    const actions = document.createElement("div");
    actions.className = "ce-bridge-actions";

    const footer = document.createElement("div");
    footer.className = "ce-bridge-footer";

    const askEl = document.createElement("div");
    askEl.className = "ce-ask";
    askEl.setAttribute("role", "group");
    askEl.setAttribute("aria-label", "Confirmation");
    askEl.hidden = true;

    const commitEl = document.createElement("div");
    commitEl.className = "ce-commit";
    commitEl.hidden = true;

    const previewEl = document.createElement("div");
    previewEl.className = "ce-bridge-preview";

    // Not a live region: it is redrawn while the command runs. The status text announces the result.
    const logEl = document.createElement("div");
    logEl.className = "ce-bridge-log";

    let lastText = null;
    let streamTimer = null;

    pre._ceUpdate = () => {
      const txt = getPlan();
      if (txt === lastText) return;
      // A different plan in a reused block starts from scratch, without the old output.
      if (lastText && !applyBtn.disabled && !txt.startsWith(lastText.trimEnd().slice(0, 80))) {
        unmountToolbar(pre);
        mountToolbar(pre);
        return;
      }
      lastText = txt;
      const parsed = renderPreview(previewEl, txt);
      const stillWriting = Boolean(parsed.openBlock);
      applyBtn.hidden = stillWriting || wrap.classList.contains("is-streaming");
      wrap.classList.add("is-streaming");
      if (!status.textContent || status.className.includes("ce-bridge-status-stream")) {
        status.textContent = "Generating…";
        status.className = "ce-bridge-status ce-bridge-status-stream";
      }
      if (streamTimer) clearTimeout(streamTimer);
      streamTimer = setTimeout(() => {
        const latest = globalThis.CodeExecPlan.parsePlanPreview(getPlan());
        if (!latest.openBlock) {
          wrap.classList.remove("is-streaming");
          applyBtn.hidden = false;
          if (status.textContent === "Generating…") {
            status.textContent = formatOperationCount(latest.ops.length);
            status.className = "ce-bridge-status";
          }
          restoreRun();
        }
      }, 900);
    };

    const planInfo = () => {
      const { ops } = globalThis.CodeExecPlan.parsePlanPreview(getPlan());
      const first = ops[0] ? ops[0].cmd + " " + ops[0].target : "Plan";
      return {
        key: globalThis.CodeExecHistory.planKey(window.location.pathname, getPlan()),
        title: first + (ops.length > 1 ? " + " + (ops.length - 1) + " more" : ""),
      };
    };

    const run = (planText, mode, root) => {
      void runPlan(planText, mode, logEl, status, sendBtn, copyBtn, stopBtn, retryBtn, actionBtns, planInfo(), askEl, commitEl, root);
    };

    // Calls `next` with this chat's project, asking first when it is not known.
    const withChatFolder = async (next) => {
      if (!askEl.hidden) return;
      const locked = [applyBtn, undoBtn, retryBtn].filter((button) => !button.disabled);
      locked.forEach((button) => (button.disabled = true));
      const root = await chooseChatFolder(askEl);
      locked.forEach((button) => (button.disabled = false));
      if (root !== null) await next(root);
    };

    const execute = (planText, mode) => void withChatFolder((root) => run(planText, mode, root));

    // Shows what was already done with this plan, for example after reloading the page.
    const restoreRun = () => {
      if (applyBtn.disabled || logEl.classList.contains("open")) return;
      const { key } = planInfo();
      const record = savedRuns.find((entry) => entry.key === key);
      if (!record) return;
      const verb = record.state === "started" ? "Started, result unknown"
        : record.state === "declined" ? "Not run"
        : record.state === "error" ? "Failed" : record.mode === "undo" ? "Undone" : "Done";
      status.textContent = verb + " · " + formatWhen(record.at);
      status.title = record.root;
      status.className = "ce-bridge-status" + ({ ok: " ce-bridge-status-ok", error: " ce-bridge-status-err" }[record.state] || "");
      logEl.classList.add("open");
      renderRun(logEl, { ...record, active: false });
      renderCommit(commitEl, record.commit ? { ...record.commit } : null, () => {
        const saved = { ...record, commit: { ...record.commit, done: true, message: commitEl.textContent.replace("✓ Committed · ", "") } };
        globalThis.CodeExecHistory.saveRun(saved).catch((error) => console.warn("code-exec: could not save this commit.", error));
      });
      sendBtn.dataset.payload = record.payload;
      copyBtn.dataset.payload = record.payload;
      sendBtn.hidden = !record.payload;
      copyBtn.hidden = !record.payload;
      const fix = record.state === "error" ? findStaleRangeFix(getPlan(), record.error) : null;
      if (fix) {
        retryBtn._fixedPlan = fix.fixedPlan;
        retryBtn.textContent = "Retry at " + fix.newRange;
        retryBtn.title = "Replace EDIT_RANGE " + fix.path + " " + fix.oldRange + " with " + fix.newRange + " and apply again";
        retryBtn.hidden = false;
      }
    };

    toggleCodeBtn.addEventListener("click", () => {
      const hidden = host.classList.toggle("ce-bridge-hidden-pre");
      toggleCodeBtn.title = hidden ? "Show code" : "Hide code";
      toggleCodeBtn.setAttribute("aria-label", toggleCodeBtn.title);
      toggleCodeBtn.setAttribute("aria-expanded", String(!hidden));
    });

    const actionBtns = [applyBtn, undoBtn];
    stopBtn.addEventListener("click", async (event) => {
      if (!event.isTrusted || stopBtn.disabled || !stopBtn._ceJobId) return;
      stopBtn.disabled = true;
      stopBtn.textContent = "Stopping…";
      if (typeof stopBtn._ceOnStop === "function") stopBtn._ceOnStop();
      try {
        await askBackground({ type: "CODE_EXEC_STOP", jobId: stopBtn._ceJobId });
      } catch (error) {
        status.textContent = "Stop failed: " + error.message;
        status.className = "ce-bridge-status ce-bridge-status-err";
      }
    });
    applyBtn.addEventListener("click", () => execute(getPlan(), "apply"));
    undoBtn.addEventListener("click", () => void withChatFolder(async (root) => {
      const folder = root ? " in " + folderName(root) : "";
      const answer = await askUser(askEl, "Undo the last applied plan" + folder + "?",
        [textElement("div", "ce-ask-why", "Restores its files. It cannot reverse what commands did.")],
        [{ value: "yes", label: "Yes, undo", primary: true }, { value: "no", label: "No" }]);
      if (answer === "yes") run("", "undo", root);
    }));
    retryBtn.addEventListener("click", () => {
      if (retryBtn._fixedPlan) execute(retryBtn._fixedPlan, "apply");
    });
    sendBtn.addEventListener("click", () => {
      void sendOutputToGemini(sendBtn.dataset.payload || "", sendBtn, status);
    });
    copyBtn.addEventListener("click", async () => {
      copyBtn.disabled = true;
      try {
        await copyToClipboard(copyBtn.dataset.payload || "");
        copyBtn.textContent = "Copied";
        status.textContent = "Output copied to clipboard.";
        status.className = "ce-bridge-status ce-bridge-status-ok";
      } catch (error) {
        copyBtn.textContent = "Retry copy";
        status.textContent = "Copy failed: " + error.message;
        status.className = "ce-bridge-status ce-bridge-status-err";
      } finally {
        copyBtn.disabled = false;
        setTimeout(() => {
          if (copyBtn.isConnected) copyBtn.textContent = "Copy for Gemini";
        }, 1400);
      }
    });

    actions.append(toggleCodeBtn, undoBtn, stopBtn, applyBtn);
    footer.append(retryBtn, sendBtn, copyBtn);
    bar.append(label, status, project, actions);
    wrap.append(bar, previewEl, askEl, logEl, commitEl, footer);
    // Gemini may have redrawn the <pre> inside a block that already has our widget.
    const previousWrap = host.previousElementSibling;
    if (previousWrap && previousWrap.classList.contains("ce-bridge-wrap")) previousWrap.remove();
    pre._ceWrap = wrap;
    pre._ceHost = host;
    host.before(wrap);
    updateProjectIndicators();
    pre._ceUpdate();
  }

  let serverBar = null;

  function flashButton(button, textEl, label, state, text, title) {
    clearTimeout(button._ceReset);
    button.dataset.state = state;
    textEl.textContent = text;
    button.title = title;
    button._ceReset = setTimeout(() => {
      button.dataset.state = "";
      textEl.textContent = label;
    }, state === "error" ? 5000 : 2500);
  }

  function createServerBar() {
    const bar = document.createElement("div");
    bar.className = "ce-server-bar";
    bar.setAttribute("role", "region");
    bar.setAttribute("aria-label", "code-exec server");

    const dot = document.createElement("span");
    dot.className = "ce-server-dot";
    dot.title = "Server connected";
    const folder = document.createElement("span");
    folder.className = "ce-server-folder";

    const contextLabel = "Add context";
    const contextBtn = document.createElement("button");
    contextBtn.className = "ce-server-btn";
    contextBtn.type = "button";
    const contextText = document.createElement("span");
    contextText.textContent = contextLabel;
    contextBtn.append(createIcon("attach"), contextText);
    contextBtn.title = "Read the project now, attach it and add @code-exec to the draft. Nothing is sent.";
    contextBtn.addEventListener("click", async () => {
      clearTimeout(contextBtn._ceReset);
      contextBtn.disabled = true;
      contextText.textContent = "Reading the project…";
      try {
        const root = projectStatus.root; // The one the bar shows.
        const bundle = await askBackground({ type: "CODE_EXEC_GET_PROJECT_CONTEXT", root });
        const result = globalThis.CodeExecGemini.attachProjectContext(
          bundle.filename || "PROJECT_CONTEXT.md",
          bundle.content,
        );
        if (!result.attached) throw new Error(result.message);
        draftFolder = { root, sent: false };
        refreshFolderChip();
        flashButton(contextBtn, contextText, contextLabel, "ready", "Context added", result.message);
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        flashButton(contextBtn, contextText, contextLabel, "error", message, message);
      } finally {
        contextBtn.disabled = false;
      }
    });

    const switchLabel = "Copy restart cmd";
    const switchBtn = document.createElement("button");
    switchBtn.className = "ce-server-btn";
    switchBtn.type = "button";
    const switchText = document.createElement("span");
    switchText.textContent = switchLabel;
    switchBtn.append(switchText);
    switchBtn.hidden = true;
    switchBtn.addEventListener("click", async () => {
      const cmd = switchBtn._ceCommand || "";
      if (!cmd) return;
      switchBtn.disabled = true;
      try {
        await copyToClipboard(cmd);
        flashButton(switchBtn, switchText, switchLabel, "ready", "Command copied", cmd);
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        flashButton(switchBtn, switchText, switchLabel, "error", "Copy failed", message);
      } finally {
        switchBtn.disabled = false;
      }
    });

    bar.append(createLogo(), folder, dot, contextBtn, switchBtn);
    bar._ceFolder = folder;
    bar._ceDot = dot;
    bar._ceContextBtn = contextBtn;
    bar._ceSwitchBtn = switchBtn;
    return bar;
  }

  // Show the top bar only on a new-chat route (/, /app, /gem/<id>, with optional /u/<n>/ prefix).
  function isEmptyChat() {
    return /^(\/u\/\d+)?\/(app|gem\/[^/]+)?\/?$/.test(window.location.pathname) &&
      !document.querySelector("user-query, model-response");
  }

  function restartServerCommand(root) {
    const escaped = root.replace(/(["\\\$`])/g, "\\$1");
    const port = settings.port && settings.port !== 8765 ? " --port " + settings.port : "";
    return 'cd "' + escaped + '" && code-exec serve' + port;
  }

  // The bar shows at the start of a chat while the local server answers, or on any chat when
  // the running server does not serve the chat's project.
  // Safe to call on every DOM mutation.
  function refreshServerBar() {
    const root = projectStatus.root;
    const chatRoot = currentChatFolder();
    const isServed = !chatRoot || projectStatus.roots.includes(chatRoot);
    const other = Boolean(root && chatRoot && !isServed);
    if (!settings.enabled || !root || (!isEmptyChat() && !other)) {
      if (serverBar) serverBar.remove();
      serverBar = null;
      return;
    }
    if (!serverBar) serverBar = createServerBar();
    serverBar.dataset.state = other ? "other" : "ok";
    const label = other
      ? folderName(root) + " ≠ " + folderName(chatRoot)
      : folderName(root);
    const title = other
      ? "Server is on " + root + ", but this chat uses " + chatRoot + "."
      : root;
    if (serverBar._ceFolder.textContent !== label || serverBar._ceFolder.title !== title) {
      serverBar._ceFolder.textContent = label;
      serverBar._ceFolder.title = title;
    }
    serverBar._ceDot.title = other ? "Different project than this chat" : "Server connected";
    serverBar._ceContextBtn.hidden = !isEmptyChat();
    serverBar._ceSwitchBtn.hidden = !other;
    if (other) {
      const cmd = restartServerCommand(chatRoot);
      serverBar._ceSwitchBtn._ceCommand = cmd;
      serverBar._ceSwitchBtn.title = "Copy: " + cmd;
    } else {
      serverBar._ceSwitchBtn._ceCommand = "";
    }
    if (!serverBar.isConnected) document.body.append(serverBar);
    const chatArea = document.querySelector("input-area-v2") || document.querySelector("main");
    const rect = chatArea ? chatArea.getBoundingClientRect() : null;
    serverBar.style.left = rect && rect.width > 0
      ? Math.round(rect.left + rect.width / 2) + "px"
      : "";
  }

  const folderName = (root) => root.split(/[\\/]/).filter(Boolean).pop() || root;

  // The folder whose context is in the draft of a new chat, until the chat gets its id.
  let draftFolder = null;
  let folderChip = null;

  function noteSend(event) {
    if (!(event.target instanceof Element)) return;
    const pressedEnter = event.type === "keydown" && event.key === "Enter" && !event.shiftKey &&
      event.target.closest("rich-textarea");
    const button = event.type === "click" && event.target.closest("input-area-v2 button");
    const clickedSend = button && (button.classList.contains("send-button") ||
      /\b(send|invia|submit)\b/i.test(button.getAttribute("aria-label") || ""));
    if (!pressedEnter && !clickedSend) return;
    if (draftFolder) draftFolder.sent = true;
    const draft = document.querySelector("rich-textarea");
    if (draft && draft.textContent.trim()) mascotReact("send");
  }

  function currentChatFolder() {
    const id = globalThis.CodeExecHistory.chatId(window.location.pathname);
    if (!id) {
      if (draftFolder && document.querySelector("user-query")) draftFolder.sent = true;
      return draftFolder ? draftFolder.root : "";
    }
    if (draftFolder) {
      // Not sent: the user opened another chat, which has nothing to do with the draft.
      if (draftFolder.sent) {
        chatFolders[id] = draftFolder.root;
        globalThis.CodeExecHistory.saveChatFolder(id, draftFolder.root)
          .catch((error) => console.warn("code-exec: could not save this chat's folder.", error));
      }
      draftFolder = null;
    }
    return chatFolders[id] || "";
  }

  // The project a plan of this chat changes. With more than one, the server's active project may
  // belong to another chat, so ask once and remember the answer. Null when cancelled.
  async function chooseChatFolder(askEl) {
    const known = currentChatFolder();
    if (known) return known;
    await refreshProjectStatus();
    const { root, roots } = projectStatus;
    if (roots.length < 2) return root;
    const answer = await askUser(askEl, "Which project is this chat about?", [], [
      ...roots.map((path) => ({ value: path, label: folderName(path), hint: path, primary: path === root })),
      { value: "", label: "Cancel" },
    ]);
    if (!answer) return null;
    setChatFolder(answer);
    return answer;
  }

  function setChatFolder(root) {
    const id = globalThis.CodeExecHistory.chatId(window.location.pathname);
    if (id) {
      chatFolders[id] = root;
      globalThis.CodeExecHistory.saveChatFolder(id, root)
        .catch((error) => console.warn("code-exec: could not save this chat's folder.", error));
    } else {
      // A new chat keeps waiting for its id, unless the message is already sent.
      draftFolder = { root, sent: Boolean(draftFolder?.sent || document.querySelector("user-query")) };
    }
    refreshFolderChip();
    refreshServerBar();
  }

  // In Gemini's message box, beside "+": which project this chat works on.
  function refreshFolderChip() {
    const root = settings.enabled ? currentChatFolder() : "";
    const menu = document.querySelector("input-area-v2 simplified-input-menu");
    const anchor = menu || document.querySelector("rich-textarea");
    if (!root || !anchor) {
      if (folderChip) folderChip.remove();
      folderChip = null;
      return;
    }
    if (!folderChip) {
      folderChip = textElement("div", "ce-folder-chip", "");
      const select = textElement("select", "ce-folder-name", "");
      select.setAttribute("aria-label", "Project of this chat");
      select.addEventListener("change", (event) => {
        if (event.isTrusted) setChatFolder(select.value);
      });
      folderChip.append(createLogo(), select, textElement("span", "ce-folder-note", ""));
    }
    const serverRoot = projectStatus.root;
    const isServed = projectStatus.roots.includes(root);
    const other = Boolean(serverRoot && !isServed);
    const state = other ? "other" : serverRoot || projectStatus.checking ? "ok" : "off";
    const key = [root, serverRoot, projectStatus.roots.join("|"), state].join("\n");
    if (folderChip._ceKey !== key) {
      folderChip._ceKey = key;
      folderChip.dataset.state = state;
      const paths = projectStatus.roots.includes(root) ? projectStatus.roots : [root, ...projectStatus.roots];
      folderChip.children[1].replaceChildren(...paths.map((path) => new Option(folderName(path), path, false, path === root)));
      folderChip.children[2].textContent = other ? "server is on " + folderName(serverRoot) : state === "off" ? "server off" : "";
      folderChip.title = other
        ? "This chat has the context of " + root + ", but Apply would change " + serverRoot + "."
        : "This chat has the context of " + root + (state === "off" ? ". The server is not running." : "");
    }
    const giuBar = document.querySelector("#giu-prompt-chips-bar");
    const inputField = menu ? menu.closest(".text-input-field") : null;
    folderChip.classList.toggle("ce-folder-chip-inline", Boolean(giuBar));
    folderChip.classList.toggle("ce-folder-chip-mobile", !giuBar && Boolean(inputField));
    if (giuBar) {
      if (giuBar.firstElementChild !== folderChip) giuBar.prepend(folderChip);
    } else if (inputField) {
      if (inputField.previousElementSibling !== folderChip) inputField.before(folderChip);
    } else if (menu ? menu.nextElementSibling !== folderChip : anchor.previousElementSibling !== folderChip) {
      if (menu) menu.after(folderChip);
      else anchor.before(folderChip);
    }
  }

  // The mascot sits on the top edge of the message box, in every chat.
  let mascot = null;
  let mascotSeat = null;
  let mascotBox = null;
  const mascotResize = new ResizeObserver(() => placeMascot());

  // Gemini is writing while the text of its answer grows. What the extension adds to the
  // answer does not count.
  const WRITING_PAUSE_MS = 1500;
  let writingUntil = 0;
  let writingTimer = null;

  function noteWriting(records) {
    const isOurs = (element) => Boolean(element.closest(".ce-bridge-wrap"));
    const wrote = records.some((record) => {
      const element = record.target instanceof Element ? record.target : record.target.parentElement;
      if (!element || !element.closest("model-response") || isOurs(element)) return false;
      return record.type === "characterData" || Array.from(record.addedNodes).some((node) =>
        node.textContent.trim() && !(node instanceof Element && isOurs(node)));
    });
    if (!wrote) return;
    writingUntil = Date.now() + WRITING_PAUSE_MS;
    clearTimeout(writingTimer);
    writingTimer = setTimeout(refreshMascot, WRITING_PAUSE_MS + 20);
  }

  function mascotReact(act) {
    if (mascot && mascotSeat.isConnected) mascot.play(act);
  }

  function refreshMascot() {
    const input = document.querySelector("input-area-v2");
    const box = settings.enabled && settings.mascot && input ? input.querySelector(".text-input-field") || input : null;
    if (box !== mascotBox) {
      mascotResize.disconnect();
      if (box) mascotResize.observe(box);
      mascotBox = box;
    }
    if (!box) {
      if (mascotSeat) mascotSeat.remove();
      return;
    }
    if (!mascotSeat) {
      mascotSeat = textElement("div", "ce-buddy-seat", "");
      mascot = globalThis.createCodeExecBuddy();
      mascotSeat.append(mascot.element);
    }
    if (!mascotSeat.isConnected) document.body.append(mascotSeat);
    const working = document.querySelector(".ce-bridge-wrap.is-streaming, .ce-run-spinner");
    const asking = document.querySelector(".ce-ask:not([hidden])");
    const mood = asking ? "ask" : Date.now() < writingUntil ? "write" : working ? "work" : projectStatus.root ? "ok" : projectStatus.checking ? "pending" : "error";
    mascot.setMood(mood);
    placeMascot();
  }

  function placeMascot() {
    if (!mascotSeat || !mascotBox) return;
    const rect = mascotBox.getBoundingClientRect();
    mascotSeat.hidden = rect.width === 0;
    mascotSeat.style.left = Math.round(rect.right - 132) + "px";
    mascotSeat.style.top = Math.round(rect.top - 79) + "px";
  }

  function scan() {
    refreshFolderChip();
    refreshMascot();
    if (!settings.enabled) {
      refreshServerBar();
      document.querySelectorAll("pre[" + MOUNTED_ATTR + "]").forEach((pre) => {
        unmountToolbar(pre);
      });
      return;
    }
    refreshServerBar();
    document.querySelectorAll("pre").forEach(mountToolbar);
  }

  async function loadHistory() {
    try {
      savedRuns = await globalThis.CodeExecHistory.listRuns();
      chatFolders = await globalThis.CodeExecHistory.chatFolders();
    } catch (error) {
      console.warn("code-exec: could not read the saved history.", error);
    }
  }

  Promise.all([loadSettings(), loadHistory()]).then(() => {
    scan();
    void refreshProjectStatus();
    document.addEventListener("keydown", noteSend, true);
    document.addEventListener("click", noteSend, true);
    document.addEventListener("input", (event) => {
      if (event.target instanceof Element && event.target.closest("rich-textarea")) mascotReact("watch");
    }, true);
    window.addEventListener("resize", placeMascot);
    // Gemini slides the box down when a new chat starts.
    document.addEventListener("transitionend", placeMascot, true);
    const obs = new MutationObserver((records) => {
      noteWriting(records);
      scan();
    });
    obs.observe(document.body, { childList: true, subtree: true, characterData: true });
    const poll = () => {
      if (settings.enabled && !document.hidden) void refreshProjectStatus();
    };
    setInterval(poll, SERVER_POLL_MS);
    document.addEventListener("visibilitychange", poll);
  });

  chrome.storage.onChanged.addListener((changes) => {
    if (changes.runHistory) savedRuns = changes.runHistory.newValue || [];
    if (changes.chatFolders) chatFolders = changes.chatFolders.newValue || {};
    if (!changes.enabled && !changes.autoSend && !changes.mascot && !changes.port && !changes.token) return;
    loadSettings().then(() => {
      scan();
      void refreshProjectStatus();
    });
  });
})();
