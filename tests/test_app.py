"""Smoke tests for the Flan application shell."""

from textual.widgets import Label

from flan.app import FlanApp


async def test_app_renders_placeholder() -> None:
    app = FlanApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        label = app.query_one(Label)
        assert label is not None
