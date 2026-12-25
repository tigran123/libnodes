"""The cached library index.

Every book is a symlink into `/Books/.data/<blake2b>`, so sizes come from following the
link, and the target's basename is a free exact content identity that the manifest and
the catalog join key off. The walk (1.0 s on pi5, ~29 s on the Pi 3) runs on one
background thread and publishes by atomic rename; readers open short read-only
connections and never see a half-built index.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import stat
import threading
import time
import unicodedata
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from .config import SIDECAR_DIR_SUFFIX, SKIP_TOPLEVEL, Settings
from .models import ExcludeRules

log = logging.getLogger(__name__)

_BLOB_RE = re.compile(r"^[0-9a-f]{32,128}$")

#: Stamped into the file as `PRAGMA user_version`. `_connect` will not read an index built
#: to another, and `AppState.start` rebuilds one: without the stamp a schema change was
#: served from the old file until the next `reindex_interval`. Files from before the stamp
#: read 0.
SCHEMA_VERSION = 1

#: `clearance` on a file is the catalogue's; on a directory, the lowest beneath it
#: (`_roll_up`), so one predicate decides what a guest sees. `fold` is `_fold` of name,
#: title and author: what `search` matches.
SCHEMA = """
CREATE TABLE entries (
  path   TEXT PRIMARY KEY,
  parent TEXT,
  name   TEXT NOT NULL,
  is_dir INTEGER NOT NULL,
  fmt    TEXT,
  size   INTEGER NOT NULL,
  mtime  INTEGER NOT NULL,
  files  INTEGER,
  blob   TEXT,
  title  TEXT,
  author TEXT,
  clearance INTEGER,
  fold   TEXT
);
CREATE INDEX ix_entries_parent ON entries(parent);
CREATE INDEX ix_entries_name   ON entries(name COLLATE NOCASE);
CREATE INDEX ix_entries_blob   ON entries(blob);
CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
"""

SORTS = {
    "name": "is_dir DESC, name COLLATE NOCASE ASC",
    "size": "is_dir DESC, size DESC",
    "modified": "is_dir DESC, mtime DESC",
}

#: What the walk writes; the catalogue and `_roll_up` fill the rest.
_WALK_COLUMNS = "path, parent, name, is_dir, fmt, size, mtime, files, blob, title, author"
_COLUMNS = _WALK_COLUMNS + ", clearance"

#: The clearance of a book the catalogue has not classified, or does not hold at all:
#: urantia-library's own default for `books.clearance` ("only admins see new books until
#: classified down"). Unknown is therefore never public.
UNCLEARED = 100

#: The most words one search is split into: each is a scan of `fold`.
MAX_TERMS = 6


@dataclass(frozen=True)
class Entry:
    path: str
    parent: str | None
    name: str
    is_dir: bool
    fmt: str | None
    size: int
    mtime: int
    files: int | None
    blob: str | None
    title: str | None
    author: str | None
    clearance: int | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row | Sequence) -> "Entry":
        return cls(
            path=row[0],
            parent=row[1],
            name=row[2],
            is_dir=bool(row[3]),
            fmt=row[4],
            size=row[5],
            mtime=row[6],
            files=row[7],
            blob=row[8],
            title=row[9],
            author=row[10],
            clearance=row[11],
        )

    @property
    def label(self) -> str:
        return self.name + "/" if self.is_dir else self.name

    def visible(self, ceiling: int) -> bool:
        """May a guest with clearance `ceiling` be shown this? The predicate
        `children(ceiling=)` and `search` apply in SQL, for a row already in hand."""
        return (UNCLEARED if self.clearance is None else self.clearance) <= ceiling


def within(path: str, root: str) -> bool:
    """`path` is `root` or below it; `""`, the library root, is above everything."""
    return not root or path == root or path.startswith(root + "/")


def held_back(entry: Entry, roots: Sequence[Entry]) -> tuple[int, int]:
    """`(files, bytes)` of `entry` that `excluded_roots` cover. The roots are disjoint, so
    a sum; an entry inside one is held back whole."""
    if any(within(entry.path, r.path) for r in roots):
        return (entry.files or 0, entry.size) if entry.is_dir else (1, entry.size)
    files = size = 0
    for r in roots:
        if within(r.path, entry.path):
            files += (r.files or 0) if r.is_dir else 1
            size += r.size
    return files, size


@dataclass(frozen=True)
class IndexMeta:
    indexed_at: float | None
    entry_count: int
    file_count: int
    total_bytes: int
    duration: float | None
    errors: int
    running: bool
    #: Why the last rebuild failed, or None. The published index is still the previous
    #: good one, so without this a failing rebuild looked like an index that was merely old.
    error: str | None = None

    @property
    def ready(self) -> bool:
        return self.indexed_at is not None


@dataclass(frozen=True)
class CatalogGaps:
    """Where the catalogue and the library's files part ways (`LibraryIndex.catalog_gaps`)."""

    #: Files in the library.
    files: int
    #: Those the catalogue has no location for: books with no title here, and in nothing
    #: made from the catalogue.
    unlisted: tuple[str, ...]
    #: Locations the catalogue holds for files that are not in the library.
    absent: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not (self.unlisted or self.absent)


