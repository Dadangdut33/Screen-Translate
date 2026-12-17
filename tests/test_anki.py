import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
from PyQt6.QtCore import Qt, QThreadPool
from qfluentwidgets import Theme, qconfig, setTheme

from screen_translate.config import settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.core import anki
from screen_translate.core.anki import (
    DEFAULT_DECK,
    AnkiConnect,
    AnkiDestination,
    AnkiError,
    CardPreview,
    Flashcard,
    add_collection_cards,
    create_local_deck,
    delete_local_deck,
    load_collection_cards,
    load_drafts,
    load_local_decks,
)
from screen_translate.ui.controller import AppController
from screen_translate.ui.pages.anki_page import AnkiPage, QFileDialog, _CardEditor
from screen_translate.ui.pages.main_window import MainWindow
from screen_translate.ui.windows.anki_card_window import AnkiCardWindow
from screen_translate.ui.windows.dictionary_popup import DictionaryPopup


@pytest.fixture
def settings(monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    return SettingsManager()


def _sample_package(tmp_path: Path, *, modern: bool = False, ext: str = ".apkg", with_decks: bool = False) -> Path:
    database = tmp_path / "notes.sqlite"
    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, mid INTEGER, flds TEXT, tags TEXT)")
        db.executemany("INSERT INTO notes VALUES (?, ?, ?, ?)", [
            (1, 1, '<b>garden</b>\x1f庭<script>ignored()</script>', "noun"),
            (2, 2, 'The {{c1::black knight::enemy}} arrived.\x1fGame subtitle', ""),
            (3, 1, '<img src="picture.png">\x1f[sound:audio.mp3]', ""),
        ])
        if with_decks:
            db.execute("CREATE TABLE cards (id INTEGER PRIMARY KEY, nid INTEGER, did INTEGER)")
            db.executemany("INSERT INTO cards VALUES (?, ?, ?)", [(10, 1, 100), (11, 2, 200)])
        if modern:
            db.create_collation("unicase", anki._compare_caseless)
            db.execute(
                "CREATE TABLE fields (ntid INTEGER, ord INTEGER, name TEXT COLLATE unicase, config BLOB, "
                "PRIMARY KEY (ntid, ord)) WITHOUT ROWID"
            )
            db.execute("CREATE UNIQUE INDEX idx_fields_name_ntid ON fields (name, ntid)")
            db.executemany("INSERT INTO fields VALUES (1, ?, ?, x'')", [(0, "Back"), (1, "Front")])
            if with_decks:
                db.execute("CREATE TABLE decks (id INTEGER PRIMARY KEY, name TEXT COLLATE unicase)")
                db.executemany("INSERT INTO decks VALUES (?, ?)", [(100, "Japanese\x1fCore"), (200, "Games")])
        else:
            db.execute("CREATE TABLE col (models TEXT, decks TEXT)")
            decks_json = json.dumps({"100": {"name": "Japanese::Core"}, "200": {"name": "Games"}}) if with_decks else "{}"
            db.execute(
                "INSERT INTO col VALUES (?, ?)",
                (json.dumps({"1": {"flds": [{"name": "Back"}, {"name": "Front"}]}}), decks_json),
            )
        db.commit()
    path = tmp_path / f"Japanese{ext}"
    with ZipFile(path, "w") as archive:
        if modern:
            zstd = pytest.importorskip("compression.zstd")
            archive.writestr("collection.anki2", b"Anki version warning collection stub")
            archive.writestr("collection.anki21b", zstd.compress(database.read_bytes()))
        else:
            archive.write(database, "collection.anki21")
        archive.writestr("../../unrelated-file", b"The viewer never extracts media or other entries")
    return path


