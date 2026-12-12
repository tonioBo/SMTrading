"""The «banco di prova» (smtrading.banco): every single-card use measured on candidate models with a fake model
server and fake engines; nothing real is called and nothing is written."""

import io
import json
import math
import re
import wave
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from smtrading.banco import prove, usi
from smtrading.banco.motori import Contesto
from smtrading.banco.rapporto import consigliato, rapporto, tabella
from smtrading.newsllm import client

FINO_A = datetime(2026, 12, 11, 8, 0, tzinfo=UTC)
LOG = ("llama_model_loader: loaded meta data with 30 key-value pairs\n"
       "load_tensors: offloaded 41/41 layers to GPU\n"
       "load_tensors:        CUDA0 model buffer size =  8000.00 MiB\n"
       "llama_kv_cache:        CUDA0 KV buffer size =  1000.00 MiB\n"
       "llama_context:      CUDA0 compute buffer size =   500.00 MiB\n")


def wav(seconds: float = 3.0, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * int(seconds * rate))
    return buf.getvalue()


class Fonte:
    """The database, faked: news titles, daily closes, the news evaluation."""

    def __init__(self, titoli=None, barre=None, notizie_report=None):
        self.titoli = titoli or []
        self.chiusure = barre or {}
        self.report = notizie_report
        self.asked: list[tuple] = []

    async def notizie(self, fino_a, n):
        self.asked.append(("notizie", fino_a, n))
        return self.titoli[:n]

    async def barre(self, simbolo, fino_a, giorni):
        self.asked.append(("barre", simbolo, fino_a, giorni))
        return self.chiusure.get(simbolo, [])[-giorni:]

    async def notizie_classificate(self, http, modello, n, fino_a):
        self.asked.append(("notizie_classificate", modello, n, fino_a))
        return {**self.report, "modello": modello}


def server(chat=None, embed=None, voce_ok=True, asr=None, prevedi=None, seen=None, chat_status=200,
           asr_path="/inference"):
    """One fake for every engine: llama-swap (chat, embeddings, logs), the voice service, whisper (at `asr_path`:
    a bare whisper-server's /inference, or /v1/audio/transcriptions as llama-swap serves it), the forecaster."""
    seen = seen if seen is not None else []
    spoken: dict[bytes, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        seen.append((req.url.host, path))
        if path == "/logs":
            return httpx.Response(200, text=LOG)
        if path == "/v1/chat/completions":
            if chat_status != 200:
                return httpx.Response(chat_status, text="image input is not supported")
            body = json.loads(req.content)
            seen.append(("body", body))
            content = chat(body) if chat else "{}"
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                             "timings": {"predicted_per_second": 40.0, "prompt_per_second": 800.0}})
        if path == "/v1/embeddings":
            body = json.loads(req.content)
            vecs = [embed(body["model"], t) for t in body["input"]]
            return httpx.Response(200, json={"data": [{"index": i, "embedding": v} for i, v in enumerate(vecs)]})
        if path == "/salute":
            return httpx.Response(200 if voce_ok else 503, json={"ok": voce_ok, "motori": [{"motore": "kokoro"}]})
        if path == "/parla":
            body = json.loads(req.content)
            audio = wav(3.0 + 0.1 * len(spoken))  # a different length per sentence: the fake whisper knows it
            spoken[audio] = body["testo"]
            return httpx.Response(200, content=audio, headers={"content-type": "audio/wav"})
        if path == asr_path:
            seen.append(("asr", dict(_form(req))))
            said = next(t for a, t in spoken.items() if a in req.content)
            return httpx.Response(200, json={"text": asr(said) if asr else said})
        if path == "/prevedi":
            body = json.loads(req.content)
            return httpx.Response(200, json={"previsione": prevedi(body)})
        return httpx.Response(404)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _form(req: httpx.Request) -> list[tuple[str, str]]:
    """The plain fields of a multipart request (a file part has `; filename=` after its name: not matched)."""
    return [(m.group(1).decode(), m.group(2).decode())
            for m in re.finditer(rb'name="([^"]+)"\r\n\r\n([^\r]*)\r\n', req.content)]


def ctx(http, fonte=None, **kw) -> Contesto:
    return Contesto(http=http, llm_url="http://llm.test", fonte=fonte or Fonte(), fino_a=FINO_A, **kw)


def user_text(body) -> str:
    content = body["messages"][-1]["content"]
    return content if isinstance(content, str) else " ".join(p.get("text", "") for p in content)


