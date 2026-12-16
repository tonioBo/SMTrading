# Proposta: righe per le istruzioni degli agenti su short, tendenza e costi (applicata)

Applicata il 03/12/2026 (§C23).

Era da approvare da Matteo prima della pubblicazione (ora applicata, vedi sopra): ramo `legame-mercato`, chiesto da Luca il 02/12/2026. Questo file
**non** viene caricato come istruzione (il caricamento prende solo `README.md`, `00-regole-comuni.md`, i file
`NN-<ruolo>.md` e l'appendice): le righe sotto entrano nei file solo dopo il sì, insieme alla messa in linea ad agenti fermi.
Gli strumenti sono già nel catalogo del ramo e funzionano anche senza queste righe; nessuna istruzione, decisione, ordine o
regola degli agenti è stata cambiata.

Strumenti nuovi, tutti in sola lettura e mai bloccanti (descrizione completa in `docs/paperclip-mcp.md`):

- `get_short_check` (dal Sestante, prova T0-bp): semaforo e pericoli (volatilità nel quinto più alto, trimestrale entro
  15 giorni) prima di uno short su azioni USA e UE. Toglie gli short peggiori, non dice che uno short guadagnerà.
- `get_trend_status` (dal Sestante, prove T0-bg e T0-bh): sopra o sotto la media a 200 giorni. Contesto per i lunghi;
  per gli short va al contrario.
- `get_decision_costs` (database di SMTrading): costo LLM/API degli agenti per giorno e per agente accanto alla
  variazione dei portafogli, con il rapporto e il costo annuo al ritmo attuale.
- `get_target_cost_check` (listini dei broker e quotazione): costo di andata e ritorno con lo spread, obiettivo e stop
  divisi per il costo, `below_3x_costs`. Prove T0-r6 e T0-r8.
- `get_bracket_odds` ha in più `cost_bp` (costo per lato in punti base): senza, il Sestante conta 10 pb per lato, alto per
  le grandi azioni USA (circa 1 pb più lo slittamento sul Nasdaq-100, prova T0-k).

**Spazio**: le istruzioni caricate a ogni giro hanno un tetto (`tests/unit/test_agent_docs_appendix.py`). Come per
§C22 (`PROPOSTA-fonti-dati-2.md`, anch'essa da approvare) il testo sta in una sezione nuova dell'appendice, **§C23**, letta
solo quando serve, e nei ruoli c'è solo il rimando. **Non verificato** applicando le righe: prima della pubblicazione va
rifatto il conto dei margini con i test dell'appendice (oggi Risk Manager e Quant Researcher hanno pochi caratteri liberi;
se serve, il rimando va solo nell'appendice). Righe generiche: niente simboli, soglie o portafogli fissi.

## 10 · Appendice (`docs/paperclip-agents/10-appendice.md`)

Sezione nuova, prima di `## §CEO1` (dopo §C22 se approvata):

```
## §C23 · Short, tendenza e costi

Chi rimanda qui può usare `get_short_check`, `get_trend_status`, `get_decision_costs` e
`get_target_cost_check` (sola lettura). Sono informazioni per la tua valutazione, mai un segnale
d'ordine né un permesso; valori e soglie si leggono dalla risposta, mai a memoria.

- `get_short_check` prima di proporre o valutare uno short su azioni USA o UE (crypto e forex:
  non provato, l'errore è normale). Scrivi `light` e i `dangers` accesi nella proposta o nella
  valutazione. `red`/`yellow` = uno o due pericoli della prova T0-bp: pesali nella dimensione e
  nello stop. `green` non vuol dire sicuro.
- `get_trend_status` come contesto delle posizioni lunghe (soprattutto sull'indice del mercato):
  scrivi `above_200d`, `distance_pct` e `crosses_last_year`. Mai per gli short (lì va al contrario)
  e mai da solo per entrare o uscire: non protegge nei crolli rapidi.
- `get_target_cost_check` prima di proporre una regola automatica o un obiettivo stretto: scrivi
  `round_trip_cost_pct`, `target_over_cost` e `below_3x_costs`. Con `below_3x_costs: true`
  dillo nella proposta; il costo vero è più alto (slittamento non contato).
- `get_bracket_odds` con `cost_bp`: se conosci il costo per lato dello strumento (per esempio da
  `get_target_cost_check`: commissione + metà dello spread, in punti base), passalo; senza, il
  risultato atteso conta 10 pb per lato.
- `get_decision_costs` (CEO e Performance Auditor): una volta al giorno o nel report periodico,
  scrivi costo, risultato e `cost_usd_per_eur_result` senza commenti di parte: sono numeri neutri.
- Strumento in errore (`PROVIDER_UNAVAILABLE`): scrivilo e prosegui senza.
```

## 02 · Portfolio Manager (`docs/paperclip-agents/02-portfolio-manager.md`)

Nell'elenco «Tool:», in coda:

```
`get_short_check`, `get_trend_status`, `get_target_cost_check`,
```

Nella preparazione di una proposta, in coda ai controlli:

```
   Short: `get_short_check`; lunghi: contesto `get_trend_status`; regole e obiettivi stretti:
   `get_target_cost_check` → §C23.
```

## 03 · Risk Manager (`docs/paperclip-agents/03-risk-manager.md`)

Nella valutazione degli short (punto con «short solo «short tattico» approvato dal CEO»), in coda:

```
   Prima di uno short: `get_short_check`, scrivi `light` e pericoli accesi → §C23.
```

E nella valutazione di una regola automatica o di un bracket:

```
   Costi: `get_target_cost_check` (e `cost_bp` in `get_bracket_odds`) → §C23.
```

## 01 · CEO (`docs/paperclip-agents/01-ceo.md`)

Nell'elenco «Tool:», in coda:

```
`get_decision_costs` (→ §C23),
```

## 08 · Performance Auditor (`docs/paperclip-agents/08-performance-auditor.md`)

Nel report periodico, in coda alle misure:

```
- Costo delle decisioni: `get_decision_costs` (costo, risultato, rapporto, costo annuo) → §C23.
```

## Ruoli senza righe nuove

- **Market Analyst**: può citare `get_trend_status` nell'analisi; se servirà, una riga «→ §C23».
- **Quant Researcher**: pochi caratteri di margine; `get_target_cost_check` è utile prima di proporre parametri di una
  regola, da aggiungere solo se si libera spazio.
- **Execution Supervisor, News Analyst, Notifier**: non decidono ingressi né regole.
