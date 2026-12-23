"""Tests for terminal detection and launching."""

import os
import shlex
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


# ---------------------------------------------------------------------------
# _build_command with a command (custom keybinding execution)
# ---------------------------------------------------------------------------


def test_build_command_with_command_args_style(tmp_path: Path) -> None:
    """kitty/foot take the command as trailing argv after the dir flag."""
    with patch.dict(os.environ, {"SHELL": "/bin/bash"}):
        cmd = _build_command(
            "/usr/bin/kitty", "kitty", "flag", "--directory", tmp_path, "vibe run"
        )
    assert cmd == [
        "/usr/bin/kitty",
        "--directory",
        str(tmp_path),
        "sh",
        "-c",
        "vibe run; exec /bin/bash",
    ]


def test_build_command_with_command_e_style(tmp_path: Path) -> None:
    """alacritty/konsole/ghostty take -e sh -c <script>."""
    with patch.dict(os.environ, {"SHELL": "/bin/bash"}):
        cmd = _build_command(
            "/usr/bin/alacritty",
            "alacritty",
            "flag",
            "--working-directory",
            tmp_path,
            "vibe run",
        )
    assert cmd == [
        "/usr/bin/alacritty",
        "--working-directory",
        str(tmp_path),
        "-e",
        "sh",
        "-c",
        "vibe run; exec /bin/bash",
    ]


def test_build_command_with_command_dashdash_style(tmp_path: Path) -> None:
    """wezterm/gnome-terminal separate the command with --."""
    with patch.dict(os.environ, {"SHELL": "/bin/bash"}):
        cmd = _build_command(
            "/usr/bin/wezterm",
            "wezterm",
            "flag",
            "start --cwd",
            tmp_path,
            "vibe run",
        )
    assert cmd == [
        "/usr/bin/wezterm",
        "start",
        "--cwd",
        str(tmp_path),
        "--",
        "sh",
        "-c",
        "vibe run; exec /bin/bash",
    ]


def test_build_command_with_command_estring_style(tmp_path: Path) -> None:
    """VTE string-style terminals get -e with one quoted command string."""
    with patch.dict(os.environ, {"SHELL": "/bin/bash"}):
        cmd = _build_command(
            "/usr/bin/xfce4-terminal",
            "xfce4-terminal",
            "flag",
            "--working-directory",
            tmp_path,
            "vibe '/flan pick up {id}'",
        )
    assert cmd[:3] == [
        "/usr/bin/xfce4-terminal",
        "--working-directory",
        str(tmp_path),
    ]
    assert cmd[3] == "-e"
    # The single string must round-trip through GLib shell parsing.
    assert cmd[4] == "sh -c " + shlex.quote("vibe '/flan pick up {id}'; exec /bin/bash")


def test_build_command_with_command_shell_style(tmp_path: Path) -> None:
    """xterm-style terminals wrap cd + command + exec shell in one script."""
    with patch.dict(os.environ, {"SHELL": "/bin/zsh"}):
        cmd = _build_command(
            "/usr/bin/xterm", "xterm", "shell", "", tmp_path, "vibe run"
        )
    assert cmd[:4] == ["/usr/bin/xterm", "-e", "sh", "-c"]
    assert cmd[4] == f"cd {shlex.quote(str(tmp_path))} && vibe run; exec /bin/zsh"


def test_build_command_with_command_unknown_terminal_defaults_to_e(
    tmp_path: Path,
) -> None:
    """Unknown flag-style terminals fall back to the -e convention."""
    with patch.dict(os.environ, {"SHELL": "/bin/bash"}):
        cmd = _build_command(
            "/usr/bin/my-term", "my-term", "flag", "--dir", tmp_path, "echo hi"
        )
    assert cmd == [
        "/usr/bin/my-term",
        "--dir",
        str(tmp_path),
        "-e",
        "sh",
        "-c",
        "echo hi; exec /bin/bash",
    ]


