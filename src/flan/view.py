"""Read-through view model — turns loaded flan files into a renderable tree.

Implements the read-through browsing rule from design.md: reference subtrees
are loaded from their child files, carry a visible file-boundary marker, and
missing/conflict states are surfaced for display. Reference cycles across
files are detected and raised as ValidationError.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from flan.model import (
    FlanFile,
    Node,
    NodeKind,
    NodeState,
    Task,
    TaskStatus,
    ValidationError,
    load,
)

FLAN_FILENAME = "flan.toml"

# Default number of completed tasks shown per folder before a "show more" node.
COMPLETED_TASK_LIMIT = 5

# Display markers (constants so the UI and tests agree on them).
BOUNDARY_MARKER = "📄"  # root of a reference subtree (file boundary)
VIRTUAL_MARKER = "◇"  # virtual folder (no filesystem path)
REAL_MARKER = "📁"  # real folder with inline content (no child flan file)
CONFLICT_MARKER = "⚠ conflict"  # inline content + child file present
MISSING_MARKER = "⚠ missing"  # reference whose child file is missing
IMPLEMENTED_MARKER = "⚒"  # task implemented; short commit hash follows
COMPLETE_MARKER = "✓"  # task complete (human-confirmed)
SHOW_MORE_MARKER = "…"  # additional completed tasks hidden behind a toggle


@dataclass
class ViewNode:
    """A single item (folder or task) in the rendered tree."""

    id: str
    label: str
    is_task: bool
    flan_file: FlanFile = field(repr=False, compare=False)
    node: Node | None = None
    task: Task | None = None
    boundary: bool = False  # True for the root of a reference subtree
    state: NodeState = NodeState.OK
    children: list[ViewNode] = field(default_factory=list)
    parent: ViewNode | None = field(default=None, repr=False, compare=False)
    is_show_more: bool = False  # True for the "show more completed" pseudo-node
    hidden_count: int = 0  # Number of completed tasks hidden behind this node
    open_count: int = 0  # Non-completed (new + implemented) tasks in this subtree

    @property
    def short_id(self) -> str:
        """Git-style short ID: first 8 hex chars."""
        return self.id[:8]

    @property
    def owner_file(self) -> FlanFile:
        """The file that contains this item's own record.

        For tasks and inline nodes this is ``flan_file``. For the root of
        a reference subtree it is the *parent* file (which holds the
        reference entry), while ``flan_file`` is the child file holding
        the content.
        """
        if self.parent is not None:
            return self.parent.flan_file
        return self.flan_file


def build_view(
    flan_file: FlanFile,
    show_all_completed: bool = False,
    hide_completed: bool = False,
    expanded_completed: set[str] | None = None,
) -> ViewNode:
    """Build the read-through view tree rooted at the file's root node.

    Reference subtrees are loaded from their child files (read-through);
    the reference node's label comes from the child file's root, falling
    back to the path when the child is missing.

    Within each folder, implemented tasks sort first, then new tasks
    (both preserving file order), then completed
    tasks last. Completed tasks are ordered by ``status_changed_at``
    descending (most recently completed first). Tasks without a timestamp
    sort to the bottom. By default only the
    first ``COMPLETED_TASK_LIMIT`` completed tasks are shown per folder,
    with a "show more" pseudo-node for the remainder. Set
    ``show_all_completed`` to show all completed tasks everywhere,
    ``hide_completed`` to hide them entirely, or pass ``expanded_completed``
    (a set of node IDs) to show all completed tasks only under those folders.

    Raises:
        ValidationError: if a reference cycle across files is detected,
            or a child file violates invariants.
    """
    return _build_node(
        flan_file.root,
        flan_file,
        chain=(flan_file.path.resolve(),),
        show_all_completed=show_all_completed,
        hide_completed=hide_completed,
        expanded_completed=expanded_completed or set(),
    )


def _build_node(
    node: Node,
    flan_file: FlanFile,
    chain: tuple[Path, ...],
    boundary: bool = False,
    show_all_completed: bool = False,
    hide_completed: bool = False,
    expanded_completed: set[str] | None = None,
) -> ViewNode:
    """Build the ViewNode for a folder node, resolving references."""
    if expanded_completed is None:
        expanded_completed = set()
    view = ViewNode(
        id=node.id,
        label=node.label,
        is_task=False,
        flan_file=flan_file,
        node=node,
        boundary=boundary,
        state=node.state,
    )

    if node.kind == NodeKind.REFERENCE:
        view.boundary = True
        child_path = _child_path(flan_file, node)
        if child_path is None or not child_path.is_file():
            view.state = NodeState.MISSING
            view.label = node.path or node.label
            return view
        if child_path in chain:
            raise ValidationError(
                f"Reference cycle detected: {child_path} references its own ancestor"
            )
        child = load(child_path)
        view.flan_file = child
        view.state = NodeState.OK
        view.label = child.root.label
        _add_children(
            view,
            child.root,
            child,
            chain + (child_path,),
            show_all_completed=show_all_completed,
            hide_completed=hide_completed,
            expanded_completed=expanded_completed,
        )
        view.open_count = sum(c.open_count for c in view.children)
        return view

    _add_children(
        view,
        node,
        flan_file,
        chain,
        show_all_completed=show_all_completed,
        hide_completed=hide_completed,
        expanded_completed=expanded_completed,
    )
    view.open_count = sum(c.open_count for c in view.children)
    return view


def _add_children(
    view: ViewNode,
    node: Node,
    flan_file: FlanFile,
    chain: tuple[Path, ...],
    show_all_completed: bool = False,
    hide_completed: bool = False,
    expanded_completed: set[str] | None = None,
) -> None:
    """Append child folders (then tasks) of ``node`` to ``view``.

    Tasks are sorted with implemented tasks first (preserving file order),
    then new tasks (also preserving file order),
    then completed tasks last. Completed tasks are sorted by
    ``status_changed_at`` descending (most recently completed first);
    tasks without a timestamp sort to the bottom. Completed tasks are limited to ``COMPLETED_TASK_LIMIT`` per
    folder unless ``show_all_completed`` is True or the folder's ID is in
    ``expanded_completed``. When ``hide_completed`` is True, completed
    tasks are omitted entirely. A "show more" pseudo-node is appended
    when completed tasks are truncated.
    """
    if expanded_completed is None:
        expanded_completed = set()

    for child in flan_file.children_of(node.id):
        child_view = _build_node(
            child,
            flan_file,
            chain,
            show_all_completed=show_all_completed,
            hide_completed=hide_completed,
            expanded_completed=expanded_completed,
        )
        child_view.parent = view
        view.children.append(child_view)

    tasks = flan_file.tasks_in(node.id)
    implemented_tasks = [t for t in tasks if t.status == TaskStatus.IMPLEMENTED]
    new_tasks = [t for t in tasks if t.status == TaskStatus.NEW]
    completed_tasks = [t for t in tasks if t.status == TaskStatus.COMPLETE]

    # Sort completed tasks by status_changed_at descending (most recent first).
    # Tasks without a timestamp (legacy, pre-field) sort to the bottom.
    completed_tasks.sort(
        key=lambda t: t.status_changed_at or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )

    # Implemented tasks first (preserving file order).
    for task in implemented_tasks:
        task_view = _build_task(task, flan_file)
        task_view.parent = view
        view.children.append(task_view)

    # Then new tasks (preserving file order).
    for task in new_tasks:
        task_view = _build_task(task, flan_file)
        task_view.parent = view
        view.children.append(task_view)

    # Completed tasks last, subject to visibility settings.
    if hide_completed:
        return

    show_all_here = (
        show_all_completed or node.id in expanded_completed
    )
    if show_all_here:
        visible_completed = completed_tasks
        hidden = []
    else:
        visible_completed = completed_tasks[:COMPLETED_TASK_LIMIT]
        hidden = completed_tasks[COMPLETED_TASK_LIMIT:] if len(completed_tasks) > COMPLETED_TASK_LIMIT else []

    for task in visible_completed:
        task_view = _build_task(task, flan_file)
        task_view.parent = view
        view.children.append(task_view)

    if hidden:
        show_more = ViewNode(
            id=f"__show_more__{node.id}",
            label=f"{SHOW_MORE_MARKER} {len(hidden)} more completed",
            is_task=False,
            flan_file=flan_file,
            is_show_more=True,
            hidden_count=len(hidden),
        )
        show_more.parent = view
        view.children.append(show_more)


def _build_task(task: Task, flan_file: FlanFile) -> ViewNode:
    """Build the ViewNode for a task."""
    return ViewNode(
        id=task.id,
        label=task.label,
        is_task=True,
        flan_file=flan_file,
        task=task,
        open_count=0 if task.status == TaskStatus.COMPLETE else 1,
    )


def _child_path(flan_file: FlanFile, node: Node) -> Path | None:
    """Absolute path of the child flan file for a reference node."""
    if not node.path:
        return None
    return (flan_file.path.parent / node.path / FLAN_FILENAME).resolve()
