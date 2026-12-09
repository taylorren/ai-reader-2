"""scripts/retarget_blocks.py: stored ids follow the parser's numbering.

epubx 0.2.4 stopped reporting `<head><title>` as a block, so every ordinal in
a chapter moved down by one. Ids written before that point name the wrong
block: a highlight is then looked up by a text the block does not contain, and
the reader reports it unlocated. The script repairs the stored rows; these
tests pin the two rules it relies on — the selection's text decides a
highlight, the chapter's measured delta decides a position — and the guard
that keeps it from running twice.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))


@pytest.fixture
def script():
    import retarget_blocks

    return retarget_blocks


def _connect(path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _uploaded_book(isolated) -> Path:
    """The fixture book, written into the library; returns its EPUB path."""
    from fixtures import write_epub

    folder = isolated / "books" / "Fixture Book"
    folder.mkdir(parents=True, exist_ok=True)
    path = write_epub(folder / "Fixture Book.epub")
    with sqlite3.connect(isolated / "reader_data.db") as conn:
        conn.execute("""INSERT INTO books (slug, path, title, word_count,
                        chapter_count, added_at)
                        VALUES ('Fixture Book', 'Fixture Book/Fixture Book.epub',
                                'Fixture Book', 100, 2, '2026-01-01T00:00:00')""")
    return path


def _store_legacy_rows(isolated) -> None:
    """One highlight and one position, anchored the way 0.2.3 numbered them.

    Under 0.2.4 the fixture's chapter one is b0001 (heading), b0002 (the
    paragraph with the plate), b0003 ("A note in this very chapter"). The
    legacy ids are one higher: 0.2.3 spent b0001 on the document's `<title>`.
    """
    with sqlite3.connect(isolated / "reader_data.db") as conn:
        conn.execute("""INSERT INTO highlights (book_id, chapter_index,
                        chapter_path, block_id, selected_text, created_at)
                        VALUES ('Fixture Book', 0, 'OEBPS/old-name.xhtml',
                                'c0000/b0003',
                                'The first paragraph mentions a plate',
                                '2026-01-01T00:00:00')""")
        conn.execute("""INSERT INTO reading_progress (book_id, chapter_index,
                        chapter_path, scroll_percent, block_id, last_read_at)
                        VALUES ('Fixture Book', 0, 'OEBPS/old-name.xhtml',
                                40.0, 'c0000/b0003', '2026-01-01T00:00:00')""")


def _args(isolated, apply: bool) -> list[str]:
    return ["--db", str(isolated / "reader_data.db"),
            "--books", str(isolated / "books"),
            "--backups", str(isolated / "backups")] + (["--apply"] if apply else [])


def test_a_dry_run_writes_nothing(isolated, db, script, capsys):
    _uploaded_book(isolated)
    _store_legacy_rows(isolated)

    assert script.main(_args(isolated, apply=False)) == 0

    out = capsys.readouterr().out
    assert "2 row(s) to rewrite" in out
    assert "dry run" in out
    conn = _connect(isolated / "reader_data.db")
    try:
        assert conn.execute("SELECT block_id FROM highlights").fetchone()[0] == \
            "c0000/b0003"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
    finally:
        conn.close()
    assert not (isolated / "backups").exists()


def test_apply_moves_the_highlight_to_the_block_holding_its_text(
        isolated, db, script):
    _uploaded_book(isolated)
    _store_legacy_rows(isolated)

    assert script.main(_args(isolated, apply=True)) == 0

    conn = _connect(isolated / "reader_data.db")
    try:
        highlight = conn.execute(
            "SELECT block_id, chapter_path FROM highlights").fetchone()
        assert highlight["block_id"] == "c0000/b0002"          # the paragraph
        assert highlight["chapter_path"] == "OEBPS/ch1.xhtml"  # refreshed too
        # The position has no text to match, so it follows the measured delta.
        position = conn.execute(
            "SELECT block_id, chapter_path FROM reading_progress").fetchone()
        assert position["block_id"] == "c0000/b0002"
        assert position["chapter_path"] == "OEBPS/ch1.xhtml"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        conn.close()
    # The pre-run database is kept, WAL-safe, under the backups directory.
    backups = list((isolated / "backups").iterdir())
    assert len(backups) == 1 and backups[0].name.endswith(".bak")
    before = _connect(backups[0])
    try:
        assert before.execute("SELECT block_id FROM highlights").fetchone()[0] \
            == "c0000/b0003"
    finally:
        before.close()


def test_a_second_run_refuses_to_shift_again(isolated, db, script, capsys):
    _uploaded_book(isolated)
    _store_legacy_rows(isolated)
    assert script.main(_args(isolated, apply=True)) == 0
    capsys.readouterr()

    assert script.main(_args(isolated, apply=True)) == 0
    assert "already retargeted" in capsys.readouterr().out
    conn = _connect(isolated / "reader_data.db")
    try:
        assert conn.execute("SELECT block_id FROM reading_progress"
                            ).fetchone()[0] == "c0000/b0002"
    finally:
        conn.close()


def test_a_highlight_already_on_its_block_is_left_alone(isolated, db, script,
                                                       capsys):
    _uploaded_book(isolated)
    _store_legacy_rows(isolated)
    # The ordinary case after one run: the id names the block that holds the
    # selection, so the row is not touched again — only the position moves.
    with sqlite3.connect(isolated / "reader_data.db") as conn:
        conn.execute("UPDATE highlights SET block_id = 'c0000/b0002'")

    assert script.main(_args(isolated, apply=True)) == 0

    assert "→ highlight" not in capsys.readouterr().out
    conn = _connect(isolated / "reader_data.db")
    try:
        assert conn.execute("SELECT block_id FROM highlights").fetchone()[0] == \
            "c0000/b0002"
    finally:
        conn.close()


def test_an_unknown_book_is_reported_and_left_alone(isolated, db, script,
                                                    capsys):
    _uploaded_book(isolated)
    _store_legacy_rows(isolated)
    with sqlite3.connect(isolated / "reader_data.db") as conn:
        conn.execute("DELETE FROM books")

    assert script.main(_args(isolated, apply=True)) == 0

    assert "not in the library" in capsys.readouterr().out
    conn = _connect(isolated / "reader_data.db")
    try:
        assert conn.execute("SELECT block_id FROM highlights").fetchone()[0] == \
            "c0000/b0003"
    finally:
        conn.close()
