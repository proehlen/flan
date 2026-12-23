"""Tests for the flan file model — dataclasses, load/save, validation."""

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
    detect_conflicts,
    load,
    new_file,
    save,
    validate,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_root_id() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def sample_virtual_id() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def sample_real_inline_id() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def sample_reference_id() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def sample_task_id() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def sample_flan_file(
    tmp_path: Path,
    sample_root_id: str,
    sample_virtual_id: str,
    sample_real_inline_id: str,
    sample_reference_id: str,
    sample_task_id: str,
) -> FlanFile:
    """A FlanFile covering root, virtual, real-inline, and reference nodes."""
    root = Node(id=sample_root_id, kind=NodeKind.ROOT, label="my-project")
    virtual = Node(
        id=sample_virtual_id,
        kind=NodeKind.VIRTUAL,
        label="Someday",
        parent=sample_root_id,
    )
    real_inline = Node(
        id=sample_real_inline_id,
        kind=NodeKind.REAL,
        label="Website",
        parent=sample_root_id,
        path="website",
        source=Source.INLINE,
    )
    reference = Node(
        id=sample_reference_id,
        kind=NodeKind.REFERENCE,
        label="blog",  # label comes from child file's root, but stored for display
        parent=sample_root_id,
        path="blog",
    )
    task = Task(
        id=sample_task_id,
        node=sample_real_inline_id,
        label="Draft landing page",
        description="First pass at the copy",
        target_date=date(2025, 6, 1),
        depends_on=[],
    )

    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {
        sample_root_id: root,
        sample_virtual_id: virtual,
        sample_real_inline_id: real_inline,
        sample_reference_id: reference,
    }
    ff.tasks = {sample_task_id: task}
    return ff


# ---------------------------------------------------------------------------
# Dataclass tests
# ---------------------------------------------------------------------------


def test_node_kind_values() -> None:
    assert NodeKind.ROOT == "root"
    assert NodeKind.VIRTUAL == "virtual"
    assert NodeKind.REAL == "real"
    assert NodeKind.REFERENCE == "reference"


def test_source_values() -> None:
    assert Source.INLINE == "inline"
    assert Source.FILE == "file"


def test_node_state_values() -> None:
    assert NodeState.OK == "ok"
    assert NodeState.CONFLICT == "conflict"
    assert NodeState.MISSING == "missing"


def test_flan_file_root_property(sample_flan_file: FlanFile, sample_root_id: str) -> None:
    assert sample_flan_file.root.id == sample_root_id


def test_flan_file_children_of(sample_flan_file: FlanFile, sample_root_id: str) -> None:
    children = sample_flan_file.children_of(sample_root_id)
    assert len(children) == 3
    kinds = {n.kind for n in children}
    assert kinds == {NodeKind.VIRTUAL, NodeKind.REAL, NodeKind.REFERENCE}


def test_flan_file_tasks_in(sample_flan_file: FlanFile, sample_real_inline_id: str) -> None:
    tasks = sample_flan_file.tasks_in(sample_real_inline_id)
    assert len(tasks) == 1
    assert tasks[0].label == "Draft landing page"


# ---------------------------------------------------------------------------
# Round-trip load/save tests
# ---------------------------------------------------------------------------


def test_save_and_load_round_trip(sample_flan_file: FlanFile, tmp_path: Path) -> None:
    """Save a FlanFile and load it back; data should be identical."""
    save(sample_flan_file)
    assert sample_flan_file.path.exists()

    loaded = load(sample_flan_file.path)

    assert len(loaded.nodes) == len(sample_flan_file.nodes)
    assert len(loaded.tasks) == len(sample_flan_file.tasks)

    for node_id, orig_node in sample_flan_file.nodes.items():
        loaded_node = loaded.nodes[node_id]
        assert loaded_node.kind == orig_node.kind
        assert loaded_node.label == orig_node.label
        assert loaded_node.parent == orig_node.parent
        assert loaded_node.path == orig_node.path
        assert loaded_node.source == orig_node.source

    for task_id, orig_task in sample_flan_file.tasks.items():
        loaded_task = loaded.tasks[task_id]
        assert loaded_task.node == orig_task.node
        assert loaded_task.label == orig_task.label
        assert loaded_task.description == orig_task.description
        assert loaded_task.target_date == orig_task.target_date
        assert loaded_task.depends_on == orig_task.depends_on


