"""The local model's part of the podcast (Qwen on the home PC, `newsllm.client.LocalLlm.chat`; llama-swap queues it
after any classification in progress): the day's news (titles often in English) told in Italian, ONE sentence per
news item, in order, as JSON ({frasi: [...]}, the item count fixed by the schema).

The model never writes a number: every figure of the episode comes from SMTrading's templates (`copione`). Each
sentence is checked on its own (`valida_frase`): Italian, of sensible length, without digits, number words of a
figure («per cento», «virgola», «miliardi»…) or markdown, naming the item's company; a refused sentence is replaced by
that item's template line, and there are never more sentences than items (nothing the model adds survives). The
model is asked at most twice, the second time only for the items still without a sentence (each item keeps its first
accepted sentence).

Faithfulness (the 4B model's slips of 09/12: an «expected» hike told as announced, «ban» heard as «banca», «delle
tassi»): the prompt asks for a faithful paraphrase of the headline only, with the glossary lines of the finance words
it contains (`GLOSSARIO`), the headline's modality computed here (`modale`: expected/may/could… → «è atteso»,
«potrebbe») and the direction of a «to $X from $Y» change (`variazione`); a sentence is refused when the headline is
modal and the sentence is not (or states a decision as done), when it uses a word the headline does not support
(`_SOSTEGNO`: «banca» without a bank in the headline…), or when it turns a rate cut into a hike or a price-target
raise into a cut (and vice versa), or tells a fact as only possible; the reason goes back to the model on the second
attempt. A few common grammar slips are fixed («delle tassi» → «dei tassi»), a year that is in the headline is
spoken in words (the only figure the model may repeat). An optional second look by the model (`VERIFICA`) is off: on
the 4B model it refused as many good sentences as bad ones. Switched off (`modello` off on «Elaborazioni GPU»),
unreachable or slow: the templates alone, the episode still goes out."""

import dataclasses
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.errors import SMTError
from smtrading.datasources import gateway
from smtrading.newsllm.client import LlmRejected, LlmUnavailable
from smtrading.newsllm.settings import prepare
from smtrading.podcast import parole
from smtrading.podcast.copione import DIREZIONI_PARLATE, TIPI_PARLATI, Fatti, Notizia

log = logging.getLogger(__name__)

MAX_NOTIZIE = 6
FRASE_MIN, FRASE_MAX = 25, 320
MAX_TOKENS = 900
TIMEOUT_S = 150.0
SCHEDA_ATTESA_S = 600.0  # the longest wait for the card (other jobs, the bench) before the templates alone
TENTATIVI = 2
TEMPERATURE = (0.2, 0.1)
# The second look (the model says whether each accepted sentence says only what its headline says): off. Measured
# 09/12 on Qwen3-4B over two days of real headlines it caught about half of the wrong sentences but dropped as many
# faithful ones (precision under one in two, the good «è atteso» Fed sentence among them); worth trying again with a
# bigger model.
VERIFICA = False
VERIFICA_MAX_TOKENS = 200

REVISORE = (
    "Sei un revisore attento. Per ogni coppia ti do il titolo originale di una notizia (spesso in inglese) e una "
    "frase italiana che dovrebbe raccontarlo. Rispondi true solo se la frase dice la stessa cosa del titolo, senza "
    "fatti aggiunti, soggetti sbagliati, traduzioni errate o cose attese raccontate come avvenute; altrimenti false.")

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_VIETATE = re.compile(
    r"\d|per ?cento|percent|virgola|milion|miliard|\bmila\b|dollar(?!o digitale)|euro\b(?! digitale)|\$|€|%|"
    r"https?:|\*|#|\n",
    re.IGNORECASE)
_ITALIANE = {"il", "la", "di", "che", "e", "per", "un", "una", "del", "della", "con", "sono", "è", "oggi", "le", "i",
             "ha", "in", "su", "a", "da", "al", "alla", "dei", "delle", "si", "lo", "gli", "nel", "nella"}
