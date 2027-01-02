"""Operations — model-level mutations on flan files (milestone M4).

Implements the operations from design.md:
- Add virtual folder; add real folder (adopt → reference, else inline).
- Attach directory to a virtual folder (virtual → real inline, placement rules).
- Add/edit tasks (label, description, target date).
- Split (inline → reference) and merge back (reference → inline).
- Unified boundary validation: refuse operations that strand dependency edges.
- Write routing: writes go to the correct file per the governing rule.
"""

from __future__ import annotations

import calendar
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from flan.model import (
    Agent,
    FlanFile,
    Node,
    NodeKind,
    NodeState,
    RecurrenceUnit,
    Source,
    Task,
    TaskStatus,
    ValidationError,
    load,
    new_file,
    save,
    validate,
)

FLAN_FILENAME = "flan.toml"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class OperationError(Exception):
    """Base class for operation failures."""

    pass


class BoundaryViolationError(OperationError):
    """Raised when an operation would strand a dependency edge across files."""

    def __init__(self, conflicts: list[str]) -> None:
        self.conflicts = conflicts
        super().__init__(
            "Operation refused — cross-file dependency edges would be stranded:\n"
            + "\n".join(f"  - {c}" for c in conflicts)
        )


class PlacementError(OperationError):
    """Raised when a directory fails placement rules for conversion."""

    pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def slugify(label: str) -> str:
    """Convert a label to a filesystem-safe slug."""
    slug = label.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", slug)
    slug = slug.strip("-")
    return slug or "unnamed"


def _new_id() -> str:
    """Generate a new UUID for a node or task."""
    return str(uuid.uuid4())


def _subtree_node_ids(flan_file: FlanFile, node_id: str) -> set[str]:
    """Return all node IDs in the subtree rooted at ``node_id`` (inclusive)."""
    result: set[str] = set()
    stack = [node_id]
    while stack:
        current = stack.pop()
        if current in result:
            continue
        result.add(current)
        for child in flan_file.children_of(current):
            stack.append(child.id)
    return result


def _subtree_task_ids(flan_file: FlanFile, node_id: str) -> set[str]:
    """Return all task IDs in the subtree rooted at ``node_id``."""
    node_ids = _subtree_node_ids(flan_file, node_id)
    return {
        task.id
        for task in flan_file.tasks.values()
        if task.node in node_ids
    }


def _find_dependency_conflicts(
    flan_file: FlanFile,
    moving_task_ids: set[str],
) -> list[str]:
    """Find tasks whose dependency edges would be stranded by a move.

    Returns a list of human-readable conflict descriptions. Empty means safe.
    """
    conflicts: list[str] = []
    all_task_ids = set(flan_file.tasks.keys())
    staying_task_ids = all_task_ids - moving_task_ids

    for task_id in moving_task_ids:
        task = flan_file.tasks[task_id]
        for dep_id in task.depends_on:
            if dep_id in staying_task_ids:
                dep = flan_file.tasks[dep_id]
                conflicts.append(
                    f"Task '{task.label}' ({task_id[:8]}) depends on "
                    f"'{dep.label}' ({dep_id[:8]}) which would stay behind"
                )

    for task_id in staying_task_ids:
        task = flan_file.tasks[task_id]
        for dep_id in task.depends_on:
            if dep_id in moving_task_ids:
                dep = flan_file.tasks[dep_id]
                conflicts.append(
                    f"Task '{task.label}' ({task_id[:8]}) depends on "
                    f"'{dep.label}' ({dep_id[:8]}) which would move away"
                )

    return conflicts


def _check_boundary(
    flan_file: FlanFile,
    moving_task_ids: set[str],
) -> None:
    """Raise BoundaryViolationError if moving tasks would strand dep edges."""
    conflicts = _find_dependency_conflicts(flan_file, moving_task_ids)
    if conflicts:
        raise BoundaryViolationError(conflicts)


def _validate_after(flan_file: FlanFile) -> None:
    """Validate a FlanFile after mutation; raise on errors."""
    errors = validate(flan_file)
    if errors:
        raise ValidationError("\n".join(errors))


# ---------------------------------------------------------------------------
# File creation (first run)
# ---------------------------------------------------------------------------


def create_file(dir_path: Path, root_label: str | None = None) -> FlanFile:
    """Create a new flan file in ``dir_path`` with a single root node.

    The root is labeled after the directory unless ``root_label`` is
    given (it can be renamed in the UI afterwards). Refuses if a flan
    file already exists there. Returns the saved FlanFile.
    """
    dir_path = dir_path.resolve()
    path = dir_path / FLAN_FILENAME
    if path.exists():
        raise OperationError(f"A {FLAN_FILENAME} already exists at {path}")

    label = root_label or dir_path.name or "root"
    flan_file = new_file(path, label)
    save_file(flan_file)
    return flan_file


# ---------------------------------------------------------------------------
# Add virtual folder
# ---------------------------------------------------------------------------


def add_virtual_folder(
    flan_file: FlanFile,
    parent_id: str,
    label: str,
) -> Node:
    """Add a virtual folder under ``parent_id``. Returns the new node."""
    if parent_id not in flan_file.nodes:
        raise OperationError(f"Parent node {parent_id} not found")

    node = Node(
        id=_new_id(),
        kind=NodeKind.VIRTUAL,
        label=label,
        parent=parent_id,
    )
    flan_file.nodes[node.id] = node
    _validate_after(flan_file)
    return node


# ---------------------------------------------------------------------------
# Add real folder
# ---------------------------------------------------------------------------


