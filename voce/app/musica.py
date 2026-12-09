"""Code-generated jingles (no samples, no downloaded music): opening/closing theme, stinger, music bed.

Everything is deterministic for a given (edition, seed). Mono float32 at SR, peak <= PICCO.
"""

import numpy as np

SR = 44100
PICCO = 0.89  # ~ -1 dBFS

# Edition -> (tonic MIDI note, progression as scale-degree roots, lead melody in scale steps per chord)
# Major scale steps: 0=I 1=II 2=III 3=IV 4=V 5=VI 6=VII
_EDIZIONI = {
    # C major, I-V-vi-IV
    "usa": {"tonica": 60, "prog": [0, 4, 5, 3], "melodia": [[4, 2, 4, 7], [6, 4, 8, 6], [5, 7, 9, 7], [5, 3, 5, 4]]},
    # D major, I-vi-IV-V (related, a little more "European")
    "ita": {"tonica": 62, "prog": [0, 5, 3, 4], "melodia": [[2, 4, 7, 4], [5, 7, 9, 7], [3, 5, 8, 7], [4, 6, 8, 6]]},
}
_SCALA = [0, 2, 4, 5, 7, 9, 11]


def _cfg(edizione: str) -> dict:
    return _EDIZIONI.get(edizione, _EDIZIONI["usa"])


def _grado(tonica: int, grado: int) -> int:
    ott, g = divmod(grado, 7)
    return tonica + 12 * ott + _SCALA[g]


def _accordo(tonica: int, radice: int) -> list[int]:
    """Triad (diatonic) on a scale degree, MIDI notes."""
    return [_grado(tonica, radice + k) for k in (0, 2, 4)]


