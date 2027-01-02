"""Modal screens for the Flan editing UI (milestone M5).

Provides the input dialogs used by the TUI editing actions:
- TextPromptModal: single-line text prompt (labels, paths).
- TaskFormModal: add/edit form for tasks (label, description, target date).
- ConfirmModal: yes/no confirmation for destructive actions.
- ResumeSessionModal: three-way Resume / New session / Cancel choice when
  the AI action finds a recorded session ID on the selected task.
- MessageModal: scrollable message display (e.g. boundary conflict lists).
- DependencyPickerModal: fuzzy picker over same-file task labels.
- DirectoryPickerModal: navigable mini file explorer for choosing a directory.
- AgentManagementModal: add / rename / delete agents in the master list.
- SearchModal: live task search across all loaded files with jump-to-task.
- SettingsModal: user-level settings (folder status command, standard
  action commands, and custom command keybindings).
- HelpModal: scrollable keybinding reference with descriptions.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.timer import Timer
from textual.widgets import (
    Button,
    Checkbox,
    Input,
    Label,
    OptionList,
    Select,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
)
from textual.widgets.option_list import Option

from flan.config import ActionConfig, STANDARD_ACTIONS, Command
from flan.folderstatus import DEFAULT_STATUS_COMMAND
from flan.model import Agent, FlanFile, RecurrenceUnit, Task, TaskStatus
from flan.search import search_tasks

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

# Terminal width (columns) above which the task form switches from its
# single-column layout to the two-column layout. Same threshold as
# NARROW_LAYOUT_MAX_WIDTH in app.py; defined here separately because
# app.py imports this module (a shared import would be circular).
NARROW_FORM_MAX_WIDTH = 80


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
    begin_date: date | None
    target_date: date | None
    status: TaskStatus
    assignee: str | None
    session_id: str | None
    recurrence_interval: int | None
    recurrence_unit: RecurrenceUnit | None
    commit: str | None


class TaskFormModal(ModalScreen[TaskFormResult | None]):
    """Add/edit form for a task: label, description, begin/target dates,
    status, assignee, commit, session ID, recurrence.

    Enter in a single-line field (label, dates), Ctrl+S, or the Save
    button submits; Enter in the description TextArea inserts a newline.
    Escape cancels.

    The commit field holds the reference commit hash (free text, optional).
    It is prefilled with the task's current commit when editing; clearing
    it removes the recorded commit, and leaving it untouched preserves it
    across any status change made in the same submit.

    The assignee Select offers the file's agent master list plus a blank
    option. The logged-in user (``current_user``) is always included as
    an implicit option — they don't need to be in the master list. If the
    current assignee is not in the master list and not the current user
    (free text entered previously), it is included as an extra option so
    it can be seen and cleared.

    The form has two responsive layouts, switched live on terminal
    resize via the ``wide`` class (threshold: NARROW_FORM_MAX_WIDTH):

    - Narrow (<= 80 columns): a single column. Begin date and Target
      date share a row; Status and Assigned to also share a row; Commit
      and AI session ID share a row (keeping the form's height unchanged
      by the commit field); the "YYYY-MM-DD (optional)" hint lives in
      each input's placeholder rather than the field label.
    - Wide (> 80 columns): two columns. The left column holds the label
      and a description that expands to fill the available vertical
      space; the right column stacks the remaining fields and the
      Save/Cancel buttons one per row. The recurrence pair (Repeat every
      / Unit) and the Commit / AI session ID pair stay side by side in
      both layouts, so the commit field adds no height in either layout.
    """

    CSS = DIALOG_CSS + """
TaskFormModal { align: center middle; }
/* Single-column layout (default): the original form, with the
   description one row taller. */
#body {
    layout: vertical;
    height: auto;
}
#left-column, #right-column {
    width: 100%;
    height: auto;
}
#description {
    height: 7;
    border: solid $secondary;
    margin-bottom: 1;
}
#dates-row {
    height: auto;
    layout: horizontal;
}
#dates-row > Vertical {
    width: 1fr;
    height: auto;
}
#dates-row Input {
    width: 100%;
}
#status-assignee-row {
    height: auto;
    layout: horizontal;
}
#status-assignee-row > Vertical {
    width: 1fr;
    height: auto;
}
#status-assignee-row Select {
    width: 100%;
}
#recurrence-row {
    height: auto;
    layout: horizontal;
}
#recurrence-row > Vertical:first-child {
    width: 1fr;
    height: auto;
}
#recurrence-row > Vertical:last-child {
    width: 2fr;
    height: auto;
}
#recurrence-row Input, #recurrence-row Select {
    width: 100%;
}
#commit-session-row {
    height: auto;
    layout: horizontal;
}
#commit-session-row > Vertical {
    width: 1fr;
    height: auto;
}
#commit-session-row Input {
    width: 100%;
}
/* Two-column layout: label + expanding description on the left, the
   other fields and the buttons stacked on the right (the recurrence
   and commit/session pairs stay side by side). */
