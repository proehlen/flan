"""Tests for the read-through view model — hierarchy, references, states."""

import uuid
from datetime import date
from pathlib import Path

import pytest

from flan.model import (
    FlanFile,
    Node,
    NodeKind,
    NodeState,
    Source,
    Task,
    TaskStatus,
    ValidationError,
    load,
    save,
)
from flan.operations import add_task
from flan.view import COMPLETED_TASK_LIMIT, SHOW_MORE_MARKER, build_view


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


def _labels(view) -> list[str]:
    """Collect labels depth-first."""
    result = [view.label]
    for child in view.children:
        result.extend(_labels(child))
    return result


# ---------------------------------------------------------------------------
# Hierarchy
# ---------------------------------------------------------------------------


def test_build_view_renders_hierarchy_with_tasks(tmp_path: Path) -> None:
    root = _root("my-project")
    someday = _virtual("Someday", root.id)
    website = _real("Website", root.id, "website")
    root_task = _task("Root task", root.id)
    someday_task = _task("Someday task", someday.id)
    website_task = _task("Website task", website.id)
    _write_flan(
        tmp_path / "flan.toml",
        [root, someday, website],
        [root_task, someday_task, website_task],
    )

    view = build_view(load(tmp_path / "flan.toml"))

    assert view.label == "my-project"
    assert not view.is_task
    assert view.node is not None and view.node.kind == NodeKind.ROOT
    # Child folders first, then tasks.
    assert [c.label for c in view.children] == ["Someday", "Website", "Root task"]
    someday_view, website_view, root_task_view = view.children
    assert [c.label for c in someday_view.children] == ["Someday task"]
    assert someday_view.children[0].is_task
    assert [c.label for c in website_view.children] == ["Website task"]
    assert root_task_view.is_task
    assert root_task_view.task is not None
    assert root_task_view.task.id == root_task.id
    assert root_task_view.short_id == root_task.id[:8]


def test_build_view_empty_file_has_only_root(tmp_path: Path) -> None:
    root = _root("lonely")
    _write_flan(tmp_path / "flan.toml", [root])

    view = build_view(load(tmp_path / "flan.toml"))

    assert view.label == "lonely"
    assert view.children == []


# ---------------------------------------------------------------------------
# Reference read-through
# ---------------------------------------------------------------------------


def test_reference_subtree_renders_read_through(tmp_path: Path) -> None:
    root = _root("parent")
    ref = _reference("stale-label", root.id, "child")
    _write_flan(tmp_path / "flan.toml", [root, ref])

    child_root = _root("Child Root")
    child_task = _task("Child task", child_root.id)
    child_folder = _virtual("Child folder", child_root.id)
    _write_flan(
        tmp_path / "child" / "flan.toml",
        [child_root, child_folder],
        [child_task],
    )

    view = build_view(load(tmp_path / "flan.toml"))

    assert len(view.children) == 1
    ref_view = view.children[0]
    # File boundary marker flag, label from the child file's root.
    assert ref_view.boundary is True
    assert ref_view.label == "Child Root"
    assert ref_view.state == NodeState.OK
    # Children come from the child file.
    assert [c.label for c in ref_view.children] == ["Child folder", "Child task"]
    assert ref_view.flan_file.path == (tmp_path / "child" / "flan.toml").resolve()


def test_nested_reference_resolves_relative_to_child_file(tmp_path: Path) -> None:
    root = _root("parent")
    ref = _reference("ref", root.id, "child")
    _write_flan(tmp_path / "flan.toml", [root, ref])

    child_root = _root("child")
    grand_ref = _reference("grand", child_root.id, "grand")
    _write_flan(tmp_path / "child" / "flan.toml", [child_root, grand_ref])

    grand_root = _root("grand")
    grand_task = _task("Grand task", grand_root.id)
    _write_flan(tmp_path / "child" / "grand" / "flan.toml", [grand_root], [grand_task])

    view = build_view(load(tmp_path / "flan.toml"))

    ref_view = view.children[0]
    assert ref_view.label == "child"
    grand_view = ref_view.children[0]
    assert grand_view.boundary is True
    assert grand_view.label == "grand"
    assert [c.label for c in grand_view.children] == ["Grand task"]


