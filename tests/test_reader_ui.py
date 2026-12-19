"""UI integration tests for ReaderPage Hub, Notes, Batch queue, and ReaderWindow."""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pymupdf
import pytest
from PyQt6.QtCore import QMimeData, QPoint, QPointF, Qt, QThreadPool, QTimer, QUrl
from PyQt6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent
from qfluentwidgets import Theme, qconfig, setTheme

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.core.reader import (
    ReaderBlock,
    ReaderBook,
    ReaderNote,
    ReaderStore,
    TranslatedBlockItem,
    is_book_missing,
)
from screen_translate.ui.controller import AppController
from screen_translate.ui.pages.main_window import MainWindow
from screen_translate.ui.pages.reader_batch_tab import ReprocessDialog
from screen_translate.ui.pages.reader_dialogs import (
    BookMetadataDialog,
    ExportBookDialog,
    ImportBooksDialog,
    RefineTranslationDialog,
    TranslationReviewDialog,
)
from screen_translate.ui.pages.reader_page import ReaderPage, _BookCardWidget


def _make_sample_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    for idx in range(2):
        p = doc.new_page(width=595, height=842)
        p.insert_text(
            (72, 100),
            f"Paragraph one on page {idx + 1}. It talks about swords.\n\nParagraph two continues cleanly.",
            fontsize=12,
        )
    doc.set_toc([[1, "Introduction", 1], [1, "Introduction", 2]])
    doc.save(str(path))
    doc.close()
    return path


def _finish_qt_jobs(app) -> None:
    pool = QThreadPool.globalInstance()
    if pool is not None:
        pool.waitForDone(3000)
    app.processEvents()


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_reader_hub_categories_missing_overlay_notes_and_settings(app, monkeypatch, tmp_path: Path, theme: Theme) -> None:
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)
    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda _s: None)

    old_theme = qconfig.theme
    setTheme(theme, save=False, lazy=False)
    s = SettingsManager()
    ctrl = AppController(s)
    mw = MainWindow(ctrl)
    try:
        mw.open_reader()
        app.processEvents()
        page = mw._reader_content()
        assert isinstance(page, ReaderPage)

        # Create dynamic category & import linked PDF
        cat = page.store.create_category("Fantasy Novels")
        pdf_path = _make_sample_pdf(tmp_path / "linked_book.pdf")
        books = page.import_paths([pdf_path], storage_mode="link")
        assert len(books) == 1
        book = books[0]
        assert isinstance(book, ReaderBook)
        page.store.upsert_book(ReaderBook(**{**book.__dict__, "category_id": cat.id}))
        page.refresh_library()
        app.processEvents()

        cards = page.books_host.findChildren(_BookCardWidget)
        assert len(cards) == 1
        assert cards[0].missing is False

        # Delete underlying file -> missing cover overlay activates
        pdf_path.unlink()
        assert is_book_missing(page.store.get_book(book.id)) is True  # type: ignore[arg-type]
        page.refresh_library()
        app.processEvents()
        cards_after = page.books_host.findChildren(_BookCardWidget)
        assert cards_after[0].missing is True
        assert cards_after[0].cover.toolTip() != ""

        # Notes hub displays & edits notes cleanly
        page.store.save_note(ReaderNote.create(book.id, "Chapter Intro", "Key plot note.", unit_index=0))
        page.show_notes_for_book(book.id)
        app.processEvents()
        assert page.hub_stack.currentIndex() == 1
        assert page.hub_notes_list.count() == 1
        assert "Key plot note." in page.hub_note_editor.toPlainText()

        page.open_settings_section("tts")
        app.processEvents()
        assert page.settings_nav.currentRow() == page.settings_subpages.currentIndex() == 3
        assert page.tts_settings_page.tts is ctrl.tts
        nav = page.settings_navigation
        nav._btn_toggle_nav.click()
        assert nav._nav_panel.width() == 56
        assert page.settings_nav.item(3).text() == ""
        assert page.settings_nav.item(3).toolTip() == "Text-to-Speech"
        assert s.get("reader_settings_sidebar_mode") == "collapsed"
        assert s.get("settings_sidebar_mode") == "auto"
        nav._btn_toggle_nav.click()
        assert page.settings_nav.item(3).text() == "Text-to-Speech"
        page.open_settings_section("appearance")
        assert page.settings_subpages.currentIndex() == 1
        # Verify Reader settings persist via Tab 3
        page.font_size_spin.setValue(18)
        assert int(s.get("reader_font_size")) == 18
        assert not page.grab().isNull()
    finally:
        mw._is_quitting = True
        mw.close()
        ctrl.shutdown()
        app.processEvents()
        setTheme(old_theme, save=False, lazy=False)


def test_reader_window_split_sync_on_demand_translate_edit_notes_and_dict(app, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)

    s = SettingsManager()
    ctrl = AppController(s)
    mock_backend = Mock()
    mock_backend.name = "MockTranslator"
    mock_backend.translate.side_effect = lambda txt, _s, _d: "\n".join(
        ln if ln.startswith("[[[ST_BLK_") else (f"[TR] {ln}" if ln else "")
        for ln in txt.splitlines()
    )
    ctrl._backends = {"MockTranslator": mock_backend}
    ctrl._active_backend_name = "MockTranslator"

    page = ReaderPage(ctrl)
    pdf_path = _make_sample_pdf(tmp_path / "read_test.pdf")
    book, = page.import_paths([pdf_path], storage_mode="copy")

    win = page.open_book(book.id)
    assert win is not None
    try:
        win.show()
        app.processEvents()

        # Side by Side initially shows untranslated prompt -> Translate This Page populates cache
        win._apply_view_mode("side_by_side")
        app.processEvents()
        assert win.original_card.isVisible()
        assert win.translated_card.isVisible()
        assert win.translated_stack.currentWidget() is win.untranslated_panel

        win.translate_page_btn.click()
        _finish_qt_jobs(app)
        assert win.translated_stack.currentWidget() is win.translated_pane
        assert "[TR]" in win.translated_pane.toPlainText()

        win._toggle_pdf_canvas(False)
        main = Mock()
        monkeypatch.setattr(ctrl, "main_window", main)
        win.original_pane.setTextCursor(win.original_pane.document().find("swords"))
        from PyQt6.QtGui import QContextMenuEvent

        def check_menu(menu, _pos):
            for name in ("Vocabulary", "Highlight"):
                sub = next(action.menu() for action in menu.actions() if action.text() == name)
                assert all(not a.icon().isNull() and a.isIconVisibleInMenu() for a in sub.actions())

        with monkeypatch.context() as patch:
            patch.setattr("PyQt6.QtWidgets.QMenu.exec", check_menu)
            win.original_pane.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(1, 1)))
        win.anki_btn.click()
        _finish_qt_jobs(app)
        draft = main.save_translation_for_review.call_args
        assert draft.args[1:] == ("swords", "[TR] swords")
        assert "page_1" in draft.kwargs["tags"] and "swords" in draft.kwargs["sentence"]

        win.notes_btn.click()
        app.processEvents()
        assert win.notes_panel.isVisible()
        assert win.workspace.count() == 3
        win.workspace.setSizes([215, 490, 315])
        assert min(win.workspace.sizes()) > 0
        win.notes_btn.click()
        assert not win.notes_panel.isVisible()

        toc = win.toc_list
        assert toc.count() >= 2
        with monkeypatch.context() as patch:
            edit = Mock()
            patch.setattr(win, "_edit_toc", edit)
            patch.setattr("PyQt6.QtWidgets.QMenu.exec", lambda menu, pos: menu.actions()[0])
            win._edit_toc_at(toc.visualItemRect(toc.item(1)).center())
            edit.assert_called_once_with(1)

        from screen_translate.core.anki import Flashcard, load_collection_cards, save_collection_cards

        first = Flashcard.create("swords", "espadas", sentence="Two swords.")
        second = Flashcard.create("ship", "barco", deck="Travel")
        save_collection_cards(s, [first, second])
        draft.kwargs["on_card_saved"](first.id)
        panel = win.cards_panel
        assert panel.isVisible() and panel.matches == [first]
        assert page.store.book_cards(book.id) == {first.id: 0}
        win.original_pane.card_search_requested.emit("barco")
        assert panel.collection and panel.matches == [second]
        panel.link.click()
        assert second.id in page.store.book_cards(book.id)
        panel.link.click()
        assert len(load_collection_cards(s)) == 2
        panel.browse(False)
        assert panel.matches == [first]
        save_collection_cards(s, [replace(first, front="edited")])
        panel.refresh()
        assert panel.matches[0].front == "edited"
        save_collection_cards(s, [])
        panel.refresh()
        assert not panel.matches and not page.store.book_cards(book.id)
        assert page.store.get_book(book.id)
        win.cards_btn.click()

        win.stats_btn.click()
        assert win.stats_panel.isVisible()
        win.stats_btn.click()
        assert not win.stats_panel.isVisible()
        win.match_btn.setChecked(False)
        assert not s.get("reader_sentence_hover")
        win.match_btn.setChecked(True)

        translated = win.translated_pane
        cursor = translated.document().find("swords")
        translated.setTextCursor(cursor)
        unit, block = translated.unit_and_block_at_pos(cursor.selectionStart())
        offsets = translated.unit_local_offsets(unit, cursor.selectionStart(), cursor.selectionEnd())
        with monkeypatch.context() as patch:
            render = Mock()
            patch.setattr(win, "_render_stream_from", render)
            translated.highlight_requested.emit("yellow", unit, block, *offsets, "swords")
            render.assert_not_called()
        assert translated._custom_highlights[0].cursor.selectedText() == "swords"
        assert page.store.list_highlights(book.id)[0].target_lang == win._target_lang
        win._render_stream_from(0)
        assert translated._custom_highlights[0].cursor.selectedText() == "swords"
        assert not win.original_pane._custom_highlights

        win.original_pane.vocabulary_requested.emit("swords", "learning")
        assert page.store.vocabulary(win._pane_language(win.original_pane)) == {"swords": "learning"}
        assert win.original_pane._layers["words"]
        win.vocab_btn.click()
        assert win.vocab_panel.isVisible()
        assert win.vocab_panel.words.count() == 1
        win.vocab_panel.status.setCurrentIndex(2)
        assert page.store.vocabulary(win._pane_language(win.original_pane)) == {"swords": "mastered"}
        win.notes_btn.click()
        assert not win.vocab_btn.isChecked() and win.notes_panel.isVisible()
        win.notes_btn.click()
        page.open_glossary(book.id)
        glossary = win.glossary_panel
        assert glossary.isVisible() and win.glossary_btn.isChecked()
        glossary.source_edit.setText("Sword")
        glossary.target_edit.setText("Espada")
        glossary.save.click()
        assert glossary.terms.count() == 1
        glossary.terms.setCurrentRow(0)
        glossary.case_chk.setChecked(True)
        glossary.save.click()
        assert page.store.list_glossary(book.id)[0].case_sensitive
        glossary.terms.setCurrentRow(0)
        glossary.remove.click()
        assert not page.store.list_glossary(book.id)
        win.glossary_btn.click()
        win.original_pane.vocabulary_requested.emit("Swords", "")
        assert not win.original_pane._layers["words"]

        speaker = Mock()
        from PyQt6.QtCore import QLocale

        speaker.availableLocales.return_value = [QLocale("en_US")]
        win.speech_bar.speaker = speaker
        win._read_aloud(False)
        assert speaker.say.called and win.speech_bar.isVisible()
        win.speech_btn.click()
        assert not win.speech_bar.queue

        # Inline edit / store update persists
        assert page.store.update_single_translated_block(book.id, 0, win._target_lang, 0, "Custom edited line")
        win.reload_from_store()
        assert "Custom edited line" in win.translated_pane.toPlainText()

        # Dictionary toggle on/off respects toolbar switch
        lookup_spy = Mock(return_value=True)
        monkeypatch.setattr(ctrl, "lookup_dictionary_word", lookup_spy)
        win.dict_btn.setChecked(False)
        win._on_word_lookup(win.original_pane, "swords", win.mapToGlobal(win.rect().center()), is_orig=True)
        lookup_spy.assert_not_called()

        win.dict_btn.setChecked(True)
        win._on_word_lookup(win.original_pane, "swords", win.mapToGlobal(win.rect().center()), is_orig=True)
        assert lookup_spy.called
        assert lookup_spy.call_args.args[0] == "swords"

        # Notes & Highlights + Ctrl+F search + Lens Overlay mode work cleanly
        win._add_note_with_quote("It talks about swords.")
        assert len(page.store.list_notes(book.id)) >= 1
        win.search_edit.setText("Paragraph two")
        win._run_search()
        _finish_qt_jobs(app)
        assert "1 /" in win.search_count_lbl.text()

        win._apply_view_mode("lens")
        app.processEvents()
        assert win.original_stack.currentWidget() is win.pdf_canvas_scroll

        # Batch tab queueing & cancellation smoke test
        page.batch_tab.queue_translation_for_book(book.id, target_lang="ja", engine="MockTranslator")
        _finish_qt_jobs(app)
        assert len(ReaderStore(s).list_translated_unit_indices(book.id, "ja")) == 2
    finally:
        page.shutdown()
        page.close()
        ctrl.shutdown()
        app.processEvents()


