"""User-level config — ``~/.config/flan/config.json`` (XDG-aware).

Config location: ``$XDG_CONFIG_HOME/flan/config.json`` (default
``~/.config/flan/config.json``). ``FLAN_CONFIG`` overrides the file
path and ``FLAN_CONFIG_DIR`` the directory (primarily for tests).

Everything in this file is arbitrary shell execution, so the config is
deliberately *user-level* only — never read from flan.toml or other
project files, which are shared and merged.

Known keys:

- ``status_command`` (str) — per-folder status line command; see
  ``folderstatus.py``.
- ``actions`` (dict) — commands for standard keybindings; see
  ``ActionConfig`` and ``STANDARD_ACTIONS``. The ``ai`` action accepts an
  optional ``resume_command`` for resuming a recorded AI session and an
  optional ``generate_session_id`` flag to have flan generate and record
  a session ID before starting a new one.
- ``commands`` (list) — additional user-defined keybindings; see ``Command``.
- ``user`` (str) — override for the logged-in user name. Defaults to the
  Linux user (``getpass.getuser()``). Used for task authorship and as an
  implicit assignee.

Command templates support ``{id}``, ``{short_id}``, ``{path}``, ``{label}``
and ``{session_id}`` placeholders (shell-quoted, single-pass expansion).
"""

from __future__ import annotations

import getpass
import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path


def config_dir() -> Path:
    """Return the user-level config directory for flan."""
    override = os.environ.get("FLAN_CONFIG_DIR")
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / "flan"
    return Path.home() / ".config" / "flan"


def config_file() -> Path:
    """Return the user-level config file path for flan."""
    override = os.environ.get("FLAN_CONFIG")
    if override:
        return Path(override)
    return config_dir() / "config.json"