def add_real_folder(
    flan_file: FlanFile,
    parent_id: str,
    label: str,
    dir_path: Path,
) -> Node:
    """Add a real folder under ``parent_id`` pointing at ``dir_path``.

    If a flan file already exists in ``dir_path``, the node is a reference
    (adopted, read-through). Otherwise it is an inline real node.

    Returns the new node.
    """
    if parent_id not in flan_file.nodes:
        raise OperationError(f"Parent node {parent_id} not found")

    file_dir = flan_file.path.parent
    dir_path = dir_path.resolve()

    # Compute path relative to the flan file's directory
    try:
        rel_path = dir_path.relative_to(file_dir.resolve())
    except ValueError:
        raise PlacementError(
            f"Directory {dir_path} is not inside the region governed by "
            f"{flan_file.path.parent}"
        )

    rel_str = str(rel_path)

    # Check: not already represented by another node
    for node in flan_file.nodes.values():
        if node.path == rel_str:
            raise PlacementError(
                f"Directory '{rel_str}' is already represented by node "
                f"'{node.label}' ({node.id[:8]})"
            )

    # Check: directory must lie inside the governed region (not inside a
    # directory that has its own flan file, unless that file is the target)
    child_flan = dir_path / FLAN_FILENAME

    if child_flan.is_file():
        # A file cannot adopt its own directory: that would save a reference
        # cycle which only the view layer would detect on the next reload.
        if child_flan.resolve() == flan_file.path.resolve():
            raise PlacementError(
                f"Directory {dir_path} contains the current flan file "
                f"{flan_file.path} — adding it would create a reference cycle"
            )

        # Adopt case: reference node
        node = Node(
            id=_new_id(),
            kind=NodeKind.REFERENCE,
            label=label,
            parent=parent_id,
            path=rel_str,
        )
    else:
        # Inline case: real node with inline source
        # But first check it's not inside another flan file's territory
        _check_governing_region(flan_file, dir_path)
        node = Node(
            id=_new_id(),
            kind=NodeKind.REAL,
            label=label,
            parent=parent_id,
            path=rel_str,
            source=Source.INLINE,
        )

    flan_file.nodes[node.id] = node
    _validate_after(flan_file)
    return node


def _check_governing_region(flan_file: FlanFile, dir_path: Path) -> None:
    """Ensure ``dir_path`` is not inside a directory with its own flan file.

    Walks up from ``dir_path`` toward the flan file's directory; if any
    intermediate directory contains a flan.toml, the placement is refused.
    """
    file_dir = flan_file.path.parent.resolve()
    current = dir_path.resolve()

    while current != file_dir:
        candidate = current / FLAN_FILENAME
        if candidate.is_file() and current != dir_path:
            raise PlacementError(
                f"Directory {dir_path} is inside {current} which has its own "
                f"{FLAN_FILENAME} — overlapping governed trees are not allowed"
            )
        parent = current.parent
        if parent == current:
            break
        current = parent


# ---------------------------------------------------------------------------
# Attach directory to virtual folder
# ---------------------------------------------------------------------------


def attach_directory(
    flan_file: FlanFile,
    node_id: str,
    dir_path: Path,
) -> Node:
    """Convert a virtual folder to a real (inline) folder at ``dir_path``.

    Subject to placement rules:
    - Directory must lie inside the region governed by the current file.
    - Directory must not already be represented by another node.
    - Directory must not already contain a flan file (that is the adopt case).

    Returns the updated node.
    """
    if node_id not in flan_file.nodes:
        raise OperationError(f"Node {node_id} not found")

    node = flan_file.nodes[node_id]
    if node.kind != NodeKind.VIRTUAL:
        raise OperationError(
            f"Node '{node.label}' ({node_id[:8]}) is not a virtual folder"
        )

    file_dir = flan_file.path.parent.resolve()
    dir_path = dir_path.resolve()

    # Placement rule 1: inside the governed region
    try:
        rel_path = dir_path.relative_to(file_dir)
    except ValueError:
        raise PlacementError(
            f"Directory {dir_path} is not inside the region governed by "
            f"{file_dir}"
        )

    rel_str = str(rel_path)

    # Placement rule 2: not already represented by another node
    for other in flan_file.nodes.values():
        if other.id != node_id and other.path == rel_str:
            raise PlacementError(
                f"Directory '{rel_str}' is already represented by node "
                f"'{other.label}' ({other.id[:8]})"
            )

    # Placement rule 3: must not already contain a flan file
    if (dir_path / FLAN_FILENAME).is_file():
        raise PlacementError(
            f"Directory '{rel_str}' already contains a {FLAN_FILENAME} — "
            f"use add_real_folder to adopt it as a reference instead"
        )

    # Also check governing region (no intermediate flan files)
    _check_governing_region(flan_file, dir_path)

    # Create the directory if missing
    dir_path.mkdir(parents=True, exist_ok=True)

    # Convert virtual → real inline
    node.kind = NodeKind.REAL
    node.path = rel_str
    node.source = Source.INLINE

    _validate_after(flan_file)
    return node


# ---------------------------------------------------------------------------
# Task operations
# ---------------------------------------------------------------------------


def add_task(
    flan_file: FlanFile,
    node_id: str,
    label: str,
    description: str | None = None,
    begin_date: date | None = None,
    target_date: date | None = None,
    depends_on: list[str] | None = None,
    assignee: str | None = None,
    author: str | None = None,
    session_id: str | None = None,
    recurrence_interval: int | None = None,
    recurrence_unit: RecurrenceUnit | None = None,
    task_id: str | None = None,
) -> Task:
    """Add a task to ``node_id``. Returns the new task.

    If ``task_id`` is provided, it is used as the task's ID instead of
    generating a new UUID. Raises OperationError if the ID collides with
    an existing node or task.

    If ``author`` is None, it defaults to the current user (via
    ``config.get_user()``).
    """
    if node_id not in flan_file.nodes:
        raise OperationError(f"Node {node_id} not found")

    if task_id is not None:
        if task_id in flan_file.tasks or task_id in flan_file.nodes:
            raise OperationError(f"ID collision: {task_id} already exists")
        id_ = task_id
    else:
        id_ = _new_id()

    if author is None:
        from flan.config import get_user

        author = get_user()

    # Capture anchor day from begin_date for months/years recurrence
    anchor_day = None
    if (
        recurrence_interval is not None
        and recurrence_unit is not None
        and recurrence_unit != RecurrenceUnit.WEEKS
        and begin_date is not None
    ):
        anchor_day = begin_date.day

    task = Task(
        id=id_,
        node=node_id,
        label=label,
        description=description,
        begin_date=begin_date,
        target_date=target_date,
        depends_on=depends_on or [],
        assignee=assignee,
        author=author,
        session_id=session_id,
        recurrence_interval=recurrence_interval,
        recurrence_unit=recurrence_unit,
        recurrence_anchor_day=anchor_day,
    )
    flan_file.tasks[task.id] = task
    _validate_after(flan_file)
    return task


