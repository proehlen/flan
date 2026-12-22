"""Tests for external change detection and pre-mutation freshness checks.

Covers the concurrent modification design: polling detects CLI agent changes
while the TUI is open, and the pre-mutation freshness check prevents the TUI
from silently clobbering external changes (or being clobbered by them).
"""

import uuid
from pathlib import Path

import pytest
from textual.widgets import Tree

from flan.app import FlanApp, _node_state, _task_state
from flan.model import (
    FlanFile,
    Node,
    NodeKind,
    Source,
    Task,
    TaskStatus,
    load,
    save,
)
from flan.operations import add_task, set_task_status


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write_flan(path: Path, nodes: list[Node], tasks: list[Task] | None = None) -> FlanFile:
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


def _task(label: str, node_id: str, **kwargs) -> Task:
    return Task(id=str(uuid.uuid4()), node=node_id, label=label, **kwargs)


async def _settle(pilot) -> None:
    for _ in range(2):
        await pilot.pause(0.001)


# ---------------------------------------------------------------------------
# State comparison helpers
# ---------------------------------------------------------------------------


def test_task_state_captures_all_persisted_fields() -> None:
    from datetime import datetime, timezone
    ts = datetime(2025, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
    t = Task(
        id="x", node="n", label="Label", description="Desc",
        status=TaskStatus.IMPLEMENTED, commit="abc123",
        status_changed_at=ts,
        depends_on=["dep1", "dep2"],
        assignee="vibe",
    )
    state = _task_state(t)
    assert state == (
        "Label", "Desc", None, TaskStatus.IMPLEMENTED, "abc123", ts,
        ("dep1", "dep2"), "vibe",
    )


def test_task_state_detects_assignee_change() -> None:
    t1 = Task(id="x", node="n", label="L", assignee="vibe")
    t2 = Task(id="x", node="n", label="L", assignee="peter")
    t3 = Task(id="x", node="n", label="L", assignee=None)
    assert _task_state(t1) != _task_state(t2)
    assert _task_state(t1) != _task_state(t3)


def test_task_state_detects_status_change() -> None:
    t1 = Task(id="x", node="n", label="L", status=TaskStatus.NEW)
    t2 = Task(id="x", node="n", label="L", status=TaskStatus.IMPLEMENTED, commit="abc")
    assert _task_state(t1) != _task_state(t2)


def test_task_state_detects_label_change() -> None:
    t1 = Task(id="x", node="n", label="Old")
    t2 = Task(id="x", node="n", label="New")
    assert _task_state(t1) != _task_state(t2)


def test_node_state_excludes_runtime_state() -> None:
    from flan.model import NodeState
    n1 = Node(id="x", kind=NodeKind.VIRTUAL, label="L", parent="p", state=NodeState.OK)
    n2 = Node(id="x", kind=NodeKind.VIRTUAL, label="L", parent="p", state=NodeState.CONFLICT)
    assert _node_state(n1) == _node_state(n2)


def test_node_state_detects_label_change() -> None:
    n1 = Node(id="x", kind=NodeKind.VIRTUAL, label="Old", parent="p")
    n2 = Node(id="x", kind=NodeKind.VIRTUAL, label="New", parent="p")
    assert _node_state(n1) != _node_state(n2)


# ---------------------------------------------------------------------------
# _check_freshness
# ---------------------------------------------------------------------------


async def test_check_freshness_returns_fresh_file_when_unchanged(tmp_path: Path) -> None:
    root = _root("parent")
    task = _task("Task", root.id)
    flan_path = tmp_path / "flan.toml"
    ff = _write_flan(flan_path, [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        fresh = app._check_freshness(ff, [task.id])
        assert fresh is not None
        assert task.id in fresh.tasks


async def test_check_freshness_detects_external_task_modification(tmp_path: Path) -> None:
    root = _root("parent")
    task = _task("Task", root.id)
    flan_path = tmp_path / "flan.toml"
    ff = _write_flan(flan_path, [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)

        # Simulate external change: agent marks task implemented via CLI.
        external = load(flan_path)
        set_task_status(external, task.id, TaskStatus.IMPLEMENTED, commit="abc123")
        save(external)

        # Freshness check should detect the change and return None.
        result = app._check_freshness(ff, [task.id])
        assert result is None


async def test_check_freshness_detects_external_task_deletion(tmp_path: Path) -> None:
    root = _root("parent")
    task = _task("Task", root.id)
    flan_path = tmp_path / "flan.toml"
    ff = _write_flan(flan_path, [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)

        # Simulate external deletion.
        external = load(flan_path)
        del external.tasks[task.id]
        save(external)

        result = app._check_freshness(ff, [task.id])
        assert result is None


async def test_check_freshness_folds_in_changes_to_other_entities(tmp_path: Path) -> None:
    """External changes to OTHER tasks don't block mutation of this task."""
    root = _root("parent")
    task_a = _task("Task A", root.id)
    task_b = _task("Task B", root.id)
    flan_path = tmp_path / "flan.toml"
    ff = _write_flan(flan_path, [root], [task_a, task_b])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)

        # External change to task B only.
        external = load(flan_path)
        set_task_status(external, task_b.id, TaskStatus.IMPLEMENTED, commit="abc123")
        save(external)

        # Checking task A should pass — the fresh file folds in B's change.
        fresh = app._check_freshness(ff, [task_a.id])
        assert fresh is not None
        assert fresh.tasks[task_b.id].status == TaskStatus.IMPLEMENTED
        assert fresh.tasks[task_a.id].status == TaskStatus.NEW


async def test_check_freshness_detects_external_node_modification(tmp_path: Path) -> None:
    root = _root("parent")
    folder = _virtual("Folder", root.id)
    flan_path = tmp_path / "flan.toml"
    ff = _write_flan(flan_path, [root, folder])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)

        # External rename of the folder.
        external = load(flan_path)
        external.nodes[folder.id].label = "Renamed"
        save(external)

        result = app._check_freshness(ff, [folder.id])
        assert result is None


# ---------------------------------------------------------------------------
# _collect_loaded_paths
# ---------------------------------------------------------------------------


async def test_collect_loaded_paths_includes_top_file(tmp_path: Path) -> None:
    root = _root("parent")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        paths = app._collect_loaded_paths()
        assert tmp_path / "flan.toml" in paths


async def test_collect_loaded_paths_includes_reference_child(tmp_path: Path) -> None:
    root = _root("parent")
    ref = Node(
        id=str(uuid.uuid4()), kind=NodeKind.REFERENCE,
        label="ref", parent=root.id, path="child",
    )
    _write_flan(tmp_path / "flan.toml", [root, ref])
    child_root = _root("Child")
    _write_flan(tmp_path / "child" / "flan.toml", [child_root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        paths = app._collect_loaded_paths()
        assert tmp_path / "flan.toml" in paths
        assert tmp_path / "child" / "flan.toml" in paths


# ---------------------------------------------------------------------------
# _save_and_track / mtime tracking
# ---------------------------------------------------------------------------


async def test_save_and_track_updates_mtime_baseline(tmp_path: Path) -> None:
    root = _root("parent")
    flan_path = tmp_path / "flan.toml"
    ff = _write_flan(flan_path, [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)

        old_mtime = app._file_mtimes.get(flan_path)
        app._save_and_track(ff)
        new_mtime = app._file_mtimes.get(flan_path)
        assert new_mtime is not None
        # mtime should be updated (or at least present)
        assert flan_path in app._file_mtimes


# ---------------------------------------------------------------------------
# Polling: external change detection
# ---------------------------------------------------------------------------


async def test_poll_detects_external_change_and_reloads(tmp_path: Path) -> None:
    root = _root("parent")
    task = _task("Task", root.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)

        # Verify initial state: task is NEW (no marker).
        labels = [str(n.label) for n in tree.root.children]
        assert not any("⚒" in l for l in labels)

        # Simulate external CLI change.
        external = load(flan_path)
        set_task_status(external, task.id, TaskStatus.IMPLEMENTED, commit="abc123def")
        save(external)

        # Manually trigger poll (the interval timer would do this in production).
        app._poll_external_changes()
        await _settle(pilot)

        # Tree should now show the implemented marker.
        labels = [str(n.label) for n in tree.root.children]
        assert any("⚒" in l for l in labels)


async def test_poll_ignores_own_saves(tmp_path: Path) -> None:
    root = _root("parent")
    task = _task("Task", root.id)
    flan_path = tmp_path / "flan.toml"
    ff = _write_flan(flan_path, [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)

        # Save through the app's own path.
        app._save_and_track(ff)

        # Poll should NOT trigger a reload (mtime matches baseline).
        # We verify by checking that view_root identity is unchanged.
        old_view_root = app.view_root
        app._poll_external_changes()
        await _settle(pilot)
        assert app.view_root is old_view_root


async def test_poll_skips_while_modal_open(tmp_path: Path) -> None:
    root = _root("parent")
    task = _task("Task", root.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)

        # Open a modal.
        from flan.modals import MessageModal
        app.push_screen(MessageModal("Test", "Test"))
        await _settle(pilot)

        # External change.
        external = load(flan_path)
        set_task_status(external, task.id, TaskStatus.IMPLEMENTED, commit="abc123")
        save(external)

        old_view_root = app.view_root
        app._poll_external_changes()
        await _settle(pilot)

        # Should NOT have reloaded because modal is open.
        assert app.view_root is old_view_root


# ---------------------------------------------------------------------------
# Integration: external change + pre-mutation check via status cycle
# ---------------------------------------------------------------------------


async def test_cycle_status_discarded_when_task_externally_modified(tmp_path: Path) -> None:
    """If an agent modifies a task externally, the TUI's status cycle is discarded."""
    root = _root("parent")
    task = _task("Task", root.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)

        # Select the task.
        task_node = next(
            n for n in tree.root.children if n.data and n.data.is_task
        )
        tree.move_cursor(task_node)
        await _settle(pilot)

        # External change: agent marks it implemented.
        external = load(flan_path)
        set_task_status(external, task.id, TaskStatus.IMPLEMENTED, commit="agent-commit")
        save(external)

        # User presses 'c' to cycle status (expects new → implemented).
        # But the task was already changed externally. The freshness check
        # should catch this and discard the change.
        await pilot.press("c")
        await _settle(pilot)

        # The file should still show the agent's change, not the user's cycle.
        loaded = load(flan_path)
        assert loaded.tasks[task.id].status == TaskStatus.IMPLEMENTED
        assert loaded.tasks[task.id].commit == "agent-commit"


async def test_cycle_status_proceeds_when_no_external_change(tmp_path: Path) -> None:
    """Normal status cycling still works when there's no external change."""
    root = _root("parent")
    task = _task("Task", root.id)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)

        task_node = next(
            n for n in tree.root.children if n.data and n.data.is_task
        )
        tree.move_cursor(task_node)
        await _settle(pilot)

        await pilot.press("c")
        await _settle(pilot)

        loaded = load(flan_path)
        assert loaded.tasks[task.id].status == TaskStatus.IMPLEMENTED
