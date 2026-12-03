# Gemelli senza agenti — progetto

Data: 29/11/2026 · Richiesta di Matteo («ha senso attivare anche altre campagne per testare di più?») e scelte
(risposte a scelta multipla): prove **senza agenti**; **un gemello per ciascun portafoglio della campagna**;
partenza **appena pronti**, fino al 22/12 come la campagna.

## Perché

Capire quanto valgono le strategie da sole rispetto alle decisioni degli agenti, senza spendere in agenti e
senza toccare la campagna. Se il gemello fa meglio dell'originale, gli agenti tolgono valore (tempi, scelte,
dimensioni); se fa peggio, lo aggiungono. È anche un dato nuovo per Neurograph (oggi Sestante) (parte 3, «quanto vale ogni
agente»).

## Cosa

- Per ognuno dei portafogli della campagna (oggi Alpaca/AGG, eToro/PRU, Moderato/MOD) un **gemello**: stesso
  capitale iniziale e valuta dell'originale, **broker simulato**, **nascosto**, **fuori dai totali** e
  dall'obiettivo «Mensile +5%», nessun agente con accesso, nessun accesso MCP.
- Il gemello esegue **da solo**, ogni giorno di borsa, le **strategie approvate dal CEO per il suo
  originale** (fonte: le decisioni `strategy` del CEO, come la pagina Strategie e `signals.service`), con le
  **stesse regole d'ingresso e d'uscita del backtester** (stessi indicatori, soglie, stop, durata) sulle barre
  giornaliere chiuse; gli ordini partono alla seduta successiva come nel backtest.
- **Dimensioni**: come nel backtester per quella strategia, entro i limiti di rischio del profilo
  dell'originale (stessa esposizione massima, stesso numero di posizioni). Commissioni simulate con le regole
  di commissione dell'originale, così il confronto è al netto dei costi.
- **Cambi di strategia**: una nuova approvazione, modifica, sospensione o revoca del CEO sull'originale vale per
  il gemello dal giorno di borsa successivo; le posizioni di una strategia sospesa o revocata si chiudono alla
  seduta successiva.
- **Confronto**: nel portale, pagina della campagna e schermata TV «Andamento della campagna», ogni portafoglio
  accanto al suo gemello (valore e variazione dall'inizio); nella pagella settimanale una riga «agenti contro
  regole» per portafoglio.
- **Neurograph**: ordini ed esecuzioni dei gemelli nell'invio notturno con `ambito` dedicato
  (`gemello_senza_agenti`).
- **Fiume dei flussi**: il percorso «strategie approvate → gemelli → broker simulato» compare nella mappa.
- **Roadmap**: voce dedicata.

## Vincoli

- Nessuna decisione di trading presa da Claude: il gemello applica solo regole già approvate dal CEO.
- Solo simulato, mai denaro reale; nessun agente coinvolto, nessun costo Paperclip.
- Nessun effetto sulla campagna: totali, obiettivo, riepiloghi e pagella della campagna restano come oggi
  (i gemelli compaiono solo nel confronto).
- Messa in linea con gli agenti fermi, backup prima.

## Lasciato a chi costruisce

Orario del calcolo giornaliero per mercato (dopo la chiusura di ciascuna borsa), riuso del motore del
backtester per le regole, forma della tabella di confronto.