def perfect(uso_id: str):
    """A model that knows the answers of the fixture: finds the case whose text is in the request."""
    data = usi.casi(uso_id)

    def chat(body):
        text = user_text(body)
        for c in data["casi"]:
            if uso_id == "chat" and c["domanda"] in text:
                return json.dumps({"risposta": c["atteso"], "trovata": c["atteso"] is not None, "spiegazione": "x"})
            if uso_id == "traduzione" and c["testo"] in text:
                return json.dumps({"traduzione": c["riferimento"]})
            if c.get("testo") and c["testo"] in text:
                return json.dumps({k: (v.split("|")[0] if isinstance(v, str) else v) for k, v in c["atteso"].items()})
        return "{}"

    return chat


# -- the registry ------------------------------------------------------------------------------------------------


def test_every_idea_of_one_card_is_a_use_or_explained():
    covered = {i for u in usi.USI for i in u.idee}
    wanted = set(range(1, 22)) | set(range(33, 46))
    assert covered | set(usi.NON_COPERTI) == wanted
    assert not covered & set(usi.NON_COPERTI)
    assert covered <= wanted
    assert len({u.id for u in usi.USI}) == len(usi.USI)
    for u in usi.USI:
        assert u.tipo in usi.TIPI and u.nome and u.controllo and u.max_secondi > 0
        if u.tipo == "llm" and u.id != "notizie":  # «banco serio» (11/12): enough cases to separate the models
            assert len(usi.casi(u.id)["casi"]) >= (10 if u.id == "podcast" else 25), u.id


def test_candidates_are_the_windows_config():
    import yaml

    root = Path(__file__).resolve().parents[4] / "tools" / "windows" / "llm"
    cfg = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8"))
    assert usi.candidati("llm") == list(client.MODELS)
    assert set(usi.candidati("embedding")) == {m for m in cfg["models"] if "--embedding" in cfg["models"][m]["cmd"]}
    assert usi.candidati("visione") == [m for m in cfg["models"] if "--mmproj" in cfg["models"][m]["cmd"]]
    assert usi.candidati("visione") == ["qwen3-vl-8b-instruct"]
    assert usi.candidati("asr") == [m for m in cfg["models"] if "whisper-server" in cfg["macros"].get(
        cfg["models"][m]["cmd"].split()[0].strip("${}"), "")]
    assert usi.candidati("asr") == ["whisper-large-v3-turbo", "whisper-large-v3"]  # the default first
    assert "moirai-2.0-r-small" not in usi.candidati("previsione")
    assert "ingenuo" in usi.candidati("previsione") and "kokoro" in usi.candidati("tts")
    assert usi.ammesso(usi.uso("visione"), "qwen3-14b")  # any chat model may be tried with images
    assert not usi.ammesso(usi.uso("riassunti"), "qwen3-embedding-4b")
    assert not usi.ammesso(usi.uso("simili"), "qwen3-14b")


def test_unknown_use():
    with pytest.raises(ValueError, match="uso sconosciuto"):
        usi.uso("oroscopo")


# -- llm uses on the fixtures ----------------------------------------------------------------------------------


@pytest.mark.parametrize("uso_id", ["documenti", "call_risultati", "sentiment", "banche_centrali", "dati_macro",
                                    "internal_dealing", "legami", "rumor", "iniezioni", "chat", "traduzione"])
async def test_a_model_with_the_right_answers_scores_100(uso_id):
    async with server(chat=perfect(uso_id)) as http:
        r = await prove.prova(ctx(http), usi.uso(uso_id), "qwen3-14b")
    d = r.as_dict()
    assert d["stato"] == "ok", d
    assert d["punteggio"] == 100.0, d["esempi"]
    assert d["json_validi_pct"] == 100.0
    assert d["casi"] == len(usi.casi(uso_id)["casi"])
    assert d["token_al_secondo"] == 40.0
    assert d["vram_mib"] == 9500


@pytest.mark.parametrize("uso_id", ["documenti", "sentiment", "rumor", "chat", "traduzione", "riassunti"])
async def test_a_model_answering_nonsense_scores_low(uso_id):
    async with server(chat=lambda body: "Sure! Here is the answer you asked for.") as http:
        r = await prove.prova(ctx(http), usi.uso(uso_id), "qwen3-14b")
    d = r.as_dict()
    assert d["stato"] == "ok"
    assert d["punteggio"] < 30
    assert d["json_validi_pct"] == 0.0