@pytest.mark.parametrize("modern", [False, True])
def test_package_preview_reads_legacy_and_current_deck_formats(tmp_path, modern):
    path = _sample_package(tmp_path, modern=modern)
    original = path.read_bytes()
    preview = anki.read_package_preview(path)

    word, cloze = preview.cards
    assert (word.front, word.back, word.tags) == ("庭", "garden", ("noun",))
    assert cloze.front == "The [enemy] arrived."
    assert cloze.back == "The black knight arrived.\n\nGame subtitle"
    assert preview.omitted == 1
    assert path.read_bytes() == original


@pytest.mark.parametrize(("modern", "ext"), [(False, ".colpkg"), (True, ".colpkg"), (True, ".apkg")])
def test_package_preview_extracts_decks_from_colpkg_and_apkg(tmp_path, modern, ext):
    path = _sample_package(tmp_path, modern=modern, ext=ext, with_decks=True)
    preview = anki.read_package_preview(path)

    assert preview.decks == ("Japanese::Core", "Games")
    assert preview.cards[0].deck == "Japanese::Core"
    assert preview.cards[1].deck == "Games"


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_open_package_without_ankiconnect_then_flip_search_filter_and_save(app, settings, tmp_path, monkeypatch, theme):
    path = _sample_package(tmp_path, ext=".colpkg", with_decks=True)
    desktop = Mock(side_effect=AssertionError("Offline viewing must not call Anki Desktop"))
    monkeypatch.setattr(AnkiConnect, "invoke", desktop)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    old_theme = qconfig.theme
    setTheme(theme, save=False)
    page = AnkiPage(settings)
    try:
        page.resize(860, 560)
        page.show()
        page.open_file.click()
        assert QThreadPool.globalInstance().waitForDone(2000)
        app.processEvents()

        viewer = page.viewer
        assert page.pages.currentWidget() is viewer
        assert viewer.title.text() == "Japanese"
        assert viewer.position.text() == "1 of 2"
        assert viewer.front_label.text() == "庭"
        assert not viewer.back_label.isVisible()
        assert not viewer.answer_divider.isVisible()
        assert viewer.deck_filter.isVisible()

        viewer.flip.click()
        assert viewer.back_label.isVisible()
        assert viewer.answer_divider.isVisible()
        assert viewer.back_label.text() == "garden"
        viewer.hide_answer.click()
        assert not viewer.back_label.isVisible()

        viewer.flip.click()
        viewer.good_button.click()
        assert viewer.position.text() == "2 of 2"
        assert viewer.front_label.text() == "The [enemy] arrived."
        assert "Reviewed 1" in viewer.session_stats.text()

        viewer.deck_filter.setCurrentIndex(viewer.deck_filter.findData("Games"))
        assert viewer.position.text() == "1 of 1"
        assert viewer.front_label.text() == "The [enemy] arrived."
        viewer.deck_filter.setCurrentIndex(0)

        viewer.search.setText("NOUN")
        assert viewer.position.text() == "1 of 1"
        assert viewer.front_label.text() == "庭"
        viewer.save_to_collection.click()
        saved, = load_collection_cards(settings)
        assert (saved.front, saved.back, saved.tags, saved.deck) == ("庭", "garden", ("noun",), "Japanese::Core")
        assert not page.grab().isNull()
        desktop.assert_not_called()
    finally:
        page.close()
        setTheme(old_theme, save=False)


def test_package_preview_reports_invalid_package(tmp_path):
    path = tmp_path / "invalid.apkg"
    path.write_bytes(b"not a package")
    with pytest.raises(AnkiError, match="readable Anki deck"):
        anki.read_package_preview(path)


