"""The guest catalogue: /books for a browser, /opds for a reader, /books/get/ for both.

It is the one surface a stranger is meant to reach, so these tests are about what a
stranger gets: only books, only the cleared ones, only by reading; and a feed that the
reader most of the fleet runs can actually use. Who is let through the door at all is
`test_auth.py`'s; what the index knows of clearance is `test_library.py`'s.
"""

from __future__ import annotations

import os
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from libnodes import opds
from libnodes.auth import is_guest
from libnodes.config import SKIP_TOPLEVEL

PASSWORD = "correct horse"

A = "{http://www.w3.org/2005/Atom}"
OS = "{http://a9.com/-/spec/opensearch/1.1/}"


@pytest.fixture
async def guest(guest_library, serve):
    """Guest on, beside a locked fleet: the configuration a real host would run."""
    return await serve(guest="true", password=PASSWORD)


@pytest.fixture
async def cleared(guest_library, serve):
    """The same host, with its guests cleared for everything."""
    return await serve(guest="true", password=PASSWORD, guest_clearance=100)


async def feed(client, url: str, **params) -> ET.Element:
    r = await client.get(url, params=params or None)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/atom+xml")
    return ET.fromstring(r.content)


def titles(root: ET.Element) -> list[str]:
    return [e.findtext(f"{A}title") for e in root.findall(f"{A}entry")]


def entry(root: ET.Element, title: str) -> ET.Element:
    (found,) = [e for e in root.findall(f"{A}entry") if e.findtext(f"{A}title") == title]
    return found


def link(node: ET.Element, rel: str) -> ET.Element:
    (found,) = [e for e in node.findall(f"{A}link") if e.get("rel") == rel]
    return found


def blob_of(library: Path, rel: str) -> str:
    return os.path.basename(os.readlink(library / rel))


# --- the feeds ---------------------------------------------------------------


async def test_the_root_feed_lists_the_folders_a_guest_may_open(guest):
    root = await feed(guest, "/opds")
    # Not `Plain`, which holds one file no catalogue has cleared.
    assert titles(root) == ["Fiction", "Mixed", "Science", "Web"]
    assert link(root, "start").get("href") == "/opds"
    assert link(root, "self").get("href") == "/opds"
    assert root.find(f"{A}link[@rel='up']") is None


async def test_a_folder_holding_folders_and_books_lists_both(guest):
    """285 of the real library's folders are laid out this way, and the claim that one
    OPDS feed may mix the two is what the whole design rests on."""
    root = await feed(guest, "/opds", p="Mixed")
    assert titles(root) == ["Inner", "C++ & C# 100%", "Orfeo", "Top"]

    folder = link(entry(root, "Inner"), "subsection")
    assert folder.get("href") == "/opds?p=Mixed%2FInner"
    assert folder.get("type") == opds.CATALOG_TYPE
    # A folder says nothing of how much it holds: the index's totals count books this
    # guest may not see.
    assert entry(root, "Inner").find(f"{A}content") is None

    book = link(entry(root, "Top"), opds.ACQUISITION)
    assert book.get("href") == "/books/get/Mixed/Top.pdf"
    assert link(root, "up").get("href") == "/opds"

    deeper = await feed(guest, "/opds", p="Mixed/Inner")
    assert link(deeper, "up").get("href") == "/opds?p=Mixed"


async def test_a_book_is_titled_by_its_filename_and_says_its_kind_and_size(guest, guest_library):
    """KOReader's list is one line per entry -- the title, then " - " and the author's
    name -- and draws nothing else an entry holds. So the format and the size ride where
    an author would, and the catalogue's own title and author, which KOReader would save
    the file as (`Brian Aldiss - White Mars.epub`, on a reader whose library and whose
    next push from pi5 call it `White-Mars.epub`), stay out of both."""
    root = await feed(guest, "/opds", p="Fiction/Aldiss")
    book = entry(root, "White-Mars")
    assert [a.findtext(f"{A}name") for a in book.findall(f"{A}author")] == ["EPUB · 480 B"]
    assert book.findtext(f"{A}content") == "White Mars — Brian Aldiss · EPUB · 480 B"
    blob = blob_of(guest_library, "Fiction/Aldiss/White-Mars.epub")
    assert book.findtext(f"{A}id") == f"urn:blake2b:{blob}"

    get = link(book, opds.ACQUISITION)
    # The suffix of the href is where KOReader looks first for the file's type.
    assert get.get("href") == "/books/get/Fiction/Aldiss/White-Mars.epub"
    assert get.get("type") == "application/epub+zip"
    assert get.get("length") == str(len(b"epub payload" * 40))

    # A folder's line is its name and nothing more.
    folder = entry(await feed(guest, "/opds", p="Fiction"), "Aldiss")
    assert folder.find(f"{A}author") is None