def _hz(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def _t(n: int) -> np.ndarray:
    return np.arange(n, dtype=np.float64) / SR


def _inviluppo(n: int, attacco: float, rilascio: float) -> np.ndarray:
    env = np.ones(n)
    a = min(int(attacco * SR), n)
    r = min(int(rilascio * SR), n - a)
    if a:
        env[:a] = np.sin(np.linspace(0, np.pi / 2, a)) ** 2
    if r:
        env[n - r:] *= np.cos(np.linspace(0, np.pi / 2, r)) ** 2
    return env


def _pad_nota(freq: float, durata: float, rng: np.random.Generator, luminosita: float = 3.0) -> np.ndarray:
    """Warm pad: three detuned band-limited saws with soft harmonic roll-off (a 'lowpass' by construction)."""
    n = int(durata * SR)
    t = _t(n)
    out = np.zeros(n)
    for detune in (-0.07, 0.0, 0.07):  # semitones
        f = freq * 2 ** (detune / 12)
        fase = rng.uniform(0, 2 * np.pi)
        for k in range(1, 9):
            if f * k > 9000:
                break
            out += np.sin(2 * np.pi * f * k * t + fase * k) * (1 / k) * np.exp(-(k - 1) / luminosita)
    # slow tremolo for movement
    out *= 1 + 0.08 * np.sin(2 * np.pi * 0.35 * t + rng.uniform(0, 2 * np.pi))
    return out / 3


def _campana(freq: float, durata: float, decadimento: float = 0.9) -> np.ndarray:
    """Soft FM bell / pluck."""
    n = int(durata * SR)
    t = _t(n)
    indice = 1.6 * np.exp(-t / 0.25)
    voce = np.sin(2 * np.pi * freq * t + indice * np.sin(2 * np.pi * freq * 3.5 * t))
    voce += 0.25 * np.sin(2 * np.pi * freq * 2 * t) * np.exp(-t / 0.3)
    env = np.exp(-t / decadimento) * (1 - np.exp(-t / 0.004))
    return voce * env


def _cassa(durata: float = 0.35) -> np.ndarray:
    n = int(durata * SR)
    t = _t(n)
    f = 45 + 70 * np.exp(-t / 0.04)
    fase = 2 * np.pi * np.cumsum(f) / SR
    return np.sin(fase) * np.exp(-t / 0.12)


def _shaker(rng: np.random.Generator, durata: float = 0.09) -> np.ndarray:
    n = int(durata * SR)
    t = _t(n)
    rumore = rng.standard_normal(n)
    spettro = np.fft.rfft(rumore)
    freqs = np.fft.rfftfreq(n, 1 / SR)
    spettro *= (freqs > 5000) * (freqs < 14000)
    rumore = np.fft.irfft(spettro, n)
    return rumore / (np.abs(rumore).max() + 1e-9) * np.exp(-t / 0.025) * (1 - np.exp(-t / 0.003))


def _riverbero(x: np.ndarray, rng: np.random.Generator, coda: float = 1.6, mix: float = 0.22) -> np.ndarray:
    """Convolution with a synthetic, exponentially decaying noise tail (seeded)."""
    n_ir = int(coda * SR)
    t = _t(n_ir)
    ir = rng.standard_normal(n_ir) * np.exp(-t / (coda / 6.9))
    # darker tail: smooth the impulse response a little
    ir = np.convolve(ir, np.ones(8) / 8, mode="same")
    ir /= np.sqrt(np.sum(ir ** 2)) + 1e-9
    n = len(x) + n_ir
    nfft = 1 << (n - 1).bit_length()
    bagnato = np.fft.irfft(np.fft.rfft(x, nfft) * np.fft.rfft(ir, nfft), nfft)[: len(x)]
    return (1 - mix) * x + mix * bagnato


def _aggiungi(buf: np.ndarray, clip: np.ndarray, inizio: int, guadagno: float = 1.0) -> None:
    if inizio >= len(buf):
        return
    fine = min(len(buf), inizio + len(clip))
    buf[inizio:fine] += guadagno * clip[: fine - inizio]


def _normalizza(x: np.ndarray, picco: float = PICCO) -> np.ndarray:
    m = np.abs(x).max()
    if m > 0:
        x = x * (picco / m)
    return x.astype(np.float32)


def _sfumatura_finale(x: np.ndarray, secondi: float) -> np.ndarray:
    n = min(len(x), int(secondi * SR))
    if n:
        x[-n:] *= np.cos(np.linspace(0, np.pi / 2, n)) ** 2
    return x


def _tema(edizione: str, seed: int, chiusura: bool) -> np.ndarray:
    cfg = _cfg(edizione)
    rng = np.random.default_rng([seed, 1 if chiusura else 0, 7])
    tonica = cfg["tonica"]
    prog = list(cfg["prog"])
    melodia = [list(m) for m in cfg["melodia"]]
    if chiusura:
        # variation that resolves on the tonic: last chord -> I, melody lands on the tonic
        prog = [prog[0], prog[3], prog[1], 0]
        melodia = [melodia[0], melodia[3], melodia[1], [4, 2, 1, 7]]
    accordo_s = 1.55
    coda = 2.4
    totale = accordo_s * len(prog) + coda
    n = int(totale * SR)
    pad = np.zeros(n)
    lead = np.zeros(n)
    ritmo = np.zeros(n)
    for i, radice in enumerate(prog):
        inizio = int(i * accordo_s * SR)
        ultimo = i == len(prog) - 1
        dur = accordo_s + (coda if ultimo else 0.5)
        note = _accordo(tonica - 12, radice)
        for nota in note:
            _aggiungi(pad, _pad_nota(_hz(nota), dur, rng) * _inviluppo(int(dur * SR), 0.25, 0.9 if not ultimo else coda), inizio)
        basso = _grado(tonica - 24, radice)
        _aggiungi(pad, 1.4 * _pad_nota(_hz(basso), dur, rng, luminosita=1.5) * _inviluppo(int(dur * SR), 0.05, 0.6), inizio)
        # lead: 4 eighth-ish notes per chord, slight humanisation
        passo = accordo_s / 4
        for j, g in enumerate(melodia[i]):
            ritardo = rng.uniform(-0.008, 0.008)
            t0 = int((i * accordo_s + j * passo + max(ritardo, 0)) * SR)
            vel = 0.8 + 0.2 * rng.random()
            dec = 0.9 if not (ultimo and j == 3) else 2.0
            _aggiungi(lead, vel * _campana(_hz(_grado(tonica + 12, g)), dec * 2.2, dec), t0)
        # light kick on the beat, shaker on off-beats
        for b in range(4):
            if not (ultimo and b > 0):
                _aggiungi(ritmo, _cassa() * (0.9 if b % 2 == 0 else 0.55), int((i * accordo_s + b * passo) * SR))
            if not ultimo:
                _aggiungi(ritmo, _shaker(rng) * 0.25, int((i * accordo_s + (b + 0.5) * passo) * SR))
    # final shimmering tonic bell on the closing theme
    if chiusura:
        _aggiungi(lead, 0.7 * _campana(_hz(tonica + 24), 2.5, 1.2), int((len(prog) - 1) * accordo_s * SR + 0.78 * SR))
    mix = 0.55 * pad / (np.abs(pad).max() + 1e-9) + 0.45 * lead / (np.abs(lead).max() + 1e-9)
    mix = _riverbero(mix, rng) + 0.35 * ritmo / (np.abs(ritmo).max() + 1e-9)
    mix *= _inviluppo(n, 0.02, 0.0)
    return _normalizza(_sfumatura_finale(mix, 1.6))


def sigla_apertura(edizione: str = "usa", seed: int = 0) -> np.ndarray:
    """~8.6 s opening theme (I-V-vi-IV or I-vi-IV-V) with pad, bell lead, light kick/shaker, fading tail."""
    return _tema(edizione, seed, chiusura=False)


def sigla_chiusura(edizione: str = "usa", seed: int = 0) -> np.ndarray:
    """~8.6 s closing theme: variation of the opening that resolves on the tonic."""
    return _tema(edizione, seed, chiusura=True)


# Chapter stingers: one family (the theme's bell over a pad swell), a different motif and chord per chapter
# (scale degrees, chord root): the ear learns «new chapter» and which one.
_STINGER = {
    "conti": ([0, 2, 4, 7], 0),  # I, rising
    "segnali": ([3, 5, 7, 10], 3),  # IV, rising
    "notizie": ([4, 6, 8, 11], 4),  # V, rising: tension before the news
    "chiusura": ([9, 7, 4, 7], 5),  # vi, turning back towards home
}


def _fruscio(n: int, rng: np.random.Generator) -> np.ndarray:
    """A very soft swoosh: band-limited noise swelling into the first bell."""
    rumore = rng.standard_normal(n)
    k = 64
    liscio = np.convolve(rumore, np.ones(k) / k, mode="same")  # crude low-pass
    alto = rumore - liscio  # crude high-pass of what is left
    x = np.convolve(alto, np.ones(8) / 8, mode="same")
    env = np.zeros(n)
    sale = int(0.45 * n)
    env[:sale] = np.linspace(0, 1, sale) ** 2
    env[sale:] = np.exp(-np.linspace(0, 6, n - sale))
    return x * env


def stinger(edizione: str = "usa", seed: int = 0, capitolo: str = "conti") -> np.ndarray:
    """~1.5 s chapter sting: a soft swoosh, then a bell motif over a short pad swell; motif and chord depend on
    the chapter (`_STINGER`, unknown chapters as «conti»)."""
    cfg = _cfg(edizione)
    capitolo = capitolo if capitolo in _STINGER else "conti"
    gradi, radice = _STINGER[capitolo]
    rng = np.random.default_rng([seed, 2, 7, sorted(_STINGER).index(capitolo)])
    tonica = cfg["tonica"]
    n = int(1.5 * SR)
    out = np.zeros(n)
    attacco = int(0.12 * SR)
    for k, g in enumerate(gradi):
        _aggiungi(out, (0.7 + 0.1 * k) * _campana(_hz(_grado(tonica + 12, g)), 1.2, 0.45), attacco + int(k * 0.09 * SR))
    swell = np.zeros(n)
    for nota in _accordo(tonica - 12, radice):
        swell += _pad_nota(_hz(nota), 1.5, rng)
    swell *= _inviluppo(n, 0.35, 0.9)
    fr = _fruscio(int(0.5 * SR), rng)
    soffio = np.zeros(n)
    soffio[: len(fr)] = fr
    mix = (0.6 * out / np.abs(out).max() + 0.4 * swell / np.abs(swell).max()
           + 0.06 * soffio / max(np.abs(soffio).max(), 1e-9))
    mix = _riverbero(mix, rng, coda=1.0, mix=0.2)
    return _normalizza(_sfumatura_finale(mix, 0.5), PICCO * 0.85)


def letto(durata: float, edizione: str = "usa", seed: int = 0) -> np.ndarray:
    """Soft pad bed of the given length (seconds): a seamless 12 s loop of the progression, tiled."""
    cfg = _cfg(edizione)
    rng = np.random.default_rng([seed, 3, 7])
    tonica = cfg["tonica"]
    accordo_s = 3.0
    n_loop = int(accordo_s * len(cfg["prog"]) * SR)
    loop = np.zeros(n_loop + int(2 * SR))
    for i, radice in enumerate(cfg["prog"]):
        dur = accordo_s + 1.5
        nd = int(dur * SR)
        for nota in _accordo(tonica - 12, radice):
            _aggiungi(loop, _pad_nota(_hz(nota), dur, rng, luminosita=2.0) * _inviluppo(nd, 0.8, 1.4), int(i * accordo_s * SR))
        _aggiungi(loop, 1.2 * _pad_nota(_hz(_grado(tonica - 24, radice)), dur, rng, 1.2) * _inviluppo(nd, 0.6, 1.4),
                  int(i * accordo_s * SR))
    # wrap the overflow back to the start -> seamless loop
    coda = loop[n_loop:]
    loop = loop[:n_loop].copy()
    loop[: len(coda)] += coda
    loop = _riverbero(np.tile(loop, 2), rng, coda=1.2, mix=0.25)[n_loop:]  # circular reverb
    n = int(durata * SR)
    reps = n // n_loop + 1
    out = np.tile(loop, reps)[:n]
    return _normalizza(out, PICCO * 0.7)