def load_config() -> dict:
    """Load the user-level config. Missing/invalid files yield {}."""
    try:
        with open(config_file(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def save_config(cfg: dict) -> None:
    """Write the user-level config, creating the directory if needed."""
    path = config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
        fh.write("\n")


def get_user() -> str:
    """Return the logged-in user name.

    Reads the ``user`` key from the user-level config; falls back to
    ``getpass.getuser()`` (the Linux user) when unset or invalid. Works
    out of the box with no configuration.
    """
    raw = load_config().get("user")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    try:
        return getpass.getuser()
    except Exception:
        return os.environ.get("USER", "unknown")


@dataclass(frozen=True)
class ActionSpec:
    """A standard keybinding whose command comes from user config."""

    name: str
    key: str
    label: str
    action: str


STANDARD_ACTIONS = (
    ActionSpec("git", "g", "Git", "git"),
    ActionSpec("ai", "v", "AI CLI", "ai"),
    ActionSpec("explorer", "E", "File explorer", "explorer"),
)
_ACTION_NAMES = frozenset(spec.name for spec in STANDARD_ACTIONS)


@dataclass
class Command:
    """A user-defined keybinding that runs a shell command.

    ``key`` is a Textual key name (e.g. ``"v"``, ``"ctrl+x"``). ``command``
    is a shell command template in which ``{id}``, ``{short_id}``, ``{path}``,
    ``{label}`` and ``{session_id}`` expand (shell-quoted) against the
    selected item at keypress time — see ``expand_command``. ``terminal``
    selects whether
    the command runs inside a newly opened terminal in ``{path}`` (True)
    or directly as a detached process with cwd=``{path}`` (False).
    ``close_on_exit`` (only meaningful when ``terminal`` is True) selects
    whether the terminal window closes as soon as the command finishes
    (True) or stays open on an interactive shell afterwards (False, the
    default). ``description`` is shown in the help dialog.
    """

    key: str
    command: str
    terminal: bool = True
    description: str = ""
    close_on_exit: bool = False


@dataclass
class ActionConfig:
    """Command configuration for one named standard action.

    Standard actions have fixed keys and labels (see ``STANDARD_ACTIONS``),
    so their config needs no ``key`` or ``description``. Command templates
    support the same placeholders and execution options as ``Command``.

    ``resume_command`` (AI action only) is an optional second command
    template used to resume an existing AI session instead of starting a
    new one. When both a ``session_id`` is recorded on the selected task
    and ``resume_command`` is configured, pressing the action's key shows
    a three-way dialog: Resume runs ``resume_command``, New session runs
    ``command``, Cancel backs out without running anything.

    ``generate_session_id`` (AI action only) defaults to False. When True,
    running the normal ``command`` first generates a fresh UUID and
    records it as the selected task's ``session_id`` (overwriting any
    previous one), so ``{session_id}`` expands to the new ID — e.g. a
    command template like ``vibe --session-id {session_id} ...`` starts
    the AI session under an ID flan already knows, making the resume
    dialog work without manual bookkeeping. A fresh ID is generated even
    when one is already recorded, because reusing an ID whose session the
    AI CLI already saved makes it refuse to start. Non-task selections
    refuse to run with a warning, since there is no field to record the
    ID in and ``{session_id}`` would expand empty.
    """

    command: str
    terminal: bool = True
    close_on_exit: bool = False
    resume_command: str | None = None
    generate_session_id: bool = False


ACTIONS_KEY = "actions"
COMMANDS_KEY = "commands"


def _parse_options(entry: dict) -> tuple[bool, bool]:
    """Return terminal and close-on-exit options with safe defaults."""
    terminal = entry.get("terminal", True)
    if not isinstance(terminal, bool):
        terminal = True
    close_on_exit = entry.get("close_on_exit", False)
    if not isinstance(close_on_exit, bool):
        close_on_exit = False
    return terminal, close_on_exit


def get_commands() -> list[Command]:
    """Parse the ``commands`` config key. Invalid entries are skipped."""
    raw = load_config().get(COMMANDS_KEY, [])
    if not isinstance(raw, list):
        return []
    commands: list[Command] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        key = entry.get("key")
        command = entry.get("command")
        if not isinstance(key, str) or not key.strip():
            continue
        if not isinstance(command, str) or not command.strip():
            continue
        terminal, close_on_exit = _parse_options(entry)
        description = entry.get("description", "")
        if not isinstance(description, str):
            description = ""
        commands.append(
            Command(
                key=key.strip(),
                command=command.strip(),
                terminal=terminal,
                description=description.strip(),
                close_on_exit=close_on_exit,
            )
        )
    return commands


def set_commands(commands: list[Command]) -> None:
    """Persist the ``commands`` config key (the key is removed when empty)."""
    cfg = load_config()
    if commands:
        cfg[COMMANDS_KEY] = [
            {
                "key": command.key,
                "command": command.command,
                "terminal": command.terminal,
                "description": command.description,
                "close_on_exit": command.close_on_exit,
            }
            for command in commands
        ]
    else:
        cfg.pop(COMMANDS_KEY, None)
    save_config(cfg)


def get_actions() -> dict[str, ActionConfig]:
    """Parse named standard-action commands; invalid entries are skipped."""
    raw = load_config().get(ACTIONS_KEY, {})
    if not isinstance(raw, dict):
        return {}
    actions: dict[str, ActionConfig] = {}
    for name, entry in raw.items():
        if name not in _ACTION_NAMES:
            continue
        if not isinstance(entry, dict):
            continue
        command = entry.get("command")
        if not isinstance(command, str) or not command.strip():
            continue
        terminal, close_on_exit = _parse_options(entry)
        resume_command = entry.get("resume_command")
        if not isinstance(resume_command, str) or not resume_command.strip():
            resume_command = None
        else:
            resume_command = resume_command.strip()
        generate_session_id = entry.get("generate_session_id", False)
        if not isinstance(generate_session_id, bool):
            generate_session_id = False
        actions[name] = ActionConfig(
            command=command.strip(),
            terminal=terminal,
            close_on_exit=close_on_exit,
            resume_command=resume_command,
            generate_session_id=generate_session_id,
        )
    return actions


def set_actions(actions: dict[str, ActionConfig]) -> None:
    """Persist known actions, removing the config key when none remain."""
    cfg = load_config()
    serialized: dict[str, dict] = {}
    for name, action in actions.items():
        if name not in _ACTION_NAMES:
            continue
        entry: dict = {
            "command": action.command,
            "terminal": action.terminal,
            "close_on_exit": action.close_on_exit,
        }
        if action.resume_command is not None:
            entry["resume_command"] = action.resume_command
        if action.generate_session_id:
            entry["generate_session_id"] = True
        serialized[name] = entry
    if serialized:
        cfg[ACTIONS_KEY] = serialized
    else:
        cfg.pop(ACTIONS_KEY, None)
    save_config(cfg)


_PLACEHOLDER_PATTERN = re.compile(r"\{(id|short_id|path|label|session_id)\}")


def expand_command(
    template: str,
    *,
    item_id: str,
    short_id: str,
    path: str,
    label: str,
    session_id: str | None = None,
) -> str:
    """Expand ``{id}``/``{short_id}``/``{path}``/``{label}``/``{session_id}``.

    Each value is shell-quoted, so templates must not add their own
    quotes around placeholders. Unknown placeholders are left untouched.
    Expansion is a single pass: a label that itself contains ``{id}``
    is inserted verbatim, never re-expanded. ``{session_id}`` expands to
    an empty string when no session ID is recorded on the selected task.
    """
    values = {
        "id": item_id,
        "short_id": short_id,
        "path": path,
        "label": label,
        "session_id": session_id or "",
    }
    return _PLACEHOLDER_PATTERN.sub(
        lambda match: shlex.quote(values[match.group(1)]), template
    )
