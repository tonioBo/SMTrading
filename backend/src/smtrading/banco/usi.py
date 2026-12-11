"""The registry of the uses («usi») of one 16 GB card (docs/idee/2026-12-09-usi-scheda-video-16gb.md, points 1–21 and
33–45), the kind of model each needs, the candidate models of each kind and the fixed test sets (`casi/*.json`).

Candidates: `llm` the news whitelist (`newsllm.client.MODELS`); `embedding`, `visione` (started with `--mmproj`) and
`asr` (whisper.cpp's whisper-server, one per model) the models of that kind in `client.OTHER_MODELS`: all are
tools/windows/llm/config.yaml, served by llama-swap (a unit test checks it); `tts` the engines of the `voce` service;
`previsione` two baselines that always run plus the pre-trained time-series models of tools/windows/previsione."""

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from smtrading.newsllm import client

TIPI = ("llm", "asr", "tts", "previsione", "visione", "embedding")
CASI_DIR = Path(__file__).parent / "casi"


@dataclass(frozen=True)
class Uso:
    id: str
    nome: str
    idee: tuple[int, ...]
    tipo: str
    controllo: str
    max_secondi: float  # per case (tts: seconds per minute of audio): above it a model is not «consigliato»
    nota_velocita: str = "secondi per caso (mediana)"


USI: tuple[Uso, ...] = (
    Uso("notizie", "Classificazione notizie", (1, 3), "llm",
        "insieme d'oro etichettato a mano (casi/notizie_oro.json): 60% accuratezza di simbolo, tipo, direzione, "
        "importanza + 40% F2 del grave del modello; l'accordo con le schede salvate solo come seconda misura", 4.0),
    Uso("riassunti", "Riassunti per gli agenti e per Sestante", (4, 15, 21, 44), "llm",
        "JSON; numeri solo dall'ingresso; nessun ticker estraneo; italiano; lunghezza", 60.0),
    Uso("documenti", "Comunicati, bilanci, «prima dei conti», articoli", (5, 6, 7, 42), "llm",
        "estrazione di campi con risposta nota", 60.0),
    Uso("call_risultati", "Conference call sui risultati", (8, 43), "llm",
        "estrazione da trascrizioni con risposta nota", 60.0),
    Uso("sentiment", "Umore di forum e social", (9, 38), "llm", "etichette note, accordo %", 15.0),
    Uso("chat", "Chat sui nostri dati", (16,), "llm",
        "risposte esatte da un contesto JSON, rifiuto quando il dato non c'è", 20.0),
    Uso("traduzione", "Notizie tradotte in italiano", (20,), "llm",
        "italiano, termini richiesti, numeri e ticker conservati", 15.0),
    Uso("podcast", "Racconto del podcast e del telegiornale", (1, 2, 18), "llm",
        "frasi accettate dai controlli del podcast al primo tentativo; durata stimata", 120.0),
    Uso("banche_centrali", "Fed e BCE: falco o colomba", (33,), "llm", "etichette note, accordo %", 15.0),
    Uso("dati_macro", "Dati macro rispetto alle attese", (34,), "llm", "etichette note, accordo %", 15.0),
    Uso("internal_dealing", "Internal dealing e soci rilevanti", (35,), "llm", "estrazione con risposta nota", 60.0),
    Uso("legami", "Fornitori, clienti, concorrenti", (36,), "llm", "elenchi noti, F1", 60.0),
    Uso("rumor", "Voci non confermate e pump & dump", (39,), "llm", "etichette note, F1", 15.0),
    Uso("iniezioni", "Istruzioni nascoste nelle notizie", (40,), "llm", "etichette note, F1", 15.0),
    Uso("voce", "Voce (sintesi)", (2, 18, 45), "tts",
        "secondi per minuto di audio; WER andata e ritorno con la trascrizione", 30.0,
        "secondi per minuto di audio (mediana)"),
    Uso("trascrizione", "Trascrizione (Whisper)", (8, 17, 33), "asr", "WER sulle frasi lette dalla voce", 30.0),
    Uso("previsione", "Previsioni da serie storiche", (10,), "previsione",
        "errore a 5 giorni contro l'ingenuo (50 = come l'ingenuo), direzione; walk-forward sulle barre", 10.0),
    Uso("visione", "Secondo parere sui grafici", (19,), "visione",
        "domande su grafici disegnati dalle nostre barre, risposta nota", 30.0),
    Uso("simili", "Archivio intelligente e memoria lunga", (11, 41), "embedding",
        "recall@3 su notizie doppie e decisioni simili note", 5.0),
)
_BY_ID = {u.id: u for u in USI}