_APOSTROFO = re.compile(r"\b([Uu])n'(\w+o)\b")  # «un'aggiustamento» → «un aggiustamento»

SISTEMA = (
    "Sei la conduttrice di un podcast finanziario italiano di fine giornata, voce calda e chiara. Scrivi SOLO testo "
    "da leggere ad alta voce, in italiano corretto e naturale. Regole assolute: non scrivere MAI cifre, numeri, "
    "percentuali, prezzi, importi o date (i numeri li legge un altro segmento); ogni frase è una parafrasi FEDELE del "
    "titolo della notizia: non aggiungere fatti, cause, conseguenze, giudizi o dettagli che il titolo non dice; se il "
    "titolo dice che una cosa è attesa, possibile o probabile, la frase dice «è atteso», «potrebbe», «si prevede», "
    "mai che è già successa; traduci con cura i termini finanziari inglesi; niente markdown, niente emoji; non dare "
    "consigli d'investimento.")

# English finance words of a headline → the Italian to use (only the lines whose word is in the day's headlines are
# put in the prompt).
GLOSSARIO: tuple[tuple[str, str], ...] = (
    (r"\bbans?\b|\bbanned\b", "ban = divieto (NON banca)"),
    (r"\bdowngrade", "downgrade = declassamento, il giudizio scende"),
    (r"\bupgrade", "upgrade = promozione, il giudizio sale"),
    (r"price target|\bPT\b", "price target = prezzo obiettivo"),
    (r"\bguidance\b|\boutlook\b", "guidance / outlook = previsioni dell'azienda"),
    (r"buyback|repurchase", "buyback = riacquisto di azioni proprie"),
    (r"\bhike", "hike = rialzo (dei tassi)"),
    (r"rate cut|cuts? rates|\bcut\b", "cut = taglio (dei tassi, dei posti…)"),
    (r"\bexpect", "expected = atteso (non ancora avvenuto)"),
    (r"\bmay\b|\bcould\b|\bmight\b", "may / could = potrebbe"),
    (r"\blikely\b", "likely = probabile"),
    (r"\bpoised\b|\bset to\b", "poised / set to = pronto a, si prepara a"),
    (r"\bawait", "await = attendere (la cosa non è ancora successa)"),
    (r"\boverweight\b", "overweight = sovrappesare, giudizio positivo"),
    (r"\bunderweight\b|underperform", "underweight / underperform = giudizio negativo"),
    (r"\bneutral\b|\bhold\b", "neutral / hold = giudizio neutrale, mantenere"),
    (r"\bearnings\b|\bresults\b", "earnings / results = conti, risultati"),
    (r"\bbeats?\b", "beat = batte le attese"),
    (r"\bmiss(es)?\b", "miss = delude le attese"),
    (r"\blayoffs?\b|job cuts", "layoffs / job cuts = licenziamenti, tagli di posti"),
    (r"\bstake\b", "stake = partecipazione"),
    (r"\bshares\b|\bstock\b", "shares / stock = azioni, il titolo"),
    (r"\bfiling\b", "filing = documento depositato all'autorità"),
    (r"\bchallenge\b", "court challenge = ricorso in tribunale"),
    (r"\bsues?\b|\blawsuit", "sue / lawsuit = fare causa, causa legale"),
    (r"\bprobe\b", "probe = indagine"),
    (r"\bfine[sd]?\b", "fine = multa"),
    (r"\bdeal\b", "deal = accordo"),
    (r"\bsupply\b", "supply = fornitura"),
    (r"policy ?makers", "policy makers = le autorità, i responsabili politici"),
    (r"\braise\b", "raise (di una società) = raccolta di capitale"),
    (r"tie-?up", "tie-up = alleanza, accordo"),
    (r"\bsurvey\b", "survey = sondaggio"),
    (r"pre-?bell|pre-?market", "pre-bell / pre-market = prima dell'apertura"),
    (r"\bchinese\b", "Chinese = cinese"),
    (r"\bmarket chatter\b", "Market Chatter = voci di mercato (rubrica, non un fatto atteso)"),
    (r"\btops?\b", "tops = supera"),
    (r"insider trading", "insider trading = abuso di informazioni privilegiate"),
    (r"pleads? guilty", "pleads guilty = si dichiara colpevole"),
)
_GLOSSARIO = tuple((re.compile(k, re.IGNORECASE), v) for k, v in GLOSSARIO)