def test_reader_window_reopen_pdf_and_middle_click_autoscroll(app, monkeypatch, tmp_path: Path) -> None:
    from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
    from PyQt6.QtGui import QMouseEvent

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)

    s = SettingsManager()
    ctrl = AppController(s)
    page = ReaderPage(ctrl)
    pdf_path = _make_sample_pdf(tmp_path / "reopen_test.pdf")
    book, = page.import_paths([pdf_path], storage_mode="copy")

    win1 = page.open_book(book.id)
    assert win1 is not None
    try:
        win1.show()
        app.processEvents()
        win1._apply_view_mode("original")
        app.processEvents()

        # Close and reopen the same book -> must create a healthy new window, not reuse closed zombie
        win1.close()
        app.processEvents()
        assert book.id not in page._open_windows

        win2 = page.open_book(book.id)
        assert win2 is not None
        assert win2 is not win1
        assert win2._doc is not None
        win2.show()
        app.processEvents()

        # Toolbar buttons & PDF page changes work after reopen without AssertionError
        assert win2._current_unit == 0
        win2.next_btn.click()
        app.processEvents()
        assert win2._current_unit == 1
        win2.prev_btn.click()
        app.processEvents()
        assert win2._current_unit == 0

        # Middle-click auto-scroll toggles on, pans downward on _tick, and toggles off cleanly
        vp = win2.pdf_canvas_scroll.viewport()
        assert vp is not None
        win2.resize(900, 500)
        win2._set_zoom(1.5)
        app.processEvents()

        anchor = QPoint(120, 120)
        press_ev = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(anchor),
            QPointF(vp.mapToGlobal(anchor)),
            Qt.MouseButton.MiddleButton,
            Qt.MouseButton.MiddleButton,
            Qt.KeyboardModifier.NoModifier,
        )
        assert win2._pdf_autoscroll.eventFilter(vp, press_ev) is True
        assert win2._pdf_autoscroll.is_active() is True
        assert win2._pdf_autoscroll._overlay.isVisible() is True

        release_ev = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(anchor),
            QPointF(vp.mapToGlobal(anchor)),
            Qt.MouseButton.MiddleButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        assert win2._pdf_autoscroll.eventFilter(vp, release_ev) is True
        assert win2._pdf_autoscroll.is_active() is True  # quick click keeps auto-scroll latched

        vsb = win2.pdf_canvas_scroll.verticalScrollBar()
        assert vsb is not None
        start_val = vsb.value()
        move_pt = QPoint(120, 220)
        move_ev = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(move_pt),
            QPointF(vp.mapToGlobal(move_pt)),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        assert win2._pdf_autoscroll.eventFilter(vp, move_ev) is True
        win2._pdf_autoscroll._last_tick -= 0.016
        win2._pdf_autoscroll._tick()
        assert vsb.value() > start_val

        # Second middle-click stops auto-scroll
        assert win2._pdf_autoscroll.eventFilter(vp, press_ev) is True
        assert win2._pdf_autoscroll.is_active() is False
        assert win2._pdf_autoscroll._overlay.isVisible() is False
    finally:
        page.shutdown()
        page.close()
        ctrl.shutdown()
        app.processEvents()


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_reader_retranslate(app, monkeypatch, tmp_path: Path, theme: Theme) -> None:
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)

    old_theme = qconfig.theme
    setTheme(theme, save=False, lazy=False)
    s = SettingsManager()
    ctrl = AppController(s)
    mock_backend = Mock()
    mock_backend.name = "MockTranslator"
    mock_backend.translate.side_effect = lambda txt, _s, _d: "\n".join(
        ln if ln.startswith("[[[ST_BLK_") else (f"[TR] {ln}" if ln else "")
        for ln in txt.splitlines()
    )
    ctrl._backends = {"MockTranslator": mock_backend}
    ctrl._active_backend_name = "MockTranslator"

    page = ReaderPage(ctrl)
    pdf_path = _make_sample_pdf(tmp_path / "read_test.pdf")
    book, = page.import_paths([pdf_path], storage_mode="copy")

    win = page.open_book(book.id)
    assert win is not None
    try:
        win.show()
        app.processEvents()

        # Side by Side initially shows untranslated prompt -> Translate This Page populates cache
        win._apply_view_mode("side_by_side")
        app.processEvents()
        assert win.original_card.isVisible()
        assert win.translated_card.isVisible()
        assert win.translated_stack.currentWidget() is win.untranslated_panel

        win.translate_page_btn.click()
        _finish_qt_jobs(app)
        assert win.translated_stack.currentWidget() is win.translated_pane
        assert "[TR]" in win.translated_pane.toPlainText()

        before = win.translated_pane.toPlainText()
        original = win._target_lang
        mock_backend.translate.reset_mock()
        real_exec = RefineTranslationDialog.exec

        def cancel(dlg):
            assert "Paragraph one" in dlg.source_preview.toPlainText()
            dlg.target_lang_combo.setCurrentIndex(dlg.target_lang_combo.findData("ja"))
            QTimer.singleShot(25, dlg.reject)
            return real_exec(dlg)

        monkeypatch.setattr(RefineTranslationDialog, "exec", cancel)
        win._open_retranslate_dialog()
        mock_backend.translate.assert_not_called()
        assert win._target_lang == original
        assert win.translated_stack.currentWidget() is win.translated_pane
        assert win.translated_pane.toPlainText() == before
        win._jump_to_unit(1)
        assert win.translated_stack.currentWidget() is win.untranslated_panel
        win._jump_to_unit(0)
        assert win.translated_stack.currentWidget() is win.translated_pane

        def change_language(dlg):
            dlg.target_lang_combo.setCurrentIndex(dlg.target_lang_combo.findData("ja"))
            return 1

        monkeypatch.setattr(RefineTranslationDialog, "exec", change_language)
        mock_backend.translate.side_effect = RuntimeError("Offline")
        win._open_retranslate_dialog()
        _finish_qt_jobs(app)
        assert mock_backend.translate.called
        assert win._target_lang == original
        assert win.translated_pane.toPlainText() == before
        assert page.store.load_translation(book.id, 0, "ja") is None
        mock_backend.translate.reset_mock()

        win.translated_pane.setTextCursor(win.translated_pane.document().find("talks"))

        def confirm(dlg):
            assert dlg.options()["scope"] == "sentences"
            assert dlg.source_preview.toPlainText() == "It talks about swords."
            assert dlg.go_btn.isEnabled()
            QTimer.singleShot(25, dlg.go_btn.click)
            return real_exec(dlg)

        monkeypatch.setattr(RefineTranslationDialog, "exec", confirm)
        mock_backend.translate.side_effect = lambda *_: "New sentence."
        win._open_retranslate_dialog()
        _finish_qt_jobs(app)
        mock_backend.translate.assert_called_once()
        assert mock_backend.translate.call_args.args[0] == "It talks about swords."
        assert win.translated_pane.toPlainText() == before.replace("It talks about swords.", "New sentence.")
        win.reload_from_store()
        assert "New sentence." in win.translated_pane.toPlainText()

        mock_backend.translate.reset_mock()
        win.translated_pane.setTextCursor(win.translated_pane.document().find("New sentence."))

        def manual(refine):
            assert refine.manual_btn.isEnabled()
            refine._manual_edit()
            return refine.result()

        def review_passage(editor):
            assert editor.editor.toPlainText() == "New sentence."
            assert editor.source.toPlainText() == "It talks about swords."
            editor.editor.setPlainText("My correction.")
            assert editor.submit.isEnabled()
            editor.submit.click()
            return editor.result()

        monkeypatch.setattr(RefineTranslationDialog, "exec", manual)
        monkeypatch.setattr(TranslationReviewDialog, "exec", review_passage)
        win._open_retranslate_dialog()
        mock_backend.translate.assert_not_called()
        win.reload_from_store()
        assert win.translated_pane.toPlainText() == before.replace("It talks about swords.", "My correction.")
        cached = page.store.load_translation(book.id, 0, original)
        assert cached and cached.translated_blocks[0].edited

        # Repeated headings share the old fallback but allow independent edits.
        page.store.save_translated_toc(book.id, original, {"Introduction": "Legacy"})
        win.reload_from_store()
        assert win.toc_list.item(0).text() == win.toc_list.item(1).text() == "Legacy"

        def review_toc(editor):
            assert editor.items.currentRow() == 1
            editor.translate_btn.click()
            _finish_qt_jobs(app)
            assert editor.editor.toPlainText() == "New sentence."
            editor.editor.setPlainText("Second introduction")
            editor.items.setCurrentRow(0)
            assert editor.editor.toPlainText() == "Legacy"
            editor.submit.click()
            return editor.result()

        monkeypatch.setattr(TranslationReviewDialog, "exec", review_toc)
        win._edit_toc(1)
        mock_backend.translate.assert_called_once()
        assert mock_backend.translate.call_args.args[0] == "Introduction"
        win.reload_from_store()
        assert win.toc_list.item(0).text() == "Legacy"
        assert win.toc_list.item(1).text() == "Second introduction"
        assert win.toc_list.item(1).data(Qt.ItemDataRole.UserRole) == 1
        assert not page.store.load_translated_toc(book.id, "other-language")

        def cancel_toc(editor):
            editor.all_btn.click()
            _finish_qt_jobs(app)
            assert editor.changes()
            editor.editor.setPlainText("Discard")
            editor.reject()
            return editor.result()

        monkeypatch.setattr(TranslationReviewDialog, "exec", cancel_toc)
        win._edit_toc(0)
        win.reload_from_store()
        assert win.toc_list.item(1).text() == "Second introduction"
        assert win.toc_list.item(0).text() == "Legacy"

        # A repeated phrase after a non-BMP character must select only its second occurrence.
        repeated = "\U0001f600 Again. Again."
        assert page.store.update_single_translated_block(book.id, 0, original, 0, repeated)
        win.reload_from_store()
        doc = win.translated_pane.document()
        win.translated_pane.setTextCursor(doc.find("Again", doc.find("Again")))
        assert win.translated_pane.selected_unit_and_blocks() == (0, [0], {0: {1}})
    finally:
        page.shutdown()
        page.close()
        ctrl.shutdown()
        app.processEvents()
        setTheme(old_theme, save=False, lazy=False)