def test_a_title_plus_the_hrefs_suffix_is_the_files_own_name():
    """The other half of the rule above: only the last suffix comes off."""
    assert opds.stem("Война и мир.fb2.zip") == "Война и мир.fb2"
    assert opds.stem("White-Mars.epub") == "White-Mars"
    assert opds.stem(".hidden") == ".hidden"
    assert opds.stem("README") == "README"


async def test_an_fb2_zip_is_typed_by_its_whole_name(guest):
    """The index calls 4,197 of the real library's files plain `zip`."""
    root = await feed(guest, "/opds", p="Fiction/Толстой")
    book = entry(root, "Война и мир.fb2")
    assert book.findtext(f"{A}author/{A}name") == "FB2.ZIP · 350 B"
    assert book.findtext(f"{A}content").startswith("Война и мир — Лев Толстой · FB2.ZIP · ")
    get = link(book, opds.ACQUISITION)
    assert get.get("type") == "application/x-zip-compressed-fb2"
    assert get.get("href").endswith(".fb2.zip")
    assert opds.mime_type("x.FB2.ZIP") == "application/x-zip-compressed-fb2"
    assert opds.mime_type("x.zip") == "application/zip"
    assert opds.mime_type("x.unheard-of") == "application/octet-stream"


async def test_a_title_xml_cannot_hold_does_not_take_its_folder_with_it(guest):
    """ElementTree writes an ESC as it is, and no XML parser reads the result -- its
    own included. One real book would have emptied its whole folder on every reader."""
    r = await guest.get("/opds", params={"p": "Mixed"})
    assert b"\x1b" not in r.content
    root = ET.fromstring(r.content)
    # conftest's catalogue has an ESC in this book's title and another in its author.
    said = entry(root, "Orfeo").findtext(f"{A}content")
    assert said.startswith("Orfeo [1med Euridice — Sgambati · PDF")


async def test_a_books_address_survives_the_characters_a_url_gives_meaning_to(guest):
    """75 real names hold one of `+ # & ; %`. Unquoted, `#` ends the path and `%` starts
    an escape."""
    root = await feed(guest, "/opds", p="Mixed")
    href = link(entry(root, "C++ & C# 100%"), opds.ACQUISITION).get("href")
    assert href == "/books/get/Mixed/C%2B%2B%20%26%20C%23%20100%25.pdf"
    r = await guest.get(href)
    assert r.status_code == 200
    assert r.content == b"languages" * 30


async def test_no_hidden_top_level_name_is_offered_to_any_guest(cleared):
    """Clearance is not what keeps the vault and the credentials out: the index never
    held them. A guest cleared for everything still gets only books."""
    root = await feed(cleared, "/opds")
    assert titles(root) == ["Fiction", "Mixed", "Plain", "Science", "Web"]
    assert not SKIP_TOPLEVEL & set(titles(root))
    for hidden in (".data", "urantia-library", "CLAUDE.md"):
        assert (await cleared.get("/opds", params={"p": hidden})).status_code == 404
        assert (await cleared.get("/books", params={"p": hidden})).status_code == 404


# --- downloads ---------------------------------------------------------------


async def test_a_download_is_the_books_own_bytes_under_its_own_name(guest):
    r = await guest.get("/books/get/Fiction/Aldiss/White-Mars.epub")
    assert r.status_code == 200
    assert r.content == b"epub payload" * 40
    assert r.headers["content-type"] == "application/epub+zip"
    assert r.headers["content-disposition"] == (
        "attachment; filename=\"White-Mars.epub\"; filename*=UTF-8''White-Mars.epub"
    )


