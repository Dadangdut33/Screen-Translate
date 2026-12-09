"""Tests for revamped OCRImagesPage (cards, in-app preview, pagination) and HistoryPage pagination."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
from PyQt6.QtCore import QEvent, QPointF, Qt
from PyQt6.QtGui import QEnterEvent, QMouseEvent
from qfluentwidgets import Theme, TransparentToolButton, setTheme

from screen_translate.core import ocr_images as ocr_img_mod
from screen_translate.core.history import HistoryEntry
from screen_translate.ui.pages import history_page as history_mod
from screen_translate.ui.pages import ocr_images_page as ocr_page_mod


def test_ocr_images_page_cards_preview_and_pagination(app, monkeypatch, tmp_path):
    records: list[ocr_img_mod.OCRImageRecord] = []
    base = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
    for idx in range(20):
        img_path = tmp_path / f"img_{idx:02d}.png"
        Image.new("RGB", (180, 90), (20 + idx * 5, 80, 140)).save(img_path)
        records.append(
            ocr_img_mod.OCRImageRecord(
                id=f"id_{idx}",
                run_id=f"run_{idx // 2}",
                created_at=(base + timedelta(minutes=idx)).isoformat(),
                tag="capture_raw" if idx % 2 == 0 else "capture_preprocessed",
                path=str(img_path),
                source="capture_window",
            )
        )

    monkeypatch.setattr(ocr_page_mod, "load_ocr_image_manifest", lambda: records)
    monkeypatch.setattr(ocr_page_mod, "captured_dir", lambda: tmp_path)
    monkeypatch.setattr(ocr_page_mod, "list_captured_orphans", lambda _d: [])

    page = ocr_page_mod.OCRImagesPage()
    page.resize(900, 680)
    page.show()
    app.processEvents()

    try:
        # Switch page size to 12 -> 20 items = 2 pages (12 on page 1, 8 on page 2)
        idx_12 = page._cb_page_size.findData(12)
        assert idx_12 >= 0
        page._cb_page_size.setCurrentIndex(idx_12)
        app.processEvents()

        cards_p1 = page._content.findChildren(ocr_page_mod._ImageCard)
        assert len(cards_p1) == 12
        assert page._lbl_page_summary.text() == "Showing 1-12 of 20"
        assert page._lbl_page_num.text() == "Page 1 / 2"
        assert not page._btn_prev_page.isEnabled()
        assert page._btn_next_page.isEnabled()

        # Check subtle icon buttons + hover opacity reveal
        card = cards_p1[0]
        assert isinstance(card._btn_preview, TransparentToolButton)
        assert isinstance(card._btn_open, TransparentToolButton)
        assert isinstance(card._btn_folder, TransparentToolButton)
        assert isinstance(card._btn_delete, TransparentToolButton)
        assert card._actions_opacity.opacity() < 0.5
        card.enterEvent(QEnterEvent(QPointF(10.0, 10.0), QPointF(10.0, 10.0), QPointF(10.0, 10.0)))
        assert card._actions_opacity.opacity() == 1.0
        card.leaveEvent(QEvent(QEvent.Type.Leave))
        assert card._actions_opacity.opacity() < 0.5

        # Clicking the card opens in-app preview dialog rather than external QDesktopServices.openUrl
        open_ext_spy = Mock()
        monkeypatch.setattr(ocr_page_mod.QDesktopServices, "openUrl", open_ext_spy)
        previewed_items: list[dict] = []

        def fake_preview(self, item: dict) -> None:
            dlg = ocr_page_mod._ImagePreviewDialog(item, self.window())
            assert not dlg._raw_pixmap.isNull()
            assert not dlg.grab().isNull()
            previewed_items.append(item)
            dlg.close()
            dlg.deleteLater()

        monkeypatch.setattr(ocr_page_mod.OCRImagesPage, "_open_preview_dialog", fake_preview)
        press_ev = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(20.0, 20.0),
            QPointF(20.0, 20.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        card.mousePressEvent(press_ev)
        assert len(previewed_items) == 1
        assert open_ext_spy.call_count == 0

        # Navigate to Page 2 -> 8 remaining cards
        page._btn_next_page.click()
        app.processEvents()
        cards_p2 = page._content.findChildren(ocr_page_mod._ImageCard)
        assert len(cards_p2) == 8
        assert page._lbl_page_summary.text() == "Showing 13-20 of 20"
        assert page._lbl_page_num.text() == "Page 2 / 2"
        assert page._btn_prev_page.isEnabled()
        assert not page._btn_next_page.isEnabled()

        # Renders cleanly in both Light and Dark themes
        for theme in (Theme.LIGHT, Theme.DARK):
            setTheme(theme)
            app.processEvents()
            assert not page.grab().isNull()
    finally:
        setTheme(Theme.DARK)
        page.close()
        page.deleteLater()
        app.processEvents()


def test_history_page_pagination_and_filter(app, monkeypatch):
    entries = [
        HistoryEntry(
            id=i + 1,
            from_lang="ja",
            to_lang="en",
            query=f"sample query {i:02d}" if i != 27 else "unique needle phrase",
            result=f"sample result {i:02d}",
            engine="Google",
            ocr_run_id=f"run_{i}",
            ocr_image_tags=["capture_raw"],
            ocr_image_paths=[],
        )
        for i in range(30)
    ]
    monkeypatch.setattr(history_mod, "load_history", lambda: entries)

    ctrl = SimpleNamespace(ocr_images_page=None, main_window=None)
    page = history_mod.HistoryPage(ctrl)  # type: ignore[arg-type]
    page.resize(860, 560)
    page.show()
    app.processEvents()

    try:
        # Switch page size to 15 -> 30 entries = 2 pages
        idx_15 = page._cb_page_size.findData(15)
        assert idx_15 >= 0
        page._cb_page_size.setCurrentIndex(idx_15)
        app.processEvents()

        assert page._table.rowCount() == 15
        assert page._lbl_page_summary.text() == "Showing 1-15 of 30"
        assert page._lbl_page_num.text() == "Page 1 / 2"
        assert not page._btn_prev_page.isEnabled()
        assert page._btn_next_page.isEnabled()

        page._btn_next_page.click()
        app.processEvents()
        assert page._table.rowCount() == 15
        assert page._lbl_page_summary.text() == "Showing 16-30 of 30"
        assert page._lbl_page_num.text() == "Page 2 / 2"
        assert page._btn_prev_page.isEnabled()
        assert not page._btn_next_page.isEnabled()

        # Filtering searches across all entries (finds entry 27) and resets to page 1
        page._search.setText("unique needle")
        app.processEvents()
        assert page._table.rowCount() == 1
        assert page._lbl_page_summary.text() == "Showing 1-1 of 1"
        assert page._lbl_page_num.text() == "Page 1 / 1"
        assert page._has_history_rows() is True

        for theme in (Theme.LIGHT, Theme.DARK):
            setTheme(theme)
            app.processEvents()
            assert not page.grab().isNull()
    finally:
        setTheme(Theme.DARK)
        page.close()
        page.deleteLater()
        app.processEvents()
