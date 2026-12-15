"""The question asked to the local model for one headline (pure).

Round 2 of the spike of 08/12 (`classify2.py`: synthetic examples as user/assistant pairs, `motivo` first and at
most 10 words, the JSON schema imposed by grammar) with one change the spike asked for: the symbol is **free** (the
model names the company it reads about; the provider's tags are given as a hint that can be wrong), then verified in
code (`rules.verify_symbol`). With the symbol restricted to the tags, all three models tried kept a wrong tag (the
Tesla downgrades tagged BNP.PA became «grave news on BNP Paribas»). r2-libero-2 (first live round of 09/12: the
free symbol still named BNP.PA on two of them): a rule and an example on analysts' ratings — the subject is the rated
company, never the bank giving the rating.

r3-arricchito-1 (spec 2026-12-10-notizie-ripasso-arricchito, owner 10/12): the same single question also returns
`riassunto` (Italian, at most RIASSUNTO_MAX characters: what happened and why it matters; `motivo` stays apart) and
`titoli` (every company involved: simbolo, ruolo in RUOLI, direzione), each verified in code like the principale
(`rules.verify_titoli`); and it reads the provider's text when there is one («Testo:», cut at the setting
`news_text_max_chars`).

A change of SYSTEM, FEWSHOT or the schema is a new PROMPT_VERSION: the archive is then classified again at night and
the lab sees only the current version.

E9 (seen 13/12, «Un漏洞 su Coinbase»; 18 of 8,642 summaries and 39 motivi in the 30 days to 15/12): the model
sometimes writes a Chinese word inside the Italian text. `foreign(card)` finds it (`has_cjk`); the reading is asked
once more with ITALIAN_ONLY appended to the question (`request_body(italian_only=True)`: not a new PROMPT_VERSION,
the usual question is unchanged), and a text still foreign is dropped (`newsllm.classify`)."""

import json
import re
from dataclasses import dataclass
from typing import Any

PROMPT_VERSION = "r3-arricchito-1"
# CJK ideographs (and extensions, compatibility), kana, hangul, CJK punctuation and fullwidth forms
_CJK = re.compile("[\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff"
                  "\uff00-\uffef]")
ITALIAN_ONLY = ("Attenzione: scrivi motivo e riassunto solo in italiano, con lettere latine: nessun carattere cinese, "
                "giapponese o coreano.")
TIPI = ("utili", "stime_guidance", "acquisizione_fusione", "giudizio_analisti", "legale_regolatorio",
        "prodotto_contratto", "management", "capitale_dividendi", "macro", "mercato_generale", "altro")
DIREZIONI = ("positiva", "negativa", "neutra")
RUOLI = ("principale", "concorrente", "fornitore", "cliente", "acquirente", "acquisito", "citato")
MAX_TOKENS = 450
MOTIVO_MAX = 200
RIASSUNTO_MAX = 200
SYMBOL_MAX = 16
TITOLI_MAX = 8

SYSTEM = """Sei un analista finanziario. Classifichi UNA notizia (il titolo e, se c'è, il testo della fonte) e rispondi SOLO con JSON compatto.
Campi, in quest'ordine:
- motivo: in italiano, massimo 10 parole.
- riassunto: in italiano, una frase di massimo 200 caratteri: cosa è successo e perché conta. Solo fatti del titolo o del testo, niente inventato.
- simbolo: il ticker della società di cui parla principalmente la notizia (borse europee col suffisso, es. UCG.MI, BNP.PA). null se la notizia non parla principalmente di una società. Le "Etichette della fonte" sono un aiuto ma possono essere sbagliate: se la notizia parla di un'altra società, scrivi il ticker di quella. Nei giudizi degli analisti (rating, target price) il soggetto è la società valutata, mai la banca o la società di analisi che dà il giudizio: in «BNP Paribas cuts Tesla to Underperform» il simbolo è TSLA, non BNP.PA.
- titoli: tutte le società quotate coinvolte, come lista di {simbolo, ruolo, direzione}: ruolo principale | concorrente | fornitore | cliente | acquirente | acquisito | citato; direzione = effetto probabile sul prezzo di QUEL titolo (positiva | negativa | neutra). La società principale per prima, con ruolo principale. Solo società nominate nel titolo o nel testo, ticker reali; nessuna se non ce ne sono. Lista vuota se la notizia non parla di società.
- tipo: utili | stime_guidance | acquisizione_fusione | giudizio_analisti (rating, target price) | legale_regolatorio (indagini, cause, regole di SEC/autorità/governi, anche senza società) | prodotto_contratto | management | capitale_dividendi (aumenti di capitale, collocamenti, buyback, dividendi) | macro (banche centrali, inflazione, dati economici, geopolitica) | mercato_generale (andamento di indici, settori, cripto, materie prime) | altro (PR, sponsorizzazioni, beneficenza, articoli generici)
- direzione: effetto probabile sul prezzo: positiva | negativa | neutra. Se il titolo non dice la direzione, neutra.
- grave_negativa: true se la notizia è uno di: downgrade del rating, profit warning o taglio delle stime/guidance, aumento di capitale o diluizione, indagine o accusa delle autorità, frode, delisting o sospensione, fallimento. Altrimenti false. Un semplice taglio del target price senza cambio di rating NON è grave.
- importanza: 1 = rumore (PR, beneficenza, articoli generici), 2 = rilevante (es. cambio di target price, notizie di settore), 3 = può muovere forte il titolo (downgrade, guidance, utili, indagini, aumenti di capitale)."""

