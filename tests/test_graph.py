"""Unit tests for the dependency graph layout logic (flan.graph)."""

import uuid
from datetime import date, timedelta
from pathlib import Path

from textual.widgets import Tree
from textual.widgets._tree import TreeNode

from flan.app import FlanApp, MainContainer
from flan.graph import (
    BLOCK,
    COLUMN_WIDTH,
    STUB,
    GraphPane,
    build_graph_lines,
    compute_depths,
    effective_dependencies,
)
from flan.model import FlanFile, Node, NodeKind, Task, TaskStatus, save
from flan.view import ViewNode


def _task(label: str, depends_on: list[str] | None = None, **kwargs) -> Task:
    return Task(
        id=str(uuid.uuid4()),
        node=str(uuid.uuid4()),
        label=label,
        depends_on=depends_on or [],
        **kwargs,
    )


def _file(tasks: list[Task], path: Path) -> FlanFile:
    ff = FlanFile(path=path)
    for task in tasks:
        ff.tasks[task.id] = task
    return ff


def _task_view(task: Task, ff: FlanFile) -> ViewNode:
    return ViewNode(
        id=task.id, label=task.label, is_task=True, flan_file=ff, task=task
    )


def _folder_view(ff: FlanFile, label: str = "folder") -> ViewNode:
    return ViewNode(
        id=str(uuid.uuid4()), label=label, is_task=False, flan_file=ff
    )


def _plain(lines) -> list[str]:
    return [line.plain for line in lines]


# ---------------------------------------------------------------------------
# compute_depths
# ---------------------------------------------------------------------------


def test_depths_no_dependencies() -> None:
    a = _task("A")
    depths = compute_depths({a.id: a})
    assert depths == {a.id: 0}


def test_depths_chain() -> None:
    a = _task("A")
    b = _task("B", [a.id])
    c = _task("C", [b.id])
    depths = compute_depths({t.id: t for t in (a, b, c)})
    assert depths[a.id] == 0
    assert depths[b.id] == 1
    assert depths[c.id] == 2


def test_depths_diamond() -> None:
    a = _task("A")
    b = _task("B", [a.id])
    c = _task("C", [a.id])
    d = _task("D", [b.id, c.id])
    depths = compute_depths({t.id: t for t in (a, b, c, d)})
    assert depths[d.id] == 2
    assert depths[b.id] == 1
    assert depths[c.id] == 1


def test_depths_uses_deepest_dependency() -> None:
    a = _task("A")
    b = _task("B", [a.id])
    c = _task("C", [b.id])
    # T depends on a shallow task and a deep one: depth follows the deep one.
    t = _task("T", [a.id, c.id])
    depths = compute_depths({x.id: x for x in (a, b, c, t)})
    assert depths[t.id] == 3


def test_depths_ignores_unknown_dependency_ids() -> None:
    a = _task("A", ["nonexistent-id"])
    depths = compute_depths({a.id: a})
    assert depths == {a.id: 0}


def test_depths_cycle_terminates_defensively() -> None:
    a = _task("A")
    b = _task("B", [a.id])
    a.depends_on.append(b.id)
    depths = compute_depths({a.id: a, b.id: b})
    assert set(depths) == {a.id, b.id}
    assert all(isinstance(d, int) and d >= 0 for d in depths.values())


# ---------------------------------------------------------------------------
# build_graph_lines
# ---------------------------------------------------------------------------


def test_chain_renders_blocks_and_connectors(tmp_path: Path) -> None:
    a = _task("A")
    b = _task("B", [a.id])
    c = _task("C", [b.id])
    ff = _file([a, b, c], tmp_path / "flan.toml")
    rows = [_task_view(t, ff) for t in (a, b, c)]

    lines = _plain(build_graph_lines(rows))

    # A (depth 0) feeds B (depth 1), which feeds C (depth 2). Each
    # connector leaves its dependency's row horizontally and drops down
    # the dependent's column.
    assert lines == [
        f"{BLOCK}──┐",
        f"{' ' * COLUMN_WIDTH}{BLOCK}──┐",
        f"{' ' * COLUMN_WIDTH * 2}{BLOCK}",
    ]


