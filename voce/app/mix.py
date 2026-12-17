"""Episode assembly: themes, stingers, ducked music bed under apertura/chiusura, loudness-normalised MP3."""

import json
import re
import subprocess
import tempfile

import numpy as np

from . import musica
from .musica import SR

CON_LETTO = {"apertura", "chiusura"}  # segment types with the music bed under the voice
VOCE_RMS = 0.1  # -20 dBFS target RMS for voice before loudnorm
G_SIGLA = 0.45
G_STINGER = 0.5
LETTO_ALTO = 0.42  # bed gain with no voice
LETTO_BASSO = 0.1  # bed gain under the voice (~ -16 dB below it)
LUFS = -16.0
BITRATE = "160k"
PAUSA_PRIMA_STINGER = 0.5  # s of silence after a chapter's last word
PAUSA_DOPO_STINGER = 0.15  # s after the sting's end (its tail rings under) before the voice restarts
# a light «warmth» on the voice before the mix: gentle low-shelf, de-harsh the top, soft compression
FILTRO_VOCE = ("highpass=f=70,lowshelf=f=180:g=2.5,equalizer=f=3200:t=q:w=1.2:g=-1.5,"
               "highshelf=f=9000:g=-2,acompressor=threshold=-20dB:ratio=2.5:attack=8:release=120:makeup=1.5")


def _ffmpeg(args: list[str], dati: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "info", *args], input=dati,
                          capture_output=True, check=True)


def ricampiona(x: np.ndarray, sr_in: int, sr_out: int = SR, *, calore: bool = False) -> np.ndarray:
    """High-quality resample through ffmpeg (soxr); `calore`: FILTRO_VOCE too (the voice's warmth)."""
    if (sr_in == sr_out and not calore) or len(x) == 0:
        return x.astype(np.float32)
    filtro = f"aresample={sr_out}:resampler=soxr" + (f",{FILTRO_VOCE}" if calore else "")
    r = _ffmpeg(["-f", "f32le", "-ar", str(sr_in), "-ac", "1", "-i", "pipe:0",
                 "-af", filtro, "-f", "f32le", "-ac", "1", "pipe:1"],
                x.astype("<f4").tobytes())
    return np.frombuffer(r.stdout, dtype="<f4").astype(np.float32)


def _normalizza_voce(x: np.ndarray) -> np.ndarray:
    if len(x) == 0:
        return x
    blocchi = x[: len(x) // 1024 * 1024].reshape(-1, 1024) if len(x) >= 1024 else x.reshape(1, -1)
    rms = np.sqrt(np.mean(blocchi ** 2, axis=1))
    attivi = rms[rms > 0.1 * rms.max()] if rms.max() > 0 else rms
    livello = float(np.sqrt(np.mean(attivi ** 2))) if len(attivi) else 0.0
    if livello <= 1e-6:
        return x
    return (x * (VOCE_RMS / livello)).astype(np.float32)


def _media_mobile(x: np.ndarray, n: int) -> np.ndarray:
    if n <= 1:
        return x
    if len(x) <= n:
        return np.full(len(x), x.mean() if len(x) else 0.0)
    c = np.cumsum(np.concatenate([[0.0], x]))
    m = (c[n:] - c[:-n]) / n
    pad = n // 2
    return np.concatenate([np.full(pad, m[0]), m, np.full(len(x) - len(m) - pad, m[-1])])


def guadagno_ducking(voce: np.ndarray, alto: float = LETTO_ALTO, basso: float = LETTO_BASSO) -> np.ndarray:
    """Gain curve for the bed: low while the voice speaks (look-ahead + release via smoothing)."""
    env = _media_mobile(np.abs(voce).astype(np.float64), int(0.03 * SR))
    soglia = 0.05 * (env.max() if env.max() > 0 else 1)
    attivo = (env > soglia).astype(np.float64)
    attivo = _media_mobile(attivo, int(0.6 * SR))  # bridges pauses between words/sentences
    attivo = np.clip(attivo * 3, 0, 1)
    attivo = _media_mobile(attivo, int(0.25 * SR))  # smooth ramps
    return alto - (alto - basso) * attivo


def _rampa(n: int, entrata: int, uscita: int) -> np.ndarray:
    g = np.ones(n)
    entrata, uscita = min(entrata, n), min(uscita, n)
    if entrata:
        g[:entrata] = np.sin(np.linspace(0, np.pi / 2, entrata)) ** 2
    if uscita:
        g[n - uscita:] *= np.cos(np.linspace(0, np.pi / 2, uscita)) ** 2
    return g


def componi_episodio(voci: list[tuple[str, np.ndarray]], edizione: str = "usa", seed: int = 0) -> np.ndarray:
    """voci: [(tipo, voice float32 @ SR)], already resampled. Returns the episode float32 @ SR (pre-loudnorm)."""
    s = lambda sec: int(round(sec * SR))  # noqa: E731
    sigla_a = musica.sigla_apertura(edizione, seed) * G_SIGLA
    sigla_c = musica.sigla_chiusura(edizione, seed) * G_SIGLA
    totale_max = len(sigla_a) + len(sigla_c) + sum(len(v) for _, v in voci) + s(6) * (len(voci) + 2)
    buf = np.zeros(totale_max, dtype=np.float64)
    buf[: len(sigla_a)] += sigla_a
    fine = len(sigla_a) - s(1.2)  # first voice starts over the fading tail of the theme
    for k, (tipo, v) in enumerate(voci):
        v = _normalizza_voce(v)
        if k == 0:
            inizio = fine
        else:
            st = fine + s(PAUSA_PRIMA_STINGER)
            sting = musica.stinger(edizione, seed, tipo) * G_STINGER  # the chapter's own sting
            buf[st: st + len(sting)] += sting
            inizio = st + len(sting) + s(PAUSA_DOPO_STINGER)
        if tipo in CON_LETTO:
            pre = s(2.5) if k == 0 else s(1.2)
            post = s(1.8)
            b0 = max(0, inizio - pre)
            n = (inizio + len(v) + post) - b0
            bed = musica.letto(n / SR + 0.1, edizione, seed)[:n].astype(np.float64)
            voce_alline = np.zeros(n)
            voce_alline[inizio - b0: inizio - b0 + len(v)] = v
            bed *= guadagno_ducking(voce_alline) * _rampa(n, pre, s(1.5))
            buf[b0: b0 + n] += bed
        buf[inizio: inizio + len(v)] += v
        fine = inizio + len(v)
    if voci and voci[-1][0] in CON_LETTO:
        inizio_c = fine + s(0.4)  # closing theme enters while the bed fades out
    else:
        inizio_c = fine + s(0.6)
    buf[inizio_c: inizio_c + len(sigla_c)] += sigla_c
    return buf[: inizio_c + len(sigla_c)].astype(np.float32)


def _misura_loudnorm(pcm: bytes, filtro: str) -> dict:
    r = _ffmpeg(["-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "pipe:0",
                 "-af", f"{filtro}:print_format=json", "-f", "null", "-"], pcm)
    testo = r.stderr.decode("utf-8", "replace")
    m = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", testo, re.S)
    return json.loads(m[-1])


def in_mp3(audio: np.ndarray, lufs: float = LUFS) -> bytes:
    """Two-pass loudnorm to `lufs` (TP -1.5) and MP3 mono 44.1 kHz."""
    pcm = audio.astype("<f4").tobytes()
    base = f"loudnorm=I={lufs}:TP=-1.5:LRA=11"
    try:
        mis = _misura_loudnorm(pcm, base)
        filtro = (f"{base}:measured_I={mis['input_i']}:measured_TP={mis['input_tp']}:"
                  f"measured_LRA={mis['input_lra']}:measured_thresh={mis['input_thresh']}:"
                  f"offset={mis['target_offset']}:linear=true")
    except (ValueError, KeyError, IndexError, subprocess.CalledProcessError):
        filtro = base
    r = _ffmpeg(["-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "pipe:0", "-af", filtro,
                 "-ar", str(SR), "-ac", "1", "-c:a", "libmp3lame", "-b:a", BITRATE, "-f", "mp3", "pipe:1"], pcm)
    return r.stdout


def durata_mp3(mp3: bytes) -> float:
    with tempfile.NamedTemporaryFile(suffix=".mp3") as f:
        f.write(mp3)
        f.flush()
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", f.name],
                           capture_output=True, check=True, text=True)
    return float(r.stdout.strip())


