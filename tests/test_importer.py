"""Tests for the JSON task import feature."""

import json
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
    assert s.depends_on == ["Other task"]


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
    assert result.warnings == []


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
    assert result.warnings == []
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
    assert result.warnings == []
    assert result.tasks[0].depends_on == [existing.id]


def test_import_dependency_unknown_label_warns(flan_file) -> None:
    specs = parse_import_text(json.dumps([
        {"label": "T", "depends_on": ["Nonexistent"]},
    ]))
    result = import_tasks(flan_file, flan_file.root.id, specs)
    assert len(result.tasks) == 1  # task still imported
    assert result.tasks[0].depends_on == []
    assert len(result.warnings) == 1
    assert "not found" in result.warnings[0]


def test_import_dependency_ambiguous_label_warns(flan_file) -> None:
    """When multiple existing tasks share a label, the dep is skipped."""
    add_task(flan_file, flan_file.root.id, "Duplicate")
    add_task(flan_file, flan_file.root.id, "Duplicate")
    specs = parse_import_text(json.dumps([
        {"label": "T", "depends_on": ["Duplicate"]},
    ]))
    result = import_tasks(flan_file, flan_file.root.id, specs)
    assert result.tasks[0].depends_on == []
    assert len(result.warnings) == 1
    assert "ambiguous" in result.warnings[0]


def test_import_self_dependency_skipped(flan_file) -> None:
    specs = parse_import_text(json.dumps([
        {"label": "Self", "depends_on": ["Self"]},
    ]))
    result = import_tasks(flan_file, flan_file.root.id, specs)
    assert result.tasks[0].depends_on == []
    assert len(result.warnings) == 1
    assert "itself" in result.warnings[0]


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