def test_retranslate_epub_scope_and_preview(app) -> None:
    controller = Mock(settings={})
    controller.available_backend_names.return_value = ["Mock"]
    controller.preferred_translation_backend_name.return_value = "Mock"
    from PyQt6.QtWidgets import QWidget

    parent = QWidget()
    dlg = RefineTranslationDialog(
        ReaderBook(id="sample", title="Sample", format="epub"), "Chapter 1",
        controller=controller, current_target_lang="en",
        source_blocks=[ReaderBlock(i, f"Text {i}.") for i in range(9)],
        translated_blocks=[TranslatedBlockItem(2, "Edited.", edited=True)],
        visible_block_indices=[2, 3], parent=parent,
    )
    try:
        assert dlg.options()["scope"] == "page"
        assert dlg.options()["block_indices"] == [2, 3]
        assert dlg.source_preview.toPlainText() == "Text 3."
        dlg.scope_seg.items["chapter"].click()
        assert dlg.options()["block_indices"] == list(range(9))
        assert "Text 8." in dlg.source_preview.toPlainText()
        dlg.scope_seg.items["paragraphs"].click()
        dlg.target_list.item(5).setCheckState(Qt.CheckState.Checked)
        assert dlg.options()["block_indices"] == [5]
        assert dlg.source_preview.toPlainText() == "Text 5."
    finally:
        dlg.close()
        parent.close()


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_reader_import_pending_jobs_reprocess_and_export(app, monkeypatch, tmp_path: Path, theme: Theme) -> None:
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)
    old_theme = qconfig.theme
    setTheme(theme, save=False, lazy=False)
    settings = SettingsManager()
    settings.set("reader_library_dir", str(tmp_path / "library"))
    settings.set("reader_default_import_mode", "move")
    controller = AppController(settings)
    backend = Mock()
    backend.name = "MockTranslator"
    backend.translate.side_effect = lambda text, _src, _dst: text
    controller._backends = {backend.name: backend}
    controller._active_backend_name = backend.name
    page = ReaderPage(controller)
    paths = [_make_sample_pdf(tmp_path / f"item-{i}.pdf") for i in range(2)]
    try:
        def cancel(dlg):
            assert dlg.selected_mode() == "move"
            assert dlg.title_edit.text()
            return 0

        monkeypatch.setattr(ImportBooksDialog, "exec", cancel)
        assert page.import_paths(paths[:1]) == []
        assert paths[0].exists() and not page.store.list_books()

        def review(dlg):
            assert all(path.exists() for path in paths)
            dlg.title_edit.setText("Edited title")
            dlg.source_lang_edit.setText("ja")
            dlg.ocr_chk.setChecked(True)
            dlg.translation_chk.setChecked(True)
            dlg._apply_all()
            dlg.files.setCurrentRow(1)
            assert "Japanese" in dlg.source_lang_edit.text()
            assert dlg.source_lang_edit.currentData() == "ja"
            assert not dlg.source_lang_edit.itemIcon(dlg.source_lang_edit.currentIndex()).isNull()
            dlg.ocr_chk.setChecked(False)
            dlg.translation_chk.setChecked(False)
            dlg.mode_combo.setCurrentIndex(dlg.mode_combo.findData("link"))
            assert not dlg.grab().isNull()
            dlg.accept()
            return dlg.result()

        monkeypatch.setattr(ImportBooksDialog, "exec", review)
        book, other = page.import_paths(paths)
        assert book.title == "Edited title" and book.needs_ocr and book.needs_translation
        assert not other.needs_ocr and not other.needs_translation
        tab = page.batch_tab
        assert [row.key for row in tab._doc_rows] == [book.id]
        assert tab.mode_stack.build_spec(book).ocr_lang == "ja"
        tab.doc_search.setText("Japanese")
        assert [row.key for row in tab._doc_rows] == [book.id]
        tab.doc_search.clear()
        combo = tab.mode_stack.tr_dst_combo
        combo.select_code("zh-TW")
        assert "Chinese (Traditional)" in combo.currentText()
        assert not combo.icon().isNull()
        settings.set("show_language_flags", False)
        settings.set("show_source_language_codes", False)
        page.refresh_language_display()
        assert combo.currentData() == "zh-TW"
        assert combo.currentText() == "Chinese (Traditional)"
        assert combo.icon().isNull() and combo.itemIcon(combo.currentIndex()).isNull()
        settings.set("show_language_flags", True)
        settings.set("show_source_language_codes", True)
        page.refresh_language_display()
        assert combo.currentText() == "[ZH-TW] Chinese (Traditional)"
        assert not combo.icon().isNull()
        combo.select_code("en")
        tab.mode_stack.skip_selectable_chk.setChecked(True)
        tab.mode_stack.ocr_attach_chk.setChecked(False)
        tab._checked_keys = {book.id}
        tab._enqueue_selected()
        _finish_qt_jobs(app)
        latest = page.store.get_book(book.id)
        assert latest and latest.needs_translation and not latest.needs_ocr
        assert not tab._doc_rows
        assert not latest.ocr_pdf_path and Path(latest.ocr_output_path).is_file()
        tab.mode_tabs.items["translate_book"].click()
        assert [row.key for row in tab._doc_rows] == [book.id]
        assert tab.mode_stack.build_spec(latest).source_lang == "ja"
        tab._checked_keys = {book.id}
        tab._enqueue_selected()
        _finish_qt_jobs(app)
        latest = page.store.get_book(book.id)
        assert latest and not latest.needs_translation
        assert not tab._doc_rows
        outputs = page._processed_files(latest)
        assert len(outputs) == 2
        assert Path(latest.translated_copy_path) in outputs

        page.store.upsert_book(replace(other, needs_ocr=True, needs_translation=True))
        tab.refresh_sources()
        tab._checked_keys = {other.id}
        with monkeypatch.context() as patch:
            patch.setattr("screen_translate.ui.pages.reader_batch_tab.export_translated_pdf",
                          Mock(side_effect=OSError("test export failure")))
            tab._enqueue_selected()
            _finish_qt_jobs(app)
        failed = next(c for c in tab._job_cards.values() if c.spec.book_id == other.id)
        assert failed._status == "failed" and failed.spec.resume_from == 2
        assert not page.store.get_book(other.id).needs_ocr
        calls = backend.translate.call_count
        failed.resume_btn.click()
        _finish_qt_jobs(app)
        assert backend.translate.call_count == calls
        chained = page.store.get_book(other.id)
        assert chained and not chained.needs_ocr and not chained.needs_translation
        assert Path(chained.ocr_pdf_path).is_file() and Path(chained.translated_copy_path).is_file()

        dlg = ReprocessDialog(latest, controller, page)
        assert not dlg.options.build_spec(latest).skip_cached
        assert "manual edits" in dlg.note.text()
        dlg.options.skip_cached_chk.setChecked(True)
        assert "will be kept" in dlg.note.text()
        dlg.options.setCurrentIndex(0)
        assert "Searchable PDF" in dlg.output.text()
        assert not dlg.grab().isNull()
        dlg.close()
        details = BookMetadataDialog(latest, [], page)
        assert details.updated_book().source_lang == "ja"
        details.source_lang_edit.select_code("pt-BR")
        assert "Portuguese" in details.source_lang_edit.text()
        assert details.updated_book().source_lang == "pt-BR"
        details.translation_chk.setChecked(True)
        assert details.updated_book().needs_translation
        details.close()

        target = tmp_path / "export.pdf"
        monkeypatch.setattr(ExportBookDialog, "exec", lambda self: 1)
        monkeypatch.setattr("screen_translate.ui.pages.reader_page.QFileDialog.getSaveFileName",
                            lambda *_: (str(target), ""))
        card = next(c for c in page.books_host.findChildren(_BookCardWidget) if c.book.id == book.id)
        action = "Export copy…"

        def choose(menu, _pos):
            return next(item for item in menu.actions() if item.text() == action)

        monkeypatch.setattr("screen_translate.ui.pages.reader_page.QMenu.exec", choose)
        card.customContextMenuRequested.emit(QPoint(10, 10))
        assert target.read_bytes() == Path(latest.translated_copy_path).read_bytes()

        action = "Open processed file folder"
        launch = Mock(return_value=True)
        monkeypatch.setattr("screen_translate.ui.pages.reader_page.QDesktopServices.openUrl", launch)
        monkeypatch.setattr("screen_translate.ui.pages.reader_page.QInputDialog.getItem",
                            lambda *_: (str(outputs[0].parent), True))
        card.customContextMenuRequested.emit(QPoint(10, 10))
        assert Path(launch.call_args.args[0].toLocalFile()) == outputs[0].parent
        action = "Reprocess document…"
        monkeypatch.setattr(ReprocessDialog, "exec", lambda self: 1)
        with monkeypatch.context() as patch:
            add = Mock()
            patch.setattr(tab, "_add_job", add)
            card.customContextMenuRequested.emit(QPoint(10, 10))
            assert add.call_args.args[0].book_id == book.id
            assert not add.call_args.args[0].skip_cached

        page.store.upsert_book(replace(latest, needs_translation=True))
        tab.refresh_sources()
        backend.translate.side_effect = RuntimeError("Offline")
        tab.mode_stack.skip_cached_chk.setChecked(False)
        tab._checked_keys = {book.id}
        tab._enqueue_selected()
        _finish_qt_jobs(app)
        assert [row.key for row in tab._doc_rows] == [book.id]
    finally:
        page.shutdown()
        page.close()
        controller.shutdown()
        app.processEvents()
        setTheme(old_theme, save=False, lazy=False)


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_reader_drop_indicator(app, monkeypatch, tmp_path: Path, theme: Theme) -> None:
    from PyQt6.QtCore import QEvent

    from screen_translate.ui.pages.main_window import MainWindow

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)
    old_theme = qconfig.theme
    setTheme(theme, save=False, lazy=False)
    controller = AppController(SettingsManager())

    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)
    window = MainWindow(controller)
    window.show()
    window.open_reader()
    page = window._reader_content()
    imported = Mock()
    monkeypatch.setattr(page, "import_paths", imported)
    paths = [tmp_path / name for name in ("book.PDF", "novel.epub", "notes.txt")]
    for path in paths:
        path.touch()
    mime = QMimeData()
    args = (Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    try:
        app.processEvents()
        mime.setUrls([QUrl.fromLocalFile(str(paths[2]))])
        invalid = QDragEnterEvent(QPoint(20, 20), *args)
        page.dragEnterEvent(invalid)
        assert not invalid.isAccepted()
        assert not page.drop_indicator.isVisible()

        mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
        enter = QDragEnterEvent(QPoint(20, 20), *args)
        page.dragEnterEvent(enter)
        assert enter.isAccepted() and page.drop_indicator.isVisible()
        assert "1 PDF" in page.drop_indicator.detail.text() and "1 EPUB" in page.drop_indicator.detail.text()
        assert not page.drop_indicator.grab().isNull()
        page.dragLeaveEvent(QDragLeaveEvent())
        assert not page.drop_indicator.isVisible()
        imported.assert_not_called()

        viewport = page.books_scroll.viewport()
        pos = viewport.mapTo(window, viewport.rect().center())
        target = window.windowHandle()
        enter = QDragEnterEvent(pos, *args)
        app.sendEvent(target, enter)
        assert enter.isAccepted() and page.drop_indicator.isVisible()
        move = QDragMoveEvent(pos, Qt.DropAction.CopyAction | Qt.DropAction.MoveAction, *args[1:])
        app.sendEvent(target, move)
        assert move.isAccepted() and move.dropAction() == Qt.DropAction.CopyAction
        drop = QDropEvent(QPointF(pos), *args)
        app.sendEvent(target, drop)
        assert drop.isAccepted() and not page.drop_indicator.isVisible()
        imported.assert_not_called()
        app.processEvents()
        imported.assert_called_once_with(paths[:2])
    finally:
        window._is_quitting = True
        window.close()
        window.deleteLater()
        app.sendPostedEvents(window, QEvent.Type.DeferredDelete)
        controller.shutdown()
        app.processEvents()
        setTheme(old_theme, save=False, lazy=False)


def test_manual_review_offline_keeps_unselected_text_and_drafts(app, monkeypatch) -> None:
    from PyQt6.QtWidgets import QWidget

    parent = QWidget()
    controller = Mock(settings={})
    controller.available_backend_names.return_value = ["None"]
    controller.preferred_translation_backend_name.return_value = "None"
    dlg = RefineTranslationDialog(
        ReaderBook(id="offline", title="Offline"), "Page 1", controller=controller, current_target_lang="fr",
        source_blocks=[ReaderBlock(0, "One. Two. Three. Four.")],
        translated_blocks=[TranslatedBlockItem(0, "Un.  Deux.\nTrois. Quatre.")],
        preset_block_indices=[0], preset_sentences={0: {0, 2, 3}}, parent=parent,
    )

    def review(editor):
        assert not editor.translate_btn.isEnabled()
        assert [e.original for e in editor.entries] == ["One.", "Three. Four."]
        editor.editor.setPlainText("Premier.")
        editor.items.setCurrentRow(1)
        editor.editor.clear()
        assert not editor.submit.isEnabled()
        editor.reset_btn.click()
        assert editor.editor.toPlainText() == "Trois. Quatre."
        editor.editor.setPlainText("Fin.")
        editor.items.setCurrentRow(0)
        assert editor.editor.toPlainText() == "Premier."
        editor.submit.click()
        return editor.result()

    try:
        monkeypatch.setattr(TranslationReviewDialog, "exec", review)
        assert dlg.manual_btn.isEnabled() and not dlg.go_btn.isEnabled()
        dlg._manual_edit()
        assert dlg.manual_changes == {0: "Premier.  Deux.\nFin."}
        controller.ensure_backend_ready.assert_not_called()
    finally:
        dlg.close()
        parent.close()


def test_sentence_matching(app) -> None:
    from screen_translate.ui.windows.reader_window import _ReaderTextPane

    left, right = _ReaderTextPane(), _ReaderTextPane()
    left.set_blocks(0, [(1, "🌊 Waves. A boat.", "p")])
    right.set_blocks(0, [(1, "Olas. Un barco.", "p")])
    left.match_sentence(11, right)
    assert right.extraSelections()[0].cursor.selectedText() == "Un barco."
    right.match_sentence(2, left)
    assert left.extraSelections()[0].cursor.selectedText() == "🌊 Waves."
    right.set_blocks(0, [(1, "Olas y un barco.", "p")])
    left.match_sentence(11, right)
    assert right.extraSelections()[0].cursor.selectedText() == "Olas y un barco."
    left.close()
    right.close()


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_reader_tools(app, tmp_path: Path, theme: Theme) -> None:
    from PyQt6.QtWidgets import QWidget

    from screen_translate.core.reader import ReaderBook, TranslatedBlockItem, TranslatedUnit
    from screen_translate.ui.widgets.reader_panels import VocabularyPanel
    from screen_translate.ui.windows.reader_tools import ReadingStats, RevisionDialog

    old_theme = qconfig.theme
    setTheme(theme, save=False, lazy=False)
    parent = QWidget()
    store = ReaderStore(tmp_path / "reader.db")
    store.upsert_book(ReaderBook("demo", "Demo"))
    store.track_word("es", "Faro", "learning")
    assert store.vocabulary("en") == {}
    assert store.vocabulary("es") == {"faro": "learning"}
    current = TranslatedUnit("demo", 0, "en", "Test", (), (TranslatedBlockItem(0, "New"),))
    previous = replace(current, translated_blocks=(TranslatedBlockItem(0, "Old"),))
    try:
        history = RevisionDialog(current, [previous], parent)
        assert history.preview.toPlainText() == "Old"
        stats = ReadingStats(parent)
        stats.refresh(300, 2, 0.25, 900, 3, 4, 8, store.reading_week("demo", 300))
        assert stats.days[-1][0].height() == 46
        vocab = VocabularyPanel(store, {}, parent)
        vocab.refresh(["es", "en"])
        assert not vocab.status.itemIcon(0).isNull()
        for dialog in (history, stats, vocab):
            dialog.show()
            app.processEvents()
            assert not dialog.grab().isNull()
            dialog.close()
    finally:
        parent.close()
        setTheme(old_theme, save=False, lazy=False)


def test_read_aloud_sentence_controls(app):
    from PyQt6.QtCore import QLocale

    from screen_translate.ui.windows.reader_tools import ReadAloudBar
    from screen_translate.ui.windows.reader_window import _ReaderTextPane

    qt = pytest.importorskip("PyQt6.QtTextToSpeech")
    pane = _ReaderTextPane()
    pane.set_blocks(0, [(0, "One. Two. Three.", "p")])
    bar = ReadAloudBar(pane)
    speaker = Mock()
    speaker.availableLocales.return_value = [QLocale("en_US")]
    speaker.engineCapabilities.return_value = qt.QTextToSpeech.Capability.PauseResume
    speaker.stop.side_effect = lambda: bar._state_changed(speaker.State.Ready)
    bar.speaker = speaker
    bar.requested.connect(lambda _: bar.start(pane, 0, "en"))
    bar.play.click()
    assert not bar.previous_btn.isEnabled() and bar.next_btn.isEnabled()
    bar.play.click()
    speaker.pause.assert_called_once()
    assert bar.paused and "Paused" in bar.status.text()
    bar.play.click()
    speaker.resume.assert_called_once()
    # SAPI may still be stopping when we request the next utterance.
    speaker.state.return_value = speaker.State.Speaking
    bar.next_btn.click()
    assert speaker.say.call_count == 1
    speaker.state.return_value = speaker.State.Ready
    bar._state_changed(speaker.State.Ready)
    app.processEvents()
    speaker.say.assert_called_with("Two.")
    bar.play.click()
    bar.next_btn.click()
    assert bar.paused and not bar.next_btn.isEnabled()
    assert pane.extraSelections()[0].cursor.selectedText() == "Three."
    assert speaker.say.call_count == 2
    bar.play.click()
    speaker.say.assert_called_with("Three.")
    bar.previous_btn.click()
    speaker.say.assert_called_with("Two.")
    speaker.engineCapabilities.return_value = qt.QTextToSpeech.Capability.Speak
    bar.play.click()
    bar.play.click()
    speaker.say.assert_called_with("Two.")
    bar._state_changed(speaker.State.Ready)
    bar.previous_btn.click()
    app.processEvents()
    assert bar.index == 0
    speaker.say.assert_called_with("One.")
    bar.stop_btn.click()
    assert not bar.paused and not bar.next_btn.isEnabled() and not bar.previous_btn.isEnabled()


def test_read_aloud_pause_during_render_and_skip(app, monkeypatch, tmp_path):
    from screen_translate.ui.windows.reader_tools import ReadAloudBar
    from screen_translate.ui.windows.reader_window import _ReaderTextPane

    pane = _ReaderTextPane()
    pane.set_blocks(0, [(0, "One. Two. Three.", "p")])
    bar = ReadAloudBar(pane)
    bar.service = "kokoro"
    bar.audio = player = Mock()
    render = Mock()
    monkeypatch.setattr(bar, "_render_neural", render)
    bar.start(pane, 0, "en")
    first = bar.generation
    token = bar._speech_cancel
    bar.next_btn.click()
    assert token.is_set()
    render.assert_called_with("Two.")
    bar._rendered((first, "kokoro", tmp_path / "old.wav", ""), "")
    player.play.assert_not_called()
    bar.play.click()
    bar._rendered((bar.generation, "kokoro", tmp_path / "second.wav", ""), "")
    player.play.assert_not_called()
    bar.play.click()
    player.play.assert_called_once()
    bar.play.click()
    player.pause.assert_called_once()
    bar.play.click()
    assert player.play.call_count == 2
    bar._media_status(player.MediaStatus.EndOfMedia)
    app.processEvents()
    render.assert_called_with("Three.")
    bar.stop()


def test_read_aloud_queue(app, monkeypatch) -> None:
    from PyQt6.QtCore import QLocale
    from PyQt6.QtGui import QTextCursor
    from qfluentwidgets import InfoBar

    from screen_translate.ui.windows.reader_tools import ReadAloudBar
    from screen_translate.ui.windows.reader_window import _ReaderTextPane

    pane = _ReaderTextPane()
    pane.set_blocks(0, [(0, "One. Two. Three.", "p")])
    bar = ReadAloudBar(pane)
    speaker = Mock()
    speaker.availableLocales.return_value = [QLocale("en_US")]
    bar.speaker = speaker
    cursor = pane.textCursor()
    cursor.setPosition(5)
    cursor.setPosition(16, QTextCursor.MoveMode.KeepAnchor)
    pane.setTextCursor(cursor)
    bar.start(pane, 0, "en")
    speaker.say.assert_called_once_with("Two.")
    bar.volume.setValue(41)
    speaker.setVolume.assert_called_with(0.41)
    bar.mute.click()
    speaker.setVolume.assert_called_with(0.0)
    assert not bar.activity.isHidden() and "Preparing" in bar.status.text()
    bar._state_changed(speaker.State.Speaking)
    assert "Playing" in bar.status.text()
    assert pane.extraSelections()[0].cursor.selectedText() == "Two."
    bar.speed.setCurrentIndex(4)
    bar._state_changed(speaker.State.Ready)
    app.processEvents()
    speaker.say.assert_called_with("Three.")
    speaker.setRate.assert_called_with(0.5)
    bar.stop_btn.click()
    assert not pane.extraSelections()
    assert not bar.queue and bar.play.isEnabled() and bar.activity.isHidden()
    warn = Mock()
    monkeypatch.setattr(InfoBar, "warning", warn)
    bar.start(pane, 0, "ja")
    assert warn.called and not bar.queue
    pane.close()


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_voice_settings_and_saved_playback(app, tmp_path: Path, monkeypatch, theme: Theme) -> None:
    from PyQt6.QtWidgets import QWidget

    from screen_translate.ui.windows import reader_tools
    from screen_translate.ui.windows.reader_window import _ReaderTextPane

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    settings.set("reader_library_dir", str(tmp_path))
    monkeypatch.setattr(reader_tools, "local_voices", lambda: [("en-US", "English demo")])
    old = qconfig.theme
    setTheme(theme, save=False, lazy=False)
    parent = QWidget()
    try:
        dialog = reader_tools.SpeechSettings(settings, parent)
        dialog.show()
        assert not dialog.storage.currentIndex()
        dialog.storage.setCurrentIndex(1)
        _finish_qt_jobs(app)
        assert dialog.voice.count() == 2
        dialog.voice.setCurrentIndex(1)
        assert not dialog.grab().isNull()
        dialog.save_btn.click()
        assert settings.get("reader_speech_voice") == "en-US|English demo"
        assert settings.get("reader_speech_service") == "local"
        pane = _ReaderTextPane(parent=parent)
        pane.set_blocks(0, [(1, "A lighthouse.", "p")])
        bar = reader_tools.ReadAloudBar(parent, settings)
        player = Mock()
        bar.audio = player
        render = Mock(return_value=tmp_path / "demo.wav")
        monkeypatch.setattr(reader_tools, "render_audio", render)
        bar.start(pane, 0, "en")
        _finish_qt_jobs(app)
        render.assert_called_once_with(tmp_path / "speech", "A lighthouse.", "English demo")
        player.play.assert_called_once()
        bar.volume.setValue(24)
        player.audioOutput().setVolume.assert_called_with(0.24)
        bar._audio_state(player.PlaybackState.PlayingState)
        assert "Playing" in bar.status.text()
        bar.stop()
        assert bar.activity.isHidden()
        bar.start(pane, 0, "en")
        bar.stop()
        _finish_qt_jobs(app)
        player.play.assert_called_once()
    finally:
        parent.close()
        setTheme(old, save=False, lazy=False)


def test_reader_saved_card_id_including_duplicates(app, tmp_path: Path, monkeypatch) -> None:
    from PyQt6.QtWidgets import QWidget

    from screen_translate.core.anki import load_collection_cards

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    main = Mock()
    main.controller.settings = settings
    main.isVisible.return_value = False
    main._anki_host.itemAt.return_value = None
    parent = QWidget()
    monkeypatch.setattr("screen_translate.ui.pages.main_window.edit_flashcard", lambda _, draft, **kw: draft)
    saved: list[str] = []
    for _ in range(2):
        assert MainWindow.save_translation_for_review(main, parent, "faro", "lighthouse", on_card_saved=saved.append)
    card, = load_collection_cards(settings)
    assert saved == [card.id, card.id]
    parent.close()


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_fluent_reader_window_geometry_states_titlebar_and_themes(
    app, monkeypatch, tmp_path: Path, theme: Theme
) -> None:
    import time as time_mod

    from PyQt6.QtCore import QCoreApplication, QRect, QSize
    from PyQt6.QtGui import QResizeEvent
    from qfluentwidgets import FluentWidget

    from screen_translate.ui.window_geometry import fit_window
    from screen_translate.ui.windows.reader_window import ReaderWindow

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)

    old_theme = qconfig.theme
    setTheme(theme, save=False, lazy=False)

    s = SettingsManager()
    s.set("reader_window_size", "720x500")
    s.set("reader_window_state", "normal")
    ctrl = AppController(s)
    page = ReaderPage(ctrl)
    pdf_a = _make_sample_pdf(tmp_path / "Very Long Book Title That Should Be Elided On Narrow Windows.pdf")
    pdf_b = _make_sample_pdf(tmp_path / "Second Book.pdf")
    book_a, book_b = page.import_paths([pdf_a, pdf_b], storage_mode="copy")

    # Simulate early resizeEvent during FluentWidget.__init__ before ReaderWindow attributes exist
    errors: list[tuple[object, ...]] = []
    monkeypatch.setattr(sys, "excepthook", lambda *exc: errors.append(exc))
    orig_fw_init = FluentWidget.__init__

    def init_with_early_resize(self_w, parent=None) -> None:
        orig_fw_init(self_w, parent=parent)
        QCoreApplication.sendEvent(self_w, QResizeEvent(self_w.size(), QSize()))

    monkeypatch.setattr(FluentWidget, "__init__", init_with_early_resize)

    try:
        # 1. Normal restoration + title bar drag region & elision + offscreen fit_window fallback
        win_a = page.open_book(book_a.id)
        win_b = page.open_book(book_b.id)
        assert isinstance(win_a, ReaderWindow) and isinstance(win_b, ReaderWindow)
        assert not errors
        win_a.show()
        win_b.show()
        app.processEvents()
        assert win_a.size() == QSize(720, 500)
        assert win_a.titleBar is win_a._reader_title_bar
        assert not win_a.grab().isNull()

        # Check title bar drag region and title elision at narrow width
        win_a.resize(560, 480)
        app.processEvents()
        btn_center = win_a._reader_title_bar.settings_btn.geometry().center()
        assert not win_a._reader_title_bar._isDragRegion(btn_center)
        assert win_a._reader_title_bar._isDragRegion(QPoint(win_a._reader_title_bar.width() // 2, 10))
        assert "…" in win_a._reader_title_bar.titleLabel.text() or (
            win_a._reader_title_bar.titleLabel.width() < win_a._reader_title_bar.settings_btn.x()
        )

        # Monitor removal / screen() is None fallback in fit_window
        monkeypatch.setattr(win_b, "screen", lambda: None)
        fit_window(win_b, QSize(1200, 900))
        assert win_b.width() <= 768 and win_b.height() <= 736
        win_b.move(QRect(9000, 9000, 400, 400).topLeft())
        fit_window(win_b, QSize(700, 520))

        # Live theme switch updates Fluent background immediately
        other_theme = Theme.LIGHT if theme == Theme.DARK else Theme.DARK
        setTheme(other_theme, save=False, lazy=False)
        app.processEvents()
        expected_bg = "#f9f9f9" if other_theme == Theme.LIGHT else "#202020"
        assert win_a.backgroundColor.name().lower() == expected_bg

        # Resize normal to 680x480 then close -> persisted as normal 680x480
        win_b.close()
        app.processEvents()
        win_a.resize(680, 480)
        app.processEvents()
        win_a.close()
        app.processEvents()
        assert s.get("reader_window_state") == "normal"
        assert s.get("reader_window_size") == "680x480"

        # 2. Maximized restoration preserves normal size (does not overwrite 680x480)
        s.set("reader_window_state", "maximized")
        win_max = page.open_book(book_a.id)
        assert win_max is not None
        win_max.show()
        app.processEvents()
        assert win_max.isMaximized()
        win_max.close()
        app.processEvents()
        assert s.get("reader_window_state") == "maximized"
        assert s.get("reader_window_size") == "680x480"

        # 3. Fullscreen restoration + close mid-background-render
        s.set("reader_window_state", "fullscreen")
        win_fs = page.open_book(book_a.id)
        assert win_fs is not None
        win_fs.pdf_canvas_scroll._render_worker_fn = lambda *_a: (time_mod.sleep(0.05), None)[1]
        win_fs.show()
        app.processEvents()
        assert win_fs.isFullScreen()
        win_fs.pdf_canvas_scroll._schedule_page_render(0, 400)
        win_fs.close()
        app.processEvents()
        _finish_qt_jobs(app)
        assert s.get("reader_window_state") == "fullscreen"
        assert s.get("reader_window_size") == "680x480"
    finally:
        page.shutdown()
        page.close()
        ctrl.shutdown()
        app.processEvents()
        setTheme(old_theme, save=False, lazy=False)


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_reader_responsive_toolbar_overflow_and_status_bar(
    app, monkeypatch, tmp_path: Path, theme: Theme
) -> None:
    from screen_translate.core.reader import ReaderSession

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)

    old_theme = qconfig.theme
    setTheme(theme, save=False, lazy=False)

    s = SettingsManager()
    ctrl = AppController(s)
    mock_backend = Mock()
    mock_backend.name = "MockTranslator"
    mock_backend.translate.side_effect = lambda txt, _s, _d: "\n".join(
        ln if ln.startswith("[[[ST_BLK_") else (f"[TR] {ln}" if ln else "")
        for ln in txt.splitlines()
    )
    ctrl._backends = {"MockTranslator": mock_backend}
    ctrl._active_backend_name = "MockTranslator"

    page = ReaderPage(ctrl)
    pdf_path = _make_sample_pdf(tmp_path / "responsive_toolbar.pdf")
    book, = page.import_paths([pdf_path], storage_mode="copy")

    win = page.open_book(book.id)
    assert win is not None
    try:
        # Wide window: all controls visible directly on toolbar
        win.resize(1280, 800)
        win.show()
        app.processEvents()
        assert not win._overflowed_controls
        assert win.dict_btn.isVisible()
        assert win.paper_combo.isVisible()
        assert win.cards_btn.isVisible()
        assert win.status_bar.isVisible()
        assert "Page 1 / 2" in win.status_location_lbl.text()
        assert win.status_translation_lbl.text() == "Untranslated"
        assert "Estimating" in win.status_eta_lbl.text()

        # Check accessible names & tooltips on key toolbar controls
        for w in (
            win.toc_btn,
            win.prev_btn,
            win.next_btn,
            win.search_btn,
            win.bookmark_btn,
            win.toolbar_overflow_btn,
            win.cards_btn,
            win.notes_btn,
        ):
            assert w.accessibleName()
            assert w.toolTip()

        # Narrow window with both sidebars open: lower-priority controls overflow without clipping
        win.toc_btn.setChecked(True)
        win.notes_btn.setChecked(True)
        win.resize(560, 500)
        app.processEvents()
        assert win.width() <= 580
        assert win.toolbar_overflow_btn.isVisible()
        assert win.toolbar_overflow_btn.geometry().right() <= win.toolbar_host.width()
        assert len(win._overflowed_controls) >= 4
        assert not win.dict_btn.isVisible()
        assert min(win.workspace.sizes()) > 0
        assert win.workspace.sizes()[1] >= 75
        assert not win.grab().isNull()

        win.resize(720, 500)
        app.processEvents()
        assert win.workspace.sizes()[1] >= 180

        win.resize(560, 500)
        app.processEvents()

        # Overflow menu includes overflowed toggle actions with synced state and works when triggered
        orig_dict = win.dict_btn.isChecked()

        def click_dict_action(menu, _pos):
            act = next(a for a in menu.actions() if a.text() == "Dictionary lookup")
            assert act.isCheckable() and act.isChecked() == orig_dict
            act.trigger()
            return act

        with monkeypatch.context() as patch:
            patch.setattr("PyQt6.QtWidgets.QMenu.exec", click_dict_action)
            win._show_toolbar_overflow_menu()
        assert win.dict_btn.isChecked() != orig_dict

        # Translate current page -> status bar reflects Translated state
        win._apply_view_mode("side_by_side")
        win.translate_page_btn.click()
        _finish_qt_jobs(app)
        assert "Translated" in win.status_translation_lbl.text()

        # Once enough reading pace exists, ETA becomes concrete
        page.store.record_session(ReaderSession.create(book.id, 120, 2))
        win._update_status_bar()
        assert "left" in win.status_eta_lbl.text() and "Estimating" not in win.status_eta_lbl.text()

        # Toggle status bar off via window and back on via ReaderPage settings switch
        win.set_status_bar_visible(False)
        assert not win.status_bar.isVisible()
        assert s.get("reader_status_bar_visible") is False
        page.status_bar_chk.setChecked(True)
        assert win.status_bar.isVisible()
        assert s.get("reader_status_bar_visible") is True

        # Ribbon-style collapsible Row 2 setting syncs live & expands on hover
        assert win.toolbar_row2_widget.isVisible() and not win.toolbar_ribbon_hint.isVisible()
        page.collapsible_row2_chk.setChecked(True)
        assert s.get("reader_collapsible_toolbar_row2") is True
        assert not win.toolbar_row2_widget.isVisible() and win.toolbar_ribbon_hint.isVisible()
        win.expand_toolbar_row2()
        assert win.toolbar_row2_widget.isVisible() and not win.toolbar_ribbon_hint.isVisible()
        win.collapse_toolbar_row2()
        assert not win.toolbar_row2_widget.isVisible() and win.toolbar_ribbon_hint.isVisible()
        win.set_collapsible_toolbar_row2(False)
        assert not page.collapsible_row2_chk.isChecked()
        assert win.toolbar_row2_widget.isVisible() and not win.toolbar_ribbon_hint.isVisible()
    finally:
        page.shutdown()
        page.close()
        ctrl.shutdown()
        app.processEvents()
        setTheme(old_theme, save=False, lazy=False)


def _make_sample_epub(path: Path, chapters: list[tuple[str, str]]) -> Path:
    from ebooklib import epub

    book = epub.EpubBook()
    book.set_identifier("sample-marks-epub")
    book.set_title("Lighthouse Chronicles")
    book.set_language("en")
    book.add_author("Tester")
    items = []
    toc = []
    for idx, (title, body) in enumerate(chapters):
        ch = epub.EpubHtml(title=title, file_name=f"chap_{idx + 1}.xhtml", lang="en")
        paras = "".join(f"<p>{line}</p>" for line in body.splitlines() if line.strip())
        ch.content = f"<html><body><h1>{title}</h1>{paras}</body></html>"
        book.add_item(ch)
        items.append(ch)
        toc.append(ch)
    book.toc = tuple(toc)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = items
    epub.write_epub(str(path), book)
    return path


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_reader_marks_sidebar_categories_filters_actions_and_navigation(
    app, monkeypatch, tmp_path: Path, theme: Theme
) -> None:
    from qfluentwidgets import qconfig

    from screen_translate.core.reader import (
        ReaderBookmark,
        ReaderHighlight,
        ReaderNote,
        TranslatedBlockItem,
        TranslatedUnit,
    )

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)
    monkeypatch.setattr("PyQt6.QtWidgets.QWidget.showMaximized", lambda self: self.show())
    monkeypatch.setattr("PyQt6.QtWidgets.QWidget.showFullScreen", lambda self: self.show())

    old_theme = qconfig.theme
    setTheme(theme, save=False, lazy=False)

    s = SettingsManager()
    s.set("reader_view_mode", "original")
    s.set("reader_target_lang", "fr")
    ctrl = AppController(s)
    page = ReaderPage(ctrl)
    try:
        long_lines = "\n".join(f"Paragraph {n}: obsidian lighthouse beam across dark water." for n in range(1, 24))
        ep_path = _make_sample_epub(
            tmp_path / "lighthouse.epub",
            [
                ("Arrival", f"Aria walked past the obsidian lighthouse before dawn.\n{long_lines}"),
                ("Interlude", "Second chapter calm tide over the stone harbor."),
                ("Beacon", "Third chapter beacon shines bright in mist."),
                ("Interlude", "Fourth chapter duplicate title echoes again."),
            ],
        )
        book, = page.import_paths([ep_path], storage_mode="copy")
        page.store.save_translation(
            TranslatedUnit(
                book_id=book.id,
                unit_index=2,
                target_lang="fr",
                source_blocks=(),
                translated_blocks=(TranslatedBlockItem(index=0, text="Le phare brille fort dans la brume."),),
                engine="Mock",
            )
        )
        page.store.save_translation(
            TranslatedUnit(
                book_id=book.id,
                unit_index=0,
                target_lang="es",
                source_blocks=(),
                translated_blocks=(TranslatedBlockItem(index=0, text="El faro oscuro alumbraba el alba."),),
                engine="Mock",
            )
        )

        win = page.open_book(book.id)
        assert win is not None
        win.resize(1120, 720)
        win.toc_tabs.setCurrentItem("marks")
        win.toc_stack.setCurrentIndex(1)
        app.processEvents()

        # Empty state (0 marks when tested cleanly on MarksPanel) and filter empty state
        win.marks_panel.set_data(bookmarks=[], highlights=[], notes=[], is_pdf=False)
        assert win.marks_panel.tree_stack.currentWidget() is win.marks_panel.empty_widget
        assert not win.marks_panel.clear_filters_btn.isVisible()

        # Add mixed marks across units & languages + duplicate chapter titles + book-level note
        page.store.add_bookmark(ReaderBookmark.create(book.id, 0, scroll_ratio=0.35, label="Dawn walk"))
        hl_orig = page.store.add_highlight(
            ReaderHighlight.create(
                book.id, 0, "obsidian lighthouse", block_index=1, start_offset=20, end_offset=39,
                color="yellow", target_lang="",
            )
        )
        hl_fr = page.store.add_highlight(
            ReaderHighlight.create(
                book.id, 2, "Le phare", block_index=0, start_offset=0, end_offset=8,
                color="blue", target_lang="fr",
            )
        )
        hl_es_missing = page.store.add_highlight(
            ReaderHighlight.create(
                book.id, 0, "passage that no longer exists", block_index=0, start_offset=0, end_offset=29,
                color="pink", target_lang="es",
            )
        )
        hl_dup = page.store.add_highlight(
            ReaderHighlight.create(book.id, 3, "duplicate title", color="green", target_lang="")
        )
        anchored_note = page.store.save_note(
            ReaderNote.create(book.id, "Dup Chapter Note", "Notes on Interlude 4", unit_index=3)
        )
        unanchored_note = page.store.save_note(
            ReaderNote.create(book.id, "Overall Theme", "Lighthouse motif summary", unit_index=-1)
        )
        win._load_notes()
        win._refresh_marks_sidebar()
        app.processEvents()

        # Live category counts & duplicate chapter groups separated cleanly
        assert "Bookmarks (1)" in win.marks_panel.cat_buttons["bookmarks"].text()
        assert "Highlights (4)" in win.marks_panel.cat_buttons["highlights"].text()
        assert win.marks_panel.tree.topLevelItemCount() >= 4
        top_labels = [
            win.marks_panel.tree.topLevelItem(i).text(0)
            for i in range(win.marks_panel.tree.topLevelItemCount())
        ]
        assert any("Ch 4 · Interlude" in lbl for lbl in top_labels)
        assert any("Book Notes" in lbl for lbl in top_labels)

        # Collapse a group, filter/search, edit a mark -> expanded state and filter survive
        first_group = win.marks_panel.tree.topLevelItem(0)
        assert first_group is not None
        first_group.setExpanded(False)
        first_key = first_group.data(0, Qt.ItemDataRole.UserRole)[1]
        assert first_key in win.marks_panel._collapsed_groups

        win.marks_panel.set_filter(category="highlights", color="blue")
        bms, hls, notes = win.marks_panel.filtered_marks()
        assert not bms and not notes and [h.id for h in hls] == [hl_fr.id]
        assert "Highlights (" in win.marks_panel.cat_buttons["highlights"].text()

        # Language-specific filter on pane_combo works and clears cleanly
        win.marks_panel.set_filter(color="", pane="lang:fr")
        _, hls_fr, _ = win.marks_panel.filtered_marks()
        assert [h.id for h in hls_fr] == [hl_fr.id]

        win.marks_panel.set_filter(query="nomatch_xyz")
        assert win.marks_panel.tree_stack.currentWidget() is win.marks_panel.empty_widget
        assert win.marks_panel.clear_filters_btn.isVisible()
        win.marks_panel.clear_filters_btn.click()
        assert win.marks_panel.tree_stack.currentWidget() is win.marks_panel.tree
        assert any(
            win.marks_panel.tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)[1] == first_key
            and not win.marks_panel.tree.topLevelItem(i).isExpanded()
            for i in range(win.marks_panel.tree.topLevelItemCount())
        )

        # Clicking translated highlight while in Original Only switches view & sets temporary emphasis layer
        assert win._view_mode == "original"
        win._jump_to_highlight(hl_fr)
        assert win._view_mode == "side_by_side"
        assert win._current_unit == 2
        assert len(win.translated_pane._layers.get("emphasis", [])) == 1

        # Relocated / altered highlight text handles gracefully without crash
        win._jump_to_highlight(hl_es_missing)
        assert win._current_unit == 0

        # Adding & recoloring & deleting highlight preserves scroll position
        win._jump_to_highlight(hl_orig)
        sb = win.original_pane.verticalScrollBar()
        assert sb is not None
        if sb.maximum() > 0:
            sb.setValue(max(1, min(sb.maximum(), sb.maximum() // 2)))
        scroll_before = sb.value()
        win._on_highlight_requested("green", 0, 1, 0, 9, "Paragraph")
        assert sb.value() == scroll_before

        win.marks_panel.set_filter(category="highlights")
        win._recolor_highlight(hl_orig.id, "pink")
        assert sb.value() == scroll_before
        assert win.marks_panel._category == "highlights"
        assert any(h.color == "pink" for h in page.store.list_highlights(book.id) if h.id == hl_orig.id)

        win._delete_highlight(hl_dup.id)
        assert all(h.id != hl_dup.id for h in page.store.list_highlights(book.id))

        # Bookmark rename + link note to highlight + note switch preserves unsaved edits
        bm0 = page.store.list_bookmarks(book.id)[0]
        win._rename_bookmark(bm0.id, "Renamed Dawn")
        assert page.store.list_bookmarks(book.id)[0].label == "Renamed Dawn"

        win._open_mark_note(anchored_note)
        win.note_editor.setPlainText("Unsaved draft before switching")
        win._open_mark_note(unanchored_note)
        flushed = page.store.get_note(anchored_note.id)
        assert flushed is not None and flushed.content_md == "Unsaved draft before switching"
        assert win._active_note_id == unanchored_note.id

        # Linking note to highlight creates note and clears note_id cleanly if note deleted
        win._link_note_for_highlight(hl_fr)
        hl_linked = next(h for h in page.store.list_highlights(book.id) if h.id == hl_fr.id)
        assert hl_linked.note_id is not None
        win._delete_mark_note(hl_linked.note_id)
        hl_cleared = next(h for h in page.store.list_highlights(book.id) if h.id == hl_fr.id)
        assert hl_cleared.note_id is None
    finally:
        page.shutdown()
        page.close()
        ctrl.shutdown()
        app.processEvents()
        setTheme(old_theme, save=False, lazy=False)


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_reader_scoped_search_expandable_utf16_highlights_and_persistence(
    app, monkeypatch, tmp_path: Path, theme: Theme
) -> None:
    from PyQt6.QtWidgets import QTextEdit
    from qfluentwidgets import qconfig

    from screen_translate.core.reader import (
        BookSearchResult,
        ReaderHighlight,
        TranslatedBlockItem,
        TranslatedUnit,
    )

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)

    old_theme = qconfig.theme
    setTheme(theme, save=False, lazy=False)

    s = SettingsManager()
    s.set("reader_view_mode", "original")
    s.set("reader_target_lang", "fr")
    ctrl = AppController(s)
    page = ReaderPage(ctrl)
    try:
        ep_path = _make_sample_epub(
            tmp_path / "search_ui.epub",
            [
                ("Prologue", "Cafe 🔥 lighthouse stands beside a second lighthouse on the cliff."),
                ("Harbor", "Untranslated middle chapter with fog."),
                ("Epilogue", "Final dawn over quiet waves."),
            ],
        )
        book, = page.import_paths([ep_path], storage_mode="copy")
        page.store.save_translation(
            TranslatedUnit(
                book_id=book.id,
                unit_index=2,
                target_lang="fr",
                source_blocks=(),
                translated_blocks=(TranslatedBlockItem(index=0, text="Le phare de la dernière aube éclaire la mer."),),
                engine="Mock",
            )
        )
        hl_keep = page.store.add_highlight(
            ReaderHighlight.create(
                book.id, 0, "cliff", block_index=1, start_offset=0, end_offset=5, color="blue", target_lang=""
            )
        )

        win = page.open_book(book.id)
        assert win is not None
        win.resize(1120, 720)
        win.show()
        app.processEvents()

        # Non-search layers (persistent highlights + vocab layer) must coexist undisturbed
        win.original_pane.mark_range("vocabulary", 0, 4)
        orig_hl_count = len(win.original_pane._custom_highlights)
        assert orig_hl_count >= 1

        # Ctrl+F opens compact bar (results drawer collapsed); Ctrl+Shift+F expands results drawer
        win._focus_search(expand=False)
        assert win.search_panel.isVisible()
        assert not win.search_panel.is_expanded()
        win._focus_search(expand=True)
        assert win.search_panel.is_expanded()

        # Option toggles persist to SettingsManager
        win.search_panel.scope_combo.setCurrentIndex(win.search_panel.scope_combo.findData("original"))
        win.search_panel.word_btn.setChecked(True)
        assert s.get("reader_search_scope") == "original"
        assert s.get("reader_search_whole_word") is True
        win.search_panel.word_btn.setChecked(False)
        win.search_panel.scope_combo.setCurrentIndex(win.search_panel.scope_combo.findData("both"))

        # Search "lighthouse" (immediately via _run_search -> simulates debounce finish cleanly)
        win.search_edit.setText("lighthouse")
        win._search_debounce_timer.stop()
        win._run_search()
        _finish_qt_jobs(app)

        assert len(win._search_matches) == 2
        assert win.search_panel.results_tree.topLevelItemCount() == 1
        grp = win.search_panel.results_tree.topLevelItem(0)
        assert grp is not None and grp.childCount() == 2

        # Verify UTF-16 offset alignment past supplementary-plane emoji 🔥 (2 UTF-16 code units!)
        sels = win.original_pane._layers.get("search_active", []) + win.original_pane._layers.get("search", [])
        assert len(sels) == 2
        assert all(isinstance(sel, QTextEdit.ExtraSelection) and sel.cursor.selectedText() == "lighthouse" for sel in sels)
        assert win.original_pane._layers.get("vocabulary")
        assert len(win.original_pane._custom_highlights) == orig_hl_count

        # Step to second occurrence in same block and back
        win._on_search_step_or_run(1)
        assert win._search_cursor == 1 and "2 / 2" in win.search_count_lbl.text()

        # Stale result token guard: newer token ignores older completion
        win._search_token += 1
        assert win._search_cursor == 1

        # Search translated scope for "phare" while in Original view -> reveals translated pane
        win.search_panel.scope_combo.setCurrentIndex(win.search_panel.scope_combo.findData("translated"))
        win.search_edit.setText("phare")
        win._search_debounce_timer.stop()
        win._run_search()
        _finish_qt_jobs(app)
        assert len(win._search_matches) == 1
        assert win._view_mode == "side_by_side"
        assert win._current_unit == 2
        assert win.search_panel.results_tree.currentItem() is not None

        # Regex error surfaced in panel cleanly without crash
        win.search_panel.regex_btn.setChecked(True)
        win.search_edit.setText("(a+)+")
        win._search_debounce_timer.stop()
        win._run_search()
        _finish_qt_jobs(app)
        assert isinstance(BookSearchResult([]), BookSearchResult)
        assert win.search_count_lbl.text() == "Error"

        # Escape dismisses search, clears ONLY search layers, keeps persistent highlight + vocab layer
        win._handle_escape_shortcut()
        assert not win.search_panel.isVisible()
        assert not win.original_pane._layers.get("search")
        assert not win.original_pane._layers.get("search_active")
        assert not win.translated_pane._layers.get("search")
        win._jump_to_highlight(hl_keep)
        assert win.original_pane._custom_highlights
    finally:
        page.shutdown()
        page.close()
        ctrl.shutdown()
        app.processEvents()
        setTheme(old_theme, save=False, lazy=False)


@pytest.mark.parametrize("storage_mode", ["sqlite", "legacy_fallback"])
@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_reader_anki_study_sidebar_modes_sm2_sync_and_storage_modes(
    app, monkeypatch, tmp_path: Path, storage_mode: str, theme: Theme
) -> None:
    from datetime import UTC, datetime, timedelta

    from qfluentwidgets import qconfig

    from screen_translate.core.anki import (
        Flashcard,
        load_collection_cards,
        save_collection_cards,
    )
    from screen_translate.ui.pages.anki_page import AnkiPage

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)

    old_theme = qconfig.theme
    setTheme(theme, save=False, lazy=False)

    s = SettingsManager()
    if storage_mode == "legacy_fallback":
        monkeypatch.setattr(settings_module, "_ACTIVE_STORAGE_MODE", "legacy_fallback")
        s._storage_mode = "legacy_fallback"
        s._db = None
        settings_module._set_active_database_context(None, "legacy_fallback")

    ctrl = AppController(s)
    page = ReaderPage(ctrl)
    anki_page = AnkiPage(s)
    try:
        future_due = (datetime.now(UTC) + timedelta(days=5)).isoformat()
        c_due = Flashcard.create(
            "el faro",
            "the lighthouse",
            "nautical",
            deck="Spanish",
            sentence="El faro iluminaba la bahía.",
            image_path=str(tmp_path / "missing_img.png"),
            audio_path=str(tmp_path / "missing_audio.mp3"),
        )
        c_known = Flashcard.create(
            "la ola",
            "the wave",
            deck="Travel",
            study_status="known",
            review_count=3,
            due_at=future_due,
            interval_days=6,
        )
        c_other = Flashcard.create("el puerto", "the harbor", deck="Spanish")
        save_collection_cards(s, [c_due, c_known, c_other])

        ep1 = _make_sample_epub(tmp_path / "book1.epub", [("Ch 1", "El faro iluminaba.")])
        ep2 = _make_sample_epub(tmp_path / "book2.epub", [("Ch 1", "Otro faro.")])
        book1, book2 = page.import_paths([ep1, ep2], storage_mode="copy")
        page.store.link_card(book1.id, c_due.id, 0)
        page.store.link_card(book1.id, c_known.id, 0)
        # Share c_due across two books cleanly
        page.store.link_card(book2.id, c_due.id, 0)

        win = page.open_book(book1.id)
        assert win is not None
        win.resize(1120, 720)
        win.cards_btn.setChecked(True)
        app.processEvents()

        panel = win.cards_panel
        sc = panel.study_card
        assert len(panel.matches) == 2 and not panel.study_mode

        # Browse <-> Study preserves state (source, search, selected card)
        panel.rows.setCurrentRow(1)  # c_known
        panel.set_study_mode(True)
        assert panel.study_mode and sc._card is not None and sc._card.id == c_known.id

        # Due filter filters out future c_known and shows due c_due
        sc.due_btn.setChecked(True)
        assert [c.id for c in panel.study_cards] == [c_due.id]
        assert sc._card is not None and sc._card.id == c_due.id

        # Missing image / audio fallbacks stay safe without crashes
        assert not sc._answer_visible
        assert not sc.again_btn.isEnabled() and not sc.good_btn.isEnabled()
        sc.more_btn.click()
        app.processEvents()
        assert sc._active_menu is not None and sc._active_menu.isVisible()
        assert any("Edit card" in a.text() for a in sc._active_menu.actions())
        sc._active_menu.close()
        app.processEvents()
        sc.reveal_btn.click()
        assert sc._answer_visible
        assert sc.media_fallback_lbl.isVisible() and "not found" in sc.media_fallback_lbl.text()
        assert sc.again_btn.isEnabled() and sc.good_btn.isEnabled()

        # Scoped shortcut guard: typing focus in search/note_editor must NOT trigger Study actions
        panel.search.setFocus()
        sc._on_space_shortcut()
        assert sc._answer_visible  # did not toggle while search had focus

        # Rate Good -> SM-2 persists cleanly and AnkiPage viewer sees exact updated card
        sc.good_btn.click()
        app.processEvents()
        rated_card = next(c for c in load_collection_cards(s) if c.id == c_due.id)
        assert rated_card.review_count == 1
        assert rated_card.study_status == "learning"
        assert rated_card.due_at

        anki_page.refresh_collection()
        viewer_card = next(c for c in anki_page.viewer._cards.cards if c.id == c_due.id)
        assert (viewer_card.review_count, viewer_card.due_at, viewer_card.study_status) == (
            rated_card.review_count,
            rated_card.due_at,
            rated_card.study_status,
        )

        # Turn off due filter & test Shuffle + Find in Anki collection reload
        sc.due_btn.setChecked(False)
        assert len(panel.study_cards) == 2
        sc.shuffle_btn.click()
        assert len(panel.study_cards) == 2

        win._find_card("puerto")
        assert panel.collection and not panel.study_mode
        assert [c.id for c in panel.matches] == [c_other.id]

        # External card deletion mid-session must NOT resurrect card on rating
        panel.browse(False)
        panel.set_study_mode(True)
        save_collection_cards(s, [c_known])  # c_due & c_other removed externally
        panel._active_card_id = c_due.id
        panel._on_study_rated("good")
        assert [c.id for c in load_collection_cards(s)] == [c_known.id]
        assert sc._card is not None and sc._card.id == c_known.id

        # Deleting book2 leaves shared card & book1 link intact
        save_collection_cards(s, [rated_card, c_known])
        page.store.link_card(book1.id, rated_card.id, 0)
        page.store.link_card(book2.id, rated_card.id, 0)
        page.store.delete_book(book2.id)
        assert rated_card.id in page.store.book_cards(book1.id)
        assert any(c.id == rated_card.id for c in load_collection_cards(s))
    finally:
        anki_page.close()
        page.shutdown()
        page.close()
        ctrl.shutdown()
        app.processEvents()
        setTheme(old_theme, save=False, lazy=False)


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_reader_focus_mode_enter_exit_restore_and_close_geometry(
    app, monkeypatch, tmp_path: Path, theme: Theme
) -> None:
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)

    old_theme = qconfig.theme
    setTheme(theme, save=False, lazy=False)

    s = SettingsManager()
    ctrl = AppController(s)
    page = ReaderPage(ctrl)
    try:
        ep = _make_sample_epub(
            tmp_path / "focus.epub",
            [
                ("Chapter One", "\n".join(f"Line {n} of chapter one." for n in range(1, 30))),
                ("Chapter Two", "Second chapter text."),
            ],
        )
        book, = page.import_paths([ep], storage_mode="copy")

        win = page.open_book(book.id)
        assert win is not None
        win.resize(740, 520)
        win.show()
        win.notes_btn.setChecked(True)
        win._left_width = 210
        win._right_width = 250
        win._restore_widths()
        win._set_zoom(1.2)
        app.processEvents()

        # Enter Focus Mode (F11)
        win.toggle_focus_mode()
        app.processEvents()
        assert win._focus_mode
        assert win.isFullScreen()
        assert not win.titleBar.isVisible()
        assert not win.toolbar_host.isVisible()
        assert not win.toc_panel.isVisible()
        assert not win.tools_stack.isVisible()
        assert not win.status_bar.isVisible()
        assert win.focus_progress_pill.isVisible()
        assert "%" in win.focus_pill_lbl.text()

        # Hover reveal / keyboard exit bar
        win.reveal_focus_bar()
        assert win.focus_top_bar.isVisible()
        assert win.focus_exit_btn.isVisible()
        win.hide_focus_bar()
        assert not win.focus_top_bar.isVisible()

        # Opening search inside Focus Mode: first Escape closes search, second exits Focus Mode
        win._focus_search(expand=False)
        assert win.search_panel.isVisible()
        win._handle_escape_shortcut()
        assert not win.search_panel.isVisible()
        assert win._focus_mode
        win._handle_escape_shortcut()
        app.processEvents()

        assert not win._focus_mode
        assert not win.isFullScreen()
        assert (win.width(), win.height()) == (740, 520)
        assert win.titleBar.isVisible()
        assert win.toolbar_host.isVisible()
        assert win.toc_panel.isVisible()
        assert win.notes_btn.isChecked() and win.tools_stack.isVisible()
        assert win.status_bar.isVisible()
        assert not win.focus_top_bar.isVisible()
        assert not win.focus_progress_pill.isVisible()
        assert abs(win._zoom - 1.2) < 0.01

        # Entering Focus Mode from maximized state and closing must preserve pre-focus geometry & state
        win.showMaximized()
        app.processEvents()
        win.enter_focus_mode()
        app.processEvents()
        assert win._focus_mode
        win.close()
        app.processEvents()
        assert s.get("reader_window_state") == "maximized"
        assert s.get("reader_window_size") == "740x520"
    finally:
        page.shutdown()
        page.close()
        ctrl.shutdown()
        app.processEvents()
        setTheme(old_theme, save=False, lazy=False)


