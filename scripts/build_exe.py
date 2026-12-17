"""Bundle Screen Translate into a standalone executable (and optional ZIP / Inno Setup installer)."""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _project_version() -> str:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"]).strip()


def _arch_label() -> str:
    machine = platform.machine().lower()
    if machine in {"amd64", "x86_64"}:
        return "X64"
    if machine in {"arm64", "aarch64"}:
        return "ARM64"
    return platform.machine() or "X64"


def _find_iscc() -> Path | None:
    on_path = shutil.which("iscc") or shutil.which("ISCC.exe")
    if on_path:
        return Path(on_path)
    for candidate in (
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
    ):
        if candidate.is_file():
            return candidate
    return None


def _run(cmd: list[str], *, env: dict[str, str] | None = None) -> None:
    print(f"$ {' '.join(cmd)}")
    subprocess.run(cmd, cwd=ROOT, env=env, check=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build Screen Translate locally using PyInstaller (matching CI release flags)."
    )
    parser.add_argument("--console", action="store_true", help="Keep a console window open for local debugging.")
    parser.add_argument("--clean", action="store_true", help="Clean PyInstaller cache and stale dist output before building.")
    parser.add_argument("--zip", action="store_true", help="Also package the built folder into release/*.zip.")
    parser.add_argument(
        "--installer",
        action="store_true",
        help="On Windows, also build the Inno Setup installer (requires Inno Setup 6 ISCC.exe).",
    )
    parser.add_argument(
        "--installer-only",
        action="store_true",
        help="Skip PyInstaller and run only Inno Setup against an existing dist/screen-translate build.",
    )
    parser.add_argument("--all", action="store_true", help="Build bundle, archive, and OS installer.")
    args = parser.parse_args()

    want_zip = args.zip or args.all
    want_installer = args.installer or args.installer_only or args.all
    version = _project_version()

    dist_bundle = ROOT / "dist" / (
        "screen-translate.app" if sys.platform == "darwin" else "screen-translate"
    )
    outputs: list[Path] = []

    if args.installer_only:
        exe_path = dist_bundle / "screen-translate.exe" if sys.platform == "win32" else dist_bundle
        if not dist_bundle.is_dir() or not exe_path.exists():
            print(
                f"ERROR: Existing bundle not found at {dist_bundle}. "
                "Run `uv run python scripts/build_exe.py` first before `--installer-only`.",
                file=sys.stderr,
            )
            return 1
    else:
        if args.clean and dist_bundle.exists():
            shutil.rmtree(dist_bundle)

        cmd: list[str] = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--onedir",
            "--console" if args.console else "--windowed",
            "--noconfirm",
            *(["--clean"] if args.clean else []),
            "--name",
            "screen-translate",
        ]
        if sys.platform == "win32":
            cmd.extend(["--icon", "screen_translate/assets/logo.ico"])
        elif sys.platform == "darwin":
            cmd.extend(["--icon", "screen_translate/assets/logo.png"])

        cmd.extend(
            [
                "--exclude-module",
                "torch",
                "--additional-hooks-dir",
                "packaging/pyinstaller_hooks",
                "--collect-data",
                "budoux",
                "--add-data",
                "pyproject.toml:.",
                "--copy-metadata",
                "screen-translate",
                "--add-data",
                "screen_translate/assets:screen_translate/assets",
                "--add-data",
                "screen_translate/ui/qss:screen_translate/ui/qss",
                "--add-data",
                "screen_translate/core/ocr/runtime_worker.py:screen_translate/core/ocr",
                "--add-data",
                "screen_translate/core/tts/runtime_worker.py:screen_translate/core/tts",
                "--add-data",
                "screen_translate/core/translation/argos_worker.py:screen_translate/core/translation",
                "screen_translate/__main__.py",
            ]
        )

        env = dict(os.environ)
        env["PYTHON_JIT"] = "1"
        _run(cmd, env=env)
        outputs.append(dist_bundle)

    release_dir = ROOT / "release"

    if want_zip:
        release_dir.mkdir(exist_ok=True)
        staging = ROOT / "build" / "release-staging"
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)
        shutil.copytree(dist_bundle, staging / dist_bundle.name, symlinks=True)
        os_name = "Windows" if sys.platform == "win32" else ("macOS" if sys.platform == "darwin" else "Linux")
        fmt = "gztar" if sys.platform.startswith("linux") else "zip"
        archive_base = release_dir / f"screen-translate-{os_name}-{_arch_label()}"
        archive_path = Path(shutil.make_archive(str(archive_base), fmt, staging))
        shutil.rmtree(staging, ignore_errors=True)
        outputs.append(archive_path)

    if want_installer:
        if sys.platform != "win32":
            print("Note: --installer is only implemented for Windows Inno Setup.", file=sys.stderr)
        else:
            iscc = _find_iscc()
            if iscc is None:
                print(
                    "ERROR: Inno Setup compiler (ISCC.exe) not found on PATH or standard install directories.",
                    file=sys.stderr,
                )
                return 1
            release_dir.mkdir(exist_ok=True)
            _run([str(iscc), f"/DAppVersion={version}", "packaging/windows/screen_translate.iss"])
            outputs.append(release_dir / "screen-translate-Windows-X64-Setup.exe")

    print("\nBuilt local artifacts (v" + version + "):")
    for item in outputs:
        print(f"  - {item}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
