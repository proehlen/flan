"""Tests for AI session ID recording and resume-command behaviour."""

import json
import re
import shlex
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from textual.widgets import Checkbox, Input, TabbedContent

from flan.app import FlanApp, FlanTree
from flan.cli import cli_main
from flan.config import ActionConfig, expand_command, get_actions, set_actions
from flan.model import FlanFile, Node, NodeKind, Source, Task, load, save
from flan.modals import ResumeSessionModal, SettingsModal
from flan.operations import set_task_session_id
from flan.view import ViewNode


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _root(label: str = "root") -> Node:
    return Node(id=str(uuid.uuid4()), kind=NodeKind.ROOT, label=label)


def _real(label: str, parent_id: str, path: str) -> Node:
    return Node(
        id=str(uuid.uuid4()),
        kind=NodeKind.REAL,
        label=label,
        parent=parent_id,
        path=path,
        source=Source.INLINE,
    )


def _task(label: str, node_id: str, session_id: str | None = None) -> Task:
    return Task(
        id=str(uuid.uuid4()), node=node_id, label=label, session_id=session_id
    )


def _write_flan(path: Path, nodes: list[Node], tasks: list[Task] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ff = FlanFile(path=path)
    for node in nodes:
        ff.nodes[node.id] = node
    for task in tasks or []:
        ff.tasks[task.id] = task
    save(ff)


def _write_config(path: Path, *, actions: dict | None = None) -> None:
    config: dict = {"status_command": ""}
    if actions is not None:
        config["actions"] = actions
    path.write_text(json.dumps(config), encoding="utf-8")


def _project(tmp_path: Path, session_id: str | None = None) -> tuple[Node, Node, Task]:
    root = _root("peter")
    website = _real("website", root.id, "website")
    task = _task("Fix bug", website.id, session_id=session_id)
    _write_flan(tmp_path / "flan.toml", [root, website], [task])
    (tmp_path / "website").mkdir()
    return root, website, task


def _find_node(tree: FlanTree, predicate) -> object:
    stack = [tree.root]
    while stack:
        node = stack.pop()
        if node.data is not None and predicate(node.data):
            return node
        stack.extend(node.children)
    raise AssertionError("node not found")


async def _select(pilot, tree: FlanTree, predicate) -> None:
    node = _find_node(tree, predicate)
    ancestor = node.parent
    while ancestor is not None:
        ancestor.expand()
        ancestor = ancestor.parent
    await pilot.pause()
    tree.move_cursor(node)
    await pilot.pause()
    assert tree.cursor_node is node


# ---------------------------------------------------------------------------
# Model: session_id round-trip
# ---------------------------------------------------------------------------


def test_session_id_round_trips_through_toml(tmp_path: Path) -> None:
    root = _root()
    task = _task("Fix bug", root.id, session_id="sess-abc-123")
    path = tmp_path / "flan.toml"
    _write_flan(path, [root], [task])

    loaded = load(path)
    assert loaded.tasks[task.id].session_id == "sess-abc-123"


def test_session_id_absent_when_none(tmp_path: Path) -> None:
    root = _root()
    task = _task("Fix bug", root.id)
    path = tmp_path / "flan.toml"
    _write_flan(path, [root], [task])

    content = path.read_text()
    assert "session_id" not in content

    loaded = load(path)
    assert loaded.tasks[task.id].session_id is None


# ---------------------------------------------------------------------------
# Operations: set_task_session_id
# ---------------------------------------------------------------------------


def test_set_task_session_id(tmp_path: Path) -> None:
    root = _root()
    task = _task("Fix bug", root.id)
    path = tmp_path / "flan.toml"
    _write_flan(path, [root], [task])

    ff = load(path)
    set_task_session_id(ff, task.id, "sess-xyz")
    save(ff)

    loaded = load(path)
    assert loaded.tasks[task.id].session_id == "sess-xyz"


def test_set_task_session_id_clear(tmp_path: Path) -> None:
    root = _root()
    task = _task("Fix bug", root.id, session_id="sess-xyz")
    path = tmp_path / "flan.toml"
    _write_flan(path, [root], [task])

    ff = load(path)
    set_task_session_id(ff, task.id, None)
    save(ff)

    loaded = load(path)
    assert loaded.tasks[task.id].session_id is None


# ---------------------------------------------------------------------------
# Config: resume_command parsing and serialization
# ---------------------------------------------------------------------------


def test_get_actions_parses_resume_command(isolated_flan_config: Path) -> None:
    isolated_flan_config.write_text(
        json.dumps(
            {
                "actions": {
                    "ai": {
                        "command": "vibe {id}",
                        "resume_command": "vibe --resume {session_id}",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    actions = get_actions()
    assert actions["ai"].resume_command == "vibe --resume {session_id}"


def test_get_actions_resume_command_blank_becomes_none(
    isolated_flan_config: Path,
) -> None:
    isolated_flan_config.write_text(
        json.dumps(
            {"actions": {"ai": {"command": "vibe {id}", "resume_command": "  "}}}
        ),
        encoding="utf-8",
    )
    actions = get_actions()
    assert actions["ai"].resume_command is None


def test_set_actions_round_trips_resume_command(
    isolated_flan_config: Path,
) -> None:
    set_actions(
        {
            "ai": ActionConfig(
                command="vibe {id}",
                resume_command="vibe --resume {session_id}",
            )
        }
    )
    saved = json.loads(isolated_flan_config.read_text())
    assert saved["actions"]["ai"]["resume_command"] == "vibe --resume {session_id}"

    actions = get_actions()
    assert actions["ai"].resume_command == "vibe --resume {session_id}"


def test_set_actions_omits_resume_command_when_none(
    isolated_flan_config: Path,
) -> None:
    set_actions({"ai": ActionConfig(command="vibe {id}")})
    saved = json.loads(isolated_flan_config.read_text())
    assert "resume_command" not in saved["actions"]["ai"]


# ---------------------------------------------------------------------------
# expand_command: {session_id} placeholder
# ---------------------------------------------------------------------------


def test_expand_command_session_id() -> None:
    result = expand_command(
        "vibe --resume {session_id}",
        item_id="abc",
        short_id="abc",
        path="/tmp",
        label="x",
        session_id="sess-123",
    )
    assert result == "vibe --resume sess-123"


def test_expand_command_session_id_empty_when_none() -> None:
    result = expand_command(
        "vibe --resume {session_id}",
        item_id="abc",
        short_id="abc",
        path="/tmp",
        label="x",
    )
    assert result == "vibe --resume ''"


def test_expand_command_session_id_shell_quoted() -> None:
    result = expand_command(
        "vibe --resume {session_id}",
        item_id="abc",
        short_id="abc",
        path="/tmp",
        label="x",
        session_id="my session",
    )
    assert result == f"vibe --resume {shlex.quote('my session')}"


# ---------------------------------------------------------------------------
# CLI: flan session
# ---------------------------------------------------------------------------


def test_cli_session_records_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _root()
    task = _task("Fix bug", root.id)
    _write_flan(tmp_path / "flan.toml", [root], [task])
    monkeypatch.chdir(tmp_path)

    assert cli_main(["session", task.id[:8], "sess-abc-123"]) == 0

    loaded = load(tmp_path / "flan.toml")
    assert loaded.tasks[task.id].session_id == "sess-abc-123"


def test_cli_session_clears_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _root()
    task = _task("Fix bug", root.id, session_id="sess-abc-123")
    _write_flan(tmp_path / "flan.toml", [root], [task])
    monkeypatch.chdir(tmp_path)

    assert cli_main(["session", task.id[:8]]) == 0

    loaded = load(tmp_path / "flan.toml")
    assert loaded.tasks[task.id].session_id is None


def test_cli_show_includes_session_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    root = _root()
    task = _task("Fix bug", root.id, session_id="sess-abc-123")
    _write_flan(tmp_path / "flan.toml", [root], [task])
    monkeypatch.chdir(tmp_path)

    assert cli_main(["show", task.id[:8]]) == 0
    out = capsys.readouterr().out
    assert "Session ID:     sess-abc-123" in out


# ---------------------------------------------------------------------------
# TUI: "Resume session?" prompt on "v"
# ---------------------------------------------------------------------------


async def test_v_prompts_resume_when_session_id_and_resume_command(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """Both session_id + resume_command configured → ResumeSessionModal appears."""
    _write_config(
        isolated_flan_config,
        actions={
            "ai": {
                "command": "vibe {id}",
                "resume_command": "vibe --resume {session_id}",
                "terminal": False,
            }
        },
    )
    _, _, task = _project(tmp_path, session_id="sess-123")
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        await pilot.press("v")
        await pilot.pause()
        assert isinstance(app.screen, ResumeSessionModal)


async def test_v_no_prompt_when_no_session_id(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """Resume command configured but no session_id → runs normal command."""
    _write_config(
        isolated_flan_config,
        actions={
            "ai": {
                "command": "vibe {id}",
                "resume_command": "vibe --resume {session_id}",
                "terminal": False,
            }
        },
    )
    _, _, task = _project(tmp_path, session_id=None)
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.press("v")
            await pilot.pause()
            assert not isinstance(app.screen, ResumeSessionModal)

    mock_popen.assert_called_once()
    assert mock_popen.call_args.args[0] == f"vibe {task.id}"


async def test_v_no_prompt_when_no_resume_command(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """session_id recorded but no resume_command → runs normal command."""
    _write_config(
        isolated_flan_config,
        actions={"ai": {"command": "vibe {id}", "terminal": False}},
    )
    _, _, task = _project(tmp_path, session_id="sess-123")
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.press("v")
            await pilot.pause()
            assert not isinstance(app.screen, ResumeSessionModal)

    mock_popen.assert_called_once()
    assert mock_popen.call_args.args[0] == f"vibe {task.id}"


async def test_v_resume_yes_runs_resume_command(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """Confirming 'Resume session?' runs the resume command."""
    _write_config(
        isolated_flan_config,
        actions={
            "ai": {
                "command": "vibe {id}",
                "resume_command": "vibe --resume {session_id}",
                "terminal": False,
            }
        },
    )
    _, _, task = _project(tmp_path, session_id="sess-123")
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        await pilot.press("v")
        await pilot.pause()
        assert isinstance(app.screen, ResumeSessionModal)
        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.click("#resume")
            await pilot.pause()

    mock_popen.assert_called_once()
    assert mock_popen.call_args.args[0] == "vibe --resume sess-123"


async def test_v_resume_new_session_runs_normal_command(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """'New session' runs the normal command (what v does with no session)."""
    _write_config(
        isolated_flan_config,
        actions={
            "ai": {
                "command": "vibe {id}",
                "resume_command": "vibe --resume {session_id}",
                "terminal": False,
            }
        },
    )
    _, _, task = _project(tmp_path, session_id="sess-123")
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        await pilot.press("v")
        await pilot.pause()
        assert isinstance(app.screen, ResumeSessionModal)
        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.click("#new-session")
            await pilot.pause()

    mock_popen.assert_called_once()
    assert mock_popen.call_args.args[0] == f"vibe {task.id}"


async def test_v_resume_cancel_backs_out(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """Cancel backs out of the dialog without running any command."""
    _write_config(
        isolated_flan_config,
        actions={
            "ai": {
                "command": "vibe {id}",
                "resume_command": "vibe --resume {session_id}",
                "terminal": False,
            }
        },
    )
    _, _, task = _project(tmp_path, session_id="sess-123")
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        await pilot.press("v")
        await pilot.pause()
        assert isinstance(app.screen, ResumeSessionModal)
        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.click("#cancel")
            await pilot.pause()
            assert not isinstance(app.screen, ResumeSessionModal)

    mock_popen.assert_not_called()


async def test_v_resume_escape_backs_out(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """Escape in the dialog backs out without running any command."""
    _write_config(
        isolated_flan_config,
        actions={
            "ai": {
                "command": "vibe {id}",
                "resume_command": "vibe --resume {session_id}",
                "terminal": False,
            }
        },
    )
    _, _, task = _project(tmp_path, session_id="sess-123")
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        await pilot.press("v")
        await pilot.pause()
        assert isinstance(app.screen, ResumeSessionModal)
        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, ResumeSessionModal)

    mock_popen.assert_not_called()


async def test_v_resume_prompt_not_shown_for_folder(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """Resume prompt only applies to tasks, not folders."""
    _write_config(
        isolated_flan_config,
        actions={
            "ai": {
                "command": "vibe {id}",
                "resume_command": "vibe --resume {session_id}",
                "terminal": False,
            }
        },
    )
    root, website, task = _project(tmp_path, session_id="sess-123")
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: not v.is_task and v.label == "website")
        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.press("v")
            await pilot.pause()
            assert not isinstance(app.screen, ResumeSessionModal)

    mock_popen.assert_called_once()


async def test_session_id_placeholder_in_custom_command(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """{session_id} expands in custom command templates too."""
    _write_config(
        isolated_flan_config,
        actions=None,
    )
    # Write custom command via config
    config = json.loads(isolated_flan_config.read_text())
    config["commands"] = [
        {"key": "r", "command": "echo {session_id}", "terminal": False}
    ]
    isolated_flan_config.write_text(json.dumps(config))

    _, _, task = _project(tmp_path, session_id="sess-42")
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.press("r")
            await pilot.pause()

    mock_popen.assert_called_once()
    assert mock_popen.call_args.args[0] == "echo sess-42"


# ---------------------------------------------------------------------------
# Config: generate_session_id parsing and serialization
# ---------------------------------------------------------------------------


def test_get_actions_parses_generate_session_id(
    isolated_flan_config: Path,
) -> None:
    isolated_flan_config.write_text(
        json.dumps(
            {
                "actions": {
                    "ai": {
                        "command": "vibe --session-id {session_id} {id}",
                        "generate_session_id": True,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    actions = get_actions()
    assert actions["ai"].generate_session_id is True


def test_get_actions_generate_session_id_defaults_false(
    isolated_flan_config: Path,
) -> None:
    isolated_flan_config.write_text(
        json.dumps({"actions": {"ai": {"command": "vibe {id}"}}}),
        encoding="utf-8",
    )
    assert get_actions()["ai"].generate_session_id is False

    isolated_flan_config.write_text(
        json.dumps(
            {
                "actions": {
                    "ai": {"command": "vibe {id}", "generate_session_id": "yes"}
                }
            }
        ),
        encoding="utf-8",
    )
    assert get_actions()["ai"].generate_session_id is False


def test_set_actions_round_trips_generate_session_id(
    isolated_flan_config: Path,
) -> None:
    set_actions(
        {
            "ai": ActionConfig(
                command="vibe --session-id {session_id} {id}",
                generate_session_id=True,
            )
        }
    )
    saved = json.loads(isolated_flan_config.read_text())
    assert saved["actions"]["ai"]["generate_session_id"] is True
    assert get_actions()["ai"].generate_session_id is True


def test_set_actions_omits_generate_session_id_when_false(
    isolated_flan_config: Path,
) -> None:
    set_actions({"ai": ActionConfig(command="vibe {id}")})
    saved = json.loads(isolated_flan_config.read_text())
    assert "generate_session_id" not in saved["actions"]["ai"]


# ---------------------------------------------------------------------------
# TUI: session-ID generation on "v"
# ---------------------------------------------------------------------------

_SESSION_ID_PATTERN = re.compile(r"--session-id ([0-9a-f-]{36})")


def _generated_session_id(command: str) -> str:
    match = _SESSION_ID_PATTERN.search(command)
    assert match is not None, f"no --session-id UUID in: {command}"
    return match.group(1)


async def test_v_generates_and_records_session_id(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """Generation on, no prior ID: v records a fresh UUID and passes it."""
    _write_config(
        isolated_flan_config,
        actions={
            "ai": {
                "command": (
                    "vibe --session-id {session_id} '/flan please pick up {id}'"
                ),
                "terminal": False,
                "generate_session_id": True,
            }
        },
    )
    _, _, task = _project(tmp_path, session_id=None)
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.press("v")
            await pilot.pause()

    mock_popen.assert_called_once()
    command = mock_popen.call_args.args[0]
    session_id = _generated_session_id(command)
    assert str(uuid.UUID(session_id)) == session_id  # valid hyphenated UUID
    assert f"/flan please pick up {task.id}" in command
    # The generated ID is persisted on the task in the flan file on disk.
    loaded = load(tmp_path / "flan.toml")
    assert loaded.tasks[task.id].session_id == session_id


async def test_v_generation_refused_for_folder(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """Generation needs a task: folders run nothing and write nothing."""
    _write_config(
        isolated_flan_config,
        actions={
            "ai": {
                "command": "vibe --session-id {session_id} {id}",
                "terminal": False,
                "generate_session_id": True,
            }
        },
    )
    _, _, task = _project(tmp_path, session_id=None)
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: not v.is_task and v.label == "website")
        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.press("v")
            await pilot.pause()

    mock_popen.assert_not_called()
    loaded = load(tmp_path / "flan.toml")
    assert loaded.tasks[task.id].session_id is None


async def test_v_new_session_generates_fresh_id(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """'New session' with a recorded ID generates a fresh UUID, not a reuse."""
    _write_config(
        isolated_flan_config,
        actions={
            "ai": {
                "command": "vibe --session-id {session_id} {id}",
                "resume_command": "vibe --resume {session_id}",
                "terminal": False,
                "generate_session_id": True,
            }
        },
    )
    _, _, task = _project(tmp_path, session_id="sess-123")
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        await pilot.press("v")
        await pilot.pause()
        assert isinstance(app.screen, ResumeSessionModal)
        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.click("#new-session")
            await pilot.pause()

    mock_popen.assert_called_once()
    session_id = _generated_session_id(mock_popen.call_args.args[0])
    assert session_id != "sess-123"
    assert str(uuid.UUID(session_id)) == session_id
    loaded = load(tmp_path / "flan.toml")
    assert loaded.tasks[task.id].session_id == session_id


async def test_v_resume_keeps_recorded_id_with_generation_on(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """'Resume' runs the resume command and leaves the recorded ID alone."""
    _write_config(
        isolated_flan_config,
        actions={
            "ai": {
                "command": "vibe --session-id {session_id} {id}",
                "resume_command": "vibe --resume {session_id}",
                "terminal": False,
                "generate_session_id": True,
            }
        },
    )
    _, _, task = _project(tmp_path, session_id="sess-123")
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        await pilot.press("v")
        await pilot.pause()
        assert isinstance(app.screen, ResumeSessionModal)
        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.click("#resume")
            await pilot.pause()

    mock_popen.assert_called_once()
    assert mock_popen.call_args.args[0] == "vibe --resume sess-123"
    loaded = load(tmp_path / "flan.toml")
    assert loaded.tasks[task.id].session_id == "sess-123"


async def test_settings_checkbox_round_trips_generate_session_id(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """The settings checkbox persists generate_session_id via the Save button."""
    _write_config(
        isolated_flan_config,
        actions={"ai": {"command": "vibe {id}", "terminal": False}},
    )
    root = _root("peter")
    _write_flan(tmp_path / "flan.toml", [root])
    app = FlanApp(start=tmp_path)

    async with app.run_test(size=(140, 60)) as pilot:
        await pilot.pause(0.1)
        await pilot.press("S")
        await pilot.pause()
        assert isinstance(app.screen, SettingsModal)
        tabs = app.screen.query_one("#settings-tabs", TabbedContent)
        await pilot.click(tabs.get_tab("actions-pane"))
        await pilot.pause()
        checkbox = app.screen.query_one(
            "#action-ai-generate-session-id", Checkbox
        )
        assert checkbox.value is False
        checkbox.value = True
        await pilot.click("#save")
        await pilot.pause()

    saved = json.loads(isolated_flan_config.read_text())
    assert saved["actions"]["ai"]["generate_session_id"] is True
    assert get_actions()["ai"].generate_session_id is True
