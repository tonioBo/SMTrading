"""Blocco E: la pagina «Commercialista» vista dall'API. Solo amministratori, tutti i fascicoli a ogni amministratore,
ogni scaricamento nel registro attività senza importi né nomi. Dati inventati."""

# ruff: noqa: F811  (the `env` fixture of test_admin_users, imported then requested)

import io
import logging
from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from commercialista_db import conto_alpaca
from sqlalchemy import func, select
from test_admin_users import env  # noqa: F401

from smtrading.admin import routes_commercialista as rotte
from smtrading.commercialista import cambi
from smtrading.engine.models import Fill, Order
from smtrading.ledger.models import Journal
from smtrading.useractivity import catalog
from smtrading.useractivity.models import UserActivity

BASE = "/api/commercialista"


@pytest.fixture
async def conto(env, monkeypatch):
    async def bce(http, dal):
        return {date(2026, 1, 1) + timedelta(days=n): D("1.25") for n in range(100)}

    monkeypatch.setattr(cambi, "leggi_bce", bce)
    monkeypatch.setattr(rotte, "_oggi", lambda: date(2026, 4, 1))
    async with env.sm() as s:
        p, _ = await conto_alpaca(s)
        await s.commit()
        return p.id


async def test_every_admin_sees_every_dossier(env, conto):
    for _ in range(2):  # due amministratori diversi: la stessa cosa
        c = await env.client((await env.add_user("admin"))[0])
        r = (await c.get(BASE)).json()
        assert [(x["id"], x["broker"], x["intestatario"], x["anni"]) for x in r["conti"]] == [(str(conto), "Alpaca", "Prova", [2026])]
        assert "non consulenza" in r["promemoria"]
        f = await c.get(f"{BASE}/{conto}/2026")
        assert f.status_code == 200 and f.headers["cache-control"] == "no-store"
        f = f.json()
    assert (f["parziale"], f["fine"], f["modelli"]["da_ricontrollare"]) == (True, "2026-03-31", True)
    assert {v["voce"]: v["importo"] for v in f["in_breve"]}["Vendite"] == "16,00 €"
    assert [x["valore"] for x in f["riquadri"] if x["rigo"] == "T11"] == ["16", "8"]
    assert {c["nome"]: c["esito"] for c in f["controlli"]}["Cassa"] == "ok"
    assert len(f["domande"]) == 10 and all(d["regola"] for d in f["domande"]) and f["mancano"] and f["regole"]


async def test_a_viewer_and_an_anonymous_see_nothing(env, conto):
    c = await env.client((await env.add_user("viewer"))[0])
    for metodo, via in (("GET", BASE), ("GET", f"{BASE}/{conto}/2026"), ("POST", f"{BASE}/{conto}/2026/pdf"),
                        ("POST", f"{BASE}/{conto}/2026/xlsx")):
        r = await c.request(metodo, via)
        assert r.status_code == 403 and "Prova" not in r.text, via
        anonimo = await env.client("nessuno@example.com", expect=403)
        assert (await anonimo.request(metodo, via)).status_code in (401, 403), via


async def test_the_download_is_recorded_without_amounts_or_names(env, conto, caplog):
    email, _ = await env.add_user("admin")
    c = await env.client(email)
    caplog.set_level(logging.DEBUG, "smtrading")
    for tipo, inizio in (("pdf", b"%PDF"), ("xlsx", b"PK")):
        r = await c.post(f"{BASE}/{conto}/2026/{tipo}")
        assert r.status_code == 200 and r.content.startswith(inizio)
        assert r.headers["content-disposition"] == f'attachment; filename="fascicolo-alpaca-prova-2026-parziale.{tipo}"'
        assert r.headers["cache-control"] == "no-store"
    async with env.sm() as s:
        righe = (await s.scalars(select(UserActivity).where(UserActivity.action == "commercialista.download",
                                                            UserActivity.provisional.is_(False)).order_by(UserActivity.id))).all()
    assert [(x.email, x.outcome, x.target) for x in righe] == [
        (email, "ok", {"portfolio_id": str(conto), "anno": "2026", "tipo": t}) for t in ("pdf", "xlsx")]
    assert all(x.summary == {} for x in righe)
    assert catalog.label("commercialista.download") == "Fascicolo per il commercialista scaricato"
    for parola in ("Prova", "16,00", "999.98"):
        assert parola not in caplog.text


async def test_wrong_requests(env, conto):
    c = await env.client((await env.add_user("admin"))[0])
    for via in (f"{BASE}/{conto}/2025", f"{BASE}/{conto}/2027", f"{BASE}/00000000-0000-0000-0000-000000000000/2026"):
        assert (await c.get(via)).status_code == 404, via
    assert (await c.post(f"{BASE}/{conto}/2026/exe")).status_code in (400, 422)


async def test_an_error_never_tells_the_data(env, conto, monkeypatch, caplog):
    def rotto(*a):
        raise ValueError("Prova ha 999,98 $")

    monkeypatch.setattr(rotte, "calcola", rotto)
    c = await env.client((await env.add_user("admin"))[0])
    r = await c.get(f"{BASE}/{conto}/2026")
    assert r.status_code == 400 and "999" not in r.text and "999,98" not in caplog.text and "ValueError" in caplog.text


async def test_nothing_is_written_on_orders_fills_or_ledger(env, conto):
    async def conta():
        async with env.sm() as s:
            return [await s.scalar(select(func.count()).select_from(t)) for t in (Order, Fill, Journal)]

    prima = await conta()
    c = await env.client((await env.add_user("admin"))[0])
    await c.get(f"{BASE}/{conto}/2026")
    await c.post(f"{BASE}/{conto}/2026/pdf")
    assert await conta() == prima


async def test_without_the_ecb_the_page_still_answers_and_says_it(env, conto, monkeypatch):
    async def muta(http, dal):
        return {}

    monkeypatch.setattr(cambi, "leggi_bce", muta)
    c = await env.client((await env.add_user("admin"))[0])
    f = (await c.get(f"{BASE}/{conto}/2026")).json()
    assert f["bloccato"] and any("cambio" in x for x in f["mancano"])
    assert io.BytesIO((await c.post(f"{BASE}/{conto}/2026/pdf")).content).read(4) == b"%PDF"


async def test_on_new_years_day_the_page_offers_the_year_just_closed(env, conto, monkeypatch):
    monkeypatch.setattr(rotte, "_oggi", lambda: date(2027, 1, 1))
    c = await env.client((await env.add_user("admin"))[0])
    assert (await c.get(BASE)).json()["conti"][0]["anni"] == [2026]
    assert (await c.get(f"{BASE}/{conto}/2027")).status_code == 404
    assert (await c.get(f"{BASE}/{conto}/2026")).json()["fine"] == "2026-12-31"
