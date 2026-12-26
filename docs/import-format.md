# Task Import Format

Flan can bulk-import tasks from a JSON file, either from the TUI (key `I`)
or the CLI (`flan import <file.json>`). Imported tasks are added to a
single target folder — the selected folder in the TUI, or the node matched
from the working directory in the CLI. The import file itself is flat: no
folder hierarchies.

## Format

The file must contain a JSON array of task objects. Only `label` is
required; every other field is optional.

```json
[
  {
    "label": "Draft landing page",
    "description": "First pass at the copy",
    "begin_date": "2025-05-01",
    "target_date": "2025-06-01",
    "assignee": "vibe",
    "depends_on": ["Set up project repo"]
  },
  {
    "label": "Set up project repo"
  },
  {
    "label": "Write docs",
    "description": "User guide and API reference"
  }
]
```

## Fields

| Field         | Type             | Required | Notes                                      |
| ------------- | ---------------- | -------- | ------------------------------------------ |
| `label`       | string           | yes      | Non-empty; whitespace is trimmed           |
| `description` | string           | no       | Long-form text                             |
| `begin_date`  | string           | no       | ISO format `YYYY-MM-DD`; future = deferred |
| `target_date` | string           | no       | ISO format `YYYY-MM-DD`                    |
| `assignee`    | string           | no       | Free text; need not match the agent list   |
| `depends_on`  | array of strings | no       | Labels of other tasks (see below)          |

All imported tasks start with status `new`. Fields not listed above
(`status`, `commit`, `session_id`, recurrence, etc.) are not settable via
import — set them afterwards in the TUI or via the CLI.

## Dependencies

`depends_on` entries are task **labels**, not IDs (IDs are infrastructure,
not interface). Each label is resolved in order:

1. **Import batch** — another task in the same import file. This allows
   expressing dependencies between new tasks regardless of order in the
   file.
2. **Existing tasks** — tasks already in the target flan file. If exactly
   one existing task has that label, it is used; if several match, the
   dependency is skipped with a warning.

Unresolvable labels are skipped with a warning; the task is still
imported. Self-dependencies (a task listing its own label) are skipped
with a warning.

## Usage

### TUI

Select a folder, press `I`, and enter the path to the JSON file (relative
paths resolve against the flan file's directory). Reference subtrees write
through to the child file, same as other editing operations.

### CLI

```sh
flan import tasks.json              # import into the cwd-matched node
flan import tasks.json --dir /path  # discover from a different directory
```

The CLI prints each imported task's short ID and label, plus any warnings
to stderr.