# A headline is modal (the thing has not happened) when it says expected/may/could…; «as expected», «than expected»,
# «beats/misses expectations» are facts that happened.
_FATTO_ATTESO = re.compile(r"\b(as|than) (expected|forecast|anticipated)\b|\b(beat|beats|miss|misses|tops|top) "
                           r"(\w+ )?(expectations|estimates|forecasts?)\b", re.IGNORECASE)
# (headline words, the Italian to suggest): the first kind found gives the item's «modo» hint.
_MODI: tuple[tuple[str, str], ...] = (
    (r"\bexpect(s|ed)?\b|\bawait(s|ing)?\b|\battes[oaie]\b",
     "atteso, NON ancora avvenuto: usa «è atteso», «il mercato si aspetta»"),
    (r"\bmay\b|\bmight\b|\bcould\b(?! have)|\bcan\b|\blikely\b|\bwould\b|\bfavou?red to\b|\bpotrebbe",
     "possibile, NON avvenuto: usa «potrebbe», «è probabile»"),
    ((r"\bplans? to\b|\bplanning\b|\breadying\b|\bpoised\b|\bset to\b|\bmulls?\b|\bweighs?\b|\beyes\b|"
     r"\bconsider(s|ing)?\b|\bin talks\b|\bnears?\b|\bvaluta\b|\bpunta a\b|\bpronto a\b|\bverso\b"),
     "progetto o intenzione, NON ancora fatto: usa «punta a», «si prepara a», «valuta»"),
    (r"\breportedly\b|\brumou?rs?\b|\bipotesi\b|\bindiscrezioni\b",
     "indiscrezione, NON confermata: usa «secondo indiscrezioni», «sarebbe»"),
    (r"\bwill\b|\bto (hike|cut|raise|lower)\b|\babout to\b", "futuro, NON ancora avvenuto: usa «dovrebbe», «è previsto»"),
)
_MODI_RE = tuple((re.compile(k, re.IGNORECASE), v) for k, v in _MODI)
_MODALE_IT = re.compile(
    r"\batte[sn]|\baspett|\bpotreb|\bpossibil|\bprobabil|\bprevist|\bprevede|\bprevision|\bvalut|\bpront[oaie]\b|"
    r"\bpunta\b|\bpuntano\b|\bintend|\bvorreb|\bvuole\b|\bvogliono\b|\bchied|\bpiano\b|\bprogett|\bipotes|"
    r"\bindiscrez|\bsarebbe|\bstarebbe|\bin vista\b|\bverso\b|\btrattativ|\bcolloqui|\bconsidera|\bpensa\b|"
    r"\bpotenzial|\beventual|\bsi prepara|\bprepara|\bin arrivo\b|\bsperan|\bscommett|\bguarda(no)? a\b|"
    r"\bpotrà|\bpotranno|\bdovrebbe|\bdovrebbero|\bsi profila|\bsecondo\b|\bincertezza|\bin bilico",
    re.IGNORECASE)
_POSSIBILE_IT = re.compile(r"\bsi prevede\b|\b(è|sono) previst[oaie]\b|\b(è|sono) attes[oaie]\b|\bpotrebbe(ro)?\b|"
                           r"\bdovrebbe(ro)?\b|\bsi aspetta(no)?\b|\b(è|sia) possibile\b", re.IGNORECASE)
