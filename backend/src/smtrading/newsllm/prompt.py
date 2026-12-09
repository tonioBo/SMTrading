"""The question asked to the local model for one headline (pure).

Round 2 of the spike of 08/12 (`classify2.py`: synthetic examples as user/assistant pairs, `motivo` first and at
most 10 words, the JSON schema imposed by grammar) with one change the spike asked for: the symbol is **free** (the
model names the company it reads about; the provider's tags are given as a hint that can be wrong), then verified in
code (`rules.verify_symbol`). With the symbol restricted to the tags, all three models tried kept a wrong tag (the
Tesla downgrades tagged BNP.PA became «grave news on BNP Paribas»). r2-libero-2 (first live round of 09/12: the
free symbol still named BNP.PA on two of them): a rule and an example on analysts' ratings — the subject is the rated
company, never the bank giving the rating.

A change of SYSTEM, FEWSHOT or the schema is a new PROMPT_VERSION: the archive is then classified again at night and
the lab sees only the current version."""

import json
from dataclasses import dataclass
from typing import Any

PROMPT_VERSION = "r2-libero-2"
TIPI = ("utili", "stime_guidance", "acquisizione_fusione", "giudizio_analisti", "legale_regolatorio",
        "prodotto_contratto", "management", "capitale_dividendi", "macro", "mercato_generale", "altro")
DIREZIONI = ("positiva", "negativa", "neutra")
MAX_TOKENS = 150
MOTIVO_MAX = 200
SYMBOL_MAX = 16

SYSTEM = """Sei un analista finanziario. Classifichi UN titolo di notizia e rispondi SOLO con JSON compatto.
Campi, in quest'ordine:
- motivo: in italiano, massimo 10 parole.
- simbolo: il ticker della società di cui parla principalmente la notizia (borse europee col suffisso, es. UCG.MI, BNP.PA). null se la notizia non parla principalmente di una società. Le "Etichette della fonte" sono un aiuto ma possono essere sbagliate: se la notizia parla di un'altra società, scrivi il ticker di quella. Nei giudizi degli analisti (rating, target price) il soggetto è la società valutata, mai la banca o la società di analisi che dà il giudizio: in «BNP Paribas cuts Tesla to Underperform» il simbolo è TSLA, non BNP.PA.
- tipo: utili | stime_guidance | acquisizione_fusione | giudizio_analisti (rating, target price) | legale_regolatorio (indagini, cause, regole di SEC/autorità/governi, anche senza società) | prodotto_contratto | management | capitale_dividendi (aumenti di capitale, collocamenti, buyback, dividendi) | macro (banche centrali, inflazione, dati economici, geopolitica) | mercato_generale (andamento di indici, settori, cripto, materie prime) | altro (PR, sponsorizzazioni, beneficenza, articoli generici)
- direzione: effetto probabile sul prezzo: positiva | negativa | neutra. Se il titolo non dice la direzione, neutra.
- grave_negativa: true se la notizia è uno di: downgrade del rating, profit warning o taglio delle stime/guidance, aumento di capitale o diluizione, indagine o accusa delle autorità, frode, delisting o sospensione, fallimento. Altrimenti false. Un semplice taglio del target price senza cambio di rating NON è grave.
- importanza: 1 = rumore (PR, beneficenza, articoli generici), 2 = rilevante (es. cambio di target price, notizie di settore), 3 = può muovere forte il titolo (downgrade, guidance, utili, indagini, aumenti di capitale)."""

