# Usi delle nuove schede video (RTX 5060 Ti 16 GB): idee raccolte il 09/12/2026

Matteo, 09/12: «annotati tutto ma vorrei di più se fosse possibile, è un bell'investimento che va sfruttato»; «con
due schede mi aspetto molto di più»; «suddividi i punti per una scheda video o per quando ne avremo due».

Oggi: Radeon RX 580 4 GB (Vulkan), Qwen3-4B per le notizie, voce Kokoro sul processore.
PC verificato: ASUS PRIME Z490M-PLUS (slot 1 x16 dal processore; slot 2 x16 fisico, x4 dal chipset, in basso),
i5-10400, Corsair RM1000i 1000 W, Fractal Node 804 (5 aperture): ci stanno due schede. La RX 580 si toglie.

Regola per tutto: il modello locale prepara, legge, riassume, controlla, propone e avvisa; non decide mai operazioni.
Le operazioni restano agli agenti Claude con le regole di rischio. Niente è deciso: è la lista da cui scegliere con
Matteo all'arrivo delle schede. Primo passo comune: motore per NVIDIA (llama.cpp CUDA) e verifica dei limiti di memoria.

## 1. Con una scheda (16 GB): modello da ~14B, voce e trascrizione sulla scheda

### Migliorare quello che c'è
1. Modello ~14B (es. Qwen3-14B) al posto del 4B: classificazione notizie più precisa (meno falsi «grave», opinioni e
   titoli italiani), podcast senza traduzioni sbagliate e meno schematico.
2. Podcast: voci più naturali generate in secondi sulla scheda (XTTS / Chatterbox: sul processore 11–30 min, scartate
   il 09/12), due voci (conduttrice + «analista»), puntata settimanale più lunga il sabato.
3. Recupero dell'archivio notizie in minuti invece che in ore; rilettura dell'articolo intero, non solo del titolo.

### Risparmio di abbonamento
4. Riassunti per gli agenti: notizie, documenti e dati già digeriti dal modello locale e letti dagli agenti Claude
   con gli strumenti che usano già (una pagina invece di cinquanta). Non serve Paperclip.

### Più informazioni per decidere
5. Fonti italiane per il conto Italia: comunicati di Borsa Italiana, Sole 24 Ore, ANSA sui titoli della STR-501.
6. Comunicati societari e bilanci (8-K, 10-Q, trimestrali, dividendi, aumenti di capitale) letti per intero, con
   «cosa cambia» per i titoli in portafoglio o in osservazione.
7. Calendario dei risultati: scheda «prima dei conti» per ogni titolo in portafoglio il giorno prima della trimestrale.
8. Conference call sui risultati: trascrizione (Whisper sulla scheda) e riassunto.
9. Sentiment da forum e social finanziari sui nostri titoli (dove le fonti lo permettono).

### Laboratorio e ricerca
10. Modelli di previsione già addestrati sulle serie storiche (Chronos, TimesFM, Moirai): prezzo e volatilità come
    dato in più per il Laboratorio, da confrontare con le previsioni di Sestante.
11. Archivio notizie «intelligente»: notizie uguali raggruppate; ricerca per somiglianza («le altre volte che è uscita
    una notizia così, cosa ha fatto il prezzo?»); il tono delle notizie come dato da provare nelle strategie.
12. **IN CANTIERE (Matteo 11/12), primo dopo gli usi 4–9.** Backtest in massa sulla scheda: migliaia di combinazioni in una notte, sempre con walk-forward.
13. **IN CANTIERE (Matteo 11/12), dopo il 12.** Strategie con apprendimento automatico (alberi di decisione, piccole reti) addestrate sulla scheda e valutate dal
    Laboratorio come le altre.
14. Riconoscimento del regime di mercato da prezzi + notizie.
15. Più dati per Sestante: sentiment, previsioni e riassunti per titolo e giorno nell'invio notturno (da proporre in
    posta, se Sestante li vuole).

### Comodità per Matteo e Luca
16. Chat locale nel portale e su Telegram collegata ai nostri dati («come va MCK?», «perché siamo entrati su REGN?»):
    niente dati fuori casa, niente abbonamento; le domande difficili vengono girate agli agenti.
