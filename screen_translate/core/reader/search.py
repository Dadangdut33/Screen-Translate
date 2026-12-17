"""Scoped document search engine with safe regex validation, cancellation, and exact spans."""

from __future__ import annotations

import re
import threading
import time

from screen_translate.core.reader.documents import DocumentReader
from screen_translate.core.reader.models import BookSearchMatch, BookSearchResult, ReaderBook
from screen_translate.core.reader.store import ReaderStore

_MAX_REGEX_LEN = 300
_QUANTIFIERS = frozenset("+*?{")


def _strip_escapes_and_classes(pattern: str) -> str:
    """Replace escaped chars and bracket character classes so structural regex checks avoid false positives."""
    out: list[str] = []
    i = 0
    in_class = False
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\" and i + 1 < n:
            out.append("x")
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
                out.append("x")
            i += 1
            continue
        if ch == "[":
            in_class = True
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def validate_safe_regex(pattern: str) -> str | None:
    """Validate regex syntax and reject catastrophic nested-quantifier / backtracking patterns."""
    if not pattern:
        return "Enter a regular expression."
    if len(pattern) > _MAX_REGEX_LEN:
        return f"Regex pattern is too long (limit {_MAX_REGEX_LEN} characters)."
    stripped = _strip_escapes_and_classes(pattern)

    stack: list[dict[str, bool]] = []
    n = len(stripped)
    i = 0
    while i < n:
        ch = stripped[i]
        if ch == "(":
            stack.append({"has_quant": False, "has_alt": False})
        elif ch == "|" and stack:
            stack[-1]["has_alt"] = True
        elif ch in _QUANTIFIERS and stack:
            stack[-1]["has_quant"] = True
        elif ch == ")" and stack:
            frame = stack.pop()
            j = i + 1
            if j < n and stripped[j] in _QUANTIFIERS:
                if frame["has_quant"] or frame["has_alt"]:
                    return "Regex rejected: nested quantifiers or repeated alternation may freeze search."
                if stack:
                    stack[-1]["has_quant"] = True
        i += 1

    if re.search(r"\\[1-9]", pattern) and any(q in stripped for q in _QUANTIFIERS):
        return "Regex rejected: quantified backreferences are not allowed."

    try:
        re.compile(pattern)
    except re.error as exc:
        return f"Invalid regex: {exc}"
    return None


def _uses_space_word_boundary(ch: str) -> bool:
    """Return True for spaced-script word characters where ``\\w`` word boundaries apply."""
    if not (ch == "_" or ch.isalnum()):
        return False
    cp = ord(ch)
    # CJK / Kana / Hangul scripts typically omit spaces between words.
    if (
        0x3040 <= cp <= 0x30FF
        or 0x3400 <= cp <= 0x4DBF
        or 0x4E00 <= cp <= 0x9FFF
        or 0xAC00 <= cp <= 0xD7AF
    ):
        return False
    return True


def compile_search_pattern(
    query: str,
    *,
    case_sensitive: bool = False,
    whole_word: bool = False,
    use_regex: bool = False,
) -> tuple[re.Pattern[str] | None, str]:
    """Compile search query into a Python ``re.Pattern`` or return ``(None, error_message)``."""
    raw = query if use_regex else query.strip()
    if not raw:
        return (None, "")

    flags = 0 if case_sensitive else re.IGNORECASE
    if use_regex:
        err = validate_safe_regex(raw)
        if err:
            return (None, err)
        expr = f"(?<!\\w)(?:{raw})(?!\\w)" if whole_word else raw
    else:
        escaped = re.escape(raw)
        if whole_word:
            prefix = r"(?<!\w)" if _uses_space_word_boundary(raw[0]) else ""
            suffix = r"(?!\w)" if _uses_space_word_boundary(raw[-1]) else ""
            expr = f"{prefix}{escaped}{suffix}"
        else:
            expr = escaped

    try:
        return (re.compile(expr, flags), "")
    except re.error as exc:
        return (None, f"Invalid regex: {exc}")


def _build_snippet(
    text: str,
    start: int,
    end: int,
    *,
    before: int = 28,
    after: int = 44,
) -> tuple[str, int, int]:
    w_start = max(0, start - before)
    w_end = min(len(text), end + after)
    # Replace whitespace control chars 1-for-1 so character spans inside snippet match exactly.
    window = "".join(" " if ch in "\r\n\t" else ch for ch in text[w_start:w_end])
    match_s = start - w_start
    match_e = end - w_start
    if w_start > 0:
        window = "…" + window
        match_s += 1
        match_e += 1
    if w_end < len(text):
        window = window + "…"
    return (window, match_s, match_e)


