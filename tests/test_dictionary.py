"""Tests for multilingual dictionary lookup, DictionaryTextEdit, and DictionaryPopup."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from PyQt6.QtCore import QPoint, QPointF, Qt, QThreadPool
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtTest import QTest

from screen_translate.core import dictionary as dict_mod
from screen_translate.core.dictionary import (
    DictionaryEntry,
    DictionarySense,
    clean_lookup_word,
    clear_dictionary_cache,
    lookup_dictionary,
    normalize_dict_lang,
    segment_word_at_index,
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
    seg_ohayou = segment_word_at_index(morning, 4)
    assert seg_ohayou is not None and seg_ohayou == ("おはよう", 3, 7)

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
    editor.mousePressEvent(press_ev)
    editor.mouseReleaseEvent(rel_ev)
    assert clicked == ["Hello"]

    # Hover mode OFF -> plain click does NOT emit, Ctrl+Click DOES emit
    editor.set_dictionary_hover_mode(False)
    assert len(editor.extraSelections()) == 0
    editor.mousePressEvent(press_ev)
    editor.mouseReleaseEvent(rel_ev)
    assert clicked == ["Hello"]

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
    editor.mouseReleaseEvent(ctrl_rel)
    assert clicked == ["Hello", "Hello"]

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

    ctrl = SimpleNamespace(settings=SimpleNamespace(get=lambda _k, d=None: d))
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
    finally:
        popup.close()
        popup.deleteLater()
        app.processEvents()