async def test_a_download_names_its_file_the_way_koreader_reads_it(guest):
    """A catalogue added with "Use server filenames" asks with a HEAD and saves the book
    under the quoted `filename=` of the answer, byte for byte. Starlette's own header
    spells a name with a space or a Cyrillic letter as `filename*=` alone, which left
    v2025.10 saving `%D0%92%D0%BE...` and v2025.04 with no name to save under."""

    def disposition(response) -> bytes:
        # The bytes on the wire: httpx would guess at their encoding.
        (said,) = [v for k, v in response.headers.raw if k.lower() == b"content-disposition"]
        return said

    r = await guest.head("/books/get/Fiction/Толстой/Война и мир.fb2.zip")
    assert r.status_code == 200
    said = disposition(r)
    assert said.startswith(b"attachment; ")
    assert 'filename="Война и мир.fb2.zip"'.encode() in said
    # And the standard's spelling, which is the one a browser takes.
    assert (
        b"filename*=UTF-8''%D0%92%D0%BE%D0%B9%D0%BD%D0%B0%20%D0%B8%20"
        b"%D0%BC%D0%B8%D1%80.fb2.zip"
    ) in said

    r = await guest.head("/books/get/Mixed/C%2B%2B%20%26%20C%23%20100%25.pdf")
    assert b'filename="C++ & C# 100%.pdf"' in disposition(r)


def test_a_name_cannot_end_its_own_header():
    """A quote would close the value early and a newline would begin a header of the
    file's own choosing; KOReader has no way to read either escaped."""
    from libnodes.routes.guest import _disposition

    said = _disposition('a"b\\c\r\nSet-Cookie: x=1.pdf')
    assert said.startswith('attachment; filename="a_b_c__Set-Cookie: x=1.pdf"; ')
    assert "\r" not in said and "\n" not in said


async def test_a_reader_may_ask_for_part_of_a_book(guest):
    """What lets a download that a hotspot dropped pick up where it stopped."""
    r = await guest.get(
        "/books/get/Fiction/Joyce/Ulysses.pdf", headers={"Range": "bytes=11-21"}
    )
    assert r.status_code == 206
    assert r.content == (b"pdf payload" * 100)[11:22]
    assert r.headers["content-range"] == f"bytes 11-21/{len(b'pdf payload' * 100)}"


async def test_head_gives_the_length_and_no_body(guest):
    """`@router.get` registers no HEAD, and a client that asks first would be told 405."""
    r = await guest.head("/books/get/Fiction/Joyce/Ulysses.pdf")
    assert r.status_code == 200
    assert r.headers["content-length"] == str(len(b"pdf payload" * 100))
    assert r.content == b""


async def test_an_html_book_is_handed_over_and_never_rendered(guest):
    """23 real books are .htm or .html. Shown inline they would run on this origin,
    where the owner's session cookie lives."""
    r = await guest.get("/books/get/Web/Page.html")
    assert r.status_code == 200
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.headers["x-content-type-options"] == "nosniff"


async def test_a_plain_file_is_served_as_itself(cleared):
    """A tree with no vault -- a reader's own, or the portable server's -- is plain files."""
    r = await cleared.get("/books/get/Plain/note.txt")
    assert r.status_code == 200
    assert r.content == b"plain"


@pytest.mark.parametrize(
    "path",
    [
        "Fiction",  # a folder
        "Fiction/Aldiss/",
        "Science/missing.pdf",  # a link whose blob is gone
        "urantia-library/secrets.env",
        "CLAUDE.md",
        ".data/covers/x.jpg",
        "Fiction/Aldiss/No-Such.epub",
        "Fiction/Joyce/Ulysses.sdr/metadata.pdf.lua",  # a reader's own place in a book
        "Fiction/%2e%2e/urantia-library/secrets.env",
        "%2e%2e/%2e%2e/etc/hostname",
        "/etc/hostname",
        "",
    ],
)
async def test_what_is_not_a_book_in_the_index_is_not_found(cleared, path):
    """With clearance out of the question (this guest has all of it): the index is the
    whitelist, and every miss is the same plain 404, never the fleet's error fragment."""
    r = await cleared.get("/books/get/" + path)
    assert r.status_code == 404
    assert r.text == "Not found\n"


