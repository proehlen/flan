"""Tests for task authorship and file format versioning."""

import json
import uuid
from pathlib import Path

import pytest

from flan.config import get_user
from flan.model import FlanFile, Node, NodeKind, Task, load, new_file, save
from flan.operations import add_task, spawn_recurrence
from flan.model import RecurrenceUnit
from datetime import date


# ---------------------------------------------------------------------------
# get_user
# ---------------------------------------------------------------------------


def test_get_user_defaults_to_linux_user(isolated_flan_config: Path) -> None:
    """Without a config override, get_user returns the Linux user."""
    import getpass

    assert get_user() == getpass.getuser()


def test_get_user_config_override(isolated_flan_config: Path) -> None:
    """The ``user`` config key overrides the Linux user."""
    isolated_flan_config.write_text(
        json.dumps({"status_command": "", "user": "alice"}), encoding="utf-8"
    )
    assert get_user() == "alice"


def test_get_user_blank_config_falls_back(isolated_flan_config: Path) -> None:
    """A blank ``user`` config value falls back to the Linux user."""
    import getpass

    isolated_flan_config.write_text(
        json.dumps({"status_command": "", "user": "  "}), encoding="utf-8"
    )
    assert get_user() == getpass.getuser()


# ---------------------------------------------------------------------------
# Format version — save/load round-trip
# ---------------------------------------------------------------------------


def test_new_file_has_format_version_1(tmp_path: Path) -> None:
    """Newly created files start at format version 1."""
    ff = new_file(tmp_path / "flan.toml", "test")
    assert ff.format_version == 1


def test_save_writes_format_version(tmp_path: Path) -> None:
    """Saving a v1 file writes the format_version key."""
    path = tmp_path / "flan.toml"
    ff = new_file(path, "test")
    save(ff)
    content = path.read_text()
    assert "format_version = 1" in content


def test_load_reads_format_version(tmp_path: Path) -> None:
    """Loading a file reads the format_version key."""
    path = tmp_path / "flan.toml"
    path.write_text(
        'format_version = 1\n\n[[node]]\nid = "root"\nkind = "root"\nlabel = "test"\n',
        encoding="utf-8",
    )
    ff = load(path)
    assert ff.format_version == 1


def test_load_v0_file_migrates_to_v1(tmp_path: Path, isolated_flan_config: Path) -> None:
    """Loading a v0 file (no format_version) backfills author and bumps to v1."""
    isolated_flan_config.write_text(
        json.dumps({"status_command": "", "user": "peter"}), encoding="utf-8"
    )
    path = tmp_path / "flan.toml"
    root_id = str(uuid.uuid4())
    task_id = str(uuid.uuid4())
    path.write_text(
        f"""[[node]]
id = "{root_id}"
kind = "root"
label = "test"

[[task]]
id = "{task_id}"
node = "{root_id}"
label = "Old task"
""",
        encoding="utf-8",
    )
    ff = load(path)
    assert ff.format_version == 1
    task = ff.tasks[task_id]
    assert task.author == "peter"


def test_load_v0_file_preserves_existing_author(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """Migration doesn't overwrite an author that's already set."""
    isolated_flan_config.write_text(
        json.dumps({"status_command": "", "user": "peter"}), encoding="utf-8"
    )
    path = tmp_path / "flan.toml"
    root_id = str(uuid.uuid4())
    task_id = str(uuid.uuid4())
    path.write_text(
        f"""[[node]]
id = "{root_id}"
kind = "root"
label = "test"

[[task]]
id = "{task_id}"
node = "{root_id}"
label = "Old task"
author = "alice"
""",
        encoding="utf-8",
    )
    ff = load(path)
    assert ff.format_version == 1
    assert ff.tasks[task_id].author == "alice"


def test_load_v1_file_no_migration(tmp_path: Path, isolated_flan_config: Path) -> None:
    """Loading a v1 file doesn't trigger migration."""
    isolated_flan_config.write_text(
        json.dumps({"status_command": "", "user": "peter"}), encoding="utf-8"
    )
    path = tmp_path / "flan.toml"
    root_id = str(uuid.uuid4())
    task_id = str(uuid.uuid4())
    path.write_text(
        f"""format_version = 1

[[node]]
id = "{root_id}"
kind = "root"
label = "test"

[[task]]
id = "{task_id}"
node = "{root_id}"
label = "Task"
author = "alice"
""",
        encoding="utf-8",
    )
    ff = load(path)
    assert ff.format_version == 1
    assert ff.tasks[task_id].author == "alice"


def test_author_round_trip(tmp_path: Path) -> None:
    """Author survives a save/load round-trip."""
    path = tmp_path / "flan.toml"
    ff = new_file(path, "test")
    root_id = ff.root.id
    task = add_task(ff, root_id, "Test task", author="peter")
    save(ff)

    ff2 = load(path)
    assert ff2.tasks[task.id].author == "peter"


def test_author_omitted_when_none(tmp_path: Path) -> None:
    """Author is omitted from TOML when None."""
    path = tmp_path / "flan.toml"
    ff = new_file(path, "test")
    root_id = ff.root.id
    task = Task(id=str(uuid.uuid4()), node=root_id, label="Test", author=None)
    ff.tasks[task.id] = task
    save(ff)
    content = path.read_text()
    assert "author" not in content


# ---------------------------------------------------------------------------
# add_task — author defaults
# ---------------------------------------------------------------------------


def test_add_task_defaults_author_to_current_user(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """add_task sets author to the current user when not specified."""
    isolated_flan_config.write_text(
        json.dumps({"status_command": "", "user": "peter"}), encoding="utf-8"
    )
    ff = new_file(tmp_path / "flan.toml", "test")
    task = add_task(ff, ff.root.id, "Test task")
    assert task.author == "peter"


def test_add_task_explicit_author(tmp_path: Path) -> None:
    """add_task uses the explicit author when provided."""
    ff = new_file(tmp_path / "flan.toml", "test")
    task = add_task(ff, ff.root.id, "Test task", author="alice")
    assert task.author == "alice"


# ---------------------------------------------------------------------------
# spawn_recurrence — author inheritance
# ---------------------------------------------------------------------------


def test_spawn_recurrence_inherits_author(tmp_path: Path) -> None:
    """Recurrence successors inherit the original task's author."""
    ff = new_file(tmp_path / "flan.toml", "test")
    task = add_task(
        ff,
        ff.root.id,
        "Recurring task",
        author="peter",
        begin_date=date(2025, 1, 1),
        recurrence_interval=1,
        recurrence_unit=RecurrenceUnit.WEEKS,
    )
    successor = spawn_recurrence(ff, task.id)
    assert successor is not None
    assert successor.author == "peter"


# ---------------------------------------------------------------------------
# update_task — author preserved
# ---------------------------------------------------------------------------


def test_update_task_preserves_author(tmp_path: Path) -> None:
    """Editing a task doesn't change its author."""
    from flan.operations import update_task

    ff = new_file(tmp_path / "flan.toml", "test")
    task = add_task(ff, ff.root.id, "Test task", author="peter")
    update_task(
        ff,
        task.id,
        label="Updated label",
        description=None,
        target_date=None,
    )
    assert ff.tasks[task.id].author == "peter"
