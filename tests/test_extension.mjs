import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const require = createRequire(import.meta.url);
const { attachProjectContext, insertSkillMention, sendFileToGemini, sendToGemini } = require("../extension/gemini.js");
const { classifyLine, listTests, summarizeTests } = require("../extension/test-report.js");
const { addRecord, chatId, planKey } = require("../extension/run-history.js");
const { diffChange, parsePlanPreview } = require("../extension/plan-preview.js");
const backgroundSource = readFileSync(new URL("../extension/background.js", import.meta.url), "utf8");

class FakeElement {
  constructor(text = "") {
    this.textContent = text;
    this.disabled = false;
    this.dataset = {};
    this.attributes = {};
    this.className = "";
    this.events = [];
    this.clickCount = 0;
    this.focusCount = 0;
    this.classList = {
      contains: (name) => this.className.split(/\s+/).includes(name),
    };
  }

  get innerText() {
    return this.textContent;
  }

  getClientRects() {
    return [{}];
  }

  getAttribute(name) {
    return this.attributes[name] || null;
  }

  focus() {
    this.focusCount += 1;
  }

  dispatchEvent(event) {
    this.events.push(event.type);
  }

  click() {
    this.clickCount += 1;
  }
}

function makeDocument({
  composerText = "",
  hasComposer = true,
  hasSendButton = true,
  hasFileInput = true,
} = {}) {
  const composer = new FakeElement(composerText);
  const sendButton = new FakeElement();
  sendButton.attributes["aria-label"] = "Send message";
  const fileInput = new FakeElement();
  fileInput.accept = ".md,.txt";
  fileInput.files = [];
  const doc = {
    defaultView: {
      Event: class {
        constructor(type) { this.type = type; }
      },
      InputEvent: class {
        constructor(type) { this.type = type; }
      },
      File: class {
        constructor(parts, name, options) {
          this.contents = parts.join("");
          this.name = name;
          this.type = options.type;
        }
      },
      DataTransfer: class {
        constructor() {
          const files = [];
          this.items = { add: (file) => files.push(file) };
          this.files = files;
        }
      },
    },
    querySelector() {
      return hasComposer ? composer : null;
    },
    querySelectorAll(selector) {
      if (selector === "button") return hasSendButton ? [sendButton] : [];
      if (selector === "input[type='file']") return hasFileInput ? [fileInput] : [];
      return [];
    },
    execCommand() {
      return false;
    },
  };
  return { doc, composer, sendButton, fileInput };
}

function addPaste(doc, composer, { handled = true } = {}) {
  doc.defaultView.DataTransfer = class {
    setData(type, value) { this[type] = value; }
  };
  doc.defaultView.ClipboardEvent = class {
    constructor(type, options) { Object.assign(this, options, { type, defaultPrevented: false }); }
  };
  const dispatch = composer.dispatchEvent.bind(composer);
  composer.dispatchEvent = (event) => {
    if (event.type === "paste" && handled) {
      // Like Gemini's editor: added later, one element per line, so without line breaks.
      const text = event.clipboardData["text/plain"].replaceAll("\n", "").replace("@code-exec", "code-exec");
      setTimeout(() => { composer.textContent += text; }, 30);
      event.defaultPrevented = true;
    }
    return dispatch(event);
  };
}

test("Long output is pasted once, not typed line by line", async () => {
  const { doc, composer, sendButton } = makeDocument();
  addPaste(doc, composer);
  let typed = 0;
  doc.execCommand = () => { typed += 1; return true; };
  const result = await sendToGemini("line one\n\n  line two with @code-exec\nline three", doc);

  assert.equal(result.sent, true);
  assert.deepEqual(composer.events, ["paste"]);
  assert.equal(composer.textContent, "line one  line two with code-execline three");
  assert.equal(typed, 0);
  assert.equal(sendButton.clickCount, 1);
});

test("Output is still inserted when the editor ignores the paste", async () => {
  const { doc, composer, sendButton } = makeDocument();
  addPaste(doc, composer, { handled: false });
  const result = await sendToGemini("line one\nline two", doc);

  assert.equal(result.sent, true);
  assert.equal(composer.textContent, "line one\nline two");
  assert.equal(sendButton.clickCount, 1);
});

test("Send to Gemini inserts output and clicks the actual send button", async () => {
  const { doc, composer, sendButton } = makeDocument();
  const result = await sendToGemini("code-exec result", doc);

  assert.deepEqual(result, { sent: true, message: "Output sent to Gemini." });
  assert.equal(composer.textContent, "code-exec result");
  assert.deepEqual(composer.events, ["input"]);
  assert.equal(composer.focusCount, 1);
  assert.equal(sendButton.clickCount, 1);
});

