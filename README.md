# CODE-EXEC

A deterministic, atomic local code executor and guardrailed runtime designed for AI coding workflows.

`code-exec` provides an agentic execution workflow without paying for expensive autonomous coding subscriptions or API tokens. You can chat with any AI model or web interface (Claude, ChatGPT, Gemini, local LLMs), copy the AI's response to your clipboard, and let `code-exec` automatically isolate the plan, validate consistency, sandbox shell executions, apply changes, and commit files atomically.

```text
  ____ ___  ____  _____   _______  _______ ____ 
 / ___/ _ \|  _ \| ____| | ____\ \/ / ____/ ___|
| |  | | | | | | |  _|   |  _|  \  /|  _| | |   
| |__| |_| | |_| | |___  | |___ /  \| |___| |___
 \____\___/|____/|_____| |_____/_/\_\_____|\____|
  Local Deterministic Coding Agent  v1.3
```

---

## Key Highlights
- **Full AI Response Extraction**: Copy the *entire* conversational response. `code-exec` extracts the executable ````code_exec```` block and automatically ignores conversational prose, markdown headers, and unrelated code snippets.
- **Permission Modes**: `auto` (default) applies safe, reversible changes and sandboxed tests without asking; risky operations need approval and dangerous ones are blocked. `ask` and `plan` are also available.
- **Persistent Rollback (`undo`)**: Retains project-local transaction journals and file snapshots under `.code_exec/backups/`, enabling full rollback via `code-exec undo`.
- **Pre-Execution Diff Preview**: Inspect formatted unified diffs before confirming with `--diff` or by pressing `v` at the confirmation prompt.
- **Stale Preview Protection**: Cached edit and insertion positions are reused only for the exact content that was validated. Changed content stops the plan with `STALE_FILE`; fetch current content and rebuild the plan.
- **Sensitive Credential Protection**: Blocks accidental modification or deletion of secrets, environment files, and CI workflows (`.env*`, `*.pem`, `*.key`, `id_rsa`, `.github/workflows/*`).
- **Atomic Consistency Checks & Identity Protection**: Catches conflicting or duplicate file modifications, self-nesting moves, and same-path operations before touching disk.
- **Interactive TUI & Visual Indicators**: Claude Code-inspired typography, responsive boxed menus, folder tree visualizer, colorized diff previewer, and live animated searching indicators during pattern matching.
- **Multi-Tier Intelligent Matcher**: 8-tier engine supporting whitespace/indentation tolerance, JSX normalization, token-aware structural matching for Python and JS/TS, fuzzy similarity matching, and boundary anchors that locate long blocks before checking every line.
- **Pattern-Based File Management**: Glob and regex pattern matching support for `MOVE` and `COPY` operations (e.g., `MOVE test* -> tests` or `MOVE regex:^temp_.* -> /tmp`).
- **Ambiguous Match Diagnostics**: Reports exact line numbers and candidate ranges when a search block matches multiple times, allowing immediate anchor refinement.
- **Scoped Git Commits**: After you confirm a plan's `COMMIT`, stages and commits *only* the specific files modified by the plan, leaving other untracked or modified files in your repo untouched.

---

## Installation & Setup

### Automatic One-Line Installation

#### macOS & Linux
Run via `curl`:
```bash
curl -fsSL https://raw.githubusercontent.com/Antonino545/code_exec/main/install.sh | bash
```

Or from a local clone of this repository:
```bash
./install.sh
```

#### Windows (PowerShell)
Run via `irm`:
```powershell
irm https://raw.githubusercontent.com/Antonino545/code_exec/main/install.ps1 | iex
```

Or from a local clone:
```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

---

### Manual Package Installation

`code-exec` also provides a standard `pyproject.toml` configuration:

```bash
# Using pipx (isolated global CLI)
pipx install .

# Or using uv
uv tool install .

# Or editable local development install
pip install -e .
```

---

## Usage

### 1. Interactive Menu
When you run `code-exec` without arguments in an interactive shell, it launches the card menu:

```zsh
code-exec
```

```text
│  1  Copy project        paste into your AI chat      │
│  2  Copy instructions   paste into your AI chat      │
│  3  Apply AI reply      from your clipboard          │
│  4  Preview only        no files changed             │
│  5  Undo                revert the last plan         │
│  6  Watch clipboard     apply plans as you copy      │
│  7  Commit message      copy a diff prompt           │
│  h  Help                all commands and options     │
│  q  Exit                                             │
```

On a terminal, move with the arrow keys and press Enter, or press the shortcut shown (`:` to type a command). The plan review uses the same keys: `y` apply, `d` diff, `t` tree, `n` or Esc to cancel. Enter alone never approves a plan.

Set `CODE_EXEC_PLAIN=1` for typed prompts (screen readers, unusual terminals), `CODE_EXEC_ASCII=1` to avoid box-drawing characters, and `NO_COLOR=1` to turn colours off. Pipes and CI use typed prompts automatically.

### 2. Direct CLI Execution
You can bypass the menu for instant automation:

```zsh
# Apply plan directly from clipboard
code-exec apply