def edit_task(
    flan_file: FlanFile,
    task_id: str,
    label: str | None = None,
    description: str | None = None,
    target_date: date | None = None,
) -> Task:
    """Edit a task's label, description, or target date.

    Pass None for any field to leave it unchanged. To clear a field,
    pass the appropriate empty value (e.g. empty string for description).
    Returns the updated task.
    """
    if task_id not in flan_file.tasks:
        raise OperationError(f"Task {task_id} not found")

    task = flan_file.tasks[task_id]
    if label is not None:
        task.label = label
    if description is not None:
        task.description = description
    if target_date is not None:
        task.target_date = target_date

    _validate_after(flan_file)
    return task


def update_task(
    flan_file: FlanFile,
    task_id: str,
    *,
    label: str,
    description: str | None,
    target_date: date | None,
    begin_date: date | None = None,
    assignee: str | None = None,
    session_id: str | None = None,
    recurrence_interval: int | None = None,
    recurrence_unit: RecurrenceUnit | None = None,
) -> Task:
    """Full-update a task's label, description, dates, assignee, session.

    Unlike ``edit_task`` (partial update), every field is replaced; pass
    None for description/begin_date/target_date/assignee/session_id to
    clear them. Returns the updated task.

    When recurrence is set/changed, the anchor day is recaptured from
    begin_date (for months/years). When recurrence is cleared, the anchor
    day and any spawned reference are also cleared.
    """
    if task_id not in flan_file.tasks:
        raise OperationError(f"Task {task_id} not found")
    if not label:
        raise OperationError("Label must not be empty")

    task = flan_file.tasks[task_id]
    task.label = label
    task.description = description
    task.begin_date = begin_date
    task.target_date = target_date
    task.assignee = assignee
    task.session_id = session_id
    task.recurrence_interval = recurrence_interval
    task.recurrence_unit = recurrence_unit

    # Manage anchor day
    if recurrence_interval is not None and recurrence_unit is not None:
        if recurrence_unit != RecurrenceUnit.WEEKS and begin_date is not None:
            task.recurrence_anchor_day = begin_date.day
        elif recurrence_unit == RecurrenceUnit.WEEKS:
            task.recurrence_anchor_day = None
    else:
        task.recurrence_anchor_day = None
        task.recurrence_spawned_id = None

    _validate_after(flan_file)
    return task


def set_task_assignee(
    flan_file: FlanFile,
    task_id: str,
    assignee: str | None,
) -> Task:
    """Set a task's assignee. Pass None to clear. Returns the updated task.

    The assignee is free text — it does not need to match an entry in the
    file's agent master list.
    """
    if task_id not in flan_file.tasks:
        raise OperationError(f"Task {task_id} not found")

    task = flan_file.tasks[task_id]
    task.assignee = assignee
    _validate_after(flan_file)
    return task


def set_task_session_id(
    flan_file: FlanFile,
    task_id: str,
    session_id: str | None,
) -> Task:
    """Set a task's AI session ID. Pass None to clear. Returns the updated task.

    The session ID is free text — it identifies an AI CLI session that
    can be resumed for this task (see ``resume_command`` in config.py).
    """
    if task_id not in flan_file.tasks:
        raise OperationError(f"Task {task_id} not found")

    task = flan_file.tasks[task_id]
    task.session_id = session_id
    _validate_after(flan_file)
    return task


def set_task_commit(
    flan_file: FlanFile,
    task_id: str,
    commit: str | None,
) -> Task:
    """Set a task's reference commit hash. Pass None to clear. Returns the
    updated task.

    Unlike ``set_task_status`` — which preserves the commit across status
    transitions and only overwrites it when a new hash is passed — this
    overwrites the commit unconditionally. Use it to correct a recorded
    hash (e.g. after cherry-picking produced a new one) or to remove one.
    """
    if task_id not in flan_file.tasks:
        raise OperationError(f"Task {task_id} not found")

    task = flan_file.tasks[task_id]
    task.commit = commit
    _validate_after(flan_file)
    return task


def set_task_status(
    flan_file: FlanFile,
    task_id: str,
    status: TaskStatus,
    commit: str | None = None,
) -> Task:
    """Set a task's status, optionally recording a reference commit.

    The commit hash is preserved across all status transitions — it is
    only cleared when explicitly overwritten by passing a new ``commit``
    value. This means cycling a task through statuses (e.g. implemented →
    complete → new → implemented) retains the original commit hash.

    Records ``status_changed_at`` as the current UTC time whenever the
    status actually changes.

    Returns the updated task.
    """
    if task_id not in flan_file.tasks:
        raise OperationError(f"Task {task_id} not found")

    task = flan_file.tasks[task_id]
    if task.status != status:
        task.status = status
        task.status_changed_at = datetime.now(timezone.utc)
    if commit is not None:
        task.commit = commit

    _validate_after(flan_file)
    return task


# ---------------------------------------------------------------------------
# Recurrence
# ---------------------------------------------------------------------------


def _add_interval(
    base: date,
    interval: int,
    unit: RecurrenceUnit,
    anchor_day: int | None,
) -> date:
    """Calculate the next date by adding ``interval`` ``unit`` to ``base``.

    For weeks, simple timedelta. For months and years, the anchor day
    (original day-of-month) is used when set, clamped to the target month's
    last day. This prevents drift: Jan 31 + 1mo → Feb 28 → Mar 31 (not Mar 28).
    """
    if unit == RecurrenceUnit.WEEKS:
        return base + timedelta(weeks=interval)

    if unit == RecurrenceUnit.MONTHS:
        total_months = base.month - 1 + interval
        year = base.year + total_months // 12
        month = total_months % 12 + 1
        day = anchor_day if anchor_day is not None else base.day
        last_day = calendar.monthrange(year, month)[1]
        return date(year, month, min(day, last_day))

    if unit == RecurrenceUnit.YEARS:
        year = base.year + interval
        month = base.month
        day = anchor_day if anchor_day is not None else base.day
        last_day = calendar.monthrange(year, month)[1]
        return date(year, month, min(day, last_day))

    raise OperationError(f"Unknown recurrence unit: {unit}")


def is_recurrence_modified(flan_file: FlanFile, task_id: str) -> bool:
    """Check whether a task's spawned successor has been modified.

    Returns True if the successor exists and its status is no longer NEW
    or its label differs from the original. Used to refuse cycling back
    from complete when the successor has been touched.
    """
    task = flan_file.tasks.get(task_id)
    if task is None or task.recurrence_spawned_id is None:
        return False
    successor = flan_file.tasks.get(task.recurrence_spawned_id)
    if successor is None:
        return False
    return (
        successor.status != TaskStatus.NEW
        or successor.label != task.label
    )


