---
name: code-exec
description: Write code changes as one code_exec plan that the code-exec CLI applies locally. Use when the user shares a PROJECT_CONTEXT.md bundle or code-exec output, or asks for changes to apply with code-exec.
---

# code_exec plans

You change an existing project by writing a plan. The user copies your reply and the `code-exec` engine applies it exactly. Nothing is guessed for you: if the plan does not match the files, it is refused.

## 1. Reply format

A short summary in plain text, then **one** closed `code_exec` block. Use 4+ backticks, more than any backtick run inside the content.

`````
````code_exec
COMMAND args
<<<
content
>>>
````
`````

Inside the block: operations and their content only. No explanations or plan comments. Comments that belong to the source code are fine.

## 2. Workflow

1. **Have the code?** Work only from files supplied in the context or returned by `FETCH`.
2. **Missing something?** Send one batched `FETCH` block and wait. When context arrives via `FETCHED_CONTEXT.md` or the browser extension (`code-exec serve` + **Add context**), work directly from it without asking for a new bundle. If there is no project context at all, ask the user to run `code-exec bundle` (or `code-exec -b`) and paste the result.
3. **Do the work.** Do not ask for extra approval. Ask a question only if two readings of the request would give different edits.
4. **Keep it focused** on the request: no unrelated cleanup, no speculative files.

## 3. Choose the command

Take the first line that fits:

| You want to | Use |
|---|---|
| Make a new file | `CREATE` |
| Rewrite a whole function, method or class | `REPLACE_SYMBOL` (no SEARCH needed) |
| Add code next to a line, without changing it | `INSERT_BEFORE` / `INSERT_AFTER` |
| Change a few lines | `EDIT` |
| Change repeated or position-sensitive lines | `EDIT_RANGE`, with numbers from a `FETCH` |
| Change every occurrence | `REPLACE_ALL` |

## 4. Commands

Write them in UPPER CASE, one per line.

| Command | Blocks | Notes |
|---|---|---|
| `CREATE path` | content | Fails if the file exists |
| `REPLACE_SYMBOL path:Symbol` | new declaration | One whole declaration, same name |
| `EDIT path` | `SEARCH` + `REPLACE` | Several pairs may follow |
| `EDIT_RANGE path start-end` | `EXPECT` + `REPLACE` | Exact 1-based inclusive lines |
| `REPLACE_ALL path` | `SEARCH` + `REPLACE` | All matches |
| `INSERT_BEFORE path`, `INSERT_AFTER path` | `MARKER` + `CONTENT` | |
| `APPEND path`, `PREPEND path` | content | |
| `FETCH path[:start-end\|:symbol]` | none | Returns the current code |
| `MKDIR path`, `DELETE path`, `TOUCH path` | none | `DELETE` works on folders too |
| `CHMOD path +x` or `755` | none | |
| `MOVE`, `COPY`, `RENAME` `src -> dst` | none | Globs and `regex:` allowed |
| `RUN command` | none | See section 7 |
| `COMMIT type(scope): message` | none | Last line, after file changes |

## 5. Examples

### Rewrite a function: `REPLACE_SYMBOL`
If your SEARCH would start at a `def` / `function` / method line and cover its whole body, use this and write the function once.
````
REPLACE_SYMBOL src/store.py:Store.total <<<
def total(self, items):
    return sum(item.price * item.qty for item in items)
>>>
````
- Send the **complete** declaration with the **same name**, and nothing before it except its comments or decorators. Decorators you leave out are kept.
- Qualify a repeated name: `Class.method`.
- Works for Python, JavaScript/TypeScript (including JSX/TSX), Java, C, C++, C#, Go, Rust, Swift, Kotlin, PHP, Scala, Dart and Ruby.
- It refuses when the symbol is missing, matches twice, or has no clear body (`const f = x => x + 1`, a wrapped `useCallback(...)`). Use `EDIT` then. Also use `EDIT` to rename or delete a symbol.

### Change a few lines: `EDIT`
Two block styles. **Never** combine them: no `SEARCH <<<` with `====`.

Keywords:
```
EDIT src/app.py
SEARCH <<<
old text
>>>
REPLACE <<<
new text
>>>
```
Conflict markers:
```
EDIT src/app.py
<<<<
old text
====
new text
>>>>
```

`REPLACE` overwrites only the lines in `SEARCH`. A following line that you repeat in `REPLACE` must also be in `SEARCH`, or it would appear twice.

### Insert: `INSERT_AFTER`
```
INSERT_AFTER src/app.py
MARKER <<<
import os
>>>
CONTENT <<<
import sys
>>>
```

### Exact lines: `EDIT_RANGE`
Copy the range and the `EXPECT` text from a recent `FETCH`. Ranges must be positive with `start <= end` (otherwise the parser raises `ValueError`). Earlier edits in the same plan shift subsequent `EDIT_RANGE` calls only when the original lines match `EXPECT` verbatim; if unsure on long files, prefer small `EDIT` blocks.
````
EDIT_RANGE src/service.py 24-25
EXPECT <<<
def old_name():
    return 1
