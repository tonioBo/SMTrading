# Proposta: righe per le istruzioni degli agenti sulle nuove fonti di dati (fasi 2 e 3) (applicata)

Applicata: le righe sono nelle istruzioni dei ruoli e nell'appendice dal 01/12/2026. Il testo sotto resta come storico.

Da approvare da Matteo prima della pubblicazione (spec `docs/superpowers/specs/2026-12-01-smtrading-nuove-fonti-dati-design.md`).
Questo file **non** viene caricato come istruzione (il caricamento prende solo `README.md`, `00-regole-comuni.md`, i file
`NN-<ruolo>.md` e l'appendice): le righe sotto entrano nei file solo dopo il sì, insieme alla messa in linea ad agenti fermi.

Strumenti nuovi, in sola lettura: `get_sentiment` (indice Fear & Greed delle cripto, volume allo scoperto FINRA dei titoli
USA, posizioni CFTC sui futures, storico del VIX) e `get_news_world` (notizie mondiali GDELT con tono). `get_macro` con
`region` `euro` ha in più la sezione Eurostat (inflazione, PIL, disoccupazione di DE/IT/FR e area euro): nessuna riga
nuova, le istruzioni attuali su `get_macro` restano valide.

**Spazio**: le istruzioni caricate a ogni giro hanno un tetto (`tests/unit/test_agent_docs_appendix.py`, 45% di prima).
Margine oggi: Risk Manager 8 caratteri, Quant Researcher 7, Market Analyst 104. Per questo il testo sta in una sezione
nuova dell'appendice (**§C22**, letta solo quando serve) e nei ruoli c'è solo il rimando. Verificato applicando le righe:
i test dell'appendice passano (margine dopo: RM 3, MA 54, PM 987, NA 1782). Righe generiche: niente simboli, soglie o
portafogli fissi.

## 10 · Appendice (`docs/paperclip-agents/10-appendice.md`)

Sezione nuova, prima di `## §CEO1`:

```
## §C22 · Umore del mercato e notizie mondiali

Chi rimanda qui può usare `get_sentiment` e `get_news_world` (sola lettura). Sono contesto per
il rischio, mai un segnale d'ordine da soli; valori e soglie si leggono dalla risposta, mai a
memoria. Ogni sezione ha `attribution`: se usi il dato in un report o in una decisione, cita la fonte.

- `get_sentiment` una volta per ciclo, non per simbolo, con `parts` solo per ciò che serve:
  - `fear_greed`: per gli strumenti cripto; scrivi valore, classificazione e variazione.
  - `vix`: il nervosismo del mercato USA; un `range.percentile` alto va nei rischi di azioni ed ETF.
  - `positioning` (CFTC, settimanale, dato del martedì): posizioni nette degli speculatori su cambi,
    oro, petrolio, S&P 500 e titolo USA a 10 anni; solo se lo strumento è legato a quei mercati.
  - `short_volume` con `symbol` (solo titoli USA): `short_ratio` dei giorni recenti rispetto a
    `average_short_ratio`; non sono le posizioni allo scoperto aperte.
- `get_news_world` per i temi che `get_news` non copre (un paese, una banca centrale, una materia
  prima, una società estera): `query` breve, pochi giorni. `tone` è il tono medio della copertura
  (sotto 0 = negativo): riportalo con le notizie lette, mai da solo. Una ricerca ogni 5 secondi al
  massimo: poche ricerche mirate per ciclo.
- Dove usarli: PM nei rischi della proposta; RM nella valutazione, prima dell'uscita prevista; MA
  nell'analisi accanto a `get_macro`; NA nell'agenda e nella sorveglianza.
- Una sezione con `status` diverso da `ok`, o lo strumento in errore: scrivilo e prosegui senza.
```

## 02 · Portfolio Manager (`docs/paperclip-agents/02-portfolio-manager.md`)

Nell'elenco «Tool:», dopo `get_macro`:

```
`get_sentiment`, `get_news_world`,
```

Al punto 8 «Eventi societari», in coda:

```
   Umore del mercato e notizie mondiali → §C22.
```

## 03 · Risk Manager (`docs/paperclip-agents/03-risk-manager.md`)

Il punto 8-bis diventa (stesso senso, con il rimando; l'elenco «Tool:» non cambia per lo spazio: il rimando a §C22 vale
come permesso):

```
8-bis. `get_economic_calendar` `high` fino all'uscita: scrivi i dati → §C22.
```

## 05 · Market Analyst (`docs/paperclip-agents/05-market-analyst.md`)

Nell'analisi, dopo la riga su `get_economic_calendar`:

```
   - Umore del mercato e notizie mondiali → §C22.
```

## 06 · News Analyst (`docs/paperclip-agents/06-news-analyst.md`)

Nei «Tool consentiti», la riga «Notizie ed eventi» diventa:

```
- Notizie ed eventi: `get_news`, `get_earnings_calendar`, `get_dividends`, `get_fundamentals`,
  `get_news_world`, `get_sentiment` (→ §C22)
```

Nella scansione pre-mercato, il punto 4 diventa:

```
4. Web: agenda macro del giorno (banche centrali, inflazione, lavoro USA/UE), con fonte;
   `get_news_world` sui temi del giorno che `get_news` non copre.
```

## Ruoli senza righe nuove

- **Quant Researcher**: 7 caratteri di margine; il sentiment è contesto del giorno, non uno storico per i backtest.
- **CEO, Execution Supervisor, Performance Auditor, Notifier**: non decidono ingressi; se servirà, una riga «→ §C22».
- Le righe della fase 1 per News Analyst e Quant Researcher (`PROPOSTA-fonti-dati.md`) non sono ancora nei file: se
  approvate insieme a queste, per il Quant Researcher serve prima liberare spazio.
