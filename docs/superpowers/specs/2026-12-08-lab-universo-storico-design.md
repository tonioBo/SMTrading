# Laboratorio: titoli scelti con i dati di allora e più storico nei dati

Data: 08/12/2026. Stato: **proposta da approvare** (nessun codice scritto, produzione non toccata).
Riguarda lo Sperimentatore (spec `2026-12-05-strategie-sperimentali-design.md`). Numeri letti dal database
di produzione l'08/12, in sola lettura.

## Cosa c'è oggi (in breve)

- **Barre giornaliere**: 3.323 azioni USA (NYSE/NASDAQ), tutte con volume. Partenze: ~1.380 titoli hanno
  dati prima del 2012; 697 titoli partono dal **04/01/2016** solo perché lì comincia Alpaca (es. AVGO,
  SPY), non perché non esistessero prima. Prima del 2016 il «mercato» del database è quindi incompleto.
- **Anagrafica** (`instruments`): solo i titoli di oggi. Inattivi: 5 cripto, nessuna azione. Settore e
  industria sì (4.333 su 4.891), **niente capitalizzazione**, appartenenza agli indici (SP500, NDX, DAX…)
  **solo quella di oggi**. SIVB o FRC (fallite nel 2023) non ci sono: il database contiene solo i
  sopravvissuti.
- **Fondamentali**: solo quelli di adesso (Yahoo/Finnhub, tenuti 12 ore in Redis), nessuna tabella. La
  «raccolta» ne manda una copia a Sestante quando vengono letti: copertura casuale, non una serie.
- **Sestante**: le risposte di `get_forecast`, `get_regime` ecc. **non vengono salvate**; `mcp_audit_log`
  tiene solo le domande (dal 03/12).
- **Notizie**: `news_items` ~4.150, data in cui le abbiamo viste (`first_seen_at`) solo dal **04/12/2026**.
  **Sentiment**: VIX, Fear & Greed, CFTC da poche settimane. **Previsioni** (Polymarket): dal 04/12/2026.
- **Gabbia**: riceve una lista fissa di ≤ 50 simboli; prova anti-sbirciata sui tagli di data; gli ultimi
  365 giorni sono la prova finale.

## A) «Titoli scelti con i dati di allora»

Il problema di LAB-6 (NVDA/META/AVGO/LLY dal 2012, +513 %) è che la **lista** l'ha scritta chi sa già come
è andata. La prova anti-sbirciata controlla il codice, non la lista.

**A1. Universo a regola, calcolato da SMTrading (consigliata).** Al posto della lista, l'agente dichiara una
regola, es. `{"regola": "piu_scambiati", "mercato": "US", "n": 50, "finestra_giorni": 60,
"ribilancio": "annuale"}`: ai primi del periodo e a ogni ribilancio SMTrading prende i titoli con il
maggior controvalore medio (prezzo × volume) nei 60 giorni **prima** di quella data, solo con barre fino a
quel giorno. La gabbia riceve un file in più (`universe.parquet`: giorno, simbolo, rango) e le barre
dell'unione dei titoli (tetto da alzare: es. 300 nell'unione, al posto dei 50). Un segnale `buy` per un
titolo fuori dall'universo di quel giorno è ignorato; chi esce dall'universo viene venduto. La prova
anti-sbirciata copre anche la scelta: ad ogni taglio il file dell'universo è tagliato come i dati, e
l'universo è calcolato da SMTrading, non dall'agente. Altre regole utili in seguito: «prezzo > 5 $»,
«almeno N giorni di storia», per settore (il settore però è quello di oggi).
Dimensione: **2–3 giorni** di lavoro di un agente (dichiarazione, calcolo, file, simulatore, istruzioni).

**A2. In più: nomi coperti nella gabbia.** I simboli arrivano al codice come `T0001`, `T0002`… e tornano
veri solo dopo. Così il codice non può favorire «NVDA» per nome nemmeno di nascosto (es. `if sym ==
"NVDA"`), cosa che la prova sui tagli non vede. Costo: l'agente non ragiona più per nome dentro il codice
(fuori, con gli strumenti MCP, sì). **+1 giorno.** Consigliata insieme ad A1.

**A3. Chiudere il buco dei sopravvissuti.** A1 toglie la scelta col senno di poi, **non** i titoli morti:
il bacino resta quello dei vivi di oggi, quindi i risultati restano un po' ottimisti (meno per i titoli
grandi e liquidi, che falliscono più di rado). Strade:
- Alpaca: elenca anche i titoli inattivi e dovrebbe avere le loro barre dal 2016. **Da verificare con una
  prova** (½ giorno); se funziona, scarico dei delistati 2016→oggi **2–3 giorni**.
