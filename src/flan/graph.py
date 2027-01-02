"""Row-aligned dependency graph panel for the Flan TUI.

Renders the incomplete tasks visible in the tree as blocks positioned by
dependency depth — tasks with no outstanding dependencies sit in column
0, their dependents one column to the right, and so on — with
box-drawing connectors running from each task to the tasks that depend
on it. Completed tasks render as blank rows. A dependency on a
completed task is satisfied only when that task's own chain is fully
complete; otherwise blocking passes through it to the nearest
incomplete ancestor, so a task stays blocked until its whole
transitive chain finishes. Graph line *y* always corresponds to tree
row *y*, so the panel stays aligned with the tree as it scrolls,
expands, and collapses.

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


def effective_dependencies(tasks: Mapping[str, Task]) -> dict[str, frozenset[str]]:
    """Incomplete tasks blocking each incomplete task, transitively.

    A completed task never blocks: the walk continues through it to its
    own dependencies, so a task stays blocked until its whole
    transitive dependency chain is complete. The result maps every
    incomplete task to the set of incomplete tasks that block it — its
    direct incomplete dependencies plus any reached through completed
    intermediates. Unknown dependency IDs are ignored, and cycles
    (which load validation forbids) are broken by the visited set so a
    hand-edited file can never hang the UI.
    """
    effective: dict[str, frozenset[str]] = {}
    for task_id, task in tasks.items():
        if task.status == TaskStatus.COMPLETE:
            continue
        blockers: set[str] = set()
        stack = list(task.depends_on)
        visited: set[str] = set()
        while stack:
            dep_id = stack.pop()
            if dep_id in visited:
                continue
            visited.add(dep_id)
            dep = tasks.get(dep_id)
            if dep is None:
                continue
            if dep.status == TaskStatus.COMPLETE:
                stack.extend(dep.depends_on)
            else:
                blockers.add(dep_id)
        effective[task_id] = frozenset(blockers)
    return effective


def _depths_from(effective: Mapping[str, frozenset[str]]) -> dict[str, int]:
    """Depth per task from effective blockers: 0 if none, else 1 + max.

    Iterative post-order DFS; the visiting set breaks cycles
    defensively (see ``effective_dependencies``).
    """
    depths: dict[str, int] = {}
    for task_id in effective:
        if task_id in depths:
            continue
        stack: list[tuple[str, bool]] = [(task_id, False)]
        visiting: set[str] = set()
        while stack:
            current_id, expanded = stack.pop()
            if expanded:
                visiting.discard(current_id)
                dep_depths = [depths[d] for d in effective[current_id] if d in depths]
                depths[current_id] = 1 + max(dep_depths) if dep_depths else 0
                continue
            if current_id in depths or current_id in visiting:
                continue
            visiting.add(current_id)
            stack.append((current_id, True))
            for dep_id in effective[current_id]:
                if dep_id not in depths and dep_id not in visiting:
                    stack.append((dep_id, False))
    return depths


def compute_depths(tasks: Mapping[str, Task]) -> dict[str, int]:
    """Dependency depth of every incomplete task, transitively.

    Completed tasks are excluded from the result entirely: they don't
    render in the graph. A dependency on a completed task is satisfied
    only when that task's own chain is fully complete — otherwise
    blocking passes through it to the nearest incomplete ancestor, so
    a task stays blocked until its whole transitive chain finishes.
    Depth is 0 for tasks with no effective blockers, else 1 + max
    (depth of blockers). See ``effective_dependencies`` for the walk.
    """
    return _depths_from(effective_dependencies(tasks))


def _block_style(task: Task) -> str:
    """Block color by task state, mirroring the tree label markers.

    Completed tasks never reach this — they don't render in the graph.
    """
    if task.is_deferred():
        return "yellow"
    if task.status == TaskStatus.IMPLEMENTED:
        return "green"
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

    Every visible incomplete task gets a block at its dependency-depth
    column; completed tasks, folder rows, and show-more rows stay blank
    so line positions match the tree exactly. Depth is transitive: a
    task stays blocked until its whole dependency chain is complete,
    with blocking passed through completed intermediates to the nearest
    incomplete ancestor. Connectors run from each visible blocker to
    the task it blocks; blockers outside the visible rows are marked
    with a stub next to the block. When no tasks render at all, the
    first line carries a dim hint instead.
    """
    line_cells: dict[int, dict[int, set[str]]] = defaultdict(dict)
    blocks: dict[int, dict[int, tuple[str, str]]] = defaultdict(dict)
    stubs: dict[int, dict[int, tuple[str, str]]] = defaultdict(dict)

    # Visible task rows, with per-file depth and reverse-dependency maps.
    row_of: dict[str, int] = {}
    depths_by_path: dict[Path, dict[str, int]] = {}
    effective_by_path: dict[Path, dict[str, frozenset[str]]] = {}
    dependents_by_path: dict[Path, dict[str, list[str]]] = {}
    task_rows: list[tuple[int, ViewNode, int]] = []
    for index, view in enumerate(rows):
        if not view.is_task or view.task is None:
            continue
        row_of[view.id] = index
        if view.task.status == TaskStatus.COMPLETE:
            continue  # completed tasks render as blank rows
        path = view.flan_file.path
        if path not in depths_by_path:
            effective = effective_dependencies(view.flan_file.tasks)
            effective_by_path[path] = effective
            depths_by_path[path] = _depths_from(effective)
            # Reverse map over effective blockers (incomplete tasks only).
            dependents: dict[str, list[str]] = defaultdict(list)
            for other_id, blockers in effective.items():
                for dep_id in blockers:
                    dependents[dep_id].append(other_id)
            dependents_by_path[path] = dependents
        depth = depths_by_path[path].get(view.id, 0)
        task_rows.append((index, view, depth))
        blocks[index][depth * COLUMN_WIDTH] = (BLOCK, _block_style(view.task))

    # Connectors from each visible blocker to the task it blocks.
    for index, view, depth in task_rows:
        assert view.task is not None
        col = depth * COLUMN_WIDTH
        path = view.flan_file.path
        for dep_id in effective_by_path[path].get(view.id, ()):
            dep_row = row_of.get(dep_id)
            if dep_row is None or dep_row == index:
                continue
            dep_view = rows[dep_row]
            dep_depth = depths_by_path[dep_view.flan_file.path].get(dep_id, 0)
            _draw_edge(line_cells, dep_row, dep_depth * COLUMN_WIDTH, index, col)

    # Stubs for edges to incomplete tasks outside the visible rows.
    occupied: dict[int, set[int]] = defaultdict(set)
    for row, cols in line_cells.items():
        occupied[row].update(cols)
    for row, cols in blocks.items():
        occupied[row].update(cols)
    for index, view, depth in task_rows:
        assert view.task is not None
        col = depth * COLUMN_WIDTH
        path = view.flan_file.path
        if any(
            dep_id not in row_of
            for dep_id in effective_by_path[path].get(view.id, ())
        ):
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
        any_tasks = any(v.is_task and v.task is not None for v in rows)
        hint = "All tasks in view are complete" if any_tasks else "No tasks in view"
        lines[0] = Text(hint, style="dim")
    return lines


class GraphPane(Widget):
    """Row-aligned dependency graph beside the tree.

    The pane never scrolls itself: the app pushes the full line list
    (``set_content``) and the tree's top visible row (``set_top``), and
    the pane renders the matching window, so graph line *y* always shows
    the same row as tree line *y*. The cursor's row is highlighted with
    a reverse-video bar across the full pane width, applied at render
    time so terminal resizes need no content rebuild. Clicking a row asks
    the app to select the tree node at the same absolute row.
    """

    class SelectRequest(Message):
        """Ask the app to select the tree node at an absolute row."""

        def __init__(self, row: int) -> None:
            super().__init__()
            self.row = row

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

    def _on_click(self, event: events.Click) -> None:
        """Ask the app to select the tree row under the mouse."""
        event.prevent_default()
        event.stop()
        offset = event.get_content_offset(self)
        if offset is None or not 0 <= offset.y < len(self._window):
            return
        row = self._top + offset.y
        if 0 <= row < len(self._lines):
            self.post_message(self.SelectRequest(row))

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
