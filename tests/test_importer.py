"""Tests for the JSON task import feature."""

import json
import uuid
from pathlib import Path

import pytest

from flan.importer import (
    ImportError,
    import_tasks,
    parse_import_file,
    parse_import_text,
)
from flan.model import TaskStatus, load, new_file, save
from flan.operations import add_task


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def flan_file(tmp_path: Path):
    """A minimal flan file with just a root node."""
    ff = new_file(tmp_path / "flan.toml", "proj")
    save(ff)
    return ff


# ---------------------------------------------------------------------------
# parse_import_text: valid inputs
# ---------------------------------------------------------------------------


def test_parse_minimal_label_only() -> None:
    specs = parse_import_text('[{"label": "Task 1"}]')
    assert len(specs) == 1
    assert specs[0].label == "Task 1"
    assert specs[0].description is None
    assert specs[0].begin_date is None
    assert specs[0].target_date is None
    assert specs[0].assignee is None
    assert specs[0].depends_on == []


def test_parse_all_fields() -> None:
    text = json.dumps([
        {
            "label": "Full task",
            "description": "A description",
            "begin_date": "2025-01-15",
            "target_date": "2025-02-20",
            "assignee": "vibe",
            "author": "claude",
            "depends_on": ["Other task"],
        }
    ])
    specs = parse_import_text(text)
    assert len(specs) == 1
    s = specs[0]
    assert s.label == "Full task"
    assert s.description == "A description"
    assert s.begin_date is not None and s.begin_date.isoformat() == "2025-01-15"
    assert s.target_date is not None and s.target_date.isoformat() == "2025-02-20"
    assert s.assignee == "vibe"
    assert s.author == "claude"
    assert s.depends_on == ["Other task"]


def test_parse_author_field() -> None:
    specs = parse_import_text('[{"label": "Task", "author": "vibe"}]')
    assert specs[0].author == "vibe"


def test_parse_author_absent_defaults_to_none() -> None:
    specs = parse_import_text('[{"label": "Task"}]')
    assert specs[0].author is None


def test_parse_multiple_tasks() -> None:
    specs = parse_import_text('[{"label": "A"}, {"label": "B"}, {"label": "C"}]')
    assert [s.label for s in specs] == ["A", "B", "C"]


def test_parse_empty_array() -> None:
    assert parse_import_text("[]") == []


def test_parse_label_whitespace_trimmed() -> None:
    specs = parse_import_text('[{"label": "  padded  "}]')
    assert specs[0].label == "padded"


def test_parse_null_optional_fields() -> None:
    text = '[{"label": "T", "description": null, "assignee": null}]'
    specs = parse_import_text(text)
    assert specs[0].description is None
    assert specs[0].assignee is None


# ---------------------------------------------------------------------------
# parse_import_text: invalid inputs
# ---------------------------------------------------------------------------


def test_parse_invalid_json() -> None:
    with pytest.raises(ImportError, match="Invalid JSON"):
        parse_import_text("{not json")


def test_parse_not_an_array() -> None:
    with pytest.raises(ImportError, match="Expected a JSON array"):
        parse_import_text('{"label": "T"}')


def test_parse_item_not_an_object() -> None:
    with pytest.raises(ImportError, match="expected an object"):
        parse_import_text('["just a string"]')


def test_parse_missing_label() -> None:
    with pytest.raises(ImportError, match="'label' is required"):
        parse_import_text('[{"description": "no label"}]')


def test_parse_empty_label() -> None:
    with pytest.raises(ImportError, match="'label' is required"):
        parse_import_text('[{"label": ""}]')


def test_parse_whitespace_only_label() -> None:
    with pytest.raises(ImportError, match="'label' is required"):
        parse_import_text('[{"label": "   "}]')


def test_parse_label_not_a_string() -> None:
    with pytest.raises(ImportError, match="'label' is required"):
        parse_import_text('[{"label": 42}]')


