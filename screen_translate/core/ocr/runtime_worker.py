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
from pathlib import Path
from typing import Any

PROTOCOL_PREFIX = "SCREEN_TRANSLATE_OCR:"


class EngineSession:
    def __init__(self) -> None:
        self.reader: Any = None
        self.key: str | None = None

    def load(self, request: dict[str, Any]) -> Any:
        config = request["config"]
        key = json.dumps(config, sort_keys=True)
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
            self.reader = easyocr.Reader(
                languages,
                gpu=False if config["device"] == "cpu" else config["device"],
                model_storage_directory=str(root / "weights"),
                user_network_directory=str(root / "user_network"),
                download_enabled=download,
                verbose=False,
            )
        elif config["engine"] == "PaddleOCR":
            os.environ["PADDLE_PDX_CACHE_HOME"] = str(root / "paddlex")
            os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"
            # BOS supports anonymous direct downloads and needs no account/token.
            os.environ["PADDLE_PDX_MODEL_SOURCE"] = "BOS"
            from paddleocr import PaddleOCR

            models = config["paddle_models"]
            options = {}
            for role, name in models.items():
                options[f"{role}_model_name"] = name
                directory = root / "paddlex" / "official_models" / name
                if not download:
                    if not directory.is_dir():
                        raise RuntimeError("Model files are missing. Download this language again in OCR settings.")
                    options[f"{role}_model_dir"] = str(directory)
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
        reader = self.load(request)
        root = Path(config["model_root"])
        if request["operation"] == "prepare":
            if config["engine"] == "EasyOCR":
                paths = list((root / "weights").glob("*.pth"))
            else:
                paths = [
                    path
                    for name in config["paddle_models"].values()
                    for path in (root / "paddlex" / "official_models" / name).rglob("*")
                    if path.is_file() and not path.name.startswith(".")
                ]
            if not paths:
                raise RuntimeError("Model download completed without model files. Please retry.")
            return {"files": [str(path.relative_to(root)) for path in paths]}

        import numpy as np
        from PIL import Image

        image = Image.open(io.BytesIO(base64.b64decode(request["image"]))).convert("RGB")
        limit = int(config["max_image_size"])
        image.thumbnail((limit, limit), Image.Resampling.LANCZOS)
        # Both libraries accept OpenCV-style BGR arrays.
        array = np.asarray(image)[:, :, ::-1].copy()
        confidence = float(config["confidence"])
        if config["engine"] == "EasyOCR":
            results = reader.readtext(
                array,
                detail=1,
                paragraph=False,
                workers=0,
                batch_size=1,
                rotation_info=[90, 180, 270] if config["orientation"] else None,
            )
            lines = [str(text) for _box, text, score in results if float(score) >= confidence]
        else:
            lines = []
            for result in reader.predict(array, text_rec_score_thresh=confidence):
                lines.extend(str(text) for text in result["rec_texts"])
        return {"text": "\n".join(lines).strip()}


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
        print(PROTOCOL_PREFIX + json.dumps(result, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
