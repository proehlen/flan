# Flan — Design

A living decision log and spec for **Flan**, a TUI task and project management
tool. Python + [Textual](https://textual.textualize.io/) for the UI; `uv` and a
nix devshell for dependencies.

Decisions recorded here were agreed in design discussion; update this document
when a decision changes.

Roadmap: see [v0.1-plan.md](v0.1-plan.md) for the milestone plan toward the
first usable release.

## Non-goals

- **Hand-editing flan files is unsupported.** Files are machine-written only.
  They remain human-readable for debugging and grepping, but that is not a
  supported interface.

## Core model

### Tasks

- Short label (required)
- Optional long description
- Optional **begin date** — when the task becomes ready to start. A task
  whose begin date is after today is **deferred** (a calculated state,
  not a stored status): it sorts below new tasks and above completed
  tasks, is excluded from folder open-task counts, and is ignored by
  focus mode (treated as not ready to start).
- Optional target date
- Optional dependencies on other tasks (intra-file only — see *Invariants*)
- **Status**: `new` (default) → `implemented` → `complete`
- Optional **commit** reference (hash), recorded when work is implemented
  and the work produced a commit. Editable in the task edit form (TUI) —
  e.g. to correct the hash after cherry-picking produced a new one, or to
  clear it
- Optional **status_changed_at** timestamp (UTC), recorded on every status change
- Optional **assignee** (free-text string), naming who the task is assigned
  to. Rendered in the tree as a `[assignee]` prefix before the label.
  Never validated against the agent master list — any string is valid.
  The logged-in user is always implicitly assignable — they don't need to
  be in the agent master list. They appear in the assignee cycle (`[`/`]`)
  and the task form dropdown automatically.
- Optional **author** (free-text string), recording who created the task.
  Set automatically to the logged-in user on task creation (TUI or import).
  Visible in the task detail panel but not editable. Recurrence successors
  inherit the original task's author. Tasks predating this field (format
  v0) are backfilled with the logged-in user on load.
- Optional **session_id** (free-text string), recording an AI CLI session
  ID against the task. When both a `session_id` is recorded and the AI
  standard action has a `resume_command` configured, pressing `v` on the
  task shows a three-way dialog: Resume runs the resume command (with
  `{session_id}` expanded), New session runs the normal AI command,
  Cancel backs out without running anything. Recorded via
  `flan session <id> <session-id>` (CLI) or the task edit form (TUI).
  Alternatively, the AI action's `generate_session_id` option (see
  *Standard actions*) records a freshly generated UUID automatically
  whenever a new AI session is started from the tree.

### Agents

Each flan file may define a master list of agents via `[[agent]]` entries:

```toml
[[agent]]
id = "vibe"       # short slug; used in [vibe] tree prefix and task assignee
name = "Vibe"     # human-readable display name
```

- Agent IDs must be non-empty and must not contain `[` or `]` (those
  characters would break the tree display format).
- The master list is a convenience for quick assignment — it does not
  restrict what can be entered as an assignee. Tasks may carry any
  free-text assignee value, including values not in the master list.
- **The logged-in user is always implicitly assignable.** They don't need
  to be in the master list. The user identity comes from `getpass.getuser()`
  (the Linux user), overridable via the `user` key in the user-level config
  (`~/.config/flan/config.json`). The current user appears in the assignee
  cycle (`[`/`]`) and the task form dropdown automatically, deduplicated
  against the master list.
- The list is per-file. Reference subtrees have their own agent list in
  their child file; assigning a task in a reference subtree picks from
  that child file's list.
- **Split** copies the parent's agent list into the child file.
  **Merge back** merges the child's agents into the parent (adding any
  that are new).
- In the TUI: `A` opens the agent management modal (add / rename /
  delete). `[` and `]` cycle the selected task's assignee backward /
  forward through unassigned + the current user + the file's agent IDs.
  The task edit form offers an "Assigned to" dropdown populated from the
  master list plus the current user.
- Deleting an agent from the master list does not clear it from tasks
  that reference it — those tasks keep their free-text assignee value.

Statuses track the life of a task. Agents (see *Agent interface*) may move
a task between `new` and `implemented`, optionally recording the commit
hash of the work (many tasks produce no commit, and that is fine); only
the human marks a task `complete`, in the TUI. The commit hash
is preserved across all status transitions — cycling a task through
statuses (e.g. implemented → complete → new → implemented) retains the
original commit hash. The task edit form prefills the current hash, so
leaving the field untouched preserves it across any status change
submitted at the same time; editing or clearing the field overwrites or
removes the hash. In TOML, `status` is omitted when `new` and `commit`
when absent, keeping files clean. `status_changed_at` is recorded whenever
the status changes and is used to sort completed tasks (most recent first);
tasks predating the field have no timestamp and sort to the bottom.

### Nodes (folders)

Tasks are grouped in a hierarchy of nodes. Users can add folders and group
tasks in any manner they like.

| Node kind          | Filesystem path                              | Content lives in                        |
| ------------------ | -------------------------------------------- | --------------------------------------- |
| Root               | implicit — the directory containing the file | this file                               |
| Virtual folder     | none                                         | this file                               |
| Real folder (inline) | yes                                        | this file                               |
| Reference          | yes                                          | child flan file at `<path>/flan.toml`   |

- Exactly one root per file; every other node has a parent.
- Virtual folders are pure grouping. They have no filesystem path and never
  match the current directory.
