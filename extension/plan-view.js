// Draws a plan before it runs: its steps, commands and diffs.
(() => {
  const { createIconButton, textElement } = globalThis.CodeExecUi;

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

  globalThis.CodeExecPlanView = {
    createDiffRow,
    renderCommand,
    renderPreview,
  };
})();