def spawn_recurrence(flan_file: FlanFile, task_id: str) -> Task | None:
    """Spawn the successor task for a recurring task being completed.

    Creates a new task with the same label, description, node, assignee,
    and recurrence rule. The successor's begin_date is calculated from the
    original's begin_date plus the interval (using anchor day to prevent
    drift). Target date shifts by the same interval if set. The successor
    starts with status NEW and no dependencies.

    Sets ``recurrence_spawned_id`` on the original to the successor's ID.

    Returns the new successor task, or None if the task is not recurring
    or has already spawned a successor.
    """
    task = flan_file.tasks.get(task_id)
    if task is None:
        raise OperationError(f"Task {task_id} not found")

    if task.recurrence_interval is None or task.recurrence_unit is None:
        return None
    if task.recurrence_spawned_id is not None:
        return None  # Already spawned
    if task.begin_date is None:
        raise OperationError(
            f"Task '{task.label}' has recurrence but no begin_date"
        )

    # Calculate next dates
    next_begin = _add_interval(
        task.begin_date,
        task.recurrence_interval,
        task.recurrence_unit,
        task.recurrence_anchor_day,
    )
    next_target = None
    if task.target_date is not None:
        # Target date shifts by the same interval but uses its own day,
        # not the begin_date's anchor day.
        next_target = _add_interval(
            task.target_date,
            task.recurrence_interval,
            task.recurrence_unit,
            None,  # No anchor day for target_date — use its own day
        )

    # Determine anchor day for the successor: inherit if set, otherwise
    # capture from the original's begin_date (for months/years only).
    anchor_day = task.recurrence_anchor_day
    if anchor_day is None and task.recurrence_unit != RecurrenceUnit.WEEKS:
        anchor_day = task.begin_date.day

    successor = Task(
        id=_new_id(),
        node=task.node,
        label=task.label,
        description=task.description,
        begin_date=next_begin,
        target_date=next_target,
        depends_on=[],  # Successor starts with no dependencies
        status=TaskStatus.NEW,
        assignee=task.assignee,
        author=task.author,  # Inherit author from the original task
        recurrence_interval=task.recurrence_interval,
        recurrence_unit=task.recurrence_unit,
        recurrence_anchor_day=anchor_day,
    )
    flan_file.tasks[successor.id] = successor
    task.recurrence_spawned_id = successor.id

    _validate_after(flan_file)
    return successor


def delete_successor(flan_file: FlanFile, task_id: str) -> Task | None:
    """Delete the spawned successor of a recurring task and clear the reference.

    Also clears any ``recurrence_spawned_id`` references pointing to the
    deleted successor from other tasks (e.g., if the successor had itself
    spawned a successor, that grandchild's predecessor link is cleaned up).

    Returns the deleted successor task, or None if there was no successor.
    """
    task = flan_file.tasks.get(task_id)
    if task is None:
        raise OperationError(f"Task {task_id} not found")
    if task.recurrence_spawned_id is None:
        return None

    successor_id = task.recurrence_spawned_id
    successor = flan_file.tasks.get(successor_id)
    task.recurrence_spawned_id = None

    if successor is None:
        return None

    # Clear any references to the successor from other tasks
    for t in flan_file.tasks.values():
        if t.recurrence_spawned_id == successor_id:
            t.recurrence_spawned_id = None
        if successor_id in t.depends_on:
            t.depends_on.remove(successor_id)

    del flan_file.tasks[successor_id]
    _validate_after(flan_file)
    return successor


def delete_task(flan_file: FlanFile, task_id: str) -> None:
    """Delete a task. Also removes it from any depends_on lists."""
    if task_id not in flan_file.tasks:
        raise OperationError(f"Task {task_id} not found")

    del flan_file.tasks[task_id]
    # Remove from all depends_on lists
    for task in flan_file.tasks.values():
        if task_id in task.depends_on:
            task.depends_on.remove(task_id)

    _validate_after(flan_file)


def reorder_task(flan_file: FlanFile, task_id: str, direction: str) -> Task:
    """Move a new task up or down within its group in file order.

    Only tasks with status ``new`` can be reordered. The task swaps places
    with the previous (``direction="up"``) or next (``direction="down"``)
    new task belonging to the same node, in the file's task order. Tasks
    of other nodes or statuses keep their relative positions. Since the
    view renders new tasks in file order, the swap is directly visible in
    the TUI and persists across save/load cycles.

    Returns the moved task.

    Raises:
        OperationError: if the task is not found, is not new, the direction
            is invalid, or the task is already at the top/bottom of its
            group.
    """
    if task_id not in flan_file.tasks:
        raise OperationError(f"Task {task_id} not found")
    if direction not in ("up", "down"):
        raise OperationError(f"Invalid direction: {direction!r}")

    task = flan_file.tasks[task_id]
    if task.status != TaskStatus.NEW:
        raise OperationError(
            f"Only new tasks can be reordered (task '{task.label}' is {task.status})"
        )

    # Candidate swap partners: new tasks of the same node, in file order.
    order = list(flan_file.tasks)
    group = [
        tid
        for tid in order
        if flan_file.tasks[tid].node == task.node
        and flan_file.tasks[tid].status == TaskStatus.NEW
    ]
    index = group.index(task_id)
    partner_index = index - 1 if direction == "up" else index + 1
    if partner_index < 0 or partner_index >= len(group):
        edge = "top" if direction == "up" else "bottom"
        raise OperationError(f"Task '{task.label}' is already at the {edge} of its group")

    # Swap the two tasks' positions in the file's global task order.
    partner_id = group[partner_index]
    i, j = order.index(task_id), order.index(partner_id)
    order[i], order[j] = order[j], order[i]
    flan_file.tasks = {tid: flan_file.tasks[tid] for tid in order}

    _validate_after(flan_file)
    return task


# ---------------------------------------------------------------------------
# Agent operations
# ---------------------------------------------------------------------------