FEWSHOT: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("Morgan Stanley downgrades Nike to Underweight, cuts price target to $60", "NKE",
     {"motivo": "Downgrade a Underweight e target tagliato", "riassunto": "Morgan Stanley porta Nike a Underweight e taglia il prezzo obiettivo a 60 dollari: segnale negativo sul titolo.",
      "simbolo": "NKE", "titoli": [{"simbolo": "NKE", "ruolo": "principale", "direzione": "negativa"}],
      "tipo": "giudizio_analisti",
      "direzione": "negativa", "grave_negativa": True, "importanza": 3}),
    ("Intel cuts fourth-quarter revenue outlook on weak PC demand", "INTC",
     {"motivo": "Taglio della guidance sui ricavi", "riassunto": "Intel abbassa le previsioni di ricavo del quarto trimestre per la domanda debole di PC: pesa sulle attese.",
      "simbolo": "INTC", "titoli": [{"simbolo": "INTC", "ruolo": "principale", "direzione": "negativa"}],
      "tipo": "stime_guidance",
      "direzione": "negativa", "grave_negativa": True, "importanza": 3}),
    ("Moderna announces $1.5 billion public offering of common stock", "MRNA",
     {"motivo": "Collocamento di nuove azioni, diluizione", "riassunto": "Moderna colloca nuove azioni per 1,5 miliardi di dollari: diluizione per gli azionisti attuali.",
      "simbolo": "MRNA", "titoli": [{"simbolo": "MRNA", "ruolo": "principale", "direzione": "negativa"}],
      "tipo": "capitale_dividendi",
      "direzione": "negativa", "grave_negativa": True, "importanza": 3}),
    ("DOJ opens probe into UnitedHealth billing practices", "UNH",
     {"motivo": "Indagine del Dipartimento di Giustizia", "riassunto": "Il Dipartimento di Giustizia USA indaga sulla fatturazione di UnitedHealth: rischio legale per il titolo.",
      "simbolo": "UNH", "titoli": [{"simbolo": "UNH", "ruolo": "principale", "direzione": "negativa"}],
      "tipo": "legale_regolatorio",
      "direzione": "negativa", "grave_negativa": True, "importanza": 3}),
    ("Coca-Cola sponsors youth soccer tournament, donates $2 million to charity", "KO",
     {"motivo": "Sponsorizzazione e beneficenza, nessun impatto", "riassunto": "Coca-Cola sponsorizza un torneo giovanile e dona 2 milioni in beneficenza: nessun effetto sui conti.",
      "simbolo": "KO", "titoli": [{"simbolo": "KO", "ruolo": "principale", "direzione": "neutra"}],
      "tipo": "altro",
      "direzione": "neutra", "grave_negativa": False, "importanza": 1}),
    # an analyst's rating tagged with the bank's ticker: the subject is the rated company (live round of 09/12)
    ("Barclays cuts Ford to Underweight after weak margins", "BARC.L",
     {"motivo": "Downgrade di Ford da Barclays", "riassunto": "Barclays declassa Ford a Underweight per i margini deboli: giudizio negativo sul titolo.",
      "simbolo": "F", "titoli": [{"simbolo": "F", "ruolo": "principale", "direzione": "negativa"}],
      "tipo": "giudizio_analisti",
      "direzione": "negativa", "grave_negativa": True, "importanza": 3}),
    # the same bank cutting only the price target: not grave (without it «RBC Cuts Price Target on Oracle» became grave)
    ("Barclays cuts Ford price target to $10, keeps Equal Weight", "BARC.L",
     {"motivo": "Target price di Ford tagliato, rating invariato", "riassunto": "Barclays taglia il prezzo obiettivo di Ford a 10 dollari ma conferma il giudizio Equal Weight.",
      "simbolo": "F", "titoli": [{"simbolo": "F", "ruolo": "principale", "direzione": "negativa"}],
      "tipo": "giudizio_analisti",
      "direzione": "negativa", "grave_negativa": False, "importanza": 2}),
    ("Jefferies raises Adobe price target to $520 from $480, keeps Hold", "ADBE",
     {"motivo": "Target price alzato, rating invariato", "riassunto": "Jefferies alza il prezzo obiettivo di Adobe a 520 dollari e conferma Hold.",
      "simbolo": "ADBE", "titoli": [{"simbolo": "ADBE", "ruolo": "principale", "direzione": "positiva"}],
      "tipo": "giudizio_analisti",
      "direzione": "positiva", "grave_negativa": False, "importanza": 2}),
    ("SEC adopts new disclosure rules for stablecoin issuers", "",
     {"motivo": "Nuove regole SEC sulle stablecoin", "riassunto": "La SEC adotta nuove regole di trasparenza per chi emette stablecoin.",
      "simbolo": None, "titoli": [],
      "tipo": "legale_regolatorio",
      "direzione": "neutra", "grave_negativa": False, "importanza": 2}),
    ("Ethereum slides 6% as crypto selloff deepens", "",
     {"motivo": "Calo dei prezzi delle criptovalute", "riassunto": "Ethereum perde il 6% mentre le vendite sulle criptovalute si allargano.",
      "simbolo": None, "titoli": [],
      "tipo": "mercato_generale",
      "direzione": "negativa", "grave_negativa": False, "importanza": 2}),
    # a wrong tag: the model names the company it reads about (free symbol, verified in code)
    ("Delta Air Lines adds new nonstop route to Tokyo", "AIR.PA",
     {"motivo": "Nuova rotta Delta, non riguarda Airbus", "riassunto": "Delta Air Lines apre un nuovo volo diretto per Tokyo; la notizia non riguarda Airbus.",
      "simbolo": "DAL", "titoli": [{"simbolo": "DAL", "ruolo": "principale", "direzione": "positiva"}],
      "tipo": "prodotto_contratto",
      "direzione": "positiva", "grave_negativa": False, "importanza": 1}),
    ("UniCredit, utile trimestrale record a 2,8 miliardi e alza la guidance", "UCG.MI",
     {"motivo": "Utile record e guidance alzata", "riassunto": "UniCredit chiude il trimestre con un utile record di 2,8 miliardi e alza le previsioni.",
      "simbolo": "UCG.MI", "titoli": [{"simbolo": "UCG.MI", "ruolo": "principale", "direzione": "positiva"}],
      "tipo": "utili", "direzione": "positiva",
      "grave_negativa": False, "importanza": 3}),
    # several companies: the principale first, then each other company with its role and its own direction
    ("Nvidia wins Microsoft data center chip order as AMD loses out", "NVDA",
     {"motivo": "Commessa Microsoft a Nvidia, persa da AMD",
      "riassunto": "Microsoft assegna a Nvidia una commessa di chip per data center che AMD sperava di ottenere.",
      "simbolo": "NVDA",
      "titoli": [{"simbolo": "NVDA", "ruolo": "principale", "direzione": "positiva"},
                 {"simbolo": "MSFT", "ruolo": "cliente", "direzione": "neutra"},
                 {"simbolo": "AMD", "ruolo": "concorrente", "direzione": "negativa"}],
      "tipo": "prodotto_contratto", "direzione": "positiva", "grave_negativa": False, "importanza": 2}),
)

