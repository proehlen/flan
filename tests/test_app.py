"""Headless tests for the Flan tree UI (M3) using Textual's run_test."""

import time
import uuid
from datetime import date
from pathlib import Path
from typing import Callable
from unittest.mock import patch

import pytest
from rich.text import Text
from textual.widgets import Tree
from textual.widgets._tree import TreeNode

from flan.app import (
    NARROW_LAYOUT_MAX_WIDTH,
    DetailPane,
    FlanApp,
    FlanTree,
    MainContainer,
)
from flan.model import FlanFile, Node, NodeKind, Source, Task, TaskStatus, load, save
from flan.view import (
    BOUNDARY_MARKER,
    COMPLETE_MARKER,
    CONFLICT_MARKER,
    IMPLEMENTED_MARKER,
    MISSING_MARKER,
    DEPENDENCY_MARKER,
    REAL_MARKER,
    SHOW_MORE_MARKER,
    VIRTUAL_MARKER,
    ViewNode,
    build_view,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write_flan(path: Path, nodes: list[Node], tasks: list[Task] | None = None) -> FlanFile:
    """Write a flan file with the given nodes and tasks and return it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ff = FlanFile(path=path)
    for node in nodes:
        ff.nodes[node.id] = node
    for task in tasks or []:
        ff.tasks[task.id] = task
    save(ff)
    return ff


def _root(label: str = "root") -> Node:
    return Node(id=str(uuid.uuid4()), kind=NodeKind.ROOT, label=label)


def _virtual(label: str, parent_id: str) -> Node:
    return Node(id=str(uuid.uuid4()), kind=NodeKind.VIRTUAL, label=label, parent=parent_id)


def _real(label: str, parent_id: str, path: str, source: Source = Source.INLINE) -> Node:
    return Node(
        id=str(uuid.uuid4()),
        kind=NodeKind.REAL,
        label=label,
        parent=parent_id,
        path=path,
        source=source,
    )


def _reference(label: str, parent_id: str, path: str) -> Node:
    return Node(
        id=str(uuid.uuid4()),
        kind=NodeKind.REFERENCE,
        label=label,
        parent=parent_id,
        path=path,
    )


def _task(label: str, node_id: str, **kwargs) -> Task:
    return Task(id=str(uuid.uuid4()), node=node_id, label=label, **kwargs)


def _walk(node: TreeNode[ViewNode]):
    yield node
    for child in node.children:
        yield from _walk(child)


def _plain(label) -> str:
    return label.plain if isinstance(label, Text) else str(label)


def _tree_labels(tree: Tree) -> list[str]:
    return [_plain(node.label) for node in _walk(tree.root)]


def _find_node(tree: Tree, predicate: Callable[[ViewNode], bool]) -> TreeNode[ViewNode]:
    return next(node for node in _walk(tree.root) if node.data and predicate(node.data))


def _find_view(view: ViewNode, predicate: Callable[[ViewNode], bool]) -> ViewNode:
    """Find a ViewNode in the view tree matching ``predicate`` (no UI needed)."""
    if predicate(view):
        return view
    for child in view.children:
        result = _find_view(child, predicate)
        if result is not None:
            return result
    raise AssertionError("No matching ViewNode found")


def _detail_text(app: FlanApp) -> str:
    content = app.query_one("#detail", DetailPane).content
    return content.plain if isinstance(content, Text) else str(content)


async def _settle(pilot) -> None:
    """Let deferred callbacks (call_after_refresh) and messages process."""
    for _ in range(3):
        await pilot.pause(0.001)


async def _wait_for(pilot, predicate: Callable[[], bool], timeout: float = 5.0) -> None:
    """Poll ``predicate`` until it holds, yielding to the event loop between
    checks so deferred callbacks and timers can fire.

    Unlike ``_settle`` (which waits a fixed duration), this waits for the
    actual condition the test cares about, making it robust under load.
    """
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Timed out waiting for condition")
        await pilot.pause()


# ---------------------------------------------------------------------------
# Tree rendering
# ---------------------------------------------------------------------------


async def test_tree_renders_hierarchy_with_task_labels(tmp_path: Path) -> None:
    root = _root("my-project")
    someday = _virtual("Someday", root.id)
    root_task = _task("Root task", root.id)
    someday_task = _task("Someday task", someday.id)
    _write_flan(tmp_path / "flan.toml", [root, someday], [root_task, someday_task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        # Folder labels carry the count of non-completed tasks in their
        # subtree: the root aggregates its own task plus Someday's.
        assert "my-project (2)" in labels
        assert any("Someday (1)" in l for l in labels)
        assert "Root task" in labels
        assert "Someday task" in labels


async def test_view_focuses_node_matched_by_discovery(tmp_path: Path) -> None:
    root = _root("my-project")
    website = _real("Website", root.id, "website")
    other = _virtual("Other", root.id)
    _write_flan(tmp_path / "flan.toml", [root, website, other])
    (tmp_path / "website").mkdir()

    # cwd inside the real folder's path -> that node is matched and focused.
    app = FlanApp(start=tmp_path / "website")
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == website.id
        assert "Website" in _detail_text(app)


async def test_view_focuses_root_when_cwd_matches_no_node(tmp_path: Path) -> None:
    root = _root("my-project")
    website = _real("Website", root.id, "website")
    _write_flan(tmp_path / "flan.toml", [root, website])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node is tree.root
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == root.id


# ---------------------------------------------------------------------------
# Reference subtrees and node states
# ---------------------------------------------------------------------------


async def test_reference_subtree_renders_read_through_with_boundary_marker(
    tmp_path: Path,
) -> None:
    root = _root("parent")
    ref = _reference("ref", root.id, "child")
    _write_flan(tmp_path / "flan.toml", [root, ref])

    child_root = _root("Child Root")
    child_task = _task("Child task", child_root.id)
    _write_flan(tmp_path / "child" / "flan.toml", [child_root], [child_task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        # Label comes from the child file's root, with a boundary marker.
        boundary_labels = [l for l in labels if BOUNDARY_MARKER in l]
        assert len(boundary_labels) == 1
        assert "Child Root" in boundary_labels[0]
        assert "Child task" in labels

        ref_node = _find_node(tree, lambda v: v.boundary)
        assert ref_node.data is not None
        assert ref_node.data.label == "Child Root"


async def test_virtual_folder_renders_with_icon(tmp_path: Path) -> None:
    root = _root("parent")
    virt = _virtual("Someday", root.id)
    _write_flan(tmp_path / "flan.toml", [root, virt])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        virtual_labels = [l for l in labels if VIRTUAL_MARKER in l]
        assert len(virtual_labels) == 1
        assert "Someday" in virtual_labels[0]


async def test_real_inline_folder_renders_with_icon(tmp_path: Path) -> None:
    root = _root("parent")
    real = _real("Website", root.id, "website")
    _write_flan(tmp_path / "flan.toml", [root, real])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        real_labels = [l for l in labels if REAL_MARKER in l]
        assert len(real_labels) == 1
        assert "Website" in real_labels[0]


async def test_root_folder_has_no_type_icon(tmp_path: Path) -> None:
    root = _root("parent")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        # Root label should not have any folder-type icon
        root_label = next(l for l in labels if "parent" in l)
        assert VIRTUAL_MARKER not in root_label
        assert REAL_MARKER not in root_label
        assert BOUNDARY_MARKER not in root_label


async def test_missing_reference_renders_state_visibly(tmp_path: Path) -> None:
    root = _root("parent")
    ref = _reference("gone", root.id, "nonexistent")
    _write_flan(tmp_path / "flan.toml", [root, ref])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        assert any(MISSING_MARKER in l for l in labels)


async def test_conflict_node_renders_state_visibly(tmp_path: Path) -> None:
    root = _root("parent")
    real = _real("Website", root.id, "website")
    inline_task = _task("Inline task", real.id)
    _write_flan(tmp_path / "flan.toml", [root, real], [inline_task])
    # Child flan file appears externally -> conflict with inline content.
    _write_flan(tmp_path / "website" / "flan.toml", [_root("website")])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        assert any(CONFLICT_MARKER in l for l in labels)
        # Inline content is still rendered.
        assert "Inline task" in labels


# ---------------------------------------------------------------------------
# Detail panel
# ---------------------------------------------------------------------------


async def test_task_detail_panel_shows_description_date_deps_and_short_id(
    tmp_path: Path,
) -> None:
    root = _root("parent")
    dep = _task("Dependency task", root.id)
    task = _task(
        "Main task",
        root.id,
        description="First pass at the copy",
        target_date=date(2025, 6, 1),
        depends_on=[dep.id],
    )
    _write_flan(tmp_path / "flan.toml", [root], [dep, task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        task_node = _find_node(tree, lambda v: v.is_task and v.label == "Main task")
        tree.select_node(task_node)
        await _settle(pilot)

        detail = _detail_text(app)
        assert "Main task" in detail
        assert task.id[:8] in detail  # short ID
        assert "First pass at the copy" in detail  # description
        assert "2025-06-01" in detail  # target date
        assert "Dependency task" in detail  # dependency label
        assert dep.id[:8] in detail  # dependency short ID


async def test_detail_panel_follows_cursor_highlight(tmp_path: Path) -> None:
    root = _root("parent")
    task = _task("Highlighted task", root.id, description="Shown on highlight")
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        task_node = _find_node(tree, lambda v: v.is_task)
        tree.move_cursor(task_node)
        await _settle(pilot)

        assert "Shown on highlight" in _detail_text(app)


# ---------------------------------------------------------------------------
# Detail pane scrolling
# ---------------------------------------------------------------------------


async def test_detail_pane_is_scrollable_container(tmp_path: Path) -> None:
    """The detail pane is a VerticalScroll, not a plain Static."""
    root = _root("parent")
    task = _task("Task", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        detail = app.query_one("#detail", DetailPane)
        assert detail.can_focus is False


async def test_short_detail_does_not_overflow(tmp_path: Path) -> None:
    """Short content leaves no scrollable range."""
    root = _root("parent")
    task = _task("Short", root.id, description="One line.")
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        tree.move_cursor(_find_node(tree, lambda v: v.is_task))
        await _settle(pilot)

        detail = app.query_one("#detail", DetailPane)
        assert detail.max_scroll_y == 0


async def test_long_detail_overflows_and_scrolls(tmp_path: Path) -> None:
    """A long description makes the pane scrollable (max_scroll_y > 0)."""
    root = _root("parent")
    long_description = "\n".join(f"Line {i} of a very long description." for i in range(100))
    task = _task("Long", root.id, description=long_description)
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        tree.move_cursor(_find_node(tree, lambda v: v.is_task))
        await _settle(pilot)

        detail = app.query_one("#detail", DetailPane)
        assert detail.max_scroll_y > 0

        # Scroll down and verify the position changes.
        detail.scroll_to(y=10, animate=False)
        await _settle(pilot)
        assert detail.scroll_y > 0


async def test_detail_scroll_resets_on_selection_change(tmp_path: Path) -> None:
    """Switching selection resets the detail pane scroll position to top."""
    root = _root("parent")
    long_description = "\n".join(f"Line {i}." for i in range(100))
    task_long = _task("Long task", root.id, description=long_description)
    task_short = _task("Short task", root.id, description="Brief.")
    _write_flan(tmp_path / "flan.toml", [root], [task_long, task_short])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        detail = app.query_one("#detail", DetailPane)

        # Select the long task and scroll down.
        tree.move_cursor(_find_node(tree, lambda v: v.is_task and v.label == "Long task"))
        await _settle(pilot)
        assert detail.max_scroll_y > 0
        detail.scroll_to(y=10, animate=False)
        await _settle(pilot)
        assert detail.scroll_y > 0

        # Switch to the short task — scroll resets to top.
        tree.move_cursor(_find_node(tree, lambda v: v.is_task and v.label == "Short task"))
        await _settle(pilot)
        assert detail.scroll_y == 0

        # Switch back to the long task — still at top.
        tree.move_cursor(_find_node(tree, lambda v: v.is_task and v.label == "Long task"))
        await _settle(pilot)
        assert detail.scroll_y == 0
        assert detail.max_scroll_y > 0


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


async def test_no_flan_file_shows_error_message(tmp_path: Path) -> None:
    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        assert "No flan.toml found" in _detail_text(app)


# ---------------------------------------------------------------------------
# Task status display and cycling
# ---------------------------------------------------------------------------


async def test_implemented_task_renders_marker_with_commit(tmp_path: Path) -> None:
    root = _root("parent")
    task = _task("Done work", root.id, status=TaskStatus.IMPLEMENTED, commit="abc123def456")
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        rendered = next(l for l in labels if "Done work" in l)
        assert IMPLEMENTED_MARKER in rendered
        assert "abc123d" in rendered  # short commit


async def test_complete_task_renders_marker(tmp_path: Path) -> None:
    root = _root("parent")
    task = _task("Finished", root.id, status=TaskStatus.COMPLETE, commit="abc123")
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        rendered = next(l for l in _tree_labels(tree) if "Finished" in l)
        assert COMPLETE_MARKER in rendered


async def test_task_with_dependency_renders_badge(tmp_path: Path) -> None:
    root = _root("parent")
    dep = _task("Foundation", root.id)
    task = _task("Build on it", root.id, depends_on=[dep.id])
    _write_flan(tmp_path / "flan.toml", [root], [dep, task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        dependent = next(l for l in labels if "Build on it" in l)
        prerequisite = next(l for l in labels if "Foundation" in l)
        assert DEPENDENCY_MARKER in dependent
        assert f"{DEPENDENCY_MARKER}1" not in dependent  # no count for one dep
        assert DEPENDENCY_MARKER not in prerequisite


async def test_task_with_multiple_dependencies_renders_count(tmp_path: Path) -> None:
    root = _root("parent")
    dep_a = _task("Dep A", root.id)
    dep_b = _task("Dep B", root.id)
    task = _task("Dependent", root.id, depends_on=[dep_a.id, dep_b.id])
    _write_flan(tmp_path / "flan.toml", [root], [dep_a, dep_b, task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        rendered = next(l for l in _tree_labels(tree) if "Dependent" in l)
        assert f"{DEPENDENCY_MARKER}2" in rendered


async def test_task_detail_shows_status_and_commit(tmp_path: Path) -> None:
    root = _root("parent")
    task = _task("Detailed", root.id, status=TaskStatus.IMPLEMENTED, commit="abc123def456")
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        task_node = _find_node(tree, lambda v: v.is_task)
        tree.select_node(task_node)
        await _settle(pilot)

        detail = _detail_text(app)
        assert "Status: implemented" in detail
        assert "Commit: abc123def456" in detail


async def test_cycle_status_key_cycles_through_statuses(tmp_path: Path) -> None:
    root = _root("parent")
    task = _task("Cycle me", root.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        task_node = _find_node(tree, lambda v: v.is_task)
        tree.move_cursor(task_node)
        await _settle(pilot)

        expected = [TaskStatus.IMPLEMENTED, TaskStatus.COMPLETE, TaskStatus.NEW]
        for status in expected:
            await pilot.press("c")
            await _settle(pilot)
            loaded = load(flan_path)
            assert loaded.tasks[task.id].status == status


async def test_cycle_status_on_folder_does_nothing(tmp_path: Path) -> None:
    root = _root("parent")
    folder = _virtual("Folder", root.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        folder_node = _find_node(tree, lambda v: not v.is_task and v.label == "Folder")
        tree.move_cursor(folder_node)
        await _settle(pilot)

        await pilot.press("c")
        await _settle(pilot)
        # No crash, no file change
        loaded = load(tmp_path / "flan.toml")
        assert len(loaded.tasks) == 0


async def test_cycle_to_complete_with_hidden_selects_parent_folder(
    tmp_path: Path,
) -> None:
    """When a task is cycled to completed and completed tasks are hidden,
    the cursor should move to the closest parent folder, not the root."""
    root = _root("parent")
    folder = _virtual("Folder", root.id)
    task = _task("Cycle me", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        # Hide completed tasks (press H once from default state).
        await pilot.press("H")
        await _settle(pilot)

        tree = app.query_one("#tree", Tree)
        folder_node = _find_node(tree, lambda v: not v.is_task and v.label == "Folder")
        folder_node.expand()
        await _settle(pilot)
        task_node = _find_node(tree, lambda v: v.is_task)
        tree.move_cursor(task_node)
        await _settle(pilot)

        # Cycle new → implemented → complete. On the second press the task
        # becomes complete and is filtered out of the view.
        await pilot.press("c")
        await _settle(pilot)
        await pilot.press("c")
        await _settle(pilot)

        loaded = load(tmp_path / "flan.toml")
        assert loaded.tasks[task.id].status == TaskStatus.COMPLETE

        # The task is gone from the tree; cursor should be on the parent
        # folder, not the root.
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == folder.id


async def test_cycle_to_complete_with_hidden_selects_next_sibling(
    tmp_path: Path,
) -> None:
    """When a cycled task disappears, the cursor moves to the next sibling
    (the row that was below it), not the parent folder."""
    root = _root("parent")
    folder = _virtual("Folder", root.id)
    task_a = _task("A", folder.id)
    task_b = _task("B", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task_a, task_b])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("H")
        await _settle(pilot)

        tree = app.query_one("#tree", Tree)
        folder_node = _find_node(tree, lambda v: not v.is_task and v.label == "Folder")
        folder_node.expand()
        await _settle(pilot)
        task_node = _find_node(tree, lambda v: v.is_task and v.label == "A")
        tree.move_cursor(task_node)
        await _settle(pilot)

        # Cycle new → implemented → complete. On the second press the task
        # becomes complete and is filtered out of the view.
        await pilot.press("c")
        await _settle(pilot)
        await pilot.press("c")
        await _settle(pilot)

        loaded = load(tmp_path / "flan.toml")
        assert loaded.tasks[task_a.id].status == TaskStatus.COMPLETE

        # The cursor lands on the next sibling, B.
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == task_b.id


async def test_cycle_to_complete_with_hidden_selects_previous_sibling(
    tmp_path: Path,
) -> None:
    """When the cycled task is the last row in its folder, the cursor moves
    to the previous sibling."""
    root = _root("parent")
    folder = _virtual("Folder", root.id)
    task_a = _task("A", folder.id, status=TaskStatus.IMPLEMENTED)
    task_b = _task("B", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task_a, task_b])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("H")
        await _settle(pilot)

        tree = app.query_one("#tree", Tree)
        folder_node = _find_node(tree, lambda v: not v.is_task and v.label == "Folder")
        folder_node.expand()
        await _settle(pilot)
        # View order: implemented first, so B (new) is the last row.
        task_node = _find_node(tree, lambda v: v.is_task and v.label == "B")
        tree.move_cursor(task_node)
        await _settle(pilot)

        await pilot.press("c")
        await _settle(pilot)
        await pilot.press("c")
        await _settle(pilot)

        loaded = load(tmp_path / "flan.toml")
        assert loaded.tasks[task_b.id].status == TaskStatus.COMPLETE

        # B was the last row; the cursor falls back to the previous
        # sibling, A.
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == task_a.id


# ---------------------------------------------------------------------------
# Folder open-task counts in tree labels
# ---------------------------------------------------------------------------


async def test_folder_labels_show_open_task_counts(tmp_path: Path) -> None:
    root = _root("parent")
    folder = _virtual("Folder", root.id)
    empty = _virtual("Empty", root.id)
    _write_flan(
        tmp_path / "flan.toml",
        [root, folder, empty],
        [
            _task("Root task", root.id),
            _task("Folder task A", folder.id),
            _task("Folder task B", folder.id, status=TaskStatus.IMPLEMENTED),
            _task("Folder done", folder.id, status=TaskStatus.COMPLETE),
        ],
    )

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        labels = _tree_labels(app.query_one("#tree", Tree))
        # Root aggregates its own task plus the folder's two open tasks.
        assert "parent (3)" in labels
        assert any("Folder (2)" in l for l in labels)
        # No open tasks → no parenthesised count.
        assert any("Empty" in l for l in labels)
        assert not any("Empty (" in l for l in labels)
        # Task labels never carry counts.
        assert "Root task" in labels
        assert "Folder task A" in labels


async def test_folder_count_updates_when_task_completed(tmp_path: Path) -> None:
    root = _root("parent")
    task = _task("Cycle me", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        tree = app.query_one("#tree", Tree)
        await _wait_for(pilot, lambda: "parent (1)" in _tree_labels(tree))

        # new → implemented: still counts as open.
        tree.move_cursor(_find_node(tree, lambda v: v.is_task))
        await pilot.press("c")
        await _wait_for(pilot, lambda: "parent (1)" in _tree_labels(tree))

        # implemented → complete: no longer open, count disappears.
        await pilot.press("c")
        await _wait_for(
            pilot,
            lambda: "parent (1)" not in _tree_labels(tree)
            and any(l == "parent" for l in _tree_labels(tree)),
        )


def _tree_task_labels(tree: Tree) -> list[str]:
    """Task labels in current tree display order."""
    return [
        node.data.label
        for node in _walk(tree.root)
        if node.data is not None and node.data.is_task
    ]


async def test_shift_k_moves_new_task_up(tmp_path: Path) -> None:
    root = _root("parent")
    task_a = _task("A", root.id)
    task_b = _task("B", root.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root], [task_a, task_b])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        node_b = _find_node(tree, lambda v: v.is_task and v.label == "B")
        tree.move_cursor(node_b)
        await _settle(pilot)

        await pilot.press("K")
        await _settle(pilot)

        # File order swapped, tree reflects it, cursor follows the task.
        assert [t.label for t in load(flan_path).tasks.values()] == ["B", "A"]
        assert _tree_task_labels(tree) == ["B", "A"]
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == task_b.id


async def test_shift_j_moves_new_task_down(tmp_path: Path) -> None:
    root = _root("parent")
    task_a = _task("A", root.id)
    task_b = _task("B", root.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root], [task_a, task_b])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        node_a = _find_node(tree, lambda v: v.is_task and v.label == "A")
        tree.move_cursor(node_a)
        await _settle(pilot)

        await pilot.press("J")
        await _settle(pilot)

        assert [t.label for t in load(flan_path).tasks.values()] == ["B", "A"]
        assert _tree_task_labels(tree) == ["B", "A"]
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == task_a.id


async def test_reorder_key_on_non_new_task_keeps_order(tmp_path: Path) -> None:
    root = _root("parent")
    task_impl = _task("Impl", root.id, status=TaskStatus.IMPLEMENTED)
    task_new = _task("New", root.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root], [task_impl, task_new])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        node_impl = _find_node(tree, lambda v: v.is_task and v.label == "Impl")
        tree.move_cursor(node_impl)
        await _settle(pilot)

        await pilot.press("J")
        await pilot.press("K")
        await _settle(pilot)

        # Implemented tasks cannot be reordered; nothing changes.
        assert [t.label for t in load(flan_path).tasks.values()] == ["Impl", "New"]
        assert _tree_task_labels(tree) == ["Impl", "New"]


async def test_reorder_key_at_group_edge_keeps_order(tmp_path: Path) -> None:
    root = _root("parent")
    task_a = _task("A", root.id)
    task_b = _task("B", root.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root], [task_a, task_b])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        node_a = _find_node(tree, lambda v: v.is_task and v.label == "A")
        tree.move_cursor(node_a)
        await _settle(pilot)

        # A is already at the top: shift+k is a no-op.
        await pilot.press("K")
        await _settle(pilot)

        assert [t.label for t in load(flan_path).tasks.values()] == ["A", "B"]
        assert _tree_task_labels(tree) == ["A", "B"]


async def test_shift_j_moves_folder_down(tmp_path: Path) -> None:
    root = _root("parent")
    folder_a = _virtual("A", root.id)
    folder_b = _virtual("B", root.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root, folder_a, folder_b])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        node_a = _find_node(tree, lambda v: not v.is_task and v.label == "A")
        tree.move_cursor(node_a)
        await _settle(pilot)

        await pilot.press("J")
        await _settle(pilot)

        assert [n.label for n in load(flan_path).nodes.values()] == [
            "parent",
            "B",
            "A",
        ]
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == folder_a.id


async def test_shift_k_moves_folder_up(tmp_path: Path) -> None:
    root = _root("parent")
    folder_a = _virtual("A", root.id)
    folder_b = _virtual("B", root.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root, folder_a, folder_b])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        node_b = _find_node(tree, lambda v: not v.is_task and v.label == "B")
        tree.move_cursor(node_b)
        await _settle(pilot)

        await pilot.press("K")
        await _settle(pilot)

        assert [n.label for n in load(flan_path).nodes.values()] == [
            "parent",
            "B",
            "A",
        ]
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == folder_b.id


async def test_reorder_key_on_root_folder_keeps_order(tmp_path: Path) -> None:
    root = _root("parent")
    folder_a = _virtual("A", root.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root, folder_a])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        root_node = _find_node(tree, lambda v: not v.is_task and v.label == "parent")
        tree.move_cursor(root_node)
        await _settle(pilot)

        # The root folder cannot be reordered; nothing changes.
        await pilot.press("J")
        await pilot.press("K")
        await _settle(pilot)

        assert [n.label for n in load(flan_path).nodes.values()] == ["parent", "A"]


async def test_copy_id_key_copies_full_task_id_to_clipboard(tmp_path: Path) -> None:
    root = _root("parent")
    task = _task("Copy me", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        task_node = _find_node(tree, lambda v: v.is_task)
        tree.move_cursor(task_node)
        await _settle(pilot)

        await pilot.press("y")
        await _settle(pilot)
        assert app.clipboard == task.id


async def test_copy_id_key_copies_folder_id(tmp_path: Path) -> None:
    root = _root("parent")
    folder = _virtual("Folder", root.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        folder_node = _find_node(tree, lambda v: not v.is_task and v.label == "Folder")
        tree.move_cursor(folder_node)
        await _settle(pilot)

        await pilot.press("y")
        await _settle(pilot)
        assert app.clipboard == folder.id


async def test_copy_id_key_without_selection_does_not_crash(tmp_path: Path) -> None:
    app = FlanApp(start=tmp_path)  # no flan file: nothing selected
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("y")
        await _settle(pilot)
        assert app.clipboard == ""


# ---------------------------------------------------------------------------
# Vim-style tree navigation (h/j/k/l + arrow keys)
# ---------------------------------------------------------------------------


async def test_vim_j_moves_cursor_down(tmp_path: Path) -> None:
    root = _root("root")
    child1 = _virtual("Child1", root.id)
    child2 = _virtual("Child2", root.id)
    _write_flan(tmp_path / "flan.toml", [root, child1, child2])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        # Start at root
        tree.move_cursor(tree.root)
        await _settle(pilot)
        assert tree.cursor_node is tree.root

        # j should move down to first child
        await pilot.press("j")
        await _settle(pilot)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.label == "Child1"


async def test_vim_k_moves_cursor_up(tmp_path: Path) -> None:
    root = _root("root")
    child1 = _virtual("Child1", root.id)
    child2 = _virtual("Child2", root.id)
    _write_flan(tmp_path / "flan.toml", [root, child1, child2])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        # Move to second child
        child2_node = _find_node(tree, lambda v: v.label == "Child2")
        tree.move_cursor(child2_node)
        await _settle(pilot)

        # k should move up to first child
        await pilot.press("k")
        await _settle(pilot)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.label == "Child1"


async def test_vim_h_collapses_expanded_folder(tmp_path: Path) -> None:
    root = _root("root")
    folder = _virtual("Folder", root.id)
    task = _task("Task", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        folder_node = _find_node(tree, lambda v: v.label == "Folder")
        # Expand the folder first
        folder_node.expand()
        tree.move_cursor(folder_node)
        await _settle(pilot)
        assert folder_node.is_expanded

        # h should collapse it
        await pilot.press("h")
        await _settle(pilot)
        assert not folder_node.is_expanded
        # Cursor stays on the folder
        assert tree.cursor_node is folder_node


async def test_vim_h_moves_to_parent_when_collapsed(tmp_path: Path) -> None:
    root = _root("root")
    folder = _virtual("Folder", root.id)
    task = _task("Task", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        folder_node = _find_node(tree, lambda v: v.label == "Folder")
        # Ensure folder is collapsed
        folder_node.collapse()
        tree.move_cursor(folder_node)
        await _settle(pilot)
        assert not folder_node.is_expanded

        # h should move to parent (root)
        await pilot.press("h")
        await _settle(pilot)
        assert tree.cursor_node is tree.root


async def test_vim_h_moves_to_parent_from_leaf_task(tmp_path: Path) -> None:
    root = _root("root")
    folder = _virtual("Folder", root.id)
    task = _task("Task", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        folder_node = _find_node(tree, lambda v: v.label == "Folder")
        folder_node.expand()
        await _settle(pilot)
        task_node = _find_node(tree, lambda v: v.is_task)
        tree.move_cursor(task_node)
        await _settle(pilot)

        # h on a leaf task should move to parent folder
        await pilot.press("h")
        await _settle(pilot)
        assert tree.cursor_node is folder_node


async def test_vim_l_expands_collapsed_folder(tmp_path: Path) -> None:
    root = _root("root")
    folder = _virtual("Folder", root.id)
    task = _task("Task", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        folder_node = _find_node(tree, lambda v: v.label == "Folder")
        folder_node.collapse()
        tree.move_cursor(folder_node)
        await _settle(pilot)
        assert not folder_node.is_expanded

        # l should expand it
        await pilot.press("l")
        await _settle(pilot)
        assert folder_node.is_expanded
        # Cursor stays on the folder
        assert tree.cursor_node is folder_node


async def test_vim_l_moves_to_first_child_when_expanded(tmp_path: Path) -> None:
    root = _root("root")
    folder = _virtual("Folder", root.id)
    task = _task("Task", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        folder_node = _find_node(tree, lambda v: v.label == "Folder")
        folder_node.expand()
        tree.move_cursor(folder_node)
        await _settle(pilot)
        assert folder_node.is_expanded

        # l should move to first child
        await pilot.press("l")
        await _settle(pilot)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.is_task
        assert tree.cursor_node.data.label == "Task"


# ---------------------------------------------------------------------------
# Completed task visibility
# ---------------------------------------------------------------------------


async def test_implemented_first_completed_last_in_tree(tmp_path: Path) -> None:
    root = _root("parent")
    task_new = _task("New task", root.id, status=TaskStatus.NEW)
    task_done = _task("Done task", root.id, status=TaskStatus.COMPLETE)
    task_impl = _task("Implemented", root.id, status=TaskStatus.IMPLEMENTED, commit="abc123")
    _write_flan(tmp_path / "flan.toml", [root], [task_done, task_new, task_impl])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        # Find indices by matching label prefixes (markers are appended).
        idx_new = next(i for i, l in enumerate(labels) if l.startswith("New task"))
        idx_impl = next(i for i, l in enumerate(labels) if l.startswith("Implemented"))
        idx_done = next(i for i, l in enumerate(labels) if l.startswith("Done task"))
        # Implemented first, then new, then completed.
        assert idx_impl < idx_new
        assert idx_new < idx_done
        assert idx_impl < idx_done


async def test_show_more_node_appears_with_many_completed(tmp_path: Path) -> None:
    root = _root("parent")
    tasks = [
        _task(f"Done {i}", root.id, status=TaskStatus.COMPLETE)
        for i in range(8)
    ]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        # Should see a show-more marker.
        assert any(SHOW_MORE_MARKER in l and "more completed" in l for l in labels)
        # Should see exactly 5 completed tasks.
        done_labels = [l for l in labels if l.startswith("Done ")]
        assert len(done_labels) == 5


async def test_show_more_node_expands_on_enter(tmp_path: Path) -> None:
    root = _root("parent")
    tasks = [
        _task(f"Done {i}", root.id, status=TaskStatus.COMPLETE)
        for i in range(8)
    ]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)

        # Find and select the show-more node.
        show_more_node = _find_node(tree, lambda v: v.is_show_more)
        tree.move_cursor(show_more_node)
        await _settle(pilot)

        # Press Enter to expand.
        await pilot.press("enter")
        await _settle(pilot)

        # Now all 8 tasks should be visible, no show-more node.
        labels = _tree_labels(tree)
        done_labels = [l for l in labels if l.startswith("Done ")]
        assert len(done_labels) == 8
        assert not any(SHOW_MORE_MARKER in l for l in labels)


async def test_toggle_completed_key_hides_completed(tmp_path: Path) -> None:
    root = _root("parent")
    task_new = _task("New task", root.id, status=TaskStatus.NEW)
    tasks_done = [
        _task(f"Done {i}", root.id, status=TaskStatus.COMPLETE)
        for i in range(3)
    ]
    _write_flan(tmp_path / "flan.toml", [root], [task_new] + tasks_done)

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)

        # Initially: new task + 3 completed visible.
        labels = _tree_labels(tree)
        assert any("New task" in l for l in labels)
        assert sum(1 for l in labels if l.startswith("Done ")) == 3

        # Press H to hide completed.
        await pilot.press("H")
        await _settle(pilot)

        labels = _tree_labels(tree)
        assert any("New task" in l for l in labels)
        assert not any(l.startswith("Done ") for l in labels)


async def test_toggle_completed_key_cycles_to_show_all(tmp_path: Path) -> None:
    root = _root("parent")
    tasks = [
        _task(f"Done {i}", root.id, status=TaskStatus.COMPLETE)
        for i in range(8)
    ]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)

        # State 1: 5 shown + show-more.
        labels = _tree_labels(tree)
        assert sum(1 for l in labels if l.startswith("Done ")) == 5
        assert any(SHOW_MORE_MARKER in l for l in labels)

        # Press H → State 2: hidden.
        await pilot.press("H")
        await _settle(pilot)
        labels = _tree_labels(tree)
        assert not any(l.startswith("Done ") for l in labels)

        # Press H → State 3: all shown.
        await pilot.press("H")
        await _settle(pilot)
        labels = _tree_labels(tree)
        assert sum(1 for l in labels if l.startswith("Done ")) == 8
        assert not any(SHOW_MORE_MARKER in l for l in labels)

        # Press H → back to State 1: 5 shown + show-more.
        await pilot.press("H")
        await _settle(pilot)
        labels = _tree_labels(tree)
        assert sum(1 for l in labels if l.startswith("Done ")) == 5
        assert any(SHOW_MORE_MARKER in l for l in labels)


async def test_focus_key_hides_completed_and_collapses_empty_folders(
    tmp_path: Path,
) -> None:
    """z: hide completed, collapse folders with 0 open tasks, expand others."""
    root = _root("parent")
    # Folder with open tasks.
    active = _virtual("active", root.id)
    # Folder with only completed tasks (open_count == 0).
    done_folder = _virtual("done-folder", root.id)
    # Nested folder inside active, also with open tasks.
    nested = _virtual("nested", active.id)
    # Nested folder inside done-folder, also all completed.
    done_nested = _virtual("done-nested", done_folder.id)

    task_new = _task("New task", active.id, status=TaskStatus.NEW)
    task_impl = _task("Impl task", nested.id, status=TaskStatus.IMPLEMENTED)
    task_done1 = _task("Done A", root.id, status=TaskStatus.COMPLETE)
    task_done2 = _task("Done B", done_folder.id, status=TaskStatus.COMPLETE)
    task_done3 = _task("Done C", done_nested.id, status=TaskStatus.COMPLETE)

    _write_flan(
        tmp_path / "flan.toml",
        [root, active, done_folder, nested, done_nested],
        [task_new, task_impl, task_done1, task_done2, task_done3],
    )

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)

        # Expand everything first so we can verify focus collapses correctly.
        for node in _walk(tree.root):
            if node.data and not node.data.is_task:
                node.expand()
        await _settle(pilot)

        # Before focus: completed tasks visible, all folders expanded.
        labels = _tree_labels(tree)
        assert any("Done A" in l for l in labels)
        assert any("Done B" in l for l in labels)

        # Press z for focus mode.
        await pilot.press("z")
        await _settle(pilot)

        # Completed tasks are hidden.
        labels = _tree_labels(tree)
        assert not any("Done A" in l for l in labels)
        assert not any("Done B" in l for l in labels)
        assert not any("Done C" in l for l in labels)

        # Open tasks are visible (their folders were expanded).
        assert any("New task" in l for l in labels)
        assert any("Impl task" in l for l in labels)

        # Folders with open tasks are expanded.
        active_node = _find_node(tree, lambda v: v.label == "active")
        nested_node = _find_node(tree, lambda v: v.label == "nested")
        assert active_node.is_expanded
        assert nested_node.is_expanded

        # Folders with zero open tasks are collapsed.
        done_folder_node = _find_node(tree, lambda v: v.label == "done-folder")
        done_nested_node = _find_node(tree, lambda v: v.label == "done-nested")
        assert not done_folder_node.is_expanded
        assert not done_nested_node.is_expanded


async def test_focus_key_root_always_expanded(tmp_path: Path) -> None:
    """Even when the root has zero open tasks, it stays expanded."""
    root = _root("parent")
    task_done = _task("Done A", root.id, status=TaskStatus.COMPLETE)
    _write_flan(tmp_path / "flan.toml", [root], [task_done])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)

        await pilot.press("z")
        await _settle(pilot)

        assert tree.root.is_expanded
        # Completed task is hidden.
        labels = _tree_labels(tree)
        assert not any("Done A" in l for l in labels)


async def test_focus_key_noop_when_modal_open(tmp_path: Path) -> None:
    """Focus key is ignored while a modal is open."""
    root = _root("parent")
    task_new = _task("New task", root.id, status=TaskStatus.NEW)
    _write_flan(tmp_path / "flan.toml", [root], [task_new])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)

        # Open help modal, then try focus.
        await pilot.press("question_mark")
        await _settle(pilot)
        await pilot.press("z")
        await _settle(pilot)

        # Modal is still open (focus was a no-op).
        from flan.modals import HelpModal

        assert isinstance(app.screen, HelpModal)


async def test_focus_mode_cycles_through_three_states(tmp_path: Path) -> None:
    """z cycles: off → open tasks → folders without tasks → off."""
    root = _root("parent")
    # Folder with open tasks.
    active = _virtual("active", root.id)
    # Folder with only completed tasks.
    done_folder = _virtual("done-folder", root.id)
    # Container folder: only subfolders, no direct tasks.
    container = _virtual("container", root.id)
    # Leaf folder inside container, has tasks.
    leaf = _virtual("leaf", container.id)

    task_new = _task("New task", active.id, status=TaskStatus.NEW)
    task_done = _task("Done A", done_folder.id, status=TaskStatus.COMPLETE)
    task_leaf = _task("Leaf task", leaf.id, status=TaskStatus.NEW)

    _write_flan(
        tmp_path / "flan.toml",
        [root, active, done_folder, container, leaf],
        [task_new, task_done, task_leaf],
    )

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)

        # Initial state: focus mode off.
        assert app._focus_mode == 0

        # First z: focus on open tasks.
        await pilot.press("z")
        await _settle(pilot)
        assert app._focus_mode == 1
        labels = _tree_labels(tree)
        assert not any("Done A" in l for l in labels)  # completed hidden
        assert any("New task" in l for l in labels)
        assert any("Leaf task" in l for l in labels)

        # Second z: folders without tasks.
        await pilot.press("z")
        await _settle(pilot)
        assert app._focus_mode == 2
        labels = _tree_labels(tree)
        # Completed tasks still hidden (removed from view).
        assert not any("Done A" in l for l in labels)
        # Container is expanded (only subfolders, no direct tasks).
        container_node = _find_node(tree, lambda v: v.label == "container")
        assert container_node.is_expanded
        # Leaf is collapsed (it has direct tasks).
        leaf_node = _find_node(tree, lambda v: v.label == "leaf")
        assert not leaf_node.is_expanded
        # Active is collapsed (it has direct tasks).
        active_node = _find_node(tree, lambda v: v.label == "active")
        assert not active_node.is_expanded
        # Done-folder is collapsed (it has direct tasks, albeit completed).
        done_node = _find_node(tree, lambda v: v.label == "done-folder")
        assert not done_node.is_expanded

        # Third z: back to off.
        await pilot.press("z")
        await _settle(pilot)
        assert app._focus_mode == 0
        labels = _tree_labels(tree)
        # Completed tasks visible again.
        assert any("Done A" in l for l in labels)


async def test_focus_mode_folders_without_tasks_nested_containers(tmp_path: Path) -> None:
    """Mode 2 expands nested container folders (folders of folders)."""
    root = _root("parent")
    # Level 1 container: only subfolders.
    level1 = _virtual("level1", root.id)
    # Level 2 container: only subfolders.
    level2 = _virtual("level2", level1.id)
    # Level 3: has tasks.
    level3 = _virtual("level3", level2.id)
    # Another folder directly under root with tasks.
    direct = _virtual("direct", root.id)

    task_l3 = _task("Task L3", level3.id, status=TaskStatus.NEW)
    task_direct = _task("Task direct", direct.id, status=TaskStatus.NEW)

    _write_flan(
        tmp_path / "flan.toml",
        [root, level1, level2, level3, direct],
        [task_l3, task_direct],
    )

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)

        # Press z twice to get to mode 2.
        await pilot.press("z")
        await _settle(pilot)
        await pilot.press("z")
        await _settle(pilot)

        assert app._focus_mode == 2

        # level1 and level2 are containers (no direct tasks) → expanded.
        level1_node = _find_node(tree, lambda v: v.label == "level1")
        level2_node = _find_node(tree, lambda v: v.label == "level2")
        assert level1_node.is_expanded
        assert level2_node.is_expanded

        # level3 has tasks → collapsed.
        level3_node = _find_node(tree, lambda v: v.label == "level3")
        assert not level3_node.is_expanded

        # direct has tasks → collapsed.
        direct_node = _find_node(tree, lambda v: v.label == "direct")
        assert not direct_node.is_expanded


async def test_focus_mode_folders_without_tasks_root_with_tasks(tmp_path: Path) -> None:
    """Mode 2: root has direct tasks, so it stays expanded but children are collapsed."""
    root = _root("parent")
    child = _virtual("child", root.id)
    task_root = _task("Root task", root.id, status=TaskStatus.NEW)
    task_child = _task("Child task", child.id, status=TaskStatus.NEW)

    _write_flan(tmp_path / "flan.toml", [root, child], [task_root, task_child])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)

        await pilot.press("z")
        await _settle(pilot)
        await pilot.press("z")
        await _settle(pilot)

        assert app._focus_mode == 2

        # Root always stays expanded.
        assert tree.root.is_expanded
        # Child has tasks → collapsed.
        child_node = _find_node(tree, lambda v: v.label == "child")
        assert not child_node.is_expanded


async def test_show_more_node_detail_panel(tmp_path: Path) -> None:
    root = _root("parent")
    tasks = [
        _task(f"Done {i}", root.id, status=TaskStatus.COMPLETE)
        for i in range(8)
    ]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)

        show_more_node = _find_node(tree, lambda v: v.is_show_more)
        tree.move_cursor(show_more_node)
        await _settle(pilot)

        detail = _detail_text(app)
        assert "more completed" in detail
        assert "Press Enter" in detail


async def test_cannot_delete_show_more_node(tmp_path: Path) -> None:
    root = _root("parent")
    tasks = [
        _task(f"Done {i}", root.id, status=TaskStatus.COMPLETE)
        for i in range(8)
    ]
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root], tasks)

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)

        show_more_node = _find_node(tree, lambda v: v.is_show_more)
        tree.move_cursor(show_more_node)
        await _settle(pilot)

        # Press d — should show a warning, not a delete modal.
        await pilot.press("d")
        await _settle(pilot)

        # File should be unchanged.
        loaded = load(flan_path)
        assert len(loaded.tasks) == 8


# ---------------------------------------------------------------------------
# Session persistence
# ---------------------------------------------------------------------------


@pytest.fixture
def session_state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect XDG_STATE_HOME so session files don't pollute the real one."""
    d = tmp_path / "xdg-state"
    monkeypatch.setenv("XDG_STATE_HOME", str(d))
    return d


async def test_session_state_saved_on_exit_and_restored_on_restart(
    tmp_path: Path, session_state_dir: Path
) -> None:
    root = _root("my-project")
    folder_a = _virtual("Folder A", root.id)
    folder_b = _virtual("Folder B", root.id)
    task_a = _task("Task A", folder_a.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root, folder_a, folder_b], [task_a])

    # --- First session: expand Folder A, move cursor to Task A, then exit ---
    app1 = FlanApp(start=tmp_path)
    async with app1.run_test() as pilot:
        await _settle(pilot)
        tree = app1.query_one("#tree", FlanTree)

        # Expand Folder A.
        node_a = _find_node(tree, lambda v: v.id == folder_a.id)
        node_a.expand()
        await _settle(pilot)
        # Move cursor to Task A.
        node_task = _find_node(tree, lambda v: v.id == task_a.id)
        tree.move_cursor(node_task)
        await _settle(pilot)

    # Expansion and cursor movement events should have triggered saves.
    from flan.session import load_session

    saved = load_session(flan_path)
    assert folder_a.id in saved.expanded_ids
    assert saved.cursor_id == task_a.id

    # --- Second session: state should be restored ---
    app2 = FlanApp(start=tmp_path)
    async with app2.run_test() as pilot:
        await _settle(pilot)
        tree = app2.query_one("#tree", FlanTree)

        # Folder A should still be expanded.
        node_a = _find_node(tree, lambda v: v.id == folder_a.id)
        assert node_a.is_expanded

        # Cursor should be on Task A.
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == task_a.id