def test_dependency_below_dependent_routes_upward(tmp_path: Path) -> None:
    a = _task("A")
    b = _task("B", [a.id])
    c = _task("C", [b.id])
    ff = _file([a, b, c], tmp_path / "flan.toml")
    # Tree order is the reverse of the dependency chain.
    rows = [_task_view(t, ff) for t in (c, b, a)]

    lines = _plain(build_graph_lines(rows))

    # Each connector runs right along its dependency's row and turns up
    # at the dependent's column (┘), reaching the block above.
    assert lines == [
        f"{' ' * COLUMN_WIDTH * 2}{BLOCK}",
        f"{' ' * COLUMN_WIDTH}{BLOCK}──┘",
        f"{BLOCK}──┘",
    ]


def test_connector_crosses_intermediate_rows(tmp_path: Path) -> None:
    a = _task("A")
    b = _task("B", [a.id])
    ff = _file([a, b], tmp_path / "flan.toml")
    rows = [_task_view(a, ff), _folder_view(ff), _task_view(b, ff)]

    lines = _plain(build_graph_lines(rows))

    # The folder row stays blank except for the vertical connector
    # passing through the dependent's column.
    assert lines == [
        f"{BLOCK}──┐",
        f"{' ' * COLUMN_WIDTH}│",
        f"{' ' * COLUMN_WIDTH}{BLOCK}",
    ]


def test_converging_edges_form_junction(tmp_path: Path) -> None:
    a = _task("A")
    b = _task("B")
    t = _task("T", [a.id, b.id])
    ff = _file([a, b, t], tmp_path / "flan.toml")
    rows = [_task_view(x, ff) for x in (a, b, t)]

    lines = _plain(build_graph_lines(rows))

    # B's horizontal connector meets A's vertical drop at T's column.
    assert lines == [
        f"{BLOCK}──┐",
        f"{BLOCK}──┤",
        f"{' ' * COLUMN_WIDTH}{BLOCK}",
    ]


def test_hidden_dependency_marks_stub_left_of_block(tmp_path: Path) -> None:
    a = _task("A")
    t = _task("T", [a.id])
    ff = _file([a, t], tmp_path / "flan.toml")
    # Only the dependent is visible; its dependency is collapsed away.
    lines = _plain(build_graph_lines([_task_view(t, ff)]))

    assert lines == [f"{' ' * (COLUMN_WIDTH - 1)}{STUB}{BLOCK}"]


def test_hidden_dependent_marks_stub_right_of_block(tmp_path: Path) -> None:
    a = _task("A")
    b = _task("B", [a.id])
    ff = _file([a, b], tmp_path / "flan.toml")
    # Only the prerequisite is visible; its dependent is collapsed away.
    lines = _plain(build_graph_lines([_task_view(a, ff)]))

    assert lines == [f"{BLOCK}{STUB}"]


def test_folder_rows_are_blank_and_hint_when_no_tasks(tmp_path: Path) -> None:
    ff = _file([], tmp_path / "flan.toml")
    rows = [_folder_view(ff, "one"), _folder_view(ff, "two")]

    lines = build_graph_lines(rows)

    assert lines[0].plain == "No tasks in view"
    assert lines[1].plain == ""


def test_empty_rows_produce_no_lines() -> None:
    assert build_graph_lines([]) == []


def test_block_style_reflects_task_status(tmp_path: Path) -> None:
    new = _task("New")
    implemented = _task("Implemented", status=TaskStatus.IMPLEMENTED)
    deferred = _task("Deferred", begin_date=date.today() + timedelta(days=1))
    complete = _task("Complete", status=TaskStatus.COMPLETE)
    ff = _file([new, implemented, deferred, complete], tmp_path / "flan.toml")
    rows = [_task_view(t, ff) for t in (new, implemented, deferred, complete)]

    lines = build_graph_lines(rows)

    assert lines[0].spans == []  # new tasks: unstyled block
    assert lines[1].spans[0].style == "green"
    assert lines[2].spans[0].style == "yellow"
    assert lines[3].plain == ""  # completed tasks don't render