def test_viewer_opens_local_collection_and_switches_decks(app, settings):
    create_local_deck(settings, "Japanese::Core")
    add_collection_cards(
        settings,
        [
            Flashcard.create("庭", "garden", "noun", deck="Japanese::Core"),
            Flashcard.create("水", "water", "noun", deck=DEFAULT_DECK),
        ],
    )
    page = AnkiPage(settings)
    try:
        page.resize(860, 560)
        page.show()
        app.processEvents()

        viewer = page.viewer
        assert viewer.body_stack.currentWidget() is viewer.card_area
        assert viewer.position.text() == "1 of 2"
        assert viewer.front_label.text() == "庭"

        idx = viewer.source_picker.findData(("collection", DEFAULT_DECK))
        assert idx >= 0
        viewer.source_picker.setCurrentIndex(idx)
        app.processEvents()
        assert viewer.position.text() == "1 of 1"
        assert viewer.front_label.text() == "水"

        assert delete_local_deck(settings, "Japanese::Core") == 1
        assert load_local_decks(settings) == [DEFAULT_DECK]
        page.refresh_collection()
        assert page.table.rowCount() == 1
    finally:
        page.close()


def test_viewer_reads_an_ankiconnect_deck(app, settings, monkeypatch):
    desktop = Mock(side_effect=["Personal", [101], [{"cardId": 101, "question": "<b>庭</b>", "answer": "庭<hr id=answer>garden"}]])
    monkeypatch.setattr(AnkiConnect, "invoke", desktop)
    page = AnkiPage(settings)
    try:
        page.show()
        page._profile = "Personal"
        page.deck.addItem("Study deck")
        page.deck.setCurrentIndex(0)
        page._preview_connected_deck()
        assert QThreadPool.globalInstance().waitForDone(2000)
        app.processEvents()
        desktop.assert_any_call("findCards", query='deck:"Study deck"')
        desktop.assert_any_call("cardsInfo", timeout=45, cards=[101])
        assert page.pages.currentWidget() is page.viewer
        assert page.viewer.front_label.text() == "庭"
        page.viewer.flip.click()
        assert page.viewer.back_label.text() == "garden"
    finally:
        page.close()


def test_open_text_file_previews_and_keeps_collection(app, settings, tmp_path, monkeypatch):
    path = tmp_path / "words.tsv"
    anki.write_text_cards(path, [Flashcard.create("庭", "garden")])
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    page = AnkiPage(settings)
    try:
        page.show()
        page.open_file.click()
        assert QThreadPool.globalInstance().waitForDone(2000)
        app.processEvents()
        assert page.pages.currentWidget() is page.viewer
        assert page.viewer.front_label.text() == "庭"
        assert len(load_collection_cards(settings)) == 1
        for route in ("collection", "desktop", "viewer"):
            page.sections.widget(route).click()
            assert page.pages.currentWidget() is page.section_pages[route]
        assert page.table.rowCount() == 1
        assert page.table.columnCount() == 4
    finally:
        page.close()


def test_text_export_reimports_multilingual_multiline_cards(tmp_path):
    cards = [Flashcard.draft('黒騎士\t"quoted"\n# next line', '<b>plain</b>\nbar', 'game game review')]
    path = tmp_path / "cards.tsv"
    anki.write_text_cards(path, cards)
    assert path.read_text(encoding="utf-8").startswith("#separator:Tab\n#html:false\n")
    imported, = anki.read_text_cards(path)
    assert (imported.front, imported.back, imported.tags) == (cards[0].front, cards[0].back, cards[0].tags)


def test_import_maps_anki_metadata_columns_and_plain_csv(tmp_path):
    path = tmp_path / "deck.txt"
    path.write_text(
        '# separator and metadata from Anki\n#separator:\t\n#html:true\n#guid column:1\n#notetype column:2\n'
        '#deck column:3\n#tags column:6\n#tags:collection\n'
        'abc\tBasic\tDeutsch\t<b>Wort</b>\t<div>word</div>term &amp; phrase[sound:a.mp3]\tnew\n',
        encoding="utf-8-sig",
    )
    card, = anki.read_text_cards(path)
    assert (card.front, card.back, card.tags, card.deck) == ("Wort", "word\nterm & phrase", ("collection", "new"), "Deutsch")

    path = tmp_path / "cards.csv"
    path.write_text('\nFront,Back,Tags\n"uno, dos",one and two,numbers\n', encoding="utf-8")
    card, = anki.read_text_cards(path)
    assert (card.front, card.back, card.tags) == ("uno, dos", "one and two", ("numbers",))