def test_missing_reference_renders_missing_state(tmp_path: Path) -> None:
    root = _root("parent")
    ref = _reference("gone", root.id, "nonexistent")
    _write_flan(tmp_path / "flan.toml", [root, ref])

    view = build_view(load(tmp_path / "flan.toml"))

    ref_view = view.children[0]
    assert ref_view.boundary is True
    assert ref_view.state == NodeState.MISSING
    # Label falls back to the path when the child file is missing.
    assert ref_view.label == "nonexistent"
    assert ref_view.children == []


def test_reference_cycle_across_files_raises(tmp_path: Path) -> None:
    root_a = _root("a")
    ref_b = _reference("b", root_a.id, "sub")
    _write_flan(tmp_path / "flan.toml", [root_a, ref_b])

    root_b = _root("b")
    # Points back at the parent file's directory -> cycle.
    ref_a = _reference("a", root_b.id, "..")
    _write_flan(tmp_path / "sub" / "flan.toml", [root_b, ref_a])

    with pytest.raises(ValidationError, match="Reference cycle"):
        build_view(load(tmp_path / "flan.toml"))


# ---------------------------------------------------------------------------
# Conflict state
# ---------------------------------------------------------------------------


def test_conflict_node_keeps_inline_content_and_state(tmp_path: Path) -> None:
    root = _root("parent")
    real = _real("Website", root.id, "website")
    inline_task = _task("Inline task", real.id)
    _write_flan(tmp_path / "flan.toml", [root, real], [inline_task])

    # A child flan file appears externally -> conflict with inline content.
    child_root = _root("website")
    _write_flan(tmp_path / "website" / "flan.toml", [child_root])

    view = build_view(load(tmp_path / "flan.toml"))

    real_view = view.children[0]
    assert real_view.state == NodeState.CONFLICT
    assert not real_view.boundary
    # Inline content is still rendered.
    assert [c.label for c in real_view.children] == ["Inline task"]


def test_task_detail_fields_carried_into_view(tmp_path: Path) -> None:
    root = _root("parent")
    dep = _task("Dependency task", root.id)
    task = _task(
        "Main task",
        root.id,
        description="Long description",
        target_date=date(2025, 6, 1),
        depends_on=[dep.id],
    )
    _write_flan(tmp_path / "flan.toml", [root], [dep, task])

    view = build_view(load(tmp_path / "flan.toml"))

    task_view = next(c for c in view.children if c.label == "Main task")
    assert task_view.task is not None
    assert task_view.task.description == "Long description"
    assert task_view.task.target_date == date(2025, 6, 1)
    assert task_view.task.depends_on == [dep.id]
    # The view keeps a reference to the source file for dependency lookup.
    assert task_view.flan_file.tasks[dep.id].label == "Dependency task"


# ---------------------------------------------------------------------------
# Completed task sorting and visibility
# ---------------------------------------------------------------------------


def test_implemented_tasks_sort_first_completed_last(tmp_path: Path) -> None:
    root = _root("parent")
    task_new = _task("New task", root.id, status=TaskStatus.NEW)
    task_done = _task("Done task", root.id, status=TaskStatus.COMPLETE)
    task_impl = _task("Implemented task", root.id, status=TaskStatus.IMPLEMENTED)
    task_done2 = _task("Done task 2", root.id, status=TaskStatus.COMPLETE)
    task_impl2 = _task("Implemented task 2", root.id, status=TaskStatus.IMPLEMENTED)
    task_new2 = _task("New task 2", root.id, status=TaskStatus.NEW)
    _write_flan(
        tmp_path / "flan.toml",
        [root],
        [task_done, task_new, task_done2, task_impl, task_impl2, task_new2],
    )

    view = build_view(load(tmp_path / "flan.toml"))

    labels = [c.label for c in view.children]
    # Implemented tasks first (in file order), then new tasks (file order),
    # then completed.
    assert labels == [
        "Implemented task",
        "Implemented task 2",
        "New task",
        "New task 2",
        "Done task",
        "Done task 2",
    ]


def test_new_tasks_preserve_file_order(tmp_path: Path) -> None:
    """New tasks render in file order, not sorted by label."""
    root = _root("parent")
    task_zebra = _task("Zebra", root.id, status=TaskStatus.NEW)
    task_apple = _task("apple", root.id, status=TaskStatus.NEW)
    task_banana = _task("Banana", root.id, status=TaskStatus.NEW)
    task_cherry = _task("cherry", root.id, status=TaskStatus.NEW)
    # Written in non-alphabetical order to prove file order is kept.
    _write_flan(
        tmp_path / "flan.toml",
        [root],
        [task_zebra, task_apple, task_banana, task_cherry],
    )

    view = build_view(load(tmp_path / "flan.toml"))

    labels = [c.label for c in view.children]
    assert labels == ["Zebra", "apple", "Banana", "cherry"]