TaskFormModal.wide #dialog {
    width: 90%;
    height: 90%;
}
TaskFormModal.wide #body {
    layout: horizontal;
    height: 1fr;
}
TaskFormModal.wide #left-column {
    width: 2fr;
    height: 100%;
}
TaskFormModal.wide #right-column {
    width: 1fr;
    height: auto;
}
TaskFormModal.wide #description {
    height: 1fr;
}
TaskFormModal.wide #dates-row {
    layout: vertical;
}
TaskFormModal.wide #status-assignee-row {
    layout: vertical;
}
TaskFormModal.wide #buttons {
    layout: vertical;
}
TaskFormModal.wide #buttons Button {
    width: 100%;
    margin-right: 0;
}
"""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("ctrl+s", "save", "Save"),
    ]

    # Sentinel for the "unassigned" Select option (Select cannot use None
    # as a value).
    _UNASSIGNED = "__unassigned__"

    def __init__(
        self,
        title: str,
        label: str = "",
        description: str = "",
        begin_date: str = "",
        target_date: str = "",
        status: TaskStatus = TaskStatus.NEW,
        assignee: str | None = None,
        session_id: str = "",
        recurrence_interval: int | None = None,
        recurrence_unit: RecurrenceUnit | None = None,
        agents: list[Agent] | None = None,
        commit: str = "",
        current_user: str | None = None,
    ) -> None:
        super().__init__()
        self._title = title
        self._label = label
        self._description = description
        self._begin_date = begin_date
        self._target_date = target_date
        self._status = status
        self._assignee = assignee
        self._session_id = session_id
        self._commit = commit
        self._recurrence_interval = recurrence_interval
        self._recurrence_unit = recurrence_unit
        self._agents = agents or []
        self._current_user = current_user

    def compose(self) -> ComposeResult:
        # Build assignee options: blank + current user (if not in master
        # list) + master list + current value if it is a free-text value
        # not already covered.
        assignee_options: list[tuple[str, str]] = [("—", self._UNASSIGNED)]
        known_ids = {a.id for a in self._agents}
        if self._current_user is not None and self._current_user not in known_ids:
            assignee_options.append((self._current_user, self._current_user))
            known_ids.add(self._current_user)
        for agent in self._agents:
            assignee_options.append((f"{agent.name} ({agent.id})", agent.id))
        if (
            self._assignee is not None
            and self._assignee not in known_ids
        ):
            assignee_options.append(
                (f"{self._assignee} (free text)", self._assignee)
            )
        current_assignee = self._assignee or self._UNASSIGNED

        with Vertical(id="dialog"):
            yield Label(self._title, id="title")
            with Horizontal(id="body"):
                with Vertical(id="left-column"):
                    yield Label("Label")
                    yield Input(value=self._label, id="label")
                    yield Label("Description (optional)")
                    yield TextArea(
                        self._description, id="description", soft_wrap=True
                    )
                with Vertical(id="right-column"):
                    with Horizontal(id="dates-row"):
                        with Vertical():
                            yield Label("Begin date")
                            yield Input(
                                value=self._begin_date,
                                placeholder="YYYY-MM-DD (optional)",
                                id="begin-date",
                            )
                        with Vertical():
                            yield Label("Target date")
                            yield Input(
                                value=self._target_date,
                                placeholder="YYYY-MM-DD (optional)",
                                id="target-date",
                            )
                    with Horizontal(id="recurrence-row"):
                        with Vertical():
                            yield Label("Repeat every")
                            yield Input(
                                value=(
                                    str(self._recurrence_interval)
                                    if self._recurrence_interval is not None
                                    else ""
                                ),
                                placeholder="e.g. 1",
                                id="recurrence-interval",
                                disabled=not bool(self._begin_date.strip()),
                            )
                        with Vertical():
                            yield Label("Unit")
                            yield Select(
                                [(u.value, u) for u in RecurrenceUnit],
                                value=(
                                    self._recurrence_unit
                                    if self._recurrence_unit is not None
                                    else RecurrenceUnit.WEEKS
                                ),
                                id="recurrence-unit",
                                disabled=not bool(self._begin_date.strip()),
                            )
                    with Horizontal(id="status-assignee-row"):
                        with Vertical():
                            yield Label("Status")
                            yield Select(
                                [(s.value, s) for s in TaskStatus],
                                value=self._status,
                                id="status",
                            )
                        with Vertical():
                            yield Label("Assigned to")
                            yield Select(
                                assignee_options,
                                value=current_assignee,
                                id="assignee",
                            )
                    with Horizontal(id="commit-session-row"):
                        with Vertical():
                            yield Label("Commit (optional)")
                            yield Input(
                                value=self._commit,
                                placeholder="e.g. a1b2c3d4",
                                id="commit",
                            )
                        with Vertical():
                            yield Label("AI session ID (optional)")
                            yield Input(
                                value=self._session_id,
                                placeholder="e.g. abc123-def456",
                                id="session-id",
                            )
                    yield Label("", id="error")
                    with Horizontal(id="buttons"):
                        yield Button("Save", id="save", variant="primary")
                        yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#label", Input).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        """Enable/disable recurrence fields based on begin date presence."""
        if event.input.id == "begin-date":
            has_begin = bool(event.value.strip())
            self.query_one("#recurrence-interval", Input).disabled = not has_begin
            self.query_one("#recurrence-unit", Select).disabled = not has_begin
            if not has_begin:
                # Clear recurrence values when begin date is removed
                self.query_one("#recurrence-interval", Input).value = ""

    def on_resize(self, event: events.Resize) -> None:
        # Switch between the single-column and two-column layouts live,
        # including on the initial layout.
        self.set_class(event.size.width > NARROW_FORM_MAX_WIDTH, "wide")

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
        raw_begin = self.query_one("#begin-date", Input).value.strip()
        begin_date: date | None = None
        if raw_begin:
            try:
                begin_date = date.fromisoformat(raw_begin)
            except ValueError:
                error.update("Begin date must be a date like 2025-06-01")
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
        raw_assignee = self.query_one("#assignee", Select).value
        assignee = (
            None if raw_assignee == self._UNASSIGNED else str(raw_assignee)
        )
        session_id = self.query_one("#session-id", Input).value.strip() or None
        commit = self.query_one("#commit", Input).value.strip() or None

        # Parse recurrence fields (only if begin_date is set)
        recurrence_interval: int | None = None
        recurrence_unit: RecurrenceUnit | None = None
        if begin_date is not None:
            raw_interval = self.query_one("#recurrence-interval", Input).value.strip()
            if raw_interval:
                try:
                    recurrence_interval = int(raw_interval)
                    if recurrence_interval < 1:
                        error.update("Recurrence interval must be at least 1")
                        return
                    recurrence_unit = self.query_one("#recurrence-unit", Select).value
                except ValueError:
                    error.update("Recurrence interval must be a number")
                    return

        self.dismiss(
            TaskFormResult(
                label, description, begin_date, target_date, status, assignee,
                session_id, recurrence_interval, recurrence_unit, commit,
            )
        )

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_save(self) -> None:
        self._save()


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


class FolderDeleteResult(StrEnum):
    """The user's choice in a FolderDeleteModal."""

    DELETE = "delete"
    DISSOLVE = "dissolve"