test("Send to Gemini does not replace an existing draft", async () => {
  const { doc, composer, sendButton } = makeDocument({ composerText: "Keep my draft" });
  const result = await sendToGemini("generated output", doc);

  assert.equal(result.sent, false);
  assert.match(result.message, /draft/);
  assert.equal(composer.textContent, "Keep my draft");
  assert.equal(sendButton.clickCount, 0);
});

test("Send to Gemini reports a missing composer without claiming success", async () => {
  const { doc, sendButton } = makeDocument({ hasComposer: false });
  const result = await sendToGemini("generated output", doc);

  assert.equal(result.sent, false);
  assert.match(result.message, /Gemini composer not found/);
  assert.equal(sendButton.clickCount, 0);
});

test("Send to Gemini leaves inserted content available when no send control exists", async () => {
  const { doc, composer } = makeDocument({ hasSendButton: false });
  const result = await sendToGemini("generated output", doc);

  assert.equal(result.sent, false);
  assert.equal(result.inserted, true);
  assert.equal(composer.textContent, "generated output");
  assert.match(result.message, /Output inserted/);
});

test("Send to Gemini supports large multiline output", async () => {
  const { doc, composer } = makeDocument();
  const largeOutput = "line\n".repeat(50000);
  const result = await sendToGemini(largeOutput, doc);

  assert.equal(result.sent, true);
  assert.equal(composer.textContent, largeOutput);
});

test("large FETCH is sent as a file attachment, not pasted as its contents", async () => {
  const { doc, composer, sendButton, fileInput } = makeDocument();
  const largeFetch = "source line\n".repeat(20000);
  const result = await sendFileToGemini("FETCHED_CONTEXT.md", largeFetch, doc);

  assert.equal(result.sent, true);
  assert.equal(result.attached, true);
  assert.equal(fileInput.files[0].name, "FETCHED_CONTEXT.md");
  assert.equal(fileInput.files[0].contents, largeFetch);
  assert.match(composer.textContent, /FETCHED_CONTEXT\.md/);
  assert.notEqual(composer.textContent, largeFetch);
  assert.equal(sendButton.clickCount, 1);
  assert.deepEqual(fileInput.events, ["change"]);
});

test("file sending preserves an existing Gemini draft", async () => {
  const { doc, composer, sendButton, fileInput } = makeDocument({ composerText: "Keep my draft" });
  const result = await sendFileToGemini("FETCHED_CONTEXT.md", "fetched content", doc);

  assert.equal(result.sent, false);
  assert.match(result.message, /draft/);
  assert.equal(composer.textContent, "Keep my draft");
  assert.equal(fileInput.files.length, 0);
  assert.equal(sendButton.clickCount, 0);
});

test("file sending never falls back to pasting when Gemini has no file input", async () => {
  const { doc, composer, sendButton } = makeDocument({ hasFileInput: false });
  const result = await sendFileToGemini("FETCHED_CONTEXT.md", "fetched content", doc);

  assert.equal(result.sent, false);
  assert.match(result.message, /No text was sent/);
  assert.equal(composer.textContent, "");
  assert.equal(sendButton.clickCount, 0);
});

test("project context is attached to the draft without sending it", () => {
  const { doc, composer, sendButton, fileInput } = makeDocument();
  const result = attachProjectContext(
    "PROJECT_CONTEXT.md",
    "# Project context",
    doc,
  );

  assert.equal(result.attached, true);
  assert.equal(result.inserted, true);
  assert.equal(fileInput.files[0].name, "PROJECT_CONTEXT.md");
  assert.equal(composer.textContent, "@code-exec ");
  assert.equal(sendButton.clickCount, 0);
});

function enableCaretInsertion(doc, composer) {
  let atStart = false;
  doc.defaultView.getSelection = () => ({ removeAllRanges() {}, addRange() {} });
  doc.createRange = () => ({ selectNodeContents() {}, collapse(start) { atStart = start; } });
  doc.execCommand = (_command, _ui, text) => {
    composer.textContent = atStart ? text + composer.textContent : composer.textContent + text;
    return true;
  };
}

