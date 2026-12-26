"""Task import — bulk-add tasks from a JSON file (TUI key ``I``).

The import format is a flat JSON array of task objects. Only ``label`` is
required; every other field is optional. Tasks are added to a single target
node selected in the TUI (no folder hierarchies in the import file).
Dependencies are expressed as labels and resolved against the import batch
first, then existing tasks in the target file.

See docs/import-format.md for the format specification.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from flan.model import FlanFile, Task, ValidationError
from flan.operations import OperationError, add_task


class ImportError(Exception):
    """Raised when an import file is invalid or cannot be applied."""

    pass


@dataclass
class ImportTaskSpec:
    """A single task parsed from the import file."""

    label: str
    description: str | None = None
    begin_date: date | None = None
    target_date: date | None = None
    assignee: str | None = None
    depends_on: list[str] = field(default_factory=list)  # labels, unresolved


@dataclass
class ImportResult:
    """The outcome of an import operation."""

    tasks: list[Task] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _parse_date(value: object, field_name: str, index: int) -> date | None:
    """Parse an optional ISO date field from a JSON value."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ImportError(
            f"Task {index}: '{field_name}' must be a string (YYYY-MM-DD), "
            f"got {type(value).__name__}"
        )
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ImportError(
            f"Task {index}: '{field_name}' has invalid date {value!r} "
            f"(expected YYYY-MM-DD)"
        ) from None


def _parse_optional_str(
    value: object, field_name: str, index: int
) -> str | None:
    """Parse an optional string field from a JSON value."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ImportError(
            f"Task {index}: '{field_name}' must be a string, "
            f"got {type(value).__name__}"
        )
    return value


def parse_import_text(text: str) -> list[ImportTaskSpec]:
    """Parse JSON text into a list of ImportTaskSpec.

    The JSON must be an array of objects. Each object must have a non-empty
    ``label`` string; all other fields are optional.

    Raises ImportError on any format violation.
    """
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ImportError(f"Invalid JSON: {e}") from None

    if not isinstance(data, list):
        raise ImportError(
            f"Expected a JSON array of tasks, got {type(data).__name__}"
        )

    specs: list[ImportTaskSpec] = []
    for i, item in enumerate(data):
        if not isinstance(item, dict):
            raise ImportError(
                f"Task {i}: expected an object, got {type(item).__name__}"
            )

        label = item.get("label")
        if not isinstance(label, str) or not label.strip():
            raise ImportError(f"Task {i}: 'label' is required and must be a non-empty string")

        depends_on_raw = item.get("depends_on")
        depends_on: list[str] = []
        if depends_on_raw is not None:
            if not isinstance(depends_on_raw, list):
                raise ImportError(
                    f"Task {i}: 'depends_on' must be an array of labels"
                )
            for j, dep in enumerate(depends_on_raw):
                if not isinstance(dep, str):
                    raise ImportError(
                        f"Task {i}: 'depends_on[{j}]' must be a string (task label)"
                    )
                depends_on.append(dep)

        specs.append(
            ImportTaskSpec(
                label=label.strip(),
                description=_parse_optional_str(item.get("description"), "description", i),
                begin_date=_parse_date(item.get("begin_date"), "begin_date", i),
                target_date=_parse_date(item.get("target_date"), "target_date", i),
                assignee=_parse_optional_str(item.get("assignee"), "assignee", i),
                depends_on=depends_on,
            )
        )

    return specs


def parse_import_file(path: Path) -> list[ImportTaskSpec]:
    """Read and parse a JSON import file. Raises ImportError on failure."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise ImportError(f"Cannot read {path}: {e}") from None
    return parse_import_text(text)


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------


def import_tasks(
    flan_file: FlanFile,
    node_id: str,
    specs: list[ImportTaskSpec],
) -> ImportResult:
    """Import tasks into ``node_id`` of ``flan_file``.

    Tasks are added in order. Dependencies (expressed as labels) are
    resolved first against other tasks in the same import batch, then
    against existing tasks in the file. Unresolvable or ambiguous labels
    are skipped with a warning in the result.

    Returns an ImportResult with the created tasks and any warnings.
    Raises ImportError if the target node does not exist; OperationError
    or ValidationError from the operations layer on invariant violations.
    """
    if node_id not in flan_file.nodes:
        raise ImportError(f"Node {node_id} not found")

    result = ImportResult()

    # Label → task_id map for the batch (first occurrence wins; duplicates
    # in the batch are allowed but only the first is referenced).
    batch_labels: dict[str, str] = {}

    # Label → [task_id] for existing tasks in the file (for dep resolution).
    existing_labels: dict[str, list[str]] = {}
    for task in flan_file.tasks.values():
        existing_labels.setdefault(task.label, []).append(task.id)

    # Pass 1: create all tasks without dependencies.
    for spec in specs:
        task = add_task(
            flan_file,
            node_id,
            spec.label,
            description=spec.description,
            begin_date=spec.begin_date,
            target_date=spec.target_date,
            assignee=spec.assignee,
        )
        result.tasks.append(task)
        if spec.label not in batch_labels:
            batch_labels[spec.label] = task.id

    # Pass 2: resolve and set dependencies.
    for spec, task in zip(specs, result.tasks):
        if not spec.depends_on:
            continue
        resolved: list[str] = []
        for dep_label in spec.depends_on:
            if dep_label == spec.label and dep_label in batch_labels:
                # Self-reference by label — could be this task or an earlier
                # one with the same label. Treat as self-dependency and skip.
                if batch_labels[dep_label] == task.id:
                    result.warnings.append(
                        f"'{task.label}': cannot depend on itself (label '{dep_label}')"
                    )
                    continue
            if dep_label in batch_labels:
                resolved.append(batch_labels[dep_label])
            elif dep_label in existing_labels:
                candidates = existing_labels[dep_label]
                if len(candidates) == 1:
                    resolved.append(candidates[0])
                else:
                    result.warnings.append(
                        f"'{task.label}': dependency '{dep_label}' is ambiguous "
                        f"({len(candidates)} existing tasks match) — skipped"
                    )
            else:
                result.warnings.append(
                    f"'{task.label}': dependency '{dep_label}' not found — skipped"
                )
        if resolved:
            task.depends_on = resolved

    # Final validation after all mutations.
    from flan.model import validate

    errors = validate(flan_file)
    if errors:
        raise ValidationError("\n".join(errors))

    return result
