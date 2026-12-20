"""Modal screens for the Flan editing UI (milestone M5).

Provides the input dialogs used by the TUI editing actions:
- TextPromptModal: single-line text prompt (labels, paths).
- TaskFormModal: add/edit form for tasks (label, description, target date).
- ConfirmModal: yes/no confirmation for destructive actions.
- MessageModal: scrollable message display (e.g. boundary conflict lists).
- DependencyPickerModal: fuzzy picker over same-file task labels.
- DirectoryPickerModal: navigable mini file explorer for choosing a directory.
- HelpModal: scrollable keybinding reference with descriptions.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, OptionList, Select, Static, TextArea
from textual.widgets.option_list import Option

from flan.model import Task, TaskStatus

DIALOG_CSS = """
#dialog {
    width: 72;
    height: auto;
    max-height: 90%;
    background: $panel;
    border: solid $primary;
    padding: 1 2;
}
#title {
    text-style: bold;
    margin-bottom: 1;
}
#error {
    color: $error;
    height: auto;
}
#buttons {
    height: auto;
    margin-top: 1;
}
#buttons Button {
    margin-right: 2;
}
"""


def fuzzy_match(query: str, text: str) -> bool:
    """Case-insensitive subsequence match: every char of ``query`` must
    appear in ``text`` in order (but not necessarily adjacently)."""
    it = iter(text.lower())
    return all(ch in it for ch in query.lower())


class TextPromptModal(ModalScreen[str | None]):
    """Single-line text prompt. Enter submits, Escape cancels."""

    CSS = DIALOG_CSS + """
TextPromptModal { align: center middle; }
"""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, prompt: str = "", initial: str = "") -> None:
        super().__init__()
        self._title = title
        self._prompt = prompt
        self._initial = initial

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self._title, id="title")
            if self._prompt:
                yield Label(self._prompt)
            yield Input(value=self._initial, id="input")
            yield Label("", id="error")

    def on_mount(self) -> None:
        self.query_one("#input", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        value = event.value.strip()
        if not value:
            self.query_one("#error", Label).update("Value must not be empty")
            return
        self.dismiss(value)

    def action_cancel(self) -> None:
        self.dismiss(None)


@dataclass
class TaskFormResult:
    """The result of a TaskFormModal."""

    label: str
    description: str | None
    target_date: date | None
    status: TaskStatus


class TaskFormModal(ModalScreen[TaskFormResult | None]):
    """Add/edit form for a task: label, description, target date, status.

    Enter in a single-line field (label, target date) or the Save button
    submits; Enter in the description TextArea inserts a newline.
    Escape cancels.
    """

    CSS = DIALOG_CSS + """
TaskFormModal { align: center middle; }
#description {
    height: 6;
    border: solid $secondary;
    margin-bottom: 1;
}
"""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(
        self,
        title: str,
        label: str = "",
        description: str = "",
        target_date: str = "",
        status: TaskStatus = TaskStatus.NEW,
    ) -> None:
        super().__init__()
        self._title = title
        self._label = label
        self._description = description
        self._target_date = target_date
        self._status = status

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self._title, id="title")
            yield Label("Label")
            yield Input(value=self._label, id="label")
            yield Label("Description (optional)")
            yield TextArea(self._description, id="description", soft_wrap=True)
            yield Label("Target date, YYYY-MM-DD (optional)")
            yield Input(value=self._target_date, id="target-date")
            yield Label("Status")
            yield Select(
                [(s.value, s) for s in TaskStatus],
                value=self._status,
                id="status",
            )
            yield Label("", id="error")
            with Horizontal(id="buttons"):
                yield Button("Save", id="save", variant="primary")
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#label", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._save()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "save":
            self._save()
        else:
            self.dismiss(None)

    def _save(self) -> None:
        error = self.query_one("#error", Label)
        label = self.query_one("#label", Input).value.strip()
        if not label:
            error.update("Label must not be empty")
            return
        raw_date = self.query_one("#target-date", Input).value.strip()
        target_date: date | None = None
        if raw_date:
            try:
                target_date = date.fromisoformat(raw_date)
            except ValueError:
                error.update("Target date must be a date like 2025-06-01")
                return
        description = self.query_one("#description", TextArea).text.strip() or None
        status = self.query_one("#status", Select).value
        self.dismiss(TaskFormResult(label, description, target_date, status))

    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmModal(ModalScreen[bool]):
    """Yes/no confirmation. Escape or Cancel dismisses with False."""

    CSS = DIALOG_CSS + """