def test_save_produces_valid_toml(sample_flan_file: FlanFile) -> None:
    """Saved file should be parseable as TOML."""
    import tomllib

    save(sample_flan_file)
    with open(sample_flan_file.path, "rb") as f:
        data = tomllib.load(f)

    assert "node" in data
    assert "task" in data
    assert len(data["node"]) == 4
    assert len(data["task"]) == 1


def test_load_nonexistent_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load(tmp_path / "nonexistent" / "flan.toml")


# ---------------------------------------------------------------------------
# Validation tests
# ---------------------------------------------------------------------------


def test_validate_valid_file(sample_flan_file: FlanFile) -> None:
    errors = validate(sample_flan_file)
    assert errors == []


def test_validate_duplicate_ids(tmp_path: Path) -> None:
    dup_id = str(uuid.uuid4())
    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {
        dup_id: Node(id=dup_id, kind=NodeKind.ROOT, label="root"),
    }
    ff.tasks = {
        dup_id: Task(id=dup_id, node=dup_id, label="task"),
    }
    errors = validate(ff)
    assert any("Duplicate ID" in e for e in errors)


def test_validate_no_root(tmp_path: Path) -> None:
    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {
        str(uuid.uuid4()): Node(
            id=str(uuid.uuid4()), kind=NodeKind.VIRTUAL, label="orphan"
        ),
    }
    errors = validate(ff)
    assert any("No root node" in e for e in errors)


def test_validate_multiple_roots(tmp_path: Path) -> None:
    ff = FlanFile(path=tmp_path / "flan.toml")
    id1, id2 = str(uuid.uuid4()), str(uuid.uuid4())
    ff.nodes = {
        id1: Node(id=id1, kind=NodeKind.ROOT, label="root1"),
        id2: Node(id=id2, kind=NodeKind.ROOT, label="root2"),
    }
    errors = validate(ff)
    assert any("Multiple root nodes" in e for e in errors)


def test_validate_root_with_parent(tmp_path: Path) -> None:
    root_id = str(uuid.uuid4())
    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {
        root_id: Node(
            id=root_id, kind=NodeKind.ROOT, label="root", parent=root_id
        ),
    }
    errors = validate(ff)
    assert any("must not have a parent" in e for e in errors)


def test_validate_unknown_parent(tmp_path: Path) -> None:
    root_id = str(uuid.uuid4())
    child_id = str(uuid.uuid4())
    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {
        root_id: Node(id=root_id, kind=NodeKind.ROOT, label="root"),
        child_id: Node(
            id=child_id,
            kind=NodeKind.VIRTUAL,
            label="child",
            parent=str(uuid.uuid4()),  # unknown parent
        ),
    }
    errors = validate(ff)
    assert any("unknown parent" in e for e in errors)


def test_validate_node_cycle(tmp_path: Path) -> None:
    root_id = str(uuid.uuid4())
    a_id = str(uuid.uuid4())
    b_id = str(uuid.uuid4())
    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {
        root_id: Node(id=root_id, kind=NodeKind.ROOT, label="root"),
        a_id: Node(id=a_id, kind=NodeKind.VIRTUAL, label="a", parent=b_id),
        b_id: Node(id=b_id, kind=NodeKind.VIRTUAL, label="b", parent=a_id),
    }
    errors = validate(ff)
    assert any("Cycle detected" in e for e in errors)


