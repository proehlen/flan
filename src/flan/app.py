"""Flan TUI — read-write tree editor (milestones M3–M5).

Renders the node hierarchy with task labels, focuses the node matched by
discovery (M2), shows reference subtrees read-through with a visible
file-boundary marker, and surfaces missing/conflict states (M3).

Editing (M5): add/edit/delete tasks and folders directly in the tree,
dependency editing via a fuzzy picker over same-file labels, and
split / merge-back / attach-directory operations. Edits write through to
the correct file per the governing rule — browsing a reference subtree
and editing there writes to the child file. Operations that would
strand dependency edges across a file boundary are refused with the
conflict list shown.

Key bindings (press ? in the TUI for a full help dialog):
- q: quit              ?: help
- a: add task          f: add virtual folder   F: add real folder
- A: add a task dependent on the selected task
- I: import tasks from a JSON file into the selected folder
- e: edit/rename       d: delete               D: edit dependencies
- s: split (inline → reference)                m: merge back (reference → inline)
- t: attach directory to a virtual folder      c: cycle task status
- y: copy the selected item's full ID to the clipboard
- o: open a terminal in the nearest real folder's directory (walks up the tree)
- g: git tool          v: AI CLI          E: file explorer
  (standard actions with user-configured commands; unconfigured actions show
  a toast). When the AI action has a resume command configured and the
  selected task has a session ID recorded, v asks "Resume session?" first.
  When the AI action has session-ID generation enabled, starting a new
  session first records a freshly generated UUID on the selected task, so
  the {session_id} placeholder expands to it (e.g. for
  vibe --session-id {session_id}).
  R: refresh folder status lines; S: settings
- Custom command keys: additional user-defined keybindings from the
  user-level config (~/.config/flan/config.json, "commands" list — see
  config.py). Each runs a shell command template with
  {id}/{short_id}/{path}/{label}/{session_id} placeholders against the
  selected item, either inside a new terminal in {path} or
  detached. Custom keys override built-in bindings; ? lists them.
- x: cut (mark with ✂)  p: paste into selected folder  Escape: cancel cut
- H: toggle completed task visibility (5 shown → hidden → all shown)
- z: cycle focus modes (open tasks → folders without tasks → off)
- n: toggle the dependency graph panel (auto-hidden at ≤80 columns)
- /: search tasks across all loaded files (jump to result in tree)
- G: go to task by ID (full UUID or short prefix)
- i: create a first flan file (only offered when no file is found)
- [: cycle assignee backward   ]: cycle assignee forward
- Ctrl+Shift+A: manage agents (add, rename, delete)

Cut/paste moves tasks and folders within or across files. Cross-file moves
go through boundary validation (dependency edges) and path recomputation
(real/reference nodes must stay within the target file's governed region).

Within each folder, implemented tasks appear first, then new tasks, then
deferred tasks (new tasks whose begin date is in the future), then
completed tasks last. Completed tasks are ordered by status change time
(most recently completed first). By default only the first 5 completed
tasks are shown per folder; a "show more" node appears when more are hidden.
Press Enter on that node to expand all completed tasks in that folder, or
use H to cycle visibility globally.

Folder labels show the number of non-completed, non-deferred (new +
implemented) tasks in their whole subtree as "Label (N)", aggregated up
every level and across reference boundaries; folders with no open tasks
show no count. Deferred tasks are excluded from the count and from focus
mode (z) — they are treated as not yet ready to start.

Session state (expanded folders, cursor position, completed-task visibility)
is persisted across sessions in the XDG state directory, keyed by flan file
path. Saved on tree expansion/collapse, cursor movement, and quit; restored
on next launch.

Folder status lines: every folder with a filesystem path (root, real,
reference) runs a user-configured shell command in its directory and shows
the first output line (dim) after its tree label; the full output appears
in the folder's detail panel. The command (default: vanilla git branch +
unpushed commits; commonly overridden with e.g. `mygit --branch-status`)
lives in the user-level config (~/.config/flan/config.json) — never in
flan.toml files, since it is arbitrary shell execution. Statuses are
computed in background threads (cached per folder path), and refresh at
startup, on R, and when the window regains focus (terminals with focus
reporting). Empty output, non-zero exit, or timeout shows nothing.

Layout is responsive: in windows wider than 80 columns the detail pane sits
beside the tree; at 80 columns or narrower it moves below the tree. The
orientation switches live when the terminal is resized. The detail pane
scrolls (mouse wheel / scrollbar) when the selected item's detail overflows
the pane's height, resetting to the top on each selection change.

Tree navigation (vim-style, also arrow keys):
- j / down: move cursor down       k / up: move cursor up
- h / left: collapse folder, or move to parent if already collapsed
- l / right: expand folder, or move to first child if already expanded

Mouse behavior:
- Single-click on a label: select only (no expand/collapse)
- Double-click on a label: toggle expand/collapse
- Single-click on the ▶/▼ icon: toggle expand/collapse
- Single-click on a real-folder icon (📁/📄): open a terminal in the nearest
  real folder's directory (walks up the tree from the clicked node)

The ▶/▼ toggle icons carry a U+FE0E text-presentation variation selector so
Rich and the terminal agree on their 1-cell width — without it, terminals
that render ▶ as a wide emoji would shift click detection onto the adjacent
folder icon.

Task statuses: new → implemented → complete. Agents move tasks between
new and implemented via the CLI (``flan implement``/``flan restart``,
recording a commit hash); changing status (including to complete) is
reserved for the human here in the TUI — via the ``c`` key to cycle, or
via the status dropdown in the task edit form (``e``). The commit hash
is also editable in that form (prefilled; clearing the field removes
the recorded commit).
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from rich.style import Style
from rich.text import Text
from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, VerticalScroll
from textual.dom import NoScreen
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Footer, Static, Tree
from textual.widgets._tree import TreeNode

from flan.config import (
    ActionConfig,
    STANDARD_ACTIONS,
    Command,
    expand_command,
    get_actions,
    get_commands,
    get_user,
    set_actions,
    set_commands,
)
from flan.discovery import DiscoveryError, discover, match_node
from flan.folderstatus import (
    FolderStatus,
    get_status_command,
    run_status_command,
    set_status_command,
)
from flan.graph import GraphPane, build_graph_lines
from flan.importer import ImportError, import_tasks, parse_import_file
from flan.model import (
    Agent,
    FlanFile,
    Node,
    NodeKind,
    NodeState,
    RecurrenceUnit,
    Source,
    Task,
    TaskStatus,
    ValidationError,
    load,
)
from flan.modals import (
    AgentManagementModal,
    ConfirmModal,
    DependencyPickerModal,
    DirectoryPickerModal,
    FolderDeleteModal,
    FolderDeleteResult,
    HelpModal,
    MessageModal,
    ResumeSessionModal,
    ResumeSessionResult,
    SearchModal,
    SearchResult,
    SettingsModal,
    SettingsResult,
    TaskFormModal,
    TaskFormResult,
    TextPromptModal,
)
from flan.operations import (
    BoundaryViolationError,
    OperationError,
    PlacementError,
    add_agent,
    add_real_folder,
    add_task,
    add_virtual_folder,
    attach_directory,
    create_file,
    delete_node,
    delete_successor,
    delete_task,
    dissolve_node,
    is_recurrence_modified,
    merge_back,
    move_node,
    move_task,
    remove_agent,
    rename_agent,
    rename_node,
    reorder_node,
    reorder_task,
    save_file,
    set_dependencies,
    set_task_assignee,
    set_task_commit,
    set_task_session_id,
    set_task_status,
    spawn_recurrence,
    split,
    update_task,
)
from flan.session import SessionState, load_session, save_session
from flan.terminal import TerminalNotFoundError, open_terminal
from flan.view import (
    BOUNDARY_MARKER,
    COMPLETE_MARKER,
    CONFLICT_MARKER,
    DEFERRED_MARKER,
    DEPENDENCY_MARKER,
    IMPLEMENTED_MARKER,
    MISSING_MARKER,
    REAL_MARKER,
    SHOW_MORE_MARKER,
    VIRTUAL_MARKER,
    ViewNode,
    build_view,
)

# Polling interval (seconds) for detecting external changes to loaded files.
POLL_INTERVAL = 2.0

# Terminal width (columns) at or below which the detail pane moves below
# the tree instead of beside it.
NARROW_LAYOUT_MAX_WIDTH = 80

# Marker shown next to an item that has been cut (pending paste).
CUT_MARKER = "✂"

# Action name prefix for user-defined command keybindings. Custom bindings
# are registered as "run_custom_command(<index>)"; the prefix identifies
# them when re-registering (old custom bindings are removed by it).
CUSTOM_ACTION_PREFIX = "run_custom_command("


@dataclass
class CutItem:
    """Clipboard state for a pending cut/paste operation."""

    item_id: str
    source_path: Path  # path of the flan file containing the item
    is_task: bool
    label: str


def _task_state(task: Task) -> tuple:
    """Return a comparable tuple of a task's persisted state.

    Used for pre-mutation freshness checks: compares what the TUI displayed
    against what is currently on disk.
    """
    return (
        task.label,
        task.description,
        task.begin_date,
        task.target_date,
        task.status,
        task.commit,
        task.status_changed_at,
        tuple(task.depends_on),
        task.assignee,
        task.author,
        task.session_id,
    )


def _node_state(node: Node) -> tuple:
    """Return a comparable tuple of a node's persisted state.

    Excludes ``state`` (runtime-only, derived from filesystem at load time).
    """
    return (node.kind, node.label, node.parent, node.path, node.source)


class MainContainer(Container):
    """Top-level layout container with a responsive orientation.

    Wide terminals place the detail pane beside the tree (horizontal
    layout); at or below ``NARROW_LAYOUT_MAX_WIDTH`` columns the ``narrow``
    class switches the container to a vertical layout so the detail pane
    sits below the tree. The class is toggled on every resize, including
    the initial layout.
    """

    def on_resize(self, event: events.Resize) -> None:
        self.set_class(event.size.width <= NARROW_LAYOUT_MAX_WIDTH, "narrow")


class DetailPane(VerticalScroll):
    """Scrollable detail pane for the selected item.

    Wraps a ``Static`` in a ``VerticalScroll`` so long task descriptions
    scroll into view instead of truncating at the pane's height. Content
    changes reset the scroll position to the top. Not focusable: the tree
    keeps keyboard focus and mouse-wheel scrolling works over the pane.
    """

    can_focus = False

    def __init__(self) -> None:
        super().__init__(Static(id="detail-content"), id="detail")

    def update(self, content: Text | str) -> None:
        """Replace the pane's content and scroll back to the top."""
        self.query_one("#detail-content", Static).update(content)
        self.scroll_home(animate=False)

    @property
    def content(self) -> Text | str:
        """The current content of the inner Static (for tests)."""
        return self.query_one("#detail-content", Static).content


class FlanTree(Tree[ViewNode]):
    """Tree widget with vim-style navigation keybindings.

    Adds h/j/k/l (and left/right arrows) for tree navigation, following
    the convention used in vim file explorers (NERDTree, netrw) and other
    TUI tools:

    - j / down: move cursor down
    - k / up: move cursor up
    - h / left: collapse the current node if expanded; if already collapsed
      or a leaf, move cursor to the parent node
    - l / right: expand the current node if it has children and is collapsed;
      if already expanded, move cursor to the first child

    The h/l keys also solve the ergonomic problem of reaching for Enter to
    toggle folders — expansion is controlled from the home row.

    Mouse behavior: single-click on a label only selects (no expand/collapse).
    Double-click on a label toggles expand/collapse. Single-click on the
    expand/collapse icon (▶/▼) toggles immediately. Single-click on a
    real-folder icon (📁/📄) opens a terminal in the nearest real folder's
    directory (walking up the tree if needed).
    """

    # Prevent single-click on a label from toggling expansion.
    auto_expand = False

    # Override Textual's default toggle icons with explicit text-presentation
    # variation selectors (U+FE0E). Without them, ▶/▼ have ambiguous width:
    # Rich calculates 1 cell (East Asian Width = Neutral) but many terminals
    # render them as 2-cell emoji. The mismatch shifts click detection so that
    # clicks on the visual toggle icon land on the adjacent folder icon's
    # cells. U+FE0E forces both Rich and the terminal to agree on 1-cell width.
    ICON_NODE = "▶\uFE0E "
    ICON_NODE_EXPANDED = "▼\uFE0E "

    BINDINGS = [
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        Binding("h", "collapse_or_parent", "Collapse/Parent", show=False),
        Binding("l", "expand_or_child", "Expand/Child", show=False),
        Binding("left", "collapse_or_parent", "Collapse/Parent", show=False),
        Binding("right", "expand_or_child", "Expand/Child", show=False),
    ]

    class Scrolled(Message):
        """Posted when the vertical scroll position changes by a whole row."""

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        if round(old_value) != round(new_value):
            self.post_message(self.Scrolled())

    async def _on_click(self, event: events.Click) -> None:
        """Handle mouse clicks: double-click toggles, icon click toggles.

        Single-click on a label only moves the cursor and selects (no
        expand/collapse). Double-click on a label toggles expansion.
        Single-click on the expand/collapse icon (▶/▼) toggles immediately.
        Single-click on a real-folder icon (📁/📄) opens a terminal in
        the nearest real folder's directory (walking up the tree).

        Calls ``event.prevent_default()`` so the base ``Tree._on_click``
        handler is not also invoked — Textual dispatches ``_on_click`` to
        every class in the MRO, and the base handler would toggle a second
        time on icon clicks (canceling out our toggle).
        """
        event.prevent_default()
        async with self.lock:
            meta = event.style.meta
            if "line" not in meta:
                return
            cursor_line = meta["line"]
            node = self.get_node_at_line(cursor_line)
            if node is None:
                return

            if meta.get("toggle", False):
                # Click on the ▶/▼ icon — toggle immediately.
                self._toggle_node(node)
            elif meta.get("flan_folder_icon", False):
                # Click on a real-folder icon (📁/📄) — open a terminal.
                self.cursor_line = cursor_line
                self.app.action_open_terminal()
            elif event.chain >= 2:
                # Double-click on the label — toggle expansion.
                self.cursor_line = cursor_line
                self._toggle_node(node)
            else:
                # Single click on the label — select only, no toggle.
                self.cursor_line = cursor_line
                await self.run_action("select_cursor")

    def action_collapse_or_parent(self) -> None:
        """Collapse the current node, or move to parent if already collapsed."""
        node = self.cursor_node
        if node is None:
            return
        if node.is_expanded and node.children:
            node.collapse()
        elif node.parent is not None:
            self.move_cursor(node.parent)

    def action_expand_or_child(self) -> None:
        """Expand the current node, or move to first child if already expanded."""
        node = self.cursor_node
        if node is None:
            return
        if node.allow_expand and not node.is_expanded:
            node.expand()
        elif node.is_expanded and node.children:
            self.move_cursor(node.children[0])


