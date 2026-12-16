"""Multilingual dictionary lookup service (no API key required).

Provider chain:
1. Jisho.org API for Japanese words (readings/furigana, parts of speech, meanings).
2. FreeDictionaryAPI (Wiktionary-backed, 100+ languages) for language-specific entries.
3. Wikimedia Wiktionary REST API as a broad cross-language fallback.

Pure Python module (no Qt imports).
"""

from __future__ import annotations

import html
import logging
import re
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

_USER_AGENT = "ScreenTranslate/1.0 (https://github.com/Dadangdut33/Screen-Translate)"
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_JAPANESE_CHAR_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\u4e00-\u9fff]")
_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
_KANJI_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf々]")
_HIRAGANA_RE = re.compile(r"[\u3040-\u309fー]")
_KATAKANA_RE = re.compile(r"[\u30a0-\u30ff\u31f0-\u31ffー]")
_THAI_RE = re.compile(r"[\u0e00-\u0e7f]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")
_UKRAINIAN_CHAR_RE = re.compile(r"[єіїґЄІЇҐ]")
_ARABIC_RE = re.compile(r"[\u0600-\u06ff]")
_PERSIAN_CHAR_RE = re.compile(r"[پچژگ]")
_HEBREW_RE = re.compile(r"[\u0590-\u05ff]")
_GREEK_RE = re.compile(r"[\u0370-\u03ff]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097f]")
_VIETNAMESE_CHAR_RE = re.compile(r"[ăâđêôơưĂÂĐÊÔƠƯ\u1ea0-\u1ef9]")
_WORD_CHAR_RE = re.compile(r"[\w'-]")
_TOKENIZE_RE = re.compile(
    r"[\u4e00-\u9fff\u3400-\u4dbf々]+|[\u30a0-\u30ff\u31f0-\u31ffー]+|[\u3040-\u309fー]+|[\u0e00-\u0e7f]+|[^\s\u3040-\u30ff\u31f0-\u31ff\u4e00-\u9fff\u3400-\u4dbf\u0e00-\u0e7f]+|\s+"
)

_TOKENIZER_LOCK = threading.Lock()
_JANOME_TOKENIZER: Any = None
_JANOME_FAILED = False
_BUDOUX_ZH: Any = None
_BUDOUX_TH: Any = None
_BUDOUX_FAILED = False
_PUNCT_STRIP = (
    " \t\r\n.,;:!?\"'()[]{}<>«»“”\u2018\u2019—\u2013-…/\\|`~@#$%^&*+="
    "。、\uff01\uff1f「」『』\uff08\uff09【】《》・"
)

_CACHE_LOCK = threading.Lock()
_CACHE: dict[tuple[str, str, str], list[DictionaryEntry]] = {}
_CACHE_MAX = 256
_WIKI_CODE_RE = re.compile(r"^[a-z]{2,3}$")
_OL_BLOCK_RE = re.compile(r"<ol([^>]*)>(.*?)</ol>", flags=re.S | re.I)
_NESTED_LIST_RE = re.compile(r"<(ul|dl)[^>]*>.*?</\1>", flags=re.S | re.I)
_LI_BLOCK_RE = re.compile(r"<li[^>]*>(.*?)</li>", flags=re.S | re.I)


@dataclass(slots=True)
class DictionarySense:
    """One definition sense with optional example sentences and synonyms."""

    definition: str
    examples: list[str] = field(default_factory=list)
    synonyms: list[str] = field(default_factory=list)


@dataclass(slots=True)
class DictionaryEntry:
    """Grouped dictionary entry for one part of speech / reading."""

    word: str
    language: str
    part_of_speech: str = ""
    phonetic: str = ""
    audio_url: str = ""
    senses: list[DictionarySense] = field(default_factory=list)
    synonyms: list[str] = field(default_factory=list)
    source_name: str = ""
    source_url: str = ""


