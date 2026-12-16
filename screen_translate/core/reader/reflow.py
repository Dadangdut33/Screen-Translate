"""Smart text reflow, de-hyphenation, CJK line joining, and header/footer cleanup."""

from __future__ import annotations

import itertools
import re
from typing import Any

from screen_translate.core.reader.models import ReaderBlock, normalize_reflow_mode

_PAGE_NUMBER_RE = re.compile(
    r"^(?:[-\u2013\u2014\u2022\u00b7]\s*)?\d{1,5}(?:\s*[-\u2013\u2014\u2022\u00b7])?$|^page\s+\d+(?:\s+of\s+\d+)?$",
    re.IGNORECASE,
)
_DIGIT_NORMALIZE_RE = re.compile(r"\d+")
_WS_RE = re.compile(r"\s+")
_TERMINAL_PUNCT_RE = re.compile(r'[.?!\u3002\uff01\uff1f\u2026\u300d\u300f"\')\]]$')
_BULLET_PREFIX_RE = re.compile(r"^(?:[-*•·▪]|\d+[.)]|\([a-zA-Z0-9]+\))\s+")


def is_cjk_char(ch: str) -> bool:
    """Return True if *ch* is a CJK ideograph, Kana, Hangul, or fullwidth punctuation."""
    if not ch:
        return False
    code = ord(ch)
    return (
        0x3000 <= code <= 0x30FF
        or 0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0xAC00 <= code <= 0xD7AF
        or 0xFF00 <= code <= 0xFFEF
    )


def join_reflow_lines(lines: list[str]) -> str:
    """Join wrapped text lines cleanly with Latin de-hyphenation and CJK space suppression."""
    cleaned = [line.strip() for line in lines if line and line.strip()]
    if not cleaned:
        return ""
    acc = cleaned[0]
    for nxt in cleaned[1:]:
        if (
            len(acc) >= 2
            and acc.endswith("-")
            and acc[-2].isalpha()
            and not is_cjk_char(acc[-2])
            and nxt[0].isalpha()
            and not is_cjk_char(nxt[0])
        ):
            acc = acc[:-1] + nxt
        elif is_cjk_char(acc[-1]) or is_cjk_char(nxt[0]):
            acc = f"{acc}{nxt}"
        else:
            acc = f"{acc} {nxt}"
    return _WS_RE.sub(" ", acc).strip()


def _normalize_margin_signature(text: str) -> str:
    return _DIGIT_NORMALIZE_RE.sub("#", _WS_RE.sub(" ", text).strip()).casefold()


