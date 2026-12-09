"""The adapter: opening, metadata, serving, text, footnotes — never raising."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures import (  # noqa: E402
    write_epub,
    RECIPROCAL_CHAPTER,
    write_reciprocal_note_epub,
    write_multiblock_note_epub,
    write_photoinsert_epub,
    write_sectioned_epub,
    write_volume_epub,
)

from booksource import Book  # noqa: E402


@pytest.fixture(scope="module")
def book_path(tmp_path_factory):
    return write_epub(tmp_path_factory.mktemp("book") / "fixture.epub")


@pytest.fixture()
def book(book_path):
    opened = Book.open(book_path)
    yield opened
    opened.close()


# -- opening and metadata -------------------------------------------------

def test_open_exposes_metadata(book):
    assert book.title == "Fixture Book"
    assert book.author == "Jane Doe"
    assert book.language == "en"
    assert book.identifier == "urn:uuid:fixture-0001"
    assert book.publisher == "Fixture Press"
    assert book.date == "2020-01-02"
    assert book.unsupported is None


def test_spine_is_the_reading_order(book):
    assert book.spine == ("OEBPS/ch1.xhtml", "OEBPS/ch2.xhtml")
    assert book.chapter_count == 2


def test_toc_json_is_the_books_contents(book):
    tree = book.toc_json()
    assert [(n["label"], n["href"]) for n in tree] == [
        ("Chapter One", "OEBPS/ch1.xhtml"),
        ("Chapter Two", "OEBPS/ch2.xhtml"),
    ]
    assert all(n["children"] == [] for n in tree)


def test_toc_keeps_a_sections_fragment_beside_its_chapter(tmp_path):
    """A section named inside a chapter shares that chapter's href: epubx strips
    the fragment from `href` and hands it over as `anchor`. The reader tells the
    entries apart by that fragment, so the split must survive into toc_json."""
    opened = Book.open(write_sectioned_epub(tmp_path / "sectioned.epub"))
    try:
        tree = opened.toc_json()
    finally:
        opened.close()

    chapter = tree[0]
    assert chapter["label"] == "Sectioned Book"
    assert chapter["href"] == "OEBPS/ch1.xhtml"
    assert chapter["anchor"] is None  # the chapter's own entry names no section
    assert [(n["href"], n["anchor"]) for n in chapter["children"]] == [
        ("OEBPS/ch1.xhtml", "sec-a"),
        ("OEBPS/ch1.xhtml", "sec-b"),
    ]

def test_toc_json_fills_chapters_a_volume_only_nav_leaves_out(tmp_path):
    """A nav that names only volumes still reaches the chapters inside them:
    toc_json asks epubx for the derived outline, not the declared nav alone."""
    opened = Book.open(write_volume_epub(tmp_path / "volumes.epub"))
    try:
        tree = opened.toc_json()
    finally:
        opened.close()

    assert [n["label"] for n in tree] == ["Volume One", "Volume Two"]
    assert [(c["label"], c["href"], c["anchor"]) for c in tree[0]["children"]] == [
        ("Chapter 1", "OEBPS/vol1.xhtml", "c1"),
        ("Chapter 2", "OEBPS/vol1.xhtml", "c2"),
    ]



def test_toc_lists_spine_pages_the_contents_never_names(tmp_path):
    """A spine document no declared entry names is listed when — and only
    when — it is a plate page: one that opens with its picture, caption
    following. 自由的窄廊's text points at its photo inserts (書中相片集插頁
    所示) while its nav and its NCX name none of its fifteen plates, so they
    could only be paged to, one document at a time.

    The label is the caption under the plate's first picture, not the page's
    leading book-title prose, which would name every plate identically; a
    caption longer than a label is cut to fit the drawer. The shapes that must
    not enter are pinned beside the plates: a divider with no picture, a title
    page whose picture is its last word, a page captioned by a style block,
    and a split fragment that opens with its words and buries its illustration
    mid-page — every shape a looser rule admitted (PITFALLS 8)."""
    opened = Book.open(write_photoinsert_epub(tmp_path / "photos.epub"))
    try:
        tree = opened.toc_json()
    finally:
        opened.close()

    assert [n["label"] for n in tree] == [
        "第一章",
        "在咖啡園裡工作的瓜地馬拉婦女與小孩。",
        "相片說明二" + "測" * 43 + "…",
        "第二章",
    ]
    assert [n["href"] for n in tree] == [
        "OEBPS/ch1.xhtml",
        "OEBPS/plates.xhtml",
        "OEBPS/plates2.xhtml",
        "OEBPS/ch2.xhtml",
    ]
    plate = tree[1]
    assert plate["anchor"] is None
    assert plate["children"] == []



def test_cover_path_points_into_the_book_itself(book):
    assert book.cover_path == "OEBPS/img/cover.jpg"


# -- the book's own files -------------------------------------------------

def test_resource_serves_the_books_own_bytes(book):
    found = book.resource("OEBPS/style.css")
    assert found is not None
    assert found.media_type == "text/css"
    assert b"margin" in found.read()


def test_resource_accepts_the_url_the_browser_asked_for(book):
    """A leading slash and percent-encoding are normalised, not 404s."""
    found = book.resource("/OEBPS/img/plate%20one.png")
    assert found is not None
    assert found.media_type == "image/png"
    assert found.path == "OEBPS/img/plate one.png"
    assert found.read().startswith(b"\x89PNG")


def test_path_traversal_cannot_escape_the_book(book):
    assert book.resource("../../etc/passwd") is None
    assert book.resource("/../../etc/passwd") is None
    assert book.resource("OEBPS/../../etc/passwd") is None


def test_missing_member_is_none(book):
    assert book.resource("OEBPS/no-such-file.css") is None


# -- text and footnote edges ----------------------------------------------

def test_chapter_text_is_the_extracted_plain_text(book):
    text = book.chapter_text(0)
    assert "The first paragraph" in text
    assert "A plate" in text  # the image's alt text travels with it


def test_footnote_edges_cover_the_three_shapes(book):
    edges = book.footnotes(0)
    assert [e["href"] for e in edges] == [
        "#local-note", "ch2.xhtml#endnote-1", "ch2.xhtml#no-such-note",
    ]
    assert [e["text"] for e in edges] == ["1", "2", "3"]


def test_reciprocal_superscript_marker_opens_note_not_body(tmp_path):
    opened = Book.open(write_reciprocal_note_epub(tmp_path / "notes.epub"))
    try:
        edges = opened.footnotes(0)
        assert len(edges) == 1
        edge = edges[0]
        assert edge["href"] == "ch1.xhtml#note1n"
        assert edge["text"] == "[1]"
        assert edge["resolved"] is True
        assert edge["target_chapter"] == 0
        assert edge["target_href"] == "OEBPS/ch1.xhtml"
        assert edge["target_anchor"] == "note1n"
        assert edge["target_text"] == "[1] A comparative study of Britain and Ireland."
        assert opened.resource("OEBPS/ch1.xhtml").read().decode() == RECIPROCAL_CHAPTER
    finally:
        opened.close()


@pytest.mark.parametrize("chapter", [
    RECIPROCAL_CHAPTER.replace("<sup>", "<span>").replace("</sup>", "</span>"),
    RECIPROCAL_CHAPTER.replace('href="ch1.xhtml#note1n"', 'href="ch2.xhtml#note1n"'),
    RECIPROCAL_CHAPTER.replace('id="note1n">[1]</a>', 'id="note1n">[2]</a>'),
    RECIPROCAL_CHAPTER.replace('id="note1n">[1]</a>', 'id="different">[1]</a>'),
])
def test_reciprocal_repair_requires_local_matching_superscript_pair(tmp_path, chapter):
    opened = Book.open(write_reciprocal_note_epub(tmp_path / "notes.epub", chapter))
    try:
        assert "ch1.xhtml#note1n" not in [edge["href"] for edge in opened.footnotes(0)]
    finally:
        opened.close()


def test_in_chapter_edge_resolves_locally(book):
    edge = book.footnotes(0)[0]
    assert edge["resolved"] is True
    assert edge["block_id"].startswith("c0000/b")
    assert edge["target_chapter"] == 0
    assert edge["target_href"] == "OEBPS/ch1.xhtml"
    assert edge["target_anchor"] == "local-note"
    assert edge["target_text"] == "The local note."


def test_cross_chapter_edge_resolves_through_the_spine(book):
    edge = book.footnotes(0)[1]
    assert edge["resolved"] is True
    assert edge["target_chapter"] == 1
    assert edge["target_href"] == "OEBPS/ch2.xhtml"
    assert edge["target_anchor"] == "endnote-1"
    assert edge["target_text"] == "The endnote text."


def test_unresolvable_edge_is_named_not_broken(book):
    edge = book.footnotes(0)[2]
    assert edge["resolved"] is False
    assert edge["target_chapter"] is None
    assert edge["target_href"] is None
    assert edge["target_anchor"] is None
    assert edge["target_text"] is None


def test_a_note_that_spans_several_paragraphs_is_gathered_whole(tmp_path):
    """epubx resolves a note to the paragraph its anchor owns, but a note can
    run on for paragraphs that carry no id of their own. The adapter gathers
    them up to the next note, so the reader shows the whole note."""
    opened = Book.open(write_multiblock_note_epub(tmp_path / "notes.epub"))
    try:
        edges = opened.footnotes(0)
    finally:
        opened.close()

    assert [e["text"] for e in edges] == ["1", "2"]
    assert edges[0]["target_text"] == (
        "The first note opens here, and\n\n"
        "it continues into a second paragraph with no id of its own."
    )
    # The next note is the bound: the gathering stops before it.
    assert edges[1]["target_text"] == "The second note stands alone."


# -- named failures -------------------------------------------------------

def test_a_file_that_is_not_an_epub_is_named_not_raised(tmp_path):
    bad = tmp_path / "bad.epub"
    bad.write_bytes(b"this is not a zip archive")
    book = Book.open(bad)
    try:
        assert book.unsupported, "the failure is named"
        assert book.title is None
        assert book.spine == ()
        assert book.chapter_count == 0
        assert book.toc_json() == []
        assert book.resource("anything") is None
        assert book.chapter_text(0) == ""
        assert book.footnotes(0) == []
    finally:
        book.close()


def test_a_missing_file_is_named_not_raised(tmp_path):
    book = Book.open(tmp_path / "absent.epub")
    try:
        assert book.unsupported
    finally:
        book.close()


def test_close_releases_the_book(book):
    assert book.chapter_text(0)  # open and parsed
    book.close()
    assert book.chapter_text(0) == ""  # a closed book yields nothing, not errors