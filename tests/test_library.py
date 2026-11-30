"""The index has to understand that the library is symlinks into a CAS vault."""

from __future__ import annotations

import pytest

from libnodes.library import PathError, normalise


def test_walk_follows_symlinks_into_the_vault(index):
    """Sizes come from the blob, not from the 100-byte symlink."""
    entry = index.entry("Fiction/Joyce/Ulysses.pdf")
    assert entry is not None
    assert entry.size == len(b"pdf payload" * 100)
    assert entry.fmt == "pdf"
    assert not entry.is_dir


def test_blob_hash_is_recorded(index):
    entry = index.entry("Fiction/Aldiss/White-Mars.epub")
    assert entry.blob is not None
    # blake2b-512 hex
    assert len(entry.blob) == 128
    assert all(c in "0123456789abcdef" for c in entry.blob)


def test_directory_aggregates_are_recursive(index):
    physics = index.entry("Science/Physics")
    assert physics.is_dir
    assert physics.files == 2
    assert physics.size == (
        index.entry("Science/Physics/Feynman.djvu").size
        + index.entry("Science/Physics/Landau.pdf").size
    )

    science = index.entry("Science")
    # Physics(2) + Chess(1); the dangling link is skipped, not counted.
    assert science.files == 3


def test_infrastructure_is_not_browsable(index):
    for hidden in ("urantia-library", "CLAUDE.md", ".data"):
        assert index.entry(hidden) is None
    assert not any(
        e.name in ("urantia-library", "CLAUDE.md", ".data") for e in index.children("")
    )


def test_production_secrets_are_unreachable(index):
    """`urantia-library` is a security boundary, not housekeeping.

    On the Pi that path is not a source checkout — it is a copy of the production box
    behind sigmaai.au/library, holding a real webapp/secrets.env. It must be invisible
    to browsing, to search, and to the push path.
    """
    secret = "urantia-library/webapp/secrets.env"

    assert index.entry(secret) is None
    with pytest.raises(PathError):
        index.require(secret)

    # Not reachable by searching for it either, from any starting point.
    assert index.children("", q="secrets") == []
    assert index.children("", q="urantia") == []

    # And the directory itself is not a push source.
    with pytest.raises(PathError):
        index.require("urantia-library")


def test_full_sync_never_includes_infrastructure(settings, index):
    """Full Sync enumerates top-level dirs; the skiplist has to hold there too."""
    from libnodes.jobs import full_sync_sources

    sources = full_sync_sources(settings)
    assert sources  # the fixture library does have real categories
    for forbidden in ("urantia-library", ".data", "CLAUDE.md", "GEMINI.md"):
        assert forbidden not in sources


def test_dangling_symlink_is_skipped_not_fatal(index):
    assert index.entry("Science/missing.pdf") is None
    assert index.meta().errors >= 1
    assert index.meta().entry_count > 0


def test_a_link_that_leads_anywhere_but_the_vault_is_no_book(settings, library, tmp_path):
    """The tree arrives from an upstream that serves the public, and a push dereferences:
    a link to a file of this host's own would send that file to a device. Inside the tree
    (the app's secrets), outside it (absolute, or climbing), or into the vault by way of a
    second link, none is indexed, and so none can be browsed or pushed. Counted, and a
    plain file is left alone."""
    import os

    from libnodes.library import LibraryIndex

    secret = tmp_path / "outside.txt"
    secret.write_text("this host's own")
    good = os.readlink(library / "Science" / "Chess" / "Tal.pdf")
    (library / "Science" / "Chess" / "app.pdf").symlink_to("../../urantia-library/secrets.env")
    (library / "Science" / "Chess" / "abs.pdf").symlink_to(secret)
    (library / "Science" / "Chess" / "up.pdf").symlink_to("../../../outside.txt")
    (library / "Science" / "Chess" / "twice.pdf").symlink_to("Tal.pdf")
    (library / "Science" / "Chess" / "again.pdf").symlink_to(good)
    (library / "Science" / "Chess" / "plain.txt").write_text("a plain file")
    named = tmp_path / ("ab" * 32)
    named.write_text("named like a blob, and no blob of this vault")
    (library / "Science" / "Chess" / "named.pdf").symlink_to(named)
    (library / "Science" / "Chess" / "into.pdf").symlink_to(
        "../../.data/" + good.rsplit("/", 1)[1])

    ix = LibraryIndex(settings)
    ix.reindex()
    for name in ("app.pdf", "abs.pdf", "up.pdf", "twice.pdf", "named.pdf"):
        assert ix.entry(f"Science/Chess/{name}") is None, name
    for name in ("Tal.pdf", "again.pdf", "into.pdf", "plain.txt"):
        assert ix.entry(f"Science/Chess/{name}") is not None, name
    import sqlite3

    conn = sqlite3.connect(ix.db_path)
    assert conn.execute("SELECT v FROM meta WHERE k = 'foreign'").fetchone() == ("5",)


