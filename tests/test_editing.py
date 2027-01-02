"""Headless tests for the Flan editing UI (M5) using Textual's run_test.

Covers the main editing flows: add/edit/delete tasks and folders,
dependency editing via the fuzzy picker (same-file only), write-through
edits to child files, and split / merge-back / attach-directory with
conflict lists shown on refusal.
"""

import uuid
from datetime import date
from pathlib import Path
from typing import Callable

import pytest
from rich.text import Text
from textual.widgets import Input, OptionList, Static, TextArea, Tree
from textual.widgets._tree import TreeNode

from flan.app import DetailPane, FlanApp
from flan.model import FlanFile, Node, NodeKind, Source, Task, TaskStatus, load, save
from flan.modals import (
    NARROW_FORM_MAX_WIDTH,
    ConfirmModal,
    DependencyPickerModal,
    DirectoryPickerModal,
    FolderDeleteModal,
    MessageModal,
    TaskFormModal,
    TextPromptModal,
)
from flan.view import BOUNDARY_MARKER, ViewNode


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


def _walk(node: TreeNode[ViewNode]):
    yield node
    for child in node.children:
        yield from _walk(child)


def _plain(label) -> str:
    return label.plain if isinstance(label, Text) else str(label)


def _tree_labels(tree: Tree) -> list[str]:
    return [_plain(node.label) for node in _walk(tree.root)]


def _find_node(tree: Tree, predicate: Callable[[ViewNode], bool]) -> TreeNode[ViewNode]:
    return next(node for node in _walk(tree.root) if node.data and predicate(node.data))


async def _settle(pilot, rounds: int = 2) -> None:
    """Let deferred callbacks (call_after_refresh) and messages process."""
    for _ in range(rounds):
        await pilot.pause(0.001)


async def _select(pilot, app: FlanApp, predicate: Callable[[ViewNode], bool]) -> None:
    """Move the tree cursor to the first node matching ``predicate``."""
    tree = app.query_one("#tree", Tree)
    node = _find_node(tree, predicate)
    # Expand ancestors so the node is visible before moving the cursor.
    ancestor = node.parent
    while ancestor is not None:
        ancestor.expand()
        ancestor = ancestor.parent
    await _settle(pilot)
    tree.move_cursor(node)
    await _settle(pilot)


async def _fill_task_form(pilot, app: FlanApp, **fields: str) -> None:
    """Fill the open TaskFormModal and submit with Enter."""
    screen = app.screen
    assert isinstance(screen, TaskFormModal)
    for field_id, value in fields.items():
        widget = screen.query_one(f"#{field_id}")
        if isinstance(widget, TextArea):
            widget.text = value
        else:
            widget.value = value
    await pilot.press("enter")
    await _settle(pilot)


async def _fill_prompt(pilot, app: FlanApp, value: str) -> None:
    """Fill the open TextPromptModal and submit with Enter."""
    screen = app.screen
    assert isinstance(screen, TextPromptModal)
    screen.query_one("#input", Input).value = value
    await pilot.press("enter")
    await _settle(pilot)


async def _pick_directory(pilot, app: FlanApp, name: str) -> None:
    """In the open DirectoryPickerModal, navigate into subdirectory ``name``
    with Enter and select it with Ctrl+S."""
    screen = app.screen
    assert isinstance(screen, DirectoryPickerModal)
    option_list = screen.query_one("#options", OptionList)
    for i in range(option_list.option_count):
        option = option_list.get_option_at_index(i)
        if option.id is not None and option.id.endswith(f"/{name}"):
            option_list.highlighted = i
            break
    else:
        raise AssertionError(f"Directory '{name}' not listed in picker")
    await pilot.press("enter")
    await _settle(pilot)
    await pilot.press("ctrl+s")
    await _settle(pilot)


def _message_text(app: FlanApp) -> str:
    """The text of the open MessageModal."""
    screen = app.screen
    assert isinstance(screen, MessageModal)
    content = screen.query_one("#message", Static).content
    return content.plain if isinstance(content, Text) else str(content)


# ---------------------------------------------------------------------------
# Add task
# ---------------------------------------------------------------------------


