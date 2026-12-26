"""Tests for the agent-facing CLI (list/show/implement/restart)."""

import json
import uuid
from pathlib import Path

import pytest

from flan.cli import cli_main
from flan.model import TaskStatus, load, new_file, save
from flan.operations import add_real_folder, add_task, add_virtual_folder


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A directory with a flan file: root task + virtual folder with a task."""
    proj = tmp_path / "proj"
    proj.mkdir()
    ff = new_file(proj / "flan.toml", "proj")
    vf = add_virtual_folder(ff, ff.root.id, "Backend")
    add_task(ff, vf.id, "Fix login bug", description="Users cannot log in")
    add_task(ff, ff.root.id, "Write docs")
    save(ff)
    return proj


def run_cli(capsys: pytest.CaptureFixture, argv: list[str]) -> tuple[int, str, str]:
    code = cli_main(argv)
    out, err = capsys.readouterr()
    return code, out, err


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


def test_list_shows_tasks(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, out, _ = run_cli(capsys, ["list", "--dir", str(project)])
    assert code == 0
    assert "Fix login bug" in out
    assert "Write docs" in out
    assert f"Flan file: {project / 'flan.toml'}" in out


def test_list_json(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, out, _ = run_cli(capsys, ["list", "--dir", str(project), "--json"])
    assert code == 0
    data = json.loads(out)
    assert data["file"] == str(project / "flan.toml")
    labels = {t["label"] for t in data["tasks"]}
    assert labels == {"Fix login bug", "Write docs"}
    task = next(t for t in data["tasks"] if t["label"] == "Fix login bug")
    assert task["status"] == "new"
    assert task["commit"] is None
    assert task["node_label"] == "Backend"
    assert len(task["short_id"]) == 8


def test_list_focuses_matched_node_subtree(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """From a real subfolder, list defaults to that node's subtree."""
    proj = tmp_path / "proj"
    sub = proj / "sub"
    sub.mkdir(parents=True)
    ff = new_file(proj / "flan.toml", "proj")
    real = add_real_folder(ff, ff.root.id, "Sub", sub)
    add_task(ff, real.id, "Sub task")
    add_task(ff, ff.root.id, "Root task")
    save(ff)

    code, out, _ = run_cli(capsys, ["list", "--dir", str(sub)])
    assert code == 0
    assert "Sub task" in out
    assert "Root task" not in out

    code, out, _ = run_cli(capsys, ["list", "--dir", str(sub), "--all"])
    assert code == 0
    assert "Root task" in out


def test_list_status_filter(project: Path, capsys: pytest.CaptureFixture) -> None:
    ff = load(project / "flan.toml")
    task = next(t for t in ff.tasks.values() if t.label == "Fix login bug")
    assert cli_main(["implement", task.id[:8], "abc123", "--dir", str(project)]) == 0
    capsys.readouterr()

    code, out, _ = run_cli(capsys, ["list", "--dir", str(project), "--status", "implemented"])
    assert code == 0
    assert "Fix login bug" in out
    assert "Write docs" not in out

    code, out, _ = run_cli(capsys, ["list", "--dir", str(project), "--status", "new"])
    assert code == 0
    assert "Write docs" in out
    assert "Fix login bug" not in out


