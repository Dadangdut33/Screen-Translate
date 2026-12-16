"""Glossary-aware incremental book & page translation pipeline."""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Sequence

from screen_translate.core.reader.documents import DocumentReader
from screen_translate.core.reader.models import (
    GlossaryEntry,
    ReaderBlock,
    ReaderBook,
    TranslatedBlockItem,
    TranslatedUnit,
    utc_now_iso,
)
from screen_translate.core.reader.store import ReaderStore

_MARKER_PREFIX = "[[[ST_BLK_"
_MARKER_SUFFIX = "]]]"
_MARKER_SPLIT_RE = re.compile(r"\[\[\[ST_BLK_(\d+)\]\]\]")


def apply_glossary_before(text: str, glossary: list[GlossaryEntry]) -> tuple[str, dict[str, str]]:
    """Replace matched glossary terms with opaque placeholders before translation."""
    if not text or not glossary:
        return text, {}

    # Longest-first prevents shorter terms from partially masking longer character names.
    ordered = sorted(
        (g for g in glossary if g.source_term.strip() and g.target_term.strip()),
        key=lambda g: len(g.source_term),
        reverse=True,
    )
    if not ordered:
        return text, {}

    updated = text
    token_map: dict[str, str] = {}
    for idx, entry in enumerate(ordered):
        flags = 0 if entry.case_sensitive else re.IGNORECASE
        pattern = re.compile(re.escape(entry.source_term), flags)
        if not pattern.search(updated):
            continue
        token = f"__STGLOSS{idx}__"
        token_map[token] = entry.target_term
        updated = pattern.sub(token, updated)
    return updated, token_map


def _literal_replacer(replacement: str) -> Callable[[re.Match[str]], str]:
    def _replace(_match: re.Match[str]) -> str:
        return replacement

    return _replace


def restore_glossary_after(text: str, token_map: dict[str, str]) -> str:
    """Restore glossary placeholders with preferred target terms."""
    if not text or not token_map:
        return text
    result = text
    for token, target in token_map.items():
        result = re.sub(re.escape(token), _literal_replacer(target), result, flags=re.IGNORECASE)
    return result


def _translate_single_with_glossary(
    text: str,
    *,
    translate_fn: Callable[[str, str, str], str],
    source_lang: str,
    target_lang: str,
    glossary: list[GlossaryEntry],
) -> str:
    masked, token_map = apply_glossary_before(text, glossary)
    translated = str(translate_fn(masked, source_lang, target_lang) or "").strip()
    return restore_glossary_after(translated, token_map)


def _translate_batch(
    batch: list[ReaderBlock],
    *,
    translate_fn: Callable[[str, str, str], str],
    source_lang: str,
    target_lang: str,
    glossary: list[GlossaryEntry],
    engine_name: str,
    cancel_event: threading.Event | None,
) -> list[TranslatedBlockItem]:
    if not batch:
        return []
    if len(batch) == 1:
        b = batch[0]
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Translation cancelled.")
        txt = _translate_single_with_glossary(
            b.text,
            translate_fn=translate_fn,
            source_lang=source_lang,
            target_lang=target_lang,
            glossary=glossary,
        )
        return [TranslatedBlockItem(index=b.index, text=txt, edited=False, engine=engine_name)]

    payload_parts = [f"{_MARKER_PREFIX}{i}{_MARKER_SUFFIX}\n{b.text}" for i, b in enumerate(batch)]
    joined = "\n\n".join(payload_parts)
    masked, token_map = apply_glossary_before(joined, glossary)
    raw = str(translate_fn(masked, source_lang, target_lang) or "")
    restored = restore_glossary_after(raw, token_map)

    parts = _MARKER_SPLIT_RE.split(restored)
    extracted: dict[int, str] = {}
    # parts layout: [preamble, idx0, body0, idx1, body1, ...]
    for pos in range(1, len(parts) - 1, 2):
        idx_val = int(parts[pos])
        extracted[idx_val] = parts[pos + 1].strip()

    if len(extracted) == len(batch):
        return [
            TranslatedBlockItem(index=b.index, text=extracted[i], edited=False, engine=engine_name)
            for i, b in enumerate(batch)
        ]

    # Fallback: backend altered block markers; translate individually for 1-to-1 alignment.
    items: list[TranslatedBlockItem] = []
    for b in batch:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Translation cancelled.")
        txt = _translate_single_with_glossary(
            b.text,
            translate_fn=translate_fn,
            source_lang=source_lang,
            target_lang=target_lang,
            glossary=glossary,
        )
        items.append(TranslatedBlockItem(index=b.index, text=txt, edited=False, engine=engine_name))
    return items


