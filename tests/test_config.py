"""Tests for the user-level config module (commands + placeholder expansion)."""

import json
import shlex
from pathlib import Path

import pytest

from flan.config import (
    ActionConfig,
    Command,
    expand_command,
    get_actions,
    get_commands,
    set_actions,
    set_commands,
)


# ---------------------------------------------------------------------------
# Standard actions
# ---------------------------------------------------------------------------


def test_get_actions_missing_key(isolated_flan_config: Path) -> None:
    assert get_actions() == {}


def test_get_actions_parses_entries(isolated_flan_config: Path) -> None:
    isolated_flan_config.write_text(
        json.dumps(
            {
                "actions": {
                    "git": {"command": " mygit "},
                    "ai": {
                        "command": "vibe '/flan please pick up {id}'",
                        "terminal": True,
                        "close_on_exit": True,
                    },
                    "explorer": {"command": "yazi", "terminal": False},
                }
            }
        ),
        encoding="utf-8",
    )
    assert get_actions() == {
        "git": ActionConfig(command="mygit"),
        "ai": ActionConfig(
            command="vibe '/flan please pick up {id}'",
            terminal=True,
            close_on_exit=True,
        ),
        "explorer": ActionConfig(command="yazi", terminal=False),
    }


def test_get_actions_skips_invalid_entries(isolated_flan_config: Path) -> None:
    isolated_flan_config.write_text(
        json.dumps(
            {
                "actions": {
                    "": {"command": "empty name"},
                    "git": "not-a-dict",
                    "ai": {"command": ""},
                    "explorer": {"command": 42},
                }
            }
        ),
        encoding="utf-8",
    )
    assert get_actions() == {}


