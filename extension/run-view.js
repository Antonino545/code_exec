// Draws a run while it happens and after: output, test results, questions and the commit box.
(() => {
  const { askBackground, textElement } = globalThis.CodeExecUi;
  const { createDiffRow, renderCommand } = globalThis.CodeExecPlanView;

  const MAX_OUTPUT_LINES = 400;
  const COLLAPSE_AFTER_LINES = 12;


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

  globalThis.CodeExecRunView = {
    askUser,
    createAskItem,
    formatWhen,
    renderCommit,
    renderRun,
  };
})();
