// Reads a code_exec plan, also while it is still being written, and works out what each step changes.
// It follows code_exec_parser.py closely enough for a preview; the server does the real parsing.
(() => {
  const COMMANDS = "CREATE|EDIT|EDIT_RANGE|REPLACE_SYMBOL|REPLACE_ALL|INSERT_BEFORE|INSERT_AFTER|APPEND|" +
    "PREPEND|DELETE|MKDIR|MOVE|COPY|RENAME|PATCH|TOUCH|CHMOD|FETCH|RUN|SSH|COMMIT";
  const OP_RE = new RegExp("^(" + COMMANDS + ")\\s+(.*)$");
  const KEYWORD_RE = /^(SEARCH|REPLACE|MARKER|CONTENT|EXPECT)\s*:?\s*(<{1,5})?$/i;
  const OPEN_RE = /^<{3,}(\s+\S.*)?$/;
  const CLOSE_RE = /^>{3,}(\s+\S.*)?$/;
  const SEPARATOR_RE = /^={3,}$/;
  const OPEN_SUFFIX_RE = /\s*<{3,5}$/;
  const PAIR_COMMANDS = new Set(["EDIT", "REPLACE_ALL", "INSERT_BEFORE", "INSERT_AFTER"]);
  const CONTENT_COMMANDS = new Set(["CREATE", "APPEND", "PREPEND", "PATCH", "REPLACE_SYMBOL"]);
  const MAX_DIFF_CELLS = 250000;

  function skipBlank(lines, i) {
    while (i < lines.length && (!lines[i].trim() || lines[i].trim().startsWith("#"))) i += 1;
    return i;
  }

  // The closer is the first one followed by a keyword, a command or the end: ">>>" can be content.
  function findClose(lines, start) {
    let first = -1;
    for (let k = start; k < lines.length; k += 1) {
      const line = lines[k].trim();
      if (CLOSE_RE.test(line)) {
        const next = skipBlank(lines, k + 1);
        const following = next < lines.length ? lines[next].trim() : "";
        if (!following || KEYWORD_RE.test(following) || OP_RE.test(following) || OPEN_RE.test(following)) return k;
        if (first < 0) first = k;
      } else if (first >= 0 && OP_RE.test(line)) {
        break;
      }
    }
    return first;
  }

  // Block content from line `i`: { lines, next, open }. `open` means the closer has not arrived.
  function readBlock(lines, i, opened) {
    let start = i;
    if (!opened) {
      const j = skipBlank(lines, i);
      if (j < lines.length && OPEN_RE.test(lines[j].trim())) {
        start = j + 1;
        opened = true;
      }
    }
    const end = opened ? findClose(lines, start) : lines.findIndex((line, k) => k >= i && line.trim() === "END_OF_FILE");
    if (end < 0) return { lines: lines.slice(start), next: lines.length, open: true };
    return { lines: lines.slice(start, end), next: end + 1, open: false };
  }

  // Each op: { cmd, target, changes: [{ before, after, marker }], added, removed }. `after` is null
  // until its block starts.
  function parsePlanPreview(text) {
    const lines = (text || "").split("\n");
    const ops = [];
    let current = null;
    let openBlock = false;
    let i = 0;

    const read = (from, opened) => {
      const block = readBlock(lines, from, opened);
      openBlock = block.open;
      i = block.next;
      return block.lines;
    };

    while (i < lines.length) {
      const line = lines[i].trim();
      const op = OP_RE.exec(line);
      if (op) {
        const opened = CONTENT_COMMANDS.has(op[1]) && OPEN_SUFFIX_RE.test(op[2]);
        current = { cmd: op[1], target: (opened ? op[2].replace(OPEN_SUFFIX_RE, "") : op[2]).trim(), changes: [] };
        ops.push(current);
        i += 1;
        if (opened) current.changes.push({ before: [], after: read(i, true) });
        continue;
      }
      if (!current || !line) {
        i += 1;
        continue;
      }

      const keyword = KEYWORD_RE.exec(line);
      const last = current.changes[current.changes.length - 1];
      if (keyword && !CONTENT_COMMANDS.has(current.cmd)) {
        const name = keyword[1].toUpperCase();
        const content = read(i + 1, Boolean(keyword[2]));
        if (name === "MARKER") current.changes.push({ before: [], after: null, marker: content });
        else if (name === "SEARCH" || name === "EXPECT") current.changes.push({ before: content, after: null });
        else if (last && last.after === null) last.after = content;
      } else if (OPEN_RE.test(line) && PAIR_COMMANDS.has(current.cmd)) {
        const content = read(i + 1, true);
        const separator = content.findIndex((entry) => SEPARATOR_RE.test(entry.trim()));
        const first = separator < 0 ? content : content.slice(0, separator);
        const after = separator < 0 ? null : content.slice(separator + 1);
        current.changes.push(current.cmd.startsWith("INSERT")
          ? { before: [], after, marker: first } : { before: first, after });
      } else if (CONTENT_COMMANDS.has(current.cmd) && !current.changes.length) {
        current.changes.push({ before: [], after: read(i, false) });
      } else {
        i += 1;
      }
    }

    ops.forEach((op) => {
      const rows = op.changes.flatMap((change) => diffChange(op.cmd, change));
      op.added = rows.filter((row) => row.type === "add").length;
      op.removed = rows.filter((row) => row.type === "del").length;
    });
    return { ops, openBlock };
  }

  // Line diff: [{ type: "same" | "add" | "del", text }].
  function diffLines(before, after) {
    let start = 0;
    while (start < before.length && start < after.length && before[start] === after[start]) start += 1;
    let tail = 0;
    while (tail < before.length - start && tail < after.length - start &&
      before[before.length - 1 - tail] === after[after.length - 1 - tail]) tail += 1;
    const a = before.slice(start, before.length - tail);
    const b = after.slice(start, after.length - tail);
    const row = (type) => (text) => ({ type, text });
    const middle = [];

    if (a.length * b.length > MAX_DIFF_CELLS) {
      middle.push(...a.map(row("del")), ...b.map(row("add")));
    } else {
      const common = Array.from({ length: a.length + 1 }, () => new Uint32Array(b.length + 1));
      for (let x = a.length - 1; x >= 0; x -= 1) {
        for (let y = b.length - 1; y >= 0; y -= 1) {
          common[x][y] = a[x] === b[y] ? common[x + 1][y + 1] + 1 : Math.max(common[x + 1][y], common[x][y + 1]);
        }
      }
      let x = 0;
      let y = 0;
      while (x < a.length || y < b.length) {
        if (x < a.length && y < b.length && a[x] === b[y]) {
          middle.push({ type: "same", text: a[x] });
          x += 1;
          y += 1;
        } else if (x < a.length && (y >= b.length || common[x + 1][y] >= common[x][y + 1])) {
          middle.push({ type: "del", text: a[x] });
          x += 1;
        } else {
          middle.push({ type: "add", text: b[y] });
          y += 1;
        }
      }
    }
    return [...before.slice(0, start).map(row("same")), ...middle, ...before.slice(before.length - tail).map(row("same"))];
  }

  // Marks the part that differs, as [from, to], in lines that were edited rather than replaced.
  function markEditedParts(rows) {
    for (let i = 0; i < rows.length;) {
      let dels = i;
      while (dels < rows.length && rows[dels].type === "del") dels += 1;
      let adds = dels;
      while (adds < rows.length && rows[adds].type === "add") adds += 1;
      const count = dels - i;
      if (count && adds - dels === count) {
        for (let k = 0; k < count; k += 1) {
          const oldText = rows[i + k].text;
          const newText = rows[dels + k].text;
          const shortest = Math.min(oldText.length, newText.length);
          let head = 0;
          while (head < shortest && oldText[head] === newText[head]) head += 1;
          let tail = 0;
          while (tail < shortest - head && oldText[oldText.length - 1 - tail] === newText[newText.length - 1 - tail]) tail += 1;
          // Whole words read better than single letters.
          while (head > 0 && /\w/.test(oldText[head - 1])) head -= 1;
          while (tail > 0 && /\w/.test(oldText[oldText.length - tail])) tail -= 1;
          const shared = oldText.slice(0, head).trim().length + oldText.slice(oldText.length - tail).trim().length;
          if (shared >= Math.max(oldText.trim().length, newText.trim().length) * 0.3) {
            rows[i + k].mark = [head, oldText.length - tail];
            rows[dels + k].mark = [head, newText.length - tail];
          }
        }
      }
      i = Math.max(adds, i + 1);
    }
    return rows;
  }

  function diffChange(cmd, change) {
    const same = (change.marker || []).map((text) => ({ type: "same", text }));
    // Still being written: the old text is known, the new one is not.
    if (change.after === null) return [...same, ...change.before.map((text) => ({ type: "same", text }))];
    const rows = markEditedParts(diffLines(change.before, change.after));
    return cmd === "INSERT_BEFORE" ? [...rows, ...same] : [...same, ...rows];
  }

  const api = { parsePlanPreview, diffChange };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else globalThis.CodeExecPlan = api;
})();
