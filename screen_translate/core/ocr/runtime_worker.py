"""Standalone JSON-lines worker, executed by an isolated OCR Python environment.

Do not import the application here: the worker deliberately has no Qt dependency.
One model stays warm between requests; changing its configuration releases it.
"""

from __future__ import annotations

import base64
import gc
import importlib
import io
import json
import os
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any

PROTOCOL_PREFIX = "SCREEN_TRANSLATE_OCR:"


class EngineSession:
    def __init__(self) -> None:
        self.reader: Any = None
        self.key: str | None = None

    def load(self, request: dict[str, Any]) -> Any:
        config = request["config"]
        # Grouping and thresholds are per request. Paddle uses the resolved
        # checkpoints, so languages sharing a recognizer can share the reader.
        model_config = {
            k: config[k] for k in ("engine", "model_root", "device", "cpu_threads")
        }
        if config["engine"] == "PaddleOCR":
            model_config.update(paddle_models=config["paddle_models"], orientation=config["orientation"])
        else:
            model_config.update(language=config["language"], easyocr_models=config.get("easyocr_models"))
        key = json.dumps(model_config, sort_keys=True)
        if key == self.key and self.reader is not None:
            return self.reader
        self.reader = None
        self.key = None
        gc.collect()
        root = Path(config["model_root"])
        root.mkdir(parents=True, exist_ok=True)
        threads = int(config["cpu_threads"])
        os.environ["OMP_NUM_THREADS"] = str(threads)
        os.environ["MKL_NUM_THREADS"] = str(threads)
        download = request["operation"] == "prepare"
        if config["engine"] == "EasyOCR":
            import easyocr
            import torch

            torch.set_num_threads(threads)
            languages = [config["language"]]
            if languages != ["en"]:
                languages.append("en")
            easy_models = config.get("easyocr_models") or {}
            detect_network = str(easy_models.get("detect_network") or "craft")
            recog_network = str(easy_models.get("recog_network") or "standard")
            self.reader = easyocr.Reader(
                languages,
                gpu=False if config["device"] == "cpu" else config["device"],
                model_storage_directory=str(root / "weights"),
                user_network_directory=str(root / "user_network"),
                detect_network=detect_network,
                recog_network=recog_network,
                download_enabled=download,
                verbose=download and bool(request.get("report_download")),
            )
        elif config["engine"] == "PaddleOCR":
            os.environ["PADDLE_PDX_CACHE_HOME"] = str(root / "paddlex")
            os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"
            # Disable PaddlePaddle 3.x PIR + OneDNN pass that crashes on Windows/CPU fallback
            # with ConvertPirAttribute2RuntimeAttribute not support [pir::ArrayAttribute<pir::DoubleAttribute>].
            os.environ["FLAGS_use_mkldnn"] = "0"
            os.environ["FLAGS_enable_pir_api"] = "0"
            os.environ["PADDLE_PDX_ENABLE_MKLDNN_BYDEFAULT"] = "False"
            # PaddleX reads the source at import and handles host fallback itself.
            os.environ.setdefault("PADDLE_PDX_MODEL_SOURCE", "bos")
            from paddleocr import PaddleOCR

            with ExitStack() as cleanup:
                options = {}
                for role, name in config["paddle_models"].items():
                    options[f"{role}_model_name"] = name
                    directory = root / "paddlex" / "official_models" / name
                    if _paddle_model_files(directory):
                        options[f"{role}_model_dir"] = str(directory)
                    elif not download:
                        raise RuntimeError(
                            f"Model files for '{name}' are incomplete. Download the model in OCR settings."
                        )
                    elif directory.is_dir():
                        # PaddleX treats any existing directory as a cache hit.
                        print(f"Retrying incomplete PaddleOCR model '{name}'…", flush=True)
                        staging = Path(cleanup.enter_context(tempfile.TemporaryDirectory(dir=directory.parent)))
                        directory.rename(staging / directory.name)
                self.reader = PaddleOCR(
                    **options,
                    device=config["device"],
                    cpu_threads=threads,
                    use_doc_orientation_classify=False,
                    use_doc_unwarping=False,
                    use_textline_orientation=config["orientation"],
                    enable_mkldnn=False,
                )
        else:
            raise ValueError("Unknown OCR engine")
        self.key = key
        return self.reader

    def run(self, request: dict[str, Any]) -> dict[str, Any]:
        config = request["config"]
        started = time.perf_counter()
        reader = self.load(request)
        loaded = time.perf_counter()
        root = Path(config["model_root"])
        if request["operation"] == "warmup":
            return {"warmed": True}
        if request["operation"] == "prepare":
            if config["engine"] == "EasyOCR":
                paths = list((root / "weights").glob("*.pth"))
            else:
                paths = []
                for name in config["paddle_models"].values():
                    model_dir = root / "paddlex" / "official_models" / name
                    model_files = _paddle_model_files(model_dir)
                    if not model_files:
                        raise RuntimeError(
                            f"Model files for '{name}' were not downloaded. Check your network connection and retry."
                        )
                    paths.extend(model_files)
            if not paths:
                raise RuntimeError("Model download completed without model files. Please retry.")
            return {"files": [str(path.relative_to(root)) for path in paths]}

        import numpy as np
        from PIL import Image

        image: Any = Image.open(io.BytesIO(base64.b64decode(request["image"])))
        if image.mode != "RGB":
            image = image.convert("RGB")
        orig_w, orig_h = request.get("original_size", image.size)
        if "original_size" not in request and config.get("resize_large_images", True):
            limit = int(config["max_image_size"])
            if limit > 0 and max(image.size) > limit:
                image.thumbnail((limit, limit), Image.Resampling.LANCZOS)
        scaled_w, scaled_h = image.size
        scale_x = orig_w / max(1, scaled_w)
        scale_y = orig_h / max(1, scaled_h)
        # Both libraries accept OpenCV-style BGR arrays.
        array = np.asarray(image)[:, :, ::-1].copy()
        confidence = float(config["confidence"])
        want_blocks = request["operation"] == "ocr_blocks"
        ready = time.perf_counter()

        def result_with_timings(**output: Any) -> dict[str, Any]:
            output["timings_ms"] = {
                "load": round((loaded - started) * 1000, 1),
                "decode": round((ready - loaded) * 1000, 1),
                "recognize": round((time.perf_counter() - ready) * 1000, 1),
            }
            return output

        if config["engine"] == "EasyOCR":
            results = reader.readtext(
                array,
                detail=1,
                paragraph=False,
                workers=0,
                batch_size=1,
                rotation_info=[90, 180, 270] if config["orientation"] else None,
            )
            if want_blocks:
                blocks = []
                for box, text, score in results:
                    cleaned = str(text).strip()
                    if not cleaned or float(score) < confidence:
                        continue
                    xs = [float(pt[0]) * scale_x for pt in box]
                    ys = [float(pt[1]) * scale_y for pt in box]
                    x1 = max(0, round(min(xs)))
                    y1 = max(0, round(min(ys)))
                    x2 = min(orig_w, round(max(xs)))
                    y2 = min(orig_h, round(max(ys)))
                    blocks.append(
                        {
                            "x": x1,
                            "y": y1,
                            "width": max(1, x2 - x1),
                            "height": max(1, y2 - y1),
                            "text": cleaned,
                            "confidence": float(score),
                        }
                    )
                grouping = str(config.get("block_grouping", "paragraph") or "paragraph")
                return result_with_timings(blocks=_merge_adjacent_blocks(blocks, grouping))
            lines = [str(text) for _box, text, score in results if float(score) >= confidence]
        else:
            lines = []
            blocks = []
            for result in reader.predict(array, text_rec_score_thresh=confidence):
                texts = [str(t) for t in result.get("rec_texts", [])] if hasattr(result, "get") else [str(t) for t in result["rec_texts"]]
                if not want_blocks:
                    lines.extend(texts)
                    continue
                scores = list(result.get("rec_scores", [])) if hasattr(result, "get") else []
                boxes = list(result.get("rec_boxes", [])) if hasattr(result, "get") else []
                polys = list(result.get("rec_polys", [])) if hasattr(result, "get") else []
                for idx, text in enumerate(texts):
                    cleaned = text.strip()
                    if not cleaned:
                        continue
                    conf_val = float(scores[idx]) if idx < len(scores) else 1.0
                    if idx < len(boxes):
                        bx1, by1, bx2, by2 = [float(v) for v in boxes[idx][:4]]
                        x1 = max(0, round(bx1 * scale_x))
                        y1 = max(0, round(by1 * scale_y))
                        x2 = min(orig_w, round(bx2 * scale_x))
                        y2 = min(orig_h, round(by2 * scale_y))
                    elif idx < len(polys):
                        xs = [float(pt[0]) * scale_x for pt in polys[idx]]
                        ys = [float(pt[1]) * scale_y for pt in polys[idx]]
                        x1 = max(0, round(min(xs)))
                        y1 = max(0, round(min(ys)))
                        x2 = min(orig_w, round(max(xs)))
                        y2 = min(orig_h, round(max(ys)))
                    else:
                        continue
                    blocks.append(
                        {
                            "x": x1,
                            "y": y1,
                            "width": max(1, x2 - x1),
                            "height": max(1, y2 - y1),
                            "text": cleaned,
                            "confidence": conf_val,
                        }
                    )
            if want_blocks:
                grouping = str(config.get("block_grouping", "paragraph") or "paragraph")
                return result_with_timings(blocks=_merge_adjacent_blocks(blocks, grouping))
        return result_with_timings(text="\n".join(lines).strip())


