# Esame finale uguale per tutti (proposta E3): progetto

Stato: **BOZZA, da approvare da Matteo**. Nessuno sviluppo prima del suo ok (da martedì 15/12). Chiesto il 12/12 alle 23:35.

## Perché

Oggi una strategia può sembrare buona solo perché è stata scelta guardando gli stessi prezzi su cui la giudichiamo.

- **Ricerca notturna:** la scelta dei parametri legge tutta la storia. I controlli a finestre giudicano il *modo di
  scegliere*, non i parametri finali: nessun periodo resta davvero mai visto.
- **Sperimentatore:** nasconde già gli ultimi 365 giorni (`lab/runner.py`) e li usa una volta per ogni codice. Ma
  - la data scorre con il calendario: ogni giorno un giorno dell'esame passa allo sviluppo;
  - un codice cambiato di poco è un codice nuovo, con diritto a un altro esame sullo stesso anno;
  - non c'è un esito «passato / bocciato»: i numeri li pesa il CEO.

## Cosa vogliamo

1. Lo **stesso periodo chiuso** e le **stesse regole** per ricerca notturna e Sperimentatore.
2. Nessuno vede quel periodo prima dell'esame: né la scelta dei parametri, né le finestre, né il calcolo contro la
   fortuna, né i rapporti agli agenti.
3. **Una volta sola** per ogni idea, con ogni esame registrato e contato.
4. Un esito chiaro, deciso dalle regole e non da un agente.

## Cosa NON cambia

Limiti di rischio, permessi, i 20 + 20 giorni di prova dal vivo e il sì di Matteo con l'importo per i conti reali.
L'esame può solo **togliere** strategie, mai farne passare una che oggi si fermerebbe.

## Come funziona

**Il periodo chiuso.** Una data di blocco fissa, uguale per tutti: l'esame è l'anno di borsa (252 giorni) prima di
quella data. Si sposta in avanti di tre mesi ogni trimestre, non ogni giorno. I prezzi *dopo* la data di blocco non si usano nello
sviluppo: li userà l'esame successivo.

```
2014 ───────────── sviluppo ───────────── dic 2025 │── esame: 252 giorni ──│ blocco
ricerca, finestre, fortuna, rapporti                  una volta sola           poi 20+20 giorni dal vivo
```

**Chi ci arriva.** Solo chi ha superato tutti i controlli di oggi, rifatti sullo sviluppo. L'esame parte da solo, con i parametri
congelati, gli stessi costi e lo stesso motore di prova.

**Le regole.** Passa chi le rispetta tutte:

| Regola | Valore proposto |
|---|---|
| Guadagno netto | sopra zero |
| Rendimento/rischio (Sharpe) | almeno 0,5 |
| Calo massimo | entro il 15% (come oggi) |
| Operazioni chiuse | almeno 10 |
| Messa a punto | Sharpe non inferiore all'originale nello stesso anno |

Il confronto con compra-e-tieni si mostra ma non boccia: in un solo anno dipende troppo dall'andamento della borsa. Resta
obbligatorio sulla storia lunga, come oggi.

Con meno di 10 operazioni l'esito è «non giudicabile»: niente portafoglio di prova, si riprova al blocco successivo.

**Quanto vale davvero.** Un anno è poco e l'esame non *dimostra* che una strategia è buona: toglie una parte delle fortunate.
Stima con rendimenti normali e indipendenti, errore dello Sharpe annuo circa 1:

| Strategia | Passa con «sopra zero» | Passa con «almeno 0,5» |
|---|---|---|
| Nessuna abilità (Sharpe vero 0) | 50% | 31% |
| Discreta (Sharpe vero 1) | 84% | 69% |
| Molto buona (Sharpe vero 1,5) | 93% | 84% |

Perciò restano necessari i controlli prima e la prova dal vivo dopo. Alzare la soglia scarta più fortunate, ma anche più buone.

**Una volta sola.** Nuova tabella `esami_finali`: idea, blocco, parametri, numeri, esito, data.
- Ricerca: un esame per famiglia e per blocco. Se bocciata, la famiglia resta ferma fino al blocco successivo (oggi 30 giorni).
- Sperimentatore: un esame per strategia e per blocco. Una strategia che ne modifica un'altra va dichiarata e conta
  come la stessa idea; se è quasi uguale (segnali correlati oltre 0,8) lo decide il programma.
- Il rapporto dice sempre quanti esami sono stati fatti su quel periodo: «3 promosse su 14».
- Se l'esame si interrompe per un guasto nostro prima di dare numeri, non conta.

**Cosa vedono gli agenti.** Prima: niente di quell'anno da questi strumenti. Dopo: solo l'esito e la regola mancata, non i
prezzi né le operazioni, altrimenti la prossima idea nascerebbe già istruita sull'esame.

## Limiti da dire apertamente

- I titoli dei nostri portafogli sono stati scelti conoscendo quest'anno: l'esame non toglie questo vantaggio. Serve la
  proposta E4 (titoli estranei) e l'elenco più ampio (E7).
- Le strategie già approvate sono state scelte anche con i dati dell'ultimo anno: per le loro messe a punto il primo
  esame è meno severo di quanto sembri.
- Gli agenti leggono notizie e prezzi recenti per lavorare: non possiamo far loro dimenticare l'anno.

## RIC-1

È stata scelta vedendo anche l'ultimo anno, quindi un esame sui suoi parametri di oggi **non sarebbe pulito**. Si rifà la
ricerca della sua famiglia (STR-405) solo sullo sviluppo:
- se la famiglia non supera i controlli (con 12 anni di storia oggi è così), RIC-1 si ferma e il suo portafoglio
  simulato si chiude;
- se li supera, va all'esame la versione scelta allora, con un riferimento nuovo.

## Modi valutati

| Modo | Pro | Contro |
|---|---|---|
| **A. Periodo chiuso comune, a trimestri** (consigliato) | uguale per tutti, semplice da spiegare, niente perdite quotidiane | un anno in meno per sviluppare; un anno dice poco |
| B. Nessun periodo chiuso, solo prova dal vivo più lunga | dati davvero nuovi | mesi per ogni idea, pochi posti in prova |
| C. Più esami su periodi diversi (2008, 2020, 2022) | più informazione | quei periodi li ha già visti lo sviluppo: è la proposta E5, utile ma diversa |

## Da decidere (Matteo)

1. **Sperimentatore:** chi non passa l'esame può comunque andare in prova se il CEO lo vuole? Proposta: **no**. Toglie al CEO
   una scelta che oggi ha, quindi serve il tuo ok.
2. **Severità:** Sharpe almeno 0,5 (consigliato) oppure basta un guadagno sopra zero.
3. **RIC-1:** continuare la prova simulata finché la famiglia non è rifatta (consigliato: è solo simulata) o fermarla subito.

## Verifiche

- Un prezzo alterato dentro il periodo chiuso non cambia **nessun** numero prima dell'esame, per tutti e due i percorsi.
- Secondo esame sulla stessa idea e sullo stesso blocco: rifiutato, anche con due richieste insieme.
- Guasto a metà: l'esame non risulta usato. Cambio di trimestre: nessun giorno è insieme sviluppo ed esame.
- Nessuno strumento degli agenti restituisce dati del periodo chiuso provenienti dalle prove.

Lavoro stimato: circa una giornata con i test, una tabella nuova, descrizioni degli strumenti e istruzioni dello Sperimentatore da aggiornare.
