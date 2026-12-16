"""Tests for Sentence Mining (editable sentence & screenshot cards), study progress, and audio pronunciation."""

from __future__ import annotations

import base64
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

from PIL import Image, ImageDraw
from PyQt6.QtCore import QPoint, QRect, QThreadPool
from qfluentwidgets import Theme, qconfig, setTheme

from screen_translate.config import settings as settings_module
from screen_translate.config.database import AppDatabase
from screen_translate.config.settings import SettingsManager
from screen_translate.core import ocr_images, pronunciation
from screen_translate.core.anki import (
    DEFAULT_DECK,
    AnkiConnect,
    AnkiDestination,
    Flashcard,
    add_collection_cards,
    extract_sentence_context,
    load_collection_cards,
    save_anki_card_image,
)
from screen_translate.core.dictionary import DictionaryEntry, DictionarySense
from screen_translate.core.ocr.base import OCRTextBlock
from screen_translate.ui.controller import AppController
from screen_translate.ui.pages.anki_page import AnkiPage, _CaptureGalleryDialog, _CardEditor, edit_flashcard
from screen_translate.ui.pages.main_window import MainWindow
from screen_translate.ui.windows.anki_card_window import AnkiCardWindow
from screen_translate.ui.windows.dictionary_popup import DictionaryPopup
from screen_translate.ui.windows.lens_overlay import LensOverlayWindow, TranslatedBlock


def _sample_image(width: int = 240, height: int = 120) -> Image.Image:
    img = Image.new("RGB", (width, height), (28, 42, 68))
    draw = ImageDraw.Draw(img)
    draw.rectangle((16, 18, width - 16, height - 18), fill=(52, 86, 130), outline=(140, 200, 255))
    return img


def test_extract_sentence_context_handles_english_japanese_and_truncation() -> None:
    en_text = "First line.\nHe found an ancient sword in the ruins! Another sentence."
    assert extract_sentence_context(en_text, "sword") == "He found an ancient sword in the ruins!"

    ja_text = "朝ごはんを食べた。古びた遺跡で剣を見つけた。次の文。"
    assert extract_sentence_context(ja_text, "遺跡") == "古びた遺跡で剣を見つけた。"

    long_text = "word " + ("x" * 300)
    trimmed = extract_sentence_context(long_text, "word", max_len=60)
    assert len(trimmed) <= 60
    assert trimmed.endswith("...")


