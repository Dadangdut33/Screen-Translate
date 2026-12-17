"""Tests for Reader storage breakdown chart and collapsible missing/unlinked data manager."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
from qfluentwidgets import Theme, setTheme

from screen_translate.core.reader import (
    ReaderBook,
    ReaderStore,
    delete_unlinked_items,
    scan_reader_storage,
)
from screen_translate.ui.widgets.reader_storage import StorageUsageCard, UnlinkedDataCard


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _make_book(
    book_id: str,
    title: str,
    file_path: Path,
    *,
    cover_path: str = "",
    storage_mode: str = "copy",
) -> ReaderBook:
    return ReaderBook(
        id=book_id,
        title=title,
        author="",
        format="pdf",
        file_path=str(file_path),
        storage_mode=storage_mode,
        cover_path=cover_path,
    )


def test_scan_reader_storage_separates_linked_and_unlinked_data(tmp_path: Path) -> None:
    root = tmp_path / "reader"
    store = ReaderStore(tmp_path / "reader.db")

    # Active book with managed file, cover, and output
    active_book_file = root / "library" / "book_active" / "active.pdf"
    active_book_file.parent.mkdir(parents=True)
    active_book_file.write_bytes(b"A" * 1000)

    active_cover = root / "covers" / "book_active.png"
    active_cover.parent.mkdir(parents=True)
    active_cover.write_bytes(b"C" * 200)

    active_output = root / "outputs" / "book_active" / "active_en.pdf"
    active_output.parent.mkdir(parents=True)
    active_output.write_bytes(b"O" * 500)

    store.upsert_book(_make_book("book_active", "Active Book", active_book_file, cover_path=str(active_cover)))

    # Missing book (in DB, but file does not exist)
    missing_path = tmp_path / "gone.pdf"
    store.upsert_book(_make_book("book_missing", "Gone Book", missing_path, storage_mode="link"))

    # Dangling/unlinked data from a previously removed book
    orphan_book = root / "library" / "book_removed" / "old.epub"
    orphan_book.parent.mkdir(parents=True)
    orphan_book.write_bytes(b"X" * 2048)

    orphan_cover = root / "covers" / "book_removed.png"
    orphan_cover.write_bytes(b"Y" * 300)

    orphan_output = root / "outputs" / "book_removed" / "old_searchable.pdf"
    orphan_output.parent.mkdir(parents=True)
    orphan_output.write_bytes(b"Z" * 1500)

    # Speech cache clip
    speech_clip = root / "speech" / ("0" * 64 + ".wav")
    speech_clip.parent.mkdir(parents=True)
    speech_clip.write_bytes(b"W" * 400)

    summary = scan_reader_storage(store, root=root)
    by_key = {cat.key: cat for cat in summary.categories}

    assert by_key["books"].size_bytes == 1000
    assert by_key["books"].item_count == 1
    assert by_key["outputs"].size_bytes == 500
    assert by_key["outputs"].item_count == 1
    assert by_key["covers"].size_bytes == 200
    assert by_key["covers"].item_count == 1
    assert by_key["speech"].size_bytes == 400
    assert by_key["speech"].item_count == 1
    assert by_key["database"].size_bytes > 0
    assert by_key["unlinked"].size_bytes == 2048 + 300 + 1500
    assert by_key["unlinked"].item_count == 3

    assert summary.unlinked_count == 3
    assert summary.missing_count == 1
    assert summary.missing_books[0].book_id == "book_missing"
    assert summary.total_bytes == sum(cat.size_bytes for cat in summary.categories)


def test_delete_unlinked_items_deletes_inside_managed_and_blocks_outside(tmp_path: Path) -> None:
    root = tmp_path / "reader"
    dangling_dir = root / "library" / "removed_id"
    dangling_dir.mkdir(parents=True)
    (dangling_dir / "book.epub").write_bytes(b"1" * 1024)

    dangling_cover = root / "covers" / "removed_id.png"
    dangling_cover.parent.mkdir(parents=True)
    dangling_cover.write_bytes(b"2" * 256)

    outside_file = tmp_path / "keep_me.txt"
    outside_file.write_text("do not delete", encoding="utf-8")

    deleted, freed, errors = delete_unlinked_items(
        root,
        [dangling_dir, dangling_cover, outside_file, root / "library"],
    )

    assert deleted == 2
    assert freed == 1024 + 256
    assert not dangling_dir.exists()
    assert not dangling_cover.exists()
    assert outside_file.exists()
    assert (root / "library").exists()
    assert len(errors) == 2


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_storage_widgets_render_and_interact(qapp: QApplication, tmp_path: Path, theme: Theme) -> None:
    setTheme(theme)
    root = tmp_path / f"reader_{theme.name}"
    store = ReaderStore(tmp_path / f"reader_{theme.name}.db")

    orphan = root / "library" / "orphan_1" / "stale.pdf"
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"D" * 4096)

    store.upsert_book(_make_book("missing_1", "Missing Title", tmp_path / "nope.pdf", storage_mode="link"))

    summary = scan_reader_storage(store, root=root)

    chart_card = StorageUsageCard()
    chart_card.resize(620, 220)
    chart_card.set_summary(summary)
    chart_card.show()
    qapp.processEvents()
    assert "total" in chart_card.total_lbl.text()

    unlinked_card = UnlinkedDataCard()
    unlinked_card.resize(620, 280)
    unlinked_card.set_summary(summary)
    unlinked_card.show()
    qapp.processEvents()

    # Collapsed by default
    assert not unlinked_card.is_expanded()
    assert not unlinked_card.body_widget.isVisible()
    assert "1 unlinked item" in unlinked_card.summary_lbl.text()
    assert "1 missing book" in unlinked_card.summary_lbl.text()

    # Expand and test select-all + delete-selected signal
    unlinked_card.toggle_expanded()
    qapp.processEvents()
    assert unlinked_card.is_expanded()
    assert unlinked_card.body_widget.isVisible()

    emitted_deletes: list[list[Path]] = []
    unlinked_card.delete_paths_requested.connect(emitted_deletes.append)

    unlinked_card.select_all_chk.setChecked(True)
    qapp.processEvents()
    assert unlinked_card.delete_selected_btn.isEnabled()

    unlinked_card.delete_selected_btn.click()
    qapp.processEvents()
    assert len(emitted_deletes) == 1
    assert emitted_deletes[0] == [root / "library" / "orphan_1"]

    chart_card.close()
    unlinked_card.close()
    chart_card.deleteLater()
    unlinked_card.deleteLater()
    qapp.processEvents()