_DECISO = re.compile(
    r"\b(ha|hanno) (già )?(annunciato|deciso|alzato|aumentato|tagliato|ridotto|abbassato|approvato|varato|completato|"
    r"chiuso|firmato|acquisito|comprato|venduto|lanciato|ottenuto|raggiunto|confermato)\b|"
    r"\b(è|sono) stat[oaie] (approvat|decis|alzat|aumentat|tagliat|annunciat|firmat|chius|complet|confermat)",
    re.IGNORECASE)

# Italian words the model must not use unless the headline (or the company's name) supports them.
_SOSTEGNO: tuple[tuple[re.Pattern[str], re.Pattern[str]], ...] = tuple(
    (re.compile(it, re.IGNORECASE), re.compile(en, re.IGNORECASE)) for it, en in (
        (r"\bbanc(a|he|ari[oa]?|arie)\b", (r"bank|banc|lender|\bfed\b|federal reserve|\becb\b|\bbce\b|central|"
         r"jpmorgan|goldman|morgan stanley|citi|wells fargo|bofa|barclays|hsbc|ubs|deutsche|bnp|santander|unicredit|"
         r"intesa|mediobanca|credit|lagarde|powell|\bboe\b|\bboj\b|mps|monte dei paschi|bper|banco")),
        (r"licenzi|esuber|posti di lavoro", r"layoff|job|staff|workforce|redundan|employee|worker|licenzi|esuber|posti"),
        (r"fallimento|bancarotta|insolven", r"bankrupt|chapter 11|insolv|fallim|default|administration|fail"),
        (r"\bmult(a|e)\b|sanzion", r"\bfine[sd]?\b|penalt|sanction|multa|sanzion"),
        (r"dividend|cedol", r"dividend|payout|yield|cedol|aristocrat|distribution"),
        (r"riacquist|buyback", r"buyback|repurchase|buy back|riacquist"),
        (r"\brecord\b|massimi storici|minimi storici", r"record|all-time|highest|lowest|ever|since|storic"),
        (r"croll|precipit|tracoll|sprofond", (r"plunge|crash|tumble|sink|slump|plummet|collapse|dive|rout|crater|"
         r"tank|lowest|crash|sell-?off|crolla|crollo|precipit|tonfo|brutal")),
        (r"\bvola\b|\bvolano\b|impenn|\bbalz[oa]\b|schizz", (r"soar|surge|jump|rocket|skyrocket|rall|spike|leap|"
         r"vola|balz|soars|pop|zoom|record")),
        (r"\bfusione\b|\bacquisizion|\bacquisisc|\bacquisir|\brilev", (r"acqui|buy|merg|takeover|deal|stake|purchase|"
         r"\bbid\b|fusion|rilev|tie-?up|combin|offer|opa|ops|unit")),
    ))

_TASSI_SU = re.compile(r"\b(hike|hikes|hiked|raises?d? (\w+ )?(interest )?rates|rate (increase|rise))", re.IGNORECASE)
_TASSI_GIU = re.compile(r"\b(cuts?|lowers?|lowered|reduces?|reduced|slash\w*) (\w+ )?(interest )?rates|rate cuts?\b",
                        re.IGNORECASE)
_IT_SU = re.compile(r"\b(alz|aument|rialz)\w*\b[^.;]{0,30}\btass", re.IGNORECASE)
_IT_GIU = re.compile(r"\b(tagli|abbass|ridu|ribass)\w*\b[^.;]{0,30}\btass", re.IGNORECASE)
_DA_A = re.compile(r"\bto \$?\s?([\d][\d,.]*)\s*\w{0,3}\s+from \$?\s?([\d][\d,.]*)", re.IGNORECASE)
_IT_RIALZO = re.compile(r"\b(alz|aument|rialz|migliora|eleva|sale|salire|promuov|promoss|innalz)", re.IGNORECASE)
_IT_RIBASSO = re.compile(r"\b(abbass|riduc|ridu|tagli|ribass|declass|scende|scendere|diminu)", re.IGNORECASE)