def test_reader_restores_view_mode_and_scroll_position_in_translated_mode(
    app, monkeypatch, tmp_path: Path
) -> None:
    """Reopening a book restores its last active reading tab (e.g. Translated) and scroll position."""
    from ebooklib import epub

    from screen_translate.core.reader import ReaderBlock, TranslatedBlockItem, TranslatedUnit

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)

    epub_path = tmp_path / "long_chapter.epub"
    eb = epub.EpubBook()
    eb.set_identifier("scroll-restore-test")
    eb.set_title("Scroll Restore Test")
    eb.set_language("en")
    paragraphs = "".join(
        f"<p>Paragraph {i}: This is a long enough sentence to force vertical scrolling inside the chapter.</p>"
        for i in range(60)
    )
    ch = epub.EpubHtml(title="Chapter 1", file_name="ch1.xhtml", lang="en")
    ch.set_content(f"<html><body><h1>Chapter 1</h1>{paragraphs}</body></html>")
    eb.add_item(ch)
    eb.toc = (epub.Link("ch1.xhtml", "Chapter 1", "c1"),)
    eb.add_item(epub.EpubNcx())
    eb.add_item(epub.EpubNav())
    eb.spine = [ch]
    epub.write_epub(str(epub_path), eb)

    s = SettingsManager()
    s.set("reader_library_dir", str(tmp_path / "lib"))
    ctrl = AppController(s)
    page = ReaderPage(ctrl)
    try:
        (book,) = page.import_paths([epub_path], storage_mode="link")
        src_blocks = [
            ReaderBlock(index=i, text=f"Original paragraph {i} " * 4, tag="p") for i in range(60)
        ]
        tr_blocks = [
            TranslatedBlockItem(index=i, text=f"Translated paragraph {i} " * 4) for i in range(60)
        ]
        page.store.save_translation(
            TranslatedUnit(
                book_id=book.id,
                unit_index=0,
                target_lang="en",
                engine="MockTranslator",
                source_blocks=src_blocks,
                translated_blocks=tr_blocks,
            )
        )

        win = page.open_book(book.id)
        assert win is not None
        win.resize(760, 420)
        app.processEvents()
        # Brand-new book at start of chapter 1 should not trigger resume indicator
        assert win._resume_info_bar is None

        win._apply_view_mode("translated")
        app.processEvents()
        assert win._view_mode == "translated"
        assert s.get(f"reader_books/{book.id}/view_mode") == "translated"

        win.translated_pane.scroll_to_unit_fraction(0, 0.55)
        app.processEvents()
        sb1 = win.translated_pane.verticalScrollBar()
        assert sb1 is not None and sb1.value() > 0

        win.close()
        app.processEvents()

        saved_book = page.store.get_book(book.id)
        assert saved_book is not None
        assert saved_book.scroll_ratio > 0.3

        win2 = page.open_book(book.id)
        assert win2 is not None
        win2.resize(760, 420)
        app.processEvents()
        win2._apply_initial_scroll_ratio()
        app.processEvents()

        assert win2._view_mode == "translated"
        assert win2.translated_card.isVisible()
        assert not win2.original_card.isVisible()
        sb2 = win2.translated_pane.verticalScrollBar()
        assert sb2 is not None and sb2.value() > 0
        assert win2.translated_pane.unit_scroll_fraction(0) > 0.3
        # Last-read indicator and custom painted bookmark band should be shown
        assert win2._resume_info_bar is not None
        assert win2.translated_pane._last_read_target is not None
        assert win2.translated_pane._last_read_opacity > 0.0

        # Switching from Translated -> Side by Side -> Original on first open must keep scroll position
        win2._apply_view_mode("side_by_side")
        from PyQt6.QtTest import QTest

        QTest.qWait(200)
        app.processEvents()
        assert win2.original_card.isVisible() and win2.translated_card.isVisible()
        assert win2.original_pane.unit_scroll_fraction(0) > 0.3
        assert win2.translated_pane.unit_scroll_fraction(0) > 0.3

        win2._apply_view_mode("original")
        QTest.qWait(200)
        app.processEvents()
        assert win2.original_card.isVisible() and not win2.translated_card.isVisible()
        assert win2.original_pane.unit_scroll_fraction(0) > 0.3

        win2.close()
        app.processEvents()
    finally:
        page.shutdown()
        page.close()
        ctrl.shutdown()
        app.processEvents()


