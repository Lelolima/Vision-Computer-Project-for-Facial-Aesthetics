"""
Testes unitários do wrapper da MediaPipe Tasks API (sem baixar o modelo).

Garantem que o contrato da API legada ``mp.solutions.face_mesh`` foi preservado:
primeira face apenas, ``None`` sem face, entrada BGR convertida para RGB e
coordenadas ``(int(x * w), int(y * h))``.
"""

import hashlib
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from src.core import face_landmarker as fl
from src.core.advanced_analysis import AdvancedFacialAnalyzer
from src.core.face_detection import FaceDetector


def _lm(x, y):
    return SimpleNamespace(x=x, y=y, z=0.0)


class FakeLandmarker:
    def __init__(self, faces):
        self.faces = faces
        self.images = []
        self.closed = False

    def detect(self, mp_image):
        self.images.append(mp_image.numpy_view().copy())
        return SimpleNamespace(face_landmarks=self.faces)

    def close(self):
        self.closed = True


def test_landmarks_to_pixels_uses_legacy_truncation():
    pts = [_lm(0.0, 0.0), _lm(0.5, 0.25), _lm(0.999, 0.999), _lm(0.3333, 0.6667)]
    assert fl.landmarks_to_pixels(pts, 200, 100) == [
        (0, 0),
        (100, 25),
        (int(0.999 * 200), int(0.999 * 100)),
        (int(0.3333 * 200), int(0.6667 * 100)),
    ]


def test_detect_returns_none_without_face():
    det = fl.FaceLandmarkDetector(landmarker=FakeLandmarker([]))
    assert det.detect(np.zeros((10, 10, 3), dtype=np.uint8)) is None


def test_detect_uses_only_first_face_and_pixel_coords():
    first = [_lm(0.1, 0.2)] * fl.NUM_LANDMARKS
    second = [_lm(0.9, 0.9)] * fl.NUM_LANDMARKS
    det = fl.FaceLandmarkDetector(landmarker=FakeLandmarker([first, second]))
    out = det.detect(np.zeros((50, 100, 3), dtype=np.uint8))  # h=50, w=100
    assert len(out) == fl.NUM_LANDMARKS
    assert set(out) == {(10, 10)}


def test_detect_converts_bgr_to_rgb():
    fake = FakeLandmarker([])
    det = fl.FaceLandmarkDetector(landmarker=fake)
    bgr = np.zeros((4, 4, 3), dtype=np.uint8)
    bgr[..., 0] = 255  # azul em BGR
    det.detect(bgr)
    rgb = fake.images[0]
    assert rgb[0, 0].tolist() == [0, 0, 255]


def test_close_delegates():
    fake = FakeLandmarker([])
    fl.FaceLandmarkDetector(landmarker=fake).close()
    assert fake.closed


def test_create_landmarker_options(monkeypatch, tmp_path):
    from mediapipe.tasks.python import vision

    captured = {}

    def fake_create(options):
        captured["options"] = options
        return FakeLandmarker([])

    monkeypatch.setattr(vision.FaceLandmarker, "create_from_options", staticmethod(fake_create))
    model = tmp_path / "m.task"
    model.write_bytes(b"x")
    fl.FaceLandmarkDetector(min_detection_confidence=0.7, model_path=str(model))
    opts = captured["options"]
    assert opts.running_mode == vision.RunningMode.IMAGE
    assert opts.num_faces == 1
    assert opts.min_face_detection_confidence == 0.7
    assert opts.base_options.model_asset_path == str(model)


def test_analyzers_keep_legacy_confidences(monkeypatch):
    created = []

    class Spy:
        def __init__(self, min_detection_confidence=0.5, **_):
            created.append(min_detection_confidence)

    monkeypatch.setattr("src.core.advanced_analysis.FaceLandmarkDetector", Spy)
    monkeypatch.setattr("src.core.face_detection.FaceLandmarkDetector", Spy)
    AdvancedFacialAnalyzer()
    FaceDetector()
    assert created == [0.7, 0.5]


def test_analyzer_returns_error_without_face():
    det = fl.FaceLandmarkDetector(landmarker=FakeLandmarker([]))
    result = AdvancedFacialAnalyzer(landmark_detector=det).comprehensive_analysis(
        np.zeros((100, 100, 3), dtype=np.uint8)
    )
    assert "error" in result


# --------------------------------------------------------------------------- download


def _serve(monkeypatch, payload: bytes):
    calls = []

    class Resp:
        def __init__(self):
            self._data = [payload, b""]

        def read(self, _n):
            return self._data.pop(0)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(url, timeout):
        calls.append(url)
        return Resp()

    monkeypatch.setattr(fl.urllib.request, "urlopen", fake_urlopen)
    return calls


def test_fetch_verified_downloads_and_caches(monkeypatch, tmp_path):
    payload = b"modelo"
    sha = hashlib.sha256(payload).hexdigest()
    calls = _serve(monkeypatch, payload)
    target = tmp_path / "sub" / "m.task"
    assert fl.fetch_verified("https://exemplo/m.task", sha, target) == target
    assert target.read_bytes() == payload
    # segunda chamada usa o cache
    fl.fetch_verified("https://exemplo/m.task", sha, target)
    assert calls == ["https://exemplo/m.task"]
    assert [p.name for p in target.parent.iterdir()] == ["m.task"]


def test_fetch_verified_rejects_wrong_hash(monkeypatch, tmp_path):
    _serve(monkeypatch, b"corrompido")
    target = tmp_path / "m.task"
    with pytest.raises(fl.ModelDownloadError, match="SHA-256"):
        fl.fetch_verified("https://exemplo/m.task", "0" * 64, target)
    assert list(tmp_path.iterdir()) == []


def test_fetch_verified_redownloads_corrupted_cache(monkeypatch, tmp_path):
    payload = b"bom"
    target = tmp_path / "m.task"
    target.write_bytes(b"ruim")
    calls = _serve(monkeypatch, payload)
    fl.fetch_verified("https://exemplo/m.task", hashlib.sha256(payload).hexdigest(), target)
    assert calls and target.read_bytes() == payload


def test_ensure_model_env_overrides(monkeypatch, tmp_path):
    model = tmp_path / "custom.task"
    model.write_bytes(b"x")
    monkeypatch.setenv(fl.ENV_MODEL_PATH, str(model))
    assert fl.ensure_model() == model
    monkeypatch.setenv(fl.ENV_MODEL_PATH, str(tmp_path / "nao_existe.task"))
    with pytest.raises(fl.ModelDownloadError):
        fl.ensure_model()


def test_default_model_dir_env(monkeypatch, tmp_path):
    monkeypatch.setenv(fl.ENV_MODEL_DIR, str(tmp_path))
    assert fl.default_model_dir() == Path(tmp_path)
