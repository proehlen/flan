"""Integration tests for configurable standard action keybindings."""

import json
import shlex
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from textual.widgets import Checkbox, Input, Label, TabbedContent
from textual.widgets._tree import TreeNode

from flan.app import FlanApp, FlanTree
from flan.model import FlanFile, Node, NodeKind, Source, Task, save
from flan.modals import AgentManagementModal, HelpModal, SettingsModal
from flan.view import ViewNode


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


def _write_config(
    path: Path,
    *,
    actions: dict | None = None,
    commands: list[dict] | None = None,
) -> None:
    config: dict = {"status_command": ""}
    if actions is not None:
        config["actions"] = actions
    if commands is not None:
        config["commands"] = commands
    path.write_text(json.dumps(config), encoding="utf-8")


async def _activate_settings_tab(pilot, pane_id: str) -> None:
    tabs = pilot.app.screen.query_one("#settings-tabs", TabbedContent)
    await pilot.click(tabs.get_tab(pane_id))
    await pilot.pause()
    assert tabs.active == pane_id


async def _click(pilot, selector: str) -> None:
    """Scroll a visible Settings target into view, then click it."""
    pilot.app.screen.query_one(selector).scroll_visible(
        animate=False, immediate=True
    )
    await pilot.pause()
    assert await pilot.click(selector), f"click did not land on {selector}"
    await pilot.pause()


def _project(tmp_path: Path) -> tuple[Node, Node, Task]:
    root = _root("peter")
    website = _real("website", root.id, "website")
    task = _task("Fix bug", website.id)
    _write_flan(tmp_path / "flan.toml", [root, website], [task])
    (tmp_path / "website").mkdir()
    return root, website, task


def _find_node(tree: FlanTree, predicate) -> TreeNode[ViewNode]:
    stack = [tree.root]
    while stack:
        node = stack.pop()
        if node.data is not None and predicate(node.data):
            return node
        stack.extend(node.children)
    raise AssertionError("node not found")


async def _select(pilot, tree: FlanTree, predicate) -> TreeNode[ViewNode]:
    node = _find_node(tree, predicate)
    ancestor = node.parent
    while ancestor is not None:
        ancestor.expand()
        ancestor = ancestor.parent
    await pilot.pause()
    tree.move_cursor(node)
    await pilot.pause()
    assert tree.cursor_node is node
    return node


@pytest.mark.parametrize(
    ("key", "label", "actions"),
    [
        ("g", "Git", None),
        ("v", "AI CLI", None),
        ("E", "File explorer", None),
        ("g", "Git", {"git": {"command": "   "}}),
    ],
)
async def test_unconfigured_standard_action_shows_toast(
    key: str,
    label: str,
    actions: dict | None,
    tmp_path: Path,
    isolated_flan_config: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_config(isolated_flan_config, actions=actions)
    _project(tmp_path)
    notifications: list[str] = []
    original_notify = FlanApp.notify

    def spy(self, message, **kwargs):
        notifications.append(str(message))
        return original_notify(self, message, **kwargs)

    monkeypatch.setattr(FlanApp, "notify", spy)
    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        with (
            patch("flan.app.open_terminal") as mock_open,
            patch("flan.app.subprocess.Popen") as mock_popen,
        ):
            await pilot.press(key)
            await pilot.pause()
            assert not isinstance(app.screen, AgentManagementModal)

    assert f"{label} not yet configured" in notifications
    mock_open.assert_not_called()
    mock_popen.assert_not_called()


@pytest.mark.parametrize(
    ("name", "key", "command", "expected_template", "close_on_exit"),
    [
        (
            "git",
            "g",
            "mygit --dir {path}",
            "mygit --dir {path}",
            True,
        ),
        (
            "ai",
            "v",
            "vibe '/flan please pick up {id}'",
            "vibe '/flan please pick up {id}'",
            True,
        ),
        (
            "explorer",
            "E",
            "yazi {path}",
            "yazi {path}",
            False,
        ),
    ],
)
async def test_standard_action_opens_terminal_with_expanded_command(
    name: str,
    key: str,
    command: str,
    expected_template: str,
    close_on_exit: bool,
    tmp_path: Path,
    isolated_flan_config: Path,
) -> None:
    _write_config(
        isolated_flan_config,
        actions={
            name: {
                "command": command,
                "terminal": True,
                "close_on_exit": close_on_exit,
            }
        },
    )
    _, _, task = _project(tmp_path)
    folder = (tmp_path / "website").resolve()
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda view: view.is_task)
        with patch("flan.app.open_terminal") as mock_open:
            await pilot.press(key)
            await pilot.pause()

    mock_open.assert_called_once()
    args, kwargs = mock_open.call_args
    expected = expected_template.format(
        id=task.id,
        short_id=task.id[:8],
        path=shlex.quote(str(folder)),
        label=shlex.quote("Fix bug"),
    )
    assert args[0] == folder
    assert kwargs["command"] == expected
    assert kwargs["close_on_exit"] is close_on_exit