# (wrong, right): feminine articles before masculine plurals the model gets wrong, «il euro».
_GRAMMATICA: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(rf"\b{a} (tassi|titoli|conti|dazi|utili|ricavi|prezzi|mercati|investitori|dividendi|risultati|"
                rf"giudizi|tagli|rialzi|ribassi)\b", re.IGNORECASE), rf"{b} \1")
    for a, b in (("delle", "dei"), ("le", "i"), ("alle", "ai"), ("nelle", "nei"), ("sulle", "sui"),
                 ("dalle", "dai"), ("queste", "questi"))) + (
    (re.compile(r"\b([Ii])l euro\b"), r"l'euro"), (re.compile(r"\b([Dd])el euro\b"), r"\1ell'euro"),
)


def _items(f: Fatti) -> list[Notizia]:
    return f.notizie[:MAX_NOTIZIE]


def modo(titolo: str) -> str | None:
    """The hint for a headline telling something expected, possible, planned or rumoured, not done («Fed Expected
    to Hike Rates»): what to say in Italian; None for a fact."""
    t = _FATTO_ATTESO.sub(" ", titolo)
    for k, v in _MODI_RE:
        m = k.search(t)
        if m:
            return f"la parte con «{m.group(0)}» è {v}; il resto del titolo resta un fatto"
    return None


def modale(titolo: str) -> bool:
    return modo(titolo) is not None


def _numero(s: str) -> float | None:
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return None


def variazione(titolo: str) -> str | None:
    """«rialzo» / «ribasso» for a headline «… to $625 From $575» (a price target, a rating level…), else None."""
    m = _DA_A.search(titolo)
    if not m:
        return None
    nuovo, vecchio = _numero(m.group(1)), _numero(m.group(2))
    if nuovo is None or vecchio is None or nuovo == vecchio:
        return None
    return "rialzo" if nuovo > vecchio else "ribasso"


def _glossario(f: Fatti) -> list[str]:
    testo = " ".join(n.titolo for n in _items(f))
    return [v for k, v in _GLOSSARIO if k.search(testo)]


def _prompt_notizie(f: Fatti) -> str:
    items = []
    for i, n in enumerate(_items(f), 1):
        item: dict[str, Any] = {"n": i, "titolo": n.titolo, "azienda": n.nome,
                                "tema": TIPI_PARLATI.get(n.tipo or "", None),
                                "tono": DIREZIONI_PARLATE.get(n.direzione or "", None), "grave": n.grave}
        if n.riassunto:
            item["riassunto"] = n.riassunto
        m = modo(n.titolo)
        if m:
            item["modo"] = m
        v = variazione(n.titolo)
        if v:
            item["variazione"] = f"al {v}"
        items.append(item)
    gloss = _glossario(f)
    return (f"Ecco {len(items)} notizie della giornata (titoli spesso in inglese). Per OGNUNA scrivi una sola frase "
            "in italiano, nello stesso ordine: una parafrasi fedele del titolo, scorrevole e con un attacco vario "
            "(non cominciare tutte le frasi allo stesso modo), che dice SOLO quello che dice il titolo, senza "
            "aggiungere fatti, cause, conseguenze o dettagli. Se c'è l'azienda, nominala con il nome dato in "
            "«azienda»; chiama la Federal Reserve «la Fed». Se una notizia ha «modo», racconta la cosa come attesa o "
            "possibile, mai come già avvenuta. Se ha «variazione», di' chi ha alzato (o abbassato) il valore e su "
            "chi, senza cifre. Solo le notizie con «modo» sono attese o possibili: le altre sono fatti. Se c'è «riassunto» "
            "(la notizia già detta in italiano), parti da quello, senza aggiungere altro. Niente numeri. Rispondi con il JSON {\"frasi\": [una frase per notizia]}.\n"
            + ("Glossario: " + "; ".join(gloss) + ".\n" if gloss else "")
            + "Notizie:\n" + json.dumps(items, ensure_ascii=False, indent=1))


