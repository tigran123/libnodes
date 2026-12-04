"""The guest catalogue: the library for a device nobody registered.

A browser gets a page at /books, an e-reader's OPDS client a feed at /opds, and both
fetch a book from /books/get/<path>. No ssh, no key, no row in devices.yaml: this is how
a friend on the hotspot, or a Kobo away from home, gets a book.

Guarantees, each pinned in tests/test_guest.py:

- Read-only, and apart from the fleet. Every route is GET or HEAD, reads the index and
  nothing else, and `auth.AuthMiddleware` opens these paths only while `LIBNODES_GUEST`
  is on. No page here extends base.html or takes `base_context`: both would show a
  visitor the fleet.
- Nothing is served that the index does not hold (so nothing under `SKIP_TOPLEVEL`),
  and what it holds is asked of the filesystem again at the moment of serving
  (`LibraryIndex.servable`).
- Clearance fails closed. A guest sees a book only if the catalogue rates it at or below
  `LIBNODES_GUEST_CLEARANCE`; one the catalogue does not know is `library.UNCLEARED`. A
  folder they may not see answers 404, exactly as one that does not exist.
- A book is always an attachment, never a page: some are HTML, and rendered here they
  would run their scripts on the fleet's own origin.

Handlers are plain `def`, so they run on the thread pool: a search is a scan of the index,
and an anonymous one must not hold the event loop the job runner and the dock share.
"""

from __future__ import annotations

import ipaddress
import re
import time
from email.utils import formatdate, parsedate_to_datetime
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response

from .. import opds
from ..auth import GUEST_HOME
from ..deps import state, theme_of
from ..library import Entry, PathError
from ..state import AppState
from ..templating import templates

router = APIRouter()

#: Search results to a page, in the feed and on the page alike. A folder is never paged:
#: the widest in the library holds 306 entries (pi5, 2026-12-03).
PAGE = 100


def _not_found() -> Response:
    return PlainTextResponse("Not found\n", status_code=404)


def _entry(app: AppState, path: str) -> Entry | None:
    """`index.entry`, with a path it refuses read as one it does not hold. Never
    `require()`: its PathError is answered by main.py with a fragment of the fleet's UI."""
    try:
        return app.index.entry(path)
    except PathError:
        return None


def _folder(app: AppState, path: str) -> Entry | None:
    """The directory at `path`, if a guest may see it. The root always is."""
    entry = _entry(app, path)
    if entry is None or not entry.is_dir:
        return None
    if entry.path and not entry.visible(app.settings.guest_clearance):
        return None
    return entry


def _listing(app: AppState, folder: Entry) -> list[Entry]:
    return app.index.children(folder.path, ceiling=app.settings.guest_clearance)


def _found(app: AppState, q: str, page: int) -> tuple[list[Entry], bool]:
    """One page of search results, and whether another follows."""
    rows = app.index.search(
        q,
        ceiling=app.settings.guest_clearance,
        limit=PAGE + 1,
        offset=(page - 1) * PAGE,
    )
    return rows[:PAGE], len(rows) > PAGE


def _parent(path: str) -> str:
    return path.rpartition("/")[0]


# ------------------------------------------------------------------- OPDS --


#: When this process began. What a feed holds follows from the index and from settings
#: read once at start (`guest_clearance`), so it is as new as the later of the two.
_BORN = time.time()


def _changed(app: AppState) -> int:
    return int(max(app.index.meta().indexed_at or 0, _BORN))


def _unchanged_since(header: str | None, changed: int) -> bool:
    if not header:
        return False
    try:
        return parsedate_to_datetime(header).timestamp() >= changed
    except (TypeError, ValueError):
        return False


def _feed(request: Request, body: bytes, media_type: str = opds.FEED_MEDIA_TYPE) -> Response:
    """One OPDS document, in the three ways a reader asks for it.

    KOReader as released (v2024.11 to v2026.07.1, `OPDSBrowser:parseFeed`) sends a HEAD
    before every GET -- for a folder, a search and the search description alike -- and
    keeps what it fetched under the `Last-Modified` the HEAD came back with. So every
    route here answers HEAD, where `@router.get` alone answered 405 (seen from a Kobo,
    2026-12-03), and says when it changed, or the reader fetches every folder again on
    every visit. Its development branch asks with `If-Modified-Since` instead.

    The date must move whenever the answer could: a reader shows its kept copy for as
    long as the date stands (`_changed`).
    """
    changed = _changed(state(request))
    headers = {"Last-Modified": formatdate(changed, usegmt=True)}
    if _unchanged_since(request.headers.get("if-modified-since"), changed):
        return Response(status_code=304, headers=headers)
    if request.method == "HEAD":
        # What the GET would say, its length included, and nothing after it.
        headers["Content-Length"] = str(len(body))
        return Response(media_type=media_type, headers=headers)
    return Response(body, media_type=media_type, headers=headers)


@router.api_route("/opds", methods=["GET", "HEAD"])
def opds_folder(request: Request, p: str = ""):
    app = state(request)
    folder = _folder(app, p)
    if folder is None:
        return _not_found()
    return _feed(
        request,
        opds.feed(
            title=folder.name if folder.path else "Library",
            self_href=opds.folder_href(folder.path),
            up_href=opds.folder_href(_parent(folder.path)) if folder.path else None,
            entries=_listing(app, folder),
        ),
    )


