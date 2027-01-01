"""Tests for operations — add folders/tasks, split, merge-back, boundary validation."""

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
    new_file,
    save,
    validate,
)
from flan.operations import (
    BoundaryViolationError,
    OperationError,
    PlacementError,
    add_real_folder,
    add_task,
    add_virtual_folder,
    attach_directory,
    create_file,
    delete_node,
    delete_task,
    dissolve_node,
    edit_task,
    merge_back,
    move_node,
    move_task,
    rename_node,
    reorder_node,
    reorder_task,
    set_dependencies,
    set_task_commit,
    set_task_status,
    split,
    update_task,
    load_for_edit,
    save_file,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_file(tmp_path: Path, label: str = "root") -> FlanFile:
    """Create a minimal flan file with just a root node."""
    return new_file(tmp_path / "flan.toml", label)


def _add_virtual(ff: FlanFile, parent_id: str, label: str) -> Node:
    node = Node(
        id=str(uuid.uuid4()),
        kind=NodeKind.VIRTUAL,
        label=label,
        parent=parent_id,
    )
    ff.nodes[node.id] = node
    return node


def _add_real_inline(ff: FlanFile, parent_id: str, label: str, path: str) -> Node:
    node = Node(
        id=str(uuid.uuid4()),
        kind=NodeKind.REAL,
        label=label,
        parent=parent_id,
        path=path,
        source=Source.INLINE,
    )
    ff.nodes[node.id] = node
    return node


def _add_reference(ff: FlanFile, parent_id: str, label: str, path: str) -> Node:
    node = Node(
        id=str(uuid.uuid4()),
        kind=NodeKind.REFERENCE,
        label=label,
        parent=parent_id,
        path=path,
    )
    ff.nodes[node.id] = node
    return node


def _add_task_to(ff: FlanFile, node_id: str, label: str, deps: list[str] | None = None) -> Task:
    task = Task(
        id=str(uuid.uuid4()),
        node=node_id,
        label=label,
        depends_on=deps or [],
    )
    ff.tasks[task.id] = task
    return task


# ---------------------------------------------------------------------------
# Add virtual folder
# ---------------------------------------------------------------------------


def test_add_virtual_folder(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id

    node = add_virtual_folder(ff, root_id, "Someday")

    assert node.kind == NodeKind.VIRTUAL
    assert node.label == "Someday"
    assert node.parent == root_id
    assert node.path is None
    assert node.source is None
    assert node.id in ff.nodes


def test_add_virtual_folder_nested(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id

    parent = add_virtual_folder(ff, root_id, "Projects")
    child = add_virtual_folder(ff, parent.id, "Active")

    assert child.parent == parent.id
    assert len(ff.children_of(parent.id)) == 1


def test_add_virtual_folder_unknown_parent(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)

    with pytest.raises(OperationError, match="not found"):
        add_virtual_folder(ff, "nonexistent", "Someday")


def test_add_virtual_folder_round_trip(tmp_path: Path) -> None:
    """Added virtual folder survives save/load."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    node = add_virtual_folder(ff, root_id, "Someday")
    save(ff)

    loaded = load(ff.path)
    assert node.id in loaded.nodes
    assert loaded.nodes[node.id].label == "Someday"
    assert loaded.nodes[node.id].kind == NodeKind.VIRTUAL


# ---------------------------------------------------------------------------
# Add real folder
# ---------------------------------------------------------------------------


def test_add_real_folder_inline(tmp_path: Path) -> None:
    """Add real folder when no flan file exists → inline."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id

    website_dir = tmp_path / "website"
    website_dir.mkdir()

    node = add_real_folder(ff, root_id, "Website", website_dir)

    assert node.kind == NodeKind.REAL
    assert node.source == Source.INLINE
    assert node.path == "website"
    assert node.label == "Website"


def test_add_real_folder_adopt_existing(tmp_path: Path) -> None:
    """Add real folder when flan file exists → reference (adopt)."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id

    blog_dir = tmp_path / "blog"
    blog_dir.mkdir()
    # Create a child flan file there
    child = new_file(blog_dir / "flan.toml", "blog")
    save(child)

    node = add_real_folder(ff, root_id, "Blog", blog_dir)

    assert node.kind == NodeKind.REFERENCE
    assert node.source is None
    assert node.path == "blog"


def test_add_real_folder_outside_governed_region(tmp_path: Path) -> None:
    """Directory outside the file's directory is refused."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id

    outside = tmp_path.parent / "outside"
    outside.mkdir(exist_ok=True)

    with pytest.raises(PlacementError, match="not inside"):
        add_real_folder(ff, root_id, "Outside", outside)


def test_add_real_folder_already_represented(tmp_path: Path) -> None:
    """Directory already represented by another node is refused."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id

    website_dir = tmp_path / "website"
    website_dir.mkdir()
    _add_real_inline(ff, root_id, "Website", "website")

    with pytest.raises(PlacementError, match="already represented"):
        add_real_folder(ff, root_id, "Website2", website_dir)


def test_add_real_folder_inside_other_flan_file(tmp_path: Path) -> None:
    """Directory inside another flan file's territory is refused."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id

    # Create a nested flan file
    inner_dir = tmp_path / "inner"
    inner_dir.mkdir()
    inner_ff = new_file(inner_dir / "flan.toml", "inner")
    save(inner_ff)

    # Try to add a real folder inside that nested territory
    deep_dir = inner_dir / "deep"
    deep_dir.mkdir()

    with pytest.raises(PlacementError, match="own flan.toml"):
        add_real_folder(ff, root_id, "Deep", deep_dir)


def test_add_real_folder_round_trip(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id

    website_dir = tmp_path / "website"
    website_dir.mkdir()
    node = add_real_folder(ff, root_id, "Website", website_dir)
    save(ff)

    loaded = load(ff.path)
    assert node.id in loaded.nodes
    assert loaded.nodes[node.id].kind == NodeKind.REAL
    assert loaded.nodes[node.id].source == Source.INLINE


# ---------------------------------------------------------------------------
# Attach directory to virtual folder
# ---------------------------------------------------------------------------


def test_attach_directory_success(tmp_path: Path) -> None:
    """Virtual folder converted to real inline."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    virt = add_virtual_folder(ff, root_id, "Projects")

    target = tmp_path / "projects"
    node = attach_directory(ff, virt.id, target)

    assert node.kind == NodeKind.REAL
    assert node.source == Source.INLINE
    assert node.path == "projects"
    assert target.is_dir()  # Directory was created


def test_attach_directory_not_virtual(tmp_path: Path) -> None:
    """Attaching to a non-virtual node is refused."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    real = _add_real_inline(ff, root_id, "Website", "website")

    with pytest.raises(OperationError, match="not a virtual folder"):
        attach_directory(ff, real.id, tmp_path / "whatever")


def test_attach_directory_outside_region(tmp_path: Path) -> None:
    """Directory outside governed region is refused."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    virt = add_virtual_folder(ff, root_id, "Projects")

    outside = tmp_path.parent / "outside"
    outside.mkdir(exist_ok=True)

    with pytest.raises(PlacementError, match="not inside"):
        attach_directory(ff, virt.id, outside)


def test_attach_directory_already_represented(tmp_path: Path) -> None:
    """Directory already represented by another node is refused."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    virt = add_virtual_folder(ff, root_id, "Projects")
    _add_real_inline(ff, root_id, "Website", "website")

    website_dir = tmp_path / "website"
    website_dir.mkdir()

    with pytest.raises(PlacementError, match="already represented"):
        attach_directory(ff, virt.id, website_dir)


def test_attach_directory_has_flan_file(tmp_path: Path) -> None:
    """Directory already containing a flan file is refused (adopt case)."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    virt = add_virtual_folder(ff, root_id, "Projects")

    target = tmp_path / "projects"
    target.mkdir()
    child = new_file(target / "flan.toml", "projects")
    save(child)

    with pytest.raises(PlacementError, match="already contains"):
        attach_directory(ff, virt.id, target)


def test_attach_directory_round_trip(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    virt = add_virtual_folder(ff, root_id, "Projects")
    attach_directory(ff, virt.id, tmp_path / "projects")
    save(ff)

    loaded = load(ff.path)
    node = loaded.nodes[virt.id]
    assert node.kind == NodeKind.REAL
    assert node.source == Source.INLINE
    assert node.path == "projects"


# ---------------------------------------------------------------------------
# Task operations
# ---------------------------------------------------------------------------


def test_add_task(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id

    task = add_task(ff, root_id, "Write docs")

    assert task.label == "Write docs"
    assert task.node == root_id
    assert task.description is None
    assert task.target_date is None
    assert task.depends_on == []
    assert task.id in ff.tasks


def test_add_task_with_fields(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id

    task = add_task(
        ff,
        root_id,
        "Write docs",
        description="Document the API",
        target_date=date(2025, 6, 1),
    )

    assert task.description == "Document the API"
    assert task.target_date == date(2025, 6, 1)


def test_add_task_with_dependencies(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id

    task_a = add_task(ff, root_id, "Task A")
    task_b = add_task(ff, root_id, "Task B", depends_on=[task_a.id])

    assert task_b.depends_on == [task_a.id]


def test_add_task_unknown_node(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)

    with pytest.raises(OperationError, match="not found"):
        add_task(ff, "nonexistent", "Task")


def test_edit_task_label(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    task = add_task(ff, root_id, "Old label")

    edit_task(ff, task.id, label="New label")

    assert ff.tasks[task.id].label == "New label"


def test_edit_task_description(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    task = add_task(ff, root_id, "Task")

    edit_task(ff, task.id, description="New description")

    assert ff.tasks[task.id].description == "New description"


def test_edit_task_target_date(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    task = add_task(ff, root_id, "Task")

    edit_task(ff, task.id, target_date=date(2025, 12, 25))

    assert ff.tasks[task.id].target_date == date(2025, 12, 25)


def test_edit_task_partial_update(tmp_path: Path) -> None:
    """Only provided fields are updated; others unchanged."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    task = add_task(
        ff, root_id, "Task", description="Desc", target_date=date(2025, 1, 1)
    )

    edit_task(ff, task.id, label="New label")

    assert ff.tasks[task.id].label == "New label"
    assert ff.tasks[task.id].description == "Desc"  # unchanged
    assert ff.tasks[task.id].target_date == date(2025, 1, 1)  # unchanged


def test_edit_task_unknown(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)

    with pytest.raises(OperationError, match="not found"):
        edit_task(ff, "nonexistent", label="New")


def test_delete_task(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    task = add_task(ff, root_id, "Task")

    delete_task(ff, task.id)

    assert task.id not in ff.tasks


def test_delete_task_removes_from_depends_on(tmp_path: Path) -> None:
    """Deleting a task also removes it from other tasks' depends_on."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    task_a = add_task(ff, root_id, "A")
    task_b = add_task(ff, root_id, "B", depends_on=[task_a.id])

    delete_task(ff, task_a.id)

    assert task_a.id not in ff.tasks
    assert task_a.id not in ff.tasks[task_b.id].depends_on


def test_delete_task_unknown(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)

    with pytest.raises(OperationError, match="not found"):
        delete_task(ff, "nonexistent")


def test_task_round_trip(tmp_path: Path) -> None:
    """Tasks survive save/load."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    task = add_task(
        ff,
        root_id,
        "Write docs",
        description="Document the API",
        target_date=date(2025, 6, 1),
    )
    save(ff)

    loaded = load(ff.path)
    assert task.id in loaded.tasks
    loaded_task = loaded.tasks[task.id]
    assert loaded_task.label == "Write docs"
    assert loaded_task.description == "Document the API"
    assert loaded_task.target_date == date(2025, 6, 1)


# ---------------------------------------------------------------------------
# Reorder task (new tasks only, within their status group)
# ---------------------------------------------------------------------------


def _labels_in_file_order(ff: FlanFile) -> list[str]:
    """Task labels in the file's task order."""
    return [t.label for t in ff.tasks.values()]


def test_reorder_task_move_down(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    a = add_task(ff, root_id, "A")
    add_task(ff, root_id, "B")
    add_task(ff, root_id, "C")

    reorder_task(ff, a.id, "down")

    assert _labels_in_file_order(ff) == ["B", "A", "C"]


def test_reorder_task_move_up(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    add_task(ff, root_id, "A")
    add_task(ff, root_id, "B")
    c = add_task(ff, root_id, "C")

    reorder_task(ff, c.id, "up")

    assert _labels_in_file_order(ff) == ["A", "C", "B"]


def test_reorder_task_up_at_top_raises(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    a = add_task(ff, root_id, "A")
    add_task(ff, root_id, "B")

    with pytest.raises(OperationError, match="already at the top"):
        reorder_task(ff, a.id, "up")

    assert _labels_in_file_order(ff) == ["A", "B"]


def test_reorder_task_down_at_bottom_raises(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    add_task(ff, root_id, "A")
    b = add_task(ff, root_id, "B")

    with pytest.raises(OperationError, match="already at the bottom"):
        reorder_task(ff, b.id, "down")

    assert _labels_in_file_order(ff) == ["A", "B"]


def test_reorder_task_single_task_raises(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    only = add_task(ff, ff.root.id, "Only")

    with pytest.raises(OperationError, match="already at the top"):
        reorder_task(ff, only.id, "up")
    with pytest.raises(OperationError, match="already at the bottom"):
        reorder_task(ff, only.id, "down")


def test_reorder_task_non_new_raises(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    implemented = add_task(ff, root_id, "Impl")
    set_task_status(ff, implemented.id, TaskStatus.IMPLEMENTED)
    add_task(ff, root_id, "New")

    with pytest.raises(OperationError, match="Only new tasks"):
        reorder_task(ff, implemented.id, "down")


def test_reorder_task_unknown_task_raises(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)

    with pytest.raises(OperationError, match="not found"):
        reorder_task(ff, "nonexistent", "up")


def test_reorder_task_invalid_direction_raises(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    task = add_task(ff, ff.root.id, "A")

    with pytest.raises(OperationError, match="Invalid direction"):
        reorder_task(ff, task.id, "sideways")


def test_reorder_task_swaps_only_within_same_node_and_status(tmp_path: Path) -> None:
    """Reordering skips other folders' tasks and other statuses."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    other = _add_virtual(ff, root_id, "Other")
    a = add_task(ff, root_id, "A")
    other_task = add_task(ff, other.id, "Other task")
    impl = add_task(ff, root_id, "Impl")
    set_task_status(ff, impl.id, TaskStatus.IMPLEMENTED)
    b = add_task(ff, root_id, "B")
    # File order: A, Other task, Impl, B

    reorder_task(ff, a.id, "down")

    # A swaps with B (the next new task of the same node), jumping over
    # the other folder's task and the implemented task in file order.
    assert _labels_in_file_order(ff) == ["B", "Other task", "Impl", "A"]
    # The other folder's task keeps its position relative to Impl.
    assert ff.tasks[other_task.id].node == other.id


def test_reorder_task_persists_across_save_load(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    a = add_task(ff, root_id, "A")
    add_task(ff, root_id, "B")
    add_task(ff, root_id, "C")
    reorder_task(ff, a.id, "down")
    save(ff)

    loaded = load(ff.path)

    assert _labels_in_file_order(loaded) == ["B", "A", "C"]


# ---------------------------------------------------------------------------
# Reorder node (folders, within their sibling group)
# ---------------------------------------------------------------------------


def _node_labels_in_file_order(ff: FlanFile) -> list[str]:
    """Node labels in the file's node order."""
    return [n.label for n in ff.nodes.values()]


def test_reorder_node_move_down(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    a = _add_virtual(ff, root_id, "A")
    _add_virtual(ff, root_id, "B")
    _add_virtual(ff, root_id, "C")

    reorder_node(ff, a.id, "down")

    assert _node_labels_in_file_order(ff) == ["root", "B", "A", "C"]


def test_reorder_node_move_up(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    _add_virtual(ff, root_id, "A")
    _add_virtual(ff, root_id, "B")
    c = _add_virtual(ff, root_id, "C")

    reorder_node(ff, c.id, "up")

    assert _node_labels_in_file_order(ff) == ["root", "A", "C", "B"]


def test_reorder_node_up_at_top_raises(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    a = _add_virtual(ff, root_id, "A")
    _add_virtual(ff, root_id, "B")

    with pytest.raises(OperationError, match="already at the top"):
        reorder_node(ff, a.id, "up")

    assert _node_labels_in_file_order(ff) == ["root", "A", "B"]


def test_reorder_node_down_at_bottom_raises(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    _add_virtual(ff, root_id, "A")
    b = _add_virtual(ff, root_id, "B")

    with pytest.raises(OperationError, match="already at the bottom"):
        reorder_node(ff, b.id, "down")

    assert _node_labels_in_file_order(ff) == ["root", "A", "B"]


def test_reorder_node_single_folder_raises(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    only = _add_virtual(ff, ff.root.id, "Only")

    with pytest.raises(OperationError, match="already at the top"):
        reorder_node(ff, only.id, "up")
    with pytest.raises(OperationError, match="already at the bottom"):
        reorder_node(ff, only.id, "down")


def test_reorder_node_root_raises(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    _add_virtual(ff, ff.root.id, "A")

    with pytest.raises(OperationError, match="root node"):
        reorder_node(ff, ff.root.id, "down")


def test_reorder_node_unknown_node_raises(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)

    with pytest.raises(OperationError, match="not found"):
        reorder_node(ff, "nonexistent", "up")


def test_reorder_node_invalid_direction_raises(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    node = _add_virtual(ff, ff.root.id, "A")

    with pytest.raises(OperationError, match="Invalid direction"):
        reorder_node(ff, node.id, "sideways")


def test_reorder_node_swaps_only_within_same_parent(tmp_path: Path) -> None:
    """Reordering skips nodes that have a different parent."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    other = _add_virtual(ff, root_id, "Other")
    a = _add_virtual(ff, root_id, "A")
    nested = _add_virtual(ff, other.id, "Nested")
    b = _add_virtual(ff, root_id, "B")
    # File order: root, Other, A, Nested, B

    reorder_node(ff, a.id, "down")

    # A swaps with B (the next node with the same parent), jumping over
    # the nested node in file order.
    assert _node_labels_in_file_order(ff) == ["root", "Other", "B", "Nested", "A"]
    # The nested node keeps its parent.
    assert ff.nodes[nested.id].parent == other.id


def test_reorder_node_nested_siblings(tmp_path: Path) -> None:
    """Folders under a non-root parent reorder among themselves."""
    ff = _make_file(tmp_path)
    parent = _add_virtual(ff, ff.root.id, "Parent")
    a = _add_virtual(ff, parent.id, "A")
    _add_virtual(ff, parent.id, "B")

    reorder_node(ff, a.id, "down")

    assert _node_labels_in_file_order(ff) == ["root", "Parent", "B", "A"]


def test_reorder_node_persists_across_save_load(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    a = _add_virtual(ff, root_id, "A")
    _add_virtual(ff, root_id, "B")
    _add_virtual(ff, root_id, "C")
    reorder_node(ff, a.id, "down")
    save(ff)

    loaded = load(ff.path)

    assert _node_labels_in_file_order(loaded) == ["root", "B", "A", "C"]


# ---------------------------------------------------------------------------
# Split (inline → reference)
# ---------------------------------------------------------------------------


def test_split_basic(tmp_path: Path) -> None:
    """Split an inline real node into a reference + child file."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    real = _add_real_inline(ff, root_id, "Website", "website")
    task = _add_task_to(ff, real.id, "Draft landing page")
    save(ff)

    parent, child = split(ff, real.id)

    # Parent now has a reference node
    parent_node = parent.nodes[real.id]
    assert parent_node.kind == NodeKind.REFERENCE
    assert parent_node.source is None
    assert parent_node.path == "website"

    # Task moved to child
    assert task.id not in parent.tasks
    assert task.id in child.tasks

    # Child file exists on disk
    child_path = tmp_path / "website" / "flan.toml"
    assert child_path.is_file()

    # Child's root is the former inline node (same ID)
    assert child.root.id == real.id
    assert child.root.label == "Website"


def test_split_preserves_ids(tmp_path: Path) -> None:
    """IDs are preserved across the split."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    real = _add_real_inline(ff, root_id, "Website", "website")
    task = _add_task_to(ff, real.id, "Task")
    save(ff)

    original_node_id = real.id
    original_task_id = task.id

    parent, child = split(ff, real.id)

    assert child.root.id == original_node_id
    assert original_task_id in child.tasks


def test_split_with_subtree(tmp_path: Path) -> None:
    """Split moves the entire subtree."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    real = _add_real_inline(ff, root_id, "Website", "website")
    child_virt = _add_virtual(ff, real.id, "Pages")
    task = _add_task_to(ff, child_virt.id, "Task")
    save(ff)

    parent, child = split(ff, real.id)

    # Child virtual folder moved to child file
    assert child_virt.id not in parent.nodes
    assert child_virt.id in child.nodes
    assert child.nodes[child_virt.id].parent == real.id  # now child root
    assert task.id in child.tasks


def test_split_not_inline(tmp_path: Path) -> None:
    """Splitting a non-inline node is refused."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    virt = _add_virtual(ff, root_id, "Someday")

    with pytest.raises(OperationError, match="not an inline real folder"):
        split(ff, virt.id)


def test_split_child_file_exists(tmp_path: Path) -> None:
    """Splitting when child file already exists is refused."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    real = _add_real_inline(ff, root_id, "Website", "website")

    website_dir = tmp_path / "website"
    website_dir.mkdir()
    (website_dir / "flan.toml").write_text("")

    with pytest.raises(OperationError, match="already exists"):
        split(ff, real.id)


def test_split_boundary_violation_dep_moves_away(tmp_path: Path) -> None:
    """Split refused when a staying task depends on a moving task."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    real = _add_real_inline(ff, root_id, "Website", "website")

    task_stay = _add_task_to(ff, root_id, "Stay")
    task_move = _add_task_to(ff, real.id, "Move")
    # Stay depends on Move — splitting would strand this edge
    ff.tasks[task_stay.id].depends_on = [task_move.id]
    save(ff)

    with pytest.raises(BoundaryViolationError) as exc_info:
        split(ff, real.id)

    assert any("Stay" in c for c in exc_info.value.conflicts)
    assert any("Move" in c for c in exc_info.value.conflicts)


def test_split_boundary_violation_dep_stays_behind(tmp_path: Path) -> None:
    """Split refused when a moving task depends on a staying task."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    real = _add_real_inline(ff, root_id, "Website", "website")

    task_stay = _add_task_to(ff, root_id, "Stay")
    task_move = _add_task_to(ff, real.id, "Move")
    # Move depends on Stay — splitting would strand this edge
    ff.tasks[task_move.id].depends_on = [task_stay.id]
    save(ff)

    with pytest.raises(BoundaryViolationError) as exc_info:
        split(ff, real.id)

    assert len(exc_info.value.conflicts) >= 1


def test_split_internal_deps_ok(tmp_path: Path) -> None:
    """Split succeeds when all deps are within the moving subtree."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    real = _add_real_inline(ff, root_id, "Website", "website")

    task_a = _add_task_to(ff, real.id, "A")
    task_b = _add_task_to(ff, real.id, "B", deps=[task_a.id])
    save(ff)

    # Both tasks move together — their dep edge stays intra-file
    parent, child = split(ff, real.id)

    assert task_a.id in child.tasks
    assert task_b.id in child.tasks
    assert child.tasks[task_b.id].depends_on == [task_a.id]


def test_split_round_trip(tmp_path: Path) -> None:
    """Split result survives save/load of both files."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    real = _add_real_inline(ff, root_id, "Website", "website")
    task = _add_task_to(ff, real.id, "Task")
    save(ff)

    parent, child = split(ff, real.id)

    # Reload both from disk
    loaded_parent = load(parent.path)
    loaded_child = load(child.path)

    assert loaded_parent.nodes[real.id].kind == NodeKind.REFERENCE
    assert task.id in loaded_child.tasks
    assert loaded_child.root.id == real.id


# ---------------------------------------------------------------------------
# Merge back (reference → inline)
# ---------------------------------------------------------------------------


def test_merge_back_basic(tmp_path: Path) -> None:
    """Merge a reference back into an inline real node."""
    # Set up: parent with a reference, child file exists
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    ref = _add_reference(ff, root_id, "blog", "blog")
    save(ff)

    blog_dir = tmp_path / "blog"
    blog_dir.mkdir()
    child = new_file(blog_dir / "flan.toml", "blog")
    # Child's root has the same ID as the reference node
    child.nodes[ref.id] = Node(
        id=ref.id, kind=NodeKind.ROOT, label="blog"
    )
    # Remove the auto-generated root
    old_root_id = next(
        nid for nid, n in child.nodes.items() if n.kind == NodeKind.ROOT and nid != ref.id
    )
    del child.nodes[old_root_id]
    task = Task(id=str(uuid.uuid4()), node=ref.id, label="Write post")
    child.tasks[task.id] = task
    save(child)

    result = merge_back(ff, ref.id)

    # Node is now real inline
    node = result.nodes[ref.id]
    assert node.kind == NodeKind.REAL
    assert node.source == Source.INLINE
    assert node.path == "blog"

    # Task moved into parent
    assert task.id in result.tasks

    # Child file deleted
    assert not (blog_dir / "flan.toml").exists()


def test_merge_back_not_reference(tmp_path: Path) -> None:
    """Merging a non-reference node is refused."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    real = _add_real_inline(ff, root_id, "Website", "website")

    with pytest.raises(OperationError, match="not a reference"):
        merge_back(ff, real.id)


def test_merge_back_missing_child(tmp_path: Path) -> None:
    """Merging when child file is missing is refused."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    ref = _add_reference(ff, root_id, "blog", "blog")
    save(ff)

    with pytest.raises(OperationError, match="missing"):
        merge_back(ff, ref.id)


def test_merge_back_with_subtree(tmp_path: Path) -> None:
    """Merge back moves the entire child subtree."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    ref = _add_reference(ff, root_id, "blog", "blog")
    save(ff)

    blog_dir = tmp_path / "blog"
    blog_dir.mkdir()
    child = new_file(blog_dir / "flan.toml", "blog")
    # Replace child root with the reference ID
    child.nodes[ref.id] = Node(id=ref.id, kind=NodeKind.ROOT, label="blog")
    old_root = next(
        nid for nid, n in child.nodes.items() if n.kind == NodeKind.ROOT and nid != ref.id
    )
    del child.nodes[old_root]

    # Add a virtual child folder and task in the child file
    virt_id = str(uuid.uuid4())
    child.nodes[virt_id] = Node(
        id=virt_id, kind=NodeKind.VIRTUAL, label="Drafts", parent=ref.id
    )
    task_id = str(uuid.uuid4())
    child.tasks[task_id] = Task(id=task_id, node=virt_id, label="Post")
    save(child)

    result = merge_back(ff, ref.id)

    assert virt_id in result.nodes
    assert result.nodes[virt_id].parent == ref.id
    assert task_id in result.tasks
    assert result.tasks[task_id].node == virt_id


def test_merge_back_round_trip(tmp_path: Path) -> None:
    """Merge back result survives save/load."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    ref = _add_reference(ff, root_id, "blog", "blog")
    save(ff)

    blog_dir = tmp_path / "blog"
    blog_dir.mkdir()
    child = new_file(blog_dir / "flan.toml", "blog")
    child.nodes[ref.id] = Node(id=ref.id, kind=NodeKind.ROOT, label="blog")
    old_root = next(
        nid for nid, n in child.nodes.items() if n.kind == NodeKind.ROOT and nid != ref.id
    )
    del child.nodes[old_root]
    task_id = str(uuid.uuid4())
    child.tasks[task_id] = Task(id=task_id, node=ref.id, label="Post")
    save(child)

    result = merge_back(ff, ref.id)
    save(result)

    loaded = load(result.path)
    assert loaded.nodes[ref.id].kind == NodeKind.REAL
    assert loaded.nodes[ref.id].source == Source.INLINE
    assert task_id in loaded.tasks


# ---------------------------------------------------------------------------
# Split → merge back round trip
# ---------------------------------------------------------------------------


def test_split_then_merge_back_round_trip(tmp_path: Path) -> None:
    """Split then merge back restores the original state."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    real = _add_real_inline(ff, root_id, "Website", "website")
    virt = _add_virtual(ff, real.id, "Pages")
    task = _add_task_to(ff, virt.id, "Draft")
    save(ff)

    original_node_ids = set(ff.nodes.keys())
    original_task_ids = set(ff.tasks.keys())

    # Split
    parent, child = split(ff, real.id)
    assert real.id in parent.nodes
    assert parent.nodes[real.id].kind == NodeKind.REFERENCE
    assert virt.id in child.nodes
    assert task.id in child.tasks

    # Merge back
    result = merge_back(parent, real.id)

    # Should be back to original state
    assert set(result.nodes.keys()) == original_node_ids
    assert set(result.tasks.keys()) == original_task_ids
    assert result.nodes[real.id].kind == NodeKind.REAL
    assert result.nodes[real.id].source == Source.INLINE
    assert result.nodes[virt.id].parent == real.id
    assert result.tasks[task.id].node == virt.id


# ---------------------------------------------------------------------------
# Boundary validation — unified
# ---------------------------------------------------------------------------


def test_boundary_validation_no_conflicts(tmp_path: Path) -> None:
    """Operation succeeds when no dependency edges would be stranded."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    real = _add_real_inline(ff, root_id, "Website", "website")
    _add_task_to(ff, real.id, "Task A")
    _add_task_to(ff, root_id, "Task B")
    save(ff)

    # No deps between them — split should succeed
    parent, child = split(ff, real.id)
    assert parent.nodes[real.id].kind == NodeKind.REFERENCE


def test_boundary_validation_multiple_conflicts(tmp_path: Path) -> None:
    """Multiple conflicting edges are all reported."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    real = _add_real_inline(ff, root_id, "Website", "website")

    stay_a = _add_task_to(ff, root_id, "StayA")
    stay_b = _add_task_to(ff, root_id, "StayB")
    move_a = _add_task_to(ff, real.id, "MoveA")
    move_b = _add_task_to(ff, real.id, "MoveB")

    # Cross-boundary deps in both directions
    ff.tasks[stay_a.id].depends_on = [move_a.id]
    ff.tasks[move_b.id].depends_on = [stay_b.id]
    save(ff)

    with pytest.raises(BoundaryViolationError) as exc_info:
        split(ff, real.id)

    assert len(exc_info.value.conflicts) == 2


# ---------------------------------------------------------------------------
# Delete node (M5)
# ---------------------------------------------------------------------------


def test_delete_node_removes_subtree_and_scrubs_deps(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    folder = _add_virtual(ff, root_id, "Someday")
    child = _add_virtual(ff, folder.id, "Nested")
    keep = _add_task_to(ff, root_id, "Keep")
    gone = _add_task_to(ff, folder.id, "Gone")
    nested = _add_task_to(ff, child.id, "Nested task")
    # A remaining task depends on a task inside the deleted subtree.
    ff.tasks[keep.id].depends_on = [gone.id]
    save(ff)

    delete_node(ff, folder.id)

    assert folder.id not in ff.nodes
    assert child.id not in ff.nodes
    assert gone.id not in ff.tasks
    assert nested.id not in ff.tasks
    assert keep.id in ff.tasks
    assert ff.tasks[keep.id].depends_on == []
    assert validate(ff) == []


def test_delete_node_root_refused(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="root"):
        delete_node(ff, ff.root.id)


def test_delete_node_unknown_refused(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="not found"):
        delete_node(ff, str(uuid.uuid4()))


def test_delete_reference_node_leaves_child_file(tmp_path: Path) -> None:
    """Deleting a reference removes only the entry; the child file stays."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    ref = _add_reference(ff, root_id, "Child", "child")
    save(ff)

    child_dir = tmp_path / "child"
    child_dir.mkdir()
    child_ff = new_file(child_dir / "flan.toml", "Child")
    save(child_ff)

    delete_node(ff, ref.id)
    save(ff)

    assert ref.id not in ff.nodes
    # Child file untouched on disk.
    assert (child_dir / "flan.toml").is_file()
    reloaded = load(tmp_path / "flan.toml")
    assert ref.id not in reloaded.nodes


# ---------------------------------------------------------------------------
# Dissolve node
# ---------------------------------------------------------------------------


def test_dissolve_node_reparents_children_and_tasks(tmp_path: Path) -> None:
    """Dissolving reparents direct children and tasks to the grandparent."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    folder = _add_virtual(ff, root_id, "Someday")
    child = _add_virtual(ff, folder.id, "Nested")
    grandchild = _add_virtual(ff, child.id, "Deep")
    task_a = _add_task_to(ff, folder.id, "Task A")
    task_b = _add_task_to(ff, child.id, "Task B")
    save(ff)

    dissolve_node(ff, folder.id)

    # Folder is gone
    assert folder.id not in ff.nodes
    # Direct child reparented to root
    assert ff.nodes[child.id].parent == root_id
    # Grandchild still under child (unchanged)
    assert ff.nodes[grandchild.id].parent == child.id
    # Direct task moved to root
    assert ff.tasks[task_a.id].node == root_id
    # Nested task still under child (unchanged)
    assert ff.tasks[task_b.id].node == child.id
    assert validate(ff) == []


def test_dissolve_node_preserves_dependency_edges(tmp_path: Path) -> None:
    """Dependencies between moved and staying tasks survive a dissolve."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    folder = _add_virtual(ff, root_id, "Someday")
    moving = _add_task_to(ff, folder.id, "Moving")
    staying = _add_task_to(ff, root_id, "Staying")
    # Staying task depends on the moving task
    ff.tasks[staying.id].depends_on = [moving.id]
    save(ff)

    dissolve_node(ff, folder.id)

    assert ff.tasks[moving.id].node == root_id
    assert ff.tasks[staying.id].depends_on == [moving.id]
    assert validate(ff) == []


def test_dissolve_node_root_refused(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="root"):
        dissolve_node(ff, ff.root.id)


def test_dissolve_node_unknown_refused(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="not found"):
        dissolve_node(ff, str(uuid.uuid4()))


def test_dissolve_reference_node_refused(tmp_path: Path) -> None:
    """Reference nodes cannot be dissolved — content lives in a child file."""
    ff = _make_file(tmp_path)
    ref = _add_reference(ff, ff.root.id, "Child", "child")
    with pytest.raises(OperationError, match="reference"):
        dissolve_node(ff, ref.id)


def test_dissolve_node_with_reference_child(tmp_path: Path) -> None:
    """A reference node can be reparented as a child of a dissolved folder."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    folder = _add_virtual(ff, root_id, "Someday")
    ref = _add_reference(ff, folder.id, "Child", "child")
    save(ff)

    dissolve_node(ff, folder.id)

    assert folder.id not in ff.nodes
    assert ff.nodes[ref.id].parent == root_id
    assert ff.nodes[ref.id].path == "child"
    assert validate(ff) == []


def test_dissolve_node_empty_folder(tmp_path: Path) -> None:
    """Dissolving an empty folder just removes it."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    folder = _add_virtual(ff, root_id, "Empty")
    save(ff)

    dissolve_node(ff, folder.id)

    assert folder.id not in ff.nodes
    assert validate(ff) == []


def test_dissolve_real_inline_node(tmp_path: Path) -> None:
    """Dissolving a real inline folder reparents content; dir left on disk."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    real = _add_real_inline(ff, root_id, "Project", "project")
    child = _add_virtual(ff, real.id, "Sub")
    task = _add_task_to(ff, real.id, "Task")
    save(ff)

    dissolve_node(ff, real.id)

    assert real.id not in ff.nodes
    assert ff.nodes[child.id].parent == root_id
    assert ff.tasks[task.id].node == root_id
    assert validate(ff) == []


# ---------------------------------------------------------------------------
# Rename node (M5)
# ---------------------------------------------------------------------------


def test_rename_node_updates_label(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    folder = _add_virtual(ff, ff.root.id, "Old")
    save(ff)

    node = rename_node(ff, folder.id, "New")
    assert node.label == "New"
    save(ff)
    assert load(tmp_path / "flan.toml").nodes[folder.id].label == "New"


def test_rename_node_empty_label_refused(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    folder = _add_virtual(ff, ff.root.id, "Old")
    with pytest.raises(OperationError, match="empty"):
        rename_node(ff, folder.id, "")


def test_rename_node_unknown_refused(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="not found"):
        rename_node(ff, str(uuid.uuid4()), "New")


# ---------------------------------------------------------------------------
# Set dependencies (M5)
# ---------------------------------------------------------------------------


def test_set_dependencies_basic(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    a = _add_task_to(ff, ff.root.id, "A")
    b = _add_task_to(ff, ff.root.id, "B")
    save(ff)

    task = set_dependencies(ff, a.id, [b.id])
    assert task.depends_on == [b.id]
    save(ff)
    assert load(tmp_path / "flan.toml").tasks[a.id].depends_on == [b.id]


def test_set_dependencies_clears(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    a = _add_task_to(ff, ff.root.id, "A")
    b = _add_task_to(ff, ff.root.id, "B", deps=[a.id])
    set_dependencies(ff, b.id, [])
    assert ff.tasks[b.id].depends_on == []


def test_set_dependencies_self_refused(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    a = _add_task_to(ff, ff.root.id, "A")
    with pytest.raises(OperationError, match="itself"):
        set_dependencies(ff, a.id, [a.id])


def test_set_dependencies_unknown_refused(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    a = _add_task_to(ff, ff.root.id, "A")
    with pytest.raises(OperationError, match="same-file"):
        set_dependencies(ff, a.id, [str(uuid.uuid4())])


def test_set_dependencies_cycle_refused(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    a = _add_task_to(ff, ff.root.id, "A")
    b = _add_task_to(ff, ff.root.id, "B", deps=[a.id])

    with pytest.raises(ValidationError, match="cycle"):
        set_dependencies(ff, a.id, [b.id])
    # The failed operation must not leave the file mutated.
    assert ff.tasks[a.id].depends_on == []


# ---------------------------------------------------------------------------
# Update task (M5)
# ---------------------------------------------------------------------------


def test_update_task_replaces_all_fields(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Old")
    ff.tasks[task.id].description = "old desc"
    ff.tasks[task.id].target_date = date(2025, 1, 1)

    updated = update_task(
        ff,
        task.id,
        label="New",
        description=None,
        target_date=date(2025, 6, 1),
    )
    assert updated.label == "New"
    assert updated.description is None  # cleared
    assert updated.target_date == date(2025, 6, 1)


def test_update_task_empty_label_refused(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Old")
    with pytest.raises(OperationError, match="empty"):
        update_task(ff, task.id, label="", description=None, target_date=None)


def test_update_task_unknown_refused(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="not found"):
        update_task(
            ff, str(uuid.uuid4()), label="X", description=None, target_date=None
        )


# ---------------------------------------------------------------------------
# Create file (first run)
# ---------------------------------------------------------------------------


def test_create_file_labels_root_after_directory(tmp_path: Path) -> None:
    project = tmp_path / "my-project"
    project.mkdir()

    ff = create_file(project)

    assert ff.path == (project / "flan.toml").resolve()
    assert (project / "flan.toml").is_file()
    assert ff.root.label == "my-project"
    assert ff.root.kind == NodeKind.ROOT
    # Round-trips through load and validates.
    loaded = load(project / "flan.toml")
    assert loaded.root.label == "my-project"
    assert validate(loaded) == []


def test_create_file_custom_label(tmp_path: Path) -> None:
    ff = create_file(tmp_path, root_label="Custom")
    assert ff.root.label == "Custom"


def test_create_file_refuses_when_file_exists(tmp_path: Path) -> None:
    create_file(tmp_path)
    with pytest.raises(OperationError, match="already exists"):
        create_file(tmp_path)
    # The existing file is untouched.
    assert load(tmp_path / "flan.toml").root.label == tmp_path.name


def test_create_file_creates_missing_directory(tmp_path: Path) -> None:
    nested = tmp_path / "a" / "b"
    ff = create_file(nested)
    assert (nested / "flan.toml").is_file()
    assert ff.root.label == "b"


# ---------------------------------------------------------------------------
# Task status
# ---------------------------------------------------------------------------


def test_set_status_implemented_with_commit(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Task")

    updated = set_task_status(ff, task.id, TaskStatus.IMPLEMENTED, commit="abc123")
    assert updated.status == TaskStatus.IMPLEMENTED
    assert updated.commit == "abc123"


def test_set_status_new_preserves_commit(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Task")
    set_task_status(ff, task.id, TaskStatus.IMPLEMENTED, commit="abc123")

    updated = set_task_status(ff, task.id, TaskStatus.NEW)
    assert updated.status == TaskStatus.NEW
    assert updated.commit == "abc123"


def test_set_status_full_cycle_preserves_commit(tmp_path: Path) -> None:
    """Cycling through all statuses (implemented → complete → new → implemented)
    preserves the commit hash throughout."""
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Task")

    # Start: new → implemented (with commit)
    updated = set_task_status(ff, task.id, TaskStatus.IMPLEMENTED, commit="abc123")
    assert updated.status == TaskStatus.IMPLEMENTED
    assert updated.commit == "abc123"

    # implemented → complete
    updated = set_task_status(ff, task.id, TaskStatus.COMPLETE)
    assert updated.status == TaskStatus.COMPLETE
    assert updated.commit == "abc123"

    # complete → new
    updated = set_task_status(ff, task.id, TaskStatus.NEW)
    assert updated.status == TaskStatus.NEW
    assert updated.commit == "abc123"

    # new → implemented (no new commit passed)
    updated = set_task_status(ff, task.id, TaskStatus.IMPLEMENTED)
    assert updated.status == TaskStatus.IMPLEMENTED
    assert updated.commit == "abc123"


def test_set_status_complete_keeps_commit(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Task")
    set_task_status(ff, task.id, TaskStatus.IMPLEMENTED, commit="abc123")

    updated = set_task_status(ff, task.id, TaskStatus.COMPLETE)
    assert updated.status == TaskStatus.COMPLETE
    assert updated.commit == "abc123"


def test_set_status_unknown_task_refused(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="not found"):
        set_task_status(ff, str(uuid.uuid4()), TaskStatus.IMPLEMENTED, commit="abc123")


def test_set_status_persists_through_save_load(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Task")
    set_task_status(ff, task.id, TaskStatus.IMPLEMENTED, commit="abc123")
    save_file(ff)

    loaded = load_for_edit(ff.path)
    assert loaded.tasks[task.id].status == TaskStatus.IMPLEMENTED
    assert loaded.tasks[task.id].commit == "abc123"


def test_set_status_records_status_changed_at(tmp_path: Path) -> None:
    """status_changed_at is set when the status changes."""
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Task")
    assert task.status_changed_at is None

    updated = set_task_status(ff, task.id, TaskStatus.IMPLEMENTED, commit="abc123")
    assert updated.status_changed_at is not None


def test_set_status_same_status_does_not_update_timestamp(tmp_path: Path) -> None:
    """Setting the same status again does not change the timestamp."""
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Task")
    set_task_status(ff, task.id, TaskStatus.IMPLEMENTED, commit="abc123")
    first_ts = ff.tasks[task.id].status_changed_at

    # Set to the same status again
    set_task_status(ff, task.id, TaskStatus.IMPLEMENTED, commit="def456")
    assert ff.tasks[task.id].status_changed_at == first_ts


def test_set_status_updates_timestamp_on_change(tmp_path: Path) -> None:
    """Each actual status change updates the timestamp."""
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Task")
    set_task_status(ff, task.id, TaskStatus.IMPLEMENTED, commit="abc123")
    ts1 = ff.tasks[task.id].status_changed_at

    set_task_status(ff, task.id, TaskStatus.COMPLETE)
    ts2 = ff.tasks[task.id].status_changed_at

    assert ts2 is not None
    assert ts1 is not None
    assert ts2 >= ts1


def test_status_changed_at_round_trip(tmp_path: Path) -> None:
    """status_changed_at survives save/load."""
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Task")
    set_task_status(ff, task.id, TaskStatus.COMPLETE)
    save_file(ff)

    loaded = load_for_edit(ff.path)
    assert loaded.tasks[task.id].status_changed_at is not None


# ---------------------------------------------------------------------------
# Task commit
# ---------------------------------------------------------------------------


def test_set_task_commit_records_hash(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Task")

    updated = set_task_commit(ff, task.id, "abc123")
    assert updated.commit == "abc123"
    # Status is untouched.
    assert updated.status == TaskStatus.NEW


def test_set_task_commit_overwrites_existing(tmp_path: Path) -> None:
    """Correcting a hash (e.g. after cherry-picking) replaces the old one."""
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Task")
    set_task_status(ff, task.id, TaskStatus.IMPLEMENTED, commit="abc123")

    updated = set_task_commit(ff, task.id, "def456")
    assert updated.commit == "def456"
    assert updated.status == TaskStatus.IMPLEMENTED


def test_set_task_commit_clear(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Task")
    set_task_status(ff, task.id, TaskStatus.IMPLEMENTED, commit="abc123")

    updated = set_task_commit(ff, task.id, None)
    assert updated.commit is None


def test_set_task_commit_unknown_task_refused(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="not found"):
        set_task_commit(ff, str(uuid.uuid4()), "abc123")


def test_set_task_commit_persists_through_save_load(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Task")
    set_task_commit(ff, task.id, "abc123")
    save_file(ff)

    loaded = load_for_edit(ff.path)
    assert loaded.tasks[task.id].commit == "abc123"


def test_split_preserves_status_and_timestamp(tmp_path: Path) -> None:
    """Split preserves task status, commit, and status_changed_at."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    real = _add_real_inline(ff, root_id, "Website", "website")
    task = _add_task_to(ff, real.id, "Task")
    set_task_status(ff, task.id, TaskStatus.IMPLEMENTED, commit="abc123")
    original_ts = ff.tasks[task.id].status_changed_at
    save(ff)

    parent, child = split(ff, real.id)

    moved = child.tasks[task.id]
    assert moved.status == TaskStatus.IMPLEMENTED
    assert moved.commit == "abc123"
    assert moved.status_changed_at == original_ts


def test_merge_back_preserves_status_and_timestamp(tmp_path: Path) -> None:
    """Merge back preserves task status, commit, and status_changed_at."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    ref = _add_reference(ff, root_id, "blog", "blog")
    save(ff)

    blog_dir = tmp_path / "blog"
    blog_dir.mkdir()
    child = new_file(blog_dir / "flan.toml", "blog")
    child.nodes[ref.id] = Node(id=ref.id, kind=NodeKind.ROOT, label="blog")
    old_root_id = next(
        nid for nid, n in child.nodes.items() if n.kind == NodeKind.ROOT and nid != ref.id
    )
    del child.nodes[old_root_id]

    from datetime import datetime, timezone
    ts = datetime(2025, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
    task = Task(
        id=str(uuid.uuid4()),
        node=ref.id,
        label="Write post",
        status=TaskStatus.COMPLETE,
        commit="abc123",
        status_changed_at=ts,
    )
    child.tasks[task.id] = task
    save(child)

    result = merge_back(ff, ref.id)

    moved = result.tasks[task.id]
    assert moved.status == TaskStatus.COMPLETE
    assert moved.commit == "abc123"
    assert moved.status_changed_at == ts


# ---------------------------------------------------------------------------
# Move operations (cut/paste)
# ---------------------------------------------------------------------------


def test_move_task_same_file(tmp_path: Path) -> None:
    """Moving a task within the same file updates its parent node."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    folder_a = _add_virtual(ff, root_id, "Folder A")
    folder_b = _add_virtual(ff, root_id, "Folder B")
    task = _add_task_to(ff, folder_a.id, "Task")

    move_task(ff, task.id, ff, folder_b.id)

    assert task.id in ff.tasks
    assert ff.tasks[task.id].node == folder_b.id


def test_move_task_same_file_unknown_task(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="not found"):
        move_task(ff, "nonexistent", ff, ff.root.id)


def test_move_task_same_file_unknown_target(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    task = _add_task_to(ff, ff.root.id, "Task")
    with pytest.raises(OperationError, match="not found"):
        move_task(ff, task.id, ff, "nonexistent")


def test_move_task_cross_file(tmp_path: Path) -> None:
    """Moving a task across files removes from source, adds to target."""
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()

    source = new_file(source_dir / "flan.toml", "source")
    target = new_file(target_dir / "flan.toml", "target")

    folder = _add_virtual(source, source.root.id, "Folder")
    task = _add_task_to(source, folder.id, "Task")
    save(source)
    save(target)

    # Reload both fresh
    source = load(source.path)
    target = load(target.path)

    move_task(source, task.id, target, target.root.id)

    assert task.id not in source.tasks
    assert task.id in target.tasks
    assert target.tasks[task.id].node == target.root.id

    # Verify persistence
    save(source)
    save(target)
    source2 = load(source.path)
    target2 = load(target.path)
    assert task.id not in source2.tasks
    assert task.id in target2.tasks


def test_move_task_cross_file_with_deps_refused(tmp_path: Path) -> None:
    """Cross-file move is refused when it would strand a dependency edge."""
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()

    source = new_file(source_dir / "flan.toml", "source")
    target = new_file(target_dir / "flan.toml", "target")

    task_a = _add_task_to(source, source.root.id, "Task A")
    task_b = _add_task_to(source, source.root.id, "Task B", deps=[task_a.id])
    save(source)
    save(target)

    source = load(source.path)
    target = load(target.path)

    # Moving task_a would strand task_b's dependency on it
    with pytest.raises(BoundaryViolationError):
        move_task(source, task_a.id, target, target.root.id)


def test_move_task_cross_file_dep_on_moving_task_refused(tmp_path: Path) -> None:
    """Cross-file move is refused when the task depends on a staying task."""
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()

    source = new_file(source_dir / "flan.toml", "source")
    target = new_file(target_dir / "flan.toml", "target")

    task_a = _add_task_to(source, source.root.id, "Task A")
    task_b = _add_task_to(source, source.root.id, "Task B", deps=[task_a.id])
    save(source)
    save(target)

    source = load(source.path)
    target = load(target.path)

    # Moving task_b: it depends on task_a which stays behind
    with pytest.raises(BoundaryViolationError):
        move_task(source, task_b.id, target, target.root.id)


def test_move_node_same_file(tmp_path: Path) -> None:
    """Moving a folder within the same file updates its parent."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    folder_a = _add_virtual(ff, root_id, "Folder A")
    folder_b = _add_virtual(ff, root_id, "Folder B")
    child = _add_virtual(ff, folder_a.id, "Child")
    task = _add_task_to(ff, child.id, "Task")

    move_node(ff, folder_a.id, ff, folder_b.id)

    assert ff.nodes[folder_a.id].parent == folder_b.id
    # Child and task still under folder_a
    assert ff.nodes[child.id].parent == folder_a.id
    assert ff.tasks[task.id].node == child.id


def test_move_node_root_refused(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="root"):
        move_node(ff, ff.root.id, ff, ff.root.id)


def test_move_node_into_own_subtree_refused(tmp_path: Path) -> None:
    """Cannot move a folder into its own descendant (cycle prevention)."""
    ff = _make_file(tmp_path)
    root_id = ff.root.id
    folder_a = _add_virtual(ff, root_id, "Folder A")
    folder_b = _add_virtual(ff, folder_a.id, "Folder B")

    with pytest.raises(OperationError, match="own subtree"):
        move_node(ff, folder_a.id, ff, folder_b.id)


def test_move_node_cross_file(tmp_path: Path) -> None:
    """Moving a folder subtree across files moves all descendants."""
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()

    source = new_file(source_dir / "flan.toml", "source")
    target = new_file(target_dir / "flan.toml", "target")

    folder = _add_virtual(source, source.root.id, "Folder")
    child = _add_virtual(source, folder.id, "Child")
    task = _add_task_to(source, child.id, "Task")
    save(source)
    save(target)

    source = load(source.path)
    target = load(target.path)

    move_node(source, folder.id, target, target.root.id)

    # All moved to target
    assert folder.id in target.nodes
    assert child.id in target.nodes
    assert task.id in target.tasks
    assert target.nodes[folder.id].parent == target.root.id
    assert target.nodes[child.id].parent == folder.id
    assert target.tasks[task.id].node == child.id

    # All removed from source
    assert folder.id not in source.nodes
    assert child.id not in source.nodes
    assert task.id not in source.tasks


def test_move_node_cross_file_with_deps_refused(tmp_path: Path) -> None:
    """Cross-file node move is refused when subtree tasks have external deps."""
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()

    source = new_file(source_dir / "flan.toml", "source")
    target = new_file(target_dir / "flan.toml", "target")

    folder = _add_virtual(source, source.root.id, "Folder")
    task_inside = _add_task_to(source, folder.id, "Inside")
    task_outside = _add_task_to(source, source.root.id, "Outside", deps=[task_inside.id])
    save(source)
    save(target)

    source = load(source.path)
    target = load(target.path)

    # Moving folder would strand task_outside's dependency on task_inside
    with pytest.raises(BoundaryViolationError):
        move_node(source, folder.id, target, target.root.id)


def test_move_node_cross_file_path_recomputed(tmp_path: Path) -> None:
    """Real node paths are recomputed relative to the target file's directory."""
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "source" / "sub"
    source_dir.mkdir()
    target_dir.mkdir()

    source = new_file(source_dir / "flan.toml", "source")
    target = new_file(target_dir / "flan.toml", "target")

    # Real inline node with path "sub/projects/website" relative to source_dir
    # Absolute: source_dir/sub/projects/website
    real = _add_real_inline(source, source.root.id, "Website", "sub/projects/website")
    save(source)
    save(target)

    source = load(source.path)
    target = load(target.path)

    # Move from source_dir to source_dir/sub
    # Old absolute: source_dir/sub/projects/website
    # New relative from source_dir/sub: projects/website
    move_node(source, real.id, target, target.root.id)

    assert real.id in target.nodes
    assert target.nodes[real.id].path == "projects/website"


def test_move_node_cross_file_path_outside_region_refused(tmp_path: Path) -> None:
    """Cross-file move is refused when path would fall outside target's region."""
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()

    source = new_file(source_dir / "flan.toml", "source")
    target = new_file(target_dir / "flan.toml", "target")

    # Real inline node with path relative to source_dir
    real = _add_real_inline(source, source.root.id, "Website", "website")
    save(source)
    save(target)

    source = load(source.path)
    target = load(target.path)

    # source_dir/website is NOT under target_dir — should be refused
    with pytest.raises(PlacementError, match="outside"):
        move_node(source, real.id, target, target.root.id)


def test_move_node_cross_file_id_collision_refused(tmp_path: Path) -> None:
    """Cross-file move is refused on ID collision (defensive, impossible with UUIDs)."""
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()

    source = new_file(source_dir / "flan.toml", "source")
    target = new_file(target_dir / "flan.toml", "target")

    # Manually create a node with the same ID in both files
    shared_id = str(uuid.uuid4())
    source.nodes[shared_id] = Node(
        id=shared_id, kind=NodeKind.VIRTUAL, label="A", parent=source.root.id
    )
    target.nodes[shared_id] = Node(
        id=shared_id, kind=NodeKind.VIRTUAL, label="B", parent=target.root.id
    )
    save(source)
    save(target)

    source = load(source.path)
    target = load(target.path)

    with pytest.raises(OperationError, match="collision"):
        move_node(source, shared_id, target, target.root.id)
