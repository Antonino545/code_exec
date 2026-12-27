<p align="center">
  <img src="extension/icons/icon.svg" width="96" alt="code-exec icon">
</p>

<h1 align="center">code-exec</h1>

<p align="center">Apply the code changes your AI proposes, from the chat to your project.</p>

Deterministic, local-first code executor for AI-generated plans. Chat with Gemini (via the local bridge and Chrome extension) or use any AI chat from the terminal: `code-exec` validates and previews plans, applies file edits, runs sandboxed checks, supports rollback (`undo`), and scopes commits. No API tokens or autonomous cloud agents required.

## Quick start (Gemini + extension)

**1. Install**

macOS and Linux:

```bash
curl -fsSL https://raw.githubusercontent.com/Antonino545/code_exec/main/install.sh | bash
```

Windows (PowerShell):

```powershell
irm https://raw.githubusercontent.com/Antonino545/code_exec/main/install.ps1 | iex
```

**2. Load the extension** (once). Get this repository, open `chrome://extensions`, turn on **Developer mode**, choose **Load unpacked** and select the `extension/` folder.

**3. Add the [code-exec skill](https://gemini.google.com/customize/skills/d/18Cfp-WdiZdsnApekEtNapHo61Mf5gkR9?usp=sharing) to Gemini** (once), so it writes plans in the right format.

4. **Start the local bridge** inside your project:
   ```bash
   code-exec serve
   ```
   Copy the token it prints into the extension popup (once), then **Save and check**.

   Or let the guided setup page do it (macOS, Windows and Linux), which the installer also offers:
   ```bash
   code-exec setup
   ```
   It shows how to add the extension, turns on the server at login and copies the token. Then choose your folder with **Select Project** in the popup. Linux needs `zenity` or `kdialog` for the folder window. Without the page: `code-exec autostart install | status | uninstall`. After `code-exec update`, run `autostart install` again to restart the server.

5. **In Gemini**, click **Add context** to attach a project bundle and insert `@code-exec `, then review and **Apply** plans from the chat toolbar.

### Review & execution loop

Every step is listed before anything touches your files. Click a step to see what it changes.

<p align="center">
  <img src="docs/images/serve-plan.png" width="720" alt="A plan in the chat: edit, append, run tests and commit, with an Apply button">
</p>

- **Results & actions**: live SSE output, test summaries, rollback, and scoped commits.
  <p align="center">
    <img src="docs/images/serve-result.png" width="720" alt="The applied plan: edited files, 2 tests passed, and the commit button">
  </p>
  <sub>Screenshots show the extension and local server against a test harness representing Gemini.</sub>

| Action | Behavior |
|---|---|
| **Add context** | Exports/attaches project context and prefills `@code-exec `. |
| **Apply** | Runs preflight checks, executes the plan, and streams step/test output. |
| **Approve / Deny** | `Yes, run it`, `Yes, don't ask again`, or `No` (10-minute approval timeout). |
| **Commit** | Commits only files touched by the plan; never pushes. |
| **Undo** | Restores the previous backup snapshot after confirmation. |
| **Send / Copy for Gemini** | Sends or copies formatted results/diagnostics back to the chat. |

Privacy & local scope:

- Your drafts are never sent for you, unless you turn on **Auto-send** in the popup.
- The server listens on this computer only, answers only to `127.0.0.1` or `localhost`, and requires the token. The page's own scripts cannot approve commands, commit or read your project context.
- The last 40 runs are saved in your browser only.

## Guardrails & approvals

- **Runs without asking:** file changes that `code-exec undo` can restore, and recognised tests, linters and builds.
- **Asks:** network and package installs, commands that delete, move or rewrite files, git changes, unrecognised commands, shell syntax, folder deletes, and edits to files tools run automatically (`.husky/`, `.envrc`, `.code-exec-verify`, ...).
- **Never commits on its own:** a plan's `COMMIT` always asks first, and `--yes` leaves it uncommitted. It never pushes.
- **Watch mode** applies safe changes from any plan you copy: copy only plans you have read, or preview them first with `code-exec preview`.

Commands that run without asking are sandboxed: no network, writes only to the project and temp folders, no access to credential folders such as `~/.ssh`. This needs `sandbox-exec` (macOS) or `bwrap` (Linux); without it, and on Windows, they ask. A sandboxed command can still change files inside the project, and `undo` does not reverse that. If a test needs the network, run it yourself in the terminal.

Without a terminal, for example in a script, a plan is applied only with `--yes`.

Forbidden commands and protected files always stay blocked. "Don't ask again" is offered only for unrecognised commands, is saved per project in `~/.config/code_exec/settings.json`, and matches the exact command line. `--yes` skips plan confirmation only; it does not approve risky `RUN` commands or commit.

## CLI & other AI tools

Copy the AI's reply, then:

```bash
code-exec apply    # apply the plan in your clipboard
code-exec undo     # revert it
code-exec -p       # copy the instructions to paste into any AI chat
code-exec          # menu with everything else
```

For Claude Code, `cp -r skills/code-exec ~/.claude/skills/` installs the skill.

## Documentation

- [Beginner's guide](GUIDE.md)
- [Reference](docs/REFERENCE.md): all commands, plan syntax, matching, security, themes