# --------------------------------------------------------------------- guard --


class PathError(ValueError):
    """A requested path is not something we are willing to look at."""


def normalise(path: str | None) -> str:
    """Reduce a user-supplied `?p=` to a clean library-relative path.

    Rejects absolute paths and any traversal. This is the cheap first gate; the real
    authority is the index itself — see `LibraryIndex.require()`.
    """
    if not path:
        return ""
    raw = path.strip().strip("/")
    if not raw:
        return ""
    if raw.startswith("/") or ".." in raw.split("/"):
        raise PathError(f"illegal path: {path!r}")
    cleaned = os.path.normpath(raw)
    if cleaned in (".", "/"):
        return ""
    if cleaned.startswith("..") or cleaned.startswith("/"):
        raise PathError(f"illegal path: {path!r}")
    return cleaned


# --------------------------------------------------------------------- index --


class LibraryIndex:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.root = Path(settings.library_root)
        self.db_path = settings.index_db
        self._lock = threading.Lock()
        self._running = False
        self._last_error: str | None = None
        #: `excluded_roots` per pattern list, with the `indexed_at` it was walked against.
        self._excluded: dict[tuple[str, ...], tuple[float | None, list[Entry]]] = {}

    # --- reading ---------------------------------------------------------

    def _connect(self) -> sqlite3.Connection | None:
        """A read-only connection, or None when there is no index this code can read: no
        file yet, or one built to another `SCHEMA_VERSION`. Every reader already treats
        None as "no index yet", which is what an old file is until it is rebuilt."""
        if not self.db_path.exists():
            return None
        try:
            conn = sqlite3.connect(
                f"file:{self.db_path}?mode=ro", uri=True, timeout=5.0
            )
        except sqlite3.Error:
            return None
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        except sqlite3.Error:
            version = None
        if version != SCHEMA_VERSION:
            conn.close()
            return None
        conn.row_factory = sqlite3.Row
        return conn

    @property
    def usable(self) -> bool:
        """Is there an index file this code can read? (`AppState.start` rebuilds one that
        exists and is not.)"""
        conn = self._connect()
        if conn is None:
            return False
        conn.close()
        return True

    def meta(self) -> IndexMeta:
        conn = self._connect()
        if conn is None:
            return IndexMeta(None, 0, 0, 0, None, 0, self._running, self._last_error)
        try:
            rows = dict(conn.execute("SELECT k, v FROM meta").fetchall())
        except sqlite3.Error:
            return IndexMeta(None, 0, 0, 0, None, 0, self._running, self._last_error)
        finally:
            conn.close()

        def num(key: str, cast=int, default=0):
            try:
                return cast(rows[key])
            except (KeyError, TypeError, ValueError):
                return default

        return IndexMeta(
            indexed_at=num("indexed_at", float, None) or None,
            entry_count=num("entry_count"),
            file_count=num("file_count"),
            total_bytes=num("total_bytes"),
            duration=num("duration", float, None),
            errors=num("errors"),
            running=self._running,
            error=self._last_error,
        )

    def entry(self, path: str) -> Entry | None:
        path = normalise(path)
        if path == "":
            return self._root_entry()
        conn = self._connect()
        if conn is None:
            return None
        try:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM entries WHERE path = ?", (path,)
            ).fetchone()
        finally:
            conn.close()
        return Entry.from_row(row) if row else None

    def _root_entry(self) -> Entry:
        m = self.meta()
        return Entry(
            path="",
            parent=None,
            name=str(self.root),
            is_dir=True,
            fmt=None,
            size=m.total_bytes,
            mtime=int(m.indexed_at or 0),
            files=m.file_count,
            blob=None,
            title=None,
            author=None,
        )

    def require(self, path: str | None) -> Entry:
        """Resolve `path` or raise. The index is the whitelist.

        Stronger than a `resolve().is_relative_to(root)` check, which the CAS symlinks
        would happily satisfy for anything inside `.data` that we never meant to expose.
        """
        clean = normalise(path)
        entry = self.entry(clean)
        if entry is None:
            raise PathError(f"not in index: {path!r}")
        return entry

    def children(
        self,
        path: str,
        *,
        q: str | None = None,
        sort: str = "name",
        limit: int = 2000,
        ceiling: int | None = None,
    ) -> list[Entry]:
        """Rows for the file table: one directory's listing, which `q` narrows rather than
        turning into a search. The recursive search it once was scanned all 24.6k entries
        to answer with bare basenames, and could never return the directory being typed
        towards. `ix_entries_parent` keeps it one level however large the library grows.

        `ceiling` is the guest catalogue's: only rows `Entry.visible` would pass. None, the
        fleet's own view, shows everything.
        """
        conn = self._connect()
        if conn is None:
            return []
        where = ["parent IS ?"]
        params: list[object] = [path]

        if q:
            where.append("name LIKE ? ESCAPE '\\'")
            params.append(f"%{_escape_like(q)}%")

        if ceiling is not None:
            where.append("COALESCE(clearance, ?) <= ?")
            params += [UNCLEARED, ceiling]

        order = SORTS.get(sort, SORTS["name"])
        sql = (
            f"SELECT {_COLUMNS} FROM entries WHERE {' AND '.join(where)} "
            f"ORDER BY {order} LIMIT ?"
        )
        params.append(limit)
        try:
            rows = conn.execute(sql, params).fetchall()
        except sqlite3.Error:
            return []
        finally:
            conn.close()
        return [Entry.from_row(r) for r in rows]

    def search(
        self, q: str, *, ceiling: int, limit: int = 100, offset: int = 0
    ) -> list[Entry]:
        """Files and folders anywhere in the library whose name, title or author hold every
        word of `q`, among those a guest with `ceiling` may see. The guest catalogue's:
        `children()` deliberately stays one level.

        Each word is a scan of `fold` (16-19 ms for three columns over 24.7k rows on pi5,
        2026-12-03; no index would serve a substring). Ordered by `path`, so a second page
        continues the first.
        """
        terms = _fold(q).split()[:MAX_TERMS]
        if not terms:
            return []
        conn = self._connect()
        if conn is None:
            return []
        where = ["COALESCE(clearance, ?) <= ?"]
        params: list[object] = [UNCLEARED, ceiling]
        for term in terms:
            where.append("fold LIKE ? ESCAPE '\\'")
            params.append(f"%{_escape_like(term)}%")
        sql = (
            f"SELECT {_COLUMNS} FROM entries WHERE {' AND '.join(where)} "
            "ORDER BY path LIMIT ? OFFSET ?"
        )
        params += [limit, max(0, offset)]
        try:
            rows = conn.execute(sql, params).fetchall()
        except sqlite3.Error:
            return []
        finally:
            conn.close()
        return [Entry.from_row(r) for r in rows]

    def servable(self, entry: Entry) -> Path | None:
        """The file a download of `entry` may open, or None.

        The index vouched for the path when it walked; this asks the filesystem again,
        because a download opens what is there now. A plain file is itself. A link must
        still lead into the vault by its own words, as the walk demands, *and* to the blob
        the index recorded: re-pointed at another book it would be served under this
        entry's clearance. The vault path is returned, so the link is read once and not
        again by whoever opens it. Anything else -- a directory, a FIFO, a link elsewhere
        -- is not a book.

        The folders above it are asked too. The walk descends into no link, so every
        indexed path ran through real directories; one since replaced by a link would
        carry the same path into a tree nobody indexed -- `urantia-library/`, say. The
        root itself may be reached through a link (Termux's `~/sd`), hence both sides
        resolved.
        """
        if entry.is_dir or not entry.path:
            return None
        root = os.path.abspath(self.root)
        full = os.path.join(root, entry.path)
        try:
            walked = os.path.normpath(
                os.path.join(os.path.realpath(root), os.path.dirname(entry.path))
            )
            if os.path.realpath(os.path.dirname(full)) != walked:
                return None
            mode = os.lstat(full).st_mode
            if stat.S_ISREG(mode):
                return Path(full)
            if not stat.S_ISLNK(mode) or not entry.blob:
                return None
            target = _vault_target(full, os.path.join(root, ".data"))
            if target is None or os.path.basename(target) != entry.blob:
                return None
            return Path(target) if stat.S_ISREG(os.lstat(target).st_mode) else None
        except OSError:
            return None

    def subtree(self, path: str) -> list[Entry]:
        """Every entry below `path`, not including it, in one query.

        A half-open range on the `path` primary key, the idiom `max_file_size` and
        `Manifests.presence` explain. It replaced a walk that asked `children()` once per
        directory: 3,846 connections and queries to record a Full Sync, 817 ms against
        42 ms measured on the live index, run on the event loop as each push finished --
        and capped at 20,000 children a directory, silently.
        """
        path = normalise(path)
        conn = self._connect()
        if conn is None:
            return []
        sql = f"SELECT {_COLUMNS} FROM entries"
        params: tuple = ()
        if path:
            sql += " WHERE path >= ? AND path < ?"
            params = (f"{path}/", f"{path}0")
        try:
            rows = conn.execute(sql, params).fetchall()
        except sqlite3.Error:
            return []
        finally:
            conn.close()
        return [Entry.from_row(r) for r in rows]

    def child_count(self, path: str) -> tuple[int, int]:
        """`(rows, bytes)` directly under `path`, directories included: the filter
        counter's denominator (`26 → 9 matches`)."""
        conn = self._connect()
        if conn is None:
            return (0, 0)
        try:
            row = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(size), 0) FROM entries "
                "WHERE parent IS ?",
                (path,),
            ).fetchone()
        except sqlite3.Error:
            return (0, 0)
        finally:
            conn.close()
        return (row[0], row[1])

    def max_file_size(self, paths: Sequence[str]) -> int:
        """Largest single *file* at or under any of `paths`, for the FAT32 4 GiB warning.
        Not `Entry.size`, which is a directory's recursive total: that warned about 68.7 GB
        in a library whose largest file is 786 MB. `is_dir = 0` is the point."""
        if not paths:
            return 0
        conn = self._connect()
        if conn is None:
            return 0
        clauses = []
        params: list[object] = []
        for raw in paths:
            path = normalise(raw)
            if not path:
                # The root: every file is under it.
                clauses = []
                params = []
                break
            # A half-open range, not LIKE: see `Manifests.presence` (6.72 -> 0.16 ms here).
            clauses.append("(path = ? OR (path >= ? AND path < ?))")
            params += [path, f"{path}/", f"{path}0"]

        sql = "SELECT COALESCE(MAX(size), 0) FROM entries WHERE is_dir = 0"
        if clauses:
            sql += " AND (" + " OR ".join(clauses) + ")"
        try:
            row = conn.execute(sql, params).fetchone()
        except sqlite3.Error:
            return 0
        finally:
            conn.close()
        return int(row[0] or 0)

    def ancestors(self, path: str) -> list[Entry]:
        """Root-first chain for the breadcrumb, excluding `path` itself."""
        out: list[Entry] = []
        parts = [p for p in path.split("/") if p]
        acc = ""
        for part in parts[:-1]:
            acc = f"{acc}/{part}" if acc else part
            found = self.entry(acc)
            if found:
                out.append(found)
        return out

    def vault_totals(self) -> tuple[int, int]:
        """``(files, bytes)`` of the vault, for a mirror's estimate, without walking it: the
        distinct hashes the index records are the vault's contents. DISTINCT, because two
        paths sharing a blob are one vault file. A floor: urantia-library/ is not indexed."""
        conn = self._connect()
        if conn is None:
            return (0, 0)
        try:
            row = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(size), 0) FROM "
                "(SELECT DISTINCT blob, size FROM entries "
                " WHERE blob IS NOT NULL AND is_dir = 0)"
            ).fetchone()
        except sqlite3.Error:
            return (0, 0)
        finally:
            conn.close()
        return (int(row[0]), int(row[1])) if row else (0, 0)

    def excluded_roots(self, patterns: Sequence[str]) -> list[Entry]:
        """The top-most entries `patterns` hold back from a push (see `ExcludeRules`):
        each directory's `files` and `size` already total what is below it, so any view's
        excluded share is a sum over the roots under it, with no walk per request.

        One walk of the index per pattern list and index generation -- note9, s4a and alice
        share a list -- parents before children, so a directory inherits its parent's
        answer and only a directory not already held back is matched.
        """
        key = tuple(patterns)
        rules = ExcludeRules(key)
        if not rules:
            return []
        generation = self.meta().indexed_at
        hit = self._excluded.get(key)
        if hit is not None and hit[0] == generation:
            return hit[1]
        conn = self._connect()
        if conn is None:
            return []
        try:
            # Three columns, not `subtree("")`: building 24.6k Entry objects was 174 ms of
            # a 220 ms walk, and only the roots need one.
            rows = conn.execute("SELECT path, parent, is_dir FROM entries").fetchall()
            found: list[str] = []
            out_dirs: set[str] = set()
            for path, parent, is_dir in sorted(rows, key=lambda r: r[0].count("/")):
                if (parent or "") in out_dirs:
                    if is_dir:
                        out_dirs.add(path)
                elif rules.matches(path, bool(is_dir)):
                    found.append(path)
                    if is_dir:
                        out_dirs.add(path)
            roots = [
                Entry.from_row(r)
                for path in sorted(found)
                if (r := conn.execute(
                    f"SELECT {_COLUMNS} FROM entries WHERE path = ?", (path,)
                ).fetchone())
            ]
        except sqlite3.Error:
            return []
        finally:
            conn.close()
        self._excluded[key] = (generation, roots)
        return roots

    def all_file_paths(self) -> set[str]:
        """Every file path in the library, for set comparisons against a device."""
        conn = self._connect()
        if conn is None:
            return set()
        try:
            return {r[0] for r in conn.execute("SELECT path FROM entries WHERE is_dir = 0")}
        except sqlite3.Error:
            return set()
        finally:
            conn.close()

    def catalog_gaps(self, held_back: Sequence[str] = ()) -> CatalogGaps | None:
        """Does the catalogue say what the library's files are, and nothing more?

        Its `book_locations` against the index's files, by path, both ways. The two are made
        at different moments by different hosts and nothing else compares them: a pull that
        brought 29 books without their rows ended green, and so did the Replicate that sent
        that catalogue on (2026-12-25). Both jobs ask this now and say what it finds.

        `held_back` is what the tree was deliberately given less of -- a pull's or a push's
        exclude patterns -- so a location under one is no gap; neither is one under
        SKIP_TOPLEVEL, which the index never walks (`Recommended/` holds three). None when
        there is nothing to compare: no index, no catalogue, or one with no such table.
        Blocking, tens of milliseconds for 21k files: call it on a worker thread.
        """
        catalog = Path(self.settings.catalog_db)
        if not catalog.exists():
            return None
        conn = self._connect()
        if conn is None:
            return None
        try:
            # mode=ro and not immutable, as `_enrich` opens it: on a host that serves, the
            # catalogue is a live database with a writer.
            conn.execute(
                "ATTACH DATABASE ? AS cat",
                (f"file:{urllib.parse.quote(str(catalog))}?mode=ro",),
            )
            files = conn.execute("SELECT count(*) FROM entries WHERE is_dir = 0").fetchone()[0]
            # EXCEPT, not NOT EXISTS: it sorts both sides once and needs no index of theirs.
            unlisted = [r[0] for r in conn.execute(
                "SELECT path FROM entries WHERE is_dir = 0 "
                "EXCEPT SELECT symlink_path FROM cat.book_locations"
            )]
            absent = [r[0] for r in conn.execute(
                "SELECT symlink_path FROM cat.book_locations "
                "EXCEPT SELECT path FROM entries WHERE is_dir = 0"
            )]
        except sqlite3.Error:
            return None
        finally:
            conn.close()

        rules = ExcludeRules(held_back)

        def expected_here(path: str) -> bool:
            parts = path.split("/")
            if parts[0] in SKIP_TOPLEVEL:
                return False
            if rules.matches(path, False):
                return False
            # rsync never descends into an excluded directory, so one above it is enough.
            return not any(
                rules.matches("/".join(parts[:n]), True) for n in range(1, len(parts))
            )

        return CatalogGaps(
            files=int(files),
            unlisted=tuple(unlisted),
            absent=tuple(p for p in absent if expected_here(p)),
        )

    # --- writing ---------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._running

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def reindex(self) -> IndexMeta:
        """Rebuild the index. Blocking — call this on a worker thread."""
        with self._lock:
            if self._running:
                return self.meta()
            self._running = True
        started = time.time()
        tmp = self.db_path.with_suffix(".db.tmp")
        try:
            tmp.unlink(missing_ok=True)
            tmp.parent.mkdir(parents=True, exist_ok=True)
            # uri=True so _enrich can ATTACH the catalog read-only by URI.
            conn = sqlite3.connect(tmp, uri=True)
            try:
                conn.executescript(SCHEMA)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                counters = _Counters()
                insert_sql = (
                    "INSERT OR REPLACE INTO entries "
                    f"({_WALK_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
                )
                with conn:
                    _walk(
                        self.root,
                        counters,
                        lambda rows: conn.executemany(insert_sql, rows),
                    )
                enriched = _enrich(conn, self.settings.catalog_db)
                _roll_up(conn)
                if counters.foreign:
                    log.warning(
                        "library: %d links lead outside the vault and are not indexed: %s",
                        counters.foreign, ", ".join(counters.foreign_examples),
                    )
                duration = time.time() - started
                with conn:
                    conn.executemany(
                        "INSERT OR REPLACE INTO meta (k, v) VALUES (?, ?)",
                        [
                            ("indexed_at", str(time.time())),
                            ("entry_count", str(counters.entries)),
                            ("file_count", str(counters.files)),
                            ("total_bytes", str(counters.total_bytes)),
                            ("duration", f"{duration:.2f}"),
                            ("errors", str(counters.errors)),
                            ("foreign", str(counters.foreign)),
                            ("enriched", str(enriched)),
                            ("root", str(self.root)),
                        ],
                    )
                conn.execute("PRAGMA optimize")
            finally:
                conn.close()
            # Atomic publish. Readers holding the old inode finish undisturbed.
            os.replace(tmp, self.db_path)
            self._last_error = None
        except Exception as exc:  # noqa: BLE001 - surfaced in the UI, never fatal
            if str(exc) != self._last_error:
                # Once per distinct fault, not every reindex_interval.
                log.warning("library reindex failed: %s", exc)
            self._last_error = str(exc)
            tmp.unlink(missing_ok=True)
        finally:
            self._running = False
        return self.meta()


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class _Counters:
    def __init__(self) -> None:
        self.entries = 0
        self.files = 0
        self.total_bytes = 0
        self.errors = 0
        #: Links that lead anywhere but into the vault, left out of the index (`_walk`).
        self.foreign = 0
        self.foreign_examples: list[str] = []


