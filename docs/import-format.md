# Task Import Format

Flan can bulk-import tasks from a JSON file via the TUI (key `I` on a
selected folder). Imported tasks are added to the selected folder. The
import file itself is flat: no folder hierarchies.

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
    "label": "Set up project repo",
    "uuid": "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
  },
  {
    "label": "Write docs",
    "description": "User guide and API reference",
    "depends_on": ["a1b2c3d4-e5f6-7890-abcd-ef1234567890"]
  }
]
```

## Fields

| Field         | Type             | Required | Notes                                      |
| ------------- | ---------------- | -------- | ------------------------------------------ |
| `label`       | string           | yes      | Non-empty; whitespace is trimmed           |
| `uuid`        | string           | no       | Explicit UUID; generated if absent         |
| `description` | string           | no       | Long-form text                             |
| `begin_date`  | string           | no       | ISO format `YYYY-MM-DD`; future = deferred |
| `target_date` | string           | no       | ISO format `YYYY-MM-DD`                    |
| `assignee`    | string           | no       | Free text; need not match the agent list   |
| `depends_on`  | array of strings | no       | Labels or UUIDs of other tasks (see below) |

All imported tasks start with status `new`. Fields not listed above
(`status`, `commit`, `session_id`, recurrence, etc.) are not settable via
import — set them afterwards in the TUI or via the CLI.

## Dependencies

`depends_on` entries can be either task **labels** or **UUIDs**. The
resolution strategy depends on the format of each entry:

### UUID references

If an entry parses as a valid UUID, it is treated as a UUID reference and
resolved in order:

1. **Import batch (explicit UUIDs)** — another task in the same import
   file that declared an explicit `uuid` field matching this value.
2. **Existing task IDs** — any task already in the target flan file.

### Label references

If an entry does not parse as a UUID, it is treated as a label reference
and resolved in order:

1. **Import batch** — another task in the same import file. This allows
   expressing dependencies between new tasks regardless of order in the
   file.
2. **Existing tasks** — tasks already in the target flan file. If exactly
   one existing task has that label, it is used.

## Validation

Imports are **all-or-nothing**. The entire file is pre-validated before
any task is created. If any issue is found, the import is rejected and
zero tasks are added. All issues are reported together in the error
message. Validation catches:

- Unresolvable dependency references (unknown label or UUID)
- Ambiguous label references (multiple existing tasks share the label)
- Self-dependencies (a task listing its own label or UUID)
- Duplicate or colliding UUIDs (within the batch or against existing
  tasks/nodes)
- Dependency cycles within the import batch

## Usage

Select a folder in the TUI, press `I`, and enter the path to the JSON file
(relative paths resolve against the flan file's directory). Reference
subtrees write through to the child file, same as other editing operations.
If validation fails, an error dialog lists all problems and nothing is
imported. Fix the file and try again.
