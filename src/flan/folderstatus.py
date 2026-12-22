"""Folder status command — a configurable per-folder status line.

Runs a user-configured shell command in each folder's directory and
surfaces the output in the TUI: the first non-empty stdout line is
appended (dim) to the folder's tree label, and the full stdout is shown
in the folder's detail panel. Folders without a filesystem path (virtual
folders) and tasks never get a status line.

The command is deliberately a *user-level* setting, never read from
flan.toml or other project files: it is arbitrary shell execution, and
project files are shared and merged. This also keeps flan git-agnostic —
the default command uses vanilla git, but the user can point it at any
tool (e.g. ``mygit --branch-status``) without flan duplicating that
tool's logic.

Config location: ``$XDG_CONFIG_HOME/flan/config.json`` (default
``~/.config/flan/config.json``). ``FLAN_CONFIG`` overrides the file
path and ``FLAN_CONFIG_DIR`` the directory (mirroring mygit's
``MYGIT_CONFIG`` / ``MYGIT_CONFIG_DIR``, primarily for tests).

Known keys:

- ``status_command`` (str) — shell command run with cwd set to the
  folder's directory. ``{path}`` in the command is replaced with the
  shell-quoted absolute folder path. Missing key →
  ``DEFAULT_STATUS_COMMAND``; empty/whitespace value → the feature is
  disabled (no command runs, no status shown).

Output contract for the command:

- stdout line 1 (first non-empty line): compact status for the tree.
- full stdout: detail panel content.
- empty stdout, non-zero exit, timeout, or spawn failure → no status
  shown for that folder (the command is best-effort).
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

# Vanilla-git default: branch name on line 1, unpushed commits (vs the
# configured upstream) as further lines. The trailing `true` keeps the
# exit code 0 even when there is no upstream (git log fails), so the
# branch line still shows. Outside a repo or without git installed the
# output is empty and nothing is shown.
DEFAULT_STATUS_COMMAND = (
    "git branch --show-current 2>/dev/null; "
    "git log --format='%h %s' @{upstream}..HEAD 2>/dev/null; "
    "true"
)

# Seconds before a status command is killed and treated as "no status".
STATUS_TIMEOUT = 5.0

CONFIG_KEY = "status_command"


@dataclass
class FolderStatus:
    """The captured output of a status command for one folder."""

    line: str  # first non-empty stdout line — shown in the tree label
    detail: str  # full stdout (stripped) — shown in the detail panel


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


def get_status_command() -> str | None:
    """The effective status command, or None when the feature is disabled.

    A missing ``status_command`` key yields ``DEFAULT_STATUS_COMMAND``;
    a present-but-empty value disables the feature.
    """
    cfg = load_config()
    if CONFIG_KEY not in cfg:
        return DEFAULT_STATUS_COMMAND
    value = cfg[CONFIG_KEY]
    if not isinstance(value, str):
        return DEFAULT_STATUS_COMMAND
    command = value.strip()
    return command or None


def set_status_command(command: str) -> None:
    """Persist ``status_command`` (empty string disables the feature)."""
    cfg = load_config()
    cfg[CONFIG_KEY] = command.strip()
    save_config(cfg)


def run_status_command(
    command: str, folder: Path, timeout: float = STATUS_TIMEOUT
) -> FolderStatus | None:
    """Run ``command`` in ``folder`` and capture its output.

    Returns None when there is nothing to show: the folder is not a
    directory, the command fails to spawn, times out, exits non-zero,
    or produces no stdout. stderr is captured and discarded — the
    status line is best-effort and never surfaces command errors.
    """
    if not folder.is_dir():
        return None
    shell_command = command.replace("{path}", shlex.quote(str(folder)))
    try:
        proc = subprocess.run(
            shell_command,
            shell=True,
            cwd=str(folder),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    output = proc.stdout.strip()
    if not output:
        return None
    line = next(
        (raw.strip() for raw in output.splitlines() if raw.strip()), ""
    )
    return FolderStatus(line=line, detail=output)
