"""Read-through view model — turns loaded flan files into a renderable tree.

Implements the read-through browsing rule from design.md: reference subtrees
are loaded from their child files, carry a visible file-boundary marker, and
missing/conflict states are surfaced for display. Reference cycles across
files are detected and raised as ValidationError.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from flan.model import (
    FlanFile,
    Node,
    NodeKind,
    NodeState,
    Task,
    ValidationError,
    load,
)

FLAN_FILENAME = "flan.toml"

# Display markers (constants so the UI and tests agree on them).
BOUNDARY_MARKER = "📄"  # root of a reference subtree (file boundary)
CONFLICT_MARKER = "⚠ conflict"  # inline content + child file present
MISSING_MARKER = "⚠ missing"  # reference whose child file is missing
IMPLEMENTED_MARKER = "⚒"  # task implemented; short commit hash follows
COMPLETE_MARKER = "✓"  # task complete (human-confirmed)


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


def build_view(flan_file: FlanFile) -> ViewNode:
    """Build the read-through view tree rooted at the file's root node.

    Reference subtrees are loaded from their child files (read-through);
    the reference node's label comes from the child file's root, falling
    back to the path when the child is missing.

    Raises:
        ValidationError: if a reference cycle across files is detected,
            or a child file violates invariants.
    """
    return _build_node(flan_file.root, flan_file, chain=(flan_file.path.resolve(),))


def _build_node(
    node: Node,
    flan_file: FlanFile,
    chain: tuple[Path, ...],
    boundary: bool = False,
) -> ViewNode:
    """Build the ViewNode for a folder node, resolving references."""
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
        _add_children(view, child.root, child, chain + (child_path,))
        return view

    _add_children(view, node, flan_file, chain)
    return view


def _add_children(
    view: ViewNode,
    node: Node,
    flan_file: FlanFile,
    chain: tuple[Path, ...],
) -> None:
    """Append child folders (then tasks) of ``node`` to ``view``."""
    for child in flan_file.children_of(node.id):
        child_view = _build_node(child, flan_file, chain)
        child_view.parent = view
        view.children.append(child_view)
    for task in flan_file.tasks_in(node.id):
        task_view = _build_task(task, flan_file)
        task_view.parent = view
        view.children.append(task_view)


def _build_task(task: Task, flan_file: FlanFile) -> ViewNode:
    """Build the ViewNode for a task."""
    return ViewNode(
        id=task.id,
        label=task.label,
        is_task=True,
        flan_file=flan_file,
        task=task,
    )


def _child_path(flan_file: FlanFile, node: Node) -> Path | None:
    """Absolute path of the child flan file for a reference node."""
    if not node.path:
        return None
    return (flan_file.path.parent / node.path / FLAN_FILENAME).resolve()
