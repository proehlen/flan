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
    load,
    new_file,
    save,
)
from flan.operations import (
    BoundaryViolationError,
    OperationError,
    PlacementError,
    add_real_folder,
    add_task,
    add_virtual_folder,
    attach_directory,
    delete_task,
    edit_task,
    merge_back,
    split,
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
