"""Детектор лиц OpenCV YuNet (research.md R7). Модель скачивается в кэш один раз."""

from __future__ import annotations

import hashlib
import urllib.request
from pathlib import Path
from typing import Any

from reelsclipper.core.reframe import Face

MODEL_NAME = "face_detection_yunet_2023mar.onnx"
MODEL_URL = (
    "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/"
    "face_detection_yunet/face_detection_yunet_2023mar.onnx"
)
MODEL_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
DETECT_WIDTH = 640
SCORE_THRESHOLD = 0.7


class FaceModelError(RuntimeError):
    pass


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_model(models_dir: Path, url: str = MODEL_URL) -> Path:
    """Модель в кэше с проверкой SHA-256; при несовпадении файл удаляется."""
    path = models_dir / MODEL_NAME
    if path.exists() and _sha256(path) == MODEL_SHA256:
        return path
    models_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    try:
        urllib.request.urlretrieve(url, tmp)  # разовая загрузка модели (конституция II)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise FaceModelError(f"Не удалось скачать модель лиц YuNet: {exc}") from exc
    if _sha256(tmp) != MODEL_SHA256:
        tmp.unlink(missing_ok=True)
        raise FaceModelError("Модель лиц YuNet скачалась с неверной контрольной суммой")
    tmp.replace(path)
    return path


class YuNetFaces:
    def __init__(self, models_dir: Path) -> None:
        self.models_dir = models_dir
        self._detector: Any = None
        self._size: tuple[int, int] | None = None

    def cached(self) -> bool:
        path = self.models_dir / MODEL_NAME
        return path.exists() and _sha256(path) == MODEL_SHA256

    def detect(self, frame: Any) -> list[Face]:
        """Лица в координатах переданного кадра (BGR)."""
        import cv2

        h, w = frame.shape[:2]
        scale = DETECT_WIDTH / w if w > DETECT_WIDTH else 1.0
        small = cv2.resize(frame, (round(w * scale), round(h * scale))) if scale != 1.0 else frame
        sh, sw = small.shape[:2]
        if self._detector is None:
            model = ensure_model(self.models_dir)
            self._detector = cv2.FaceDetectorYN.create(str(model), "", (sw, sh), SCORE_THRESHOLD)
        if self._size != (sw, sh):
            self._detector.setInputSize((sw, sh))
            self._size = (sw, sh)
        _, found = self._detector.detect(small)
        faces: list[Face] = []
        if found is None:
            return faces
        for row in found:
            x, y, fw, fh = (float(v) / scale for v in row[:4])
            faces.append(Face(x=x, y=y, w=fw, h=fh, score=float(row[-1])))
        return faces