def test_parse_invalid_begin_date() -> None:
    with pytest.raises(ImportError, match="invalid date"):
        parse_import_text('[{"label": "T", "begin_date": "not-a-date"}]')


def test_parse_invalid_target_date() -> None:
    with pytest.raises(ImportError, match="invalid date"):
        parse_import_text('[{"label": "T", "target_date": "2025-13-45"}]')


def test_parse_begin_date_not_a_string() -> None:
    with pytest.raises(ImportError, match="must be a string"):
        parse_import_text('[{"label": "T", "begin_date": 20250101}]')


def test_parse_depends_on_not_an_array() -> None:
    with pytest.raises(ImportError, match="'depends_on' must be an array"):
        parse_import_text('[{"label": "T", "depends_on": "other"}]')


def test_parse_depends_on_entry_not_a_string() -> None:
    with pytest.raises(ImportError, match="must be a string"):
        parse_import_text('[{"label": "T", "depends_on": [42]}]')


def test_parse_description_not_a_string() -> None:
    with pytest.raises(ImportError, match="'description' must be a string"):
        parse_import_text('[{"label": "T", "description": 42}]')


def test_parse_uuid_valid() -> None:
    u = str(uuid.uuid4())
    specs = parse_import_text(json.dumps([{"label": "T", "uuid": u}]))
    assert specs[0].uuid == u


def test_parse_uuid_normalized() -> None:
    """UUIDs are normalized to canonical form."""
    specs = parse_import_text(
        '[{"label": "T", "uuid": "A1B2C3D4-E5F6-7890-ABCD-EF1234567890"}]'
    )
    assert specs[0].uuid == "a1b2c3d4-e5f6-7890-abcd-ef1234567890"


def test_parse_uuid_absent() -> None:
    specs = parse_import_text('[{"label": "T"}]')
    assert specs[0].uuid is None


def test_parse_uuid_null() -> None:
    specs = parse_import_text('[{"label": "T", "uuid": null}]')
    assert specs[0].uuid is None


def test_parse_uuid_invalid_format() -> None:
    with pytest.raises(ImportError, match="invalid UUID"):
        parse_import_text('[{"label": "T", "uuid": "not-a-uuid"}]')


def test_parse_uuid_not_a_string() -> None:
    with pytest.raises(ImportError, match="'uuid' must be a string"):
        parse_import_text('[{"label": "T", "uuid": 42}]')


# ---------------------------------------------------------------------------
# parse_import_file
# ---------------------------------------------------------------------------


def test_parse_import_file(tmp_path: Path) -> None:
    p = tmp_path / "tasks.json"
    p.write_text('[{"label": "From file"}]', encoding="utf-8")
    specs = parse_import_file(p)
    assert len(specs) == 1
    assert specs[0].label == "From file"


def test_parse_import_file_missing(tmp_path: Path) -> None:
    with pytest.raises(ImportError, match="Cannot read"):
        parse_import_file(tmp_path / "nonexistent.json")


# ---------------------------------------------------------------------------
# import_tasks
# ---------------------------------------------------------------------------


def test_import_single_task(flan_file) -> None:
    specs = parse_import_text('[{"label": "Imported"}]')
    result = import_tasks(flan_file, flan_file.root.id, specs)
    assert len(result.tasks) == 1
    assert result.tasks[0].label == "Imported"
    assert result.tasks[0].status == TaskStatus.NEW
    assert result.tasks[0].node == flan_file.root.id


def test_import_multiple_tasks(flan_file) -> None:
    specs = parse_import_text('[{"label": "A"}, {"label": "B"}]')
    result = import_tasks(flan_file, flan_file.root.id, specs)
    assert len(result.tasks) == 2
    assert {t.label for t in result.tasks} == {"A", "B"}


