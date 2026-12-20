"""Session state persistence — remember tree expansion across sessions.

Stores UI state (expanded node IDs, cursor position, completed-task
visibility) in the XDG state directory, keyed by a hash of the absolute
flan file path. This keeps the user's project directory clean — no
sidecar files next to flan.toml.

State file location: $XDG_STATE_HOME/flan/<sha256-of-path>.toml
Default XDG_STATE_HOME: ~/.local/state
"""

from __future__ import annotations

import hashlib
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


def _state_dir() -> Path:
    """Return the XDG state directory for flan."""
    xdg_state = os.environ.get("XDG_STATE_HOME")
    if xdg_state:
        base = Path(xdg_state)
    else:
        base = Path.home() / ".local" / "state"
    return base / "flan"


def _state_path(flan_path: Path) -> Path:
    """Return the state file path for a given flan file.

    Uses a SHA-256 hash of the absolute path as the filename, so each
    flan file gets its own state file without leaking path structure.
    """
    absolute = str(flan_path.resolve())
    digest = hashlib.sha256(absolute.encode()).hexdigest()[:16]
    return _state_dir() / f"{digest}.toml"


@dataclass
class SessionState:
    """Persisted UI state for a flan file."""

    expanded_ids: set[str] = field(default_factory=set)
    cursor_id: str | None = None
    hide_completed: bool = False
    expanded_completed: set[str] = field(default_factory=set)


def load_session(flan_path: Path) -> SessionState:
    """Load session state for a flan file. Returns empty state if none exists."""
    path = _state_path(flan_path)
    if not path.is_file():
        return SessionState()

    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return SessionState()

    return SessionState(
        expanded_ids=set(data.get("expanded_ids", [])),
        cursor_id=data.get("cursor_id"),
        hide_completed=data.get("hide_completed", False),
        expanded_completed=set(data.get("expanded_completed", [])),
    )


def save_session(flan_path: Path, state: SessionState) -> None:
    """Save session state for a flan file."""
    path = _state_path(flan_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    lines: list[str] = []

    if state.expanded_ids:
        items = ", ".join(f'"{id}"' for id in sorted(state.expanded_ids))
        lines.append(f"expanded_ids = [{items}]")

    if state.cursor_id is not None:
        lines.append(f'cursor_id = "{state.cursor_id}"')

    if state.hide_completed:
        lines.append("hide_completed = true")

    if state.expanded_completed:
        items = ", ".join(f'"{id}"' for id in sorted(state.expanded_completed))
        lines.append(f"expanded_completed = [{items}]")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def clear_session(flan_path: Path) -> None:
    """Remove the session state file for a flan file, if it exists."""
    path = _state_path(flan_path)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
