# Usi della nuova scheda video (RTX 5060 Ti 16 GB): idee raccolte il 09/12/2026

Matteo, 09/12: «annotati tutto ma vorrei di più se fosse possibile, è un bell'investimento che va sfruttato».
Oggi: Radeon RX 580 4 GB (Vulkan), Qwen3-4B per le notizie, voce Kokoro sul processore. Con 16 GB NVIDIA (CUDA)
cambia la scala: modelli 14B, modelli che vedono le immagini, voci e trascrizioni sulla GPU, calcolo per il Laboratorio.
Niente di questo è deciso: è la lista da cui scegliere con Matteo all'arrivo della scheda. Mai decisioni di trading al
modello locale: prepara, legge, riassume, segnala; decidono gli agenti con le regole di rischio.

## A. Migliorare quello che c'è (subito)
1. Modello ~14B (es. Qwen3-14B) al posto del 4B: classificazione notizie più precisa (meno falsi «grave», opinioni e
   titoli italiani), podcast senza traduzioni sbagliate e meno schematico.
2. Podcast: due voci (conduttrice + «analista») che dialogano; voci più naturali (XTTS / Chatterbox) generate in
   secondi sulla GPU (sul processore 11–30 min: scartate il 09/12); puntata settimanale più lunga il sabato.
3. Recupero dell'archivio notizie in minuti invece che in ore; rilettura dell'articolo intero, non solo del titolo.

## B. Risparmio di abbonamento (il valore più grande in euro)
4. Riassunti per gli agenti: notizie, documenti e dati già digeriti dal modello locale, così gli agenti Claude
   leggono una pagina invece di cinquanta.
5. Agenti ibridi: i giri di routine (Notifier, controlli del Performance Auditor, primo filtro del News Analyst) fatti
   dal modello locale; Claude interviene solo quando c'è qualcosa da decidere (Risk Manager e Portfolio Manager restano
   su Claude).

## C. Più informazioni per decidere meglio
6. Fonti italiane per il conto Italia: comunicati di Borsa Italiana, Sole 24 Ore, ANSA sui titoli della STR-501.
7. Comunicati societari e bilanci (8-K, 10-Q, trimestrali, dividendi, aumenti di capitale): letti per intero, con
   «cosa cambia» per i titoli in portafoglio o in osservazione.
8. Calendario dei risultati: scheda «prima dei conti» per ogni titolo in portafoglio il giorno prima della trimestrale.
9. Conference call sui risultati: trascrizione (Whisper sulla GPU) e riassunto.
10. Sentiment di massa: forum e social finanziari (dove le fonti lo permettono) classificati in volume sui nostri
    titoli.

## D. Laboratorio e ricerca
11. Modelli di previsione già addestrati sulle serie storiche (Chronos, TimesFM, Moirai): previsioni di prezzo e
    volatilità come dato in più per il Laboratorio, da confrontare con quelle di Sestante.
12. Archivio notizie «intelligente»: notizie uguali raggruppate; ricerca per somiglianza («le altre volte che è uscita
    una notizia così, cosa ha fatto il prezzo?»); il tono delle notizie come dato da provare nelle strategie.
13. Backtest in massa sulla GPU: migliaia di combinazioni di parametri in una notte, sempre con walk-forward per non
    illudersi.
14. Strategie con apprendimento automatico (alberi di decisione, piccole reti) addestrate sulla GPU, valutate dal
    Laboratorio come le altre.
15. Riconoscimento del regime di mercato da prezzi + notizie.
16. Punteggi di sentiment per titolo e giorno nell'invio notturno a Sestante (se Sestante li vuole: da chiedere).

## E. Comodità per Matteo e Luca
17. «Chiedi a SMTrading» su Telegram: «come va MCK?», «perché siamo entrati su REGN?»; risponde il modello locale
    con i dati veri, senza consumare abbonamento.