@router.api_route("/opds/search", methods=["GET", "HEAD"])
def opds_search(request: Request, q: str = "", page: int = 1):
    app = state(request)
    page = max(1, page)
    rows, more = _found(app, q, page)
    return _feed(
        request,
        opds.feed(
            title=f"Search: {q}",
            self_href=opds.search_href(q, page),
            up_href=opds.ROOT_HREF,
            next_href=opds.search_href(q, page + 1) if more else None,
            entries=rows,
            where=True,
        ),
    )


@router.api_route("/opds/osd", methods=["GET", "HEAD"])
def opds_search_description(request: Request):
    return _feed(
        request, opds.search_description(str(request.base_url)), opds.OSD_TYPE
    )


# ---------------------------------------------------------------- browser --


def _page_href(path: str = "", q: str = "", page: int = 1) -> str:
    args = []
    if path:
        args.append(f"p={quote(path, safe='')}")
    if q:
        args.append(f"q={quote(q, safe='')}")
    if page > 1:
        args.append(f"page={page}")
    return GUEST_HOME + ("?" + "&".join(args) if args else "")


def _row(entry: Entry, where: bool) -> dict:
    return {
        "name": entry.name,
        "is_dir": entry.is_dir,
        "href": _page_href(entry.path) if entry.is_dir else opds.book_href(entry.path),
        "kind": opds.kind(entry),
        "size": entry.size,
        "title": entry.title,
        "author": entry.author,
        "where": entry.parent if where else "",
        "where_href": _page_href(entry.parent or "") if where else "",
    }


def _crumbs(path: str) -> list[dict]:
    out = []
    acc = ""
    for part in [p for p in path.split("/") if p]:
        acc = f"{acc}/{part}" if acc else part
        out.append({"name": part, "href": _page_href(acc)})
    return out


@router.get(GUEST_HOME, response_class=HTMLResponse)
def guest_page(request: Request, p: str = "", q: str = "", page: int = 1):
    app = state(request)
    folder = _folder(app, p)
    if folder is None:
        return _not_found()
    page = max(1, page)
    q = q.strip()
    if q:
        entries, more = _found(app, q, page)
    else:
        entries, more = _listing(app, folder), False

    # Deliberately thin, as the login page's is: nothing `base_context` collects.
    ctx = {
        "request": request,
        "theme": theme_of(request),
        "home": GUEST_HOME,
        "path": folder.path,
        "crumbs": _crumbs(folder.path),
        "q": q,
        "rows": [_row(e, where=bool(q)) for e in entries],
        "ready": app.index.meta().ready,
        "page": page,
        "next_href": _page_href(folder.path, q, page + 1) if more else "",
        "back_href": _page_href(folder.path),
        "opds_url": _catalogue_address(request),
        "asks_password": bool(app.settings.guest_password.get_secret_value()),
    }
    return templates.TemplateResponse(request, "guest.html", ctx)


def _catalogue_address(request: Request) -> str:
    """The OPDS root as a reader should be told it: by the address this connection
    arrived on, not by the name the browser typed.

    A name such as `pi` resolves where the visitor's machine was taught it (a hosts file,
    the router's DNS), and an e-reader on the same Wi-Fi may never have been; an IP
    reaches this host from anything on the LAN. uvicorn puts the accepting socket's own
    address in `scope["server"]`, which is concrete even on a 0.0.0.0 bind. A loopback,
    link-local or non-IP one (a proxy on this host, a test client) is nothing a reader can
    use, and the Host header stands.
    """
    named = str(request.base_url).rstrip("/") + opds.ROOT_HREF
    server = request.scope.get("server")
    if not server:
        return named
    try:
        ip = ipaddress.ip_address(server[0])
    except ValueError:
        return named
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
        return named
    scheme = request.url.scheme
    netloc = f"[{ip}]" if ip.version == 6 else str(ip)
    port = server[1]
    if port and port != {"http": 80, "https": 443}.get(scheme):
        netloc += f":{port}"
    return f"{scheme}://{netloc}{opds.ROOT_HREF}"


# --------------------------------------------------------------- download --


# What a quoted header value cannot hold: the quote that would end it, the backslash that
# would escape it, and any control character -- a newline in a filename would otherwise
# begin a header of its own. None of pi5's 20,882 names has one (2026-12-03).
_UNQUOTABLE = re.compile(r'["\\\x00-\x1f\x7f]')


def _disposition(name: str) -> str:
    """`Content-Disposition` for a book: an attachment, named twice.

    `filename*=` is the standard's spelling and the one a browser takes. KOReader,
    whose catalogue was added with "Use server filenames", reads only a quoted
    `filename="..."` (`OPDSBrowser:getServerFileName`) and takes it byte for byte. With
    `filename*=` alone -- all Starlette sends for a name with a space or a letter outside
    ASCII, 736 of pi5's files -- v2025.10 saves the book under the URL's last segment,
    percent signs and all, and v2025.04 has no name to save under. So the quoted form
    carries the name as UTF-8, which is latin-1 here only because that is how Starlette
    puts a header on the wire.
    """
    quoted = _UNQUOTABLE.sub("_", name).encode("utf-8").decode("latin-1")
    return f"attachment; filename=\"{quoted}\"; filename*=UTF-8''{quote(name, safe='')}"


@router.api_route("/books/get/{path:path}", methods=["GET", "HEAD"])
def guest_download(request: Request, path: str):
    app = state(request)
    entry = _entry(app, path)
    if entry is None or entry.is_dir or not entry.visible(app.settings.guest_clearance):
        return _not_found()
    found = app.index.servable(entry)
    if found is None:
        return _not_found()
    return FileResponse(
        found,
        media_type=opds.mime_type(entry.name),
        headers={
            "Content-Disposition": _disposition(entry.name),
            "X-Content-Type-Options": "nosniff",
        },
    )
