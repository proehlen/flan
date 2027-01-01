---
name: flan
description: Load when working in a directory governed by a flan.toml file (Flan task/project management), when the user mentions flan tasks or issues, or when asked to record work against a tracked task. Provides read access to tasks and a limited write path (mark implemented, commit optional) via the flan CLI.
---

# Flan

Flan is a TUI task and project manager. Tasks live in `flan.toml` files
distributed across the filesystem. This skill lets you read tasks and
record work against them **without opening the TUI**.

## Golden rule

**Never hand-edit `flan.toml` files.** They are machine-written only. All
reads and writes go through the `flan` CLI, which enforces the file
format's invariants.

## Discovery

Every directory is governed by exactly one flan file: the nearest
`flan.toml` at or above the current working directory (same rule as
nested git repos). Run all commands from inside the project directory you
are working in — the CLI discovers the governing file automatically. Use
`--dir <path>` to target a different directory.

## Reading tasks

```sh
flan list                  # tasks in the current folder's subtree
flan list --all            # all tasks in the governing file
flan list --json           # machine-readable output
flan list --status new     # filter by status: new|implemented|complete
flan show <task-id>        # full detail: description, status, commit, deps
flan show <task-id> --json
```

Task IDs are UUIDs; the CLI accepts git-style short prefixes (first 8 hex
chars) and errors on ambiguous prefixes.

`flan list` shows a truncated first-line preview of each task's
description under its label. Use `flan show <id>` (or `list --json`) when
you need the full description before starting work.

## Recording work (the only write path)

When you finish work on a task, mark it implemented:

```sh
flan implement <task-id>              # no commit — most common case
flan implement <task-id> <commit-hash> # when the work produced a commit
```

This sets the task's status to `implemented`. The commit hash is
**optional** — many tasks (discussions, investigations, review feedback,
questions answered) produce no commit, and that is fine. Do **not**
create commits, or invent extra work, just to have a hash to record.
Only pass a commit hash when the implementation naturally resulted in one.

If you need to undo it:

```sh
flan restart <task-id>     # back to 'new', preserves the commit
```

**Keep the recorded commit current.** This applies only when a commit
hash was recorded. If you make further commits on the branch after the
initial `flan implement`, re-run `flan implement <id> <latest-commit>`
to point the task at the latest relevant commit. Do this proactively as
part of finishing the work — do not ask the user whether to update it.
The recorded commit should always reflect the final state of the branch
when you report back.

**Never mark a task `complete`.** That transition is reserved for the
human, who does it in the TUI. The CLI intentionally offers no command
for it. Do not attempt to set `complete` by any other means (including
hand-editing the file).

## Typical workflow

1. `flan list` (from the project directory) to find relevant tasks.
2. `flan show <id>` for the full description before starting.
3. Do the work. Commit it in the project's git repo **only if the work
   naturally calls for a commit** — never commit just to satisfy this
   workflow.
4. `flan implement <id> [<commit-hash>]` to record what you did, passing
   the commit hash only if one exists.
5. If you made additional commits after step 4 and a commit hash is
   recorded, re-run `flan implement <id> <latest-commit>` so the task
   always points at the final commit on the branch.
6. Report the task label and short ID back to the user (plus the commit
   hash if one was recorded) so they can review and mark it complete
   themselves.

## Gotchas

- Tasks under a *reference* node live in a child `flan.toml` in that
  subdirectory. If `flan list` doesn't show a task you expect, run it
  from inside that subdirectory instead.
- If no `flan.toml` exists at or above the cwd, the CLI exits with an
  error — don't create one unless the user asks.
- `flan` with no subcommand launches the interactive TUI; always pass a
  subcommand when scripting.
