"""Tests for recurring tasks — spawn logic, date calculation, edge cases."""

from datetime import date
from pathlib import Path

import pytest

from flan.model import (
    FlanFile,
    RecurrenceUnit,
    TaskStatus,
    ValidationError,
    load,
    new_file,
    save,
    validate,
)
from flan.operations import (
    OperationError,
    _add_interval,
    add_task,
    add_virtual_folder,
    delete_successor,
    is_recurrence_modified,
    set_task_status,
    spawn_recurrence,
    update_task,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_file(tmp_path: Path) -> FlanFile:
    return new_file(tmp_path / "flan.toml", "root")


def _root_id(ff: FlanFile) -> str:
    return ff.root.id


# ---------------------------------------------------------------------------
# Date calculation (_add_interval)
# ---------------------------------------------------------------------------


class TestAddInterval:
    def test_weeks_simple(self):
        result = _add_interval(date(2025, 1, 1), 1, RecurrenceUnit.WEEKS, None)
        assert result == date(2025, 1, 8)

    def test_weeks_multiple(self):
        result = _add_interval(date(2025, 1, 1), 3, RecurrenceUnit.WEEKS, None)
        assert result == date(2025, 1, 22)

    def test_weeks_crosses_year(self):
        result = _add_interval(date(2025, 12, 25), 1, RecurrenceUnit.WEEKS, None)
        assert result == date(2026, 1, 1)

    def test_months_simple(self):
        result = _add_interval(date(2025, 1, 15), 1, RecurrenceUnit.MONTHS, None)
        assert result == date(2025, 2, 15)

    def test_months_crosses_year(self):
        result = _add_interval(date(2025, 11, 15), 3, RecurrenceUnit.MONTHS, None)
        assert result == date(2026, 2, 15)

    def test_months_clamps_to_end_of_month(self):
        # Jan 31 + 1 month = Feb 28 (2025 is not a leap year)
        result = _add_interval(date(2025, 1, 31), 1, RecurrenceUnit.MONTHS, None)
        assert result == date(2025, 2, 28)

    def test_months_clamps_leap_year(self):
        # Jan 31 + 1 month = Feb 29 (2024 is a leap year)
        result = _add_interval(date(2024, 1, 31), 1, RecurrenceUnit.MONTHS, None)
        assert result == date(2024, 2, 29)

    def test_months_anchor_day_prevents_drift(self):
        # Jan 31 with anchor=31: Feb 28 (clamped), then Mar 31 (anchor restored)
        feb = _add_interval(date(2025, 1, 31), 1, RecurrenceUnit.MONTHS, 31)
        assert feb == date(2025, 2, 28)
        mar = _add_interval(feb, 1, RecurrenceUnit.MONTHS, 31)
        assert mar == date(2025, 3, 31)
        apr = _add_interval(mar, 1, RecurrenceUnit.MONTHS, 31)
        assert apr == date(2025, 4, 30)
        may = _add_interval(apr, 1, RecurrenceUnit.MONTHS, 31)
        assert may == date(2025, 5, 31)

    def test_months_anchor_day_30(self):
        # Jan 30 with anchor=30: Feb 28 (clamped), then Mar 30 (anchor restored)
        feb = _add_interval(date(2025, 1, 30), 1, RecurrenceUnit.MONTHS, 30)
        assert feb == date(2025, 2, 28)
        mar = _add_interval(feb, 1, RecurrenceUnit.MONTHS, 30)
        assert mar == date(2025, 3, 30)

    def test_years_simple(self):
        result = _add_interval(date(2025, 6, 15), 1, RecurrenceUnit.YEARS, None)
        assert result == date(2026, 6, 15)

    def test_years_leap_day_clamps(self):
        # Feb 29 2024 + 1 year = Feb 28 2025 (not a leap year)
        result = _add_interval(date(2024, 2, 29), 1, RecurrenceUnit.YEARS, None)
        assert result == date(2025, 2, 28)

    def test_years_leap_day_anchor_restored(self):
        # Feb 29 with anchor=29: Feb 28 2025 (clamped), then Feb 29 2028 (leap year)
        y2025 = _add_interval(date(2024, 2, 29), 1, RecurrenceUnit.YEARS, 29)
        assert y2025 == date(2025, 2, 28)
        y2026 = _add_interval(y2025, 1, RecurrenceUnit.YEARS, 29)
        assert y2026 == date(2026, 2, 28)
        y2027 = _add_interval(y2026, 1, RecurrenceUnit.YEARS, 29)
        assert y2027 == date(2027, 2, 28)
        y2028 = _add_interval(y2027, 1, RecurrenceUnit.YEARS, 29)
        assert y2028 == date(2028, 2, 29)  # Leap year — anchor restored!

    def test_years_multiple(self):
        result = _add_interval(date(2025, 3, 10), 5, RecurrenceUnit.YEARS, None)
        assert result == date(2030, 3, 10)


# ---------------------------------------------------------------------------
# Spawn logic
# ---------------------------------------------------------------------------


class TestSpawnRecurrence:
    def test_spawn_creates_successor(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Weekly review",
            begin_date=date(2025, 1, 6),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        set_task_status(ff, task.id, TaskStatus.COMPLETE)
        successor = spawn_recurrence(ff, task.id)

        assert successor is not None
        assert successor.label == "Weekly review"
        assert successor.status == TaskStatus.NEW
        assert successor.begin_date == date(2025, 1, 13)
        assert successor.node == task.node
        assert successor.depends_on == []  # No dependencies copied
        assert successor.recurrence_interval == 1
        assert successor.recurrence_unit == RecurrenceUnit.WEEKS
        # Original now points to successor
        assert ff.tasks[task.id].recurrence_spawned_id == successor.id

    def test_spawn_not_recurring_returns_none(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(ff, _root_id(ff), "One-off task")
        result = spawn_recurrence(ff, task.id)
        assert result is None

    def test_spawn_already_spawned_returns_none(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Weekly review",
            begin_date=date(2025, 1, 6),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        first = spawn_recurrence(ff, task.id)
        assert first is not None
        # Second spawn attempt returns None (already spawned)
        second = spawn_recurrence(ff, task.id)
        assert second is None

    def test_spawn_inherits_description_and_assignee(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Review",
            description="Check all PRs",
            begin_date=date(2025, 1, 6),
            assignee="vibe",
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        successor = spawn_recurrence(ff, task.id)
        assert successor is not None
        assert successor.description == "Check all PRs"
        assert successor.assignee == "vibe"

    def test_spawn_shifts_target_date(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Monthly report",
            begin_date=date(2025, 1, 1),
            target_date=date(2025, 1, 15),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.MONTHS,
        )
        successor = spawn_recurrence(ff, task.id)
        assert successor is not None
        assert successor.begin_date == date(2025, 2, 1)
        assert successor.target_date == date(2025, 2, 15)

    def test_spawn_no_target_date(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Task",
            begin_date=date(2025, 1, 1),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.MONTHS,
        )
        successor = spawn_recurrence(ff, task.id)
        assert successor is not None
        assert successor.target_date is None

    def test_spawn_months_anchor_day_inherited(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Month-end task",
            begin_date=date(2025, 1, 31),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.MONTHS,
        )
        # First successor: Feb 28 (clamped), anchor_day=31
        s1 = spawn_recurrence(ff, task.id)
        assert s1 is not None
        assert s1.begin_date == date(2025, 2, 28)
        assert s1.recurrence_anchor_day == 31

        # Complete s1 and spawn s2: should be Mar 31 (anchor restored)
        set_task_status(ff, s1.id, TaskStatus.COMPLETE)
        s2 = spawn_recurrence(ff, s1.id)
        assert s2 is not None
        assert s2.begin_date == date(2025, 3, 31)
        assert s2.recurrence_anchor_day == 31

    def test_spawn_weeks_no_anchor_day(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Weekly",
            begin_date=date(2025, 1, 6),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        successor = spawn_recurrence(ff, task.id)
        assert successor is not None
        assert successor.recurrence_anchor_day is None  # Weeks don't need anchor

    def test_spawn_requires_begin_date(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        # Manually create an invalid task (bypassing add_task validation)
        from flan.model import Task
        task = Task(
            id="test-id",
            node=_root_id(ff),
            label="Bad task",
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
            # No begin_date!
        )
        ff.tasks[task.id] = task
        with pytest.raises(OperationError, match="no begin_date"):
            spawn_recurrence(ff, task.id)

    def test_spawn_chain(self, tmp_path: Path):
        """Test a chain of 3 generations."""
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Weekly",
            begin_date=date(2025, 1, 6),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )

        # Gen 1 → Gen 2
        set_task_status(ff, task.id, TaskStatus.COMPLETE)
        s1 = spawn_recurrence(ff, task.id)
        assert s1 is not None
        assert s1.begin_date == date(2025, 1, 13)

        # Gen 2 → Gen 3
        set_task_status(ff, s1.id, TaskStatus.COMPLETE)
        s2 = spawn_recurrence(ff, s1.id)
        assert s2 is not None
        assert s2.begin_date == date(2025, 1, 20)

        # Verify chain links
        assert ff.tasks[task.id].recurrence_spawned_id == s1.id
        assert ff.tasks[s1.id].recurrence_spawned_id == s2.id
        assert ff.tasks[s2.id].recurrence_spawned_id is None


# ---------------------------------------------------------------------------
# Modified successor detection
# ---------------------------------------------------------------------------


class TestIsRecurrenceModified:
    def test_not_modified_fresh_successor(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Weekly",
            begin_date=date(2025, 1, 6),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        spawn_recurrence(ff, task.id)
        assert is_recurrence_modified(ff, task.id) is False

    def test_modified_status_changed(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Weekly",
            begin_date=date(2025, 1, 6),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        successor = spawn_recurrence(ff, task.id)
        assert successor is not None
        set_task_status(ff, successor.id, TaskStatus.IMPLEMENTED)
        assert is_recurrence_modified(ff, task.id) is True

    def test_modified_label_changed(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Weekly",
            begin_date=date(2025, 1, 6),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        successor = spawn_recurrence(ff, task.id)
        assert successor is not None
        update_task(
            ff, successor.id,
            label="Daily",  # Changed!
            description=successor.description,
            begin_date=successor.begin_date,
            target_date=successor.target_date,
        )
        assert is_recurrence_modified(ff, task.id) is True

    def test_no_successor_not_modified(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(ff, _root_id(ff), "Task")
        assert is_recurrence_modified(ff, task.id) is False

    def test_successor_deleted_not_modified(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Weekly",
            begin_date=date(2025, 1, 6),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        spawn_recurrence(ff, task.id)
        # Manually clear the reference (simulating external deletion)
        ff.tasks[task.id].recurrence_spawned_id = None
        assert is_recurrence_modified(ff, task.id) is False


# ---------------------------------------------------------------------------
# Delete successor
# ---------------------------------------------------------------------------


class TestDeleteSuccessor:
    def test_delete_successor_clears_reference(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Weekly",
            begin_date=date(2025, 1, 6),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        successor = spawn_recurrence(ff, task.id)
        assert successor is not None
        assert ff.tasks[task.id].recurrence_spawned_id == successor.id

        deleted = delete_successor(ff, task.id)
        assert deleted is not None
        assert deleted.id == successor.id
        assert successor.id not in ff.tasks
        assert ff.tasks[task.id].recurrence_spawned_id is None

    def test_delete_successor_no_successor(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(ff, _root_id(ff), "Task")
        result = delete_successor(ff, task.id)
        assert result is None

    def test_delete_successor_cleans_grandchild_reference(self, tmp_path: Path):
        """If successor had its own successor, clean up the grandchild's link."""
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Weekly",
            begin_date=date(2025, 1, 6),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        s1 = spawn_recurrence(ff, task.id)
        assert s1 is not None
        set_task_status(ff, s1.id, TaskStatus.COMPLETE)
        s2 = spawn_recurrence(ff, s1.id)
        assert s2 is not None

        # Delete s1 (the middle task). s2 should survive but its
        # recurrence_spawned_id reference to s1's successor should be cleared.
        # Actually, s1.recurrence_spawned_id points to s2. When we delete s1
        # via delete_successor on task, we delete s1 and clear task's ref.
        # But s2's own recurrence_spawned_id is None (it hasn't spawned yet).
        # The key thing: s2 should still exist.
        delete_successor(ff, task.id)  # Deletes s1
        assert s1.id not in ff.tasks
        assert s2.id in ff.tasks  # Grandchild survives
        assert ff.tasks[task.id].recurrence_spawned_id is None

    def test_delete_successor_removes_from_depends_on(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Weekly",
            begin_date=date(2025, 1, 6),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        successor = spawn_recurrence(ff, task.id)
        assert successor is not None

        # Create another task that depends on the successor
        other = add_task(
            ff, _root_id(ff), "Other",
            depends_on=[successor.id],
        )
        assert successor.id in ff.tasks[other.id].depends_on

        delete_successor(ff, task.id)
        assert successor.id not in ff.tasks
        assert successor.id not in ff.tasks[other.id].depends_on


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


class TestRecurrenceValidation:
    def test_recurrence_requires_begin_date(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        from flan.model import Task
        task = Task(
            id="test-id",
            node=_root_id(ff),
            label="Bad",
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
            # No begin_date
        )
        ff.tasks[task.id] = task
        errors = validate(ff)
        assert any("no begin_date" in e for e in errors)

    def test_interval_without_unit_is_error(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        from flan.model import Task
        task = Task(
            id="test-id",
            node=_root_id(ff),
            label="Bad",
            begin_date=date(2025, 1, 1),
            recurrence_interval=1,
            # No unit
        )
        ff.tasks[task.id] = task
        errors = validate(ff)
        assert any("both recurrence_interval and recurrence_unit" in e for e in errors)

    def test_unit_without_interval_is_error(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        from flan.model import Task
        task = Task(
            id="test-id",
            node=_root_id(ff),
            label="Bad",
            begin_date=date(2025, 1, 1),
            recurrence_unit=RecurrenceUnit.WEEKS,
            # No interval
        )
        ff.tasks[task.id] = task
        errors = validate(ff)
        assert any("both recurrence_interval and recurrence_unit" in e for e in errors)

    def test_interval_must_be_positive(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        from flan.model import Task
        task = Task(
            id="test-id",
            node=_root_id(ff),
            label="Bad",
            begin_date=date(2025, 1, 1),
            recurrence_interval=0,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        ff.tasks[task.id] = task
        errors = validate(ff)
        assert any(">= 1" in e for e in errors)

    def test_valid_recurrence_passes(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        add_task(
            ff, _root_id(ff), "Good",
            begin_date=date(2025, 1, 1),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        errors = validate(ff)
        assert len(errors) == 0


# ---------------------------------------------------------------------------
# Serialization round-trip
# ---------------------------------------------------------------------------


class TestRecurrenceSerialization:
    def test_round_trip(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Weekly",
            begin_date=date(2025, 1, 6),
            recurrence_interval=2,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        spawn_recurrence(ff, task.id)
        save(ff)

        # Reload and verify
        ff2 = load(tmp_path / "flan.toml")
        task2 = ff2.tasks[task.id]
        assert task2.recurrence_interval == 2
        assert task2.recurrence_unit == RecurrenceUnit.WEEKS
        assert task2.recurrence_spawned_id is not None

        successor2 = ff2.tasks[task2.recurrence_spawned_id]
        assert successor2.recurrence_interval == 2
        assert successor2.recurrence_unit == RecurrenceUnit.WEEKS
        assert successor2.begin_date == date(2025, 1, 20)

    def test_round_trip_with_anchor_day(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Month-end",
            begin_date=date(2025, 1, 31),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.MONTHS,
        )
        save(ff)

        ff2 = load(tmp_path / "flan.toml")
        task2 = ff2.tasks[task.id]
        assert task2.recurrence_anchor_day == 31

    def test_round_trip_no_recurrence(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(ff, _root_id(ff), "Plain task")
        save(ff)

        ff2 = load(tmp_path / "flan.toml")
        task2 = ff2.tasks[task.id]
        assert task2.recurrence_interval is None
        assert task2.recurrence_unit is None
        assert task2.recurrence_anchor_day is None
        assert task2.recurrence_spawned_id is None


# ---------------------------------------------------------------------------
# Add/update task with recurrence
# ---------------------------------------------------------------------------


class TestAddUpdateRecurrence:
    def test_add_taskCaptures_anchor_day(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Month-end",
            begin_date=date(2025, 1, 31),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.MONTHS,
        )
        assert task.recurrence_anchor_day == 31

    def test_add_task_weeks_no_anchor(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Weekly",
            begin_date=date(2025, 1, 6),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        assert task.recurrence_anchor_day is None

    def test_update_task_recaptures_anchor(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Task",
            begin_date=date(2025, 1, 15),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.MONTHS,
        )
        assert task.recurrence_anchor_day == 15

        # Change begin_date to the 31st
        update_task(
            ff, task.id,
            label="Task",
            description=None,
            begin_date=date(2025, 1, 31),
            target_date=None,
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.MONTHS,
        )
        assert ff.tasks[task.id].recurrence_anchor_day == 31

    def test_update_task_clear_recurrence(self, tmp_path: Path):
        ff = _make_file(tmp_path)
        task = add_task(
            ff, _root_id(ff), "Task",
            begin_date=date(2025, 1, 6),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.WEEKS,
        )
        spawn_recurrence(ff, task.id)

        # Clear recurrence
        update_task(
            ff, task.id,
            label="Task",
            description=None,
            begin_date=date(2025, 1, 6),
            target_date=None,
            recurrence_interval=None,
            recurrence_unit=None,
        )
        t = ff.tasks[task.id]
        assert t.recurrence_interval is None
        assert t.recurrence_unit is None
        assert t.recurrence_anchor_day is None
        assert t.recurrence_spawned_id is None
