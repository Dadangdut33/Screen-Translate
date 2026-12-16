"""Tests for multilingual dictionary lookup, DictionaryTextEdit, and DictionaryPopup."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from PyQt6.QtCore import QPoint, QPointF, QRect, Qt, QThreadPool
from PyQt6.QtGui import QKeyEvent, QMouseEvent
from PyQt6.QtTest import QTest

from screen_translate.core import dictionary as dict_mod
from screen_translate.core.dictionary import (
    DictionaryEntry,
    DictionarySense,
    clean_lookup_word,
    clear_dictionary_cache,
    detect_word_language,
    join_selected_words,
    lookup_dictionary,
    normalize_dict_lang,
    segment_word_at_index,
    split_text_tokens,
)
from screen_translate.ui.widgets.dictionary_text_edit import DictionaryTextEdit
from screen_translate.ui.windows.dictionary_popup import DictionaryPopup


def test_clean_lookup_word_and_normalize_lang():
    assert clean_lookup_word("  «Hello,»  ") == "Hello"
    assert clean_lookup_word("「猫」。") == "猫"
    assert clean_lookup_word("...") == ""
    assert normalize_dict_lang("zh-CN") == "zh"
    assert normalize_dict_lang("en-US") == "en"
    assert normalize_dict_lang("auto") == "auto"

    # Japanese Kanji, Hiragana & Katakana script-run segmentation
    ja = "日本語を勉強してコーヒーを飲む"
    seg_kanji = segment_word_at_index(ja, 1)
    assert seg_kanji is not None and seg_kanji[0] == "日本語"
    seg_study = segment_word_at_index(ja, 4)
    assert seg_study is not None and seg_study[0] == "勉強"
    seg_kata = segment_word_at_index(ja, 9)
    assert seg_kata is not None and seg_kata[0] == "コーヒー"

    # Full Hiragana words (e.g. こんにちは, 5 chars) must not be sliced
    greeting = "こんにちは、みんな"
    for idx in range(5):
        seg_hello = segment_word_at_index(greeting, idx)
        assert seg_hello is not None and seg_hello[0] == "こんにちは"
    seg_everyone = segment_word_at_index(greeting, 7)
    assert seg_everyone is not None and seg_everyone[0] == "みんな"

    # Mixed Kanji+Hiragana glued Japanese sentence (皆さんおはようございます)
    morning = "皆さんおはようございます"
    seg_minasan = segment_word_at_index(morning, 0)
    assert seg_minasan is not None and seg_minasan == ("皆さん", 0, 3)
    for idx in range(3, len(morning)):
        seg_ohayou = segment_word_at_index(morning, idx)
        assert seg_ohayou == ("おはようございます", 3, 12)

    # Inflected verb and progressive forms merge into one clickable span with base lookup form
    ate = segment_word_at_index("食べました", 0)
    assert ate == ("食べる", 0, 5)
    assert dict_mod._tokenize_line_cached("食べました")[0][0] == "食べました"
    watching = segment_word_at_index("見ています", 2)
    assert watching == ("見る", 0, 5)
    assert dict_mod._tokenize_line_cached("見ています")[0][0] == "見ています"

    # Chinese sentence via BudouX
    zh = "今天天气很好"
    seg_today = segment_word_at_index(zh, 0)
    assert seg_today is not None and seg_today[0] == "今天"
    seg_weather = segment_word_at_index(zh, 2)
    assert seg_weather is not None and seg_weather[0] == "天气"


def test_lookup_dictionary_freedict_jisho_wiktionary_and_cache(monkeypatch):
    clear_dictionary_cache()

    def fake_get(url: str, **_kwargs):
        resp = Mock()
        if "jisho.org" in url:
            resp.ok = True
            resp.json.return_value = {
                "data": [
                    {
                        "japanese": [{"word": "猫", "reading": "ねこ"}],
                        "jlpt": ["jlpt-n5"],
                        "senses": [
                            {"english_definitions": ["cat"], "parts_of_speech": ["Noun"]}
                        ],
                    }
                ]
            }
            return resp
        if "freedictionaryapi.com/api/v1/entries/en/hello" in url:
            resp.ok = True
            resp.json.return_value = {
                "word": "hello",
                "entries": [
                    {
                        "language": {"code": "en", "name": "English"},
                        "partOfSpeech": "interjection",
                        "pronunciations": [{"type": "ipa", "text": "/h\u0259\u02c8lo\u028a/"}],
                        "senses": [
                            {
                                "definition": "A greeting.",
                                "examples": ["Hello, world!"],
                                "synonyms": ["hi"],
                            }
                        ],
                    }
                ],
            }
            return resp
        if "en.wiktionary.org/api/rest_v1/page/definition/makan" in url:
            resp.ok = True
            resp.json.return_value = {
                "id": [
                    {
                        "partOfSpeech": "Verb",
                        "language": "Indonesian",
                        "definitions": [{"definition": "to <i>eat</i>", "examples": []}],
                    }
                ]
            }
            return resp
        resp.ok = False
        return resp

    get_spy = Mock(side_effect=fake_get)
    monkeypatch.setattr(dict_mod.requests, "get", get_spy)

    # 1. English via FreeDictionaryAPI
    en_entries = lookup_dictionary("Hello!", "en")
    assert len(en_entries) == 1
    assert en_entries[0].word == "hello"
    assert en_entries[0].phonetic == "/h\u0259\u02c8lo\u028a/"
    assert en_entries[0].senses[0].definition == "A greeting."

    # Cached second call makes no extra HTTP request
    calls_before = get_spy.call_count
    assert len(lookup_dictionary("hello", "en")) == 1
    assert get_spy.call_count == calls_before

    # 2. Japanese via Jisho.org
    ja_entries = lookup_dictionary("猫", "ja")
    assert len(ja_entries) == 1
    assert ja_entries[0].phonetic == "ねこ"
    assert "cat" in ja_entries[0].senses[0].definition

    # 3. Auto fallback via Wikimedia Wiktionary REST API
    id_entries = lookup_dictionary("makan", "auto")
    assert len(id_entries) == 1
    assert id_entries[0].language == "Indonesian"
    assert id_entries[0].senses[0].definition == "to eat"


def test_dictionary_text_edit_hover_underline_and_click_modes(app):
    editor = DictionaryTextEdit()
    editor.resize(400, 140)
    editor.setPlainText("Hello world")
    editor.show()
    app.processEvents()

    clicked: list[str] = []
    editor.word_clicked.connect(lambda w, _pos: clicked.append(w))

    # Find viewport center of the word "Hello"
    cursor = editor.textCursor()
    cursor.setPosition(2)
    rect = editor.cursorRect(cursor)
    pt = rect.center()
    global_pt = editor.viewport().mapToGlobal(pt)

    # Hover mode ON -> mouse move underlines word, single click emits word_clicked
    move_ev = QMouseEvent(
        QMouseEvent.Type.MouseMove,
        QPointF(pt),
        QPointF(global_pt),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    editor.mouseMoveEvent(move_ev)
    assert len(editor.extraSelections()) == 1

    press_ev = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPointF(pt),
        QPointF(global_pt),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    rel_ev = QMouseEvent(
        QMouseEvent.Type.MouseButtonRelease,
        QPointF(pt),
        QPointF(global_pt),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    # Quick click without holding does NOT trigger dictionary lookup
    editor.mousePressEvent(press_ev)
    assert editor._hold_timer.isActive()
    editor.mouseReleaseEvent(rel_ev)
    assert not editor._hold_timer.isActive()
    assert clicked == []

    # Click-and-hold animates progress, paints cleanly, and emits word_clicked once held
    editor.mousePressEvent(press_ev)
    QTest.qWait(120)
    app.processEvents()
    assert 0.0 < editor._hold_progress < 1.0
    assert not editor.grab().isNull()
    QTest.qWait(340)
    app.processEvents()
    editor.mouseReleaseEvent(rel_ev)
    assert clicked == ["Hello"]

    # Highlighting/blocking a custom span and click-holding inside it looks up the blocked text
    sel_cur = editor.textCursor()
    sel_cur.setPosition(3)
    sel_cur.setPosition(8, sel_cur.MoveMode.KeepAnchor)  # "lo wo"
    editor.setTextCursor(sel_cur)
    sel_check_cur = editor.textCursor()
    sel_check_cur.setPosition(5)
    sel_pt = editor.cursorRect(sel_check_cur).center()
    sel_global_pt = editor.viewport().mapToGlobal(sel_pt)
    sel_press = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPointF(sel_pt),
        QPointF(sel_global_pt),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    sel_rel = QMouseEvent(
        QMouseEvent.Type.MouseButtonRelease,
        QPointF(sel_pt),
        QPointF(sel_global_pt),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    editor.mousePressEvent(sel_press)
    assert editor._hold_preserved_selection is True
    assert editor.textCursor().selectedText() == "lo wo"
    QTest.qWait(440)
    app.processEvents()
    editor.mouseReleaseEvent(sel_rel)
    assert clicked == ["Hello", "lo wo"]
    sel_clear = editor.textCursor()
    sel_clear.clearSelection()
    editor.setTextCursor(sel_clear)

    # Hover mode OFF -> plain hold does NOT emit, Ctrl+Hold DOES emit
    editor.set_dictionary_hover_mode(False)
    assert len(editor.extraSelections()) == 0
    editor.mousePressEvent(press_ev)
    QTest.qWait(440)
    app.processEvents()
    editor.mouseReleaseEvent(rel_ev)
    assert clicked == ["Hello", "lo wo"]

    ctrl_press = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPointF(pt),
        QPointF(global_pt),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.ControlModifier,
    )
    ctrl_rel = QMouseEvent(
        QMouseEvent.Type.MouseButtonRelease,
        QPointF(pt),
        QPointF(global_pt),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.ControlModifier,
    )
    editor.mousePressEvent(ctrl_press)
    QTest.qWait(440)
    app.processEvents()
    editor.mouseReleaseEvent(ctrl_rel)
    assert clicked == ["Hello", "lo wo", "Hello"]

    editor.close()
    editor.deleteLater()
    app.processEvents()


def test_dictionary_popup_displays_entries(app, monkeypatch):
    stub_entry = DictionaryEntry(
        word="hello",
        language="English",
        part_of_speech="interjection",
        phonetic="/h\u0259\u02c8lo\u028a/",
        senses=[DictionarySense(definition="A common greeting.", examples=["Hello there!"])],
        synonyms=["hi", "hey"],
        source_name="Wiktionary",
        source_url="https://en.wiktionary.org/wiki/hello",
    )
    monkeypatch.setattr(
        "screen_translate.ui.windows.dictionary_popup.lookup_dictionary",
        lambda *_a, **_kw: [stub_entry],
    )

    ctrl = SimpleNamespace(settings=SimpleNamespace(get=lambda _k, d=None: d), main_window=Mock())
    popup = DictionaryPopup(ctrl)
    try:
        popup.lookup("hello", language="en", anchor_pos=QPoint(120, 120))
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()

        assert popup.lbl_word.text() == "hello"
        assert popup.lbl_phonetic.text() == "/h\u0259\u02c8lo\u028a/"
        assert "English" in popup.lbl_subtitle.text()
        assert len(popup._entries) == 1
        popup.btn_make_card.click()
        ctrl.main_window.save_translation_for_review.assert_called_once_with(
            popup, "hello", "A common greeting.", as_card=True,
        )
    finally:
        popup.close()
        popup.deleteLater()
        app.processEvents()


def test_native_wiktionary_lookup_and_popup_translate_toggle(app, monkeypatch):
    clear_dictionary_cache()

    def fake_get(url: str, **kwargs):
        resp = Mock()
        params = kwargs.get("params") or {}
        if "id.wiktionary.org/w/api.php" in url and params.get("page") == "makan":
            resp.ok = True
            resp.json.return_value = {
                "parse": {
                    "title": "makan",
                    "text": {
                        "*": (
                            "<ol><li>memasukkan makanan ke dalam mulut<ul><li>Ia sedang makan.</li></ul></li></ol>"
                            "<ol class='references'><li>↑ Catatan kaki</li></ol>"
                        )
                    },
                }
            }
            return resp
        if "freedictionaryapi.com/api/v1/entries/id/langka" in url:
            resp.ok = True
            resp.json.return_value = {
                "word": "langka",
                "entries": [
                    {
                        "language": {"code": "id", "name": "Indonesian"},
                        "partOfSpeech": "adjective",
                        "senses": [{"definition": "rare, scarce"}],
                    }
                ],
            }
            return resp
        resp.ok = False
        return resp

    monkeypatch.setattr(dict_mod.requests, "get", Mock(side_effect=fake_get))

    # Native lookup hits id.wiktionary.org and skips <ol class='references'>
    native_entries = lookup_dictionary("makan", "id", definition_lang="native")
    assert len(native_entries) == 1
    assert native_entries[0].language == "ID"
    assert native_entries[0].source_name == "Wiktionary (ID)"
    assert [s.definition for s in native_entries[0].senses] == [
        "memasukkan makanan ke dalam mulut"
    ]

    # Missing native entry falls back gracefully to FreeDictionaryAPI
    fallback_entries = lookup_dictionary("langka", "id", definition_lang="native")
    assert len(fallback_entries) == 1
    assert fallback_entries[0].senses[0].definition == "rare, scarce"

    # DictionaryPopup Translate button translates on demand, caches, and toggles back
    monkeypatch.setattr(
        "screen_translate.ui.windows.dictionary_popup.lookup_dictionary",
        lambda *_a, **_kw: native_entries,
    )

    class _StubTranslator:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str, str]] = []

        def translate(self, text: str, src: str, tgt: str) -> str:
            self.calls.append((text, src, tgt))
            return "put food into the mouth"

    translator = _StubTranslator()
    ctrl = SimpleNamespace(
        settings=SimpleNamespace(
            get=lambda k, d=None: (
                "native"
                if k == "dictionary_definition_lang"
                else ("en" if k == "targetLang" else d)
            )
        ),
        _backends={"translators-google": translator},
        active_backend_name=lambda: "translators-google",
        available_backend_names=lambda: ["translators-google"],
        normalize_backend_language_code=lambda _e, code: code,
    )

    popup = DictionaryPopup(ctrl)
    try:
        popup.lookup("makan", language="id", anchor_pos=QPoint(100, 100))
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()

        assert popup.btn_translate.isEnabled()
        assert popup.btn_translate.metaObject().className() == "ToggleToolButton"
        assert popup.btn_translate_lang.isEnabled()
        assert popup.btn_translate_lang.currentData() == "en"
        assert not popup._showing_translated
        def_labels = [
            lbl.text()
            for lbl in popup._body.findChildren(type(popup.lbl_word))
            if lbl.objectName() == "DictDefText"
        ]
        assert def_labels == ["1. memasukkan makanan ke dalam mulut"]

        # Click Translate -> translates off the GUI thread & renders translated text
        popup.btn_translate.click()
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()
        assert len(translator.calls) == 1
        assert popup._showing_translated is True
        assert "Translated" in popup.lbl_subtitle.text()
        def_labels_tr = [
            lbl.text()
            for lbl in popup._body.findChildren(type(popup.lbl_word))
            if lbl.objectName() == "DictDefText"
        ]
        assert def_labels_tr == ["1. put food into the mouth"]

        # Toggle off -> back to original without backend call
        popup.btn_translate.click()
        app.processEvents()
        assert popup._showing_translated is False
        def_labels_orig = [
            lbl.text()
            for lbl in popup._body.findChildren(type(popup.lbl_word))
            if lbl.objectName() == "DictDefText"
        ]
        assert def_labels_orig == ["1. memasukkan makanan ke dalam mulut"]

        # Toggle back on -> reuses cached translation without second backend call
        popup.btn_translate.click()
        app.processEvents()
        assert popup._showing_translated is True
        assert len(translator.calls) == 1

        # Changing popup target language while active re-translates to the new language
        ja_idx = popup.btn_translate_lang.findData("ja")
        assert ja_idx >= 0
        popup.btn_translate_lang.setCurrentIndex(ja_idx)
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()
        assert len(translator.calls) == 2
        assert translator.calls[-1][2] == "ja"
        assert "JA" in popup.lbl_subtitle.text()
    finally:
        popup.close()
        popup.deleteLater()
        app.processEvents()


def test_dictionary_settings_have_dedicated_page(app, monkeypatch, tmp_path):
    from qfluentwidgets import SettingCard

    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.ui.controller import AppController
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.pages.settings_page import SettingsPage

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)

    ctrl = AppController(SettingsManager())
    page = SettingsPage(ctrl)
    try:
        general_widget = page._pages.widget(0)
        general_titles = {
            c.titleLabel.text() for c in general_widget.findChildren(SettingCard)
        }
        assert "Use native Wiktionary ({lang}.wiktionary.org)" not in general_titles
        assert "Default dictionary translation language" not in general_titles

        page.open_page("Dictionary")
        app.processEvents()
        dict_widget = page._pages.currentWidget()
        dict_cards = {
            c.titleLabel.text(): c for c in dict_widget.findChildren(SettingCard)
        }
        assert "Dictionary hover mode" in dict_cards
        assert "Use native Wiktionary ({lang}.wiktionary.org)" in dict_cards
        assert "Default dictionary translation language" in dict_cards

        native_card = dict_cards["Use native Wiktionary ({lang}.wiktionary.org)"]
        native_card.switchButton.setChecked(False)
        assert ctrl.settings.get("dictionary_definition_lang") == "english"

        target_card = dict_cards["Default dictionary translation language"]
        combo = target_card.controlWidget
        idx_id = combo.findData("id")
        assert idx_id >= 0
        combo.setCurrentIndex(idx_id)
        assert ctrl.settings.get("dictionary_translate_target") == "id"
    finally:
        page.close()
        page.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_capture_window_hold_to_dictionary_and_drag_cancel(app, monkeypatch, tmp_path):
    from PIL import Image
    from PyQt6.QtCore import QRect
    from PyQt6.QtGui import QMouseEvent

    from screen_translate.config import settings as settings_module
    from screen_translate.config.settings import SettingsManager
    from screen_translate.core.ocr.base import OCRTextBlock
    from screen_translate.ui.controller import AppController
    from screen_translate.ui.ocr_controller import OCRController
    from screen_translate.ui.windows.capture_window import CaptureWindow
    from screen_translate.ui.windows.lens_overlay import TranslatedBlock

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr(OCRController, "refresh_all", lambda self: None)
    ctrl = AppController(SettingsManager())
    ctrl.settings.set("dictionary_hover_mode", True)

    cap = CaptureWindow(ctrl)
    cap._controls_bar.hide()
    img = Image.new("RGB", (240, 120), (30, 30, 30))
    blk = OCRTextBlock(20, 20, 140, 40, "Original")
    win_rect = QRect(120, 120, 240, 120)
    cap.show_lens_result(
        img,
        [TranslatedBlock(blk, "Hello world", (30, 30, 30), (246, 246, 246))],
        original_text="Original",
        translated_text="Hello world",
        anchor_rect=win_rect,
        activate=False,
    )
    app.processEvents()

    lookups: list[tuple[str, QPoint | None]] = []
    monkeypatch.setattr(
        cap,
        "_lookup_lens_word",
        lambda word, global_pos=None: lookups.append((word, global_pos)),
    )

    try:
        assert cap._lens_word_hits_translated, "Expected clickable word hits in Lens result"
        hit = cap._lens_word_hits_translated[0]
        hit_pt = QPoint(
            round(hit.norm_rect.center().x() * cap.width()),
            round(hit.norm_rect.center().y() * cap.height()),
        )
        global_pt = cap.mapToGlobal(hit_pt)

        def _make_mouse(ev_type: QMouseEvent.Type, local_pt: QPoint, g_pt: QPoint) -> QMouseEvent:
            btn = (
                Qt.MouseButton.NoButton
                if ev_type == QMouseEvent.Type.MouseMove
                else Qt.MouseButton.LeftButton
            )
            buttons = (
                Qt.MouseButton.NoButton
                if ev_type == QMouseEvent.Type.MouseButtonRelease
                else Qt.MouseButton.LeftButton
            )
            return QMouseEvent(
                ev_type,
                QPointF(local_pt),
                QPointF(g_pt),
                btn,
                buttons,
                Qt.KeyboardModifier.NoModifier,
            )

        # 1. Quick click + release does NOT trigger dictionary lookup
        cap.mousePressEvent(_make_mouse(QMouseEvent.Type.MouseButtonPress, hit_pt, global_pt))
        QTest.qWait(60)
        cap.mouseReleaseEvent(_make_mouse(QMouseEvent.Type.MouseButtonRelease, hit_pt, global_pt))
        app.processEvents()
        assert lookups == []
        assert cap._lens_hold_timer.isActive() is False

        # 2. Holding past ~380ms triggers lookup once; subsequent release does not duplicate it
        cap.mousePressEvent(_make_mouse(QMouseEvent.Type.MouseButtonPress, hit_pt, global_pt))
        assert cap._lens_hold_timer.isActive() is True
        QTest.qWait(cap._lens_hold_duration_ms + 70)
        app.processEvents()
        assert len(lookups) == 1
        assert lookups[0][0] == hit.word
        cap.mouseReleaseEvent(_make_mouse(QMouseEvent.Type.MouseButtonRelease, hit_pt, global_pt))
        app.processEvents()
        assert len(lookups) == 1

        # 3. Dragging > 4px cancels the hold timer before lookup completes
        lookups.clear()
        cap.mousePressEvent(_make_mouse(QMouseEvent.Type.MouseButtonPress, hit_pt, global_pt))
        drag_pt = hit_pt + QPoint(12, 0)
        cap.mouseMoveEvent(_make_mouse(QMouseEvent.Type.MouseMove, drag_pt, global_pt + QPoint(12, 0)))
        assert cap._lens_hold_timer.isActive() is False
        QTest.qWait(cap._lens_hold_duration_ms + 60)
        app.processEvents()
        cap.mouseReleaseEvent(_make_mouse(QMouseEvent.Type.MouseButtonRelease, drag_pt, global_pt + QPoint(12, 0)))
        assert lookups == []
    finally:
        cap.close()
        cap.deleteLater()
        ctrl.ocr._closed = True
        ctrl.deleteLater()
        app.processEvents()


def test_detect_word_language_scripts():
    assert detect_word_language("") == "auto"
    assert detect_word_language("食べる") == "ja"
    assert detect_word_language("カタカナ") == "ja"
    assert detect_word_language("한국어") == "ko"
    assert detect_word_language("漢字") == "auto"
    assert detect_word_language("漢字", preferred_lang="ja") == "ja"
    assert detect_word_language("汉字", preferred_lang="zh-CN") == "zh"
    assert detect_word_language("สวัสดี") == "th"
    assert detect_word_language("привет") == "ru"
    assert detect_word_language("привіт") == "uk"
    assert detect_word_language("مرحبا") == "ar"
    assert detect_word_language("پنجره") == "fa"
    assert detect_word_language("שלום") == "he"
    assert detect_word_language("αλφα") == "el"
    assert detect_word_language("नमस्ते") == "hi"
    assert detect_word_language("tiếng") == "vi"
    assert detect_word_language("bonjour") == "auto"


def test_dictionary_popup_detected_language_dropdown_re_queries_in_place(app, monkeypatch):
    seen_calls: list[tuple[str, str]] = []

    def fake_lookup(word: str, language: str = "auto", **_kwargs):
        seen_calls.append((word, language))
        return [
            DictionaryEntry(
                word=word,
                language=language.upper(),
                part_of_speech="noun",
                senses=[DictionarySense(definition=f"Def in {language}")],
                source_name="Test",
            )
        ]

    monkeypatch.setattr("screen_translate.ui.windows.dictionary_popup.lookup_dictionary", fake_lookup)
    ctrl = SimpleNamespace(settings=SimpleNamespace(get=lambda _k, d=None: d))
    popup = DictionaryPopup(ctrl)
    try:
        # In-app known source (allow_language_change=False) hides the clickable detected-language chip
        popup.lookup("hello", language="en", anchor_pos=QPoint(120, 120), allow_language_change=False)
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()
        assert popup.btn_lookup_lang.isVisible() is False

        # Selection-based lookup (allow_language_change=True) resolves 'auto' -> 'ja' and shows chip
        popup.lookup("食べる", language="auto", anchor_pos=QPoint(120, 120), allow_language_change=True)
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()

        assert seen_calls[-1] == ("食べる", "ja")
        assert popup.btn_lookup_lang.isVisible() is True
        assert popup.btn_lookup_lang.currentData() == "ja"
        assert "Japanese" in popup.btn_lookup_lang.text()
        pos_before = popup.pos()

        # User clicks detected language chip to change language -> re-queries without moving popup
        zh_idx = popup.btn_lookup_lang.findData("zh")
        assert zh_idx >= 0
        popup.btn_lookup_lang.setCurrentIndex(zh_idx)
        QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()
        QTest.qWait(20)
        app.processEvents()

        assert seen_calls[-2:] == [("食べる", "ja"), ("食べる", "zh")]
        assert popup.btn_lookup_lang.isVisible() is True
        assert popup.btn_lookup_lang.currentData() == "zh"
        assert popup.pos() == pos_before
    finally:
        popup.close()
        popup.deleteLater()
        app.processEvents()


def test_dictionary_popup_translate_dropdown_uses_full_language_names_and_optional_flags(
    app, monkeypatch
):
    from screen_translate.ui.windows.dictionary_popup import _InlineLangChip

    backend = SimpleNamespace(
        available_languages=lambda: ["auto", "ace", "af", "az", "bg", "en", "ja"],
        translate=lambda t, _s, _d: t,
    )
    store: dict[str, object] = {
        "show_source_language_codes": True,
        "show_language_flags": False,
        "targetLang": "en",
    }
    ctrl = SimpleNamespace(
        settings=SimpleNamespace(get=lambda k, d=None: store.get(k, d)),
        _backends={"translators-google": backend},
        active_backend_name=lambda: "translators-google",
    )

    popup = DictionaryPopup(ctrl)
    try:
        assert isinstance(popup.btn_translate_lang, _InlineLangChip)
        menu_labels = {code: menu_lbl for code, _chip, menu_lbl, _icon in popup.btn_translate_lang._choices}
        assert menu_labels["af"] == "[AF] Afrikaans"
        assert menu_labels["az"] == "[AZ] Azerbaijani"
        assert menu_labels["bg"] == "[BG] Bulgarian"
        assert popup.btn_translate_lang._show_icons is False

        # Enabling flags & disabling codes updates menu icons and strips [CODE] prefix
        store["show_language_flags"] = True
        store["show_source_language_codes"] = False
        popup._populate_translate_languages()
        assert popup.btn_translate_lang._show_icons is True
        updated = {code: (menu_lbl, icon) for code, _chip, menu_lbl, icon in popup.btn_translate_lang._choices}
        assert updated["bg"][0] == "Bulgarian"
        assert not updated["ja"][1].isNull()
    finally:
        popup.close()
        popup.deleteLater()
        app.processEvents()


def test_dictionary_popup_inline_chip_menu_is_searchable(app):
    from screen_translate.ui.windows.dictionary_popup import _SearchableLangMenu

    backend = SimpleNamespace(
        available_languages=lambda: ["auto", "af", "bg", "en", "es", "ja"],
        translate=lambda t, _s, _d: t,
    )
    ctrl = SimpleNamespace(
        settings=SimpleNamespace(get=lambda _k, d=None: d),
        _backends={"translators-google": backend},
        active_backend_name=lambda: "translators-google",
    )

    popup = DictionaryPopup(ctrl)
    try:
        popup.move(300, 300)
        popup.show()
        app.processEvents()

        popup.btn_translate_lang._open_menu()
        app.processEvents()
        menu = popup.btn_translate_lang._active_menu
        assert isinstance(menu, _SearchableLangMenu)
        assert menu.isVisible()

        menu.search_edit.setText("bulg")
        app.processEvents()
        visible_rows = [
            popup.btn_translate_lang.itemData(int(menu.list_widget.item(r).data(Qt.ItemDataRole.UserRole)))
            for r in range(menu.list_widget.count())
            if not menu.list_widget.item(r).isHidden()
        ]
        assert visible_rows == ["bg"]

        # Selecting filtered row updates btn_translate_lang and closes menu
        menu._activate_current_or_first()
        app.processEvents()
        assert popup.btn_translate_lang.currentData() == "bg"
        assert popup.btn_translate_lang.has_open_menu() is False
    finally:
        popup.close()
        popup.deleteLater()
        app.processEvents()


def test_segment_word_nonblocking_when_tokenizers_unloaded(monkeypatch):
    monkeypatch.setattr(dict_mod, "_JANOME_TOKENIZER", None)
    monkeypatch.setattr(dict_mod, "_JANOME_FAILED", False)
    monkeypatch.setattr(dict_mod, "_BUDOUX_ZH", None)
    monkeypatch.setattr(dict_mod, "_BUDOUX_TH", None)
    monkeypatch.setattr(dict_mod, "_BUDOUX_FAILED", False)
    monkeypatch.setattr(
        dict_mod,
        "_get_janome_tokenizer",
        lambda: (_ for _ in ()).throw(AssertionError("allow_load=False must not load Janome synchronously")),
    )
    seg = segment_word_at_index("猫が走る", 0, allow_load=False)
    assert seg == ("猫", 0, 1)


def test_split_text_tokens_nonblocking_and_join_selected_words(monkeypatch):
    monkeypatch.setattr(dict_mod, "_JANOME_TOKENIZER", None)
    monkeypatch.setattr(dict_mod, "_JANOME_FAILED", False)
    monkeypatch.setattr(
        dict_mod,
        "_get_janome_tokenizer",
        lambda: (_ for _ in ()).throw(AssertionError("allow_load=False must not load Janome synchronously")),
    )
    tokens = split_text_tokens("猫が走る", allow_load=False)
    assert "".join(tokens) == "猫が走る"
    assert join_selected_words(["猫", "が", "走る"]) == "猫が走る"
    assert join_selected_words(["hello,", "world!"]) == "hello world"
    assert join_selected_words(["bright", "星"]) == "bright 星"


def test_dictionary_popup_skips_sync_language_fetch_when_uncached(app, monkeypatch):
    import threading

    monkeypatch.setattr(
        "screen_translate.ui.windows.dictionary_popup.lookup_dictionary",
        lambda *_a, **_kw: [],
    )

    class SlowUncachedBackend:
        def __init__(self) -> None:
            self._langs_loaded = False
            self.calls = 0
            self.uncached_main_thread_calls = 0

        def has_cached_languages(self) -> bool:
            return self._langs_loaded

        def available_languages(self) -> list[str]:
            self.calls += 1
            if not self._langs_loaded and threading.current_thread() is threading.main_thread():
                self.uncached_main_thread_calls += 1
            self._langs_loaded = True
            return ["en", "ja", "fr"]

        def translate(self, text: str, _src: str, _dst: str) -> str:
            return text

    backend = SlowUncachedBackend()
    ctrl = SimpleNamespace(
        settings=SimpleNamespace(get=lambda _k, d=None: d),
        _backends={"translators-google": backend},
        active_backend_name=lambda: "translators-google",
    )
    popup = DictionaryPopup(ctrl)
    # Language loading triggered during popup init must never block the main GUI thread while uncached.
    assert backend.uncached_main_thread_calls == 0

    try:
        QThreadPool.globalInstance().waitForDone(1000)
        app.processEvents()
        assert backend.uncached_main_thread_calls == 0

        backend._langs_loaded = False
        backend.calls = 0
        worker_started: list[bool] = []
        orig_schedule = popup._schedule_backend_langs_fetch

        def _record_schedule(name: str, obj: object) -> None:
            worker_started.append(True)
            orig_schedule(name, obj)

        monkeypatch.setattr(popup, "_schedule_backend_langs_fetch", _record_schedule)
        popup.lookup("apple", language="en", anchor_pos=QPoint(120, 120))
        assert worker_started == [True]
        assert backend.uncached_main_thread_calls == 0
        assert popup.isVisible()
        assert popup.btn_translate_lang.count() > 0
        QThreadPool.globalInstance().waitForDone(1500)
        app.processEvents()
        assert backend.calls >= 1
        assert backend.uncached_main_thread_calls == 0
    finally:
        popup.close()
        popup.deleteLater()
        app.processEvents()


def test_ctrl_click_multi_word_selection_on_capture_lens_overlay_and_floating_window(
    app, tmp_path, monkeypatch
):
    from PIL import Image

    from screen_translate.config import settings as settings_mod
    from screen_translate.config.settings import SettingsManager
    from screen_translate.core.ocr.base import OCRTextBlock
    from screen_translate.ui.windows.capture_window import CaptureWindow
    from screen_translate.ui.windows.floating_text_window import DetachedWindow
    from screen_translate.ui.windows.lens_overlay import LensOverlayWindow, TranslatedBlock

    monkeypatch.setattr(settings_mod, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    s = SettingsManager()
    looked_up: list[tuple[str, object]] = []
    ctrl = SimpleNamespace(
        settings=s,
        lookup_dictionary_word=lambda word, **kw: looked_up.append((word, kw)) or True,
        dictionary_hover_mode=lambda: True,
        main_window=None,
        capture_unavailable_reason=lambda: "",
        active_ocr_backend_name=lambda: "Tesseract",
        active_backend_name=lambda: "None",
        available_backend_names=lambda: ["None"],
        available_ocr_backend_names=lambda: ["Tesseract"],
        supported_source_languages=lambda: ["en", "ja"],
        supported_target_languages=lambda _src="en": ["en", "id"],
    )

    img = Image.new("RGB", (320, 120), (30, 30, 30))
    blk = OCRTextBlock(x=10, y=10, width=300, height=50, text="bright blue sky", confidence=0.95)
    tblocks = [TranslatedBlock(blk, "bright blue sky", (20, 20, 20), (245, 245, 245))]

    # 1. Standalone LensOverlayWindow
    lens = LensOverlayWindow(ctrl, img, tblocks, anchor_rect=QRect(40, 40, 320, 120))  # type: ignore[arg-type]
    try:
        lens.show()
        app.processEvents()
        hits = lens._active_word_hits()
        assert [h.word for h in hits] == ["bright", "blue", "sky"]

        for idx in (0, 2):
            rect = lens._hit_pixel_rect(hits[idx])
            center = rect.center()
            gcenter = lens._image_label.mapToGlobal(center.toPoint())
            press = QMouseEvent(
                QMouseEvent.Type.MouseButtonPress,
                center,
                QPointF(gcenter),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.ControlModifier,
            )
            rel = QMouseEvent(
                QMouseEvent.Type.MouseButtonRelease,
                center,
                QPointF(gcenter),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.ControlModifier,
            )
            lens._drag_press(press)
            lens._drag_release(rel)

        assert lens._selected_word_indices == {0, 2}
        assert lens._selected_words_phrase() == "bright sky"
        lens.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, int(Qt.Key.Key_Return), Qt.KeyboardModifier.NoModifier))
        assert looked_up[-1][0] == "bright sky"

        # First Escape clears word selection without closing overlay
        lens.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, int(Qt.Key.Key_Escape), Qt.KeyboardModifier.NoModifier))
        assert lens._selected_word_indices == set()
        assert lens.isVisible()
    finally:
        lens.close()
        app.processEvents()

    # 2. Inline CaptureWindow Lens overlay
    cap = CaptureWindow(ctrl)  # type: ignore[arg-type]
    try:
        cap.resize(320, 120)
        cap.show_lens_result(img, tblocks, "bright blue sky", "bright blue sky", activate=False)
        app.processEvents()
        cap_hits = cap._active_lens_word_hits()
        assert len(cap_hits) == 3

        for idx in (0, 1):
            rect = cap._lens_hit_pixel_rect(cap_hits[idx])
            center = rect.center()
            gcenter = cap.mapToGlobal(center.toPoint())
            cap.mousePressEvent(
                QMouseEvent(
                    QMouseEvent.Type.MouseButtonPress,
                    center,
                    QPointF(gcenter),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.ControlModifier,
                )
            )
            cap.mouseReleaseEvent(
                QMouseEvent(
                    QMouseEvent.Type.MouseButtonRelease,
                    center,
                    QPointF(gcenter),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.ControlModifier,
                )
            )

        assert cap._selected_lens_words_phrase() == "bright blue"
        cap.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, int(Qt.Key.Key_Return), Qt.KeyboardModifier.NoModifier))
        assert looked_up[-1][0] == "bright blue"
        cap.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, int(Qt.Key.Key_Escape), Qt.KeyboardModifier.NoModifier))
        assert cap._lens_selected_indices == set()
        assert cap.has_lens_result() is True
    finally:
        cap.close()
        app.processEvents()

    # 3. Detached Floating Window (_FloatingDictionaryView)
    win = DetachedWindow(ctrl, "q")  # type: ignore[arg-type]
    try:
        win.set_text("bright blue sky")
        win.resize(320, 120)
        win.show()
        app.processEvents()
        view = win._label
        for char_idx in (1, 13):  # "bright" and "sky"
            c = view.textCursor()
            c.setPosition(char_idx)
            pt = QPointF(view.cursorRect(c).center())
            gpt = QPointF(view.viewport().mapToGlobal(pt.toPoint()))
            view.mousePressEvent(
                QMouseEvent(
                    QMouseEvent.Type.MouseButtonPress,
                    pt,
                    gpt,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.ControlModifier,
                )
            )
            view.mouseReleaseEvent(
                QMouseEvent(
                    QMouseEvent.Type.MouseButtonRelease,
                    pt,
                    gpt,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.ControlModifier,
                )
            )

        assert view.selected_words_phrase() == "bright sky"
        view.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, int(Qt.Key.Key_Return), Qt.KeyboardModifier.NoModifier))
        assert looked_up[-1][0] == "bright sky"
        view.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, int(Qt.Key.Key_Escape), Qt.KeyboardModifier.NoModifier))
        assert view.selected_words_phrase() == ""
    finally:
        win.close()
        app.processEvents()
