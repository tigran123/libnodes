"""Fixtures: a miniature content-addressed library, and an app pointed at it.

The fixture tree mirrors the real `/Books` layout exactly — symlinks into a `.data/`
vault of blake2b-named blobs — because that shape is what most of the interesting
behaviour depends on.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import sqlite3
from pathlib import Path

import pytest


def _blob_name(payload: bytes) -> str:
    return hashlib.blake2b(payload).hexdigest()


def add_book(root: Path, rel: str, payload: bytes) -> str:
    """One book as the library keeps it: a blob in the vault and a relative link to it."""
    blob = _blob_name(payload)
    (root / ".data" / blob).write_bytes(payload)
    link = root / rel
    link.parent.mkdir(parents=True, exist_ok=True)
    depth = len(Path(rel).parts) - 1
    link.symlink_to(Path(*[".."] * depth) / ".data" / blob)
    return blob


@pytest.fixture
def library(tmp_path: Path) -> Path:
    """A small /Books lookalike: symlinks pointing into a CAS vault."""
    root = tmp_path / "books"
    data = root / ".data"
    data.mkdir(parents=True)

    def add(rel: str, payload: bytes) -> str:
        return add_book(root, rel, payload)

    add("Fiction/Aldiss/White-Mars.epub", b"epub payload" * 40)
    add("Fiction/Joyce/Ulysses.pdf", b"pdf payload" * 100)
    add("Science/Physics/Feynman.djvu", b"djvu payload" * 60)
    add("Science/Physics/Landau.pdf", b"landau" * 200)
    add("Science/Chess/Tal.pdf", b"tal" * 33)

    # Infrastructure that must never appear in the browsable tree.
    (root / "urantia-library").mkdir()
    (root / "urantia-library" / "secrets.env").write_text("TOKEN=nope")
    (root / "CLAUDE.md").write_text("# notes")
    (data / "covers").mkdir()
    (data / "covers" / "x.jpg").write_bytes(b"jpg")

    # A dangling link: the walk must survive it rather than abort.
    (root / "Science" / "missing.pdf").symlink_to("../.data/" + "deadbeef" * 4)

    return root


@pytest.fixture
def settings(library: Path, tmp_path: Path, monkeypatch):
    from libnodes.config import get_settings, reset_caches

    monkeypatch.setenv("LIBNODES_LIBRARY_ROOT", str(library))
    monkeypatch.setenv("LIBNODES_STATE_DIR", str(tmp_path / "var"))
    monkeypatch.setenv("LIBNODES_CATALOG_DB", str(tmp_path / "no-such-catalog.db"))
    monkeypatch.setenv("LIBNODES_REINDEX_ON_START", "false")
    monkeypatch.setenv("LIBNODES_REINDEX_INTERVAL", "0")
    monkeypatch.setenv("LIBNODES_PROBE_INTERVAL", "3600")
    reset_caches()
    settings = get_settings()
    settings.ensure_dirs()
    yield settings
    reset_caches()


@pytest.fixture
def index(settings):
    from libnodes.library import LibraryIndex

    ix = LibraryIndex(settings)
    ix.reindex()
    return ix


@pytest.fixture
def devices_file(settings) -> Path:
    path = settings.resolved_devices_file
    path.write_text(
        """
defaults:
  timeout: 20
  retries: 0

devices:
  - id: kobo
    name: Test Kobo
    abbr: TK
    type: kobo
    host: 127.0.0.1
    port: 2222
    user: root
    target: /mnt/onboard/Books
    full_sync: true
    capacity: 29G

  - id: phone
    name: Test Phone
    abbr: PH
    type: termux
    host: 127.0.0.1
    port: 8022
    user: u0_a1
    target: /sdcard/Books
