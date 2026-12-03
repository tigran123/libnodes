"""OPDS 1.2 for the guest catalogue: index entries in, Atom out.

An OPDS catalogue is Atom feeds that link to each other: an entry is either a folder (a
link to another feed) or a book (a link to the file), and one feed may hold both, which
is how 285 of this library's folders are laid out. What an entry says was decided against
the client most of the fleet runs, KOReader's `plugins/opds.koplugin/opdsbrowser.lua`, in
six releases from v2024.11 to v2026.07.1 and on its development branch (read
2026-12-03). They agree on everything cited below unless a version is named; the
functions named are in that file.

Pure functions: nothing here opens the index or a file.
"""

from __future__ import annotations

import os
import re
import time
from typing import Sequence
from urllib.parse import quote
from xml.etree import ElementTree as ET

from .library import Entry
from .templating import hsize

ATOM = "http://www.w3.org/2005/Atom"
OPENSEARCH = "http://a9.com/-/spec/opensearch/1.1/"

#: One type for every feed: each may hold folders and books alike.
CATALOG_TYPE = "application/atom+xml;profile=opds-catalog;kind=acquisition"
FEED_MEDIA_TYPE = CATALOG_TYPE + ";charset=utf-8"
OSD_TYPE = "application/opensearchdescription+xml"
ACQUISITION = "http://opds-spec.org/acquisition"

ROOT_HREF = "/opds"
SEARCH_HREF = "/opds/search"
OSD_HREF = "/opds/osd"
BOOKS_HREF = "/books/get/"

#: By extension. A reader chooses how to open a book from this, a browser what to offer.
_MIME = {
    "epub": "application/epub+zip",
    "pdf": "application/pdf",
    "djvu": "image/vnd.djvu",
    "djv": "image/vnd.djvu",
    "mobi": "application/x-mobipocket-ebook",
    "prc": "application/x-mobipocket-ebook",
    "azw": "application/vnd.amazon.ebook",
    "azw3": "application/vnd.amazon.mobi8-ebook",
    "fb2": "application/x-fictionbook+xml",
    "cbz": "application/vnd.comicbook+zip",
    "cbr": "application/vnd.comicbook-rar",
    "zip": "application/zip",
    "txt": "text/plain",
    "rtf": "application/rtf",
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "chm": "application/vnd.ms-htmlhelp",
    "htm": "text/html",
    "html": "text/html",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "mp3": "audio/mpeg",
    "flac": "audio/flac",
    "mp4": "video/mp4",
}
_FB2_ZIP = "application/x-zip-compressed-fb2"

# What XML 1.0 allows in text. ElementTree writes anything else raw, and then no parser,
# its own included, will read the feed: one book whose catalogue title holds an ESC
# (pi5, 2026-12-03) took its folder's whole feed with it.
_NOT_XML = re.compile(
    "[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]"
)


def _document(tag: str, namespace: str) -> ET.Element:
    """A root whose namespace is the document's default, so that no element carries a
    prefix: KOReader finds the search template by the bare names `OpenSearchDescription`
    and `Url` (`OPDSBrowser:getSearchTemplate`), which a prefixed document does not have.

    Hence plain tags under an `xmlns` attribute written by hand. ElementTree's own
    `{namespace}tag` names come out prefixed, and its `default_namespace=` refuses a
    document with any unqualified attribute -- which is every `rel` and `href` here."""
    return ET.Element(tag, {"xmlns": namespace})


def _serialise(root: ET.Element) -> bytes:
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def clean(text: str | None) -> str:
    return _NOT_XML.sub("", text or "")


def mime_type(name: str) -> str:
    """From the whole name, not the index's `fmt`: 4,197 of the library's files are
    `.fb2.zip`, whose `fmt` is plain `zip`."""
    lowered = name.lower()
    if lowered.endswith(".fb2.zip"):
        return _FB2_ZIP
    return _MIME.get(os.path.splitext(lowered)[1].lstrip("."), "application/octet-stream")


def kind(entry: Entry) -> str:
    """The format as a person would say it: `FB2.ZIP`, where the index's `fmt` -- the last
    suffix -- says `zip` of a book and of an archive of scans alike."""
    if entry.name.lower().endswith(".fb2.zip"):
        return "FB2.ZIP"
    return (entry.fmt or "file").upper()


def stem(name: str) -> str:
    """The name without its last suffix: what a book's <title> is (see `_book`)."""
    return os.path.splitext(name)[0] or name


def book_href(path: str) -> str:
    """Ends in the file's own name: KOReader takes a download's type from the suffix of
    the href before it looks at the link's MIME type (`OPDSBrowser.getFiletype`)."""
    return BOOKS_HREF + quote(path)


def folder_href(path: str) -> str:
    return f"{ROOT_HREF}?p={quote(path, safe='')}" if path else ROOT_HREF