- A real folder's storage is determined by whether a flan file exists in its
  directory: until one does, its tasks are stored inline in the governing
  (parent) file; once one exists, the node is a reference and its content lives
  in the child file.

### Task IDs

- UUIDs, stored in full (32 hex chars). `uuid7` preferred (time-ordered, so
  tasks sort by creation time); `uuid4` acceptable.
- Displayed shortened, git-style: first **8 hex chars**, auto-lengthened when
  ambiguous within the current view.
- **IDs are infrastructure, not interface.** Users never type them. Dependency
  editing is a fuzzy picker over task *labels*. Short IDs appear in the task
  detail panel, in error/conflict messages, and via a copy-full-ID affordance:
  key `y` in the TUI copies the selected item's full ID to the clipboard
  (OSC 52). Terminal text selection does not work inside the TUI — the app
  captures the mouse — so this keybinding is the copy path; the notification
  shows the short ID as a typeable fallback for terminals without OSC 52.
- IDs are immutable. Renaming a label never changes an ID; identity is
  independent of label and content.
- Rationale over alternatives: sequential IDs collide on merge-back and on git
  merges of flan files; label-derived slugs break on rename; content hashes
  change when the task changes.

## File format

- **TOML**, file named `flan.toml` (working choice; final extension can be
  revisited).
- **Format versioning:** an optional top-level `format_version` integer.
  Version 0 (unspecified — no key present) predates task authorship.
  Version 1 adds the `author` field on tasks. On load, v0 files are
  migrated to v1 by backfilling `author` with the logged-in user on every
  task; the migration is a one-time conversion persisted on next save.
  Future format changes increment the version and add their own migration
  steps.
- **Flat, ID-based encoding — not nested tables.** Moving a subtree between
  files must be a pure data operation, and dependencies reference IDs, not
  positions. Illustrative sketch:

```toml
format_version = 1  # optional; 0 (absent) = pre-authorship, 1 = tasks have author

[[agent]]
id = "vibe"
name = "Vibe"

[[node]]
id = "0194e1a2-6b3c-7def-8a01-23456789abcd"  # root: implicit path = containing directory
kind = "root"
label = "my-project"

[[node]]
id = "0194e1a2-6b3d-7def-8a01-23456789abce"
parent = "0194e1a2-6b3c-7def-8a01-23456789abcd"
kind = "virtual"
label = "Someday"

[[node]]
id = "0194e1a2-6b3e-7def-8a01-23456789abcf"
parent = "0194e1a2-6b3c-7def-8a01-23456789abcd"
kind = "real"
label = "Website"
path = "website"        # relative to this file's directory
source = "inline"       # or "file" once website/flan.toml exists

[[task]]
id = "0194e1a2-6b3f-7def-8a01-23456789abd0"
node = "0194e1a2-6b3e-7def-8a01-23456789abcf"
label = "Draft landing page"
description = "First pass at the copy"
begin_date = 2025-05-01    # optional; after today → task is deferred
target_date = 2025-06-01
depends_on = ["0194e1a2-6b40-7def-8a01-23456789abd1"]
status = "implemented"     # omitted when "new"
commit = "a1b2c3d4e5f6"    # optional; recorded when implemented work produced a commit
status_changed_at = "2025-06-01T12:00:00+00:00"  # UTC timestamp of last status change
assignee = "vibe"          # omitted when unassigned; free text
author = "peter"           # omitted when absent; who created the task
session_id = "abc123"      # omitted when absent; AI session ID for resuming
recurrence_interval = 1    # optional; requires begin_date
recurrence_unit = "weeks"  # "weeks" | "months" | "years"
recurrence_anchor_day = 1  # optional; original day-of-month (months/years only)
recurrence_spawned_id = "0194e1a2-..."  # set when successor is spawned
```

- Reference nodes store only the path; the label always comes from the child
  file's root (falling back to the path when the child is missing). Single
  source of truth, no dual maintenance.
- Paths are stored relative to the containing file's directory (portability);
  flan recomputes them on any move or split.
- Strings are escaped on write (quotes, backslashes, newlines, tabs, carriage
  returns) so any label or description round-trips through save/load.

## Recurring tasks

A task with `recurrence_interval` and `recurrence_unit` set is **recurring**.
When a recurring task is marked **complete**, a successor task is automatically
created:

- **Begin date** = original's `begin_date` + interval. The schedule stays
  anchored to the original begin date, not the completion date — completing
  late doesn't push the schedule out.
- **Target date** (if set) shifts by the same interval, using its own day.
- The successor inherits: label, description, node, assignee, author, recurrence rule.
- The successor starts with status `new` and **no dependencies**.
- `recurrence_spawned_id` on the original records the successor's ID.

**Recurrence requires a begin date.** The recurrence fields in the task form
are disabled until a begin date is entered. The model validates this invariant.

### Anchor day (prevents month-end drift)

For `months` and `years` recurrence, `recurrence_anchor_day` stores the
original day-of-month. Without it, Jan 31 + 1mo → Feb 28 → Mar 28 → Apr 28
(drift). With it, Jan 31 + 1mo → Feb 28 (clamped) → Mar 31 (anchor restored)
→ Apr 30 (clamped) → May 31. The anchor is captured when recurrence is first
configured and inherited by all successors. Weeks don't need an anchor (7-day
intervals never clamp).

