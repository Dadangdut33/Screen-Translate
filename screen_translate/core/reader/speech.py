"""Offline speech rendering for users who opt into local Reader audio files."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

# Pass user content through stdin, never as executable PowerShell or process arguments.
_WINDOWS = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
[Console]::InputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $data = [Console]::In.ReadToEnd() | ConvertFrom-Json
    if (!$data.path) {
        foreach ($v in $s.GetInstalledVoices()) {
            if ($v.Enabled) { [Console]::WriteLine($v.VoiceInfo.Culture.Name + '|' + $v.VoiceInfo.Name) }
        }
    } else {
        if ($data.voice) { $s.SelectVoice($data.voice) }
        $s.SetOutputToWaveFile($data.path)
        $s.Speak([string]$data.text)
    }
} finally { $s.Dispose() }
"""


def local_service() -> str:
    if sys.platform == "win32":
        return "Windows Speech"
    if sys.platform == "darwin":
        return "macOS Say"
    return "eSpeak NG" if shutil.which("espeak-ng") else "eSpeak"


def _execute(args: list[str], data: str = "") -> str:
    result = subprocess.run(
        args, input=data.encode(), capture_output=True, timeout=90, check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return result.stdout.decode("utf-8-sig", errors="replace")


def _windows(**params: str) -> str:
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    return _execute([str(exe), "-NoProfile", "-NonInteractive", "-Command", _WINDOWS], json.dumps(params))


def _espeak() -> str:
    return shutil.which("espeak-ng") or shutil.which("espeak") or "espeak-ng"


def local_voices() -> list[tuple[str, str]]:
    """List locale and voice name pairs. Run on a worker thread."""
    if sys.platform == "win32":
        return [(lang, name) for line in _windows().splitlines() for lang, sep, name in [line.partition("|")] if sep]
    if sys.platform == "darwin":
        matches = re.findall(r"^(.+?)\s+([\w-]+)\s+#", _execute(["/usr/bin/say", "-v", "?"]), re.MULTILINE)
        return [(lang, name.strip()) for name, lang in matches]
    rows = _execute([_espeak(), "--voices"]).splitlines()[1:]
    return [(parts[1], parts[3]) for row in rows if len(parts := row.split()) >= 4]


def render_audio(folder: Path, text: str, voice: str) -> Path:
    """Reuse complete files only. An interrupted write must never poison the cache."""
    folder.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(json.dumps([local_service(), voice, text]).encode()).hexdigest()
    path = folder / f"{key}.wav"
    if path.is_file() and path.stat().st_size > 44:
        return path
    tmp = folder / f".{uuid4().hex}.wav"
    try:
        if sys.platform == "win32":
            _windows(path=str(tmp), voice=voice, text=text)
        elif sys.platform == "darwin":
            _execute(["/usr/bin/say", "-v", voice, "-o", str(tmp), "--file-format=WAVE", "--data-format=LEI16"], text)
        else:
            _execute([_espeak(), "-v", voice, "-w", str(tmp), "--stdin"], text)
        if tmp.stat().st_size <= 44:
            raise ValueError("No audio generated")
        tmp.replace(path)
        return path
    finally:
        tmp.unlink(missing_ok=True)


def audio_usage(folder: Path, *, clear: bool = False) -> tuple[int, int]:
    size = count = 0
    for path in folder.glob("*.wav"):
        if not re.fullmatch(r"[0-9a-f]{64}\.wav", path.name) or path.is_symlink():
            continue
        try:
            if clear:
                path.unlink()
            else:
                size += path.stat().st_size
                count += 1
        except FileNotFoundError:
            continue
    return size, count
