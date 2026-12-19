"""`/api/elaborazioni-gpu`: the admin page of the local GPU jobs (all off after deploy; the master switch is the
`local_llm` connector), its audited switches and the classified news with filters."""

# ruff: noqa: F811  (the `env` fixture of test_admin_users, imported then requested)

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from test_admin_users import env  # noqa: F401

from smtrading.agents.models import McpAuditLog
from smtrading.connectors.models import Connector
from smtrading.newsllm.models import NewsClassification
from smtrading.newsllm.settings import current_version
from smtrading.storico.dati_models import NewsRow
from smtrading.useractivity.catalog import ROUTE_ACTIONS


async def admin_client(env):
    email, _ = await env.add_user("admin")
    return await env.client(email)


async def test_get_defaults_all_off(env):
    c = await admin_client(env)
    r = await c.get("/api/elaborazioni-gpu")
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["interruttori"] == {"modello": False, "classificazione": False, "sentinella": False,
                                 "recupero": False, "podcast": True,
                 "podcast_ita": True, "podcast_usa": True, "ripasso": False, "umore": False, "umore_avviso": False,
                 "riassunti": False, "documenti": False, "documenti_ue": False, "documenti_pdf": False, "prima_dei_conti": False,
                 "prima_dei_conti_telegram": False, "conference_call": False, "notizie_sera": True, "podcast_voce_b": False, "protezione_testi": True, "traduzione_notizie": False, "resoconto_mensile": False,
                 "banche_centrali": False, "dati_macro": False, "internal_dealing": False, "legami": False,
                 "voci": False}
    assert b["ripasso"] == {"da_fare": 0, "rilette": 0, "finestra": "00:30–06:30", "ultima_notte": None}
    assert b["modello"]["indirizzo"] == "http://host.docker.internal:8091"
    assert b["modello"]["nome"] == "qwen3-4b-instruct-2507" and b["modello"]["raggiungibile"] is None
    assert b["classificazione"]["ogni_minuti"] == 15 and b["classificazione"]["in_coda"] == 0
    assert b["sentinella"]["cieca"] == "spenta" and b["sentinella"]["ultime_gravi"] == []
    assert b["recupero"]["finestra"] == "00:30–06:30" and b["recupero"]["da_fare"] == 0


async def test_put_switches_audited_and_master_drives_connector(env):
    c = await admin_client(env)
    r = await c.put("/api/elaborazioni-gpu/interruttori", json={"modello": True, "classificazione": True})
    assert r.status_code == 200, r.text
    assert r.json()["interruttori"] == {"modello": True, "classificazione": True, "sentinella": False,
                                        "recupero": False, "podcast": True,
                 "podcast_ita": True, "podcast_usa": True, "ripasso": False, "umore": False, "umore_avviso": False,
                 "riassunti": False, "documenti": False, "documenti_ue": False, "documenti_pdf": False, "prima_dei_conti": False,
                 "prima_dei_conti_telegram": False, "conference_call": False, "notizie_sera": True, "podcast_voce_b": False, "protezione_testi": True, "traduzione_notizie": False, "resoconto_mensile": False,
                 "banche_centrali": False, "dati_macro": False, "internal_dealing": False, "legami": False,
                 "voci": False}
    async with env.sm() as s:
        assert (await s.get(Connector, "local_llm")).enabled is True
        audit = (await s.scalars(select(McpAuditLog).where(McpAuditLog.method == "admin:elaborazioni_gpu"))).all()
    assert audit and audit[-1].params["modello"] is True and audit[-1].params["by"]
    r = await c.put("/api/elaborazioni-gpu/interruttori", json={"ripasso": True})
    assert r.status_code == 200 and r.json()["interruttori"]["ripasso"] is True
    assert (await c.put("/api/elaborazioni-gpu/interruttori", json={})).status_code == 400
    assert (await c.put("/api/elaborazioni-gpu/interruttori", json={"modello": "si"})).status_code in (400, 422)
    assert ROUTE_ACTIONS[("PUT", "/api/elaborazioni-gpu/interruttori")] == "system.gpu_switches"