def wav_bytes(x: np.ndarray, sr: int) -> bytes:
    """16-bit PCM WAV (stdlib)."""
    import io
    import wave

    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm)
    return bio.getvalue()


def episodio_pcm(segmenti: list[tuple[str, np.ndarray]], sr_voce: int, edizione: str = "usa",
                 seed: int = 0) -> tuple[np.ndarray, dict[str, float]]:
    """segmenti: [(tipo, voice @ sr_voce)]. Returns (the mixed episode @ SR before the loudness, voice seconds per
    tipo)."""
    voci = [(tipo, ricampiona(v, sr_voce, calore=True)) for tipo, v in segmenti if len(v)]
    secondi: dict[str, float] = {}
    for tipo, v in voci:
        secondi[tipo] = round(secondi.get(tipo, 0.0) + len(v) / SR, 2)
    return componi_episodio(voci, edizione, seed), secondi


def episodio(segmenti: list[tuple[str, np.ndarray]], sr_voce: int, edizione: str = "usa",
             seed: int = 0) -> tuple[bytes, float, dict[str, float]]:
    """segmenti: [(tipo, voice @ sr_voce)]. Returns (mp3, duration seconds, voice seconds per tipo)."""
    pcm, secondi = episodio_pcm(segmenti, sr_voce, edizione, seed)
    mp3 = in_mp3(pcm)
    return mp3, durata_mp3(mp3), secondi


def sotto_picco(x: np.ndarray, picco: float = 0.98) -> np.ndarray:
    """Scaled down when a peak would clip in a 16-bit WAV (the loudness is set later by `codifica`)."""
    m = float(np.max(np.abs(x))) if len(x) else 0.0
    return (x * (picco / m)).astype(np.float32) if m > picco else x.astype(np.float32)


def da_wav(dati: bytes) -> tuple[np.ndarray, int]:
    """A 16-bit PCM WAV (mono, or stereo averaged) -> (float32 samples, rate). ValueError when it is not one."""
    import io
    import wave

    try:
        with wave.open(io.BytesIO(dati), "rb") as w:
            if w.getsampwidth() != 2:
                raise ValueError(f"WAV a {8 * w.getsampwidth()} bit, servono 16")
            canali, sr = w.getnchannels(), w.getframerate()
            pcm = w.readframes(w.getnframes())
    except (wave.Error, EOFError) as e:
        raise ValueError(f"WAV non valido ({e})") from None
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    if canali > 1:
        x = x[: len(x) // canali * canali].reshape(-1, canali).mean(axis=1)
    return x.astype(np.float32), sr


def codifica(wav: bytes) -> tuple[bytes, float]:
    """An episode already mixed (the voice B's WAV through SMMesh) -> (MP3 at LUFS, duration seconds)."""
    x, sr = da_wav(wav)
    if len(x) == 0:
        raise ValueError("WAV vuoto")
    if sr != SR:
        x = ricampiona(x, sr)
    mp3 = in_mp3(x)
    return mp3, durata_mp3(mp3)