test("project context keeps an existing draft and puts the mention before it", () => {
  const { doc, composer, sendButton, fileInput } = makeDocument({ composerText: "Keep my draft" });
  enableCaretInsertion(doc, composer);
  const result = attachProjectContext("PROJECT_CONTEXT.md", "# Project context", doc);

  assert.equal(result.attached, true);
  assert.equal(result.inserted, true);
  assert.equal(composer.textContent, "@code-exec Keep my draft");
  assert.equal(fileInput.files.length, 1);
  assert.equal(sendButton.clickCount, 0);
});

test("skill mention is not duplicated", () => {
  const { doc, composer } = makeDocument();
  insertSkillMention(doc);
  assert.equal(insertSkillMention(doc).inserted, true);
  assert.equal(composer.textContent, "@code-exec ");
});

test("skill mention recognizes Gemini's skill chip", () => {
  const { doc, composer } = makeDocument({ composerText: "\uFEFFcode-exec\uFEFF fix it" });
  assert.equal(insertSkillMention(doc).inserted, true);
  assert.equal(composer.textContent, "\uFEFFcode-exec\uFEFF fix it");
});

test("skill mention never overwrites a draft when it cannot be inserted", () => {
  const { doc, composer } = makeDocument({ composerText: "Keep my draft" });
  assert.equal(insertSkillMention(doc).inserted, false);
  assert.equal(composer.textContent, "Keep my draft");
});

test("project context never replaces an attachment already in the composer", () => {
  const { doc, sendButton, fileInput } = makeDocument();
  fileInput.files = [{ name: "notes.md" }];
  const result = attachProjectContext(
    "PROJECT_CONTEXT.md",
    "# Project context",
    doc,
  );

  assert.equal(result.attached, false);
  assert.match(result.message, /already has a file attachment/);
  assert.equal(fileInput.files[0].name, "notes.md");
  assert.equal(sendButton.clickCount, 0);
});

function createBackgroundWorker({ port = 8765, token = "test-token", fetchImpl }) {
  let messageListener;
  const chromeApi = {
    runtime: {
      id: "test-extension",
      onMessage: {
        addListener(listener) {
          messageListener = listener;
        },
      },
    },
    storage: {
      local: {
        get(defaults, callback) {
          callback({ ...defaults, port, token });
        },
      },
    },
  };
  vm.runInNewContext(backgroundSource, {
    chrome: chromeApi,
    fetch: fetchImpl,
    AbortController,
    setTimeout,
    clearTimeout,
    Promise,
    Number,
    Error,
    JSON,
    String,
  });
  return messageListener;
}

function requestProjectContext(listener, sender) {
  return new Promise((resolve) => {
    listener({ type: "CODE_EXEC_GET_PROJECT_CONTEXT" }, sender, resolve);
  });
}

test("background fetches project context only for its Gemini content script", async () => {
  const requests = [];
  const listener = createBackgroundWorker({
    port: 9012,
    fetchImpl: async (url, options) => {
      requests.push(url);
      assert.equal(options.headers["X-Code-Exec-Client"], "extension");
      assert.equal(options.headers.Authorization, "Bearer test-token");
      return { ok: true, text: async () => "# Project context" };
    },
  });
  const result = await requestProjectContext(listener, {
    id: "test-extension",
    tab: { id: 4 },
    url: "https://gemini.google.com/app",
  });

  assert.deepEqual(requests, ["http://127.0.0.1:9012/context"]);
  assert.equal(result.ok, true);
  assert.equal(result.filename, "PROJECT_CONTEXT.md");
  assert.equal(result.content, "# Project context");
});

test("background asks for the context of the project the page names", async () => {
  const bodies = [];
  const listener = createBackgroundWorker({
    fetchImpl: async (url, options) => {
      bodies.push(JSON.parse(options.body));
      return { ok: true, text: async () => "# Project context" };
    },
  });
  await new Promise((resolve) => {
    listener(
      { type: "CODE_EXEC_GET_PROJECT_CONTEXT", root: "/work/second" },
      { id: "test-extension", tab: { id: 4 }, url: "https://gemini.google.com/app" },
      resolve,
    );
  });

  assert.deepEqual(bodies, [{ root: "/work/second" }]);
});

test("background rejects project-context requests from other pages", async () => {
  let fetchCalled = false;
  const listener = createBackgroundWorker({
    fetchImpl: async () => {
      fetchCalled = true;
      throw new Error("unexpected fetch");
    },
  });
  const result = await requestProjectContext(listener, {
    id: "test-extension",
    tab: { id: 4 },
    url: "https://example.com/",
  });

  assert.equal(result.ok, false);
  assert.match(result.error, /only be requested from a Gemini chat/);
  assert.equal(fetchCalled, false);
});