async def test_list_filters_and_paging(env):
    c = await admin_client(env)
    now = datetime.now(UTC)
    async with env.sm() as s:
        v = await current_version(s)
        for i, (tipo, direzione, grave, sym) in enumerate((("giudizio_analisti", "negativa", True, "TSLA"),
                                                           ("macro", "neutra", False, None),
                                                           ("utili", "positiva", False, "AAPL"))):
            importanza = 3 if i == 0 else 2
            n = NewsRow(link_key=f"l{i}", title_key=f"t{i}", title=f"Notizia {i}", provider="yahoo",
                        published_at=now - timedelta(hours=i), link=f"https://example.test/{i}", symbols=["X"])
            s.add(n)
            await s.flush()
            s.add(NewsClassification(news_id=n.id, version=v, model="m", esito="ok", simbolo=sym,
                                     simbolo_modello=sym, tipo=tipo, direzione=direzione, importanza=importanza,
                                     grave_regola=grave, motivo="m", corrente=True,
                                     **({"avviso": "inviato", "avvisato_at": now, "avviso_per": "osservazione"}
                                        if grave else {})))
        await s.commit()
    items = (await c.get("/api/elaborazioni-gpu/notizie")).json()["items"]
    assert [i["titolo"] for i in items] == ["Notizia 0", "Notizia 1", "Notizia 2"]
    assert items[0]["etichette"] == ["X"] and items[0]["grave_regola"] is True
    assert items[0]["avviso"] == "inviato" and items[0]["avviso_per"] == "osservazione"
    assert items[1]["avviso_per"] is None
    assert [i["tipo"] for i in (await c.get("/api/elaborazioni-gpu/notizie", params={"tipo": "macro"})).json()[
        "items"]] == ["macro"]
    assert [i["simbolo"] for i in (await c.get("/api/elaborazioni-gpu/notizie",
                                              params={"grave": "true"})).json()["items"]] == ["TSLA"]
    assert len((await c.get("/api/elaborazioni-gpu/notizie", params={"direzione": "positiva",
                                                                      "simbolo": "aapl"})).json()["items"]) == 1
    page = (await c.get("/api/elaborazioni-gpu/notizie", params={"limit": 2})).json()
    assert len(page["items"]) == 2 and page["prossimo"]
    rest = (await c.get("/api/elaborazioni-gpu/notizie", params={"limit": 2, "prima_di": page["prossimo"]})).json()
    assert [i["titolo"] for i in rest["items"]] == ["Notizia 2"] and rest["prossimo"] is None
    assert (await c.get("/api/elaborazioni-gpu/notizie", params={"tipo": "boh"})).status_code == 400
    assert [i["importanza"] for i in (await c.get("/api/elaborazioni-gpu/notizie",
                                                 params={"importanza": 3})).json()["items"]] == [3]
    assert (await c.get("/api/elaborazioni-gpu/notizie", params={"importanza": 4})).status_code == 400
    assert [i["titolo"] for i in (await c.get("/api/elaborazioni-gpu/notizie",
                                             params={"q": "notizia 1"})).json()["items"]] == ["Notizia 1"]
    async with env.sm() as s:  # a secondary title involved: found by its symbol too; a superseded reading: not shown
        row = await s.scalar(select(NewsClassification).where(NewsClassification.simbolo == "AAPL"))
        row.titoli = [{"simbolo": "AAPL", "ruolo": "principale", "direzione": "positiva"},
                      {"simbolo": "MSFT", "ruolo": "fornitore", "direzione": "neutra"}]
        row.simboli, row.riassunto = ["AAPL", "MSFT"], "Apple, utili sopra le attese."
        s.add(NewsClassification(news_id=row.news_id, version="r2-libero-2|m", model="m", esito="ok",
                                 tipo="altro", corrente=False))
        await s.commit()
    found = (await c.get("/api/elaborazioni-gpu/notizie", params={"simbolo": "msft"})).json()["items"]
    assert [(i["simbolo"], i["riassunto"]) for i in found] == [("AAPL", "Apple, utili sopra le attese.")]
    assert found[0]["titoli"][1]["simbolo"] == "MSFT" and found[0]["versione"] == v
    async with env.sm() as s:  # a past news classified by tonight's backfill: not in the day's round counts
        old = NewsRow(link_key="lold", title_key="told", title="Vecchia", provider="yahoo",
                      published_at=now - timedelta(days=90), first_seen_at=now - timedelta(days=90))
        s.add(old)
        await s.flush()
        s.add(NewsClassification(news_id=old.id, version=v, model="m", esito="ok", tipo="macro",
                                 direzione="neutra", importanza=1, motivo="m"))
        await s.commit()
    b = (await c.get("/api/elaborazioni-gpu")).json()
    assert b["classificazione"]["oggi"] == 3 and b["classificazione"]["gravi_oggi"] == 1
    assert [g["simbolo"] for g in b["sentinella"]["ultime_gravi"]] == ["TSLA"]