def _schema(n: int) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": ["frasi"],
            "properties": {"frasi": {"type": "array", "minItems": n, "maxItems": n,
                                     "items": {"type": "string", "maxLength": FRASE_MAX}}}}


def pulisci(text: str) -> str:
    text = _THINK.sub("", text or "")
    text = text.replace("<think>", "").replace("</think>", "")
    return " ".join(text.split()).strip().strip('"«»').strip()


def _nomi(n: Notizia) -> set[str]:
    out = set()
    if n.nome:
        out.add(re.split(r"[\s.]", n.nome)[0].lower())  # «Amazon.com» → amazon
    if n.simbolo:
        out.add(n.simbolo.split(".")[0].lower())
    return out


def _grammatica(text: str) -> str:
    text = _APOSTROFO.sub(r"\1n \2", text)
    for wrong, right in _GRAMMATICA:
        text = wrong.sub(right, text)
    return text


def infedele(n: Notizia, text: str) -> str | None:
    """Why the sentence says more than (or the opposite of) the headline, as far as cheap checks can tell; None when
    it looks faithful."""
    titolo = n.titolo
    if modale(titolo) and (not _MODALE_IT.search(text) or _DECISO.search(text)):
        return "racconta come avvenuta una cosa che il titolo dà come attesa o possibile"
    if not modale(titolo) and _POSSIBILE_IT.search(text):
        return "racconta come possibile o attesa una cosa che il titolo dà come avvenuta"
    sostegno = f"{titolo} {n.nome or ''}"
    for it, en in _SOSTEGNO:
        m = it.search(text)
        if m and not en.search(sostegno):
            return f"usa una parola che il titolo non giustifica («{m.group(0)}»)"
    if (_TASSI_GIU.search(titolo) and not _TASSI_SU.search(titolo) and _IT_SU.search(text)) or (
            _TASSI_SU.search(titolo) and not _TASSI_GIU.search(titolo) and _IT_GIU.search(text)):
        return "inverte la direzione dei tassi"
    v = variazione(titolo)
    if v == "rialzo" and _IT_RIBASSO.search(text) or v == "ribasso" and _IT_RIALZO.search(text):
        return f"il titolo dice un {v}, la frase il contrario"
    return None


_INGLESE = re.compile(r"\b[a-zàèéìòù]{3,}ly\b")  # «averly»: an English adverb (lower case: not a name)
_ANNO = re.compile(r"\b(20\d\d)\b")


def _norma(n: Notizia, text: str) -> str:
    """Grammar slips fixed, first letter capitalised, a year that is in the headline spoken in words (the only
    figure the model may repeat: any other digit is refused)."""
    text = _grammatica(pulisci(text))
    text = _ANNO.sub(lambda m: parole.intero(int(m.group(1))) if m.group(1) in n.titolo else m.group(1), text)
    return text[:1].upper() + text[1:]


def scarto(n: Notizia, text: Any) -> str | None:
    """Why the model's sentence for news item `n` is refused (said back to the model on the next attempt); None when
    it is accepted: Italian, one sentence of FRASE_MIN–FRASE_MAX characters, no number or forbidden mark, naming the
    item's company (its name's first word or its ticker) when it has one, and faithful to the headline
    (`infedele`)."""
    if not isinstance(text, str):
        return "manca"
    text = _norma(n, text)
    if not FRASE_MIN <= len(text) <= FRASE_MAX:
        return "troppo corta o troppo lunga"
    m = _VIETATE.search(text)
    if m:
        return "contiene un numero" if re.match(r"\d|per ?cento|percent|virgola|milion|miliard|mila", m.group(0),
                                                re.IGNORECASE) else f"contiene «{m.group(0).strip()}», vietato"
    words = set(re.findall(r"[a-zàèéìòù]+", text.lower()))
    if len(words & _ITALIANE) < 2:
        return "non è in italiano"
    m = _INGLESE.search(text)
    if m:
        return f"contiene una parola non italiana («{m.group(0)}»)"
    nomi = _nomi(n)
    if nomi and not any(x in text.lower() for x in nomi):
        return f"non nomina l'azienda ({n.nome})"
    return infedele(n, text)