def search_href(q: str, page: int = 1) -> str:
    href = f"{SEARCH_HREF}?q={quote(q, safe='')}"
    return href if page <= 1 else f"{href}&page={page}"


def _stamp(ts: float | None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts or 0))


def _text(parent: ET.Element, tag: str, text: str, **attrib: str) -> ET.Element:
    el = ET.SubElement(parent, tag, attrib)
    el.text = clean(text)
    return el


def _link(parent: ET.Element, rel: str, href: str, type_: str, **attrib: str) -> None:
    ET.SubElement(parent, "link", {"rel": rel, "href": href, "type": type_, **attrib})


def _folder(feed: ET.Element, entry: Entry) -> None:
    el = ET.SubElement(feed, "entry")
    _text(el, "title", entry.name)
    _text(el, "id", f"urn:libnodes:folder:{entry.path}")
    _text(el, "updated", _stamp(entry.mtime))
    _link(el, "subsection", folder_href(entry.path), CATALOG_TYPE)


def _book(feed: ET.Element, entry: Entry, where: bool) -> None:
    """One book, said so that KOReader's list shows what tells it from its neighbours.

    That list draws one line per entry: the <title>, then " - " and the author's <name>
    if there is one, and nothing else an entry holds -- not <content>, not the link's
    `length` (`genItemTableFromCatalog`). So the title is the filename without its
    suffix, and the "author" is the format and the size: `Tom-06 - PDF · 53.3 MB`. The
    format is not decoration: 445 times on pi5 a folder holds two files or more that
    differ only in their suffix (2026-12-03).

    The same two fields are the name KOReader saves under unless told otherwise,
    `author - title.ext`, with "Unknown Author" written in where a feed names none
    (`getFileName`): no entry can make that the library's own name. A catalogue added
    with "Use server filenames" ticked asks the download for it instead, and
    `routes/guest._disposition` answers.

    The catalogue's own title -- often a PDF's leftover "Microsoft Word - ..." -- and
    its author go in <content>, which a reader shows as "Book information".
    """
    el = ET.SubElement(feed, "entry")
    _text(el, "title", stem(entry.name))
    _text(ET.SubElement(el, "author"), "name", f"{kind(entry)} · {hsize(entry.size)}")
    _text(el, "id", f"urn:blake2b:{entry.blob}" if entry.blob else f"urn:libnodes:file:{entry.path}")
    _text(el, "updated", _stamp(entry.mtime))

    said = " — ".join(part for part in (entry.title, entry.author) if part)
    facts = [said] if said and said != stem(entry.name) else []
    facts.append(kind(entry))
    facts.append(hsize(entry.size))
    if where and entry.parent:
        facts.append(entry.parent)
    _text(el, "content", " · ".join(facts), type="text")

    _link(
        el, ACQUISITION, book_href(entry.path), mime_type(entry.name),
        length=str(entry.size),
    )


def feed(
    *,
    title: str,
    self_href: str,
    entries: Sequence[Entry],
    up_href: str | None = None,
    next_href: str | None = None,
    where: bool = False,
) -> bytes:
    """One feed. `where` adds each book's folder to its line, for search results, whose
    books come from anywhere."""
    root = _document("feed", ATOM)
    _text(root, "id", f"urn:libnodes:feed:{self_href}")
    _text(root, "title", title)
    _text(root, "updated", _stamp(max((e.mtime for e in entries), default=0)))
    _link(root, "self", self_href, CATALOG_TYPE)
    _link(root, "start", ROOT_HREF, CATALOG_TYPE)
    if up_href is not None:
        _link(root, "up", up_href, CATALOG_TYPE)
    if next_href is not None:
        _link(root, "next", next_href, CATALOG_TYPE)
    _link(root, "search", OSD_HREF, OSD_TYPE)
    for entry in entries:
        if entry.is_dir:
            _folder(root, entry)
        else:
            _book(root, entry, where)
    return _serialise(root)


def search_description(base_url: str) -> bytes:
    """The OpenSearch document a feed's `search` link points at. Its template is absolute,
    as the format asks; `base_url` is this server as the client reached it."""
    root = _document("OpenSearchDescription", OPENSEARCH)
    for tag, text in (("ShortName", "LibNodes"), ("Description", "Search the library")):
        ET.SubElement(root, tag).text = text
    ET.SubElement(
        root,
        "Url",
        {
            "type": CATALOG_TYPE,
            "template": f"{base_url.rstrip('/')}{SEARCH_HREF}?q={{searchTerms}}",
        },
    )
    return _serialise(root)


__all__ = [
    "CATALOG_TYPE",
    "FEED_MEDIA_TYPE",
    "OSD_TYPE",
    "book_href",
    "clean",
    "feed",
    "folder_href",
    "kind",
    "mime_type",
    "search_description",
    "search_href",
    "stem",
]