### Cycling back from complete

When cycling a completed recurring task back to `new` or `implemented`:

- If the successor has been **modified** (status changed from `new`, or label
  changed), the cycle is **refused** — the user must delete the successor
  manually first.
- If the successor is **unmodified**, a confirmation dialog offers to delete
  it and clear the recurrence link before applying the status change.

The CLI's `flan restart` refuses to restart a completed task that has spawned
a successor (no confirmation dialog available in the CLI).

## File discovery and the governing rule

- Launching `flan` with no arguments in a directory walks up to the nearest
  flan file and opens it.
- **Governing rule:** every directory is governed by exactly one flan file —
  the nearest one at or above it. A flan file governs its own directory tree
  *minus* any subdirectories that have their own flan file. Same mental model
  as nested git repos.
- Current-folder matching: focus the deepest node whose path is a prefix of the
  cwd; if none matches, focus the file's root. Only root and real-folder nodes
  can match — virtual folders have no path.
- A flan file not referenced by any parent is a standalone root. (Future:
  offer to link it into the parent tree.)
- **First run (no file found):** if no flan file exists at or above the
  cwd, the TUI says so and offers to create one in the cwd (key `i`).
  The new file's root is labeled after the directory and can be renamed
  in the UI afterwards. Creation is refused if a flan file already
  exists there.

## Resolution: static, with conflict detection

- The file records explicitly whether a real node's content is `inline` or in a
  child `file` (the `source` field). The runtime does **not** simply check for
  a child file's existence on each load.
- Rationale: dynamic resolution would silently flip a node to read-through if a
  flan file appeared in its directory externally, making inline tasks appear to
  vanish.
- Load-time conflict detection:
  - inline content *and* a child flan file present → conflict state; warn and
    offer adopt/merge/remove options;
  - reference whose child file is missing → "missing" state; offer relink or
    remove;
  - reference cycles (a file referencing its own ancestor) → detect at load,
    error.

## Operations

- **Add virtual folder** — no path.
- **Add real folder** — pick an existing directory via a navigable directory
  picker (mini file explorer: the list is focused on open; Enter descends,
  `..` ascends, j/k or arrows move, Ctrl+S selects the current directory,
  Ctrl+H toggles hidden dot-directories, which are hidden by default).
  The directory's name becomes the folder label; rename afterwards with `e`
  if wanted (for adoptions the displayed label comes from the child file's
  root regardless). A reference node if a flan file exists there (adopted,
  read-through), otherwise an inline node. The current file's own directory
  is refused because adopting it would create a reference cycle.
- **Attach directory to a virtual folder** — virtual → real (inline), also
  via the directory picker (the directory must already exist). Subject to
  the placement rules below.