def test_validate_task_unknown_node(tmp_path: Path) -> None:
    root_id = str(uuid.uuid4())
    task_id = str(uuid.uuid4())
    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {root_id: Node(id=root_id, kind=NodeKind.ROOT, label="root")}
    ff.tasks = {
        task_id: Task(
            id=task_id, node=str(uuid.uuid4()), label="orphan task"  # unknown node
        ),
    }
    errors = validate(ff)
    assert any("unknown node" in e for e in errors)


def test_validate_cross_file_dependency(tmp_path: Path) -> None:
    root_id = str(uuid.uuid4())
    task_a_id = str(uuid.uuid4())
    task_b_id = str(uuid.uuid4())
    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {root_id: Node(id=root_id, kind=NodeKind.ROOT, label="root")}
    ff.tasks = {
        task_a_id: Task(
            id=task_a_id,
            node=root_id,
            label="Task A",
            depends_on=[task_b_id],  # B doesn't exist in this file
        ),
    }
    errors = validate(ff)
    assert any("cross-file dependencies are not allowed" in e for e in errors)


def test_validate_dependency_cycle(tmp_path: Path) -> None:
    root_id = str(uuid.uuid4())
    task_a_id = str(uuid.uuid4())
    task_b_id = str(uuid.uuid4())
    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {root_id: Node(id=root_id, kind=NodeKind.ROOT, label="root")}
    ff.tasks = {
        task_a_id: Task(
            id=task_a_id, node=root_id, label="A", depends_on=[task_b_id]
        ),
        task_b_id: Task(
            id=task_b_id, node=root_id, label="B", depends_on=[task_a_id]
        ),
    }
    errors = validate(ff)
    assert any("Dependency cycle" in e for e in errors)


def test_validate_real_node_missing_path(tmp_path: Path) -> None:
    root_id = str(uuid.uuid4())
    real_id = str(uuid.uuid4())
    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {
        root_id: Node(id=root_id, kind=NodeKind.ROOT, label="root"),
        real_id: Node(
            id=real_id,
            kind=NodeKind.REAL,
            label="real",
            parent=root_id,
            source=Source.INLINE,
            # missing path
        ),
    }
    errors = validate(ff)
    assert any("must have a path" in e for e in errors)


def test_validate_real_node_missing_source(tmp_path: Path) -> None:
    root_id = str(uuid.uuid4())
    real_id = str(uuid.uuid4())
    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {
        root_id: Node(id=root_id, kind=NodeKind.ROOT, label="root"),
        real_id: Node(
            id=real_id,
            kind=NodeKind.REAL,
            label="real",
            parent=root_id,
            path="somepath",
            # missing source
        ),
    }
    errors = validate(ff)
    assert any("must have a source" in e for e in errors)


def test_validate_virtual_node_with_path(tmp_path: Path) -> None:
    root_id = str(uuid.uuid4())
    virt_id = str(uuid.uuid4())
    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {
        root_id: Node(id=root_id, kind=NodeKind.ROOT, label="root"),
        virt_id: Node(
            id=virt_id,
            kind=NodeKind.VIRTUAL,
            label="virt",
            parent=root_id,
            path="should-not-have-this",
        ),
    }
    errors = validate(ff)
    assert any("must not have a path" in e for e in errors)


def test_validate_reference_node_with_source(tmp_path: Path) -> None:
    root_id = str(uuid.uuid4())
    ref_id = str(uuid.uuid4())
    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {
        root_id: Node(id=root_id, kind=NodeKind.ROOT, label="root"),
        ref_id: Node(
            id=ref_id,
            kind=NodeKind.REFERENCE,
            label="ref",
            parent=root_id,
            path="somepath",
            source=Source.FILE,  # references shouldn't have source
        ),
    }
    errors = validate(ff)
    assert any("must not have a source" in e for e in errors)


