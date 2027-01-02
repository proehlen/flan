"""Task import — bulk-add tasks from a JSON file (TUI key ``I``).

The import format is a flat JSON array of task objects. Only ``label`` is
required; every other field is optional. Tasks are added to a single target
node selected in the TUI (no folder hierarchies in the import file).

Dependencies can be expressed as labels or UUIDs. Label references are
resolved against the import batch first, then existing tasks in the target
file. UUID references are resolved against explicit UUIDs in the batch
first, then all task IDs in the file.

Imports are all-or-nothing: the entire batch is pre-validated before any
task is created. If any dependency is unresolvable, ambiguous, self-
referential, or would create a cycle, the import is rejected with an
ImportError listing all issues. No tasks are created on failure.

See docs/import-format.md for the format specification.
"""

from __future__ import annotations

import json
import uuid as uuid_module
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
    uuid: str | None = None  # explicit UUID; generated if absent
    description: str | None = None
    begin_date: date | None = None
    target_date: date | None = None
    assignee: str | None = None
    author: str | None = None  # task author; defaults to current user if absent
    depends_on: list[str] = field(default_factory=list)  # labels or UUIDs, unresolved


@dataclass
class ImportResult:
    """The outcome of a successful import operation.

    Imports are all-or-nothing: on success all tasks are created. On
    failure an ImportError is raised and no tasks are created.
    """

    tasks: list[Task] = field(default_factory=list)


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


