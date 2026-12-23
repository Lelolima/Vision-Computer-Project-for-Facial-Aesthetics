"""
Equivalência entre a MediaPipe Tasks API (FaceLandmarker) e a API legada FaceMesh.

Compara, em imagens oficiais de exemplo do MediaPipe, os landmarks e as saídas
derivadas usadas pelo projeto com a referência gravada a partir da API legada
(``tests/fixtures/legacy_facemesh_reference.json``, mediapipe 0.10.21).

O modelo ``.task`` e as imagens são baixados das URLs oficiais do Google (com
verificação SHA-256 e cache em ``VISION_AESTHETICS_MODEL_DIR``). Sem rede, os testes
são pulados, exceto quando ``VISION_AESTHETICS_REQUIRE_MODEL=1`` (usado no CI).

Os modelos não são idênticos (o ``face_landmarker.task`` é mais novo que o modelo
embutido na API legada), então a comparação usa tolerâncias relativas à diagonal
da imagem. Diferenças medidas na migração: média de 0,11 a 0,14 % da diagonal e
máximo de 0,48 %.
"""

import json
import os
from pathlib import Path

import cv2
import numpy as np
import pytest

from src.core import face_landmarker as fl

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "legacy_facemesh_reference.json"
REF = json.loads(FIXTURE.read_text(encoding="utf-8"))
IMAGES = sorted(REF["images"])

MEAN_TOL = 0.003  # 0,3 % da diagonal
MAX_TOL = 0.01  # 1 % da diagonal
MEASURE_TOL = 0.0075  # medidas em pixels: 0,75 % da diagonal
SCORE_TOL = 5.0  # pontuações 0-100


def _require_or_skip(exc):
    if os.environ.get("VISION_AESTHETICS_REQUIRE_MODEL") == "1":
        raise exc
    pytest.skip(f"Modelo/imagens indisponíveis (sem rede?): {exc}")


@pytest.fixture(scope="module")
def model_path():
    try:
        return fl.ensure_model()
    except fl.ModelDownloadError as exc:
        _require_or_skip(exc)


@pytest.fixture(scope="module")
def images():
    out = {}
    for name in IMAGES:
        meta = REF["images"][name]
        try:
            path = fl.fetch_verified(
                meta["url"], meta["sha256"], fl.default_model_dir() / "test-assets" / name
            )
        except fl.ModelDownloadError as exc:
            _require_or_skip(exc)
        img = cv2.imread(str(path))
        assert img is not None and list(img.shape[:2]) == meta["shape"]
        out[name] = img
    return out


def _diag(shape):
    return float(np.hypot(*shape))


@pytest.mark.integration
@pytest.mark.parametrize("name", IMAGES)
@pytest.mark.parametrize("conf", [0.5, 0.7])
def test_landmarks_match_legacy_facemesh(model_path, images, name, conf):
    meta = REF["images"][name]
    legacy = np.array(meta[f"landmarks_conf_{str(conf).replace('.', '_')}"])
    det = fl.FaceLandmarkDetector(min_detection_confidence=conf, model_path=str(model_path))
    try:
        new = det.detect(images[name])
    finally:
        det.close()

    assert new is not None
    assert len(new) == len(legacy) == fl.NUM_LANDMARKS
    assert all(isinstance(x, int) and isinstance(y, int) for x, y in new)
    dist = np.linalg.norm(np.array(new) - legacy, axis=1) / _diag(meta["shape"])
    assert dist.mean() <= MEAN_TOL, f"desvio médio {dist.mean():.4%}"
    assert dist.max() <= MAX_TOL, f"desvio máximo {dist.max():.4%}"


@pytest.mark.integration
def test_no_face_returns_none(model_path):
    det = fl.FaceLandmarkDetector(model_path=str(model_path))
    try:
        assert det.detect(np.zeros((100, 100, 3), dtype=np.uint8)) is None
    finally:
        det.close()


@pytest.mark.integration
@pytest.mark.parametrize("name", IMAGES)
def test_advanced_analysis_outputs_match_legacy(model_path, images, name):
    from src.core.advanced_analysis import AdvancedFacialAnalyzer

    meta = REF["images"][name]
    ref = meta["advanced"]
    tol = MEASURE_TOL * _diag(meta["shape"])
    result = AdvancedFacialAnalyzer().comprehensive_analysis(images[name])

    assert "error" not in result
    assert len(result["landmarks"]) == fl.NUM_LANDMARKS
    assert set(result["measurements"]) == set(ref["measurements"])
    for key, value in ref["measurements"].items():
        assert abs(result["measurements"][key] - value) <= tol, key
    aest = result["aesthetic_analysis"]
    assert abs(aest["golden_ratio_score"] - ref["golden_ratio_score"]) <= SCORE_TOL
    assert abs(aest["symmetry_score"] - ref["symmetry_score"]) <= SCORE_TOL
    assert set(aest["proportion_scores"]) == set(ref["proportion_scores"])
    for key, value in ref["proportion_scores"].items():
        assert abs(aest["proportion_scores"][key] - value) <= SCORE_TOL, key
    assert isinstance(result["face_shape"], str) and result["face_shape"]


@pytest.mark.integration
@pytest.mark.parametrize("name", IMAGES)
def test_profile_processor_outputs_match_legacy(model_path, images, name):
    from src.core.profile_processor import ProfileProcessor

    meta = REF["images"][name]
    ref = meta["profile"]
    tol = MEASURE_TOL * _diag(meta["shape"])
    result = ProfileProcessor().analyze_profile(images[name])

    assert "error" not in result
    assert len(result["landmarks"]) == fl.NUM_LANDMARKS
    assert set(result["measurements"]) == set(ref["measurements"])
    for key, value in ref["measurements"].items():
        assert abs(result["measurements"][key] - value) <= tol, key
    assert abs(result["symmetry_score"] - ref["symmetry_score"]) <= SCORE_TOL