def test_load_raises_on_invalid(tmp_path: Path) -> None:
    """load() should raise ValidationError for invalid files."""
    # Write a file with two roots
    root1_id = str(uuid.uuid4())
    root2_id = str(uuid.uuid4())
    toml_content = f"""
[[node]]
id = "{root1_id}"
kind = "root"
label = "root1"

[[node]]
id = "{root2_id}"
kind = "root"
label = "root2"
"""
    path = tmp_path / "flan.toml"
    path.write_text(toml_content)

    with pytest.raises(ValidationError):
        load(path)


# ---------------------------------------------------------------------------
# Conflict detection tests
# ---------------------------------------------------------------------------


def test_detect_conflict_inline_and_child_file(tmp_path: Path) -> None:
    """Inline node + child flan.toml present → CONFLICT state."""
    root_id = str(uuid.uuid4())
    real_id = str(uuid.uuid4())

    # Create the directory structure: tmp_path/website/flan.toml exists
    website_dir = tmp_path / "website"
    website_dir.mkdir()
    (website_dir / "flan.toml").write_text("")

    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {
        root_id: Node(id=root_id, kind=NodeKind.ROOT, label="root"),
        real_id: Node(
            id=real_id,
            kind=NodeKind.REAL,
            label="Website",
            parent=root_id,
            path="website",
            source=Source.INLINE,
        ),
    }

    detect_conflicts(ff)
    assert ff.nodes[real_id].state == NodeState.CONFLICT


def test_detect_no_conflict_inline_no_child(tmp_path: Path) -> None:
    """Inline node with no child flan.toml → OK state."""
    root_id = str(uuid.uuid4())
    real_id = str(uuid.uuid4())

    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {
        root_id: Node(id=root_id, kind=NodeKind.ROOT, label="root"),
        real_id: Node(
            id=real_id,
            kind=NodeKind.REAL,
            label="Website",
            parent=root_id,
            path="website",
            source=Source.INLINE,
        ),
    }

    detect_conflicts(ff)
    assert ff.nodes[real_id].state == NodeState.OK


def test_detect_missing_reference(tmp_path: Path) -> None:
    """Reference node whose child flan.toml is missing → MISSING state."""
    root_id = str(uuid.uuid4())
    ref_id = str(uuid.uuid4())

    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {
        root_id: Node(id=root_id, kind=NodeKind.ROOT, label="root"),
        ref_id: Node(
            id=ref_id,
            kind=NodeKind.REFERENCE,
            label="blog",
            parent=root_id,
            path="blog",  # blog/flan.toml does not exist
        ),
    }

    detect_conflicts(ff)
    assert ff.nodes[ref_id].state == NodeState.MISSING


def test_detect_reference_ok_when_child_exists(tmp_path: Path) -> None:
    """Reference node whose child flan.toml exists → OK state."""
    root_id = str(uuid.uuid4())
    ref_id = str(uuid.uuid4())

    # Create the child file
    blog_dir = tmp_path / "blog"
    blog_dir.mkdir()
    (blog_dir / "flan.toml").write_text("")

    ff = FlanFile(path=tmp_path / "flan.toml")
    ff.nodes = {
        root_id: Node(id=root_id, kind=NodeKind.ROOT, label="root"),
        ref_id: Node(
            id=ref_id,
            kind=NodeKind.REFERENCE,
            label="blog",
            parent=root_id,
            path="blog",
        ),
    }

    detect_conflicts(ff)
    assert ff.nodes[ref_id].state == NodeState.OK


def test_load_sets_conflict_states(tmp_path: Path) -> None:
    """load() should set conflict/missing states on nodes."""
    root_id = str(uuid.uuid4())
    real_id = str(uuid.uuid4())
    ref_id = str(uuid.uuid4())

    # Create child file for the inline node (causing conflict)
    website_dir = tmp_path / "website"
    website_dir.mkdir()
    (website_dir / "flan.toml").write_text("")

    # blog/ has no flan.toml (causing missing for reference)

    toml_content = f"""
[[node]]
id = "{root_id}"
kind = "root"
label = "root"

[[node]]
id = "{real_id}"
parent = "{root_id}"
kind = "real"
label = "Website"
path = "website"
source = "inline"

[[node]]
id = "{ref_id}"
parent = "{root_id}"
kind = "reference"
label = "blog"
path = "blog"
"""
    path = tmp_path / "flan.toml"
    path.write_text(toml_content)

    ff = load(path)
    assert ff.nodes[real_id].state == NodeState.CONFLICT
    assert ff.nodes[ref_id].state == NodeState.MISSING