async def test_a_readers_sidecar_folder_is_offered_to_no_guest(cleared):
    """KOReader's `<book>.sdr/` holds one person's place and notes in a book, and on a
    reader's own tree it sits among the books. No clearance opens it -- this guest has
    all of it -- because it is in no index: not listed, not a folder to ask for by name,
    not found by a search, on the page or in a feed."""
    assert titles(await feed(cleared, "/opds", p="Fiction/Joyce")) == ["Ulysses"]
    assert ".sdr" not in (await cleared.get("/books", params={"p": "Fiction/Joyce"})).text
    for url in ("/opds", "/books"):
        r = await cleared.get(url, params={"p": "Fiction/Joyce/Ulysses.sdr"})
        assert r.status_code == 404, url
    assert titles(await feed(cleared, "/opds/search", q="metadata")) == []


async def test_the_vault_is_not_served_by_its_own_names(cleared, guest_library):
    blob = blob_of(guest_library, "Fiction/Aldiss/White-Mars.epub")
    assert (await cleared.get(f"/books/get/.data/{blob}")).status_code == 404


async def test_a_link_that_changed_since_the_walk_serves_nothing(guest, guest_library):
    """The index vouched for a path when it walked. A download opens what is there now,
    so the link is asked again -- and a link that now names another book would otherwise
    hand that book out under this one's clearance."""
    url = "/books/get/Fiction/Joyce/Ulysses.pdf"
    link_ = guest_library / "Fiction/Joyce/Ulysses.pdf"
    assert (await guest.get(url)).status_code == 200

    # At a book this guest is not cleared for.
    restricted = blob_of(guest_library, "Science/Chess/Tal.pdf")
    link_.unlink()
    link_.symlink_to(f"../../.data/{restricted}")
    assert (await guest.get(url)).status_code == 404

    # Out of the library.
    outside = guest_library.parent / "outside.txt"
    outside.write_text("this host's own file")
    link_.unlink()
    link_.symlink_to(outside)
    assert (await guest.get(url)).status_code == 404

    # Replaced by a directory.
    link_.unlink()
    link_.mkdir()
    assert (await guest.get(url)).status_code == 404


async def test_a_folder_that_became_a_link_leads_a_download_nowhere(cleared, guest_library):
    """`LibraryIndex.servable` asks the folders above a book as well as the book: the
    same indexed path must not reach a tree the index never held."""
    assert (await cleared.get("/books/get/Plain/note.txt")).status_code == 200
    (guest_library / "urantia-library" / "note.txt").write_text("TOKEN=nope")
    (guest_library / "Plain").rename(guest_library / "Plain.was")
    (guest_library / "Plain").symlink_to("urantia-library")
    r = await cleared.get("/books/get/Plain/note.txt")
    assert (r.status_code, r.text) == (404, "Not found\n")


async def test_a_book_whose_blob_has_gone_is_not_found(guest, guest_library):
    blob = blob_of(guest_library, "Fiction/Joyce/Ulysses.pdf")
    (guest_library / ".data" / blob).unlink()
    r = await guest.get("/books/get/Fiction/Joyce/Ulysses.pdf")
    assert r.status_code == 404


# --- clearance ---------------------------------------------------------------


async def test_a_book_above_the_ceiling_is_in_no_listing_search_or_download(guest):
    """Landau is cleared at 10, and the default ceiling is 0. One leak is enough, so
    every way to a book is asked."""
    assert titles(await feed(guest, "/opds", p="Science/Physics")) == ["Feynman"]
    assert titles(await feed(guest, "/opds/search", q="landau")) == []
    assert titles(await feed(guest, "/opds/search", q="ландау")) == []
    assert "Landau" not in (await guest.get("/books", params={"p": "Science/Physics"})).text
    assert "Landau" not in (await guest.get("/books", params={"q": "landau"})).text
    r = await guest.get("/books/get/Science/Physics/Landau.pdf")
    assert (r.status_code, r.text) == (404, "Not found\n")
    assert (await guest.head("/books/get/Science/Physics/Landau.pdf")).status_code == 404