def _scan_block_text(
    pattern: re.Pattern[str],
    text: str,
    *,
    unit_index: int,
    block_index: int,
    pane: str,
    target_lang: str,
    remaining: int,
) -> list[BookSearchMatch]:
    hits: list[BookSearchMatch] = []
    if not text or remaining <= 0:
        return hits
    occ = 0
    for m in pattern.finditer(text):
        s, e = m.span()
        if e <= s:
            continue
        snippet, ms, me = _build_snippet(text, s, e)
        hits.append(
            BookSearchMatch(
                unit_index=unit_index,
                block_index=block_index,
                pane=pane,
                snippet=snippet,
                target_lang=target_lang,
                char_start=s,
                char_end=e,
                snippet_match_start=ms,
                snippet_match_end=me,
                occurrence_in_block=occ,
            )
        )
        occ += 1
        if len(hits) >= remaining:
            break
    return hits


def search_book(
    book: ReaderBook,
    store: ReaderStore,
    query: str,
    *,
    scope: str = "both",
    search_range: str = "document",
    current_unit: int = 0,
    target_lang: str = "",
    case_sensitive: bool = False,
    whole_word: bool = False,
    use_regex: bool = False,
    reflow_mode: str = "auto",
    strip_headers_footers: bool = True,
    cross_page_merge: bool = False,
    max_results: int = 500,
    cancel_event: threading.Event | None = None,
    timeout_s: float = 4.0,
) -> BookSearchResult:
    """Search original blocks and/or saved translations without triggering OCR or network translation."""
    clean_scope = scope if scope in {"original", "translated", "both"} else "both"
    clean_range = search_range if search_range in {"document", "current"} else "document"
    pattern, err = compile_search_pattern(
        query,
        case_sensitive=case_sensitive,
        whole_word=whole_word,
        use_regex=use_regex,
    )
    if err:
        return BookSearchResult(matches=[], error=err)
    if pattern is None:
        return BookSearchResult(matches=[])

    started = time.monotonic()
    matches: list[BookSearchMatch] = []
    truncated = False
    units_scanned = 0
    untranslated_units = 0
    empty_source_units = 0

    with DocumentReader(book) as bg_doc:
        total = bg_doc.unit_count()
        if clean_range == "current":
            units = [current_unit] if 0 <= current_unit < total else []
        else:
            units = list(range(total))

        for unit_idx in units:
            if cancel_event is not None and cancel_event.is_set():
                return BookSearchResult(
                    matches=matches,
                    truncated=truncated,
                    units_scanned=units_scanned,
                    untranslated_units=untranslated_units,
                    empty_source_units=empty_source_units,
                    cancelled=True,
                )
            if (time.monotonic() - started) > timeout_s:
                return BookSearchResult(
                    matches=matches,
                    truncated=True,
                    error="Search timed out after partial scan.",
                    units_scanned=units_scanned,
                    untranslated_units=untranslated_units,
                    empty_source_units=empty_source_units,
                )

            units_scanned += 1
            if clean_scope in {"original", "both"}:
                orig_blocks = bg_doc.extract_unit_blocks(
                    unit_idx,
                    reflow_mode=reflow_mode,
                    strip_headers_footers=strip_headers_footers,
                    cross_page_merge=cross_page_merge,
                )
                if not any(b.text.strip() for b in orig_blocks):
                    empty_source_units += 1
                else:
                    for block in orig_blocks:
                        if cancel_event is not None and cancel_event.is_set():
                            return BookSearchResult(
                                matches=matches,
                                truncated=truncated,
                                units_scanned=units_scanned,
                                untranslated_units=untranslated_units,
                                empty_source_units=empty_source_units,
                                cancelled=True,
                            )
                        rem = max_results - len(matches)
                        if rem <= 0:
                            truncated = True
                            break
                        matches.extend(
                            _scan_block_text(
                                pattern,
                                block.text,
                                unit_index=unit_idx,
                                block_index=block.index,
                                pane="original",
                                target_lang="",
                                remaining=rem,
                            )
                        )
                        if len(matches) >= max_results:
                            truncated = True
                            break

            if clean_scope in {"translated", "both"} and not truncated:
                tr_unit = store.load_translation(book.id, unit_idx, target_lang) if target_lang else None
                if tr_unit is None or not tr_unit.translated_blocks:
                    untranslated_units += 1
                else:
                    for tb in tr_unit.translated_blocks:
                        if cancel_event is not None and cancel_event.is_set():
                            return BookSearchResult(
                                matches=matches,
                                truncated=truncated,
                                units_scanned=units_scanned,
                                untranslated_units=untranslated_units,
                                empty_source_units=empty_source_units,
                                cancelled=True,
                            )
                        rem = max_results - len(matches)
                        if rem <= 0:
                            truncated = True
                            break
                        matches.extend(
                            _scan_block_text(
                                pattern,
                                tb.text,
                                unit_index=unit_idx,
                                block_index=tb.index,
                                pane="translated",
                                target_lang=target_lang,
                                remaining=rem,
                            )
                        )
                        if len(matches) >= max_results:
                            truncated = True
                            break

            if truncated:
                break

    matches.sort(
        key=lambda m: (
            m.unit_index,
            m.block_index,
            0 if m.pane == "original" else 1,
            m.char_start,
        )
    )
    return BookSearchResult(
        matches=matches,
        truncated=truncated,
        units_scanned=units_scanned,
        untranslated_units=untranslated_units,
        empty_source_units=empty_source_units,
    )