class FolderDeleteModal(ModalScreen[FolderDeleteResult | None]):
    """Three-way confirmation for deleting a folder.

    Options:
    - Delete: remove the folder and its entire subtree.
    - Dissolve: reparent the folder's children and tasks to its parent,
      then remove the (now empty) folder.
    - Cancel: abort (Escape also cancels).

    Returns FolderDeleteResult.DELETE, FolderDeleteResult.DISSOLVE, or
    None if cancelled. Cancel is focused by default (safe default).
    """

    CSS = DIALOG_CSS + """
FolderDeleteModal { align: center middle; }
"""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, message: str) -> None:
        super().__init__()
        self._title = title
        self._message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self._title, id="title")
            yield Static(self._message)
            with Horizontal(id="buttons"):
                yield Button("Dissolve", id="dissolve", variant="primary")
                yield Button("Delete", id="delete", variant="error")
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        # Safe default: focus the cancel button.
        self.query_one("#cancel", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "dissolve":
            self.dismiss(FolderDeleteResult.DISSOLVE)
        elif event.button.id == "delete":
            self.dismiss(FolderDeleteResult.DELETE)
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ResumeSessionResult(StrEnum):
    """The user's choice in a ResumeSessionModal."""

    RESUME = "resume"
    NEW_SESSION = "new_session"


class ResumeSessionModal(ModalScreen[ResumeSessionResult | None]):
    """Three-way choice when the AI action finds a recorded session ID.

    Options:
    - Resume: run the configured resume command with the recorded session ID.
    - New session: run the normal AI command, starting a fresh session.
    - Cancel: back out entirely — no command runs (Escape also cancels).

    Returns ResumeSessionResult.RESUME, ResumeSessionResult.NEW_SESSION,
    or None if cancelled. Cancel is focused by default (safe default).
    """

    CSS = DIALOG_CSS + """
ResumeSessionModal { align: center middle; }
"""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, message: str) -> None:
        super().__init__()
        self._title = title
        self._message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self._title, id="title")
            yield Static(self._message)
            with Horizontal(id="buttons"):
                yield Button("Resume", id="resume", variant="primary")
                yield Button("New session", id="new-session")
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        # Safe default: focus the cancel button.
        self.query_one("#cancel", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "resume":
            self.dismiss(ResumeSessionResult.RESUME)
        elif event.button.id == "new-session":
            self.dismiss(ResumeSessionResult.NEW_SESSION)
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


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
    contain a flan.toml). ``..`` navigates up one level. Hidden (dot)
    directories are excluded unless toggled with Ctrl+H. Only existing
    directories can be picked.

    - Enter on a subdirectory navigates into it
    - Enter on ``..`` navigates up
    - j/k or Up/Down move the highlight (vim-style, like the main tree)
    - Ctrl+S selects the current directory
    - Ctrl+H toggles hidden directories
    - Escape cancels

    The option list has focus from the start, so navigation keys work
    immediately. Returns the selected directory as a string (absolute
    path), or None if cancelled.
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
        Binding("ctrl+h", "toggle_hidden", "Hidden"),
        Binding("j", "move_down", "Down", show=False),
        Binding("k", "move_up", "Up", show=False),
        Binding("up", "move_up", "Move up", show=False),
        Binding("down", "move_down", "Move down", show=False),
    ]

    def __init__(self, title: str, start_dir: Path) -> None:
        super().__init__()
        self._title = title
        self._current_dir = start_dir.resolve()
        self._show_hidden = False

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self._title, id="title")
            yield Label(str(self._current_dir), id="current-path")
            yield OptionList(id="options")
            yield Label(
                "Enter: open · Ctrl+S: select this directory · "
                "Ctrl+H: toggle hidden · Escape: cancel",
                id="hint",
            )

    def on_mount(self) -> None:
        self._rebuild_options()
        self.query_one("#options", OptionList).focus()

    # -- option list management -------------------------------------------

    def _rebuild_options(self) -> None:
        """Rebuild the option list for the current directory."""
        option_list = self.query_one("#options", OptionList)
        option_list.clear_options()
        self.query_one("#current-path", Label).update(str(self._current_dir))

        # ".." entry to go up (not shown at filesystem root)
        if self._current_dir.parent != self._current_dir:
            option_list.add_option(Option("../", id=".."))

        # List subdirectories, sorted case-insensitively; dot-directories
        # are hidden unless the user toggled them visible.
        try:
            entries = sorted(
                (
                    e
                    for e in self._current_dir.iterdir()
                    if e.is_dir()
                    and (self._show_hidden or not e.name.startswith("."))
                ),
                key=lambda e: e.name.lower(),
            )
        except OSError:
            entries = []

        for entry in entries:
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
        self._rebuild_options()

    def _activate_option(self, option_id: str) -> None:
        """Handle activation (Enter/click) on an option."""
        if option_id == "..":
            self._navigate_to(self._current_dir.parent)
        else:
            path = Path(option_id)
            if path.is_dir():
                self._navigate_to(path)

    # -- message handlers ---------------------------------------------------

    def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        if event.option_id is not None:
            self._activate_option(event.option_id)

    # -- actions -------------------------------------------------------------

    def action_move_up(self) -> None:
        self._move_highlight(-1)

    def action_move_down(self) -> None:
        self._move_highlight(1)

    def action_toggle_hidden(self) -> None:
        """Toggle showing hidden (dot) directories (key: Ctrl+H)."""
        self._show_hidden = not self._show_hidden
        self._rebuild_options()

    def action_select(self) -> None:
        """Select the current directory as the result."""
        self.dismiss(str(self._current_dir))

    def action_cancel(self) -> None:
        self.dismiss(None)