# Early stop («fuori range», owner 11/12): after the first STOP_DOPO cases of a use × model the run of that pair stops
# (stato «fermato») when the median seconds per case of cases 2..STOP_DOPO (the first includes loading the model) is
# above the use's limit here, or the mean score of those cases is below STOP_PUNTEGGIO_MIN. Only the LLM uses below;
# the others (voce, trascrizione, visione, simili, previsione) always run to the end. Tunable: one table.
STOP_DOPO = 8
STOP_PUNTEGGIO_MIN = 40.0
STOP_SECONDI: dict[str, float] = {
    "notizie": 20.0, "sentiment": 2.0, "traduzione": 4.0, "rumor": 4.0, "banche_centrali": 6.0, "dati_macro": 6.0,
    "internal_dealing": 6.0, "legami": 6.0, "documenti": 8.0, "call_risultati": 8.0, "iniezioni": 4.0, "chat": 10.0,
    "riassunti": 15.0, "podcast": 15.0,
}

NON_COPERTI: dict[int, str] = {
    12: "backtest in massa: calcolo sulla scheda, non un modello da scegliere",
    13: "strategie ad apprendimento automatico: si addestrano, non si scelgono fra candidati",
    14: "regime di mercato: serve prima uno storico etichettato",
    37: "segnali alternativi: fonti non ancora scelte; la lettura è come «riassunti»",
}

# tts: the `voce` service's engines; previsione: the two baselines (always available) and the pre-trained models of
# the forecasting service (tools/windows/previsione/servizio.py MODELLI; Moirai left out: non-commercial licence and
# uni2ts needs torch<2.5, which has no Blackwell kernels).
TTS = ("kokoro",)
ASR: tuple[str, ...] = tuple(m for m, k in client.OTHER_MODELS.items() if k == "trascrizione")
PREVISIONE_BASE = ("ingenuo", "deriva")
PREVISIONE = (*PREVISIONE_BASE, "chronos-bolt-small", "chronos-bolt-base", "chronos-2", "timesfm-2.5-200m")
# The llama-swap models started with `--mmproj` (images).
VISIONE: tuple[str, ...] = tuple(m for m, k in client.OTHER_MODELS.items() if k == "visione")


def uso(id_: str) -> Uso:
    try:
        return _BY_ID[id_]
    except KeyError:
        raise ValueError(f"uso sconosciuto: {id_} (uno fra {', '.join(_BY_ID)})") from None


def candidati(tipo: str) -> list[str]:
    """The candidate models of a kind, in the order worth evaluating."""
    return {
        "llm": list(client.MODELS),
        "embedding": [m for m, k in client.OTHER_MODELS.items() if k == "embedding"],
        "visione": list(VISIONE),
        "tts": list(TTS),
        "asr": list(ASR),
        "previsione": list(PREVISIONE),
    }[tipo]


def ammesso(u: Uso, modello: str) -> bool:
    """May `modello` be measured on `u`? Any chat model may be tried with images (it answers «non disponibile» when
    it cannot see them)."""
    if u.tipo == "visione":
        return modello in VISIONE or modello in client.MODELS
    return modello in candidati(u.tipo)


def conosciuto(modello: str) -> bool:
    return any(modello in candidati(t) for t in TIPI)


@cache
def _carica(nome: str) -> str:
    return (CASI_DIR / f"{nome}.json").read_text(encoding="utf-8")


def casi(nome: str) -> dict[str, Any]:
    """The fixed test set of a use (a fresh copy)."""
    return json.loads(_carica(nome))