class FlanApp(App):
    """Flan TUI — read-write tree editor for flan files."""

    CSS = """
    #main {
        layout: horizontal;
    }
    #main.narrow {
        layout: vertical;
    }
    #tree {
        width: 3fr;
    }
    #graph {
        width: 2fr;
        height: 100%;
        border-left: solid $primary;
        overflow: hidden;
    }
    #detail {
        width: 2fr;
        height: 100%;
        border-left: solid $primary;
    }
    #detail-content {
        padding: 1 2;
        height: auto;
    }
    #main.narrow #tree {
        width: 1fr;
        height: 3fr;
    }
    #main.narrow #detail {
        width: 1fr;
        height: 2fr;
        border-left: none;
        border-top: solid $primary;
    }
    #main.narrow #graph {
        display: none;
    }
    #main.no-graph #graph {
        display: none;
    }
    """

    BINDINGS = [
        *[
            Binding(spec.key, spec.action, spec.label, show=False)
            for spec in STANDARD_ACTIONS
        ],
        Binding("q", "quit", "Quit"),
        Binding("question_mark", "help", "Help"),
        Binding("a", "add_task", "Add task", show=False),
        Binding("A", "add_dependent_task", "Add dependent task", show=False),
        Binding("f", "add_virtual", "Add folder", show=False),
        Binding("F", "add_real", "Add real folder", show=False),
        Binding("e", "edit", "Edit", show=False),
        Binding("d", "delete", "Delete", show=False),
        Binding("D", "dependencies", "Deps", show=False),
        Binding("n", "toggle_graph", "Graph", show=False),
        Binding("s", "split", "Split", show=False),
        Binding("m", "merge_back", "Merge back", show=False),
        Binding("t", "attach", "Attach dir", show=False),
        Binding("c", "cycle_status", "Status", show=False),
        Binding("y", "copy_id", "Copy ID", show=False),
        Binding("x", "cut", "Cut", show=False),
        Binding("p", "paste", "Paste", show=False),
        Binding("escape", "cancel_cut", "Cancel cut", show=False),
        Binding("H", "toggle_completed", "Toggle completed", show=False),
        Binding("z", "focus", "Focus", show=False),
        Binding("i", "create_file", "Create file", show=False),
        Binding("I", "import_tasks", "Import tasks", show=False),
        Binding("o", "open_terminal", "Open terminal", show=False),
        Binding("R", "refresh_statuses", "Refresh status", show=False),
        Binding("S", "settings", "Settings", show=False),
        Binding("left_square_bracket", "assignee_prev", "Assignee prev", show=False),
        Binding("right_square_bracket", "assignee_next", "Assignee next", show=False),
        Binding("ctrl+shift+a", "manage_agents", "Agents", show=False),
        Binding("K", "move_task_up", "Move task/folder up", show=False),
        Binding("J", "move_task_down", "Move task/folder down", show=False),
        Binding("slash", "search", "Search", show=False),
        Binding("G", "goto_id", "Go to ID", show=False),
    ]

    def __init__(self, start: Path | None = None) -> None:
        super().__init__()
        self.start = start or Path.cwd()
        self.view_root: ViewNode | None = None
        self._flan_path: Path | None = None
        self._no_file = False  # True when no flan file was found at startup
        self._index: dict[str, TreeNode[ViewNode]] = {}
        # External change detection: path → last known mtime.
        self._file_mtimes: dict[Path, float] = {}
        # Expansion state preserved across external reloads.
        self._expanded_ids: set[str] = set()
        # Completed task visibility: hidden entirely, or per-folder expanded.
        self._hide_completed: bool = False
        self._expanded_completed: set[str] = set()
        # Focus mode cycling state: 0=off, 1=open tasks, 2=folders without tasks.
        self._focus_mode: int = 0
        # Whether session state has been loaded from disk (one-time on bootstrap).
        self._session_loaded: bool = False
        # Cut/paste clipboard: the item marked for moving, or None.
        # Named _cut_item to avoid conflicting with Textual's internal
        # _clipboard attribute (used by the clipboard property).
        self._cut_item: CutItem | None = None
        # Session saves are gated until startup restoration has finished:
        # reinstating expanded nodes and cursor position posts tree events
        # programmatically, which would otherwise cause a burst of redundant
        # writes on every launch.
        self._ui_ready: bool = False
        # Folder status command (user-level config; None = disabled).
        self._status_command: str | None = None
        # Cached status results per resolved folder path (None = nothing shown).
        self._status_cache: dict[Path, FolderStatus | None] = {}
        # Folder paths with a status command currently running.
        self._status_pending: set[Path] = set()
        # View node id → resolved folder path (rebuilt on every view rebuild).
        self._status_paths: dict[str, Path] = {}
        # Folder path → view node ids displaying it.
        self._status_nodes: dict[Path, list[str]] = {}
        # Generation counter: results from an older command are discarded.
        self._status_generation: int = 0
        # Bounds concurrent status subprocesses.
        self._status_semaphore = threading.Semaphore(4)
        # Timestamp of the last pass that spawned workers; the automatic
        # window-refocus hook debounces against it (manual R never does).
        self._last_status_schedule: float = 0.0
        # Standard action commands and additional user-defined keybindings.
        self._actions: dict[str, ActionConfig] = {}
        self._custom_commands: list[Command] = []
        # Search dialog state: retained across invocations within a session
        # so the user can refine or pick a different result without retyping.
        self._last_search_query: str = ""
        self._last_search_highlighted_id: str | None = None
        # Dependency graph panel visibility (key: n). The panel is also
        # hidden by CSS at narrow widths regardless of this flag.
        self._graph_visible: bool = True

    def compose(self) -> ComposeResult:
        with MainContainer(id="main"):
            yield FlanTree("Flan", id="tree")
            yield GraphPane()
            yield DetailPane()
        yield Footer()

    # ------------------------------------------------------------------
    # Startup
    # ------------------------------------------------------------------

    def on_mount(self) -> None:
        self._actions = get_actions()
        self._register_custom_commands()
        self._bootstrap()
        self.set_interval(POLL_INTERVAL, self._poll_external_changes)

    def _save_session_state(self) -> None:
        """Capture current UI state and persist it for the next session.

        Called on tree expansion/collapse and cursor movement (via the
        tree event handlers below) and on quit — not on a timer, so no
        writes happen while the user is idle. No-op until ``_ui_ready``
        is set (see ``_mark_ui_ready``). Best-effort: failures are
        silently ignored so they never disrupt the user.
        """
        if not self._ui_ready or self._flan_path is None or self.view_root is None:
            return
        try:
            self._capture_expansion_state()
            tree = self.query_one("#tree", FlanTree)
            cursor_id = (
                tree.cursor_node.data.id
                if tree.cursor_node is not None and tree.cursor_node.data is not None
                else None
            )
        except Exception:
            return  # DOM unavailable; skip this save cycle.
        state = SessionState(
            expanded_ids=self._expanded_ids,
            cursor_id=cursor_id,
            hide_completed=self._hide_completed,
            expanded_completed=self._expanded_completed,
        )
        try:
            save_session(self._flan_path, state)
        except OSError:
            pass  # Best-effort: don't crash if state dir is unwritable.

    def _mark_ui_ready(self) -> None:
        """Enable session saves once startup restoration has completed.

        Registered with ``call_after_refresh`` at the end of a successful
        ``_bootstrap``. The expansion and cursor events posted while
        reinstating session state are processed before this callback runs,
        so their saves are skipped while ``_ui_ready`` is still False.
        """
        self._ui_ready = True

    def _bootstrap(self) -> None:
        """Discover, load, and populate the tree.

        Also called after creating a first flan file, so the app opens
        the new file without a restart.
        """
        self._status_command = get_status_command()
        tree = self.query_one("#tree", FlanTree)
        try:
            result = discover(self.start)
        except DiscoveryError as error:
            self._show_no_file_state(error)
            return
        except ValidationError as error:
            tree.root.label = Text("Flan — error", style="bold red")
            self.query_one("#detail", DetailPane).update(Text(str(error)))
            return

        self._no_file = False
        self._flan_path = result.flan_file.path

        # Load persisted session state on first bootstrap only.
        if not self._session_loaded:
            self._session_loaded = True
            session = load_session(self._flan_path)
            self._expanded_ids = session.expanded_ids
            self._hide_completed = session.hide_completed
            self._expanded_completed = session.expanded_completed
        else:
            session = None

        self.view_root = build_view(
            result.flan_file,
            hide_completed=self._hide_completed,
            expanded_completed=self._expanded_completed,
        )
        self._update_file_mtimes()
        self._update_status_paths()

        root_view = self.view_root
        tree.root.label = self._label_for(root_view)
        tree.root.data = root_view
        self._index[root_view.id] = tree.root
        self._populate(tree.root, root_view)
        tree.root.expand()

        # Restore expanded nodes from session state (first bootstrap) or
        # from the in-memory set (subsequent reloads).
        self._restore_expansion_state()

        # Determine focus: session cursor > discovery match > root.
        focus = None
        if session is not None and session.cursor_id is not None:
            focus = self._index.get(session.cursor_id)
        if focus is None:
            focus = self._index.get(result.matched_node.id)
        if focus is None:
            focus = tree.root

        # Expand ancestors so the focus node is visible.
        ancestor = focus.parent
        while ancestor is not None:
            ancestor.expand()
            ancestor = ancestor.parent
        self.call_after_refresh(tree.move_cursor, focus)
        self._show_detail(focus.data if focus.data is not None else root_view)

        # Gate session saves until the restoration events posted above
        # (node expansions, cursor placement) have been processed.
        self.call_after_refresh(self._mark_ui_ready)

        for message in result.messages:
            self.notify(message, severity="warning", timeout=10)

        self._rebuild_graph()

    def _show_no_file_state(self, error: DiscoveryError) -> None:
        """No flan file exists yet: explain and offer first-run creation."""
        self._no_file = True
        self.view_root = None
        self._flan_path = None
        self._index.clear()
        self._file_mtimes.clear()
        self._status_paths.clear()
        self._status_nodes.clear()
        tree = self.query_one("#tree", FlanTree)
        tree.root.label = Text("Flan — no file found", style="bold yellow")
        tree.root.remove_children()
        self.query_one("#detail", DetailPane).update(
            Text.assemble(
                str(error),
                (
                    f"\n\nPress i to create a new flan file in "
                    f"{self.start.resolve()}",
                    "bold",
                ),
                (
                    "\nThe root folder is labeled after the directory; "
                    "rename it afterwards with e.",
                    "",
                ),
            )
        )

    def action_create_file(self) -> None:
        """Create the first flan file in the start directory (key: i).

        Only live in the no-file state; ignored while a modal is open.
        """
        if isinstance(self.screen, ModalScreen) or not self._no_file:
            return
        try:
            flan_file = create_file(self.start)
        except OperationError as error:
            self.notify(str(error), severity="error")
            return
        self.notify(
            f"Created {flan_file.path} — root labeled "
            f"'{flan_file.root.label}' ({flan_file.root.id[:8]})"
        )
        self._bootstrap()

    def action_help(self) -> None:
        """Show the keybinding help dialog (key: ?)."""
        if isinstance(self.screen, ModalScreen):
            return
        self.push_screen(HelpModal(self._custom_commands))

    # ------------------------------------------------------------------
    # Tree rendering (unchanged from M3)
    # ------------------------------------------------------------------

    def _populate(self, tree_node: TreeNode[ViewNode], view: ViewNode) -> None:
        """Recursively add the view's children to the tree widget.

        Tasks and show-more pseudo-nodes are leaf nodes — they can never
        have children — so they are added with ``add_leaf()`` to suppress
        the expand/collapse triangle indicator.
        """
        for child in view.children:
            if child.is_task or child.is_show_more:
                child_node = tree_node.add_leaf(self._label_for(child), data=child)
            else:
                child_node = tree_node.add(self._label_for(child), data=child)
            self._index[child.id] = child_node
            self._populate(child_node, child)

    def _label_for(self, view: ViewNode) -> Text:
        """Build the tree label: cut marker, folder-type icon, label, open-task
        count (folders), status, state.

        Folder-type icons for real folders (📁 inline, 📄 reference) carry
        style metadata (``flan_folder_icon``) so that clicks on them can be
        detected in ``FlanTree._on_click`` and trigger opening a terminal.
        """
        parts: list[tuple[str, str | Style]] = []
        if view.is_show_more:
            parts.append((view.label, "dim italic"))
            return Text.assemble(*parts)
        if self._cut_item is not None and view.id == self._cut_item.item_id:
            parts.append((f"{CUT_MARKER} ", "yellow"))
        if not view.is_task and view.node is not None:
            if view.boundary:
                icon_style = Style(color="cyan", meta={"flan_folder_icon": True})
                parts.append((f"{BOUNDARY_MARKER} ", icon_style))
            elif view.node.kind == NodeKind.VIRTUAL:
                parts.append((f"{VIRTUAL_MARKER} ", "dim"))
            elif view.node.kind == NodeKind.REAL:
                icon_style = Style(meta={"flan_folder_icon": True})
                parts.append((f"{REAL_MARKER} ", icon_style))
        label_style = "" if view.is_task else "bold"
        task = view.task if view.is_task else None
        if task is not None and task.status == TaskStatus.COMPLETE:
            label_style = "dim strike"
        elif task is not None and task.is_deferred():
            label_style = "dim"
        if task is not None and task.assignee is not None:
            parts.append((f"[{task.assignee}] ", "dim cyan"))
        parts.append((view.label, label_style))
        if (
            task is not None
            and task.author is not None
            and task.author != get_user()
        ):
            parts.append((f" by {task.author}", "dim italic"))
        if not view.is_task and view.open_count:
            # Folder label carries the count of non-completed, non-deferred
            # tasks in its whole subtree (aggregated up from descendants,
            # across reference boundaries). Zero counts are omitted entirely.
            parts.append((f" ({view.open_count})", "dim"))
        if task is not None:
            if task.depends_on:
                # Dependency badge: bare marker for one dependency, marker
                # plus count for several.
                count = len(task.depends_on)
                suffix = str(count) if count > 1 else ""
                parts.append((f" {DEPENDENCY_MARKER}{suffix}", "dim"))
            if task.status == TaskStatus.IMPLEMENTED:
                commit = f" {task.commit[:7]}" if task.commit else ""
                parts.append((f" {IMPLEMENTED_MARKER}{commit}", "green"))
            elif task.status == TaskStatus.COMPLETE:
                parts.append((f" {COMPLETE_MARKER}", "green"))
            elif task.is_deferred():
                begin = task.begin_date.isoformat() if task.begin_date else ""
                parts.append((f" {DEFERRED_MARKER} {begin}", "yellow"))
        if view.state == NodeState.CONFLICT:
            parts.append((f" {CONFLICT_MARKER}", "yellow"))
        elif view.state == NodeState.MISSING:
            parts.append((f" {MISSING_MARKER}", "red"))
        if self._status_command is not None and not view.is_task:
            path = self._status_paths.get(view.id)
            if path is not None:
                status = self._status_cache.get(path)
                if status is not None and status.line:
                    parts.append((f" {status.line}", "dim"))
        return Text.assemble(*parts)

    def _show_detail(self, view: ViewNode | None) -> None:
        detail = self.query_one("#detail", DetailPane)
        if view is None:
            detail.update(Text("No selection"))
            return
        if view.is_show_more:
            detail.update(
                Text.assemble(
                    (view.label, "bold"),
                    "\n\nPress Enter to show all completed tasks in this folder.",
                )
            )
            return
        if view.is_task and view.task is not None:
            detail.update(self._task_detail(view))
        else:
            detail.update(self._node_detail(view))

    def _task_detail(self, view: ViewNode) -> Text:
        """Detail panel for a task: description, dates, deps, short ID."""
        task = view.task
        assert task is not None
        text = Text.assemble((task.label, "bold"), f"\nID: {view.short_id}")
        status_line = f"\nStatus: {task.status.value}"
        if task.is_deferred():
            status_line += " (deferred)"
        text.append(status_line)
        if task.assignee is not None:
            agent = view.flan_file.agents.get(task.assignee)
            if agent is not None:
                text.append(f"\nAssignee: {agent.name} ({task.assignee})")
            else:
                text.append(f"\nAssignee: {task.assignee}")
        if task.author is not None:
            text.append(f"\nAuthor: {task.author}")
        if task.session_id is not None:
            text.append(f"\nSession ID: {task.session_id}")
        if task.status_changed_at is not None:
            text.append(f"\nStatus changed: {task.status_changed_at.isoformat()}")
        if task.commit:
            text.append(f"\nCommit: {task.commit}")
        if task.description:
            text.append(f"\n\n{task.description}")
        if task.begin_date is not None:
            text.append(f"\n\nBegin: {task.begin_date.isoformat()}")
        if task.target_date is not None:
            text.append(f"\n\nTarget: {task.target_date.isoformat()}")
        if task.depends_on:
            deps = []
            for dep_id in task.depends_on:
                dep = view.flan_file.tasks.get(dep_id)
                label = dep.label if dep is not None else "unknown task"
                deps.append(f"{label} ({dep_id[:8]})")
            text.append("\n\nDepends on: " + ", ".join(deps))
        text.append(f"\n\nFile: {view.flan_file.path}")
        return text

    def _node_detail(self, view: ViewNode) -> Text:
        """Detail panel for a folder node."""
        node = view.node
        text = Text(view.label, style="bold")
        text.append(f"\nID: {view.short_id}")
        if node is not None:
            text.append(f"\nKind: {node.kind.value}")
            if node.path:
                text.append(f"\nPath: {node.path}")
        if view.boundary:
            text.append(f"\nFile: {view.flan_file.path}")
        if view.state == NodeState.CONFLICT:
            text.append(f"\n{CONFLICT_MARKER}", style="yellow")
        elif view.state == NodeState.MISSING:
            text.append(f"\n{MISSING_MARKER}", style="red")
        if self._status_command is not None:
            path = self._status_paths.get(view.id)
            if path is not None:
                status = self._status_cache.get(path)
                if status is not None:
                    text.append("\n\n")
                    text.append(status.detail, style="dim")
        return text

    def on_tree_node_highlighted(self, event: Tree.NodeHighlighted[ViewNode]) -> None:
        if event.node.data is not None:
            self._show_detail(event.node.data)
        self._save_session_state()
        self._rebuild_graph()

    def on_tree_node_expanded(self, event: Tree.NodeExpanded[ViewNode]) -> None:
        self._save_session_state()
        self._rebuild_graph()

    def on_tree_node_collapsed(self, event: Tree.NodeCollapsed[ViewNode]) -> None:
        self._save_session_state()
        self._rebuild_graph()

    def on_tree_node_selected(self, event: Tree.NodeSelected[ViewNode]) -> None:
        if event.node.data is None:
            return
        view = event.node.data
        if view.is_show_more:
            # Expand all completed tasks under the parent folder.
            parent = view.parent
            if parent is not None:
                self._expanded_completed.add(parent.id)
                self._hide_completed = False
                self._reload_preserving_state()
            return
        self._show_detail(view)

    # ------------------------------------------------------------------
    # Dependency graph panel
    # ------------------------------------------------------------------

    def _visible_views(self) -> list[ViewNode]:
        """View nodes of the currently visible tree rows, top to bottom."""
        tree = self.query_one("#tree", FlanTree)
        views: list[ViewNode] = []
        stack: list[TreeNode[ViewNode]] = [tree.root]
        while stack:
            node = stack.pop()
            if node.data is not None:
                views.append(node.data)
            if node.is_expanded:
                stack.extend(reversed(list(node.children)))
        return views

    def _rebuild_graph(self) -> None:
        """Recompute graph lines from the current tree and push them to the pane."""
        try:
            graph = self.query_one("#graph", GraphPane)
            tree = self.query_one("#tree", FlanTree)
        except Exception:
            return  # DOM unavailable (startup/shutdown); skip this cycle.
        if self.view_root is None:
            graph.set_content([], None)
            return
        rows = self._visible_views()
        cursor_id = (
            tree.cursor_node.data.id
            if tree.cursor_node is not None and tree.cursor_node.data is not None
            else None
        )
        cursor_row = next(
            (i for i, view in enumerate(rows) if view.id == cursor_id), None
        )
        graph.set_content(build_graph_lines(rows), cursor_row)
        graph.set_top(tree.scroll_offset.y)

    def on_flan_tree_scrolled(self, event: FlanTree.Scrolled) -> None:
        """Keep the graph window aligned with the tree's scroll position."""
        try:
            tree = self.query_one("#tree", FlanTree)
            graph = self.query_one("#graph", GraphPane)
        except Exception:
            return  # DOM unavailable; skip this cycle.
        graph.set_top(tree.scroll_offset.y)

    def on_graph_pane_select_request(self, event: GraphPane.SelectRequest) -> None:
        """Select the tree node aligned with a clicked graph row."""
        tree = self.query_one("#tree", FlanTree)
        node = tree.get_node_at_line(event.row)
        if node is None or node.data is None or node.data.is_show_more:
            return
        tree.select_node(node)

    def on_graph_pane_scroll_request(self, event: GraphPane.ScrollRequest) -> None:
        """Forward mouse-wheel scrolling over the graph pane to the tree."""
        try:
            tree = self.query_one("#tree", FlanTree)
        except Exception:
            return  # DOM unavailable; skip this cycle.
        if event.direction > 0:
            tree.scroll_down(animate=False)
        else:
            tree.scroll_up(animate=False)

    def action_toggle_graph(self) -> None:
        """Show/hide the dependency graph panel (key: n).

        CSS hides the panel at narrow widths regardless of this flag;
        the flag decides whether it reappears once the terminal is wide
        enough again.
        """
        if isinstance(self.screen, ModalScreen):
            return
        self._graph_visible = not self._graph_visible
        main = self.query_one("#main", MainContainer)
        main.set_class(not self._graph_visible, "no-graph")
        if self._graph_visible:
            if main.has_class("narrow"):
                self.notify(
                    "Graph panel needs a terminal wider than 80 columns",
                    timeout=4,
                )
            self._rebuild_graph()

    # ------------------------------------------------------------------
    # Reload after mutations
    # ------------------------------------------------------------------

    def _reload(self, focus_id: str | None = None) -> None:
        """Reload the top file from disk and rebuild the tree.

        Every edit saves first, so reloading from disk picks up changes
        in any file (parent or child) and keeps the view consistent.
        """
        if self._flan_path is None:
            return
        # Snapshot the focused item's old view node before the index is
        # rebuilt: when the item is gone from the new view (deleted, or
        # filtered out after a status change), its old siblings are the
        # preferred replacement cursor targets.
        old_focus: ViewNode | None = None
        if focus_id is not None:
            old_node = self._index.get(focus_id)
            if old_node is not None:
                old_focus = old_node.data
        try:
            flan_file = load(self._flan_path)
            view_root = build_view(
                flan_file,
                hide_completed=self._hide_completed,
                expanded_completed=self._expanded_completed,
            )
        except (ValidationError, OSError) as error:
            self._show_error("Reload failed", str(error))
            return

        self.view_root = view_root
        self._update_file_mtimes()
        self._update_status_paths()
        tree = self.query_one("#tree", FlanTree)
        tree.root.remove_children()
        self._index.clear()
        tree.root.label = self._label_for(view_root)
        tree.root.data = view_root
        self._index[view_root.id] = tree.root
        self._populate(tree.root, view_root)
        tree.root.expand()
        self._restore_expansion_state()

        focus = self._index.get(focus_id) if focus_id is not None else None
        if focus is None and focus_id is not None:
            # The focused item is gone from the view (deleted, or filtered
            # out after a status change). Fall back to its old
            # neighbourhood — next sibling, previous sibling, parent —
            # rather than jumping to the root.
            focus = self._find_replacement_focus(focus_id, old_focus, view_root)
        if focus is None:
            matched = match_node(flan_file, self.start)
            focus = self._index.get(matched.id) or tree.root
        ancestor = focus.parent
        while ancestor is not None:
            ancestor.expand()
            ancestor = ancestor.parent
        self.call_after_refresh(tree.move_cursor, focus)
        self._show_detail(focus.data)
        self._rebuild_graph()

    def _find_replacement_focus(
        self,
        focus_id: str,
        old_focus: ViewNode | None,
        view_root: ViewNode,
    ) -> TreeNode[ViewNode] | None:
        """Find a replacement cursor target for an item that left the view.

        When the focused item is deleted or filtered out (e.g. cycled to
        completed while completed tasks are hidden), prefer its
        neighbourhood in the *old* view: the next sibling, then the
        previous sibling, then the parent — each looked up in the new
        tree index (a candidate that did not survive the reload, such as
        a vanished "show more" node, is skipped). If none of those are
        visible, walk the model's parent chain for the nearest visible
        ancestor. Returns None if nothing is visible.
        """
        if old_focus is not None and old_focus.parent is not None:
            parent = old_focus.parent
            siblings = parent.children
            position = next(
                (i for i, s in enumerate(siblings) if s.id == focus_id), None
            )
            candidates: list[str] = []
            if position is not None:
                if position + 1 < len(siblings):
                    candidates.append(siblings[position + 1].id)
                if position > 0:
                    candidates.append(siblings[position - 1].id)
            candidates.append(parent.id)
            for candidate_id in candidates:
                node = self._index.get(candidate_id)
                if node is not None:
                    return node
        return self._find_visible_ancestor(focus_id, view_root)

    def _find_visible_ancestor(
        self, focus_id: str, view_root: ViewNode
    ) -> TreeNode[ViewNode] | None:
        """Find the nearest ancestor of ``focus_id`` present in the tree index.

        When an item is filtered out of the view (e.g. a task cycled to
        completed while completed tasks are hidden), walk up the model's
        parent chain — across file boundaries for reference subtrees —
        until an ancestor appears in the tree index. Returns None if no
        ancestor is visible.
        """
        # Collect every file contributing to the view (references span files).
        files: dict[Path, FlanFile] = {}
        stack = [view_root]
        while stack:
            view = stack.pop()
            files[view.flan_file.path] = view.flan_file
            owner = view.owner_file
            files[owner.path] = owner
            stack.extend(view.children)

        # Walk up the parent chain until we find a visible ancestor.
        current_id = focus_id
        visited: set[str] = set()
        while current_id not in visited:
            visited.add(current_id)
            parent_id: str | None = None
            for ff in files.values():
                if current_id in ff.tasks:
                    parent_id = ff.tasks[current_id].node
                    break
                if current_id in ff.nodes:
                    parent_id = ff.nodes[current_id].parent
                    break
            if parent_id is None:
                return None
            node = self._index.get(parent_id)
            if node is not None:
                return node
            current_id = parent_id
        return None

    # ------------------------------------------------------------------
    # Folder status command
    # ------------------------------------------------------------------

    def _update_status_paths(self, force: bool = False, debounce: bool = False) -> None:
        """Map view nodes to folder paths and schedule status runs.

        Rebuilt after every view rebuild so labels and the detail panel
        resolve a node's folder path in O(1). Schedules a background run
        for every folder path without a cached result yet — or for all of
        them when ``force`` is set (manual refresh, window refocus).
        Forced passes with ``debounce`` set (the automatic window-refocus
        hook, not the explicit R key) within one second of the last
        worker-spawning pass are skipped to collapse refresh bursts
        (e.g. the focus event that arrives right after startup).
        """
        if self.view_root is None:
            return
        self._status_paths.clear()
        self._status_nodes.clear()
        stack = [self.view_root]
        while stack:
            view = stack.pop()
            stack.extend(view.children)
            if view.is_task or view.is_show_more:
                continue
            path = self._resolve_folder_path(view)
            if path is None:
                continue
            self._status_paths[view.id] = path
            self._status_nodes.setdefault(path, []).append(view.id)
        if self._status_command is None:
            return
        now = time.monotonic()
        if force and debounce and now - self._last_status_schedule < 1.0:
            return
        spawned = False
        for path in self._status_nodes:
            if path in self._status_pending:
                continue
            if not force and path in self._status_cache:
                continue
            if not path.is_dir():
                continue
            self._status_pending.add(path)
            self._run_status_worker(path, self._status_generation, self._status_command)
            spawned = True
        if spawned:
            self._last_status_schedule = now

    @work(thread=True, name="folder-status")
    def _run_status_worker(self, path: Path, generation: int, command: str) -> None:
        """Run the status command for one folder off the UI thread."""
        with self._status_semaphore:
            result = run_status_command(command, path)
        try:
            self.call_from_thread(self._apply_status_result, path, generation, result)
        except RuntimeError:
            pass  # app is shutting down

    def _apply_status_result(
        self, path: Path, generation: int, result: FolderStatus | None
    ) -> None:
        """Store a finished status run and update affected labels (UI thread)."""
        if generation != self._status_generation:
            # Stale result from a previous command; the pending marker
            # belongs to the current generation, so leave it alone.
            return
        self._status_pending.discard(path)
        self._status_cache[path] = result
        node_ids = self._status_nodes.get(path, [])
        for node_id in node_ids:
            tree_node = self._index.get(node_id)
            if tree_node is not None and tree_node.data is not None:
                tree_node.label = self._label_for(tree_node.data)
        selected = self._selected()
        if selected is not None and selected.id in node_ids:
            self._show_detail(selected)

    def _relabel_all(self) -> None:
        """Rebuild every tree label (e.g. after the status command changes)."""
        for tree_node in self._index.values():
            if tree_node.data is not None:
                tree_node.label = self._label_for(tree_node.data)

    def action_refresh_statuses(self) -> None:
        """Refresh all folder status lines (key: R)."""
        if isinstance(self.screen, ModalScreen):
            return
        if self._status_command is None:
            self.notify(
                "Folder statuses are disabled — set a command in Settings (S)",
                severity="warning",
            )
            return
        if self.view_root is None:
            return
        self._update_status_paths(force=True)
        self.notify("Refreshing folder statuses…", timeout=2)

    def on_app_focus(self, event: events.AppFocus) -> None:
        """Refresh folder statuses when the window regains focus.

        Covers the workflow of pressing 'o', working in the opened
        terminal, and closing it: flan regains focus and the statuses
        re-run. AppFocus only arrives on terminals with focus reporting
        (DECSET 1004); elsewhere this never fires and the manual R key
        is the refresh path.
        """
        if self.view_root is not None and self._status_command is not None:
            self._update_status_paths(force=True, debounce=True)

    def action_settings(self) -> None:
        """Open the settings dialog (key: S)."""
        if isinstance(self.screen, ModalScreen):
            return
        current = self._status_command or ""

        def on_settings_result(result: SettingsResult | None) -> None:
            if result is None:
                return
            set_status_command(result.status_command)
            set_actions(result.actions)
            set_commands(result.commands)
            self._status_command = get_status_command()
            self._actions = get_actions()
            self._register_custom_commands()
            # Results still in flight came from the previous command.
            self._status_generation += 1
            self._status_pending.clear()
            self._status_cache.clear()
            self._last_status_schedule = 0.0  # bypass the refresh debounce
            if self.view_root is not None:
                self._update_status_paths(force=True)
            self._relabel_all()
            selected = self._selected()
            if selected is not None:
                self._show_detail(selected)
            self.notify("Settings saved", timeout=2)

        self.push_screen(
            SettingsModal(current, get_commands(), get_actions()),
            on_settings_result,
        )

    # ------------------------------------------------------------------
    # External change detection
    # ------------------------------------------------------------------

    def _collect_loaded_paths(self) -> set[Path]:
        """Collect all flan file paths currently loaded in the view tree.

        Includes the top-level file and any child files loaded through
        reference subtrees (read-through).
        """
        paths: set[Path] = set()
        if self.view_root is None:
            return paths
        stack = [self.view_root]
        while stack:
            view = stack.pop()
            paths.add(view.flan_file.path)
            stack.extend(view.children)
        return paths

    def _update_file_mtimes(self) -> None:
        """Record current mtimes of all loaded files as the baseline."""
        for path in self._collect_loaded_paths():
            try:
                self._file_mtimes[path] = path.stat().st_mtime
            except OSError:
                pass

    def _record_save(self, path: Path) -> None:
        """Record the mtime after our own save so the poller ignores it."""
        try:
            self._file_mtimes[path] = path.stat().st_mtime
        except OSError:
            pass

    def _save_and_track(self, flan_file: FlanFile) -> None:
        """Save a flan file and record the mtime to avoid self-triggering."""
        save_file(flan_file)
        self._record_save(flan_file.path)

    def _poll_external_changes(self) -> None:
        """Poll for external changes to loaded flan files.

        Called on a timer. When a file's mtime differs from the baseline
        (and the change wasn't our own save), reload from disk. Skipped
        while a modal is open — the pre-mutation freshness check handles
        conflicts on save in that case.
        """
        if self._flan_path is None or isinstance(self.screen, ModalScreen):
            return
        for path in self._collect_loaded_paths():
            try:
                current_mtime = path.stat().st_mtime
            except OSError:
                continue
            known_mtime = self._file_mtimes.get(path)
            if known_mtime is not None and current_mtime != known_mtime:
                self._file_mtimes[path] = current_mtime
                self.notify(
                    "External change detected — reloading", timeout=3
                )
                self._reload_preserving_state()
                return

    def _capture_expansion_state(self) -> None:
        """Record which tree nodes are currently expanded."""
        self._expanded_ids.clear()
        tree = self.query_one("#tree", FlanTree)

        def walk(node: TreeNode[ViewNode]) -> None:
            if node.is_expanded and node.data is not None:
                self._expanded_ids.add(node.data.id)
            for child in node.children:
                walk(child)

        walk(tree.root)

    def _restore_expansion_state(self) -> None:
        """Restore expanded nodes after a tree rebuild."""
        for entity_id in self._expanded_ids:
            node = self._index.get(entity_id)
            if node is not None:
                node.expand()

    def _reload_preserving_state(self) -> None:
        """Reload from disk, preserving cursor position and expansion state."""
        self._capture_expansion_state()
        tree = self.query_one("#tree", FlanTree)
        cursor_id = (
            tree.cursor_node.data.id
            if tree.cursor_node is not None and tree.cursor_node.data is not None
            else None
        )
        self._reload(focus_id=cursor_id)

    # ------------------------------------------------------------------
    # Pre-mutation freshness check
    # ------------------------------------------------------------------

    def _check_freshness(
        self,
        old_file: FlanFile,
        entity_ids: list[str],
    ) -> FlanFile | None:
        """Reload from disk and verify entities haven't changed externally.

        Compares the persisted state of each entity in ``entity_ids``
        between the in-memory ``old_file`` (what the TUI displayed when the
        user initiated the action) and a fresh load from disk.

        Returns the fresh FlanFile if all entities match (safe to mutate —
        external changes to *other* entities are folded in). Returns None
        after warning the user and reloading the view if any entity was
        modified or deleted externally.
        """
        try:
            fresh = load(old_file.path)
        except (ValidationError, OSError) as error:
            self._show_error("Reload failed", str(error))
            return None

        for entity_id in entity_ids:
            old_task = old_file.tasks.get(entity_id)
            new_task = fresh.tasks.get(entity_id)
            if old_task is not None or new_task is not None:
                if (
                    old_task is None
                    or new_task is None
                    or _task_state(old_task) != _task_state(new_task)
                ):
                    label = (old_task or new_task).label  # type: ignore[union-attr]
                    self._warn_external_change(label)
                    return None

            old_node = old_file.nodes.get(entity_id)
            new_node = fresh.nodes.get(entity_id)
            if old_node is not None or new_node is not None:
                if (
                    old_node is None
                    or new_node is None
                    or _node_state(old_node) != _node_state(new_node)
                ):
                    label = (old_node or new_node).label  # type: ignore[union-attr]
                    self._warn_external_change(label)
                    return None

        return fresh

    def _warn_external_change(self, label: str) -> None:
        """Warn that a mutation was discarded due to external modification."""
        self._reload_preserving_state()
        self._show_error(
            "Change discarded",
            f"'{label}' was modified externally (e.g., by a CLI agent)\n"
            "while you were editing.\n\n"
            "Your change was not applied. The view now shows the current "
            "state — please reapply your change if still needed.",
        )

    def _subtree_entity_ids(self, flan_file: FlanFile, node_id: str) -> list[str]:
        """Return the node ID plus all descendant node and task IDs."""
        ids = [node_id]
        stack = [node_id]
        while stack:
            current = stack.pop()
            for child in flan_file.children_of(current):
                ids.append(child.id)
                stack.append(child.id)
            for task in flan_file.tasks_in(current):
                ids.append(task.id)
        return ids

    # ------------------------------------------------------------------
    # Helpers for editing actions
    # ------------------------------------------------------------------

    def _editing_allowed(self) -> bool:
        """Guard: no editing while a modal is open or no file is loaded."""
        if isinstance(self.screen, ModalScreen):
            return False
        return self.view_root is not None

    def _selected(self) -> ViewNode | None:
        tree = self.query_one("#tree", FlanTree)
        node = tree.cursor_node
        return node.data if node is not None else None

    def _selected_folder(self) -> ViewNode | None:
        """The selected folder, or the parent folder of a selected task.

        Show-more pseudo-nodes resolve to their parent folder.
        """
        view = self._selected()
        if view is None:
            return None
        if view.is_show_more:
            return view.parent
        if view.is_task:
            return view.parent
        return view

    def _content_target(self, folder: ViewNode) -> tuple[FlanFile, str] | None:
        """Resolve where new content under ``folder`` actually lives.

        Write-through: under a reference subtree root, content lives in
        the child file's root. Missing/conflicted nodes refuse edits.
        Returns ``(flan_file, node_id)`` or None after notifying.
        """
        if folder.state == NodeState.MISSING:
            self.notify(
                f"'{folder.label}' ({folder.short_id}) is missing — "
                f"relink or remove it first",
                severity="error",
            )
            return None
        if folder.state == NodeState.CONFLICT:
            self.notify(
                f"'{folder.label}' ({folder.short_id}) has a conflict — "
                f"resolve it first",
                severity="error",
            )
            return None
        if folder.boundary:
            child = folder.flan_file
            return child, child.root.id
        assert folder.node is not None
        return folder.flan_file, folder.node.id

    def _resolve_dir(self, flan_file: FlanFile, raw: str) -> Path:
        """Resolve a user-entered directory against the flan file's dir."""
        path = Path(raw.strip())
        if not path.is_absolute():
            path = flan_file.path.parent / path
        return path

    def _notify_saved(self, flan_file: FlanFile, message: str) -> None:
        """Notify success, noting the file when writing through to a child."""
        if self._flan_path is not None and flan_file.path != self._flan_path:
            try:
                rel = flan_file.path.relative_to(self._flan_path.parent)
            except ValueError:
                rel = flan_file.path
            message += f" → {rel}"
        self.notify(message)

    def _show_error(self, title: str, message: str) -> None:
        self.push_screen(MessageModal(title, message))

    # ------------------------------------------------------------------
    # Actions: add
    # ------------------------------------------------------------------

    def action_add_task(self) -> None:
        if not self._editing_allowed():
            return
        folder = self._selected_folder()
        if folder is None:
            return
        target = self._content_target(folder)
        if target is None:
            return
        flan_file, node_id = target
        self.push_screen(
            TaskFormModal(
                f"Add task to '{folder.label}'",
                agents=list(flan_file.agents.values()),
                current_user=get_user(),
            ),
            lambda result: self._on_task_form(result, flan_file, node_id),
        )

    def action_add_dependent_task(self) -> None:
        """Add a task that depends on the selected task (key: A).

        Opens the same form as ``a``, targeting the selected task's parent
        folder, but records the selected task as a dependency of the new
        task — equivalent to pressing ``a``, saving, then setting the
        dependency via ``D``. The dependency is intra-file by construction:
        the new task is created where the selected task lives (write-through
        under reference subtrees).
        """
        if not self._editing_allowed():
            return
        view = self._selected()
        if view is None or not view.is_task or view.task is None:
            self.notify(
                "Select a task to add a dependent task", severity="warning"
            )
            return
        task = view.task
        folder = view.parent
        if folder is None:
            return
        target = self._content_target(folder)
        if target is None:
            return
        flan_file, node_id = target
        self.push_screen(
            TaskFormModal(
                f"Add task to '{folder.label}' (depends on '{task.label}')",
                agents=list(flan_file.agents.values()),
                current_user=get_user(),
            ),
            lambda result: self._on_task_form(
                result, flan_file, node_id, depends_on=[task.id]
            ),
        )

    def _on_task_form(
        self,
        result: TaskFormResult | None,
        flan_file: FlanFile,
        node_id: str,
        task_id: str | None = None,
        depends_on: list[str] | None = None,
    ) -> None:
        if result is None:
            return
        # Freshness check: verify the target entity hasn't changed externally.
        # For edits, check the task; for adds, check the parent node (plus
        # the dependency target when adding a dependent task).
        if task_id is not None:
            check_ids = [task_id]
        else:
            check_ids = [node_id] + (depends_on or [])
        fresh = self._check_freshness(flan_file, check_ids)
        if fresh is None:
            return
        try:
            if task_id is None:
                task = add_task(
                    fresh,
                    node_id,
                    result.label,
                    description=result.description,
                    begin_date=result.begin_date,
                    target_date=result.target_date,
                    depends_on=depends_on,
                    assignee=result.assignee,
                    session_id=result.session_id,
                    recurrence_interval=result.recurrence_interval,
                    recurrence_unit=result.recurrence_unit,
                )
                if result.status != TaskStatus.NEW:
                    task = set_task_status(fresh, task.id, result.status)
                    if result.status == TaskStatus.COMPLETE:
                        spawn_recurrence(fresh, task.id)
                verb = "Added"
            else:
                task = update_task(
                    fresh,
                    task_id,
                    label=result.label,
                    description=result.description,
                    begin_date=result.begin_date,
                    target_date=result.target_date,
                    assignee=result.assignee,
                    session_id=result.session_id,
                    recurrence_interval=result.recurrence_interval,
                    recurrence_unit=result.recurrence_unit,
                )
                if result.status != task.status:
                    previous_status = task.status
                    task = set_task_status(fresh, task_id, result.status)
                    if result.status == TaskStatus.COMPLETE:
                        spawn_recurrence(fresh, task_id)
                verb = "Updated"
            # The commit field is prefilled with the current hash, so this
            # only writes when the user changed or cleared it. The status
            # transitions above preserve the commit on their own.
            if result.commit != task.commit:
                task = set_task_commit(fresh, task.id, result.commit)
        except (OperationError, ValidationError) as error:
            self._show_error("Save failed", str(error))
            return
        self._save_and_track(fresh)
        self._notify_saved(fresh, f"{verb} task '{task.label}' ({task.id[:8]})")
        self._reload(focus_id=task.id)

    def action_add_virtual(self) -> None:
        if not self._editing_allowed():
            return
        folder = self._selected_folder()
        if folder is None:
            return
        target = self._content_target(folder)
        if target is None:
            return
        flan_file, node_id = target
        self.push_screen(
            TextPromptModal(f"Add virtual folder under '{folder.label}'", "Label"),
            lambda label: self._on_virtual_label(label, flan_file, node_id),
        )

    def _on_virtual_label(
        self, label: str | None, flan_file: FlanFile, node_id: str
    ) -> None:
        if label is None:
            return
        fresh = self._check_freshness(flan_file, [node_id])
        if fresh is None:
            return
        try:
            node = add_virtual_folder(fresh, node_id, label)
        except (OperationError, ValidationError) as error:
            self._show_error("Add failed", str(error))
            return
        self._save_and_track(fresh)
        self._notify_saved(
            fresh, f"Added folder '{node.label}' ({node.id[:8]})"
        )
        self._reload(focus_id=node.id)

    def action_add_real(self) -> None:
        if not self._editing_allowed():
            return
        folder = self._selected_folder()
        if folder is None:
            return
        target = self._content_target(folder)
        if target is None:
            return
        flan_file, node_id = target
        # Navigable directory picker starting from the flan file's directory.
        # The selected directory's name becomes the folder label; rename
        # afterwards with e if a different label is wanted. (For adoptions
        # the displayed label comes from the child file's root anyway.)
        self.push_screen(
            DirectoryPickerModal(
                f"Add real folder under '{folder.label}'",
                flan_file.path.parent,
            ),
            lambda raw: self._on_real_dir(raw, flan_file, node_id),
        )

    def _on_real_dir(
        self,
        raw: str | None,
        flan_file: FlanFile,
        node_id: str,
    ) -> None:
        if raw is None:
            return
        fresh = self._check_freshness(flan_file, [node_id])
        if fresh is None:
            return
        dir_path = self._resolve_dir(fresh, raw)
        label = dir_path.resolve().name or "folder"
        try:
            node = add_real_folder(fresh, node_id, label, dir_path)
        except (OperationError, ValidationError) as error:
            self._show_error("Add failed", str(error))
            return
        self._save_and_track(fresh)
        kind = "reference (adopted)" if node.kind == NodeKind.REFERENCE else "inline"
        self._notify_saved(
            fresh, f"Added real folder '{node.label}' ({node.id[:8]}, {kind})"
        )
        self._reload(focus_id=node.id)

    # ------------------------------------------------------------------
    # Actions: import
    # ------------------------------------------------------------------

    def action_import_tasks(self) -> None:
        """Import tasks from a JSON file into the selected folder (key: I).

        Opens a text prompt for the path to a JSON import file. The file
        format is documented in docs/import-format.md. Tasks are added to
        the selected folder (write-through for reference subtrees).
        """
        if not self._editing_allowed():
            return
        folder = self._selected_folder()
        if folder is None:
            return
        target = self._content_target(folder)
        if target is None:
            return
        flan_file, node_id = target
        self.push_screen(
            TextPromptModal(
                f"Import tasks into '{folder.label}'",
                "Path to JSON import file",
            ),
            lambda raw: self._on_import_file(raw, flan_file, node_id, folder.label),
        )

    def _on_import_file(
        self,
        raw: str | None,
        flan_file: FlanFile,
        node_id: str,
        folder_label: str,
    ) -> None:
        if raw is None:
            return
        path = Path(raw.strip())
        if not path.is_absolute():
            path = flan_file.path.parent / path
        fresh = self._check_freshness(flan_file, [node_id])
        if fresh is None:
            return
        try:
            specs = parse_import_file(path)
        except ImportError as error:
            self._show_error("Import failed", str(error))
            return
        if not specs:
            self.notify("No tasks in import file", severity="warning")
            return
        try:
            result = import_tasks(fresh, node_id, specs)
        except ImportError as error:
            self._show_error("Import failed", str(error))
            return
        except (OperationError, ValidationError) as error:
            self._show_error("Import failed", str(error))
            return
        self._save_and_track(fresh)
        msg = f"Imported {len(result.tasks)} task(s) into '{folder_label}'"
        self._notify_saved(fresh, msg)
        focus_id = result.tasks[0].id if result.tasks else None
        self._reload(focus_id=focus_id)

    # ------------------------------------------------------------------
    # Actions: edit / delete
    # ------------------------------------------------------------------

    def action_edit(self) -> None:
        if not self._editing_allowed():
            return
        view = self._selected()
        if view is None:
            return
        if view.is_show_more:
            self.notify(
                "Press Enter on this node to show all completed tasks",
                severity="warning",
            )
            return
        if view.is_task:
            task = view.task
            assert task is not None
            self.push_screen(
                TaskFormModal(
                    f"Edit task '{task.label}' ({task.id[:8]})",
                    label=task.label,
                    description=task.description or "",
                    begin_date=(
                        task.begin_date.isoformat() if task.begin_date else ""
                    ),
                    target_date=(
                        task.target_date.isoformat() if task.target_date else ""
                    ),
                    status=task.status,
                    assignee=task.assignee,
                    session_id=task.session_id or "",
                    recurrence_interval=task.recurrence_interval,
                    recurrence_unit=task.recurrence_unit,
                    agents=list(view.flan_file.agents.values()),
                    commit=task.commit or "",
                    current_user=get_user(),
                ),
                lambda result: self._on_task_form(
                    result, view.flan_file, task.node, task_id=task.id
                ),
            )
            return

        # Folder rename. Missing/conflicted nodes refuse edits.
        if view.state in (NodeState.MISSING, NodeState.CONFLICT):
            self.notify(
                f"'{view.label}' ({view.short_id}) cannot be edited in its "
                f"current state — resolve it first",
                severity="error",
            )
            return
        if view.boundary:
            # The label comes from the child file's root: rename writes
            # through to the child file.
            child = view.flan_file
            self.push_screen(
                TextPromptModal("Rename folder", "Label", initial=view.label),
                lambda label: self._on_rename(label, child, child.root.id),
            )
        else:
            assert view.node is not None
            owner = view.owner_file
            self.push_screen(
                TextPromptModal("Rename folder", "Label", initial=view.label),
                lambda label: self._on_rename(label, owner, view.node.id),
            )

    def _on_rename(
        self, label: str | None, flan_file: FlanFile, node_id: str
    ) -> None:
        if label is None:
            return
        fresh = self._check_freshness(flan_file, [node_id])
        if fresh is None:
            return
        try:
            node = rename_node(fresh, node_id, label)
        except (OperationError, ValidationError) as error:
            self._show_error("Rename failed", str(error))
            return
        self._save_and_track(fresh)
        self._notify_saved(
            fresh, f"Renamed to '{node.label}' ({node.id[:8]})"
        )
        self._reload(focus_id=node.id)

    def action_delete(self) -> None:
        if not self._editing_allowed():
            return
        view = self._selected()
        if view is None:
            return
        if view.is_show_more:
            self.notify(
                "Press Enter on this node to show all completed tasks",
                severity="warning",
            )
            return
        if (
            not view.is_task
            and view.node is not None
            and view.node.kind == NodeKind.ROOT
        ):
            self.notify("Cannot delete the root node", severity="error")
            return
        kind = "task" if view.is_task else "folder"
        message = f"Delete {kind} '{view.label}' ({view.short_id})?"
        if not view.is_task and view.boundary:
            message += (
                f"\n\nThe child file at {view.flan_file.path} is left on "
                f"disk and becomes a standalone root."
            )
        elif not view.is_task:
            message += "\n\nIts whole subtree is deleted."

        if view.is_task or view.boundary:
            # Tasks and reference (boundary) folders use the simple
            # yes/no confirmation — dissolve does not apply.
            self.push_screen(
                ConfirmModal(f"Delete {kind}", message, confirm_label="Delete"),
                lambda confirmed: self._on_delete_confirmed(
                    FolderDeleteResult.DELETE if confirmed else None, view
                ),
            )
        else:
            # Inline folders offer a third option: dissolve (reparent
            # children and tasks to the parent, then remove the folder).
            message += (
                "\n\nDissolve reparents its contents to the parent folder "
                "before removing it."
            )
            self.push_screen(
                FolderDeleteModal(f"Delete {kind}", message),
                lambda result: self._on_delete_confirmed(result, view),
            )

    def _on_delete_confirmed(
        self, result: FolderDeleteResult | None, view: ViewNode
    ) -> None:
        if result is None:
            return
        # Pass the deleted item's own ID as the focus target: after reload
        # it is gone from the view, and _reload's fallback lands the cursor
        # on the next sibling, then the previous sibling, then the parent.
        if view.is_task:
            flan_file = view.flan_file
            fresh = self._check_freshness(flan_file, [view.id])
            if fresh is None:
                return
            try:
                delete_task(fresh, view.id)
            except (OperationError, ValidationError) as error:
                self._show_error("Delete failed", str(error))
                return
            self._save_and_track(fresh)
            self._notify_saved(
                fresh, f"Deleted task '{view.label}' ({view.short_id})"
            )
            self._reload(focus_id=view.id)
            return

        owner = view.owner_file
        # Check the node and its entire subtree for external changes.
        check_ids = self._subtree_entity_ids(owner, view.id)
        fresh = self._check_freshness(owner, check_ids)
        if fresh is None:
            return
        try:
            if result == FolderDeleteResult.DISSOLVE:
                dissolve_node(fresh, view.id)
            else:
                delete_node(fresh, view.id)
        except (OperationError, ValidationError) as error:
            self._show_error("Delete failed", str(error))
            return
        self._save_and_track(fresh)
        if view.boundary:
            self.notify(
                f"Removed reference '{view.label}' ({view.short_id}); child "
                f"file left at {view.flan_file.path} (now standalone)",
                severity="warning",
                timeout=10,
            )
        elif result == FolderDeleteResult.DISSOLVE:
            self._notify_saved(
                fresh, f"Dissolved folder '{view.label}' ({view.short_id})"
            )
        else:
            self._notify_saved(
                fresh, f"Deleted folder '{view.label}' ({view.short_id})"
            )
        self._reload(focus_id=view.id)

    # ------------------------------------------------------------------
    # Actions: dependencies
    # ------------------------------------------------------------------

    def action_dependencies(self) -> None:
        if not self._editing_allowed():
            return
        view = self._selected()
        if view is None or not view.is_task or view.task is None:
            self.notify(
                "Select a task to edit its dependencies", severity="warning"
            )
            return
        task = view.task
        flan_file = view.flan_file
        # Same-file tasks only (design.md: the picker never offers tasks
        # from other files).
        candidates = [t for t in flan_file.tasks.values() if t.id != task.id]
        self.push_screen(
            DependencyPickerModal(
                f"Dependencies of '{task.label}' ({task.id[:8]})",
                candidates,
                list(task.depends_on),
            ),
            lambda result: self._on_dependencies(result, flan_file, task.id),
        )

    def _on_dependencies(
        self, result: list[str] | None, flan_file: FlanFile, task_id: str
    ) -> None:
        if result is None:
            return
        fresh = self._check_freshness(flan_file, [task_id])
        if fresh is None:
            return
        try:
            task = set_dependencies(fresh, task_id, result)
        except (OperationError, ValidationError) as error:
            self._show_error("Dependencies refused", str(error))
            return
        self._save_and_track(fresh)
        self._notify_saved(
            fresh,
            f"Updated dependencies of '{task.label}' ({task.id[:8]})",
        )
        self._reload(focus_id=task_id)

    # ------------------------------------------------------------------
    # Actions: split / merge back / attach
    # ------------------------------------------------------------------

    def action_split(self) -> None:
        if not self._editing_allowed():
            return
        view = self._selected()
        if view is None or view.is_task or view.node is None:
            self.notify(
                "Select an inline real folder to split", severity="warning"
            )
            return
        node = view.node
        if (
            view.boundary
            or node.kind != NodeKind.REAL
            or node.source != Source.INLINE
        ):
            self.notify(
                f"'{view.label}' ({view.short_id}) is not an inline real "
                f"folder",
                severity="warning",
            )
            return
        # Check the node and its entire subtree for external changes.
        check_ids = self._subtree_entity_ids(view.flan_file, node.id)
        fresh = self._check_freshness(view.flan_file, check_ids)
        if fresh is None:
            return
        try:
            split(fresh, node.id)
        except BoundaryViolationError as error:
            self._show_error("Split refused", str(error))
            return
        except (OperationError, ValidationError) as error:
            self._show_error("Split failed", str(error))
            return
        self._update_file_mtimes()
        self.notify(
            f"Split '{view.label}' ({view.short_id}) into "
            f"{node.path}/flan.toml"
        )
        self._reload(focus_id=node.id)

    def action_merge_back(self) -> None:
        if not self._editing_allowed():
            return
        view = self._selected()
        if view is None or view.is_task or view.node is None:
            self.notify(
                "Select a reference folder to merge back", severity="warning"
            )
            return
        node = view.node
        if not view.boundary or node.kind != NodeKind.REFERENCE:
            self.notify(
                f"'{view.label}' ({view.short_id}) is not a reference",
                severity="warning",
            )
            return
        if view.state == NodeState.MISSING:
            self.notify(
                f"'{view.label}' ({view.short_id}) is missing — cannot merge "
                f"back",
                severity="error",
            )
            return
        owner = view.owner_file
        # Check the reference node in the parent file.
        fresh = self._check_freshness(owner, [node.id])
        if fresh is None:
            return
        try:
            merge_back(fresh, node.id)
        except BoundaryViolationError as error:
            self._show_error("Merge back refused", str(error))
            return
        except (OperationError, ValidationError) as error:
            self._show_error("Merge back failed", str(error))
            return
        self._update_file_mtimes()
        self._notify_saved(
            fresh, f"Merged '{view.label}' ({view.short_id}) back inline"
        )
        self._reload(focus_id=node.id)

    def action_attach(self) -> None:
        if not self._editing_allowed():
            return
        view = self._selected()
        if view is None or view.is_task or view.node is None:
            self.notify(
                "Select a virtual folder to attach a directory to",
                severity="warning",
            )
            return
        node = view.node
        if view.boundary or node.kind != NodeKind.VIRTUAL:
            self.notify(
                f"'{view.label}' ({view.short_id}) is not a virtual folder",
                severity="warning",
            )
            return
        flan_file = view.flan_file
        self.push_screen(
            DirectoryPickerModal(
                f"Attach directory to '{view.label}'",
                flan_file.path.parent,
            ),
            lambda raw: self._on_attach_dir(raw, flan_file, node.id),
        )

    def _on_attach_dir(
        self, raw: str | None, flan_file: FlanFile, node_id: str
    ) -> None:
        if raw is None:
            return
        fresh = self._check_freshness(flan_file, [node_id])
        if fresh is None:
            return
        dir_path = self._resolve_dir(fresh, raw)
        try:
            node = attach_directory(fresh, node_id, dir_path)
        except (OperationError, ValidationError) as error:
            self._show_error("Attach failed", str(error))
            return
        self._save_and_track(fresh)
        self._notify_saved(
            fresh,
            f"Attached {node.path} to '{node.label}' ({node.id[:8]})",
        )
        self._reload(focus_id=node.id)

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    def action_cycle_status(self) -> None:
        """Cycle the selected task: new → implemented → complete → new.

        This is the human's transition path — the CLI deliberately offers
        no route to 'complete'.
        """
        if not self._editing_allowed():
            return
        view = self._selected()
        if view is None or view.is_show_more or not view.is_task or view.task is None:
            self.notify("Select a task to change its status", severity="error")
            return
        order = [TaskStatus.NEW, TaskStatus.IMPLEMENTED, TaskStatus.COMPLETE]
        current = view.task.status
        nxt = order[(order.index(current) + 1) % len(order)]
        flan_file = view.flan_file
        fresh = self._check_freshness(flan_file, [view.task.id])
        if fresh is None:
            return

        # Recurrence guard: cycling back from COMPLETE
        if current == TaskStatus.COMPLETE and nxt != TaskStatus.COMPLETE:
            task = fresh.tasks.get(view.task.id)
            if task is not None and task.recurrence_spawned_id is not None:
                # Refuse if successor has been modified
                if is_recurrence_modified(fresh, view.task.id):
                    successor = fresh.tasks.get(task.recurrence_spawned_id)
                    s_label = successor.label if successor else "?"
                    s_id = task.recurrence_spawned_id[:8]
                    self._show_error(
                        "Cannot cycle back",
                        f"The successor task '{s_label}' ({s_id}) has been "
                        f"modified. Delete it manually first, then cycle back.",
                    )
                    return
                # Confirm before deleting unmodified successor
                successor = fresh.tasks.get(task.recurrence_spawned_id)
                s_label = successor.label if successor else "?"
                s_id = task.recurrence_spawned_id[:8]
                self.push_screen(
                    ConfirmModal(
                        "Delete successor task?",
                        f"Cycling back will delete the successor task "
                        f"'{s_label}' ({s_id}) and clear the recurrence link.\n\n"
                        f"Continue?",
                        confirm_label="Delete & cycle back",
                    ),
                    lambda confirmed: self._on_cycle_back_confirmed(
                        confirmed, fresh, view.task.id, nxt
                    ),
                )
                return

        self._apply_status_change(fresh, view.task.id, nxt)

    def _on_cycle_back_confirmed(
        self,
        confirmed: bool,
        flan_file: FlanFile,
        task_id: str,
        nxt: TaskStatus,
    ) -> None:
        """Handle the confirmation result for cycling back from complete."""
        if not confirmed:
            return
        fresh = self._check_freshness(flan_file, [task_id])
        if fresh is None:
            return
        try:
            delete_successor(fresh, task_id)
        except (OperationError, ValidationError) as error:
            self._show_error("Failed to delete successor", str(error))
            return
        self._apply_status_change(fresh, task_id, nxt)

    def _apply_status_change(
        self,
        flan_file: FlanFile,
        task_id: str,
        nxt: TaskStatus,
    ) -> None:
        """Apply a status change, spawning recurrence if transitioning to complete."""
        try:
            task = set_task_status(flan_file, task_id, nxt)
            spawned = None
            if nxt == TaskStatus.COMPLETE:
                spawned = spawn_recurrence(flan_file, task_id)
        except (OperationError, ValidationError) as error:
            self._show_error("Status change failed", str(error))
            return
        self._save_and_track(flan_file)
        msg = f"'{task.label}' ({task.id[:8]}) → {nxt.value}"
        if spawned is not None:
            msg += f" — spawned '{spawned.label}' ({spawned.id[:8]})"
        self._notify_saved(flan_file, msg)
        self._reload(focus_id=task.id)

    # ------------------------------------------------------------------
    # Reordering (shift+k / shift+j)
    # ------------------------------------------------------------------

    def action_move_task_up(self) -> None:
        """Move the selected task or folder up within its group (key: K, shift+k)."""
        self._reorder_selected("up")

    def action_move_task_down(self) -> None:
        """Move the selected task or folder down within its group (key: J, shift+j)."""
        self._reorder_selected("down")

    def _reorder_selected(self, direction: str) -> None:
        """Swap the selected task or folder with its neighbour in file order.

        Only new tasks can be reordered; they swap with the previous/next
        new task in the same folder. Folders swap with the previous/next
        sibling folder under the same parent. The new order is written to
        the flan file immediately, so it persists across save/load cycles
        and the cursor follows the moved item.
        """
        if not self._editing_allowed():
            return
        view = self._selected()
        if view is None or view.is_show_more:
            self.notify("Select a task or folder to reorder", severity="error")
            return
        if view.is_task:
            if view.task is None:
                self.notify("Select a task or folder to reorder", severity="error")
                return
            self._reorder_task(view, direction)
        else:
            self._reorder_folder(view, direction)

    def _reorder_task(self, view: ViewNode, direction: str) -> None:
        """Reorder the selected new task within its status group."""
        assert view.task is not None
        flan_file = view.flan_file
        fresh = self._check_freshness(flan_file, [view.task.id])
        if fresh is None:
            return
        try:
            task = reorder_task(fresh, view.task.id, direction)
        except OperationError as error:
            # Routine feedback: not a new task, or already at the group edge.
            self.notify(str(error), severity="warning")
            return
        except ValidationError as error:
            self._show_error("Reorder failed", str(error))
            return
        self._save_and_track(fresh)
        self._reload(focus_id=task.id)

    def _reorder_folder(self, view: ViewNode, direction: str) -> None:
        """Reorder the selected folder within its sibling group.

        For a reference subtree root (boundary node) the node record lives
        in the parent file, so the reorder happens there (owner_file).
        """
        if view.node is None:
            self.notify("Select a task or folder to reorder", severity="error")
            return
        owner = view.owner_file
        fresh = self._check_freshness(owner, [view.node.id])
        if fresh is None:
            return
        try:
            node = reorder_node(fresh, view.node.id, direction)
        except OperationError as error:
            # Routine feedback: root node, or already at the group edge.
            self.notify(str(error), severity="warning")
            return
        except ValidationError as error:
            self._show_error("Reorder failed", str(error))
            return
        self._save_and_track(fresh)
        self._reload(focus_id=node.id)

    # ------------------------------------------------------------------
    # Assignee cycling ([ and ])
    # ------------------------------------------------------------------

    def _assignee_cycle_list(self, flan_file: FlanFile) -> list[str | None]:
        """Build the cycle list: None (unassigned) + current user + sorted agent IDs.

        The logged-in user is always implicitly assignable — they don't
        need to be in the agent master list.
        """
        current_user = get_user()
        agent_ids = sorted(flan_file.agents.keys())
        # Include current user in the cycle, deduplicated against agent IDs.
        cycle: list[str | None] = [None]
        if current_user not in agent_ids:
            cycle.append(current_user)
        cycle.extend(agent_ids)
        return cycle

    def _cycle_assignee(self, direction: int) -> None:
        """Cycle the selected task's assignee forward (1) or backward (-1).

        The cycle is: unassigned → current user → agent1 → agent2 → ... → unassigned.
        The logged-in user is always implicitly assignable. Free-text
        assignees not in the master list (and not the current user) are
        treated as unassigned for cycling purposes (the next cycle step
        replaces them).
        """
        if not self._editing_allowed():
            return
        view = self._selected()
        if view is None or view.is_show_more or not view.is_task or view.task is None:
            self.notify("Select a task to change its assignee", severity="error")
            return
        task = view.task
        flan_file = view.flan_file
        cycle = self._assignee_cycle_list(flan_file)

        current = task.assignee
        # If the current assignee is free text (not in the master list and
        # not the current user), treat it as unassigned for cycling purposes.
        current_user = get_user()
        if (
            current is not None
            and current not in flan_file.agents
            and current != current_user
        ):
            current = None

        try:
            idx = cycle.index(current)
        except ValueError:
            idx = 0
        next_idx = (idx + direction) % len(cycle)
        next_assignee = cycle[next_idx]

        fresh = self._check_freshness(flan_file, [task.id])
        if fresh is None:
            return
        try:
            updated = set_task_assignee(fresh, task.id, next_assignee)
        except (OperationError, ValidationError) as error:
            self._show_error("Assignee change failed", str(error))
            return
        self._save_and_track(fresh)
        label = next_assignee or "unassigned"
        self._notify_saved(
            fresh, f"'{updated.label}' ({updated.id[:8]}) → assignee: {label}"
        )
        self._reload(focus_id=task.id)

    def action_assignee_prev(self) -> None:
        """Cycle assignee backward (key: [)."""
        self._cycle_assignee(-1)

    def action_assignee_next(self) -> None:
        """Cycle assignee forward (key: ])."""
        self._cycle_assignee(1)

    # ------------------------------------------------------------------
    # Agent management
    # ------------------------------------------------------------------

    def action_manage_agents(self) -> None:
        """Open the agent management modal (key: ctrl+shift+a).

        The modal edits an in-memory copy of the current file's agent
        list. On close, the result is diffed against the original and
        changes are applied with a freshness check.
        """
        if not self._editing_allowed():
            return
        view = self._selected()
        if view is None:
            return
        # Determine which file's agents to manage: the file that owns the
        # selected item's content (write-through for reference subtrees).
        if view.is_task:
            flan_file = view.flan_file
        else:
            target = self._content_target(view)
            if target is None:
                return
            flan_file, _ = target

        original = dict(flan_file.agents)
        self.push_screen(
            AgentManagementModal(
                f"Manage agents — {flan_file.path.name}",
                list(original.values()),
            ),
            lambda result: self._on_agents_changed(result, flan_file, original),
        )

    def _on_agents_changed(
        self,
        result: dict[str, Agent] | None,
        flan_file: FlanFile,
        original: dict[str, Agent],
    ) -> None:
        """Apply agent list changes from the management modal."""
        if result is None:
            return
        if result == original:
            return

        # Freshness check: reload and verify the agent list hasn't changed
        # externally since the modal opened.
        try:
            fresh = load(flan_file.path)
        except (ValidationError, OSError) as error:
            self._show_error("Reload failed", str(error))
            return

        fresh_agents = {
            aid: (a.name) for aid, a in fresh.agents.items()
        }
        original_names = {
            aid: (a.name) for aid, a in original.items()
        }
        if fresh_agents != original_names:
            self._reload_preserving_state()
            self._show_error(
                "Change discarded",
                "The agent list was modified externally (e.g., by a CLI "
                "agent) while you were editing.\n\n"
                "Your change was not applied. The view now shows the "
                "current state — please reapply your change if still "
                "needed.",
            )
            return

        try:
            # Remove agents that are gone.
            for agent_id in original:
                if agent_id not in result:
                    remove_agent(fresh, agent_id)
            # Add or rename agents.
            for agent_id, agent in result.items():
                if agent_id not in original:
                    add_agent(fresh, agent_id, agent.name)
                elif original[agent_id].name != agent.name:
                    rename_agent(fresh, agent_id, agent.name)
        except (OperationError, ValidationError) as error:
            self._show_error("Agent change failed", str(error))
            return

        self._save_and_track(fresh)
        self._notify_saved(fresh, "Updated agent list")
        self._reload()

    # ------------------------------------------------------------------
    # Copy ID
    # ------------------------------------------------------------------

    def action_copy_id(self) -> None:
        """Copy the selected item's full ID to the clipboard (key: y).

        Terminal text selection does not work inside a Textual app (the
        app captures the mouse), so the ID is copied via OSC 52 instead.
        The notification shows the short ID as a readable, typeable
        fallback for terminals without OSC 52 support.
        """
        if isinstance(self.screen, ModalScreen):
            return
        view = self._selected()
        if view is None:
            self.notify("Select an item to copy its ID", severity="warning")
            return
        if view.is_show_more:
            self.notify("This is a UI placeholder, not a real item", severity="warning")
            return
        self.copy_to_clipboard(view.id)
        self.notify(f"Copied ID {view.short_id} — full ID on clipboard")

    # ------------------------------------------------------------------
    # Open terminal
    # ------------------------------------------------------------------

    def _resolve_folder_path(self, view: ViewNode) -> Path | None:
        """Resolve the filesystem path for a folder ViewNode.

        Returns the absolute path for real/reference/root folders, or None
        for virtual folders (which have no filesystem path) and tasks.
        """
        if view.is_task or view.is_show_more:
            return None
        node = view.node
        if node is None:
            return None

        if node.kind == NodeKind.ROOT:
            # Root's path is the directory containing the flan file
            return view.flan_file.path.parent

        if node.kind == NodeKind.VIRTUAL:
            return None

        # REAL or REFERENCE: path is relative to the directory of the file
        # that owns the node's record. For a reference subtree root (boundary
        # node) that is the *parent* file — view.flan_file is the child file
        # there, so resolving against it would repeat the folder name (e.g.
        # .../accounts-cap/accounts-cap). For all other nodes owner_file is
        # the same as flan_file.
        if not node.path:
            return None
        return (view.owner_file.path.parent / node.path).resolve()

    def _find_openable_path(self, view: ViewNode) -> Path | None:
        """Walk up the tree to find the nearest ancestor with a filesystem path.

        Starting from ``view``, walks up through parents until a node with
        a resolvable filesystem path is found (real folder, reference, or
        root). Returns the path or None if no ancestor has one (shouldn't
        happen — root always has one).
        """
        current: ViewNode | None = view
        while current is not None:
            path = self._resolve_folder_path(current)
            if path is not None:
                return path
            current = current.parent
        return None

    def action_open_terminal(self) -> None:
        """Open a terminal in the nearest real folder's directory (key: o).

        Walks up the tree from the selected node to find the first ancestor
        with a filesystem path (real folder, reference, or root) and opens
        a terminal there. This means pressing 'o' on a task or virtual
        folder opens the terminal in the nearest parent folder that maps
        to a real directory.
        """
        if isinstance(self.screen, ModalScreen):
            return
        view = self._selected()
        if view is None:
            return
        if view.is_show_more:
            self.notify(
                "Press Enter on this node to show all completed tasks",
                severity="warning",
            )
            return

        path = self._find_openable_path(view)
        if path is None:
            self.notify(
                f"Cannot open terminal: no ancestor folder has a filesystem path",
                severity="warning",
            )
            return

        if not path.is_dir():
            self.notify(
                f"Cannot open terminal: directory does not exist: {path}",
                severity="error",
            )
            return

        try:
            terminal_name = open_terminal(path)
            self.notify(f"Opened {terminal_name} in {path}", timeout=3)
        except TerminalNotFoundError as e:
            self.notify(str(e), severity="error", timeout=10)
        except OSError as e:
            self.notify(f"Failed to open terminal: {e}", severity="error")

    # ------------------------------------------------------------------
    # Standard and custom command keybindings (user config)
    # ------------------------------------------------------------------

    def action_git(self) -> None:
        """Run the configured Git command (key: g)."""
        self._run_standard_action("git")

    def action_ai(self) -> None:
        """Run the configured AI CLI command (key: v).

        When the selected task has a recorded ``session_id`` and the AI
        action has a ``resume_command`` configured, shows a three-way
        dialog first: Resume runs the resume command, New session runs
        the normal command, Cancel backs out entirely. When the action
        has ``generate_session_id`` enabled, running the normal command
        first records a freshly generated UUID on the selected task so
        ``{session_id}`` expands to it.
        """
        self._run_standard_action("ai")

    def action_explorer(self) -> None:
        """Run the configured file explorer command (key: E)."""
        self._run_standard_action("explorer")

    def _run_standard_action(self, name: str) -> None:
        """Run a named standard action, or explain that it is unconfigured."""
        if isinstance(self.screen, ModalScreen):
            return
        spec = next(spec for spec in STANDARD_ACTIONS if spec.name == name)
        action = self._actions.get(name)
        if action is None:
            self.notify(f"{spec.label} not yet configured", severity="warning")
            return

        # AI action: offer to resume an existing session when both a
        # session_id is recorded on the selected task and a resume command
        # is configured.
        if name == "ai" and action.resume_command:
            view = self._selected()
            if (
                view is not None
                and view.is_task
                and view.task is not None
                and view.task.session_id
            ):
                self.push_screen(
                    ResumeSessionModal(
                        "Resume session",
                        f"Task '{view.label}' has a recorded session:\n"
                        f"{view.task.session_id}",
                    ),
                    lambda result: self._on_resume_choice(result, action),
                )
                return

        self._run_action_command(name, action)

    def _run_action_command(self, name: str, action: ActionConfig) -> None:
        """Run a standard action's normal command against the selection.

        With ``generate_session_id`` enabled on the AI action, a fresh
        UUID is recorded on the selected task first, so ``{session_id}``
        expands to it; the command does not run when the ID cannot be
        recorded.
        """
        if name == "ai" and action.generate_session_id:
            if not self._generate_and_record_session_id():
                return
        self._run_command(
            action.command,
            terminal=action.terminal,
            close_on_exit=action.close_on_exit,
        )

    def _generate_and_record_session_id(self) -> bool:
        """Generate a UUID and record it as the selected task's session ID.

        Returns True when the ID was recorded (safe to run the AI
        command), False after warning the user otherwise. A fresh ID is
        generated even when one is already recorded: reusing an ID whose
        session the AI CLI already saved makes it refuse to start. The
        write goes to the file that owns the task (write-through for
        reference subtrees), guarded by the usual freshness check.
        """
        view = self._selected()
        if view is None or not view.is_task or view.task is None:
            self.notify(
                "Session ID generation needs a selected task",
                severity="warning",
            )
            return False
        task = view.task
        fresh = self._check_freshness(view.flan_file, [task.id])
        if fresh is None:
            return False
        session_id = str(uuid.uuid4())
        try:
            set_task_session_id(fresh, task.id, session_id)
        except (OperationError, ValidationError) as error:
            self._show_error("Save failed", str(error))
            return False
        self._save_and_track(fresh)
        # Mirror the ID into the displayed model (same object the view
        # holds) so _run_command — which re-resolves the current
        # selection synchronously — expands {session_id} to it. The tree
        # reloads from disk once the command has been launched.
        task.session_id = session_id
        self._notify_saved(
            fresh,
            f"Recorded session {session_id[:8]} on '{task.label}' "
            f"({task.id[:8]})",
        )
        self.call_after_refresh(self._reload, focus_id=task.id)
        return True

    def _on_resume_choice(
        self, result: ResumeSessionResult | None, action: ActionConfig
    ) -> None:
        """Handle the resume-session dialog choice for the AI action.

        RESUME runs the configured resume command, NEW_SESSION runs the
        normal command, and None (Cancel or Escape) backs out entirely
        without running anything. ``_run_command`` re-resolves the current
        selection, which cannot change while the modal is open.
        """
        if result == ResumeSessionResult.RESUME and action.resume_command:
            self._run_command(
                action.resume_command,
                terminal=action.terminal,
                close_on_exit=action.close_on_exit,
            )
        elif result == ResumeSessionResult.NEW_SESSION:
            # This dialog is only offered for the AI action.
            self._run_action_command("ai", action)

    def _builtin_keys(self) -> set[str]:
        """All keys bound by built-in bindings (app and tree, inherited)."""
        keys: set[str] = set()
        for cls in (type(self), FlanTree):
            for klass in cls.__mro__:
                for entry in getattr(klass, "BINDINGS", None) or []:
                    key = entry.key if isinstance(entry, Binding) else entry[0]
                    keys.update(part.strip() for part in key.split(","))
        return keys

    def _register_custom_commands(self) -> None:
        """(Re)load user command keybindings from the config and bind them.

        Custom bindings are registered as *priority* bindings so they
        override built-in keys (the "custom wins" rule) — including keys
        the focused tree widget would otherwise consume. ``check_action``
        below lets the key through to modal inputs while a modal is open.
        """
        # Drop previously registered custom bindings (keep built-ins).
        for key, bindings in list(self._bindings.key_to_bindings.items()):
            remaining = [
                b for b in bindings if not b.action.startswith(CUSTOM_ACTION_PREFIX)
            ]
            if remaining:
                self._bindings.key_to_bindings[key] = remaining
            else:
                del self._bindings.key_to_bindings[key]

        self._custom_commands = get_commands()
        for index, command in enumerate(self._custom_commands):
            # App.bind() exposes no priority parameter; go through the
            # bindings map directly (the same object App.bind() wraps).
            self._bindings.bind(
                command.key,
                f"{CUSTOM_ACTION_PREFIX}{index})",
                command.description,
                show=False,
                priority=True,
            )

        shadowed = sorted(
            {c.key for c in self._custom_commands} & self._builtin_keys()
        )
        if shadowed:
            self.notify(
                "Custom command keys override built-in bindings: "
                + ", ".join(shadowed),
                severity="warning",
                timeout=8,
            )

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Let custom command keys through to modal inputs while a modal is open.

        Custom commands are priority bindings (they must override built-in
        keys), but a priority binding would otherwise swallow keystrokes
        meant for modal widgets — e.g. typing a bound letter in the
        settings form, or a bound ctrl-key anywhere in a dialog. Returning
        False makes Textual skip the binding so the key reaches the
        focused widget. (Printable characters are additionally filtered
        from the binding chain by Textual itself while an Input is
        focused; this guard covers everything else.)
        """
        if action == "run_custom_command":
            try:
                if isinstance(self.screen, ModalScreen):
                    return False
            except NoScreen:
                pass
        return super().check_action(action, parameters)

    def action_run_custom_command(self, index: int) -> None:
        """Run an additional user-defined command keybinding."""
        if isinstance(self.screen, ModalScreen):
            return
        if not 0 <= index < len(self._custom_commands):
            return
        command = self._custom_commands[index]
        self._run_command(
            command.command,
            terminal=command.terminal,
            close_on_exit=command.close_on_exit,
            description=command.description,
        )

    def _run_command(
        self,
        template: str,
        *,
        terminal: bool,
        close_on_exit: bool,
        description: str = "",
    ) -> None:
        """Expand and run a command against the selected item.

        ``{id}``, ``{short_id}``, ``{label}``, ``{path}``, and
        ``{session_id}`` expand against the selection; ``{path}`` is the
        nearest ancestor folder with a filesystem path, using the same
        resolution as the ``o`` key. ``{session_id}`` expands to the
        selected task's recorded AI session ID (empty for folders or
        tasks without one).
        """
        view = self._selected()
        if view is None:
            self.notify("Select an item to run the command on", severity="warning")
            return
        if view.is_show_more:
            self.notify("This is a UI placeholder, not a real item", severity="warning")
            return
        path = self._find_openable_path(view)
        if path is None:
            self.notify(
                "Cannot run command: no ancestor folder has a filesystem path",
                severity="warning",
            )
            return
        session_id = (
            view.task.session_id
            if view.is_task and view.task is not None
            else None
        )
        expanded = expand_command(
            template,
            item_id=view.id,
            short_id=view.short_id,
            path=str(path),
            label=view.label,
            session_id=session_id,
        )
        if terminal:
            if not path.is_dir():
                self.notify(
                    f"Cannot open terminal: directory does not exist: {path}",
                    severity="error",
                )
                return
            try:
                terminal_name = open_terminal(
                    path, command=expanded, close_on_exit=close_on_exit
                )
                self.notify(f"Opened {terminal_name} in {path}", timeout=3)
            except TerminalNotFoundError as e:
                self.notify(str(e), severity="error", timeout=10)
            except OSError as e:
                self.notify(f"Failed to open terminal: {e}", severity="error")
        else:
            try:
                subprocess.Popen(expanded, shell=True, cwd=str(path))
                self.notify(f"Running: {description or expanded}", timeout=3)
            except OSError as e:
                self.notify(f"Failed to run command: {e}", severity="error")

    # ------------------------------------------------------------------
    # Cut / paste
    # ------------------------------------------------------------------

    def action_cut(self) -> None:
        """Mark the selected item for moving (key: x).

        The item stays in the tree with a ✂ marker until pasted or
        cancelled. Cutting a second item replaces the first.
        """
        if not self._editing_allowed():
            return
        view = self._selected()
        if view is None:
            return
        if view.is_show_more:
            self.notify(
                "Press Enter on this node to show all completed tasks",
                severity="warning",
            )
            return
        if (
            not view.is_task
            and view.node is not None
            and view.node.kind == NodeKind.ROOT
        ):
            self.notify("Cannot cut the root node", severity="error")
            return
        if view.state in (NodeState.MISSING, NodeState.CONFLICT):
            self.notify(
                f"'{view.label}' ({view.short_id}) cannot be cut in its "
                f"current state — resolve it first",
                severity="error",
            )
            return

        # Determine the source file path (where the item's record lives)
        if view.is_task:
            source_path = view.flan_file.path
        else:
            source_path = view.owner_file.path

        self._cut_item = CutItem(
            item_id=view.id,
            source_path=source_path,
            is_task=view.is_task,
            label=view.label,
        )
        kind = "task" if view.is_task else "folder"
        self.notify(f"Cut {kind} '{view.label}' ({view.short_id}) — navigate and press p to paste")
        self._reload_preserving_state()

    def action_cancel_cut(self) -> None:
        """Cancel a pending cut (key: Escape)."""
        if isinstance(self.screen, ModalScreen):
            return
        if self._cut_item is None:
            return
        label = self._cut_item.label
        self._cut_item = None
        self.notify(f"Cut of '{label}' cancelled", timeout=2)
        self._reload_preserving_state()

    def action_paste(self) -> None:
        """Paste the cut item into the selected folder (key: p).

        If a folder is selected, the item becomes its child. If a task is
        selected, the item is pasted into the task's parent folder.
        Reference subtree boundaries are resolved write-through.

        Both source and target files are loaded fresh from disk. The move
        operations validate the result; any external modification to the
        cut item or target since the cut is folded in by the fresh load.
        """
        if not self._editing_allowed():
            return
        if self._cut_item is None:
            self.notify("Nothing to paste — press x on an item first", severity="warning")
            return

        folder = self._selected_folder()
        if folder is None:
            return
        target = self._content_target(folder)
        if target is None:
            return
        target_file_view, target_node_id = target
        target_path = target_file_view.path

        clipboard = self._cut_item

        # Load both files fresh from disk
        try:
            source_file = load(clipboard.source_path)
        except (ValidationError, OSError) as error:
            self._show_error("Paste failed", f"Cannot load source file: {error}")
            self._cut_item = None
            return

        if source_file.path == target_path:
            target_file = source_file
        else:
            try:
                target_file = load(target_path)
            except (ValidationError, OSError) as error:
                self._show_error("Paste failed", f"Cannot load target file: {error}")
                return

        # Verify the cut item still exists and the target node is present
        if clipboard.is_task:
            if clipboard.item_id not in source_file.tasks:
                self._show_error(
                    "Paste failed",
                    f"'{clipboard.label}' ({clipboard.item_id[:8]}) no longer "
                    f"exists in the source file — it may have been moved or "
                    f"deleted externally.",
                )
                self._cut_item = None
                self._reload_preserving_state()
                return
        else:
            if clipboard.item_id not in source_file.nodes:
                self._show_error(
                    "Paste failed",
                    f"'{clipboard.label}' ({clipboard.item_id[:8]}) no longer "
                    f"exists in the source file — it may have been moved or "
                    f"deleted externally.",
                )
                self._cut_item = None
                self._reload_preserving_state()
                return

        if target_node_id not in target_file.nodes:
            self._show_error(
                "Paste failed",
                f"Target folder no longer exists — it may have been deleted "
                f"externally.",
            )
            return

        # Perform the move
        try:
            if clipboard.is_task:
                moved = move_task(source_file, clipboard.item_id, target_file, target_node_id)
            else:
                moved = move_node(source_file, clipboard.item_id, target_file, target_node_id)
        except BoundaryViolationError as error:
            self._show_error("Paste refused", str(error))
            return
        except PlacementError as error:
            self._show_error("Paste refused", str(error))
            return
        except (OperationError, ValidationError) as error:
            self._show_error("Paste failed", str(error))
            return

        # Save both files (or just one if same-file move)
        self._save_and_track(source_file)
        if target_file.path != source_file.path:
            self._save_and_track(target_file)

        self._cut_item = None
        self._notify_saved(
            target_file,
            f"Pasted '{moved.label}' ({moved.id[:8]}) into '{folder.label}'",
        )
        self._reload(focus_id=moved.id)

    # ------------------------------------------------------------------
    # Completed task visibility
    # ------------------------------------------------------------------

    def action_toggle_completed(self) -> None:
        """Toggle hiding completed tasks altogether (key: H).

        Cycles through three states:
        1. Default: last 5 completed tasks shown per folder, with a
           "show more" node for the rest.
        2. Hidden: completed tasks are not shown at all.
        3. All: all completed tasks shown everywhere.
        """
        if isinstance(self.screen, ModalScreen):
            return
        if self.view_root is None:
            return

        if not self._hide_completed and not self._expanded_completed:
            # State 1 → State 2: hide all completed
            self._hide_completed = True
            self._expanded_completed.clear()
            msg = "Completed tasks hidden"
        elif self._hide_completed:
            # State 2 → State 3: show all completed
            self._hide_completed = False
            # Mark all folder IDs as expanded to show all completed
            self._expanded_completed = self._all_folder_ids()
            msg = "All completed tasks shown"
        else:
            # State 3 → State 1: back to default (last 5)
            self._hide_completed = False
            self._expanded_completed.clear()
            msg = "Showing last 5 completed tasks per folder"

        self.notify(msg, timeout=2)
        self._reload_preserving_state()

    def _all_folder_ids(self) -> set[str]:
        """Collect all folder node IDs in the current view tree."""
        ids: set[str] = set()
        if self.view_root is None:
            return ids
        stack = [self.view_root]
        while stack:
            view = stack.pop()
            if not view.is_task and not view.is_show_more:
                ids.add(view.id)
            stack.extend(view.children)
        return ids

    def action_focus(self) -> None:
        """Cycle focus modes (key: z).

        Three modes, cycled on each press:

        1. **Open tasks** (first press): hides all completed tasks, collapses
           every folder with zero non-completed, non-deferred tasks in its
           subtree (``open_count == 0``), and expands all other folders to
           reveal new and implemented tasks. The root always stays expanded.

        2. **Folders without tasks** (second press): collapses everything,
           then expands each folder that contains only other folders and no
           direct tasks. Combined with folder status lines (git status),
           this gives a clean view of the folder hierarchy for verifying
           merge/push state. Folder kind (real or virtual) is irrelevant.

        3. **Off** (third press): restores the default view — completed
           tasks visible again, expansion state left as-is.

        ``open_count`` is independent of completed-task visibility, so the
        current view tree is sufficient to compute target expansion state
        before reloading.
        """
        if isinstance(self.screen, ModalScreen):
            return
        if self.view_root is None:
            return

        tree = self.query_one("#tree", FlanTree)
        cursor_id = (
            tree.cursor_node.data.id
            if tree.cursor_node is not None and tree.cursor_node.data is not None
            else None
        )

        self._focus_mode = (self._focus_mode + 1) % 3

        if self._focus_mode == 1:
            # Mode 1: focus on open tasks.
            expanded: set[str] = {self.view_root.id}
            stack = [self.view_root]
            while stack:
                view = stack.pop()
                for child in view.children:
                    if not child.is_task and not child.is_show_more:
                        if child.open_count > 0:
                            expanded.add(child.id)
                        stack.append(child)

            self._hide_completed = True
            self._expanded_completed.clear()
            self._expanded_ids = expanded
            self._reload(focus_id=cursor_id)
            self.notify("Focus: open tasks only", timeout=2)

        elif self._focus_mode == 2:
            # Mode 2: expand folders that contain only folders, no tasks.
            expanded = {self.view_root.id}
            stack = [self.view_root]
            while stack:
                view = stack.pop()
                has_direct_tasks = any(c.is_task for c in view.children)
                has_child_folders = any(
                    not c.is_task and not c.is_show_more for c in view.children
                )
                if not has_direct_tasks and has_child_folders:
                    expanded.add(view.id)
                for child in view.children:
                    if not child.is_task and not child.is_show_more:
                        stack.append(child)

            self._hide_completed = True
            self._expanded_completed.clear()
            self._expanded_ids = expanded
            # Focus the root: passing a task's ID would cause _reload to
            # expand its ancestors, defeating the collapsed state.
            self._reload(focus_id=self.view_root.id)
            self.notify("Focus: folders without tasks", timeout=2)

        else:
            # Mode 0: off — restore default completed-task visibility.
            self._hide_completed = False
            self._expanded_completed.clear()
            self._reload(focus_id=cursor_id)
            self.notify("Focus: off", timeout=2)

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def _collect_loaded_files(self) -> list[FlanFile]:
        """Collect all unique FlanFile objects loaded in the view tree.

        Includes the top-level file and any child files loaded through
        reference subtrees (read-through).
        """
        files: list[FlanFile] = []
        seen: set[Path] = set()
        if self.view_root is None:
            return files
        stack = [self.view_root]
        while stack:
            view = stack.pop()
            if view.flan_file.path not in seen:
                seen.add(view.flan_file.path)
                files.append(view.flan_file)
            stack.extend(view.children)
        return files

    def action_search(self) -> None:
        """Open the search dialog (key: /).

        Searches all tasks across all loaded files (including reference
        subtrees). Selecting a result closes the dialog, expands the
        task's parent folders, and moves the tree cursor to the task,
        scrolling it into view. If the task is a completed task hidden
        behind a "show more" node, completed-task visibility is adjusted
        so it becomes visible.

        The previous query and highlighted selection are restored, so
        reopening the dialog lets the user pick a different result
        without retyping.
        """
        if not self._editing_allowed():
            return
        flan_files = self._collect_loaded_files()
        if not flan_files:
            return
        self.push_screen(
            SearchModal(
                "Search tasks",
                flan_files,
                initial_query=self._last_search_query,
                initial_highlighted_id=self._last_search_highlighted_id,
            ),
            self._on_search_result,
        )

    def _on_search_result(self, result: SearchResult) -> None:
        """Handle the search dialog result: save state, jump to task."""
        # Always persist the UI state for the next invocation, whether
        # the user selected a result or cancelled.
        self._last_search_query = result.query
        self._last_search_highlighted_id = result.highlighted_id

        if result.task_id is not None:
            self._jump_to_task(result.task_id)

    def _jump_to_tree_node(self, tree_node: TreeNode[ViewNode]) -> None:
        """Expand ancestors, move cursor to the node, scroll into view.

        Expansion changes are rendered asynchronously, so the cursor move
        is deferred with ``call_after_refresh`` — otherwise the target
        node's line number hasn't been computed yet and ``move_cursor``
        silently no-ops.
        """
        tree = self.query_one("#tree", FlanTree)
        ancestor = tree_node.parent
        while ancestor is not None:
            ancestor.expand()
            ancestor = ancestor.parent

        def do_move() -> None:
            tree.focus()
            tree.move_cursor(tree_node)
            tree.scroll_to_node(tree_node, animate=False)

        self.call_after_refresh(do_move)

    # ------------------------------------------------------------------
    # Go to ID
    # ------------------------------------------------------------------

    def _resolve_task_id(self, prefix: str) -> str | None:
        """Resolve a full or short (prefix) task ID across all loaded files.

        Returns the full task ID, or None after notifying on no match or
        ambiguous prefix.
        """
        prefix = prefix.strip()
        if not prefix:
            return None
        matches: list[tuple[str, str]] = []  # (task_id, label)
        for ff in self._collect_loaded_files():
            for task in ff.tasks.values():
                if task.id.startswith(prefix):
                    matches.append((task.id, task.label))
        if not matches:
            self.notify(
                f"No task matching '{prefix}'", severity="warning"
            )
            return None
        if len(matches) > 1:
            ids = ", ".join(tid[:8] for tid, _ in matches[:5])
            extra = f" (+{len(matches) - 5} more)" if len(matches) > 5 else ""
            self.notify(
                f"Ambiguous ID '{prefix}': {ids}{extra}",
                severity="error",
                timeout=8,
            )
            return None
        return matches[0][0]

    def action_goto_id(self) -> None:
        """Open a prompt to navigate directly to a task by ID (key: G).

        Accepts a full UUID or a short prefix (git-style). The prefix is
        resolved across all loaded files; ambiguous prefixes are refused
        with the candidate list. On success, the tree jumps to the task
        using the same logic as search result selection.
        """
        if not self._editing_allowed():
            return
        self.push_screen(
            TextPromptModal("Go to task ID", "Full or short task ID"),
            self._on_goto_id,
        )

    def _on_goto_id(self, raw: str | None) -> None:
        """Handle the go-to-ID prompt result."""
        if raw is None:
            return
        task_id = self._resolve_task_id(raw)
        if task_id is not None:
            self._jump_to_task(task_id)

    def _jump_to_task(self, task_id: str) -> None:
        """Jump the tree cursor to a task by ID, handling hidden tasks.

        Shared by search result selection and go-to-ID. If the task is
        already visible in the tree, expands ancestors and moves the
        cursor. If hidden (e.g. completed task beyond the per-folder
        limit), adjusts completed-task visibility and reloads first.
        """
        # Fast path: the task is already visible in the tree.
        tree_node = self._index.get(task_id)
        if tree_node is not None:
            self._jump_to_tree_node(tree_node)
            return

        # Slow path: the task is hidden (e.g. a completed task beyond the
        # per-folder limit). Find its parent folder, expand completed
        # visibility for that folder, reload, then jump.
        target_task: Task | None = None
        for ff in self._collect_loaded_files():
            if task_id in ff.tasks:
                target_task = ff.tasks[task_id]
                break
        if target_task is None:
            self.notify(
                f"Task ({task_id[:8]}) not found — it may have been deleted",
                severity="warning",
            )
            return

        # Ensure completed tasks are visible for the parent folder.
        parent_node_id = target_task.node
        if self._hide_completed:
            self._hide_completed = False
        self._expanded_completed.add(parent_node_id)
        self._reload(focus_id=task_id)

    # ------------------------------------------------------------------
    # Quit
    # ------------------------------------------------------------------

    def action_quit(self) -> None:
        # Ignore while a modal is open (e.g. "q" typed with a button focused).
        if isinstance(self.screen, ModalScreen):
            return
        self._save_session_state()
        self.exit()


def main() -> None:
    """Run the Flan application.

    Usage: ``flan [DIRECTORY]`` — opens the nearest flan file at or above
    DIRECTORY (default: the current working directory).

    Agent/script subcommands (``flan list``, ``flan show``,
    ``flan implement``, ``flan restart``, ``flan session``,
    ``flan agents``, ``flan nodes``, ``flan create``) are routed to the
    CLI; see ``flan --help``.
    """
    args = sys.argv[1:]
    if args and args[0] in ("list", "show", "implement", "restart", "session", "agents", "nodes", "create"):
        from flan.cli import cli_main

        sys.exit(cli_main(args))
    if args and args[0] in ("-h", "--help"):
        from flan.cli import build_parser

        build_parser().print_help()
        sys.exit(0)
    start = Path(args[0]) if args else Path.cwd()
    FlanApp(start).run()
