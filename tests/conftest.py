"""Shared pytest fixtures.

The autouse ``isolated_flan_config`` fixture keeps the suite hermetic:
no test reads the user's real flan config (~/.config/flan/config.json)
and no test spawns folder-status subprocesses unless it opts in by
writing its own config file (see tests/test_folderstatus.py).
"""

import json
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_flan_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point FLAN_CONFIG at a per-test file with folder statuses disabled.

    Tests that exercise folder statuses override FLAN_CONFIG themselves
    (or rewrite this file) to opt in.
    """
    path = tmp_path / "flan-config.json"
    path.write_text(json.dumps({"status_command": ""}), encoding="utf-8")
    monkeypatch.setenv("FLAN_CONFIG", str(path))
    monkeypatch.delenv("FLAN_CONFIG_DIR", raising=False)
    return path
