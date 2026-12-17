from dataclasses import replace
from pathlib import Path

import pytest

from screen_translate.core.reader import ReaderBlock, ReaderBook, ReaderStore, TranslatedBlockItem, TranslatedUnit


def test_revision_roundtrip(tmp_path: Path) -> None:
    store = ReaderStore(tmp_path / "reader.db")
    store.upsert_book(ReaderBook("b", "Demo"))
    unit = TranslatedUnit("b", 0, "en", "Mock", (ReaderBlock(0, "Hola"),), (TranslatedBlockItem(0, "Hi"),))
    store.save_translation(unit)
    store.save_translation(unit)
    assert not store.revisions("b", 0, "en")
    store.update_single_translated_block("b", 0, "en", 0, "Hello")
    saved = store.revisions("b", 0, "en")[0]
    assert saved.translated_blocks == unit.translated_blocks
    store.save_translation(replace(saved, updated_at=""))
    assert store.revisions("b", 0, "en")[0].translated_blocks[0].edited
    assert not store.revisions("b", 0, "fr")
    store.delete_book("b")
    assert not store.revisions("b", 0, "en")


def test_protected_batch_merge(tmp_path: Path) -> None:
    store = ReaderStore(tmp_path / "reader.db")
    store.upsert_book(ReaderBook("b", "Demo"))
    unit = TranslatedUnit("b", 0, "en", "Mock", (ReaderBlock(0, "Hola"),), (TranslatedBlockItem(0, "Hi"),))
    store.save_translation(unit)
    store.update_single_translated_block("b", 0, "en", 0, "Hello")
    store.save_translation(unit, protect_edits=True)
    assert store.load_translation("b", 0, "en").translated_blocks[0].text == "Hello"
    with pytest.raises(ValueError, match="layout"):
        store.save_translation(replace(unit, source_blocks=()), protect_edits=True)
    store.save_translation(unit, protect_edits=False)
    assert store.load_translation("b", 0, "en").translated_blocks == unit.translated_blocks


def test_reading_streak_and_pace(tmp_path: Path) -> None:
    from datetime import date, datetime, time, timedelta

    from screen_translate.core.reader import ReaderSession

    store = ReaderStore(tmp_path / "reader.db")
    store.upsert_book(ReaderBook("b", "Demo"))
    assert store.reading_pace("b", 15, 1) == 0
    for i, ago in enumerate((1, 1, 2, 4)):
        day = date.today() - timedelta(days=ago)
        started = datetime.combine(day, time(12)).astimezone().isoformat()
        store.record_session(ReaderSession(str(i), "b", started, 120, 2))
    assert store.reading_streak() == 2
    assert store.reading_streak(active_today=True) == 3
    assert store.reading_pace("b", 60, 1) == 60
