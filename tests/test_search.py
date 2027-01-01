"""Tests for the task search feature — matching logic and TUI integration."""

import time
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

import pytest
from textual.widgets import Input, OptionList, Tree

from flan.app import FlanApp
from flan.model import (
    FlanFile,
    Node,
    NodeKind,
    Task,
    TaskStatus,
    save,
)
from flan.modals import SearchModal
from flan.search import search_tasks, task_matches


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


def _task(label: str, node_id: str, **kwargs) -> Task:
    return Task(id=str(uuid.uuid4()), node=node_id, label=label, **kwargs)


async def _settle(pilot, rounds: int = 2) -> None:
    """Let deferred callbacks and messages process."""
    for _ in range(rounds):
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
# Unit tests: task_matches
# ---------------------------------------------------------------------------


def test_matches_single_term_in_label() -> None:
    task = _task("Fix the foo bug", "n1")
    assert task_matches(task, ["foo"])


def test_matches_case_insensitive() -> None:
    task = _task("Fix the FOO bug", "n1")
    assert task_matches(task, ["foo"])
    assert task_matches(task, ["Foo"])
    assert task_matches(task, ["FOO"])


def test_no_match_when_term_absent() -> None:
    task = _task("Fix the bug", "n1")
    assert not task_matches(task, ["foo"])


def test_and_across_terms_or_across_fields() -> None:
    """'foo bar' matches when 'foo' is in label and 'bar' in description."""
    task = _task("foo task", "n1", description="handles bar correctly")
    assert task_matches(task, ["foo", "bar"])


def test_both_terms_in_same_field() -> None:
    task = _task("foo bar task", "n1")
    assert task_matches(task, ["foo", "bar"])


def test_no_match_when_only_one_term_present() -> None:
    task = _task("foo task", "n1", description="nothing else")
    assert not task_matches(task, ["foo", "bar"])


def test_empty_terms_no_match() -> None:
    task = _task("foo", "n1")
    assert not task_matches(task, [])


def test_matches_description() -> None:
    task = _task("task", "n1", description="the foo is here")
    assert task_matches(task, ["foo"])


def test_matches_assignee() -> None:
    task = _task("task", "n1", assignee="vibe")
    assert task_matches(task, ["vibe"])


def test_matches_status() -> None:
    task = _task("task", "n1", status=TaskStatus.COMPLETE)
    assert task_matches(task, ["complete"])


def test_matches_commit() -> None:
    task = _task("task", "n1", commit="abc123def456")
    assert task_matches(task, ["abc123"])


def test_matches_begin_date() -> None:
    task = _task("task", "n1", begin_date=date(2025, 6, 1))
    assert task_matches(task, ["2025-06-01"])


def test_matches_target_date() -> None:
    task = _task("task", "n1", target_date=date(2025, 12, 25))
    assert task_matches(task, ["2025-12-25"])


def test_matches_session_id() -> None:
    task = _task("task", "n1", session_id="abc123-def456")
    assert task_matches(task, ["abc123-def456"])


def test_does_not_match_own_id() -> None:
    """The task's own UUID is excluded from search (too greedy otherwise)."""
    task = _task("task", "n1")
    assert not task_matches(task, [task.id[:8]])
    assert not task_matches(task, [task.id])


