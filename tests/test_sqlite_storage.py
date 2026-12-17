"""Tests for hybrid SQLite storage, relational cascades, failsafe legacy upgrader, and dialog."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from PyQt6.QtCore import QSettings
from qfluentwidgets import Theme, setTheme

from screen_translate.config import database as db_mod
from screen_translate.config import settings as settings_mod
from screen_translate.config.capture_presets import (
    CAPTURE_PRESET_ACTION,
    CapturePreset,
    delete_capture_preset_cascade,
    load_capture_presets,
    save_capture_presets,
)
from screen_translate.config.capture_toolbar import load_capture_toolbar_items, save_capture_toolbar_items
from screen_translate.config.settings import SettingsManager
from screen_translate.core import anki as anki_mod
from screen_translate.core import history as history_mod
from screen_translate.ui import hotkeys
from screen_translate.ui.pages.settings.backup import BackupImportWidget
from screen_translate.ui.widgets.storage_upgrade_dialog import StorageUpgradeDialog


def _seed_legacy_ini_and_history(tmp_path: Path) -> tuple[Path, Path]:
    ini_path = tmp_path / "settings.ini"
    hist_path = tmp_path / "history.json"
    qs = QSettings(str(ini_path), QSettings.Format.IniFormat)
    qs.setValue("theme", "Light")
    qs.setValue("sourceLang", "ja")
    qs.setValue(
        "capture_presets",
        json.dumps(
            [
                {
                    "id": "p1",
                    "name": "Visual Novel",
                    "region": [10, 20, 400, 120],
                    "mode": "Floating Window",
                    "ocr": "Tesseract",
                    "provider": "None",
                    "source": "ja",
                    "target": "en",
                    "output": "lens",
                    "auto_capture": False,
                    "window_match": "game.exe",
                }
            ]
        ),
    )
    qs.setValue(
        "custom_actions",
        json.dumps(
            [
                {
                    "id": "custom:preset-flow",
                    "name": "Preset Flow",
                    "description": "Switch then delay",
                    "icon": "mdi6.star-outline",
                    "steps": [
                        {"type": "change_capture_preset", "preset_id": "p1", "preset_name": "Visual Novel"},
                        {"type": "delay", "ms": 200},
                    ],
                }
            ]
        ),
    )
    qs.setValue(
        "hotkey_bindings",
        json.dumps(
            [
                {"action": "snip", "shortcut": "ctrl+alt+t", "delay_ms": 0, "enabled": True},
                {"action": f"{CAPTURE_PRESET_ACTION}p1", "shortcut": "ctrl+alt+1", "delay_ms": 0, "enabled": True},
                {"action": "custom:preset-flow", "shortcut": "ctrl+alt+2", "delay_ms": 0, "enabled": True},
            ]
        ),
    )
    qs.setValue(
        "capture_window_toolbar_items",
        json.dumps(
            [
                {"id": "cap_0", "action": "mode_switch", "row": 1, "enabled": True, "show_text": True},
                {"id": "cap_p1", "action": f"{CAPTURE_PRESET_ACTION}p1", "row": 1, "enabled": True, "show_text": True},
            ]
        ),
    )
    qs.setValue(
        "snip_menu_items",
        json.dumps(
            [
                {"id": "snip_0", "action": "translate", "label": "Translate", "row": 1, "enabled": True, "show_text": True},
            ]
        ),
    )
    qs.setValue("anki_decks", json.dumps(["Default", "JP Study"]))
    qs.setValue(
        "anki_drafts",
        json.dumps(
            [
                {"id": "c1", "front": "猫", "back": "cat", "tags": ["noun"], "deck": "JP Study"},
                {"id": "c2", "front": "犬", "back": "dog", "tags": [], "deck": "Default"},
            ]
        ),
    )
    qs.setValue(
        "vision_profiles",
        json.dumps([{"id": "v1", "name": "Vision 1", "model": "gpt-4o"}]),
    )
    qs.sync()

    hist_path.write_text(
        json.dumps(
            {
                "tl_history": [
                    {
                        "id": 0,
                        "from": "ja",
                        "to": "en",
                        "query": "こんにちは",
                        "result": "Hello",
                        "engine": "Google",
                        "ocr_run_id": "run-1",
                        "ocr_image_tags": ["capture_raw"],
                        "ocr_image_paths": ["/tmp/1.png"],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return ini_path, hist_path


def test_fresh_install_initializes_sqlite_without_upgrade_prompt(monkeypatch, tmp_path):
    ini_path = tmp_path / "settings.ini"
    monkeypatch.setattr(settings_mod, "SETTINGS_PATH", str(ini_path))

    mgr = SettingsManager(auto_upgrade=False)
    assert mgr.needs_storage_upgrade() is False
    report = mgr.ensure_storage_ready()
    assert report.ok is True
    assert report.upgraded is False
    assert report.fallback_active is False
    assert mgr.storage_mode == "sqlite"
    assert mgr.db is not None
    assert mgr.database_path.is_file()
    assert mgr.db.verify_integrity() == (True, "ok")

    with closing(sqlite3.connect(str(mgr.database_path))) as conn:
        uv = int(conn.execute("PRAGMA user_version").fetchone()[0])
        assert uv == db_mod.SCHEMA_VERSION


def test_legacy_upgrade_creates_backup_migrates_data_and_preserves_scalars(monkeypatch, tmp_path):
    ini_path, hist_path = _seed_legacy_ini_and_history(tmp_path)
    monkeypatch.setattr(settings_mod, "SETTINGS_PATH", str(ini_path))
    monkeypatch.setattr(history_mod, "_HISTORY_PATH", hist_path)
    monkeypatch.setattr(history_mod, "_DEFAULT_HISTORY_PATH", hist_path)

    mgr = SettingsManager(auto_upgrade=False)
    assert mgr.needs_storage_upgrade() is True

    steps_seen: list[int] = []
    report = mgr.ensure_storage_ready(progress_callback=lambda s, _t, _m: steps_seen.append(s))
    assert steps_seen == [1, 2, 3, 4, 5]
    assert report.ok is True
    assert report.upgraded is True
    assert mgr.storage_mode == "sqlite"
    assert Path(report.backup_dir, "settings.ini").is_file()
    assert Path(report.backup_dir, "history.json").is_file()

    # Scalar settings stay cleanly readable in settings.ini
    assert mgr.get("theme") == "Light"
    assert mgr.get("sourceLang") == "ja"

    # Migrated relational entities & history match 1:1
    presets = load_capture_presets(mgr)
    assert len(presets) == 1 and presets[0].name == "Visual Novel"
    assert len(hotkeys.load_hotkey_bindings(mgr)) == 3
    assert len(hotkeys.load_custom_actions(mgr)) == 1
    assert len(load_capture_toolbar_items(mgr)) == 2
    assert len(hotkeys.load_snip_menu_items(mgr)) == 1
    assert anki_mod.load_local_decks(mgr) == ["Default", "JP Study"]
    assert len(anki_mod.load_drafts(mgr)) == 2
    assert mgr.get("vision_profiles") == [{"id": "v1", "name": "Vision 1", "model": "gpt-4o"}]

    hist = history_mod.load_history()
    assert len(hist) == 1
    assert hist[0].query == "こんにちは"
    assert hist[0].ocr_image_tags == ["capture_raw"]

    # Subsequent append/delete works on SQLite cleanly
    added = history_mod.append_history({"from": "en", "to": "id", "query": "Test", "result": "Tes", "engine": "None"})
    assert added.id == 1
    history_mod.delete_history_by_ids({0})
    after_del = history_mod.load_history()
    assert len(after_del) == 1
    assert after_del[0].id == 0
    assert after_del[0].query == "Test"

    # restore_defaults clears config tables while preserving translation history
    mgr.restore_defaults()
    assert load_capture_presets(mgr) == []
    assert len(history_mod.load_history()) == 1


def test_sqlite_foreign_key_cascades_and_safe_parent_updates(monkeypatch, tmp_path):
    ini_path, _hist = _seed_legacy_ini_and_history(tmp_path)
    monkeypatch.setattr(settings_mod, "SETTINGS_PATH", str(ini_path))

    mgr = SettingsManager()
    assert mgr.storage_mode == "sqlite"

    # Updating/renaming a preset does NOT trigger ON DELETE CASCADE on children
    p1 = load_capture_presets(mgr)[0]
    save_capture_presets(
        mgr,
        [CapturePreset(p1.id, "Visual Novel Renamed", p1.region, p1.mode, p1.ocr, p1.provider, p1.source, p1.target, p1.output)],
    )
    assert any(b["action"] == f"{CAPTURE_PRESET_ACTION}p1" for b in hotkeys.load_hotkey_bindings(mgr))
    assert any(it["action"] == f"{CAPTURE_PRESET_ACTION}p1" for it in load_capture_toolbar_items(mgr))

    # Deleting the preset cascades at the SQLite foreign-key layer
    summary = delete_capture_preset_cascade(mgr, "p1")
    assert summary["presets"] == 1
    assert summary["hotkeys"] == 1
    assert summary["toolbar_items"] == 1
    assert summary["custom_steps"] == 1
    assert load_capture_presets(mgr) == []
    assert all(b["action"] != f"{CAPTURE_PRESET_ACTION}p1" for b in hotkeys.load_hotkey_bindings(mgr))
    assert all(it["action"] != f"{CAPTURE_PRESET_ACTION}p1" for it in load_capture_toolbar_items(mgr))
    assert len(hotkeys.load_custom_actions(mgr)[0]["steps"]) == 1

    # Deleting an Anki deck cascades to its cards in SQLite
    removed_cards = anki_mod.delete_local_deck(mgr, "JP Study")
    assert removed_cards == 1
    assert anki_mod.load_local_decks(mgr) == ["Default"]
    assert [c.id for c in anki_mod.load_drafts(mgr)] == ["c2"]


def test_failsafe_rollback_and_corrupt_db_recovery(monkeypatch, tmp_path):
    ini_path, hist_path = _seed_legacy_ini_and_history(tmp_path)
    orig_ini_bytes = ini_path.read_bytes()
    orig_hist_bytes = hist_path.read_bytes()
    monkeypatch.setattr(settings_mod, "SETTINGS_PATH", str(ini_path))
    monkeypatch.setattr(history_mod, "_HISTORY_PATH", hist_path)
    monkeypatch.setattr(history_mod, "_DEFAULT_HISTORY_PATH", hist_path)

    # Simulate integrity verification failure during legacy upgrade
    monkeypatch.setattr(
        db_mod.AppDatabase,
        "verify_integrity",
        lambda _self: (False, "simulated integrity error"),
    )
    mgr = SettingsManager()
    assert mgr.storage_mode == "legacy_fallback"
    report = mgr.storage_upgrade_report
    assert report is not None and report.ok is False and report.fallback_active is True
    assert not mgr.database_path.exists()
    assert not mgr.database_path.with_suffix(".db.migrating").exists()
    # Original files untouched and still readable/writable in legacy fallback mode
    assert ini_path.read_bytes() == orig_ini_bytes
    assert hist_path.read_bytes() == orig_hist_bytes
    assert len(load_capture_presets(mgr)) == 1
    assert len(history_mod.load_history()) == 1

    # Corrupt pre-existing DB gets quarantined and degrades cleanly to legacy fallback
    monkeypatch.undo()
    corrupt_ini = tmp_path / "corrupt" / "settings.ini"
    corrupt_ini.parent.mkdir(parents=True, exist_ok=True)
    corrupt_ini.write_text("[General]\ntheme=Dark\n", encoding="utf-8")
    corrupt_db = corrupt_ini.parent / "app_data.db"
    corrupt_db.write_bytes(b"not a valid sqlite database payload")
    monkeypatch.setattr(settings_mod, "SETTINGS_PATH", str(corrupt_ini))

    corrupt_mgr = SettingsManager()
    assert corrupt_mgr.storage_mode == "legacy_fallback"
    c_rep = corrupt_mgr.storage_upgrade_report
    assert c_rep is not None and c_rep.fallback_active is True
    assert c_rep.recovered_corrupt_path and Path(c_rep.recovered_corrupt_path).is_file()


def test_relocate_settings_directory_moves_sqlite_db(monkeypatch, tmp_path):
    default_dir = tmp_path / "cfg_default"
    pointer = default_dir / "settings_location.json"
    monkeypatch.setattr(settings_mod, "DEFAULT_SETTINGS_DIR", default_dir)
    monkeypatch.setattr(settings_mod, "_DEFAULT_SETTINGS_PATH", str(default_dir / "settings.ini"))
    monkeypatch.setattr(settings_mod, "SETTINGS_PATH", str(default_dir / "settings.ini"))
    monkeypatch.setattr(settings_mod, "SETTINGS_LOCATION_FILE", pointer)

    sm = SettingsManager()
    sm.set("theme", "Light")
    save_capture_presets(
        sm,
        [CapturePreset("rel", "RelocateTest", (0, 0, 100, 50), "Floating Window", "Tesseract", "None", "ja", "en", "lens")],
    )
    save_capture_toolbar_items(sm, load_capture_toolbar_items(sm))
    assert (default_dir / "settings.ini").is_file()
    assert (default_dir / "app_data.db").is_file()

    custom_dir = tmp_path / "cfg_custom"
    sm.relocate_settings_directory(custom_dir)
    assert (custom_dir / "settings.ini").is_file()
    assert (custom_dir / "app_data.db").is_file()
    assert sm.get("theme") == "Light"
    assert not (default_dir / "app_data.db").exists()
    assert [p.id for p in load_capture_presets(sm)] == ["rel"]


def test_storage_upgrade_dialog_and_backup_storage_card(app, monkeypatch, tmp_path):
    ini_path, hist_path = _seed_legacy_ini_and_history(tmp_path)
    monkeypatch.setattr(settings_mod, "SETTINGS_PATH", str(ini_path))
    monkeypatch.setattr(history_mod, "_HISTORY_PATH", hist_path)
    monkeypatch.setattr(history_mod, "_DEFAULT_HISTORY_PATH", hist_path)

    mgr = SettingsManager(auto_upgrade=False)
    assert mgr.needs_storage_upgrade() is True

    # 1. Dialog failure -> Retry success -> Continue
    fail_once = [True]
    orig_verify = db_mod.AppDatabase.verify_integrity

    def _flaky_verify(self_db):
        if fail_once[0]:
            fail_once[0] = False
            return False, "simulated first-pass failure"
        return orig_verify(self_db)

    monkeypatch.setattr(db_mod.AppDatabase, "verify_integrity", _flaky_verify)

    setTheme(Theme.DARK, save=False)
    dlg = StorageUpgradeDialog(mgr, auto_start=False)
    try:
        dlg.show()
        rep_fail = dlg.run_upgrade()
        assert rep_fail.ok is False
        assert dlg._btn_retry.isVisible()
        assert dlg._btn_safe_mode.isVisible()

        rep_ok = dlg.run_upgrade()
        assert rep_ok.ok is True
        assert mgr.storage_mode == "sqlite"
        assert dlg._btn_continue.isEnabled()

        setTheme(Theme.LIGHT, save=False)
        app.processEvents()
    finally:
        dlg.close()
        dlg.deleteLater()

    # 2. BackupImportWidget displays SQLite Database status card & counts
    fake_dialog = SimpleNamespace(controller=SimpleNamespace(capture_window=None, ocr=None), s=mgr)
    bw = BackupImportWidget(fake_dialog)
    try:
        assert "SQLite Database" in bw._lbl_storage_status.text()
        assert "Presets: 1" in bw._lbl_storage_counts.text()
        assert bw.btn_verify_db.isEnabled()
        assert bw.btn_upgrade_storage.isHidden()
    finally:
        setTheme(Theme.DARK, save=False)
        bw.close()
        bw.deleteLater()
        app.processEvents()


def test_sqlite_v1_to_v2_migration_and_wal_pragma_reads(monkeypatch, tmp_path):
    ini_path = tmp_path / "settings.ini"
    db_path = tmp_path / "app_data.db"
    monkeypatch.setattr(settings_mod, "SETTINGS_PATH", str(ini_path))

    # Build a legacy schema v1 database (PRAGMA user_version = 1 and pre-v2 anki_cards columns).
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.executescript(
            """
            PRAGMA user_version = 1;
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
            VALUES ('v1card', 0, 'Default', '火', 'fire', '["kanji"]');
            """
        )

    mgr = SettingsManager()
    assert mgr.storage_mode == "sqlite"
    assert mgr.db is not None
    assert mgr.db.verify_integrity() == (True, "ok")

    with closing(sqlite3.connect(str(db_path))) as conn:
        uv = int(conn.execute("PRAGMA user_version").fetchone()[0])
        meta_ver = str(
            conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()[0]
        )
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(anki_cards)").fetchall()}
        reader_tables = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'reader_%'"
            ).fetchall()
        }
        jm = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    assert uv == db_mod.SCHEMA_VERSION == 4
    assert meta_ver == "4"
    assert {
        "reader_categories",
        "reader_books",
        "reader_translations",
        "reader_notes",
        "reader_highlights",
        "reader_bookmarks",
        "reader_glossaries",
        "reader_sessions",
    } <= reader_tables
    assert {
        "sentence",
        "image_path",
        "study_status",
        "review_count",
        "last_reviewed_at",
        "audio_path",
        "due_at",
        "interval_days",
        "ease_factor",
    } <= cols
    assert jm == "wal"

    # Repeated single-connection get_setting() reads preserve WAL mode and return migrated rows.
    for _ in range(3):
        decks = mgr.get("anki_decks")
        cards = mgr.get("anki_drafts")
        assert decks == ["Default"]
        assert len(cards) == 1
        assert cards[0]["id"] == "v1card"
        assert cards[0]["front"] == "火"
        assert cards[0]["study_status"] == "new"
        assert mgr.get("nonexistent_key", "fallback") == "fallback"

    with closing(sqlite3.connect(str(db_path))) as conn:
        assert str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"


def test_delete_anki_deck_and_save_decks_prune_reader_card_links(tmp_path: Path) -> None:
    from dataclasses import asdict

    from screen_translate.core.reader import ReaderBook, ReaderStore

    db_path = tmp_path / "pruning.db"
    db = db_mod.AppDatabase(db_path)
    db.initialize_schema()
    store = ReaderStore(db_path)
    book = store.upsert_book(ReaderBook(id="book_prune", title="Prune Book"))

    db.save_anki_decks(["Default", "JLPT", "Archive"])
    c1 = anki_mod.Flashcard.create("山", "mountain", deck="JLPT")
    c2 = anki_mod.Flashcard.create("川", "river", deck="Archive")
    c3 = anki_mod.Flashcard.create("木", "tree", deck="Default")
    db.save_anki_cards([asdict(c1), asdict(c2), asdict(c3)])
    store.link_card(book.id, c1.id, 0)
    store.link_card(book.id, c2.id, 1)
    store.link_card(book.id, c3.id, 2)
    assert set(store.book_cards(book.id).keys()) == {c1.id, c2.id, c3.id}

    removed = db.delete_anki_deck("JLPT")
    assert removed == 1
    assert set(store.book_cards(book.id).keys()) == {c2.id, c3.id}

    db.save_anki_decks(["Default"])
    assert set(store.book_cards(book.id).keys()) == {c3.id}
    with closing(sqlite3.connect(str(db_path))) as conn:
        orphan_count = conn.execute("SELECT COUNT(*) FROM reader_card_links").fetchone()[0]
    assert orphan_count == 1

