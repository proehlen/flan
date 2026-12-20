"""Tests for session state persistence."""

import os
from pathlib import Path

import pytest

from flan.session import SessionState, clear_session, load_session, save_session


@pytest.fixture
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect XDG_STATE_HOME to a temp directory."""
    d = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(d))
    return d


def test_load_session_returns_empty_when_no_file(
    tmp_path: Path, state_dir: Path
) -> None:
    flan_path = tmp_path / "flan.toml"
    flan_path.touch()
    state = load_session(flan_path)
    assert state.expanded_ids == set()
    assert state.cursor_id is None
    assert state.hide_completed is False
    assert state.expanded_completed == set()


def test_save_and_load_roundtrip(tmp_path: Path, state_dir: Path) -> None:
    flan_path = tmp_path / "flan.toml"
    flan_path.touch()

    original = SessionState(
        expanded_ids={"aaa", "bbb", "ccc"},
        cursor_id="ddd",
        hide_completed=True,
        expanded_completed={"eee", "fff"},
    )
    save_session(flan_path, original)

    loaded = load_session(flan_path)
    assert loaded.expanded_ids == {"aaa", "bbb", "ccc"}
    assert loaded.cursor_id == "ddd"
    assert loaded.hide_completed is True
    assert loaded.expanded_completed == {"eee", "fff"}


def test_save_creates_state_dir(tmp_path: Path, state_dir: Path) -> None:
    flan_path = tmp_path / "flan.toml"
    flan_path.touch()
    save_session(flan_path, SessionState(expanded_ids={"x"}))
    assert state_dir.exists()
    assert (state_dir / "flan").is_dir()


def test_different_flan_paths_get_different_state(
    tmp_path: Path, state_dir: Path
) -> None:
    path_a = tmp_path / "a" / "flan.toml"
    path_b = tmp_path / "b" / "flan.toml"
    path_a.parent.mkdir(parents=True)
    path_b.parent.mkdir(parents=True)
    path_a.touch()
    path_b.touch()

    save_session(path_a, SessionState(expanded_ids={"from-a"}))
    save_session(path_b, SessionState(expanded_ids={"from-b"}))

    assert load_session(path_a).expanded_ids == {"from-a"}
    assert load_session(path_b).expanded_ids == {"from-b"}


def test_clear_session_removes_file(tmp_path: Path, state_dir: Path) -> None:
    flan_path = tmp_path / "flan.toml"
    flan_path.touch()
    save_session(flan_path, SessionState(expanded_ids={"x"}))
    clear_session(flan_path)
    # Loading after clear returns empty state.
    assert load_session(flan_path).expanded_ids == set()


def test_clear_session_noop_when_missing(tmp_path: Path, state_dir: Path) -> None:
    flan_path = tmp_path / "flan.toml"
    flan_path.touch()
    clear_session(flan_path)  # Should not raise.


def test_load_session_handles_corrupt_file(tmp_path: Path, state_dir: Path) -> None:
    flan_path = tmp_path / "flan.toml"
    flan_path.touch()
    save_session(flan_path, SessionState(expanded_ids={"x"}))

    # Corrupt the state file.
    from flan.session import _state_path

    sp = _state_path(flan_path)
    sp.write_text("this is not valid TOML [[[")

    state = load_session(flan_path)
    assert state.expanded_ids == set()


def test_save_empty_state_writes_minimal_file(
    tmp_path: Path, state_dir: Path
) -> None:
    flan_path = tmp_path / "flan.toml"
    flan_path.touch()
    save_session(flan_path, SessionState())

    from flan.session import _state_path

    sp = _state_path(flan_path)
    content = sp.read_text()
    # Empty state should produce a nearly-empty file (just a newline).
    assert "expanded_ids" not in content
    assert "cursor_id" not in content
