"""Blocco A: cambi (BCE del giorno, medie mensili) e tipo, Paese, ISIN dei titoli. Dati inventati."""

from datetime import date
from decimal import Decimal as D

import httpx
import pytest

from smtrading.commercialista import cambi, titoli
from smtrading.commercialista.cambi import Cambi, CambioMancante

BCE = {date(2026, 3, 5): D("1.10"), date(2026, 3, 6): D("1.20"), date(2026, 3, 10): D("1.30")}


def test_the_day_or_the_nearest_day_before():
    c = Cambi(BCE)
    assert c.giorno(date(2026, 3, 6)) == D("1.20")
    assert c.giorno(date(2026, 3, 8)) == D("1.20")  # domenica: venerdì, mai il giorno dopo
    with pytest.raises(CambioMancante):
        c.giorno(date(2026, 3, 4))
    with pytest.raises(CambioMancante):  # un cambio vecchio non si usa in silenzio
        c.giorno(date(2026, 4, 1))


def test_the_monthly_average_is_official_or_says_it_is_provisional():
    c = Cambi(BCE, ufficiali={(2026, 2): (D("1.0500"), "provvedimento inventato")})
    m = c.media(2026, 2, date(2026, 12, 31))
    assert (m.valore, m.provvisoria, m.fonte) == (D("1.0500"), False, "provvedimento inventato")
    m = c.media(2026, 3, date(2026, 3, 6))  # solo i giorni fino alla data dei dati
    assert (m.valore, m.provvisoria) == (D("1.1500"), True)
    assert m.fonte == "media BCE 1–6 marzo"
    assert c.media(2026, 3, date(2026, 12, 31)).fonte == "media BCE di marzo"
    with pytest.raises(CambioMancante):
        c.media(2026, 5, date(2026, 12, 31))


async def test_the_ecb_answer_is_read_and_a_failure_is_not_fatal():
    csv = "KEY,TIME_PERIOD,OBS_VALUE\nEXR.D.USD.EUR.SP00.A,2026-03-05,1.1\nEXR.D.USD.EUR.SP00.A,2026-03-06,\n"
    viste = []

    def risponde(r):
        viste.append(str(r.url))
        return httpx.Response(200, text=csv)

    async with httpx.AsyncClient(transport=httpx.MockTransport(risponde)) as http:
        assert await cambi.leggi_bce(http, date(2026, 3, 1)) == {date(2026, 3, 5): D("1.1")}
    assert "startPeriod=2026-03-01" in viste[0]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))) as http:
        assert await cambi.leggi_bce(http, date(2026, 3, 1)) == {}


@pytest.mark.parametrize("nome, classe, settore, atteso", [
    ("Azienda Prova Inc.", "us_equity", "Industria", titoli.AZIONE),
    ("Fondo Prova UCITS ETF 1C", "eu_equity", "ETF", titoli.ETF_UCITS),
    ("Fondo Prova Trust", "us_equity", "ETF", titoli.ETF_USA),
    ("Fondo Prova ETF", "eu_equity", "ETF", titoli.DA_CHIARIRE),  # europeo, UCITS non detto
    ("Cosa Ignota", "us_equity", None, titoli.DA_CHIARIRE),
    ("Contratto", "us_option", "ETF", titoli.DA_CHIARIRE),
])
def test_the_kind_is_never_guessed(nome, classe, settore, atteso):
    assert titoli.classifica("PROVA", nome, classe, settore).tipo == atteso


def _isin_ok(isin: str) -> bool:
    cifre = "".join(str(int(x, 36)) for x in isin)
    return sum(sum(divmod(int(x) * (1 + i % 2), 10)) for i, x in enumerate(reversed(cifre))) % 10 == 0


def test_isin_and_country():
    assert titoli.ISIN and all(_isin_ok(x) for x in titoli.ISIN.values())
    simbolo = next(iter(titoli.ISIN))
    t = titoli.classifica(simbolo, "Fondo UCITS ETF", "eu_equity", "ETF")
    assert t.isin and (t.stato, t.stato_nome) == ("040", "Irlanda")
    t = titoli.classifica("PROVA", "Azienda Prova Inc.", "us_equity", "Industria")
    assert (t.isin, t.stato) == (None, None)  # il mercato non dice il Paese della società