def test_depths_ignore_completed_dependencies() -> None:
    a = _task("A", status=TaskStatus.COMPLETE)
    b = _task("B", [a.id])
    depths = compute_depths({a.id: a, b.id: b})
    assert depths == {b.id: 0}  # A excluded; B's dependency is satisfied


def test_depths_stay_blocked_through_completed_task() -> None:
    a = _task("A")
    b = _task("B", [a.id], status=TaskStatus.COMPLETE)
    c = _task("C", [b.id])
    depths = compute_depths({t.id: t for t in (a, b, c)})
    # B is complete and excluded, but blocking passes through it: C
    # stays blocked behind the incomplete A.
    assert depths == {a.id: 0, c.id: 1}


def test_effective_dependencies_walk_through_completed() -> None:
    a = _task("A")
    b = _task("B", [a.id], status=TaskStatus.COMPLETE)
    c = _task("C", [b.id])
    eff = effective_dependencies({t.id: t for t in (a, b, c)})
    assert eff[a.id] == frozenset()
    assert eff[c.id] == frozenset({a.id})
    assert b.id not in eff  # completed tasks are excluded


def test_effective_dependencies_cycle_through_completed_terminates() -> None:
    a = _task("A", status=TaskStatus.COMPLETE)
    b = _task("B", [a.id], status=TaskStatus.COMPLETE)
    a.depends_on.append(b.id)
    c = _task("C", [a.id])
    eff = effective_dependencies({t.id: t for t in (a, b, c)})
    assert eff[c.id] == frozenset()


def test_completed_tasks_do_not_render(tmp_path: Path) -> None:
    a = _task("A", status=TaskStatus.COMPLETE)
    b = _task("B")
    ff = _file([a, b], tmp_path / "flan.toml")
    rows = [_task_view(t, ff) for t in (a, b)]

    lines = _plain(build_graph_lines(rows))

    assert lines == ["", f"{BLOCK}"]


def test_completed_dependency_renders_as_satisfied(tmp_path: Path) -> None:
    a = _task("A", status=TaskStatus.COMPLETE)
    b = _task("B", [a.id])
    c = _task("C", [b.id])
    ff = _file([a, b, c], tmp_path / "flan.toml")
    rows = [_task_view(t, ff) for t in (a, b, c)]

    lines = _plain(build_graph_lines(rows))

    # A renders blank; B sits in the first column (its dep is satisfied)
    # and still connects to C, which depends on the incomplete B.
    assert lines == ["", f"{BLOCK}──┐", f"{' ' * COLUMN_WIDTH}{BLOCK}"]


def test_mixed_dependencies_only_count_incomplete(tmp_path: Path) -> None:
    a = _task("A", status=TaskStatus.COMPLETE)
    b = _task("B")
    t = _task("T", [a.id, b.id])
    ff = _file([a, b, t], tmp_path / "flan.toml")
    rows = [_task_view(x, ff) for x in (a, b, t)]

    lines = _plain(build_graph_lines(rows))

    # A renders blank; T sits one column right of B — its only
    # incomplete dependency — with a connector from B alone.
    assert lines == ["", f"{BLOCK}──┐", f"{' ' * COLUMN_WIDTH}{BLOCK}"]


def test_no_stub_for_completed_dependency(tmp_path: Path) -> None:
    a = _task("A", status=TaskStatus.COMPLETE)
    b = _task("B", [a.id])
    ff = _file([a, b], tmp_path / "flan.toml")
    # Only B is visible; its completed dependency marks nothing.
    lines = _plain(build_graph_lines([_task_view(b, ff)]))

    assert lines == [f"{BLOCK}"]


def test_no_stub_for_completed_dependent(tmp_path: Path) -> None:
    a = _task("A")
    b = _task("B", [a.id], status=TaskStatus.COMPLETE)
    ff = _file([a, b], tmp_path / "flan.toml")
    # Only A is visible; its completed dependent marks nothing.
    lines = _plain(build_graph_lines([_task_view(a, ff)]))

    assert lines == [f"{BLOCK}"]