def add_agent(flan_file: FlanFile, agent_id: str, name: str) -> Agent:
    """Add an agent to the file's master list. Returns the new agent.

    Raises OperationError if the id is empty, contains brackets, or is
    already in use.
    """
    agent_id = agent_id.strip()
    name = name.strip()
    if not agent_id:
        raise OperationError("Agent ID must not be empty")
    if "[" in agent_id or "]" in agent_id:
        raise OperationError("Agent ID must not contain '[' or ']'")
    if not name:
        raise OperationError("Agent name must not be empty")
    if agent_id in flan_file.agents:
        raise OperationError(f"Agent '{agent_id}' already exists")

    agent = Agent(id=agent_id, name=name)
    flan_file.agents[agent_id] = agent
    _validate_after(flan_file)
    return agent


def remove_agent(flan_file: FlanFile, agent_id: str) -> None:
    """Remove an agent from the file's master list.

    Tasks that reference this agent keep their free-text assignee value;
    only the master-list entry is removed.
    """
    if agent_id not in flan_file.agents:
        raise OperationError(f"Agent '{agent_id}' not found")
    del flan_file.agents[agent_id]
    _validate_after(flan_file)


def rename_agent(flan_file: FlanFile, agent_id: str, new_name: str) -> Agent:
    """Rename an agent's display name. Returns the updated agent.

    The agent ID (used in task assignee values and tree prefixes) is
    unchanged.
    """
    if agent_id not in flan_file.agents:
        raise OperationError(f"Agent '{agent_id}' not found")
    new_name = new_name.strip()
    if not new_name:
        raise OperationError("Agent name must not be empty")

    agent = flan_file.agents[agent_id]
    agent.name = new_name
    _validate_after(flan_file)
    return agent


# ---------------------------------------------------------------------------
# Folder operations
# ---------------------------------------------------------------------------


def delete_node(flan_file: FlanFile, node_id: str) -> None:
    """Delete a folder node and its subtree from the file.

    Removes the node, all descendant nodes, and all tasks in the subtree
    from this file. Deleted tasks are scrubbed from the ``depends_on``
    lists of remaining tasks. The root node cannot be deleted.

    Directories and referenced child files are left on disk: removing a
    reference node leaves the child file behind as a standalone root.
    """
    if node_id not in flan_file.nodes:
        raise OperationError(f"Node {node_id} not found")

    node = flan_file.nodes[node_id]
    if node.kind == NodeKind.ROOT:
        raise OperationError("Cannot delete the root node")

    subtree_node_ids = _subtree_node_ids(flan_file, node_id)
    subtree_task_ids = _subtree_task_ids(flan_file, node_id)

    for nid in subtree_node_ids:
        del flan_file.nodes[nid]
    for tid in subtree_task_ids:
        del flan_file.tasks[tid]

    # Scrub deleted tasks from remaining depends_on lists
    for task in flan_file.tasks.values():
        task.depends_on = [
            dep_id for dep_id in task.depends_on if dep_id not in subtree_task_ids
        ]

    _validate_after(flan_file)


def dissolve_node(flan_file: FlanFile, node_id: str) -> None:
    """Dissolve a folder node: reparent its content, then remove it.

    All direct child nodes are reparented to the dissolved node's parent,
    and all direct tasks are moved to the parent. The node itself is then
    deleted. Unlike delete_node, the subtree is preserved — only the folder
    itself is removed.

    Paths are relative to the file's directory (not the parent node), so
    reparenting within the same file requires no path recomputation.

    The root node cannot be dissolved. Reference nodes cannot be dissolved
    (their content lives in a child file; removing the reference is what
    delete_node already does). A reference node may still be *reparented*
    as a child of a dissolved node.

    Directories on disk are left untouched.
    """
    if node_id not in flan_file.nodes:
        raise OperationError(f"Node {node_id} not found")

    node = flan_file.nodes[node_id]
    if node.kind == NodeKind.ROOT:
        raise OperationError("Cannot dissolve the root node")
    if node.kind == NodeKind.REFERENCE:
        raise OperationError(
            f"Cannot dissolve reference node '{node.label}' ({node_id[:8]}) "
            f"— its content lives in a child file"
        )
    if node.parent is None:
        raise OperationError(f"Node '{node.label}' ({node_id[:8]}) has no parent")

    parent_id = node.parent

    # Reparent direct children to the grandparent
    for child in flan_file.children_of(node_id):
        child.parent = parent_id

    # Move direct tasks to the grandparent
    for task in flan_file.tasks_in(node_id):
        task.node = parent_id

    # Remove the now-empty node
    del flan_file.nodes[node_id]

    _validate_after(flan_file)


def rename_node(flan_file: FlanFile, node_id: str, label: str) -> Node:
    """Rename a node's label. Returns the updated node.

    Note: for reference nodes the displayed label comes from the child
    file's root, so renaming a reference means renaming the child file's
    root node (write-through), not this entry.
    """
    if node_id not in flan_file.nodes:
        raise OperationError(f"Node {node_id} not found")
    if not label:
        raise OperationError("Label must not be empty")

    node = flan_file.nodes[node_id]
    node.label = label
    _validate_after(flan_file)
    return node


def reorder_node(flan_file: FlanFile, node_id: str, direction: str) -> Node:
    """Move a folder up or down within its siblings in file order.

    The node swaps places with the previous (``direction="up"``) or next
    (``direction="down"``) node sharing the same parent, in the file's
    node order. Nodes of other parents keep their relative positions.
    Since the view renders child folders in file order, the swap is
    directly visible in the TUI and persists across save/load cycles.

    The root node cannot be reordered (it has no parent). For reference
    nodes the record lives in the parent file, so pass that file.

    Returns the moved node.

    Raises:
        OperationError: if the node is not found, is the root, the
            direction is invalid, or the node is already at the
            top/bottom of its sibling group.
    """
    if node_id not in flan_file.nodes:
        raise OperationError(f"Node {node_id} not found")
    if direction not in ("up", "down"):
        raise OperationError(f"Invalid direction: {direction!r}")

    node = flan_file.nodes[node_id]
    if node.kind == NodeKind.ROOT or node.parent is None:
        raise OperationError("Cannot reorder the root node")

    # Candidate swap partners: sibling nodes (same parent), in file order.
    order = list(flan_file.nodes)
    group = [
        nid
        for nid in order
        if flan_file.nodes[nid].parent == node.parent
    ]
    index = group.index(node_id)
    partner_index = index - 1 if direction == "up" else index + 1
    if partner_index < 0 or partner_index >= len(group):
        edge = "top" if direction == "up" else "bottom"
        raise OperationError(
            f"Folder '{node.label}' is already at the {edge} of its group"
        )

    # Swap the two nodes' positions in the file's global node order.
    partner_id = group[partner_index]
    i, j = order.index(node_id), order.index(partner_id)
    order[i], order[j] = order[j], order[i]
    flan_file.nodes = {nid: flan_file.nodes[nid] for nid in order}

    _validate_after(flan_file)
    return node


