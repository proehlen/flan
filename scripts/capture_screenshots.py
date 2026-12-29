"""Capture SVG screenshots of the Flan TUI for the README.

Creates a mock flan.toml with plausible project data, launches the app
headlessly via Textual's Pilot, and saves SVG screenshots of key views.

Usage:
    uv run python scripts/capture_screenshots.py
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# Ensure the flan package is importable
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from flan.app import FlanApp
from flan.model import (
    Agent,
    FlanFile,
    Node,
    NodeKind,
    Source,
    Task,
    TaskStatus,
    save,
)

OUTPUT_DIR = Path(__file__).parent.parent / "docs" / "screenshots"


def _uuid() -> str:
    return str(uuid.uuid4())


def _task(node_id: str, label: str, **kwargs) -> Task:
    """Helper to create a task with a fresh UUID."""
    return Task(id=_uuid(), node=node_id, label=label, **kwargs)


def create_mock_flan_file(path: Path) -> FlanFile:
    """Create a realistic mock flan file for a software project."""
    ff = FlanFile(path=path)

    # Agents
    for agent in [
        Agent(id="vibe", name="Vibe"),
        Agent(id="peter", name="Peter"),
        Agent(id="claude", name="Claude"),
    ]:
        ff.agents[agent.id] = agent

    # Root node
    root_id = _uuid()
    ff.nodes[root_id] = Node(id=root_id, kind=NodeKind.ROOT, label="my-project")

    # Virtual folders
    backend_id = _uuid()
    ff.nodes[backend_id] = Node(
        id=backend_id, kind=NodeKind.VIRTUAL, label="Backend", parent=root_id
    )

    frontend_id = _uuid()
    ff.nodes[frontend_id] = Node(
        id=frontend_id, kind=NodeKind.VIRTUAL, label="Frontend", parent=root_id
    )

    docs_id = _uuid()
    ff.nodes[docs_id] = Node(
        id=docs_id, kind=NodeKind.VIRTUAL, label="Documentation", parent=root_id
    )

    # Real folder (a subdirectory with its own code)
    api_id = _uuid()
    ff.nodes[api_id] = Node(
        id=api_id,
        kind=NodeKind.REAL,
        label="API Server",
        parent=backend_id,
        path="services/api",
        source=Source.INLINE,
    )

    # Subfolder under Backend
    db_id = _uuid()
    ff.nodes[db_id] = Node(
        id=db_id, kind=NodeKind.VIRTUAL, label="Database", parent=backend_id
    )

    now = datetime.now(timezone.utc)
    today = date.today()

    # --- Tasks under root ---
    t = _task(
        root_id,
        "Set up CI/CD pipeline",
        description="Configure GitHub Actions for automated testing and deployment.\n\n- Run pytest on every PR\n- Build and push Docker image on merge to main\n- Deploy to staging environment",
        status=TaskStatus.IMPLEMENTED,
        commit="a1b2c3d4e5f6",
        status_changed_at=now - timedelta(days=2),
        assignee="vibe",
    )
    ff.tasks[t.id] = t

    t = _task(
        root_id,
        "Write project README",
        description="Create a comprehensive README with screenshots, installation instructions, and usage examples.",
        status=TaskStatus.NEW,
        assignee="peter",
        target_date=today + timedelta(days=7),
    )
    ff.tasks[t.id] = t

    # --- Tasks under Backend ---
    t_design = _task(
        backend_id,
        "Design REST API endpoints",
        description="Define the API surface for the v1 release.\n\nEndpoints:\n- GET /api/tasks\n- POST /api/tasks\n- PATCH /api/tasks/:id\n- DELETE /api/tasks/:id",
        status=TaskStatus.COMPLETE,
        status_changed_at=now - timedelta(days=5),
        assignee="peter",
    )
    ff.tasks[t_design.id] = t_design

    t_auth = _task(
        backend_id,
        "Implement JWT authentication",
        description="Add token-based auth using JWT. Access tokens expire after 15 minutes, refresh tokens after 7 days.\n\nUses RS256 signing with key rotation support.",
        status=TaskStatus.IMPLEMENTED,
        commit="f7e8d9c0b1a2",
        status_changed_at=now - timedelta(days=1),
        assignee="vibe",
        depends_on=[t_design.id],
        target_date=today + timedelta(days=3),
    )
    ff.tasks[t_auth.id] = t_auth

    t = _task(
        backend_id,
        "Add rate limiting middleware",
        description="Protect the API from abuse with per-IP rate limiting. Use a token bucket algorithm with Redis backing.",
        status=TaskStatus.NEW,
        assignee="claude",
        depends_on=[t_auth.id],
        target_date=today + timedelta(days=14),
    )
    ff.tasks[t.id] = t

    t = _task(
        backend_id,
        "Write API integration tests",
        description="Cover all endpoints with integration tests using pytest and httpx.",
        status=TaskStatus.NEW,
        begin_date=today + timedelta(days=10),  # Deferred
    )
    ff.tasks[t.id] = t

    # --- Tasks under API Server (real folder) ---
    t = _task(
        api_id,
        "Set up FastAPI application skeleton",
        description="Create the basic FastAPI app with router structure and dependency injection.",
        status=TaskStatus.COMPLETE,
        status_changed_at=now - timedelta(days=7),
        assignee="peter",
    )
    ff.tasks[t.id] = t

    t = _task(
        api_id,
        "Add OpenAPI documentation",
        description="Configure automatic OpenAPI schema generation with examples.",
        status=TaskStatus.NEW,
        assignee="vibe",
    )
    ff.tasks[t.id] = t

    # --- Tasks under Database ---
    t = _task(
        db_id,
        "Design database schema",
        description="Model tasks, users, and projects tables with proper indexes.",
        status=TaskStatus.COMPLETE,
        status_changed_at=now - timedelta(days=10),
        assignee="peter",
    )
    ff.tasks[t.id] = t

    t = _task(
        db_id,
        "Write Alembic migrations",
        description="Create initial migration scripts for schema versioning.",
        status=TaskStatus.IMPLEMENTED,
        commit="b2c3d4e5f6a7",
        status_changed_at=now - timedelta(days=3),
        assignee="vibe",
    )
    ff.tasks[t.id] = t

    t = _task(
        db_id,
        "Set up connection pooling",
        status=TaskStatus.NEW,
        assignee="claude",
    )
    ff.tasks[t.id] = t

    # --- Tasks under Frontend ---
    t = _task(
        frontend_id,
        "Create React component library",
        description="Build reusable UI components with Storybook documentation.",
        status=TaskStatus.IMPLEMENTED,
        commit="c3d4e5f6a7b8",
        status_changed_at=now - timedelta(hours=12),
        assignee="vibe",
    )
    ff.tasks[t.id] = t

    t = _task(
        frontend_id,
        "Implement dark mode toggle",
        description="Add a theme switcher with system preference detection.",
        status=TaskStatus.NEW,
        target_date=today + timedelta(days=5),
    )
    ff.tasks[t.id] = t

    t = _task(
        frontend_id,
        "Set up E2E tests with Playwright",
        status=TaskStatus.NEW,
        begin_date=today + timedelta(days=21),  # Deferred
    )
    ff.tasks[t.id] = t

    # --- Tasks under Documentation ---
    t = _task(
        docs_id,
        "Write API reference docs",
        status=TaskStatus.NEW,
        assignee="peter",
    )
    ff.tasks[t.id] = t

    t = _task(
        docs_id,
        "Create architecture decision records",
        description="Document key technical decisions and their rationale.",
        status=TaskStatus.COMPLETE,
        status_changed_at=now - timedelta(days=14),
    )
    ff.tasks[t.id] = t

    save(ff)
    return ff


def _find_task_node(tree, label_substr: str):
    """Find a tree node whose data is a task with label containing substr."""
    def walk(node):
        yield node
        for child in node.children:
            yield from walk(child)

    for node in walk(tree.root):
        if node.data and node.data.is_task and label_substr in node.data.label:
            return node
    return None


async def capture_screenshots() -> None:
    """Launch the app headlessly and capture screenshots of key views."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    # Use a realistic-looking directory name for the mock project
    mock_dir = Path("/tmp/my-project")
    mock_dir.mkdir(parents=True, exist_ok=True)
    flan_path = mock_dir / "flan.toml"
    create_mock_flan_file(flan_path)

    app = FlanApp(start=mock_dir)
    app.title = "Flan"

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()

        # Expand all folders for a rich view
        tree = app.query_one("#tree")
        tree.root.expand()

        def expand_all(node):
            for child in node.children:
                if child.allow_expand:
                    child.expand()
                    expand_all(child)

        expand_all(tree.root)
        await pilot.pause()

        # Screenshot 1: Main tree view — fully expanded, root selected
        tree.move_cursor(tree.root)
        await pilot.pause()
        app.save_screenshot(filename="01-main-view.svg", path=str(OUTPUT_DIR))
        print(f"Saved {OUTPUT_DIR / '01-main-view.svg'}")

        # Screenshot 2: Select a task with rich detail (JWT auth task)
        task_node = _find_task_node(tree, "Implement JWT authentication")
        if task_node:
            tree.move_cursor(task_node)
            await pilot.pause()
        app.save_screenshot(filename="02-task-detail.svg", path=str(OUTPUT_DIR))
        print(f"Saved {OUTPUT_DIR / '02-task-detail.svg'}")

        # Screenshot 3: Help dialog
        await pilot.press("question_mark")
        await pilot.pause()
        app.save_screenshot(filename="03-help-dialog.svg", path=str(OUTPUT_DIR))
        print(f"Saved {OUTPUT_DIR / '03-help-dialog.svg'}")
        await pilot.press("escape")
        await pilot.pause()

        # Screenshot 4: Search dialog with results
        await pilot.press("slash")
        await pilot.pause()
        # Type a search query — results update live (debounced 150ms)
        await pilot.press(*"auth")
        # Wait for the debounce + search to complete
        await asyncio.sleep(0.5)
        await pilot.pause()
        app.save_screenshot(filename="04-search.svg", path=str(OUTPUT_DIR))
        print(f"Saved {OUTPUT_DIR / '04-search.svg'}")
        await pilot.press("escape")
        await pilot.pause()

    # Clean up mock directory
    import shutil
    shutil.rmtree(mock_dir, ignore_errors=True)

    # Convert SVGs to PNGs for universal README compatibility
    import subprocess
    for svg_path in sorted(OUTPUT_DIR.glob("*.svg")):
        png_path = svg_path.with_suffix(".png")
        subprocess.run(
            ["magick", str(svg_path), str(png_path)],
            check=True,
            capture_output=True,
        )
        print(f"Converted {png_path.name}")

    print(f"\nScreenshots saved to {OUTPUT_DIR}")


if __name__ == "__main__":
    asyncio.run(capture_screenshots())