async def test_standard_action_runs_detached_with_cwd(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    _write_config(
        isolated_flan_config,
        actions={
            "ai": {
                "command": "vibe {id} {label}",
                "terminal": False,
            }
        },
    )
    _, _, task = _project(tmp_path)
    folder = (tmp_path / "website").resolve()
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda view: view.is_task)
        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.press("v")
            await pilot.pause()

    mock_popen.assert_called_once()
    args, kwargs = mock_popen.call_args
    assert args[0] == f"vibe {task.id} {shlex.quote('Fix bug')}"
    assert kwargs["shell"] is True
    assert kwargs["cwd"] == str(folder)


async def test_custom_command_still_overrides_standard_action(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    _write_config(
        isolated_flan_config,
        actions={"git": {"command": "echo standard", "terminal": False}},
        commands=[{"key": "g", "command": "echo custom", "terminal": False}],
    )
    _project(tmp_path)
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.press("g")
            await pilot.pause()

    mock_popen.assert_called_once()
    assert mock_popen.call_args.args[0] == "echo custom"


async def test_standard_action_does_not_fire_while_modal_open(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    _write_config(
        isolated_flan_config,
        actions={"ai": {"command": "echo hi", "terminal": False}},
    )
    _project(tmp_path)
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        await pilot.press("question_mark")
        await pilot.pause()
        assert isinstance(app.screen, HelpModal)
        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.press("v")
            await pilot.pause()

        mock_popen.assert_not_called()
        assert isinstance(app.screen, HelpModal)


@pytest.mark.parametrize(
    ("key", "selector"),
    [
        ("g", "#action-git-command"),
        ("v", "#action-ai-command"),
        ("E", "#action-explorer-command"),
    ],
)
async def test_standard_keys_type_into_settings_inputs(
    key: str,
    selector: str,
    tmp_path: Path,
    isolated_flan_config: Path,
) -> None:
    _write_config(
        isolated_flan_config,
        actions={
            name: {"command": "echo should-not-run", "terminal": False}
            for name in ("git", "ai", "explorer")
        },
    )
    root = _root("peter")
    _write_flan(tmp_path / "flan.toml", [root])
    app = FlanApp(start=tmp_path)

    async with app.run_test(size=(140, 60)) as pilot:
        await pilot.pause(0.1)
        await pilot.press("S")
        await pilot.pause()
        assert isinstance(app.screen, SettingsModal)
        await _activate_settings_tab(pilot, "actions-pane")
        command_input = app.screen.query_one(selector, Input)
        command_input.focus()
        await pilot.pause()

        with (
            patch("flan.app.open_terminal") as mock_open,
            patch("flan.app.subprocess.Popen") as mock_popen,
        ):
            await pilot.press(key)
            await pilot.pause()

        assert command_input.value == key
        mock_open.assert_not_called()
        mock_popen.assert_not_called()


async def test_manage_agents_moves_to_ctrl_shift_a(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    _write_config(
        isolated_flan_config,
        commands=[{"key": "g", "command": "mygit", "terminal": True}],
    )
    root = _root("peter")
    _write_flan(tmp_path / "flan.toml", [root])
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        await pilot.press("ctrl+shift+a")
        await pilot.pause()
        assert isinstance(app.screen, AgentManagementModal)


async def test_settings_saves_standard_actions_and_applies_immediately(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    _write_config(
        isolated_flan_config,
        commands=[{"key": "x", "command": "echo custom", "terminal": False}],
    )
    _, _, task = _project(tmp_path)
    app = FlanApp(start=tmp_path)

    async with app.run_test(size=(140, 60)) as pilot:
        await pilot.pause(0.1)
        await pilot.press("S")
        await pilot.pause()
        assert isinstance(app.screen, SettingsModal)
        modal = app.screen
        await _activate_settings_tab(pilot, "actions-pane")

        modal.query_one("#action-git-command", Input).value = "mygit"
        modal.query_one("#action-git-close", Checkbox).value = True
        modal.query_one("#action-ai-command", Input).value = (
            "vibe '/flan please pick up {id}'"
        )
        modal.query_one("#action-ai-close", Checkbox).value = True
        modal.query_one("#action-explorer-command", Input).value = "yazi {path}"
        await _click(pilot, "#save")

        saved = json.loads(isolated_flan_config.read_text())
        assert saved["actions"] == {
            "git": {
                "command": "mygit",
                "terminal": True,
                "close_on_exit": True,
            },
            "ai": {
                "command": "vibe '/flan please pick up {id}'",
                "terminal": True,
                "close_on_exit": True,
            },
            "explorer": {
                "command": "yazi {path}",
                "terminal": True,
                "close_on_exit": False,
            },
        }
        assert saved["commands"][0]["command"] == "echo custom"
        assert app._actions["ai"].close_on_exit is True

        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda view: view.is_task)
        with patch("flan.app.open_terminal") as mock_open:
            await pilot.press("v")
            await pilot.pause()

    mock_open.assert_called_once()
    assert mock_open.call_args.kwargs["command"] == (
        f"vibe '/flan please pick up {task.id}'"
    )
    assert mock_open.call_args.kwargs["close_on_exit"] is True


async def test_removing_custom_override_reveals_standard_action(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    _write_config(
        isolated_flan_config,
        actions={"git": {"command": "echo standard", "terminal": False}},
        commands=[{"key": "g", "command": "echo custom", "terminal": False}],
    )
    root = _root("peter")
    _write_flan(tmp_path / "flan.toml", [root])
    app = FlanApp(start=tmp_path)

    async with app.run_test(size=(140, 60)) as pilot:
        await pilot.pause(0.1)
        await pilot.press("S")
        await pilot.pause()
        assert isinstance(app.screen, SettingsModal)
        await _activate_settings_tab(pilot, "commands-pane")
        await _click(pilot, "#delete")
        await _click(pilot, "#save")

        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.press("g")
            await pilot.pause()

    mock_popen.assert_called_once()
    assert mock_popen.call_args.args[0] == "echo standard"


async def test_settings_blank_command_removes_standard_action(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    _write_config(
        isolated_flan_config,
        actions={
            "git": {"command": "mygit"},
            "ai": {"command": "vibe {id}"},
        },
    )
    root = _root("peter")
    _write_flan(tmp_path / "flan.toml", [root])
    app = FlanApp(start=tmp_path)

    async with app.run_test(size=(140, 60)) as pilot:
        await pilot.pause(0.1)
        await pilot.press("S")
        await pilot.pause()
        assert isinstance(app.screen, SettingsModal)
        await _activate_settings_tab(pilot, "actions-pane")
        app.screen.query_one("#action-git-command", Input).value = ""
        await _click(pilot, "#save")

    saved = json.loads(isolated_flan_config.read_text())
    assert set(saved["actions"]) == {"ai"}
    assert set(app._actions) == {"ai"}


async def test_help_lists_standard_actions_and_new_agents_key(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    _write_config(isolated_flan_config)
    root = _root("peter")
    _write_flan(tmp_path / "flan.toml", [root])
    app = FlanApp(start=tmp_path)

    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        await pilot.press("question_mark")
        await pilot.pause()
        assert isinstance(app.screen, HelpModal)
        # Help entries are two-column rows: a .help-key Label and a
        # .help-desc Label inside a .help-row Horizontal container.
        rows = app.screen.query(".help-row")
        pairs = []
        for row in rows:
            key_label = row.query_one(".help-key", Label)
            desc_label = row.query_one(".help-desc", Label)
            pairs.append((str(key_label.content).strip(), str(desc_label.content)))

    def has_pair(key: str, desc_fragment: str) -> bool:
        return any(
            k == key and desc_fragment in d for k, d in pairs
        )

    assert has_pair("g", "Git command"), pairs
    assert has_pair("v", "AI CLI command"), pairs
    assert has_pair("E", "File explorer command"), pairs
    assert has_pair("Ctrl+Shift+A", "Manage agents"), pairs
    assert has_pair("A", "dependent on the selected task"), pairs
    assert has_pair("I", "Import tasks"), pairs
    assert not has_pair("g", "Manage agents"), pairs
    assert not has_pair("A", "Manage agents"), pairs


async def test_resume_row_checkboxes_mirror_ai_action_settings(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """The resume command row shows disabled checkboxes mirroring the AI action's.

    The resume command shares the AI action's terminal/close_on_exit settings
    (one pair per action, not per command). The resume row displays disabled
    checkboxes that reflect and track the main AI checkboxes.
    """
    _write_config(
        isolated_flan_config,
        actions={
            "ai": {
                "command": "vibe {id}",
                "resume_command": "vibe --resume {session_id}",
                "terminal": True,
                "close_on_exit": True,
            }
        },
    )
    root = _root("peter")
    _write_flan(tmp_path / "flan.toml", [root])
    app = FlanApp(start=tmp_path)

    async with app.run_test(size=(140, 60)) as pilot:
        await pilot.pause(0.1)
        await pilot.press("S")
        await pilot.pause()
        assert isinstance(app.screen, SettingsModal)
        modal = app.screen
        await _activate_settings_tab(pilot, "actions-pane")

        # Resume row checkboxes exist and are disabled.
        resume_terminal = modal.query_one("#action-ai-resume-terminal", Checkbox)
        resume_close = modal.query_one("#action-ai-resume-close", Checkbox)
        assert resume_terminal.disabled
        assert resume_close.disabled

        # They initialise to the stored AI action values.
        assert resume_terminal.value is True
        assert resume_close.value is True

        # Toggling the main AI checkboxes updates the mirrored resume ones.
        main_terminal = modal.query_one("#action-ai-terminal", Checkbox)
        main_close = modal.query_one("#action-ai-close", Checkbox)
        main_terminal.value = False
        await pilot.pause()
        assert resume_terminal.value is False
        assert resume_close.value is True  # unchanged

        main_close.value = False
        await pilot.pause()
        assert resume_close.value is False

        # Toggling back also propagates.
        main_terminal.value = True
        main_close.value = True
        await pilot.pause()
        assert resume_terminal.value is True
        assert resume_close.value is True


async def test_resume_row_checkboxes_default_when_unconfigured(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """With no AI action configured, resume mirrors show the defaults."""
    _write_config(isolated_flan_config)
    root = _root("peter")
    _write_flan(tmp_path / "flan.toml", [root])
    app = FlanApp(start=tmp_path)

    async with app.run_test(size=(140, 60)) as pilot:
        await pilot.pause(0.1)
        await pilot.press("S")
        await pilot.pause()
        assert isinstance(app.screen, SettingsModal)
        modal = app.screen
        await _activate_settings_tab(pilot, "actions-pane")

        resume_terminal = modal.query_one("#action-ai-resume-terminal", Checkbox)
        resume_close = modal.query_one("#action-ai-resume-close", Checkbox)
        assert resume_terminal.disabled
        assert resume_close.disabled
        # Defaults match the main AI row: terminal=True, close_on_exit=False.
        assert resume_terminal.value is True
        assert resume_close.value is False
