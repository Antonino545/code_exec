(() => {
  const MOUNTED_ATTR = "data-ce-bridge-mounted";
  const OPEN_DELIM = "\x3c\x3c\x3c";
  const PLAN_RE = /^(CREATE|EDIT|EDIT_RANGE|REPLACE_SYMBOL|REPLACE_ALL|INSERT_BEFORE|INSERT_AFTER|APPEND|PREPEND|DELETE|MKDIR|MOVE|COPY|RENAME|PATCH|TOUCH|CHMOD|FETCH|RUN|COMMIT)\s+/m;
  const ANSI_RE = /\x1b\[[0-9;]*[A-Za-z]/g;
  const MAX_FETCH_CLIPBOARD_BYTES = 75 * 1024;
  const MAX_FETCH_CLIPBOARD_CHARS = 18000;

  let settings = { enabled: true, autoSend: false, port: 8765 };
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
        chrome.storage.local.get({ enabled: true, autoSend: false, port: 8765 }, (data) => {
          settings = data;
          resolve(data);
        });
      } catch (_) {
        resolve(settings);
      }
    });
  }

  // The connected folder is in the bar at the top; a plan only says when there is no server.
  function updateProjectIndicators() {
    refreshServerBar();
    refreshFolderChip();
    document.querySelectorAll(".ce-bridge-project").forEach((indicator) => {
      const offline = !projectStatus.root && !projectStatus.checking;
      indicator.hidden = !offline;
      indicator.textContent = offline ? "Server not connected" : "";
      indicator.title = offline ? "Run code-exec serve in your project. " + projectStatus.error : "";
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
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "HTTP " + response.status);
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

  // The background script makes the requests that the server refuses to the page.
  function askBackground(message) {
    return new Promise((resolve, reject) => {
      chrome.runtime.sendMessage(message, (response) => {
        const runtimeError = chrome.runtime.lastError;
        if (runtimeError) {
          reject(new Error(runtimeError.message));
        } else if (!response || !response.ok) {
          reject(new Error((response && response.error) || "The extension did not answer."));
        } else {
          resolve(response);
        }
      });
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
    // A plan can be only a commit. "type: message" tells it from SQL's COMMIT.
    if (/^\s*COMMIT\s+\w+(\([^)\n]*\))?!?:\s*\S/.test(text)) return true;
    return PLAN_RE.test(text) && (text.includes("SEARCH") || text.includes(OPEN_DELIM) || /^(FETCH|RUN|DELETE|CREATE)\s+/m.test(text));
  }

  function badgeClass(cmd) {
    if (cmd === "CREATE" || cmd === "MKDIR" || cmd === "TOUCH") return "ce-op-create";
    if (cmd === "DELETE") return "ce-op-delete";
    if (cmd === "RUN") return "ce-op-run";
    if (cmd === "FETCH") return "ce-op-fetch";
    if (cmd === "COMMIT") return "ce-op-commit";
    return "ce-op-edit";
  }

  // Shows a RUN command like a terminal line. The colored parts add up to the exact command.
  function renderCommand(target, command) {
    target.textContent = "";
    let expectProgram = true;
    (command.match(/\d*[<>]&\d|&>|"[^"]*"?|'[^']*'?|\s+|&&|\|\|?|;|[^\s"'|;&]+|&/g) || []).forEach((token) => {
      let kind = "";
      if (/^(&&|\|\|?|;|&)$/.test(token)) {
        kind = "operator";
        expectProgram = true;
      } else if (/^["']/.test(token)) {
        kind = "string";
        expectProgram = false;
      } else if (token.trim()) {
        if (expectProgram && !/^\w+=/.test(token)) {
          kind = "program";
          expectProgram = false;
        } else if (token.startsWith("-")) {
          kind = "flag";
        }
      }
      const part = document.createElement("span");
      if (kind) part.className = "ce-cmd-" + kind;
      part.textContent = token;
      target.append(part);
    });
  }

  const MAX_DIFF_ROWS = 600;

  function createDiffRow(row) {
    const element = document.createElement("div");
    element.className = "ce-diff-" + row.type;
    if (!row.mark) {
      element.textContent = row.text || " ";
      return element;
    }
    const [from, to] = row.mark;
    const changed = document.createElement("mark");
    changed.textContent = row.text.slice(from, to);
    element.append(row.text.slice(0, from), changed, row.text.slice(to));
    return element;
  }

  // What the diff alone does not say about a step.
  function describeChange(op, index) {
    if (op.cmd === "REPLACE_SYMBOL") return "New version. It replaces the whole current declaration.";
    if (op.cmd === "REPLACE_ALL") return "Applied to every match in the file.";
    if (op.cmd === "APPEND") return "Added at the end of the file.";
    if (op.cmd === "PREPEND") return "Added at the start of the file.";
    return op.changes.length > 1 ? "Change " + (index + 1) + " of " + op.changes.length : "";
  }

  function renderOpDiff(panel, op) {
    const key = JSON.stringify([op.cmd, op.changes]);
    if (panel._ceKey === key) return;
    panel._ceKey = key;
    panel.textContent = "";
    op.changes.forEach((change, index) => {
      const description = describeChange(op, index);
      if (description) panel.append(textElement("div", "ce-diff-title", description));
      const box = document.createElement("div");
      box.className = "ce-diff";
      const rows = globalThis.CodeExecPlan.diffChange(op.cmd, change);
      rows.slice(0, MAX_DIFF_ROWS).forEach((row) => box.append(createDiffRow(row)));
      if (rows.length > MAX_DIFF_ROWS) {
        box.append(textElement("div", "ce-diff-same", "… " + (rows.length - MAX_DIFF_ROWS) + " more lines. Use < > to see the full code."));
      }
      panel.append(box);
    });
  }

  function setOpExpanded(row, expanded) {
    const [, , , , toggle, panel] = row.children;
    row.classList.toggle("is-open", expanded);
    toggle.setAttribute("aria-expanded", String(expanded));
    panel.hidden = !expanded;
    if (expanded) renderOpDiff(panel, row._ceOp);
  }

  function renderPreview(previewEl, text) {
    const parsed = globalThis.CodeExecPlan.parsePlanPreview(text);
    if (!parsed.ops.length) {
      if (!previewEl.querySelector(".ce-bridge-empty")) {
        previewEl.textContent = "";
        const empty = document.createElement("div");
        empty.className = "ce-bridge-empty";
        empty.textContent = "Waiting for operations...";
        previewEl.appendChild(empty);
      }
      return parsed;
    }

    const empty = previewEl.querySelector(".ce-bridge-empty");
    if (empty) empty.remove();
    const rows = Array.from(previewEl.querySelectorAll(".ce-bridge-op"));

    const groupedOps = [];
    const ungroupable = new Set(["RUN", "FETCH", "COMMIT"]);
    parsed.ops.forEach((op, rawIdx) => {
      const prev = groupedOps[groupedOps.length - 1];
      const canMerge = prev &&
        !ungroupable.has(op.cmd) &&
        !ungroupable.has(prev.cmd) &&
        op.target &&
        op.target === prev.target;
      if (canMerge) {
        prev.count += 1;
        prev.added += op.added || 0;
        prev.removed += op.removed || 0;
        prev.changes = prev.changes.concat(op.changes || []);
        if (prev.cmd !== op.cmd) prev.cmd = "EDIT";
        return;
      }
      groupedOps.push({
        ...op,
        changes: Array.isArray(op.changes) ? op.changes.slice() : [],
        added: op.added || 0,
        removed: op.removed || 0,
        count: 1,
        startIdx: rawIdx + 1,
      });
    });

    groupedOps.forEach((op, i) => {
      let row = rows[i];
      if (!row) {
        row = document.createElement("div");
        row.className = "ce-bridge-op";
        const idx = document.createElement("span");
        idx.className = "ce-bridge-idx";
        const badge = document.createElement("span");
        const target = document.createElement("span");
        target.className = "ce-bridge-target";
        const stats = document.createElement("span");
        stats.className = "ce-bridge-stats";
        const toggle = createIconButton("chevron", "Show what changes");
        toggle.classList.add("ce-bridge-op-toggle");
        const panel = document.createElement("div");
        panel.className = "ce-bridge-op-diff";
        row.append(idx, badge, target, stats, toggle, panel);
        setOpExpanded(row, false);
        // The whole line opens it; the button is there for the keyboard.
        row.addEventListener("click", (event) => {
          if (row.classList.contains("has-diff") && !panel.contains(event.target)) {
            setOpExpanded(row, !row.classList.contains("is-open"));
          }
        });
        previewEl.appendChild(row);
        rows.push(row);
      }

      const [idx, badge, target, stats, toggle] = row.children;
      const hasDiff = op.changes.length > 0;
      row._ceOp = op;
      row.classList.toggle("has-diff", hasDiff);
      toggle.hidden = !hasDiff;
      if (!hasDiff || row.classList.contains("is-open")) setOpExpanded(row, hasDiff);
      idx.textContent = String(op.startIdx || (i + 1));
      badge.className = "ce-bridge-badge " + badgeClass(op.cmd);
      badge.textContent = op.cmd;
      const isRun = op.cmd === "RUN";
      const isCommit = op.cmd === "COMMIT";
      row.classList.toggle("ce-bridge-op-run", isRun);
      row.classList.toggle("ce-bridge-op-commit-row", isCommit);
      if (isRun) {
        if (target.textContent !== op.target || !target.children.length) renderCommand(target, op.target);
        target.title = op.target;
      } else if (isCommit) {
        badge.textContent = "GIT COMMIT";
        target.textContent = op.target || "(no message)";
        target.title = "Nothing is committed on its own: after Apply you confirm it here.";
      } else {
        target.textContent = op.target;
        target.title = op.target;
      }
      stats.textContent = "";
      if (op.count > 1) {
        const countEl = document.createElement("span");
        countEl.className = "ce-stat-count";
        countEl.textContent = "×" + op.count;
        stats.appendChild(countEl);
      }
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
    });

    rows.slice(groupedOps.length).forEach((row) => row.remove());
    return parsed;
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

  // Drawn with createElementNS: Gemini's Trusted Types forbid markup strings.
  const SVG_NS = "http://www.w3.org/2000/svg";
  const ICONS = {
    code: ["M5.5 4.5L2 8l3.5 3.5", "M10.5 4.5L14 8l-3.5 3.5"],
    undo: ["M5.5 3L2.5 6l3 3", "M2.5 6h7a3.5 3.5 0 0 1 0 7H6"],
    chevron: ["M4 6l4 4 4-4"],
    attach: ["M8 3v10", "M3 8h10"],
  };

  function svgElement(tag, attributes) {
    const element = document.createElementNS(SVG_NS, tag);
    Object.entries(attributes).forEach(([name, value]) => element.setAttribute(name, value));
    return element;
  }

  function createIcon(name) {
    const svg = svgElement("svg", { viewBox: "0 0 16 16", "aria-hidden": "true", class: "ce-icon" });
    ICONS[name].forEach((d) => svg.append(svgElement("path", { d })));
    return svg;
  }

  // Same drawing as icons/icon.svg.
  function createLogo() {
    const svg = svgElement("svg", { viewBox: "0 0 16 16", "aria-hidden": "true", class: "ce-logo" });
    svg.append(
      svgElement("rect", { width: "16", height: "16", rx: "3.6", fill: "#1a6ff0" }),
      svgElement("rect", { x: "2.5", y: "3.5", width: "11", height: "9", rx: "1.4", fill: "#fff" }),
      svgElement("path", {
        d: "M4.8 6.1L6.8 8l-2 1.9M8.3 10.1h2.9",
        fill: "none", stroke: "#1a6ff0", "stroke-width": "1.2",
        "stroke-linecap": "round", "stroke-linejoin": "round",
      }),
    );
    return svg;
  }

  function createIconButton(icon, label) {
    const button = document.createElement("button");
    button.className = "ce-bridge-icon-btn";
    button.type = "button";
    button.title = label;
    button.setAttribute("aria-label", label);
    button.append(createIcon(icon));
    return button;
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

  const MAX_OUTPUT_LINES = 400;
  const COLLAPSE_AFTER_LINES = 12;

  function textElement(tag, className, text) {
    const element = document.createElement(tag);
    element.className = className;
    element.textContent = text;
    return element;
  }

  function createDetails(className, summary, open) {
    const details = document.createElement("details");
    details.className = className;
    details.open = open;
    const summaryEl = document.createElement("summary");
    summaryEl.append(...summary);
    details.append(summaryEl);
    return details;
  }

  function createOutput(output) {
    const box = document.createElement("div");
    box.className = "ce-run-output";
    const lines = output.split("\n");
    if (lines.length > MAX_OUTPUT_LINES) {
      box.append(textElement("div", "ce-line-dim", "… " + (lines.length - MAX_OUTPUT_LINES) +
        " earlier lines not shown."));
    }
    lines.slice(-MAX_OUTPUT_LINES).forEach((line) => {
      const kind = globalThis.CodeExecTests.classifyLine(line);
      box.append(textElement("div", kind ? "ce-line-" + kind : "", line || " "));
    });
    return box;
  }

  function createTestRow(test) {
    const row = textElement("div", "ce-test ce-test-" + test.status, "");
    row.title = (test.group ? test.group + " · " : "") + test.name;
    row.append(textElement("span", "ce-run-mark", { pass: "✓", fail: "✗", skip: "–" }[test.status]),
      textElement("span", "", test.name));
    return row;
  }

  // Failures first, each with its reason; then the rest, grouped by class or file.
  function createTestReport(tests, output) {
    const report = document.createElement("div");
    report.className = "ce-tests";
    const failed = tests.filter((test) => test.status === "fail");
    const others = tests.filter((test) => test.status !== "fail");

    failed.forEach((test) => {
      if (!test.detail) {
        report.append(createTestRow(test));
        return;
      }
      const details = createDetails("ce-test-failure", [createTestRow(test)], failed.length <= 5);
      details.append(createOutput(test.detail));
      report.append(details);
    });

    if (others.length) {
      const list = document.createElement("div");
      list.className = "ce-test-list";
      let group = "";
      others.forEach((test) => {
        if (test.group !== group) {
          group = test.group;
          if (group) list.append(textElement("div", "ce-test-group", group));
        }
        list.append(createTestRow(test));
      });
      if (failed.length) {
        const details = createDetails("ce-test-more", [others.length + (others.length === 1 ? " other test" : " other tests")], false);
        details.append(list);
        report.append(details);
      } else {
        report.append(list);
      }
    }

    const full = createDetails("ce-test-more", ["Full output"], false);
    full.append(createOutput(output));
    report.append(full);
    return report;
  }

  function createCommandResult(item, active) {
    const { summarizeTests, listTests } = globalThis.CodeExecTests;
    const output = item.output.replace(/^(\s*\n)+/, "").trimEnd();
    const running = active && !item.ended;
    const failed = item.ended ? item.exitCode !== 0 : !active;
    const summary = running ? null : summarizeTests(output);
    const command = textElement("span", "ce-run-command", "");
    renderCommand(command, item.command);
    const color = failed ? "ce-line-bad" : "ce-line-good";
    const head = [
      textElement("span", "ce-run-mark " + (running ? "ce-run-spinner" : color), running ? "" : failed ? "✗" : "✓"),
      command,
    ];
    const chip = summary ? summary.text + (summary.time ? " · " + summary.time : "")
      : !failed || running ? ""
        : !item.ended ? "Interrupted" : item.exitCode === null ? "Timed out" : "Exit code " + item.exitCode;
    if (chip) head.push(textElement("span", "ce-run-chip " + color, chip));
    if (!output) {
      const line = textElement("div", "ce-run-cmd ce-run-head", "");
      line.append(...head);
      return line;
    }

    const tests = summary ? listTests(output) : [];
    // A passed test run says it all in its first line.
    const open = running || failed || (!summary && output.split("\n").length <= COLLAPSE_AFTER_LINES);
    const details = createDetails("ce-run-cmd", head, open);
    details.firstElementChild.classList.add("ce-run-head");
    details.append(tests.length ? createTestReport(tests, output) : createOutput(output));
    return details;
  }

  // Draws a run: { items, diff, message, error, active }. Items are the steps and commands reported
  // by the server: { type: "step", text } or { type: "command", command, output, ended, exitCode }.
  function renderRun(logEl, run) {
    const nodes = [];
    if (run.diff.trim()) {
      const diff = createDetails("ce-run-diff", ["View changes"], false);
      const body = document.createElement("div");
      body.className = "ce-diff";
      run.diff.trimEnd().split("\n").forEach((line) => {
        const type = /^(\+\+\+|---|@@)/.test(line) ? "head"
          : line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "same";
        body.append(createDiffRow({ type, text: type === "head" ? line : line.slice(1) }));
      });
      diff.append(body);
      nodes.push(diff);
    }
    const groupedItems = [];
    run.items.forEach((item) => {
      if (item.type === "command") {
        groupedItems.push(item);
        return;
      }
      const match = /^Edited\s+(.+)$/.exec(item.text || "");
      const target = match ? match[1].trim() : "";
      const prev = groupedItems[groupedItems.length - 1];
      if (target && prev && prev.type === "step" && prev.target === target) {
        prev.count += 1;
        return;
      }
      groupedItems.push({ ...item, target, count: 1 });
    });

    groupedItems.forEach((item) => {
      if (item.type === "command") {
        nodes.push(createCommandResult(item, run.active));
      } else {
        const label = item.count > 1 ? `${item.text} (×${item.count})` : item.text;
        const step = textElement("div", "ce-run-step", "");
        step.append(textElement("span", "ce-run-mark ce-line-good", "✓"), textElement("span", "", label));
        nodes.push(step);
      }
    });
    if (run.message.trim()) nodes.push(textElement("div", "ce-run-message", run.message.trim()));
    const last = run.items[run.items.length - 1];
    const shownByCommand = last && last.type === "command" && last.ended && last.exitCode !== 0;
    if (run.error && !shownByCommand) {
      // "Operation 1 (EDIT a.py) [plan line 1]: reason", then the details meant for the model.
      const [reason, ...details] = run.error.split("\n");
      nodes.push(textElement("div", "ce-run-message ce-line-bad", reason.replace(/^Operation \d+ \(.*?\) \[plan line \d+\]: /, "")));
      if (details.join("").trim()) nodes.push(createOutput(details.join("\n").trim()));
    }
    logEl.replaceChildren(...nodes);
    // Follow the live output, and leave a plain failure at its end: that is where the reason is.
    logEl.querySelectorAll(".ce-run-cmd > .ce-run-output").forEach((box) => { box.scrollTop = box.scrollHeight; });
  }

  function formatWhen(at) {
    const date = new Date(at);
    const time = { hour: "2-digit", minute: "2-digit" };
    return date.toDateString() === new Date().toDateString()
      ? date.toLocaleTimeString([], time)
      : date.toLocaleString([], { day: "numeric", month: "short", ...time });
  }

  // A question with its buttons, drawn in `box`. Resolves with the value of the button clicked.
  function askUser(box, title, items, choices) {
    return new Promise((resolve) => {
      const buttons = document.createElement("div");
      buttons.className = "ce-ask-buttons";
      choices.forEach(({ value, label, primary, hint }) => {
        const button = textElement("button", "ce-bridge-btn" + (primary ? " ce-bridge-btn-apply" : ""), label);
        button.type = "button";
        if (hint) button.title = hint;
        button.addEventListener("click", (event) => {
          // A script in the page can fake a click, but not a trusted one.
          if (!event.isTrusted) return;
          box.replaceChildren();
          box.hidden = true;
          resolve(value);
        });
        buttons.append(button);
      });
      box.replaceChildren(textElement("div", "ce-ask-title", title), ...items, buttons);
      box.hidden = false;
      box.scrollIntoView({ block: "nearest" });
    });
  }

  function createAskItem({ what, why }) {
    const item = textElement("div", "ce-ask-item", "");
    const name = textElement("div", "ce-run-command", "");
    if (what.startsWith("RUN ")) renderCommand(name, what.slice(4));
    else name.textContent = what;
    item.append(name, textElement("div", "ce-ask-why", why.charAt(0).toUpperCase() + why.slice(1)));
    return item;
  }

  // Offers to commit the files the plan changed. `commit` is { jobId, message, paths, done }.
  function renderCommit(box, commit, onDone) {
    box.hidden = !commit;
    box.replaceChildren();
    if (!commit) return;
    if (commit.done) {
      box.append(textElement("div", "ce-line-good", "✓ Committed · " + commit.message));
      return;
    }
    const badge = textElement("span", "ce-bridge-badge ce-op-commit", "GIT COMMIT");
    if (!commit.paths.length) {
      box.append(badge, textElement("span", "ce-commit-info", "Nothing to commit: everything is already committed."));
      return;
    }
    const names = commit.paths.map((path) => path.split("/").pop());
    const input = document.createElement("input");
    input.className = "ce-commit-message";
    input.type = "text";
    input.value = commit.message || "Update " + names.slice(0, 3).join(", ") + (names.length > 3 ? " and more" : "");
    input.setAttribute("aria-label", "Commit message");
    const button = textElement("button", "ce-bridge-btn", "Commit " + names.length + (names.length === 1 ? " file" : " files"));
    button.type = "button";
    button.title = commit.paths.join("\n");
    const note = textElement("div", "ce-line-bad ce-commit-note", "");
    const submit = async (event) => {
      if (!event.isTrusted || button.disabled) return;
      button.disabled = true;
      note.textContent = "";
      try {
        await askBackground({ type: "CODE_EXEC_COMMIT", jobId: commit.jobId, message: input.value });
        Object.assign(commit, { done: true, message: input.value.trim() });
        renderCommit(box, commit, onDone);
        onDone();
      } catch (error) {
        note.textContent = error.message;
        button.disabled = false;
      }
    };
    button.addEventListener("click", submit);
    // Gemini listens to keys on the page: typing here must stay here.
    input.addEventListener("keydown", (event) => {
      event.stopPropagation();
      if (event.key === "Enter") void submit(event);
    });
    box.append(badge, input, button, note);
    if (commit.whole_project) {
      const files = textElement("details", "ce-commit-files", "");
      files.append(
        textElement("summary", "", "All uncommitted changes in this project, not only from this plan"),
        textElement("pre", "", commit.paths.join("\n")),
      );
      box.append(files);
    }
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
  async function runPlan(planText, mode, logEl, statusEl, sendBtn, copyBtn, stopBtn, retryBtn, buttons, plan, askEl, commitEl) {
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
        root: projectStatus.root, path: window.location.pathname, items, diff, message, error, payload,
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
      const targetRoot = currentChatFolder() || projectStatus.root;
      const body = { plan: planText, mode: mode };
      if (targetRoot) body.root = targetRoot;
      const resp = await fetch(base + "/plan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const init = await resp.json();
      if (!resp.ok) throw new Error(init.error || "HTTP " + resp.status);

      jobId = init.job_id;
      if (stopBtn) stopBtn._ceJobId = jobId;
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
            void askUser(askEl, count === 1 ? "Allow this?" : "Allow these " + count + " actions?", payload.asks.map(createAskItem), [
              { value: "once", label: "Yes, run it", primary: true },
              ...(payload.can_remember
                ? [{ value: "always", label: "Yes, don't ask again", hint: "Remembers this exact command for this project." }] : []),
              { value: "no", label: "No" },
            ]).then(async (answer) => {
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

    const execute = (planText, mode) => {
      void runPlan(planText, mode, logEl, status, sendBtn, copyBtn, stopBtn, retryBtn, actionBtns, planInfo(), askEl, commitEl);
    };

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
    undoBtn.addEventListener("click", async () => {
      if (!askEl.hidden) return;
      const folder = projectStatus.root ? " in " + folderName(projectStatus.root) : "";
      const answer = await askUser(askEl, "Undo the last applied plan" + folder + "?",
        [textElement("div", "ce-ask-why", "Restores its files. It cannot reverse what commands did.")],
        [{ value: "yes", label: "Yes, undo", primary: true }, { value: "no", label: "No" }]);
      if (answer === "yes") execute("", "undo");
    });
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
        const bundle = await askBackground({ type: "CODE_EXEC_GET_PROJECT_CONTEXT" });
        const result = globalThis.CodeExecGemini.attachProjectContext(
          bundle.filename || "PROJECT_CONTEXT.md",
          bundle.content,
        );
        if (!result.attached) throw new Error(result.message);
        draftFolder = { root: projectStatus.root, sent: false };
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

  function markDraftSent(event) {
    if (!draftFolder || !(event.target instanceof Element)) return;
    const pressedEnter = event.type === "keydown" && event.key === "Enter" && !event.shiftKey &&
      event.target.closest("rich-textarea");
    const button = event.type === "click" && event.target.closest("input-area-v2 button");
    const clickedSend = button && (button.classList.contains("send-button") ||
      /\b(send|invia|submit)\b/i.test(button.getAttribute("aria-label") || ""));
    if (pressedEnter || clickedSend) draftFolder.sent = true;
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
      folderChip.append(createLogo(), textElement("span", "ce-folder-name", ""), textElement("span", "ce-folder-note", ""));
    }
    const serverRoot = projectStatus.root;
    const isServed = projectStatus.roots.includes(root);
    const other = Boolean(serverRoot && !isServed);
    const state = other ? "other" : serverRoot || projectStatus.checking ? "ok" : "off";
    const key = [root, serverRoot, projectStatus.roots.join("|"), state].join("\n");
    if (folderChip._ceKey !== key) {
      folderChip._ceKey = key;
      folderChip.dataset.state = state;
      folderChip.children[1].textContent = folderName(root);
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

  function scan() {
    refreshFolderChip();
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
    document.addEventListener("keydown", markDraftSent, true);
    document.addEventListener("click", markDraftSent, true);
    const obs = new MutationObserver(() => scan());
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
    if (!changes.enabled && !changes.autoSend && !changes.port) return;
    loadSettings().then(() => {
      scan();
      void refreshProjectStatus();
    });
  });
})();
