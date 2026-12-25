"""Layout regression tests for the tabbed Settings dialog."""

import uuid
from pathlib import Path

from textual.containers import VerticalScroll
from textual.widgets import Input, TabbedContent

from flan.app import FlanApp
from flan.model import FlanFile, Node, NodeKind, save
from flan.modals import SettingsModal


def _write_root(tmp_path: Path) -> None:
    root = Node(id=str(uuid.uuid4()), kind=NodeKind.ROOT, label="root")
    flan_file = FlanFile(path=tmp_path / "flan.toml")
    flan_file.nodes[root.id] = root
    save(flan_file)


async def _activate_tab(pilot, pane_id: str) -> TabbedContent:
    tabs = pilot.app.screen.query_one("#settings-tabs", TabbedContent)
    await pilot.click(tabs.get_tab(pane_id))
    await pilot.pause()
    assert tabs.active == pane_id
    return tabs


def _assert_buttons_visible(app: FlanApp) -> None:
    buttons = app.screen.query_one("#buttons")
    assert buttons.display
    assert buttons.region.y >= 0
    assert buttons.region.y + buttons.region.height <= app.screen.size.height


async def test_settings_is_wider_with_three_tabs_and_wrapped_text(
    tmp_path: Path,
) -> None:
    _write_root(tmp_path)
    app = FlanApp(start=tmp_path)

    async with app.run_test(size=(140, 60)) as pilot:
        await pilot.pause(0.1)
        await pilot.press("S")
        await pilot.pause()
        assert isinstance(app.screen, SettingsModal)

        dialog = app.screen.query_one("#dialog")
        assert dialog.region.width == 96
        assert dialog.region.width > 72
        _assert_buttons_visible(app)

        tabs = app.screen.query_one("#settings-tabs", TabbedContent)
        assert tabs.tab_count == 3
        assert tabs.active == "status-pane"
        assert app.screen.focused == app.screen.query_one("#command", Input)

        # Long explanatory text wraps instead of being clipped to one line.
        assert app.screen.query_one("#hint").region.height > 1
        assert app.screen.query_one("#default-command").region.height > 1

        for pane_id in ("status-pane", "actions-pane", "commands-pane"):
            await _activate_tab(pilot, pane_id)
            for other_id in ("status-pane", "actions-pane", "commands-pane"):
                assert tabs.get_pane(other_id).display is (other_id == pane_id)
            _assert_buttons_visible(app)


async def test_settings_width_is_capped_on_narrow_terminals(
    tmp_path: Path,
) -> None:
    _write_root(tmp_path)
    app = FlanApp(start=tmp_path)

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause(0.1)
        await pilot.press("S")
        await pilot.pause()
        assert isinstance(app.screen, SettingsModal)

        dialog = app.screen.query_one("#dialog")
        assert dialog.region.width == 76  # 95% of the 80-column screen
        _assert_buttons_visible(app)

        tabs = app.screen.query_one("#settings-tabs", TabbedContent)
        for pane_id in ("status-pane", "actions-pane", "commands-pane"):
            await _activate_tab(pilot, pane_id)
            tab_region = tabs.get_tab(pane_id).region
            assert tab_region.x >= dialog.region.x
            assert tab_region.x + tab_region.width <= (
                dialog.region.x + dialog.region.width
            )
            _assert_buttons_visible(app)


async def test_standard_actions_pane_scrolls_independently(
    tmp_path: Path,
) -> None:
    _write_root(tmp_path)
    app = FlanApp(start=tmp_path)

    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause(0.1)
        await pilot.press("S")
        await pilot.pause()
        assert isinstance(app.screen, SettingsModal)
        tabs = await _activate_tab(pilot, "actions-pane")
        actions_scroll = tabs.get_pane("actions-pane").query_one(VerticalScroll)
        status_scroll = tabs.get_pane("status-pane").query_one(VerticalScroll)
        buttons_region = app.screen.query_one("#buttons").region

        actions_scroll.focus()
        await pilot.pause()
        await pilot.press("end")
        await pilot.pause()

        assert actions_scroll.scroll_y > 0
        assert status_scroll.scroll_y == 0
        assert app.screen.query_one("#buttons").region == buttons_region
        _assert_buttons_visible(app)


async def test_custom_command_form_scrolls_with_buttons_visible(
    tmp_path: Path,
) -> None:
    _write_root(tmp_path)
    app = FlanApp(start=tmp_path)

    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause(0.1)
        await pilot.press("S")
        await pilot.pause()
        assert isinstance(app.screen, SettingsModal)
        tabs = await _activate_tab(pilot, "commands-pane")
        await pilot.click("#add")
        await pilot.pause()
        assert app.screen.query_one("#form").display

        commands_scroll = tabs.get_pane("commands-pane").query_one(VerticalScroll)
        commands_scroll.focus()
        await pilot.pause()
        await pilot.press("end")
        await pilot.pause()

        assert commands_scroll.scroll_y > 0
        _assert_buttons_visible(app)
