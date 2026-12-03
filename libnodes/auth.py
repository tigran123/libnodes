"""The lock on the front door: one shared password, one signed cookie.

The service binds 0.0.0.0 and every button drives real hardware. Guarantees: nothing
outside OPEN_PATHS is served without a valid cookie (a middleware, so a route added later
is covered by construction); a fragment request never receives a page (`_deny`); and a
password change ends every session, the signing key being derived from it. A cookie, not a
header, because /jobs/stream is an EventSource, which cannot send one.

One exception, and only by setting: with `LIBNODES_GUEST` on, a GET or HEAD under
GUEST_PATHS is served without the cookie -- the read-only catalogue of `routes/guest.py`,
behind its own HTTP Basic password if one is set. Nothing else opens, and a host that
turns guest on with no main password closes its fleet pages rather than leaving them to
the strangers it has just invited (`_fleet_closed`).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import secrets
import time
from urllib.parse import quote, urlsplit

from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from .config import get_settings

COOKIE = "libnodes_session"

LOGIN_PATH = "/login"

#: The deliberate holes, all in one place: /static (the login page needs its styles),
#: /healthz (restart checks poll it; counts only, no names), /login and /logout. Exact
#: paths, /static the one prefix, so a future /healthz-detail is not born unprotected.
OPEN_PATHS = frozenset({"/healthz", "/login", "/logout"})
OPEN_PREFIX = "/static/"

#: The guest catalogue: the browser page and its downloads, and the OPDS feeds. Exact
#: paths and their own subtrees, for the reason above. Open only while `settings.guest`
#: is on, and only to GET and HEAD, so a POST added under either is closed by construction.
GUEST_PATHS = frozenset({"/books", "/opds"})
GUEST_PREFIXES = ("/books/", "/opds/")
GUEST_HOME = "/books"
GUEST_METHODS = frozenset({"GET", "HEAD"})

#: The whole pages, where `safe_next` may send a browser after login. A page missing here
#: still works; login just lands on /devices instead.
PAGES = frozenset(
    {
        "/",
        "/devices",
        "/library",
        "/jobs",
        "/settings",
    }
)


def _signing_key(password: str) -> bytes:
    """The cookie key, derived from the password: changing it ends every session, with
    no key file to keep. blake2b is keyed natively, so no HMAC is needed."""
    return hashlib.blake2b(
        password.encode("utf-8"), person=b"libnodes-key", digest_size=32
    ).digest()


def _sign(expiry: int, key: bytes) -> str:
    return hashlib.blake2b(
        str(expiry).encode("ascii"), key=key, digest_size=16
    ).hexdigest()


def mint(password: str, ttl: float) -> str:
    """`1789458123.9f86d081…`: an expiry and its signature. One password, so no identity."""
    expiry = int(time.time() + ttl)
    return f"{expiry}.{_sign(expiry, _signing_key(password))}"


def verify(token: str, password: str) -> bool:
    """True only for a signature we produced, over an expiry still in the future."""
    raw, _, signature = token.partition(".")
    if not signature:
        return False
    try:
        expiry = int(raw)
    except ValueError:
        return False
    if expiry <= time.time():
        return False
    return hmac.compare_digest(signature, _sign(expiry, _signing_key(password)))


def check_password(given: str, configured: str) -> bool:
    # As bytes: compare_digest raises on a non-ASCII str, which locked out a Cyrillic password.
    return bool(configured) and secrets.compare_digest(
        given.encode("utf-8"), configured.encode("utf-8")
    )


def is_open(path: str) -> bool:
    return path in OPEN_PATHS or path.startswith(OPEN_PREFIX)


def is_guest(path: str) -> bool:
    return path in GUEST_PATHS or path.startswith(GUEST_PREFIXES)


def basic_password(header: str | None) -> str | None:
    """The password an `Authorization: Basic` header carries, or None for anything else:
    no header, another scheme, or one too mangled to read. The user name is ignored --
    there is one guest password and no guests to tell apart."""
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        decoded = base64.b64decode(token.strip(), validate=True).decode("utf-8")
    except ValueError:  # binascii.Error and UnicodeDecodeError are both ValueErrors
        return None
    _user, colon, password = decoded.partition(":")
    return password if colon else None


def authenticated(request: Request, password: str) -> bool:
    token = request.cookies.get(COOKIE)
    return bool(token) and verify(token, password)


def safe_next(target: str | None) -> str:
    """Where to land after login: a real page, else /devices. Never off-site (`//x` is
    absolute to a browser) and never a fragment -- a stale tab's poll once sent login to
    `/devices/rows`, an unstyled wall of names."""
    if not target or not target.startswith("/") or target.startswith("//"):
        return "/devices"
    # A backslash is a slash to some parsers.
    if "\\" in target or "\n" in target or "\r" in target:
        return "/devices"
    if urlsplit(target).path not in PAGES:
        return "/devices"
    return target


def _current_page(request: Request) -> str | None:
    """The page an htmx request came from (HX-Current-URL), path and query only -- the
    request's own path is a fragment endpoint."""
    raw = request.headers.get("HX-Current-URL")
    if not raw:
        return None
    parts = urlsplit(raw)
    return parts.path + (f"?{parts.query}" if parts.query else "")


