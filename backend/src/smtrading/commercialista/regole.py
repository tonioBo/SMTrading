"""Righi, codici e fonti dei modelli, uno per anno d'imposta, e i punti aperti per il commercialista.

Ogni fonte è stata riletta il 19/12/2026 sulle istruzioni ufficiali dell'Agenzia delle Entrate: «730» = istruzioni del
730/2026, «Redditi PF fasc. 2» = istruzioni di Redditi Persone Fisiche 2026, fascicolo 2. Quando escono i modelli di un
anno si aggiunge una voce a `MODELLI`; fino ad allora si usa l'ultima e il fascicolo lo dice."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Domanda:
    testo: str
    regola: str  # quella usata intanto nei conti


@dataclass(frozen=True)
class Modello:
    anno: int  # dei redditi
    righi: dict[str, dict[str, str]]
    f24: dict[str, str]
    codice_deposito: str
    regole: tuple[tuple[str, str], ...]
    da_ricontrollare: bool = False

    @property
    def anno_modello(self) -> int:
        return self.anno + 1


_2025 = Modello(
    anno=2025,
    righi={
        "730": {"azioni": "T11", "perdite_prima": "T13", "capitale": "M31", "altri": "D2", "estero": "W", "quadro": "T"},
        "Redditi PF": {"azioni": "RT11", "perdite_prima": "RT13", "capitale": "RM31", "altri": "RL2", "estero": "RW",
                       "quadro": "RT"},
    },
    # 1242: Redditi PF fasc. 2 pag. 64 e 730-3 rigo 516; 1100: 730-3 rigo 527; 4043: pag. 53 e 730-3 rigo 513
    f24={"azioni": "1100", "capitale": "1242", "ivafe": "4043"},
    codice_deposito="20",  # «conto deposito titoli all'estero»: Redditi PF fasc. 2 pag. 66; 730 tabella 19, pag. 156
    regole=(
        ("Costo con commissioni", "Redditi PF fasc. 2 pag. 31, art. 68 TUIR; 730 pag. 126"),
        ("LIFO per titoli non partecipativi e quadro RW", "Redditi PF fasc. 2 pag. 31 e 51"),
        ("Cambio del giorno, o del giorno prima più vicino", "730 pag. 16; per gli ETF Redditi PF fasc. 2 pag. 21"),
        ("Azioni in T11 / RT11, imposta 26%", "730 pag. 127; Redditi PF fasc. 2 pag. 34 e 40"),
        ("Perdite usabili nei 4 anni dopo", "Redditi PF fasc. 2 pag. 32 e 39; 730 pag. 131"),
        ("ETF UCITS: guadagni in M31 / RM31 lettera B, perdite in T11 / RT11",
         "730 pag. 122, 139 e 141; Redditi PF fasc. 2 pag. 21 e 32"),
        ("Dividendi esteri al lordo, lettera H", "730 pag. 122 e 141; Redditi PF fasc. 2 pag. 22"),
        ("Quadro RW: cambio medio mensile, valore a fine anno o a fine possesso",
         "Redditi PF fasc. 2 pag. 51; 730 pag. 117"),
        ("IVAFE 0,20%; liquidità sotto 5.000 € medi: niente", "Redditi PF fasc. 2 pag. 52"),
        ("F24: 1100 guadagni, 1242 dividendi ed ETF, 4043 IVAFE",
         "Redditi PF fasc. 2 pag. 31, 53 e 64; 730-3 righi 513, 516 e 527"),
    ),
)
MODELLI = {_2025.anno: _2025}


def modello(anno: int) -> Modello:
    """I modelli per i redditi di `anno`, o gli ultimi usciti prima, segnati da ricontrollare."""
    if anno in MODELLI:
        return MODELLI[anno]
    ultimo = MODELLI[max((a for a in MODELLI if a < anno), default=min(MODELLI))]
    return Modello(ultimo.anno, ultimo.righi, ultimo.f24, ultimo.codice_deposito, ultimo.regole, da_ricontrollare=True)


DOMANDE = (
    Domanda("Azioni: il criterio LIFO vale anche per le azioni? Le istruzioni lo scrivono per i titoli non partecipativi "
            "e per il quadro RW.",
            "LIFO: l'ultimo comprato è il primo venduto, anche per le azioni."),
    Domanda("Cambio: giorno dell'ordine (usato qui) o giorno del regolamento (1–2 giorni dopo)?",
            "Cambio BCE del giorno dell'ordine."),
    Domanda("Azioni quotate in euro su conto in dollari (eToro): costo al prezzo in euro (usato qui) o dollari spesi al "
            "cambio BCE?",
            "Prezzo in euro; solo le commissioni passano dai dollari."),
    Domanda("ETF USA non UCITS (SPY): guadagni nel quadro D2 / RL2 codice 4 e perdite in T11 / RT11 (usato qui)?",
            "Guadagni in D2 / RL2 codice 4, perdite in T11 / RT11."),
    Domanda("Quadro W / RW: un rigo unico per i titoli con codice 20, oppure codice 2 per Stato della società?",
            "Un rigo unico con codice 20 e lo Stato del broker."),
    Domanda("Più acquisti e vendite nell'anno: i valori del rigo sono la somma dei lotti (usato qui) o il valore del conto "
            "a inizio e fine?",
            "Somma dei lotti."),
    Domanda("La liquidità presso il broker va trattata come conto corrente (codice 1)? Va indicata anche sotto 15.000 €?",
            "Conto corrente, codice 1, indicata sempre."),
    Domanda("Dividendi USA: si può recuperare la ritenuta estera? Le istruzioni chiedono il lordo ed escludono la "
            "tassazione ordinaria.",
            "Dividendo lordo e nessun recupero della ritenuta."),
    Domanda("Quadro W / RW: il cambio medio di quale mese? Qui quello dell'ultimo mese, anche per i titoli già venduti.",
            "Titoli: il cambio medio dell'ultimo mese del fascicolo (dicembre ad anno chiuso); il valore iniziale di quelli "
            "già posseduti a Capodanno usa il dicembre prima. Liquidità iniziale: il mese di apertura."),
    Domanda("ETF USA, colonna 14 del quadro W / RW: quale codice? Qui 1, ma il 730 lo scrive per il rigo D4, non D2.",
            "Codice 1, oppure 4 se ci sono più quadri (istruzioni 730 pag. 118)."),
)
