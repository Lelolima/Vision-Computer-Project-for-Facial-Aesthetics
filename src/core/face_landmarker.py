"""
Detecção de landmarks faciais com a MediaPipe Tasks API (``FaceLandmarker``).

Substitui a API legada ``mp.solutions.face_mesh`` (removida no mediapipe 0.10.30+).
Mantém o mesmo contrato usado pelo restante do código:

* 478 landmarks (malha de 468 pontos + 10 de íris, equivalente a
  ``FaceMesh(refine_landmarks=True)``), com os mesmos índices;
* coordenadas em pixels calculadas como ``(int(x * largura), int(y * altura))``;
* apenas a primeira face (``num_faces=1``); ``None`` quando nenhuma face é detectada.

O modelo ``face_landmarker.task`` não é versionado no repositório: é baixado da URL
oficial do Google na primeira utilização, verificado por SHA-256 e mantido em cache.

Variáveis de ambiente:

* ``VISION_AESTHETICS_FACE_LANDMARKER_MODEL``: caminho de um ``.task`` já existente
  (sem download nem verificação de hash).
* ``VISION_AESTHETICS_MODEL_DIR``: diretório de cache do modelo
  (padrão: ``~/.cache/vision-aesthetics/models``).
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple

import cv2
import numpy as np

MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/"
    "face_landmarker/float16/1/face_landmarker.task"
)
MODEL_SHA256 = "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"
MODEL_FILENAME = "face_landmarker.task"

ENV_MODEL_PATH = "VISION_AESTHETICS_FACE_LANDMARKER_MODEL"
ENV_MODEL_DIR = "VISION_AESTHETICS_MODEL_DIR"

NUM_LANDMARKS = 478
_DOWNLOAD_TIMEOUT_S = 60
_download_lock = threading.Lock()


class ModelDownloadError(RuntimeError):
    """Falha ao baixar ou validar o modelo do FaceLandmarker."""


def default_model_dir() -> Path:
    env = os.environ.get(ENV_MODEL_DIR)
    if env:
        return Path(env)
    return Path.home() / ".cache" / "vision-aesthetics" / "models"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_verified(url: str, sha256: str, target: Path) -> Path:
    """Baixa ``url`` para ``target`` (escrita atômica) se o cache não existir ou divergir do SHA-256."""
    target = Path(target)
    with _download_lock:
        if target.is_file() and _sha256(target) == sha256:
            return target

        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}-", suffix=".part", dir=target.parent)
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as out, urllib.request.urlopen(
                url, timeout=_DOWNLOAD_TIMEOUT_S
            ) as resp:
                for chunk in iter(lambda: resp.read(1 << 20), b""):
                    out.write(chunk)
            digest = _sha256(tmp)
            if digest != sha256:
                raise ModelDownloadError(
                    f"SHA-256 inesperado para {url}: {digest} (esperado {sha256})"
                )
            os.replace(tmp, target)
        except ModelDownloadError:
            raise
        except Exception as exc:  # rede, disco, etc.
            raise ModelDownloadError(f"Falha ao baixar {url}: {exc}") from exc
        finally:
            if tmp.exists():
                tmp.unlink()
    return target


def ensure_model(model_dir: Optional[Path] = None) -> Path:
    """Retorna o caminho do ``face_landmarker.task``, baixando-o se necessário."""
    explicit = os.environ.get(ENV_MODEL_PATH)
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise ModelDownloadError(f"{ENV_MODEL_PATH} aponta para arquivo inexistente: {path}")
        return path

    model_dir = Path(model_dir) if model_dir is not None else default_model_dir()
    return fetch_verified(MODEL_URL, MODEL_SHA256, model_dir / MODEL_FILENAME)


def landmarks_to_pixels(
    face_landmarks: Sequence[Any], width: int, height: int
) -> List[Tuple[int, int]]:
    """Converte landmarks normalizados em pixels (mesma fórmula da API legada)."""
    return [(int(lm.x * width), int(lm.y * height)) for lm in face_landmarks]


def _create_landmarker(model_path: Path, min_detection_confidence: float):
    from mediapipe.tasks.python import BaseOptions
    from mediapipe.tasks.python.vision import (
        FaceLandmarker,
        FaceLandmarkerOptions,
        RunningMode,
    )

    options = FaceLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(model_path)),
        running_mode=RunningMode.IMAGE,  # equivale a static_image_mode=True
        num_faces=1,  # equivale a max_num_faces=1
        min_face_detection_confidence=min_detection_confidence,
    )
    return FaceLandmarker.create_from_options(options)


def _to_mp_image(rgb: np.ndarray):
    import mediapipe as mp

    return mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))


class FaceLandmarkDetector:
    """Wrapper do ``FaceLandmarker`` com a interface usada por este projeto."""

    def __init__(
        self,
        min_detection_confidence: float = 0.5,
        model_path: Optional[str] = None,
        landmarker: Any = None,
    ):
        self.min_detection_confidence = min_detection_confidence
        if landmarker is not None:  # injeção para testes
            self._landmarker = landmarker
            self.model_path = None
        else:
            self.model_path = Path(model_path) if model_path else ensure_model()
            self._landmarker = _create_landmarker(self.model_path, min_detection_confidence)

    def detect(self, image_bgr: np.ndarray) -> Optional[List[Tuple[int, int]]]:
        """Detecta a primeira face em uma imagem BGR e retorna landmarks em pixels."""
        rgb = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)
        result = self._landmarker.detect(_to_mp_image(rgb))
        if not result.face_landmarks:
            return None
        h, w = image_bgr.shape[:2]
        return landmarks_to_pixels(result.face_landmarks[0], w, h)

    def close(self) -> None:
        close = getattr(self._landmarker, "close", None)
        if close is not None:
            close()