def clean_lookup_word(raw: str) -> str:
    """Strip surrounding punctuation and excess whitespace from a clicked/selected word."""
    cleaned = str(raw or "").strip(_PUNCT_STRIP)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def _char_script_group(ch: str) -> str:
    if _KANJI_RE.match(ch):
        return "kanji"
    if _KATAKANA_RE.match(ch):
        return "katakana"
    if _HIRAGANA_RE.match(ch):
        return "hiragana"
    if _THAI_RE.match(ch):
        return "thai"
    if _WORD_CHAR_RE.match(ch):
        return "word"
    return "other"


def _get_janome_tokenizer() -> Any:
    global _JANOME_TOKENIZER, _JANOME_FAILED
    if _JANOME_TOKENIZER is not None or _JANOME_FAILED:
        return _JANOME_TOKENIZER
    try:
        from janome.tokenizer import Tokenizer

        instance = Tokenizer()
    except Exception:
        with _TOKENIZER_LOCK:
            _JANOME_FAILED = True
        logger.debug("Janome tokenizer unavailable", exc_info=True)
        return None
    with _TOKENIZER_LOCK:
        if _JANOME_TOKENIZER is None:
            _JANOME_TOKENIZER = instance
        return _JANOME_TOKENIZER


def _get_budoux_parser(kind: str) -> Any:
    global _BUDOUX_ZH, _BUDOUX_TH, _BUDOUX_FAILED
    if _BUDOUX_FAILED:
        return None
    if kind == "zh" and _BUDOUX_ZH is not None:
        return _BUDOUX_ZH
    if kind == "th" and _BUDOUX_TH is not None:
        return _BUDOUX_TH
    try:
        import budoux

        parsed = (
            budoux.load_default_simplified_chinese_parser()
            if kind == "zh"
            else budoux.load_default_thai_parser()
        )
    except Exception:
        with _TOKENIZER_LOCK:
            _BUDOUX_FAILED = True
        logger.debug("BudouX parser unavailable", exc_info=True)
        return None
    with _TOKENIZER_LOCK:
        if kind == "zh":
            if _BUDOUX_ZH is None:
                _BUDOUX_ZH = parsed
            return _BUDOUX_ZH
        if _BUDOUX_TH is None:
            _BUDOUX_TH = parsed
        return _BUDOUX_TH


def warmup_dictionary_tokenizers() -> None:
    """Preload optional CJK/Thai tokenizers off the GUI thread so first hover/click never stalls."""
    _get_janome_tokenizer()
    _get_budoux_parser("zh")
    _get_budoux_parser("th")
    _tokenize_line_cached.cache_clear()


def _merge_japanese_tokens(
    raw_tokens: list[tuple[str, int, int, str, str]],
) -> tuple[tuple[str, int, int, str], ...]:
    """Merge Japanese polite/inflection tails (e.g. おはようございます, 食べました) into one word span."""
    merged: list[tuple[str, int, int, str]] = []
    i = 0
    n = len(raw_tokens)
    while i < n:
        surface, start, end, pos, base = raw_tokens[i]
        is_interj = pos.startswith("感動詞")
        is_sahen_noun = pos.startswith("名詞,サ変接続")
        is_verb_or_adj = pos.startswith("動詞,自立") or pos.startswith("形容詞,自立")

        if not (is_interj or is_sahen_noun or is_verb_or_adj):
            lookup = base if base and base != "*" else surface
            merged.append((surface, start, end, lookup))
            i += 1
            continue

        cur_surface = surface
        cur_end = end
        j = i + 1

        if is_sahen_noun and j < n:
            next_surf, _ns, next_end, next_pos, next_base = raw_tokens[j]
            if next_pos.startswith("動詞,自立") and next_base == "する":
                cur_surface += next_surf
                cur_end = next_end
                j += 1

        while j < n:
            next_surf, _ns, next_end, next_pos, _nb = raw_tokens[j]
            if next_pos.startswith(("助動詞", "動詞,非自立", "動詞,接尾")):
                cur_surface += next_surf
                cur_end = next_end
                j += 1
                continue
            if (
                (is_sahen_noun or is_verb_or_adj)
                and next_pos.startswith("助詞,接続助詞")
                and next_surf in {"て", "で"}
            ):
                cur_surface += next_surf
                cur_end = next_end
                j += 1
                continue
            break

        if is_interj:
            lookup = cur_surface
        elif is_sahen_noun:
            lookup = surface
        else:
            lookup = base if base and base != "*" else surface

        merged.append((cur_surface, start, cur_end, lookup))
        i = j

    return tuple(merged)


