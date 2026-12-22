"""Tests for task assignees and the agent master list."""

import uuid
from pathlib import Path

import pytest

from flan.model import (
    Agent,
    FlanFile,
    Node,
    NodeKind,
    Task,
    TaskStatus,
    ValidationError,
    load,
    new_file,
    save,
    validate,
)
from flan.operations import (
    OperationError,
    add_agent,
    add_task,
    add_virtual_folder,
    merge_back,
    remove_agent,
    rename_agent,
    set_task_assignee,
    split,
    update_task,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_file(tmp_path: Path, label: str = "root") -> FlanFile:
    """Create a minimal flan file with just a root node."""
    return new_file(tmp_path / "flan.toml", label)


# ---------------------------------------------------------------------------
# Model: Agent dataclass and TOML round-trip
# ---------------------------------------------------------------------------


def test_agent_round_trip(tmp_path: Path) -> None:
    """Agents survive a save/load round-trip."""
    ff = _make_file(tmp_path)
    ff.agents["vibe"] = Agent(id="vibe", name="Vibe")
    ff.agents["peter"] = Agent(id="peter", name="Peter (me)")
    save(ff)

    loaded = load(ff.path)
    assert len(loaded.agents) == 2
    assert loaded.agents["vibe"].name == "Vibe"
    assert loaded.agents["peter"].name == "Peter (me)"


def test_task_assignee_round_trip(tmp_path: Path) -> None:
    """Task assignee survives a save/load round-trip."""
    ff = _make_file(tmp_path)
    task = Task(
        id=str(uuid.uuid4()),
        node=ff.root.id,
        label="Test task",
        assignee="vibe",
    )
    ff.tasks[task.id] = task
    save(ff)

    loaded = load(ff.path)
    assert loaded.tasks[task.id].assignee == "vibe"


def test_task_assignee_omitted_when_none(tmp_path: Path) -> None:
    """Assignee is omitted from TOML when None."""
    ff = _make_file(tmp_path)
    task = Task(id=str(uuid.uuid4()), node=ff.root.id, label="Test")
    ff.tasks[task.id] = task
    save(ff)

    content = ff.path.read_text()
    assert "assignee" not in content


def test_agent_omitted_when_empty(tmp_path: Path) -> None:
    """No [[agent]] sections written when the agent list is empty."""
    ff = _make_file(tmp_path)
    save(ff)
    content = ff.path.read_text()
    assert "[[agent]]" not in content


# ---------------------------------------------------------------------------
# Model: Validation
# ---------------------------------------------------------------------------


def test_agent_id_with_brackets_rejected(tmp_path: Path) -> None:
    """Agent IDs containing [ or ] are invalid."""
    ff = _make_file(tmp_path)
    ff.agents["bad[id]"] = Agent(id="bad[id]", name="Bad")
    errors = validate(ff)
    assert any("must not contain" in e for e in errors)


def test_agent_empty_id_rejected(tmp_path: Path) -> None:
    """Agent IDs must be non-empty."""
    ff = _make_file(tmp_path)
    ff.agents[""] = Agent(id="", name="Bad")
    errors = validate(ff)
    assert any("must not be empty" in e for e in errors)


def test_agent_empty_name_rejected(tmp_path: Path) -> None:
    """Agent names must be non-empty."""
    ff = _make_file(tmp_path)
    ff.agents["vibe"] = Agent(id="vibe", name="")
    errors = validate(ff)
    assert any("non-empty name" in e for e in errors)


def test_free_text_assignee_not_validated(tmp_path: Path) -> None:
    """Task assignees are free text — not checked against the agent list."""
    ff = _make_file(tmp_path)
    task = Task(
        id=str(uuid.uuid4()),
        node=ff.root.id,
        label="Test",
        assignee="some-random-value",
    )
    ff.tasks[task.id] = task
    errors = validate(ff)
    assert errors == []


# ---------------------------------------------------------------------------
# Operations: Agent CRUD
# ---------------------------------------------------------------------------


def test_add_agent(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    agent = add_agent(ff, "vibe", "Vibe")
    assert agent.id == "vibe"
    assert agent.name == "Vibe"
    assert ff.agents["vibe"].name == "Vibe"


def test_add_agent_duplicate_rejected(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    add_agent(ff, "vibe", "Vibe")
    with pytest.raises(OperationError, match="already exists"):
        add_agent(ff, "vibe", "Vibe Again")


def test_add_agent_empty_id_rejected(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="must not be empty"):
        add_agent(ff, "", "Vibe")


def test_add_agent_brackets_rejected(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="must not contain"):
        add_agent(ff, "v[i]be", "Vibe")


def test_add_agent_empty_name_rejected(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="name must not be empty"):
        add_agent(ff, "vibe", "")


def test_remove_agent(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    add_agent(ff, "vibe", "Vibe")
    remove_agent(ff, "vibe")
    assert "vibe" not in ff.agents


def test_remove_agent_not_found(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="not found"):
        remove_agent(ff, "nonexistent")


def test_remove_agent_keeps_task_assignee(tmp_path: Path) -> None:
    """Removing an agent does not clear it from tasks."""
    ff = _make_file(tmp_path)
    add_agent(ff, "vibe", "Vibe")
    task = add_task(ff, ff.root.id, "Test", assignee="vibe")
    remove_agent(ff, "vibe")
    assert ff.tasks[task.id].assignee == "vibe"


def test_rename_agent(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    add_agent(ff, "vibe", "Vibe")
    agent = rename_agent(ff, "vibe", "Vibe CLI")
    assert agent.name == "Vibe CLI"
    assert ff.agents["vibe"].name == "Vibe CLI"
    # ID unchanged
    assert agent.id == "vibe"


def test_rename_agent_not_found(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="not found"):
        rename_agent(ff, "nonexistent", "New Name")


# ---------------------------------------------------------------------------
# Operations: Task assignee
# ---------------------------------------------------------------------------


def test_add_task_with_assignee(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    task = add_task(ff, ff.root.id, "Test", assignee="vibe")
    assert task.assignee == "vibe"


def test_update_task_with_assignee(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    task = add_task(ff, ff.root.id, "Test")
    updated = update_task(
        ff, task.id,
        label="Test", description=None, target_date=None,
        assignee="peter",
    )
    assert updated.assignee == "peter"


def test_update_task_clear_assignee(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    task = add_task(ff, ff.root.id, "Test", assignee="vibe")
    updated = update_task(
        ff, task.id,
        label="Test", description=None, target_date=None,
        assignee=None,
    )
    assert updated.assignee is None


def test_set_task_assignee(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    task = add_task(ff, ff.root.id, "Test")
    assert task.assignee is None

    updated = set_task_assignee(ff, task.id, "vibe")
    assert updated.assignee == "vibe"

    updated = set_task_assignee(ff, task.id, None)
    assert updated.assignee is None


def test_set_task_assignee_not_found(tmp_path: Path) -> None:
    ff = _make_file(tmp_path)
    with pytest.raises(OperationError, match="not found"):
        set_task_assignee(ff, "nonexistent", "vibe")


# ---------------------------------------------------------------------------
# Operations: Split and merge-back carry assignee + agents
# ---------------------------------------------------------------------------


def test_split_carries_assignee_and_agents(tmp_path: Path) -> None:
    """Split copies agents to the child and preserves task assignees."""
    ff = _make_file(tmp_path)
    add_agent(ff, "vibe", "Vibe")
    add_agent(ff, "peter", "Peter")

    # Create a real inline folder with a task
    from flan.model import Source
    from flan.operations import add_real_folder

    child_dir = tmp_path / "sub"
    child_dir.mkdir()
    node = add_real_folder(ff, ff.root.id, "sub", child_dir)
    task = add_task(ff, node.id, "Test task", assignee="vibe")

    # Split
    parent, child = split(ff, node.id)

    # Child should have the agents
    assert "vibe" in child.agents
    assert "peter" in child.agents
    # Task should keep its assignee
    assert child.tasks[task.id].assignee == "vibe"


def test_merge_back_merges_agents_and_assignee(tmp_path: Path) -> None:
    """Merge-back merges child agents into parent and preserves assignees."""
    ff = _make_file(tmp_path)
    add_agent(ff, "vibe", "Vibe")

    from flan.operations import add_real_folder

    child_dir = tmp_path / "sub"
    child_dir.mkdir()
    node = add_real_folder(ff, ff.root.id, "sub", child_dir)
    task = add_task(ff, node.id, "Test task", assignee="vibe")

    # Split (child inherits vibe agent)
    parent, child = split(ff, node.id)

    # Add a new agent to the child only
    add_agent(child, "peter", "Peter")
    # Assign a task in the child to peter
    set_task_assignee(child, task.id, "peter")
    from flan.operations import save_file
    save_file(child)

    # Merge back
    merge_back(parent, node.id)

    # Parent should now have both agents
    assert "vibe" in parent.agents
    assert "peter" in parent.agents
    # Task should keep its assignee
    assert parent.tasks[task.id].assignee == "peter"


# ---------------------------------------------------------------------------
# CLI: assignee in output
# ---------------------------------------------------------------------------


def test_cli_show_includes_assignee(tmp_path: Path) -> None:
    """flan show displays the assignee field."""
    from flan.cli import cli_main

    ff = _make_file(tmp_path)
    add_agent(ff, "vibe", "Vibe")
    task = add_task(ff, ff.root.id, "Test task", assignee="vibe")
    save(ff)

    import io
    import contextlib

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli_main(["show", task.id, "--dir", str(tmp_path)])
    assert rc == 0
    output = buf.getvalue()
    assert "Assignee:" in output
    assert "vibe" in output


def test_cli_list_shows_assignee_prefix(tmp_path: Path) -> None:
    """flan list shows [assignee] prefix before the label."""
    from flan.cli import cli_main

    ff = _make_file(tmp_path)
    add_agent(ff, "vibe", "Vibe")
    add_task(ff, ff.root.id, "Test task", assignee="vibe")
    save(ff)

    import io
    import contextlib

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli_main(["list", "--dir", str(tmp_path)])
    assert rc == 0
    output = buf.getvalue()
    assert "[vibe] Test task" in output


def test_cli_show_assignee_json(tmp_path: Path) -> None:
    """flan show --json includes the assignee field."""
    from flan.cli import cli_main

    ff = _make_file(tmp_path)
    task = add_task(ff, ff.root.id, "Test task", assignee="vibe")
    save(ff)

    import io
    import contextlib
    import json

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli_main(["show", task.id, "--dir", str(tmp_path), "--json"])
    assert rc == 0
    data = json.loads(buf.getvalue())
    assert data["assignee"] == "vibe"


def test_cli_list_no_assignee_no_prefix(tmp_path: Path) -> None:
    """flan list shows no prefix for unassigned tasks."""
    from flan.cli import cli_main

    ff = _make_file(tmp_path)
    add_task(ff, ff.root.id, "Test task")
    save(ff)

    import io
    import contextlib

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli_main(["list", "--dir", str(tmp_path)])
    assert rc == 0
    output = buf.getvalue()
    assert "[vibe]" not in output
    assert "Test task" in output