- Yahoo: per i titoli tolti dal listino di solito non dà più nulla. Non affidabile.
- Dati a pagamento senza sopravvissuti (es. Norgate, Sharadar su Nasdaq Data Link): titoli morti e
  composizione storica degli indici. Prezzo da verificare; integrazione **3–5 giorni**.

Proposta per A3: provare Alpaca; fino ad allora le prove con universo a regola partono **dal 2016** (prima
il bacino è incompleto, vedi sopra) e la pagina del risultato dice in chiaro «senza titoli delistati».

## B) Più storico nei dati

Regola del laboratorio: almeno 3 anni di sviluppo prima dei 12 mesi della prova finale, quindi un dato
raccolto da oggi diventa usabile da **dicembre 2030**, a meno di ricostruirne lo storico.

| Fonte | Ricostruibile all'indietro? | Strada consigliata | Usabile da | Lavoro |
|---|---|---|---|---|
| Fondamentali USA | **Sì**, da SEC EDGAR (XBRL «companyfacts»: ogni valore con la data di deposito, dal ~2009, anche per società sparite; il connettore SEC c'è già) | Tabella fondamentali «per data di deposito»: ricavi, utili, azioni in circolazione → anche **capitalizzazione di allora** (= azioni × prezzo), utile anche ad A1 | subito dopo lo scarico | 3–4 g |
| Fondamentali UE / multipli Yahoo | No | Istantanea giornaliera da oggi (capitalizzazione, P/E, rendimento) | 12/2030 | 1 g |
| Sestante (forecast, regime, tendenza…) | Solo se Sestante ricalcola «come se fosse stato quel giorno»: possibile, ma ottimista (i modelli sono stati scelti nel 2026) | Istantanea giornaliera dopo la chiusura per un insieme fisso (es. i 300 più scambiati), salvata con l'ora della risposta | 12/2030 (prima solo come prova vista, non come criterio) | 1–2 g |
| Notizie | In parte: Alpaca/Benzinga ha titoli con simboli dal 2015; GDELT ha il tono dal 2015 | Scarico storico Alpaca + tono GDELT, con data «nota» = data di pubblicazione (dichiarato all'agente) | dopo lo scarico | 2–3 g |
| Sentiment | Sì: VIX dal 1990, CFTC dal 1986, Fear & Greed CNN dal ~2011 | Scarico dello storico nelle serie esistenti | dopo lo scarico | 1–2 g |
| Previsioni (Polymarket/Kalshi) | Poco: mercati recenti e radi | Continuare a raccogliere; niente scarico | 12/2030 | 0 |

**Il minimo da fare subito** (2–3 giorni): un lavoro notturno che salva ogni giorno (1) i fondamentali
Yahoo dei titoli del catalogo e (2) le risposte di `get_forecast`/`get_regime`/`get_trend_status` per un
insieme fisso, in tabelle nuove con la data di raccolta. Costa poco e ogni giorno che passa è storico in
più; se rimandiamo, il 2030 slitta. Poi, in ordine: EDGAR (dà subito anni di dati veri e la
capitalizzazione per A1), sentiment, notizie.

## Raccomandazione complessiva

1. A1 + A2 (3–4 giorni) e prova Alpaca per i delistati (½ giorno).
2. Istantanee giornaliere da oggi (2–3 giorni).
3. Fondamentali EDGAR (3–4 giorni), poi sentiment e notizie storiche (3–5 giorni).
4. La lista fissa di simboli resta possibile, ma il risultato porta l'avviso «titoli scelti a mano: può
   contenere il senno di poi» e non conta per la promozione.

## Domande per Matteo

1. Va bene che con l'universo a regola le prove partano dal 2016 finché non abbiamo i delistati? E la lista
   fissa: la teniamo con l'avviso o la togliamo del tutto?
2. Spendere per dati senza sopravvissuti (Norgate/Sharadar)? Se sì, con che tetto annuo?
3. Solo azioni USA all'inizio, o anche UE (meno storia, volumi in euro)?
4. Nomi coperti nella gabbia (A2): d'accordo?
5. Istantanee di Sestante: quante chiamate al giorno accettiamo (es. 300 titoli × 3 strumenti)? Serve
   chiederlo a Neurograph, e il messaggio lo approvi tu prima che parta. Chiediamo anche se può
   ricalcolare le risposte passate, sapendo che sarebbero ottimiste?
6. La regola dei 3 anni + 12 mesi vale anche per i dati «nuovi» (fondamentali Yahoo, Sestante,
   previsioni), che così servono solo dal 2030, oppure li ammettiamo prima solo come prova vista, senza
   peso per la promozione?
7. Scarichi storici (EDGAR, notizie Alpaca, GDELT): va bene usarli per le prove, nei limiti delle
   condizioni d'uso dei fornitori?
