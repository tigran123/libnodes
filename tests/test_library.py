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


def test_a_readers_sidecar_folder_is_no_part_of_the_library(settings, library):
    """KOReader keeps `<book>.sdr/` beside a book it has opened: one person's place and
    notes in it. On a reader's own tree those sit among the books (seven on the Tab S4,
    2026-12-03, each shown as a folder), and the index is what every view, every search
    and every guest download reads -- so it is the walk that leaves them out: at any
    depth, with all they hold, and out of their folder's totals. A *file* of that name
    is a file."""
    from libnodes.library import LibraryIndex

    index = LibraryIndex(settings)
    index.reindex()
    joyce = index.entry("Fiction/Joyce")
    whole = index.meta()

    sidecar = library / "Fiction" / "Joyce" / "Ulysses.sdr"
    (sidecar / "deeper").mkdir(parents=True)
    (sidecar / "metadata.pdf.lua").write_text("-- page 301")
    (sidecar / "deeper" / "scribble.png").write_bytes(b"png")
    (library / "Top.sdr").mkdir()
    (library / "Top.sdr" / "metadata.epub.lua").write_text("-- page 2")
    index.reindex()

    for gone in (
        "Fiction/Joyce/Ulysses.sdr",
        "Fiction/Joyce/Ulysses.sdr/metadata.pdf.lua",
        "Fiction/Joyce/Ulysses.sdr/deeper",
        "Fiction/Joyce/Ulysses.sdr/deeper/scribble.png",
        "Top.sdr",
        "Top.sdr/metadata.epub.lua",
    ):
        assert index.entry(gone) is None, gone
    assert [e.name for e in index.children("Fiction/Joyce")] == ["Ulysses.pdf"]
    assert "Top.sdr" not in [e.name for e in index.children("")]
    assert index.search("metadata", ceiling=100, limit=10, offset=0) == []
    after = index.entry("Fiction/Joyce")
    assert (after.files, after.size) == (joyce.files, joyce.size)
    assert (index.meta().entry_count, index.meta().file_count, index.meta().total_bytes) == (
        whole.entry_count, whole.file_count, whole.total_bytes,
    )

    (library / "Science" / "notes.sdr").write_text("a file, whatever it is called")
    index.reindex()
    assert index.entry("Science/notes.sdr").is_dir is False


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


# --- what the guest catalogue reads -------------------------------------------
#
# Clearance and the search column are computed once, at build, so that a guest's request
# is one indexed predicate. These pin what was computed; tests/test_guest.py pins what a
# guest is then shown.


def _guest_index():
    """Built after `guest_library` has repointed the catalogue, which is why not `index`."""
    from libnodes.config import get_settings
    from libnodes.library import LibraryIndex

    ix = LibraryIndex(get_settings())
    ix.reindex()
    return ix


def _names(rows) -> list[str]:
    return [e.name for e in rows]


def test_the_catalogues_clearance_is_folded_in_with_its_titles(guest_library):
    ix = _guest_index()
    landau = ix.entry("Science/Physics/Landau.pdf")
    assert (landau.title, landau.author, landau.clearance) == (
        "Теоретическая физика", "Ландау", 10,
    )
    assert not landau.visible(0)
    assert landau.visible(10) and landau.visible(100)


def test_a_book_no_catalogue_has_classified_is_uncleared(guest_library):
    """Fail closed. `Unlisted.epub` has a blob the catalogue never heard of; `note.txt`
    has no blob to ask about. NULL is kept as NULL -- "nobody said" -- and read as 100."""
    from libnodes.library import UNCLEARED

    ix = _guest_index()
    for path in ("Fiction/Aldiss/Unlisted.epub", "Plain/note.txt"):
        entry = ix.entry(path)
        assert entry.clearance is None
        assert not entry.visible(UNCLEARED - 1)
        assert entry.visible(UNCLEARED)