""".lstrip(),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def app(settings, devices_file, index):
    from libnodes.config import get_devices
    from libnodes.main import create_app

    get_devices.cache_clear()
    application = create_app()
    application.state.lib.index.reindex()
    return application


@pytest.fixture
async def client(app):
    import httpx

    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as c:
            yield c


#: A catalogue title as one real book has it (pi5, 2026-12-03): with an ESC, which XML 1.0
#: has no way to write.
ESC_TITLE = "Orfeo \x1b[1med Euridice"

#: path -> (title, author, clearance) for `guest_library`'s catalogue. A path absent here
#: is a book urantia-library has never heard of.
GUEST_CATALOG = {
    "Fiction/Aldiss/White-Mars.epub": ("White Mars", "Brian Aldiss", 0),
    "Fiction/Joyce/Ulysses.pdf": ("Ulysses", "James Joyce", 0),
    "Science/Physics/Feynman.djvu": ("Фейнмановские лекции по физике", "Фейнман", 0),
    "Science/Physics/Landau.pdf": ("Теоретическая физика", "Ландау", 10),
    "Science/Chess/Tal.pdf": ("The Life and Games of Mikhail Tal", "Tal", 100),
    "Fiction/Толстой/Война и мир.fb2.zip": ("Война и мир", "Лев Толстой", 0),
    "Mixed/Top.pdf": ("Microsoft Word - top.doc", None, 0),
    "Mixed/Inner/Deep.epub": (None, None, 0),
    "Mixed/C++ & C# 100%.pdf": ("Two languages", None, 0),
    "Mixed/Orfeo.pdf": (ESC_TITLE, "Sgam\x1bbati", 0),
    "Web/Page.html": ("A page", None, 0),
}


@pytest.fixture
def guest_library(library: Path, settings, tmp_path: Path, monkeypatch) -> Path:
    """`library` with what the guest catalogue is tested on, added to this test's copy
    only (other tests count the plain fixture's files): a folder holding a folder and
    files, the names and the title that break a careless feed, a plain file that is no
    link, and a catalogue -- a `books` table keyed on the blob, as urantia-library's is
    -- that clears some books and not others.

    Repoints `LIBNODES_CATALOG_DB`, so build the app or the index after asking for this.
    """
    from libnodes.config import reset_caches

    add_book(library, "Fiction/Толстой/Война и мир.fb2.zip", b"fb2 zip" * 50)
    add_book(library, "Mixed/Top.pdf", b"top" * 70)
    add_book(library, "Mixed/Inner/Deep.epub", b"deep" * 90)
    add_book(library, "Mixed/C++ & C# 100%.pdf", b"languages" * 30)
    add_book(library, "Mixed/Orfeo.pdf", b"orfeo" * 20)
    add_book(library, "Web/Page.html", b"<script>alert(document.cookie)</script>")
    # In the vault, and in no catalogue.
    add_book(library, "Fiction/Aldiss/Unlisted.epub", b"unlisted" * 10)
    # No link at all: what a reader's own tree, or a hand-copied file, looks like.
    (library / "Plain").mkdir()
    (library / "Plain" / "note.txt").write_text("plain")
    # And what KOReader leaves beside a book once it has been opened there.
    (library / "Fiction" / "Joyce" / "Ulysses.sdr").mkdir()
    (library / "Fiction" / "Joyce" / "Ulysses.sdr" / "metadata.pdf.lua").write_text("-- page 301")

    catalog = tmp_path / "catalog.db"
    conn = sqlite3.connect(catalog)
    with conn:
        conn.execute(
            "CREATE TABLE books (id TEXT PRIMARY KEY, title TEXT, author TEXT,"
            " clearance INTEGER NOT NULL DEFAULT 100)"
        )
        conn.executemany(
            "INSERT INTO books VALUES (?, ?, ?, ?)",
            [
                (os.path.basename(os.readlink(library / rel)), title, author, clearance)
                for rel, (title, author, clearance) in GUEST_CATALOG.items()
            ],
        )
    conn.close()

    monkeypatch.setenv("LIBNODES_CATALOG_DB", str(catalog))
    reset_caches()
    return library


@pytest.fixture
async def serve(settings, devices_file, monkeypatch):
    """`await serve(guest="true", password=...)`: a client on an app built from those
    `LIBNODES_` variables, inside its lifespan.

    The order is the point. Settings are cached, the middleware reads them on every
    request and the handlers read the copy `create_app()` took: set after the app is
    built, the two disagree, and the test passes or fails for no reason of the code's.
    """
    import httpx

    from libnodes.config import get_settings, reset_caches
    from libnodes.main import create_app

    async with contextlib.AsyncExitStack() as stack:

        async def start(**env: object) -> httpx.AsyncClient:
            for key, value in env.items():
                monkeypatch.setenv(f"LIBNODES_{key.upper()}", str(value))
            reset_caches()
            get_settings()
            app = create_app()
            app.state.lib.index.reindex()
            await stack.enter_async_context(app.router.lifespan_context(app))
            # follow_redirects stays off, so a bounce shows up as an assertable 303.
            client = await stack.enter_async_context(
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                )
            )
            client.app = app
            return client

        yield start

    reset_caches()


@pytest.fixture
def fake_rsync(tmp_path: Path) -> Path:
    """A stand-in rsync that emits real --info=progress2 output, then exits 0.

    Lets the runner, the parser and the SSE fan-out be tested end to end without a
    network, a device, or a 250 GB library.
    """
    script = tmp_path / "fake-rsync"
    script.write_text(
        "#!/bin/sh\n"
        "echo 'sending incremental file list'\n"
        "echo 'Fiction/Aldiss/White-Mars.epub'\n"
        "printf '        480 100%%    0.47MB/s    0:00:00 (xfr#1, to-chk=1/2)\\r'\n"
        "echo 'Fiction/Joyce/Ulysses.pdf'\n"
        "printf '       1,580 100%%    1.51MB/s    0:00:01 (xfr#2, to-chk=0/2)\\r'\n"
        "echo ''\n"
        "echo 'sent 2,060 bytes  received 57 bytes  4,234.00 bytes/sec'\n"
        "exit 0\n"
    )
    script.chmod(0o755)
    return script