async def test_session_state_saved_on_collapse_event(
    tmp_path: Path, session_state_dir: Path
) -> None:
    """Collapsing a folder fires an event that saves the updated state."""
    from flan.session import load_session

    root = _root("proj")
    folder = _virtual("F", root.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root, folder])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        node = _find_node(tree, lambda v: v.id == folder.id)

        node.expand()
        await _settle(pilot)
        assert folder.id in load_session(flan_path).expanded_ids

        node.collapse()
        await _settle(pilot)
        assert folder.id not in load_session(flan_path).expanded_ids


async def test_session_saves_gated_until_ui_ready(
    tmp_path: Path, session_state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No session writes while _ui_ready is False; saves resume once set."""
    import flan.app as app_module

    root = _root("proj")
    folder = _virtual("F", root.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root, folder])

    writes: list[str] = []
    monkeypatch.setattr(
        app_module, "save_session", lambda *a, **k: writes.append("write")
    )

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        assert app._ui_ready is True  # set after startup restoration
        writes.clear()  # ignore the initial cursor-placement write

        tree = app.query_one("#tree", FlanTree)
        node = _find_node(tree, lambda v: v.id == folder.id)

        app._ui_ready = False
        node.expand()
        await _settle(pilot)
        assert writes == []

        app._ui_ready = True
        node.collapse()
        await _settle(pilot)
        assert len(writes) == 1


async def test_startup_restoration_does_not_burst_writes(
    tmp_path: Path, session_state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reinstating session state at launch causes at most one write.

    Without the _ui_ready gate, every programmatically restored expansion
    posts an event that triggers a save — a burst of redundant writes on
    every launch. One write (the initial cursor placement) is acceptable.
    """
    import flan.app as app_module
    from flan.session import SessionState, save_session

    root = _root("proj")
    folders = [_virtual(f"F{i}", root.id) for i in range(3)]
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root, *folders])
    save_session(
        flan_path,
        SessionState(expanded_ids={root.id, *(f.id for f in folders)}),
    )

    writes: list[str] = []
    monkeypatch.setattr(
        app_module, "save_session", lambda *a, **k: writes.append("write")
    )

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        assert app._ui_ready is True
        assert len(writes) <= 1


