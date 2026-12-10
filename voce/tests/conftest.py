import shutil

import numpy as np
import pytest

HA_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
richiede_ffmpeg = pytest.mark.skipif(not HA_FFMPEG, reason="ffmpeg/ffprobe not installed")


class FintaTTS:
    """Stand-in for Kokoro: 10 ms of tone per character, at 24 kHz."""

    motore = "finto"
    voce = "if_sara"
    sr = 24000
    provider = "CPUExecutionProvider"
    provider_nota = None

    def sintetizza(self, testo: str) -> np.ndarray:
        n = int(0.01 * len(testo.strip()) * self.sr)
        t = np.arange(n) / self.sr
        return (0.3 * np.sin(2 * np.pi * 220 * t) * (1 + np.sin(2 * np.pi * 3 * t)) / 2).astype(np.float32)


@pytest.fixture
def finta_tts():
    return FintaTTS()
