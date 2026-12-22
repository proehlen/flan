"""Tests for the folder status command module (config + runner)."""

import json
import shlex
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest
from rich.text import Text
from textual import events
from textual.widgets import Input, Tree
from textual.widgets._tree import TreeNode

from flan.app import DetailPane, FlanApp
from flan.folderstatus import (
    DEFAULT_STATUS_COMMAND,
    FolderStatus,
    config_file,
    get_status_command,
    load_config,
    run_status_command,
    set_status_command,
)
from flan.model import FlanFile, Node, NodeKind, Source, Task, save
from flan.modals import SettingsModal
from flan.view import ViewNode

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


# ---------------------------------------------------------------------------
# App integration (headless TUI)
# ---------------------------------------------------------------------------


def _root(label: str = "root") -> Node:
    return Node(id=str(uuid.uuid4()), kind=NodeKind.ROOT, label=label)


def _virtual(label: str, parent_id: str) -> Node:
    return Node(id=str(uuid.uuid4()), kind=NodeKind.VIRTUAL, label=label, parent=parent_id)


def _real(label: str, parent_id: str, path: str) -> Node:
    return Node(
        id=str(uuid.uuid4()),
        kind=NodeKind.REAL,
        label=label,
        parent=parent_id,
        path=path,
        source=Source.INLINE,
    )


def _task(label: str, node_id: str) -> Task:
    return Task(id=str(uuid.uuid4()), node=node_id, label=label)


def _write_flan(path: Path, nodes: list[Node], tasks: list[Task] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ff = FlanFile(path=path)
    for node in nodes:
        ff.nodes[node.id] = node
    for task in tasks or []:
        ff.tasks[task.id] = task
    save(ff)


def _walk(node: TreeNode[ViewNode]):
    yield node
    for child in node.children:
        yield from _walk(child)


def _plain(label) -> str:
    return label.plain if isinstance(label, Text) else str(label)


def _tree_labels(tree: Tree) -> list[str]:
    return [_plain(node.label) for node in _walk(tree.root)]


def _detail_text(app: FlanApp) -> str:
    content = app.query_one("#detail", DetailPane).content
    return content.plain if isinstance(content, Text) else str(content)


async def _wait_until(pilot, predicate, timeout: float = 5.0) -> None:
    """Pause until ``predicate()`` holds (background status workers)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await pilot.pause(0.05)
    raise AssertionError("condition not met within timeout")


def _enable_command(config_path: Path, command: str) -> None:
    config_path.write_text(json.dumps({"status_command": command}), encoding="utf-8")


async def test_status_line_in_tree_labels_and_detail(
    tmp_path: Path, isolated_config: Path
) -> None:
    _enable_command(
        isolated_config,
        "printf 'main ↑2\\nUnpushed vs origin/main (2):\\nabc1234 Fix'",
    )
    root = _root("peter")
    website = _real("website", root.id, "website")
    _write_flan(tmp_path / "flan.toml", [root, website])
    (tmp_path / "website").mkdir()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        tree = app.query_one("#tree", Tree)
        # Select the real folder before the statuses arrive, so the test
        # also covers the live detail-panel update when a result lands.
        tree.move_cursor(app._index[website.id])
        await pilot.pause()
        await _wait_until(
            pilot, lambda: len(app._status_cache) == 2 and not app._status_pending
        )

        labels = _tree_labels(tree)
        assert any("peter" in l and "main ↑2" in l for l in labels)
        assert any("website" in l and "main ↑2" in l for l in labels)

        # The detail panel shows the command's full output, not just line 1.
        detail = _detail_text(app)
        assert "Unpushed vs origin/main (2):" in detail
        assert "abc1234 Fix" in detail


async def test_virtual_folders_and_tasks_get_no_status(
    tmp_path: Path, isolated_config: Path
) -> None:
    _enable_command(isolated_config, "printf 'main'")
    root = _root("peter")
    virt = _virtual("Someday", root.id)
    task = _task("Root task", root.id)
    _write_flan(tmp_path / "flan.toml", [root, virt], [task])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _wait_until(
            pilot, lambda: len(app._status_cache) == 1 and not app._status_pending
        )
        labels = _tree_labels(app.query_one("#tree", Tree))
        assert any("peter" in l and "main" in l for l in labels)
        assert "◇ Someday" in labels
        assert "Root task" in labels


async def test_disabled_command_shows_no_status(
    tmp_path: Path, isolated_config: Path
) -> None:
    _enable_command(isolated_config, "")
    root = _root("peter")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause(0.2)
        assert app._status_cache == {}
        assert app._status_pending == set()
        assert _tree_labels(app.query_one("#tree", Tree)) == ["peter"]


async def test_R_key_refreshes_all_statuses(
    tmp_path: Path, isolated_config: Path
) -> None:
    counter = tmp_path / "runs.txt"
    _enable_command(
        isolated_config, f"echo x >> {shlex.quote(str(counter))}; printf 'main'"
    )
    root = _root("peter")
    website = _real("website", root.id, "website")
    _write_flan(tmp_path / "flan.toml", [root, website])
    (tmp_path / "website").mkdir()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _wait_until(
            pilot, lambda: len(app._status_cache) == 2 and not app._status_pending
        )
        assert len(counter.read_text().splitlines()) == 2  # root + website

        await pilot.press("R")
        await _wait_until(pilot, lambda: len(counter.read_text().splitlines()) == 4)


async def test_window_refocus_refreshes_statuses(
    tmp_path: Path, isolated_config: Path
) -> None:
    counter = tmp_path / "runs.txt"
    _enable_command(
        isolated_config, f"echo x >> {shlex.quote(str(counter))}; printf 'main'"
    )
    root = _root("peter")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await _wait_until(
            pilot, lambda: len(app._status_cache) == 1 and not app._status_pending
        )
        assert len(counter.read_text().splitlines()) == 1

        # Bypass the focus-hook debounce (which exists to collapse the
        # focus event that arrives right after startup into the initial
        # compute) and simulate the window regaining focus.
        app._last_status_schedule = 0.0
        app.post_message(events.AppFocus())
        await _wait_until(pilot, lambda: len(counter.read_text().splitlines()) == 2)


async def test_settings_dialog_updates_command(
    tmp_path: Path, isolated_config: Path
) -> None:
    _enable_command(isolated_config, "")
    root = _root("peter")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause(0.2)
        assert app._status_cache == {}

        await pilot.press("S")
        await pilot.pause()
        assert isinstance(app.screen, SettingsModal)
        app.screen.query_one("#command", Input).value = "printf 'feature ↑1'"
        await pilot.press("enter")
        await pilot.pause(0.1)

        saved = json.loads(isolated_config.read_text())
        assert saved["status_command"] == "printf 'feature ↑1'"
        await _wait_until(
            pilot, lambda: len(app._status_cache) == 1 and not app._status_pending
        )
        labels = _tree_labels(app.query_one("#tree", Tree))
        assert any("feature ↑1" in l for l in labels)