class AgentManagementModal(ModalScreen[dict[str, Agent] | None]):
    """Manage the file's agent master list.

    Shows all agents. Keys:
    - a: add a new agent (prompts for ID then name)
    - d: delete the highlighted agent
    - r: rename the highlighted agent
    - j/k or arrows: move the highlight
    - Enter / Escape: close and return the edited agent list

    The modal edits an in-memory copy of the agent list. The caller applies
    the result on close. Deleting an agent does not clear it from tasks
    that reference it — those tasks keep their free-text assignee value.
    """

    CSS = DIALOG_CSS + """
AgentManagementModal { align: center middle; }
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
        Binding("escape", "close", "Close"),
        Binding("enter", "close", "Close"),
        Binding("a", "add", "Add"),
        Binding("d", "delete", "Delete"),
        Binding("r", "rename", "Rename"),
        Binding("j", "move_down", "Down", show=False),
        Binding("k", "move_up", "Up", show=False),
        Binding("down", "move_down", "Down", show=False),
        Binding("up", "move_up", "Up", show=False),
    ]

    def __init__(self, title: str, agents: list[Agent]) -> None:
        super().__init__()
        self._title = title
        self._agents: dict[str, Agent] = {a.id: a for a in agents}

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self._title, id="title")
            yield OptionList(id="options")
            yield Label("", id="error")
            yield Label(
                "a: add · d: delete · r: rename · Enter/Escape: close",
                id="hint",
            )

    def on_mount(self) -> None:
        self._rebuild_options()
        self.query_one("#options", OptionList).focus()

    def _rebuild_options(self) -> None:
        option_list = self.query_one("#options", OptionList)
        option_list.clear_options()
        if not self._agents:
            option_list.add_option(Option("(no agents defined)", id=None))
        else:
            for agent in sorted(self._agents.values(), key=lambda a: a.id):
                option_list.add_option(
                    Option(f"{agent.name} ({agent.id})", id=agent.id)
                )
        if option_list.option_count:
            option_list.highlighted = 0

    def _selected_agent_id(self) -> str | None:
        option_list = self.query_one("#options", OptionList)
        highlighted = option_list.highlighted_option
        if highlighted is not None and highlighted.id is not None:
            return str(highlighted.id)
        return None

    def _move_highlight(self, delta: int) -> None:
        option_list = self.query_one("#options", OptionList)
        if not option_list.option_count:
            return
        current = option_list.highlighted
        start = current if current is not None else (-1 if delta > 0 else 0)
        option_list.highlighted = max(
            0, min(start + delta, option_list.option_count - 1)
        )

    def _set_error(self, message: str) -> None:
        self.query_one("#error", Label).update(message)

    # -- actions -------------------------------------------------------------

    def action_add(self) -> None:
        """Prompt for a new agent ID, then name."""
        self.app.push_screen(
            TextPromptModal("Add agent — ID (short slug, e.g. 'vibe')", "ID"),
            self._on_add_id,
        )

    def _on_add_id(self, agent_id: str | None) -> None:
        if agent_id is None:
            return
        agent_id = agent_id.strip()
        if not agent_id:
            self._set_error("ID must not be empty")
            return
        if "[" in agent_id or "]" in agent_id:
            self._set_error("ID must not contain '[' or ']'")
            return
        if agent_id in self._agents:
            self._set_error(f"Agent '{agent_id}' already exists")
            return
        self.app.push_screen(
            TextPromptModal(f"Add agent '{agent_id}' — display name", "Name"),
            lambda name: self._on_add_name(agent_id, name),
        )

    def _on_add_name(self, agent_id: str, name: str | None) -> None:
        if name is None:
            return
        name = name.strip()
        if not name:
            self._set_error("Name must not be empty")
            return
        self._agents[agent_id] = Agent(id=agent_id, name=name)
        self._set_error("")
        self._rebuild_options()

    def action_delete(self) -> None:
        agent_id = self._selected_agent_id()
        if agent_id is None:
            self._set_error("No agent selected")
            return
        agent = self._agents[agent_id]
        self.app.push_screen(
            ConfirmModal(
                "Delete agent",
                f"Delete agent '{agent.name} ({agent.id})'?\n\n"
                f"Tasks assigned to '{agent.id}' keep their assignee value.",
                confirm_label="Delete",
            ),
            lambda confirmed: self._on_delete_confirmed(agent_id, confirmed),
        )

    def _on_delete_confirmed(self, agent_id: str, confirmed: bool) -> None:
        if not confirmed:
            return
        del self._agents[agent_id]
        self._set_error("")
        self._rebuild_options()

    def action_rename(self) -> None:
        agent_id = self._selected_agent_id()
        if agent_id is None:
            self._set_error("No agent selected")
            return
        agent = self._agents[agent_id]
        self.app.push_screen(
            TextPromptModal(
                f"Rename agent '{agent.id}'", "Name", initial=agent.name
            ),
            lambda name: self._on_rename(agent_id, name),
        )

    def _on_rename(self, agent_id: str, name: str | None) -> None:
        if name is None:
            return
        name = name.strip()
        if not name:
            self._set_error("Name must not be empty")
            return
        self._agents[agent_id] = Agent(id=agent_id, name=name)
        self._set_error("")
        self._rebuild_options()

    def action_move_up(self) -> None:
        self._move_highlight(-1)

    def action_move_down(self) -> None:
        self._move_highlight(1)

    def action_close(self) -> None:
        self.dismiss(dict(self._agents))


@dataclass
class SearchResult:
    """The result of a SearchModal, including UI state for restoration.

    Carries both the selected task ID (None if cancelled) and the search
    UI state (query text, highlighted task ID) so the caller can restore
    them on the next invocation.
    """

    task_id: str | None  # selected task ID, or None if cancelled
    query: str  # the search query text
    highlighted_id: str | None  # highlighted task ID in the results list


class SearchModal(ModalScreen[SearchResult]):
    """Live task search across all loaded flan files.

    Type search terms (space-separated) in the input; the results list
    updates as you type (debounced for responsiveness). A task matches
    when every term appears as a case-insensitive substring of at least
    one task field — all fields are searched, including dates, status,
    commit, and assignee.

    - Up/Down: navigate results (works while typing in the input)
    - Tab: switch focus between the input and the results list
    - j/k: navigate results (when the results list has focus)
    - Enter: jump to the highlighted task in the tree
    - Escape: cancel

    Results show the task label with its short ID. Debouncing (150ms)
    keeps the UI responsive during fast typing without sacrificing
    live feedback.

    The dialog accepts an initial query and highlighted task ID,
    restoring them on open. It dismisses with a SearchResult carrying
    the final query and highlight so the caller can restore them on
    the next invocation.

    Note: j/k are typed as characters while the search input has focus
    (standard Textual behavior — printable keys go to the focused
    Input). Press Tab to move focus to the results list for vim-style
    j/k navigation. Up/Down arrows work regardless of focus.
    """

    CSS = DIALOG_CSS + """