def test_open_terminal_with_command_launches(tmp_path: Path) -> None:
    """open_terminal passes the command through to the terminal argv."""
    with patch.dict(os.environ, {"TERMINAL": "kitty", "SHELL": "/bin/bash"}):
        with patch("shutil.which", return_value="/usr/bin/kitty"):
            with patch("subprocess.Popen") as mock_popen:
                mock_popen.return_value = MagicMock()
                name = open_terminal(tmp_path, command="vibe pick up abc123")
    assert name == "kitty"
    cmd = mock_popen.call_args[0][0]
    assert cmd[-3:] == ["sh", "-c", "vibe pick up abc123; exec /bin/bash"]


# ---------------------------------------------------------------------------
# _build_command / open_terminal with close_on_exit=True
# ---------------------------------------------------------------------------


def test_build_command_close_on_exit_args_style(tmp_path: Path) -> None:
    """close_on_exit omits '; exec $SHELL' for args-style terminals."""
    with patch.dict(os.environ, {"SHELL": "/bin/bash"}):
        cmd = _build_command(
            "/usr/bin/kitty",
            "kitty",
            "flag",
            "--directory",
            tmp_path,
            "vibe run",
            close_on_exit=True,
        )
    assert cmd == [
        "/usr/bin/kitty",
        "--directory",
        str(tmp_path),
        "sh",
        "-c",
        "vibe run",
    ]


def test_build_command_close_on_exit_e_style(tmp_path: Path) -> None:
    """close_on_exit omits '; exec $SHELL' for -e-style terminals."""
    with patch.dict(os.environ, {"SHELL": "/bin/bash"}):
        cmd = _build_command(
            "/usr/bin/alacritty",
            "alacritty",
            "flag",
            "--working-directory",
            tmp_path,
            "vibe run",
            close_on_exit=True,
        )
    assert cmd == [
        "/usr/bin/alacritty",
        "--working-directory",
        str(tmp_path),
        "-e",
        "sh",
        "-c",
        "vibe run",
    ]


def test_build_command_close_on_exit_shell_style(tmp_path: Path) -> None:
    """close_on_exit omits '; exec $SHELL' for shell-style terminals."""
    with patch.dict(os.environ, {"SHELL": "/bin/zsh"}):
        cmd = _build_command(
            "/usr/bin/xterm",
            "xterm",
            "shell",
            "",
            tmp_path,
            "vibe run",
            close_on_exit=True,
        )
    assert cmd[:4] == ["/usr/bin/xterm", "-e", "sh", "-c"]
    assert cmd[4] == f"cd {shlex.quote(str(tmp_path))} && vibe run"
    assert "exec" not in cmd[4]


def test_build_command_close_on_exit_estring_style(tmp_path: Path) -> None:
    """close_on_exit omits '; exec $SHELL' for estring-style terminals."""
    with patch.dict(os.environ, {"SHELL": "/bin/bash"}):
        cmd = _build_command(
            "/usr/bin/xfce4-terminal",
            "xfce4-terminal",
            "flag",
            "--working-directory",
            tmp_path,
            "vibe run",
            close_on_exit=True,
        )
    assert cmd[3] == "-e"
    assert cmd[4] == "sh -c " + shlex.quote("vibe run")


def test_build_command_close_on_exit_ignored_without_command(tmp_path: Path) -> None:
    """close_on_exit has no effect when no command is given."""
    with patch.dict(os.environ, {"SHELL": "/bin/bash"}):
        cmd = _build_command(
            "/usr/bin/kitty",
            "kitty",
            "flag",
            "--directory",
            tmp_path,
            None,
            close_on_exit=True,
        )
    assert cmd == ["/usr/bin/kitty", "--directory", str(tmp_path)]


def test_open_terminal_close_on_exit_launches(tmp_path: Path) -> None:
    """open_terminal passes close_on_exit through to the terminal argv."""
    with patch.dict(os.environ, {"TERMINAL": "kitty", "SHELL": "/bin/bash"}):
        with patch("shutil.which", return_value="/usr/bin/kitty"):
            with patch("subprocess.Popen") as mock_popen:
                mock_popen.return_value = MagicMock()
                name = open_terminal(
                    tmp_path, command="vibe pick up abc123", close_on_exit=True
                )
    assert name == "kitty"
    cmd = mock_popen.call_args[0][0]
    assert cmd[-3:] == ["sh", "-c", "vibe pick up abc123"]
    assert "exec" not in cmd[-1]