- **Split** (inline → reference) — create `<path>/flan.toml`, move the subtree
  into it with IDs preserved (the node becomes the child file's root), and
  replace the inline content in the parent with a reference.
- **Merge back** (reference → inline) — reverse of split; deletes the child
  file.
- **Move tasks/nodes within a file** — free.
- **Cut/paste (move) tasks and folders** — `x` marks an item with a `✂`
  indicator (deferred cut — the item stays in the tree until pasted),
  `p` pastes it into the selected folder, `Escape` cancels. Same-file moves
  are free. Cross-file moves (across reference boundaries) go through
  unified boundary validation; real/reference nodes also require path
  recomputation relative to the target file's directory, and the move is
  refused if the node's absolute path would fall outside the target's
  governed region. The root node cannot be cut, and a folder cannot be
  pasted into its own subtree.
- **Delete task** — removes the task and scrubs it from `depends_on` lists.
- **Delete folder** — removes the node and its inline subtree (tasks
  scrubbed from `depends_on` lists). Deleting a *reference* removes only
  the reference entry; the child file is left on disk and becomes a
  standalone root (relinking it is future work). The root cannot be
  deleted.
- **Dissolve folder** — alternative to delete offered in the folder delete
  dialog (inline folders only, not references). Reparents the folder's
  direct children and tasks to the folder's parent, then removes the
  now-empty folder. The subtree is preserved; only the folder itself is
  removed. Paths are unaffected (they are relative to the file's directory,
  not the parent node). Cancel remains the focused default in the dialog.
- **Cursor placement after removal** — when the selected item leaves the
  tree (deleted, dissolved, or cycled to completed while completed tasks
  are hidden), the cursor moves to the next sibling, failing that the
  previous sibling, failing that the nearest visible ancestor — never
  jumping to the root while any relative remains visible.
- Any operation that moves tasks across a file boundary (split, merge-back,
  dragging a task into a reference subtree) goes through unified boundary
  validation (see *Invariants*).

### Placement rules for conversion directories

When attaching a directory to a virtual folder (or splitting), the directory
must:

- lie inside the region governed by the current file (not inside a directory
  that has its own flan file — otherwise two files claim overlapping trees);
- not already be represented by another node;
- not already contain a flan file (that is the adopt case, not conversion).

Default suggestion: `./<slugified-label>`, created if missing.

## Invariants and validation

- **Every dependency edge is intra-file.** Any operation that would move tasks
  across a file boundary and strand a dependency edge is **refused**, with a
  list of the conflicting tasks so the user can fix them first. Applies
  uniformly to split, merge-back, and individual task moves across reference
  boundaries.
- Merge-back additionally validates task-ID collisions (effectively impossible
  with UUIDs, but checked).
- On load: within-file ID uniqueness, valid parent references, no cycles in the
  node tree, no reference cycles across files.

## UI principles

- **Read-through views:** browsing a parent file shows reference subtrees
  loaded from their child files; edits write through to the child file.
- **File boundaries are visible:** reference subtrees carry a marker, and the
  dependency picker only ever offers tasks from the same file.
- **Dependent-task shortcut:** `shift+a` on a selected task opens the standard
  task form targeting the task's parent folder, but saves the new task with a
  dependency on the selected task — equivalent to `a`, Save, then `D`. The
  dependency stays intra-file by construction (the new task is created where
  the selected task lives, writing through reference subtrees). Agent
  management, previously on `shift+a`, moved to `ctrl+shift+a`.
- **Folder type icons:** each folder kind renders with a distinct icon so
  types are distinguishable at a glance:
  | Icon | Node kind | Meaning |
  |------|-----------|---------|
  | `◇` (dim) | Virtual | Pure logical grouping, no filesystem path |
  | `📁` | Real (inline) | Backed by a directory, content in parent file |
  | `📄` (cyan) | Reference | Backed by a directory with its own `flan.toml` |
  | *(none)* | Root | Top-level container |
- The tree view stays clean of IDs; short IDs live in the detail panel and in
  messages.
- **Open-task counts on folder labels:** every folder label in the tree
  renders as `Label (N)`, where N is the number of non-completed,
  non-deferred tasks (new + implemented, excluding tasks whose begin date
  is in the future) in the folder's whole subtree. Counts aggregate up
  every level — a parent includes all descendant folders' open tasks — and
  across reference (read-through) file boundaries. Folders with no open
  tasks show no count (never `(0)`). The count is computed on the view tree
  (`ViewNode.open_count`), so it is independent of completed-task visibility
  settings (hidden/truncated completed tasks never affect it) and refreshes
  on every view rebuild. Task labels never carry counts; the count renders
  dim after the folder label.
- **Responsive layout:** in windows wider than 80 columns the dependency
  graph panel and the detail pane sit beside the tree; at 80 columns or
  narrower the graph panel is hidden and the detail pane moves below the
  tree. The orientation switches live when the terminal is resized.
- **Dependency badge:** a task with dependencies carries a dim `⛓`
  marker after its tree label — bare for one dependency, with the count
  appended for several (`⛓2`). Tasks without dependencies are unchanged.
- **Dependency graph panel:** `n` toggles a panel between the tree and
  the detail pane that renders one line per visible tree row, so graph
  line *y* always matches tree row *y* through scrolling, expanding, and
  collapsing. Every visible incomplete task appears as a block
  positioned by dependency depth — tasks with no outstanding
  dependencies in column 0, their dependents one column to the right,
  and so on — with box-drawing connectors running from each task to the
  tasks that depend on it. Completed tasks render as blank rows, and a
  dependency on a completed task is satisfied only when that task's own
  chain is fully complete — otherwise blocking passes through it to the
  nearest incomplete ancestor, so a task stays blocked until its whole
  transitive chain finishes (connectors route from that ancestor
  through the completed rows). Fully-unblocked tasks sit in the first
  column as ready to go. Block color mirrors task status (new
  unstyled, implemented green, deferred yellow). Edges to incomplete
  tasks outside the visible rows (e.g. inside a collapsed folder) are
  marked with a dim `…` stub beside the block. The pane never scrolls
  itself:
  the app pushes the tree's top visible row and the pane renders the
  matching window, so alignment survives scrolling; the cursor's row is
  highlighted with a reverse-video bar applied at render time, and
  mouse-wheel over the pane scrolls the tree. Single-clicking a graph row
  selects the aligned task or folder in the tree without expanding or
  collapsing it, including completed tasks and folders on blank graph rows.
  The panel is hidden at 80 columns or narrower regardless of the toggle,
  and deep graphs crop at the pane's width.
- **Tabbed Settings dialog:** `S` opens a 96-column-wide dialog (capped at
  95% of the screen on narrow terminals) with **Folder status**, **Standard
  actions**, and **Custom commands** tabs. Each tab scrolls independently,
  labels wrap to the pane width instead of overflowing, and the
  Save/Reset/Cancel buttons remain visible below the tab content.
- **Scrollable detail pane:** the detail pane is a `VerticalScroll` wrapping
  a `Static`, so long task descriptions scroll into view (mouse wheel or
  scrollbar) instead of truncating at the pane's height. The pane is not
  focusable — the tree keeps keyboard focus — and the scroll position resets
  to the top on each selection change.
- **Vim-style tree navigation:** `h`/`j`/`k`/`l` (and arrow keys) navigate the
  tree without leaving the home row. `j`/`k` move the cursor down/up; `h`
  collapses an expanded folder or moves to the parent; `l` expands a collapsed
  folder or moves to the first child. This follows the convention of vim file
  explorers (NERDTree, netrw) and avoids reaching for Enter to toggle folders.
- **Mouse clicks require double-click to toggle folders:** single-clicking a
  folder label only selects it (moves the cursor, shows the detail panel) —
  it does not expand/collapse. Double-clicking a label toggles expansion.
  Single-clicking the ▶/▼ toggle icon toggles immediately. This avoids the
  friction of folders expanding/collapsing when the user only meant to select
  them for another operation (edit, cut, paste, etc.). The toggle icons carry
  a U+FE0E text-presentation variation selector so Rich and the terminal
  agree on their 1-cell width; without it, terminals rendering ▶ as a wide
  emoji would shift click detection onto the adjacent folder icon.
- **Open folder in terminal:** pressing `o` on a real folder (inline 📁 or
  reference 📄) or the root node opens the user's default terminal emulator
  in that folder's filesystem directory. Single-clicking directly on the
  📁/📄 icon does the same. Virtual folders (◇) have no filesystem path and
  are rejected. Terminal detection order: `$TERMINAL` environment variable,
  then common emulators on `$PATH` (kitty, alacritty, wezterm, gnome-terminal,
  konsole, etc.), then `x-terminal-emulator` (Debian alternatives), then
  `xterm` as a last resort. Each terminal's working-directory flag is
  handled individually (e.g. `kitty --directory`, `alacritty
  --working-directory`, or `-e sh -c 'cd ... && exec $SHELL'` for xterm-style
  terminals).
- **Standard action keybindings:** `g` runs the user's Git tool, `v` runs
  their AI CLI, and `E` opens their file explorer. Flan owns these fixed
  keys and labels (`STANDARD_ACTIONS` in `config.py`), not the executables.
  The user-level `actions` object in `~/.config/flan/config.json` maps the
  names `git`, `ai`, and `explorer` to entries with a `command` template, a
  `terminal` flag, and an optional `close_on_exit` flag. Unrecognized action
  names are ignored and removed on the next Settings save. Commands use the
  same placeholder expansion, nearest-folder resolution, and terminal or
  detached execution as the additional custom commands below. A missing or
  blank entry runs nothing and shows a `<Label> not yet configured` toast
  (for example, `Git not yet configured`). Standard actions are edited in
  Settings on `S` and listed in Help on `?`. Additional custom commands
  retain their priority override rule, so legacy custom entries on `g`,
  `v`, or `E` keep working until they are moved into `actions`.
- **AI session resume:** the `ai` action accepts an optional
  `resume_command` template in addition to `command`. When the selected
  task has a `session_id` recorded and `resume_command` is configured,
  pressing `v` shows a "Resume session?" dialog with three choices:
  Resume runs `resume_command` (typically something like
  `vibe --resume {session_id}`), New session runs the normal `command`
  (typically starting a fresh session to pick up the task), and Cancel
  (or Escape) backs out without running anything. The `{session_id}`
  placeholder is available in all command templates (standard actions and
  custom commands); it expands to the selected task's recorded session
  ID, or an empty string for folders and tasks without one. Session IDs
  are recorded via `flan session <id> <session-id>` (omit the session ID
  to clear) or the task edit form. The resume command shares the AI
  action's `terminal` and `close_on_exit` settings — there is one pair
  per action, not per command. In Settings, the resume command row
  displays disabled checkboxes that mirror the main AI row's values and
  update live when they change, making the sharing visible.
- **AI session-ID generation:** the `ai` action accepts an optional
  `generate_session_id` flag (default false). When enabled, running the
  normal `command` first generates a fresh UUID and records it as the
  selected task's `session_id` (writing through to the file that owns the
  task, guarded by the usual external-change freshness check), so
  `{session_id}` expands to the new ID — pair it with a command like
  `vibe --session-id {session_id} '/flan please pick up {id}'` to start
  the AI session under an ID flan already knows, which makes the resume
  dialog above work without manual bookkeeping. A fresh ID is generated
  even when one is already recorded (including via New session in the
  resume dialog), because AI CLIs such as vibe refuse to start when the
  ID names a session they already saved; Resume keeps using the recorded
  ID. Generation requires a selected task — folders show a warning toast
  and run nothing, since an empty `{session_id}` would produce an invalid
  command. The flag is edited in Settings on `S` (checkbox under the AI
  action) and stored in the user-level config like the other action
  settings.