def test_matches_status_changed_at() -> None:
    task = _task(
        "task", "n1",
        status_changed_at=datetime(2025, 6, 1, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert task_matches(task, ["2025-06-01"])


def test_does_not_match_depends_on() -> None:
    """Dependency UUIDs are excluded from search (too greedy otherwise)."""
    dep_id = str(uuid.uuid4())
    task = _task("task", "n1", depends_on=[dep_id])
    assert not task_matches(task, [dep_id[:8]])
    assert not task_matches(task, [dep_id])


def test_does_not_match_recurrence_spawned_id() -> None:
    """The recurrence successor UUID is excluded from search."""
    spawned_id = str(uuid.uuid4())
    task = _task("task", "n1", recurrence_spawned_id=spawned_id)
    assert not task_matches(task, [spawned_id[:8]])
    assert not task_matches(task, [spawned_id])


def test_matches_recurrence_fields() -> None:
    task = _task("task", "n1", recurrence_interval=2, recurrence_unit="weeks")
    from flan.model import RecurrenceUnit
    task.recurrence_unit = RecurrenceUnit.WEEKS
    assert task_matches(task, ["weeks"])


# ---------------------------------------------------------------------------
# Unit tests: search_tasks
# ---------------------------------------------------------------------------


def test_search_tasks_empty_query_returns_nothing() -> None:
    root = _root()
    ff = FlanFile(path=Path("/tmp/flan.toml"), nodes={root.id: root})
    ff.tasks["t1"] = _task("foo", root.id)
    assert search_tasks([ff], "") == []
    assert search_tasks([ff], "   ") == []


def test_search_tasks_returns_matching_tasks() -> None:
    root = _root()
    ff = FlanFile(path=Path("/tmp/flan.toml"), nodes={root.id: root})
    t1 = _task("foo task", root.id)
    t2 = _task("bar task", root.id)
    t3 = _task("foo bar task", root.id)
    ff.tasks = {t1.id: t1, t2.id: t2, t3.id: t3}

    results = search_tasks([ff], "foo")
    assert len(results) == 2
    assert t1 in results and t3 in results
    assert t2 not in results


def test_search_tasks_and_semantics() -> None:
    root = _root()
    ff = FlanFile(path=Path("/tmp/flan.toml"), nodes={root.id: root})
    t1 = _task("foo", root.id, description="bar here")
    t2 = _task("foo", root.id)  # no "bar" anywhere
    t3 = _task("bar", root.id)  # no "foo" anywhere
    ff.tasks = {t1.id: t1, t2.id: t2, t3.id: t3}

    results = search_tasks([ff], "foo bar")
    assert len(results) == 1
    assert results[0] == t1


def test_search_tasks_across_multiple_files() -> None:
    root1 = _root("file1")
    root2 = _root("file2")
    ff1 = FlanFile(path=Path("/tmp/a/flan.toml"), nodes={root1.id: root1})
    ff2 = FlanFile(path=Path("/tmp/b/flan.toml"), nodes={root2.id: root2})
    t1 = _task("foo in file1", root1.id)
    t2 = _task("foo in file2", root2.id)
    ff1.tasks = {t1.id: t1}
    ff2.tasks = {t2.id: t2}

    results = search_tasks([ff1, ff2], "foo")
    assert len(results) == 2


def test_search_tasks_preserves_file_order() -> None:
    root = _root()
    ff = FlanFile(path=Path("/tmp/flan.toml"), nodes={root.id: root})
    t1 = _task("first foo", root.id)
    t2 = _task("second foo", root.id)
    t3 = _task("third foo", root.id)
    ff.tasks = {t1.id: t1, t2.id: t2, t3.id: t3}

    results = search_tasks([ff], "foo")
    assert [t.label for t in results] == ["first foo", "second foo", "third foo"]


# ---------------------------------------------------------------------------
# TUI tests: SearchModal and jump-to-task
# ---------------------------------------------------------------------------


async def test_search_modal_opens_with_slash(tmp_path: Path) -> None:
    root = _root("my-project")
    task = _task("foo task", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("slash")
        await _settle(pilot)
        assert isinstance(app.screen, SearchModal)


async def test_search_modal_escape_cancels(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("slash")
        await _settle(pilot)
        assert isinstance(app.screen, SearchModal)
        await pilot.press("escape")
        await _settle(pilot)
        assert not isinstance(app.screen, SearchModal)


async def test_search_modal_live_results(tmp_path: Path) -> None:
    root = _root("my-project")
    t1 = _task("foo task", root.id)
    t2 = _task("bar task", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [t1, t2])

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, SearchModal)

        # Type "foo" — only t1 should match.
        screen.query_one("#query", Input).value = "foo"
        await pilot.pause(0.2)  # wait for debounce
        await _settle(pilot)

        option_list = screen.query_one("#results", OptionList)
        assert option_list.option_count == 1
        assert option_list.get_option_at_index(0).id == t1.id


async def test_search_modal_and_semantics_in_ui(tmp_path: Path) -> None:
    root = _root("my-project")
    t1 = _task("foo", root.id, description="bar here")
    t2 = _task("foo only", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [t1, t2])

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, SearchModal)

        screen.query_one("#query", Input).value = "foo bar"
        await pilot.pause(0.2)
        await _settle(pilot)

        option_list = screen.query_one("#results", OptionList)
        assert option_list.option_count == 1
        assert option_list.get_option_at_index(0).id == t1.id


async def test_search_modal_jk_navigation(tmp_path: Path) -> None:
    root = _root("my-project")
    tasks = [_task(f"task {i} foo", root.id) for i in range(5)]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, SearchModal)

        screen.query_one("#query", Input).value = "foo"
        await pilot.pause(0.2)
        await _settle(pilot)

        option_list = screen.query_one("#results", OptionList)
        assert option_list.option_count == 5
        assert option_list.highlighted == 0

        # Tab to move focus to the results list, then j/k navigate.
        await pilot.press("tab")
        await _settle(pilot)
        await pilot.press("j")
        await _settle(pilot)
        assert option_list.highlighted == 1
        await pilot.press("j")
        await _settle(pilot)
        assert option_list.highlighted == 2
        await pilot.press("k")
        await _settle(pilot)
        assert option_list.highlighted == 1

        # Tab back to the input.
        await pilot.press("tab")
        await _settle(pilot)
        assert app.focused is screen.query_one("#query", Input)


async def test_search_modal_arrow_navigation(tmp_path: Path) -> None:
    root = _root("my-project")
    tasks = [_task(f"task {i} foo", root.id) for i in range(3)]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, SearchModal)

        screen.query_one("#query", Input).value = "foo"
        await pilot.pause(0.2)
        await _settle(pilot)

        option_list = screen.query_one("#results", OptionList)
        assert option_list.highlighted == 0
        await pilot.press("down")
        await _settle(pilot)
        assert option_list.highlighted == 1
        await pilot.press("up")
        await _settle(pilot)
        assert option_list.highlighted == 0