def blob_from_link(target: str) -> str | None:
    """The vault hash a symlink target names, or None. Shared with `scan.parse_line`,
    which reads link targets out of a CAS node's listing."""
    base = os.path.basename(target)
    return base if _BLOB_RE.match(base) else None


def _blob_of(dir_entry: os.DirEntry) -> str | None:
    """The vault hash a library symlink points at, if it points at one."""
    try:
        if not dir_entry.is_symlink():
            return None
        target = os.readlink(dir_entry.path)
    except OSError:
        return None
    return blob_from_link(target)


def _vault_target(path: str, vault: str) -> str | None:
    """The blob in `vault` the symlink at `path` leads to, by its own words, or None.
    Lexical, so a link that only reaches the vault through another link does not count."""
    try:
        target = os.readlink(path)
    except OSError:
        return None
    resolved = os.path.normpath(os.path.join(os.path.dirname(path), target))
    if os.path.dirname(resolved) == vault and _BLOB_RE.match(os.path.basename(resolved)):
        return resolved
    return None


def _into_vault(path: str, vault: str) -> bool:
    return _vault_target(path, vault) is not None


def _walk(
    root: Path,
    counters: _Counters,
    flush: Callable[[list[tuple]], None],
    batch_size: int = 2000,
) -> None:
    """Walk the library, handing `flush` batches of index rows. Directory rows carry
    recursive `files`/`size` totals, so the depth-first recursion pushes rows through a
    callback rather than yielding them.

    A link is a book only if it leads into this library's vault. Any other link is left
    out and counted (`foreign`): the tree arrives from an upstream that serves the public,
    and a push's -L would otherwise send a device whatever file of this host's the link
    names. Plain files are left alone -- what they hold came with them.

    A reader's sidecar folder (`config.SIDECAR_DIR_SUFFIX`) is not descended into: what
    it holds is one person's reading of a book, not a book."""
    batch: list[tuple] = []
    vault = os.path.join(os.path.abspath(root), ".data")

    def descend(abs_dir: Path, rel_dir: str, depth: int) -> tuple[int, int]:
        n_files = 0
        n_bytes = 0
        try:
            scanner = os.scandir(abs_dir)
        except OSError:
            counters.errors += 1
            return (0, 0)

        with scanner:
            for item in scanner:
                if depth == 0 and item.name in SKIP_TOPLEVEL:
                    continue
                rel = f"{rel_dir}/{item.name}" if rel_dir else item.name
                try:
                    is_dir = item.is_dir(follow_symlinks=False)
                except OSError:
                    counters.errors += 1
                    continue

                if is_dir:
                    if item.name.endswith(SIDECAR_DIR_SUFFIX):
                        continue
                    sub_files, sub_bytes = descend(Path(item.path), rel, depth + 1)
                    try:
                        mtime = int(item.stat(follow_symlinks=False).st_mtime)
                    except OSError:
                        mtime = 0
                    batch.append(
                        (rel, rel_dir, item.name, 1, None, sub_bytes, mtime,
                         sub_files, None, None, None)
                    )
                    counters.entries += 1
                    n_files += sub_files
                    n_bytes += sub_bytes
                else:
                    try:
                        is_link = item.is_symlink()
                    except OSError:
                        counters.errors += 1
                        continue
                    if is_link and not _into_vault(item.path, vault):
                        counters.foreign += 1
                        if len(counters.foreign_examples) < 5:
                            counters.foreign_examples.append(rel)
                        continue
                    try:
                        # follow_symlinks=True: size and mtime belong to the vault blob.
                        st = item.stat()
                    except OSError:
                        counters.errors += 1  # dangling link
                        continue
                    ext = os.path.splitext(item.name)[1].lower().lstrip(".") or None
                    batch.append(
                        (rel, rel_dir, item.name, 0, ext, st.st_size, int(st.st_mtime),
                         None, _blob_of(item), None, None)
                    )
                    counters.entries += 1
                    counters.files += 1
                    counters.total_bytes += st.st_size
                    n_files += 1
                    n_bytes += st.st_size

                if len(batch) >= batch_size:
                    flush(batch)
                    batch.clear()

        return (n_files, n_bytes)

    descend(root, "", 0)
    if batch:
        flush(batch)