def translate_unit_blocks(
    blocks: list[ReaderBlock],
    *,
    translate_fn: Callable[[str, str, str], str],
    source_lang: str,
    target_lang: str,
    glossary: Sequence[GlossaryEntry] = (),
    engine_name: str = "",
    cancel_event: threading.Event | None = None,
    chunk_char_limit: int = 2800,
) -> list[TranslatedBlockItem]:
    """Translate *blocks* into aligned ``TranslatedBlockItem``s with glossary enforcement."""
    non_empty = [b for b in blocks if b.text.strip()]
    if not non_empty:
        return [TranslatedBlockItem(index=b.index, text="", edited=False, engine=engine_name) for b in blocks]

    batches: list[list[ReaderBlock]] = []
    current_batch: list[ReaderBlock] = []
    current_chars = 0
    for block in blocks:
        if not block.text.strip():
            continue
        est = len(block.text) + 24
        if current_batch and (current_chars + est > chunk_char_limit or len(current_batch) >= 24):
            batches.append(current_batch)
            current_batch = []
            current_chars = 0
        current_batch.append(block)
        current_chars += est
    if current_batch:
        batches.append(current_batch)

    translated_map: dict[int, TranslatedBlockItem] = {}
    for batch in batches:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Translation cancelled.")
        for item in _translate_batch(
            batch,
            translate_fn=translate_fn,
            source_lang=source_lang,
            target_lang=target_lang,
            glossary=list(glossary),
            engine_name=engine_name,
            cancel_event=cancel_event,
        ):
            translated_map[item.index] = item

    return [
        translated_map.get(
            b.index,
            TranslatedBlockItem(index=b.index, text="", edited=False, engine=engine_name),
        )
        for b in blocks
    ]


def translate_toc_titles(
    titles: Sequence[str],
    *,
    translate_fn: Callable[[str, str, str], str],
    source_lang: str,
    target_lang: str,
    glossary: Sequence[GlossaryEntry] = (),
    cancel_event: threading.Event | None = None,
) -> dict[str, str]:
    """Translate unique TOC entry titles in batches and return ``{orig_title: translated_title}``."""
    unique_titles: list[str] = []
    seen: set[str] = set()
    for raw in titles:
        cleaned = str(raw or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            unique_titles.append(cleaned)
    if not unique_titles:
        return {}

    blocks = [ReaderBlock(index=i, text=t, tag="h2") for i, t in enumerate(unique_titles)]
    translated_items = translate_unit_blocks(
        blocks,
        translate_fn=translate_fn,
        source_lang=source_lang,
        target_lang=target_lang,
        glossary=glossary,
        cancel_event=cancel_event,
    )
    out: dict[str, str] = {}
    for orig, item in zip(unique_titles, translated_items, strict=False):
        tr = item.text.strip()
        if tr:
            out[orig] = tr
    return out


def translate_book_units(
    book: ReaderBook,
    store: ReaderStore,
    *,
    translate_fn: Callable[[str, str, str], str],
    source_lang: str,
    target_lang: str,
    engine_name: str = "",
    reflow_mode: str = "auto",
    strip_headers_footers: bool = True,
    cross_page_merge: bool = False,
    use_glossary: bool = True,
    skip_cached: bool = True,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
    on_unit_saved: Callable[[int], None] | None = None,
) -> dict[str, int]:
    """Translate every page/chapter of *book* into SQLite incrementally (cancel & resume safe)."""
    glossary = store.list_glossary(book.id) if use_glossary else []
    cached = store.list_translated_unit_indices(book.id, target_lang) if skip_cached else set()

    translated_count = 0
    skipped_count = 0
    with DocumentReader(book) as doc:
        total = doc.unit_count()
        is_epub = book.format == "epub"
        page_offsets, total_vpages = doc.epub_virtual_page_map() if is_epub else ([], 0)

        def _stage_label(unit_idx: int, action: str) -> str:
            if not is_epub or unit_idx >= len(page_offsets) or total_vpages <= 0:
                return f"{action}{doc.unit_label(unit_idx)} / {total}"
            p_start = page_offsets[unit_idx] + 1
            p_end = (
                page_offsets[unit_idx + 1] if unit_idx + 1 < len(page_offsets) else total_vpages
            )
            pg_str = f"Page {p_start}" if p_start >= p_end else f"Pages {p_start}-{p_end}"
            return f"{action}Chapter {unit_idx + 1}/{total} ({pg_str} / {total_vpages})"

        for unit_idx in range(total):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Book translation cancelled.")
            if unit_idx in cached:
                skipped_count += 1
                if on_progress is not None:
                    on_progress(unit_idx + 1, total, f"{_stage_label(unit_idx, '')}: cached")
                continue

            if on_progress is not None:
                on_progress(unit_idx + 1, total, f"{_stage_label(unit_idx, 'Translating ')}…")
            blocks = doc.extract_unit_blocks(
                unit_idx,
                reflow_mode=reflow_mode,
                strip_headers_footers=strip_headers_footers,
                cross_page_merge=cross_page_merge,
            )
            items = translate_unit_blocks(
                blocks,
                translate_fn=translate_fn,
                source_lang=source_lang,
                target_lang=target_lang,
                glossary=glossary,
                engine_name=engine_name,
                cancel_event=cancel_event,
            )
            store.save_translation(
                TranslatedUnit(
                    book_id=book.id,
                    unit_index=unit_idx,
                    target_lang=target_lang,
                    engine=engine_name,
                    source_blocks=tuple(blocks),
                    translated_blocks=tuple(items),
                    updated_at=utc_now_iso(),
                )
            )
            translated_count += 1
            if on_unit_saved is not None:
                on_unit_saved(unit_idx)

    latest = store.get_book(book.id) or book
    langs = list(latest.target_langs)
    if target_lang and target_lang not in langs:
        langs.append(target_lang)
    store.upsert_book(
        ReaderBook(
            **{
                **latest.__dict__,
                "source_lang": source_lang or latest.source_lang,
                "target_langs": tuple(langs),
            }
        )
    )
    return {"total": total, "translated_units": translated_count, "skipped_units": skipped_count}