async def test_search_enter_jumps_to_task(tmp_path: Path) -> None:
    root = _root("my-project")
    folder = Node(
        id=str(uuid.uuid4()),
        kind=NodeKind.VIRTUAL,
        label="subfolder",
        parent=root.id,
    )
    task = _task("target task foo", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task])

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, SearchModal)

        screen.query_one("#query", Input).value = "target"
        await pilot.pause(0.2)
        await _settle(pilot)

        # Press Enter to jump to the result.
        await pilot.press("enter")
        await _settle(pilot, rounds=4)

        # Dialog should be closed.
        assert not isinstance(app.screen, SearchModal)

        # The tree cursor should be on the target task.
        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == task.id


async def test_search_jump_expands_parent_folders(tmp_path: Path) -> None:
    root = _root("my-project")
    folder = Node(
        id=str(uuid.uuid4()),
        kind=NodeKind.VIRTUAL,
        label="subfolder",
        parent=root.id,
    )
    task = _task("deep task foo", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task])

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        # Collapse the folder first.
        tree = app.query_one("#tree", Tree)
        for node in tree.root.children:
            if node.data and node.data.id == folder.id:
                node.collapse()
        await _settle(pilot)

        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, SearchModal)

        screen.query_one("#query", Input).value = "deep"
        await pilot.pause(0.2)
        await _settle(pilot)
        await pilot.press("enter")
        await _settle(pilot, rounds=4)

        # The folder should now be expanded and cursor on the task.
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == task.id


async def test_search_finds_completed_task_hidden_behind_show_more(
    tmp_path: Path,
) -> None:
    """A completed task beyond the 5-task limit is found and revealed."""
    from flan.view import COMPLETED_TASK_LIMIT

    root = _root("my-project")
    # Create more completed tasks than the default limit. Each has a
    # unique token so we can search for exactly one.
    tasks = [
        _task(
            f"completed task {i}",
            root.id,
            status=TaskStatus.COMPLETE,
            description=f"uniquetoken{i}",
        )
        for i in range(COMPLETED_TASK_LIMIT + 3)
    ]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, SearchModal)

        # Search for the last task (which is hidden behind "show more")
        # using its unique token.
        target = tasks[-1]
        screen.query_one("#query", Input).value = f"uniquetoken{COMPLETED_TASK_LIMIT + 2}"
        await pilot.pause(0.2)
        await _settle(pilot)

        option_list = screen.query_one("#results", OptionList)
        assert option_list.option_count == 1

        await pilot.press("enter")
        await _settle(pilot, rounds=4)

        # Dialog closed, cursor on the previously-hidden task.
        assert not isinstance(app.screen, SearchModal)
        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == target.id


