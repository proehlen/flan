---
name: flan
description: Load when working in a directory governed by a flan.toml file (Flan task/project management), when the user mentions flan tasks or issues, or when asked to record work against a tracked task. Provides read access to tasks and a write path (create tasks, mark implemented, commit optional) via the flan CLI.
---

# Flan

Flan is a TUI task and project manager. Tasks live in `flan.toml` files
distributed across the filesystem. This skill lets you read tasks, create
new tasks, and record work against them **without opening the TUI**.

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

## Listing agents

```sh
flan agents                # list configured agents (id + name)
flan agents --json         # machine-readable output
```

Use this to discover valid agent IDs for authorship and assignment.

## Listing folders/nodes

```sh
flan nodes                 # list all folders/nodes as a tree
flan nodes --json          # machine-readable output
```

Use this to discover available target folders before creating tasks.
The output shows each node's ID, label, kind (root/virtual/real/
reference), filesystem path (for real/reference nodes), and tree
position. The node matching your current directory is marked with
`(cwd matches here)`.

## Creating tasks

When the user asks you to create new flan tasks, use `flan create`:

```sh
# Create a single task
flan create --tasks '[{"label": "Fix the login bug"}]'

# Create multiple tasks with dependencies
flan create --tasks '[
  {"label": "Write tests", "uuid": "a1b2c3d4-..."},
  {"label": "Fix bug", "depends_on": ["Write tests"]}
]'

# Create from a JSON file
flan create --file tasks.json

# Override author/assignee for all created tasks
flan create --tasks '[...]' --author vibe --assignee vibe

# Target a specific folder (defaults to the current directory's node)
flan create --tasks '[...]' --node <node-id>
```

The JSON format accepts an array of task objects. Only `label` is
required; optional fields are `uuid`, `description`, `begin_date`,
`target_date`, `assignee`, `author`, and `depends_on` (which accepts
labels or UUIDs).

### Choosing a target folder

Tasks are created in a **node** (folder) within the flan file. By
default, `flan create` targets the node matching your current working
directory — but this only works if the project directory is a tracked
**real** or **reference** node. If it isn't, tasks silently fall back
to the root node, mixed in with unrelated tasks.

**Before creating tasks, always verify the target:**

1. Run `flan nodes` to see all available folders and which one matches
   your current directory (look for `(cwd matches here)`).
2. If the matched node is the correct project folder, proceed with
   `flan create` (no `--node` needed).
3. If a different node is the right target, pass `--node <id>`
   explicitly.
4. **If no node looks appropriate for the task, stop and ask the
   user** where the task should go. Do not create tasks at the root
   node by default — that usually means the targeting failed silently.

### Choosing an author

When creating tasks, you **must** set the `author` field to identify
yourself. Determine the correct author as follows:

1. **Check the current session's assigned task.** If you were invoked via
   `flan` (e.g. the user pressed `v` on a task assigned to an agent), look
   at that task's "Assigned to" field — use that agent ID as the author.
2. **Match against the agents list.** Run `flan agents` and look for an
   entry that clearly identifies the AI agent you are running as (e.g.
   `vibe` for Mistral Vibe, `claude` for Anthropic Claude).
3. **If neither yields a clear match, stop and ask the user** which agent
   the new tasks should be authored by. Do not guess.

Pass the chosen agent ID via `--author <id>` or per-task via the `author`
field in the JSON.

### Task creation guidelines

- **Keep labels short.** Avoid very long task labels — they are harder to
  scan in the tree view. Put detail in the description instead.
- **Generate your own UUIDs** when creating multiple tasks with
  dependencies between them. This lets you reference tasks by UUID in
  `depends_on` rather than by label, which is more reliable.

## Recording work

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

## Actions reserved for the human (TUI only)

The following actions must **only** be performed by the human user via the
TUI and must not be added to the CLI:

- Deleting and editing tasks
- Changing the status of tasks to anything other than `implemented`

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