_TITOLO_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"simbolo": {"type": "string", "maxLength": SYMBOL_MAX},
                   "ruolo": {"type": "string", "enum": list(RUOLI)},
                   "direzione": {"type": "string", "enum": list(DIREZIONI)}},
    "required": ["simbolo", "ruolo", "direzione"],
    "additionalProperties": False,
}

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "motivo": {"type": "string", "maxLength": 90},
        "riassunto": {"type": "string", "maxLength": RIASSUNTO_MAX},
        "simbolo": {"type": ["string", "null"], "maxLength": SYMBOL_MAX},
        "titoli": {"type": "array", "items": _TITOLO_SCHEMA, "maxItems": TITOLI_MAX},
        "tipo": {"type": "string", "enum": list(TIPI)},
        "direzione": {"type": "string", "enum": list(DIREZIONI)},
        "grave_negativa": {"type": "boolean"},
        "importanza": {"type": "integer", "enum": [1, 2, 3]},
    },
    "required": ["motivo", "riassunto", "simbolo", "titoli", "tipo", "direzione", "grave_negativa", "importanza"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Titolo:
    """A company the news involves, as the model named it (verified in code: `rules.verify_titoli`)."""
    simbolo: str
    ruolo: str
    direzione: str


@dataclass(frozen=True)
class Card:
    """The model's reading of one news item."""
    motivo: str
    simbolo: str | None
    tipo: str
    direzione: str
    grave: bool
    importanza: int
    riassunto: str = ""
    titoli: tuple[Titolo, ...] = ()


def has_cjk(text: str | None) -> bool:
    """True when `text` holds a Chinese, Japanese or Korean character (pure)."""
    return bool(text) and _CJK.search(text) is not None


def foreign(card: "Card") -> bool:
    """The card's Italian texts (motivo, riassunto) hold a CJK character."""
    return has_cjk(card.riassunto) or has_cjk(card.motivo)


def user_message(title: str, tags: list[str], testo: str | None = None) -> str:
    msg = f"Titolo: {title}\nEtichette della fonte: {', '.join(tags) if tags else 'nessuna'}"
    return f"{msg}\nTesto: {testo}" if testo else msg


def _messages(title: str, tags: list[str], testo: str | None = None, *,
              italian_only: bool = False) -> list[dict[str, str]]:
    msgs = [{"role": "system", "content": SYSTEM}]
    for t, tg, out in FEWSHOT:
        msgs += [{"role": "user", "content": user_message(t, [x for x in tg.split(",") if x])},
                 {"role": "assistant", "content": json.dumps(out, ensure_ascii=False)}]
    last = user_message(title, tags, testo)
    msgs.append({"role": "user", "content": f"{last}\n{ITALIAN_ONLY}" if italian_only else last})
    return msgs


def request_body(model: str, title: str, tags: list[str], testo: str | None = None, *,
                 italian_only: bool = False) -> dict[str, Any]:
    """The `/v1/chat/completions` body (llama-swap routes on `model`); `testo`: the provider's text, if any;
    `italian_only`: the second asking of a reading whose Italian text held CJK characters (ITALIAN_ONLY appended)."""
    return {"model": model, "messages": _messages(title, tags, testo, italian_only=italian_only), "temperature": 0, "max_tokens": MAX_TOKENS,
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
    riassunto = " ".join(str(raw.get("riassunto") or "").split())[:RIASSUNTO_MAX]
    return Card(motivo=motivo, simbolo=sym, tipo=tipo, direzione=direzione, grave=grave, importanza=imp,
                riassunto=riassunto, titoli=_titoli(raw.get("titoli")))


def _titoli(raw: Any) -> tuple[Titolo, ...]:
    """The well-formed entries (a known ruolo and direzione, a symbol), each symbol once, at most TITOLI_MAX."""
    out: list[Titolo] = []
    seen: set[str] = set()
    for t in raw if isinstance(raw, list) else []:
        if not isinstance(t, dict):
            continue
        sym = t.get("simbolo")
        sym = sym.strip().upper()[:SYMBOL_MAX] if isinstance(sym, str) else ""
        if not sym or sym in seen or t.get("ruolo") not in RUOLI or t.get("direzione") not in DIREZIONI:
            continue
        seen.add(sym)
        out.append(Titolo(sym, t["ruolo"], t["direzione"]))
    return tuple(out[:TITOLI_MAX])