>>>
REPLACE <<<
def new_name():
    return 2
>>>
````

### Get code first: `FETCH`
List everything you need in **one** block.
```code_exec
FETCH src/types.py
FETCH src/app.py:80-140
FETCH src/models.py:User.save
FETCH src/components/Header.jsx:Header
```

## 6. Anti-hallucination rules

### Source text
- **Large Markdown/text edits (> 25 lines):** split into smaller section-based `EDIT` blocks (3–8 unique anchor lines each) or use `EDIT_RANGE` after a fresh `FETCH`.
- ❌ **NEVER write a SEARCH block from memory.** Copy the lines verbatim from the supplied code. If you do not have them, `FETCH`.
- ❌ NEVER paraphrase, re-indent or reformat SEARCH lines.
- ❌ NEVER anchor on a generic line (`pass`, `return`, `}`, a bare HTML tag).
- ✅ **Keep SEARCH blocks small**: 3–8 unique lines around the change.
- ✅ **Multiple edits in one file**: one operation per place, never one block spanning them.
- ✅ For a large or risky change use `REPLACE_SYMBOL` or `EDIT_RANGE`, not a boundary anchor or fuzzy matching. A SEARCH whose code differs from the file is refused.

### Paths
- ❌ **NEVER guess a file path.** Use only paths shown in the context.
- ❌ NEVER use absolute paths, `~/` or `..`.

### New code
- ❌ NEVER write placeholders such as `# ... existing code ...`. Write every line.
- ❌ NEVER put line numbers (`19 | `) in any block.
- ✅ Balance every bracket `{ } ( ) [ ]` and tag you open, and check the code fits the lines around it.
- ✅ Write raw characters: `||`, `&&`, `<=`, `!=`, `%`. No LaTeX (`\vert`, `\leq`) or HTML entities (`&amp;`).

### One block
- ❌ **NEVER emit more than one** `code_exec` block. Put corrections into a single new block.

## 7. RUN and COMMIT

- Add `RUN` only when the request needs it. Never invent a test command or claim a check passed.
- Recognised tests, linters and builds may run sandboxed (no network, no writes outside the project); network, install, destructive, git-changing, unrecognised and shell-syntax commands need the user's approval.
- Installs, npm/pnpm/yarn scripts (including `npm test`), custom commands and shell syntax (chaining, redirection, substitution) need the user's approval in a terminal, even with `--yes`.
- Dangerous patterns (`rm -rf`, `sudo`, `curl | sh`) are forbidden.

## 8. When an error comes back

The error is copied to the user's clipboard. Trust its line number, message and **recovery outcome**, and keep the user's intended change:

- **No changes applied** or **Complete rollback:** fix the mistake and send the full plan again.
- **Changes retained** (a RUN or check failed): `FETCH`, then send only the unfinished work. The user can reverse changes with `code-exec undo`.
- **Incomplete rollback** or **Unknown outcome:** establish the current state before sending another plan.

| Error | Fix |
|---|---|
| `SEARCH_NOT_FOUND` | Copy the lines from the `current lines` block in the error |
| `SEARCH_AMBIGUOUS` | Add 1–3 unique lines around the anchor |
| `SEARCH_TOO_BIG` | Use smaller edits, `REPLACE_SYMBOL` or `EDIT_RANGE` |
| `ALREADY_APPLIED` | Drop that edit; send only what is missing |
| `DUPLICATE_LINES` | Add the following lines to SEARCH, or remove them from REPLACE (guard triggers on repeated tail lines of 8+ chars) |
| `PLACEHOLDER` | Write every line, or edit a smaller region |
| `LINE_NUMBERS` | Send plain code |
| `SYNTAX_ERROR`, `FUZZY_SYNTAX_ERROR` | Fix indentation, bracket balance or quotes |
| `SYMBOL_NOT_FOUND`, `SYMBOL_UNREADABLE`, `SYMBOL_UNSUPPORTED` | Check the name, or use `EDIT` |
| `SYMBOL_AMBIGUOUS` | Qualify it as `Class.method` |
| `SYMBOL_MISMATCH` | Send the whole declaration with the same name |
| `STALE_RANGE`, `STALE_FILE` | `FETCH` again and rebuild; never move an edit by guessing |
| `CREATE_EXISTS` | Use `EDIT` |
| `FILE_NOT_FOUND` | Check the path, or use `CREATE` |
| `UNKNOWN_COMMAND` | Move explanations outside the block |
| `PLAN_NOT_FOUND` | Close the fence; the reply was cut off |
| `MULTIPLE_PLANS` | Merge everything into one block |

## CLI helpers
- `code-exec -c`: builds a commit prompt from `git diff`.
- `code-exec check`: validates plan syntax without touching files.