async def test_the_ceiling_is_the_hosts_to_raise(guest_library, serve):
    client = await serve(guest="true", password=PASSWORD, guest_clearance=10)
    assert titles(await feed(client, "/opds", p="Science/Physics")) == ["Feynman", "Landau"]
    assert (await client.get("/books/get/Science/Physics/Landau.pdf")).status_code == 200
    # Still not the one at 100.
    assert titles(await feed(client, "/opds", p="Science")) == ["Physics"]
    assert (await client.get("/books/get/Science/Chess/Tal.pdf")).status_code == 404


async def test_a_folder_a_guest_may_not_see_is_a_folder_that_is_not_there(guest):
    """Chess holds one book, cleared at 100. It is not listed, and asking for it by name
    must not say it exists either: the answer is the one a made-up name gets."""
    assert titles(await feed(guest, "/opds", p="Science")) == ["Physics"]
    for url in ("/opds", "/books"):
        hidden = await guest.get(url, params={"p": "Science/Chess"})
        absent = await guest.get(url, params={"p": "Science/No-Such"})
        assert hidden.status_code == absent.status_code == 404
        assert hidden.content == absent.content
        assert hidden.headers["content-type"] == absent.headers["content-type"]


async def test_a_book_the_catalogue_does_not_know_is_not_cleared(guest, cleared):
    """Fail closed: `Unlisted.epub` is in the vault and in no catalogue, and `note.txt`
    is no link at all. Neither was ever classified, so neither is public."""
    assert titles(await feed(guest, "/opds", p="Fiction/Aldiss")) == ["White-Mars"]
    assert (await guest.get("/books/get/Fiction/Aldiss/Unlisted.epub")).status_code == 404
    assert (await guest.get("/books/get/Plain/note.txt")).status_code == 404
    assert (await guest.get("/opds", params={"p": "Plain"})).status_code == 404

    # The host that says so shares them.
    assert titles(await feed(cleared, "/opds", p="Fiction/Aldiss")) == [
        "Unlisted",
        "White-Mars",
    ]
    assert (await cleared.get("/books/get/Fiction/Aldiss/Unlisted.epub")).status_code == 200


async def test_a_path_that_is_not_a_folder_is_no_feed(guest):
    for p in ("Fiction/Aldiss/White-Mars.epub", "../..", "/etc", "Fiction/../.data"):
        for url in ("/opds", "/books"):
            r = await guest.get(url, params={"p": p})
            assert (r.status_code, r.text) == (404, "Not found\n"), (url, p)


# --- search ------------------------------------------------------------------


async def test_search_finds_cyrillic_whatever_its_case(guest):
    """SQLite's LIKE folds ASCII only, and half the library is in Russian."""
    by_name = await feed(guest, "/opds/search", q="ВОЙНА")
    assert "Война и мир.fb2" in titles(by_name)
    # By a title only the catalogue knows, both words, either case.
    by_title = await feed(guest, "/opds/search", q="лекции ФЕЙНМАНОВСКИЕ")
    assert titles(by_title) == ["Feynman"]
    by_author = await feed(guest, "/opds/search", q="aldiss")
    assert "White-Mars" in titles(by_author)


async def test_a_book_with_no_author_is_found_by_its_name(guest):
    """Name, title and author are searched as one string, and SQL's `||` makes a NULL
    of any string joined to one: 11,606 real files have no author."""
    assert titles(await feed(guest, "/opds/search", q="deep")) == ["Deep"]


async def test_a_percent_or_an_underscore_in_a_search_is_itself(guest):
    assert titles(await feed(guest, "/opds/search", q="100%")) == ["C++ & C# 100%"]
    assert titles(await feed(guest, "/opds/search", q="%")) == ["C++ & C# 100%"]
    assert titles(await feed(guest, "/opds/search", q="_")) == []