def test_a_folder_is_as_open_as_the_most_open_book_beneath_it(guest_library):
    """So one predicate answers "may a guest see this" for a folder and a file alike,
    and a folder is listed exactly when opening it would show something."""
    ix = _guest_index()
    assert ix.entry("Science").clearance == 0  # Feynman, two levels down
    assert ix.entry("Science/Physics").clearance == 0
    assert ix.entry("Science/Chess").clearance == 100
    assert ix.entry("Mixed").clearance == 0
    assert ix.entry("Mixed/Inner").clearance == 0
    assert ix.entry("Fiction/Aldiss").clearance == 0  # White-Mars, not Unlisted
    assert ix.entry("Plain").clearance == 100  # one file nobody classified


def test_a_ceiling_narrows_a_listing_and_no_ceiling_is_the_fleets_own_view(guest_library):
    ix = _guest_index()
    assert _names(ix.children("Science", ceiling=0)) == ["Physics"]
    assert _names(ix.children("Science/Physics", ceiling=0)) == ["Feynman.djvu"]
    assert _names(ix.children("Science/Physics", ceiling=10)) == ["Feynman.djvu", "Landau.pdf"]
    assert _names(ix.children("", ceiling=0)) == ["Fiction", "Mixed", "Science", "Web"]
    # The Library page passes none and loses nothing: not the uncleared, not the
    # uncatalogued.
    assert _names(ix.children("Science")) == _names(ix.children("Science", ceiling=100))
    assert "Chess" in _names(ix.children("Science"))
    assert "Plain" in _names(ix.children(""))


def test_a_catalogue_from_before_clearance_gives_titles_and_clears_nothing(
    guest_library, tmp_path, monkeypatch
):
    import os
    import sqlite3

    from libnodes.config import reset_caches

    old = tmp_path / "old-catalog.db"
    blob = os.path.basename(os.readlink(guest_library / "Fiction/Joyce/Ulysses.pdf"))
    conn = sqlite3.connect(old)
    with conn:
        conn.execute("CREATE TABLE books (id TEXT PRIMARY KEY, title TEXT, author TEXT)")
        conn.execute("INSERT INTO books VALUES (?, 'Ulysses', 'James Joyce')", (blob,))
    conn.close()
    monkeypatch.setenv("LIBNODES_CATALOG_DB", str(old))
    reset_caches()

    ix = _guest_index()
    ulysses = ix.entry("Fiction/Joyce/Ulysses.pdf")
    assert (ulysses.title, ulysses.clearance) == ("Ulysses", None)
    assert ix.children("", ceiling=0) == []
    assert ix.search("ulysses", ceiling=0) == []
    assert [e.name for e in ix.search("ulysses", ceiling=100)] == ["Ulysses.pdf"]


def test_search_is_every_word_in_name_title_or_author_whatever_the_case(guest_library):
    ix = _guest_index()

    def found(q: str, ceiling: int = 0) -> list[str]:
        return [e.path for e in ix.search(q, ceiling=ceiling)]

    assert found("ФЕЙНМАНОВСКИЕ") == ["Science/Physics/Feynman.djvu"]
    assert found("лекции feynman") == ["Science/Physics/Feynman.djvu"]  # title + name
    assert found("ТОЛСТОЙ война") == ["Fiction/Толстой/Война и мир.fb2.zip"]
    assert found("joyce aldiss") == []  # every word, not any
    # No title and no author: `||` with a NULL would have made its whole row NULL.
    assert found("deep") == ["Mixed/Inner/Deep.epub"]
    # Folders are found too, and above the ceiling nothing is.
    assert found("chess") == []
    assert found("chess", 100) == ["Science/Chess"]
    assert found("") == [] and found("   ") == []


def test_search_takes_a_like_wildcard_as_the_character_it_is(guest_library):
    ix = _guest_index()
    assert _names(ix.search("100%", ceiling=0)) == ["C++ & C# 100%.pdf"]
    assert _names(ix.search("%", ceiling=0)) == ["C++ & C# 100%.pdf"]
    assert ix.search("_", ceiling=100) == []
    assert ix.search("\\", ceiling=100) == []


def test_search_matches_a_name_however_its_accents_were_typed(guest_library):
    """A file copied from a Mac is named in decomposed form: `e` then a combining acute.
    Typed on a phone the same word is one precomposed letter, and a different string."""
    (guest_library / "Plain" / "Cafe\u0301.txt").write_text("decomposed")
    ix = _guest_index()
    assert _names(ix.search("caf\u00e9", ceiling=100)) == ["Cafe\u0301.txt"]
    assert _names(ix.search("CAF\u00c9", ceiling=100)) == ["Cafe\u0301.txt"]


