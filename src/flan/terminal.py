"""Terminal detection and launching for opening folders in external terminals.

Detects the user's preferred terminal emulator and launches it in a given
directory. Detection order:

1. ``$TERMINAL`` environment variable (explicit user override)
2. Common terminal emulators found on ``$PATH`` (kitty, alacritty, etc.)
3. ``x-terminal-emulator`` (Debian/Ubuntu alternatives system)
4. ``xterm`` (always available as a last resort)

Each terminal has its own flag for setting the working directory, so we
maintain a mapping of known terminals to their directory-flag syntax.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

# Known terminals and how to pass a working directory.
# Each entry is (executable_name, style) where style is either:
#   "flag"  — terminal accepts a --working-directory style flag
#   "shell" — terminal needs -e sh -c 'cd /path && exec $SHELL'
# For "flag" style, the flag name is derived from the terminal.
KNOWN_TERMINALS: list[tuple[str, str, str]] = [
    # (name, style, flag_or_none)
    ("kitty", "flag", "--directory"),
    ("alacritty", "flag", "--working-directory"),
    ("wezterm", "flag", "start --cwd"),
    ("gnome-terminal", "flag", "--working-directory"),
    ("konsole", "flag", "--workdir"),
    ("xfce4-terminal", "flag", "--working-directory"),
    ("mate-terminal", "flag", "--working-directory"),
    ("tilix", "flag", "--working-directory"),
    ("terminator", "flag", "--working-directory"),
    ("foot", "flag", "--directory"),
    ("ghostty", "flag", "--working-directory"),
    ("xterm", "shell", ""),
    ("rxvt", "shell", ""),
    ("urxvt", "shell", ""),
    ("st", "shell", ""),
]


class TerminalNotFoundError(Exception):
    """Raised when no suitable terminal emulator can be found."""


def _build_command(
    executable: str, name: str, style: str, flag: str, directory: Path
) -> list[str]:
    """Build the command list for launching a terminal in a directory."""
    if style == "flag":
        # Split flag in case it contains spaces (e.g. "start --cwd")
        flag_parts = flag.split()
        return [executable] + flag_parts + [str(directory)]
    else:
        # Shell-wrapped: terminal -e sh -c 'cd /path && exec $SHELL'
        shell = os.environ.get("SHELL", "/bin/sh")
        return [executable, "-e", "sh", "-c", f"cd {directory} && exec {shell}"]


def _find_terminal() -> tuple[str, str, str, str] | None:
    """Find the user's preferred terminal emulator.

    Returns a tuple of (executable_path, name, style, flag) or None.
    """
    # 1. Check $TERMINAL environment variable
    terminal_env = os.environ.get("TERMINAL", "").strip()
    if terminal_env:
        parts = terminal_env.split()
        executable_name = parts[0]
        extra_args = parts[1:]
        path = shutil.which(executable_name)
        if path:
            # Try to match against known terminals
            for name, style, flag in KNOWN_TERMINALS:
                if executable_name == name or executable_name.endswith(f"/{name}"):
                    return (path, name, style, flag)
            # Unknown terminal: default to shell-wrapped with extra args
            return (path, executable_name, "shell", " ".join(extra_args))

    # 2. Check known terminals on PATH
    for name, style, flag in KNOWN_TERMINALS:
        path = shutil.which(name)
        if path:
            return (path, name, style, flag)

    # 3. Check x-terminal-emulator (Debian/Ubuntu alternatives)
    path = shutil.which("x-terminal-emulator")
    if path:
        return (path, "x-terminal-emulator", "shell", "")

    return None


def detect_terminal() -> str | None:
    """Return the name of the detected terminal emulator, or None."""
    result = _find_terminal()
    if result is None:
        return None
    _, name, _, _ = result
    return name


def open_terminal(directory: Path) -> str:
    """Open a terminal emulator in the given directory.

    Args:
        directory: The directory to open the terminal in.

    Returns:
        The name of the terminal emulator that was launched.

    Raises:
        TerminalNotFoundError: If no terminal emulator is found.
        OSError: If the directory is invalid or the terminal fails to launch.
    """
    directory = directory.resolve()
    if not directory.is_dir():
        raise OSError(f"Not a directory: {directory}")

    result = _find_terminal()
    if result is None:
        raise TerminalNotFoundError(
            "No terminal emulator found. Set $TERMINAL or install a known "
            "terminal (kitty, alacritty, gnome-terminal, xterm, etc.)"
        )

    path, name, style, flag = result
    cmd = _build_command(path, name, style, flag, directory)

    try:
        subprocess.Popen(cmd, cwd=str(directory))
    except OSError as e:
        raise OSError(f"Failed to launch {name}: {e}") from e

    return name