SearchModal { align: center middle; }
#results {
    height: auto;
    max-height: 20;
    margin: 1 0;
    border: solid $secondary;
}
#hint {
    color: $text-muted;
}
#count {
    color: $text-muted;
}
"""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("tab", "toggle_focus", "Toggle focus", show=False),
        Binding("j", "move_down", "Down", show=False),
        Binding("k", "move_up", "Up", show=False),
        Binding("down", "move_down", "Down", show=False),
        Binding("up", "move_up", "Up", show=False),
    ]

    # Debounce interval (seconds) for live search updates.
    SEARCH_DEBOUNCE = 0.15

    def __init__(
        self,
        title: str,
        flan_files: list[FlanFile],
        initial_query: str = "",
        initial_highlighted_id: str | None = None,
    ) -> None:
        super().__init__()
        self._title = title
        self._flan_files = flan_files
        self._initial_query = initial_query
        self._initial_highlighted_id = initial_highlighted_id
        self._results: list[Task] = []
        self._search_timer: Timer | None = None
        self._last_searched_query: str | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self._title, id="title")
            yield Input(
                value=self._initial_query,
                placeholder="Search tasks...",
                id="query",
            )
            yield OptionList(id="results")
            yield Label("", id="count")
            yield Label(
                "Enter: jump · ↑/↓: navigate · Tab: switch focus (j/k) · Escape: cancel",
                id="hint",
            )

    def on_mount(self) -> None:
        # If restoring a previous query, run the search immediately
        # (not debounced) and restore the highlighted selection.
        if self._initial_query:
            self._run_search(self._initial_query)
            self._restore_highlight()
        self.query_one("#query", Input).focus()

    def on_unmount(self) -> None:
        if self._search_timer is not None:
            self._search_timer.stop()

    # -- search -------------------------------------------------------------

    def _schedule_search(self) -> None:
        """Debounce: cancel any pending search and schedule a new one."""
        if self._search_timer is not None:
            self._search_timer.stop()
        query = self.query_one("#query", Input).value
        self._search_timer = self.set_timer(
            self.SEARCH_DEBOUNCE, lambda: self._run_search(query)
        )

    def _run_search(self, query: str) -> None:
        """Execute the search and rebuild the results list."""
        self._last_searched_query = query
        self._results = search_tasks(self._flan_files, query)
        option_list = self.query_one("#results", OptionList)
        option_list.clear_options()
        for task in self._results:
            option_list.add_option(
                Option(f"{task.label} ({task.id[:8]})", id=task.id)
            )
        count_label = self.query_one("#count", Label)
        if query.strip():
            n = len(self._results)
            count_label.update(f"{n} result{'s' if n != 1 else ''}")
        else:
            count_label.update("")
        if option_list.option_count:
            option_list.highlighted = 0

    def _restore_highlight(self) -> None:
        """Restore the highlighted option from the initial highlighted ID."""
        if self._initial_highlighted_id is None:
            return
        option_list = self.query_one("#results", OptionList)
        for i in range(option_list.option_count):
            option = option_list.get_option_at_index(i)
            if option.id == self._initial_highlighted_id:
                option_list.highlighted = i
                return

    def _current_state(self) -> tuple[str, str | None]:
        """Return the current (query, highlighted_id) for the result."""
        query = self.query_one("#query", Input).value
        option_list = self.query_one("#results", OptionList)
        highlighted = option_list.highlighted_option
        highlighted_id = (
            str(highlighted.id)
            if highlighted is not None and highlighted.id is not None
            else None
        )
        return query, highlighted_id

    # -- navigation -----------------------------------------------------------

    def _move_highlight(self, delta: int) -> None:
        option_list = self.query_one("#results", OptionList)
        if not option_list.option_count:
            return
        current = option_list.highlighted
        start = current if current is not None else (-1 if delta > 0 else 0)
        option_list.highlighted = max(
            0, min(start + delta, option_list.option_count - 1)
        )

    # -- message handlers ---------------------------------------------------

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "query":
            # Textual fires Input.Changed on mount when the input is
            # pre-filled with the restored query. The search already ran
            # in on_mount and the highlight was restored — scheduling a
            # debounced re-search here would reset the highlight to 0
            # when the timer fires, clobbering the restored selection.
            if event.value == self._last_searched_query:
                return
            self._schedule_search()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        # Enter in the query input: jump to the highlighted result.
        if event.input.id == "query":
            self._select_highlighted()

    def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        # Enter / click while the results list itself has focus.
        if event.option_id is not None:
            query, _ = self._current_state()
            self.dismiss(
                SearchResult(
                    task_id=str(event.option_id),
                    query=query,
                    highlighted_id=str(event.option_id),
                )
            )

    def _select_highlighted(self) -> None:
        """Dismiss with the highlighted result's task ID, if any."""
        query, highlighted_id = self._current_state()
        self.dismiss(
            SearchResult(
                task_id=highlighted_id,
                query=query,
                highlighted_id=highlighted_id,
            )
        )

    # -- actions -------------------------------------------------------------

    def action_move_up(self) -> None:
        self._move_highlight(-1)

    def action_move_down(self) -> None:
        self._move_highlight(1)

    def action_toggle_focus(self) -> None:
        """Switch focus between the query input and the results list.

        The input has focus initially for immediate typing. Tab moves
        focus to the results list, where j/k navigate (printable keys
        are consumed by the Input while it has focus, so j/k only work
        as navigation when the results list is focused). Tab again
        returns focus to the input.
        """
        query = self.query_one("#query", Input)
        results = self.query_one("#results", OptionList)
        if self.focused is query:
            results.focus()
        else:
            query.focus()

    def action_cancel(self) -> None:
        query, highlighted_id = self._current_state()
        self.dismiss(
            SearchResult(
                task_id=None,
                query=query,
                highlighted_id=highlighted_id,
            )
        )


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
            ("/", "Search tasks across all files (jump to result)"),
            ("G", "Go to task by ID (full UUID or short prefix)"),
        ],
    ),
    (
        "Tasks",
        [
            ("a", "Add a new task to the selected folder"),
            ("A", "Add a new task dependent on the selected task"),
            ("I", "Import tasks from a JSON file into the selected folder"),
            ("e", "Edit the selected task or folder"),
            ("d", "Delete the selected task or folder"),
            ("c", "Cycle task status: new → implemented → complete"),
            ("D", "Edit task dependencies (same file only)"),
            ("[ / ]", "Cycle task assignee backward / forward"),
            ("K / J", "Move a new task or folder up / down within its group (shift+k / shift+j)"),
            ("Ctrl+Shift+A", "Manage agents (add, rename, delete)"),
        ],
    ),
    (
        "Standard actions (user config)",
        [
            (
                spec.key,
                f"{spec.label} command — set in Settings (S); "
                "unconfigured keys show a toast"
                + (
                    "; asks \"Resume session?\" when the task has a "
                    "session ID and a resume command is configured"
                    if spec.name == "ai"
                    else ""
                ),
            )
            for spec in STANDARD_ACTIONS
        ],
    ),
    (
        "Folders",
        [
            ("f", "Add a virtual folder (grouping only, no directory)"),
            ("F", "Add a real folder linked to a filesystem directory"),
            ("t", "Attach a directory to a virtual folder"),
            ("o", "Open a terminal in the selected folder's directory"),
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
            ("z", "Cycle focus: open tasks → folders without tasks → off"),
            ("n", "Toggle dependency graph panel (hidden at ≤80 columns)"),
            ("y", "Copy the selected item's full ID to the clipboard"),
            ("R", "Refresh folder status lines"),
            ("Click 📁/📄", "Open a terminal in that folder's directory"),
        ],
    ),
    (
        "General",
        [
            ("?", "Show this help"),
            ("S", "Settings (status command, standard actions, custom keys)"),
            ("q", "Quit"),
        ],
    ),
]


