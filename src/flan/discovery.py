"""File discovery — find and load the nearest flan file from a directory.

Implements the discovery rules from design.md:
- Upward search from cwd for the nearest flan.toml.
- Current-folder matching: deepest node whose path prefixes cwd, else root.
- Standalone flan files (not referenced by a parent) open as their own root.
- Conflict/missing states surface as clear messages.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from flan.model import (
    FlanFile,
    Node,
    NodeKind,
    NodeState,
    ValidationError,
    load,
)

FLAN_FILENAME = "flan.toml"


class DiscoveryError(Exception):
    """Raised when no flan file can be discovered."""

    pass


@dataclass
class DiscoveryResult:
    """The result of discovering and loading a flan file."""

    flan_file: FlanFile
    matched_node: Node  # the node matching cwd (or root if none match)
    messages: list[str] = field(default_factory=list)  # conflict/missing warnings


def find_flan_file(start: Path) -> Path | None:
    """Walk up from ``start`` to find the nearest flan.toml.

    Returns the absolute path to the nearest flan.toml, or None if none
    is found at or above ``start``.
    """
    current = start.resolve()
    while True:
        candidate = current / FLAN_FILENAME
        if candidate.is_file():
            return candidate
        parent = current.parent
        if parent == current:
            # Reached filesystem root
            return None
        current = parent


def match_node(flan_file: FlanFile, cwd: Path) -> Node:
    """Find the deepest node whose path prefixes ``cwd``.

    Only root, real, and reference nodes can match (virtual folders have
    no path). If no node's path prefixes cwd, returns the file's root.
    """
    file_dir = flan_file.path.parent
    cwd = cwd.resolve()

    best_node = flan_file.root
    best_depth = len(file_dir.parts)  # root's depth = its directory depth

    for node in flan_file.nodes.values():
        if node.kind == NodeKind.VIRTUAL:
            continue  # virtual folders never match
        if node.kind == NodeKind.ROOT:
            continue  # root is the fallback, already set
        if node.path is None:
            continue

        node_path = (file_dir / node.path).resolve()
        try:
            cwd.relative_to(node_path)
        except ValueError:
            continue  # cwd is not under this node's path

        depth = len(node_path.parts)
        if depth > best_depth:
            best_depth = depth
            best_node = node

    return best_node


def _format_messages(flan_file: FlanFile) -> list[str]:
    """Build human-readable messages for conflict/missing node states."""
    messages: list[str] = []
    for node in flan_file.nodes.values():
        short_id = node.id[:8]
        if node.state == NodeState.CONFLICT:
            messages.append(
                f"Conflict: '{node.label}' ({short_id}) has inline content "
                f"but a child file exists at {node.path}/{FLAN_FILENAME}. "
                f"Resolve by adopting the child file, merging, or removing one."
            )
        elif node.state == NodeState.MISSING:
            messages.append(
                f"Missing: reference '{node.label}' ({short_id}) points to "
                f"{node.path}/{FLAN_FILENAME} which does not exist. "
                f"Relink or remove the reference."
            )
    return messages


def discover(start: Path) -> DiscoveryResult:
    """Discover and load the nearest flan file from ``start``.

    Walks up from ``start`` to find the nearest flan.toml, loads it,
    matches the current folder to a node, and collects conflict/missing
    messages.

    Raises:
        DiscoveryError: if no flan.toml is found at or above ``start``.
        ValidationError: if the discovered file violates invariants.
    """
    flan_path = find_flan_file(start)
    if flan_path is None:
        raise DiscoveryError(
            f"No {FLAN_FILENAME} found at or above {start.resolve()}"
        )

    flan_file = load(flan_path)
    matched = match_node(flan_file, start)
    messages = _format_messages(flan_file)

    return DiscoveryResult(
        flan_file=flan_file,
        matched_node=matched,
        messages=messages,
    )