def valida_frase(n: Notizia, text: Any) -> str | None:
    """The accepted sentence for news item `n` (common grammar slips fixed, first letter capitalised), None when it
    must be replaced by the template line (`scarto`)."""
    if scarto(n, text) is not None:
        return None
    text = _norma(n, text)
    return text if text[-1] in ".!?…" else text + "."


def _scarti(f: Fatti, text: str) -> dict[int, str]:
    """{item number from 1: why its sentence was refused} for an answer that is the JSON asked for."""
    try:
        frasi = json.loads(pulisci(text)).get("frasi")
    except (ValueError, AttributeError):
        return {}
    if not isinstance(frasi, list):
        return {}
    out = {}
    for i, n in enumerate(_items(f)):
        why = scarto(n, frasi[i] if i < len(frasi) else None)
        if why:
            out[i + 1] = why
    return out


def valida(f: Fatti, text: str) -> list[str | None] | None:
    """One entry per news item (the accepted sentence or None); None when the answer is not the JSON asked for."""
    try:
        raw = json.loads(pulisci(text))
    except ValueError:
        return None
    frasi = raw.get("frasi") if isinstance(raw, dict) else None
    if not isinstance(frasi, list):
        return None
    items = _items(f)
    return [valida_frase(n, frasi[i] if i < len(frasi) else None) for i, n in enumerate(items)]


def _body(model: str, f: Fatti, attempt: int = 0, scarti: dict[int, str] | None = None) -> dict[str, Any]:
    """The request; `scarti` ({item number: reason}) tells the model why its earlier sentences were refused."""
    n = len(_items(f))
    prompt = _prompt_notizie(f)
    if scarti:
        prompt += ("\nNella risposta precedente alcune frasi sono state scartate; riscrivile correggendo il "
                   "problema (le altre puoi ripeterle uguali):\n"
                   + "\n".join(f"- notizia {k}: {v}" for k, v in sorted(scarti.items())))
    return {"model": model, "temperature": TEMPERATURE[min(attempt, len(TEMPERATURE) - 1)], "max_tokens": MAX_TOKENS,
            "messages": [{"role": "system", "content": SISTEMA}, {"role": "user", "content": prompt}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "notizie", "schema": _schema(n)}}}


def _body_verifica(model: str, coppie: list[tuple[str, str]]) -> dict[str, Any]:
    pairs = [{"n": i, "titolo": t, "frase": x} for i, (t, x) in enumerate(coppie, 1)]
    schema = {"type": "object", "additionalProperties": False, "required": ["fedele"],
              "properties": {"fedele": {"type": "array", "minItems": len(pairs), "maxItems": len(pairs),
                                        "items": {"type": "boolean"}}}}
    return {"model": model, "temperature": 0, "max_tokens": VERIFICA_MAX_TOKENS,
            "messages": [{"role": "system", "content": REVISORE},
                         {"role": "user", "content": "Coppie:\n" + json.dumps(pairs, ensure_ascii=False, indent=1)
                          + "\nRispondi con il JSON {\"fedele\": [true/false per coppia, nello stesso ordine]}."}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "verifica", "schema": schema}}}