def _paddle_model_files(model_dir: Path) -> list[Path]:
    """Return the files required by a complete PaddleX inference model."""
    config = model_dir / "inference.yml"
    if not _nonempty_file(config):
        return []
    for filenames in (
        ("inference.json", "inference.pdiparams"),
        ("inference.pdmodel", "inference.pdiparams"),
        ("inference.onnx",),
        ("model.safetensors", "config.json"),
    ):
        files = [model_dir / name for name in filenames]
        if all(_nonempty_file(path) for path in files):
            return [config, *files]
    return []


def _nonempty_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _merge_adjacent_blocks(
    blocks: list[dict[str, Any]],
    mode: str = "paragraph",
) -> list[dict[str, Any]]:
    """Group detected OCR boxes according to *mode* (``paragraph``, ``tight``, or ``line``)."""
    if len(blocks) <= 1:
        return blocks
    sorted_blocks = sorted(blocks, key=lambda b: (int(b["y"]), int(b["x"])))
    cleaned_mode = str(mode or "paragraph").strip().lower()
    if cleaned_mode == "line":
        return [dict(blk) for blk in sorted_blocks]
    tight = cleaned_mode == "tight"
    merged: list[dict[str, Any]] = []
    for blk in sorted_blocks:
        placed = False
        for prev in reversed(merged):
            prev_x1, prev_y1 = int(prev["x"]), int(prev["y"])
            prev_h = max(1, int(prev["height"]))
            prev_x2, prev_y2 = prev_x1 + int(prev["width"]), prev_y1 + prev_h
            cur_x1, cur_y1 = int(blk["x"]), int(blk["y"])
            cur_h = max(1, int(blk["height"]))
            cur_x2, cur_y2 = cur_x1 + int(blk["width"]), cur_y1 + cur_h
            line_h = max(12, min(prev_h, cur_h))
            v_gap = cur_y1 - prev_y2
            horiz_overlap = min(prev_x2, cur_x2) - max(prev_x1, cur_x1)
            aligned_left = abs(cur_x1 - prev_x1) <= line_h * 1.5
            if tight:
                same_scale = max(prev_h, cur_h) <= min(prev_h, cur_h) * 1.35
                should_merge = -line_h * 0.2 <= v_gap <= line_h * 0.25 and same_scale and horiz_overlap > 0
            else:
                should_merge = -line_h * 0.3 <= v_gap <= line_h * 0.75 and (horiz_overlap > 0 or aligned_left)
            if should_merge:
                nx1 = min(prev_x1, cur_x1)
                ny1 = min(prev_y1, cur_y1)
                nx2 = max(prev_x2, cur_x2)
                ny2 = max(prev_y2, cur_y2)
                prev["x"] = nx1
                prev["y"] = ny1
                prev["width"] = max(1, nx2 - nx1)
                prev["height"] = max(1, ny2 - ny1)
                prev["text"] = f"{prev['text']}\n{blk['text']}"
                prev["confidence"] = min(float(prev["confidence"]), float(blk["confidence"]))
                placed = True
                break
        if not placed:
            merged.append(dict(blk))
    return merged


def main() -> None:
    if "--check" in sys.argv:
        # Import checks run only during installation, never on the GUI thread.
        if sys.argv[-1] == "PaddleOCR":
            os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"
            importlib.import_module("paddle")
            importlib.import_module("paddleocr")
        else:
            importlib.import_module("easyocr")
        return
    session = EngineSession()
    for line in sys.stdin:
        try:
            request = json.loads(line)
            result = {"ok": True, **session.run(request)}
        except Exception as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        # EasyOCR's download progress ends without a newline.
        print("\n" + PROTOCOL_PREFIX + json.dumps(result, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