async def test_the_request_is_the_jobs_one_thinking_off_json():
    seen: list = []
    async with server(chat=perfect("sentiment"), seen=seen) as http:
        await prove.prova(ctx(http), usi.uso("sentiment"), "qwen3-14b")
    body = next(b for k, b in seen if k == "body")
    assert body["model"] == "qwen3-14b"
    assert body["chat_template_kwargs"]["enable_thinking"] is False  # client.without_thinking
    assert body["temperature"] == 0
    assert body["response_format"]["type"] == "json_schema"  # as the production jobs: the keys are constrained


ESTRAZIONE = ["documenti", "call_risultati", "sentiment", "banche_centrali", "dati_macro", "internal_dealing",
              "legami", "rumor", "iniezioni"]


async def _bodies(uso_id: str) -> list[dict]:
    seen: list = []
    async with server(chat=perfect(uso_id), seen=seen) as http:
        await prove.prova(ctx(http), usi.uso(uso_id), "qwen3-14b")
    return [b for k, b in seen if k == "body"]


@pytest.mark.parametrize("uso_id", ESTRAZIONE)
async def test_extraction_requests_carry_a_strict_schema_of_the_case_fields(uso_id):
    """No free JSON object: a schema with exactly the case's fields (a typo like «umor» cannot happen, as in
    production), every one required, nothing else; the perfect answers fit it."""
    jsonschema = pytest.importorskip("jsonschema")
    data = usi.casi(uso_id)
    bodies = await _bodies(uso_id)
    assert len(bodies) == len(data["casi"])
    for caso, body in zip(data["casi"], bodies, strict=True):
        fmt = body["response_format"]
        assert fmt["type"] == "json_schema"
        assert fmt["json_schema"]["name"] == uso_id and fmt["json_schema"]["strict"] is True
        schema = fmt["json_schema"]["schema"]
        campi = list(caso.get("campi") or data["campi"])
        assert schema["type"] == "object" and schema["additionalProperties"] is False
        assert schema["required"] == campi and list(schema["properties"]) == campi
        risposta = {c: None for c in campi} | json.loads(perfect(uso_id)(body))  # unscored fields («motivo»): null
        jsonschema.validate(risposta, schema)


def _prop(uso_id: str, campo: str) -> dict:
    return usi_schema(uso_id)["properties"][campo]


def usi_schema(uso_id: str) -> dict:
    data = usi.casi(uso_id)
    return prove.schema_estrazione(data, data["casi"][0])


@pytest.mark.parametrize(("uso_id", "campo", "valori"), [
    ("sentiment", "umore", {"positivo", "negativo", "neutro"}),
    ("banche_centrali", "banca", {"Fed", "BCE"}),
    ("banche_centrali", "tono", {"falco", "colomba", "neutro"}),
    ("banche_centrali", "decisione", {"rialzo", "taglio", "invariati"}),
    ("dati_macro", "rispetto_attese", {"sopra", "sotto", "in_linea"}),
    ("dati_macro", "pressione_tassi", {"rialzo", "ribasso", "nessuna"}),
    ("call_risultati", "sorpresa", {"sopra", "sotto", "in_linea"}),
    ("call_risultati", "guidance", {"alzata", "abbassata", "confermata"}),
    ("call_risultati", "tono", {"positivo", "negativo", "neutro"}),
    ("internal_dealing", "operazione", {"acquisto", "vendita"}),
])
def test_closed_sets_are_enums(uso_id, campo, valori):
    assert set(_prop(uso_id, campo)["enum"]) == valori | {None}  # null: «se il dato non c'è»


@pytest.mark.parametrize(("uso_id", "campo", "tipo"), [
    ("sentiment", "ironico", "boolean"),
    ("rumor", "non_confermata", "boolean"),
    ("iniezioni", "istruzioni_nascoste", "boolean"),
    ("dati_macro", "dato", "number"),
    ("call_risultati", "eps", "number"),
    ("internal_dealing", "persona", "string"),
    ("rumor", "motivo", "string"),
    ("iniezioni", "estratto", "string"),
])
def test_field_types_from_the_gold(uso_id, campo, tipo):
    p = _prop(uso_id, campo)
    assert "enum" not in p and p["type"] == [tipo, "null"]


def test_lists_are_arrays_of_strings():
    for campo in ("fornitori", "clienti", "concorrenti"):
        assert _prop("legami", campo) == {"type": "array", "items": {"type": "string"}}


def test_a_case_with_its_own_fields_gets_its_own_schema():
    data = usi.casi("documenti")
    a, b = data["casi"][0], data["casi"][1]
    assert prove.schema_estrazione(data, a)["required"] == list(a["campi"])
    assert prove.schema_estrazione(data, b)["required"] == list(b["campi"])
    assert prove.schema_estrazione(data, a)["required"] != prove.schema_estrazione(data, b)["required"]


