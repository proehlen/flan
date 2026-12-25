"""Integration tests for user-defined command keybindings (config "commands").

Covers binding registration, the custom-wins override rule, the modal
guard (custom keys must not swallow dialog input), placeholder
expansion at dispatch, and the Settings dialog flow.
"""

import json
import shlex
import time
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from textual.widgets import Checkbox, Input, Static, TabbedContent
from textual.widgets._tree import TreeNode

from flan.app import FlanApp, FlanTree
from flan.model import FlanFile, Node, NodeKind, Source, Task, save
from flan.modals import HelpModal, SettingsModal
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


def _find_node(tree: FlanTree, predicate) -> TreeNode[ViewNode]:
    stack = [tree.root]
    while stack:
        node = stack.pop()
        if node.data is not None and predicate(node.data):
            return node
        stack.extend(node.children)
    raise AssertionError("node not found")


async def _select(pilot, tree: FlanTree, predicate) -> TreeNode[ViewNode]:
    """Expand the node's ancestors (so it is rendered) and move the cursor."""
    node = _find_node(tree, predicate)
    ancestor = node.parent
    while ancestor is not None:
        ancestor.expand()
        ancestor = ancestor.parent
    await pilot.pause()  # let the expansion re-line the tree
    tree.move_cursor(node)
    await pilot.pause()
    assert tree.cursor_node is node, (
        f"cursor did not move to {node.data.label!r}: "
        f"at {tree.cursor_node.data.label if tree.cursor_node and tree.cursor_node.data else None!r}"
    )
    return node


def _write_commands(config: Path, commands: list[dict]) -> None:
    config.write_text(
        json.dumps({"status_command": "", "commands": commands}), encoding="utf-8"
    )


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
    """Root + real folder 'website' + one task inside it."""
    root = _root("peter")
    website = _real("website", root.id, "website")
    task = _task("Fix bug", website.id)
    _write_flan(tmp_path / "flan.toml", [root, website], [task])
    (tmp_path / "website").mkdir()
    return root, website, task


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


async def test_custom_key_opens_terminal_with_expanded_command(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """Pressing the custom key opens a terminal running the expanded command."""
    _write_commands(
        isolated_flan_config,
        [
            {
                "key": "v",
                "command": "vibe pick up {id} in {path}",
                "terminal": True,
                "description": "Vibe",
            }
        ],
    )
    _, _, task = _project(tmp_path)
    folder = (tmp_path / "website").resolve()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task and v.label == "Fix bug")
        await pilot.pause()

        with patch("flan.app.open_terminal") as mock_open:
            await pilot.press("v")
            await pilot.pause()

        mock_open.assert_called_once()
        args, kwargs = mock_open.call_args
        assert args[0] == folder
        assert kwargs["command"] == (
            f"vibe pick up {task.id} in {shlex.quote(str(folder))}"
        )
        assert kwargs["close_on_exit"] is False


