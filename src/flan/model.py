"""Flan file model — dataclasses and TOML load/save.

Implements the flat, ID-based encoding from design.md. A flan file contains
a set of nodes (folders) and tasks, each with a UUID. Nodes form a tree via
parent references; tasks belong to a node and may depend on other tasks
within the same file.
"""

from __future__ import annotations

import tomllib
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class NodeKind(StrEnum):
    """The kind of a node (folder)."""

    ROOT = "root"
    VIRTUAL = "virtual"
    REAL = "real"
    REFERENCE = "reference"


class Source(StrEnum):
    """Where a real node's content lives."""

    INLINE = "inline"
    FILE = "file"


class NodeState(StrEnum):
    """Load-time state of a node (conflict detection)."""

    OK = "ok"
    CONFLICT = "conflict"  # inline content + child file present
    MISSING = "missing"  # reference whose child file is missing


class TaskStatus(StrEnum):
    """Lifecycle status of a task.

    new → implemented → complete. Agents may move tasks between new and
    implemented (recording a commit); only the human marks complete.
    """

    NEW = "new"
    IMPLEMENTED = "implemented"
    COMPLETE = "complete"


class RecurrenceUnit(StrEnum):
    """Unit for a recurring task's interval."""

    WEEKS = "weeks"
    MONTHS = "months"
    YEARS = "years"


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass
class Agent:
    """A named assignee that tasks can be assigned to.

    Agents form a per-file master list for quick assignment. The ``id`` is
    a short slug used in the ``[id]`` tree prefix and stored in a task's
    ``assignee`` field; ``name`` is the human-readable display name.
    Assignment is never restricted to this list — any free-text value is
    valid on a task.
    """

    id: str
    name: str


@dataclass
class Task:
    """A single task within a flan file."""

    id: str
    node: str  # parent node ID
    label: str
    description: str | None = None
    begin_date: date | None = None
    target_date: date | None = None
    depends_on: list[str] = field(default_factory=list)
    status: TaskStatus = TaskStatus.NEW
    commit: str | None = None  # reference commit hash, set when implemented
    status_changed_at: datetime | None = None  # UTC timestamp of last status change
    assignee: str | None = None  # free-text assignee (agent id); None = unassigned
    author: str | None = None  # who created the task; None = pre-authorship (v0)
    session_id: str | None = None  # AI session ID for resuming work on this task
    recurrence_interval: int | None = None  # e.g. 1, 2, 3; None = not recurring
    recurrence_unit: RecurrenceUnit | None = None  # weeks/months/years
    recurrence_anchor_day: int | None = None  # original day-of-month; prevents drift
    recurrence_spawned_id: str | None = None  # ID of successor spawned on completion

    def is_deferred(self, today: date | None = None) -> bool:
        """Whether this task is deferred (begin date is in the future).

        Deferred is a calculated state, not a stored status: a task whose
        ``begin_date`` is after ``today`` is treated as not yet ready to
        start. Defaults to the real current date when ``today`` is None.
        """
        if self.begin_date is None:
            return False
        if today is None:
            today = date.today()
        return self.begin_date > today


@dataclass
class Node:
    """A folder in the hierarchy."""

    id: str
    kind: NodeKind
    label: str
    parent: str | None = None  # None for root
    path: str | None = None  # relative to this file's directory (real/reference only)
    source: Source | None = None  # inline or file (real nodes only)
    state: NodeState = NodeState.OK  # runtime state, not persisted


@dataclass
class FlanFile:
    """An in-memory representation of a flan file."""

    path: Path  # absolute path to the flan.toml
    format_version: int = 0  # 0 = pre-authorship; 1 = tasks carry author
    nodes: dict[str, Node] = field(default_factory=dict)
    tasks: dict[str, Task] = field(default_factory=dict)
    agents: dict[str, Agent] = field(default_factory=dict)

    @property
    def root(self) -> Node:
        """Return the root node."""
        for node in self.nodes.values():
            if node.kind == NodeKind.ROOT:
                return node
        raise ValueError("No root node found")

    def children_of(self, node_id: str) -> list[Node]:
        """Return direct children of a node."""
        return [n for n in self.nodes.values() if n.parent == node_id]

    def tasks_in(self, node_id: str) -> list[Task]:
        """Return tasks belonging to a node."""
        return [t for t in self.tasks.values() if t.node == node_id]


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


class ValidationError(Exception):
    """Raised when a flan file violates an invariant."""

    pass