@dataclass
class SettingsResult:
    """The Settings dialog's complete user-config result."""

    status_command: str
    commands: list[Command]
    actions: dict[str, ActionConfig]


class SettingsModal(ModalScreen[SettingsResult | None]):
    """User-level settings for status, standard actions, and custom keys.

    Three independently scrollable tabs separate folder status, standard
    actions, and custom commands; the button row stays outside the tabs.
    Standard actions have fixed keys and labels, while custom commands have
    Add / Edit / Delete buttons and an inline form. Returns a SettingsResult
    on save, or None on cancel. Enter in the status or a standard-action
    command input saves everything; Escape cancels.
    """

    CSS = DIALOG_CSS + """
SettingsModal { align: center middle; }
SettingsModal #dialog {
    width: 96;
    max-width: 95%;
    height: 80%;
    overflow: hidden;
}
#settings-tabs {
    height: 1fr;
}
#settings-tabs ContentSwitcher,
#settings-tabs TabPane {
    height: 1fr;
}
.settings-pane {
    height: 1fr;
    padding-top: 1;
}
.settings-pane Label {
    width: 100%;
    height: auto;
}
#hint, #actions-hint, #commands-hint {
    color: $text-muted;
    height: auto;
    margin-top: 1;
}
.action-label {
    height: auto;
    margin-top: 1;
    color: $text-muted;
}
.action-row {
    height: 3;
}
.action-row Input {
    width: 1fr;
}
.action-row Checkbox {
    width: auto;
    margin-left: 1;
}
.action-row Checkbox:disabled {
    color: $text-muted;
    text-style: dim;
}
#default-command {
    color: $text-muted;
    height: auto;
    margin-top: 1;
}
.section {
    text-style: bold;
    color: $accent;
    margin-top: 1;
}
#commands {
    height: auto;
    max-height: 10;
    margin: 1 0;
    border: solid $secondary;
}
#cmd-buttons {
    height: auto;
}
#cmd-buttons Button {
    margin-right: 2;
}
#cmd-error {
    color: $error;
    height: auto;
}
#form {
    display: none;
    border: solid $secondary;
    padding: 0 1;
    margin-top: 1;
    height: auto;
}
#form-error {
    color: $error;
    height: auto;
}
#form-buttons {
    height: auto;
    margin-top: 1;
}
#form-buttons Button {
    margin-right: 2;
}
"""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(
        self,
        current_command: str,
        commands: list[Command],
        actions: dict[str, ActionConfig] | None = None,
    ) -> None:
        super().__init__()
        self._current_command = current_command
        self._commands = list(commands)
        self._actions = dict(actions or {})
        self._editing: int | None = None  # index being edited; None = adding

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("Settings", id="title")
            with TabbedContent(initial="status-pane", id="settings-tabs"):
                with TabPane("Folder status", id="status-pane"):
                    with VerticalScroll(classes="settings-pane"):
                        yield Label("Folder status command", classes="section")
                        yield Input(value=self._current_command, id="command")
                        yield Label(
                            "Run in each real folder's directory; {path} expands "
                            "to the folder path. The first output line shows in "
                            "the tree, the full output in the detail panel. Empty "
                            "disables folder statuses. Stored in your user config, "
                            "never in flan.toml.",
                            id="hint",
                        )
                        yield Label(
                            f"Default: {DEFAULT_STATUS_COMMAND}",
                            id="default-command",
                        )
                with TabPane("Standard actions", id="actions-pane"):
                    with VerticalScroll(classes="settings-pane"):
                        yield Label(
                            "Fixed keys with user-configured commands. Placeholders "
                            "{id}, {short_id}, {path}, {label} and {session_id} "
                            "expand like custom commands; an empty command leaves "
                            "the action unconfigured.",
                            id="actions-hint",
                        )
                        for spec in STANDARD_ACTIONS:
                            action = self._actions.get(spec.name)
                            yield Label(
                                f"{spec.key} — {spec.label}", classes="action-label"
                            )
                            with Horizontal(classes="action-row"):
                                yield Input(
                                    value=action.command if action else "",
                                    placeholder=(
                                        "Command template (empty = not configured)"
                                    ),
                                    id=f"action-{spec.name}-command",
                                )
                                yield Checkbox(
                                    "Terminal",
                                    value=action.terminal if action else True,
                                    id=f"action-{spec.name}-terminal",
                                )
                                yield Checkbox(
                                    "Close on exit",
                                    value=(
                                        action.close_on_exit if action else False
                                    ),
                                    id=f"action-{spec.name}-close",
                                )
                            if spec.name == "ai":
                                yield Label(
                                    "Resume command (optional) — offered as "
                                    "\"Resume session?\" when the task has a "
                                    "session ID recorded. Shares the Terminal "
                                    "and Close on exit settings above.",
                                    classes="action-label",
                                )
                                with Horizontal(classes="action-row"):
                                    yield Input(
                                        value=(
                                            action.resume_command
                                            if action and action.resume_command
                                            else ""
                                        ),
                                        placeholder=(
                                            "e.g. vibe --resume {session_id}"
                                        ),
                                        id="action-ai-resume-command",
                                    )
                                    yield Checkbox(
                                        "Terminal",
                                        value=(
                                            action.terminal if action else True
                                        ),
                                        id="action-ai-resume-terminal",
                                        disabled=True,
                                    )
                                    yield Checkbox(
                                        "Close on exit",
                                        value=(
                                            action.close_on_exit
                                            if action
                                            else False
                                        ),
                                        id="action-ai-resume-close",
                                        disabled=True,
                                    )
                                yield Checkbox(
                                    "Generate & record a session ID before "
                                    "starting a new session",
                                    value=(
                                        action.generate_session_id
                                        if action
                                        else False
                                    ),
                                    id="action-ai-generate-session-id",
                                )
                                yield Label(
                                    "Records a freshly generated UUID as the "
                                    "selected task's session ID before running "
                                    "the command above, so {session_id} expands "
                                    "to it — pair with a command like "
                                    "vibe --session-id {session_id} '/flan "
                                    "please pick up {id}'. New sessions always "
                                    "get a fresh ID (the AI CLI refuses to "
                                    "reuse a saved one); Resume reuses the "
                                    "recorded ID. Tasks only — folders show a "
                                    "warning and run nothing.",
                                    classes="action-label",
                                )
                with TabPane("Custom commands", id="commands-pane"):
                    with VerticalScroll(classes="settings-pane"):
                        yield OptionList(id="commands", markup=False)
                        with Horizontal(id="cmd-buttons"):
                            yield Button("Add", id="add")
                            yield Button("Edit", id="edit")
                            yield Button("Delete", id="delete")
                        yield Label("", id="cmd-error")
                        yield Label(
                            "Each entry runs on a keypress; {id}, {short_id}, "
                            "{path}, {label} and {session_id} expand to the "
                            "selected item, "
                            "shell-quoted (do not add your own quotes around them). "
                            "{path} is the nearest real folder, like the o key. "
                            "Custom keys override built-in bindings. Stored in your "
                            "user config, never in flan.toml.",
                            id="commands-hint",
                        )
                        with Vertical(id="form"):
                            yield Label("Key", classes="section")
                            yield Input(
                                placeholder="e.g. b or ctrl+x", id="form-key"
                            )
                            yield Label("Command", classes="section")
                            yield Input(
                                placeholder=(
                                    "e.g. vibe '/flan please pick up {id}'"
                                ),
                                id="form-command",
                            )
                            yield Label(
                                "Description (shown in help)", classes="section"
                            )
                            yield Input(
                                placeholder="e.g. Pick up task in Vibe",
                                id="form-description",
                            )
                            yield Checkbox(
                                "Open in a terminal and run the command inside",
                                value=True,
                                id="form-terminal",
                            )
                            yield Checkbox(
                                "Close the terminal when the command finishes",
                                value=False,
                                id="form-close-on-exit",
                            )
                            yield Label("", id="form-error")
                            with Horizontal(id="form-buttons"):
                                yield Button(
                                    "Save entry", variant="primary", id="form-save"
                                )
                                yield Button(
                                    "Cancel entry", id="form-cancel"
                                )
            with Horizontal(id="buttons"):
                yield Button("Save", variant="primary", id="save")
                yield Button("Reset to default", id="reset")
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        self._rebuild_commands()
        self.query_one("#command", Input).focus()

    # -- command list ------------------------------------------------------

    def _rebuild_commands(self) -> None:
        option_list = self.query_one("#commands", OptionList)
        option_list.clear_options()
        for index, command in enumerate(self._commands):
            text = command.key
            text += f" — {command.description or command.command}"
            if not command.terminal:
                text += " (no terminal)"
            elif command.close_on_exit:
                text += " (closes on exit)"
            option_list.add_option(Option(Text(text), id=str(index)))
        if option_list.option_count:
            option_list.highlighted = 0
        self.query_one("#cmd-error", Label).update("")

    def _selected_command_index(self) -> int | None:
        highlighted = self.query_one("#commands", OptionList).highlighted
        if highlighted is None or highlighted >= len(self._commands):
            return None
        return highlighted

    # -- entry form ----------------------------------------------------------

    def _show_form(self, index: int | None) -> None:
        self._editing = index
        self.query_one("#form").display = True
        self.query_one("#form-error", Label).update("")
        if index is None:
            self.query_one("#form-key", Input).value = ""
            self.query_one("#form-command", Input).value = ""
            self.query_one("#form-description", Input).value = ""
            self.query_one("#form-terminal", Checkbox).value = True
            self.query_one("#form-close-on-exit", Checkbox).value = False
        else:
            command = self._commands[index]
            self.query_one("#form-key", Input).value = command.key
            self.query_one("#form-command", Input).value = command.command
            self.query_one("#form-description", Input).value = command.description
            self.query_one("#form-terminal", Checkbox).value = command.terminal
            self.query_one("#form-close-on-exit", Checkbox).value = command.close_on_exit
        self.query_one("#form-key", Input).focus()

    def _hide_form(self) -> None:
        self._editing = None
        self.query_one("#form").display = False

    def _save_form(self) -> None:
        key = self.query_one("#form-key", Input).value.strip()
        command = self.query_one("#form-command", Input).value.strip()
        description = self.query_one("#form-description", Input).value.strip()
        terminal = self.query_one("#form-terminal", Checkbox).value
        close_on_exit = self.query_one("#form-close-on-exit", Checkbox).value
        error = self.query_one("#form-error", Label)
        if not key:
            error.update("Key must not be empty")
            return
        if not command:
            error.update("Command must not be empty")
            return
        for index, existing in enumerate(self._commands):
            if index != self._editing and existing.key == key:
                error.update(f"Key {key!r} is already assigned")
                return
        entry = Command(
            key=key,
            command=command,
            terminal=terminal,
            description=description,
            close_on_exit=close_on_exit,
        )
        if self._editing is None:
            self._commands.append(entry)
        else:
            self._commands[self._editing] = entry
        self._hide_form()
        self._rebuild_commands()

    # -- message handlers ----------------------------------------------------

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "save":
            self._save_all()
        elif button_id == "reset":
            self.query_one("#command", Input).value = DEFAULT_STATUS_COMMAND
        elif button_id == "cancel":
            self.dismiss(None)
        elif button_id == "add":
            self._show_form(None)
        elif button_id == "edit":
            index = self._selected_command_index()
            if index is None:
                self.query_one("#cmd-error", Label).update(
                    "Select a command to edit"
                )
            else:
                self._show_form(index)
        elif button_id == "delete":
            index = self._selected_command_index()
            if index is None:
                self.query_one("#cmd-error", Label).update(
                    "Select a command to delete"
                )
            else:
                del self._commands[index]
                self._rebuild_commands()
        elif button_id == "form-save":
            self._save_form()
        elif button_id == "form-cancel":
            self._hide_form()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "command":
            self._save_all()
        elif event.input.id in ("form-key", "form-command", "form-description"):
            self._save_form()
        elif event.input.id.startswith("action-") and (
            event.input.id.endswith("-command")
            or event.input.id.endswith("-resume-command")
        ):
            self._save_all()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        """Mirror the AI action's Terminal/Close checkboxes onto the resume row.

        The resume command shares the AI action's ``terminal`` and
        ``close_on_exit`` settings (there is one pair stored per action, not
        per command). The resume row shows disabled checkboxes that reflect
        the shared values so it is clear the settings apply to both commands.
        """
        if event.checkbox.id == "action-ai-terminal":
            self.query_one("#action-ai-resume-terminal", Checkbox).value = (
                event.value
            )
        elif event.checkbox.id == "action-ai-close":
            self.query_one("#action-ai-resume-close", Checkbox).value = (
                event.value
            )

    def _save_all(self) -> None:
        actions: dict[str, ActionConfig] = {}
        for spec in STANDARD_ACTIONS:
            command = self.query_one(
                f"#action-{spec.name}-command", Input
            ).value.strip()
            if not command:
                continue
            resume_command: str | None = None
            generate_session_id = False
            if spec.name == "ai":
                raw_resume = self.query_one(
                    "#action-ai-resume-command", Input
                ).value.strip()
                resume_command = raw_resume or None
                generate_session_id = self.query_one(
                    "#action-ai-generate-session-id", Checkbox
                ).value
            actions[spec.name] = ActionConfig(
                command=command,
                terminal=self.query_one(
                    f"#action-{spec.name}-terminal", Checkbox
                ).value,
                close_on_exit=self.query_one(
                    f"#action-{spec.name}-close", Checkbox
                ).value,
                resume_command=resume_command,
                generate_session_id=generate_session_id,
            )
        self.dismiss(
            SettingsResult(
                status_command=self.query_one("#command", Input).value.strip(),
                commands=list(self._commands),
                actions=actions,
            )
        )

    def action_cancel(self) -> None:
        self.dismiss(None)