def test_list_no_flan_file(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    code, _, err = run_cli(capsys, ["list", "--dir", str(tmp_path)])
    assert code == 1
    assert "No flan.toml found" in err


# ---------------------------------------------------------------------------
# show
# ---------------------------------------------------------------------------


def test_show_full_detail(project: Path, capsys: pytest.CaptureFixture) -> None:
    ff = load(project / "flan.toml")
    task = next(t for t in ff.tasks.values() if t.label == "Fix login bug")

    code, out, _ = run_cli(capsys, ["show", task.id[:8], "--dir", str(project)])
    assert code == 0
    assert task.id in out
    assert "Fix login bug" in out
    assert "Status:         new" in out
    assert "Users cannot log in" in out


def test_show_json(project: Path, capsys: pytest.CaptureFixture) -> None:
    ff = load(project / "flan.toml")
    task = next(t for t in ff.tasks.values() if t.label == "Write docs")

    code, out, _ = run_cli(capsys, ["show", task.id, "--dir", str(project), "--json"])
    assert code == 0
    data = json.loads(out)
    assert data["id"] == task.id
    assert data["label"] == "Write docs"


def test_show_unknown_id(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, _, err = run_cli(capsys, ["show", "deadbeef", "--dir", str(project)])
    assert code == 1
    assert "No task matching" in err


def test_show_ambiguous_prefix(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    ff = new_file(proj / "flan.toml", "proj")
    # Two tasks with deliberately colliding prefixes
    from flan.model import Task

    for suffix in ("aaaa0000-0000-0000-0000-000000000001", "aaaa1111-1111-1111-1111-111111111111"):
        tid = f"aaaaaaaa-{suffix}"
        ff.tasks[tid] = Task(id=tid, node=ff.root.id, label=f"Task {suffix[:4]}")
    save(ff)

    code, _, err = run_cli(capsys, ["show", "aaaaaaaa", "--dir", str(proj)])
    assert code == 1
    assert "Ambiguous" in err


# ---------------------------------------------------------------------------
# implement / restart
# ---------------------------------------------------------------------------


def test_implement_records_status_and_commit(
    project: Path, capsys: pytest.CaptureFixture
) -> None:
    ff = load(project / "flan.toml")
    task = next(t for t in ff.tasks.values() if t.label == "Fix login bug")

    code, out, _ = run_cli(
        capsys, ["implement", task.id[:8], "deadbeefcafe", "--dir", str(project)]
    )
    assert code == 0
    assert "implemented" in out

    loaded = load(project / "flan.toml")
    updated = loaded.tasks[task.id]
    assert updated.status == TaskStatus.IMPLEMENTED
    assert updated.commit == "deadbeefcafe"


def test_implement_unknown_id(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, _, err = run_cli(
        capsys, ["implement", "deadbeef", "abc123", "--dir", str(project)]
    )
    assert code == 1
    assert "No task matching" in err
    # File untouched
    loaded = load(project / "flan.toml")
    assert all(t.status == TaskStatus.NEW for t in loaded.tasks.values())


def test_restart_preserves_status_and_commit(
    project: Path, capsys: pytest.CaptureFixture
) -> None:
    ff = load(project / "flan.toml")
    task = next(t for t in ff.tasks.values() if t.label == "Fix login bug")
    assert cli_main(["implement", task.id[:8], "abc123", "--dir", str(project)]) == 0
    capsys.readouterr()

    code, out, _ = run_cli(capsys, ["restart", task.id[:8], "--dir", str(project)])
    assert code == 0

    loaded = load(project / "flan.toml")
    updated = loaded.tasks[task.id]
    assert updated.status == TaskStatus.NEW
    assert updated.commit == "abc123"


def test_no_cli_path_to_complete(project: Path) -> None:
    """The CLI must not offer any write route to the 'complete' status.

    Filtering by status (read-only) may mention 'complete'; no subcommand
    may set it.
    """
    from flan.cli import CLI_COMMANDS, build_parser

    assert "complete" not in CLI_COMMANDS
    parser = build_parser()
    for subparser_action in parser._subparsers._group_actions:
        for name, subparser in subparser_action.choices.items():
            if name in ("implement", "restart"):
                sub_help = subparser.format_help()
                assert "complete" not in sub_help.lower(), (
                    f"write subcommand {name} mentions complete"
                )


# ---------------------------------------------------------------------------
# list: description preview
# ---------------------------------------------------------------------------


def test_list_shows_description_first_line(
    project: Path, capsys: pytest.CaptureFixture
) -> None:
    code, out, _ = run_cli(capsys, ["list", "--dir", str(project)])
    assert code == 0
    # "Fix login bug" has description "Users cannot log in"
    assert "Users cannot log in" in out


def test_list_description_preview_truncated(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    ff = new_file(proj / "flan.toml", "proj")
    long_desc = "x" * 200
    add_task(ff, ff.root.id, "Long task", description=long_desc)
    save(ff)

    code, out, _ = run_cli(capsys, ["list", "--dir", str(proj)])
    assert code == 0
    assert "x" * 200 not in out
    assert "…" in out
    # Preview line respects the width limit (indented under the label)
    preview_line = next(l for l in out.splitlines() if "…" in l)
    assert len(preview_line.strip()) <= 72


def test_list_description_preview_first_line_only(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    ff = new_file(proj / "flan.toml", "proj")
    add_task(ff, ff.root.id, "Multi", description="First line\nSecond line")
    save(ff)

    code, out, _ = run_cli(capsys, ["list", "--dir", str(proj)])
    assert code == 0
    assert "First line" in out
    assert "Second line" not in out


def test_list_no_preview_for_empty_description(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    ff = new_file(proj / "flan.toml", "proj")
    add_task(ff, ff.root.id, "No desc")
    add_task(ff, ff.root.id, "Blank desc", description="\n\n")
    save(ff)

    code, out, _ = run_cli(capsys, ["list", "--dir", str(proj)])
    assert code == 0
    lines = [l for l in out.splitlines() if l.startswith(" ") and l.strip()]
    assert lines == []  # no indented preview lines at all


def test_list_json_keeps_full_description(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    ff = new_file(proj / "flan.toml", "proj")
    full = "Line one\n" + "y" * 200
    add_task(ff, ff.root.id, "Json task", description=full)
    save(ff)

    code, out, _ = run_cli(capsys, ["list", "--dir", str(proj), "--json"])
    assert code == 0
    data = json.loads(out)
    assert data["tasks"][0]["description"] == full


# ---------------------------------------------------------------------------
# import
# ---------------------------------------------------------------------------


def test_import_adds_tasks_to_matched_node(
    project: Path, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    import_file = tmp_path / "tasks.json"
    import_file.write_text(
        json.dumps([
            {"label": "Imported A", "description": "First"},
            {"label": "Imported B"},
        ]),
        encoding="utf-8",
    )

    code, out, _ = run_cli(
        capsys, ["import", str(import_file), "--dir", str(project)]
    )
    assert code == 0
    assert "Imported 2 task(s)" in out
    assert "Imported A" in out
    assert "Imported B" in out

    loaded = load(project / "flan.toml")
    labels = {t.label for t in loaded.tasks.values()}
    assert {"Imported A", "Imported B"} <= labels
    # Original tasks still present
    assert {"Fix login bug", "Write docs"} <= labels


def test_import_with_dependencies(
    project: Path, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    import_file = tmp_path / "tasks.json"
    import_file.write_text(
        json.dumps([
            {"label": "Dependent", "depends_on": ["Prerequisite"]},
            {"label": "Prerequisite"},
        ]),
        encoding="utf-8",
    )

    code, out, err = run_cli(
        capsys, ["import", str(import_file), "--dir", str(project)]
    )
    assert code == 0

    loaded = load(project / "flan.toml")
    dependent = next(t for t in loaded.tasks.values() if t.label == "Dependent")
    prerequisite = next(t for t in loaded.tasks.values() if t.label == "Prerequisite")
    assert dependent.depends_on == [prerequisite.id]


def test_import_unknown_dependency_warns(
    project: Path, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    import_file = tmp_path / "tasks.json"
    import_file.write_text(
        json.dumps([{"label": "T", "depends_on": ["Ghost"]}]),
        encoding="utf-8",
    )

    code, out, err = run_cli(
        capsys, ["import", str(import_file), "--dir", str(project)]
    )
    assert code == 0
    assert "not found" in err

    loaded = load(project / "flan.toml")
    task = next(t for t in loaded.tasks.values() if t.label == "T")
    assert task.depends_on == []


def test_import_invalid_json(project: Path, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    import_file = tmp_path / "bad.json"
    import_file.write_text("{invalid", encoding="utf-8")

    code, _, err = run_cli(
        capsys, ["import", str(import_file), "--dir", str(project)]
    )
    assert code == 1
    assert "Invalid JSON" in err


def test_import_missing_label(project: Path, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    import_file = tmp_path / "bad.json"
    import_file.write_text('[{"description": "no label"}]', encoding="utf-8")

    code, _, err = run_cli(
        capsys, ["import", str(import_file), "--dir", str(project)]
    )
    assert code == 1
    assert "label" in err


def test_import_missing_file(project: Path, capsys: pytest.CaptureFixture) -> None:
    code, _, err = run_cli(
        capsys, ["import", "/nonexistent/tasks.json", "--dir", str(project)]
    )
    assert code == 1
    assert "Cannot read" in err


def test_import_empty_array(project: Path, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    import_file = tmp_path / "empty.json"
    import_file.write_text("[]", encoding="utf-8")

    code, out, _ = run_cli(
        capsys, ["import", str(import_file), "--dir", str(project)]
    )
    assert code == 0
    assert "No tasks" in out


def test_import_no_flan_file(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    import_file = tmp_path / "tasks.json"
    import_file.write_text('[{"label": "T"}]', encoding="utf-8")

    code, _, err = run_cli(
        capsys, ["import", str(import_file), "--dir", str(tmp_path)]
    )
    assert code == 1
    assert "No flan.toml found" in err