- **Additional custom command keybindings:** the user can define their own
  keys in the user-level config (`commands` list in
  `~/.config/flan/config.json` — same file, same user-level-only rule as
  `status_command`: arbitrary shell execution is never read from project
  files). Each entry has a `key` (any Textual key name), a `command`
  template, a `terminal` flag, an optional
  `description`, and an optional `close_on_exit` flag. Pressing the key
  expands `{id}`, `{short_id}`, `{path}`, `{label}` and `{session_id}`
  (shell-quoted, single
  pass, so values are never re-expanded) against the selected item —
  `{path}` being the nearest ancestor folder with a filesystem path, the
  same resolution `o` uses — then either opens the detected terminal in
  `{path}` and runs the command inside it (`terminal: true`; via
  `sh -c '<command>; exec $SHELL'` the terminal lands back on a shell in
  that folder when the command exits, with per-terminal command syntax in
  `terminal.py`; with `close_on_exit: true` the `; exec $SHELL` suffix is
  omitted so the terminal window closes as soon as the command finishes),
  or runs the command detached with cwd=`{path}` (`terminal: false`).
  Custom keys are registered as priority bindings and **override built-in
  bindings** (including tree navigation keys); a startup notification names
  any shadowed built-ins, and a `check_action` guard lets bound keys through
  to modal widgets while a dialog is open, so dialog input is never
  swallowed. Entries are managed in the Settings dialog on `S`
  (add/edit/delete with duplicate-key validation) and listed in the help
  dialog (`?`). Together with named standard actions, this keeps flan
  tool-agnostic: integrations (e.g. picking a task up in an external tool)
  live entirely in the user's config, not in flan's code.