async def test_session_state_not_loaded_on_subsequent_bootstraps(
    tmp_path: Path, session_state_dir: Path
) -> None:
    """Session state is only loaded once; reloads use in-memory state."""
    root = _root("proj")
    folder = _virtual("F", root.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root, folder])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        assert app._session_loaded is True

        # Simulate an external reload — should not re-load from disk.
        app._expanded_ids.clear()
        app._reload_preserving_state()
        await _settle(pilot)
        # _session_loaded is still True; no disk re-read happened.
        assert app._session_loaded is True


# ---------------------------------------------------------------------------
# Mouse click behavior: single-click selects, double-click toggles
# ---------------------------------------------------------------------------
#
# These tests use pilot.click() to exercise the full event pipeline
# (MouseDown → MouseUp → Click → _on_click dispatch). Testing _on_click
# directly with synthetic events would not catch dispatch-level bugs such
# as the base Tree._on_click also being invoked (Textual calls _on_click
# on every class in the MRO unless prevent_default() is called).
#
# X offsets for a depth-1 folder node (guide_depth=4):
#   x=0..3  → indentation guide ("├── ")
#   x=4..5  → toggle icon ("▶ " / "▼ ")
#   x=6+    → label text
ICON_X = 4
LABEL_X = 10


async def test_single_click_on_label_does_not_toggle_folder(tmp_path: Path) -> None:
    """Single-clicking a folder label selects it but does not expand/collapse."""
    root = _root("root")
    folder = _virtual("Folder", root.id)
    task = _task("Task", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        folder_node = _find_node(tree, lambda v: v.label == "Folder")

        folder_node.collapse()
        await _settle(pilot)
        assert not folder_node.is_expanded

        await pilot.click(FlanTree, offset=(LABEL_X, folder_node.line))
        await _settle(pilot)

        assert not folder_node.is_expanded
        assert tree.cursor_node is folder_node


async def test_double_click_on_label_toggles_folder(tmp_path: Path) -> None:
    """Double-clicking a folder label toggles expand/collapse."""
    root = _root("root")
    folder = _virtual("Folder", root.id)
    task = _task("Task", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        folder_node = _find_node(tree, lambda v: v.label == "Folder")

        folder_node.collapse()
        await _settle(pilot)
        assert not folder_node.is_expanded

        await pilot.click(FlanTree, offset=(LABEL_X, folder_node.line), times=2)
        await _settle(pilot)
        assert folder_node.is_expanded

        await pilot.click(FlanTree, offset=(LABEL_X, folder_node.line), times=2)
        await _settle(pilot)
        assert not folder_node.is_expanded


async def test_single_click_on_toggle_icon_toggles_folder(tmp_path: Path) -> None:
    """Single-clicking the ▶/▼ icon toggles expand/collapse immediately.

    Regression test: without event.prevent_default() in FlanTree._on_click,
    the base Tree._on_click is also dispatched (Textual calls _on_click on
    every class in the MRO) and toggles a second time, canceling out the
    first toggle.
    """
    root = _root("root")
    folder = _virtual("Folder", root.id)
    task = _task("Task", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        folder_node = _find_node(tree, lambda v: v.label == "Folder")

        folder_node.collapse()
        await _settle(pilot)
        assert not folder_node.is_expanded

        await pilot.click(FlanTree, offset=(ICON_X, folder_node.line))
        await _settle(pilot)
        assert folder_node.is_expanded

        await pilot.click(FlanTree, offset=(ICON_X, folder_node.line))
        await _settle(pilot)
        assert not folder_node.is_expanded


async def test_single_click_on_toggle_icon_of_real_folder_does_not_open_terminal(tmp_path: Path) -> None:
    """Clicking the ▶/▼ icon on a real folder toggles only — no terminal.

    Regression test for the bug where clicking the toggle icon on a real
    folder (📁) opened a terminal instead of only toggling expand/collapse.
    The fix overrides Textual's toggle icons with a U+FE0E text-presentation
    variation selector so Rich and the terminal agree on 1-cell width,
    keeping the toggle icon's click metadata cleanly separated from the
    adjacent folder icon's metadata.
    """
    root = _root("root")
    real = _real("Website", root.id, "website")
    task = _task("Task", real.id)
    _write_flan(tmp_path / "flan.toml", [root, real], [task])
    (tmp_path / "website").mkdir()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        folder_node = _find_node(tree, lambda v: v.label == "Website")

        # Clicking the toggle icon (x=4-5) toggles without opening a terminal.
        folder_node.collapse()
        await _settle(pilot)
        with patch("flan.app.open_terminal", return_value="kitty") as mock_open:
            await pilot.click(FlanTree, offset=(ICON_X, folder_node.line))
            await _settle(pilot)
        assert folder_node.is_expanded
        mock_open.assert_not_called()

        # Clicking the folder icon (x=6+, the 📁) opens a terminal.
        with patch("flan.app.open_terminal", return_value="kitty") as mock_open:
            await pilot.click(FlanTree, offset=(ICON_X + 2, folder_node.line))
            await _settle(pilot)
        mock_open.assert_called_once()


async def test_toggle_icons_use_text_presentation_variation_selector() -> None:
    """FlanTree overrides Textual's toggle icons with U+FE0E (text presentation).

    Without the variation selector, ▶/▼ have ambiguous width: Rich calculates
    1 cell but many terminals render them as 2-cell emoji, shifting click
    detection onto the adjacent folder icon. U+FE0E forces consistent 1-cell
    rendering in both Rich and the terminal.
    """
    assert FlanTree.ICON_NODE == "▶\uFE0E "
    assert FlanTree.ICON_NODE_EXPANDED == "▼\uFE0E "


async def test_single_click_on_task_label_selects_without_side_effects(tmp_path: Path) -> None:
    """Single-clicking a task label selects it (tasks can't expand anyway)."""
    root = _root("root")
    task = _task("Task", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        task_node = _find_node(tree, lambda v: v.is_task)

        await pilot.click(FlanTree, offset=(LABEL_X, task_node.line))
        await _settle(pilot)

        assert tree.cursor_node is task_node
        assert "Task" in _detail_text(app)


async def test_auto_expand_is_disabled(tmp_path: Path) -> None:
    """FlanTree sets auto_expand=False so selection alone never toggles."""
    root = _root("root")
    folder = _virtual("Folder", root.id)
    _write_flan(tmp_path / "flan.toml", [root, folder])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        assert tree.auto_expand is False


# ---------------------------------------------------------------------------
# Open terminal
# ---------------------------------------------------------------------------


def test_resolve_folder_path_root(tmp_path: Path) -> None:
    """Root node resolves to the flan file's parent directory."""
    root = _root("root")
    ff = _write_flan(tmp_path / "flan.toml", [root])

    view = build_view(ff)
    app = FlanApp(start=tmp_path)
    path = app._resolve_folder_path(view)
    assert path == tmp_path.resolve()


def test_resolve_folder_path_real_inline(tmp_path: Path) -> None:
    """Real inline folder resolves to its path relative to the flan file."""
    root = _root("root")
    real = _real("Website", root.id, "website")
    ff = _write_flan(tmp_path / "flan.toml", [root, real])
    (tmp_path / "website").mkdir()

    view = _find_view(build_view(ff), lambda v: v.id == real.id)
    app = FlanApp(start=tmp_path)
    path = app._resolve_folder_path(view)
    assert path == (tmp_path / "website").resolve()


def test_resolve_folder_path_reference_boundary(tmp_path: Path) -> None:
    """Reference subtree root resolves against the parent (owner) file.

    Regression test: view.flan_file is the child file for a boundary node,
    but node.path is relative to the parent file. Resolving against
    view.flan_file used to repeat the folder name (child/child).
    """
    root = _root("parent")
    ref = _reference("ref", root.id, "child")
    ff = _write_flan(tmp_path / "flan.toml", [root, ref])

    child_root = _root("Child Root")
    _write_flan(tmp_path / "child" / "flan.toml", [child_root])

    view = _find_view(build_view(ff), lambda v: v.id == ref.id)
    assert view.boundary
    app = FlanApp(start=tmp_path)
    path = app._resolve_folder_path(view)
    assert path == (tmp_path / "child").resolve()


def test_resolve_folder_path_real_inside_reference_subtree(tmp_path: Path) -> None:
    """Real nodes inside a reference subtree still resolve via the child file."""
    root = _root("parent")
    ref = _reference("ref", root.id, "child")
    ff = _write_flan(tmp_path / "flan.toml", [root, ref])

    child_root = _root("Child Root")
    inner = _real("Inner", child_root.id, "inner")
    _write_flan(tmp_path / "child" / "flan.toml", [child_root, inner])
    (tmp_path / "child" / "inner").mkdir()

    view = _find_view(build_view(ff), lambda v: v.id == inner.id)
    app = FlanApp(start=tmp_path)
    path = app._resolve_folder_path(view)
    assert path == (tmp_path / "child" / "inner").resolve()


def test_resolve_folder_path_virtual_returns_none(tmp_path: Path) -> None:
    """Virtual folders have no filesystem path."""
    root = _root("root")
    virtual = _virtual("Someday", root.id)
    ff = _write_flan(tmp_path / "flan.toml", [root, virtual])

    view = _find_view(build_view(ff), lambda v: v.id == virtual.id)
    app = FlanApp(start=tmp_path)
    path = app._resolve_folder_path(view)
    assert path is None


def test_resolve_folder_path_task_returns_none(tmp_path: Path) -> None:
    """Tasks have no filesystem path."""
    root = _root("root")
    task = _task("Do thing", root.id)
    ff = _write_flan(tmp_path / "flan.toml", [root], [task])

    view = _find_view(build_view(ff), lambda v: v.id == task.id)
    app = FlanApp(start=tmp_path)
    path = app._resolve_folder_path(view)
    assert path is None


async def test_open_terminal_key_on_real_folder(tmp_path: Path) -> None:
    """Pressing 'o' on a real folder calls open_terminal with the right path.

    This is the end-to-end UI test verifying the key binding, cursor
    selection, and action dispatch. The path-resolution logic itself is
    covered by the _find_openable_path unit tests below.
    """
    root = _root("root")
    real = _real("Website", root.id, "website")
    _write_flan(tmp_path / "flan.toml", [root, real])
    (tmp_path / "website").mkdir()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        node = _find_node(tree, lambda v: v.id == real.id)
        tree.move_cursor(node)
        await _settle(pilot)

        with patch("flan.app.open_terminal", return_value="kitty") as mock_open:
            await pilot.press("o")
            await _settle(pilot)

        mock_open.assert_called_once()
        call_path = mock_open.call_args[0][0]
        assert call_path == (tmp_path / "website").resolve()


def test_find_openable_path_returns_self_for_real_folder(tmp_path: Path) -> None:
    """_find_openable_path returns the node's own path when it has one."""
    root = _root("root")
    real = _real("Website", root.id, "website")
    ff = _write_flan(tmp_path / "flan.toml", [root, real])
    (tmp_path / "website").mkdir()

    view = _find_view(build_view(ff), lambda v: v.id == real.id)
    app = FlanApp(start=tmp_path)
    path = app._find_openable_path(view)
    assert path == (tmp_path / "website").resolve()


def test_find_openable_path_walks_up_for_task(tmp_path: Path) -> None:
    """_find_openable_path walks up from a task to its parent folder."""
    root = _root("root")
    real = _real("Website", root.id, "website")
    task = _task("Do thing", real.id)
    ff = _write_flan(tmp_path / "flan.toml", [root, real], [task])
    (tmp_path / "website").mkdir()

    view = _find_view(build_view(ff), lambda v: v.id == task.id)
    app = FlanApp(start=tmp_path)
    path = app._find_openable_path(view)
    assert path == (tmp_path / "website").resolve()


def test_find_openable_path_virtual_folder_walks_up_to_root(tmp_path: Path) -> None:
    """_find_openable_path on a virtual folder walks up to the root directory."""
    root = _root("root")
    virtual = _virtual("Someday", root.id)
    ff = _write_flan(tmp_path / "flan.toml", [root, virtual])

    view = _find_view(build_view(ff), lambda v: v.id == virtual.id)
    app = FlanApp(start=tmp_path)
    path = app._find_openable_path(view)
    assert path == tmp_path.resolve()


def test_find_openable_path_task_through_virtual_to_real(tmp_path: Path) -> None:
    """_find_openable_path walks up from a task under a virtual folder to the nearest real ancestor."""
    root = _root("root")
    real = _real("Website", root.id, "website")
    virtual = _virtual("Someday", real.id)
    task = _task("Do thing", virtual.id)
    ff = _write_flan(tmp_path / "flan.toml", [root, real, virtual], [task])
    (tmp_path / "website").mkdir()

    view = _find_view(build_view(ff), lambda v: v.id == task.id)
    app = FlanApp(start=tmp_path)
    path = app._find_openable_path(view)
    assert path == (tmp_path / "website").resolve()


def test_find_openable_path_deeply_nested_task_walks_up_to_root(tmp_path: Path) -> None:
    """_find_openable_path on a deeply nested task under only virtual folders walks up to root."""
    root = _root("root")
    v1 = _virtual("Level1", root.id)
    v2 = _virtual("Level2", v1.id)
    v3 = _virtual("Level3", v2.id)
    task = _task("Deep task", v3.id)
    ff = _write_flan(tmp_path / "flan.toml", [root, v1, v2, v3], [task])

    view = _find_view(build_view(ff), lambda v: v.id == task.id)
    app = FlanApp(start=tmp_path)
    path = app._find_openable_path(view)
    assert path == tmp_path.resolve()


async def test_folder_icon_has_click_metadata(tmp_path: Path) -> None:
    """Real folder icons carry flan_folder_icon metadata for click detection."""
    root = _root("root")
    real = _real("Website", root.id, "website")
    _write_flan(tmp_path / "flan.toml", [root, real])
    (tmp_path / "website").mkdir()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", FlanTree)
        node = _find_node(tree, lambda v: v.id == real.id)
        label = node.label
        assert isinstance(label, Text)
        # Check that the label's spans include one with flan_folder_icon meta
        has_icon_meta = False
        for span in label.spans:
            if span.style and hasattr(span.style, "meta"):
                if span.style.meta.get("flan_folder_icon"):
                    has_icon_meta = True
                    break
        assert has_icon_meta, "Real folder icon should have flan_folder_icon metadata"


# ---------------------------------------------------------------------------
# Responsive layout: detail pane below the tree in narrow windows
# ---------------------------------------------------------------------------


def _layout_app(tmp_path: Path) -> FlanApp:
    root = _root("root")
    task = _task("Task", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [task])
    return FlanApp(start=tmp_path)


async def test_wide_window_places_detail_beside_tree(tmp_path: Path) -> None:
    """Windows wider than the threshold keep the side-by-side layout."""
    app = _layout_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await _settle(pilot)
        main = app.query_one("#main", MainContainer)
        tree = app.query_one("#tree", FlanTree)
        detail = app.query_one("#detail", DetailPane)
        assert not main.has_class("narrow")
        # Side by side: same top row, detail to the right of the tree.
        assert detail.region.y == tree.region.y
        assert detail.region.x >= tree.region.x + tree.region.width


async def test_narrow_window_places_detail_below_tree(tmp_path: Path) -> None:
    """At the threshold width the detail pane stacks below the tree."""
    app = _layout_app(tmp_path)
    async with app.run_test(size=(NARROW_LAYOUT_MAX_WIDTH, 40)) as pilot:
        await _settle(pilot)
        main = app.query_one("#main", MainContainer)
        tree = app.query_one("#tree", FlanTree)
        detail = app.query_one("#detail", DetailPane)
        assert main.has_class("narrow")
        # Stacked: same left column, detail below the tree.
        assert detail.region.x == tree.region.x
        assert detail.region.y >= tree.region.y + tree.region.height


async def test_narrow_threshold_boundary(tmp_path: Path) -> None:
    """One column above the threshold is wide; the threshold itself is narrow."""
    app = _layout_app(tmp_path)
    async with app.run_test(size=(NARROW_LAYOUT_MAX_WIDTH + 1, 40)) as pilot:
        await _settle(pilot)
        assert not app.query_one("#main", MainContainer).has_class("narrow")

    app = _layout_app(tmp_path)
    async with app.run_test(size=(NARROW_LAYOUT_MAX_WIDTH, 40)) as pilot:
        await _settle(pilot)
        assert app.query_one("#main", MainContainer).has_class("narrow")


async def test_resize_switches_layout_live(tmp_path: Path) -> None:
    """Resizing the terminal toggles the orientation in both directions."""
    app = _layout_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await _settle(pilot)
        main = app.query_one("#main", MainContainer)
        tree = app.query_one("#tree", FlanTree)
        detail = app.query_one("#detail", DetailPane)
        assert not main.has_class("narrow")

        await pilot.resize_terminal(60, 40)
        await _settle(pilot)
        assert main.has_class("narrow")
        assert detail.region.y >= tree.region.y + tree.region.height

        await pilot.resize_terminal(120, 40)
        await _settle(pilot)
        assert not main.has_class("narrow")
        assert detail.region.y == tree.region.y
        assert detail.region.x >= tree.region.x + tree.region.width


# ---------------------------------------------------------------------------
# Authorship display in tree labels
# ---------------------------------------------------------------------------


async def test_tree_shows_author_when_different_from_current_user(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """Tasks authored by someone other than the current user show 'by <author>'."""
    import json

    # Set the current user to "peter"
    isolated_flan_config.write_text(
        json.dumps({"status_command": "", "user": "peter"}), encoding="utf-8"
    )

    root = _root("my-project")
    task_by_other = _task("Other task", root.id, author="vibe")
    task_by_me = _task("My task", root.id, author="peter")
    _write_flan(tmp_path / "flan.toml", [root], [task_by_other, task_by_me])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        # Task by another author shows the "by <author>" suffix
        assert any("Other task by vibe" in l for l in labels)
        # Task by the current user does not
        assert any("My task" in l for l in labels)
        assert not any("My task by" in l for l in labels)


async def test_tree_no_author_suffix_when_author_matches_current_user(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """Tasks authored by the current user don't show a 'by' suffix."""
    import json

    isolated_flan_config.write_text(
        json.dumps({"status_command": "", "user": "peter"}), encoding="utf-8"
    )

    root = _root("my-project")
    task = _task("My task", root.id, author="peter")
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        assert any("My task" in l for l in labels)
        assert not any(" by " in l for l in labels if "My task" in l)