def test_get_actions_defaults_invalid_option_types(
    isolated_flan_config: Path,
) -> None:
    isolated_flan_config.write_text(
        json.dumps(
            {
                "actions": {
                    "git": {
                        "command": " mygit ",
                        "terminal": "yes",
                        "close_on_exit": "yes",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    assert get_actions() == {"git": ActionConfig(command="mygit")}


def test_get_actions_skips_unknown_names(isolated_flan_config: Path) -> None:
    isolated_flan_config.write_text(
        json.dumps(
            {
                "actions": {
                    "Git": {"command": "case mismatch"},
                    " git ": {"command": "whitespace mismatch"},
                    "future": {"command": "unknown"},
                    "ai": {"command": "vibe {id}"},
                }
            }
        ),
        encoding="utf-8",
    )
    assert get_actions() == {"ai": ActionConfig(command="vibe {id}")}


def test_get_actions_non_dict_value(isolated_flan_config: Path) -> None:
    isolated_flan_config.write_text(
        json.dumps({"actions": ["not-a-dict"]}), encoding="utf-8"
    )
    assert get_actions() == {}


def test_set_actions_round_trip_preserves_other_keys(
    isolated_flan_config: Path,
) -> None:
    set_commands([Command(key="x", command="echo custom")])
    actions = {
        "git": ActionConfig(command="mygit", close_on_exit=True),
        "ai": ActionConfig(command="vibe {id}", terminal=False),
    }
    set_actions(actions)

    assert get_actions() == actions
    assert get_commands() == [Command(key="x", command="echo custom")]
    saved = json.loads(isolated_flan_config.read_text())
    assert saved["actions"]["git"] == {
        "command": "mygit",
        "terminal": True,
        "close_on_exit": True,
    }
    assert "status_command" in saved
    assert "commands" in saved


def test_set_actions_empty_removes_key(isolated_flan_config: Path) -> None:
    set_actions({"git": ActionConfig(command="mygit")})
    set_actions({})
    saved = json.loads(isolated_flan_config.read_text())
    assert "actions" not in saved
    assert get_actions() == {}


def test_set_actions_removes_unknown_names(isolated_flan_config: Path) -> None:
    set_actions({"git": ActionConfig(command="mygit")})
    set_actions(
        {
            "Git": ActionConfig(command="case mismatch"),
            "future": ActionConfig(command="unknown"),
        }
    )
    saved = json.loads(isolated_flan_config.read_text())
    assert "actions" not in saved
    assert get_actions() == {}


# ---------------------------------------------------------------------------
# get_commands
# ---------------------------------------------------------------------------


def test_get_commands_missing_key(isolated_flan_config: Path) -> None:
    """No ``commands`` key in the config yields an empty list."""
    assert get_commands() == []


def test_get_commands_parses_entries(isolated_flan_config: Path) -> None:
    """Valid entries parse; terminal/description/close_on_exit default when absent."""
    isolated_flan_config.write_text(
        json.dumps(
            {
                "status_command": "",
                "commands": [
                    {"key": "v", "command": "vibe pick up {id}"},
                    {
                        "key": "ctrl+x",
                        "command": "echo {path}",
                        "terminal": False,
                        "description": "Echo path",
                    },
                    {
                        "key": "b",
                        "command": "vibe {id}",
                        "terminal": True,
                        "close_on_exit": True,
                        "description": "Vibe and close",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    commands = get_commands()
    assert commands == [
        Command(key="v", command="vibe pick up {id}", terminal=True, description=""),
        Command(
            key="ctrl+x",
            command="echo {path}",
            terminal=False,
            description="Echo path",
        ),
        Command(
            key="b",
            command="vibe {id}",
            terminal=True,
            description="Vibe and close",
            close_on_exit=True,
        ),
    ]


def test_get_commands_skips_invalid_entries(isolated_flan_config: Path) -> None:
    """Malformed entries are skipped rather than crashing startup."""
    isolated_flan_config.write_text(
        json.dumps(
            {
                "commands": [
                    "not-a-dict",
                    {"command": "no key"},
                    {"key": "", "command": "empty key"},
                    {"key": "  ", "command": "whitespace key"},
                    {"key": "v"},
                    {"key": "v", "command": ""},
                    {"key": "v", "command": 42},
                    {"key": "v", "command": "ok", "terminal": "yes"},
                    {"key": "v", "command": "ok", "description": 42},
                    {"key": "v", "command": "ok", "close_on_exit": "yes"},
                    {"key": " w ", "command": " spaced ", "terminal": False},
                ]
            }
        ),
        encoding="utf-8",
    )
    commands = get_commands()
    # Only the last three entries are usable; non-bool terminal,
    # non-str description, and non-bool close_on_exit fall back to
    # defaults; values are stripped.
    assert commands == [
        Command(key="v", command="ok", terminal=True, description=""),
        Command(key="v", command="ok", terminal=True, description=""),
        Command(key="v", command="ok", terminal=True, description=""),
        Command(key="w", command="spaced", terminal=False, description=""),
    ]


def test_get_commands_non_list_value(isolated_flan_config: Path) -> None:
    """A non-list ``commands`` value yields an empty list."""
    isolated_flan_config.write_text(
        json.dumps({"commands": {"key": "v"}}), encoding="utf-8"
    )
    assert get_commands() == []


# ---------------------------------------------------------------------------
# set_commands
# ---------------------------------------------------------------------------


def test_set_commands_round_trip(isolated_flan_config: Path) -> None:
    """set_commands persists what get_commands reads back."""
    commands = [
        Command(key="v", command="vibe pick up {id}", terminal=True, description="Vibe"),
        Command(key="x", command="echo {path}", terminal=False),
        Command(
            key="b",
            command="vibe {id}",
            terminal=True,
            description="Vibe and close",
            close_on_exit=True,
        ),
    ]
    set_commands(commands)
    assert get_commands() == commands

    saved = json.loads(isolated_flan_config.read_text())
    assert saved["commands"][0] == {
        "key": "v",
        "command": "vibe pick up {id}",
        "terminal": True,
        "description": "Vibe",
        "close_on_exit": False,
    }
    assert saved["commands"][2] == {
        "key": "b",
        "command": "vibe {id}",
        "terminal": True,
        "description": "Vibe and close",
        "close_on_exit": True,
    }
    # Other config keys are preserved.
    assert "status_command" in saved


def test_set_commands_empty_removes_key(isolated_flan_config: Path) -> None:
    """Persisting an empty list removes the ``commands`` key."""
    set_commands([Command(key="v", command="echo hi")])
    set_commands([])
    saved = json.loads(isolated_flan_config.read_text())
    assert "commands" not in saved
    assert get_commands() == []


# ---------------------------------------------------------------------------
# expand_command
# ---------------------------------------------------------------------------


def test_expand_command_basic() -> None:
    """Placeholders expand to shell-quoted values."""
    result = expand_command(
        "vibe '/flan please pick up {id}'",
        item_id="e6410d6e-71bf-45ba-b1a5-fb8be981fe40",
        short_id="e6410d6e",
        path="/home/peter/flan",
        label="My task",
    )
    assert result == "vibe '/flan please pick up e6410d6e-71bf-45ba-b1a5-fb8be981fe40'"


def test_expand_command_quotes_values_with_spaces() -> None:
    """Values needing quotes get them; templates must not add their own."""
    label = "it's a task"
    result = expand_command(
        "cd {path} && echo {label} {short_id}",
        item_id="abcdef00-0000-0000-0000-000000000000",
        short_id="abcdef00",
        path="/home/peter/my dir",
        label=label,
    )
    expected = (
        f"cd {shlex.quote('/home/peter/my dir')} && "
        f"echo {shlex.quote(label)} abcdef00"
    )
    assert result == expected


def test_expand_command_single_pass() -> None:
    """A label containing a placeholder is inserted verbatim, not re-expanded."""
    result = expand_command(
        "echo {label}",
        item_id="REAL-ID",
        short_id="REAL-ID",
        path="/tmp",
        label="{id}",
    )
    assert result == f"echo {shlex.quote('{id}')}"
    assert "REAL-ID" not in result


def test_expand_command_unknown_placeholder_untouched() -> None:
    """Unknown placeholders are left as-is."""
    result = expand_command(
        "echo {foo} {id}",
        item_id="abc",
        short_id="abc",
        path="/tmp",
        label="x",
    )
    assert result == "echo {foo} abc"