18. Messaggi vocali: Matteo manda un vocale su Telegram, viene trascritto e gestito come un messaggio scritto.
19. TV: il «telegiornale» di SMTrading sulla TV, con la voce del podcast e i grafici della giornata.
20. Grafici letti dal modello che vede le immagini: un secondo parere visivo sui grafici dei titoli in osservazione.
21. Notizie tradotte in italiano nella pagina Notizie; spiegazioni semplici di strategie e decisioni.
22. Resoconto mensile (PDF) con grafici e commento: com'è andata, cosa hanno fatto gli agenti, cosa cambiare.

## Ordine proposto
A1 → B4/B5 → C6/C7 → D11/D12 → E17/E18, il resto quando serve. Da decidere con Matteo all'arrivo della scheda.
Prima: cambiare il motore (llama.cpp Vulkan → CUDA) e ricontrollare i limiti di memoria.

## F. Con due schede (2 × 16 GB = 32 GB): «molto di più» (Matteo, 09/12)
Spazio e alimentazione verificati: ASUS PRIME Z490M-PLUS (secondo slot x16 fisico, x4 dal chipset), Corsair RM1000i,
Fractal Node 804 (5 aperture). Modelli da ~30–32B (ragionano e usano gli strumenti molto meglio) oppure due modelli
in parallelo, uno per scheda.
23. Squadra di agenti locali in Paperclip per i ruoli di routine (Notifier, News Analyst, briefing del Market Analyst,
    controlli del Performance Auditor), in sola lettura; Claude resta su CEO, Portfolio Manager, Risk Manager, Quant.
    Prima in parallelo con gli agenti Claude, confrontando i risultati.
24. Secondo parere indipendente: ogni proposta d'ingresso degli agenti Claude viene riletta dal modello locale «avvocato
    del diavolo»; se non è d'accordo lo scrive nella decisione e il Risk Manager lo vede. Non blocca, avvisa.
25. Laboratorio notturno autonomo: il modello locale genera ipotesi di strategia e il codice, le prova nella gabbia con
    backtest in massa e walk-forward; solo le poche promettenti arrivano allo Sperimentatore e al Quant (Claude).
26. Modello addestrato su di noi: messa a punto (LoRA) di un modello piccolo sulle nostre notizie classificate e su
    come ha reagito il prezzo dopo; un classificatore specializzato, più preciso e veloce del modello generico.
27. Notizie in tempo reale in più lingue (italiano, tedesco, spagnolo, francese per i titoli europei in osservazione),
    articoli interi e social, non solo i titoli.
28. Lettura di documenti con immagini: presentazioni agli investitori, bilanci in PDF, grafici.
29. Assistente vocale completo su Telegram: domanda a voce, risposta a voce con la voce del podcast.
30. Podcast a due voci vere con dialogo, edizione settimanale lunga e «telegiornale» video per la TV (grafici del giorno
    + voce), generati di notte.
31. Revisore notturno locale: legge i log e lo stato del sistema e prepara il riassunto delle anomalie; un modello per
    il codice (es. Qwen3-Coder) per i lavori di manutenzione semplici, con test, sempre rivisti prima della messa in
    linea. Meno abbonamento consumato anche per la manutenzione.
32. Più dati per Sestante: sentiment, previsioni e riassunti per titolo e giorno nell'invio notturno (da proporre in
    posta, se Sestante li vuole).

Ordine con due schede: modello ~32B → 23 (agenti locali in parallelo) → 24 (secondo parere) → 25 (Laboratorio
notturno) → 26 (modello nostro); il resto a seguire.
33. Chat locale nel portale e su Telegram, collegata ai nostri dati (posizioni, ordini, decisioni, notizie, segnali):
    modello «a esperti» (es. Qwen3-30B-A3B) per risposte veloci; niente dati fuori casa, niente abbonamento; le
    domande difficili vengono girate agli agenti.
34. Modello per il codice (es. Qwen3-Coder-30B, Devstral) solo per lavori piccoli e circoscritti, con test, sempre
    ricontrollati da Claude prima della messa in linea; mai codice di ordini, rischio o conti reali. Lo sviluppo vero
    resta a Claude (contesto del progetto troppo grande per i modelli locali).
