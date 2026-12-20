"""Tests for file discovery — upward search, node matching, messages."""

import uuid
from pathlib import Path

import pytest

from flan.discovery import (
    DiscoveryError,
    DiscoveryResult,
    discover,
    find_flan_file,
    match_node,
)
from flan.model import (
    FlanFile,
    Node,
    NodeKind,
    NodeState,
    Source,
    save,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write_flan(path: Path, nodes: list[Node]) -> FlanFile:
    """Write a minimal flan file with the given nodes and return it."""
    ff = FlanFile(path=path)
    for node in nodes:
        ff.nodes[node.id] = node
    save(ff)
    return ff


def _root(label: str = "root") -> Node:
    return Node(id=str(uuid.uuid4()), kind=NodeKind.ROOT, label=label)


def _real(label: str, parent_id: str, path: str, source: Source = Source.INLINE) -> Node:
    return Node(
        id=str(uuid.uuid4()),
        kind=NodeKind.REAL,
        label=label,
        parent=parent_id,
        path=path,
        source=source,
    )


def _reference(label: str, parent_id: str, path: str) -> Node:
    return Node(
        id=str(uuid.uuid4()),
        kind=NodeKind.REFERENCE,
        label=label,
        parent=parent_id,
        path=path,
    )


def _virtual(label: str, parent_id: str) -> Node:
    return Node(
        id=str(uuid.uuid4()),
        kind=NodeKind.VIRTUAL,
        label=label,
        parent=parent_id,
    )


# ---------------------------------------------------------------------------
# find_flan_file — upward search
# ---------------------------------------------------------------------------


def test_find_flan_file_in_cwd(tmp_path: Path) -> None:
    """flan.toml in the starting directory is found immediately."""
    flan_path = tmp_path / "flan.toml"
    flan_path.write_text("")
    assert find_flan_file(tmp_path) == flan_path


def test_find_flan_file_one_level_up(tmp_path: Path) -> None:
    """flan.toml in the parent directory is found."""
    flan_path = tmp_path / "flan.toml"
    flan_path.write_text("")
    child = tmp_path / "subdir"
    child.mkdir()
    assert find_flan_file(child) == flan_path


def test_find_flan_file_multiple_levels_up(tmp_path: Path) -> None:
    """flan.toml several levels up is found."""
    flan_path = tmp_path / "flan.toml"
    flan_path.write_text("")
    deep = tmp_path / "a" / "b" / "c"
    deep.mkdir(parents=True)
    assert find_flan_file(deep) == flan_path


def test_find_flan_file_nearest_wins(tmp_path: Path) -> None:
    """When multiple flan.toml files exist, the nearest one wins."""
    outer = tmp_path / "flan.toml"
    outer.write_text("")
    inner_dir = tmp_path / "inner"
    inner_dir.mkdir()
    inner = inner_dir / "flan.toml"
    inner.write_text("")
    assert find_flan_file(inner_dir) == inner


def test_find_flan_file_none_found(tmp_path: Path) -> None:
    """Returns None when no flan.toml exists at or above start."""
    isolated = tmp_path / "isolated" / "deep"
    isolated.mkdir(parents=True)
    assert find_flan_file(isolated) is None


# ---------------------------------------------------------------------------
# match_node — current-folder matching
# ---------------------------------------------------------------------------


def test_match_node_root_fallback(tmp_path: Path) -> None:
    """When cwd doesn't match any node path, root is returned."""
    root = _root()
    ff = _write_flan(tmp_path / "flan.toml", [root])

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    matched = match_node(ff, elsewhere)
    assert matched.id == root.id


def test_match_node_real_inline(tmp_path: Path) -> None:
    """cwd inside a real inline node's directory matches that node."""
    root = _root()
    website = _real("Website", root.id, "website")
    ff = _write_flan(tmp_path / "flan.toml", [root, website])

    website_dir = tmp_path / "website"
    website_dir.mkdir()

    matched = match_node(ff, website_dir)
    assert matched.id == website.id


def test_match_node_deepest_wins(tmp_path: Path) -> None:
    """When cwd is under nested real nodes, the deepest match wins."""
    root = _root()
    outer = _real("Outer", root.id, "outer")
    inner = _real("Inner", outer.id, "outer/inner")
    ff = _write_flan(tmp_path / "flan.toml", [root, outer, inner])

    inner_dir = tmp_path / "outer" / "inner"
    inner_dir.mkdir(parents=True)

    matched = match_node(ff, inner_dir)
    assert matched.id == inner.id


def test_match_node_virtual_never_matches(tmp_path: Path) -> None:
    """Virtual folders have no path and never match cwd."""
    root = _root()
    virt = _virtual("Someday", root.id)
    ff = _write_flan(tmp_path / "flan.toml", [root, virt])

    matched = match_node(ff, tmp_path)
    assert matched.id == root.id
    assert matched.id != virt.id


def test_match_node_reference(tmp_path: Path) -> None:
    """Reference nodes can match when their path prefixes cwd."""
    root = _root()
    ref = _reference("blog", root.id, "blog")
    ff = _write_flan(tmp_path / "flan.toml", [root, ref])

    blog_dir = tmp_path / "blog"
    blog_dir.mkdir()

    matched = match_node(ff, blog_dir)
    assert matched.id == ref.id


def test_match_node_cwd_at_file_root(tmp_path: Path) -> None:
    """When cwd is the file's own directory, root matches."""
    root = _root()
    real = _real("Website", root.id, "website")
    ff = _write_flan(tmp_path / "flan.toml", [root, real])

    matched = match_node(ff, tmp_path)
    assert matched.id == root.id


def test_match_node_sibling_directory_no_match(tmp_path: Path) -> None:
    """A sibling directory that isn't under any node path falls back to root."""
    root = _root()
    real = _real("Website", root.id, "website")
    ff = _write_flan(tmp_path / "flan.toml", [root, real])

    sibling = tmp_path / "other"
    sibling.mkdir()

    matched = match_node(ff, sibling)
    assert matched.id == root.id


# ---------------------------------------------------------------------------
# discover — full integration
# ---------------------------------------------------------------------------


def test_discover_simple(tmp_path: Path) -> None:
    """discover() finds and loads a flan file, returns matched node."""
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    result = discover(tmp_path)
    assert isinstance(result, DiscoveryResult)
    assert result.flan_file.root.label == "my-project"
    assert result.matched_node.id == root.id
    assert result.messages == []


def test_discover_from_subdirectory(tmp_path: Path) -> None:
    """discover() walks up from a subdirectory to find the flan file."""
    root = _root("my-project")
    _write_flan(tmp_path / "flan.toml", [root])

    subdir = tmp_path / "sub" / "dir"
    subdir.mkdir(parents=True)

    result = discover(subdir)
    assert result.flan_file.root.label == "my-project"


def test_discover_no_flan_file_raises(tmp_path: Path) -> None:
    """discover() raises DiscoveryError when no flan.toml is found."""
    isolated = tmp_path / "isolated"
    isolated.mkdir()

    with pytest.raises(DiscoveryError, match="No flan.toml found"):
        discover(isolated)


def test_discover_matched_node_in_subdirectory(tmp_path: Path) -> None:
    """discover() matches the correct node when cwd is in a real folder."""
    root = _root("my-project")
    website = _real("Website", root.id, "website")
    _write_flan(tmp_path / "flan.toml", [root, website])

    website_dir = tmp_path / "website"
    website_dir.mkdir()

    result = discover(website_dir)
    assert result.matched_node.id == website.id
    assert result.matched_node.label == "Website"


def test_discover_standalone_file_opens_as_root(tmp_path: Path) -> None:
    """A standalone flan file (not referenced by a parent) opens as its own root."""
    parent_root = _root("parent")
    _write_flan(tmp_path / "flan.toml", [parent_root])

    standalone_dir = tmp_path / "standalone"
    standalone_dir.mkdir()
    standalone_root = _root("standalone-project")
    _write_flan(standalone_dir / "flan.toml", [standalone_root])

    result = discover(standalone_dir)
    assert result.flan_file.root.label == "standalone-project"
    assert result.matched_node.id == standalone_root.id

    result_parent = discover(tmp_path)
    assert result_parent.flan_file.root.label == "parent"


def test_discover_nested_files_nearest_wins(tmp_path: Path) -> None:
    """When nested flan files exist, the nearest one to cwd governs."""
    outer_root = _root("outer")
    _write_flan(tmp_path / "flan.toml", [outer_root])

    inner_dir = tmp_path / "inner"
    inner_dir.mkdir()
    inner_root = _root("inner")
    _write_flan(inner_dir / "flan.toml", [inner_root])

    deep = inner_dir / "a" / "b"
    deep.mkdir(parents=True)

    result = discover(deep)
    assert result.flan_file.root.label == "inner"

    result_outer = discover(tmp_path)
    assert result_outer.flan_file.root.label == "outer"


# ---------------------------------------------------------------------------
# Conflict/missing messages
# ---------------------------------------------------------------------------


def test_discover_surfaces_conflict_message(tmp_path: Path) -> None:
    """Inline node + child flan.toml present → conflict message surfaced."""
    root = _root("my-project")
    website = _real("Website", root.id, "website", Source.INLINE)
    _write_flan(tmp_path / "flan.toml", [root, website])

    website_dir = tmp_path / "website"
    website_dir.mkdir()
    (website_dir / "flan.toml").write_text("")

    result = discover(tmp_path)
    assert len(result.messages) == 1
    assert "Conflict" in result.messages[0]
    assert "Website" in result.messages[0]
    assert website.id[:8] in result.messages[0]


def test_discover_surfaces_missing_message(tmp_path: Path) -> None:
    """Reference node whose child file is missing → missing message surfaced."""
    root = _root("my-project")
    blog = _reference("blog", root.id, "blog")
    _write_flan(tmp_path / "flan.toml", [root, blog])

    result = discover(tmp_path)
    assert len(result.messages) == 1
    assert "Missing" in result.messages[0]
    assert "blog" in result.messages[0]
    assert blog.id[:8] in result.messages[0]


def test_discover_multiple_messages(tmp_path: Path) -> None:
    """Multiple conflict/missing states each produce a message."""
    root = _root("my-project")
    website = _real("Website", root.id, "website", Source.INLINE)
    blog = _reference("blog", root.id, "blog")
    _write_flan(tmp_path / "flan.toml", [root, website, blog])

    website_dir = tmp_path / "website"
    website_dir.mkdir()
    (website_dir / "flan.toml").write_text("")

    result = discover(tmp_path)
    assert len(result.messages) == 2
    messages_text = " ".join(result.messages)
    assert "Conflict" in messages_text
    assert "Missing" in messages_text


def test_discover_no_messages_when_all_ok(tmp_path: Path) -> None:
    """No messages when all nodes are in OK state."""
    root = _root("my-project")
    website = _real("Website", root.id, "website", Source.INLINE)
    _write_flan(tmp_path / "flan.toml", [root, website])

    result = discover(tmp_path)
    assert result.messages == []


def test_discover_reference_ok_when_child_exists(tmp_path: Path) -> None:
    """Reference node with existing child file → no missing message."""
    root = _root("my-project")
    blog = _reference("blog", root.id, "blog")
    _write_flan(tmp_path / "flan.toml", [root, blog])

    blog_dir = tmp_path / "blog"
    blog_dir.mkdir()
    blog_root = _root("blog")
    _write_flan(blog_dir / "flan.toml", [blog_root])

    result = discover(tmp_path)
    assert result.messages == []


# ---------------------------------------------------------------------------
# Unmatched cwd scenarios
# ---------------------------------------------------------------------------


def test_discover_unmatched_cwd_falls_back_to_root(tmp_path: Path) -> None:
    """When cwd doesn't prefix-match any node path, root is the match."""
    root = _root("my-project")
    website = _real("Website", root.id, "website")
    blog = _reference("blog", root.id, "blog")
    _write_flan(tmp_path / "flan.toml", [root, website, blog])

    random_dir = tmp_path / "random" / "place"
    random_dir.mkdir(parents=True)

    result = discover(random_dir)
    assert result.matched_node.id == root.id


def test_discover_cwd_in_nested_real_node(tmp_path: Path) -> None:
    """cwd deep inside nested real nodes matches the deepest one."""
    root = _root("my-project")
    outer = _real("Outer", root.id, "outer")
    inner = _real("Inner", outer.id, "outer/inner")
    _write_flan(tmp_path / "flan.toml", [root, outer, inner])

    deep = tmp_path / "outer" / "inner" / "deep" / "deeper"
    deep.mkdir(parents=True)

    result = discover(deep)
    assert result.matched_node.id == inner.id