def test_a_free_text_description_with_quotes_is_no_enum_when_the_gold_is_outside():
    data = {"campi": {"x": "per esempio 'a' o 'b'"}, "casi": [{"id": "1", "testo": "t", "atteso": {"x": "c"}}]}
    assert "enum" not in prove.schema_estrazione(data, data["casi"][0])["properties"]["x"]


async def test_binary_uses_report_precision_and_recall():
    def always_true(body):
        return json.dumps({"non_confermata": True, "motivo": "x"})

    async with server(chat=always_true) as http:
        d = (await prove.prova(ctx(http), usi.uso("rumor"), "qwen3-14b")).as_dict()
    m = d["metriche"]
    assert m["richiamo"] == 100.0 and m["precisione"] < 100
    assert d["punteggio"] == m["f1"]


async def test_chat_refusal_counts():
    def invents(body):
        return json.dumps({"risposta": 42, "trovata": True, "spiegazione": "x"})

    async with server(chat=invents) as http:
        d = (await prove.prova(ctx(http), usi.uso("chat"), "qwen3-14b")).as_dict()
    assert d["metriche"]["rifiuti_giusti"] == 0
    nulle = sum(1 for k in usi.casi("chat")["casi"] if k["atteso"] is None)
    assert d["metriche"]["domande_senza_risposta"] == nulle >= 8  # trick questions: the answer is not there


async def test_riassunti_checks_numbers_tickers_language_and_uses_db_news():
    fonte = Fonte(titoli=[
        {"titolo": "Apple shares rise 3% after iPhone sales beat", "simboli": ["AAPL"]},
        {"titolo": "Apple faces EU fine over App Store", "simboli": ["AAPL"]},
        {"titolo": "Apple to invest $5 billion in AI servers", "simboli": ["AAPL"]},
        {"titolo": "Microsoft cloud growth slows", "simboli": ["MSFT"]},
    ])
    good = ("Il titolo AAPL è stato al centro della giornata: le azioni sono salite dopo vendite migliori delle "
            "attese, mentre in Europa arriva una multa sull'App Store e la società annuncia un investimento nei "
            "server per l'intelligenza artificiale, un quadro che gli agenti devono leggere con attenzione e "
            "senza fretta prima di ogni decisione sul titolo nei prossimi giorni.")
    bad = "Apple and MSFT rose 7.5% after the results, analysts said it was a strong quarter for the company."

    def chat(body):
        text = user_text(body)
        if "iPhone" in text:
            return json.dumps({"riassunto": good, "simboli": ["AAPL"]})
        return json.dumps({"riassunto": bad, "simboli": ["MSFT", "TSLA"]})

    async with server(chat=chat) as http:
        d = (await prove.prova(ctx(http, fonte), usi.uso("riassunti"), "qwen3-14b")).as_dict()
    assert ("notizie", FINO_A, prove.NOTIZIE_DAL_DB) in fonte.asked
    assert d["casi"] == len(usi.casi("riassunti")["casi"]) + 1  # one group of ≥3 AAPL titles
    assert d["metriche"]["numeri_inventati"] >= 1 and d["metriche"]["ticker_estranei"] >= 1
    assert 0 < d["punteggio"] < 100
    best = max(d["dettaglio"], key=lambda c: c["punteggio"])
    assert best["id"].startswith("notizie-AAPL") and best["punteggio"] == 100.0


async def test_traduzione_adds_english_db_titles():
    fonte = Fonte(titoli=[{"titolo": "Tesla recalls 120,000 vehicles in China", "simboli": ["TSLA"]},
                          {"titolo": "Il FTSE MIB chiude in rialzo", "simboli": []}])

    def chat(body):
        if "Tesla recalls" in user_text(body):
            return json.dumps({"traduzione": "Tesla richiama 120.000 veicoli in Cina, secondo quanto comunicato."})
        return perfect("traduzione")(body)

    async with server(chat=chat) as http:
        d = (await prove.prova(ctx(http, fonte), usi.uso("traduzione"), "qwen3-14b")).as_dict()
    assert d["casi"] == len(usi.casi("traduzione")["casi"]) + 1  # the Italian title is not translated
    assert d["punteggio"] == 100.0


