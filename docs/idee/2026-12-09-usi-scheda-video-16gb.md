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