async def verifica(chat: Callable[[dict[str, Any]], Awaitable[tuple[str, float]]], model: str, f: Fatti,
                   frasi: list[str | None]) -> list[bool] | None:
    """One more call: for each accepted sentence, whether it says only what its headline says (True for the items
    without a sentence). None when the answer is not the JSON asked for (the checked sentences then stay)."""
    idx = [i for i, x in enumerate(frasi) if x]
    if not idx:
        return [True] * len(frasi)
    items = _items(f)
    text, secs = await chat(_body_verifica(model, [(items[i].titolo, frasi[i] or "") for i in idx]))
    try:
        got = json.loads(pulisci(text)).get("fedele")
    except (ValueError, AttributeError):
        got = None
    if not isinstance(got, list) or len(got) != len(idx) or not all(isinstance(x, bool) for x in got):
        log.info("podcast: verification answer not usable (%.1f s): sentences kept", secs)
        return None
    out = [True] * len(frasi)
    for i, ok in zip(idx, got, strict=True):
        out[i] = ok
    log.info("podcast: verification in %.1f s: %d of %d sentences judged faithful", secs, sum(got), len(got))
    return out


async def narra_con(chat: Callable[[dict[str, Any]], Awaitable[tuple[str, float]]], model: str,
                    f: Fatti) -> tuple[list[str | None] | None, dict[str, Any]]:
    """The model asked at most TENTATIVI times (the next time only while some item has no accepted sentence, told
    why the others were refused); each item keeps its first accepted sentence; then, with VERIFICA, one more call
    drops the sentences the model itself judges unfaithful to their headline. (sentences or None when no answer was
    the JSON asked for, {raw: [...], verifica: [...]}).
    LlmRejected stops the attempts; LlmUnavailable and other errors propagate."""
    best: list[str | None] | None = None
    info: dict[str, Any] = {"raw": []}
    scarti: dict[int, str] = {}
    for attempt in range(TENTATIVI):
        try:
            text, secs = await chat(_body(model, f, attempt, scarti))
        except LlmRejected as e:
            log.info("podcast: local model refused the news (%s)", e)
            break
        info["raw"].append(text)
        frasi = valida(f, text)
        log.info("podcast: news from the local model in %.1f s: %d of %d sentences accepted", secs,
                 sum(1 for x in frasi or [] if x), len(_items(f)))
        if frasi is not None:
            best = frasi if best is None else [b or x for b, x in zip(best, frasi, strict=True)]
        scarti = {k: v for k, v in _scarti(f, text).items() if best is None or not best[k - 1]}
        if best is not None and all(best):
            break
    if VERIFICA and best is not None and any(best):
        try:
            giudizi = await verifica(chat, model, f, best)
        except LlmRejected as e:
            log.info("podcast: local model refused the verification (%s)", e)
            giudizi = None
        info["verifica"] = giudizi
        if giudizi is not None:
            best = [x if ok else None for x, ok in zip(best, giudizi, strict=True)]
    return best, info


async def narra(sm: async_sessionmaker[AsyncSession], redis, f: Fatti) -> dict[str, Any]:
    """{notizie: [sentence | None per item]} when the model gave at least one valid sentence; {} when it is off,
    unreachable or gave nothing usable. Never raises."""
    try:
        async with sm() as s:
            prep = await prepare(s, "podcast")  # the model chosen for the podcast on «Elaborazioni GPU»
    except SMTError:
        return {}  # the model is switched off: templates only
    except Exception:
        log.warning("podcast: local model not prepared", exc_info=True)
        return {}
    # the card may be busy (newsllm.regista): the narration waits its turn until SCHEDA_ATTESA_S from now, then the
    # templates (logged below as a model not answering)
    prep = dataclasses.replace(prep, config={**(prep.config or {}), "timeout_s": TIMEOUT_S,
                                             "scadenza": time.time() + SCHEDA_ATTESA_S})
    if not f.notizie:
        return {}
    best: list[str | None] | None = None
    try:  # an unreachable model (LlmUnavailable) ends the narration: templates
        async with gateway.use_source(prep, sm, redis) as src:
            best, _ = await narra_con(src.chat, src.model, f)  # type: ignore[attr-defined]
    except LlmUnavailable as e:
        log.info("podcast: local model not answering (%s): templates", e)
    except Exception:
        log.warning("podcast: local model narration failed", exc_info=True)
    return {"notizie": best} if best and any(best) else {}