def test_import_with_all_fields(flan_file) -> None:
    specs = parse_import_text(json.dumps([{
        "label": "Full",
        "description": "Desc",
        "begin_date": "2025-03-01",
        "target_date": "2025-04-01",
        "assignee": "peter",
    }]))
    result = import_tasks(flan_file, flan_file.root.id, specs)
    t = result.tasks[0]
    assert t.description == "Desc"
    assert t.begin_date is not None and t.begin_date.isoformat() == "2025-03-01"
    assert t.target_date is not None and t.target_date.isoformat() == "2025-04-01"
    assert t.assignee == "peter"


def test_import_unknown_node(flan_file) -> None:
    specs = parse_import_text('[{"label": "T"}]')
    with pytest.raises(ImportError, match="not found"):
        import_tasks(flan_file, "nonexistent-node-id", specs)


# ---------------------------------------------------------------------------
# import_tasks: dependency resolution
# ---------------------------------------------------------------------------


def test_import_dependency_within_batch(flan_file) -> None:
    """Dependencies resolve against other tasks in the same import file."""
    specs = parse_import_text(json.dumps([
        {"label": "Dependent", "depends_on": ["Prerequisite"]},
        {"label": "Prerequisite"},
    ]))
    result = import_tasks(flan_file, flan_file.root.id, specs)
    dependent = next(t for t in result.tasks if t.label == "Dependent")
    prerequisite = next(t for t in result.tasks if t.label == "Prerequisite")
    assert dependent.depends_on == [prerequisite.id]


def test_import_dependency_on_existing_task(flan_file) -> None:
    """Dependencies resolve against tasks already in the file."""
    existing = add_task(flan_file, flan_file.root.id, "Existing task")
    specs = parse_import_text(json.dumps([
        {"label": "New task", "depends_on": ["Existing task"]},
    ]))
    result = import_tasks(flan_file, flan_file.root.id, specs)
    assert result.tasks[0].depends_on == [existing.id]


def test_import_dependency_unknown_label_rejects(flan_file) -> None:
    """Unknown dependency labels reject the entire import."""
    specs = parse_import_text(json.dumps([
        {"label": "T", "depends_on": ["Nonexistent"]},
    ]))
    with pytest.raises(ImportError, match="not found"):
        import_tasks(flan_file, flan_file.root.id, specs)
    # No tasks should have been created
    assert len(flan_file.tasks) == 0


def test_import_dependency_ambiguous_label_rejects(flan_file) -> None:
    """Ambiguous dependency labels reject the entire import."""
    add_task(flan_file, flan_file.root.id, "Duplicate")
    add_task(flan_file, flan_file.root.id, "Duplicate")
    specs = parse_import_text(json.dumps([
        {"label": "T", "depends_on": ["Duplicate"]},
    ]))
    with pytest.raises(ImportError, match="ambiguous"):
        import_tasks(flan_file, flan_file.root.id, specs)
    # Only the two pre-existing tasks should remain
    assert len(flan_file.tasks) == 2


def test_import_self_dependency_rejects(flan_file) -> None:
    """Self-dependencies reject the entire import."""
    specs = parse_import_text(json.dumps([
        {"label": "Self", "depends_on": ["Self"]},
    ]))
    with pytest.raises(ImportError, match="itself"):
        import_tasks(flan_file, flan_file.root.id, specs)
    assert len(flan_file.tasks) == 0


def test_import_batch_dep_takes_precedence_over_existing(flan_file) -> None:
    """A label in the import batch wins over an existing task with that label."""
    existing = add_task(flan_file, flan_file.root.id, "Same label")
    specs = parse_import_text(json.dumps([
        {"label": "T", "depends_on": ["Same label"]},
        {"label": "Same label"},
    ]))
    result = import_tasks(flan_file, flan_file.root.id, specs)
    batch_task = next(t for t in result.tasks if t.label == "Same label")
    dependent = next(t for t in result.tasks if t.label == "T")
    assert dependent.depends_on == [batch_task.id]
    assert dependent.depends_on != [existing.id]


