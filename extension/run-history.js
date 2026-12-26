// What the extension remembers, in this browser only (chrome.storage.local, never synced):
// - runHistory: the last runs, so a reopened chat still shows what was done;
// - chatFolders: the project folder whose context was added to each chat.
(() => {
  const MAX_RUNS = 40;
  const MAX_CHATS = 200;
  const MAX_TEXT = 60000;
  const MAX_TOTAL = 4000000; // chrome.storage.local holds 10 MB

  const clip = (text) => (text.length > MAX_TEXT ? "… start not saved\n" + text.slice(-MAX_TEXT) : text);

  // "/u/1/app/abc" -> "app/abc"; "" in a chat that has no id yet.
  function chatId(pathname) {
    const match = /\/((?:app|gem\/[^/]+)\/[^/]+)\/?$/.exec(pathname);
    return match ? match[1] : "";
  }

  // cyrb53: a short, stable name for a plan, not a security hash.
  function hashText(text) {
    let a = 0xdeadbeef;
    let b = 0x41c6ce57;
    for (let i = 0; i < text.length; i += 1) {
      const code = text.charCodeAt(i);
      a = Math.imul(a ^ code, 2654435761);
      b = Math.imul(b ^ code, 1597334677);
    }
    a = Math.imul(a ^ (a >>> 16), 2246822507) ^ Math.imul(b ^ (b >>> 13), 3266489909);
    b = Math.imul(b ^ (b >>> 16), 2246822507) ^ Math.imul(a ^ (a >>> 13), 3266489909);
    return (4294967296 * (2097151 & b) + (a >>> 0)).toString(36);
  }

  const planKey = (pathname, plan) => chatId(pathname) + "|" + hashText(plan.trim());

  function compactRecord(record) {
    return {
      ...record,
      diff: clip(record.diff),
      error: clip(record.error),
      payload: record.payload.length > MAX_TEXT ? "" : record.payload,
      items: record.items.map((item) => (item.output ? { ...item, output: clip(item.output) } : item)),
    };
  }

  // Newest first. A run replaces its own "started" record.
  function addRecord(records, record) {
    const next = [compactRecord(record), ...records.filter((entry) => entry.id !== record.id)].slice(0, MAX_RUNS);
    while (next.length > 1 && JSON.stringify(next).length > MAX_TOTAL) next.pop();
    return next;
  }

  function get(key, fallback) {
    return new Promise((resolve, reject) => {
      chrome.storage.local.get({ [key]: fallback }, (data) => {
        const error = chrome.runtime.lastError;
        if (error) reject(new Error(error.message));
        else resolve(data[key]);
      });
    });
  }

  function set(key, value) {
    return new Promise((resolve, reject) => {
      chrome.storage.local.set({ [key]: value }, () => {
        const error = chrome.runtime.lastError;
        if (error) reject(new Error(error.message));
        else resolve();
      });
    });
  }

  // One write at a time, so two quick saves do not lose each other's data.
  let queue = Promise.resolve();
  function enqueue(task) {
    const result = queue.then(task);
    queue = result.catch(() => {});
    return result;
  }

  const api = {
    chatId,
    planKey,
    addRecord,
    listRuns: () => get("runHistory", []),
    saveRun: (record) => enqueue(async () => set("runHistory", addRecord(await get("runHistory", []), record))),
    clearRuns: () => enqueue(() => set("runHistory", [])),
    chatFolders: () => get("chatFolders", {}),
    saveChatFolder: (id, root) => enqueue(async () => {
      const folders = await get("chatFolders", {});
      delete folders[id]; // Added again at the end: the oldest go first.
      folders[id] = root;
      await set("chatFolders", Object.fromEntries(Object.entries(folders).slice(-MAX_CHATS)));
    }),
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else globalThis.CodeExecHistory = api;
})();
