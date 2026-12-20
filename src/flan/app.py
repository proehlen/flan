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

Key bindings (also shown in the footer):
- a: add task          f: add virtual folder   F: add real folder
- e: edit/rename       d: delete               D: edit dependencies
- s: split (inline → reference)                m: merge back (reference → inline)
- t: attach directory to a virtual folder      c: cycle task status
- y: copy the selected item's full ID to the clipboard
- i: create a first flan file (only offered when no file is found)

Task statuses: new → implemented → complete. Agents move tasks between
new and implemented via the CLI (``flan implement``/``flan restart``,
recording a commit hash); changing status (including to complete) is
reserved for the human here in the TUI — via the ``c`` key to cycle, or
via the status dropdown in the task edit form (``e``).
"""

from __future__ import annotations

import sys
from pathlib import Path

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.screen import ModalScreen
from textual.widgets import Footer, Static, Tree
from textual.widgets._tree import TreeNode

from flan.discovery import DiscoveryError, discover, match_node
from flan.model import (
    FlanFile,
    NodeKind,
    NodeState,
    Source,
    TaskStatus,
    ValidationError,
    load,
)
from flan.modals import (
    ConfirmModal,
    DependencyPickerModal,
    MessageModal,
    TaskFormModal,
    TaskFormResult,
    TextPromptModal,
)
from flan.operations import (
    BoundaryViolationError,
    OperationError,
    add_real_folder,
    add_task,
    add_virtual_folder,
    attach_directory,
    create_file,
    delete_node,
    delete_task,
    merge_back,
    rename_node,
    save_file,
    set_dependencies,
    set_task_status,
    slugify,
    split,
    update_task,
)
from flan.view import (
    BOUNDARY_MARKER,
    COMPLETE_MARKER,
    CONFLICT_MARKER,
    IMPLEMENTED_MARKER,
    MISSING_MARKER,
    ViewNode,
    build_view,
)


class FlanApp(App):
    """Flan TUI — read-write tree editor for flan files."""

    CSS = """
    #tree {
        width: 3fr;
    }
    #detail {
        width: 2fr;
        border-left: solid $primary;
        padding: 1 2;
    }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("a", "add_task", "Add task"),
        Binding("f", "add_virtual", "Add folder"),
        Binding("F", "add_real", "Add real folder"),
        Binding("e", "edit", "Edit"),
        Binding("d", "delete", "Delete"),
        Binding("D", "dependencies", "Deps"),
        Binding("s", "split", "Split"),
        Binding("m", "merge_back", "Merge back"),
        Binding("t", "attach", "Attach dir"),
        Binding("c", "cycle_status", "Status"),
        Binding("y", "copy_id", "Copy ID"),
        Binding("i", "create_file", "Create file", show=False),
    ]

    def __init__(self, start: Path | None = None) -> None:
        super().__init__()
        self.start = start or Path.cwd()
        self.view_root: ViewNode | None = None
        self._flan_path: Path | None = None
        self._no_file = False  # True when no flan file was found at startup
        self._index: dict[str, TreeNode[ViewNode]] = {}

    def compose(self) -> ComposeResult:
        with Horizontal():
            yield Tree("Flan", id="tree")
            yield Static(id="detail")
        yield Footer()

    # ------------------------------------------------------------------
    # Startup
    # ------------------------------------------------------------------

    def on_mount(self) -> None:
        self._bootstrap()

    def _bootstrap(self) -> None:
        """Discover, load, and populate the tree.

        Also called after creating a first flan file, so the app opens
        the new file without a restart.
        """
        tree = self.query_one("#tree", Tree)
        try:
            result = discover(self.start)
        except DiscoveryError as error:
            self._show_no_file_state(error)
            return
        except ValidationError as error:
            tree.root.label = Text("Flan — error", style="bold red")
            self.query_one("#detail", Static).update(Text(str(error)))
            return

        self._no_file = False
        self._flan_path = result.flan_file.path
        self.view_root = build_view(result.flan_file)

        root_view = self.view_root
        tree.root.label = self._label_for(root_view)
        tree.root.data = root_view
        self._index[root_view.id] = tree.root
        self._populate(tree.root, root_view)
        tree.root.expand()

        # Focus the node matched by discovery (M2). Ancestors are expanded
        # now so the node is visible at first render; the cursor move is
        # deferred until line numbers are assigned (after first refresh).
        matched = self._index.get(result.matched_node.id)
        if matched is not None:
            ancestor = matched.parent
            while ancestor is not None:
                ancestor.expand()
                ancestor = ancestor.parent
            self.call_after_refresh(tree.move_cursor, matched)
        self._show_detail(matched.data if matched is not None else root_view)

        for message in result.messages:
            self.notify(message, severity="warning", timeout=10)

    def _show_no_file_state(self, error: DiscoveryError) -> None:
        """No flan file exists yet: explain and offer first-run creation."""
        self._no_file = True
        self.view_root = None
        self._flan_path = None
        self._index.clear()
        tree = self.query_one("#tree", Tree)
        tree.root.label = Text("Flan — no file found", style="bold yellow")
        tree.root.remove_children()
        self.query_one("#detail", Static).update(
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

    # ------------------------------------------------------------------
    # Tree rendering (unchanged from M3)
    # ------------------------------------------------------------------

    def _populate(self, tree_node: TreeNode[ViewNode], view: ViewNode) -> None:
        """Recursively add the view's children to the tree widget."""
        for child in view.children:
            child_node = tree_node.add(self._label_for(child), data=child)
            self._index[child.id] = child_node
            self._populate(child_node, child)

    def _label_for(self, view: ViewNode) -> Text:
        """Build the tree label: boundary marker, label, status, state marker."""
        parts: list[tuple[str, str]] = []
        if view.boundary:
            parts.append((f"{BOUNDARY_MARKER} ", "cyan"))
        label_style = "" if view.is_task else "bold"
        task = view.task if view.is_task else None
        if task is not None and task.status == TaskStatus.COMPLETE:
            label_style = "dim strike"
        parts.append((view.label, label_style))
        if task is not None:
            if task.status == TaskStatus.IMPLEMENTED:
                commit = f" {task.commit[:7]}" if task.commit else ""
                parts.append((f" {IMPLEMENTED_MARKER}{commit}", "green"))
            elif task.status == TaskStatus.COMPLETE:
                parts.append((f" {COMPLETE_MARKER}", "green"))
        if view.state == NodeState.CONFLICT:
            parts.append((f" {CONFLICT_MARKER}", "yellow"))
        elif view.state == NodeState.MISSING:
            parts.append((f" {MISSING_MARKER}", "red"))
        return Text.assemble(*parts)

    def _show_detail(self, view: ViewNode | None) -> None:
        detail = self.query_one("#detail", Static)
        if view is None:
            detail.update(Text("No selection"))
            return
        if view.is_task and view.task is not None:
            detail.update(self._task_detail(view))
        else:
            detail.update(self._node_detail(view))

    def _task_detail(self, view: ViewNode) -> Text:
        """Detail panel for a task: description, target date, deps, short ID."""
        task = view.task
        assert task is not None
        text = Text.assemble((task.label, "bold"), f"\nID: {view.short_id}")
        text.append(f"\nStatus: {task.status.value}")
        if task.commit:
            text.append(f"\nCommit: {task.commit}")
        if task.description:
            text.append(f"\n\n{task.description}")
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
        return text

    def on_tree_node_highlighted(self, event: Tree.NodeHighlighted[ViewNode]) -> None:
        if event.node.data is not None:
            self._show_detail(event.node.data)

    def on_tree_node_selected(self, event: Tree.NodeSelected[ViewNode]) -> None:
        if event.node.data is not None:
            self._show_detail(event.node.data)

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
        try:
            flan_file = load(self._flan_path)
            view_root = build_view(flan_file)
        except (ValidationError, OSError) as error:
            self._show_error("Reload failed", str(error))
            return

        self.view_root = view_root
        tree = self.query_one("#tree", Tree)
        tree.root.remove_children()
        self._index.clear()
        tree.root.label = self._label_for(view_root)
        tree.root.data = view_root
        self._index[view_root.id] = tree.root
        self._populate(tree.root, view_root)
        tree.root.expand()

        focus = self._index.get(focus_id) if focus_id is not None else None
        if focus is None:
            matched = match_node(flan_file, self.start)
            focus = self._index.get(matched.id) or tree.root
        ancestor = focus.parent
        while ancestor is not None:
            ancestor.expand()
            ancestor = ancestor.parent
        self.call_after_refresh(tree.move_cursor, focus)
        self._show_detail(focus.data)

    # ------------------------------------------------------------------
    # Helpers for editing actions
    # ------------------------------------------------------------------

    def _editing_allowed(self) -> bool:
        """Guard: no editing while a modal is open or no file is loaded."""
        if isinstance(self.screen, ModalScreen):
            return False
        return self.view_root is not None

    def _selected(self) -> ViewNode | None:
        tree = self.query_one("#tree", Tree)
        node = tree.cursor_node
        return node.data if node is not None else None

    def _selected_folder(self) -> ViewNode | None:
        """The selected folder, or the parent folder of a selected task."""
        view = self._selected()
        if view is None:
            return None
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
            TaskFormModal(f"Add task to '{folder.label}'"),
            lambda result: self._on_task_form(result, flan_file, node_id),
        )

    def _on_task_form(
        self,
        result: TaskFormResult | None,
        flan_file: FlanFile,
        node_id: str,
        task_id: str | None = None,
    ) -> None:
        if result is None:
            return
        try:
            if task_id is None:
                task = add_task(
                    flan_file,
                    node_id,
                    result.label,
                    description=result.description,
                    target_date=result.target_date,
                )
                if result.status != TaskStatus.NEW:
                    task = set_task_status(flan_file, task.id, result.status)
                verb = "Added"
            else:
                task = update_task(
                    flan_file,
                    task_id,
                    label=result.label,
                    description=result.description,
                    target_date=result.target_date,
                )
                if result.status != task.status:
                    task = set_task_status(flan_file, task_id, result.status)
                verb = "Updated"
        except (OperationError, ValidationError) as error:
            self._show_error("Save failed", str(error))
            return
        save_file(flan_file)
        self._notify_saved(flan_file, f"{verb} task '{task.label}' ({task.id[:8]})")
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
        try:
            node = add_virtual_folder(flan_file, node_id, label)
        except (OperationError, ValidationError) as error:
            self._show_error("Add failed", str(error))
            return
        save_file(flan_file)
        self._notify_saved(
            flan_file, f"Added folder '{node.label}' ({node.id[:8]})"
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
        self.push_screen(
            TextPromptModal(f"Add real folder under '{folder.label}'", "Label"),
            lambda label: self._on_real_label(label, flan_file, node_id, folder),
        )

    def _on_real_label(
        self,
        label: str | None,
        flan_file: FlanFile,
        node_id: str,
        folder: ViewNode,
    ) -> None:
        if label is None:
            return
        # Default suggestion: ./<slugified-label> (design.md placement rules).
        self.push_screen(
            TextPromptModal(
                f"Directory for '{label}'",
                f"Relative to {flan_file.path.parent} "
                f"(adopts the flan file there if one exists)",
                initial=slugify(label),
            ),
            lambda raw: self._on_real_dir(raw, flan_file, node_id, label),
        )

    def _on_real_dir(
        self,
        raw: str | None,
        flan_file: FlanFile,
        node_id: str,
        label: str,
    ) -> None:
        if raw is None:
            return
        dir_path = self._resolve_dir(flan_file, raw)
        try:
            node = add_real_folder(flan_file, node_id, label, dir_path)
        except (OperationError, ValidationError) as error:
            self._show_error("Add failed", str(error))
            return
        save_file(flan_file)
        kind = "reference (adopted)" if node.kind == NodeKind.REFERENCE else "inline"
        self._notify_saved(
            flan_file, f"Added real folder '{node.label}' ({node.id[:8]}, {kind})"
        )
        self._reload(focus_id=node.id)

    # ------------------------------------------------------------------
    # Actions: edit / delete
    # ------------------------------------------------------------------

    def action_edit(self) -> None:
        if not self._editing_allowed():
            return
        view = self._selected()
        if view is None:
            return
        if view.is_task:
            task = view.task
            assert task is not None
            self.push_screen(
                TaskFormModal(
                    f"Edit task '{task.label}' ({task.id[:8]})",
                    label=task.label,
                    description=task.description or "",
                    target_date=(
                        task.target_date.isoformat() if task.target_date else ""
                    ),
                    status=task.status,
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
        try:
            node = rename_node(flan_file, node_id, label)
        except (OperationError, ValidationError) as error:
            self._show_error("Rename failed", str(error))
            return
        save_file(flan_file)
        self._notify_saved(
            flan_file, f"Renamed to '{node.label}' ({node.id[:8]})"
        )
        self._reload(focus_id=node.id)

    def action_delete(self) -> None:
        if not self._editing_allowed():
            return
        view = self._selected()
        if view is None:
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
        self.push_screen(
            ConfirmModal(f"Delete {kind}", message, confirm_label="Delete"),
            lambda confirmed: self._on_delete_confirmed(confirmed, view),
        )

    def _on_delete_confirmed(self, confirmed: bool, view: ViewNode) -> None:
        if not confirmed:
            return
        if view.is_task:
            flan_file = view.flan_file
            try:
                delete_task(flan_file, view.id)
            except (OperationError, ValidationError) as error:
                self._show_error("Delete failed", str(error))
                return
            save_file(flan_file)
            self._notify_saved(
                flan_file, f"Deleted task '{view.label}' ({view.short_id})"
            )
            self._reload()
            return

        owner = view.owner_file
        try:
            delete_node(owner, view.id)
        except (OperationError, ValidationError) as error:
            self._show_error("Delete failed", str(error))
            return
        save_file(owner)
        if view.boundary:
            self.notify(
                f"Removed reference '{view.label}' ({view.short_id}); child "
                f"file left at {view.flan_file.path} (now standalone)",
                severity="warning",
                timeout=10,
            )
        else:
            self._notify_saved(
                owner, f"Deleted folder '{view.label}' ({view.short_id})"
            )
        self._reload()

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
        try:
            task = set_dependencies(flan_file, task_id, result)
        except (OperationError, ValidationError) as error:
            self._show_error("Dependencies refused", str(error))
            return
        save_file(flan_file)
        self._notify_saved(
            flan_file,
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
        try:
            split(view.flan_file, node.id)
        except BoundaryViolationError as error:
            self._show_error("Split refused", str(error))
            return
        except (OperationError, ValidationError) as error:
            self._show_error("Split failed", str(error))
            return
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
        try:
            merge_back(owner, node.id)
        except BoundaryViolationError as error:
            self._show_error("Merge back refused", str(error))
            return
        except (OperationError, ValidationError) as error:
            self._show_error("Merge back failed", str(error))
            return
        self._notify_saved(
            owner, f"Merged '{view.label}' ({view.short_id}) back inline"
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
            TextPromptModal(
                f"Attach directory to '{view.label}'",
                f"Relative to {flan_file.path.parent} (created if missing)",
                initial=slugify(view.label),
            ),
            lambda raw: self._on_attach_dir(raw, flan_file, node.id),
        )

    def _on_attach_dir(
        self, raw: str | None, flan_file: FlanFile, node_id: str
    ) -> None:
        if raw is None:
            return
        dir_path = self._resolve_dir(flan_file, raw)
        try:
            node = attach_directory(flan_file, node_id, dir_path)
        except (OperationError, ValidationError) as error:
            self._show_error("Attach failed", str(error))
            return
        save_file(flan_file)
        self._notify_saved(
            flan_file,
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
        if view is None or not view.is_task or view.task is None:
            self.notify("Select a task to change its status", severity="error")
            return
        order = [TaskStatus.NEW, TaskStatus.IMPLEMENTED, TaskStatus.COMPLETE]
        current = view.task.status
        nxt = order[(order.index(current) + 1) % len(order)]
        flan_file = view.flan_file
        try:
            task = set_task_status(flan_file, view.task.id, nxt)
        except (OperationError, ValidationError) as error:
            self._show_error("Status change failed", str(error))
            return
        save_file(flan_file)
        self._notify_saved(flan_file, f"'{task.label}' ({task.id[:8]}) → {nxt.value}")
        self._reload(focus_id=task.id)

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
        self.copy_to_clipboard(view.id)
        self.notify(f"Copied ID {view.short_id} — full ID on clipboard")

    # ------------------------------------------------------------------
    # Quit
    # ------------------------------------------------------------------

    def action_quit(self) -> None:
        # Ignore while a modal is open (e.g. "q" typed with a button focused).
        if isinstance(self.screen, ModalScreen):
            return
        self.exit()


def main() -> None:
    """Run the Flan application.

    Usage: ``flan [DIRECTORY]`` — opens the nearest flan file at or above
    DIRECTORY (default: the current working directory).

    Agent/script subcommands (``flan list``, ``flan show``,
    ``flan implement``, ``flan restart``) are routed to the CLI; see
    ``flan --help``.
    """
    args = sys.argv[1:]
    if args and args[0] in ("list", "show", "implement", "restart"):
        from flan.cli import cli_main

        sys.exit(cli_main(args))
    if args and args[0] in ("-h", "--help"):
        from flan.cli import build_parser

        build_parser().print_help()
        sys.exit(0)
    start = Path(args[0]) if args else Path.cwd()
    FlanApp(start).run()