async def test_viewer_reads_but_cannot_switch(env):
    """Every read accepts a viewer (the portal rule); the switches stay admin-only."""
    email, _ = await env.add_user("viewer")
    c = await env.client(email)
    assert (await c.get("/api/elaborazioni-gpu")).status_code == 200
    assert (await c.get("/api/elaborazioni-gpu/notizie")).status_code == 200
    r = await c.put("/api/elaborazioni-gpu/interruttori", json={"modello": True})
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN"
    r = await (await admin_client(env)).get("/api/elaborazioni-gpu")
    assert r.json()["interruttori"]["modello"] is False


async def test_models_per_job_listed_chosen_audited_admin_only(env):
    """The model of each job (10/12, the 16 GB card): the whitelist on GET, PUT admin only, audited; a new model of
    the classification is a new version."""
    c = await admin_client(env)
    b = (await c.get("/api/elaborazioni-gpu")).json()
    assert b["modelli"]["scelti"] == {"classificazione": "qwen3-4b-instruct-2507", "podcast": "qwen3-4b-instruct-2507",
                                      "fonti_eu": None, "umore": None, "riassunti": None, "documenti": None,
                                      "prima_dei_conti": None, "conference_call": None, "banche_centrali": None, "dati_macro": None,
                                      "legami": None, "voci": None, "traduzione_notizie": None, "resoconto_mensile": None, "visione": None}
    assert b["modelli"]["opzionali"] == ["banche_centrali", "conference_call", "dati_macro", "documenti", "fonti_eu",
                                         "legami", "prima_dei_conti", "resoconto_mensile", "riassunti", "traduzione_notizie", "umore", "visione", "voci"]
    assert b["prima_dei_conti"] == {} and b["informazioni"] == {}
    names = [m["nome"] for m in b["modelli"]["disponibili"]]
    from smtrading.newsllm.client import MODELS, OTHER_MODELS
    assert names == list(MODELS) and names[0] == "qwen3-4b-instruct-2507" and "qwen3-14b" in names
    assert not set(names) & set(OTHER_MODELS)  # code and embedding models are never offered for the news
    assert all(m["etichetta"] for m in b["modelli"]["disponibili"])
    assert b["modelli"]["predefinito"] == "qwen3-4b-instruct-2507"

    r = await c.put("/api/elaborazioni-gpu/modelli", json={"classificazione": "qwen3-14b"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["modelli"]["scelti"] == {"classificazione": "qwen3-14b", "podcast": "qwen3-4b-instruct-2507",
                                      "fonti_eu": None, "umore": None, "riassunti": None, "documenti": None,
                                      "prima_dei_conti": None, "conference_call": None, "banche_centrali": None, "dati_macro": None,
                                      "legami": None, "voci": None, "traduzione_notizie": None, "resoconto_mensile": None, "visione": None}
    assert b["modello"]["nome"] == "qwen3-14b" and b["modello"]["versione"].endswith("|qwen3-14b")
    async with env.sm() as s:
        audit = (await s.scalars(select(McpAuditLog).where(McpAuditLog.method == "admin:elaborazioni_gpu_modelli")
                                 )).all()
    assert audit and audit[-1].params["classificazione"] == "qwen3-14b" and audit[-1].params["by"]
    assert "podcast" not in audit[-1].params
    # the pictures' job (E22): only the vision models, which no other job may use
    assert [m["nome"] for m in b["modelli"]["per_lavoro"]["visione"]] == ["qwen3-vl-8b-instruct"]
    for job, model in (("visione", "qwen3-14b"), ("classificazione", "qwen3-vl-8b-instruct")):
        assert (await c.put("/api/elaborazioni-gpu/modelli", json={job: model})).status_code >= 400, job
    r = await c.put("/api/elaborazioni-gpu/modelli", json={"visione": "qwen3-vl-8b-instruct"})
    assert r.json()["modelli"]["scelti"]["visione"] == "qwen3-vl-8b-instruct"
    r = await c.put("/api/elaborazioni-gpu/modelli", json={"visione": ""})
    assert r.json()["modelli"]["scelti"]["visione"] is None
    # the European sources' translation (uso 5): no model until chosen; "" goes back to none, never to the default
    r = await c.put("/api/elaborazioni-gpu/modelli", json={"fonti_eu": "qwen3-14b"})
    assert r.status_code == 200 and r.json()["modelli"]["scelti"]["fonti_eu"] == "qwen3-14b"
    r = await c.put("/api/elaborazioni-gpu/modelli", json={"fonti_eu": ""})
    assert r.status_code == 200 and r.json()["modelli"]["scelti"]["fonti_eu"] is None
    assert (await c.put("/api/elaborazioni-gpu/modelli", json={"podcast": ""})).status_code == 400
    assert (await c.put("/api/elaborazioni-gpu/modelli", json={})).status_code == 400
    assert (await c.put("/api/elaborazioni-gpu/modelli", json={"podcast": "qwen3-embedding-4b"})).status_code == 400
    r = await c.put("/api/elaborazioni-gpu/modelli", json={"podcast": "gpt-qualcosa"})
    assert r.status_code == 400 and "gpt-qualcosa" not in str(await settings_models(env))
    assert ROUTE_ACTIONS[("PUT", "/api/elaborazioni-gpu/modelli")] == "system.gpu_models"
    # uso 6: its model is chosen like the others (unset until then)
    r = await c.put("/api/elaborazioni-gpu/modelli", json={"documenti": "qwen3-14b"})
    assert r.status_code == 200 and r.json()["modelli"]["scelti"]["documenti"] == "qwen3-14b"
    r = await c.put("/api/elaborazioni-gpu/interruttori", json={"documenti": True})
    assert r.status_code == 200 and r.json()["interruttori"]["documenti"] is True
    # «prima dei conti» (use n. 7): no model by default; one chosen, then taken away with null
    r = await c.put("/api/elaborazioni-gpu/modelli", json={"prima_dei_conti": "qwen3-14b"})
    assert r.status_code == 200 and r.json()["modelli"]["scelti"]["prima_dei_conti"] == "qwen3-14b"
    r = await c.put("/api/elaborazioni-gpu/modelli", json={"prima_dei_conti": None})
    assert r.status_code == 200 and r.json()["modelli"]["scelti"]["prima_dei_conti"] is None
    assert (await c.put("/api/elaborazioni-gpu/modelli", json={"podcast": None})).status_code == 400
    r = await c.put("/api/elaborazioni-gpu/interruttori", json={"prima_dei_conti": True})
    assert r.status_code == 200 and r.json()["interruttori"]["prima_dei_conti"] is True

    email, _ = await env.add_user("viewer")
    v = await env.client(email)
    assert (await v.get("/api/elaborazioni-gpu")).json()["modelli"]["scelti"]["classificazione"] == "qwen3-14b"
    r = await v.put("/api/elaborazioni-gpu/modelli", json={"podcast": "qwen3-14b"})
    assert r.status_code == 403


async def settings_models(env) -> dict:
    from smtrading.newsllm import settings

    async with env.sm() as s:
        return await settings.load_models(s)


async def test_digests_model_unset_by_default_chosen_and_back_to_none(env):
    """Uso 4 (11/12): the digests' job has no model until one is chosen («nessuno»), never the connector's; null
    brings it back to none; the other jobs still need a model."""
    c = await admin_client(env)
    r = await c.get("/api/elaborazioni-gpu/riassunti")
    assert r.status_code == 200, r.text
    assert r.json()["interruttore"] is False and r.json()["modello"] is None and len(r.json()["serviti"]) == 7
    r = await c.put("/api/elaborazioni-gpu/modelli", json={"riassunti": "qwen3-14b"})
    assert r.status_code == 200, r.text
    assert r.json()["modelli"]["scelti"]["riassunti"] == "qwen3-14b"
    assert r.json()["modelli"]["scelti"]["classificazione"] == "qwen3-4b-instruct-2507"
    r = await c.put("/api/elaborazioni-gpu/modelli", json={"riassunti": None})
    assert r.status_code == 200 and r.json()["modelli"]["scelti"]["riassunti"] is None
    assert (await c.put("/api/elaborazioni-gpu/modelli", json={"podcast": None})).status_code == 400
    r = await c.put("/api/elaborazioni-gpu/interruttori", json={"riassunti": True})
    assert r.status_code == 200 and r.json()["interruttori"]["riassunti"] is True
    assert (await c.get("/api/elaborazioni-gpu/riassunti")).json()["interruttore"] is True


async def test_social_mood_summary_bluesky_only(env, monkeypatch):
    """`/api/elaborazioni-gpu/umore` (the Plancia's tile, owner 12/12): Bluesky only, never Reddit — today's posts
    collected and read, the titles talked about today with their mood, the alert on a title held on a real-money
    account (only once the title has been observed for long enough: a first search that reaches 30 days back is
    still «storico in costruzione»); readable by a viewer like every GET of the page."""
    from smtrading.umore import servizio
    from smtrading.umore.models import SocialPost

    async def held(_session):
        return {"PGR", "FRESH"}

    monkeypatch.setattr(servizio, "real_held", held)
    now = datetime.now(UTC).replace(microsecond=0)
    async with env.sm() as s:
        for d in range(2, 32):  # 30 quiet days of PGR, tone +1
            for k in range(2):
                s.add(SocialPost(fonte="social_bluesky", simbolo="PGR", impronta=f"o{d}-{k}", estratto="x",
                                 postato_at=now - timedelta(days=d), letto_at=now - timedelta(days=d),
                                 esito="ok", tono=1, argomento="altro", voce=False, spam=False))
        for i in range(12):  # today: a spike, tone -1
            s.add(SocialPost(fonte="social_bluesky", simbolo="PGR", impronta=f"t{i}", estratto="x",
                             postato_at=now - timedelta(minutes=i), letto_at=now, valutato_at=now,
                             esito="ok", tono=-1, argomento="altro", voce=False, spam=False))
        for d in range(31):  # FRESH: first searched today, the search reached 30 days back; today a spike too
            for k in range(2 if d else 12):
                s.add(SocialPost(fonte="social_bluesky", simbolo="FRESH", impronta=f"f{d}-{k}", estratto="x",
                                 postato_at=now - timedelta(days=d, minutes=k), letto_at=now, valutato_at=now,
                                 esito="ok", tono=1 if d else -1, argomento="altro", voce=False, spam=False))
        s.add(SocialPost(fonte="social_bluesky", simbolo="AAPL", impronta="u", estratto="x", postato_at=now,
                         letto_at=now))  # collected, not read yet
        for i in range(20):  # Reddit: never shown
            s.add(SocialPost(fonte="social_reddit", simbolo="GME", impronta=f"r{i}", estratto="x", postato_at=now,
                             letto_at=now, valutato_at=now, esito="ok", tono=2, argomento="altro", voce=True,
                             spam=False))
        await s.commit()
    email, _ = await env.add_user("viewer")
    r = await (await env.client(email)).get("/api/elaborazioni-gpu/umore")
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["fonte"] == "Bluesky" and b["acceso"] is False and b["fermo"] == "spento"
    assert b["oggi"] == {"raccolti": 13 + 72, "letti": 12 + 72}
    assert [t["simbolo"] for t in b["titoli"]] == ["PGR", "FRESH"]
    pgr = b["titoli"][0]
    assert pgr["avviso"] is True and pgr["storico"] is True and pgr["menzioni"] == 12 and pgr["tono_medio"] == "-1.00"
    assert pgr["segnali"] == ["picco_menzioni", "tono_crollato"]
    fresh = b["titoli"][1]
    assert fresh["avviso"] is False and fresh["storico"] is False and fresh["segnali"] == []
    assert fresh["menzioni"] == 12 and fresh["media_30g"] is None
    assert "reddit" not in r.text.lower() and "GME" not in r.text


async def test_the_evening_grave_news_switch_turns_off(env):
    """E10: the evening message of the grave news on titles not ours, on by default, switched off from the page."""
    c = await admin_client(env)
    r = await c.put("/api/elaborazioni-gpu/interruttori", json={"notizie_sera": False})
    assert r.status_code == 200, r.text
    assert r.json()["interruttori"]["notizie_sera"] is False
    r = await c.put("/api/elaborazioni-gpu/interruttori", json={"notizie_sera": "no"})
    assert r.status_code == 400  # not a boolean: refused (the app's validation answer)