# ---------------------------------------------------------------------------
# new_file tests
# ---------------------------------------------------------------------------


def test_new_file_creates_root(tmp_path: Path) -> None:
    ff = new_file(tmp_path / "flan.toml", "my-project")
    assert len(ff.nodes) == 1
    assert len(ff.tasks) == 0
    root = ff.root
    assert root.kind == NodeKind.ROOT
    assert root.label == "my-project"
    assert root.parent is None


def test_new_file_round_trip(tmp_path: Path) -> None:
    ff = new_file(tmp_path / "flan.toml", "test-project")
    save(ff)
    loaded = load(ff.path)
    assert loaded.root.label == "test-project"
    assert len(loaded.nodes) == 1
    assert len(loaded.tasks) == 0


# ---------------------------------------------------------------------------
# Task status
# ---------------------------------------------------------------------------


def test_task_status_values() -> None:
    assert TaskStatus.NEW == "new"
    assert TaskStatus.IMPLEMENTED == "implemented"
    assert TaskStatus.COMPLETE == "complete"


def test_task_defaults_to_new(sample_flan_file: FlanFile, sample_task_id: str) -> None:
    task = sample_flan_file.tasks[sample_task_id]
    assert task.status == TaskStatus.NEW
    assert task.commit is None


def test_status_round_trip(tmp_path: Path, sample_flan_file: FlanFile, sample_task_id: str) -> None:
    task = sample_flan_file.tasks[sample_task_id]
    task.status = TaskStatus.IMPLEMENTED
    task.commit = "abc123def456"
    save(sample_flan_file)

    loaded = load(sample_flan_file.path)
    loaded_task = loaded.tasks[sample_task_id]
    assert loaded_task.status == TaskStatus.IMPLEMENTED
    assert loaded_task.commit == "abc123def456"


def test_new_status_not_serialized(tmp_path: Path, sample_flan_file: FlanFile) -> None:
    save(sample_flan_file)
    content = sample_flan_file.path.read_text()
    assert "status" not in content
    assert "commit" not in content


def test_complete_status_round_trip(tmp_path: Path, sample_flan_file: FlanFile, sample_task_id: str) -> None:
    task = sample_flan_file.tasks[sample_task_id]
    task.status = TaskStatus.COMPLETE
    task.commit = "abc123"
    save(sample_flan_file)

    loaded = load(sample_flan_file.path)
    assert loaded.tasks[sample_task_id].status == TaskStatus.COMPLETE


def test_status_changed_at_round_trip(tmp_path: Path, sample_flan_file: FlanFile, sample_task_id: str) -> None:
    """status_changed_at survives save/load."""
    from datetime import datetime, timezone

    ts = datetime(2025, 6, 1, 12, 30, 45, tzinfo=timezone.utc)
    task = sample_flan_file.tasks[sample_task_id]
    task.status = TaskStatus.IMPLEMENTED
    task.status_changed_at = ts
    save(sample_flan_file)

    loaded = load(sample_flan_file.path)
    assert loaded.tasks[sample_task_id].status_changed_at == ts


def test_status_changed_at_absent_when_none(tmp_path: Path, sample_flan_file: FlanFile) -> None:
    """status_changed_at is omitted from TOML when None."""
    save(sample_flan_file)
    content = sample_flan_file.path.read_text()
    assert "status_changed_at" not in content


# ---------------------------------------------------------------------------
# TOML string escaping
# ---------------------------------------------------------------------------