# ---------------------------------------------------------------------------
# import_tasks: explicit UUIDs
# ---------------------------------------------------------------------------


def test_import_with_explicit_uuid(flan_file) -> None:
    """Tasks with an explicit uuid field use that UUID."""
    u = str(uuid.uuid4())
    specs = parse_import_text(json.dumps([{"label": "T", "uuid": u}]))
    result = import_tasks(flan_file, flan_file.root.id, specs)
    assert result.tasks[0].id == u


def test_import_without_uuid_generates_one(flan_file) -> None:
    """Tasks without a uuid field get a generated UUID."""
    specs = parse_import_text('[{"label": "T"}]')
    result = import_tasks(flan_file, flan_file.root.id, specs)
    assert result.tasks[0].id is not None
    # Validate it's a well-formed UUID
    uuid.UUID(result.tasks[0].id)


def test_import_duplicate_uuid_rejects(flan_file) -> None:
    """Importing two tasks with the same explicit UUID rejects the batch."""
    u = str(uuid.uuid4())
    specs = parse_import_text(json.dumps([
        {"label": "A", "uuid": u},
        {"label": "B", "uuid": u},
    ]))
    with pytest.raises(ImportError, match="duplicate uuid"):
        import_tasks(flan_file, flan_file.root.id, specs)
    assert len(flan_file.tasks) == 0


def test_import_uuid_collides_with_existing_task(flan_file) -> None:
    """Importing a task with a UUID that collides with an existing task rejects."""
    existing = add_task(flan_file, flan_file.root.id, "Existing")
    specs = parse_import_text(json.dumps([
        {"label": "New", "uuid": existing.id},
    ]))
    with pytest.raises(ImportError, match="collides"):
        import_tasks(flan_file, flan_file.root.id, specs)
    assert len(flan_file.tasks) == 1  # only the pre-existing task


def test_import_uuid_collides_with_existing_node(flan_file) -> None:
    """Importing a task with a UUID that collides with an existing node rejects."""
    specs = parse_import_text(json.dumps([
        {"label": "New", "uuid": flan_file.root.id},
    ]))
    with pytest.raises(ImportError, match="collides"):
        import_tasks(flan_file, flan_file.root.id, specs)
    assert len(flan_file.tasks) == 0


# ---------------------------------------------------------------------------
# import_tasks: UUID-based dependency resolution
# ---------------------------------------------------------------------------


def test_import_dependency_by_uuid_within_batch(flan_file) -> None:
    """Dependencies can reference other batch tasks by their explicit UUID."""
    dep_uuid = str(uuid.uuid4())
    specs = parse_import_text(json.dumps([
        {"label": "Dependent", "depends_on": [dep_uuid]},
        {"label": "Prerequisite", "uuid": dep_uuid},
    ]))
    result = import_tasks(flan_file, flan_file.root.id, specs)
    dependent = next(t for t in result.tasks if t.label == "Dependent")
    prerequisite = next(t for t in result.tasks if t.label == "Prerequisite")
    assert dependent.depends_on == [prerequisite.id]
    assert prerequisite.id == dep_uuid


def test_import_dependency_by_uuid_on_existing_task(flan_file) -> None:
    """Dependencies can reference existing tasks by their UUID."""
    existing = add_task(flan_file, flan_file.root.id, "Existing task")
    specs = parse_import_text(json.dumps([
        {"label": "New task", "depends_on": [existing.id]},
    ]))
    result = import_tasks(flan_file, flan_file.root.id, specs)
    assert result.tasks[0].depends_on == [existing.id]


def test_import_dependency_by_uuid_unknown_rejects(flan_file) -> None:
    """Unknown UUIDs in depends_on reject the entire import."""
    unknown_uuid = str(uuid.uuid4())
    specs = parse_import_text(json.dumps([
        {"label": "T", "depends_on": [unknown_uuid]},
    ]))
    with pytest.raises(ImportError, match="not found"):
        import_tasks(flan_file, flan_file.root.id, specs)
    assert len(flan_file.tasks) == 0


