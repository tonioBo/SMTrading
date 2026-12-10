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

CUDA = "CUDAExecutionProvider"
CPU = "CPUExecutionProvider"
# Kokoro's input length changes with every sentence: the exhaustive cuDNN search would rerun for each new shape.
OPZIONI_CUDA = {"cudnn_conv_algo_search": "DEFAULT"}


def apri_sessione(ort, modello: str, opts, richiesto: str | None = None):
    """ONNX session on the GPU when possible, otherwise on the CPU.

    richiesto (env VOCE_PROVIDER): "auto" (default: CUDA if onnxruntime offers it and it starts, else CPU),
    "cpu" (never the GPU), "cuda" (as auto, but the fallback is logged as an error).
    Returns (session, provider actually in use, note on why it is not the GPU or None).
    """
    richiesto = (richiesto or os.environ.get("VOCE_PROVIDER", "auto")).strip().lower()
    if richiesto not in ("auto", "cpu", "cuda"):
        log.warning("VOCE_PROVIDER=%r unknown: using auto", richiesto)
        richiesto = "auto"
    nota = None
    if richiesto == "cpu":
        nota = "VOCE_PROVIDER=cpu"
    elif CUDA not in ort.get_available_providers():
        nota = "onnxruntime senza CUDA (immagine CPU)"
    else:
        try:
            if hasattr(ort, "preload_dlls"):  # CUDA/cuDNN from the nvidia-* wheels (onnxruntime >= 1.21)
                ort.preload_dlls()
            sess = ort.InferenceSession(modello, sess_options=opts, providers=[(CUDA, OPZIONI_CUDA), CPU])
            if sess.get_providers()[0] == CUDA:
                return sess, CUDA, None
            # onnxruntime already dropped CUDA by itself (no card/driver seen): the session is a CPU one, keep it
            nota = "CUDA non avviato (nessuna scheda o driver visibile)"
            (log.error if richiesto == "cuda" else log.warning)("voce on CPU: %s", nota)
            return sess, CPU, nota
        except Exception as e:  # noqa: BLE001
            nota = f"CUDA non avviato: {e!r}"[:300]
        (log.error if richiesto == "cuda" else log.warning)("voce on CPU: %s", nota)
    sess = ort.InferenceSession(modello, sess_options=opts, providers=[CPU])
    return sess, CPU, nota


class KokoroTTS:
    """Loads the model once; `sintetizza` returns float32 mono at SR_TTS."""

    motore = "kokoro"
    voce = VOCE
    sr = SR_TTS
    provider = CPU
    provider_nota: str | None = None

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
        sess, self.provider, self.provider_nota = apri_sessione(ort, modello, opts)
        self._k = Kokoro.from_session(sess, voci)
        self._lock = threading.Lock()
        log.info("kokoro loaded (%s, provider %s, %d threads)%s", os.path.basename(modello), self.provider, threads,
                 f": {self.provider_nota}" if self.provider_nota else "")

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
