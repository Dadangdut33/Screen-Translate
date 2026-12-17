"""Standalone JSON-lines TTS worker executed inside an isolated uv virtual environment.

Zero Qt dependencies. Copied into each runtime venv so frozen builds and source runs
share the exact same subprocess protocol.
"""

from __future__ import annotations

import importlib.metadata
import inspect
import json
import os
import re
import sys
import wave
from functools import lru_cache
from pathlib import Path
from typing import Any

PROTOCOL_PREFIX = "SCREEN_TRANSLATE_TTS:"


@lru_cache(maxsize=2)
def _pronouncer(lang: str) -> Any:
    try:
        if lang == "ja":
            from misaki.cutlet import Cutlet  # type: ignore[import-not-found]

            return Cutlet()
        from misaki.zh import ZHG2P  # type: ignore[import-not-found]

        return ZHG2P()
    except ImportError as exc:
        raise RuntimeError("Japanese and Mandarin require Repair / update with uv in Kokoro settings.") from exc


def _kokoro_phonemes(kokoro: Any, text: str, lang: str) -> str:
    # eSpeak spells out kanji as English character names. Convert CJK with
    # Kokoro's native G2P frontends, keeping embedded English words audible.
    pronounce = _pronouncer(lang)
    parts = re.split(r"([A-Za-z]+(?:[ '-][A-Za-z]+)*)", text)
    sounds = []
    for i, part in enumerate(parts):
        if part.strip():
            sounds.append(kokoro.tokenizer.phonemize(part, "en-us") if i % 2 else pronounce(part)[0])
    phonemes = " ".join(sounds).strip()
    if not phonemes:
        raise ValueError("No pronounceable text for the selected Kokoro language.")
    return phonemes


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(f"{PROTOCOL_PREFIX}{json.dumps(payload, ensure_ascii=False)}\n")
    sys.stdout.flush()


def _onnx_providers() -> list[str]:
    try:
        import onnxruntime as ort  # type: ignore[import-not-found]

        return [str(p) for p in ort.get_available_providers()]
    except Exception:
        return []


def _prepare_cuda() -> None:
    """Load the runtime's NVIDIA libraries before creating the first ONNX session."""
    import onnxruntime as ort  # type: ignore[import-not-found]

    if hasattr(ort, "preload_dlls"):
        ort.preload_dlls(directory="")


def _pkg_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except Exception:
        return ""


def _import_piper() -> tuple[Any, Any]:
    """Import PiperVoice and optional SynthesisConfig across piper-tts 1.2.x / 1.3.x."""
    syn_cfg = None
    for mod_name in ("piper_tts", "piper", "piper.voice"):
        try:
            mod = __import__(mod_name, fromlist=["PiperVoice", "SynthesisConfig"])
            voice_cls = getattr(mod, "PiperVoice", None)
            if voice_cls is not None:
                syn_cfg = getattr(mod, "SynthesisConfig", None)
                if syn_cfg is None:
                    try:
                        cfg_mod = __import__("piper.config", fromlist=["SynthesisConfig"])
                        syn_cfg = getattr(cfg_mod, "SynthesisConfig", None)
                    except Exception:
                        pass
                return voice_cls, syn_cfg
        except Exception:
            continue
    raise ImportError("piper-tts is not installed in this runtime (could not import PiperVoice).")


def _check_engine(engine: str) -> int:
    eng = engine.strip().lower()
    providers = _onnx_providers()
    if eng == "kokoro":
        import kokoro_onnx  # type: ignore[import-not-found]
        import soundfile  # type: ignore[import-not-found]

        _ = (kokoro_onnx, soundfile)
        for lang in ("ja", "cmn"):
            _pronouncer(lang)
        _emit(
            {
                "ok": True,
                "engine": "kokoro",
                "version": _pkg_version("kokoro-onnx"),
                "providers": providers,
            }
        )
        return 0
    if eng == "piper":
        _import_piper()
        _emit(
            {
                "ok": True,
                "engine": "piper",
                "version": _pkg_version("piper-tts"),
                "providers": providers,
            }
        )
        return 0
    _emit({"ok": False, "error": f"Unknown TTS engine: {engine}"})
    return 1


