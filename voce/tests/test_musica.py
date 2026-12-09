import numpy as np
import pytest

from app import musica


@pytest.mark.parametrize("ed", ["usa", "ita"])
def test_deterministica_e_senza_clip(ed):
    for f in (musica.sigla_apertura, musica.sigla_chiusura, musica.stinger):
        a, b = f(ed, 7), f(ed, 7)
        assert np.array_equal(a, b)
        assert a.dtype == np.float32
        assert np.abs(a).max() <= musica.PICCO + 1e-6
        assert np.abs(a).max() > 0.3
        assert not np.isnan(a).any()


def test_durate():
    assert 6.5 <= len(musica.sigla_apertura("usa", 0)) / musica.SR <= 9.5
    assert 6.0 <= len(musica.sigla_chiusura("usa", 0)) / musica.SR <= 9.5
    assert len(musica.stinger("usa", 0)) / musica.SR == pytest.approx(1.5, abs=0.01)
    assert len(musica.letto(30.0, "ita", 1)) == int(30.0 * musica.SR)


def test_seed_ed_edizione_cambiano():
    assert not np.array_equal(musica.sigla_apertura("usa", 1), musica.sigla_apertura("usa", 2))
    a, b = musica.sigla_apertura("usa", 1), musica.sigla_apertura("ita", 1)
    assert len(a) != len(b) or not np.array_equal(a, b)


def test_sigla_sfuma():
    a = musica.sigla_apertura("usa", 0)
    assert np.abs(a[-100:]).max() < 0.01


@pytest.mark.parametrize("ed", ["usa", "ita"])
def test_stinger_per_capitolo_diversi_e_deterministici(ed):
    caps = ["conti", "segnali", "notizie", "chiusura"]
    st = {c: musica.stinger(ed, 3, c) for c in caps}
    for c in caps:
        assert np.array_equal(st[c], musica.stinger(ed, 3, c))
        assert len(st[c]) / musica.SR == pytest.approx(1.5, abs=0.01)
        assert np.abs(st[c]).max() <= musica.PICCO
    for i, a in enumerate(caps):
        for b in caps[i + 1:]:
            assert not np.array_equal(st[a], st[b])
    assert np.array_equal(musica.stinger(ed, 3, "altro"), musica.stinger(ed, 3, "conti"))