def test_hint_when_all_visible_tasks_are_complete(tmp_path: Path) -> None:
    a = _task("A", status=TaskStatus.COMPLETE)
    ff = _file([a], tmp_path / "flan.toml")

    lines = build_graph_lines([_task_view(a, ff)])

    assert [line.plain for line in lines] == ["All tasks in view are complete"]



def test_transitive_blocking_renders_connector_through_completed_row(
    tmp_path: Path,
) -> None:
    a = _task("A")
    b = _task("B", [a.id], status=TaskStatus.COMPLETE)
    c = _task("C", [b.id])
    ff = _file([a, b, c], tmp_path / "flan.toml")
    rows = [_task_view(t, ff) for t in (a, b, c)]

    lines = _plain(build_graph_lines(rows))

    # C stays blocked behind A; the connector passes through B's blank row.
    assert lines == [
        f"{BLOCK}──┐",
        f"{' ' * COLUMN_WIDTH}│",
        f"{' ' * COLUMN_WIDTH}{BLOCK}",
    ]


def test_transitive_and_direct_blockers_merge(tmp_path: Path) -> None:
    a = _task("A")
    b = _task("B", [a.id], status=TaskStatus.COMPLETE)
    c = _task("C")
    t = _task("T", [b.id, c.id])
    ff = _file([a, b, c, t], tmp_path / "flan.toml")
    rows = [_task_view(x, ff) for x in (a, b, c, t)]

    lines = _plain(build_graph_lines(rows))

    # T is blocked by A (through completed B) and directly by C; both
    # connectors converge on T's column.
    assert lines == [
        f"{BLOCK}──┐",
        f"{' ' * COLUMN_WIDTH}│",
        f"{BLOCK}──┤",
        f"{' ' * COLUMN_WIDTH}{BLOCK}",
    ]


def test_stub_for_transitive_blocker_not_visible(tmp_path: Path) -> None:
    a = _task("A")
    b = _task("B", [a.id], status=TaskStatus.COMPLETE)
    c = _task("C", [b.id])
    ff = _file([a, b, c], tmp_path / "flan.toml")
    # Only C is visible; its transitive blocker A marks a stub.
    lines = _plain(build_graph_lines([_task_view(c, ff)]))

    assert lines == [f"{' ' * (COLUMN_WIDTH - 1)}{STUB}{BLOCK}"]


def test_stub_for_transitive_dependent_not_visible(tmp_path: Path) -> None:
    a = _task("A")
    b = _task("B", [a.id], status=TaskStatus.COMPLETE)
    c = _task("C", [b.id])
    ff = _file([a, b, c], tmp_path / "flan.toml")
    # Only A is visible; C is transitively blocked by it and not visible.
    lines = _plain(build_graph_lines([_task_view(a, ff)]))

    assert lines == [f"{BLOCK}{STUB}"]


# ---------------------------------------------------------------------------
# App integration (headless)
# ---------------------------------------------------------------------------


def _root(label: str = "root") -> Node:
    return Node(id=str(uuid.uuid4()), kind=NodeKind.ROOT, label=label)


def _virtual(label: str, parent_id: str) -> Node:
    return Node(
        id=str(uuid.uuid4()), kind=NodeKind.VIRTUAL, label=label, parent=parent_id
    )


def _app_task(
    label: str, node_id: str, depends_on: list[str] | None = None, **kwargs
) -> Task:
    return Task(
        id=str(uuid.uuid4()),
        node=node_id,
        label=label,
        depends_on=depends_on or [],
        **kwargs,
    )


def _write_app_flan(path: Path, nodes: list[Node], tasks: list[Task]) -> FlanFile:
    path.parent.mkdir(parents=True, exist_ok=True)
    ff = FlanFile(path=path)
    for node in nodes:
        ff.nodes[node.id] = node
    for task in tasks:
        ff.tasks[task.id] = task
    save(ff)
    return ff