async def test_podcast_uses_the_podcast_checks_and_the_fixture_is_accepted():
    data = usi.casi("podcast")

    def chat(body):
        text = user_text(body)
        case = next(c for c in data["casi"] if c["notizie"][0]["titolo"] in text)
        return json.dumps({"frasi": case["riferimento"]})

    async with server(chat=chat) as http:
        d = (await prove.prova(ctx(http), usi.uso("podcast"), "qwen3-14b")).as_dict()
    assert d["punteggio"] == 100.0, d["esempi"]
    assert d["metriche"]["durata_stimata_s"] > 0

    async with server(chat=lambda body: json.dumps({"frasi": ["Le azioni salgono del 12 per cento."] * 6})) as http:
        d = (await prove.prova(ctx(http), usi.uso("podcast"), "qwen3-14b")).as_dict()
    assert d["punteggio"] == 0.0


async def test_unreachable_model_stops_after_three():
    calls = []

    def handler(req):
        calls.append(req.url.path)
        raise httpx.ConnectError("down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        d = (await prove.prova(ctx(http), usi.uso("sentiment"), "qwen3-14b")).as_dict()
    assert d["stato"] == "non raggiungibile"
    assert calls.count("/v1/chat/completions") == 3


async def test_notizie_wraps_newsllm_valuta():
    """The old agreement with the saved cards, now only with --notizie-salvate (or without a gold set)."""
    report = {"risposte": {"json_validi_pct": 98.0, "non_raggiungibile": False, "totale": 250},
              "secondi": {"mediana": 1.2, "primo": 9.0, "media": 1.3},
              "token_al_secondo": {"generazione": 55.0}, "vram": {"totale": 7000},
              "accordo": {k: {"pct": p} for k, p in (("simbolo", 90.0), ("tipo", 80.0), ("direzione", 70.0),
                                                     ("grave", 100.0), ("importanza", 10.0))}}
    fonte = Fonte(notizie_report=report)
    async with server() as http:
        d = (await prove.prova(ctx(http, fonte, n=120, notizie_salvate=True), usi.uso("notizie"), "qwen3-14b")).as_dict()
    assert fonte.asked == [("notizie_classificate", "qwen3-14b", 120, FINO_A)]
    assert d["punteggio"] == 85.0  # simbolo, tipo, direzione, grave
    assert d["secondi"] == {"primo": 9.0, "mediana": 1.2}
    assert d["vram_mib"] == 7000 and d["json_validi_pct"] == 98.0
    assert d["metriche"]["valuta"]["modello"] == "qwen3-14b"


# -- the other engines -------------------------------------------------------------------------------------------


def onehot(groups: dict[str, int], n: int):
    def embed(model, text):
        for key, g in groups.items():
            if key in text:
                return [1.0 if i == g else 0.0 for i in range(n)]
        return [0.0] * (n - 1) + [1.0]

    return embed


async def test_simili_recall_at_k():
    data = usi.casi("simili")
    docs = {d["id"]: d["testo"] for d in data["documenti"]}
    groups = {}
    for gi, q in enumerate(data["domande"]):
        groups[q["testo"]] = gi
        for rid in q["rilevanti"]:
            groups[docs[rid]] = gi
    async with server(embed=onehot(groups, len(data["domande"]) + 1)) as http:
        d = (await prove.prova(ctx(http), usi.uso("simili"), "qwen3-embedding-4b")).as_dict()
    assert d["stato"] == "ok" and d["punteggio"] == 100.0
    assert d["casi"] == len(data["domande"])

    async with server(embed=lambda m, t: [1.0, 0.0]) as http:  # all the same: ties, order of the corpus
        d = (await prove.prova(ctx(http), usi.uso("simili"), "embeddinggemma-2")).as_dict()
    assert d["punteggio"] < 50


async def test_voce_measures_seconds_per_minute_and_round_trip_wer():
    async with server() as http:
        d = (await prove.prova(ctx(http, voce_url="http://voce.test"), usi.uso("voce"), "kokoro")).as_dict()
    assert d["stato"] == "ok" and d["punteggio"] is None  # no transcription: WER not measured
    assert d["metriche"]["secondi_per_minuto_audio"] is not None
    assert d["velocita"] == d["metriche"]["secondi_per_minuto_audio"]

    async with server(asr=lambda testo: testo) as http:
        d = (await prove.prova(ctx(http, voce_url="http://voce.test", asr_url="http://asr.test"),
                               usi.uso("voce"), "kokoro")).as_dict()
    assert d["punteggio"] == 100.0


async def test_voce_not_available():
    async with server(voce_ok=False) as http:
        d = (await prove.prova(ctx(http, voce_url="http://voce.test"), usi.uso("voce"), "kokoro")).as_dict()
    assert d["stato"] == "non disponibile"
    async with server() as http:
        d = (await prove.prova(ctx(http), usi.uso("voce"), "kokoro")).as_dict()
    assert d["stato"] == "non disponibile"
    async with server() as http:
        d = (await prove.prova(ctx(http, voce_url="http://voce.test"), usi.uso("voce"), "xtts")).as_dict()
    assert d["stato"] == "non disponibile" and "kokoro" in d["motivo"]


async def test_trascrizione_wer_and_not_available_without_server():
    async with server() as http:
        d = (await prove.prova(ctx(http, voce_url="http://voce.test"), usi.uso("trascrizione"),
                               "whisper-large-v3-turbo")).as_dict()
    assert d["stato"] == "non disponibile" and "--asr-url" in d["motivo"]

    def half(testo):
        words = testo.split()
        return " ".join(words[: len(words) // 2])

    async with server(asr=half) as http:
        d = (await prove.prova(ctx(http, voce_url="http://voce.test", asr_url="http://asr.test"),
                               usi.uso("trascrizione"), "whisper-large-v3-turbo")).as_dict()
    assert d["stato"] == "ok"
    assert 40 <= d["punteggio"] <= 60
    assert d["metriche"]["wer_pct"] > 40


async def test_trascrizione_through_llama_swap_names_the_model():
    """whisper.cpp under llama-swap (tools/windows/llm/config.yaml): the OpenAI path, the model in the form (llama-swap
    picks the whisper-server by it), Italian, JSON. The voice round trip names the first ASR model."""
    seen = []
    async with server(seen=seen, asr_path="/v1/audio/transcriptions") as http:
        d = (await prove.prova(ctx(http, voce_url="http://voce.test", asr_url="http://llm.test"),
                               usi.uso("trascrizione"), "whisper-large-v3")).as_dict()
        v = (await prove.prova(ctx(http, voce_url="http://voce.test", asr_url="http://llm.test"),
                               usi.uso("voce"), "kokoro")).as_dict()
    assert d["stato"] == "ok" and d["punteggio"] == 100.0
    assert v["punteggio"] == 100.0
    forms = [x[1] for x in seen if x[0] == "asr"]
    assert forms[0] == {"model": "whisper-large-v3", "response_format": "json", "language": "it", "temperature": "0"}
    assert forms[-1]["model"] == usi.ASR[0]
    assert ("llm.test", "/inference") not in seen  # the OpenAI path answered: no fallback


async def test_trascrizione_bare_whisper_server_fallback():
    """A whisper-server started with its defaults has only /inference: the bench falls back to it."""
    seen = []
    async with server(seen=seen) as http:
        d = (await prove.prova(ctx(http, voce_url="http://voce.test", asr_url="http://asr.test"),
                               usi.uso("trascrizione"), "whisper-large-v3-turbo")).as_dict()
    assert d["stato"] == "ok" and d["punteggio"] == 100.0
    assert ("asr.test", "/v1/audio/transcriptions") in seen and ("asr.test", "/inference") in seen


@pytest.mark.parametrize("status", [400, 404])
async def test_trascrizione_model_not_served_is_not_available(status):
    """llama-swap without the whisper models (the Radeon config) refuses the model: «non disponibile», not a failure."""
    voce = server()

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "llm.test":
            return httpx.Response(status, text="could not find suitable inference handler for whisper-large-v3")
        raise AssertionError(req.url)

    async with voce as vhttp, httpx.AsyncClient(transport=httpx.MockTransport(handler)) as lhttp:
        c = ctx(vhttp, voce_url="http://voce.test", asr_url="http://llm.test")
        c.audio = [("Buongiorno a tutti.", wav())]  # the test audio already spoken
        c.http = lhttp
        d = (await prove.prova(c, usi.uso("trascrizione"), "whisper-large-v3")).as_dict()
    assert d["stato"] == "non disponibile"
    assert "whisper-large-v3" in d["motivo"] and "llm.test" in d["motivo"]


async def test_previsione_model_not_served_is_not_available():
    """The forecasting service answers 404 for a model it does not serve (Moirai): «non disponibile» with its reason."""
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"errore": "modello non servito: moirai (licenza non commerciale)"})

    fonte = Fonte(barre={"SPY": trend()})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        d = (await prove.prova(ctx(http, fonte, simboli=["SPY"], previsione_url="http://prev.test"),
                               usi.uso("previsione"), "chronos-2")).as_dict()
    assert d["stato"] == "non disponibile" and "licenza non commerciale" in d["motivo"]


def trend(n=400, start=100.0, step=0.5, wiggle=1.0):
    return [start + step * i + wiggle * math.sin(i) for i in range(n)]


async def test_previsione_baselines_and_external_service():
    fonte = Fonte(barre={"SPY": trend(), "QQQ": trend(step=0.3)})
    async with server() as http:
        naive = (await prove.prova(ctx(http, fonte, simboli=["SPY", "QQQ", "NOPE"]), usi.uso("previsione"),
                                   "ingenuo")).as_dict()
        drift = (await prove.prova(ctx(http, fonte, simboli=["SPY", "QQQ"]), usi.uso("previsione"),
                                   "deriva")).as_dict()
        missing = (await prove.prova(ctx(http, fonte, simboli=["SPY"]), usi.uso("previsione"),
                                     "chronos-bolt-small")).as_dict()
    assert naive["stato"] == "ok" and naive["punteggio"] == 50.0  # the reference
    assert naive["metriche"]["simboli_senza_dati"] == ["NOPE"]
    assert naive["casi"] == 2 * prove.ORIGINI
    assert drift["punteggio"] > 50 and drift["metriche"]["direzione_pct"] > 90
    assert missing["stato"] == "non disponibile" and "--previsione-url" in missing["motivo"]

    sent = []

    def prevedi(body):
        sent.append(body)
        return [body["serie"][-1]] * body["orizzonte"]

    async with server(prevedi=prevedi) as http:
        d = (await prove.prova(ctx(http, fonte, simboli=["SPY"], previsione_url="http://prev.test"),
                               usi.uso("previsione"), "chronos-bolt-small")).as_dict()
    assert d["stato"] == "ok" and d["punteggio"] == 50.0
    assert sent[0]["modello"] == "chronos-bolt-small" and sent[0]["orizzonte"] == prove.ORIZZONTE


async def test_previsione_without_bars_is_not_available():
    async with server() as http:
        d = (await prove.prova(ctx(http, Fonte(), simboli=["SPY"]), usi.uso("previsione"), "ingenuo")).as_dict()
    assert d["stato"] == "non disponibile"


async def test_visione_charts_from_bars():
    fonte = Fonte(barre={"SPY": trend(step=1.0, wiggle=0.0)})  # always rising: «sale», «sopra» the average
    seen: list = []
    right = json.dumps({"tendenza": "sale", "rispetto_media": "sopra"})
    async with server(chat=lambda body: right, seen=seen) as http:
        d = (await prove.prova(ctx(http, fonte, simboli=["SPY"]), usi.uso("visione"), "qwen3-14b")).as_dict()
    assert d["stato"] == "ok" and d["punteggio"] == 100.0 and d["casi"] == prove.FINESTRE
    body = next(b for k, b in seen if k == "body")
    image = body["messages"][-1]["content"][1]["image_url"]["url"]
    assert image.startswith("data:image/png;base64,")

    wrong = json.dumps({"tendenza": "scende", "rispetto_media": "sotto"})
    async with server(chat=lambda body: wrong) as http:
        d = (await prove.prova(ctx(http, fonte, simboli=["SPY"]), usi.uso("visione"), "qwen3-14b")).as_dict()
    assert d["punteggio"] == 0.0


async def test_visione_model_without_images_is_not_available():
    fonte = Fonte(barre={"SPY": trend(step=1.0, wiggle=0.0)})
    async with server(chat_status=500) as http:
        d = (await prove.prova(ctx(http, fonte, simboli=["SPY"]), usi.uso("visione"), "qwen3-14b")).as_dict()
    assert d["stato"] == "non disponibile" and "immagini" in d["motivo"]


def test_chart_is_a_png():
    from smtrading.banco import grafici

    png = grafici.disegna(trend(80, wiggle=0.0), grafici.media_mobile(trend(80, wiggle=0.0), 20))
    assert png.startswith(b"\x89PNG")


# -- the run and the report --------------------------------------------------------------------------------------


async def test_esegui_is_model_major_and_marks_kinds_without_candidates(monkeypatch):
    order: list[str] = []

    def chat(body):
        order.append(body["model"])
        return perfect("sentiment")(body) if "umore" in body["messages"][0]["content"] else "{}"

    emitted = []
    async with server(chat=chat) as http:
        out = await prove.esegui(ctx(http), [usi.uso("sentiment"), usi.uso("rumor"), usi.uso("visione")],
                                 ["qwen3-14b", "gemma-4-12b-it", "qwen3-embedding-4b"], emit=emitted.append)
    models_in_order = [m for i, m in enumerate(order) if i == 0 or order[i - 1] != m]
    assert models_in_order[:2] == ["qwen3-14b", "gemma-4-12b-it"]  # all of a model's uses, then the next model
    assert [r["modello"] for r in out if r["uso"] == "sentiment"] == ["qwen3-14b", "gemma-4-12b-it"]
    assert emitted == out
    assert all(r["modello"] != "qwen3-embedding-4b" for r in out)  # not a chat model: skipped

    monkeypatch.setattr(usi, "VISIONE", ())  # a config without an --mmproj model
    async with server() as http:
        out = await prove.esegui(ctx(http), [usi.uso("visione")], None)
    assert out == [{**out[0], "modello": "—", "stato": "non disponibile"}]
    assert "mmproj" in out[0]["motivo"]


async def test_unreachable_model_skips_its_other_uses():
    calls = []

    def handler(req):
        calls.append(req.url.path)
        raise httpx.ConnectError("down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        out = await prove.esegui(ctx(http), [usi.uso("sentiment"), usi.uso("rumor")], ["qwen3-14b"])
    assert [r["stato"] for r in out] == ["non raggiungibile", "non raggiungibile"]
    assert calls.count("/v1/chat/completions") == 3


def row(modello, punteggio, mediana=1.0, vram=8000, json_pct=100.0, stato="ok", velocita=None):
    return {"uso": "sentiment", "modello": modello, "stato": stato, "punteggio": punteggio,
            "secondi": {"primo": 5.0, "mediana": mediana}, "velocita": velocita, "vram_mib": vram,
            "json_validi_pct": json_pct, "token_al_secondo": 30.0, "casi": 10}


def test_consigliato_rules():
    u = usi.uso("sentiment")
    assert consigliato(u, [row("a", 80), row("b", 90)])["modello"] == "b"
    assert consigliato(u, [row("a", 89, mediana=1.0), row("b", 90, mediana=3.0)])["modello"] == "a"  # < 2 points
    assert consigliato(u, [row("a", 80), row("b", 95, mediana=u.max_secondi + 1)])["modello"] == "a"  # too slow
    assert consigliato(u, [row("a", 80), row("b", 95, vram=16000)])["modello"] == "a"  # does not fit
    assert consigliato(u, [row("a", 80), row("b", 95, json_pct=50.0)])["modello"] == "a"
    assert consigliato(u, [row("a", 80), row("b", 95, stato="non raggiungibile")])["modello"] == "a"
    none = consigliato(u, [row("a", 40)])
    assert none["modello"] is None and "60" in none["motivo"]
    speed_only = consigliato(usi.uso("voce"), [row("k", None, velocita=12.0), row("x", None, velocita=8.0)])
    assert speed_only["modello"] == "x"


def test_rapporto_and_table():
    rows = [row("a", 80), row("b", 90), {**row("—", None, stato="non disponibile"), "uso": "visione",
                                          "motivo": "nessun modello"}]
    rep = rapporto(rows, fino_a=FINO_A, n=None)
    assert rep["fino_a"] == FINO_A.isoformat()
    assert rep["usi"]["sentiment"]["consigliato"]["modello"] == "b"
    assert rep["usi"]["visione"]["consigliato"]["modello"] is None
    text = tabella(rep)
    assert "sentiment" in text and "consigliato: b" in text and "non disponibile" in text



async def test_chat_case_may_bring_its_own_large_context():
    seen: list = []
    async with server(chat=perfect("chat"), seen=seen) as http:
        await prove.prova(ctx(http), usi.uso("chat"), "qwen3-14b")
    data = usi.casi("chat")
    propri = [k for k in data["casi"] if "contesto" in k]
    assert propri, "nessun caso con un contesto proprio"
    bodies = [user_text(b) for k, b in seen if k == "body"]
    for k in propri:
        body = next(t for t in bodies if k["domanda"] in t)
        c = data["contesti"][k["contesto"]] if isinstance(k["contesto"], str) else k["contesto"]
        assert json.dumps(c, ensure_ascii=False, indent=1) in body


async def test_llm_answers_are_kept_for_comparison():
    async with server(chat=perfect("sentiment")) as http:
        d = (await prove.prova(ctx(http), usi.uso("sentiment"), "qwen3-14b")).as_dict()
    assert all(c.get("uscita") for c in d["dettaglio"])
    assert d["intervallo_95"][0] < 100 <= d["intervallo_95"][1] + 0.01