def detect_repeating_margin_lines(doc: Any, *, sample_pages: int = 12) -> set[str]:
    """Identify header/footer text patterns repeated across margin regions of a PDF."""
    total = len(doc)
    if total < 3:
        return set()
    step = max(1, total // max(1, sample_pages))
    indices = list(range(0, total, step))[:sample_pages]
    counts: dict[str, int] = {}

    for page_idx in indices:
        page = doc[page_idx]
        height = float(page.rect.height or 0.0)
        if height <= 0.0:
            continue
        top_limit = height * 0.11
        bottom_limit = height * 0.89
        seen_on_page: set[str] = set()
        try:
            page_dict = page.get_text("dict")
        except Exception:
            continue
        for block in page_dict.get("blocks", ()):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", ()):
                bbox = line.get("bbox", (0, 0, 0, 0))
                if not (bbox[3] <= top_limit or bbox[1] >= bottom_limit):
                    continue
                raw_text = "".join(span.get("text", "") for span in line.get("spans", ())).strip()
                if not raw_text:
                    continue
                sig = _normalize_margin_signature(raw_text)
                if sig and sig not in seen_on_page:
                    seen_on_page.add(sig)
                    counts[sig] = counts.get(sig, 0) + 1

    threshold = max(2, min(len(indices), 3))
    return {sig for sig, count in counts.items() if count >= threshold}


def _is_margin_noise(
    text: str,
    bbox: tuple[float, float, float, float],
    page_height: float,
    repeating_patterns: set[str],
) -> bool:
    if page_height <= 0.0:
        return False
    in_margin = bbox[3] <= page_height * 0.11 or bbox[1] >= page_height * 0.89
    if not in_margin:
        return False
    stripped = _WS_RE.sub(" ", text).strip()
    if _PAGE_NUMBER_RE.match(stripped):
        return True
    return _normalize_margin_signature(stripped) in repeating_patterns


def _extract_raw_pdf_lines(
    page: Any,
    *,
    strip_headers_footers: bool,
    repeating_patterns: set[str],
) -> list[list[tuple[str, tuple[float, float, float, float], float]]]:
    page_height = float(page.rect.height or 0.0)
    try:
        page_dict = page.get_text("dict", sort=True)
    except Exception:
        return []

    block_groups: list[list[tuple[str, tuple[float, float, float, float], float]]] = []
    for block in page_dict.get("blocks", ()):
        if block.get("type") != 0:
            continue
        lines_out: list[tuple[str, tuple[float, float, float, float], float]] = []
        for line in block.get("lines", ()):
            spans = line.get("spans", ())
            text = "".join(str(s.get("text", "")) for s in spans).strip()
            if not text:
                continue
            raw_bbox = line.get("bbox", (0.0, 0.0, 0.0, 0.0))
            bbox = (float(raw_bbox[0]), float(raw_bbox[1]), float(raw_bbox[2]), float(raw_bbox[3]))
            if strip_headers_footers and _is_margin_noise(text, bbox, page_height, repeating_patterns):
                continue
            sizes = [float(s.get("size", 11.0)) for s in spans if str(s.get("text", "")).strip()]
            avg_size = sum(sizes) / len(sizes) if sizes else 11.0
            lines_out.append((text, bbox, avg_size))
        if lines_out:
            block_groups.append(lines_out)
    return block_groups


def _merge_bboxes(bboxes: list[tuple[float, float, float, float]]) -> tuple[float, float, float, float]:
    return (
        min(b[0] for b in bboxes),
        min(b[1] for b in bboxes),
        max(b[2] for b in bboxes),
        max(b[3] for b in bboxes),
    )


def extract_pdf_page_blocks(
    doc: Any,
    page_index: int,
    *,
    reflow_mode: str = "auto",
    strip_headers_footers: bool = True,
    cross_page_merge: bool = False,
    repeating_patterns: set[str] | None = None,
) -> list[ReaderBlock]:
    """Extract paragraph/layout blocks from a PDF page with smart reflow heuristics."""
    if not 0 <= page_index < len(doc):
        return []
    mode = normalize_reflow_mode(reflow_mode)
    patterns = (
        repeating_patterns
        if repeating_patterns is not None
        else (detect_repeating_margin_lines(doc) if strip_headers_footers else set())
    )
    groups = _extract_raw_pdf_lines(
        doc[page_index],
        strip_headers_footers=strip_headers_footers,
        repeating_patterns=patterns,
    )

    blocks: list[ReaderBlock] = []
    for lines in groups:
        if mode == "preserve":
            text = "\n".join(line_text for line_text, _b, _sz in lines).strip()
            if text:
                blocks.append(ReaderBlock(len(blocks), text, _merge_bboxes([b for _t, b, _s in lines]), "p"))
            continue

        if mode == "block":
            text = join_reflow_lines([line_text for line_text, _b, _sz in lines])
            if text:
                blocks.append(ReaderBlock(len(blocks), text, _merge_bboxes([b for _t, b, _s in lines]), "p"))
            continue

        # mode == "auto": split visual blocks cleanly at paragraph breaks while reflowing wraps.
        min_x = min(b[0] for _t, b, _s in lines)
        sub_lines: list[str] = [lines[0][0]]
        sub_bboxes: list[tuple[float, float, float, float]] = [lines[0][1]]

        for prev, curr in itertools.pairwise(lines):
            prev_text, prev_box, prev_size = prev
            curr_text, curr_box, curr_size = curr
            line_h = max(8.0, prev_box[3] - prev_box[1], prev_size)
            v_gap = curr_box[1] - prev_box[3]
            font_jump = abs(curr_size - prev_size) >= max(2.2, prev_size * 0.22)
            indented = (curr_box[0] - min_x) > max(8.0, prev_size * 0.9)
            ends_sentence = bool(_TERMINAL_PUNCT_RE.search(prev_text.rstrip()))
            is_bullet = bool(_BULLET_PREFIX_RE.match(curr_text.lstrip()))

            if v_gap > line_h * 0.72 or font_jump or is_bullet or (ends_sentence and indented):
                joined = join_reflow_lines(sub_lines)
                if joined:
                    tag = "h2" if prev_size >= 15.5 and len(joined) <= 90 else "p"
                    blocks.append(ReaderBlock(len(blocks), joined, _merge_bboxes(sub_bboxes), tag))
                sub_lines = [curr_text]
                sub_bboxes = [curr_box]
            else:
                sub_lines.append(curr_text)
                sub_bboxes.append(curr_box)

        tail_text = join_reflow_lines(sub_lines)
        if tail_text:
            avg_tail_size = lines[-1][2]
            tag = "h2" if avg_tail_size >= 15.5 and len(tail_text) <= 90 else "p"
            blocks.append(ReaderBlock(len(blocks), tail_text, _merge_bboxes(sub_bboxes), tag))

    if cross_page_merge and blocks and page_index + 1 < len(doc):
        last = blocks[-1]
        if not _TERMINAL_PUNCT_RE.search(last.text.rstrip()):
            next_blocks = extract_pdf_page_blocks(
                doc,
                page_index + 1,
                reflow_mode=mode,
                strip_headers_footers=strip_headers_footers,
                cross_page_merge=False,
                repeating_patterns=patterns,
            )
            if next_blocks and next_blocks[0].tag == "p":
                cont = next_blocks[0].text.strip()
                m = re.search(r"[.?!\u3002\uff01\uff1f]", cont)
                snippet = cont[: m.end()].strip() if m is not None else cont[:240].strip()
                if snippet:
                    merged_text = join_reflow_lines([last.text, snippet])
                    blocks[-1] = ReaderBlock(last.index, merged_text, last.bbox, last.tag)

    return blocks


def extract_epub_chapter_blocks(html_bytes: bytes, *, reflow_mode: str = "auto") -> list[ReaderBlock]:
    """Extract clean semantic blocks from an EPUB XHTML chapter."""
    from bs4 import BeautifulSoup, Tag

    mode = normalize_reflow_mode(reflow_mode)
    soup = BeautifulSoup(html_bytes, "html.parser")
    for junk in soup.find_all(["script", "style"]):
        junk.decompose()

    root = soup.body if soup.body is not None else soup
    semantic_tags = ("h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "blockquote", "pre", "dt", "dd")
    semantic_set = set(semantic_tags)

    blocks: list[ReaderBlock] = []
    for node in root.find_all(list(semantic_tags)):
        if not isinstance(node, Tag):
            continue
        # Avoid duplicate extraction of nested block containers (e.g. <p> inside <li> or <blockquote>).
        if any(parent.name in semantic_set for parent in node.parents if isinstance(parent, Tag)):
            continue
        raw = node.get_text("\n" if mode == "preserve" else " ")
        if mode == "preserve":
            lines = [_WS_RE.sub(" ", ln).strip() for ln in raw.splitlines()]
            text = "\n".join(ln for ln in lines if ln).strip()
        else:
            text = _WS_RE.sub(" ", raw).strip()
        if text:
            tag = str(node.name or "p").lower()
            blocks.append(ReaderBlock(len(blocks), text, None, tag))

    if not blocks:
        fallback = root.get_text("\n")
        for line in fallback.splitlines():
            cleaned = _WS_RE.sub(" ", line).strip()
            if cleaned:
                blocks.append(ReaderBlock(len(blocks), cleaned, None, "p"))
    return blocks