def set_dependencies(
    flan_file: FlanFile,
    task_id: str,
    dep_ids: list[str],
) -> Task:
    """Set a task's dependencies to ``dep_ids`` (same-file tasks only).

    Raises:
        OperationError: if the task or any dependency ID is unknown, or a
            task depends on itself.
        ValidationError: if the new edges would create a dependency cycle.

    Returns the updated task.
    """
    if task_id not in flan_file.tasks:
        raise OperationError(f"Task {task_id} not found")

    for dep_id in dep_ids:
        if dep_id == task_id:
            raise OperationError("A task cannot depend on itself")
        if dep_id not in flan_file.tasks:
            raise OperationError(
                f"Unknown task {dep_id} — dependencies must be same-file tasks"
            )

    task = flan_file.tasks[task_id]
    previous = task.depends_on
    task.depends_on = list(dep_ids)
    try:
        _validate_after(flan_file)
    except ValidationError:
        task.depends_on = previous  # roll back on refusal
        raise
    return task


# ---------------------------------------------------------------------------
# Split (inline → reference)
# ---------------------------------------------------------------------------


def split(
    flan_file: FlanFile,
    node_id: str,
) -> tuple[FlanFile, FlanFile]:
    """Split an inline real node into a reference + child file.

    Creates ``<path>/flan.toml``, moves the subtree into it with IDs
    preserved (the node becomes the child file's root), and replaces the
    inline content in the parent with a reference.

    Returns ``(parent_file, child_file)``.

    Raises:
        OperationError: if the node is not a real inline node.
        BoundaryViolationError: if the move would strand dependency edges.
    """
    if node_id not in flan_file.nodes:
        raise OperationError(f"Node {node_id} not found")

    node = flan_file.nodes[node_id]
    if node.kind != NodeKind.REAL or node.source != Source.INLINE:
        raise OperationError(
            f"Node '{node.label}' ({node_id[:8]}) is not an inline real folder"
        )

    if not node.path:
        raise OperationError(f"Node '{node.label}' has no path")

    file_dir = flan_file.path.parent
    child_dir = file_dir / node.path
    child_path = child_dir / FLAN_FILENAME

    if child_path.exists():
        raise OperationError(
            f"Child file already exists at {child_path} — "
            f"resolve the conflict first"
        )

    # Collect subtree content
    subtree_node_ids = _subtree_node_ids(flan_file, node_id)
    subtree_task_ids = _subtree_task_ids(flan_file, node_id)

    # Boundary validation: refuse if dependency edges would be stranded
    _check_boundary(flan_file, subtree_task_ids)

    # Build the child file
    child_dir.mkdir(parents=True, exist_ok=True)
    child_file = FlanFile(path=child_path)

    # The child inherits the parent's agent master list so that assignee
    # values on moved tasks remain backed by a known agent.
    for agent in flan_file.agents.values():
        child_file.agents[agent.id] = Agent(id=agent.id, name=agent.name)

    # The split node becomes the child's root
    child_root = Node(
        id=node.id,  # ID preserved
        kind=NodeKind.ROOT,
        label=node.label,
    )
    child_file.nodes[node.id] = child_root

    # Move child nodes (everything in subtree except the split node itself)
    for nid in subtree_node_ids:
        if nid == node_id:
            continue
        child_node = flan_file.nodes[nid]
        # Recompute parent: if parent is the split node, new parent is root
        new_parent = child_node.parent
        if new_parent == node_id:
            new_parent = node.id  # points to child root (same ID)
        # Recompute path relative to child file's directory
        new_path = _recompute_path_for_child(child_node, node, file_dir, child_dir)
        moved = Node(
            id=child_node.id,
            kind=child_node.kind,
            label=child_node.label,
            parent=new_parent,
            path=new_path,
            source=child_node.source,
        )
        child_file.nodes[nid] = moved

    # Move tasks
    for tid in subtree_task_ids:
        task = flan_file.tasks[tid]
        moved_task = Task(
            id=task.id,
            node=task.node,
            label=task.label,
            description=task.description,
            begin_date=task.begin_date,
            target_date=task.target_date,
            depends_on=list(task.depends_on),
            status=task.status,
            commit=task.commit,
            status_changed_at=task.status_changed_at,
            assignee=task.assignee,
            session_id=task.session_id,
            recurrence_interval=task.recurrence_interval,
            recurrence_unit=task.recurrence_unit,
            recurrence_anchor_day=task.recurrence_anchor_day,
            recurrence_spawned_id=task.recurrence_spawned_id,
        )
        child_file.tasks[tid] = moved_task

    # Validate child file
    _validate_after(child_file)

    # Now update the parent: remove subtree, replace with reference
    for nid in subtree_node_ids:
        if nid != node_id:
            del flan_file.nodes[nid]
    for tid in subtree_task_ids:
        del flan_file.tasks[tid]

    # Convert the node to a reference
    node.kind = NodeKind.REFERENCE
    node.source = None
    # path stays the same (relative to parent file's directory)

    _validate_after(flan_file)

    # Save both files
    save(child_file)
    save(flan_file)

    return flan_file, child_file


def _recompute_path_for_child(
    child_node: Node,
    split_node: Node,
    parent_file_dir: Path,
    child_dir: Path,
) -> str | None:
    """Recompute a node's path relative to the new child file's directory."""
    if child_node.path is None:
        return None
    # Old absolute path
    old_abs = parent_file_dir / child_node.path
    # New relative path from child_dir
    try:
        return str(old_abs.relative_to(child_dir))
    except ValueError:
        # Path is outside child_dir — should not happen for subtree nodes
        return child_node.path


# ---------------------------------------------------------------------------
# Merge back (reference → inline)
# ---------------------------------------------------------------------------