def validate(flan_file: FlanFile) -> list[str]:
    """Validate a FlanFile against design.md invariants.

    Returns a list of error messages. Empty list means valid.
    """
    errors: list[str] = []
    nodes = flan_file.nodes
    tasks = flan_file.tasks

    # 1. Within-file ID uniqueness (nodes and tasks share the ID space)
    all_ids = list(nodes.keys()) + list(tasks.keys())
    if len(all_ids) != len(set(all_ids)):
        seen: set[str] = set()
        for id_ in all_ids:
            if id_ in seen:
                errors.append(f"Duplicate ID: {id_}")
            seen.add(id_)

    # 2. Exactly one root
    roots = [n for n in nodes.values() if n.kind == NodeKind.ROOT]
    if len(roots) == 0:
        errors.append("No root node found")
    elif len(roots) > 1:
        errors.append(f"Multiple root nodes found: {[r.id for r in roots]}")

    # 3. Valid parent references
    for node in nodes.values():
        if node.kind == NodeKind.ROOT:
            if node.parent is not None:
                errors.append(f"Root node {node.id} must not have a parent")
        else:
            if node.parent is None:
                errors.append(f"Non-root node {node.id} has no parent")
            elif node.parent not in nodes:
                errors.append(
                    f"Node {node.id} references unknown parent {node.parent}"
                )

    # 4. No cycles in the node tree
    def has_cycle(node_id: str, visited: set[str]) -> bool:
        if node_id in visited:
            return True
        visited.add(node_id)
        node = nodes.get(node_id)
        if node and node.parent:
            return has_cycle(node.parent, visited)
        return False

    for node_id in nodes:
        if has_cycle(node_id, set()):
            errors.append(f"Cycle detected involving node {node_id}")
            break

    # 5. Tasks reference valid nodes
    for task in tasks.values():
        if task.node not in nodes:
            errors.append(f"Task {task.id} references unknown node {task.node}")

    # 6. Intra-file dependency edges only
    for task in tasks.values():
        for dep_id in task.depends_on:
            if dep_id not in tasks:
                errors.append(
                    f"Task {task.id} depends on unknown task {dep_id} "
                    f"(cross-file dependencies are not allowed)"
                )

    # 7. No dependency cycles
    def has_dep_cycle(task_id: str, visited: set[str]) -> bool:
        if task_id in visited:
            return True
        visited.add(task_id)
        task = tasks.get(task_id)
        if task:
            for dep_id in task.depends_on:
                if has_dep_cycle(dep_id, visited):
                    return True
        return False

    for task_id in tasks:
        if has_dep_cycle(task_id, set()):
            errors.append(f"Dependency cycle detected involving task {task_id}")
            break

    # 8. Agent IDs must be non-empty and must not contain brackets
    #    (brackets would break the [assignee] tree display format)
    for agent in flan_file.agents.values():
        if not agent.id:
            errors.append("Agent ID must not be empty")
        if "[" in agent.id or "]" in agent.id:
            errors.append(
                f"Agent ID '{agent.id}' must not contain '[' or ']'"
            )
        if not agent.name:
            errors.append(f"Agent '{agent.id}' must have a non-empty name")

    # 9. Kind-specific field validation
    for node in nodes.values():
        if node.kind == NodeKind.ROOT:
            if node.path is not None:
                errors.append(f"Root node {node.id} must not have a path")
            if node.source is not None:
                errors.append(f"Root node {node.id} must not have a source")
        elif node.kind == NodeKind.VIRTUAL:
            if node.path is not None:
                errors.append(f"Virtual node {node.id} must not have a path")
            if node.source is not None:
                errors.append(f"Virtual node {node.id} must not have a source")
        elif node.kind == NodeKind.REAL:
            if node.path is None:
                errors.append(f"Real node {node.id} must have a path")
            if node.source is None:
                errors.append(f"Real node {node.id} must have a source")
        elif node.kind == NodeKind.REFERENCE:
            if node.path is None:
                errors.append(f"Reference node {node.id} must have a path")
            if node.source is not None:
                errors.append(f"Reference node {node.id} must not have a source")

    # 10. Recurrence validation
    for task in tasks.values():
        has_interval = task.recurrence_interval is not None
        has_unit = task.recurrence_unit is not None
        if has_interval != has_unit:
            errors.append(
                f"Task {task.id} must set both recurrence_interval and "
                f"recurrence_unit, or neither"
            )
        if has_interval and task.recurrence_interval is not None:
            if task.recurrence_interval < 1:
                errors.append(
                    f"Task {task.id} recurrence_interval must be >= 1"
                )
            if task.begin_date is None:
                errors.append(
                    f"Task {task.id} has recurrence but no begin_date — "
                    f"recurring tasks require a begin date"
                )

    return errors