- **Folder status lines:** every folder with a filesystem path (root, real
  📁, reference 📄) runs a user-configured shell command in its directory
  and shows the first output line (dim) after its tree label; the full
  output appears in the folder's detail panel. Virtual folders (◇) and
  tasks never get a status. The command is a *user-level* setting
  (`status_command` in `~/.config/flan/config.json`, XDG-aware,
  `FLAN_CONFIG` env override; edited via the Settings dialog on `S`) —
  never read from `flan.toml` or other project files, because it is
  arbitrary shell execution and project files are shared. This keeps
  flan git-agnostic: the default command uses vanilla git (branch name,
  plus unpushed commits vs the upstream), but the user can point it at
  any tool — e.g. `mygit --branch-status`, which owns the default-branch
  and upstream logic so the two tools never drift. The command runs with
  cwd = the folder's directory; `{path}` expands to the shell-quoted
  absolute folder path. Output contract: first non-empty stdout line →
  tree label, full stdout → detail panel; empty output, non-zero exit,
  timeout (5s), or spawn failure → nothing shown. Statuses are computed
  in background threads (max 4 concurrent), cached per folder path, and
  refresh at startup, on `R` (all folders), and when the window regains
  focus (`AppFocus`, debounced into one burst; only arrives on terminals
  with focus reporting, so `R` is the universal path). Deliberately *not*
  refresh triggers: tree mutations, expansion, cursor movement, external
  flan-file changes, task status changes — none reliably indicate a
  branch changed. Results still in flight when the command changes are
  discarded via a generation counter.