async def test_add_task_via_ui(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("a")
        await _settle(pilot)
        await _fill_task_form(
            pilot,
            app,
            label="Write docs",
            description="First pass",
            **{"target-date": "2025-06-01"},
        )

        tree = app.query_one("#tree", Tree)
        assert "Write docs" in _tree_labels(tree)

        # Persisted to disk with all fields.
        saved = load(tmp_path / "flan.toml")
        task = next(t for t in saved.tasks.values() if t.label == "Write docs")
        assert task.node == root.id
        assert task.description == "First pass"
        assert task.target_date == date(2025, 6, 1)


async def test_add_task_with_multiline_description(tmp_path: Path) -> None:
    """Description field accepts line breaks and persists them."""
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("a")
        await _settle(pilot)
        await _fill_task_form(
            pilot,
            app,
            label="Write docs",
            description="Line one\nLine two\nLine three",
        )

        saved = load(tmp_path / "flan.toml")
        task = next(t for t in saved.tasks.values() if t.label == "Write docs")
        assert task.description == "Line one\nLine two\nLine three"


async def test_add_task_empty_label_shows_error_and_stays_open(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("a")
        await _settle(pilot)
        await pilot.press("enter")  # submit with empty label
        await _settle(pilot)

        # Modal stays open with an error; nothing saved.
        assert isinstance(app.screen, TaskFormModal)
        assert load(tmp_path / "flan.toml").tasks == {}


async def test_add_task_bad_date_shows_error(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("a")
        await _settle(pilot)
        await _fill_task_form(pilot, app, label="Task", **{"target-date": "not-a-date"})

        assert isinstance(app.screen, TaskFormModal)
        assert load(tmp_path / "flan.toml").tasks == {}


async def test_add_task_escape_cancels(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("a")
        await _settle(pilot)
        await pilot.press("escape")
        await _settle(pilot)

        assert not isinstance(app.screen, TaskFormModal)
        assert load(tmp_path / "flan.toml").tasks == {}


async def test_add_task_ctrl_s_saves(tmp_path: Path) -> None:
    """Ctrl+S in the task form saves and closes, like the directory picker."""
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("a")
        await _settle(pilot)

        screen = app.screen
        assert isinstance(screen, TaskFormModal)
        screen.query_one("#label", Input).value = "Write docs"
        screen.query_one("#description", TextArea).text = "First pass"
        screen.query_one("#target-date", Input).value = "2025-06-01"
        await pilot.press("ctrl+s")
        await _settle(pilot)

        assert not isinstance(app.screen, TaskFormModal)

        saved = load(tmp_path / "flan.toml")
        task = next(t for t in saved.tasks.values() if t.label == "Write docs")
        assert task.node == root.id
        assert task.description == "First pass"
        assert task.target_date == date(2025, 6, 1)


async def test_add_task_ctrl_s_empty_label_shows_error(tmp_path: Path) -> None:
    """Ctrl+S with an empty label shows an error and keeps the modal open."""
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("a")
        await _settle(pilot)
        await pilot.press("ctrl+s")  # submit with empty label
        await _settle(pilot)

        # Modal stays open with an error; nothing saved.
        assert isinstance(app.screen, TaskFormModal)
        assert load(tmp_path / "flan.toml").tasks == {}


# ---------------------------------------------------------------------------
# Task form layouts
# ---------------------------------------------------------------------------


async def _open_task_form(pilot, app: FlanApp) -> TaskFormModal:
    """Open the add-task form and return the modal screen."""
    await _settle(pilot)
    await pilot.press("a")
    await _settle(pilot)
    screen = app.screen
    assert isinstance(screen, TaskFormModal)
    return screen


async def test_task_form_narrow_layout(tmp_path: Path) -> None:
    """At the threshold width the form keeps the single-column layout with
    shared rows, and the description is one row taller than the original 6."""
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(NARROW_FORM_MAX_WIDTH, 40)) as pilot:
        screen = await _open_task_form(pilot, app)
        assert not screen.has_class("wide")

        description = screen.query_one("#description", TextArea)
        assert description.region.height == 7

        # Begin/Target share a row; Status/Assigned to share a row;
        # Save/Cancel share a row.
        begin = screen.query_one("#begin-date").region
        target = screen.query_one("#target-date").region
        assert begin.y == target.y
        assert begin.x < target.x
        status = screen.query_one("#status").region
        assignee = screen.query_one("#assignee").region
        assert status.y == assignee.y
        assert status.x < assignee.x
        save = screen.query_one("#save").region
        cancel = screen.query_one("#cancel").region
        assert save.y == cancel.y
        assert save.x < cancel.x

        # Single column: every field starts at the same left edge.
        label = screen.query_one("#label").region
        assert begin.x == label.x == status.x == save.x


async def test_task_form_wide_layout(tmp_path: Path) -> None:
    """Above the threshold the form uses two columns: label and an expanding
    description on the left; every other field and the buttons stacked one
    per row on the right."""
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open_task_form(pilot, app)
        assert screen.has_class("wide")

        left = screen.query_one("#left-column").region
        right = screen.query_one("#right-column").region
        # Side by side: same top row, right column right of the left column.
        assert left.y == right.y
        assert right.x >= left.x + left.width

        # Right column: each field and button on its own row, in form order.
        rows = [
            screen.query_one(sel).region
            for sel in (
                "#begin-date",
                "#target-date",
                "#status",
                "#assignee",
                "#save",
                "#cancel",
            )
        ]
        ys = [r.y for r in rows]
        assert ys == sorted(ys)
        assert len(set(ys)) == len(ys)  # no two share a row
        for r in rows:
            assert r.x >= right.x  # all inside the right column
        # Buttons stacked vertically at the same left edge.
        assert rows[4].x == rows[5].x

        # The description expands to fill the left column's vertical space
        # (everything below the label field, minus its 1-row bottom margin).
        description = screen.query_one("#description", TextArea).region
        assert description.height > 7
        assert description.x == left.x
        assert description.bottom == left.bottom - 1


async def test_task_form_layout_boundary(tmp_path: Path) -> None:
    """One column above the threshold is wide; the threshold itself is narrow."""
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(NARROW_FORM_MAX_WIDTH + 1, 40)) as pilot:
        screen = await _open_task_form(pilot, app)
        assert screen.has_class("wide")

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(NARROW_FORM_MAX_WIDTH, 40)) as pilot:
        screen = await _open_task_form(pilot, app)
        assert not screen.has_class("wide")


async def test_task_form_resize_switches_layout_live(tmp_path: Path) -> None:
    """Resizing the terminal toggles the form layout in both directions."""
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open_task_form(pilot, app)
        assert screen.has_class("wide")

        await pilot.resize_terminal(NARROW_FORM_MAX_WIDTH, 40)
        await _settle(pilot)
        assert not screen.has_class("wide")
        assert screen.query_one("#description", TextArea).region.height == 7
        begin = screen.query_one("#begin-date").region
        target = screen.query_one("#target-date").region
        assert begin.y == target.y

        await pilot.resize_terminal(120, 40)
        await _settle(pilot)
        assert screen.has_class("wide")
        begin = screen.query_one("#begin-date").region
        target = screen.query_one("#target-date").region
        assert begin.y < target.y


async def test_task_form_wide_layout_saves(tmp_path: Path) -> None:
    """The wide layout still submits correctly (all widget ids unchanged)."""
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await _open_task_form(pilot, app)
        await _fill_task_form(
            pilot,
            app,
            label="Write docs",
            description="First pass",
            **{"begin-date": "2025-06-01", "target-date": "2025-06-02"},
        )

        saved = load(tmp_path / "flan.toml")
        task = next(t for t in saved.tasks.values() if t.label == "Write docs")
        assert task.node == root.id
        assert task.description == "First pass"
        assert task.begin_date == date(2025, 6, 1)
        assert task.target_date == date(2025, 6, 2)


# ---------------------------------------------------------------------------
# Add folders
# ---------------------------------------------------------------------------


async def test_add_virtual_folder_via_ui(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("f")
        await _settle(pilot)
        await _fill_prompt(pilot, app, "Someday")

        tree = app.query_one("#tree", Tree)
        assert any("Someday" in l for l in _tree_labels(tree))
        saved = load(tmp_path / "flan.toml")
        node = next(n for n in saved.nodes.values() if n.label == "Someday")
        assert node.kind == NodeKind.VIRTUAL
        assert node.parent == root.id


async def test_add_real_folder_inline_via_ui(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])
    (tmp_path / "website").mkdir()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("F")
        await _settle(pilot)
        # Directory picker directly; the directory name becomes the label.
        await _pick_directory(pilot, app, "website")

        saved = load(tmp_path / "flan.toml")
        node = next(n for n in saved.nodes.values() if n.label == "website")
        assert node.kind == NodeKind.REAL
        assert node.source == Source.INLINE
        assert node.path == "website"


async def test_add_real_folder_adopts_existing_file_via_ui(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])
    child_root = _root("Existing")
    _write_flan(tmp_path / "existing" / "flan.toml", [child_root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("F")
        await _settle(pilot)
        await _pick_directory(pilot, app, "existing")

        saved = load(tmp_path / "flan.toml")
        node = next(n for n in saved.nodes.values() if n.kind == NodeKind.REFERENCE)
        assert node.path == "existing"
        # Read-through: the tree shows the child root's label with a marker.
        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        assert any(BOUNDARY_MARKER in l and "Existing" in l for l in labels)


async def test_add_real_folder_own_directory_cycle_refused_via_ui(
    tmp_path: Path,
) -> None:
    """Ctrl+S on the file's own directory must not save a self-reference."""
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("F")
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, DirectoryPickerModal)

        # The picker starts in the flan file's own directory. Selecting it
        # directly must be refused before anything is written to disk.
        await pilot.press("ctrl+s")
        await _settle(pilot)

        assert "reference cycle" in _message_text(app).lower()
        saved = load(tmp_path / "flan.toml")
        assert set(saved.nodes) == {root.id}


# ---------------------------------------------------------------------------
# Directory picker
# ---------------------------------------------------------------------------


def _picker_prompts(screen: DirectoryPickerModal) -> list[str]:
    """The option prompts currently shown in a DirectoryPickerModal."""
    option_list = screen.query_one("#options", OptionList)
    return [
        str(option_list.get_option_at_index(i).prompt)
        for i in range(option_list.option_count)
    ]


async def _open_picker(pilot, app: FlanApp) -> DirectoryPickerModal:
    """Press F and return the open DirectoryPickerModal."""
    await _settle(pilot)
    await pilot.press("F")
    await _settle(pilot)
    screen = app.screen
    assert isinstance(screen, DirectoryPickerModal)
    return screen


async def test_directory_picker_focus_and_vim_navigation(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])
    (tmp_path / "alpha").mkdir()
    (tmp_path / "beta").mkdir()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        screen = await _open_picker(pilot, app)
        option_list = screen.query_one("#options", OptionList)

        # The list is focused on open, so j/k work right away.
        assert option_list.has_focus
        assert _picker_prompts(screen) == ["../", "alpha/", "beta/"]
        assert option_list.highlighted == 0

        await pilot.press("j")
        await _settle(pilot)
        assert option_list.highlighted == 1
        await pilot.press("j")
        await _settle(pilot)
        assert option_list.highlighted == 2
        # Clamped at the last option.
        await pilot.press("j")
        await _settle(pilot)
        assert option_list.highlighted == 2
        await pilot.press("k")
        await _settle(pilot)
        assert option_list.highlighted == 1


