import numpy as np

from app import mix, musica

from .conftest import FintaTTS, richiede_ffmpeg


def test_ducking_abbassa_sotto_la_voce():
    sr = musica.SR
    voce = np.zeros(6 * sr)
    voce[2 * sr: 4 * sr] = 0.3 * np.sin(np.arange(2 * sr) * 0.05)
    g = mix.guadagno_ducking(voce)
    assert g[3 * sr] < 0.12 and g[int(0.5 * sr)] > 0.4 and g[int(5.7 * sr)] > 0.4


def test_componi_senza_clip_e_ordine():
    t = FintaTTS()
    voci = [(tipo, np.repeat(t.sintetizza("x" * 300), 2)[: int(3 * musica.SR)])
            for tipo in ("apertura", "conti", "chiusura")]
    a = mix.componi_episodio(voci, "usa", 0)
    attesa = 3 * 3 + len(musica.sigla_apertura()) / musica.SR + len(musica.sigla_chiusura()) / musica.SR
    assert abs(len(a) / musica.SR - attesa) < 6
    assert np.isfinite(a).all() and np.abs(a).max() < 1.5


@richiede_ffmpeg
def test_episodio_mp3_valido():
    t = FintaTTS()
    seg = [("apertura", t.sintetizza("a" * 400)), ("conti", t.sintetizza("b" * 300)),
           ("notizie", t.sintetizza("c" * 300)), ("chiusura", t.sintetizza("d" * 200))]
    mp3, durata, secondi = mix.episodio(seg, t.sr, "ita", 3)
    assert mp3[:3] == b"ID3" or (mp3[0] == 0xFF and (mp3[1] & 0xE0) == 0xE0)
    voce = 4 + 3 + 3 + 2
    assert voce + 15 < durata < voce + 30
    assert secondi == {"apertura": 4.0, "conti": 3.0, "notizie": 3.0, "chiusura": 2.0}


@richiede_ffmpeg
def test_ricampiona():
    x = np.sin(np.arange(24000) * 0.1).astype(np.float32)
    y = mix.ricampiona(x, 24000, 44100)
    assert abs(len(y) - 44100) < 50


def test_mp3_a_160k():
    """17/12 «metallico»: MP3 at 96 kbit/s made 6x the spectral holes of the WAV at 4-11 kHz; at 160k as the WAV."""
    assert mix.BITRATE == "160k"
