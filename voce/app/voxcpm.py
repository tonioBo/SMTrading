"""VoxCPM2 «voce B» (E16, Matteo's choice of 15/12): the designed voice, 30 diffusion steps, then a light filter
(de-esser, high shelf -6 dB at 7 kHz, low pass at 12 kHz). Only on the GPU (~53 s of compute per minute of audio,
peak ~9.3 GB with nothing else loaded): it is loaded for an episode and freed right after it (`libera`), so the news'
model can come back on the card. Installed only in the image VARIANTE=voxcpm (requirements-voxcpm.txt) and switched
on by VOCE_VOXCPM=1; otherwise the service is Kokoro alone, as before.

A stable voice in the episode (the designed voice changes at every call: 206/230/245 Hz between paragraphs, e16):
- every paragraph is read in pieces of whole sentences of at most MAX_PEZZO characters (a number is never cut);
- VOCE_VOXCPM_RIFERIMENTO (a wav of a voice designed once and approved by ear, synthetic: never a real person) is,
  when set, the reference of every piece, the first included: the same voice in every episode (sample 06_c). The
  voxcpm image carries the reference of 15/12 (voce/riferimenti/voce-b.wav) and docker-compose.voxcpm.yml sets it;
- without it (or with a path that does not exist: a warning) the first piece is generated from the voice
  description and a clip of it (8-15 s, cut at a pause) becomes the reference of every following piece.
Every call is seeded (SEME): the same text gives the same audio.

`fabbrica` builds the model (tests inject a fake: no torch, no GPU); `memoria_libera` returns the card's free bytes
(None: unknown), checked before loading: under MEMORIA_MINIMA the engine refuses (`SchedaPiena`) and the backend
reads the episode with Kokoro."""

import gc
import logging
import os
import tempfile
import threading
from collections.abc import Callable
from typing import Any

import numpy as np

from .testo import dividi, raggruppa

log = logging.getLogger("voce.voxcpm")

MOTORE = "voxcpm2"
VOCE = "progettata-b"
MODELLO = "openbmb/VoxCPM2"
ISTRUZIONE = ("(Voce femminile italiana di circa trentacinque anni, calda, naturale e sorridente, conduttrice di un "
              "podcast di finanza, ritmo disteso e colloquiale)")
PASSI = 30  # diffusion steps (10 by default: 30 is cleaner, e16 «Aggiornamento»)
CFG = 2.0  # 1.5 measured flatter
SEME = 42
PAUSA_FRASE = 0.0  # VoxCPM2 reads a piece of sentences in one call: its own pauses between sentences
PAUSA_PARAGRAFO = 0.65
# a paragraph is read in pieces of whole sentences of at most MAX_PEZZO characters (prova vera 17/12: the 1.768-character
# «conti» paragraph in one call came out with wrong P&L and stops; in pieces of <= 350 all 29 numbers were right),
# joined by a pause shorter than the paragraph's (0.65 s between pieces made «conti» ~30 s longer)
MAX_PEZZO = 350
PAUSA_PEZZO = 0.3
RIF_MIN_S = 8.0
RIF_MAX_S = 15.0
RIF_SILENZIO = 0.01  # moving-average amplitude under which a frame is a pause (the cut of the reference)
# the light filter of voce B (ffmpeg), applied at the model's rate before the mix
FILTRO_B = "deesser=i=0.4,highshelf=f=7000:g=-6,lowpass=f=12000"
MEMORIA_MINIMA = int(9.5 * 2**30)  # peak ~9.3 GB measured (8.8 GB reserved by torch + the CUDA context)
FRAZIONE_MEMORIA = 9.5 / 15.9  # torch's cap on the 16 GB card, as in the trials (9.0) plus a little headroom


class SchedaPiena(Exception):
    """The card has not enough free memory for VoxCPM2 (another model loaded): plain Italian."""


def _fabbrica_vera() -> Any:  # pragma: no cover - needs torch, voxcpm and the GPU
    import torch
    from voxcpm import VoxCPM

    torch.cuda.set_per_process_memory_fraction(FRAZIONE_MEMORIA)
    m = VoxCPM.from_pretrained(os.environ.get("VOCE_VOXCPM_MODELLO", MODELLO), load_denoiser=False, optimize=True,
                               device="cuda")
    m.generate(text=ISTRUZIONE + "Prova.", inference_timesteps=PASSI)  # torch.compile's warm-up (~70 s)
    return m


def _memoria_vera() -> int | None:  # pragma: no cover - needs torch and the GPU
    try:
        import torch

        libera, _totale = torch.cuda.mem_get_info()
        return int(libera)
    except Exception:  # noqa: BLE001
        return None


def _semina(seme: int) -> None:  # pragma: no cover - needs torch
    try:
        import torch

        torch.manual_seed(seme)
    except ImportError:
        pass


def _svuota_cuda() -> None:  # pragma: no cover - needs torch
    try:
        import torch

        torch.cuda.empty_cache()
    except Exception:
        log.warning("voxcpm2: cuda cache not emptied", exc_info=True)


def riferimento_da(audio: np.ndarray, sr: int) -> np.ndarray:
    """The reference clip from the first paragraph: up to RIF_MAX_S, cut at the last pause after RIF_MIN_S (the whole
    piece when there is none: never mid-word if a pause exists)."""
    pezzo = np.asarray(audio[: int(RIF_MAX_S * sr)], dtype=np.float32)
    n = max(1, int(0.05 * sr))
    if len(pezzo) <= int(RIF_MIN_S * sr):
        return pezzo
    inv = np.convolve(np.abs(pezzo), np.ones(n) / n, mode="same")
    quiete = np.flatnonzero(inv < RIF_SILENZIO)
    quiete = quiete[quiete > int(RIF_MIN_S * sr)]
    return pezzo[: quiete[-1]] if len(quiete) else pezzo