async def test_search_no_results_shows_zero_count(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root], [_task("foo", root.id)])

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(app.screen, SearchModal)

        screen.query_one("#query", Input).value = "nonexistent"
        await pilot.pause(0.2)
        await _settle(pilot)

        option_list = screen.query_one("#results", OptionList)
        assert option_list.option_count == 0


# ---------------------------------------------------------------------------
# TUI tests: go-to-ID (key: G)
# ---------------------------------------------------------------------------


async def test_goto_id_opens_prompt(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("G")
        await _settle(pilot)
        from flan.modals import TextPromptModal
        assert isinstance(app.screen, TextPromptModal)


async def test_goto_id_full_uuid_jumps_to_task(tmp_path: Path) -> None:
    root = _root("my-project")
    folder = Node(
        id=str(uuid.uuid4()),
        kind=NodeKind.VIRTUAL,
        label="subfolder",
        parent=root.id,
    )
    task = _task("target task", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task])

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("G")
        await _settle(pilot)
        screen = app.screen
        from flan.modals import TextPromptModal
        assert isinstance(screen, TextPromptModal)

        screen.query_one("#input", Input).value = task.id
        await pilot.press("enter")
        await _settle(pilot, rounds=4)

        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == task.id


async def test_goto_id_short_prefix_jumps_to_task(tmp_path: Path) -> None:
    root = _root("my-project")
    task = _task("target task", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("G")
        await _settle(pilot)
        screen = app.screen
        from flan.modals import TextPromptModal
        assert isinstance(screen, TextPromptModal)

        screen.query_one("#input", Input).value = task.id[:8]
        await pilot.press("enter")
        await _settle(pilot, rounds=4)

        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == task.id


async def test_goto_id_no_match_shows_warning(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root], [_task("foo", root.id)])

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("G")
        await _settle(pilot)
        screen = app.screen
        from flan.modals import TextPromptModal
        assert isinstance(screen, TextPromptModal)

        screen.query_one("#input", Input).value = "ffffffff"
        await pilot.press("enter")
        await _settle(pilot)

        # Dialog closed, cursor unchanged (still on root).
        assert not isinstance(app.screen, TextPromptModal)
        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == root.id


async def test_goto_id_ambiguous_prefix_refused(tmp_path: Path) -> None:
    root = _root("my-project")
    # Create two tasks whose IDs share a common prefix.
    import uuid as uuid_module
    # Generate IDs until we find two with the same first 2 chars.
    id1 = str(uuid_module.uuid4())
    prefix = id1[:2]
    id2 = None
    for _ in range(1000):
        candidate = str(uuid_module.uuid4())
        if candidate[:2] == prefix and candidate != id1:
            id2 = candidate
            break
    assert id2 is not None, "Failed to generate colliding UUIDs"

    t1 = Task(id=id1, node=root.id, label="task one")
    t2 = Task(id=id2, node=root.id, label="task two")
    _write_flan(tmp_path / "flan.toml", [root], [t1, t2])

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("G")
        await _settle(pilot)
        screen = app.screen
        from flan.modals import TextPromptModal
        assert isinstance(screen, TextPromptModal)

        screen.query_one("#input", Input).value = prefix
        await pilot.press("enter")
        await _settle(pilot)

        # Dialog closed, cursor unchanged (ambiguous prefix refused).
        assert not isinstance(app.screen, TextPromptModal)
        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == root.id


async def test_goto_id_escape_cancels(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("G")
        await _settle(pilot)
        from flan.modals import TextPromptModal
        assert isinstance(app.screen, TextPromptModal)
        await pilot.press("escape")
        await _settle(pilot)
        assert not isinstance(app.screen, TextPromptModal)


# ---------------------------------------------------------------------------
# TUI tests: search state retention across invocations
# ---------------------------------------------------------------------------


async def test_search_query_retained_across_invocations(tmp_path: Path) -> None:
    """Reopening search restores the previous query text."""
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root], [_task("foo task", root.id)])

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        # First invocation: type a query, then Escape.
        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, SearchModal)
        screen.query_one("#query", Input).value = "foo"
        await pilot.pause(0.2)
        await _settle(pilot)
        await pilot.press("escape")
        await _settle(pilot)

        # Second invocation: query should be restored.
        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, SearchModal)
        assert screen.query_one("#query", Input).value == "foo"


