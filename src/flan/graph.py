"""Row-aligned dependency graph panel for the Flan TUI.

Renders the tasks visible in the tree as blocks positioned by dependency
depth — tasks with no dependencies sit in column 0, their dependents one
column to the right, and so on — with box-drawing connectors running
from each task to the tasks that depend on it. Graph line *y* always
corresponds to tree row *y*, so the panel stays aligned with the tree as
it scrolls, expands, and collapses.

The layout logic (``compute_depths`` / ``build_graph_lines``) is pure and
independent of Textual so it can be unit-tested directly. ``GraphPane``
is the thin widget on top: it never scrolls itself — the app pushes the
full line list and the tree's top visible row, and the pane renders the
matching window.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path

from rich.style import Style
from rich.text import Text
from textual import events
from textual.message import Message
from textual.strip import Strip
from textual.widget import Widget

from flan.model import Task, TaskStatus
from flan.view import ViewNode

# Horizontal distance between dependency-depth columns, in cells.
COLUMN_WIDTH = 3

# Task block glyph and per-status styles.
BLOCK = "■"
LINE_STYLE = "dim"
STUB = "…"  # marks edges to tasks not visible in the tree
STUB_STYLE = "dim"

# Box-drawing glyph for each set of line directions meeting in a cell.
_DIRECTION_CHARS = {
    frozenset("lr"): "─",
    frozenset("ud"): "│",
    frozenset("rd"): "┌",
    frozenset("ld"): "┐",
    frozenset("ru"): "└",
    frozenset("lu"): "┘",
    frozenset("lrd"): "┬",
    frozenset("lru"): "┴",
    frozenset("rud"): "├",
    frozenset("lud"): "┤",
    frozenset("lrud"): "┼",
    frozenset("l"): "╴",
    frozenset("r"): "╶",
    frozenset("u"): "╵",
    frozenset("d"): "╷",
}


def compute_depths(tasks: Mapping[str, Task]) -> dict[str, int]:
    """Dependency depth of every task: 0 for none, else 1 + max(dep depths).

    Dependency IDs not present in ``tasks`` are ignored. Cycles — which
    load validation forbids — are broken defensically via the visiting
    set so a hand-edited file can never hang the UI.
    """
    depths: dict[str, int] = {}
    for task_id in tasks:
        if task_id in depths:
            continue
        stack: list[tuple[str, bool]] = [(task_id, False)]
        visiting: set[str] = set()
        while stack:
            current_id, expanded = stack.pop()
            if expanded:
                visiting.discard(current_id)
                task = tasks[current_id]
                dep_depths = [depths[d] for d in task.depends_on if d in depths]
                depths[current_id] = 1 + max(dep_depths) if dep_depths else 0
                continue
            if current_id in depths or current_id in visiting:
                continue
            visiting.add(current_id)
            stack.append((current_id, True))
            for dep_id in tasks[current_id].depends_on:
                if (
                    dep_id in tasks
                    and dep_id not in depths
                    and dep_id not in visiting
                ):
                    stack.append((dep_id, False))
    return depths


def _block_style(task: Task) -> str:
    """Block color by task state, mirroring the tree label markers."""
    if task.is_deferred():
        return "yellow"
    if task.status == TaskStatus.IMPLEMENTED:
        return "green"
    if task.status == TaskStatus.COMPLETE:
        return "dim green"
    return ""


def _draw_edge(
    cells: dict[int, dict[int, set[str]]],
    dep_row: int,
    dep_col: int,
    row: int,
    col: int,
) -> None:
    """Route a connector from a dependency block to its dependent's block.

    The horizontal segment runs along the dependency's row from just
    right of its block to the dependent's column; the vertical segment
    runs along the dependent's column between the two rows. Dependents
    always sit strictly right of their dependencies (depth increases),
    so ``col > dep_col``.
    """
    for c in range(dep_col + 1, col):
        cells.setdefault(dep_row, {}).setdefault(c, set()).update("lr")
    corner = "l" + ("d" if dep_row < row else "u")
    cells.setdefault(dep_row, {}).setdefault(col, set()).update(corner)
    step = 1 if dep_row < row else -1
    for r in range(dep_row + step, row, step):
        cells.setdefault(r, {}).setdefault(col, set()).update("ud")


def _place_stub(
    stubs: dict[int, dict[int, tuple[str, str]]],
    occupied: dict[int, set[int]],
    row: int,
    col: int,
    candidates: range,
) -> None:
    """Place a stub glyph in the first free cell among ``candidates``."""
    for c in candidates:
        if c < 0:
            continue
        if c in occupied.get(row, set()) or c in stubs.get(row, {}):
            continue
        stubs.setdefault(row, {})[c] = (STUB, STUB_STYLE)
        return


def build_graph_lines(rows: list[ViewNode]) -> list[Text]:
    """Build one graph line per visible tree row, in the same order.

    Every visible task gets a block at its dependency-depth column;
    folder and show-more rows stay blank so line positions match the
    tree exactly. Connectors are drawn between visible task pairs;
    edges to tasks outside the visible rows are marked with a stub next
    to the block. When no tasks are visible at all, the first line
    carries a dim hint instead.
    """
    line_cells: dict[int, dict[int, set[str]]] = defaultdict(dict)
    blocks: dict[int, dict[int, tuple[str, str]]] = defaultdict(dict)
    stubs: dict[int, dict[int, tuple[str, str]]] = defaultdict(dict)

    # Visible task rows, with per-file depth and reverse-dependency maps.
    row_of: dict[str, int] = {}
    depths_by_path: dict[Path, dict[str, int]] = {}
    dependents_by_path: dict[Path, dict[str, list[str]]] = {}
    task_rows: list[tuple[int, ViewNode, int]] = []
    for index, view in enumerate(rows):
        if not view.is_task or view.task is None:
            continue
        row_of[view.id] = index
        path = view.flan_file.path
        if path not in depths_by_path:
            depths_by_path[path] = compute_depths(view.flan_file.tasks)
            dependents: dict[str, list[str]] = defaultdict(list)
            for other in view.flan_file.tasks.values():
                for dep_id in other.depends_on:
                    dependents[dep_id].append(other.id)
            dependents_by_path[path] = dependents
        depth = depths_by_path[path].get(view.id, 0)
        task_rows.append((index, view, depth))
        blocks[index][depth * COLUMN_WIDTH] = (BLOCK, _block_style(view.task))

    # Connectors between visible pairs.
    for index, view, depth in task_rows:
        assert view.task is not None
        col = depth * COLUMN_WIDTH
        for dep_id in view.task.depends_on:
            dep_row = row_of.get(dep_id)
            if dep_row is None or dep_row == index:
                continue
            dep_view = rows[dep_row]
            dep_depth = depths_by_path[dep_view.flan_file.path].get(dep_id, 0)
            _draw_edge(line_cells, dep_row, dep_depth * COLUMN_WIDTH, index, col)

    # Stubs for edges whose other endpoint is not a visible row.
    occupied: dict[int, set[int]] = defaultdict(set)
    for row, cols in line_cells.items():
        occupied[row].update(cols)
    for row, cols in blocks.items():
        occupied[row].update(cols)
    for index, view, depth in task_rows:
        assert view.task is not None
        col = depth * COLUMN_WIDTH
        path = view.flan_file.path
        if any(dep_id not in row_of for dep_id in view.task.depends_on):
            _place_stub(stubs, occupied, index, col, range(col - 1, col - 4, -1))
        if any(
            dependent_id not in row_of
            for dependent_id in dependents_by_path[path].get(view.id, [])
        ):
            _place_stub(stubs, occupied, index, col, range(col + 1, col + 4))

    # Render rows: blocks win over line cells where they coincide (a
    # connector passing behind an unrelated block), stubs sit in free
    # cells only.
    lines: list[Text] = []
    for index in range(len(rows)):
        cols = (
            set(line_cells.get(index, {}))
            | set(blocks.get(index, {}))
            | set(stubs.get(index, {}))
        )
        if not cols:
            lines.append(Text(""))
            continue
        text = Text()
        cursor = 0
        for c in sorted(cols):
            if c > cursor:
                text.append(" " * (c - cursor))
            if c in blocks.get(index, {}):
                char, style = blocks[index][c]
            elif c in stubs.get(index, {}):
                char, style = stubs[index][c]
            else:
                char = _DIRECTION_CHARS[frozenset(line_cells[index][c])]
                style = LINE_STYLE
            text.append(char, style)
            cursor = c + 1  # all glyphs are single-cell
        lines.append(text)

    if not task_rows and rows:
        lines[0] = Text("No tasks in view", style="dim")
    return lines


class GraphPane(Widget):
    """Row-aligned dependency graph beside the tree.

    The pane never scrolls itself: the app pushes the full line list
    (``set_content``) and the tree's top visible row (``set_top``), and
    the pane renders the matching window, so graph line *y* always shows
    the same row as tree line *y*. The cursor's row is highlighted with
    a reverse-video bar across the full pane width, applied at render
    time so terminal resizes need no content rebuild.
    """

    class ScrollRequest(Message):
        """Ask the app to scroll the tree (mouse wheel over the pane).

        ``direction`` is +1 for down, -1 for up.
        """

        def __init__(self, direction: int) -> None:
            super().__init__()
            self.direction = direction

    def __init__(self) -> None:
        super().__init__(id="graph")
        self._lines: list[Text] = []
        self._cursor_row: int | None = None
        self._top: int = 0
        self._window: list[Text] = []
        self._cursor_window_row: int | None = None

    def set_content(self, lines: list[Text], cursor_row: int | None) -> None:
        """Replace the full line list and the cursor's row index."""
        self._lines = lines
        self._cursor_row = cursor_row
        self._update_window()

    def set_top(self, top: int) -> None:
        """Set the tree's top visible row index."""
        if top == self._top:
            return
        self._top = top
        self._update_window()

    def on_resize(self, event: events.Resize) -> None:
        self._update_window()

    def _update_window(self) -> None:
        height = self.content_size.height
        if height <= 0:
            self._window = []
            self._cursor_window_row = None
        else:
            self._window = self._lines[self._top : self._top + height]
            cursor = self._cursor_row
            self._cursor_window_row = (
                cursor - self._top
                if cursor is not None
                and self._top <= cursor < self._top + len(self._window)
                else None
            )
        self.refresh()

    def render_line(self, y: int) -> Strip:
        width = self.content_size.width or max(self.size.width, 1)
        if 0 <= y < len(self._window):
            strip = Strip(self._window[y].render(self.app.console))
        else:
            strip = Strip.blank(width)
        strip = strip.adjust_cell_length(width)
        if y == self._cursor_window_row:
            strip = strip.apply_style(Style(reverse=True))
        return strip

    def _on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        # Forward the wheel to the tree: prevent_default keeps Widget's
        # own handler (later in the MRO) from running, stop keeps the
        # event from bubbling to scrollable ancestors.
        event.prevent_default()
        event.stop()
        self.post_message(self.ScrollRequest(1))

    def _on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        event.prevent_default()
        event.stop()
        self.post_message(self.ScrollRequest(-1))