async def test_directory_picker_enter_navigates_and_dotdot_goes_up(
    tmp_path: Path,
) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])
    (tmp_path / "beta").mkdir()
    (tmp_path / "beta" / "inner").mkdir()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        screen = await _open_picker(pilot, app)
        option_list = screen.query_one("#options", OptionList)

        # Enter on "beta/" navigates into it.
        option_list.highlighted = 1
        await pilot.press("enter")
        await _settle(pilot)
        assert _picker_prompts(screen) == ["../", "inner/"]
        assert str(tmp_path / "beta") in str(
            screen.query_one("#current-path", Static).content
        )

        # Enter on ".." (highlighted first after rebuild) goes back up.
        assert option_list.highlighted == 0
        await pilot.press("enter")
        await _settle(pilot)
        assert _picker_prompts(screen) == ["../", "beta/"]


async def test_directory_picker_hidden_directories_toggle(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])
    (tmp_path / "visible").mkdir()
    (tmp_path / ".secret").mkdir()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        screen = await _open_picker(pilot, app)

        # Hidden dot-directories are excluded by default.
        assert _picker_prompts(screen) == ["../", "visible/"]

        await pilot.press("ctrl+h")
        await _settle(pilot)
        assert _picker_prompts(screen) == ["../", ".secret/", "visible/"]

        await pilot.press("ctrl+h")
        await _settle(pilot)
        assert _picker_prompts(screen) == ["../", "visible/"]


async def test_directory_picker_escape_cancels(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])
    (tmp_path / "website").mkdir()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _open_picker(pilot, app)
        await pilot.press("escape")
        await _settle(pilot)

        # No folder was added.
        saved = load(tmp_path / "flan.toml")
        assert len(saved.nodes) == 1


# ---------------------------------------------------------------------------
# Edit and delete
# ---------------------------------------------------------------------------


