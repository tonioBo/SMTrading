"""Italian TTS with Kokoro-82M (kokoro-onnx), female voice if_sara."""

import logging
import os
import re
import threading

import numpy as np

from .testo import dividi

log = logging.getLogger("voce.tts")

SR_TTS = 24000
VOCE = "if_sara"
LINGUA = "it"
PAUSA_FRASE = 0.38  # seconds between sentences (a breath: more natural than run-on speech)
PAUSA_PARAGRAFO = 0.65  # seconds between paragraphs

_FLAG_LINGUA = re.compile(r"\([a-z]{2,3}(-[a-z]+)?\)")


class KokoroTTS:
    """Loads the model once; `sintetizza` returns float32 mono at SR_TTS."""

    motore = "kokoro"
    voce = VOCE
    sr = SR_TTS

    def __init__(self, modello: str | None = None, voci: str | None = None, threads: int | None = None,
                 velocita: float | None = None):
        import onnxruntime as ort
        from kokoro_onnx import Kokoro

        modello = modello or os.environ.get("VOCE_MODELLO", "/models/kokoro-v1.0.onnx")
        voci = voci or os.environ.get("VOCE_VOCI", "/models/voices-v1.0.bin")
        threads = threads or int(os.environ.get("VOCE_THREADS", "8"))
        self.velocita = velocita or float(os.environ.get("VOCE_VELOCITA", "0.93"))
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        sess = ort.InferenceSession(modello, sess_options=opts, providers=["CPUExecutionProvider"])
        self._k = Kokoro.from_session(sess, voci)
        self._lock = threading.Lock()
        log.info("kokoro loaded (%s, %d threads)", os.path.basename(modello), threads)

    def fonemi(self, frase: str) -> str:
        """Italian phonemes; English-word language-switch flags like (en)/(it) are removed."""
        import phonemizer
        from kokoro_onnx.tokenizer import _espeak_lock

        with _espeak_lock:
            ph = phonemizer.phonemize(frase, LINGUA, preserve_punctuation=True, with_stress=True,
                                      language_switch="remove-flags")
        ph = _FLAG_LINGUA.sub("", ph)
        vocab = self._k.tokenizer.vocab
        return " ".join("".join(c for c in ph if c in vocab).split())

    def _frase(self, frase: str) -> np.ndarray:
        ph = self.fonemi(frase)
        if not ph.strip():
            return np.zeros(0, dtype=np.float32)
        audio, sr = self._k.create(ph, voice=VOCE, speed=self.velocita, lang=LINGUA, is_phonemes=True)
        assert sr == SR_TTS
        return np.asarray(audio, dtype=np.float32)

    def sintetizza(self, testo: str) -> np.ndarray:
        with self._lock:
            return componi(dividi(testo), self._frase)


def componi(paragrafi: list[list[str]], frase_audio, sr: int = SR_TTS) -> np.ndarray:
    """Concatenate per-sentence audio with sentence/paragraph pauses."""
    parti: list[np.ndarray] = []
    p_frase = np.zeros(int(PAUSA_FRASE * sr), dtype=np.float32)
    p_par = np.zeros(int(PAUSA_PARAGRAFO * sr), dtype=np.float32)
    for i, frasi in enumerate(paragrafi):
        if i:
            parti.append(p_par)
        for j, f in enumerate(frasi):
            if j:
                parti.append(p_frase)
            parti.append(frase_audio(f))
    if not parti:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(parti).astype(np.float32)
