# code-exec Beginner's Guide

`code-exec` is a deterministic, sandboxed local code executor that turns conversational AI replies into verified file operations without requiring paid IDE plugins or autonomous subscriptions.

---

## 4-Step Core Workflow

```text
 1. Export Context          2. Copy Prompt             3. Chat with AI          4. Run code-exec
 ┌──────────────────────┐   ┌──────────────────────┐   ┌───────────────────┐    ┌────────────────┐
 │  code-exec bundle    │─> │ code-exec -p         │─> │ Paste/attach into │ ──>│   code-exec    │
 │  (auto-copied! 📋)   │   │ (or -p --short)      │   │ AI chat (Cmd+V)   │    │  (apply plan)  │
 └──────────────────────┘   └──────────────────────┘   └───────────────────┘    └────────────────┘
```

1. **Export the clean, token-optimized context**:
   ```bash
   # Single-file bundle (creates PROJECT_CONTEXT.md and auto-copies to clipboard!)
   code-exec bundle

   # Or export as a clean folder with structural skeletons
   code-exec export-context --compact
   ```
2. **Give your AI the instructions.** Install the skill once ([Gemini skill](https://gemini.google.com/customize/skills/d/18Cfp-WdiZdsnApekEtNapHo61Mf5gkR9?usp=sharing), or [`SKILL.md`](skills/code-exec/SKILL.md) for Claude) and skip this step, or copy them to your clipboard:
   ```bash
   code-exec -p
   # Or for smaller/local models:
   code-exec -p --short
   ```
3. **Send to your AI model**:
   Paste the instructions and attach `PROJECT_CONTEXT.md` (or paste with `Cmd+V`) into chat (works with Claude, ChatGPT, Gemini, DeepSeek, and local LLMs), then ask for changes or features.
4. **Copy the AI's reply** and execute it:
   ```bash
   code-exec
   # or run directly:
   code-exec apply
   ```

---

## What Happens When You Run `code-exec`?

Before touching any files on disk, `code-exec` executes several layers of safeguards:

1. **Extraction**: Isolates the plan block and ignores chat greetings, explanations, and unrelated code.
2. **Preflight Simulation**: Simulates the plan in an in-memory virtual filesystem to catch path errors, conflicting writes, and invalid edits before touching disk.
3. **Diff Preview**: Lets you inspect the exact proposed file differences by pressing `v` (view diff) or `t` (view directory tree) before confirming.
4. **Recovery (`undo`)**: Saves recovery information under `.code_exec/backups/`, including for plans that only create files. File-operation failures trigger rollback. RUN or verification failures keep earlier file changes and prevent the plan's commit; use the saved recovery information to undo journaled file operations:
   ```bash
   code-exec undo
   ```
   Commands can have side effects that undo cannot reverse. Failed or partial undo retains backups and records completed steps. If recording progress fails, undo stops for inspection. A recovery-save error means you must inspect current files and retained backup data before assuming undo is available.

Read the **recovery outcome** in the clipboard diagnostic before asking the AI to retry. With no changes or a complete rollback, rebuild the full intended plan. With retained changes, FETCH current files and resume only unfinished work. With incomplete rollback, recover before another executable plan. `STALE_FILE` means content changed since validation or preview: FETCH current content and rebuild the plan.

### Permission modes

| Mode | When you are asked |
|---|---|
| `auto` (default) | Only for risky operations |
| `ask` | Once for every plan |
| `plan` | Never: preview only, nothing changes |

Set a mode with `code-exec mode <name>` (saved), `--mode <name>` (one run) or `CODE_EXEC_MODE`. Without a terminal, the default is not enough to apply a plan: pass `--yes` or choose `auto` explicitly.

In `auto` mode:

- **Runs without asking:** file changes that `code-exec undo` can restore, and recognised tests, linters and builds.
- **Asks:** network and package installs, commands that delete, move or rewrite files, git changes, unrecognised commands, shell syntax, folder deletes, and edits to files tools run automatically (`.husky/`, `.envrc`, `.code-exec-verify`, ...).
- **Commits** the plan's `COMMIT` on its own, unless the repository has git hooks. It never pushes.
- **Watch mode** applies safe changes from any plan you copy, so use `--mode ask` if you copy plans you have not read.

Commands that run without asking are sandboxed: no network, writes only to the project and temp folders, no access to credential folders such as `~/.ssh`. This needs `sandbox-exec` (macOS) or `bwrap` (Linux); without it, and on Windows, they ask. A sandboxed command can still change files inside the project, and `undo` does not reverse that.

Forbidden commands and protected files stay blocked in every mode. "Don't ask again" is offered only for unrecognised commands, is saved per project in `~/.config/code_exec/settings.json`, and matches the exact command line. `--yes` skips plan confirmation only; it does not approve risky `RUN` commands.

---

## Working with Large Projects (Token Saver)

To avoid sending entire multi-megabyte repositories to an LLM:

1. **Export a compact outline**:
   ```bash
   code-exec export-context --compact
   ```
   This generates lightweight skeletons with class/function signatures, saving 80–90% of prompt tokens.
2. **AI Requests Specific Files (`FETCH`)**:
   When the AI needs to inspect exact lines, it responds with:
   ```code_exec
   FETCH src/auth.py:20-60
   ```
3. **Load to Clipboard**:
   Run `code-exec`. It reads the requested range and copies it directly to your clipboard so you can paste it back to the AI.

---

## Common CLI Commands & Shortcuts

| Goal | Command |
| :--- | :--- |
| Interactive launcher menu | `code-exec` |
| Apply plan from clipboard | `code-exec apply` |
| Clipboard Watch Mode (real-time listener) | `code-exec watch` (or `-w`) |
| Install shell completions (Zsh, Bash, Fish) | `code-exec --install-completions` |
| Simulate without modifying files | `code-exec --dry-run` |
| Preview diff before confirmation | `code-exec apply --diff` |
| Revert the previous run | `code-exec undo` |
| Export single-file context bundle (auto-copies) | `code-exec bundle` (or `-b`) |
| Export context folder structure | `code-exec export-context` |
| Copy AI prompt (standard) | `code-exec -p` |
| Copy AI prompt (compact for small LLMs) | `code-exec -p --short` |
| Copy AI instructions with file tree | `code-exec -p --with-tree` |
| Generate Git commit prompt | `code-exec -c` |
| Read plan from file or stdin | `code-exec --file plan.txt` |
| Check syntax only (no disk reads) | `code-exec --check` |
| Target specific project directory | `code-exec -C /path/to/project` |
| Show version number | `code-exec -V` |

---

## Permanent AI Setup: Dedicated Gemini Gem & Custom GPT

Instead of copying instructions (`code-exec -p`) for every new conversation, you can create a dedicated custom persona in Gemini Web or ChatGPT. This permanently locks in the syntax rules so the AI never forgets them, even in long chats.

### Persona Configuration

* **Name**: `Code Exec Assistant`
* **Description**: `Expert full-stack coding assistant that outputs deterministic, executable code_exec plan blocks for instant local CLI execution.`
* **Instructions / System Prompt**:

````markdown
You are an expert software engineer designed to pair with the user's local deterministic coding CLI (`code-exec`).

Whenever you propose code changes, file creations, commands, or file deletions:
1. Provide your high-level thought process and explanation OUTSIDE the code block.
2. Put ALL executable file operations inside ONE single fenced `code_exec` block per response.

### Plan Block Syntax
Always use this exact fence:
```code_exec
COMMAND path [<<< content >>>]
```

### Supported Commands
- `CREATE path <<< content >>>` : Create a new file (fails if file already exists).
- `EDIT path` : Modify an existing file using SEARCH/REPLACE blocks.
- `DELETE path` : Delete a file.
- `FETCH path` or `FETCH path:start-end` or `FETCH path:symbol` : Request full file, line range, or function/class from the repository. Batch all FETCH commands in ONE block.
- `MOVE src -> dst` / `COPY src -> dst` / `RENAME src -> dst`
- `MKDIR path` / `TOUCH path` / `CHMOD path +x`
- `RUN cmd` : What runs without asking depends on the permission mode. Risky commands require approval, even with `--yes`.
- `COMMIT type(scope): message` : Optional Git commit (must be the final line).

### EDIT Block Format (Always use verbatim code)
```code_exec
EDIT src/example.py
<<<<
exact lines from the file to replace
====
new replacement lines
>>>>
```

### Strict Rules to Avoid Errors
- **Never guess code you haven't seen**: If you need to inspect a file or function before making an edit, emit a `FETCH` block first.
- **One unified block**: Consolidate all file edits, creations, and commands into a single `code_exec` block rather than separate blocks per file.
- **Verbatim SEARCH anchors**: Include 3–6 exact, unique lines from the current file so the CLI matches unambiguously. Never use generic lines like `pass`, `return`, or lone brackets.
- **Project-relative paths**: Use clean relative paths (e.g., `src/app.py`). Never prefix with `/`, `~/`, or `../`.
- **No prose inside the block**: Keep comments and chat markdown out of the `code_exec` fence.
- **Recovery-aware retries**: Rebuild the full plan after no changes or complete rollback. If changes were retained, FETCH current content and resume only unfinished work. Recover an incomplete rollback before another executable plan. For STALE_FILE, FETCH and rebuild using current content. Command side effects are not automatically reversed.
````

### How to Save in Your AI Web Interface

#### Google Gemini (Gemini Web)
1. Open [gemini.google.com](https://gemini.google.com).
2. In the left sidebar, click **Explore Gems** (or **Gem Manager**) → **New Gem**.
3. Paste the **Name**, **Description**, and **Instructions** from above.
4. Click **Save**. Open this Gem whenever working on your codebase.

#### OpenAI (ChatGPT Plus)
1. Open [chatgpt.com](https://chatgpt.com).
2. Click **Explore GPTs** → **Create** (top right) → **Configure**.
3. Paste the **Name**, **Description**, and **Instructions**.
4. Set access to **Only me** and click **Save**.