# ---------------------------------------------------------------------------
# Conflict detection
# ---------------------------------------------------------------------------


def detect_conflicts(flan_file: FlanFile) -> None:
    """Detect load-time conflicts and set node.state accordingly.

    - inline content + child flan file present → CONFLICT
    - reference whose child file is missing → MISSING
    """
    file_dir = flan_file.path.parent

    for node in flan_file.nodes.values():
        if node.kind == NodeKind.REAL and node.source == Source.INLINE:
            # Check if a child flan file exists at the node's path
            if node.path:
                child_file = file_dir / node.path / "flan.toml"
                if child_file.exists():
                    node.state = NodeState.CONFLICT
        elif node.kind == NodeKind.REFERENCE:
            # Check if the child flan file exists
            if node.path:
                child_file = file_dir / node.path / "flan.toml"
                if not child_file.exists():
                    node.state = NodeState.MISSING


# ---------------------------------------------------------------------------
# TOML load/save
# ---------------------------------------------------------------------------


def _serialize_node(node: Node) -> dict[str, Any]:
    """Convert a Node to a TOML-serializable dict."""
    d: dict[str, Any] = {
        "id": node.id,
        "kind": node.kind.value,
        "label": node.label,
    }
    if node.parent is not None:
        d["parent"] = node.parent
    if node.path is not None:
        d["path"] = node.path
    if node.source is not None:
        d["source"] = node.source.value
    return d


def _serialize_task(task: Task) -> dict[str, Any]:
    """Convert a Task to a TOML-serializable dict."""
    d: dict[str, Any] = {
        "id": task.id,
        "node": task.node,
        "label": task.label,
    }
    if task.description is not None:
        d["description"] = task.description
    if task.begin_date is not None:
        d["begin_date"] = task.begin_date.isoformat()
    if task.target_date is not None:
        d["target_date"] = task.target_date.isoformat()
    if task.depends_on:
        d["depends_on"] = task.depends_on
    if task.status != TaskStatus.NEW:
        d["status"] = task.status.value
    if task.commit is not None:
        d["commit"] = task.commit
    if task.status_changed_at is not None:
        d["status_changed_at"] = task.status_changed_at.isoformat()
    if task.assignee is not None:
        d["assignee"] = task.assignee
    if task.author is not None:
        d["author"] = task.author
    if task.session_id is not None:
        d["session_id"] = task.session_id
    if task.recurrence_interval is not None:
        d["recurrence_interval"] = task.recurrence_interval
    if task.recurrence_unit is not None:
        d["recurrence_unit"] = task.recurrence_unit.value
    if task.recurrence_anchor_day is not None:
        d["recurrence_anchor_day"] = task.recurrence_anchor_day
    if task.recurrence_spawned_id is not None:
        d["recurrence_spawned_id"] = task.recurrence_spawned_id
    return d


def _serialize_agent(agent: Agent) -> dict[str, Any]:
    """Convert an Agent to a TOML-serializable dict."""
    return {"id": agent.id, "name": agent.name}


def _parse_node(d: dict[str, Any]) -> Node:
    """Parse a dict into a Node."""
    return Node(
        id=d["id"],
        kind=NodeKind(d["kind"]),
        label=d["label"],
        parent=d.get("parent"),
        path=d.get("path"),
        source=Source(d["source"]) if "source" in d else None,
    )