def test_ankiconnect_uses_only_loopback_and_redacts_api_key(monkeypatch):
    session = Mock()
    context = Mock(__enter__=Mock(return_value=session), __exit__=Mock(return_value=False))
    monkeypatch.setattr(anki.requests, "Session", lambda: context)
    result = session.post.return_value
    result.ok = True
    result.is_redirect = False
    result.json.return_value = {"result": ["Japanese"], "error": None}
    client = AnkiConnect("temporary-key")
    assert client.names("deckNames") == ["Japanese"]
    assert session.trust_env is False
    session.post.assert_called_once_with(
        "http://127.0.0.1:8765/", timeout=(2, 12), allow_redirects=False,
        json={"action": "deckNames", "version": 6, "params": {}, "key": "temporary-key"},
    )
    result.json.return_value = {"result": None, "error": "Rejected temporary-key"}
    with pytest.raises(AnkiError, match=r"Rejected \[redacted\]"):
        client.names("deckNames")


def test_deck_copy_uses_selected_model_and_fields(monkeypatch):
    client = AnkiConnect()
    note = {"modelName": "Vocab", "fields": {"Word": {"value": "庭"}, "Translation": {"value": "yard<br>garden"}}, "tags": ["noun"]}
    invoke = Mock(side_effect=[[1, 2, 3], [note, {**note, "modelName": "Basic"}, {**note, "fields": {}}]])
    monkeypatch.setattr(client, "invoke", invoke)
    card, = client.read_deck(AnkiDestination('Japanese::Game "2"', "Vocab", "Word", "Translation"))
    assert (card.front, card.back, card.tags) == ("庭", "yard\ngarden", ("noun",))
    invoke.assert_any_call("findNotes", query=r'deck:"Japanese::Game \"2\""')
    invoke.assert_any_call("notesInfo", notes=[1, 2, 3])


def test_package_export_preserves_existing_file_until_anki_finishes(tmp_path, monkeypatch):
    path = tmp_path / "existing.apkg"
    path.write_bytes(b"old package")
    client = AnkiConnect()

    def export(action, **params):
        assert action == "exportPackage"
        assert params["deck"] == "Japanese"
        assert params["includeSched"] is True
        Path(params["path"]).write_bytes(b"new package")
        return confirmed

    monkeypatch.setattr(client, "invoke", export)
    confirmed = False
    with pytest.raises(AnkiError, match="could not export"):
        client.export_package("Japanese", path, include_scheduling=True)
    assert path.read_bytes() == b"old package"
    confirmed = True
    client.export_package("Japanese", path, include_scheduling=True)
    assert path.read_bytes() == b"new package"
    assert list(tmp_path.iterdir()) == [path]


def test_package_import_opens_anki_confirmation(app, settings, tmp_path, monkeypatch):
    path = tmp_path / "Japanese deck.apkg"
    path.touch()
    desktop = Mock(side_effect=["Personal", None])
    monkeypatch.setattr(AnkiConnect, "invoke", desktop)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    page = AnkiPage(settings)
    try:
        page._profile = "Personal"
        page._import_package()
        assert QThreadPool.globalInstance().waitForDone(2000)
        app.processEvents()
        desktop.assert_any_call("guiImportFile", path=path.as_posix())
        assert "Review the import in Anki Desktop" in page.status.text()
    finally:
        page.close()


@pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
def test_collection_cards_and_partial_anki_send(app, settings, monkeypatch, theme):
    old_theme = qconfig.theme
    setTheme(theme, save=False)
    profile = "Personal"

    def invoke(_client, action, **params):
        if action == "canAddNotes":
            assert len(params["notes"]) == 3
            return [False, True, True]
        if action == "addNotes":
            note, other = params["notes"]
            assert note["deckName"] == "Japanese"
            assert note["fields"] == {"Expression": "壺", "Definition": "&lt;pot&gt;<br>&lt;jar&gt;"}
            assert note["options"] == {"allowDuplicate": False}
            assert other["fields"]["Expression"] == "木"
            return [123, None]
        return {
            "getActiveProfile": profile,
            "deckNames": ["Japanese"],
            "modelNames": ["Vocabulary"],
            "modelFieldNames": ["Expression", "Definition"],
        }[action]

    monkeypatch.setattr(AnkiConnect, "invoke", invoke)
    cards = [
        Flashcard.create("庭", "garden"),
        Flashcard.create("壺", "<pot>\n<jar>"),
        Flashcard.create("木", "tree"),
    ]
    assert add_collection_cards(settings, cards) == 3
    assert add_collection_cards(settings, cards) == 0
    assert [card.front for card in load_drafts(SettingsManager())] == ["庭", "壺", "木"]

    page = AnkiPage(settings)

    def finish_job():
        assert QThreadPool.globalInstance().waitForDone(2000)
        app.processEvents()

    try:
        page.show()
        app.processEvents()
        assert page.table.rowCount() == 3
        assert not page.send.isEnabled()
        editor = _CardEditor(Flashcard.create("Front", ""), page)
        assert not editor.yesButton.isEnabled()
        editor.back.setPlainText("Back")
        assert editor.yesButton.isEnabled()
        editor.close()

        page.connect_button.click()
        finish_job()
        finish_job()
        assert page.front.currentText() == "Expression"
        assert page.back.currentText() == "Definition"
        page.table.selectAll()
        assert page.send.isEnabled()

        profile = "Different profile"
        page.send.click()
        finish_job()
        assert "profile changed" in page.status.text()
        assert page.table.rowCount() == 3

        profile = "Personal"
        page.send.click()
        finish_job()
        assert [card.front for card in load_drafts(SettingsManager())] == ["庭", "木"]
        assert page.table.rowCount() == 2
        assert "Sent 1 card" in page.status.text()
    finally:
        page.close()
        setTheme(old_theme, save=False)