async def test_a_search_result_says_which_folder_it_is_in(guest):
    root = await feed(guest, "/opds/search", q="ulysses")
    assert entry(root, "Ulysses").findtext(f"{A}content").endswith("· Fiction/Joyce")
    assert link(root, "up").get("href") == "/opds"


async def test_search_results_come_a_page_at_a_time(guest, monkeypatch):
    monkeypatch.setattr("libnodes.routes.guest.PAGE", 2)
    seen: list[str] = []
    url, pages = "/opds/search?q=i", 0
    while url:
        r = await guest.get(url)
        root = ET.fromstring(r.content)
        got = titles(root)
        assert 0 < len(got) <= 2
        seen += got
        pages += 1
        nxt = root.find(f"{A}link[@rel='next']")
        url = nxt.get("href") if nxt is not None else None
        if url:
            assert url == f"/opds/search?q=i&page={pages + 1}"
    assert pages > 2
    # Ordered by path, so a page never repeats or skips what the one before it showed.
    assert len(seen) == len(set(seen))
    monkeypatch.setattr("libnodes.routes.guest.PAGE", 100)
    assert sorted(seen) == sorted(titles(await feed(guest, "/opds/search", q="i")))


async def test_a_search_for_nothing_is_an_empty_feed(guest):
    assert titles(await feed(guest, "/opds/search")) == []
    assert titles(await feed(guest, "/opds/search", q="   ")) == []
    assert titles(await feed(guest, "/opds/search", q="i", page=-3)) != []


async def test_the_search_description_is_one_koreader_can_read(guest):
    """KOReader finds the template by the bare element names `OpenSearchDescription` and
    `Url`: a document that writes them with a namespace prefix has no search."""
    root = await feed(guest, "/opds")
    search = link(root, "search")
    assert search.get("type") == opds.OSD_TYPE

    r = await guest.get(search.get("href"))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith(opds.OSD_TYPE)
    assert b"<OpenSearchDescription " in r.content
    assert b"<Url " in r.content
    url = ET.fromstring(r.content).find(f"{OS}Url")
    assert url.get("template") == "http://test/opds/search?q={searchTerms}"
    assert url.get("type") == opds.CATALOG_TYPE


# --- how a reader asks ---------------------------------------------------------


async def test_a_reader_that_asks_before_it_fetches_is_answered(guest):
    """KOReader as released sends HEAD before every GET -- a folder, a search, the
    search description -- and `@router.get` answers that with 405. The HEAD says what the
    GET would, length included, and sends nothing after it."""
    for url in ("/opds", "/opds?p=Mixed", "/opds/search?q=mars", "/opds/osd"):
        got = await guest.get(url)
        asked = await guest.head(url)
        assert asked.status_code == 200, url
        assert asked.content == b""
        assert int(asked.headers["content-length"]) == len(got.content) > 0
        for header in ("content-type", "last-modified"):
            assert asked.headers[header] == got.headers[header], (url, header)
    # And no more than a GET would: a folder this guest may not see is still not there.
    assert (await guest.head("/opds", params={"p": "Science/Chess"})).status_code == 404


async def test_a_feed_is_as_new_as_the_index_or_this_start(guest, monkeypatch):
    """A reader shows the copy it kept for as long as `Last-Modified` stands, so the date
    has to move whenever the answer could: at a rebuild of the index, and at a restart,
    which is the only time a guest's clearance changes."""
    import time
    from email.utils import parsedate_to_datetime

    async def stamp(url: str = "/opds") -> float:
        return parsedate_to_datetime((await guest.get(url)).headers["last-modified"]).timestamp()

    first = await stamp()
    assert await stamp("/opds?p=Mixed") == await stamp("/opds/search?q=mars") == first

    now = time.time()
    with monkeypatch.context() as later:
        later.setattr(time, "time", lambda: now + 3600)
        guest.app.state.lib.index.reindex()
    rebuilt = await stamp()
    assert rebuilt >= first + 3500

    monkeypatch.setattr("libnodes.routes.guest._BORN", now + 7200)
    assert await stamp() >= rebuilt + 3500