def _parse_uuid(value: object, index: int) -> str | None:
    """Parse an optional UUID field, validating format."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ImportError(
            f"Task {index}: 'uuid' must be a string, "
            f"got {type(value).__name__}"
        )
    try:
        # Validate it's a well-formed UUID and normalize to canonical form
        return str(uuid_module.UUID(value))
    except (ValueError, AttributeError):
        raise ImportError(
            f"Task {index}: 'uuid' has invalid UUID {value!r}"
        ) from None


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
                uuid=_parse_uuid(item.get("uuid"), i),
                description=_parse_optional_str(item.get("description"), "description", i),
                begin_date=_parse_date(item.get("begin_date"), "begin_date", i),
                target_date=_parse_date(item.get("target_date"), "target_date", i),
                assignee=_parse_optional_str(item.get("assignee"), "assignee", i),
                author=_parse_optional_str(item.get("author"), "author", i),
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


def _looks_like_uuid(s: str) -> bool:
    """Return True if the string looks like a UUID."""
    try:
        uuid_module.UUID(s)
        return True
    except (ValueError, AttributeError):
        return False


def _prevalidate_import(
    flan_file: FlanFile,
    specs: list[ImportTaskSpec],
) -> list[str]:
    """Pre-validate an import batch against the target file.

    Checks everything that could go wrong before any task is created:
    duplicate/colliding UUIDs, unresolvable or ambiguous dependency
    references, self-dependencies, and dependency cycles within the batch.

    Returns a list of human-readable error messages. Empty means the
    import is safe to proceed.
    """
    errors: list[str] = []

    # Build batch lookup maps: label/uuid -> spec index (first occurrence).
    batch_labels: dict[str, int] = {}
    batch_uuids: dict[str, int] = {}
    for i, spec in enumerate(specs):
        if spec.label not in batch_labels:
            batch_labels[spec.label] = i
        if spec.uuid is not None:
            if spec.uuid in batch_uuids:
                errors.append(
                    f"Task {i} ('{spec.label}'): duplicate uuid '{spec.uuid}' "
                    f"(also used by task {batch_uuids[spec.uuid]} "
                    f"'{specs[batch_uuids[spec.uuid]].label}')"
                )
            else:
                batch_uuids[spec.uuid] = i

    # Check explicit UUIDs don't collide with existing tasks or nodes.
    for i, spec in enumerate(specs):
        if spec.uuid is None:
            continue
        if spec.uuid in flan_file.tasks:
            errors.append(
                f"Task {i} ('{spec.label}'): uuid '{spec.uuid}' "
                f"collides with an existing task"
            )
        if spec.uuid in flan_file.nodes:
            errors.append(
                f"Task {i} ('{spec.label}'): uuid '{spec.uuid}' "
                f"collides with an existing node"
            )

    # Build existing task lookups.
    existing_labels: dict[str, list[str]] = {}
    for task in flan_file.tasks.values():
        existing_labels.setdefault(task.label, []).append(task.id)
    existing_task_ids = set(flan_file.tasks.keys())

    # Validate each dependency reference and build the batch dependency
    # graph (spec index -> list of spec indices) for cycle detection.
    graph: dict[int, list[int]] = {i: [] for i in range(len(specs))}

    for i, spec in enumerate(specs):
        for dep_ref in spec.depends_on:
            if _looks_like_uuid(dep_ref):
                normalized = str(uuid_module.UUID(dep_ref))
                if spec.uuid is not None and normalized == spec.uuid:
                    errors.append(
                        f"Task {i} ('{spec.label}'): cannot depend on itself "
                        f"(uuid '{dep_ref}')"
                    )
                    continue
                if normalized in batch_uuids:
                    target = batch_uuids[normalized]
                    if target != i:
                        graph[i].append(target)
                    continue
                if normalized in existing_task_ids:
                    continue  # existing task — no cycle possible through it
                errors.append(
                    f"Task {i} ('{spec.label}'): dependency uuid "
                    f"'{dep_ref}' not found"
                )
            else:
                if dep_ref in batch_labels:
                    target = batch_labels[dep_ref]
                    if target == i:
                        errors.append(
                            f"Task {i} ('{spec.label}'): cannot depend on "
                            f"itself (label '{dep_ref}')"
                        )
                    else:
                        graph[i].append(target)
                    continue
                if dep_ref in existing_labels:
                    candidates = existing_labels[dep_ref]
                    if len(candidates) > 1:
                        errors.append(
                            f"Task {i} ('{spec.label}'): dependency "
                            f"'{dep_ref}' is ambiguous "
                            f"({len(candidates)} existing tasks match)"
                        )
                    continue
                errors.append(
                    f"Task {i} ('{spec.label}'): dependency "
                    f"'{dep_ref}' not found"
                )

    # Cycle detection on the batch dependency graph (DFS with recursion
    # stack). Existing tasks can't participate in cycles with batch tasks
    # since they can't depend on tasks that don't exist yet.
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {i: WHITE for i in range(len(specs))}

    def visit(node: int, path: list[int]) -> None:
        color[node] = GRAY
        path.append(node)
        for neighbor in graph[node]:
            if color[neighbor] == GRAY:
                cycle_start = path.index(neighbor)
                cycle = path[cycle_start:] + [neighbor]
                labels = [specs[idx].label for idx in cycle]
                errors.append(
                    f"Dependency cycle: {' -> '.join(labels)}"
                )
            elif color[neighbor] == WHITE:
                visit(neighbor, path)
        path.pop()
        color[node] = BLACK

    for i in range(len(specs)):
        if color[i] == WHITE:
            visit(i, [])

    return errors


def import_tasks(
    flan_file: FlanFile,
    node_id: str,
    specs: list[ImportTaskSpec],
) -> ImportResult:
    """Import tasks into ``node_id`` of ``flan_file``.

    The entire batch is pre-validated before any task is created. If any
    issue is found (unresolvable/ambiguous dependencies, self-references,
    UUID collisions, dependency cycles), an ImportError is raised listing
    all problems and no tasks are created.

    Dependencies can be expressed as labels or UUIDs:

    - **UUID references** (strings that parse as UUIDs) resolve against
      explicit UUIDs in the import batch first, then existing task IDs.
    - **Label references** (everything else) resolve against the import
      batch first, then existing tasks in the file.

    Returns an ImportResult with the created tasks.

    Raises ImportError if the target node does not exist or pre-validation
    fails; OperationError or ValidationError from the operations layer on
    invariant violations.
    """
    if node_id not in flan_file.nodes:
        raise ImportError(f"Node {node_id} not found")

    # Pre-validate the entire batch before creating anything.
    errors = _prevalidate_import(flan_file, specs)
    if errors:
        raise ImportError(
            "Import validation failed — no tasks were imported:\n"
            + "\n".join(f"  - {e}" for e in errors)
        )

    result = ImportResult()

    # Label → task_id map for the batch (first occurrence wins).
    batch_labels: dict[str, str] = {}
    # Explicit UUID → task_id map for the batch.
    batch_uuids: dict[str, str] = {}

    # Label → [task_id] for existing tasks (for dep resolution).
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
            author=spec.author,
            task_id=spec.uuid,
        )
        result.tasks.append(task)
        if spec.label not in batch_labels:
            batch_labels[spec.label] = task.id
        if spec.uuid is not None:
            batch_uuids[spec.uuid] = task.id

    # Pass 2: resolve and set dependencies. Pre-validation guarantees
    # every reference resolves unambiguously.
    for spec, task in zip(specs, result.tasks):
        if not spec.depends_on:
            continue
        resolved: list[str] = []
        for dep_ref in spec.depends_on:
            if _looks_like_uuid(dep_ref):
                normalized = str(uuid_module.UUID(dep_ref))
                if normalized in batch_uuids:
                    resolved.append(batch_uuids[normalized])
                else:
                    resolved.append(normalized)  # existing task ID
            else:
                if dep_ref in batch_labels:
                    resolved.append(batch_labels[dep_ref])
                else:
                    # Single existing match guaranteed by pre-validation.
                    resolved.append(existing_labels[dep_ref][0])
        # Deduplicate while preserving order.
        seen: set[str] = set()
        deduped: list[str] = []
        for dep_id in resolved:
            if dep_id not in seen:
                seen.add(dep_id)
                deduped.append(dep_id)
        task.depends_on = deduped

    # Final validation after all mutations.
    from flan.model import validate

    errors = validate(flan_file)
    if errors:
        raise ValidationError("\n".join(errors))

    return result