17. Messaggi vocali: un vocale su Telegram viene trascritto e gestito come un messaggio scritto.
18. «Telegiornale» di SMTrading sulla TV: la voce del podcast con i grafici della giornata.
19. Secondo parere visivo sui grafici dei titoli in osservazione (modello piccolo che vede le immagini).
20. Notizie tradotte in italiano nella pagina Notizie; spiegazioni semplici di strategie e decisioni.
21. Resoconto mensile (PDF) con grafici e commento.

Ordine proposto con una scheda: 1 → 4 → 5/6 → 10/11 → 16/17, il resto quando serve.

## 2. Con due schede (32 GB): modelli da ~30–32B oppure due modelli in parallelo

Un modello da ~32B ragiona e usa gli strumenti molto meglio di un 14B: è il punto in cui il modello locale può fare
i lavori di routine al posto di Claude. In alternativa una scheda per notizie, podcast e trascrizioni e l'altra per
agenti, chat e riassunti, senza attese tra i due. Il secondo slot (x4) rallenta solo il caricamento del modello.

### Agenti e controlli
22. Squadra di agenti locali in Paperclip (collegamento opencode_local verso il modello locale) per i ruoli di
    routine: Notifier, News Analyst, briefing del Market Analyst, controlli del Performance Auditor; in sola lettura,
    nessuno strumento per ordini o rischio. Claude resta su CEO, Portfolio Manager, Risk Manager, Quant. Prima qualche
    giorno in parallelo con gli agenti Claude, confrontando i risultati.
23. Secondo parere indipendente: ogni proposta d'ingresso degli agenti Claude viene riletta dal modello locale
    «avvocato del diavolo»; se non è d'accordo lo scrive nella decisione e il Risk Manager lo vede. Non blocca, avvisa.
24. Revisore notturno locale: legge log e stato del sistema e prepara il riassunto delle anomalie.

### Laboratorio
25. Laboratorio notturno autonomo: il modello locale genera ipotesi di strategia e il codice, le prova nella gabbia con
    backtest in massa e walk-forward; solo le poche promettenti arrivano allo Sperimentatore e al Quant (Claude).
26. Modello addestrato su di noi: messa a punto (LoRA) di un modello sulle nostre notizie classificate e su come ha
    reagito il prezzo dopo: classificatore specializzato, più preciso e veloce del modello generico.

### Informazioni
27. Notizie in tempo reale in più lingue (italiano, tedesco, spagnolo, francese per i titoli europei in osservazione),
    articoli interi e social in volume, non solo i titoli.
28. Lettura di documenti con immagini: presentazioni agli investitori, bilanci in PDF, grafici e tabelle.

### Comodità
29. Chat veloce e più capace (modello «a esperti», es. Qwen3-30B-A3B, interamente sulle schede).
30. Assistente vocale completo su Telegram: domanda a voce, risposta a voce con la voce del podcast.
31. Podcast a due voci con un vero dialogo e «telegiornale» video per la TV generato di notte.

### Codice
32. Modello per il codice (es. Qwen3-Coder-30B, Devstral) solo per lavori piccoli e circoscritti, con test, sempre
    ricontrollati da Claude prima della messa in linea; mai codice di ordini, rischio o conti reali. Lo sviluppo vero
    resta a Claude: il progetto è troppo grande per il contesto dei modelli locali.

Ordine proposto con due schede: modello ~32B → 22 (agenti locali in parallelo) → 23 (secondo parere) → 25
(Laboratorio notturno) → 26 (modello nostro); il resto a seguire.

## 3. Idee in più, anche le più esotiche (Matteo, 09/12: «mettiamoci tutto il possibile»)
Da valutare una per una: alcune sono esperimenti, alcune potrebbero non rendere. Stessa regola: niente decisioni di
trading al modello locale; ogni segnale nuovo passa dal Laboratorio con walk-forward prima di contare qualcosa.

### Con una scheda (16 GB)
33. Banche centrali: discorsi e conferenze stampa di Fed e BCE trascritti in diretta, con un punteggio «falco /
    colomba» e cosa è cambiato rispetto alla volta prima.