class _TTSWorkerSession:
    """Keeps the last loaded Kokoro or Piper model warm in memory across sentences."""

    def __init__(self) -> None:
        self._kokoro_key: tuple[str, str, str] | None = None
        self._kokoro: Any = None
        self._piper_key: tuple[str, str] | None = None
        self._piper: Any = None

    def _get_kokoro(self, model_path: str, voices_path: str, device: str) -> Any:
        key = (model_path, voices_path, device)
        if self._kokoro is not None and self._kokoro_key == key:
            return self._kokoro
        if device.lower().startswith(("cuda", "gpu")):
            _prepare_cuda()
            os.environ["ONNX_PROVIDER"] = "CUDAExecutionProvider"
        else:
            os.environ["ONNX_PROVIDER"] = "CPUExecutionProvider"
        from kokoro_onnx import Kokoro  # type: ignore[import-not-found]

        self._kokoro = Kokoro(model_path, voices_path)
        self._kokoro_key = key
        return self._kokoro

    def _get_piper(self, model_path: str, device: str) -> tuple[Any, Any]:
        key = (model_path, device)
        voice_cls, syn_cfg = _import_piper()
        if self._piper is not None and self._piper_key == key:
            return self._piper, syn_cfg
        use_cuda = device.lower().startswith(("cuda", "gpu"))
        if use_cuda:
            _prepare_cuda()
        self._piper = voice_cls.load(model_path, use_cuda=use_cuda)
        self._piper_key = key
        return self._piper, syn_cfg

    def handle(self, req: dict[str, Any]) -> dict[str, Any]:
        op = str(req.get("operation") or "").strip().lower()
        engine = str(req.get("engine") or "").strip().lower()

        if op == "ping":
            return {"ok": True, "providers": _onnx_providers()}

        if op == "list_voices":
            if engine == "kokoro":
                voices_path = str(req.get("voices_path") or "")
                if not voices_path or not Path(voices_path).is_file():
                    return {"ok": True, "voices": []}
                import numpy as np  # type: ignore[import-not-found]

                data = np.load(voices_path, allow_pickle=False)
                voices = sorted(str(k) for k in data.files) if hasattr(data, "files") else []
                return {"ok": True, "voices": voices}
            return {"ok": True, "voices": []}

        if op == "synthesize":
            text = str(req.get("text") or "").strip()
            output_path = str(req.get("output_path") or "").strip()
            if not text:
                return {"ok": False, "error": "Empty text"}
            if not output_path:
                return {"ok": False, "error": "Missing output_path"}
            out = Path(output_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(".tmp.wav")

            if engine == "kokoro":
                import soundfile as sf  # type: ignore[import-not-found]

                model_path = str(req.get("model_path") or "")
                voices_path = str(req.get("voices_path") or "")
                voice = str(req.get("voice") or "af_heart")
                lang = str(req.get("lang") or "en-us")
                speed = max(0.5, min(2.0, float(req.get("speed", 1.0) or 1.0)))
                device = str(req.get("device") or "cpu")
                kokoro = self._get_kokoro(model_path, voices_path, device)
                if lang in ("ja", "cmn"):
                    sounds = _kokoro_phonemes(kokoro, text, lang)
                    samples, sample_rate = kokoro.create(sounds, voice=voice, speed=speed, is_phonemes=True)
                else:
                    samples, sample_rate = kokoro.create(text, voice=voice, speed=speed, lang=lang)
                sf.write(str(tmp), samples, int(sample_rate), format="WAV", subtype="PCM_16")
                os.replace(tmp, out)
                duration_ms = round((len(samples) / max(1, int(sample_rate))) * 1000)
                session = getattr(kokoro, "sess", None)
                return {
                    "ok": True,
                    "path": str(out),
                    "sample_rate": int(sample_rate),
                    "duration_ms": duration_ms,
                    "provider": session.get_providers()[0] if session is not None else "",
                }

            if engine == "piper":
                model_path = str(req.get("model_path") or "")
                device = str(req.get("device") or "cpu")
                length_scale = max(0.25, min(3.0, float(req.get("length_scale", 1.0) or 1.0)))
                noise_scale = max(0.0, min(2.0, float(req.get("noise_scale", 0.667))))
                noise_w = max(0.0, min(2.0, float(req.get("noise_w", 0.8))))
                sentence_silence = max(0.0, min(2.0, float(req.get("sentence_silence", 0.2))))
                volume = max(0.1, min(3.0, float(req.get("volume", 1.0) or 1.0)))
                speaker_id = req.get("speaker_id")

                voice_obj, syn_cfg_cls = self._get_piper(model_path, device)
                with wave.open(str(tmp), "wb") as wav_file:
                    if hasattr(voice_obj, "synthesize_wav"):
                        kwargs: dict[str, Any] = {}
                        if syn_cfg_cls is not None:
                            cfg_kwargs: dict[str, Any] = {}
                            cfg_sig = inspect.signature(syn_cfg_cls)
                            if "length_scale" in cfg_sig.parameters:
                                cfg_kwargs["length_scale"] = length_scale
                            if "noise_scale" in cfg_sig.parameters:
                                cfg_kwargs["noise_scale"] = noise_scale
                            if "noise_w_scale" in cfg_sig.parameters:
                                cfg_kwargs["noise_w_scale"] = noise_w
                            elif "noise_w" in cfg_sig.parameters:
                                cfg_kwargs["noise_w"] = noise_w
                            if "volume" in cfg_sig.parameters:
                                cfg_kwargs["volume"] = volume
                            if "speaker_id" in cfg_sig.parameters and speaker_id is not None:
                                cfg_kwargs["speaker_id"] = int(speaker_id)
                            kwargs["syn_config"] = syn_cfg_cls(**cfg_kwargs)
                        sig = inspect.signature(voice_obj.synthesize_wav)
                        if "syn_config" not in sig.parameters:
                            kwargs.pop("syn_config", None)
                        voice_obj.synthesize_wav(text, wav_file, **kwargs)
                        # Reader renders one sentence per request.
                        if sentence_silence:
                            frames = round(wav_file.getframerate() * sentence_silence)
                            wav_file.writeframes(bytes(frames * wav_file.getnchannels() * wav_file.getsampwidth()))
                    else:
                        # Older piper-tts 1.2.x fallback
                        synth_kwargs: dict[str, Any] = {
                            "length_scale": length_scale,
                            "noise_scale": noise_scale,
                            "noise_w": noise_w,
                            "sentence_silence": sentence_silence,
                        }
                        if speaker_id is not None:
                            synth_kwargs["speaker_id"] = int(speaker_id)
                        voice_obj.synthesize(text, wav_file, **synth_kwargs)
                os.replace(tmp, out)
                session = getattr(voice_obj, "session", None)
                return {
                    "ok": True, "path": str(out),
                    "provider": session.get_providers()[0] if session is not None else "",
                }

            return {"ok": False, "error": f"Unknown TTS engine: {engine}"}

        return {"ok": False, "error": f"Unknown operation: {op}"}


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "--check":
        try:
            return _check_engine(argv[1])
        except Exception as exc:
            _emit({"ok": False, "error": str(exc)})
            return 1

    session = _TTSWorkerSession()
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            if not isinstance(req, dict):
                _emit({"ok": False, "error": "Invalid JSON request"})
                continue
            resp = session.handle(req)
            _emit(resp)
        except Exception as exc:
            _emit({"ok": False, "error": str(exc)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