ConfirmModal { align: center middle; }
"""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, message: str, confirm_label: str = "Confirm") -> None:
        super().__init__()
        self._title = title
        self._message = message
        self._confirm_label = confirm_label

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self._title, id="title")
            yield Static(self._message)
            with Horizontal(id="buttons"):
                yield Button(self._confirm_label, id="yes", variant="error")
                yield Button("Cancel", id="no")

    def on_mount(self) -> None:
        # Safe default: focus the cancel button.
        self.query_one("#no", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_cancel(self) -> None:
        self.dismiss(False)


class MessageModal(ModalScreen[None]):
    """Scrollable message display (e.g. boundary conflict lists).

    Enter or Escape closes.
    """

    CSS = DIALOG_CSS + """
MessageModal { align: center middle; }
#body {
    height: auto;
    max-height: 30;
    margin-bottom: 1;
}
"""

    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("enter", "close", "Close"),
    ]

    def __init__(self, title: str, message: str) -> None:
        super().__init__()
        self._title = title
        self._message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self._title, id="title")
            with VerticalScroll(id="body"):
                yield Static(self._message, id="message")
            yield Label("Press Enter or Escape to close")

    def action_close(self) -> None:
        self.dismiss(None)


class DependencyPickerModal(ModalScreen[list[str] | None]):
    """Fuzzy picker over same-file task labels for dependency editing.

    Type in the filter to fuzzy-match labels; Up/Down move the highlight;
    Enter toggles the highlighted task; Ctrl+S saves; Escape cancels.
    Only tasks from the same file are ever offered (design.md invariant).
    """

    CSS = DIALOG_CSS + """
DependencyPickerModal { align: center middle; }
#options {
    height: auto;
    max-height: 20;
    margin: 1 0;
    border: solid $secondary;
}
#hint {
    color: $text-muted;
}
"""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("ctrl+s", "save", "Save"),
        Binding("up", "move_up", "Move up", show=False),
        Binding("down", "move_down", "Move down", show=False),
    ]

    def __init__(self, title: str, tasks: list[Task], selected: list[str]) -> None:
        super().__init__()
        self._title = title
        self._tasks = tasks
        self._selected: set[str] = set(selected)

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self._title, id="title")
            yield Input(placeholder="Type to filter tasks...", id="filter")
            yield OptionList(id="options")
            yield Label(
                "Enter: toggle · Ctrl+S: save · Escape: cancel", id="hint"
            )

    def on_mount(self) -> None:
        self._rebuild_options("")
        self.query_one("#filter", Input).focus()

    # -- option list management -------------------------------------------

    def _rebuild_options(self, query: str) -> None:
        option_list = self.query_one("#options", OptionList)
        option_list.clear_options()
        for task in self._tasks:
            if not fuzzy_match(query, task.label):
                continue
            option_list.add_option(self._make_option(task))
        if option_list.option_count:
            option_list.highlighted = 0

    def _make_option(self, task: Task) -> Option:
        mark = "x" if task.id in self._selected else " "
        return Option(f"[{mark}] {task.label} ({task.id[:8]})", id=task.id)

    def _toggle(self, task_id: str) -> None:
        if task_id in self._selected:
            self._selected.discard(task_id)
        else:
            self._selected.add(task_id)
        task = next(t for t in self._tasks if t.id == task_id)
        self.query_one("#options", OptionList).replace_option_prompt(
            task_id, self._make_option(task).prompt
        )

    def _move_highlight(self, delta: int) -> None:
        option_list = self.query_one("#options", OptionList)
        if not option_list.option_count:
            return
        current = option_list.highlighted
        start = current if current is not None else (-1 if delta > 0 else 0)
        option_list.highlighted = max(
            0, min(start + delta, option_list.option_count - 1)
        )

    # -- message handlers ---------------------------------------------------

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "filter":
            self._rebuild_options(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        # Enter in the filter toggles the highlighted option.
        option_list = self.query_one("#options", OptionList)
        highlighted = option_list.highlighted_option
        if highlighted is not None and highlighted.id is not None:
            self._toggle(highlighted.id)

    def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        # Enter / click while the option list itself has focus.
        if event.option_id is not None:
            self._toggle(event.option_id)
            self.query_one("#filter", Input).focus()

    # -- actions -------------------------------------------------------------

    def action_move_up(self) -> None:
        self._move_highlight(-1)

    def action_move_down(self) -> None:
        self._move_highlight(1)

    def action_save(self) -> None:
        self.dismiss(sorted(self._selected))

    def action_cancel(self) -> None:
        self.dismiss(None)


class DirectoryPickerModal(ModalScreen[str | None]):
    """Navigable directory picker — a mini file explorer for choosing a path.

    Shows one directory level at a time, starting from ``start_dir``.
    Subdirectories are listed (marked with "/" and "[flan]" when they
    contain a flan.toml). ``..`` navigates up one level.

    - Enter on a subdirectory navigates into it
    - Enter on ``..`` navigates up
    - Ctrl+S selects the current directory
    - Typing in the filter fuzzy-filters entries; entering a path and
      pressing Enter selects that path (resolved against the current
      directory; the directory does not need to exist)
    - Escape cancels

    Returns the selected directory as a string (absolute path), or None
    if cancelled.
    """

    CSS = DIALOG_CSS + """