def test_filter_narrows_the_current_level(index):
    """The filter box narrows the listing in front of you; it is not a search.

    It used to be one — `(path = ? OR path LIKE 'p/%') AND is_dir = 0` — which at the root
    scanned the whole library and answered with basenames from anywhere in it, slowly, and
    could never return the directory you were plainly trying to narrow down to.
    """
    top = index.children("", q="sci")
    assert [e.name for e in top] == ["Science"]
    assert top[0].is_dir, "a directory is a match like anything else"

    # Two levels down, so not an answer about this level any more.
    assert index.children("", q="Feynman") == []
    assert [e.name for e in index.children("Science/Physics", q="feyn")] == [
        "Feynman.djvu"
    ]
    assert index.children("Fiction", q="Feynman") == []


def test_sorting(index):
    by_size = index.children("Science/Physics", sort="size")
    assert by_size[0].size >= by_size[-1].size


@pytest.mark.parametrize(
    "bad",
    ["../etc/passwd", "/etc/passwd", "Science/../../etc", ".."],
)
def test_path_guard_rejects_traversal(index, bad):
    with pytest.raises(PathError):
        index.require(bad)


@pytest.mark.parametrize("root_form", ["", "/", ".", None])
def test_root_is_addressable(index, root_form):
    """`/` and `.` mean the library root — legitimate, not traversal."""
    assert index.require(root_form).path == ""


def test_path_guard_rejects_unindexed_paths(index):
    """The index is the whitelist — a real file that we chose not to index is still out.

    `.data` exists on disk and resolves inside the library root, so a naive
    `is_relative_to` check would wave it through.
    """
    with pytest.raises(PathError):
        index.require(".data")
    with pytest.raises(PathError):
        index.require("urantia-library/secrets.env")


def test_normalise():
    assert normalise(None) == ""
    assert normalise("") == ""
    assert normalise("/Science/") == "Science"
    assert normalise("Science//Physics") == "Science/Physics"


def test_reindex_is_atomic(index, settings):
    """A rebuild republishes by rename; the old file is never truncated in place."""
    before = settings.index_db.stat().st_ino
    index.reindex()
    after = settings.index_db.stat().st_ino
    assert before != after
    assert not settings.index_db.with_suffix(".db.tmp").exists()


def test_recommended_is_a_category_not_a_place(settings, library):
    """`Recommended/` holds companion symlinks to books already in the tree.

    urantia-library manages it as a pseudo-directory. Because LibNodes transfers with
    -L, including it would ship a second full copy of every recommended book.
    """
    import os

    from libnodes.jobs import full_sync_sources
    from libnodes.library import LibraryIndex, PathError

    rec = library / "Recommended"
    rec.mkdir()
    # A companion symlink to a book that already exists under Fiction/.
    target = library / "Fiction" / "Joyce" / "Ulysses.pdf"
    os.symlink(os.path.relpath(target, rec), rec / "A recommended book.pdf")

    ix = LibraryIndex(settings)
    ix.reindex()

    assert ix.entry("Recommended") is None
    assert not any(e.name == "Recommended" for e in ix.children(""))
    with pytest.raises(PathError):
        ix.require("Recommended/A recommended book.pdf")
    assert "Recommended" not in full_sync_sources(settings)


def test_ancestors_are_root_first_and_exclude_the_leaf(index):
    """The breadcrumb is now its only consumer, and it renders one link per entry — so a
    self-referential last element would draw a link to the page you are already on."""
    assert [e.path for e in index.ancestors("Science/Physics")] == ["Science"]
    assert index.ancestors("Science") == []
    assert index.ancestors("") == []


async def test_a_failed_rebuild_says_so_in_the_index_chip(client, app, monkeypatch):
    """The previous index keeps serving, so a failing rebuild looked merely old."""
    def broken(*a, **k):
        raise OSError("disk went away")

    monkeypatch.setattr("libnodes.library._walk", broken)
    app.state.lib.index.reindex()
    chip = (await client.get("/lib/index-status")).text
    assert "rebuild failed" in chip and "disk went away" in chip


async def test_a_rebuild_asked_for_mid_walk_runs_again(app, monkeypatch):
    """A pull that finishes while a walk is in flight must still end up indexed."""
    import asyncio
    import threading

    lib = app.state.lib
    release = threading.Event()
    calls = []

    def slow_reindex():
        calls.append(1)
        release.wait(5)

    monkeypatch.setattr(lib.index, "reindex", slow_reindex)
    lib.reindex_soon()
    await asyncio.sleep(0.05)
    lib.reindex_soon()  # the pull's ask, landing mid-walk
    release.set()
    await lib._reindex_task
    assert len(calls) == 2


def test_subtree_is_everything_below_and_nothing_beside(index, library):
    """One range query in place of a per-directory walk, so it has to return exactly what
    that walk did -- and not a sibling whose name merely starts the same way."""
    (library / "Science-Fiction").mkdir()
    (library / "Science-Fiction" / "Solaris.epub").symlink_to(
        "../.data/" + next(p.name for p in (library / ".data").iterdir() if p.is_file())
    )
    index.reindex()

    def walk(path):
        out = []
        for child in index.children(path, limit=100_000):
            out.append(child.path)
            if child.is_dir:
                out.extend(walk(child.path))
        return out

    for path in ("Science", "Fiction", "Science/Physics"):
        assert sorted(e.path for e in index.subtree(path)) == sorted(walk(path))
    assert "Science-Fiction/Solaris.epub" not in {e.path for e in index.subtree("Science")}
