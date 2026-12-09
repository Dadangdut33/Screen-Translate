"""Standalone worker for the isolated Argos Translate runtime."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

_PREFIX = "RESULT:"
_LAST_PACKAGE_DIR: str | None = None
_TRANSLATIONS_CACHE: dict[tuple[str, str, str], Any] = {}


def _clear_translation_caches() -> None:
    _TRANSLATIONS_CACHE.clear()
    translate_mod = sys.modules.get("argostranslate.translate")
    if translate_mod is not None and hasattr(translate_mod, "get_installed_languages"):
        cache_clear = getattr(translate_mod.get_installed_languages, "cache_clear", None)
        if callable(cache_clear):
            cache_clear()


def _configure(package_dir: str) -> None:
    global _LAST_PACKAGE_DIR
    if _LAST_PACKAGE_DIR == package_dir:
        return
    target = Path(package_dir).expanduser()
    target.mkdir(parents=True, exist_ok=True)
    os.environ["ARGOS_PACKAGES_DIR"] = str(target)
    os.environ["ARGOS_PACKAGE_DIR"] = str(target)
    os.environ["ARGOS_TRANSLATE_PACKAGE_DIR"] = str(target)
    import argostranslate.settings as settings

    settings.package_data_dir = target
    settings.package_dirs = [target]
    settings.legacy_package_data_dir = target
    _clear_translation_caches()
    _LAST_PACKAGE_DIR = package_dir


def _package_data(item: Any) -> dict[str, str]:
    from_language = getattr(item, "from_code", None)
    to_language = getattr(item, "to_code", None)
    return {
        "from_code": str(getattr(from_language, "code", from_language or "")),
        "to_code": str(getattr(to_language, "code", to_language or "")),
        "type": str(getattr(item, "type", "translate")),
        "package_name": str(getattr(item, "package_name", getattr(item, "name", ""))),
    }


def _installed_pairs_from_packages(
    installed_packages: list[Any],
) -> tuple[list[str], set[tuple[str, str]]]:
    """Compute installed codes and direct + 1-hop pivot pairs without importing torch/stanza."""
    direct: set[tuple[str, str]] = set()
    codes: set[str] = set()
    by_source: dict[str, set[str]] = {}
    for item in installed_packages:
        if str(getattr(item, "type", "translate")) != "translate":
            continue
        src = str(getattr(item, "from_code", "")).strip()
        tgt = str(getattr(item, "to_code", "")).strip()
        if not src or not tgt or src == tgt:
            continue
        codes.add(src)
        codes.add(tgt)
        direct.add((src, tgt))
        by_source.setdefault(src, set()).add(tgt)
    pairs = set(direct)
    for src, mids in by_source.items():
        for mid in mids:
            for tgt in by_source.get(mid, ()):
                if tgt != src:
                    pairs.add((src, tgt))
    return sorted(codes), pairs


def _get_translation(package_dir: str, source_code: str, target_code: str, translate: Any) -> Any:
    cache_key = (package_dir, source_code, target_code)
    cached = _TRANSLATIONS_CACHE.get(cache_key)
    if cached is not None:
        return cached
    languages = translate.get_installed_languages()
    source = next((language for language in languages if language.code == source_code), None)
    target = next((language for language in languages if language.code == target_code), None)
    if source is None or target is None:
        raise RuntimeError(
            f"No installed Argos pack for {source_code!r} → {target_code!r}. "
            "Install language packs in Settings → Translation → Argos."
        )
    translation = source.get_translation(target)
    if translation is None:
        raise RuntimeError(f"No direct translation pack for {source_code!r} → {target_code!r}.")
    _TRANSLATIONS_CACHE[cache_key] = translation
    return translation


def _run(request: dict[str, Any]) -> dict[str, Any]:
    action = str(request.get("action", ""))
    if action not in {"check", "info", "index", "warmup", "translate", "install", "uninstall"}:
        raise ValueError(f"Unsupported Argos runtime operation: {action}")
    package_dir = str(request.get("package_dir", "")).strip()
    if package_dir:
        _configure(package_dir)
    from argostranslate import package

    if action == "check":
        return {"ready": True}
    if action == "info":
        installed_raw = list(package.get_installed_packages())
        codes, pairs = _installed_pairs_from_packages(installed_raw)
        installed = [_package_data(item) for item in installed_raw]
        return {
            "languages": codes,
            "pairs": [list(pair) for pair in sorted(pairs)],
            "packages": [item for item in installed if item["type"] == "translate"],
        }
    if action == "index":
        package.update_package_index()
        _codes, pairs = _installed_pairs_from_packages(list(package.get_installed_packages()))
        return {
            "packages": [_package_data(item) for item in package.get_available_packages()],
            "pairs": [list(pair) for pair in sorted(pairs)],
        }
    if action == "warmup":
        from argostranslate import translate

        languages = translate.get_installed_languages()
        source_code = str(request.get("source", "")).strip()
        target_code = str(request.get("target", "")).strip()
        if source_code and target_code and source_code != target_code:
            cache_key = (package_dir, source_code, target_code)
            translation = _TRANSLATIONS_CACHE.get(cache_key)
            if translation is None:
                source = next((language for language in languages if language.code == source_code), None)
                target = next((language for language in languages if language.code == target_code), None)
                if source is not None and target is not None:
                    translation = source.get_translation(target)
                    if translation is not None:
                        _TRANSLATIONS_CACHE[cache_key] = translation
            if translation is not None:
                try:
                    translation.translate(" ")
                except Exception:
                    pass
        return {"warmed": True}
    if action == "translate":
        from argostranslate import translate

        source_code = str(request.get("source", ""))
        target_code = str(request.get("target", ""))
        translation = _get_translation(package_dir, source_code, target_code, translate)
        return {"text": str(translation.translate(str(request.get("text", ""))))}
    if action == "install":
        pairs = request.get("pairs", [])
        normalized = [
            (str(pair[0]).strip(), str(pair[1]).strip())
            for pair in pairs
            if isinstance(pair, list) and len(pair) == 2 and str(pair[0]).strip() and str(pair[1]).strip()
        ]
        if not normalized:
            print("STEP 1/1: No Argos packs selected.", flush=True)
            return {"installed": 0}
        total = len(normalized) * 3
        step = 0
        for source, target in normalized:
            step += 1
            print(f"STEP {step}/{total}: Updating Argos package index for {source} -> {target}", flush=True)
            package.update_package_index()
            selected = next(
                (
                    item for item in package.get_available_packages()
                    if str(getattr(item, "from_code", "")).strip() == source
                    and str(getattr(item, "to_code", "")).strip() == target
                ),
                None,
            )
            if selected is None:
                raise RuntimeError(f"No Argos pack found for {source!r} -> {target!r}.")
            step += 1
            print(f"STEP {step}/{total}: Downloading Argos pack {source} -> {target}", flush=True)
            package_path = selected.download()
            step += 1
            print(f"STEP {step}/{total}: Installing Argos pack {source} -> {target}", flush=True)
            package.install_from_path(package_path)
        _clear_translation_caches()
        return {"installed": len(normalized)}
    if action == "uninstall":
        remove_all = bool(request.get("all", False))
        raw_pairs = request.get("pairs", [])
        targets = {
            (str(pair[0]).strip(), str(pair[1]).strip())
            for pair in raw_pairs
            if isinstance(pair, list) and len(pair) == 2 and str(pair[0]).strip() and str(pair[1]).strip()
        }
        removed = 0
        for item in list(package.get_installed_packages()):
            if str(getattr(item, "type", "translate")) != "translate":
                continue
            pair = (
                str(getattr(item, "from_code", "")).strip(),
                str(getattr(item, "to_code", "")).strip(),
            )
            if remove_all or pair in targets:
                package.uninstall(item)
                removed += 1
        _clear_translation_caches()
        return {"removed": removed}
    raise AssertionError("Validated Argos action was not handled.")


def _respond(request: dict[str, Any]) -> bool:
    try:
        result = _run(request)
        print(_PREFIX + json.dumps(result), flush=True)
        return True
    except Exception as exc:
        print(_PREFIX + json.dumps({"error": str(exc)}), flush=True)
        return False


def main() -> int:
    if len(sys.argv) > 1:
        try:
            request = json.loads(sys.argv[1])
        except ValueError as exc:
            print(f"Invalid request: {exc}", file=sys.stderr)
            return 2
        return 0 if isinstance(request, dict) and _respond(request) else 2

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError as exc:
            print(_PREFIX + json.dumps({"error": f"Invalid request: {exc}"}), flush=True)
            continue
        if not isinstance(request, dict):
            print(_PREFIX + json.dumps({"error": "Request must be an object."}), flush=True)
            continue
        _respond(request)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
