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
  ``ActionConfig`` and ``STANDARD_ACTIONS``.
- ``commands`` (list) — additional user-defined keybindings; see ``Command``.
"""

from __future__ import annotations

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
    is a shell command template in which ``{id}``, ``{short_id}``, ``{path}``
    and ``{label}`` expand (shell-quoted) against the selected item at
    keypress time — see ``expand_command``. ``terminal`` selects whether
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
    """

    command: str
    terminal: bool = True
    close_on_exit: bool = False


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
        actions[name] = ActionConfig(
            command=command.strip(),
            terminal=terminal,
            close_on_exit=close_on_exit,
        )
    return actions


def set_actions(actions: dict[str, ActionConfig]) -> None:
    """Persist known actions, removing the config key when none remain."""
    cfg = load_config()
    serialized = {
        name: {
            "command": action.command,
            "terminal": action.terminal,
            "close_on_exit": action.close_on_exit,
        }
        for name, action in actions.items()
        if name in _ACTION_NAMES
    }
    if serialized:
        cfg[ACTIONS_KEY] = serialized
    else:
        cfg.pop(ACTIONS_KEY, None)
    save_config(cfg)


_PLACEHOLDER_PATTERN = re.compile(r"\{(id|short_id|path|label)\}")


def expand_command(
    template: str, *, item_id: str, short_id: str, path: str, label: str
) -> str:
    """Expand ``{id}``/``{short_id}``/``{path}``/``{label}`` in one pass.

    Each value is shell-quoted, so templates must not add their own
    quotes around placeholders. Unknown placeholders are left untouched.
    Expansion is a single pass: a label that itself contains ``{id}``
    is inserted verbatim, never re-expanded.
    """
    values = {"id": item_id, "short_id": short_id, "path": path, "label": label}
    return _PLACEHOLDER_PATTERN.sub(
        lambda match: shlex.quote(values[match.group(1)]), template
    )
