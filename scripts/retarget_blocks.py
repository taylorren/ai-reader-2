"""Retarget stored block ids to epubx 0.2.4's block numbering.

A block id is positional — `c{chapter}/b{ordinal}` — and the ordinal counts
every block a parse emitted. epubx 0.2.3 emitted the document's
`<head><title>` as a paragraph, so the body's first paragraph was `b0003`
where 0.2.4 calls it `b0002`: every id in the chapter moved down by one when
0.2.4 stopped reporting `<title>` as prose ("leave `<head><title>` out of body
prose", release note) — verified chapter by chapter against both parsers on
the books in this library: `blocks(0.2.4) == blocks(0.2.3)[1:]` for all of
them, the dropped block being the title.

Highlights and reading positions written by the old parser keep the old ids.
A highlight whose block id names the *previous* paragraph cannot be painted —
the reader locates a block by matching its text in the served document, so the
wrong block means the selected text is never found — and it is reported as
unlocated while the mark is lost. A reading position lands one paragraph high
(the percent fallback still works, so it is only a small error).

This script repairs both:

  * a highlight is re-anchored by its own `selected_text`, which is the real
    evidence, and the stored ordinal only breaks ties;
  * a reading position has no text to match, so it is shifted by the chapter's
    measured delta — the title block that 0.2.3 emitted and 0.2.4 does not.

    python3 scripts/retarget_blocks.py            # report; write nothing
    python3 scripts/retarget_blocks.py --apply    # back up the DB, then rewrite

Run it once, against a library that was last read under 0.2.3. It records the
numbering it produced in SQLite's `user_version` (0 = legacy numbering,
1 = 0.2.4 numbering) and refuses to run twice: a second pass would shift the
positions it just corrected. Restoring an old database backup restores
`user_version = 0` with it, so the run is repeatable over a restore.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from booksource import Book  # noqa: E402

# `c0007/b0012` — the chapter index and the parse's ordinal, both zero-padded.
BLOCK_ID = re.compile(r"^c(\d+)/b(\d+)$")

LEGACY = 0   # what 0.2.3 wrote: a `<title>` block ahead of the prose
CURRENT = 1  # 0.2.4: `<head>` is not prose, so ordinals start at the body

class _TitleParser(HTMLParser):
    """The text of a document's first `<title>`, unescaped and uncollapsed."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text = ""
        self._inside = False
        self._done = False

    def handle_starttag(self, tag, attrs):
        if tag == "title" and not self._done:
            self._inside = True

    def handle_endtag(self, tag):
        if tag == "title" and self._inside:
            self._inside = self._done = True

    def handle_data(self, data):
        if self._inside:
            self.text += data


def _collapse(text: str | None) -> str:
    return " ".join((text or "").split())


def _squeeze(text: str | None) -> str:
    """Whitespace-free form, so a selection matches across a line break.

    The comparison is between a stored selection (the served document's own
    characters) and an extracted block's text (the parser's collapsed copy).
    In a CJK book the two differ only in where the newlines fell; dropping all
    whitespace is safe for both scripts and is what `findBlockForText` does on
    the client side.
    """
    return "".join((text or "").split())


def head_title(raw: bytes) -> str | None:
    parser = _TitleParser()
    try:
        parser.feed(raw.decode("utf-8", "replace"))
    except Exception:  # a document the stdlib parser rejects: no evidence
        return None
    return _collapse(parser.text) or None


def ordinal(block_id: str | None) -> int | None:
    match = BLOCK_ID.match(block_id or "")
    return int(match.group(2)) if match else None


def renumbered(block_id: str | None, delta: int) -> str | None:
    """`block_id` moved by `delta` ordinals; None when that leaves the chapter."""
    match = BLOCK_ID.match(block_id or "")
    if not match or delta == 0:
        return block_id
    shifted = int(match.group(2)) + delta
    if shifted < 1:
        return None
    return f"c{match.group(1)}/b{shifted:04d}"


class Chapter:
    """One chapter's parse under the running epubx, plus its legacy delta."""

    def __init__(self, book: Book, index: int):
        self.index = index
        self.href = book.spine[index] if index < book.chapter_count else None
        self.blocks = book.blocks(index) if self.href else []
        # The delta is measured, not assumed: 0.2.3 reported `<head><title>` as
        # a block, so a chapter whose document has a title lost exactly one
        # block at its head. A document without one kept its numbering.
        title = None
        if self.href:
            resource = book.resource(self.href)
            if resource is not None:
                title = head_title(resource.read())
        self.delta = -1 if title else 0  # added to a legacy ordinal

    def block(self, block_id: str | None) -> dict | None:
        for block in self.blocks:
            if block["id"] == block_id:
                return block
        return None

    def locate(self, selected: str, near: int | None) -> tuple[str | None, str]:
        """The block id whose text holds `selected`, and how sure we are.

        Returns `(id, why)`. `why` is for the report: `exact` when the only
        block holding the text is the shifted candidate, `moved` when the text
        sat in a different block than the stored id named (the ordinary case),
        `ambiguous` when several blocks hold it and the nearest to the old
        ordinal was taken, `missing` when no block does.
        """
        want = _squeeze(selected)
        if not want:
            return None, "empty"
        holding = [block for block in self.blocks
                   if want in _squeeze(block["text"])]
        if not holding:
            return None, "missing"
        # Where the legacy id points once the title block is accounted for:
        # a legacy ordinal plus the chapter's delta is the current ordinal.
        wanted = (near + self.delta) if near else None
        for block in holding:
            if wanted is not None and ordinal(block["id"]) == wanted:
                return block["id"], "exact"
        if len(holding) == 1:
            return holding[0]["id"], "moved"
        # Several blocks repeat the text. The stored ordinal is the tiebreak.
        best = min(holding, key=lambda block: abs(
            ordinal(block["id"]) - (wanted if wanted is not None
                                     else ordinal(block["id"]))))
        return best["id"], "ambiguous"