def test_a_second_page_of_a_search_continues_the_first(guest_library):
    ix = _guest_index()
    everything = [e.path for e in ix.search("i", ceiling=100, limit=1000)]
    assert len(everything) > 6
    assert everything == sorted(everything)
    pages = [
        [e.path for e in ix.search("i", ceiling=100, limit=3, offset=at)]
        for at in range(0, len(everything), 3)
    ]
    assert [path for page in pages for path in page] == everything


def test_a_search_is_bounded_however_many_words_it_is_given(guest_library):
    """Each word is another scan of the index, and the request is anonymous."""
    from libnodes.library import MAX_TERMS

    ix = _guest_index()
    # The words past the cap are dropped, not refused: these would match nothing.
    q = " ".join(["ulysses"] * MAX_TERMS + ["no-such-word"])
    assert _names(ix.search(q, ceiling=0)) == ["Ulysses.pdf"]


def test_an_index_built_to_another_schema_is_no_index(index):
    """A file from before `clearance` has no such column, and a reader that opened it
    would fail on every query. It is read as what it is to this code: not built yet."""
    import sqlite3

    from libnodes.library import SCHEMA_VERSION

    assert index.usable and index.meta().ready
    conn = sqlite3.connect(index.db_path)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()

    assert not index.usable
    assert not index.meta().ready
    assert index.children("") == []
    assert index.entry("Fiction") is None
    assert index.search("ulysses", ceiling=100) == []

    index.reindex()
    assert index.usable
    assert index.entry("Fiction") is not None


async def test_an_unreadable_index_is_rebuilt_before_the_jobs_start(
    settings, devices_file, monkeypatch
):
    """A job taken back at a restart records what it sent by asking the index, and
    against none it would credit its device with nothing, silently. So the one start-up
    after an upgrade waits for the rebuild; a file that is merely missing does not."""
    import sqlite3

    from libnodes.config import reset_caches
    from libnodes.jobs import JobRunner
    from libnodes.main import create_app

    monkeypatch.setenv("LIBNODES_REINDEX_ON_START", "true")
    reset_caches()
    app = create_app()
    lib = app.state.lib
    lib.index.reindex()
    conn = sqlite3.connect(lib.index.db_path)
    conn.execute("PRAGMA user_version = 0")
    conn.close()
    assert not lib.index.usable

    seen: list[bool] = []
    start = JobRunner.start

    def recording(self) -> None:
        seen.append(lib.index.usable)
        start(self)

    monkeypatch.setattr(JobRunner, "start", recording)
    async with app.router.lifespan_context(app):
        assert seen == [True]
        assert lib.index.entry("Fiction/Joyce/Ulysses.pdf") is not None


def test_a_download_reads_the_vault_and_a_plain_file_reads_itself(guest_library):
    """`servable` hands back the blob, not the link: the link is read once, here, and
    whoever opens the result cannot be sent elsewhere by a link changed in between."""
    import os

    ix = _guest_index()
    book = ix.entry("Fiction/Joyce/Ulysses.pdf")
    assert ix.servable(book) == guest_library / ".data" / book.blob
    assert not os.path.islink(ix.servable(book))
    plain = ix.entry("Plain/note.txt")
    assert ix.servable(plain) == guest_library / "Plain" / "note.txt"
    assert ix.servable(ix.entry("Fiction")) is None
    assert ix.servable(ix.entry("")) is None