def test_card_editor_is_standalone_dialog_above_dictionary_popup(app, settings):
    popup = DictionaryPopup(AppController(settings))
    editor = None
    try:
        popup.show()
        app.processEvents()
        editor = _CardEditor(Flashcard.create("庭", "garden"), popup, decks=[DEFAULT_DECK, "Games"])
        assert editor.isWindow()
        assert bool(editor.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        assert editor.minimumWidth() >= 460
        assert editor.deck.count() == 2
        assert editor.yesButton.isEnabled()
    finally:
        if editor is not None:
            editor.close()
        popup.close()
        popup.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("theme", [Theme.DARK, Theme.LIGHT])
def test_real_card_window_study_flow_pin_and_save(app, settings, theme):
    old_theme = qconfig.theme
    setTheme(theme, save=False, lazy=False)
    page = AnkiPage(settings)
    try:
        preview = CardPreview(
            [
                Flashcard("1", "庭", "garden", ("noun",), deck="Japanese::Core"),
                Flashcard("2", "焚き火", "bonfire", ("game",), deck="Games"),
            ],
            decks=("Japanese::Core", "Games"),
        )
        page._file_source = ("deck.apkg", "Deck", preview, "Preview", True)
        page._show_preview("Deck", preview, "Preview", source=("file", "deck.apkg"), allow_copy=True)
        card_win = page.open_card_window()
        assert isinstance(card_win, AnkiCardWindow)
        app.processEvents()

        assert card_win.front_label.text() == "庭"
        assert not card_win.back_label.isVisible()
        assert card_win.save_button.isVisible()
        card_win.save_button.click()
        assert len(load_collection_cards(settings)) == 1

        card_win.flip.click()
        assert card_win.back_label.isVisible()
        assert card_win.back_label.text() == "garden"
        card_win.again_button.click()
        assert card_win.front_label.text() == "焚き火"

        card_win.flip.click()
        card_win.good_button.click()
        assert card_win.body_stack.currentWidget() is card_win.complete_page
        assert "1 marked Again" in card_win.complete_summary.text()

        card_win.study_again_btn.click()
        assert card_win.body_stack.currentWidget() is card_win.study_page
        assert card_win.front_label.text() == "庭"

        card_win.pin_button.click()
        assert bool(card_win.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        assert not card_win.grab().isNull()
    finally:
        page.close()
        setTheme(old_theme, save=False, lazy=False)


@pytest.mark.parametrize("theme", [Theme.DARK, Theme.LIGHT])
def test_primary_buttons_have_high_contrast_icon_and_text_in_both_themes(app, settings, monkeypatch, theme):
    old_theme = qconfig.theme
    setTheme(theme, save=False, lazy=False)
    for method in ("_build_tray", "_connect_signals", "_restore_state"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)
    win = MainWindow(AppController(settings))
    card_win = AnkiCardWindow()
    try:
        win.resize(900, 600)
        win.show()
        app.processEvents()

        win.open_anki()
        app.processEvents()
        anki_btn = win._anki_content().open_file

        card_win.load_cards("Deck", CardPreview([Flashcard("1", "庭", "garden")]))
        card_win.show()
        app.processEvents()
        flip_btn = card_win.flip

        for button in (anki_btn, flip_btn):
            img = button.grab().toImage()
            bg = img.pixelColor(4, button.height() // 2).getRgb()[:3]
            icon_pixels = [
                img.pixelColor(x, y).getRgb()[:3]
                for y in range(4, img.height() - 4)
                for x in range(8, 36)
                if img.pixelColor(x, y).getRgb()[:3] != bg
            ]
            text_pixels = [
                img.pixelColor(x, y).getRgb()[:3]
                for y in range(4, img.height() - 4)
                for x in range(36, img.width() - 8)
                if img.pixelColor(x, y).getRgb()[:3] != bg
            ]
            assert icon_pixels and text_pixels
            # In dark mode (bright cyan accent), icon & text must both be dark; in light mode (teal), both must be bright.
            icon_lums = [0.299 * r + 0.587 * g + 0.114 * b for r, g, b in icon_pixels]
            text_lums = [0.299 * r + 0.587 * g + 0.114 * b for r, g, b in text_pixels]
            if theme == Theme.DARK:
                assert min(icon_lums) < 80
                assert min(text_lums) < 80
            else:
                assert max(icon_lums) > 200
                assert max(text_lums) > 200
    finally:
        card_win.close()
        win._is_quitting = True
        win.close()
        win.deleteLater()
        app.processEvents()
        setTheme(old_theme, save=False, lazy=False)


def test_write_package_cards_exports_valid_apkg_with_media_and_scheduling(tmp_path):
    from datetime import UTC, datetime, timedelta

    from PIL import Image

    img_path = tmp_path / "shot.png"
    Image.new("RGB", (40, 24), color=(12, 34, 56)).save(img_path, format="PNG")
    aud_path = tmp_path / "voice.mp3"
    aud_path.write_bytes(b"ID3-fake-mp3")

    due_iso = (datetime.now(UTC) + timedelta(days=6)).isoformat(timespec="seconds")
    cards = [
        Flashcard.create(
            "漢字",
            "kanji character",
            "vocab jlpt",
            deck="Japanese::Core",
            sentence="漢字を読む。",
            image_path=str(img_path),
            audio_path=str(aud_path),
            study_status="known",
            review_count=3,
            interval_days=6,
            ease_factor=2.6,
            due_at=due_iso,
        ),
        Flashcard.create("water", "air", deck=DEFAULT_DECK),
    ]
    out_path = tmp_path / "exported.apkg"
    anki.write_package_cards(out_path, cards, include_scheduling=True)

    assert out_path.is_file()
    with ZipFile(out_path) as archive:
        names = set(archive.namelist())
        assert {"collection.anki2", "media", "0", "1"} <= names
        manifest = json.loads(archive.read("media").decode("utf-8"))
        assert len(manifest) == 2
        assert any(v.endswith("shot.png") for v in manifest.values())
        assert any(v.endswith("voice.mp3") for v in manifest.values())
        db_bytes = archive.read("collection.anki2")

    db_file = tmp_path / "check.sqlite"
    db_file.write_bytes(db_bytes)
    with closing(sqlite3.connect(db_file)) as conn:
        card_rows = conn.execute("SELECT type, queue, ivl, factor, reps FROM cards ORDER BY id").fetchall()
        assert card_rows[0] == (2, 2, 6, 2600, 3)
        assert card_rows[1][:3] == (0, 0, 0)

    preview = anki.read_package_preview(out_path)
    assert len(preview.cards) == 2
    assert set(preview.decks) == {"Japanese::Core", DEFAULT_DECK}
    first = next(c for c in preview.cards if c.front == "漢字")
    assert first.back == "kanji character"
    assert first.sentence == "漢字を読む。"
    assert first.deck == "Japanese::Core"


def test_custom_field_mapping_furigana_and_audio_in_ankiconnect(tmp_path, monkeypatch):
    import base64

    assert anki._plain_text("<ruby>漢字<rp>(</rp><rt>かんじ</rt><rp>)</rp></ruby>") == "漢字(かんじ)"

    img_path = tmp_path / "img.png"
    img_path.write_bytes(b"\x89PNG\r\n\x1a\n")
    aud_path = tmp_path / "clip.mp3"
    aud_path.write_bytes(b"ID3-clip")

    sent_notes: list[dict] = []
    client = AnkiConnect()

    def invoke(action, **params):
        if action == "canAddNotes":
            return [True] * len(params["notes"])
        if action == "addNotes":
            sent_notes.extend(params["notes"])
            return [701]
        if action == "findNotes":
            return [701]
        if action == "notesInfo":
            return [
                {
                    "modelName": "Mining",
                    "fields": {
                        "Word": {"value": "<ruby>漢字<rp>(</rp><rt>かんじ</rt><rp>)</rp></ruby>"},
                        "Meaning": {"value": "kanji"},
                        "Sentence": {"value": "漢字を書く"},
                    },
                    "tags": ["jlpt"],
                }
            ]
        return None

    monkeypatch.setattr(client, "invoke", invoke)
    dest = AnkiDestination(
        "Japanese",
        "Mining",
        "Word",
        "Meaning",
        sentence="Sentence",
        picture="Image",
        audio="Audio",
    )
    card = Flashcard.create(
        "漢字",
        "kanji",
        sentence="漢字を書く",
        image_path=str(img_path),
        audio_path=str(aud_path),
    )
    added = client.add_cards(dest, [card])
    assert added == {card.id}
    note = sent_notes[0]
    assert note["fields"] == {"Word": "漢字", "Meaning": "kanji", "Sentence": "漢字を書く"}
    assert note["picture"][0]["fields"] == ["Image"]
    assert note["audio"][0]["fields"] == ["Audio"]
    assert base64.b64decode(note["audio"][0]["data"]) == b"ID3-clip"

    read_back, = client.read_deck(dest)
    assert (read_back.front, read_back.back, read_back.sentence) == ("漢字(かんじ)", "kanji", "漢字を書く")


def test_ankiconnect_review_sync_from_viewer_and_card_window(app, settings, monkeypatch):
    answer_calls: list[list[dict]] = []

    def invoke(_client, action, **params):
        if action == "getActiveProfile":
            return "Personal"
        if action == "findCards":
            return [555]
        if action == "cardsInfo":
            return [{"cardId": 555, "question": "庭", "answer": "庭\ngarden"}]
        if action == "answerCards":
            answer_calls.append(params["answers"])
            return [True] * len(params["answers"])
        return None

    monkeypatch.setattr(AnkiConnect, "invoke", invoke)
    page = AnkiPage(settings)
    try:
        page.show()
        page._profile = "Personal"
        page.deck.addItem("Japanese")
        page.deck.setCurrentIndex(0)
        page._preview_connected_deck()
        assert QThreadPool.globalInstance().waitForDone(2000)
        app.processEvents()

        page.viewer.flip.click()
        page.viewer.good_button.click()
        assert QThreadPool.globalInstance().waitForDone(2000)
        app.processEvents()
        assert answer_calls[-1] == [{"cardId": 555, "ease": 3}]

        card_win = page.open_card_window()
        assert isinstance(card_win, AnkiCardWindow)
        card_win.flip.click()
        card_win.easy_button.click()
        assert QThreadPool.globalInstance().waitForDone(2000)
        app.processEvents()
        assert answer_calls[-1] == [{"cardId": 555, "ease": 4}]
    finally:
        page.close()


def test_anki_viewer_update_card_audio_copy_and_card_window_reopen_sentence(app, settings, tmp_path: Path) -> None:
    from PyQt6.QtCore import QEvent, QPointF
    from PyQt6.QtGui import QMouseEvent

    from screen_translate.core.anki import save_collection_cards

    audio_file = tmp_path / "pronounce.mp3"
    audio_file.write_bytes(b"ID3-audio")
    card = Flashcard.create(
        "灯台",
        "lighthouse",
        deck="Default",
        sentence="夜の灯台は明るい。",
        audio_path=str(audio_file),
    )
    other = Flashcard.create("海", "sea", deck="Archive", sentence="青い海。")
    save_collection_cards(settings, [card, other])

    page = AnkiPage(settings)
    try:
        page.show()
        page.refresh_collection()
        app.processEvents()

        # Search role covers card.sentence
        page.viewer.search.setText("明るい")
        assert page.viewer._filter.rowCount() == 1
        page.viewer.search.clear()

        # Local SM-2 review updates FlashcardViewer in-memory card cleanly (no stale second review)
        assert not page.viewer._answer_visible
        page.viewer.flip.click()
        page.viewer.good_button.click()
        app.processEvents()
        refreshed_viewer_card = next(c for c in page.viewer._cards.cards if c.id == card.id)
        assert refreshed_viewer_card.review_count == 1
        assert refreshed_viewer_card.study_status == "learning"

        # Selecting sentence_label text must not flip card in FlashcardViewer
        page.viewer._flip() if page.viewer._answer_visible else None
        page.viewer.sentence_label.setSelection(0, 3)
        assert page.viewer.sentence_label.hasSelectedText()
        press = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(5, 5),
            QPointF(5, 5),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        release = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(5, 5),
            QPointF(5, 5),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        page.viewer.eventFilter(page.viewer.sentence_label, press)
        page.viewer.eventFilter(page.viewer.sentence_label, release)
        assert not page.viewer._answer_visible

        # Copy preview card preserves audio_path
        preview_card = Flashcard.create("波", "wave", deck="Travel", audio_path=str(audio_file))
        page._copy_preview_card(preview_card)
        copied = next(c for c in load_collection_cards(settings) if c.front == "波")
        assert copied.audio_path == str(audio_file)

        # Closing & reopening Card Window preserves live runtime signal bindings
        cw = page.open_card_window(from_collection=True)
        assert cw is not None and cw._signals_connected
        cw.close()
        assert not cw._signals_connected
        cw2 = page.open_card_window(from_collection=True)
        assert cw2 is cw and cw2._signals_connected
        cw2.sentence_label.setSelection(0, 2)
        cw2.eventFilter(cw2.sentence_label, press)
        cw2.eventFilter(cw2.sentence_label, release)
        assert not cw2._answer_visible
    finally:
        page.close()
