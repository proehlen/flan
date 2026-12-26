"""Command-line interface for agents and scripts.

Subcommands (bare ``flan`` still launches the TUI):

- ``flan list``      — list tasks in the governing flan file
- ``flan show``      — show one task's full detail
- ``flan implement`` — mark a task implemented, recording a commit hash
- ``flan restart``   — return a task to new (preserves the commit hash)
- ``flan session``   — record or clear an AI session ID on a task
- ``flan import``    — bulk-import tasks from a JSON file

The session ID enables the TUI's "Resume session?" prompt: when the AI
standard action has a ``resume_command`` configured and the selected task
has a session ID recorded, pressing ``v`` offers to resume that session
instead of starting a new one.

All commands discover the governing flan file from the working directory
(the same rule as the TUI) and write through flan's own model/operations
layer, so files remain machine-written only. There is deliberately no
CLI path to the ``complete`` status: that transition is reserved for the
human in the TUI.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from flan.discovery import DiscoveryError, discover
from flan.importer import ImportError, import_tasks, parse_import_file
from flan.model import FlanFile, Node, Task, TaskStatus, ValidationError
from flan.operations import (
    OperationError,
    save_file,
    set_task_session_id,
    set_task_status,
)

SHORT_ID_LENGTH = 8
DESCRIPTION_PREVIEW_WIDTH = 72


class CliError(Exception):
    """Raised for CLI usage errors (unknown/ambiguous IDs, bad state)."""

    pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def resolve_task_id(flan_file: FlanFile, prefix: str) -> Task:
    """Resolve a full or short (prefix) task ID to a task.

    Raises CliError if no task matches or the prefix is ambiguous.
    """
    matches = [t for t in flan_file.tasks.values() if t.id.startswith(prefix)]
    if not matches:
        raise CliError(f"No task matching '{prefix}' in {flan_file.path}")
    if len(matches) > 1:
        ids = ", ".join(t.id[:SHORT_ID_LENGTH] for t in matches)
        raise CliError(f"Ambiguous task ID '{prefix}': {ids}")
    return matches[0]


def subtree_node_ids(flan_file: FlanFile, node_id: str) -> set[str]:
    """Return ``node_id`` plus all descendant node IDs within this file."""
    result = {node_id}
    frontier = [node_id]
    while frontier:
        current = frontier.pop()
        for child in flan_file.children_of(current):
            if child.id not in result:
                result.add(child.id)
                frontier.append(child.id)
    return result


def description_preview(description: str | None) -> str | None:
    """First line of a description, truncated for list output.

    Returns None when there is nothing worth showing. Agents should use
    ``flan show`` (or ``--json``) for the full text.
    """
    if not description:
        return None
    first_line = description.splitlines()[0].strip()
    if not first_line:
        return None
    if len(first_line) > DESCRIPTION_PREVIEW_WIDTH:
        first_line = first_line[: DESCRIPTION_PREVIEW_WIDTH - 1].rstrip() + "…"
    return first_line


def task_to_dict(flan_file: FlanFile, task: Task) -> dict:
    """Serialize a task (plus its node label) for JSON output."""
    node = flan_file.nodes.get(task.node)
    recurrence = None
    if task.recurrence_interval is not None and task.recurrence_unit is not None:
        recurrence = f"{task.recurrence_interval} {task.recurrence_unit.value}"
    return {
        "id": task.id,
        "short_id": task.id[:SHORT_ID_LENGTH],
        "label": task.label,
        "description": task.description,
        "status": task.status.value,
        "commit": task.commit,
        "status_changed_at": (
            task.status_changed_at.isoformat() if task.status_changed_at else None
        ),
        "begin_date": task.begin_date.isoformat() if task.begin_date else None,
        "target_date": task.target_date.isoformat() if task.target_date else None,
        "depends_on": task.depends_on,
        "node_id": task.node,
        "node_label": node.label if node else None,
        "assignee": task.assignee,
        "session_id": task.session_id,
        "deferred": task.is_deferred(),
        "recurrence": recurrence,
        "recurrence_spawned_id": task.recurrence_spawned_id,
    }


def load_governing(start: Path):
    """Discover and load the governing flan file, converting errors."""
    try:
        return discover(start)
    except DiscoveryError as e:
        raise CliError(str(e)) from e
    except ValidationError as e:
        raise CliError(f"Invalid flan file: {e}") from e


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------


def cmd_list(args: argparse.Namespace) -> int:
    result = load_governing(Path(args.dir))
    flan_file = result.flan_file

    if args.all:
        node_ids = set(flan_file.nodes.keys())
    else:
        node_ids = subtree_node_ids(flan_file, result.matched_node.id)

    tasks = [t for t in flan_file.tasks.values() if t.node in node_ids]
    if args.status:
        tasks = [t for t in tasks if t.status.value == args.status]

    # Stable order: by node tree order is complex; sort by label for determinism
    tasks.sort(key=lambda t: (t.node, t.label))

    if args.json:
        print(
            json.dumps(
                {
                    "file": str(flan_file.path),
                    "matched_node": {
                        "id": result.matched_node.id,
                        "label": result.matched_node.label,
                    },
                    "tasks": [task_to_dict(flan_file, t) for t in tasks],
                },
                indent=2,
            )
        )
        return 0

    print(f"Flan file: {flan_file.path}")
    print(f"Focus: {result.matched_node.label} ({result.matched_node.id[:SHORT_ID_LENGTH]})")
    for msg in result.messages:
        print(f"warning: {msg}", file=sys.stderr)
    if not tasks:
        print("No tasks.")
        return 0
    for t in tasks:
        node = flan_file.nodes.get(t.node)
        node_label = node.label if node else "?"
        if t.is_deferred():
            status = " [deferred]"
        elif t.status != TaskStatus.NEW:
            status = f" [{t.status.value}]"
        else:
            status = ""
        commit = f" ({t.commit[:12]})" if t.commit else ""
        assignee = f"[{t.assignee}] " if t.assignee else ""
        print(
            f"{t.id[:SHORT_ID_LENGTH]}  {assignee}{t.label}{status}{commit}"
            f"  @ {node_label}"
        )
        preview = description_preview(t.description)
        if preview is not None:
            print(f"{' ' * (SHORT_ID_LENGTH + 2)}{preview}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    result = load_governing(Path(args.dir))
    flan_file = result.flan_file
    task = resolve_task_id(flan_file, args.task_id)

    if args.json:
        print(json.dumps(task_to_dict(flan_file, task), indent=2))
        return 0

    node = flan_file.nodes.get(task.node)
    status = task.status.value
    if task.is_deferred():
        status += " (deferred)"
    print(f"ID:             {task.id}")
    print(f"Label:          {task.label}")
    print(f"Node:           {node.label if node else '?'} ({task.node[:SHORT_ID_LENGTH]})")
    print(f"Status:         {status}")
    print(f"Assignee:       {task.assignee or '-'}")
    print(f"Session ID:     {task.session_id or '-'}")
    print(f"Status changed: {task.status_changed_at.isoformat() if task.status_changed_at else '-'}")
    print(f"Commit:         {task.commit or '-'}")
    print(f"Begin date:     {task.begin_date or '-'}")
    print(f"Target date:    {task.target_date or '-'}")
    if task.recurrence_interval is not None and task.recurrence_unit is not None:
        recurrence_str = f"every {task.recurrence_interval} {task.recurrence_unit.value}"
        if task.recurrence_spawned_id:
            recurrence_str += f" (spawned: {task.recurrence_spawned_id[:SHORT_ID_LENGTH]})"
        print(f"Recurrence:     {recurrence_str}")
    else:
        print(f"Recurrence:     -")
    print(f"Depends on:     {', '.join(d[:SHORT_ID_LENGTH] for d in task.depends_on) or '-'}")
    print(f"Description:    {task.description or '-'}")
    return 0


def cmd_implement(args: argparse.Namespace) -> int:
    result = load_governing(Path(args.dir))
    flan_file = result.flan_file
    task = resolve_task_id(flan_file, args.task_id)

    try:
        set_task_status(flan_file, task.id, TaskStatus.IMPLEMENTED, commit=args.commit)
        save_file(flan_file)
    except OperationError as e:
        raise CliError(str(e)) from e

    print(f"Marked '{task.label}' ({task.id[:SHORT_ID_LENGTH]}) as implemented (commit {args.commit}).")
    return 0


def cmd_restart(args: argparse.Namespace) -> int:
    result = load_governing(Path(args.dir))
    flan_file = result.flan_file
    task = resolve_task_id(flan_file, args.task_id)

    # Guard: refuse to restart a completed recurring task that has spawned
    # a successor. The CLI cannot show a confirmation dialog, so the human
    # must use the TUI to cycle back (which offers to delete the successor).
    if (
        task.status == TaskStatus.COMPLETE
        and task.recurrence_spawned_id is not None
    ):
        successor = flan_file.tasks.get(task.recurrence_spawned_id)
        s_label = successor.label if successor else "?"
        raise CliError(
            f"Cannot restart '{task.label}' — it has spawned a successor "
            f"'{s_label}' ({task.recurrence_spawned_id[:SHORT_ID_LENGTH]}). "
            f"Use the TUI to cycle back and delete the successor."
        )

    try:
        set_task_status(flan_file, task.id, TaskStatus.NEW)
        save_file(flan_file)
    except OperationError as e:
        raise CliError(str(e)) from e

    print(f"Returned '{task.label}' ({task.id[:SHORT_ID_LENGTH]}) to new.")
    return 0


def cmd_session(args: argparse.Namespace) -> int:
    result = load_governing(Path(args.dir))
    flan_file = result.flan_file
    task = resolve_task_id(flan_file, args.task_id)

    session_id = args.session_id if args.session_id else None
    try:
        set_task_session_id(flan_file, task.id, session_id)
        save_file(flan_file)
    except OperationError as e:
        raise CliError(str(e)) from e

    if session_id:
        print(f"Recorded session '{session_id}' on '{task.label}' ({task.id[:SHORT_ID_LENGTH]}).")
    else:
        print(f"Cleared session ID on '{task.label}' ({task.id[:SHORT_ID_LENGTH]}).")
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    result = load_governing(Path(args.dir))
    flan_file = result.flan_file
    target_node = result.matched_node

    try:
        specs = parse_import_file(Path(args.file))
    except ImportError as e:
        raise CliError(str(e)) from e

    if not specs:
        print("No tasks in import file.")
        return 0

    try:
        import_result = import_tasks(flan_file, target_node.id, specs)
        save_file(flan_file)
    except ImportError as e:
        raise CliError(str(e)) from e
    except OperationError as e:
        raise CliError(str(e)) from e
    except ValidationError as e:
        raise CliError(f"Import failed validation: {e}") from e

    node_label = target_node.label
    print(
        f"Imported {len(import_result.tasks)} task(s) into "
        f"'{node_label}' ({target_node.id[:SHORT_ID_LENGTH]}):"
    )
    for task in import_result.tasks:
        print(f"  {task.id[:SHORT_ID_LENGTH]}  {task.label}")
    for warning in import_result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    return 0


# ---------------------------------------------------------------------------
# Parser and entry point
# ---------------------------------------------------------------------------

CLI_COMMANDS = ("list", "show", "implement", "restart", "session", "import")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flan",
        description="Flan — TUI task management, plus an agent-facing CLI. "
        "Run bare 'flan [DIRECTORY]' to launch the TUI.",
    )
    subparsers = parser.add_subparsers(dest="command")

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--dir",
            default=".",
            help="Directory to discover the governing flan file from "
            "(default: current directory).",
        )
        p.add_argument("--json", action="store_true", help="Machine-readable JSON output.")

    p_list = subparsers.add_parser("list", help="List tasks in the governing flan file.")
    add_common(p_list)
    p_list.add_argument(
        "--all",
        action="store_true",
        help="List tasks in the whole file, not just the current folder's subtree.",
    )
    p_list.add_argument(
        "--status",
        choices=[s.value for s in TaskStatus],
        help="Filter by status.",
    )
    p_list.set_defaults(func=cmd_list)

    p_show = subparsers.add_parser("show", help="Show one task's full detail.")
    add_common(p_show)
    p_show.add_argument("task_id", help="Full or short (prefix) task ID.")
    p_show.set_defaults(func=cmd_show)

    p_impl = subparsers.add_parser(
        "implement", help="Mark a task implemented, recording a commit hash."
    )
    p_impl.add_argument("task_id", help="Full or short (prefix) task ID.")
    p_impl.add_argument("commit", help="Reference commit hash for the work.")
    p_impl.add_argument(
        "--dir",
        default=".",
        help="Directory to discover the governing flan file from.",
    )
    p_impl.set_defaults(func=cmd_implement)

    p_restart = subparsers.add_parser(
        "restart", help="Return a task to new (preserves any recorded commit)."
    )
    p_restart.add_argument("task_id", help="Full or short (prefix) task ID.")
    p_restart.add_argument(
        "--dir",
        default=".",
        help="Directory to discover the governing flan file from.",
    )
    p_restart.set_defaults(func=cmd_restart)

    p_session = subparsers.add_parser(
        "session", help="Record or clear an AI session ID on a task."
    )
    p_session.add_argument("task_id", help="Full or short (prefix) task ID.")
    p_session.add_argument(
        "session_id",
        nargs="?",
        default="",
        help="AI session ID to record; omit to clear.",
    )
    p_session.add_argument(
        "--dir",
        default=".",
        help="Directory to discover the governing flan file from.",
    )
    p_session.set_defaults(func=cmd_session)

    p_import = subparsers.add_parser(
        "import",
        help="Import tasks from a JSON file into the matched node. "
        "See docs/import-format.md for the file format.",
    )
    p_import.add_argument("file", help="Path to the JSON import file.")
    p_import.add_argument(
        "--dir",
        default=".",
        help="Directory to discover the governing flan file from. "
        "Tasks are added to the node matched from this directory.",
    )
    p_import.set_defaults(func=cmd_import)

    return parser


def cli_main(argv: list[str]) -> int:
    """Entry point for CLI subcommands. Returns an exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    try:
        return args.func(args)
    except CliError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
