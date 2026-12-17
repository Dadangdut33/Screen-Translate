from dataclasses import replace
from pathlib import Path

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