def test_import_dependency_by_uuid_self_reference_rejects(flan_file) -> None:
    """A task cannot depend on itself by UUID."""
    u = str(uuid.uuid4())
    specs = parse_import_text(json.dumps([
        {"label": "T", "uuid": u, "depends_on": [u]},
    ]))
    with pytest.raises(ImportError, match="itself"):
        import_tasks(flan_file, flan_file.root.id, specs)
    assert len(flan_file.tasks) == 0


def test_import_mixed_label_and_uuid_dependencies(flan_file) -> None:
    """A task can have both label-based and UUID-based dependencies.

    When the same task is referenced both by label and by UUID, the
    dependency is deduplicated.
    """
    existing = add_task(flan_file, flan_file.root.id, "Existing")
    batch_uuid = str(uuid.uuid4())
    specs = parse_import_text(json.dumps([
        {"label": "T", "depends_on": ["Existing", batch_uuid, "BatchTask"]},
        {"label": "BatchTask", "uuid": batch_uuid},
    ]))
    result = import_tasks(flan_file, flan_file.root.id, specs)
    t = next(t for t in result.tasks if t.label == "T")
    batch_task = next(t for t in result.tasks if t.label == "BatchTask")
    # "BatchTask" is referenced by both UUID and label — deduplicated to one entry
    assert len(t.depends_on) == 2
    assert existing.id in t.depends_on
    assert batch_task.id in t.depends_on


def test_import_uuid_takes_precedence_over_label(flan_file) -> None:
    """When a string is a valid UUID, it's treated as a task ID ref, not a label.

    A task whose *label* happens to look like a UUID cannot be referenced
    by that label — the UUID-like string is always interpreted as a task ID.
    """
    # Create an existing task whose label happens to look like a UUID
    uuid_like_label = str(uuid.uuid4())
    add_task(flan_file, flan_file.root.id, uuid_like_label)
    specs = parse_import_text(json.dumps([
        {"label": "T", "depends_on": [uuid_like_label]},
    ]))
    # The UUID-like string is treated as a task ID reference. Since no task
    # has that ID (it's the label, not the ID, of the existing task), the
    # import is rejected.
    with pytest.raises(ImportError, match="not found"):
        import_tasks(flan_file, flan_file.root.id, specs)
    assert len(flan_file.tasks) == 1  # only the pre-existing task


def test_import_uuid_references_task_id_not_label(flan_file) -> None:
    """UUID references match task IDs, so they can reference any existing task."""
    existing = add_task(flan_file, flan_file.root.id, "Some task")
    specs = parse_import_text(json.dumps([
        {"label": "T", "depends_on": [existing.id]},
    ]))
    result = import_tasks(flan_file, flan_file.root.id, specs)
    assert result.tasks[0].depends_on == [existing.id]


# ---------------------------------------------------------------------------
# import_tasks: cycle detection and multi-error reporting
# ---------------------------------------------------------------------------


def test_import_cycle_within_batch_rejects(flan_file) -> None:
    """A dependency cycle within the batch rejects the import."""
    specs = parse_import_text(json.dumps([
        {"label": "A", "depends_on": ["B"]},
        {"label": "B", "depends_on": ["A"]},
    ]))
    with pytest.raises(ImportError, match="cycle"):
        import_tasks(flan_file, flan_file.root.id, specs)
    assert len(flan_file.tasks) == 0


def test_import_cycle_by_uuid_rejects(flan_file) -> None:
    """A dependency cycle via UUID references rejects the import."""
    uuid_a = str(uuid.uuid4())
    uuid_b = str(uuid.uuid4())
    specs = parse_import_text(json.dumps([
        {"label": "A", "uuid": uuid_a, "depends_on": [uuid_b]},
        {"label": "B", "uuid": uuid_b, "depends_on": [uuid_a]},
    ]))
    with pytest.raises(ImportError, match="cycle"):
        import_tasks(flan_file, flan_file.root.id, specs)
    assert len(flan_file.tasks) == 0