def filtra_b(x: np.ndarray, sr: int, esegui: Callable[[list[str], bytes], bytes] | None = None) -> np.ndarray:
    """FILTRO_B through ffmpeg (float32 mono in and out, same rate)."""
    if len(x) == 0:
        return x.astype(np.float32)
    if esegui is None:
        from .mix import _ffmpeg

        def esegui(args: list[str], dati: bytes) -> bytes:
            return _ffmpeg(args, dati).stdout

    out = esegui(["-f", "f32le", "-ar", str(sr), "-ac", "1", "-i", "pipe:0", "-af", FILTRO_B,
                  "-f", "f32le", "-ac", "1", "pipe:1"], x.astype("<f4").tobytes())
    return np.frombuffer(out, dtype="<f4").astype(np.float32)


def _scrivi_wav(x: np.ndarray, sr: int) -> str:
    from .mix import wav_bytes

    fd, path = tempfile.mkstemp(prefix="voce-rif-", suffix=".wav")
    with os.fdopen(fd, "wb") as f:
        f.write(wav_bytes(x, sr))
    return path


class VoxCPMTTS:
    """`sintetizza_episodio(testi)` -> one float32 array per text at `sr`, the voice kept stable across them;
    `libera()` frees the card. Thread-safe (one episode at a time)."""

    motore = MOTORE
    voce = VOCE
    provider = "cuda"
    provider_nota: str | None = None

    def __init__(self, *, fabbrica: Callable[[], Any] | None = None,
                 memoria_libera: Callable[[], int | None] | None = None,
                 filtro: Callable[[np.ndarray, int], np.ndarray] | None = None,
                 riferimento: str | None = None, semina: Callable[[int], None] | None = None,
                 svuota: Callable[[], None] | None = None) -> None:
        self._fabbrica = fabbrica or _fabbrica_vera
        self._memoria = memoria_libera or _memoria_vera
        self._filtro = filtro or filtra_b
        self._semina = semina or _semina
        self._svuota = svuota or _svuota_cuda
        self.riferimento = riferimento if riferimento is not None else (os.environ.get("VOCE_VOXCPM_RIFERIMENTO")
                                                                        or None)
        if self.riferimento and not os.path.isfile(self.riferimento):
            # a wrong path must not turn every episode into a 500: the voice of the first paragraph, as without one
            log.warning("voxcpm2: reference voice %s not found: the episode's first paragraph is the reference",
                        self.riferimento)
            self.riferimento = None
        self._m: Any = None
        self.sr = 48000
        self._lock = threading.Lock()

    @property
    def caricato(self) -> bool:
        return self._m is not None

    def _carica(self) -> Any:
        if self._m is None:
            libera = self._memoria()
            if libera is not None and libera < MEMORIA_MINIMA:
                raise SchedaPiena(f"scheda con {libera / 2**30:.1f} GB liberi: ne servono "
                                  f"{MEMORIA_MINIMA / 2**30:.1f} per VoxCPM2")
            self._m = self._fabbrica()
            self.sr = int(getattr(getattr(self._m, "tts_model", None), "sample_rate", 48000))
            log.info("voxcpm2 loaded (sr %d)", self.sr)
        return self._m

    def libera(self) -> None:
        """The model out of the card's memory (the next episode loads it again)."""
        with self._lock:
            if self._m is None:
                return
            self._m = None
            gc.collect()
            self._svuota()
            log.info("voxcpm2 freed")

    def _genera(self, m: Any, testo: str, rif: str | None) -> np.ndarray:
        self._semina(SEME)
        w = m.generate(text=testo if rif else ISTRUZIONE + testo, reference_wav_path=rif, cfg_value=CFG,
                       inference_timesteps=PASSI)
        return np.asarray(w, dtype=np.float32)

    def sintetizza_episodio(self, testi: list[str]) -> list[np.ndarray]:
        with self._lock:
            m = self._carica()
            rif = self.riferimento
            tmp: str | None = None
            out: list[np.ndarray] = []
            p_par = np.zeros(int(PAUSA_PARAGRAFO * self.sr), dtype=np.float32)
            p_pez = np.zeros(int(PAUSA_PEZZO * self.sr), dtype=np.float32)
            try:
                for testo in testi:
                    parti: list[np.ndarray] = []
                    for frasi in dividi(testo or ""):
                        for k, pezzo in enumerate(raggruppa(frasi, MAX_PEZZO)):
                            audio = self._genera(m, pezzo, rif)  # same reference and seed for every piece
                            if rif is None and len(audio):  # the first piece's voice for all the others
                                tmp = rif = _scrivi_wav(riferimento_da(audio, self.sr), self.sr)
                            if parti:
                                parti.append(p_pez if k else p_par)
                            parti.append(audio)
                    voce = np.concatenate(parti).astype(np.float32) if parti else np.zeros(0, dtype=np.float32)
                    out.append(self._filtro(voce, self.sr))
            finally:
                if tmp:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
            return out

    def sintetizza(self, testo: str) -> np.ndarray:
        return self.sintetizza_episodio([testo])[0]