async def test_edit_task_via_ui(tmp_path: Path) -> None:
    root = _root("my-project")
    task = _task("Old label", root.id, description="old")
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task)
        await pilot.press("e")
        await _settle(pilot)

        # Form is prefilled.
        screen = app.screen
        assert isinstance(screen, TaskFormModal)
        assert screen.query_one("#label", Input).value == "Old label"

        await _fill_task_form(pilot, app, label="New label", description="new desc")

        saved = load(tmp_path / "flan.toml")
        updated = saved.tasks[task.id]
        assert updated.label == "New label"
        assert updated.description == "new desc"
        assert updated.target_date is None  # cleared


async def test_edit_task_status_via_form(tmp_path: Path) -> None:
    """The edit form shows the current status and allows changing it."""
    from textual.widgets import Select

    from flan.model import TaskStatus

    root = _root("my-project")
    task = _task("My task", root.id, status=TaskStatus.IMPLEMENTED, commit="abc123")
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task)
        await pilot.press("e")
        await _settle(pilot)

        screen = app.screen
        assert isinstance(screen, TaskFormModal)
        # Status field is prefilled with the current status.
        assert screen.query_one("#status", Select).value == TaskStatus.IMPLEMENTED

        # Change status to complete via the Select widget.
        screen.query_one("#status", Select).value = TaskStatus.COMPLETE
        await pilot.press("enter")
        await _settle(pilot)

        saved = load(tmp_path / "flan.toml")
        assert saved.tasks[task.id].status == TaskStatus.COMPLETE
        # Commit is preserved when moving to complete.
        assert saved.tasks[task.id].commit == "abc123"


async def test_edit_task_reset_status_to_new_preserves_commit(tmp_path: Path) -> None:
    """Resetting status to 'new' via the edit form preserves the commit."""
    from textual.widgets import Select

    from flan.model import TaskStatus

    root = _root("my-project")
    task = _task("My task", root.id, status=TaskStatus.IMPLEMENTED, commit="abc123")
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task)
        await pilot.press("e")
        await _settle(pilot)

        screen = app.screen
        assert isinstance(screen, TaskFormModal)
        screen.query_one("#status", Select).value = TaskStatus.NEW
        await pilot.press("enter")
        await _settle(pilot)

        saved = load(tmp_path / "flan.toml")
        assert saved.tasks[task.id].status == TaskStatus.NEW
        assert saved.tasks[task.id].commit == "abc123"


async def test_edit_task_commit_via_form(tmp_path: Path) -> None:
    """The edit form prefills the commit hash and saves a changed one."""
    root = _root("my-project")
    task = _task("My task", root.id, status=TaskStatus.IMPLEMENTED, commit="abc123")
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task)
        await pilot.press("e")
        await _settle(pilot)

        screen = app.screen
        assert isinstance(screen, TaskFormModal)
        # Commit field is prefilled with the current hash.
        assert screen.query_one("#commit", Input).value == "abc123"

        await _fill_task_form(pilot, app, commit="def456")

        saved = load(tmp_path / "flan.toml")
        assert saved.tasks[task.id].commit == "def456"
        # Status is untouched by a commit-only edit.
        assert saved.tasks[task.id].status == TaskStatus.IMPLEMENTED


async def test_edit_task_commit_cleared_via_form(tmp_path: Path) -> None:
    """Clearing the commit field removes the recorded hash."""
    root = _root("my-project")
    task = _task("My task", root.id, status=TaskStatus.IMPLEMENTED, commit="abc123")
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task)
        await pilot.press("e")
        await _settle(pilot)

        await _fill_task_form(pilot, app, commit="")

        saved = load(tmp_path / "flan.toml")
        assert saved.tasks[task.id].commit is None


async def test_edit_task_status_and_commit_together(tmp_path: Path) -> None:
    """Changing status and commit in one submit applies both."""
    from textual.widgets import Select

    root = _root("my-project")
    task = _task("My task", root.id, status=TaskStatus.IMPLEMENTED, commit="abc123")
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task)
        await pilot.press("e")
        await _settle(pilot)

        screen = app.screen
        assert isinstance(screen, TaskFormModal)
        screen.query_one("#status", Select).value = TaskStatus.COMPLETE
        await _fill_task_form(pilot, app, commit="def456")

        saved = load(tmp_path / "flan.toml")
        assert saved.tasks[task.id].status == TaskStatus.COMPLETE
        assert saved.tasks[task.id].commit == "def456"


async def test_task_form_commit_shares_row_with_session_id(tmp_path: Path) -> None:
    """Commit pairs with AI session ID on one row in both layouts, so the
    commit field adds no height to the form."""
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    for size in ((NARROW_FORM_MAX_WIDTH, 40), (120, 40)):
        app = FlanApp(start=tmp_path)
        async with app.run_test(size=size) as pilot:
            screen = await _open_task_form(pilot, app)
            commit = screen.query_one("#commit").region
            session = screen.query_one("#session-id").region
            assert commit.y == session.y
            assert commit.x < session.x


async def test_add_task_with_commit_via_form(tmp_path: Path) -> None:
    """A commit hash can be recorded when adding a task via the form."""
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("a")
        await _settle(pilot)
        await _fill_task_form(pilot, app, label="Write docs", commit="abc123")

        saved = load(tmp_path / "flan.toml")
        task = next(t for t in saved.tasks.values() if t.label == "Write docs")
        assert task.commit == "abc123"
        assert task.status == TaskStatus.NEW


async def test_rename_folder_via_ui(tmp_path: Path) -> None:
    root = _root("my-project")
    folder = _virtual("Old name", root.id)
    _write_flan(tmp_path / "flan.toml", [root, folder])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: not v.is_task and v.label == "Old name")
        await pilot.press("e")
        await _settle(pilot)
        await _fill_prompt(pilot, app, "New name")

        saved = load(tmp_path / "flan.toml")
        assert saved.nodes[folder.id].label == "New name"