async def test_a_reader_holding_the_current_feed_is_told_so(guest):
    """KOReader's development branch asks with `If-Modified-Since`, and 304 is what
    lets it keep its copy."""
    stamp = (await guest.get("/opds")).headers["last-modified"]
    r = await guest.get("/opds", headers={"If-Modified-Since": stamp})
    assert (r.status_code, r.content) == (304, b"")
    assert r.headers["last-modified"] == stamp

    for stale in ("Mon, 01 Jan 2001 00:00:00 GMT", "yesterday", ""):
        r = await guest.get("/opds", headers={"If-Modified-Since": stale})
        assert r.status_code == 200, stale
    # Holding a date proves nothing about a folder this guest may not open.
    r = await guest.get(
        "/opds", params={"p": "Science/Chess"}, headers={"If-Modified-Since": stamp}
    )
    assert r.status_code == 404


# --- the page ----------------------------------------------------------------


async def test_the_guest_page_shows_books_and_nothing_of_the_fleet(guest):
    r = await guest.get("/books")
    assert r.status_code == 200
    for name in ("Fiction/", "Mixed/", "Science/", "Web/"):
        assert f">{name}</a>" in r.text
    # No device, no rail and no link into the fleet, its login included: a visitor read
    # "Sign in" as something asked of them (2026-12-03).
    for fleet in (
        "Test Kobo", "Test Phone", "kobo", "/devices", "/library", "/jobs", "<aside", "rail-nav",
        "/login", "Sign in",
    ):
        assert fleet not in r.text
    # And not this host's path to its library.
    assert str(guest.app.state.lib.index.root) not in r.text


async def test_a_page_with_no_toggle_comes_up_light(guest):
    """A guest page has no theme toggle and a friend's browser has no cookie, so the
    default is all a visitor ever sees; the login card is one tap from it and must not
    come up in the other. A browser that chose dark on the fleet pages keeps it."""
    for path in ("/books", "/login"):
        fresh = await guest.get(path)
        assert '<html lang="en" data-theme="light">' in fresh.text, path
        chosen = await guest.get(path, headers={"Cookie": "libnodes_theme=dark"})
        assert '<html lang="en">' in chosen.text, path


async def test_the_guest_page_needs_no_script(guest):
    """It is for whatever browser a friend's device has; and a page with no script has
    nothing to drive the fleet with."""
    for params in ({}, {"p": "Mixed"}, {"q": "mars"}):
        text = (await guest.get("/books", params=params)).text
        assert "<script" not in text
        assert "hx-" not in text


async def test_the_guest_page_is_plain_links_from_folder_to_book(guest):
    text = (await guest.get("/books", params={"p": "Mixed"})).text
    assert '<a class="guest-name is-dir" href="/books?p=Mixed%2FInner">Inner/</a>' in text
    assert '<a class="guest-name" href="/books/get/Mixed/Top.pdf">Top.pdf</a>' in text
    assert "PDF · 210 B · Microsoft Word - top.doc" in text
    russian = (await guest.get("/books", params={"p": "Fiction/Толстой"})).text
    assert "FB2.ZIP · 350 B · Война и мир — Лев Толстой" in russian
    # Escaped as text, quoted as an address.
    assert "C++ &amp; C# 100%.pdf</a>" in text
    assert 'href="/books/get/Mixed/C%2B%2B%20%26%20C%23%20100%25.pdf"' in text
    # The way back up.
    assert '<a href="/books">Library</a>' in text

    deeper = (await guest.get("/books", params={"p": "Mixed/Inner"})).text
    assert '<a href="/books?p=Mixed">Mixed</a>' in deeper
    assert "<b>Inner</b>" in deeper


async def test_a_search_on_the_page_looks_everywhere_and_says_where(guest):
    text = (await guest.get("/books", params={"p": "Mixed", "q": "ULYSSES"})).text
    assert ">Ulysses.pdf</a>" in text
    assert 'href="/books?p=Fiction%2FJoyce">in Fiction/Joyce</a>' in text
    assert '<a href="/books?p=Mixed">back to Mixed</a>' in text
    # The next search starts from the same folder.
    assert '<input type="hidden" name="p" value="Mixed">' in text

    nothing = (await guest.get("/books", params={"q": "zzzz"})).text
    assert "Nothing matches." in nothing


