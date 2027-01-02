"""Tests for the CLI create and agents subcommands."""

import json
import uuid
from pathlib import Path

import pytest

from flan.cli import cli_main
from flan.model import load, new_file, save
from flan.operations import add_agent, add_task, add_virtual_folder


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A directory with a flan file: root + virtual folder, with agents."""
    proj = tmp_path / "proj"
    proj.mkdir()
    ff = new_file(proj / "flan.toml", "proj")
    add_agent(ff, "vibe", "Mistral Vibe")
    add_agent(ff, "claude", "Anthropic Claude")
    vf = add_virtual_folder(ff, ff.root.id, "Backend")
    add_task(ff, vf.id, "Existing task")
    save(ff)
    return proj


def run_cli(capsys: pytest.CaptureFixture, argv: list[str]) -> tuple[int, str, str]:
    code = cli_main(argv)
    out, err = capsys.readouterr()
    return code, out, err


# ---------------------------------------------------------------------------
# agents
# ---------------------------------------------------------------------------


def test_agents_lists_configured(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, out, _ = run_cli(capsys, ["agents", "--dir", str(project)])
    assert code == 0
    assert "vibe" in out
    assert "Mistral Vibe" in out
    assert "claude" in out
    assert "Anthropic Claude" in out


def test_agents_json(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, out, _ = run_cli(capsys, ["agents", "--dir", str(project), "--json"])
    assert code == 0
    data = json.loads(out)
    assert data["file"] == str(project / "flan.toml")
    ids = {a["id"] for a in data["agents"]}
    assert ids == {"vibe", "claude"}


def test_agents_empty(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    ff = new_file(proj / "flan.toml", "proj")
    save(ff)

    code, out, _ = run_cli(capsys, ["agents", "--dir", str(proj)])
    assert code == 0
    assert "No agents configured" in out


def test_agents_no_flan_file(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    code, _, err = run_cli(capsys, ["agents", "--dir", str(tmp_path)])
    assert code == 1
    assert "No flan.toml found" in err


# ---------------------------------------------------------------------------
# nodes
# ---------------------------------------------------------------------------


def test_nodes_lists_tree(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, out, _ = run_cli(capsys, ["nodes", "--dir", str(project)])
    assert code == 0
    assert "Flan file:" in out
    assert "Focus:" in out
    assert "proj" in out  # root label
    assert "Backend" in out  # virtual folder
    assert "◇" in out  # virtual marker


def test_nodes_shows_cwd_match(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, out, _ = run_cli(capsys, ["nodes", "--dir", str(project)])
    assert code == 0
    assert "(cwd matches here)" in out


def test_nodes_json(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, out, _ = run_cli(capsys, ["nodes", "--dir", str(project), "--json"])
    assert code == 0
    data = json.loads(out)
    assert data["file"] == str(project / "flan.toml")
    assert "matched_node" in data
    assert "nodes" in data
    labels = {n["label"] for n in data["nodes"]}
    assert "proj" in labels
    assert "Backend" in labels
    # Check node fields
    backend = next(n for n in data["nodes"] if n["label"] == "Backend")
    assert backend["kind"] == "virtual"
    assert backend["path"] is None
    assert "depth" in backend
    assert "short_id" in backend
    assert "parent_id" in backend


def test_nodes_shows_real_folder_path(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    sub = proj / "sub"
    sub.mkdir()
    ff = new_file(proj / "flan.toml", "proj")
    from flan.operations import add_real_folder
    add_real_folder(ff, ff.root.id, "Sub", sub)
    save(ff)

    code, out, _ = run_cli(capsys, ["nodes", "--dir", str(proj)])
    assert code == 0
    assert "📁" in out  # real folder marker
    assert "sub" in out  # path shown


def test_nodes_no_flan_file(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    code, _, err = run_cli(capsys, ["nodes", "--dir", str(tmp_path)])
    assert code == 1
    assert "No flan.toml found" in err


def test_nodes_nested_hierarchy(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    ff = new_file(proj / "flan.toml", "proj")
    parent = add_virtual_folder(ff, ff.root.id, "Parent")
    add_virtual_folder(ff, parent.id, "Child")
    save(ff)

    code, out, _ = run_cli(capsys, ["nodes", "--dir", str(proj)])
    assert code == 0
    assert "Parent" in out
    assert "Child" in out
    # Child should be indented under Parent
    lines = out.splitlines()
    parent_line = next(l for l in lines if "Parent" in l)
    child_line = next(l for l in lines if "Child" in l)
    # Child line should have more leading whitespace than parent
    parent_indent = len(parent_line) - len(parent_line.lstrip())
    child_indent = len(child_line) - len(child_line.lstrip())
    assert child_indent > parent_indent


# ---------------------------------------------------------------------------
# create — basic
# ---------------------------------------------------------------------------


def test_create_single_task(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, out, _ = run_cli(
        capsys,
        ["create", "--dir", str(project), "--tasks", '[{"label": "New task"}]'],
    )
    assert code == 0
    assert "Created 1 task" in out
    assert "New task" in out

    loaded = load(project / "flan.toml")
    labels = [t.label for t in loaded.tasks.values()]
    assert "New task" in labels


def test_create_multiple_tasks(project: Path, capsys: pytest.CaptureFixture) -> None:
    tasks_json = json.dumps([
        {"label": "Task A"},
        {"label": "Task B"},
        {"label": "Task C"},
    ])
    code, out, _ = run_cli(
        capsys,
        ["create", "--dir", str(project), "--tasks", tasks_json],
    )
    assert code == 0
    assert "Created 3 task" in out

    loaded = load(project / "flan.toml")
    labels = {t.label for t in loaded.tasks.values()}
    assert {"Task A", "Task B", "Task C"} <= labels


def test_create_with_description(project: Path, capsys: pytest.CaptureFixture) -> None:
    tasks_json = json.dumps([
        {"label": "Task", "description": "A detailed description"}
    ])
    code, _, _ = run_cli(
        capsys,
        ["create", "--dir", str(project), "--tasks", tasks_json],
    )
    assert code == 0

    loaded = load(project / "flan.toml")
    task = next(t for t in loaded.tasks.values() if t.label == "Task")
    assert task.description == "A detailed description"


def test_create_with_explicit_uuid(project: Path, capsys: pytest.CaptureFixture) -> None:
    task_uuid = str(uuid.uuid4())
    tasks_json = json.dumps([{"label": "Task", "uuid": task_uuid}])
    code, _, _ = run_cli(
        capsys,
        ["create", "--dir", str(project), "--tasks", tasks_json],
    )
    assert code == 0

    loaded = load(project / "flan.toml")
    assert task_uuid in loaded.tasks


def test_create_with_dependencies(project: Path, capsys: pytest.CaptureFixture) -> None:
    tasks_json = json.dumps([
        {"label": "First"},
        {"label": "Second", "depends_on": ["First"]},
    ])
    code, _, _ = run_cli(
        capsys,
        ["create", "--dir", str(project), "--tasks", tasks_json],
    )
    assert code == 0

    loaded = load(project / "flan.toml")
    first = next(t for t in loaded.tasks.values() if t.label == "First")
    second = next(t for t in loaded.tasks.values() if t.label == "Second")
    assert second.depends_on == [first.id]


def test_create_with_author_field(project: Path, capsys: pytest.CaptureFixture) -> None:
    tasks_json = json.dumps([{"label": "Task", "author": "vibe"}])
    code, _, _ = run_cli(
        capsys,
        ["create", "--dir", str(project), "--tasks", tasks_json],
    )
    assert code == 0

    loaded = load(project / "flan.toml")
    task = next(t for t in loaded.tasks.values() if t.label == "Task")
    assert task.author == "vibe"


def test_create_with_author_override(project: Path, capsys: pytest.CaptureFixture) -> None:
    tasks_json = json.dumps([{"label": "Task"}])
    code, _, _ = run_cli(
        capsys,
        ["create", "--dir", str(project), "--tasks", tasks_json, "--author", "claude"],
    )
    assert code == 0

    loaded = load(project / "flan.toml")
    task = next(t for t in loaded.tasks.values() if t.label == "Task")
    assert task.author == "claude"


def test_create_with_assignee_override(project: Path, capsys: pytest.CaptureFixture) -> None:
    tasks_json = json.dumps([{"label": "Task"}])
    code, _, _ = run_cli(
        capsys,
        ["create", "--dir", str(project), "--tasks", tasks_json, "--assignee", "vibe"],
    )
    assert code == 0

    loaded = load(project / "flan.toml")
    task = next(t for t in loaded.tasks.values() if t.label == "Task")
    assert task.assignee == "vibe"


def test_create_json_output(project: Path, capsys: pytest.CaptureFixture) -> None:
    tasks_json = json.dumps([{"label": "Task"}])
    code, out, _ = run_cli(
        capsys,
        ["create", "--dir", str(project), "--tasks", tasks_json, "--json"],
    )
    assert code == 0
    data = json.loads(out)
    assert data["file"] == str(project / "flan.toml")
    assert len(data["created"]) == 1
    assert data["created"][0]["label"] == "Task"


# ---------------------------------------------------------------------------
# create — target node
# ---------------------------------------------------------------------------


def test_create_targets_matched_node(project: Path, capsys: pytest.CaptureFixture) -> None:
    """Without --node, tasks go to the node matching the --dir directory."""
    ff = load(project / "flan.toml")
    backend = next(n for n in ff.nodes.values() if n.label == "Backend")

    # Create a real subdirectory for the Backend folder
    backend_dir = project / "backend"
    backend_dir.mkdir()

    # Re-save with the real folder
    from flan.operations import add_real_folder
    ff2 = load(project / "flan.toml")
    add_real_folder(ff2, ff2.root.id, "BackendReal", backend_dir)
    save(ff2)

    code, _, _ = run_cli(
        capsys,
        ["create", "--dir", str(backend_dir), "--tasks", '[{"label": "Sub task"}]'],
    )
    assert code == 0

    loaded = load(project / "flan.toml")
    task = next(t for t in loaded.tasks.values() if t.label == "Sub task")
    node = loaded.nodes[task.node]
    assert node.label == "BackendReal"


def test_create_with_node_prefix(project: Path, capsys: pytest.CaptureFixture) -> None:
    ff = load(project / "flan.toml")
    backend = next(n for n in ff.nodes.values() if n.label == "Backend")

    code, _, _ = run_cli(
        capsys,
        [
            "create",
            "--dir", str(project),
            "--tasks", '[{"label": "Targeted"}]',
            "--node", backend.id[:8],
        ],
    )
    assert code == 0

    loaded = load(project / "flan.toml")
    task = next(t for t in loaded.tasks.values() if t.label == "Targeted")
    assert task.node == backend.id


def test_create_unknown_node(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, _, err = run_cli(
        capsys,
        [
            "create",
            "--dir", str(project),
            "--tasks", '[{"label": "Task"}]',
            "--node", "deadbeef",
        ],
    )
    assert code == 1
    assert "No node matching" in err


# ---------------------------------------------------------------------------
# create — from file
# ---------------------------------------------------------------------------


def test_create_from_file(project: Path, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    tasks_file = tmp_path / "tasks.json"
    tasks_file.write_text(
        json.dumps([{"label": "From file"}]), encoding="utf-8"
    )

    code, out, _ = run_cli(
        capsys,
        ["create", "--dir", str(project), "--file", str(tasks_file)],
    )
    assert code == 0
    assert "From file" in out

    loaded = load(project / "flan.toml")
    labels = [t.label for t in loaded.tasks.values()]
    assert "From file" in labels


def test_create_missing_file(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, _, err = run_cli(
        capsys,
        ["create", "--dir", str(project), "--file", "/nonexistent/tasks.json"],
    )
    assert code == 1
    assert "Cannot read" in err


# ---------------------------------------------------------------------------
# create — errors
# ---------------------------------------------------------------------------


def test_create_no_input(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, _, err = run_cli(capsys, ["create", "--dir", str(project)])
    assert code == 1
    assert "Either --file or --json" in err


def test_create_invalid_json(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, _, err = run_cli(
        capsys,
        ["create", "--dir", str(project), "--tasks", "not valid json"],
    )
    assert code == 1
    assert "Invalid JSON" in err


def test_create_missing_label(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, _, err = run_cli(
        capsys,
        ["create", "--dir", str(project), "--tasks", '[{"description": "no label"}]'],
    )
    assert code == 1
    assert "label" in err


def test_create_empty_array(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, _, err = run_cli(
        capsys,
        ["create", "--dir", str(project), "--tasks", "[]"],
    )
    assert code == 1
    assert "No tasks to create" in err


def test_create_unresolvable_dependency(project: Path, capsys: pytest.CaptureFixture) -> None:
    tasks_json = json.dumps([
        {"label": "Task", "depends_on": ["Nonexistent"]},
    ])
    code, _, err = run_cli(
        capsys,
        ["create", "--dir", str(project), "--tasks", tasks_json],
    )
    assert code == 1
    assert "not found" in err


def test_create_uuid_collision(project: Path, capsys: pytest.CaptureFixture) -> None:
    ff = load(project / "flan.toml")
    existing = next(iter(ff.tasks.values()))

    tasks_json = json.dumps([
        {"label": "Duplicate", "uuid": existing.id},
    ])
    code, _, err = run_cli(
        capsys,
        ["create", "--dir", str(project), "--tasks", tasks_json],
    )
    assert code == 1
    assert "collides" in err


def test_create_no_flan_file(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    code, _, err = run_cli(
        capsys,
        ["create", "--dir", str(tmp_path), "--tasks", '[{"label": "Task"}]'],
    )
    assert code == 1
    assert "No flan.toml found" in err
