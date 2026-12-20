"""Minimal Textual application shell for Flan.

Placeholder UI until the flan file model and tree rendering land.
"""

from textual.app import App, ComposeResult
from textual.widgets import Label


class FlanApp(App):
    """Flan TUI."""

    def compose(self) -> ComposeResult:
        yield Label("Flan")


def main() -> None:
    """Run the Flan application."""
    FlanApp().run()