def merge_back(
    flan_file: FlanFile,
    node_id: str,
) -> FlanFile:
    """Merge a reference node back into its parent file (reference → inline).

    Reverse of split: loads the child file, moves its content into the
    parent with IDs preserved, deletes the child file, and converts the
    reference node to an inline real node.

    Returns the updated parent file.

    Raises:
        OperationError: if the node is not a reference.
        BoundaryViolationError: if the move would strand dependency edges.
    """
    if node_id not in flan_file.nodes:
        raise OperationError(f"Node {node_id} not found")

    node = flan_file.nodes[node_id]
    if node.kind != NodeKind.REFERENCE:
        raise OperationError(
            f"Node '{node.label}' ({node_id[:8]}) is not a reference"
        )

    if not node.path:
        raise OperationError(f"Node '{node.label}' has no path")

    file_dir = flan_file.path.parent
    child_path = file_dir / node.path / FLAN_FILENAME

    if not child_path.is_file():
        raise OperationError(
            f"Child file missing at {child_path} — cannot merge back"
        )

    child_file = load(child_path)

    # ID collision check (effectively impossible with UUIDs, but checked)
    parent_ids = set(flan_file.nodes.keys()) | set(flan_file.tasks.keys())
    child_ids = set(child_file.nodes.keys()) | set(child_file.tasks.keys())
    collisions = parent_ids & child_ids
    # The reference node's own ID will match the child's root ID — that's expected
    collisions.discard(node_id)
    if collisions:
        raise OperationError(
            f"ID collisions during merge-back: {sorted(collisions)}"
        )

    # Boundary validation: check if any task in the child depends on a task
    # in the parent (or vice versa) — those edges would be fine after merge
    # since everything ends up in one file. But we need to check the reverse:
    # tasks in the parent that depend on tasks in the child would be fine too.
    # The real concern is: are there tasks OUTSIDE this reference subtree
    # that depend on tasks INSIDE it? After merge, everything is in one file
    # so those edges become valid. No boundary violation possible on merge-back
    # since we're collapsing two files into one.

    # Move child's content into parent
    child_root_id = child_file.root.id

    for cid, child_node in child_file.nodes.items():
        if cid == child_root_id:
            # Child's root becomes the inline real node (already exists as reference)
            continue
        # Recompute path relative to parent file's directory
        new_path = _recompute_path_for_parent(child_node, node, file_dir, child_path.parent)
        # Recompute parent reference
        new_parent = child_node.parent
        if new_parent == child_root_id:
            new_parent = node_id  # points to the (former) reference node
        moved = Node(
            id=child_node.id,
            kind=child_node.kind,
            label=child_node.label,
            parent=new_parent,
            path=new_path,
            source=child_node.source,
        )
        flan_file.nodes[cid] = moved

    # Merge the child's agents into the parent (add any that are new).
    for agent in child_file.agents.values():
        if agent.id not in flan_file.agents:
            flan_file.agents[agent.id] = Agent(id=agent.id, name=agent.name)

    for tid, task in child_file.tasks.items():
        flan_file.tasks[tid] = Task(
            id=task.id,
            node=task.node if task.node != child_root_id else node_id,
            label=task.label,
            description=task.description,
            begin_date=task.begin_date,
            target_date=task.target_date,
            depends_on=list(task.depends_on),
            status=task.status,
            commit=task.commit,
            status_changed_at=task.status_changed_at,
            assignee=task.assignee,
            session_id=task.session_id,
            recurrence_interval=task.recurrence_interval,
            recurrence_unit=task.recurrence_unit,
            recurrence_anchor_day=task.recurrence_anchor_day,
            recurrence_spawned_id=task.recurrence_spawned_id,
        )

    # Convert reference → real inline
    node.kind = NodeKind.REAL
    node.source = Source.INLINE
    # path stays the same

    _validate_after(flan_file)

    # Save parent, delete child
    save(flan_file)
    child_path.unlink()
    # Remove the now-empty directory if it's empty
    child_dir = child_path.parent
    try:
        child_dir.rmdir()
    except OSError:
        pass  # Directory not empty, leave it

    return flan_file


def _recompute_path_for_parent(
    child_node: Node,
    ref_node: Node,
    parent_file_dir: Path,
    child_dir: Path,
) -> str | None:
    """Recompute a node's path relative to the parent file's directory."""
    if child_node.path is None:
        return None
    # Old absolute path (relative to child_dir)
    old_abs = child_dir / child_node.path
    # New relative path from parent_file_dir
    try:
        return str(old_abs.relative_to(parent_file_dir))
    except ValueError:
        return child_node.path


# ---------------------------------------------------------------------------
# Move (cut/paste) operations
# ---------------------------------------------------------------------------


def _recompute_path_for_move(
    node: Node,
    source_file_dir: Path,
    target_file_dir: Path,
) -> str | None:
    """Recompute a node's path when moving between files.

    Converts the path from relative-to-source to relative-to-target.
    Raises PlacementError if the absolute path falls outside the target
    file's directory (the move would place the node outside the governed
    region).
    """
    if node.path is None:
        return None
    old_abs = (source_file_dir / node.path).resolve()
    try:
        return str(old_abs.relative_to(target_file_dir.resolve()))
    except ValueError:
        raise PlacementError(
            f"Node '{node.label}' ({node.id[:8]}) path '{node.path}' resolves "
            f"outside the target file's directory {target_file_dir} — "
            f"cross-file moves must stay within the governed region"
        )