test("background surfaces a missing context bundle from the server", async () => {
  const listener = createBackgroundWorker({
    fetchImpl: async () => ({
      ok: false,
      text: async () => JSON.stringify({ error: "Run `code-exec bundle` first." }),
    }),
  });
  const result = await requestProjectContext(listener, {
    id: "test-extension",
    tab: { id: 4 },
    url: "https://gemini.google.com/app",
  });

  assert.equal(result.ok, false);
  assert.match(result.error, /Run `code-exec bundle` first/);
});

test("background sends an answer and a commit only for their own job", async () => {
  const sent = [];
  const listener = createBackgroundWorker({
    fetchImpl: async (url, options) => {
      sent.push([new URL(url).pathname, options.method, JSON.parse(options.body)]);
      return { ok: true, text: async () => "{}" };
    },
  });
  const sender = { id: "test-extension", tab: { id: 4 }, url: "https://gemini.google.com/app/abc" };
  const send = (message, from = sender) => new Promise((resolve) => { listener(message, from, resolve); });
  await send({ type: "CODE_EXEC_ANSWER", jobId: "j1", answer: "once", extra: "ignored" });
  await send({ type: "CODE_EXEC_COMMIT", jobId: "j1", message: "Fix it" });
  const refused = await send({ type: "CODE_EXEC_ANSWER", jobId: "j1", answer: "once" }, { ...sender, url: "https://example.com/" });

  assert.equal(refused.ok, false);
  assert.deepEqual(sent, [
    ["/approve", "POST", { job_id: "j1", answer: "once" }],
    ["/commit", "POST", { job_id: "j1", message: "Fix it" }],
  ]);
});

test("a test that prints its own panel is still listed with its result", () => {
  const output = [
    "test_cli_fetch (tests.test_lazy.TestLazy.test_cli_fetch) ... ╭─ ✓ Context Fetched ──╮",
    "│   ✓ 1/3  not a step    │",
    "╰────────────────────────╯",
    "ok",
    "test_other (tests.test_lazy.TestLazy) ... FAIL",
    "",
    "======================================================================",
    "FAIL: test_other (tests.test_lazy.TestLazy)",
    "----------------------------------------------------------------------",
    "AssertionError: 1 != 2",
    "",
    "----------------------------------------------------------------------",
    "Ran 2 tests in 0.001s",
    "",
    "FAILED (failures=1)",
  ].join("\n");
  assert.deepEqual(listTests(output), [
    { name: "cli fetch", group: "TestLazy", status: "pass", detail: "" },
    { name: "other", group: "TestLazy", status: "fail", detail: "AssertionError: 1 != 2" },
  ]);
});

test("pytest and node results are listed with the reason of a failure", () => {
  const pytest = [
    "tests/test_a.py::TestA::test_one PASSED   [ 50%]",
    "tests/test_a.py::TestA::test_two FAILED   [100%]",
    "=================== FAILURES ===================",
    "________________ TestA.test_two ________________",
    "E   assert 1 == 2",
    "=========== short test summary info ============",
    "FAILED tests/test_a.py::TestA::test_two - assert 1 == 2",
    "========= 1 failed, 1 passed in 0.02s ==========",
  ].join("\n");
  assert.deepEqual(listTests(pytest).map((test) => [test.name, test.status, test.detail]),
    [["one", "pass", ""], ["two", "fail", "E   assert 1 == 2"]]);

  const node = "✔ adds (1.2ms)\n✖ breaks (0.4ms)\nℹ pass 1\nℹ fail 1\n\n✖ failing tests:\n\n✖ breaks (0.4ms)\n  Error: no";
  assert.deepEqual(listTests(node).map((test) => [test.name, test.status, test.detail]),
    [["adds", "pass", ""], ["breaks", "fail", "Error: no"]]);
  assert.deepEqual(listTests("✔ built the app"), []);
});

test("a run is remembered per chat and plan, newest first", () => {
  assert.equal(chatId("/u/1/app/abc"), "app/abc");
  assert.equal(chatId("/gem/helper/abc"), "gem/helper/abc");
  assert.equal(chatId("/app"), "");
  assert.equal(planKey("/app/abc", "RUN x\n"), planKey("/u/0/app/abc", "RUN x"));
  assert.notEqual(planKey("/app/abc", "RUN x"), planKey("/app/other", "RUN x"));

  const record = (id, state) => ({ id, state, diff: "", error: "", payload: "", items: [{ type: "command", output: "x".repeat(70000) }] });
  let runs = addRecord([], record("a", "started"));
  runs = addRecord(runs, record("b", "ok"));
  runs = addRecord(runs, record("a", "ok"));
  assert.deepEqual(runs.map((run) => [run.id, run.state]), [["a", "ok"], ["b", "ok"]]);
  assert.ok(runs[0].items[0].output.length < 61000);
  for (let i = 0; i < 90; i += 1) runs = addRecord(runs, record("n" + i, "ok"));
  assert.equal(runs.length, 40);
});