@lru_cache(maxsize=256)
def _tokenize_line_cached(text: str) -> tuple[tuple[str, int, int, str], ...]:
    """Tokenize one line into ``(surface, start, end, lookup_form)`` tuples.

    Uses Janome for Japanese (real morphological words + merged polite/inflection tails),
    BudouX for Chinese and Thai, and fast regex for space-separated scripts.
    """
    if not text:
        return ()

    # Japanese: any text containing Hiragana or Katakana
    if _KANA_RE.search(text):
        tok = _get_janome_tokenizer()
        if tok is not None:
            raw_tokens: list[tuple[str, int, int, str, str]] = []
            offset = 0
            try:
                for token in tok.tokenize(text):
                    surface = str(token.surface)
                    idx = text.find(surface, offset)
                    if idx < 0:
                        idx = offset
                    end = idx + len(surface)
                    offset = end
                    pos = str(getattr(token, "part_of_speech", "") or "")
                    base = str(getattr(token, "base_form", "") or "").strip()
                    raw_tokens.append((surface, idx, end, pos, base))
                return _merge_japanese_tokens(raw_tokens)
            except Exception:
                logger.debug("Janome tokenization failed; falling back", exc_info=True)

    # Chinese (Hanzi without Kana) or Thai via Google BudouX
    if _KANJI_RE.search(text) and not _KANA_RE.search(text):
        parser = _get_budoux_parser("zh")
        if parser is not None:
            spans = []
            offset = 0
            for chunk in parser.parse(text):
                end = offset + len(chunk)
                spans.append((chunk, offset, end, chunk))
                offset = end
            return tuple(spans)

    if _THAI_RE.search(text):
        parser = _get_budoux_parser("th")
        if parser is not None:
            spans = []
            offset = 0
            for chunk in parser.parse(text):
                end = offset + len(chunk)
                spans.append((chunk, offset, end, chunk))
                offset = end
            return tuple(spans)

    return ()


def _can_tokenize_without_loading(text: str) -> bool:
    if _KANA_RE.search(text):
        return _JANOME_TOKENIZER is not None or _JANOME_FAILED
    if _KANJI_RE.search(text) and not _KANA_RE.search(text):
        return _BUDOUX_ZH is not None or _BUDOUX_FAILED
    if _THAI_RE.search(text):
        return _BUDOUX_TH is not None or _BUDOUX_FAILED
    return True


