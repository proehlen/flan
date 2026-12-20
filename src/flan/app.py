"""Flan TUI — read-only tree browser (milestone M3).

Renders the node hierarchy with task labels, focuses the node matched by
discovery (M2), shows reference subtrees read-through with a visible
file-boundary marker, surfaces missing/conflict states, and displays task
details (description, target date, dependencies, short ID) in a side panel.
"""

from __future__ import annotations

import sys
from pathlib import Path

from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import Horizontal
from textual.widgets import Static, Tree
from textual.widgets._tree import TreeNode

from flan.discovery import DiscoveryError, discover
from flan.model import NodeState, ValidationError
from flan.view import (
    BOUNDARY_MARKER,
    CONFLICT_MARKER,
    MISSING_MARKER,
    ViewNode,
    build_view,
)


class FlanApp(App):
    """Flan TUI — read-only tree view of a flan file."""

    CSS = """
    #tree {
        width: 3fr;
    }
    #detail {
        width: 2fr;
        border-left: solid $primary;
        padding: 1 2;
    }
    """

    def __init__(self, start: Path | None = None) -> None:
        super().__init__()
        self.start = start or Path.cwd()
        self.view_root: ViewNode | None = None
        self._index: dict[str, TreeNode[ViewNode]] = {}

    def compose(self) -> ComposeResult:
        with Horizontal():
            yield Tree("Flan", id="tree")
            yield Static(id="detail")

    def on_mount(self) -> None:
        tree = self.query_one("#tree", Tree)
        try:
            result = discover(self.start)
            self.view_root = build_view(result.flan_file)
        except (DiscoveryError, ValidationError) as error:
            tree.root.label = Text("Flan — error", style="bold red")
            self.query_one("#detail", Static).update(Text(str(error)))
            return

        root_view = self.view_root
        tree.root.label = self._label_for(root_view)
        tree.root.data = root_view
        self._index[root_view.id] = tree.root
        self._populate(tree.root, root_view)
        tree.root.expand()

        # Focus the node matched by discovery (M2). Ancestors are expanded
        # now so the node is visible at first render; the cursor move is
        # deferred until line numbers are assigned (after first refresh).
        matched = self._index.get(result.matched_node.id)
        if matched is not None:
            ancestor = matched.parent
            while ancestor is not None:
                ancestor.expand()
                ancestor = ancestor.parent
            self.call_after_refresh(tree.move_cursor, matched)
        self._show_detail(matched.data if matched is not None else root_view)

        for message in result.messages:
            self.notify(message, severity="warning", timeout=10)

    def _populate(self, tree_node: TreeNode[ViewNode], view: ViewNode) -> None:
        """Recursively add the view's children to the tree widget."""
        for child in view.children:
            child_node = tree_node.add(self._label_for(child), data=child)
            self._index[child.id] = child_node
            self._populate(child_node, child)

    def _label_for(self, view: ViewNode) -> Text:
        """Build the tree label: boundary marker, label, state marker."""
        parts: list[tuple[str, str]] = []
        if view.boundary:
            parts.append((f"{BOUNDARY_MARKER} ", "cyan"))
        parts.append((view.label, "" if view.is_task else "bold"))
        if view.state == NodeState.CONFLICT:
            parts.append((f" {CONFLICT_MARKER}", "yellow"))
        elif view.state == NodeState.MISSING:
            parts.append((f" {MISSING_MARKER}", "red"))
        return Text.assemble(*parts)

    def _show_detail(self, view: ViewNode | None) -> None:
        detail = self.query_one("#detail", Static)
        if view is None:
            detail.update(Text("No selection"))
            return
        if view.is_task and view.task is not None:
            detail.update(self._task_detail(view))
        else:
            detail.update(self._node_detail(view))

    def _task_detail(self, view: ViewNode) -> Text:
        """Detail panel for a task: description, target date, deps, short ID."""
        task = view.task
        assert task is not None
        text = Text.assemble((task.label, "bold"), f"\nID: {view.short_id}")
        if task.description:
            text.append(f"\n\n{task.description}")
        if task.target_date is not None:
            text.append(f"\n\nTarget: {task.target_date.isoformat()}")
        if task.depends_on:
            deps = []
            for dep_id in task.depends_on:
                dep = view.flan_file.tasks.get(dep_id)
                label = dep.label if dep is not None else "unknown task"
                deps.append(f"{label} ({dep_id[:8]})")
            text.append("\n\nDepends on: " + ", ".join(deps))
        text.append(f"\n\nFile: {view.flan_file.path}")
        return text

    def _node_detail(self, view: ViewNode) -> Text:
        """Detail panel for a folder node."""
        node = view.node
        text = Text(view.label, style="bold")
        text.append(f"\nID: {view.short_id}")
        if node is not None:
            text.append(f"\nKind: {node.kind.value}")
            if node.path:
                text.append(f"\nPath: {node.path}")
        if view.boundary:
            text.append(f"\nFile: {view.flan_file.path}")
        if view.state == NodeState.CONFLICT:
            text.append(f"\n{CONFLICT_MARKER}", style="yellow")
        elif view.state == NodeState.MISSING:
            text.append(f"\n{MISSING_MARKER}", style="red")
        return text

    def on_tree_node_highlighted(self, event: Tree.NodeHighlighted[ViewNode]) -> None:
        if event.node.data is not None:
            self._show_detail(event.node.data)

    def on_tree_node_selected(self, event: Tree.NodeSelected[ViewNode]) -> None:
        if event.node.data is not None:
            self._show_detail(event.node.data)


def main() -> None:
    """Run the Flan application.

    Usage: ``flan [DIRECTORY]`` — opens the nearest flan file at or above
    DIRECTORY (default: the current working directory).
    """
    start = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    FlanApp(start).run()
