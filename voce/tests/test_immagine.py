"""The image's caches (17/12): Triton and numba must not write in HOME (/app, root's) or site-packages, else every
episode of the voice B is a 500. The Dockerfile sets them itself, not only docker-compose.voxcpm.yml."""

import os
import tempfile
from pathlib import Path

import pytest

DOCKERFILE = Path(__file__).resolve().parents[1] / "Dockerfile"
CACHE = {"NUMBA_CACHE_DIR": "/cache/numba", "TRITON_CACHE_DIR": "/cache/triton"}


@pytest.mark.skipif(not DOCKERFILE.exists(), reason="Dockerfile not in the image")
def test_dockerfile_imposta_le_cache():
    righe = [r.strip() for r in DOCKERFILE.read_text().splitlines() if r.strip().startswith("ENV ")]
    for nome, cartella in CACHE.items():
        assert any(f"{nome}={cartella}" in r for r in righe), nome


@pytest.mark.skipif(not Path("/cache").is_dir(), reason="not inside the image")
def test_cache_scrivibili_nell_immagine():
    for nome, cartella in CACHE.items():
        assert os.environ.get(nome) == cartella, nome
        with tempfile.NamedTemporaryFile(dir=cartella):
            pass
