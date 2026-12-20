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
    ValidationError,
    load,
    save,
)
from flan.view import build_view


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
