# Flan

TUI task and project management, built with Python and
[Textual](https://textual.textualize.io/). Tasks are organized in hierarchies
stored in `flan.toml` files distributed across the filesystem.

See [docs/design.md](docs/design.md) for the design decisions and file model.
See [docs/import-format.md](docs/import-format.md) for the JSON task import
format (TUI key `I`).

## Screenshots

### Task tree with detail pane

Folders show open-task counts, tasks display status markers (⚒ implemented
with commit hash, ✓ complete, ⏳ deferred), and assignees appear as `[name]`
prefixes. The detail pane shows the selected item's full information.

![Flan main view](docs/screenshots/01-main-view.png)

### Task detail

Selecting a task shows its description, status, assignee, dates, dependencies,
and the file it lives in.

![Task detail view](docs/screenshots/02-task-detail.png)

### Live search

Press `/` to search across all loaded files. Results update as you type.

![Search dialog](docs/screenshots/04-search.png)

### Keybinding help

Press `?` for the full keybinding reference.

![Help dialog](docs/screenshots/03-help-dialog.png)

## Development

Enter the nix devshell (provides Python 3.14 and uv):

```sh
nix develop
```

Or, if you use [direnv](https://direnv.net/), run `direnv allow` once and the
devshell loads automatically when you enter the directory.

Run the app:

```sh
uv run flan
```

Run the tests:

```sh
uv run pytest
```

## Agent / CLI interface

Agents and scripts work with tasks through CLI subcommands (bare `flan`
still launches the TUI). Commands discover the governing `flan.toml` from
the working directory:

```sh
flan list [--json] [--all] [--status new|implemented|complete]
flan show <task-id> [--json]
flan implement <task-id> <commit-hash>   # mark implemented, record commit
flan restart <task-id>                   # back to new
```

Task statuses run `new` → `implemented` → `complete`. Agents may move
tasks between `new` and `implemented`; only the human marks `complete`
(TUI key `c`) — the CLI intentionally offers no command for it. Flan
files are machine-written only: never hand-edit them.

A Vibe skill at `skills/flan/SKILL.md` (symlinked into `~/.vibe/skills/`)
teaches agents this workflow. See [docs/design.md](docs/design.md) for
the full decision record.
