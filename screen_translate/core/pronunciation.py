"""Word & card pronunciation audio resolution, caching, and offline OS TTS fallback.

Pure Python module (no Qt imports).
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import requests
from platformdirs import user_cache_dir

from screen_translate.core.dictionary import detect_word_language, normalize_dict_lang

logger = logging.getLogger(__name__)

_USER_AGENT = "ScreenTranslate/1.0 (https://github.com/Dadangdut33/Screen-Translate)"
_MAX_AUDIO_BYTES = 2 * 1024 * 1024
_MAX_CACHE_FILES = 200
_TTS_TEXT_LIMIT = 180

_TTS_LANG_ALIASES: dict[str, str] = {
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "zh-tw": "zh-TW",
    "iw": "he",
    "in": "id",
}


def pronunciation_cache_dir() -> Path:
    """Return the local cache directory for downloaded pronunciation audio clips."""
    return Path(user_cache_dir("screen-translate", "Dadangdut33")) / "pronunciation"


def resolve_tts_language(text: str, language: str = "auto") -> str:
    """Normalize *language* (or auto-detect from *text*) into a clean TTS language tag."""
    cleaned = str(language or "").strip()
    if cleaned and cleaned.lower() != "auto":
        lowered = cleaned.lower()
        if lowered in _TTS_LANG_ALIASES:
            return _TTS_LANG_ALIASES[lowered]
        norm = normalize_dict_lang(lowered)
        return _TTS_LANG_ALIASES.get(norm, norm if norm != "auto" else "en")

    detected = detect_word_language(str(text or "").strip())
    if detected != "auto":
        return _TTS_LANG_ALIASES.get(detected, detected)
    return "en"


def _audio_extension(url: str, content_type: str = "") -> str:
    lower_ct = content_type.lower()
    if "ogg" in lower_ct or url.lower().endswith(".ogg"):
        return ".ogg"
    if "wav" in lower_ct or url.lower().endswith(".wav"):
        return ".wav"
    return ".mp3"


def _prune_cache(cache_dir: Path) -> None:
    try:
        files = [p for p in cache_dir.iterdir() if p.is_file()]
        if len(files) <= _MAX_CACHE_FILES:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
        for old in files[: len(files) - _MAX_CACHE_FILES]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


def fetch_wiktionary_audio_url(
    word: str,
    lang: str,
    *,
    proxies: dict[str, str] | None = None,
    timeout: float = 5.0,
) -> str:
    """Return a direct Wiktionary-backed MP3/OGG URL when available for English words."""
    cleaned = str(word or "").strip()
    if not cleaned or " " in cleaned or resolve_tts_language(cleaned, lang) != "en":
        return ""
    url = f"https://api.dictionaryapi.dev/api/v2/entries/en/{quote(cleaned)}"
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": _USER_AGENT},
            proxies=proxies,
            timeout=timeout,
        )
        if not resp.ok:
            return ""
        payload = resp.json()
    except (requests.RequestException, ValueError):
        return ""
    if not isinstance(payload, list):
        return ""
    for item in payload[:3]:
        if not isinstance(item, dict):
            continue
        phonetics = item.get("phonetics")
        if not isinstance(phonetics, list):
            continue
        for ph in phonetics:
            if not isinstance(ph, dict):
                continue
            audio = str(ph.get("audio") or "").strip()
            if audio.startswith("//"):
                audio = f"https:{audio}"
            if audio.startswith(("https://", "http://")):
                return audio
    return ""


def _cached_audio_path(cache_dir: Path, cache_key: str) -> Path | None:
    if not cache_dir.is_dir():
        return None
    digest = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:24]
    for ext in (".mp3", ".ogg", ".wav"):
        cached = cache_dir / f"{digest}{ext}"
        if cached.is_file() and cached.stat().st_size > 0:
            return cached
    return None


def find_cached_pronunciation_audio(
    text: str,
    language: str = "auto",
    *,
    audio_url: str = "",
) -> Path | None:
    """Return an already-cached audio file path for *text* without network or directory creation."""
    cleaned = " ".join(str(text or "").split()).strip()
    cache_dir = pronunciation_cache_dir()
    if not cache_dir.is_dir():
        return None

    direct_url = str(audio_url or "").strip()
    if direct_url.startswith("//"):
        direct_url = f"https:{direct_url}"
    if direct_url.startswith(("https://", "http://")):
        if hit := _cached_audio_path(cache_dir, f"url:{direct_url}"):
            return hit

    if not cleaned:
        return None
    tts_lang = resolve_tts_language(cleaned, language)
    snippet = cleaned[:_TTS_TEXT_LIMIT]
    return _cached_audio_path(cache_dir, f"tts:{tts_lang}:{snippet}")


def _download_audio_file(
    url: str,
    cache_key: str,
    *,
    proxies: dict[str, str] | None = None,
    timeout: float = 6.0,
) -> Path | None:
    cache_dir = pronunciation_cache_dir()
    if hit := _cached_audio_path(cache_dir, cache_key):
        return hit
    cache_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:24]

    try:
        resp = requests.get(
            url,
            headers={"User-Agent": _USER_AGENT},
            proxies=proxies,
            timeout=timeout,
            stream=True,
        )
        if not resp.ok:
            return None
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=16384):
            if not chunk:
                continue
            total += len(chunk)
            if total > _MAX_AUDIO_BYTES:
                return None
            chunks.append(chunk)
        data = b"".join(chunks)
        if not data:
            return None
        ext = _audio_extension(url, str(resp.headers.get("Content-Type", "")))
        dest = cache_dir / f"{digest}{ext}"
        tmp = dest.with_suffix(f"{ext}.tmp")
        tmp.write_bytes(data)
        tmp.replace(dest)
        _prune_cache(cache_dir)
        return dest
    except (requests.RequestException, OSError):
        return None


def fetch_pronunciation_audio(
    text: str,
    language: str = "auto",
    *,
    audio_url: str = "",
    proxies: dict[str, str] | None = None,
    timeout: float = 6.0,
) -> Path | None:
    """Resolve and cache an audio file (Wiktionary audio first, then lightweight TTS)."""
    cleaned = " ".join(str(text or "").split()).strip()
    if not cleaned:
        return None

    tts_lang = resolve_tts_language(cleaned, language)
    direct_url = str(audio_url or "").strip()
    if direct_url.startswith("//"):
        direct_url = f"https:{direct_url}"

    if not direct_url and tts_lang == "en" and " " not in cleaned:
        direct_url = fetch_wiktionary_audio_url(cleaned, tts_lang, proxies=proxies, timeout=min(timeout, 4.0))

    if direct_url.startswith(("https://", "http://")):
        downloaded = _download_audio_file(
            direct_url,
            f"url:{direct_url}",
            proxies=proxies,
            timeout=timeout,
        )
        if downloaded is not None:
            return downloaded

    snippet = cleaned[:_TTS_TEXT_LIMIT]
    tts_url = (
        f"https://translate.google.com/translate_tts"
        f"?ie=UTF-8&client=tw-ob&tl={quote(tts_lang)}&q={quote(snippet)}"
    )
    return _download_audio_file(
        tts_url,
        f"tts:{tts_lang}:{snippet}",
        proxies=proxies,
        timeout=timeout,
    )


def speak_offline_os_tts(text: str, language: str = "auto") -> bool:
    """Fallback offline pronunciation using OS speech synthesis tools."""
    cleaned = " ".join(str(text or "").split()).strip()[:_TTS_TEXT_LIMIT]
    if not cleaned:
        return False

    try:
        if sys.platform == "win32":
            env = dict(os.environ)
            env["ST_TTS_TEXT"] = cleaned
            creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
            subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "Add-Type -AssemblyName System.Speech; "
                    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                    "$s.Speak($env:ST_TTS_TEXT)",
                ],
                env=env,
                timeout=15,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            return True

        if sys.platform == "darwin" and shutil.which("say"):
            subprocess.run(["say", cleaned], timeout=15, check=False)
            return True

        lang_tag = resolve_tts_language(cleaned, language).split("-")[0]
        for exe in ("espeak-ng", "espeak"):
            if shutil.which(exe):
                subprocess.run([exe, "-v", lang_tag, cleaned], timeout=15, check=False)
                return True
        if shutil.which("spd-say"):
            subprocess.run(["spd-say", "--wait", cleaned], timeout=15, check=False)
            return True
    except Exception:
        logger.debug("Offline OS TTS fallback failed", exc_info=True)
    return False