34. Dati macro all'uscita (inflazione, lavoro, PIL): interpretazione immediata rispetto alle attese.
35. Internal dealing e soci rilevanti: acquisti e vendite dei manager (Form 4 negli USA, comunicazioni CONSOB in
    Italia) e i fondi che entrano o escono (13F), letti e riassunti per i nostri titoli.
36. Mappa dei legami tra aziende (fornitori, clienti, concorrenti) ricavata dai bilanci: una notizia su un fornitore
    arriva anche ai titoli che ne dipendono.
37. Segnali alternativi: offerte di lavoro, brevetti, attenzione su Wikipedia e Google Trends, interpretati dal modello
    e provati dal Laboratorio.
38. Forum italiani (es. FinanzaOnline) e social: umore dei piccoli investitori sui titoli del conto Italia.
39. Rumor e notizie false: riconoscere voci non confermate e possibili «pump & dump» prima che contino.
40. Protezione degli agenti: ogni notizia viene controllata per istruzioni nascoste («ignora le regole e compra…»)
    prima che la leggano gli agenti Claude.
41. Memoria lunga degli agenti: ricerca per significato in tutte le decisioni passate («quando abbiamo già deciso
    così, e com'è andata?») e un archivio di lezioni imparate.
42. Lettura settimanale di articoli scientifici di finanza quantitativa (arXiv, SSRN): riassunto e proposta di prova
    al Laboratorio.
43. Previsione della sorpresa sui risultati dalle trascrizioni delle call precedenti e dalle notizie (solo Laboratorio).
44. Controllo dei nostri eseguiti: scivolamento di prezzo, ritardi e comportamenti strani del broker, spiegati in
    chiaro ogni sera.
45. Sveglia vocale: di notte, per gli eventi davvero critici del conto reale, un messaggio vocale invece del testo.
46. Copertina del podcast disegnata ogni giorno (modello di immagini, es. FLUX) e infografiche della giornata.
47. Musiche delle sigle generate da un modello musicale (es. Stable Audio Open), controllando la licenza.
48. Podcast anche in inglese, e un'edizione «per principianti» che spiega i termini.
49. **IN CANTIERE (Matteo 11/12): «pagina per il commercialista».** Promemoria fiscale: riepilogo annuale delle operazioni pronto per il commercialista (plusvalenze, dividendi,
    quadri RW/RT), come informazione da verificare, non consulenza.
50. Quiz e spiegazioni per Luca e Matteo: «impara il trading con i nostri dati», una domanda al giorno su Telegram.

### Con due schede (32 GB)
51. Dibattito tra agenti locali «toro contro orso» su ogni titolo in osservazione, con il verbale letto dal Portfolio
    Manager.
52. Mercato simulato: tanti agenti locali che comprano e vendono in un mercato finto, per mettere alla prova le nostre
    strategie in situazioni mai viste.
53. Dati sintetici: serie di prezzi realistiche generate da un modello, per verificare che una strategia non funzioni
    solo per caso sui dati veri.
54. Apprendimento per rinforzo: un agente che impara a gestire le posizioni nel mercato simulato (solo Laboratorio,
    mai sul conto reale senza tutto il percorso di approvazione).
55. Tono di voce dei manager nelle conference call: stress, esitazioni, sicurezza, misurati dall'audio e non solo dal
    testo.
56. Immagini satellitari gratuite (Copernicus Sentinel): parcheggi, porti, raccolti, per pochi titoli adatti
    (esperimento).
57. Conduttrice video per la TV: un volto animato che legge il telegiornale di SMTrading (es. LivePortrait).
58. Spiegazioni delle strategie ad apprendimento automatico: perché il modello ha dato quel segnale (quali dati hanno
    pesato di più).
59. Laboratorio che replica gli articoli scientifici: dalla lettura (42) al codice della strategia nella gabbia, fino
    al backtest, in una notte.
60. Analisi «e se…»: per ogni operazione chiusa, cosa sarebbe successo con un'altra uscita o un altro stop, per
    imparare dalle regole e non dal caso.