def _ask_basic() -> Response:
    """What makes a browser show its password box and an OPDS client report a bad login."""
    return Response(
        status_code=401,
        headers={"WWW-Authenticate": 'Basic realm="LibNodes library", charset="UTF-8"'},
    )


def _fleet_closed(request: Request) -> Response:
    """Guest on, no main password: the catalogue is all this host serves. The fail-open
    default was a decision about a home LAN; turning guest on says who else is here."""
    if request.url.path == "/":
        return RedirectResponse(GUEST_HOME, status_code=303)
    return PlainTextResponse(
        "Guest access is on and no LIBNODES_PASSWORD is set, so the fleet pages are "
        "closed. Set a password to manage this host.\n",
        status_code=403,
    )


def _deny(request: Request, guest: bool = False) -> Response:
    """Turn away one unauthenticated request in the way its caller understands.

    htmx gets 401 + HX-Redirect and an empty body: htmx follows the header before looking
    at the status (verified in 2.0.4), and a login page swapped into a table row is what
    the standalone-fragment contract forbids. A browser gets a 303 to /login -- or, at the
    bare address of a host with `guest` on, to the catalogue, which is what a visitor who
    was handed that address came for. The owner's way in is /login, or any fleet page.
    """
    if request.headers.get("HX-Request") == "true":
        target = safe_next(_current_page(request))
        login = f"{LOGIN_PATH}?next={quote(target, safe='')}"
        return Response(status_code=401, headers={"HX-Redirect": login})

    if guest and request.url.path == "/":
        return RedirectResponse(GUEST_HOME, status_code=303)

    target = request.url.path
    if request.url.query:
        target = f"{target}?{request.url.query}"
    login = f"{LOGIN_PATH}?next={quote(target, safe='')}"
    return RedirectResponse(login, status_code=303)


class AuthMiddleware:
    """Pure ASGI, not BaseHTTPMiddleware, which buffers the response and would make the SSE
    dock arrive in lumps. Reads the scope only; never wraps `send` or touches `receive`."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Per request: tests repoint the cached settings.
        settings = get_settings()
        password = settings.password.get_secret_value()
        path = scope["path"]

        if is_open(path):
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        signed_in = bool(password) and authenticated(request, password)

        if settings.guest and is_guest(path) and scope["method"] in GUEST_METHODS:
            wanted = settings.guest_password.get_secret_value()
            # A signed-in owner passes too, and sees exactly what a guest would.
            if signed_in or not wanted:
                await self.app(scope, receive, send)
                return
            given = basic_password(request.headers.get("authorization"))
            if given is not None and check_password(given, wanted):
                await self.app(scope, receive, send)
                return
            if given is not None:
                # The login's flat delay: no fast oracle. A first request carries no
                # header at all and is asked at once.
                await asyncio.sleep(0.5)
            await _ask_basic()(scope, receive, send)
            return

        if not password:
            if settings.guest:
                await _fleet_closed(request)(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return

        if signed_in:
            await self.app(scope, receive, send)
            return

        await _deny(request, guest=settings.guest)(scope, receive, send)


__all__ = [
    "COOKIE",
    "GUEST_HOME",
    "GUEST_PATHS",
    "GUEST_PREFIXES",
    "LOGIN_PATH",
    "OPEN_PATHS",
    "OPEN_PREFIX",
    "PAGES",
    "AuthMiddleware",
    "authenticated",
    "basic_password",
    "check_password",
    "is_guest",
    "is_open",
    "mint",
    "safe_next",
    "verify",
]
