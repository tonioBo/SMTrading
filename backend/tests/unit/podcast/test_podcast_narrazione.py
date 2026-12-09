"""The local model's narration: accepted only as Italian prose of the right length without numbers; otherwise the
template stays."""

from datetime import date
from decimal import Decimal

import pytest

from smtrading.podcast import copione as cp
from smtrading.podcast import narrazione as nr
from smtrading.podcast.edizioni import USA

GOOD_NEWS = ("Giornata pesante per Uber, che un analista ha bocciato con un giudizio di vendita. Meta perde una "
             "battaglia in tribunale in Europa sulla pubblicità mirata, una notizia che pesa sul titolo. Sanofi "
             "invece taglia una parte importante dei suoi progetti di ricerca.")


def test_accepts_italian_prose():
    assert nr.valida("notizie", GOOD_NEWS) == GOOD_NEWS


def test_strips_thinking_and_quotes():
    assert nr.valida("notizie", f"<think>ragiono…</think>\n«{GOOD_NEWS}»") == GOOD_NEWS


@pytest.mark.parametrize("extra", [
    " Il titolo perde il 3%.", " Il titolo perde tre per cento.", " Un affare da due miliardi.",
    " Prezzo a cento dollari.",
])
def test_sentences_with_numbers_are_dropped(extra):
    assert nr.valida("notizie", GOOD_NEWS + extra) == GOOD_NEWS


def test_list_markers_and_bold_removed():
    lines = "\n".join(f"- **{s}**" for s in GOOD_NEWS.split(". "))
    out = nr.valida("notizie", lines)
    assert out is not None and "-" not in out[:2] and "**" not in out and "Uber" in out


@pytest.mark.parametrize("bad", [
    "Il titolo perde il 3%. Un affare da due miliardi.",
    "Too short.",
    ("Uber was downgraded to sell by Arete Research and the shares fell sharply in the session today as markets "
     "weighed the outlook for ride hailing companies across the world after a long rally in the sector."),
    "x" * 2000,
])
def test_rejects(bad):  # nothing left, English, too long
    assert nr.valida("notizie", bad) is None


def test_in_breve_gets_its_lead_and_full_stop():
    out = nr.valida("in_breve", "oggi una giornata tranquilla per i nostri conti, con il mercato in rialzo e una "
                                "notizia da seguire su Uber")
    assert out is not None and out.startswith("In breve: oggi una giornata") and out.endswith(".")


def test_prompts_carry_no_numbers():
    f = cp.Fatti(edizione=USA, giorno=date(2026, 12, 9),
                 indici=[cp.Indice("il Nasdaq cento", "QQQ", Decimal("-1.6"))],
                 conti=[cp.Conto("Reale Alpaca", Decimal("12.4"), Decimal("0.3"))],
                 notizie=[cp.Notizia("Meta loses EU case", "META", "Meta", "legale_regolatorio", "negativa", True,
                                     False)])
    p = nr._prompt_in_breve(f)
    assert "in ribasso" in p and "guadagno" in p and "12" not in p and "1,6" not in p
    assert "Meta loses EU case" in nr._prompt_notizie(f)


async def test_narra_without_connector_returns_empty(monkeypatch):
    from smtrading.common.errors import ErrorCode, SMTError

    async def off(_s, _name):
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "spenta")

    class _Ctx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(nr.gateway, "prepare_source", off)
    f = cp.Fatti(edizione=USA, giorno=date(2026, 12, 9))
    assert await nr.narra(lambda: _Ctx(), None, f) == {}