test("test summaries come from unittest, pytest and node", () => {
  assert.deepEqual(summarizeTests("Ran 1 test in 0.1s\n\nOK"), { ok: true, text: "1 test passed", time: "0.1s" });
  assert.deepEqual(
    summarizeTests("Ran 5 tests in 0.1s\n\nFAILED (failures=1, errors=2, expected failures=1)"),
    { ok: false, text: "3 failed of 5 tests", time: "0.1s" },
  );
  assert.deepEqual(summarizeTests("== 1 failed, 3 passed in 0.12s =="), { ok: false, text: "1 failed, 3 passed", time: "0.12s" });
  assert.deepEqual(summarizeTests("ℹ pass 4\nℹ fail 0"), { ok: true, text: "4 passed", time: "" });
  assert.equal(summarizeTests("hello"), null);
});

test("output lines are colored by meaning", () => {
  assert.equal(classifyLine("AssertionError: 1 != 2"), "bad");
  assert.equal(classifyLine("test_a ... ok"), "good");
  assert.equal(classifyLine("----------------"), "rule");
  assert.equal(classifyLine("errors are described here"), "");
});

const planChanges = (...lines) => parsePlanPreview(lines.join("\n")).ops.map((op) => ({
  target: op.target,
  stats: [op.added, op.removed],
  rows: op.changes.map((change) => diffChange(op.cmd, change).map((row) => ({ same: " ", add: "+", del: "-" })[row.type] + row.text)),
}));

test("plan preview shows only the lines an EDIT really changes", () => {
  assert.deepEqual(planChanges(
    "EDIT a.py", "SEARCH <<<", "def f():", "    return 1", ">>>", "REPLACE <<<", "def f():", "    x = 2", "    return x", ">>>",
    "SEARCH <<<", "old", ">>>", "REPLACE <<<", ">>>",
  ), [{
    target: "a.py", stats: [2, 2],
    rows: [[" def f():", "-    return 1", "+    x = 2", "+    return x"], ["-old"]],
  }]);
});

test("plan preview reads markers, ranges, conflict blocks and plain content", () => {
  assert.deepEqual(planChanges(
    "INSERT_AFTER a.py", "MARKER <<<", "RUN is only text here", ">>>", "CONTENT <<<", "new", ">>>",
    "INSERT_BEFORE a.py", "MARKER <<<", "anchor", ">>>", "CONTENT <<<", "new", ">>>",
    "EDIT_RANGE b.py 2-2", "EXPECT <<<", "a", ">>>", "REPLACE <<<", "b", ">>>",
    "EDIT c.py", "<<<<", "a", "====", "b", ">>>>",
    "CREATE d.py", "<<<", ">>> prompt", ">>>", "still content", ">>>",
    "APPEND e.py", "tail", "END_OF_FILE",
    "RUN pytest",
  ), [
    { target: "a.py", stats: [1, 0], rows: [[" RUN is only text here", "+new"]] },
    { target: "a.py", stats: [1, 0], rows: [["+new", " anchor"]] },
    { target: "b.py 2-2", stats: [1, 1], rows: [["-a", "+b"]] },
    { target: "c.py", stats: [1, 1], rows: [["-a", "+b"]] },
    { target: "d.py", stats: [3, 0], rows: [["+>>> prompt", "+>>>", "+still content"]] },
    { target: "e.py", stats: [1, 0], rows: [["+tail"]] },
    { target: "pytest", stats: [0, 0], rows: [] },
  ]);
});

test("a block still being written is not shown as a deletion", () => {
  const { ops, openBlock } = parsePlanPreview("EDIT a.py\nSEARCH <<<\nold line");
  assert.equal(openBlock, true);
  assert.equal(ops[0].removed, 0);
});

test("the edited words of a line are marked", () => {
  const rows = diffChange("EDIT", { before: ["total = price * 2"], after: ["total = price * 30"] });
  assert.deepEqual(rows.map((row) => row.text.slice(...row.mark)), ["2", "30"]);
});