def test_a_folder_that_became_a_link_since_the_walk_serves_nothing(guest_library):
    """The walk descends into no link, so an indexed path ran through real directories.
    A folder replaced by a link afterwards would carry the same path somewhere the index
    never looked -- here, to the credentials `SKIP_TOPLEVEL` exists to hide."""
    ix = _guest_index()
    note = ix.entry("Plain/note.txt")
    book = ix.entry("Mixed/Inner/Deep.epub")
    assert ix.servable(note) and ix.servable(book)

    (guest_library / "urantia-library" / "note.txt").write_text("TOKEN=nope")
    (guest_library / "Plain").rename(guest_library / "Plain.was")
    (guest_library / "Plain").symlink_to("urantia-library")
    assert (guest_library / "Plain" / "note.txt").read_text() == "TOKEN=nope"
    assert ix.servable(note) is None

    # A link higher up, and one that leads to a perfectly good copy: still not the tree
    # that was walked.
    (guest_library / "Mixed").rename(guest_library / "Mixed.was")
    (guest_library / "Mixed").symlink_to("Mixed.was")
    assert (guest_library / "Mixed" / "Inner" / "Deep.epub").exists()
    assert ix.servable(book) is None


def test_a_library_reached_through_a_link_still_serves(guest_library, tmp_path, monkeypatch):
    """Termux reaches the card as `~/sd`, a link. The check above must not mistake the
    way *to* the library for a change inside it."""
    from libnodes.config import reset_caches

    way_in = tmp_path / "sd"
    way_in.symlink_to(guest_library)
    monkeypatch.setenv("LIBNODES_LIBRARY_ROOT", str(way_in))
    reset_caches()

    ix = _guest_index()
    assert ix.servable(ix.entry("Plain/note.txt")).read_text() == "plain"
    book = ix.entry("Fiction/Joyce/Ulysses.pdf")
    assert ix.servable(book).read_bytes() == b"pdf payload" * 100


# ------------------------------------------------ the catalogue and the files --


def _locations(path, locations):
    import sqlite3

    path.unlink(missing_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE book_locations (symlink_path VARCHAR PRIMARY KEY, hash_id VARCHAR)"
    )
    conn.executemany("INSERT INTO book_locations VALUES (?, 'x')", [(p,) for p in locations])
    conn.commit()
    conn.close()


def test_a_catalogue_is_compared_with_the_files_both_ways(index, settings, tmp_path):
    """A file with no row is a book with no title; a row with no file is a title with no
    book. Each is named, and a catalogue that lists exactly the files has neither."""
    files = sorted(index.all_file_paths())
    settings.catalog_db = tmp_path / "lib.db"

    _locations(settings.catalog_db, files)
    gaps = index.catalog_gaps()
    assert gaps.ok and gaps.files == len(files)
    assert gaps.unlisted == () and gaps.absent == ()

    _locations(settings.catalog_db, [*files[2:], "Fiction/Gone/Away.epub"])
    gaps = index.catalog_gaps()
    assert not gaps.ok
    assert gaps.unlisted == tuple(files[:2])
    assert gaps.absent == ("Fiction/Gone/Away.epub",)


def test_what_the_tree_was_given_less_of_is_not_a_gap(index, settings, tmp_path):
    """The exclude patterns are rsync's, so a directory pattern holds back all beneath it;
    and the index never walks a SKIP_TOPLEVEL name, so it cannot be asked about one."""
    files = sorted(index.all_file_paths())
    settings.catalog_db = tmp_path / "lib.db"
    _locations(settings.catalog_db, [
        *files,
        "Recommended/The Book.pdf",
        "Unsorted/Images/deep/ubuntu.iso",
        "Fiction/Joyce/Ulysses.sdr/metadata.pdf.lua",
        "Fiction/Gone/Away.epub",
    ])
    assert index.catalog_gaps().absent == (
        "Fiction/Gone/Away.epub",
        "Fiction/Joyce/Ulysses.sdr/metadata.pdf.lua",
        "Unsorted/Images/deep/ubuntu.iso",
    )
    assert index.catalog_gaps(["/Unsorted/", "*.sdr/"]).absent == ("Fiction/Gone/Away.epub",)


def test_with_nothing_to_compare_there_is_no_answer(index, settings, tmp_path):
    """No catalogue, or one from before `book_locations`: None, which is not "they match"."""
    import sqlite3

    settings.catalog_db = tmp_path / "absent.db"
    assert index.catalog_gaps() is None
    settings.catalog_db = tmp_path / "old.db"
    sqlite3.connect(settings.catalog_db).executescript("CREATE TABLE books (id TEXT);")
    assert index.catalog_gaps() is None