DirectoryPickerModal { align: center middle; }
#current-path {
    color: $text-muted;
    margin-bottom: 1;
}
#options {
    height: auto;
    max-height: 20;
    margin: 1 0;
    border: solid $secondary;
}
#hint {
    color: $text-muted;
}
"""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("ctrl+s", "select", "Select"),
        Binding("up", "move_up", "Move up", show=False),
        Binding("down", "move_down", "Move down", show=False),
    ]

    def __init__(self, title: str, start_dir: Path) -> None:
        super().__init__()
        self._title = title
        self._current_dir = start_dir.resolve()

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self._title, id="title")
            yield Label(str(self._current_dir), id="current-path")
            yield Input(
                placeholder="Type to filter or enter a path...", id="filter"
            )
            yield OptionList(id="options")
            yield Label(
                "Enter: open · Ctrl+S: select this directory · Escape: cancel",
                id="hint",
            )

    def on_mount(self) -> None:
        self._rebuild_options("")
        self.query_one("#filter", Input).focus()

    # -- option list management -------------------------------------------

    def _rebuild_options(self, query: str) -> None:
        """Rebuild the option list for the current directory."""
        option_list = self.query_one("#options", OptionList)
        option_list.clear_options()
        self.query_one("#current-path", Label).update(str(self._current_dir))

        # ".." entry to go up (not shown at filesystem root)
        if self._current_dir.parent != self._current_dir:
            option_list.add_option(Option("../", id=".."))

        # List subdirectories, sorted case-insensitively
        try:
            entries = sorted(
                (e for e in self._current_dir.iterdir() if e.is_dir()),
                key=lambda e: e.name.lower(),
            )
        except OSError:
            entries = []

        for entry in entries:
            if query and not fuzzy_match(query, entry.name):
                continue
            display = entry.name + "/"
            if (entry / "flan.toml").is_file():
                display += " [flan]"
            option_list.add_option(Option(display, id=str(entry)))

        if option_list.option_count:
            option_list.highlighted = 0

    def _move_highlight(self, delta: int) -> None:
        option_list = self.query_one("#options", OptionList)
        if not option_list.option_count:
            return
        current = option_list.highlighted
        start = current if current is not None else (-1 if delta > 0 else 0)
        option_list.highlighted = max(
            0, min(start + delta, option_list.option_count - 1)
        )

    def _navigate_to(self, path: Path) -> None:
        """Navigate into ``path`` and refresh the listing."""
        self._current_dir = path.resolve()
        self.query_one("#filter", Input).value = ""
        self._rebuild_options("")

    def _activate_option(self, option_id: str) -> None:
        """Handle activation (Enter/click) on an option."""
        if option_id == "..":
            self._navigate_to(self._current_dir.parent)
        else:
            path = Path(option_id)
            if path.is_dir():
                self._navigate_to(path)

    # -- message handlers ---------------------------------------------------

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "filter":
            self._rebuild_options(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        value = event.value.strip()
        if not value:
            # Empty input: activate the highlighted option (navigate).
            option_list = self.query_one("#options", OptionList)
            highlighted = option_list.highlighted_option
            if highlighted is not None and highlighted.id is not None:
                self._activate_option(highlighted.id)
            return
        # Treat input as a path to select. Resolve relative to the current
        # directory and dismiss with the absolute path. The caller validates
        # placement rules; the directory does not need to exist yet.
        path = Path(value)
        if not path.is_absolute():
            path = self._current_dir / path
        self.dismiss(str(path.resolve()))

    def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        if event.option_id is not None:
            self._activate_option(event.option_id)
            self.query_one("#filter", Input).focus()

    # -- actions -------------------------------------------------------------

    def action_move_up(self) -> None:
        self._move_highlight(-1)

    def action_move_down(self) -> None:
        self._move_highlight(1)

    def action_select(self) -> None:
        """Select the current directory as the result."""
        self.dismiss(str(self._current_dir))

    def action_cancel(self) -> None:
        self.dismiss(None)


# Help text: organized into categories with clear descriptions.
# Each entry is (key, description). Categories are separated by headers.
HELP_SECTIONS: list[tuple[str, list[tuple[str, str]]]] = [
    (
        "Navigation",
        [
            ("j / ↓", "Move cursor down"),
            ("k / ↑", "Move cursor up"),
            ("h / ←", "Collapse folder, or move to parent if collapsed"),
            ("l / →", "Expand folder, or move to first child if expanded"),
            ("Enter", "Select item / toggle folder expansion"),
        ],
    ),
    (
        "Tasks",
        [
            ("a", "Add a new task to the selected folder"),
            ("e", "Edit the selected task or folder"),
            ("d", "Delete the selected task or folder"),
            ("c", "Cycle task status: new → implemented → complete"),
            ("D", "Edit task dependencies (same file only)"),
        ],
    ),
    (
        "Folders",
        [
            ("f", "Add a virtual folder (grouping only, no directory)"),
            ("F", "Add a real folder linked to a filesystem directory"),
            ("t", "Attach a directory to a virtual folder"),
        ],
    ),
    (
        "File operations",
        [
            ("s", "Split: move an inline folder into its own flan.toml file"),
            ("m", "Merge back: move a reference folder's tasks into the parent file"),
        ],
    ),
    (
        "Cut & paste",
        [
            ("x", "Cut the selected item (mark for moving)"),
            ("p", "Paste the cut item into the selected folder"),
            ("Escape", "Cancel a pending cut"),
        ],
    ),
    (
        "View",
        [
            ("H", "Cycle completed task visibility: last 5 → hidden → all"),
            ("y", "Copy the selected item's full ID to the clipboard"),
        ],
    ),
    (
        "General",
        [
            ("?", "Show this help"),
            ("q", "Quit"),
        ],
    ),
]


class HelpModal(ModalScreen[None]):
    """Scrollable keybinding reference with descriptions.

    Enter, Escape, or ? closes.
    """

    CSS = DIALOG_CSS + """
HelpModal { align: center middle; }
#body {
    height: auto;
    max-height: 40;
    margin-bottom: 1;
}
.help-section {
    text-style: bold;
    color: $accent;
    margin-top: 1;
}
"""

    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("enter", "close", "Close"),
        Binding("question_mark", "close", "Close"),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("Flan Keybindings", id="title")
            with VerticalScroll(id="body"):
                for section_title, entries in HELP_SECTIONS:
                    yield Label(section_title, classes="help-section")
                    for key, description in entries:
                        yield Static(
                            f"  [bold $primary]{key}[/bold $primary]  {description}",
                            markup=True,
                        )
            yield Label("Press Enter, Escape, or ? to close")

    def action_close(self) -> None:
        self.dismiss(None)
