"""OCR with the Workshop 5/6 RapidOCR configuration.

Same engine and settings as the workshop (extract_ocr.py / ocr_backend.py):
RapidOCR 3.9.2, ONNX Runtime on CPU, English detection (PP-OCRv3 mobile) and
recognition (PP-OCRv5 mobile) plus the angle classifier, text_score=0.0,
max_side_len=4096, 300 DPI renders, lines with score >= 0.90 accepted.

The three model files are verified by SHA-256 (same digests as the workshop).
They are never downloaded at run time: bake them into the image (see
scripts/fetch_ocr_models.py) or mount them and set OCR_MODEL_DIR.

If OCR_MODEL_DIR does not hold the workshop models the engine falls back to the
models packaged with rapidocr, and `profile` says so. That fallback is for
development only; the baseline must be run with the workshop models.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

MODEL_SHA256 = {
    "Det": ("en_PP-OCRv3_det_mobile.onnx",
            "ea07c15d38ac40cd69da3c493444ec75b44ff23840553ff8ba102c1219ed39c2"),
    "Rec": ("en_PP-OCRv5_rec_mobile.onnx",
            "c3461add59bb4323ecba96a492ab75e06dda42467c9e3d0c18db5d1d21924be8"),
    "Cls": ("ch_ppocr_mobile_v2.0_cls_mobile.onnx",
            "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c"),
}
DPI = 300
ACCEPT_SCORE = 0.90  # workshop review threshold


@dataclass
class OcrLine:
    text: str
    score: float
    x0: float  # bounding box in PDF points
    y0: float
    x1: float
    y1: float

    @property
    def x(self) -> float:
        return self.x0

    @property
    def y(self) -> float:
        return self.y0


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def workshop_models(model_dir: str | os.PathLike | None) -> dict[str, Path] | None:
    """Paths of the three verified workshop models, or None if not all present."""
    if not model_dir:
        return None
    found = {}
    for role, (name, digest) in MODEL_SHA256.items():
        path = Path(model_dir) / name
        if not path.is_file():
            return None
        if _sha256(path) != digest:
            raise ValueError(f"{name}: SHA-256 does not match the workshop model")
        found[role] = path
    return found


class OcrEngine:
    def __init__(self, model_dir: str | os.PathLike | None = None) -> None:
        from importlib.metadata import version
        from rapidocr import (EngineType, LangDet, LangRec, ModelType, OCRVersion,
                              RapidOCR)
        models = workshop_models(model_dir if model_dir is not None
                                 else os.environ.get("OCR_MODEL_DIR"))
        self.rapidocr_version = version("rapidocr")
        if models:
            self.profile = "workshop-models"
            params = {
                "Global.text_score": 0.0,
                "Global.max_side_len": 4096,
                "Det.engine_type": EngineType("onnxruntime"),
                "Det.lang_type": LangDet("en"),
                "Det.model_type": ModelType("mobile"),
                "Det.ocr_version": OCRVersion("PP-OCRv4"),
                "Rec.engine_type": EngineType("onnxruntime"),
                "Rec.lang_type": LangRec("en"),
                "Rec.model_type": ModelType("mobile"),
                "Rec.ocr_version": OCRVersion("PP-OCRv5"),
                "Cls.engine_type": EngineType("onnxruntime"),
                "Cls.lang_type": LangDet("ch"),
                "Cls.model_type": ModelType("mobile"),
                "Cls.ocr_version": OCRVersion("PP-OCRv4"),
                "EngineConfig.onnxruntime.use_cuda": False,
                "EngineConfig.onnxruntime.use_dml": False,
                "EngineConfig.onnxruntime.intra_op_num_threads": 2,
                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                **{f"{role}.model_path": str(path) for role, path in models.items()},
            }
            self.engine = RapidOCR(params=params)
        else:
            self.profile = "DEV-FALLBACK-packaged-rapidocr-models"
            self.engine = RapidOCR(params={"Global.text_score": 0.0,
                                           "Global.max_side_len": 4096})

    def describe(self) -> dict:
        return {"engine": "rapidocr", "version": self.rapidocr_version,
                "profile": self.profile, "dpi": DPI, "accept_score": ACCEPT_SCORE}

    def recognize(self, page, bbox) -> list[OcrLine]:
        """OCR one region of a PyMuPDF page; returns lines in reading order."""
        import pymupdf
        clip = pymupdf.Rect(bbox) & page.rect
        if clip.is_empty:
            return []
        pix = page.get_pixmap(dpi=DPI, clip=clip * page.rotation_matrix, alpha=False)
        result = self.engine(pix.tobytes("png"))
        if result.txts is None or result.boxes is None:
            return []
        scale = 72 / DPI
        lines = []
        for text, quad, score in zip(result.txts, result.boxes.tolist(), result.scores):
            if not str(text).strip():
                continue
            ys = [p[1] for p in quad]
            xs = [p[0] for p in quad]
            lines.append(OcrLine(str(text).strip(), float(score),
                                 clip.x0 + min(xs) * scale, clip.y0 + min(ys) * scale,
                                 clip.x0 + max(xs) * scale, clip.y0 + max(ys) * scale))
        # reading order: top to bottom, then left to right within a text row
        lines.sort(key=lambda l: (round(l.y / 4), l.x))
        return lines
