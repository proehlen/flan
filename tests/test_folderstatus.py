"""Tests for the folder status command module (config + runner)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from flan.folderstatus import (
    DEFAULT_STATUS_COMMAND,
    FolderStatus,
    config_file,
    get_status_command,
    load_config,
    run_status_command,
    set_status_command,
)

GIT_AVAILABLE = shutil.which("git") is not None


@pytest.fixture(autouse=True)
def isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point FLAN_CONFIG at a tmp file so tests never touch real config."""
    path = tmp_path / "config.json"
    monkeypatch.setenv("FLAN_CONFIG", str(path))
    monkeypatch.delenv("FLAN_CONFIG_DIR", raising=False)
    return path


def write_config(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


def test_default_command_when_config_missing(isolated_config: Path) -> None:
    assert get_status_command() == DEFAULT_STATUS_COMMAND


def test_custom_command_from_config(isolated_config: Path) -> None:
    write_config(isolated_config, {"status_command": "mygit --branch-status"})
    assert get_status_command() == "mygit --branch-status"


def test_empty_command_disables_feature(isolated_config: Path) -> None:
    write_config(isolated_config, {"status_command": ""})
    assert get_status_command() is None
    write_config(isolated_config, {"status_command": "   "})
    assert get_status_command() is None


def test_non_string_command_falls_back_to_default(isolated_config: Path) -> None:
    write_config(isolated_config, {"status_command": 42})
    assert get_status_command() == DEFAULT_STATUS_COMMAND


def test_invalid_json_config_yields_default(isolated_config: Path) -> None:
    isolated_config.write_text("not json{", encoding="utf-8")
    assert load_config() == {}
    assert get_status_command() == DEFAULT_STATUS_COMMAND


def test_set_status_command_roundtrip(isolated_config: Path) -> None:
    write_config(isolated_config, {"other_key": "keep"})
    set_status_command("mygit --branch-status")
    assert get_status_command() == "mygit --branch-status"
    # Other keys are preserved.
    assert load_config()["other_key"] == "keep"
    # Empty string disables.
    set_status_command("")
    assert get_status_command() is None


def test_config_file_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    custom = tmp_path / "custom.json"
    monkeypatch.setenv("FLAN_CONFIG", str(custom))
    assert config_file() == custom


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def test_captures_first_line_and_full_detail(tmp_path: Path) -> None:
    status = run_status_command("printf 'main\\nUp to date\\n'", tmp_path)
    assert status is not None
    assert status.line == "main"
    assert status.detail == "main\nUp to date"


def test_path_placeholder_is_substituted(tmp_path: Path) -> None:
    status = run_status_command("echo {path}", tmp_path)
    assert status is not None
    assert status.line == str(tmp_path)


def test_nonzero_exit_shows_nothing(tmp_path: Path) -> None:
    assert run_status_command("echo hi; exit 1", tmp_path) is None


def test_empty_output_shows_nothing(tmp_path: Path) -> None:
    assert run_status_command("true", tmp_path) is None


def test_timeout_shows_nothing(tmp_path: Path) -> None:
    assert run_status_command("sleep 5", tmp_path, timeout=0.2) is None


def test_not_a_directory_shows_nothing(tmp_path: Path) -> None:
    missing = tmp_path / "nope"
    assert run_status_command("echo hi", missing) is None


def test_stderr_is_ignored(tmp_path: Path) -> None:
    status = run_status_command("echo err >&2; printf 'ok'", tmp_path)
    assert status is not None
    assert status.line == "ok"


@pytest.mark.skipif(not GIT_AVAILABLE, reason="git not installed")
def test_default_command_in_repo_without_upstream(tmp_path: Path) -> None:
    """The default command shows the branch even when git log fails."""
    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True,
                   capture_output=True)
    subprocess.run(["git", "commit", "--allow-empty", "-m", "init"],
                   cwd=tmp_path, check=True, capture_output=True)
    status = run_status_command(DEFAULT_STATUS_COMMAND, tmp_path)
    assert status is not None
    assert status.line == "main"


@pytest.mark.skipif(not GIT_AVAILABLE, reason="git not installed")
def test_default_command_outside_repo_shows_nothing(tmp_path: Path) -> None:
    assert run_status_command(DEFAULT_STATUS_COMMAND, tmp_path) is None