def segment_word_at_index(text: str, index: int, *, allow_load: bool = True) -> tuple[str, int, int] | None:
    """Extract a smart word span ``(lookup_word, start, end)`` around *index* in *text*.

    Uses real morphological tokenization (Janome for Japanese, BudouX for Chinese/Thai)
    when available, falling back to script-run segmentation for space-separated languages.
    """
    if not text:
        return None
    n = len(text)
    pos = max(0, min(index, n - 1))

    # 1. Morphological / ML tokenization for Japanese, Chinese, and Thai
    tokens = _tokenize_line_cached(text) if (allow_load or _can_tokenize_without_loading(text)) else ()
    if tokens:
        for surface, start, end, lookup in tokens:
            if start <= pos < end:
                cleaned = clean_lookup_word(lookup) or clean_lookup_word(surface)
                if not cleaned:
                    return None
                lead = len(surface) - len(surface.lstrip(_PUNCT_STRIP))
                trail = len(surface) - len(surface.rstrip(_PUNCT_STRIP))
                span_start = start + lead
                span_end = max(span_start + 1, end - trail)
                return cleaned, span_start, span_end

    # 2. Standard word segmentation for space-separated languages
    group = _char_script_group(text[pos])
    if group == "other" and pos > 0:
        prev_group = _char_script_group(text[pos - 1])
        if prev_group != "other":
            pos -= 1
            group = prev_group
    if group == "other":
        return None

    start = pos
    while start > 0 and _char_script_group(text[start - 1]) == group:
        start -= 1
    end = pos + 1
    while end < n and _char_script_group(text[end]) == group:
        end += 1

    raw = text[start:end]
    cleaned = clean_lookup_word(raw)
    if not cleaned:
        return None
    lead = len(raw) - len(raw.lstrip(_PUNCT_STRIP))
    trail = len(raw) - len(raw.rstrip(_PUNCT_STRIP))
    span_start = start + lead
    span_end = max(span_start + 1, end - trail)
    return cleaned, span_start, span_end


_SPACELESS_SCRIPT_CHAR_RE = re.compile(
    r"[\u3040-\u30ff\u31f0-\u31ff\u4e00-\u9fff\u3400-\u4dbf々\u0e00-\u0e7f]"
)


def split_text_tokens(text: str, *, allow_load: bool = True) -> list[str]:
    """Split text into displayable word tokens (Janome for Japanese, BudouX for Chinese/Thai)."""
    raw = str(text or "")
    if not raw:
        return []
    tokens = _tokenize_line_cached(raw) if (allow_load or _can_tokenize_without_loading(raw)) else ()
    if tokens:
        return [surface for surface, _s, _e, _l in tokens]
    return _TOKENIZE_RE.findall(raw)


def join_selected_words(words: Sequence[str]) -> str:
    """Join multi-selected words using ``""`` for spaceless scripts and ``" "`` otherwise."""
    cleaned = [part for raw in words if (part := clean_lookup_word(raw))]
    if not cleaned:
        return ""
    out: list[str] = [cleaned[0]]
    for part in cleaned[1:]:
        prev = out[-1]
        if _SPACELESS_SCRIPT_CHAR_RE.match(prev[-1]) and _SPACELESS_SCRIPT_CHAR_RE.match(part[0]):
            out.append(part)
        else:
            out.append(f" {part}")
    return "".join(out)


def normalize_dict_lang(lang: str) -> str:
    """Normalize a translation language code like 'zh-CN' or 'auto' for dictionary APIs."""
    code = str(lang or "").strip().lower().replace("_", "-")
    if not code or code == "auto":
        return "auto"
    aliases = {
        "zh-cn": "zh",
        "zh-tw": "zh",
        "zh-hans": "zh",
        "zh-hant": "zh",
        "pt-br": "pt",
        "pt-pt": "pt",
        "fr-ca": "fr",
        "iw": "he",
        "jw": "jv",
        "jpn": "ja",
        "eng": "en",
        "ind": "id",
        "kor": "ko",
        "spa": "es",
        "fra": "fr",
        "deu": "de",
        "rus": "ru",
    }
    if code in aliases:
        return aliases[code]
    if "-" in code:
        return code.split("-", 1)[0]
    return code


