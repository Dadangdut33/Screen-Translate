"""Standalone worker for the isolated Argos Translate runtime."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

_PREFIX = "RESULT:"


def _configure(package_dir: str) -> None:
    target = Path(package_dir).expanduser()
    target.mkdir(parents=True, exist_ok=True)
    os.environ["ARGOS_PACKAGES_DIR"] = str(target)
    os.environ["ARGOS_PACKAGE_DIR"] = str(target)
    os.environ["ARGOS_TRANSLATE_PACKAGE_DIR"] = str(target)
    import argostranslate.settings as settings

    settings.package_data_dir = target
    settings.package_dirs = [target]
    settings.legacy_package_data_dir = target


def _package_data(item: Any) -> dict[str, str]:
    from_language = getattr(item, "from_code", None)
    to_language = getattr(item, "to_code", None)
    return {
        "from_code": str(getattr(from_language, "code", from_language or "")),
        "to_code": str(getattr(to_language, "code", to_language or "")),
        "type": str(getattr(item, "type", "translate")),
        "package_name": str(getattr(item, "package_name", getattr(item, "name", ""))),
    }


def _run(request: dict[str, Any]) -> dict[str, Any]:
    action = str(request.get("action", ""))
    if action not in {"check", "info", "index", "translate", "install"}:
        raise ValueError(f"Unsupported Argos runtime operation: {action}")
    package_dir = str(request.get("package_dir", "")).strip()
    if package_dir:
        _configure(package_dir)
    from argostranslate import package, translate
    if action == "check":
        return {"ready": True}
    if action == "info":
        languages = translate.get_installed_languages()
        codes = sorted({str(language.code) for language in languages})
        pairs: set[tuple[str, str]] = set()
        for source in languages:
            for target in languages:
                if source.code != target.code and source.get_translation(target) is not None:
                    pairs.add((str(source.code), str(target.code)))
        installed = [_package_data(item) for item in package.get_installed_packages()]
        return {
            "languages": codes,
            "pairs": [list(pair) for pair in sorted(pairs)],
            "packages": [item for item in installed if item["type"] == "translate"],
        }
    if action == "index":
        package.update_package_index()
        return {"packages": [_package_data(item) for item in package.get_available_packages()]}
    if action == "translate":
        source_code = str(request.get("source", ""))
        target_code = str(request.get("target", ""))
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
        return {"installed": len(normalized)}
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