def _parse_task(d: dict[str, Any]) -> Task:
    """Parse a dict into a Task."""
    begin_date = None
    if "begin_date" in d:
        raw = d["begin_date"]
        if isinstance(raw, str):
            begin_date = date.fromisoformat(raw)
        elif isinstance(raw, date):
            begin_date = raw
    target_date = None
    if "target_date" in d:
        raw = d["target_date"]
        if isinstance(raw, str):
            target_date = date.fromisoformat(raw)
        elif isinstance(raw, date):
            target_date = raw
    status_changed_at = None
    if "status_changed_at" in d:
        raw = d["status_changed_at"]
        if isinstance(raw, str):
            status_changed_at = datetime.fromisoformat(raw)
        elif isinstance(raw, datetime):
            status_changed_at = raw
    return Task(
        id=d["id"],
        node=d["node"],
        label=d["label"],
        description=d.get("description"),
        begin_date=begin_date,
        target_date=target_date,
        depends_on=list(d.get("depends_on", [])),
        status=TaskStatus(d["status"]) if "status" in d else TaskStatus.NEW,
        commit=d.get("commit"),
        status_changed_at=status_changed_at,
        assignee=d.get("assignee"),
        author=d.get("author"),
        session_id=d.get("session_id"),
        recurrence_interval=d.get("recurrence_interval"),
        recurrence_unit=(
            RecurrenceUnit(d["recurrence_unit"])
            if "recurrence_unit" in d
            else None
        ),
        recurrence_anchor_day=d.get("recurrence_anchor_day"),
        recurrence_spawned_id=d.get("recurrence_spawned_id"),
    )


def _parse_agent(d: dict[str, Any]) -> Agent:
    """Parse a dict into an Agent."""
    return Agent(id=d["id"], name=d["name"])


def _toml_escape(value: str) -> str:
    """Escape a string for inclusion in a TOML basic string."""
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )


def save(flan_file: FlanFile) -> None:
    """Save a FlanFile to its path as TOML."""
    lines: list[str] = []

    # Format version — written only when >= 1 (v0 files had no version key).
    if flan_file.format_version >= 1:
        lines.append(f"format_version = {flan_file.format_version}")
        lines.append("")

    for agent in flan_file.agents.values():
        lines.append("[[agent]]")
        d = _serialize_agent(agent)
        for key, value in d.items():
            if isinstance(value, str):
                lines.append(f'{key} = "{_toml_escape(value)}"')
            else:
                lines.append(f"{key} = {value}")
        lines.append("")

    for node in flan_file.nodes.values():
        lines.append("[[node]]")
        d = _serialize_node(node)
        for key, value in d.items():
            if isinstance(value, str):
                lines.append(f'{key} = "{_toml_escape(value)}"')
            else:
                lines.append(f"{key} = {value}")
        lines.append("")

    for task in flan_file.tasks.values():
        lines.append("[[task]]")
        d = _serialize_task(task)
        for key, value in d.items():
            if isinstance(value, str):
                lines.append(f'{key} = "{_toml_escape(value)}"')
            elif isinstance(value, list):
                items = ", ".join(f'"{_toml_escape(v)}"' for v in value)
                lines.append(f"{key} = [{items}]")
            else:
                lines.append(f"{key} = {value}")
        lines.append("")

    flan_file.path.write_text("\n".join(lines), encoding="utf-8")


def load(path: Path) -> FlanFile:
    """Load a flan file from disk.

    Raises ValidationError if the file violates invariants.
    Sets node.state for conflict/missing detection.

    Performs format migration: files at version 0 (no ``format_version`
    key) are upgraded to version 1 by backfilling ``author`` on every
    task with the current user. The caller is responsible for saving
    the file after load if migration occurred.
    """
    path = path.resolve()
    with open(path, "rb") as f:
        data = tomllib.load(f)

    format_version = data.get("format_version", 0)
    if not isinstance(format_version, int):
        format_version = 0

    flan_file = FlanFile(path=path, format_version=format_version)

    for agent_data in data.get("agent", []):
        agent = _parse_agent(agent_data)
        flan_file.agents[agent.id] = agent

    for node_data in data.get("node", []):
        node = _parse_node(node_data)
        flan_file.nodes[node.id] = node

    for task_data in data.get("task", []):
        task = _parse_task(task_data)
        flan_file.tasks[task.id] = task

    # Validate
    errors = validate(flan_file)
    if errors:
        raise ValidationError("\n".join(errors))

    # Detect conflicts
    detect_conflicts(flan_file)

    # Migrate v0 → v1: backfill author on all tasks with the current user.
    if flan_file.format_version < 1:
        from flan.config import get_user

        current_user = get_user()
        for task in flan_file.tasks.values():
            if task.author is None:
                task.author = current_user
        flan_file.format_version = 1

    return flan_file


def new_file(path: Path, root_label: str) -> FlanFile:
    """Create a new, empty FlanFile with just a root node."""
    root_id = str(uuid.uuid4())
    root = Node(id=root_id, kind=NodeKind.ROOT, label=root_label)
    return FlanFile(path=path, format_version=1, nodes={root_id: root}, tasks={})