async def test_delete_task_via_ui(tmp_path: Path) -> None:
    root = _root("my-project")
    task = _task("Doomed", root.id)
    keeper = _task("Keeper", root.id, depends_on=[task.id])
    _write_flan(tmp_path / "flan.toml", [root], [task, keeper])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task and v.label == "Doomed")
        await pilot.press("d")
        await _settle(pilot)

        assert isinstance(app.screen, ConfirmModal)
        await pilot.click("#yes")
        await _settle(pilot)

        saved = load(tmp_path / "flan.toml")
        assert task.id not in saved.tasks
        assert keeper.id in saved.tasks
        # Dependency on the deleted task is scrubbed.
        assert saved.tasks[keeper.id].depends_on == []
        tree = app.query_one("#tree", Tree)
        assert "Doomed" not in _tree_labels(tree)


async def test_delete_task_focuses_parent_folder(tmp_path: Path) -> None:
    """After deleting a task, the cursor lands on its parent folder."""
    root = _root("my-project")
    folder = _virtual("Folder", root.id)
    task = _task("Doomed", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task)
        await pilot.press("d")
        await _settle(pilot)

        assert isinstance(app.screen, ConfirmModal)
        await pilot.click("#yes")
        await _settle(pilot)

        assert task.id not in load(tmp_path / "flan.toml").tasks
        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == folder.id


async def test_delete_task_cancel_keeps_task(tmp_path: Path) -> None:
    root = _root("my-project")
    task = _task("Doomed", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task)
        await pilot.press("d")
        await _settle(pilot)
        await pilot.click("#no")
        await _settle(pilot)

        assert task.id in load(tmp_path / "flan.toml").tasks


async def test_delete_folder_removes_subtree_via_ui(tmp_path: Path) -> None:
    root = _root("my-project")
    folder = _virtual("Someday", root.id)
    nested = _virtual("Nested", folder.id)
    task = _task("Someday task", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder, nested], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: not v.is_task and v.label == "Someday")
        await pilot.press("d")
        await _settle(pilot)

        assert isinstance(app.screen, FolderDeleteModal)
        await pilot.click("#delete")
        await _settle(pilot)

        saved = load(tmp_path / "flan.toml")
        assert folder.id not in saved.nodes
        assert nested.id not in saved.nodes
        assert task.id not in saved.tasks
        assert root.id in saved.nodes


async def test_delete_folder_focuses_parent_folder(tmp_path: Path) -> None:
    """After deleting a nested folder, the cursor lands on its parent."""
    root = _root("my-project")
    folder = _virtual("Parent", root.id)
    nested = _virtual("Nested", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder, nested], [])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: not v.is_task and v.label == "Nested")
        await pilot.press("d")
        await _settle(pilot)

        assert isinstance(app.screen, FolderDeleteModal)
        await pilot.click("#delete")
        await _settle(pilot)

        assert nested.id not in load(tmp_path / "flan.toml").nodes
        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == folder.id


async def test_delete_task_focuses_next_sibling(tmp_path: Path) -> None:
    """After deleting a task, the cursor lands on the next sibling."""
    root = _root("my-project")
    folder = _virtual("Folder", root.id)
    task_a = _task("A", folder.id)
    task_b = _task("B", folder.id)
    task_c = _task("C", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task_a, task_b, task_c])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task and v.label == "B")
        await pilot.press("d")
        await _settle(pilot)

        assert isinstance(app.screen, ConfirmModal)
        await pilot.click("#yes")
        await _settle(pilot)

        assert task_b.id not in load(tmp_path / "flan.toml").tasks
        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == task_c.id


async def test_delete_task_focuses_previous_sibling(tmp_path: Path) -> None:
    """Deleting the last task in a folder lands the cursor on the previous
    sibling."""
    root = _root("my-project")
    folder = _virtual("Folder", root.id)
    task_a = _task("A", folder.id)
    task_b = _task("B", folder.id)
    task_c = _task("C", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task_a, task_b, task_c])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task and v.label == "C")
        await pilot.press("d")
        await _settle(pilot)

        assert isinstance(app.screen, ConfirmModal)
        await pilot.click("#yes")
        await _settle(pilot)

        assert task_c.id not in load(tmp_path / "flan.toml").tasks
        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == task_b.id


async def test_delete_folder_focuses_next_sibling(tmp_path: Path) -> None:
    """After deleting a folder, the cursor lands on the next sibling."""
    root = _root("my-project")
    folder_a = _virtual("A", root.id)
    folder_b = _virtual("B", root.id)
    folder_c = _virtual("C", root.id)
    _write_flan(
        tmp_path / "flan.toml", [root, folder_a, folder_b, folder_c], []
    )

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: not v.is_task and v.label == "B")
        await pilot.press("d")
        await _settle(pilot)

        assert isinstance(app.screen, FolderDeleteModal)
        await pilot.click("#delete")
        await _settle(pilot)

        assert folder_b.id not in load(tmp_path / "flan.toml").nodes
        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == folder_c.id


async def test_delete_completed_task_skips_vanished_show_more(
    tmp_path: Path,
) -> None:
    """When the next sibling is the 'show more' node and it vanishes after
    the delete, the cursor falls back to the previous sibling."""
    root = _root("my-project")
    folder = _virtual("Folder", root.id)
    tasks = [
        _task(f"C{i}", folder.id, status=TaskStatus.COMPLETE) for i in range(1, 7)
    ]
    _write_flan(tmp_path / "flan.toml", [root, folder], tasks)

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        # Six completed tasks: five shown plus a "show more" node after them.
        await _select(pilot, app, lambda v: v.is_task and v.label == "C5")
        await pilot.press("d")
        await _settle(pilot)

        assert isinstance(app.screen, ConfirmModal)
        await pilot.click("#yes")
        await _settle(pilot)

        # Five completed tasks remain, so the "show more" node is gone; the
        # cursor lands on the previous sibling (C4), not the root.
        tree = app.query_one("#tree", Tree)
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.id == tasks[3].id