def test_reader_multichapter_epub_translated_to_side_by_side_preserves_position(
    app, monkeypatch, tmp_path: Path
) -> None:
    """Multi-chapter EPUB: clicking Side by Side from Translated keeps exact chapter & paragraph."""
    from ebooklib import epub
    from PyQt6.QtTest import QTest

    from screen_translate.core.reader import ReaderBlock, TranslatedBlockItem, TranslatedUnit

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)

    epub_path = tmp_path / "multi_chapter.epub"
    eb = epub.EpubBook()
    eb.set_identifier("multi-ch-scroll-test")
    eb.set_title("Multi Chapter Scroll Test")
    eb.set_language("en")
    chapters = []
    for c in range(5):
        paragraphs = "".join(
            f"<p>Ch {c + 1} Paragraph {i}: Long enough text to force multi-screen scrolling in chapter {c + 1}.</p>"
            for i in range(90)
        )
        ch = epub.EpubHtml(title=f"Chapter {c + 1}", file_name=f"ch{c + 1}.xhtml", lang="en")
        ch.set_content(f"<html><body><h1>Chapter {c + 1}</h1>{paragraphs}</body></html>")
        eb.add_item(ch)
        chapters.append(ch)
    eb.toc = tuple(epub.Link(f"ch{c + 1}.xhtml", f"Chapter {c + 1}", f"c{c + 1}") for c in range(5))
    eb.add_item(epub.EpubNcx())
    eb.add_item(epub.EpubNav())
    eb.spine = chapters
    epub.write_epub(str(epub_path), eb)

    s = SettingsManager()
    s.set("reader_library_dir", str(tmp_path / "lib"))
    ctrl = AppController(s)
    page = ReaderPage(ctrl)
    try:
        (book,) = page.import_paths([epub_path], storage_mode="link")
        for c in range(5):
            src_blocks = [ReaderBlock(index=i, text=f"Original ch{c + 1} p{i} " * 5, tag="p") for i in range(91)]
            # Chapter 4 intentionally uses shifted block indices to verify ratio fallback when anchor is missing
            tr_blocks = (
                [TranslatedBlockItem(index=i + 1000, text=f"Translated ch{c + 1} p{i} " * 5) for i in range(91)]
                if c == 3
                else [TranslatedBlockItem(index=i, text=f"Translated ch{c + 1} p{i} " * 5) for i in range(91)]
            )
            page.store.save_translation(
                TranslatedUnit(
                    book_id=book.id,
                    unit_index=c,
                    target_lang="en",
                    engine="MockTranslator",
                    source_blocks=src_blocks,
                    translated_blocks=tr_blocks,
                )
            )

        s.set(f"reader_books/{book.id}/view_mode", "translated")
        page.store.update_book_progress(book.id, 2, 0.55, mark_opened=True)

        win = page.open_book(book.id)
        assert win is not None
        win.resize(1100, 620)
        QTest.qWait(200)
        app.processEvents()

        # Verify Translated mode opened on Chapter 3 (unit 2) around 55%
        assert win._view_mode == "translated"
        assert win._current_unit == 2
        orig_u, orig_blk, _ = win.translated_pane.top_anchor()
        assert orig_u == 2 and orig_blk > 30

        # Click Side by Side via segmented widget: hidden original_card.show() must NOT jump to another chapter or top
        win.view_mode_seg.widget("side_by_side").click()
        QTest.qWait(220)
        app.processEvents()
        assert win._current_unit == 2
        assert win.original_pane.top_anchor()[0] == 2
        assert abs(win.original_pane.top_anchor()[1] - orig_blk) <= 5
        assert abs(win.translated_pane.top_anchor()[1] - orig_blk) <= 5
        assert win.original_pane.unit_scroll_fraction(2) > 0.35
        assert win.translated_pane.unit_scroll_fraction(2) > 0.35

        # Switch back to Translated, scroll into Chapter 4 (mismatched block indices), then switch to Side by Side
        win.view_mode_seg.widget("translated").click()
        QTest.qWait(220)
        app.processEvents()
        win._maybe_load_next_unit()
        app.processEvents()
        win.translated_pane.scroll_to_unit_fraction(3, 0.50)
        QTest.qWait(60)
        app.processEvents()
        win.view_mode_seg.widget("side_by_side").click()
        QTest.qWait(220)
        app.processEvents()
        assert win._current_unit == 3
        assert win.original_pane.unit_scroll_fraction(3) > 0.35
        assert win.translated_pane.unit_scroll_fraction(3) > 0.35

        win.close()
        app.processEvents()
    finally:
        page.shutdown()
        page.close()
        ctrl.shutdown()
        app.processEvents()