class HelpModal(ModalScreen[None]):
    """Scrollable keybinding reference with descriptions.

    Enter, Escape, or ? closes. Lists the user's custom command
    keybindings (from the user config) in their own section when any
    are configured.

    Each entry is a two-column row: a fixed-width key column and a
    flexible description column. Long descriptions wrap within the
    description column only, staying aligned under the description text
    rather than spilling to the left edge.

    The whole dialog is the scroll container (rather than a fixed-height
    scroll area nested in a height-capped box) so no content is ever
    clipped: at any terminal size everything is reachable by scrolling,
    and the dialog shrinks to fit when the content is short.
    """

    CSS = DIALOG_CSS + """
HelpModal { align: center middle; }
HelpModal #dialog {
    width: 96;
    max-width: 95%;
}
.help-section {
    text-style: bold;
    color: $accent;
    margin-top: 1;
}
.help-row {
    height: auto;
}
.help-key {
    width: 16;
    text-style: bold;
    color: $primary;
}
.help-desc {
    width: 1fr;
}
#hint {
    color: $text-muted;
    margin-top: 1;
}
"""

    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("enter", "close", "Close"),
        Binding("question_mark", "close", "Close"),
    ]

    def __init__(self, commands: list[Command] | None = None) -> None:
        super().__init__()
        self._commands = commands or []

    def _help_row(self, key: str, description: str) -> ComposeResult:
        """Yield a two-column row: fixed-width key + wrapping description."""
        with Horizontal(classes="help-row"):
            yield Label(f"  {key}", classes="help-key")
            yield Label(description, classes="help-desc")

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="dialog"):
            yield Label("Flan Keybindings", id="title")
            for section_title, entries in HELP_SECTIONS:
                yield Label(section_title, classes="help-section")
                for key, description in entries:
                    yield from self._help_row(key, description)
            if self._commands:
                yield Label("Custom commands (user config)", classes="help-section")
                for command in self._commands:
                    yield from self._help_row(
                        command.key,
                        command.description or command.command,
                    )
            yield Label("Press Enter, Escape, or ? to close", id="hint")

    def action_close(self) -> None:
        self.dismiss(None)