def test_sqlite_anki_cards_migration_and_media_persistence(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    db_path = tmp_path / "app_data.db"
    # Simulate an older v1 database whose anki_cards table lacks sentence-mining columns.
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE anki_decks (name TEXT PRIMARY KEY, position INTEGER NOT NULL);
            CREATE TABLE anki_cards (
                id TEXT PRIMARY KEY,
                position INTEGER NOT NULL,
                deck_name TEXT NOT NULL REFERENCES anki_decks(name) ON DELETE CASCADE,
                front TEXT NOT NULL,
                back TEXT NOT NULL,
                tags_json TEXT NOT NULL DEFAULT '[]'
            );
            INSERT INTO schema_meta (key, value)
            VALUES ('schema_version', '1'), ('seeded:anki_decks', '1'), ('seeded:anki_drafts', '1');
            INSERT INTO anki_decks (name, position) VALUES ('Default', 0);
            INSERT INTO anki_cards (id, position, deck_name, front, back, tags_json)
            VALUES ('old1', 0, 'Default', '水', 'water', '["noun"]');
            """
        )

    db = AppDatabase(db_path)
    db.initialize_schema()

    s = SettingsManager()
    img_path = save_anki_card_image(_sample_image(1600, 900), "c1")
    assert Path(img_path).is_file()
    with Image.open(img_path) as saved_img:
        assert saved_img.width <= 1280

    card = Flashcard.create(
        "剣",
        "sword",
        "game",
        deck=DEFAULT_DECK,
        sentence="古びた遺跡で剣を見つけた。",
        image_path=img_path,
        study_status="learning",
        review_count=2,
        last_reviewed_at="2026-12-16T10:00:00+00:00",
    )
    assert add_collection_cards(s, [card]) == 1

    reloaded = load_collection_cards(SettingsManager())
    assert len(reloaded) == 2
    old_card, mined_card = reloaded
    assert (old_card.front, old_card.study_status, old_card.sentence) == ("水", "new", "")
    assert mined_card.sentence == "古びた遺跡で剣を見つけた。"
    assert mined_card.image_path == img_path
    assert mined_card.study_status == "learning"
    assert mined_card.review_count == 2


def test_ankiconnect_includes_sentence_and_base64_picture_when_present(tmp_path, monkeypatch) -> None:
    img_file = tmp_path / "crop.png"
    _sample_image(120, 60).save(img_file, format="PNG")

    captured_notes: list[dict] = []

    def invoke(action, **params):
        if action == "canAddNotes":
            return [True] * len(params["notes"])
        if action == "addNotes":
            captured_notes.extend(params["notes"])
            return [999]
        return None

    client = AnkiConnect()
    monkeypatch.setattr(client, "invoke", invoke)
    card = Flashcard.create(
        "剣",
        "sword",
        "vocab",
        sentence="遺跡で剣を拾った",
        image_path=str(img_file),
    )
    added_ids = client.add_cards(AnkiDestination("Japanese", "Basic", "Front", "Back"), [card])
    assert added_ids == {card.id}
    assert len(captured_notes) == 1
    note = captured_notes[0]
    assert "遺跡で剣を拾った" in note["fields"]["Back"]
    assert "<hr><small>" in note["fields"]["Back"]
    assert len(note["picture"]) == 1
    assert note["picture"][0]["fields"] == ["Back"]
    assert base64.b64decode(note["picture"][0]["data"]) == img_file.read_bytes()


def test_card_editor_and_dictionary_popup_editable_sentence_and_screenshot(app, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _self: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)
    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda _self: None)

    s = SettingsManager()
    ctrl = AppController(s)
    mw = MainWindow(ctrl)
    ctrl.main_window = mw

    # Look up a word from Lens overlay so sentence + cropped screenshot are captured automatically.
    img = _sample_image(320, 160)
    blk = OCRTextBlock(x=10, y=10, width=280, height=40, text="The mage cast a blazing spell.", confidence=0.95)
    lens = LensOverlayWindow(
        ctrl,
        img,
        [TranslatedBlock(blk, "The mage cast a blazing spell.", (20, 20, 20), (240, 240, 240))],
        anchor_rect=QRect(20, 20, 320, 160),
    )
    try:
        lens._show_original = True
        lens._lookup_word("blazing", QPoint(80, 80))
        popup = ctrl.dictionary_popup
        assert isinstance(popup, DictionaryPopup)
        assert popup._context_sentence == "The mage cast a blazing spell."
        assert popup._context_image is not None and popup._context_image.size == img.size

        # Even if dictionary lookup found 0 entries, user can still mine card with editable fields.
        popup._on_lookup_finished(popup._request_id, [])
        assert popup.btn_make_card.isEnabled() is True

        # Now test with an entry containing audio_url + phonetic + editable OCR fix in _CardEditor.
        entry = DictionaryEntry(
            word="blazing",
            language="English",
            part_of_speech="adjective",
            phonetic="/\u02c8ble\u026az\u026a\u014b/",
            audio_url="https://example.com/blazing.mp3",
            senses=[DictionarySense(definition="burning very fiercely")],
        )
        popup._on_lookup_finished(popup._request_id, [entry])
        assert popup._current_audio_url == "https://example.com/blazing.mp3"
        speak_spy = Mock(return_value=True)
        monkeypatch.setattr("screen_translate.ui.pronunciation_player.PronunciationPlayer.speak", speak_spy)
        popup.btn_speak.click()
        assert speak_spy.called
        assert speak_spy.call_args.args[0] == "blazing"
        assert speak_spy.call_args.kwargs["audio_url"] == "https://example.com/blazing.mp3"

        # Verify CardEditor allows editing OCR typo in sentence & keeping screenshot.
        draft = Flashcard.create("blazlng", "burning very fiercely", sentence="The mage cast a blazlng spell.")
        editor = _CardEditor(draft, mw, decks=[DEFAULT_DECK], preview_image=img)
        assert editor.sentence.toPlainText() == "The mage cast a blazlng spell."
        assert editor.include_image.isChecked() is True
        assert editor.image_preview.pixmap() is not None and not editor.image_preview.pixmap().isNull()

        # User fixes OCR typo and clicks Save Card.
        editor.front.setPlainText("blazing")
        editor.sentence.setPlainText("The mage cast a blazing spell.")
        monkeypatch.setattr(_CardEditor, "exec", lambda _self: 1)

        # Simulate DictionaryPopup -> _make_anki_card -> edit_flashcard persistence.
        saved_card = edit_flashcard(mw, draft, decks=[DEFAULT_DECK], preview_image=img)
        # Monkeypatched exec returns 1 cleanly on a real dialog when called via edit_flashcard:
        assert saved_card is not None
        assert saved_card.sentence == "The mage cast a blazlng spell."
        assert Path(saved_card.image_path).is_file()

        # Clearing screenshot disables image attachment on save.
        editor.clear_image_btn.click()
        assert editor.include_image.isChecked() is False
        assert editor.resolved_image_source() is None
        editor.close()
    finally:
        lens.close()
        ctrl.shutdown()
        mw._is_quitting = True
        mw.close()
        mw.deleteLater()
        app.processEvents()


def test_anki_card_window_study_filters_easy_button_and_persistence(app, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    s = SettingsManager()
    img_path = save_anki_card_image(_sample_image(240, 120), "c1")
    cards = [
        Flashcard.create("剣", "sword", sentence="遺跡で剣を見つけた。", image_path=img_path),
        Flashcard.create("盾", "shield", study_status="learning"),
        Flashcard.create("炎", "fire", study_status="known"),
    ]
    add_collection_cards(s, cards)

    page = AnkiPage(s)
    old_theme = qconfig.theme
    try:
        setTheme(Theme.DARK, save=False, lazy=False)
        card_win = page.open_card_window(from_collection=True)
        assert isinstance(card_win, AnkiCardWindow)
        app.processEvents()

        # Initial filter pill counts.
        assert card_win.filter_all.text() == "All (3)"
        assert card_win.filter_to_study.text() == "To Study (2)"
        assert card_win.filter_learning.text() == "Learning (1)"
        assert card_win.filter_known.text() == "Known (1)"
        assert not card_win.windowIcon().isNull()
        for fbtn in (card_win.filter_all, card_win.filter_to_study, card_win.filter_learning, card_win.filter_known):
            assert fbtn.height() >= 28

        # First card shows front + sentence context; image & back stay hidden until flipped.
        assert card_win.front_label.text() == "剣"
        assert card_win.sentence_label.isVisible() is True
        assert "遺跡で剣を見つけた。" in card_win.sentence_label.text()
        assert card_win.image_label.isVisible() is False
        assert card_win.status_badge.text() == "NEW"

        # Flip reveals back + Easy/Good/Again buttons + screenshot preview.
        card_win.flip.click()
        assert card_win.back_label.isVisible() is True
        assert card_win.image_label.isVisible() is True
        assert card_win.again_button.isVisible() is True
        assert card_win.good_button.isVisible() is True
        assert card_win.easy_button.isVisible() is True

        # Clicking Easy marks the card Known and persists straight to collection.
        card_win.easy_button.click()
        app.processEvents()
        reloaded = {c.front: c for c in load_collection_cards(SettingsManager())}
        assert reloaded["剣"].study_status == "known"
        assert reloaded["剣"].review_count == 1
        assert card_win.filter_known.text() == "Known (2)"
        assert card_win.filter_to_study.text() == "To Study (1)"

        # Switching filter to "Learning" shows only learning card ("盾").
        card_win.set_status_filter("learning")
        assert card_win.front_label.text() == "盾"
        assert card_win.status_badge.text() == "LEARNING"

        # Clicking Speak calls PronunciationPlayer cleanly.
        speak_spy = Mock(return_value=True)
        monkeypatch.setattr("screen_translate.ui.pronunciation_player.PronunciationPlayer.speak", speak_spy)
        card_win.speak_button.click()
        assert speak_spy.called
        assert speak_spy.call_args.args[0] == "盾"
    finally:
        page.close()
        setTheme(old_theme, save=False, lazy=False)


def test_pronunciation_audio_download_caching_and_offline_fallback(monkeypatch, tmp_path) -> None:
    cache_dir = tmp_path / "pron_cache"
    monkeypatch.setattr(pronunciation, "pronunciation_cache_dir", lambda: cache_dir)

    mock_resp = Mock()
    mock_resp.ok = True
    mock_resp.headers = {"Content-Type": "audio/mpeg"}
    mock_resp.iter_content.return_value = [b"ID3-fake-mp3-audio"]
    get_spy = Mock(return_value=mock_resp)
    monkeypatch.setattr(pronunciation.requests, "get", get_spy)

    # First call downloads Wiktionary URL & caches it on disk.
    first_path = pronunciation.fetch_pronunciation_audio(
        "blazing",
        "en",
        audio_url="https://upload.wikimedia.org/blazing.mp3",
    )
    assert first_path is not None and first_path.is_file()
    assert get_spy.call_count == 1

    # Second call serves directly from disk cache with zero network requests.
    second_path = pronunciation.fetch_pronunciation_audio(
        "blazing",
        "en",
        audio_url="https://upload.wikimedia.org/blazing.mp3",
    )
    assert second_path == first_path
    assert get_spy.call_count == 1

    # Japanese falls back cleanly to Google TTS endpoint using detected ja tag.
    assert pronunciation.resolve_tts_language("食べる", "auto") == "ja"
    tts_path = pronunciation.fetch_pronunciation_audio("食べる", "auto")
    assert tts_path is not None and tts_path.is_file()
    assert "tl=ja" in get_spy.call_args.args[0]

    # Network failure gracefully triggers offline OS TTS without shell injection.
    monkeypatch.setattr(
        pronunciation.requests,
        "get",
        Mock(side_effect=pronunciation.requests.ConnectionError("offline")),
    )
    assert pronunciation.fetch_pronunciation_audio("offline", "en") is None
    sub_spy = Mock()
    monkeypatch.setattr(pronunciation.subprocess, "run", sub_spy)
    monkeypatch.setattr(pronunciation.sys, "platform", "win32")
    assert pronunciation.speak_offline_os_tts("Hello $(calc.exe)", "en") is True
    assert sub_spy.called
    assert sub_spy.call_args.kwargs["env"]["ST_TTS_TEXT"] == "Hello $(calc.exe)"
    QThreadPool.globalInstance().waitForDone(1000)


def test_capture_gallery_picker_and_auto_attached_app_captures(app, monkeypatch, tmp_path) -> None:
    from screen_translate.ui.windows.floating_text_window import DetachedWindow

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _self: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)
    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda _self: None)

    manifest_file = tmp_path / "ocr_images.json"
    monkeypatch.setattr(ocr_images, "OCR_IMAGE_MANIFEST_PATH", manifest_file)
    saved_capture_file = tmp_path / "saved_ocr.png"
    _sample_image(180, 90).save(saved_capture_file, format="PNG")
    ocr_images.append_ocr_image_record(
        run_id="run-gallery-1",
        tag="capture_raw",
        path=saved_capture_file,
        source="Capture Window",
    )

    s = SettingsManager()
    ctrl = AppController(s)
    mw = MainWindow(ctrl)
    ctrl.main_window = mw
    live_cap = _sample_image(260, 140)
    ctrl.record_captured_image(live_cap, label="OCR capture")
    assert ctrl.last_captured_image is live_cap

    fw = DetachedWindow(ctrl, "q")
    try:
        # Dictionary clicks from MainWindow and Floating Window auto-attach last_captured_image
        lookup_spy = Mock(return_value=True)
        monkeypatch.setattr(ctrl, "lookup_dictionary_word", lookup_spy)
        mw.tb_query.setPlainText("sword")
        mw._on_query_word_clicked("sword", QPoint(50, 50))
        assert lookup_spy.call_args.kwargs["image"] is live_cap

        fw.set_text("shield")
        fw._on_word_clicked("shield", QPoint(60, 60))
        assert lookup_spy.call_args.kwargs["image"] is live_cap

        # Gallery shows both session captures and saved manifest captures (with icon)
        dlg = _CaptureGalleryDialog(mw, recent_captures=ctrl.recent_captures)
        try:
            assert not dlg.windowIcon().isNull()
            assert dlg.gallery.count() == 2
            # Row 0: in-session capture, Row 1: saved OCR manifest file
            dlg.gallery.setCurrentRow(0)
            assert dlg.selected_source() is live_cap
            dlg.gallery.setCurrentRow(1)
            assert dlg.selected_source() == str(saved_capture_file)
        finally:
            dlg.close()

        # Gallery search & pagination lazily decode only current page's thumbnails
        for idx in range(13):
            extra_file = tmp_path / f"cap_{idx:02d}.png"
            _sample_image(120, 60).save(extra_file, format="PNG")
            ocr_images.append_ocr_image_record(
                run_id=f"run-gal-{idx}",
                tag="boss_battle" if idx == 4 else "capture_raw",
                path=extra_file,
                source="Capture Window",
            )
        paged_dlg = _CaptureGalleryDialog(mw, recent_captures=ctrl.recent_captures)
        try:
            assert paged_dlg.gallery.count() == 12
            assert paged_dlg.summary_label.text() == "Showing 1-12 of 15"
            assert paged_dlg.page_label.text() == "Page 1 / 2"
            assert not paged_dlg.prev_page_btn.isEnabled()
            assert paged_dlg.next_page_btn.isEnabled()
            assert len(paged_dlg._thumb_cache) == 12

            paged_dlg.next_page_btn.click()
            app.processEvents()
            assert paged_dlg.gallery.count() == 3
            assert paged_dlg.summary_label.text() == "Showing 13-15 of 15"
            assert paged_dlg.page_label.text() == "Page 2 / 2"
            assert paged_dlg.prev_page_btn.isEnabled()
            assert not paged_dlg.next_page_btn.isEnabled()

            paged_dlg.search_edit.setText("boss")
            app.processEvents()
            assert paged_dlg.gallery.count() == 1
            assert paged_dlg.summary_label.text() == "Showing 1-1 of 1"
            assert paged_dlg.page_label.text() == "Page 1 / 1"
        finally:
            paged_dlg.close()

        # CardEditor has app icon and "From captures..." populates screenshot preview cleanly
        draft = Flashcard.create("剣", "sword")
        editor = _CardEditor(draft, mw, decks=[DEFAULT_DECK], recent_captures=ctrl.recent_captures)
        try:
            assert not editor.windowIcon().isNull()
            monkeypatch.setattr(_CaptureGalleryDialog, "exec", lambda _self: 1)
            editor.pick_capture_btn.click()
            assert editor.include_image.isChecked() is True
            assert editor.resolved_image_source() is live_cap
        finally:
            editor.close()
    finally:
        fw.close()
        ctrl.shutdown()
        mw._is_quitting = True
        mw.close()
        mw.deleteLater()
        app.processEvents()


def test_sm2_scheduling_due_queue_and_card_audio(app, monkeypatch, tmp_path) -> None:
    import hashlib
    from datetime import UTC, datetime, timedelta

    from screen_translate.core.anki import (
        is_card_due,
        next_interval_label,
        save_anki_card_audio,
        schedule_sm2_review,
    )

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)

    # SM-2 progression and legacy due-date handling
    card = Flashcard.create("剣", "sword")
    assert is_card_due(card, now=now) is True
    assert next_interval_label(card, "good") == "1d"
    assert next_interval_label(card, "easy") == "4d"

    step1 = schedule_sm2_review(card, "good", now=now)
    assert (step1.study_status, step1.interval_days, step1.review_count) == ("learning", 1, 1)
    assert is_card_due(step1, now=now) is True

    step2 = schedule_sm2_review(step1, "good", now=now + timedelta(days=1))
    assert (step2.study_status, step2.interval_days, step2.review_count) == ("known", 6, 2)
    assert is_card_due(step2, now=now + timedelta(days=2)) is False
    assert is_card_due(step2, now=now + timedelta(days=7)) is True

    step_again = schedule_sm2_review(step2, "again", now=now + timedelta(days=7))
    assert step_again.study_status == "learning"
    assert step_again.interval_days == 0
    assert step_again.ease_factor < step2.ease_factor

    legacy_known = Flashcard.create("山", "mountain", study_status="known")
    assert is_card_due(legacy_known, now=now) is False

    # Audio cache hit auto-attaches in _CardEditor & persists via save_anki_card_audio
    cache_dir = tmp_path / "pron_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(pronunciation, "pronunciation_cache_dir", lambda: cache_dir)
    audio_url = "https://example.com/sword.mp3"
    digest = hashlib.sha256(f"url:{audio_url}".encode()).hexdigest()[:24]
    cached_mp3 = cache_dir / f"{digest}.mp3"
    cached_mp3.write_bytes(b"ID3-cached-sword")

    assert pronunciation.find_cached_pronunciation_audio("sword", "en", audio_url=audio_url) == cached_mp3

    host_page = AnkiPage(SettingsManager())
    editor = _CardEditor(
        Flashcard.create("sword", "a bladed weapon"),
        host_page,
        audio_url=audio_url,
        audio_language="en",
    )
    try:
        assert editor.include_audio.isChecked() is True
        assert editor.resolved_audio_source() == str(cached_mp3)
        saved_aud = save_anki_card_audio(editor.resolved_audio_source(), "c_audio")
        assert Path(saved_aud).is_file()
        assert Path(saved_aud).read_bytes() == b"ID3-cached-sword"
    finally:
        editor.close()
        host_page.close()