def _enrich(conn: sqlite3.Connection, catalog_db: Path) -> int:
    """Fold title, author and clearance in from urantia-library's catalog, keyed on the
    blob hash. Optional: a missing or locked `lib.db` costs the columns, and a book left
    without a clearance is `UNCLEARED` -- the guest catalogue then shows less, never more.
    Never written."""
    if not Path(catalog_db).exists():
        return 0
    try:
        conn.execute(
            "ATTACH DATABASE ? AS cat", (f"file:{catalog_db}?mode=ro",)
        )
    except sqlite3.Error:
        return 0
    try:
        # A catalogue from before `clearance` still gives titles.
        known = {row[1] for row in conn.execute("PRAGMA cat.table_info(books)")}
        columns = ["title", "author"] + (["clearance"] if "clearance" in known else [])
        with conn:
            cur = conn.execute(
                f"UPDATE entries SET ({', '.join(columns)}) = "
                f"  (SELECT {', '.join('b.' + c for c in columns)} "
                "    FROM cat.books b WHERE b.id = entries.blob) "
                "WHERE blob IS NOT NULL "
                "  AND EXISTS (SELECT 1 FROM cat.books b WHERE b.id = entries.blob)"
            )
            return cur.rowcount or 0
    except sqlite3.Error:
        return 0
    finally:
        try:
            conn.execute("DETACH DATABASE cat")
        except sqlite3.Error:
            pass