def _strip_html(raw: str) -> str:
    text = _HTML_TAG_RE.sub("", str(raw or ""))
    text = html.unescape(text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def _has_japanese(text: str) -> bool:
    return bool(_JAPANESE_CHAR_RE.search(text))


def detect_word_language(text: str, *, preferred_lang: str = "") -> str:
    """Detect a likely dictionary language code from *text* scripts.

    Returns a short normalized language code when the script uniquely or strongly
    identifies a language (e.g. Kana -> ``ja``, Hangul -> ``ko``), or ``"auto"``
    for ambiguous Latin / Hanzi text so cross-language lookup can match broadly.
    """
    cleaned = clean_lookup_word(text)
    if not cleaned:
        return "auto"
    if _KANA_RE.search(cleaned):
        return "ja"
    if _HANGUL_RE.search(cleaned):
        return "ko"
    if _KANJI_RE.search(cleaned):
        pref = normalize_dict_lang(preferred_lang)
        if pref in {"ja", "zh"}:
            return pref
        return "auto"
    if _THAI_RE.search(cleaned):
        return "th"
    if _CYRILLIC_RE.search(cleaned):
        return "uk" if _UKRAINIAN_CHAR_RE.search(cleaned) else "ru"
    if _ARABIC_RE.search(cleaned):
        return "fa" if _PERSIAN_CHAR_RE.search(cleaned) else "ar"
    if _HEBREW_RE.search(cleaned):
        return "he"
    if _GREEK_RE.search(cleaned):
        return "el"
    if _DEVANAGARI_RE.search(cleaned):
        return "hi"
    if _VIETNAMESE_CHAR_RE.search(cleaned):
        return "vi"
    return "auto"


def _query_jisho(
    word: str,
    *,
    proxies: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> list[DictionaryEntry]:
    """Query Jisho.org for Japanese readings, parts of speech, and English meanings."""
    url = f"https://jisho.org/api/v1/search/words?keyword={quote(word)}"
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": _USER_AGENT},
            proxies=proxies,
            timeout=timeout,
        )
        if not resp.ok:
            return []
        payload = resp.json()
    except (requests.RequestException, ValueError):
        return []

    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        return []

    entries: list[DictionaryEntry] = []
    source_url = f"https://jisho.org/search/{quote(word)}"
    for item in items[:3]:
        if not isinstance(item, dict):
            continue
        jp_list = item.get("japanese") or []
        headword = word
        reading = ""
        if isinstance(jp_list, list) and jp_list and isinstance(jp_list[0], dict):
            headword = str(jp_list[0].get("word") or jp_list[0].get("reading") or word)
            reading = str(jp_list[0].get("reading") or "")
            if reading == headword:
                reading = ""

        jlpt = item.get("jlpt") or []
        jlpt_tag = f" ({', '.join(str(x).upper() for x in jlpt[:2])})" if isinstance(jlpt, list) and jlpt else ""

        raw_senses = item.get("senses") or []
        senses: list[DictionarySense] = []
        pos_seen: list[str] = []
        for s in raw_senses[:6]:
            if not isinstance(s, dict):
                continue
            defs = [str(d).strip() for d in (s.get("english_definitions") or []) if str(d).strip()]
            if not defs:
                continue
            parts = [str(p).strip() for p in (s.get("parts_of_speech") or []) if str(p).strip()]
            for p in parts:
                if p not in pos_seen:
                    pos_seen.append(p)
            senses.append(DictionarySense(definition="; ".join(defs)))

        if senses:
            entries.append(
                DictionaryEntry(
                    word=headword,
                    language="Japanese",
                    part_of_speech=", ".join(pos_seen[:2]) + jlpt_tag,
                    phonetic=reading,
                    senses=senses,
                    source_name="Jisho.org",
                    source_url=source_url,
                )
            )
    return entries


def _query_freedictionaryapi(
    word: str,
    lang: str,
    *,
    proxies: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> list[DictionaryEntry]:
    """Query freedictionaryapi.com (Wiktionary-backed, 100+ languages)."""
    url = f"https://freedictionaryapi.com/api/v1/entries/{quote(lang)}/{quote(word)}"
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": _USER_AGENT},
            proxies=proxies,
            timeout=timeout,
        )
        if not resp.ok:
            return []
        payload = resp.json()
    except (requests.RequestException, ValueError):
        return []

    raw_entries = payload.get("entries") if isinstance(payload, dict) else None
    if not isinstance(raw_entries, list) or not raw_entries:
        return []

    display_word = str(payload.get("word") or word)
    source_url = f"https://en.wiktionary.org/wiki/{quote(display_word)}"
    entries: list[DictionaryEntry] = []

    for raw in raw_entries[:5]:
        if not isinstance(raw, dict):
            continue
        lang_obj = raw.get("language")
        lang_name = (
            str(lang_obj.get("name") or lang.upper())
            if isinstance(lang_obj, dict)
            else lang.upper()
        )
        pos = str(raw.get("partOfSpeech") or "").strip()

        phonetic = ""
        audio_url = ""
        prons = raw.get("pronunciations")
        if isinstance(prons, list):
            for p in prons:
                if not isinstance(p, dict):
                    continue
                if not phonetic and str(p.get("text") or "").strip():
                    phonetic = str(p["text"]).strip()
                if not audio_url:
                    for key in ("audio", "audioUrl", "url"):
                        cand = str(p.get(key) or "").strip()
                        if cand.startswith(("https://", "http://")):
                            audio_url = cand
                            break
                if phonetic and audio_url:
                    break

        senses: list[DictionarySense] = []
        raw_senses = raw.get("senses")
        if isinstance(raw_senses, list):
            for s in raw_senses:
                if not isinstance(s, dict):
                    continue
                defn = _strip_html(str(s.get("definition") or ""))
                examples = [
                    _strip_html(str(ex))
                    for ex in (s.get("examples") or [])[:2]
                    if _strip_html(str(ex))
                ]
                syns = [
                    str(syn).strip()
                    for syn in (s.get("synonyms") or [])[:6]
                    if str(syn).strip()
                ]
                if defn:
                    senses.append(DictionarySense(definition=defn, examples=examples, synonyms=syns))
                # Include top subsenses when a parent sense is just a broad category
                subs = s.get("subsenses")
                if isinstance(subs, list):
                    for sub in subs[:3]:
                        if not isinstance(sub, dict):
                            continue
                        sub_def = _strip_html(str(sub.get("definition") or ""))
                        if sub_def:
                            sub_ex = [
                                _strip_html(str(ex))
                                for ex in (sub.get("examples") or [])[:1]
                                if _strip_html(str(ex))
                            ]
                            senses.append(DictionarySense(definition=sub_def, examples=sub_ex))
                if len(senses) >= 6:
                    break

        entry_syns = [
            str(syn).strip()
            for syn in (raw.get("synonyms") or [])[:8]
            if str(syn).strip()
        ]
        if senses:
            entries.append(
                DictionaryEntry(
                    word=display_word,
                    language=lang_name,
                    part_of_speech=pos,
                    phonetic=phonetic,
                    audio_url=audio_url,
                    senses=senses[:6],
                    synonyms=entry_syns,
                    source_name="Wiktionary (FreeDictionaryAPI)",
                    source_url=source_url,
                )
            )
    return entries


def _query_wiktionary_rest(
    word: str,
    lang: str,
    *,
    proxies: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> list[DictionaryEntry]:
    """Query Wikimedia's official Wiktionary REST API as a cross-language fallback."""
    url = f"https://en.wiktionary.org/api/rest_v1/page/definition/{quote(word)}"
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": _USER_AGENT},
            proxies=proxies,
            timeout=timeout,
        )
        if not resp.ok:
            return []
        payload = resp.json()
    except (requests.RequestException, ValueError):
        return []

    if not isinstance(payload, dict) or not payload:
        return []

    source_url = f"https://en.wiktionary.org/wiki/{quote(word)}"
    keys_to_read: list[str] = []
    if lang != "auto" and lang in payload:
        keys_to_read = [lang]
    else:
        # Prefer English first if present, then up to 2 other languages
        if "en" in payload:
            keys_to_read.append("en")
        for k in payload:
            if k not in keys_to_read and k != "other":
                keys_to_read.append(k)
            if len(keys_to_read) >= 3:
                break
        if not keys_to_read and "other" in payload:
            keys_to_read.append("other")

    entries: list[DictionaryEntry] = []
    for k in keys_to_read:
        sections = payload.get(k)
        if not isinstance(sections, list):
            continue
        for sec in sections[:4]:
            if not isinstance(sec, dict):
                continue
            pos = str(sec.get("partOfSpeech") or "").strip()
            lang_name = str(sec.get("language") or k.upper()).strip()
            raw_defs = sec.get("definitions") or []
            senses: list[DictionarySense] = []
            for d in raw_defs[:5]:
                if not isinstance(d, dict):
                    continue
                defn = _strip_html(str(d.get("definition") or ""))
                if not defn:
                    continue
                examples = [
                    _strip_html(str(ex))
                    for ex in (d.get("examples") or [])[:2]
                    if _strip_html(str(ex))
                ]
                senses.append(DictionarySense(definition=defn, examples=examples))
            if senses:
                entries.append(
                    DictionaryEntry(
                        word=word,
                        language=lang_name,
                        part_of_speech=pos,
                        senses=senses,
                        source_name="Wiktionary",
                        source_url=source_url,
                    )
                )
    return entries


def _query_native_wiktionary(
    word: str,
    lang: str,
    *,
    proxies: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> list[DictionaryEntry]:
    """Query native-language Wiktionary (`{lang}.wiktionary.org`) via MediaWiki parse API."""
    if not _WIKI_CODE_RE.fullmatch(lang):
        return []
    url = f"https://{lang}.wiktionary.org/w/api.php"
    params: dict[str, str | int] = {
        "action": "parse",
        "page": word,
        "prop": "text",
        "format": "json",
        "redirects": 1,
    }
    try:
        resp = requests.get(
            url,
            params=params,
            headers={"User-Agent": _USER_AGENT},
            proxies=proxies,
            timeout=timeout,
        )
        if not resp.ok:
            return []
        payload = resp.json()
    except (requests.RequestException, ValueError):
        return []

    parse_obj = payload.get("parse") if isinstance(payload, dict) else None
    text_obj = parse_obj.get("text") if isinstance(parse_obj, dict) else None
    raw_html = text_obj.get("*") if isinstance(text_obj, dict) else None
    if not isinstance(raw_html, str) or not raw_html:
        return []

    senses: list[DictionarySense] = []
    for attrs, ol_body in _OL_BLOCK_RE.findall(raw_html):
        if "references" in attrs.lower():
            continue
        cleaned_ol = _NESTED_LIST_RE.sub("", ol_body)
        for li_html in _LI_BLOCK_RE.findall(cleaned_ol):
            defn = _strip_html(li_html)
            if not defn or defn.startswith("↑"):
                continue
            senses.append(DictionarySense(definition=defn))
            if len(senses) >= 6:
                break
        if len(senses) >= 6:
            break

    if not senses:
        return []

    title = str(parse_obj.get("title") or word) if isinstance(parse_obj, dict) else word
    source_url = f"https://{lang}.wiktionary.org/wiki/{quote(title)}"
    return [
        DictionaryEntry(
            word=title,
            language=lang.upper(),
            senses=senses,
            source_name=f"Wiktionary ({lang.upper()})",
            source_url=source_url,
        )
    ]


def wiktionary_search_url(word: str, lang: str = "en") -> str:
    """Return a direct Wiktionary URL for *word* on the chosen language edition."""
    norm = normalize_dict_lang(lang)
    edition = norm if _WIKI_CODE_RE.fullmatch(norm) else "en"
    return f"https://{edition}.wiktionary.org/wiki/{quote(word)}"


def clear_dictionary_cache() -> None:
    """Clear the in-memory dictionary lookup cache."""
    with _CACHE_LOCK:
        _CACHE.clear()


def lookup_dictionary(
    word: str,
    language: str = "auto",
    *,
    definition_lang: str = "english",
    proxies: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> list[DictionaryEntry]:
    """Look up *word* in free multilingual dictionary APIs with session caching."""
    cleaned = clean_lookup_word(word)
    if not cleaned:
        return []
    norm_lang = normalize_dict_lang(language)
    if norm_lang == "auto":
        detected = detect_word_language(cleaned)
        if detected != "auto":
            norm_lang = detected
    def_mode = "native" if str(definition_lang).strip().lower() == "native" else "english"
    cache_key = (norm_lang, def_mode, cleaned.lower())

    with _CACHE_LOCK:
        if cache_key in _CACHE:
            cached = list(_CACHE[cache_key])
            logger.debug(
                "Dictionary cache hit: lang=%s mode=%s entries=%d",
                norm_lang,
                def_mode,
                len(cached),
            )
            return cached

    started = time.perf_counter()
    provider_used = "none"
    entries: list[DictionaryEntry] = []
    candidates = [cleaned]
    if cleaned.lower() != cleaned:
        candidates.append(cleaned.lower())

    # 0. Native-language Wiktionary ({lang}.wiktionary.org) when preferred and concrete non-English language is known
    if def_mode == "native" and norm_lang not in {"auto", "en"}:
        logger.debug("Dictionary query provider=%s.wiktionary lang=%s", norm_lang, norm_lang)
        for cand in candidates:
            entries = _query_native_wiktionary(
                cand, norm_lang, proxies=proxies, timeout=timeout
            )
            if entries:
                provider_used = f"{norm_lang}.wiktionary"
                break
        if (
            not entries
            and norm_lang == "ja"
            and cleaned.endswith("ございます")
            and len(cleaned) > 5
        ):
            entries = _query_native_wiktionary(
                cleaned[:-5], "ja", proxies=proxies, timeout=timeout
            )
            if entries:
                provider_used = "ja.wiktionary"

    # 1. Japanese specialist (Jisho.org) when language is Japanese or word has Kana/Kanji
    if not entries and (norm_lang == "ja" or (norm_lang == "auto" and _has_japanese(cleaned))):
        logger.debug("Dictionary query provider=jisho lang=%s", norm_lang)
        entries = _query_jisho(cleaned, proxies=proxies, timeout=timeout)
        if entries:
            provider_used = "jisho"

    # 2. FreeDictionaryAPI (100+ languages) when a concrete language is known
    if not entries and norm_lang != "auto":
        logger.debug("Dictionary query provider=freedictionaryapi lang=%s", norm_lang)
        for cand in candidates:
            entries = _query_freedictionaryapi(cand, norm_lang, proxies=proxies, timeout=timeout)
            if entries:
                provider_used = "freedictionaryapi"
                break

    # 3. Wikimedia Wiktionary REST API (broad cross-language fallback, great for 'auto')
    if not entries:
        logger.debug("Dictionary query provider=wiktionary-rest lang=%s", norm_lang)
        for cand in candidates:
            entries = _query_wiktionary_rest(cand, norm_lang, proxies=proxies, timeout=timeout)
            if entries:
                provider_used = "wiktionary-rest"
                break

    # 4. Final fallback: FreeDictionaryAPI English for ASCII words when lang was 'auto'
    if not entries and norm_lang == "auto" and cleaned.isascii():
        logger.debug("Dictionary query provider=freedictionaryapi-en fallback")
        for cand in candidates:
            entries = _query_freedictionaryapi(cand, "en", proxies=proxies, timeout=timeout)
            if entries:
                provider_used = "freedictionaryapi-en"
                break

    logger.info(
        "Dictionary lookup completed: lang=%s mode=%s provider=%s entries=%d elapsed=%.0fms",
        norm_lang,
        def_mode,
        provider_used,
        len(entries),
        (time.perf_counter() - started) * 1000.0,
    )

    with _CACHE_LOCK:
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[cache_key] = list(entries)

    return entries