async def test_custom_key_close_on_exit_passed_to_open_terminal(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """close_on_exit: true is forwarded to open_terminal."""
    _write_commands(
        isolated_flan_config,
        [
            {
                "key": "v",
                "command": "vibe pick up {id}",
                "terminal": True,
                "close_on_exit": True,
                "description": "Vibe (close after)",
            }
        ],
    )
    _, _, task = _project(tmp_path)
    folder = (tmp_path / "website").resolve()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        await pilot.pause()

        with patch("flan.app.open_terminal") as mock_open:
            await pilot.press("v")
            await pilot.pause()

        mock_open.assert_called_once()
        args, kwargs = mock_open.call_args
        assert args[0] == folder
        assert kwargs["command"] == f"vibe pick up {task.id}"
        assert kwargs["close_on_exit"] is True


async def test_custom_key_overrides_builtin_open_terminal(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """A custom binding on 'o' wins over the built-in open-terminal action."""
    _write_commands(
        isolated_flan_config,
        [{"key": "o", "command": "echo custom {id}", "terminal": True}],
    )
    _, _, task = _project(tmp_path)

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        await pilot.pause()

        with patch("flan.app.open_terminal") as mock_open:
            await pilot.press("o")
            await pilot.pause()

        # The built-in would call open_terminal(path) with no command;
        # the custom binding passes the expanded command instead.
        mock_open.assert_called_once()
        assert mock_open.call_args.kwargs["command"] == f"echo custom {task.id}"


async def test_custom_key_overrides_tree_navigation(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """A custom binding on 'j' wins over the focused tree's cursor-down."""
    _write_commands(
        isolated_flan_config,
        [{"key": "j", "command": "echo hi", "terminal": False}],
    )
    root, _, _ = _project(tmp_path)

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        tree.move_cursor(tree.root)
        await pilot.pause()

        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.press("j")
            await pilot.pause()

        mock_popen.assert_called_once()
        _, kwargs = mock_popen.call_args
        assert kwargs["shell"] is True
        assert kwargs["cwd"] == str(tmp_path.resolve())
        # The cursor did not move: the tree never saw the key.
        assert tree.cursor_node is tree.root
        assert tree.cursor_node.data.id == root.id


async def test_terminal_false_runs_detached_with_cwd(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """terminal: false runs the command directly with cwd={path}."""
    _write_commands(
        isolated_flan_config,
        [{"key": "v", "command": "echo {short_id} {label}", "terminal": False}],
    )
    _, _, task = _project(tmp_path)
    folder = (tmp_path / "website").resolve()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        await pilot.pause()

        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.press("v")
            await pilot.pause()

        mock_popen.assert_called_once()
        args, kwargs = mock_popen.call_args
        assert args[0] == f"echo {task.id[:8]} {shlex.quote('Fix bug')}"
        assert kwargs["shell"] is True
        assert kwargs["cwd"] == str(folder)


# ---------------------------------------------------------------------------
# Modal guard
# ---------------------------------------------------------------------------


async def test_custom_key_not_triggered_while_modal_open(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """With a modal open, the custom key passes through instead of firing."""
    _write_commands(
        isolated_flan_config,
        [{"key": "v", "command": "echo hi", "terminal": False}],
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


async def test_help_lists_custom_commands(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """The help dialog lists the user's custom command bindings."""
    _write_commands(
        isolated_flan_config,
        [
            {
                "key": "v",
                "command": "echo hi",
                "terminal": False,
                "description": "Say hi",
            }
        ],
    )
    _project(tmp_path)

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        await pilot.press("question_mark")
        await pilot.pause()
        assert isinstance(app.screen, HelpModal)
        statics = [str(s.content) for s in app.screen.query(Static)]
        assert any("Say hi" in content for content in statics)
        assert any("Custom commands" in content for content in statics)


async def test_help_dialog_nothing_clipped(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """Regression: the whole dialog scrolls, so no content is ever clipped.

    Previously a fixed-height scroll area nested in a height-capped dialog
    clipped the bottom hint line at every terminal size and hid the last
    help section (General, with the S binding) below the fold.
    """
    from textual.containers import VerticalScroll
    from textual.widgets import Label

    root = _root("peter")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.1)
        await pilot.press("question_mark")
        await pilot.pause()
        dialog = app.screen.query_one("#dialog", VerticalScroll)
        assert app.screen.focused is dialog  # keyboard scrolling works

        def fully_inside(widget) -> bool:
            w, d = widget.region, dialog.region
            return w.y >= d.y and w.y + w.height <= d.y + d.height

        # At the top, the title is fully visible.
        assert fully_inside(app.screen.query_one("#title", Label))

        # Scroll to the bottom: the hint line and the General section
        # (with the S binding) are fully visible.
        await pilot.press("end")
        await pilot.pause()
        assert dialog.scroll_y > 0  # content genuinely overflows at 40 rows
        assert fully_inside(app.screen.query_one("#hint", Label))
        assert any(
            "Settings (status" in str(s.content) and fully_inside(s)
            for s in app.screen.query(Static)
        )


async def test_custom_letter_key_types_into_modal_input(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """A bound letter typed into a focused modal Input reaches the input."""
    _write_commands(
        isolated_flan_config,
        [{"key": "v", "command": "echo hi", "terminal": False}],
    )
    _project(tmp_path)

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        await pilot.press("S")
        await pilot.pause()
        assert isinstance(app.screen, SettingsModal)

        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.press("v")
            await pilot.pause()

        mock_popen.assert_not_called()
        assert app.screen.query_one("#command", Input).value == "v"


# ---------------------------------------------------------------------------
# Startup notification for shadowed built-ins
# ---------------------------------------------------------------------------


async def test_shadowed_builtin_keys_notify_at_startup(
    tmp_path: Path, isolated_flan_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Overriding built-in keys produces a startup warning naming them."""
    _write_commands(
        isolated_flan_config,
        [
            {"key": "o", "command": "echo a", "terminal": False},
            {"key": "j", "command": "echo b", "terminal": False},
            {"key": "v", "command": "echo c", "terminal": False},
        ],
    )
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

    expected = "Custom command keys override built-in bindings: j, o, v"
    assert any(expected in message for message in notifications)


# ---------------------------------------------------------------------------
# Settings dialog flow
# ---------------------------------------------------------------------------


async def test_settings_dialog_adds_command(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """Adding a command in the Settings dialog persists and binds it."""
    root = _root("peter")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(140, 60)) as pilot:
        await pilot.pause(0.1)
        await pilot.press("S")
        await pilot.pause()
        assert isinstance(app.screen, SettingsModal)
        modal = app.screen
        await _activate_settings_tab(pilot, "commands-pane")

        await _click(pilot, "#add")
        modal.query_one("#form-key", Input).value = "v"
        modal.query_one("#form-command", Input).value = "vibe pick up {id}"
        modal.query_one("#form-description", Input).value = "Vibe"
        modal.query_one("#form-close-on-exit", Checkbox).value = True
        await _click(pilot, "#form-save")
        await _click(pilot, "#save")

        saved = json.loads(isolated_flan_config.read_text())
        assert saved["commands"] == [
            {
                "key": "v",
                "command": "vibe pick up {id}",
                "terminal": True,
                "description": "Vibe",
                "close_on_exit": True,
            }
        ]
        assert [c.key for c in app._custom_commands] == ["v"]
        assert app._custom_commands[0].close_on_exit is True

        # The new binding works without a restart.
        with patch("flan.app.open_terminal") as mock_open:
            await pilot.press("v")
            await pilot.pause()
        mock_open.assert_called_once()
        assert mock_open.call_args.kwargs["command"] == f"vibe pick up {root.id}"
        assert mock_open.call_args.kwargs["close_on_exit"] is True


async def test_settings_dialog_rejects_duplicate_key(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """The entry form refuses a key that is already assigned."""
    _write_commands(
        isolated_flan_config,
        [{"key": "v", "command": "echo one", "terminal": False}],
    )
    root = _root("peter")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(140, 60)) as pilot:
        await pilot.pause(0.1)
        await pilot.press("S")
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, SettingsModal)
        await _activate_settings_tab(pilot, "commands-pane")

        await _click(pilot, "#add")
        modal.query_one("#form-key", Input).value = "v"
        modal.query_one("#form-command", Input).value = "echo two"
        await _click(pilot, "#form-save")

        # Still editing: the form stays open with the error, nothing added.
        assert modal.query_one("#form").display
        error = modal.query_one("#form-error")
        assert "already assigned" in str(error.content)
        assert len(modal._commands) == 1

        await _click(pilot, "#cancel")


async def test_settings_dialog_deletes_command(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """Deleting a command in Settings removes the key and its binding."""
    _write_commands(
        isolated_flan_config,
        [{"key": "v", "command": "echo hi", "terminal": False}],
    )
    root = _root("peter")
    _write_flan(tmp_path / "flan.toml", [root])

    app = FlanApp(start=tmp_path)
    async with app.run_test(size=(140, 60)) as pilot:
        await pilot.pause(0.1)
        assert [c.key for c in app._custom_commands] == ["v"]

        await pilot.press("S")
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, SettingsModal)
        await _activate_settings_tab(pilot, "commands-pane")
        await _click(pilot, "#delete")
        await _click(pilot, "#save")

        saved = json.loads(isolated_flan_config.read_text())
        assert "commands" not in saved
        assert app._custom_commands == []

        with patch("flan.app.subprocess.Popen") as mock_popen:
            await pilot.press("v")
            await pilot.pause()
        mock_popen.assert_not_called()


# ---------------------------------------------------------------------------
# End-to-end (real subprocesses, no mocks)
# ---------------------------------------------------------------------------


async def _wait_for(pilot, path: Path, timeout: float = 5.0) -> None:
    """Pause until ``path`` exists (real spawned processes)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        await pilot.pause(0.05)
    raise AssertionError(f"{path} did not appear within {timeout}s")


async def test_end_to_end_detached_command(
    tmp_path: Path, isolated_flan_config: Path
) -> None:
    """terminal: false really spawns the command with cwd={path}."""
    _write_commands(
        isolated_flan_config,
        [{"key": "v", "command": "touch ran-{short_id}.txt", "terminal": False}],
    )
    _, _, task = _project(tmp_path)
    folder = (tmp_path / "website").resolve()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        await pilot.press("v")
        marker = folder / f"ran-{task.id[:8]}.txt"
        await _wait_for(pilot, marker)


async def test_end_to_end_terminal_launch(
    tmp_path: Path, isolated_flan_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """terminal: true really launches the detected terminal with the command.

    A fake terminal executable records its argv instead of opening a
    window, verifying the whole detect → build → spawn pipeline.
    """
    log = tmp_path / "terminal-argv.txt"
    fake_term = tmp_path / "fake-term"
    fake_term.write_text(
        "#!/bin/sh\nprintf '%s\\n' \"$@\" > " + str(log) + "\n", encoding="utf-8"
    )
    fake_term.chmod(0o755)
    monkeypatch.setenv("TERMINAL", str(fake_term))

    _write_commands(
        isolated_flan_config,
        [{"key": "v", "command": "echo hello {id}", "terminal": True}],
    )
    _, _, task = _project(tmp_path)
    folder = (tmp_path / "website").resolve()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        await pilot.press("v")
        await _wait_for(pilot, log)

    argv = log.read_text(encoding="utf-8").splitlines()
    # Unknown terminals use the shell-wrapped style:
    # fake-term -e sh -c 'cd <folder> && <command>; exec $SHELL'
    assert argv[:3] == ["-e", "sh", "-c"]
    script = argv[3]
    assert script.startswith(f"cd {shlex.quote(str(folder))} && echo hello {task.id}")
    assert "; exec " in script


async def test_end_to_end_terminal_launch_close_on_exit(
    tmp_path: Path, isolated_flan_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """close_on_exit: true omits '; exec $SHELL' from the terminal script."""
    log = tmp_path / "terminal-argv.txt"
    fake_term = tmp_path / "fake-term"
    fake_term.write_text(
        "#!/bin/sh\nprintf '%s\\n' \"$@\" > " + str(log) + "\n", encoding="utf-8"
    )
    fake_term.chmod(0o755)
    monkeypatch.setenv("TERMINAL", str(fake_term))

    _write_commands(
        isolated_flan_config,
        [
            {
                "key": "v",
                "command": "echo hello {id}",
                "terminal": True,
                "close_on_exit": True,
            }
        ],
    )
    _, _, task = _project(tmp_path)
    folder = (tmp_path / "website").resolve()

    app = FlanApp(start=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause(0.1)
        tree = app.query_one("#tree", FlanTree)
        await _select(pilot, tree, lambda v: v.is_task)
        await pilot.press("v")
        await _wait_for(pilot, log)

    argv = log.read_text(encoding="utf-8").splitlines()
    assert argv[:3] == ["-e", "sh", "-c"]
    script = argv[3]
    assert script.startswith(f"cd {shlex.quote(str(folder))} && echo hello {task.id}")
    assert "; exec " not in script
    assert script.endswith(f"echo hello {task.id}")