# Clipboard Watch Mode: listen in background with system notifications (Success/Okay, Error/Not Okay)
code-exec watch
# Or short flag: code-exec -w (use --no-notify to disable desktop alerts)

# Install shell autocompletions for active shell (Zsh, Bash, Fish)
code-exec --install-completions

# Inspect proposed unified diff before execution
code-exec apply --diff

# Revert the most recently applied plan
code-exec undo

# Copy git diff prompt to clipboard for AI commit generation
code-exec -c

# Export single-file compact context bundle (auto-copies to clipboard!)
# Binary files are skipped; above 1 MB it lists what is heavy and offers
# to leave it out from then on. Everything it writes goes in .code_exec/:
#   PROJECT_CONTEXT.md, ignore (what you left out), ignored_files.txt (what was skipped)
# .gitignore and a .code-exec-ignore of your own apply as well
code-exec bundle

# Test files are listed by path only; outline them too when working on tests
code-exec bundle --with-tests
# Or short flag: code-exec -b

# Validate plan without touching files
code-exec --dry-run

# Syntax and delimiter validation only (no filesystem checks)
code-exec --check

# Visual directory tree preview of proposed changes
code-exec --tree

# Apply immediately without confirmation prompt
code-exec --yes

# Read plan from a file instead of clipboard
code-exec --file plan.txt

# Pipe instructions via stdin
cat plan.txt | code-exec --file - --yes
```

### 3. Teach your AI the plan format

**Install the skill once (recommended):**

- **Gemini:** open the [code-exec skill](https://gemini.google.com/customize/skills/d/18Cfp-WdiZdsnApekEtNapHo61Mf5gkR9?usp=sharing) and add it.
- **Claude Code:** `cp -r skills/code-exec ~/.claude/skills/`
- **Claude (web or desktop):** zip the `skills/code-exec` folder and upload it in the skills settings.

The skill file is [`skills/code-exec/SKILL.md`](skills/code-exec/SKILL.md). It is the only instructions file: edit it directly.

**No skills in your AI? Copy the prompt (`-p`):**
Copy the system instructions from `SKILL.md` straight to your clipboard so you can paste (`⌘V`) them into any AI chat:

```zsh
code-exec -p
```

---

## Supported Plan Commands

The AI can analyze and explain its reasoning in plain text outside the code block. Inside the code block, list the operations followed by an optional `COMMIT`:

| Command | Syntax | Description |
| :--- | :--- | :--- |
| `CREATE` | `CREATE path <<< content >>>` | Creates a new file. Fails if the file already exists. |
| `EDIT` | `EDIT path SEARCH <<<...>>> REPLACE <<<...>>>` | Surgically replaces a unique code anchor. |
| `EDIT_RANGE` | `EDIT_RANGE path start-end EXPECT <<<...>>> REPLACE <<<...>>>` | Replaces exact inclusive lines only when current text still matches; rejects stale ranges. |
| `PATCH` | `PATCH path <<< unified diff >>>` | Applies unified diff with line-drift tolerance. |
| `DELETE` | `DELETE path` | Removes a file or directory safely. |
| `MOVE` | `MOVE src -> dst` | Moves a file or directory. Supports glob (`test*`) and regex (`regex:...`). |
| `COPY` | `COPY src -> dst` | Copies a file or folder. Supports glob (`test*`) and regex (`regex:...`). |
| `RENAME` | `RENAME src -> dst` | Renames a file or folder. |
| `MKDIR` | `MKDIR path` | Creates a directory path recursively. |
| `APPEND` | `APPEND path <<< content >>>` | Appends content to the end of a file. |
| `PREPEND` | `PREPEND path <<< content >>>` | Prepends content to the start of a file. |
| `INSERT_BEFORE` | `INSERT_BEFORE path MARKER <<<...>>> CONTENT <<<...>>>` | Inserts content immediately before an anchor. |
| `INSERT_AFTER` | `INSERT_AFTER path MARKER <<<...>>> CONTENT <<<...>>>` | Inserts content immediately after an anchor. |
| `REPLACE_SYMBOL` | `REPLACE_SYMBOL path:Symbol <<< ... >>>` | Replaces a whole function, method or class by name (Python, JS/TS, Java, C/C++/C#, Go, Rust, Swift, Kotlin, PHP, Scala, Dart, Ruby). Refuses when the name is ambiguous or its end is unclear. |
| `FETCH` | `FETCH path[:start-end]` | Loads requested file or line range to clipboard for lazy context. |
| `RUN` | `RUN shell command` | Runs a whitelisted or user-approved sandboxed command. |
| `COMMIT` | `COMMIT message` | Scoped commit staging only modified files. |

> **Note on Block Delimiters**: `<<<` can be placed either on its own line or inline immediately after the instruction/keyword (e.g. `CREATE path <<<`).

---

## Intelligent Matching Engine

The search and replace engine (`code_exec_matcher.py`) executes through an 8-tier fallback pipeline to handle formatting drift without false positives:

1. **Exact Substring Match**: Verifies byte-for-byte fidelity.
2. **Trailing Whitespace / CRLF Tolerance**: Normalizes line-end discrepancies and trailing space.
3. **Indentation Tolerance**: Strips common leading indentation when code blocks are shifted inside functions or classes.
4. **Harmless Whitespace Collapsing**: Collapses internal runs of spaces and tabs.
5. **JSX / HTML Normalization**: Matches attributes with mixed quotes (`'` vs `"`), whitespace variations, and self-closing tags (`/>`).
6. **Token-Aware Structural Matching**:
   - **Python**: Normalizes string quotes, ignores comments, and drops optional trailing commas in lists/tuples.
   - **JS / TS**: Normalizes quotes, removes comments, and handles optional trailing commas before brackets.