- **Cut/paste for reorganisation:** `x` cuts the selected task or folder
  (marked with a `✂` indicator, deferred — the item stays visible until
  pasted or cancelled with `Escape`). `p` pastes into the selected folder
  (or a selected task's parent folder). `p` for paste follows vim muscle
  memory; `x` for cut is a common TUI convention that avoids conflicting
  with `d` (delete). Only one item is on the clipboard at a time.
- **Task sorting within folders:** implemented tasks appear first
  (preserving file order), then new tasks (also preserving file order),
  then deferred tasks (new tasks whose begin date is after today),
  then completed tasks last. Completed tasks
  are ordered by `status_changed_at`
  descending (most recently completed first; tasks without a timestamp
  sort to the bottom). By default only the first 5 completed tasks are
  shown; when more are hidden, a "… N more completed" pseudo-node appears
  at the end of the folder. Pressing Enter on that node expands all
  completed tasks for that folder. The `H` key cycles global visibility
  through three states: default (first 5 per folder), hidden (no completed
  tasks shown), and all (every completed task shown everywhere).
- **Deferred tasks:** a new task whose `begin_date` is after today is
  *deferred* — a calculated state, not a stored status. Deferred tasks
  render dim with a `⏳ <begin_date>` marker, sort below new tasks and
  above completed tasks, are excluded from folder open-task counts, and
  are ignored by focus mode (they do not cause a folder to expand).
- **Responsive task form:** the add/edit task dialog has two layouts,
  switched live on terminal resize at the same 80-column threshold as the
  main layout. At 80 columns or narrower it is a single column: Begin date
  and Target date share a row (the `YYYY-MM-DD (optional)` hint lives in
  each input's placeholder), Status and Assigned to share a row, Commit
  and AI session ID share a row, and the description input is 7 rows tall.
  Above 80 columns it becomes two columns: the left column holds the label
  and a description that expands to fill the available vertical space; the
  right column stacks the remaining fields and Save/Cancel one per row,
  with the buttons stacked vertically at the bottom. The recurrence pair
  and the Commit / AI session ID pair stay side by side in both layouts,
  so the commit field adds no height. The Commit field is prefilled with
  the task's current hash when editing.
- **Task search (`/`):** opens a modal dialog with a search input and a
  results list. Search covers **all tasks in all loaded files** (including
  reference subtrees read-through), regardless of completed-task visibility
  or folder expansion state in the tree. Only tasks are searched (not
  folders). The query is split on whitespace into terms; a task matches
  when **every term** appears as a case-insensitive substring of **at
  least one** task field (AND across terms, OR across fields within a
  term). All task fields are searchable: label, description, begin/target
  dates (ISO format), status, commit hash, assignee, session ID, and
  recurrence schedule fields (interval, unit, anchor day). UUID fields
  are **not** searchable — the task's own ID, `depends_on` IDs, and
  `recurrence_spawned_id`. UUIDs are random hex strings, so including
  them would make any short hex search term match too many tasks.
  (Navigate by ID with `G` instead.) For example, searching `foo bar`
  matches a task with "foo"
  in its label and "bar" in its description; a task containing only "foo"
  does not match. Searching `complete foo` finds completed tasks with
  "foo" in any other field. Results update live as the user types (150ms
  debounce for responsiveness) and show the task label with its short ID.
  Up/down arrows navigate results while typing; Tab switches focus to the
  results list where `j`/`k` also navigate. Enter jumps to the highlighted
  task — the dialog closes, all parent folders expand, the tree cursor
  moves to the task, and the tree scrolls it into view. If the task is a
  completed task hidden behind a "show more" node, completed-task
  visibility is adjusted (the parent folder is added to the
  expanded-completed set) so the task becomes visible before the jump.
  Escape cancels without changing the tree. The query text and highlighted
  selection are retained across invocations within a session (in-memory
  only, not persisted to disk): reopening the dialog restores the previous
  query, re-runs the search, and re-highlights the last selected result,
  so the user can pick a different result without retyping.
- **Go to ID (`G`):** opens a text prompt for a task ID — full UUID or
  short prefix (git-style). The prefix is resolved across all loaded
  files; no match or an ambiguous prefix shows a warning (ambiguous
  prefixes list the candidate short IDs). On success, the tree jumps to
  the task using the same expand-and-scroll logic as search result
  selection. This is the dedicated path for ID-based navigation, kept
  separate from `/` search so that UUID hex characters don't pollute
  full-text search results.
- **Focus modes (`z`):** cycles through three modes on each press:
  1. **Open tasks** — hides all completed tasks (same as `H` cycling to
     "hidden"), collapses every folder whose subtree has zero
     non-completed, non-deferred tasks (`open_count == 0`), and expands
     all other folders to reveal new and implemented tasks. The root
     folder always stays expanded.
  2. **Folders without tasks** — collapses everything, then expands each
     folder that contains only other folders and no direct tasks. Combined
     with folder status lines (git status), this gives a clean view of the
     folder hierarchy for verifying merge/push state. Folder kind (real or
     virtual) is irrelevant to the logic.
  3. **Off** — restores default completed-task visibility; expansion state
     is left as-is.

  Since `open_count` is independent of completed-task visibility (completed
  and deferred tasks contribute 0 either way), the target expansion state
  is computed from the current view tree before reloading.
- **Manual reordering:** new tasks can be reordered within their
  status group with `shift+k` (move up) and `shift+j` (move down) —
  capitals follow the vim `j`/`k` direction convention. The task swaps
  places with the previous/next new task in the same folder, in file
  order; tasks of other folders or statuses keep their relative
  positions. Folders can be reordered the same way: a folder swaps
  with the previous/next sibling folder under the same parent (the
  root folder cannot be reordered; a reference folder is reordered in
  the parent file that holds its record). The new order is written to
  the flan file immediately, so it is stable across save/load cycles,
  and newly added tasks (`a`) always appear at the end of their group.
  Implemented and completed tasks keep their existing sort orders and
  cannot be reordered.
- **Session state persistence:** the TUI remembers which folders were
  expanded, the cursor position, and completed-task visibility settings
  across sessions. State is stored per flan file in the XDG state directory
  (`$XDG_STATE_HOME/flan/<hash>.toml`, default `~/.local/state/flan/`),
  keyed by a hash of the absolute flan file path — no sidecar files in the
  user's project. State is saved on tree expansion/collapse and cursor
  movement, and on quit (which captures all state, including completed-task
  visibility); saving is best-effort and never blocks or crashes the app.
  Saves are gated by a `ui_ready` flag until startup restoration has
  finished: reinstating expanded nodes and cursor position posts tree events
  programmatically, and without the gate those events would cause a burst of
  redundant writes on every launch.

## Agent interface

CLI agents (Vibe, etc.) work with flan tasks through the `flan` CLI and a
Vibe skill, not by reading or editing files directly. This keeps flan
files machine-written only (see *Non-goals*) while letting agents read
issues and record work.

### CLI subcommands

Bare `flan [DIRECTORY]` launches the TUI as before. Subcommands discover
the governing flan file from the working directory (the same rule as the
TUI) and write through the model/operations layer, so all invariants and
boundary checks apply:

| Command | Purpose |
| ------- | ------- |
| `flan list [--json] [--all] [--status S]` | List tasks with a truncated first-line description preview; defaults to the cwd-matched node's subtree |
| `flan show <id> [--json]` | Full task detail |
| `flan implement <id> [commit]` | Set status `implemented`; the commit hash is optional — omit it when the work produced no commit |
| `flan restart <id>` | Return to `new` (preserves the commit hash) |
| `flan session <id> [session-id]` | Record an AI session ID on a task; omit the session ID to clear it |
| `flan agents [--json]` | List configured agents (id + name) in the governing flan file |
| `flan nodes [--json]` | List all folders/nodes as a tree, with kind, path, and cwd-match indicator |
| `flan create [--file F] [--tasks JSON] [--node ID] [--author A] [--assignee A] [--json]` | Create one or more tasks from a JSON spec (same format as TUI import) |

- Task IDs accept git-style short prefixes (8 hex chars); ambiguous
  prefixes are refused with the candidate list.
- `--dir <path>` targets a different discovery directory; `--json`
  gives machine-readable output.
- **There is deliberately no CLI path to `complete`.** That transition is
  reserved for the human in the TUI — either via key `c` (cycles
  new → implemented → complete → new) or via the status dropdown in the
  task edit form (key `e` on a task). This is a convention enforced by
  the CLI's surface, not a security boundary — the CLI cannot distinguish
  human from agent.

### Agent task creation

The `flan create` subcommand lets AI agents create new tasks on behalf of
the user. It accepts the same JSON format as the TUI import (key `I`):
a flat array of task objects where only `label` is required and `uuid`,
`description`, `begin_date`, `target_date`, `assignee`, `author`, and
`depends_on` are optional. Dependencies resolve by label or UUID against
the batch first, then existing tasks — same rules as the importer.

The `--author` flag (or per-task `author` field) records which agent
created the task. The TUI tree appends `by <author>` to the task label
when the author differs from the current user, making agent-created
tasks visible at a glance. The skill file instructs agents to determine
the correct author from (a) the currently assigned task's assignee, or
(b) a matching entry in `flan agents`, and to stop and ask the user when
neither yields a clear match.

### Task targeting

By default, `flan create` targets the node matching the current working
directory (via `match_node` in discovery.py). This only works when the
project directory is a tracked **real** or **reference** node — if it
isn't, tasks silently fall back to the root node. The `flan nodes`
subcommand lists all folders as a tree with kind, path, and a
`(cwd matches here)` indicator, so agents can discover available
targets and pass `--node <id>` explicitly. The skill file instructs
agents to always run `flan nodes` before creating tasks, and to stop
and ask the user when no node looks appropriate rather than defaulting
to root.

### Skill file

`skills/flan/SKILL.md` (canonical copy in this repo) instructs agents:
never hand-edit flan files, read via `list`/`show`, create tasks via
`create` (when the user asks), record work via `implement`, never mark
`complete`. The commit hash argument to `implement` is optional: the
skill tells agents **not** to create commits or invent work just to have
a hash to record, and to pass a hash only when the implementation
naturally produced one. When a hash was recorded, the skill directs
agents to keep it current: if further commits land on the branch after
the initial `flan implement`, the agent re-runs
`flan implement <id> <latest-commit>` proactively so the task always
points at the final commit, without asking the user each time.

For task creation, the skill instructs agents to:
- Run `flan nodes` before creating tasks to verify the target folder;
  stop and ask the user if no node looks appropriate rather than
  defaulting to root.
- Determine the author from the current session's assigned task or by
  matching against `flan agents`; stop and ask the user if no clear
  match exists.
- Keep labels short and generate their own UUIDs when creating tasks
  with dependencies.
- Never delete/edit tasks or set statuses other than `implemented` —
  those remain human-only via the TUI.

The skill is installed as a symlink at `~/.vibe/skills/flan/` so it loads
in *every* project governed by a flan file (e.g. via `~/flan.toml`), not
just in this repo.

## Task import

Tasks can be bulk-imported from a JSON file via the TUI (key `I` on a
selected folder). The format is a flat JSON array of task objects — no
folder hierarchies. Only `label` is required; `description`, `begin_date`,
`target_date`, `assignee`, and `depends_on` are optional. All imported
tasks start with status `new`.

Dependencies are expressed as task **labels** (IDs are infrastructure, not
interface) and resolved first against other tasks in the same import
batch, then against existing tasks in the target file. Unresolvable or
ambiguous labels are skipped with a warning; the task is still imported.

Tasks are imported into the selected folder (write-through for reference
subtrees, same as other editing operations). This is a TUI-only feature —
visual folder selection and immediate feedback in the tree are the
intended interaction model. The full format specification lives in
[import-format.md](import-format.md).

## Concurrent modification and external changes

The TUI and CLI agents may modify flan files concurrently — an agent runs
`flan implement` while the human has the TUI open. The following principles
govern this:

- **Immediate persistence.** Every TUI mutation is written to disk before
  the next UI interaction. A crash or shutdown never loses a completed edit.
  (This is already the case: every action handler calls `save_file()`
  synchronously after mutating the in-memory model.)

- **External change detection.** The TUI polls the mtime of every loaded
  flan file (the top-level file plus any child files in reference subtrees)
  on a short interval (2 seconds). When a file changes on disk and the
  change did not originate from the TUI's own save, the TUI reloads from
  disk and rebuilds the tree, preserving cursor position and expansion
  state. The user sees agent changes without restarting.

- **Pre-mutation freshness check.** Polling alone leaves a race window
  between the last poll and the user's mutation. Before applying any
  mutation, the TUI re-reads the target file from disk and compares the
  entity being mutated against the state the TUI displayed when the user
  initiated the action:
  - If the entity is unchanged, the mutation is applied to the fresh
    in-memory model (which folds in any external changes to *other*
    entities) and saved.
  - If the entity was modified or deleted externally, the mutation is
    **discarded**, the view updates to the current on-disk state, and the
    user is warned to reapply their change. The user's edit is never
    silently overwritten, and external changes are never silently
    clobbered.

- **Own-save detection.** After the TUI saves a file, it records the new
  mtime. The poller ignores mtime changes that match the TUI's own saves,
  preventing redundant reloads and feedback loops.

- **Modal forms.** For modal-based edits (task form, rename prompt), the
  entity state is snapshotted when the modal opens. The freshness check on
  save compares against that snapshot — not against the tree display,
  which may have been updated by polling while the modal was open.

## Open questions / future work

- Final file extension (`flan.toml` is the working choice).
- Cross-file dependencies: forbidden in v1; a possible future relaxation —
  UUIDs make this feasible without an ID-scheme change.
- Explicit merge of two existing trees (refused in v1; converting onto a
  directory that already has a flan file is refused).
- Linking standalone flan files into a parent tree.
- External deletion of a child flan file is unrecoverable data loss (the tasks
  only existed there). Flan warns when it performs deletions itself and
  surfaces a "missing" state when found externally.
- **Git integration (longer term):** flan could check whether an
  `implemented` task's recorded commit has landed on the default branch and
  offer to auto-mark it `complete`. Deliberately not attempted yet.