def test_new_task_added_appends_at_end_of_group(tmp_path: Path) -> None:
    """A task added to a folder lands at the end of its new-task group."""
    root = _root("parent")
    first = _task("First", root.id, status=TaskStatus.NEW)
    second = _task("Second", root.id, status=TaskStatus.NEW)
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root], [first, second])

    flan_file = load(flan_path)
    added = add_task(flan_file, root.id, "Added later")
    save(flan_file)

    view = build_view(load(flan_path))

    labels = [c.label for c in view.children]
    assert labels == ["First", "Second", "Added later"]
    assert view.children[-1].id == added.id


def test_task_order_stable_across_save_and_reload(tmp_path: Path) -> None:
    """Closing and reopening a flan file shows the identical task order."""
    root = _root("parent")
    tasks = [
        _task("Zebra", root.id, status=TaskStatus.NEW),
        _task("Implemented", root.id, status=TaskStatus.IMPLEMENTED),
        _task("apple", root.id, status=TaskStatus.NEW),
        _task("Done", root.id, status=TaskStatus.COMPLETE),
        _task("Banana", root.id, status=TaskStatus.NEW),
    ]
    flan_path = tmp_path / "flan.toml"
    _write_flan(flan_path, [root], tasks)

    labels_before = [c.label for c in build_view(load(flan_path)).children]

    # Simulate closing and reopening: save the loaded file, reload from disk.
    flan_file = load(flan_path)
    save(flan_file)
    labels_after = [c.label for c in build_view(load(flan_path)).children]

    assert labels_after == labels_before


def test_completed_tasks_limited_to_five_by_default(tmp_path: Path) -> None:
    root = _root("parent")
    tasks = [
        _task(f"Done {i}", root.id, status=TaskStatus.COMPLETE)
        for i in range(8)
    ]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    view = build_view(load(tmp_path / "flan.toml"))

    # Tasks without status_changed_at all sort equally (to the bottom),
    # preserving file order. First 5 shown + a show-more node.
    task_labels = [c.label for c in view.children if not c.is_show_more]
    assert len(task_labels) == COMPLETED_TASK_LIMIT
    assert task_labels == [f"Done {i}" for i in range(0, 5)]

    show_more = [c for c in view.children if c.is_show_more]
    assert len(show_more) == 1
    assert show_more[0].hidden_count == 3
    assert SHOW_MORE_MARKER in show_more[0].label
    assert "3 more" in show_more[0].label


def test_completed_tasks_sorted_by_status_changed_at_descending(tmp_path: Path) -> None:
    """Most recently completed tasks appear first."""
    from datetime import datetime, timezone

    root = _root("parent")
    t1 = datetime(2025, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2025, 1, 3, 10, 0, 0, tzinfo=timezone.utc)
    t3 = datetime(2025, 1, 2, 10, 0, 0, tzinfo=timezone.utc)

    task_old = _task("Oldest", root.id, status=TaskStatus.COMPLETE, status_changed_at=t1)
    task_newest = _task("Newest", root.id, status=TaskStatus.COMPLETE, status_changed_at=t2)
    task_middle = _task("Middle", root.id, status=TaskStatus.COMPLETE, status_changed_at=t3)
    # Written in non-sorted order to prove sorting happens.
    _write_flan(tmp_path / "flan.toml", [root], [task_old, task_newest, task_middle])

    view = build_view(load(tmp_path / "flan.toml"))

    labels = [c.label for c in view.children]
    assert labels == ["Newest", "Middle", "Oldest"]


def test_completed_tasks_without_timestamp_sort_to_bottom(tmp_path: Path) -> None:
    """Tasks with no status_changed_at appear after timestamped ones."""
    from datetime import datetime, timezone

    root = _root("parent")
    t1 = datetime(2025, 1, 1, 10, 0, 0, tzinfo=timezone.utc)

    task_no_ts = _task("No timestamp", root.id, status=TaskStatus.COMPLETE)
    task_with_ts = _task("Has timestamp", root.id, status=TaskStatus.COMPLETE, status_changed_at=t1)
    _write_flan(tmp_path / "flan.toml", [root], [task_no_ts, task_with_ts])

    view = build_view(load(tmp_path / "flan.toml"))

    labels = [c.label for c in view.children]
    assert labels == ["Has timestamp", "No timestamp"]