7. **High-Similarity Fuzzy Matching**: Applies a $\ge 90\%$ similar block only when the code is the same apart from spacing, quote style, comment lines and trailing punctuation. If any other content differs, it asks you (interactive) or refuses and shows the current lines.
8. **Boundary Anchors (long blocks)**: A SEARCH block over 30 lines is located by its first and last lines, then every line in between must match (spacing, indentation and quote style aside). A block that differs or skips lines is rejected, never applied.

Line numbers copied into SEARCH/REPLACE (`19 | code`) are removed when the block is not in the file as written. If SEARCH is not found but the new code is already there, the error is `ALREADY_APPLIED` with the line numbers.

---

## Security & Guardrails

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
- **Never commits on its own:** a plan's `COMMIT` always asks first, and `--yes` leaves it uncommitted. It never pushes.
- **Watch mode** applies safe changes from any plan you copy, so use `--mode ask` if you copy plans you have not read.

Commands that run without asking are sandboxed: no network, writes only to the project and temp folders, no access to credential folders such as `~/.ssh`. This needs `sandbox-exec` (macOS) or `bwrap` (Linux); without it, and on Windows, they ask. A sandboxed command can still change files inside the project, and `undo` does not reverse that.

Forbidden commands and protected files stay blocked in every mode. "Don't ask again" is offered only for unrecognised commands, is saved per project in `~/.config/code_exec/settings.json`, and matches the exact command line. `--yes` skips plan confirmation only; it does not approve risky `RUN` commands or commit.


`code-exec` incorporates multi-layered execution safeguards:

1. **Command Whitelisting**:
   - What runs without asking depends on the [permission mode](#permission-modes). Test tools execute project code, so in `auto` mode they run only inside the sandbox.
   - Risky commands require interactive terminal confirmation. `--yes` does not bypass it.
   - Destructive patterns (`rm -rf`, `sudo`, `curl | sh`, `wget`) are strictly blocked.

2. **Network Sandboxing**:
   - Approved custom runs execute the whole shell expression inside the network-restricted wrapper on macOS (`sandbox-exec`) and Linux (`unshare -r -n`). Approved network commands, including package installations and curl, are exempt. Windows proxy settings are best-effort restrictions, not an OS network sandbox.

3. **Protected Paths**:
   - Plans are forbidden from touching `.git`, the project root, environment files (`.env*`), private keys (`*.key`, `*.pem`, `id_rsa`), and CI workflows (`.github/workflows/*`).

4. **Multi-File Consistency Verification**:
   - `preflight()` statically inspects plans for conflicting sequences (e.g. duplicate creations or editing after deletion) before any changes touch your disk.

5. **Damaging Edits**:
   - An edit is refused if the new code stands in for lines with `... existing code ...`, would repeat the lines that follow it, or turns a Python file that parsed into one that does not.

6. **Failure Recovery**:
   - File-operation errors trigger rollback. RUN or verification failure retains earlier changes and prevents the plan's commit. Failed RUNs save recovery manifests, including for CREATE-only plans.
   - `code-exec undo` lists the affected files and asks `[y/N]` first (`--yes` skips the question). It restores journaled file operations, not command side effects. Partial undo retains backups and records completed steps so a retry does not repeat them. If progress could not be recorded safely, undo stops for manual inspection.
   - Clipboard diagnostics state whether no changes were applied, rollback completed, changes remain, or rollback was incomplete. Rebuild the full intended plan after complete rollback; fetch current content and resume unfinished work when changes remain. Recover an incomplete rollback before another executable plan.
   - If recovery information cannot be saved, the tool returns failure, retains available backup data, and reports that undo availability is unconfirmed.

---

## Color Themes

`code-exec` supports custom color themes via environment variables or a configuration file.

### Built-in Themes
- `claude` (Default Anthropic Terracotta `#D97757` and sage green)
- `catppuccin` (Mocha pastel tones)
- `tokyo-night` (Modern dark blue/violet)

### Switching Themes

Per command:
```zsh
CODE_EXEC_THEME=catppuccin code-exec
```

Persisted globally:
```zsh
mkdir -p ~/.config/code_exec
echo "tokyo-night" > ~/.config/code_exec/theme
```
