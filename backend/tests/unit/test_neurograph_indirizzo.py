"""«Indirizzo di Sestante» (neurograph.indirizzo): validation of every field, the URLs preview, the env fallback and the
precedence of the stored value, the ≤ 60 s cache."""

from types import SimpleNamespace

import pytest

from smtrading.common.config import get_settings
from smtrading.common.errors import SMTError
from smtrading.neurograph import indirizzo

D = indirizzo.DEFAULTS


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("SMT_DATABASE_URL", "postgresql+asyncpg://x/y")
    monkeypatch.setenv("SMT_REDIS_URL", "redis://x")
    monkeypatch.setenv("SMT_MASTER_KEY", "k")
    monkeypatch.setenv("SMT_ADMIN_EMAIL", "a@example.com")
    monkeypatch.setenv("SMT_ADMIN_PASSWORD", "p")
    monkeypatch.delenv("SMT_NEUROGRAPH_URL", raising=False)
    monkeypatch.delenv("SMT_NEUROGRAPH_EXPORT_URL", raising=False)
    get_settings.cache_clear()
    indirizzo.reset_cache()
    yield
    indirizzo.reset_cache()


def _bad(**kw) -> str:
    with pytest.raises(SMTError) as e:
        indirizzo.pulisci({**D, **kw})
    return e.value.message


def test_defaults_are_todays_values():
    assert indirizzo.urls(D) == {
        "serie": "http://192.168.4.4:18088/api/serie",
        "dati": "http://192.168.4.4:18088/api/dati/smtrading",
        "posta": "http://192.168.4.4:18088/api/smtrading/posta.md",
        "guida": "http://192.168.4.4:18088/api/smtrading/guida.md",
    }
    assert indirizzo.pulisci(dict(D)) == D


def test_preview_follows_every_field():
    v = indirizzo.pulisci({**D, "schema": "HTTPS", "host": " Sestante.Lan ", "porta": "8443",
                           "percorso_serie": "/v2/serie", "percorso_dati": "/in", "percorso_posta": "/p.md",
                           "percorso_guida": "/g.md"})
    assert indirizzo.urls(v) == {"serie": "https://sestante.lan:8443/v2/serie", "dati": "https://sestante.lan:8443/in",
                                 "posta": "https://sestante.lan:8443/p.md", "guida": "https://sestante.lan:8443/g.md"}
    v6 = indirizzo.pulisci({**D, "host": "[fd00::4]"})
    assert indirizzo.urls(v6)["serie"] == "http://[fd00::4]:18088/api/serie"


@pytest.mark.parametrize("kw", [
    {"schema": "ftp"}, {"schema": ""}, {"host": ""}, {"host": "user:pw@192.168.4.4"}, {"host": "a b"},
    {"host": "-bad.lan"}, {"host": "999.1.1.1"}, {"host": "x" * 254}, {"porta": 0}, {"porta": 65536},
    {"porta": "abc"}, {"porta": True}, {"percorso_serie": "api/serie"}, {"percorso_dati": "//evil.example/x"},
    {"percorso_posta": "/a/../b"}, {"percorso_guida": "/g.md?x=1"}, {"percorso_guida": "/g#x"},
    {"percorso_serie": "/@evil"}, {"timeout_strumenti_s": 0}, {"timeout_strumenti_s": 121},
    {"timeout_posta_s": 61}, {"strumenti_on": "yes"}, {"invio_on": 1}, {"posta_on": None},
])
def test_each_field_is_validated(kw):
    assert _bad(**kw)


def test_unknown_and_missing_fields():
    assert "sconosciuti" in _bad(chiave="x")
    with pytest.raises(SMTError, match="mancanti"):
        indirizzo.pulisci({k: v for k, v in D.items() if k != "porta"})


def test_switches_turn_each_use_off():
    ng = indirizzo.da_valori({**D, "strumenti_on": False, "invio_on": False, "posta_on": False})
    assert ng.serie is None and ng.dati is None and ng.posta is None and ng.guida is None
    on = indirizzo.da_valori({**D, "timeout_strumenti_s": 7, "timeout_posta_s": 3})
    assert on.serie and on.dati and on.timeout_strumenti == 7.0 and on.timeout_posta == 3.0


def test_env_values_when_nothing_is_stored(monkeypatch):
    monkeypatch.setenv("SMT_NEUROGRAPH_URL", "http://10.0.0.9:9000/x/serie")
    monkeypatch.setenv("SMT_NEUROGRAPH_EXPORT_URL", "https://10.0.0.9:9443/dati")
    get_settings.cache_clear()
    ng = indirizzo._from_env()
    assert ng.origine == "server" and ng.serie == "http://10.0.0.9:9000/x/serie" and ng.dati == "https://10.0.0.9:9443/dati"
    assert ng.posta == "https://10.0.0.9:9443/api/smtrading/posta.md"
    assert ng.valori["host"] == "10.0.0.9" and ng.valori["porta"] == 9443 and ng.valori["percorso_serie"] == "/x/serie"
    # no SMT_NEUROGRAPH_URL: the tools stay off, as before
    assert indirizzo._from_env(SimpleNamespace(neurograph_export_url="http://h:1/d")).serie is None


class FakeSession:
    """An AsyncSession stand-in: `scalar` answers the stored value."""

    def __init__(self, value):
        self.value, self.reads = value, 0

    async def scalar(self, _stmt):
        self.reads += 1
        return self.value


@pytest.fixture
def as_session(monkeypatch):
    monkeypatch.setattr(indirizzo, "AsyncSession", FakeSession)


async def test_stored_value_wins_and_is_cached(as_session, monkeypatch):
    monkeypatch.setenv("SMT_NEUROGRAPH_URL", "http://10.0.0.9:9000/api/serie")
    get_settings.cache_clear()
    s = FakeSession({**D, "host": "10.1.1.1", "porta": 1234})
    ng = await indirizzo.risolvi(s)
    assert ng.origine == "portale" and ng.serie == "http://10.1.1.1:1234/api/serie"
    s.value = {**D, "host": "10.2.2.2"}
    assert (await indirizzo.risolvi(s)).serie == "http://10.1.1.1:1234/api/serie" and s.reads == 1  # cached
    monkeypatch.setattr(indirizzo.time, "monotonic", lambda: 10**9)  # past CACHE_S
    assert (await indirizzo.risolvi(s)).serie == "http://10.2.2.2:18088/api/serie" and s.reads == 2


async def test_nothing_stored_or_invalid_falls_back_to_env(as_session):
    assert (await indirizzo.risolvi(FakeSession(None))).origine == "server"
    indirizzo.reset_cache()
    assert (await indirizzo.risolvi(FakeSession({**D, "porta": 0}))).origine == "server"


async def test_unreadable_database_falls_back_to_env(as_session):
    class Broken(FakeSession):
        async def scalar(self, _stmt):
            raise RuntimeError("db down")

    ng = await indirizzo.risolvi(Broken(None))
    assert ng.origine == "server" and ng.dati == "http://192.168.4.4:18088/api/dati/smtrading"
    assert indirizzo._cache is None  # a failure is not cached