async def test_dissolve_folder_via_ui(tmp_path: Path) -> None:
    """Dissolve reparents children and tasks, then removes the folder."""
    root = _root("my-project")
    folder = _virtual("Someday", root.id)
    nested = _virtual("Nested", folder.id)
    task = _task("Someday task", folder.id)
    nested_task = _task("Nested task", nested.id)
    _write_flan(
        tmp_path / "flan.toml",
        [root, folder, nested],
        [task, nested_task],
    )

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: not v.is_task and v.label == "Someday")
        await pilot.press("d")
        await _settle(pilot)

        assert isinstance(app.screen, FolderDeleteModal)
        await pilot.click("#dissolve")
        await _settle(pilot)

        saved = load(tmp_path / "flan.toml")
        # Folder is gone
        assert folder.id not in saved.nodes
        # Child reparented to root
        assert nested.id in saved.nodes
        assert saved.nodes[nested.id].parent == root.id
        # Direct task moved to root
        assert saved.tasks[task.id].node == root.id
        # Nested task still under nested folder
        assert saved.tasks[nested_task.id].node == nested.id
        assert root.id in saved.nodes


async def test_dissolve_folder_cancel_keeps_folder(tmp_path: Path) -> None:
    """Cancel on the folder delete modal leaves everything untouched."""
    root = _root("my-project")
    folder = _virtual("Someday", root.id)
    task = _task("Someday task", folder.id)
    _write_flan(tmp_path / "flan.toml", [root, folder], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: not v.is_task and v.label == "Someday")
        await pilot.press("d")
        await _settle(pilot)

        assert isinstance(app.screen, FolderDeleteModal)
        await pilot.click("#cancel")
        await _settle(pilot)

        saved = load(tmp_path / "flan.toml")
        assert folder.id in saved.nodes
        assert task.id in saved.tasks


async def test_delete_root_refused(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        # Cursor starts on the root.
        await pilot.press("d")
        await _settle(pilot)

        assert not isinstance(app.screen, ConfirmModal)
        assert root.id in load(tmp_path / "flan.toml").nodes


# ---------------------------------------------------------------------------
# Dependencies (fuzzy picker)
# ---------------------------------------------------------------------------


async def test_dependency_picker_sets_dependencies(tmp_path: Path) -> None:
    root = _root("my-project")
    a = _task("Alpha", root.id)
    b = _task("Beta", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [a, b])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task and v.label == "Alpha")
        await pilot.press("D")
        await _settle(pilot)

        screen = app.screen
        assert isinstance(screen, DependencyPickerModal)
        # The edited task itself is not offered.
        option_list = screen.query_one("#options", OptionList)
        prompts = [str(o.prompt) for o in option_list.options]
        assert len(prompts) == 1
        assert "Beta" in prompts[0]
        assert "Alpha" not in prompts[0]

        # Fuzzy filter: "ba" matches "Beta" as a subsequence.
        await pilot.press(*"ba")
        await _settle(pilot)
        assert option_list.option_count == 1

        # Enter toggles the highlighted option; Ctrl+S saves.
        await pilot.press("enter")
        await _settle(pilot)
        await pilot.press("ctrl+s")
        await _settle(pilot)

        saved = load(tmp_path / "flan.toml")
        assert saved.tasks[a.id].depends_on == [b.id]


async def test_dependency_picker_offers_same_file_tasks_only(tmp_path: Path) -> None:
    root = _root("parent")
    ref = _reference("ref", root.id, "child")
    parent_task = _task("Parent task", root.id)
    _write_flan(tmp_path / "flan.toml", [root, ref], [parent_task])

    child_root = _root("child")
    child_task = _task("Child task", child_root.id)
    _write_flan(tmp_path / "child" / "flan.toml", [child_root], [child_task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task and v.label == "Parent task")
        await pilot.press("D")
        await _settle(pilot)

        screen = app.screen
        assert isinstance(screen, DependencyPickerModal)
        option_list = screen.query_one("#options", OptionList)
        prompts = [str(o.prompt) for o in option_list.options]
        # No other parent-file tasks, and the child file's task is never
        # offered (same-file invariant).
        assert prompts == []
        await pilot.press("escape")
        await _settle(pilot)


async def test_dependency_picker_escape_cancels(tmp_path: Path) -> None:
    root = _root("my-project")
    a = _task("Alpha", root.id)
    b = _task("Beta", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [a, b])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task and v.label == "Alpha")
        await pilot.press("D")
        await _settle(pilot)
        await pilot.press("enter")  # toggle Beta
        await _settle(pilot)
        await pilot.press("escape")  # cancel instead of saving
        await _settle(pilot)

        assert load(tmp_path / "flan.toml").tasks[a.id].depends_on == []


# ---------------------------------------------------------------------------
# Add dependent task (Shift+A)
# ---------------------------------------------------------------------------


async def test_add_dependent_task_via_ui(tmp_path: Path) -> None:
    """Shift+A on a task saves the new task with that task as a dependency."""
    root = _root("my-project")
    parent = _task("Parent task", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [parent])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task and v.label == "Parent task")
        await pilot.press("A")
        await _settle(pilot)
        await _fill_task_form(
            pilot,
            app,
            label="Child task",
            description="Blocked by parent",
        )

        tree = app.query_one("#tree", Tree)
        # The tree label carries the ⛓ dependency badge.
        assert any(
            label.startswith("Child task") for label in _tree_labels(tree)
        )

        saved = load(tmp_path / "flan.toml")
        child = next(t for t in saved.tasks.values() if t.label == "Child task")
        assert child.node == root.id
        assert child.depends_on == [parent.id]
        # The dependency target is unchanged.
        assert saved.tasks[parent.id].depends_on == []


async def test_add_dependent_task_requires_task_selected(tmp_path: Path) -> None:
    """Shift+A on a folder warns instead of opening the form."""
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        # Cursor starts on the root folder, not a task.
        await pilot.press("A")
        await _settle(pilot)

        assert not isinstance(app.screen, TaskFormModal)
        assert load(tmp_path / "flan.toml").tasks == {}