def test_completed_tasks_sorting_with_limit(tmp_path: Path) -> None:
    """When sorted by timestamp, the first 5 (most recent) are shown."""
    from datetime import datetime, timedelta, timezone

    root = _root("parent")
    base = datetime(2025, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    tasks = [
        _task(
            f"Done {i}",
            root.id,
            status=TaskStatus.COMPLETE,
            status_changed_at=base + timedelta(hours=i),
        )
        for i in range(8)
    ]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    view = build_view(load(tmp_path / "flan.toml"))

    # Most recent first: Done 7, Done 6, ..., Done 3 shown; Done 0-2 hidden.
    task_labels = [c.label for c in view.children if not c.is_show_more]
    assert task_labels == [f"Done {i}" for i in range(7, 2, -1)]

    show_more = [c for c in view.children if c.is_show_more]
    assert len(show_more) == 1
    assert show_more[0].hidden_count == 3


def test_show_all_completed_shows_everything(tmp_path: Path) -> None:
    root = _root("parent")
    tasks = [
        _task(f"Done {i}", root.id, status=TaskStatus.COMPLETE)
        for i in range(8)
    ]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    view = build_view(load(tmp_path / "flan.toml"), show_all_completed=True)

    # All 8 completed tasks shown, no show-more node.
    assert len(view.children) == 8
    assert not any(c.is_show_more for c in view.children)


def test_hide_completed_hides_all_completed(tmp_path: Path) -> None:
    root = _root("parent")
    task_new = _task("New task", root.id, status=TaskStatus.NEW)
    tasks_done = [
        _task(f"Done {i}", root.id, status=TaskStatus.COMPLETE)
        for i in range(3)
    ]
    _write_flan(tmp_path / "flan.toml", [root], [task_new] + tasks_done)

    view = build_view(load(tmp_path / "flan.toml"), hide_completed=True)

    # Only the new task shown, no completed tasks, no show-more node.
    assert len(view.children) == 1
    assert view.children[0].label == "New task"


def test_expanded_completed_shows_all_for_specific_folder(tmp_path: Path) -> None:
    root = _root("parent")
    folder_a = _virtual("Folder A", root.id)
    folder_b = _virtual("Folder B", root.id)
    tasks_a = [
        _task(f"A-Done {i}", folder_a.id, status=TaskStatus.COMPLETE)
        for i in range(8)
    ]
    tasks_b = [
        _task(f"B-Done {i}", folder_b.id, status=TaskStatus.COMPLETE)
        for i in range(8)
    ]
    _write_flan(
        tmp_path / "flan.toml",
        [root, folder_a, folder_b],
        tasks_a + tasks_b,
    )

    # Only expand folder A.
    view = build_view(
        load(tmp_path / "flan.toml"),
        expanded_completed={folder_a.id},
    )

    folder_a_view = next(c for c in view.children if c.label == "Folder A")
    folder_b_view = next(c for c in view.children if c.label == "Folder B")

    # Folder A: all 8 shown, no show-more.
    a_tasks = [c for c in folder_a_view.children if not c.is_show_more]
    assert len(a_tasks) == 8
    assert not any(c.is_show_more for c in folder_a_view.children)

    # Folder B: only 5 shown + show-more.
    b_tasks = [c for c in folder_b_view.children if not c.is_show_more]
    assert len(b_tasks) == COMPLETED_TASK_LIMIT
    assert any(c.is_show_more for c in folder_b_view.children)


def test_exactly_five_completed_no_show_more(tmp_path: Path) -> None:
    root = _root("parent")
    tasks = [
        _task(f"Done {i}", root.id, status=TaskStatus.COMPLETE)
        for i in range(5)
    ]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    view = build_view(load(tmp_path / "flan.toml"))

    # Exactly 5: all shown, no show-more node needed.
    assert len(view.children) == 5
    assert not any(c.is_show_more for c in view.children)


def test_show_more_node_has_correct_parent(tmp_path: Path) -> None:
    root = _root("parent")
    folder = _virtual("Folder", root.id)
    tasks = [
        _task(f"Done {i}", folder.id, status=TaskStatus.COMPLETE)
        for i in range(7)
    ]
    _write_flan(tmp_path / "flan.toml", [root, folder], tasks)

    view = build_view(load(tmp_path / "flan.toml"))

    folder_view = view.children[0]
    show_more = next(c for c in folder_view.children if c.is_show_more)
    assert show_more.parent is folder_view
    assert show_more.hidden_count == 2


# ---------------------------------------------------------------------------
# Open task counts (non-completed tasks aggregated per folder subtree)
# ---------------------------------------------------------------------------


def test_open_count_counts_non_completed_tasks(tmp_path: Path) -> None:
    root = _root("parent")
    new_task = _task("New", root.id, status=TaskStatus.NEW)
    impl_task = _task("Implemented", root.id, status=TaskStatus.IMPLEMENTED)
    done_task = _task("Done", root.id, status=TaskStatus.COMPLETE)
    _write_flan(tmp_path / "flan.toml", [root], [new_task, impl_task, done_task])

    view = build_view(load(tmp_path / "flan.toml"))

    # New + implemented count; completed does not.
    assert view.open_count == 2
    counts = {c.label: c.open_count for c in view.children}
    assert counts == {"Implemented": 1, "New": 1, "Done": 0}


def test_open_count_aggregates_up_the_tree(tmp_path: Path) -> None:
    """The task's example: folders with 3, 4, 5 open tasks → root shows 12."""
    root = _root("parent")
    folders = [_virtual(f"Folder {i}", root.id) for i in range(3)]
    tasks = []
    for folder, count in zip(folders, [3, 4, 5]):
        tasks.extend(
            _task(f"{folder.label} task {j}", folder.id) for j in range(count)
        )
    # Two other folders with no tasks contribute nothing.
    folders.extend([_virtual("Empty A", root.id), _virtual("Empty B", root.id)])
    _write_flan(tmp_path / "flan.toml", [root] + folders, tasks)

    view = build_view(load(tmp_path / "flan.toml"))

    assert view.open_count == 12
    by_label = {c.label: c for c in view.children}
    assert by_label["Folder 0"].open_count == 3
    assert by_label["Folder 1"].open_count == 4
    assert by_label["Folder 2"].open_count == 5
    assert by_label["Empty A"].open_count == 0
    assert by_label["Empty B"].open_count == 0


def test_open_count_nested_folders_accumulate(tmp_path: Path) -> None:
    root = _root("parent")
    outer = _virtual("Outer", root.id)
    inner = _virtual("Inner", outer.id)
    _write_flan(
        tmp_path / "flan.toml",
        [root, outer, inner],
        [
            _task("Root task", root.id),
            _task("Outer task", outer.id),
            _task("Inner task", inner.id),
            _task("Inner done", inner.id, status=TaskStatus.COMPLETE),
        ],
    )

    view = build_view(load(tmp_path / "flan.toml"))

    assert view.open_count == 3
    outer_view = view.children[0]
    assert outer_view.label == "Outer"
    assert outer_view.open_count == 2
    inner_view = outer_view.children[0]
    assert inner_view.label == "Inner"
    assert inner_view.open_count == 1


def test_open_count_zero_when_all_tasks_completed(tmp_path: Path) -> None:
    root = _root("parent")
    folder = _virtual("Folder", root.id)
    _write_flan(
        tmp_path / "flan.toml",
        [root, folder],
        [
            _task("Done 1", folder.id, status=TaskStatus.COMPLETE),
            _task("Done 2", folder.id, status=TaskStatus.COMPLETE),
        ],
    )

    view = build_view(load(tmp_path / "flan.toml"))

    assert view.open_count == 0
    assert view.children[0].open_count == 0


def test_open_count_includes_reference_subtrees(tmp_path: Path) -> None:
    root = _root("parent")
    ref = _reference("stale-label", root.id, "child")
    _write_flan(
        tmp_path / "flan.toml",
        [root, ref],
        [_task("Parent task", root.id)],
    )

    child_root = _root("Child Root")
    child_folder = _virtual("Child folder", child_root.id)
    _write_flan(
        tmp_path / "child" / "flan.toml",
        [child_root, child_folder],
        [
            _task("Child task", child_root.id),
            _task("Grandchild task", child_folder.id),
            _task("Child done", child_folder.id, status=TaskStatus.COMPLETE),
        ],
    )

    view = build_view(load(tmp_path / "flan.toml"))

    # Root aggregates its own task plus the read-through reference subtree.
    assert view.open_count == 3
    ref_view = view.children[0]
    assert ref_view.boundary is True
    assert ref_view.open_count == 2


def test_open_count_missing_reference_is_zero(tmp_path: Path) -> None:
    root = _root("parent")
    ref = _reference("gone", root.id, "nonexistent")
    _write_flan(tmp_path / "flan.toml", [root, ref], [_task("Task", root.id)])

    view = build_view(load(tmp_path / "flan.toml"))

    assert view.open_count == 1
    assert view.children[0].state == NodeState.MISSING
    assert view.children[0].open_count == 0


def test_open_count_independent_of_completed_visibility(tmp_path: Path) -> None:
    root = _root("parent")
    tasks = [_task("New", root.id), _task("Impl", root.id, status=TaskStatus.IMPLEMENTED)]
    tasks += [
        _task(f"Done {i}", root.id, status=TaskStatus.COMPLETE) for i in range(8)
    ]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    flan_file = load(tmp_path / "flan.toml")
    # Default (truncated completed list with a show-more node), hidden
    # completed, and show-all must all report the same open count.
    assert build_view(flan_file).open_count == 2
    assert build_view(flan_file, hide_completed=True).open_count == 2
    assert build_view(flan_file, show_all_completed=True).open_count == 2


# ---------------------------------------------------------------------------
# Deferred tasks (begin date in the future)
# ---------------------------------------------------------------------------


def test_deferred_tasks_sort_between_new_and_completed(tmp_path: Path) -> None:
    """Order: implemented, new, deferred, completed."""
    root = _root("parent")
    future = date(2999, 1, 1)
    past = date(2020, 1, 1)
    tasks = [
        _task("Completed", root.id, status=TaskStatus.COMPLETE),
        _task("Deferred", root.id, status=TaskStatus.NEW, begin_date=future),
        _task("New", root.id, status=TaskStatus.NEW),
        _task("Implemented", root.id, status=TaskStatus.IMPLEMENTED),
        _task("New with past begin", root.id, status=TaskStatus.NEW, begin_date=past),
        _task("Deferred 2", root.id, status=TaskStatus.NEW, begin_date=future),
    ]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    view = build_view(load(tmp_path / "flan.toml"))

    labels = [c.label for c in view.children]
    assert labels == [
        "Implemented",
        "New",
        "New with past begin",
        "Deferred",
        "Deferred 2",
        "Completed",
    ]


def test_deferred_tasks_do_not_count_toward_open_count(tmp_path: Path) -> None:
    """Deferred tasks contribute 0 to open_count, like completed tasks."""
    root = _root("parent")
    future = date(2999, 1, 1)
    tasks = [
        _task("New", root.id, status=TaskStatus.NEW),
        _task("Implemented", root.id, status=TaskStatus.IMPLEMENTED),
        _task("Deferred", root.id, status=TaskStatus.NEW, begin_date=future),
        _task("Completed", root.id, status=TaskStatus.COMPLETE),
    ]
    _write_flan(tmp_path / "flan.toml", [root], tasks)

    view = build_view(load(tmp_path / "flan.toml"))

    assert view.open_count == 2  # only New + Implemented
    counts = {c.label: c.open_count for c in view.children}
    assert counts == {
        "Implemented": 1,
        "New": 1,
        "Deferred": 0,
        "Completed": 0,
    }


def test_deferred_tasks_in_folder_do_not_expand_parent_count(tmp_path: Path) -> None:
    """A folder containing only deferred tasks has open_count 0."""
    root = _root("parent")
    folder = _virtual("Folder", root.id)
    future = date(2999, 1, 1)
    _write_flan(
        tmp_path / "flan.toml",
        [root, folder],
        [
            _task("Deferred 1", folder.id, begin_date=future),
            _task("Deferred 2", folder.id, begin_date=future),
        ],
    )

    view = build_view(load(tmp_path / "flan.toml"))

    assert view.open_count == 0
    assert view.children[0].open_count == 0


def test_begin_date_today_is_not_deferred(tmp_path: Path) -> None:
    """A begin date of today means the task is ready (not deferred)."""
    root = _root("parent")
    today = date.today()
    _write_flan(
        tmp_path / "flan.toml",
        [root],
        [_task("Starting today", root.id, begin_date=today)],
    )

    view = build_view(load(tmp_path / "flan.toml"))

    assert view.open_count == 1
    assert view.children[0].open_count == 1