FEWSHOT: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("Morgan Stanley downgrades Nike to Underweight, cuts price target to $60", "NKE",
     {"motivo": "Downgrade a Underweight e target tagliato", "simbolo": "NKE", "tipo": "giudizio_analisti",
      "direzione": "negativa", "grave_negativa": True, "importanza": 3}),
    ("Intel cuts fourth-quarter revenue outlook on weak PC demand", "INTC",
     {"motivo": "Taglio della guidance sui ricavi", "simbolo": "INTC", "tipo": "stime_guidance",
      "direzione": "negativa", "grave_negativa": True, "importanza": 3}),
    ("Moderna announces $1.5 billion public offering of common stock", "MRNA",
     {"motivo": "Collocamento di nuove azioni, diluizione", "simbolo": "MRNA", "tipo": "capitale_dividendi",
      "direzione": "negativa", "grave_negativa": True, "importanza": 3}),
    ("DOJ opens probe into UnitedHealth billing practices", "UNH",
     {"motivo": "Indagine del Dipartimento di Giustizia", "simbolo": "UNH", "tipo": "legale_regolatorio",
      "direzione": "negativa", "grave_negativa": True, "importanza": 3}),
    ("Coca-Cola sponsors youth soccer tournament, donates $2 million to charity", "KO",
     {"motivo": "Sponsorizzazione e beneficenza, nessun impatto", "simbolo": "KO", "tipo": "altro",
      "direzione": "neutra", "grave_negativa": False, "importanza": 1}),
    # an analyst's rating tagged with the bank's ticker: the subject is the rated company (live round of 09/12)
    ("Barclays cuts Ford to Underweight after weak margins", "BARC.L",
     {"motivo": "Downgrade di Ford da Barclays", "simbolo": "F", "tipo": "giudizio_analisti",
      "direzione": "negativa", "grave_negativa": True, "importanza": 3}),
    # the same bank cutting only the price target: not grave (without it «RBC Cuts Price Target on Oracle» became grave)
    ("Barclays cuts Ford price target to $10, keeps Equal Weight", "BARC.L",
     {"motivo": "Target price di Ford tagliato, rating invariato", "simbolo": "F", "tipo": "giudizio_analisti",
      "direzione": "negativa", "grave_negativa": False, "importanza": 2}),
    ("Jefferies raises Adobe price target to $520 from $480, keeps Hold", "ADBE",
     {"motivo": "Target price alzato, rating invariato", "simbolo": "ADBE", "tipo": "giudizio_analisti",
      "direzione": "positiva", "grave_negativa": False, "importanza": 2}),
    ("SEC adopts new disclosure rules for stablecoin issuers", "",
     {"motivo": "Nuove regole SEC sulle stablecoin", "simbolo": None, "tipo": "legale_regolatorio",
      "direzione": "neutra", "grave_negativa": False, "importanza": 2}),
    ("Ethereum slides 6% as crypto selloff deepens", "",
     {"motivo": "Calo dei prezzi delle criptovalute", "simbolo": None, "tipo": "mercato_generale",
      "direzione": "negativa", "grave_negativa": False, "importanza": 2}),
    # a wrong tag: the model names the company it reads about (free symbol, verified in code)
    ("Delta Air Lines adds new nonstop route to Tokyo", "AIR.PA",
     {"motivo": "Nuova rotta Delta, non riguarda Airbus", "simbolo": "DAL", "tipo": "prodotto_contratto",
      "direzione": "positiva", "grave_negativa": False, "importanza": 1}),
    ("UniCredit, utile trimestrale record a 2,8 miliardi e alza la guidance", "UCG.MI",
     {"motivo": "Utile record e guidance alzata", "simbolo": "UCG.MI", "tipo": "utili", "direzione": "positiva",
      "grave_negativa": False, "importanza": 3}),
)

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "motivo": {"type": "string", "maxLength": 90},
        "simbolo": {"type": ["string", "null"], "maxLength": SYMBOL_MAX},
        "tipo": {"type": "string", "enum": list(TIPI)},
        "direzione": {"type": "string", "enum": list(DIREZIONI)},
        "grave_negativa": {"type": "boolean"},
        "importanza": {"type": "integer", "enum": [1, 2, 3]},
    },
    "required": ["motivo", "simbolo", "tipo", "direzione", "grave_negativa", "importanza"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Card:
    """The model's reading of one headline."""
    motivo: str
    simbolo: str | None
    tipo: str
    direzione: str
    grave: bool
    importanza: int


def user_message(title: str, tags: list[str]) -> str:
    return f"Titolo: {title}\nEtichette della fonte: {', '.join(tags) if tags else 'nessuna'}"


def _messages(title: str, tags: list[str]) -> list[dict[str, str]]:
    msgs = [{"role": "system", "content": SYSTEM}]
    for t, tg, out in FEWSHOT:
        msgs += [{"role": "user", "content": user_message(t, [x for x in tg.split(",") if x])},
                 {"role": "assistant", "content": json.dumps(out, ensure_ascii=False)}]
    msgs.append({"role": "user", "content": user_message(title, tags)})
    return msgs


def request_body(model: str, title: str, tags: list[str]) -> dict[str, Any]:
    """The `/v1/chat/completions` body (llama-swap routes on `model`)."""
    return {"model": model, "messages": _messages(title, tags), "temperature": 0, "max_tokens": MAX_TOKENS,
            "response_format": {"type": "json_schema", "json_schema": {"name": "scheda", "schema": SCHEMA}}}


def parse_answer(text: str) -> Card:
    """The card of an answer; ValueError when it is not the JSON the schema asks for."""
    raw = json.loads(text)
    if not isinstance(raw, dict):
        raise ValueError("not an object")  # noqa: TRY004 - a bad answer, like a bad value
    tipo, direzione, imp, grave = raw.get("tipo"), raw.get("direzione"), raw.get("importanza"), raw.get(
        "grave_negativa")
    if tipo not in TIPI or direzione not in DIREZIONI:
        raise ValueError("tipo or direzione out of the lists")
    if isinstance(imp, bool) or imp not in (1, 2, 3) or not isinstance(grave, bool):
        raise ValueError("importanza or grave_negativa invalid")
    sym = raw.get("simbolo")
    sym = sym.strip().upper()[:SYMBOL_MAX] if isinstance(sym, str) and sym.strip() else None
    motivo = " ".join(str(raw.get("motivo") or "").split())[:MOTIVO_MAX]
    return Card(motivo=motivo, simbolo=sym, tipo=tipo, direzione=direzione, grave=grave, importanza=imp)