def test_import_three_task_cycle_rejects(flan_file) -> None:
    """A three-task dependency cycle rejects the import."""
    specs = parse_import_text(json.dumps([
        {"label": "A", "depends_on": ["B"]},
        {"label": "B", "depends_on": ["C"]},
        {"label": "C", "depends_on": ["A"]},
    ]))
    with pytest.raises(ImportError, match="cycle"):
        import_tasks(flan_file, flan_file.root.id, specs)
    assert len(flan_file.tasks) == 0


def test_import_multiple_errors_all_reported(flan_file) -> None:
    """All validation errors are reported at once, not just the first."""
    specs = parse_import_text(json.dumps([
        {"label": "A", "depends_on": ["Nonexistent1"]},
        {"label": "B", "depends_on": ["Nonexistent2"]},
        {"label": "C", "depends_on": ["C"]},
    ]))
    with pytest.raises(ImportError) as exc_info:
        import_tasks(flan_file, flan_file.root.id, specs)
    msg = str(exc_info.value)
    assert "Nonexistent1" in msg
    assert "Nonexistent2" in msg
    assert "itself" in msg
    assert len(flan_file.tasks) == 0


def test_import_no_tasks_created_on_rejection(flan_file) -> None:
    """When validation fails, zero tasks are added to the file."""
    add_task(flan_file, flan_file.root.id, "Existing")
    assert len(flan_file.tasks) == 1
    specs = parse_import_text(json.dumps([
        {"label": "Good", "depends_on": ["Existing"]},
        {"label": "Bad", "depends_on": ["Nonexistent"]},
    ]))
    with pytest.raises(ImportError):
        import_tasks(flan_file, flan_file.root.id, specs)
    # Only the pre-existing task remains; "Good" was NOT created
    assert len(flan_file.tasks) == 1
    assert "Good" not in [t.label for t in flan_file.tasks.values()]


# ---------------------------------------------------------------------------
# Round-trip: import then save/load
# ---------------------------------------------------------------------------


def test_import_round_trips_through_save_load(flan_file, tmp_path: Path) -> None:
    specs = parse_import_text(json.dumps([
        {"label": "A", "description": "First", "depends_on": ["B"]},
        {"label": "B", "begin_date": "2025-06-01", "assignee": "vibe"},
    ]))
    result = import_tasks(flan_file, flan_file.root.id, specs)
    save(flan_file)

    loaded = load(tmp_path / "flan.toml")
    assert len(loaded.tasks) == 2
    a = next(t for t in loaded.tasks.values() if t.label == "A")
    b = next(t for t in loaded.tasks.values() if t.label == "B")
    assert a.description == "First"
    assert a.depends_on == [b.id]
    assert b.begin_date is not None and b.begin_date.isoformat() == "2025-06-01"
    assert b.assignee == "vibe"


def test_import_round_trips_with_explicit_uuids(flan_file, tmp_path: Path) -> None:
    """Explicit UUIDs and UUID-based dependencies survive save/load."""
    uuid_a = str(uuid.uuid4())
    uuid_b = str(uuid.uuid4())
    specs = parse_import_text(json.dumps([
        {"label": "A", "uuid": uuid_a, "depends_on": [uuid_b]},
        {"label": "B", "uuid": uuid_b},
    ]))
    result = import_tasks(flan_file, flan_file.root.id, specs)
    save(flan_file)

    loaded = load(tmp_path / "flan.toml")
    assert len(loaded.tasks) == 2
    a = loaded.tasks[uuid_a]
    b = loaded.tasks[uuid_b]
    assert a.label == "A"
    assert b.label == "B"
    assert a.depends_on == [uuid_b]
