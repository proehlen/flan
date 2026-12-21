"""Tests for terminal detection and launching."""

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from flan.terminal import (
    TerminalNotFoundError,
    _build_command,
    _find_terminal,
    detect_terminal,
    open_terminal,
)


# ---------------------------------------------------------------------------
# _build_command
# ---------------------------------------------------------------------------


def test_build_command_flag_style(tmp_path: Path) -> None:
    """Flag-style terminals get the directory passed as a flag argument."""
    cmd = _build_command("/usr/bin/kitty", "kitty", "flag", "--directory", tmp_path)
    assert cmd == ["/usr/bin/kitty", "--directory", str(tmp_path)]


def test_build_command_flag_style_multi_word(tmp_path: Path) -> None:
    """Multi-word flags (e.g. wezterm's 'start --cwd') are split correctly."""
    cmd = _build_command("/usr/bin/wezterm", "wezterm", "flag", "start --cwd", tmp_path)
    assert cmd == ["/usr/bin/wezterm", "start", "--cwd", str(tmp_path)]


def test_build_command_shell_style(tmp_path: Path) -> None:
    """Shell-style terminals wrap the cd command via -e sh -c."""
    with patch.dict(os.environ, {"SHELL": "/bin/bash"}):
        cmd = _build_command("/usr/bin/xterm", "xterm", "shell", "", tmp_path)
    assert cmd[0] == "/usr/bin/xterm"
    assert cmd[1] == "-e"
    assert cmd[2] == "sh"
    assert cmd[3] == "-c"
    assert f"cd {tmp_path}" in cmd[4]
    assert "exec /bin/bash" in cmd[4]


# ---------------------------------------------------------------------------
# _find_terminal / detect_terminal
# ---------------------------------------------------------------------------


def test_find_terminal_prefers_TERMINAL_env(tmp_path: Path) -> None:
    """$TERMINAL takes priority over PATH lookup."""
    with patch.dict(os.environ, {"TERMINAL": "kitty"}):
        with patch("shutil.which", return_value="/usr/bin/kitty"):
            result = _find_terminal()
    assert result is not None
    path, name, style, flag = result
    assert name == "kitty"
    assert style == "flag"
    assert flag == "--directory"


def test_find_terminal_unknown_TERMINAL_defaults_to_shell() -> None:
    """Unknown $TERMINAL values fall back to shell-wrapped style."""
    with patch.dict(os.environ, {"TERMINAL": "my-custom-term"}):
        with patch("shutil.which", return_value="/usr/bin/my-custom-term"):
            result = _find_terminal()
    assert result is not None
    path, name, style, flag = result
    assert name == "my-custom-term"
    assert style == "shell"


def test_find_terminal_falls_back_to_path_lookup() -> None:
    """When $TERMINAL is unset, known terminals on PATH are tried in order."""
    with patch.dict(os.environ, {}, clear=True):
        # Only alacritty is available
        def which(name: str) -> str | None:
            return "/usr/bin/alacritty" if name == "alacritty" else None

        with patch("shutil.which", side_effect=which):
            result = _find_terminal()
    assert result is not None
    _, name, style, flag = result
    assert name == "alacritty"
    assert style == "flag"


def test_find_terminal_returns_none_when_nothing_found() -> None:
    """Returns None when no terminal is available."""
    with patch.dict(os.environ, {}, clear=True):
        with patch("shutil.which", return_value=None):
            result = _find_terminal()
    assert result is None


def test_detect_terminal_returns_name() -> None:
    """detect_terminal returns just the name string."""
    with patch.dict(os.environ, {"TERMINAL": "kitty"}):
        with patch("shutil.which", return_value="/usr/bin/kitty"):
            name = detect_terminal()
    assert name == "kitty"


def test_detect_terminal_returns_none() -> None:
    """detect_terminal returns None when no terminal is found."""
    with patch.dict(os.environ, {}, clear=True):
        with patch("shutil.which", return_value=None):
            name = detect_terminal()
    assert name is None


# ---------------------------------------------------------------------------
# open_terminal
# ---------------------------------------------------------------------------


def test_open_terminal_not_a_directory(tmp_path: Path) -> None:
    """Raises OSError when the path is not a directory."""
    fake_file = tmp_path / "file.txt"
    fake_file.touch()
    with pytest.raises(OSError, match="Not a directory"):
        open_terminal(fake_file)


def test_open_terminal_no_terminal_found(tmp_path: Path) -> None:
    """Raises TerminalNotFoundError when no terminal is available."""
    with patch.dict(os.environ, {}, clear=True):
        with patch("shutil.which", return_value=None):
            with pytest.raises(TerminalNotFoundError):
                open_terminal(tmp_path)


def test_open_terminal_launches_process(tmp_path: Path) -> None:
    """Successfully launches the terminal via subprocess.Popen."""
    with patch.dict(os.environ, {"TERMINAL": "kitty"}):
        with patch("shutil.which", return_value="/usr/bin/kitty"):
            with patch("subprocess.Popen") as mock_popen:
                mock_popen.return_value = MagicMock()
                name = open_terminal(tmp_path)
    assert name == "kitty"
    mock_popen.assert_called_once()
    call_args = mock_popen.call_args
    cmd = call_args[0][0]
    assert cmd[0] == "/usr/bin/kitty"
    assert "--directory" in cmd
    assert str(tmp_path) in cmd


def test_open_terminal_shell_style_launches(tmp_path: Path) -> None:
    """Shell-style terminals (xterm) get the -e sh -c wrapper."""
    with patch.dict(os.environ, {"TERMINAL": "xterm", "SHELL": "/bin/zsh"}):
        with patch("shutil.which", return_value="/usr/bin/xterm"):
            with patch("subprocess.Popen") as mock_popen:
                mock_popen.return_value = MagicMock()
                name = open_terminal(tmp_path)
    assert name == "xterm"
    call_args = mock_popen.call_args
    cmd = call_args[0][0]
    assert cmd[0] == "/usr/bin/xterm"
    assert "-e" in cmd
    assert "sh" in cmd
    assert "-c" in cmd
    # The shell command should contain the cd and exec
    shell_cmd = cmd[-1]
    assert f"cd {tmp_path}" in shell_cmd
    assert "exec /bin/zsh" in shell_cmd