async def _settle(pilot) -> None:
    for _ in range(3):
        await pilot.pause(0.001)


def _find_node(tree: Tree, task_id: str) -> TreeNode[ViewNode]:
    stack = [tree.root]
    while stack:
        node = stack.pop()
        if node.data is not None and node.data.id == task_id:
            return node
        stack.extend(node.children)
    raise AssertionError(f"No tree node for {task_id}")


def _graph_plains(app: FlanApp) -> list[str]:
    return [line.plain for line in app.query_one("#graph", GraphPane)._lines]


async def test_graph_panel_renders_lines_aligned_with_tree_rows(
    tmp_path: Path,
) -> None:
    root = _root("parent")
    a = _app_task("A", root.id)
    b = _app_task("B", root.id, depends_on=[a.id])
    _write_app_flan(tmp_path / "flan.toml", [root], [a, b])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await _settle(pilot)
        graph = app.query_one("#graph", GraphPane)
        assert graph.display
        # Rows: root folder (blank), A (depth 0, connector to B), B (depth 1).
        assert _graph_plains(app) == [
            "",
            f"{BLOCK}──┐",
            f"{' ' * COLUMN_WIDTH}{BLOCK}",
        ]


async def test_graph_panel_hidden_in_narrow_terminal(tmp_path: Path) -> None:
    root = _root("parent")
    a = _app_task("A", root.id)
    _write_app_flan(tmp_path / "flan.toml", [root], [a])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(80, 24)) as pilot:
        await _settle(pilot)
        main = app.query_one("#main", MainContainer)
        assert main.has_class("narrow")
        assert not app.query_one("#graph", GraphPane).display


async def test_graph_toggle_key(tmp_path: Path) -> None:
    root = _root("parent")
    a = _app_task("A", root.id)
    _write_app_flan(tmp_path / "flan.toml", [root], [a])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await _settle(pilot)
        graph = app.query_one("#graph", GraphPane)
        main = app.query_one("#main", MainContainer)
        assert graph.display

        await pilot.press("n")
        await _settle(pilot)
        assert main.has_class("no-graph")
        assert not graph.display

        await pilot.press("n")
        await _settle(pilot)
        assert not main.has_class("no-graph")
        assert graph.display


async def test_graph_scroll_stays_aligned_with_tree(tmp_path: Path) -> None:
    root = _root("parent")
    tasks = [_app_task(f"Task {i}", root.id) for i in range(30)]
    _write_app_flan(tmp_path / "flan.toml", [root], tasks)

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 15)) as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        graph = app.query_one("#graph", GraphPane)
        tree.scroll_to(y=3, animate=False)
        await _settle(pilot)

        top = tree.scroll_offset.y
        assert top > 0
        assert graph._top == top
        height = graph.content_size.height
        assert graph._window == graph._lines[top : top + height]


async def test_graph_cursor_row_tracks_tree_cursor(tmp_path: Path) -> None:
    root = _root("parent")
    a = _app_task("A", root.id)
    b = _app_task("B", root.id, depends_on=[a.id])
    _write_app_flan(tmp_path / "flan.toml", [root], [a, b])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        graph = app.query_one("#graph", GraphPane)

        tree.move_cursor(_find_node(tree, b.id))
        await _settle(pilot)

        # Rows: root (0), A (1), B (2).
        assert graph._cursor_row == 2
        assert graph._cursor_window_row == 2


async def test_graph_click_selects_aligned_task(tmp_path: Path) -> None:
    root = _root("parent")
    a = _app_task("A", root.id)
    b = _app_task("B", root.id, depends_on=[a.id])
    _write_app_flan(tmp_path / "flan.toml", [root], [a, b])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        graph = app.query_one("#graph", GraphPane)
        target = _find_node(tree, b.id)

        clicked = await pilot.click(GraphPane, offset=(2, 2))
        await _settle(pilot)

        assert clicked
        assert tree.cursor_node is target
        assert graph._cursor_row == 2