def test_save_escapes_special_characters(tmp_path: Path) -> None:
    ff = new_file(tmp_path / "flan.toml", 'Quoted "root"')
    task = Task(
        id=str(uuid.uuid4()),
        node=ff.root.id,
        label='Say "hi"\nthen exit',
        description="Line one\nLine two\twith tab and \\ backslash",
    )
    ff.tasks[task.id] = task
    save(ff)

    loaded = load(ff.path)
    assert loaded.root.label == 'Quoted "root"'
    loaded_task = loaded.tasks[task.id]
    assert loaded_task.label == 'Say "hi"\nthen exit'
    assert loaded_task.description == "Line one\nLine two\twith tab and \\ backslash"


def test_save_escapes_node_fields(tmp_path: Path) -> None:
    ff = new_file(tmp_path / "flan.toml", "root")
    node = Node(
        id=str(uuid.uuid4()),
        kind=NodeKind.VIRTUAL,
        label='Folder "quoted"',
        parent=ff.root.id,
    )
    ff.nodes[node.id] = node
    save(ff)

    loaded = load(ff.path)
    assert loaded.nodes[node.id].label == 'Folder "quoted"'


# ---------------------------------------------------------------------------
# Begin date / deferred tests
# ---------------------------------------------------------------------------


def test_task_begin_date_round_trip(tmp_path: Path) -> None:
    """begin_date survives a save/load round trip."""
    from datetime import date

    ff = new_file(tmp_path / "flan.toml", "root")
    task = Task(
        id=str(uuid.uuid4()),
        node=ff.root.id,
        label="Deferred task",
        begin_date=date(2999, 1, 1),
        target_date=date(2999, 6, 1),
    )
    ff.tasks[task.id] = task
    save(ff)

    loaded = load(ff.path)
    loaded_task = loaded.tasks[task.id]
    assert loaded_task.begin_date == date(2999, 1, 1)
    assert loaded_task.target_date == date(2999, 6, 1)


def test_task_without_begin_date_round_trip(tmp_path: Path) -> None:
    """Tasks without begin_date omit the field and load as None."""
    ff = new_file(tmp_path / "flan.toml", "root")
    task = Task(id=str(uuid.uuid4()), node=ff.root.id, label="Plain task")
    ff.tasks[task.id] = task
    save(ff)

    # The TOML should not contain a begin_date key for this task.
    import tomllib

    with open(ff.path, "rb") as f:
        data = tomllib.load(f)
    assert "begin_date" not in data["task"][0]

    loaded = load(ff.path)
    assert loaded.tasks[task.id].begin_date is None


def test_is_deferred_no_begin_date() -> None:
    """A task with no begin_date is never deferred."""
    t = Task(id="x", node="n", label="L")
    assert t.is_deferred() is False


def test_is_deferred_future_begin_date() -> None:
    """A begin date after today means deferred."""
    from datetime import date, timedelta

    future = date.today() + timedelta(days=1)
    t = Task(id="x", node="n", label="L", begin_date=future)
    assert t.is_deferred() is True


def test_is_deferred_past_begin_date() -> None:
    """A begin date before today means not deferred."""
    from datetime import date, timedelta

    past = date.today() - timedelta(days=1)
    t = Task(id="x", node="n", label="L", begin_date=past)
    assert t.is_deferred() is False


def test_is_deferred_today() -> None:
    """A begin date of today means not deferred (ready to start)."""
    from datetime import date

    t = Task(id="x", node="n", label="L", begin_date=date.today())
    assert t.is_deferred() is False


def test_is_deferred_with_explicit_today() -> None:
    """is_deferred accepts an explicit 'today' for deterministic testing."""
    from datetime import date

    t = Task(id="x", node="n", label="L", begin_date=date(2025, 6, 15))
    assert t.is_deferred(today=date(2025, 6, 14)) is True
    assert t.is_deferred(today=date(2025, 6, 15)) is False
    assert t.is_deferred(today=date(2025, 6, 16)) is False