async def test_the_page_offers_more_results_only_while_there_are_more(guest, monkeypatch):
    monkeypatch.setattr("libnodes.routes.guest.PAGE", 2)
    first = (await guest.get("/books", params={"q": "i"})).text
    assert 'href="/books?q=i&amp;page=2">More results</a>' in first
    assert "More results" not in (await guest.get("/books", params={"q": "ulysses"})).text
    assert "More results" not in (await guest.get("/books")).text


async def test_what_a_guest_typed_comes_back_as_text(guest):
    r = await guest.get("/books", params={"q": '"><script>alert(1)</script>'})
    assert r.status_code == 200
    assert "<script>" not in r.text
    assert "&lt;script&gt;" in r.text


async def test_the_page_spells_out_the_address_for_a_reader(guest):
    assert '<span class="guest-url">http://test/opds</span>' in (await guest.get("/books")).text


@pytest.mark.parametrize(
    ("reached", "told"),
    [
        ("http://192.168.1.33:8090", "http://192.168.1.33:8090/opds"),
        ("http://192.168.1.33", "http://192.168.1.33/opds"),
        ("http://[fd00::33]:8090", "http://[fd00::33]:8090/opds"),
    ],
)
async def test_a_reader_is_told_the_address_and_not_the_name_the_browser_used(
    guest, reached, told
):
    """`pi` resolved on the workstation that browsed to it; a Kobo on the same Wi-Fi
    need not know the name. The socket's own address it can always reach."""
    page = (await guest.get(f"{reached}/books", headers={"host": "pi:8090"})).text
    assert f'<span class="guest-url">{told}</span>' in page


@pytest.mark.parametrize("reached", ["http://127.0.0.1:8090", "http://[fe80::1]:8090"])
async def test_an_address_no_reader_could_use_leaves_the_name(guest, reached):
    """Loopback is a proxy on this host or a curl on it; link-local needs a zone."""
    page = (await guest.get(f"{reached}/books", headers={"host": "pi:8090"})).text
    assert '<span class="guest-url">http://pi:8090/opds</span>' in page


async def test_a_reader_is_told_to_give_a_user_name_only_where_a_password_is_asked(
    guest_library, serve
):
    unlocked = await serve(guest="true", password=PASSWORD)
    assert "user name" not in (await unlocked.get("/books")).text
    locked = await serve(guest="true", password=PASSWORD, guest_password="readers")
    page = (await locked.get("/books", auth=("", "readers"))).text
    assert "/opds</span>, with any user name and this catalogue’s password, and" in " ".join(
        page.split()
    )


# --- only reading ------------------------------------------------------------


async def test_every_route_a_guest_can_reach_only_reads(guest):
    """The middleware opens the guest paths to GET and HEAD alone; this is the other
    half, that nothing registered there does anything else."""
    from libnodes.routes.guest import router

    assert {r.path for r in router.routes} == {
        "/books",
        "/books/get/{path:path}",
        "/opds",
        "/opds/search",
        "/opds/osd",
    }
    for route in router.routes:
        assert is_guest(route.path)
        assert route.methods <= {"GET", "HEAD"}, route.path

    # And of the whole app, whichever module a route came from: signed in, so that it is
    # the router answering and not the lock.
    r = await guest.post("/login", data={"password": PASSWORD})
    assert r.status_code == 303
    for path in ("/books", "/books/get/Fiction/Joyce/Ulysses.pdf", "/opds", "/opds/search"):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            assert (await guest.request(method, path)).status_code == 405, (method, path)


async def test_browsing_writes_nothing(guest):
    """No manifest row, no job: a download credits nobody, because nobody is known."""
    lib = guest.app.state.lib
    await guest.get("/books")
    await guest.get("/opds/search", params={"q": "mars"})
    r = await guest.get("/books/get/Fiction/Aldiss/White-Mars.epub")
    assert r.status_code == 200
    assert lib.store.recent() == []
    for device in ("kobo", "phone"):
        assert lib.manifests.paths_for(device) == set()