async def test_graph_click_selects_blank_folder_row_without_toggling(
    tmp_path: Path,
) -> None:
    root = _root("parent")
    folder = _virtual("Group", root.id)
    inside = _app_task("Inside", folder.id)
    outside = _app_task("Outside", root.id)
    _write_app_flan(tmp_path / "flan.toml", [root, folder], [inside, outside])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        folder_node = _find_node(tree, folder.id)
        assert not folder_node.is_expanded

        clicked = await pilot.click(GraphPane, offset=(2, 1))
        await _settle(pilot)

        assert clicked
        assert tree.cursor_node is folder_node
        assert not folder_node.is_expanded


async def test_graph_click_selects_completed_task_on_blank_row(
    tmp_path: Path,
) -> None:
    root = _root("parent")
    complete = _app_task("Done", root.id, status=TaskStatus.COMPLETE)
    _write_app_flan(tmp_path / "flan.toml", [root], [complete])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        target = _find_node(tree, complete.id)
        assert app.query_one("#graph", GraphPane)._lines[1].plain == ""

        clicked = await pilot.click(GraphPane, offset=(2, 1))
        await _settle(pilot)

        assert clicked
        assert tree.cursor_node is target


async def test_graph_click_uses_scrolled_row_offset(tmp_path: Path) -> None:
    root = _root("parent")
    tasks = [_app_task(f"Task {i}", root.id) for i in range(30)]
    _write_app_flan(tmp_path / "flan.toml", [root], tasks)

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 15)) as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        graph = app.query_one("#graph", GraphPane)
        tree.scroll_to(y=3, animate=False)
        await _settle(pilot)

        click_y = 1
        absolute_row = tree.scroll_offset.y + click_y
        expected = tasks[absolute_row - 1]  # Row 0 is the root folder.
        assert graph._top == tree.scroll_offset.y

        clicked = await pilot.click(GraphPane, offset=(2, click_y))
        await _settle(pilot)

        assert clicked
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == expected.id


async def test_graph_updates_on_folder_expand_collapse(tmp_path: Path) -> None:
    root = _root("parent")
    folder = _virtual("Group", root.id)
    inside = _app_task("Inside", folder.id)
    outside = _app_task("Outside", root.id)
    _write_app_flan(tmp_path / "flan.toml", [root, folder], [inside, outside])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        folder_node = _find_node(tree, folder.id)

        folder_node.expand()
        await _settle(pilot)
        # Rows: root, Group, Inside, Outside — folders sort before tasks.
        assert _graph_plains(app) == ["", "", f"{BLOCK}", f"{BLOCK}"]

        folder_node.collapse()
        await _settle(pilot)
        assert _graph_plains(app) == ["", "", f"{BLOCK}"]


async def test_graph_wheel_request_scrolls_tree(tmp_path: Path) -> None:
    root = _root("parent")
    tasks = [_app_task(f"Task {i}", root.id) for i in range(30)]
    _write_app_flan(tmp_path / "flan.toml", [root], tasks)

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 15)) as pilot:
        await _settle(pilot)
        tree = app.query_one("#tree", Tree)
        graph = app.query_one("#graph", GraphPane)
        assert tree.scroll_offset.y == 0

        graph.post_message(GraphPane.ScrollRequest(1))
        await _settle(pilot)

        assert tree.scroll_offset.y > 0
        assert graph._top == tree.scroll_offset.y


async def test_graph_transitive_blocking_end_to_end(tmp_path: Path) -> None:
    root = _root("parent")
    a = _app_task("A", root.id)
    b = _app_task("B", root.id, depends_on=[a.id], status=TaskStatus.COMPLETE)
    c = _app_task("C", root.id, depends_on=[b.id])
    _write_app_flan(tmp_path / "flan.toml", [root], [a, b, c])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await _settle(pilot)
        # Tree sorts completed tasks last: rows are root, A, C, B.
        # C stays blocked behind A with a connector; B renders blank.
        assert _graph_plains(app) == [
            "",
            f"{BLOCK}──┐",
            f"{' ' * COLUMN_WIDTH}{BLOCK}",
            "",
        ]