async def test_search_results_restored_on_reopen(tmp_path: Path) -> None:
    """Reopening search with a retained query shows the results immediately."""
    root = _root("my-project")
    tasks = [_task(f"task {i} foo", root.id) for i in range(3)]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        # First invocation: type query, then Escape.
        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, SearchModal)
        screen.query_one("#query", Input).value = "foo"
        await pilot.pause(0.2)
        await _settle(pilot)
        await pilot.press("escape")
        await _settle(pilot)

        # Second invocation: results should be populated without retyping.
        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, SearchModal)
        option_list = screen.query_one("#results", OptionList)
        assert option_list.option_count == 3


async def test_search_selection_retained_across_invocations(tmp_path: Path) -> None:
    """Reopening search restores the previously highlighted result."""
    root = _root("my-project")
    tasks = [_task(f"task {i} foo", root.id) for i in range(5)]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        # First invocation: search, navigate to index 2, then Escape.
        await pilot.press("slash")
        await _wait_for(pilot, lambda: isinstance(app.screen, SearchModal))
        screen = app.screen
        assert isinstance(screen, SearchModal)
        screen.query_one("#query", Input).value = "foo"
        # Wait for the debounced search to populate results (SEARCH_DEBOUNCE
        # is 0.15s; poll until the option list reflects the query).
        await _wait_for(
            pilot,
            lambda: screen.query_one("#results", OptionList).option_count == 5,
        )

        option_list = screen.query_one("#results", OptionList)
        option_list.highlighted = 2
        await _settle(pilot)
        await pilot.press("escape")
        await _wait_for(pilot, lambda: not isinstance(app.screen, SearchModal))

        # Second invocation: highlight should be restored to index 2.
        await pilot.press("slash")
        await _wait_for(pilot, lambda: isinstance(app.screen, SearchModal))
        screen = app.screen
        assert isinstance(screen, SearchModal)
        option_list = screen.query_one("#results", OptionList)
        await _wait_for(pilot, lambda: option_list.option_count == 5)
        assert option_list.highlighted == 2
        assert option_list.highlighted_option is not None
        assert option_list.highlighted_option.id == tasks[2].id


async def test_search_selection_retained_after_jump(tmp_path: Path) -> None:
    """After selecting a result and jumping, reopening restores state."""
    root = _root("my-project")
    tasks = [_task(f"task {i} foo", root.id) for i in range(5)]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        # First invocation: search, navigate to index 3, press Enter.
        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, SearchModal)
        screen.query_one("#query", Input).value = "foo"
        await pilot.pause(0.2)
        await _settle(pilot)

        option_list = screen.query_one("#results", OptionList)
        option_list.highlighted = 3
        await _settle(pilot)
        await pilot.press("enter")
        await _settle(pilot, rounds=4)

        # Verify the jump happened.
        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == tasks[3].id

        # Second invocation: query and highlight should be restored.
        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, SearchModal)
        assert screen.query_one("#query", Input).value == "foo"
        option_list = screen.query_one("#results", OptionList)
        assert option_list.highlighted == 3
        assert option_list.highlighted_option is not None
        assert option_list.highlighted_option.id == tasks[3].id


async def test_search_can_pick_different_result_on_reopen(tmp_path: Path) -> None:
    """The core use case: reopen, pick a different result than last time."""
    root = _root("my-project")
    tasks = [_task(f"task {i} foo", root.id) for i in range(5)]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    app = FlanApp(tmp_path)
    async with app.run_test() as pilot:
        # First invocation: select index 0.
        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, SearchModal)
        screen.query_one("#query", Input).value = "foo"
        await pilot.pause(0.2)
        await _settle(pilot)
        await pilot.press("enter")
        await _settle(pilot, rounds=4)

        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node.data.id == tasks[0].id

        # Second invocation: state restored, navigate to index 2, select.
        await pilot.press("slash")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, SearchModal)
        option_list = screen.query_one("#results", OptionList)
        assert option_list.highlighted == 0  # restored from last time

        option_list.highlighted = 2
        await _settle(pilot)
        await pilot.press("enter")
        await _settle(pilot, rounds=4)

        # Now the cursor should be on tasks[2].
        assert tree.cursor_node.data.id == tasks[2].id