def move_task(
    source_file: FlanFile,
    task_id: str,
    target_file: FlanFile,
    target_node_id: str,
) -> Task:
    """Move a task to a different parent node, possibly in a different file.

    Same-file move (source_file.path == target_file.path): updates the
    task's node pointer in place. The caller should pass the same FlanFile
    object as both source and target.

    Cross-file move: removes the task from source_file and adds it to
    target_file. Boundary validation ensures no dependency edges are
    stranded. ID collisions in the target file are refused.

    Returns the moved task (now belonging to target_file).

    Raises:
        OperationError: if the task or target node is not found, or an ID
            collision occurs.
        BoundaryViolationError: if the move would strand dependency edges.
        ValidationError: if either file would be invalid after the move.
    """
    if task_id not in source_file.tasks:
        raise OperationError(f"Task {task_id} not found in source file")
    if target_node_id not in target_file.nodes:
        raise OperationError(f"Target node {target_node_id} not found in target file")

    task = source_file.tasks[task_id]
    same_file = source_file.path == target_file.path

    if same_file:
        task.node = target_node_id
        _validate_after(source_file)
        return task

    # Cross-file move
    # Boundary check: moving this task must not strand dependency edges
    _check_boundary(source_file, {task_id})

    # ID collision check
    if task_id in target_file.tasks or task_id in target_file.nodes:
        raise OperationError(
            f"ID collision: {task_id} already exists in target file"
        )

    # Also check that all dependencies are satisfied in the target file.
    # Since cross-file dependencies don't exist yet, any dependency the
    # task has must either move with it (impossible for a single task) or
    # already be in the target — which can't happen. So any dependency at
    # all means the boundary check above already refused. But double-check:
    for dep_id in task.depends_on:
        if dep_id not in target_file.tasks:
            raise BoundaryViolationError([
                f"Task '{task.label}' ({task_id[:8]}) depends on a task "
                f"({dep_id[:8]}) that would not be in the target file"
            ])

    # Perform the move
    del source_file.tasks[task_id]
    # Scrub from source file's depends_on lists
    for t in source_file.tasks.values():
        if task_id in t.depends_on:
            t.depends_on.remove(task_id)

    task.node = target_node_id
    target_file.tasks[task_id] = task

    _validate_after(source_file)
    _validate_after(target_file)
    return task


def move_node(
    source_file: FlanFile,
    node_id: str,
    target_file: FlanFile,
    target_node_id: str,
) -> Node:
    """Move a node and its subtree to a different parent, possibly cross-file.

    Same-file move: updates parent pointers in place.
    Cross-file move: moves the entire subtree (nodes + tasks) to the target
    file, recomputing paths for real/reference nodes and validating
    dependency boundaries.

    The root node cannot be moved. A node cannot be moved into its own
    subtree (cycle prevention).

    Returns the moved node (now belonging to target_file).

    Raises:
        OperationError: if the node or target is not found, the node is the
            root, the target is inside the moved subtree, or an ID collision
            occurs.
        BoundaryViolationError: if the move would strand dependency edges.
        PlacementError: if a real/reference node's path would fall outside
            the target file's governed region.
        ValidationError: if either file would be invalid after the move.
    """
    if node_id not in source_file.nodes:
        raise OperationError(f"Node {node_id} not found in source file")
    if target_node_id not in target_file.nodes:
        raise OperationError(f"Target node {target_node_id} not found in target file")

    node = source_file.nodes[node_id]
    if node.kind == NodeKind.ROOT:
        raise OperationError("Cannot move the root node")

    same_file = source_file.path == target_file.path

    # Cycle prevention: target must not be inside the moved subtree
    subtree_node_ids = _subtree_node_ids(source_file, node_id)
    if same_file and target_node_id in subtree_node_ids:
        raise OperationError(
            f"Cannot move '{node.label}' ({node_id[:8]}) into its own subtree"
        )

    if same_file:
        node.parent = target_node_id
        _validate_after(source_file)
        return node

    # Cross-file move
    subtree_task_ids = _subtree_task_ids(source_file, node_id)

    # For cross-file cycle prevention: target must not be a descendant
    # in the target file's tree either (though this is less likely)
    if target_node_id in subtree_node_ids:
        raise OperationError(
            f"Cannot move '{node.label}' ({node_id[:8]}) into its own subtree"
        )

    # Boundary check on all tasks in the subtree
    if subtree_task_ids:
        _check_boundary(source_file, subtree_task_ids)

    # ID collision check
    all_moving_ids = subtree_node_ids | subtree_task_ids
    target_ids = set(target_file.nodes.keys()) | set(target_file.tasks.keys())
    collisions = all_moving_ids & target_ids
    if collisions:
        raise OperationError(
            f"ID collisions during move: {sorted(collisions)}"
        )

    # Recompute paths for real/reference nodes in the subtree
    source_dir = source_file.path.parent
    target_dir = target_file.path.parent
    path_updates: dict[str, str | None] = {}
    for nid in subtree_node_ids:
        n = source_file.nodes[nid]
        if n.path is not None:
            path_updates[nid] = _recompute_path_for_move(n, source_dir, target_dir)

    # Check dependencies of moving tasks are satisfied in target.
    # All dependencies must either be in the moving set or already in target.
    for tid in subtree_task_ids:
        task = source_file.tasks[tid]
        for dep_id in task.depends_on:
            if dep_id not in subtree_task_ids and dep_id not in target_file.tasks:
                dep = source_file.tasks.get(dep_id)
                dep_label = dep.label if dep else dep_id[:8]
                raise BoundaryViolationError([
                    f"Task '{task.label}' ({tid[:8]}) depends on "
                    f"'{dep_label}' ({dep_id[:8]}) which would stay behind"
                ])

    # Perform the move: remove from source, add to target
    for nid in subtree_node_ids:
        n = source_file.nodes[nid]
        # Update parent: if parent is the moved node, new parent is target
        new_parent = n.parent
        if nid == node_id:
            new_parent = target_node_id
        # Apply path recomputation
        new_path = path_updates.get(nid, n.path)
        moved = Node(
            id=n.id,
            kind=n.kind,
            label=n.label,
            parent=new_parent,
            path=new_path,
            source=n.source,
        )
        target_file.nodes[nid] = moved
        del source_file.nodes[nid]

    for tid in subtree_task_ids:
        task = source_file.tasks[tid]
        # Tasks previously under the moved node now point to it (same ID)
        # Tasks under descendant nodes keep their parent (same ID)
        target_file.tasks[tid] = task
        del source_file.tasks[tid]

    # Scrub moved task IDs from source file's remaining depends_on lists
    for t in source_file.tasks.values():
        t.depends_on = [
            d for d in t.depends_on if d not in subtree_task_ids
        ]

    _validate_after(source_file)
    _validate_after(target_file)
    return target_file.nodes[node_id]


# ---------------------------------------------------------------------------
# Write routing
# ---------------------------------------------------------------------------


def save_file(flan_file: FlanFile) -> None:
    """Save a flan file, routing to the correct path per the governing rule.

    This is a thin wrapper around model.save() that ensures the file's
    directory exists before writing.
    """
    flan_file.path.parent.mkdir(parents=True, exist_ok=True)
    save(flan_file)


def load_for_edit(path: Path) -> FlanFile:
    """Load a flan file for editing. Returns the mutable FlanFile."""
    return load(path)