def plan(conn: sqlite3.Connection, books_dir: Path, report: list[str]) -> list[tuple]:
    """The UPDATEs the run would make, each `(sql, params, description)`."""
    books = {row[0]: row[1] for row in conn.execute("SELECT slug, path FROM books")}
    chapters: dict[tuple[str, int], Chapter | None] = {}
    opened: dict[str, Book] = {}
    statements: list[tuple] = []

    def chapter_of(book_id: str, index: int) -> Chapter | None:
        key = (book_id, index)
        if key in chapters:
            return chapters[key]
        chapters[key] = None
        if book_id not in books:
            report.append(f"  ! {book_id}: not in the library, left alone")
            return None
        if book_id not in opened:
            path = books_dir / books[book_id]
            opened[book_id] = Book.open(path)
        book = opened[book_id]
        if not book.opened or index >= book.chapter_count:
            report.append(f"  ! {book_id}: cannot open chapter {index}, left alone")
            return None
        chapters[key] = Chapter(book, index)
        return chapters[key]

    rows = conn.execute("""
        SELECT id, book_id, chapter_index, chapter_path, block_id, selected_text
        FROM highlights ORDER BY book_id, chapter_index, id
    """).fetchall()
    for row in rows:
        chapter = chapter_of(row["book_id"], row["chapter_index"])
        if chapter is None:
            continue
        current = row["block_id"]
        if not current:
            # No anchor at all: the reader already falls back to matching the
            # text, and inventing one here would be a new claim, not a repair.
            continue
        if chapter.block(current) is not None:
            block = chapter.block(current)
            if _squeeze(row["selected_text"]) in _squeeze(block["text"]):
                continue  # already names the block that holds the text
        new_id, why = chapter.locate(row["selected_text"], ordinal(current))
        if new_id is None:
            report.append(f"  ? highlight {row['id']} in {row['book_id']} "
                          f"ch{row['chapter_index']}: text not found; left at "
                          f"{current}")
            continue
        if new_id == current:
            continue
        report.append(f"  → highlight {row['id']} in {row['book_id']} "
                      f"ch{row['chapter_index']}: {current} {new_id} ({why})")
        statements.append((
            "UPDATE highlights SET block_id = ?, chapter_path = ? WHERE id = ?",
            (new_id, chapter.href, row["id"]),
            f"highlight {row['id']}",
        ))

    for row in conn.execute("""
        SELECT book_id, chapter_index, chapter_path, block_id
        FROM reading_progress WHERE block_id IS NOT NULL AND block_id != ''
    """).fetchall():
        chapter = chapter_of(row["book_id"], row["chapter_index"])
        if chapter is None:
            continue
        old = row["block_id"]
        near = ordinal(old)
        new_id = renumbered(old, chapter.delta)
        if new_id is not None and chapter.block(new_id) is None:
            report.append(f"  ? position in {row['book_id']} "
                          f"ch{row['chapter_index']}: {old} has no block "
                          f"at that ordinal under {chapter.delta:+d}; cleared")
            new_id = None
        if new_id == old and row["chapter_path"] == (chapter.href or row["chapter_path"]):
            continue
        report.append(f"  → position in {row['book_id']} "
                      f"ch{row['chapter_index']}: {old or 'None'} → {new_id} "
                      f"({chapter.delta:+d}, title block)")
        statements.append((
            "UPDATE reading_progress SET block_id = ?, chapter_path = ? "
            "WHERE book_id = ?",
            (new_id, chapter.href, row["book_id"]),
            f"position in {row['book_id']}",
        ))

    for book in opened.values():
        book.close()
    return statements


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=str(BASE_DIR / "reader_data.db"),
                        help="the database to rewrite (default: %(default)s)")
    parser.add_argument("--books", default=str(BASE_DIR / "books"),
                        help="the library directory (default: %(default)s)")
    parser.add_argument("--backups", default=str(BASE_DIR / "backups"),
                        help="where the pre-run copy is written "
                             "(default: %(default)s)")
    parser.add_argument("--apply", action="store_true",
                        help="write the changes; without it nothing is written")
    args = parser.parse_args(argv)

    db_path, books_dir = Path(args.db), Path(args.books)
    if not db_path.exists():
        print(f"no database at {db_path}", file=sys.stderr)
        return 2

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version >= CURRENT:
            print(f"{db_path} is already retargeted (user_version={version}); "
                  "nothing to do.")
            return 0

        report: list[str] = []
        statements = plan(conn, books_dir, report)
        print("\n".join(report) if report else "no block ids to retarget")
        print(f"\n{len(statements)} row(s) to rewrite")

        if not args.apply:
            print("dry run: rerun with --apply to write")
            return 0
        if not statements:
            conn.execute(f"PRAGMA user_version = {CURRENT}")
            conn.commit()
            return 0

        backups = Path(args.backups)
        backups.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = backups / f"{db_path.name}.{stamp}.bak"
        target = sqlite3.connect(backup)
        with target:
            conn.backup(target)   # WAL-safe copy, unlike a file copy
        target.close()
        print(f"backed up to {backup}")

        with conn:
            for sql, params, _ in statements:
                conn.execute(sql, params)
            conn.execute(f"PRAGMA user_version = {CURRENT}")
        print(f"rewrote {len(statements)} row(s); user_version={CURRENT}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
