# Nuove fonti di dati gratuite per gli agenti — progetto

Data: 01/12/2026 · Richiesta di Matteo (30/11: «verifica se possiamo aggiungere altri connettori, fammi le
proposte e ti dico sì/no»; scelte: **nuove fonti di dati**, **solo gratuite**). Ricerca del 30/11 (fonti
verificate sul web) e risposta di Matteo: **sì a tutte** le gratuite proposte.

## Cosa (in tre fasi, ognuna in linea quando pronta)

1. **Fase 1 — calendario e quadro economico**
   - Calendario economico della settimana (ForexFactory, file JSON pubblico non ufficiale): evento, valuta, ora,
     importanza bassa/media/alta, previsto, precedente. Letto al massimo una volta l'ora, tenuto in memoria; se
     sparisce, lo strumento risponde «non disponibile» senza bloccare altro.
   - SEC EDGAR (API ufficiale USA, senza chiave, intestazione con nome e contatto generico del progetto, mai dati
     personali): ultimi documenti di una società (8-K, 10-Q, 10-K, Form 4) con data e tipo; numeri di bilancio
     principali dai dati strutturati.
   - FRED (Fed di St. Louis, chiave gratuita in `.env`, `SMT_FRED_API_KEY`; senza chiave lo strumento dice
     «non configurato»): un elenco fisso e generico di serie (tassi, curva, inflazione, disoccupazione, spread
     del credito, VIX) con ultimo valore, data e variazione; escluse le serie con diritti di terzi; frase
     d'obbligo «non approvato dalla Fed» nella risposta.
   - BCE (Data Portal, senza chiave): tassi ufficiali, €STR, rendimenti dei titoli di Stato dell'area euro e
     spread principali, inflazione armonizzata.
2. **Fase 2 — sentiment e scoperto**: indice Fear & Greed delle cripto (alternative.me, con citazione
   obbligatoria); volume giornaliero allo scoperto FINRA (Reg SHO) per i titoli USA.
3. **Fase 3 — contesto**: Eurostat (inflazione, PIL, disoccupazione per paese), CFTC Commitments of Traders
   (posizioni settimanali sui futures di cambi, oro, petrolio, indici), GDELT (notizie mondiali con tono, per il
   News Analyst), storico del VIX (Cboe).

## Come

- Ogni fonte è un connettore di SMTrading (pagina Connettori, stato, limiti di chiamata, errori) e i dati
  arrivano agli agenti con **strumenti MCP in sola lettura** (pochi strumenti raggruppati, es.
  `get_economic_calendar`, `get_company_filings`, `get_macro`, `get_sentiment`), cache e limiti rispettosi
  dei termini d'uso di ciascuna fonte.
- Nessuno strumento manda ordini. Fiume dei flussi: ogni fonte nuova compare nella mappa. Roadmap aggiornata.
- **Istruzioni degli agenti**: righe generiche su quando usarle (es. Risk Manager prima di dati «alta
  importanza»); vanno **approvate da Matteo** prima della pubblicazione.
- Messa in linea ad agenti fermi; il catalogo degli strumenti cambia (sessioni degli agenti ripartono da sole).

## Vincoli

Solo fonti gratuite; termini d'uso rispettati (citazioni, intestazioni, limiti); nessun segreto in chat, log o
risposte; nessun dato personale nelle richieste esterne.