def _fold(text: str | None) -> str:
    """The one form both sides of a search are compared in. SQLite's LIKE folds ASCII
    only, and the titles are largely Cyrillic; NFC first, because a title typed with a
    combining accent and one stored precomposed are otherwise different strings."""
    return unicodedata.normalize("NFC", text or "").casefold()


def _roll_up(conn: sqlite3.Connection) -> None:
    """The two columns the guest catalogue reads, once the catalogue has been folded in.

    `fold` for every row. COALESCE, because `||` with a NULL is NULL and more than half the
    library has no author: those books would match no search at all.

    `clearance` for every directory: the lowest among the files beneath it, so a folder is
    listed exactly when it holds something the guest may see. Bottom-up from one read of
    the files -- a query per directory would be a LIKE prefix, which this index never uses
    (see `subtree`). A directory with no files keeps NULL.
    """
    conn.create_function("libnodes_fold", 1, _fold, deterministic=True)
    lowest: dict[str, int] = {}
    files = conn.execute(
        "SELECT parent, COALESCE(clearance, ?) FROM entries WHERE is_dir = 0",
        (UNCLEARED,),
    ).fetchall()
    for parent, clearance in files:
        folder = parent or ""
        # Stop at the first ancestor already this low: those above it are too.
        while folder and lowest.get(folder, clearance + 1) > clearance:
            lowest[folder] = clearance
            folder = folder.rpartition("/")[0]
    with conn:
        conn.execute(
            "UPDATE entries SET fold = libnodes_fold("
            "  name || ' ' || COALESCE(title, '') || ' ' || COALESCE(author, ''))"
        )
        conn.executemany(
            "UPDATE entries SET clearance = ? WHERE path = ? AND is_dir = 1",
            [(clearance, folder) for folder, clearance in lowest.items()],
        )


__all__ = [
    "Entry",
    "IndexMeta",
    "blob_from_link",
    "LibraryIndex",
    "PathError",
    "SCHEMA_VERSION",
    "SORTS",
    "UNCLEARED",
    "normalise",
]