async def test_add_dependent_task_escape_cancels(tmp_path: Path) -> None:
    """Escaping the form creates nothing and changes no dependencies."""
    root = _root("my-project")
    parent = _task("Parent task", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [parent])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task and v.label == "Parent task")
        await pilot.press("A")
        await _settle(pilot)
        assert isinstance(app.screen, TaskFormModal)
        await pilot.press("escape")
        await _settle(pilot)

        saved = load(tmp_path / "flan.toml")
        assert len(saved.tasks) == 1
        assert saved.tasks[parent.id].depends_on == []


async def test_add_dependent_task_in_reference_subtree_write_through(
    tmp_path: Path,
) -> None:
    """Shift+A on a child-file task writes the dependent task to the child."""
    root = _root("parent")
    ref = _reference("ref", root.id, "child")
    _write_flan(tmp_path / "flan.toml", [root, ref])
    parent_contents = (tmp_path / "flan.toml").read_text()

    child_root = _root("child")
    child_task = _task("Child task", child_root.id)
    _write_flan(tmp_path / "child" / "flan.toml", [child_root], [child_task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task and v.label == "Child task")
        await pilot.press("A")
        await _settle(pilot)
        await _fill_task_form(pilot, app, label="Grandchild task")

        # The new task lands in the child file, depending on the child task;
        # the parent file is untouched (intra-file dependency invariant).
        child_saved = load(tmp_path / "child" / "flan.toml")
        grandchild = next(
            t for t in child_saved.tasks.values() if t.label == "Grandchild task"
        )
        assert grandchild.node == child_root.id
        assert grandchild.depends_on == [child_task.id]
        assert (tmp_path / "flan.toml").read_text() == parent_contents


# ---------------------------------------------------------------------------
# Write-through to child files
# ---------------------------------------------------------------------------


async def test_edit_task_in_reference_subtree_writes_through(tmp_path: Path) -> None:
    root = _root("parent")
    ref = _reference("ref", root.id, "child")
    parent_task = _task("Parent task", root.id)
    parent_file = _write_flan(tmp_path / "flan.toml", [root, ref], [parent_task])
    parent_contents = (tmp_path / "flan.toml").read_text()

    child_root = _root("child")
    child_task = _task("Child task", child_root.id)
    _write_flan(tmp_path / "child" / "flan.toml", [child_root], [child_task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task and v.label == "Child task")
        await pilot.press("e")
        await _settle(pilot)
        await _fill_task_form(pilot, app, label="Edited child task")

        # The child file was written; the parent file is untouched.
        child_saved = load(tmp_path / "child" / "flan.toml")
        assert child_saved.tasks[child_task.id].label == "Edited child task"
        assert (tmp_path / "flan.toml").read_text() == parent_contents

        tree = app.query_one("#tree", Tree)
        assert "Edited child task" in _tree_labels(tree)


async def test_add_task_under_reference_root_goes_to_child_file(tmp_path: Path) -> None:
    root = _root("parent")
    ref = _reference("ref", root.id, "child")
    _write_flan(tmp_path / "flan.toml", [root, ref])

    child_root = _root("child")
    _write_flan(tmp_path / "child" / "flan.toml", [child_root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.boundary)
        await pilot.press("a")
        await _settle(pilot)
        await _fill_task_form(pilot, app, label="New child task")

        child_saved = load(tmp_path / "child" / "flan.toml")
        task = next(t for t in child_saved.tasks.values() if t.label == "New child task")
        assert task.node == child_root.id
        # Parent file has no tasks.
        assert load(tmp_path / "flan.toml").tasks == {}


async def test_rename_reference_folder_writes_through_to_child_root(
    tmp_path: Path,
) -> None:
    root = _root("parent")
    ref = _reference("ref", root.id, "child")
    _write_flan(tmp_path / "flan.toml", [root, ref])

    child_root = _root("child")
    _write_flan(tmp_path / "child" / "flan.toml", [child_root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.boundary)
        await pilot.press("e")
        await _settle(pilot)
        await _fill_prompt(pilot, app, "Renamed child")

        child_saved = load(tmp_path / "child" / "flan.toml")
        assert child_saved.root.label == "Renamed child"
        tree = app.query_one("#tree", Tree)
        assert any("Renamed child" in l for l in _tree_labels(tree))


# ---------------------------------------------------------------------------
# Split / merge back / attach
# ---------------------------------------------------------------------------


async def test_split_via_ui(tmp_path: Path) -> None:
    root = _root("parent")
    real = _real("Website", root.id, "website")
    task = _task("Website task", real.id)
    _write_flan(tmp_path / "flan.toml", [root, real], [task])
    (tmp_path / "website").mkdir()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: not v.is_task and v.label == "Website")
        await pilot.press("s")
        await _settle(pilot)

        # Child file created; parent now holds a reference.
        assert (tmp_path / "website" / "flan.toml").is_file()
        parent_saved = load(tmp_path / "flan.toml")
        assert parent_saved.nodes[real.id].kind == NodeKind.REFERENCE
        assert task.id not in parent_saved.tasks
        child_saved = load(tmp_path / "website" / "flan.toml")
        assert task.id in child_saved.tasks

        # Tree re-renders read-through with the boundary marker.
        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        assert any(BOUNDARY_MARKER in l for l in labels)
        assert "Website task" in labels


async def test_split_refused_shows_conflict_list(tmp_path: Path) -> None:
    root = _root("parent")
    real = _real("Website", root.id, "website")
    moving = _task("Moving task", real.id)
    staying = _task("Staying task", root.id, depends_on=[moving.id])
    _write_flan(tmp_path / "flan.toml", [root, real], [moving, staying])
    (tmp_path / "website").mkdir()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: not v.is_task and v.label == "Website")
        await pilot.press("s")
        await _settle(pilot)

        # Refused: a message modal shows the conflict list with short IDs.
        text = _message_text(app)
        assert "Split refused" in text or "refused" in text
        assert "Staying task" in text
        assert "Moving task" in text
        assert staying.id[:8] in text
        assert moving.id[:8] in text

        await pilot.press("escape")
        await _settle(pilot)

        # Nothing was written.
        assert not (tmp_path / "website" / "flan.toml").exists()
        assert load(tmp_path / "flan.toml").nodes[real.id].kind == NodeKind.REAL


async def test_merge_back_via_ui(tmp_path: Path) -> None:
    root = _root("parent")
    ref = _reference("ref", root.id, "child")
    _write_flan(tmp_path / "flan.toml", [root, ref])

    child_root = _root("child")
    child_task = _task("Child task", child_root.id)
    _write_flan(tmp_path / "child" / "flan.toml", [child_root], [child_task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.boundary)
        await pilot.press("m")
        await _settle(pilot)

        # Child file deleted; content merged inline into the parent.
        assert not (tmp_path / "child" / "flan.toml").exists()
        parent_saved = load(tmp_path / "flan.toml")
        assert parent_saved.nodes[ref.id].kind == NodeKind.REAL
        assert parent_saved.nodes[ref.id].source == Source.INLINE
        assert child_task.id in parent_saved.tasks

        tree = app.query_one("#tree", Tree)
        labels = _tree_labels(tree)
        assert not any(BOUNDARY_MARKER in l for l in labels)
        assert "Child task" in labels


async def test_attach_directory_via_ui(tmp_path: Path) -> None:
    root = _root("parent")
    folder = _virtual("Someday", root.id)
    _write_flan(tmp_path / "flan.toml", [root, folder])
    (tmp_path / "someday").mkdir()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: not v.is_task and v.label == "Someday")
        await pilot.press("t")
        await _settle(pilot)

        await _pick_directory(pilot, app, "someday")

        saved = load(tmp_path / "flan.toml")
        node = saved.nodes[folder.id]
        assert node.kind == NodeKind.REAL
        assert node.source == Source.INLINE
        assert node.path == "someday"
        assert (tmp_path / "someday").is_dir()


async def test_attach_directory_placement_error_shown(tmp_path: Path) -> None:
    root = _root("parent")
    folder = _virtual("Someday", root.id)
    other = _real("Other", root.id, "taken")
    _write_flan(tmp_path / "flan.toml", [root, folder, other])
    (tmp_path / "taken").mkdir()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: not v.is_task and v.label == "Someday")
        await pilot.press("t")
        await _settle(pilot)
        # "taken" is already represented by another node.
        await _pick_directory(pilot, app, "taken")

        text = _message_text(app)
        assert "already represented" in text
        await pilot.press("escape")
        await _settle(pilot)

        # The virtual folder is unchanged.
        assert load(tmp_path / "flan.toml").nodes[folder.id].kind == NodeKind.VIRTUAL


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------


async def test_editing_keys_ignored_while_modal_open(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("a")
        await _settle(pilot)
        assert isinstance(app.screen, TaskFormModal)
        # "d" would delete if it reached the app; the modal must swallow it.
        await pilot.press("d")
        await _settle(pilot)
        assert isinstance(app.screen, TaskFormModal)
        await pilot.press("escape")
        await _settle(pilot)
        assert load(tmp_path / "flan.toml").nodes[root.id] is not None


async def test_editing_disabled_when_no_flan_file(tmp_path: Path) -> None:
    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("a")
        await _settle(pilot)
        assert not isinstance(app.screen, TaskFormModal)


async def test_dependency_picker_arrow_navigation(tmp_path: Path) -> None:
    root = _root("my-project")
    a = _task("Alpha", root.id)
    b = _task("Beta", root.id)
    c = _task("Gamma", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [a, b, c])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await _select(pilot, app, lambda v: v.is_task and v.label == "Alpha")
        await pilot.press("D")
        await _settle(pilot)

        screen = app.screen
        assert isinstance(screen, DependencyPickerModal)
        option_list = screen.query_one("#options", OptionList)
        assert option_list.option_count == 2
        assert option_list.highlighted == 0

        # Down arrow moves the highlight while the filter keeps focus.
        await pilot.press("down")
        await _settle(pilot)
        assert option_list.highlighted == 1

        # Enter toggles the highlighted option (Gamma), Ctrl+S saves.
        await pilot.press("enter")
        await _settle(pilot)
        await pilot.press("ctrl+s")
        await _settle(pilot)

        saved = load(tmp_path / "flan.toml")
        assert saved.tasks[a.id].depends_on == [c.id]


# ---------------------------------------------------------------------------
# First-run creation (no flan file found)
# ---------------------------------------------------------------------------


async def test_no_file_state_offers_creation(tmp_path: Path) -> None:
    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        detail = app.query_one("#detail", DetailPane).content
        text = detail.plain if isinstance(detail, Text) else str(detail)
        assert "No flan.toml found" in text
        assert "Press i to create" in text
        assert str(tmp_path.resolve()) in text


async def test_create_first_file_via_ui(tmp_path: Path) -> None:
    project = tmp_path / "my-project"
    project.mkdir()

    app = FlanApp(start=project)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("i")
        await _settle(pilot)

        # File created, root labeled after the directory, tree populated.
        assert (project / "flan.toml").is_file()
        saved = load(project / "flan.toml")
        assert saved.root.label == "my-project"

        tree = app.query_one("#tree", Tree)
        assert "my-project" in _tree_labels(tree)

        # The app is now fully editable: add a task to the new root.
        await pilot.press("a")
        await _settle(pilot)
        await _fill_task_form(pilot, app, label="First task")
        saved = load(project / "flan.toml")
        assert any(t.label == "First task" for t in saved.tasks.values())


async def test_create_key_ignored_when_file_exists(tmp_path: Path) -> None:
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])
    before = (tmp_path / "flan.toml").read_text()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _settle(pilot)
        await pilot.press("i")
        await _settle(pilot)

        # Nothing changed: no new file, no modal, file untouched.
        assert (tmp_path / "flan.toml").read_text() == before
        assert not isinstance(app.screen, TextPromptModal)
        tree = app.query_one("#tree", Tree)
        assert "my-project" in _tree_labels(tree)
