// Reads the output of unittest, pytest, node --test and Jest-style runners.
(() => {
  const plural = (count, word) => count + " " + word + (count === 1 ? "" : "s");

  // { ok, text } from the runner's own summary; null when the output is not a test run.
  function summarizeTests(output) {
    const ran = /^Ran (\d+) tests? in ([\d.]+s)/m.exec(output);
    if (ran) {
      const failed = /^FAILED \((.+)\)/m.exec(output);
      const total = plural(Number(ran[1]), "test");
      if (!failed) return /^OK\b/m.test(output) ? { ok: true, text: total + " passed", time: ran[2] } : null;
      const bad = [...failed[1].matchAll(/(?:^|, )(?:failures|errors)=(\d+)/g)]
        .reduce((sum, match) => sum + Number(match[1]), 0);
      return { ok: false, text: (bad ? bad + " failed of " : "Failed · ") + total, time: ran[2] };
    }
    const pytest = /^=*\s*((?:\d+ [a-z]+(?:, )?)+) in ([\d.]+s)/m.exec(output);
    if (pytest && /passed|failed|error/.test(pytest[1])) {
      return { ok: !/failed|error/.test(pytest[1]), text: pytest[1], time: pytest[2] };
    }
    const pass = /^(?:ℹ|#) pass (\d+)/m.exec(output);
    const fail = /^(?:ℹ|#) fail (\d+)/m.exec(output);
    if (pass && fail) {
      const bad = Number(fail[1]);
      return { ok: !bad, text: bad ? bad + " failed, " + pass[1] + " passed" : pass[1] + " passed", time: "" };
    }
    const jest = /^\s*Tests:?\s+(.*\d+ (?:passed|failed).*)$/m.exec(output);
    if (jest) return { ok: !/failed/.test(jest[1]), text: jest[1].trim(), time: "" };
    return null;
  }

  // "test_reads_the_file" -> "reads the file".
  function readableName(name) {
    if (/\s/.test(name)) return name;
    return name.replace(/^test_?/, "").replace(/_+/g, " ").trim() || name;
  }

  const STATUS = {
    ok: "pass", PASSED: "pass", XFAIL: "pass", "expected failure": "pass",
    FAIL: "fail", FAILED: "fail", ERROR: "fail", XPASS: "fail", "unexpected success": "fail",
    SKIPPED: "skip",
  };
  const statusOf = (word) => STATUS[word] || (word.startsWith("skipped") ? "skip" : "");
  const UNITTEST_STATUS = "ok|FAIL|ERROR|expected failure|unexpected success|skipped .*";
  const UNITTEST_START_RE = /^(\w+) \(([\w.<>]+)\)/;
  const UNITTEST_END_RE = new RegExp("(?:^|\\.\\.\\. )(" + UNITTEST_STATUS + ")$");
  const UNITTEST_DETAIL_RE = /^(FAIL|ERROR): (.+?) \(([\w.<>]+)\)/;
  const PYTEST_RE = /^(\S+?)::(\S.*?) (PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b/;
  const PYTEST_DETAIL_RE = /^_{3,} (.+?) _{3,}$/;
  const MARK_RE = /^\s*(✔|✓|✖|✕|×|﹣|○)\s+(.+?)(?: \(?[\d.]+ ?m?s\)?)?$/;

  // [{ name, group, status: "pass" | "fail" | "skip", detail }], only for the tests the runner names.
  function listTests(output) {
    if (!summarizeTests(output)) return [];
    const tests = new Map();
    const lines = output.split("\n");
    let pending = null;
    let detail = null;

    const add = (id, name, group, status) => {
      const known = tests.get(id);
      if (known) {
        if (status === "fail") known.status = "fail";
        return known;
      }
      const test = { name: readableName(name), group, status, detail: [] };
      tests.set(id, test);
      return test;
    };
    // Python 3.11 repeats the method at the end of the path, older versions do not.
    const unittestId = (name, path) => {
      const owner = path.endsWith("." + name) ? path.slice(0, -name.length - 1) : path;
      return { id: owner + "." + name, group: owner.split(".").pop() };
    };

    lines.forEach((line) => {
      const failure = UNITTEST_DETAIL_RE.exec(line);
      if (failure) {
        const { id, group } = unittestId(failure[2], failure[3]);
        detail = add(id, failure[2], group, "fail").detail;
        pending = null;
        return;
      }
      const pytestFailure = PYTEST_DETAIL_RE.exec(line);
      if (pytestFailure) {
        const parts = pytestFailure[1].split(".");
        const name = parts.pop();
        const id = [...tests.keys()].find((key) => key.endsWith("::" + [...parts, name].join("::")));
        detail = add(id || pytestFailure[1], name, parts.join("."), "fail").detail;
        return;
      }
      if (/^={3,}/.test(line) || (detail && detail.length && /^-{20,}$/.test(line))) {
        detail = null;
        return;
      }
      if (detail) {
        if (!/^-{20,}$/.test(line)) detail.push(line);
        return;
      }

      const start = UNITTEST_START_RE.exec(line);
      if (start) pending = { name: start[1], ...unittestId(start[1], start[2]) };
      // A test may print between its name and its result.
      const end = pending && UNITTEST_END_RE.exec(line);
      if (end) {
        add(pending.id, pending.name, pending.group, statusOf(end[1]));
        pending = null;
        return;
      }
      if (start) return;
      const pytest = PYTEST_RE.exec(line);
      if (pytest) {
        const path = pytest[2].split("::");
        const name = path.pop();
        add(pytest[1] + "::" + pytest[2], name, path.join(".") || pytest[1].split("/").pop(), statusOf(pytest[3]));
        return;
      }
      const mark = MARK_RE.exec(line);
      if (mark && !/^failing tests:?$/.test(mark[2])) {
        const status = /[✔✓]/.test(mark[1]) ? "pass" : /[﹣○]/.test(mark[1]) ? "skip" : "fail";
        const repeated = tests.has(mark[2]);
        const test = add(mark[2], mark[2], "", status);
        // node repeats the failed tests at the end, this time with the reason.
        if (repeated && status === "fail") detail = test.detail;
      }
    });
    return [...tests.values()].map((test) => ({ ...test, detail: test.detail.join("\n").trim() }));
  }

  function classifyLine(line) {
    if (/^\s*[=\-─_]{8,}\s*$/.test(line)) return "rule";
    if (/^\s*(FAIL|FAILED|ERROR|✖|✗|not ok)(?=[\s:(]|$)|^E {2,}|^(\w+\.)*\w*(Error|Exception)\b|\.\.\. (FAIL|ERROR)$/.test(line)) return "bad";
    if (/^\s*(OK|PASS|PASSED|ok|✔|✓)(?=[\s:(]|$)|\.\.\. ok$/.test(line)) return "good";
    if (/^\s*(File "|at |Traceback )/.test(line)) return "dim";
    return "";
  }

  const api = { summarizeTests, listTests, classifyLine };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else globalThis.CodeExecTests = api;
})();
