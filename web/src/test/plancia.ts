import { http, HttpResponse } from "msw";

/** The Plancia's (home) reads, quiet by default: tests that render "/" add these after their own handlers. */

export const SENSORS = {
  aggiornato_at: "2026-12-12T09:59:00Z",
  letto_at: "2026-12-12T09:59:00Z",
  raggiungibile: true,
  errore: null,
  ogni_minuti: 1,
  verdetto: "ok",
  periodo: "24h",
  storia: {},
  estremi: {},
  gruppi: [
    {
      chiave: "cpu", titolo: "Processore", hardware: [], spiegazione: "", stato: "ok", altri: [],
      principali: [
        { id: "cpu", etichetta: "Pacchetto", nome: "Package", hardware: "cpu", tipo: "Temperature", unita: "°C", valore: 61, minimo: null, massimo: null, ruolo: "cpu_package", stato: "ok", soglia: null, storia: false },
      ],
    },
    {
      chiave: "gpu", titolo: "Scheda video", hardware: [], spiegazione: "", stato: "ok", altri: [],
      principali: [
        { id: "gpu", etichetta: "Core", nome: "Core", hardware: "gpu", tipo: "Temperature", unita: "°C", valore: 48, minimo: null, massimo: null, ruolo: "gpu_core", stato: "ok", soglia: null, storia: false },
      ],
    },
    {
      chiave: "ventole", titolo: "Ventole", hardware: [], spiegazione: "", stato: "ok", altri: [],
      principali: [
        { id: "f1", etichetta: "Ventola 1", nome: "Fan 1", hardware: "mb", tipo: "Fan", unita: "RPM", valore: 900, minimo: null, massimo: 1000, ruolo: "ventola_case", stato: null, soglia: null, storia: false },
        { id: "f2", etichetta: "Ventola 2", nome: "Fan 2", hardware: "mb", tipo: "Fan", unita: "RPM", valore: 800, minimo: null, massimo: 1000, ruolo: "ventola_case", stato: null, soglia: null, storia: false },
      ],
    },
  ],
};

export const GPU = {
  interruttori: { modello: true, classificazione: true, sentinella: true, recupero: true, documenti: true },
  documenti: { schede: 900, schede_oggi: 239, esito: "ok", ultimo_giro: null },
  modello: {
    indirizzo: "http://pc:8091", nome: "gemma-4-12b", versione: "v", raggiungibile: true, caricato: true,
    controllato_at: null, ultima_risposta: null, irraggiungibile_da: null, ultimo_errore: null,
  },
  classificazione: {
    ultimo_giro: null, in_coda: 0, oggi: 807, errori_oggi: 0, gravi_oggi: 37, secondi_per_notizia: 2.94, ogni_minuti: 15, massimo_per_giro: 200,
  },
  sentinella: {
    cieca: "attiva", da: null, avvisi_oggi: 0,
    ultime_gravi: [
      {
        id: 1, news_id: 1, titolo: "Wells Fargo downgrades Uber", link: null, fonte: null, pubblicata: null, simbolo: "UBER", simbolo_modello: "UBER",
        etichette: [], tipo: null, direzione: "negativa", importanza: 3, grave_modello: true, grave_regola: false, motivo: null,
        riassunto: "Wells Fargo declassa Uber per la concorrenza dei robotaxi", avviso: null, avviso_per: null, classificata: "2026-12-12T00:29:00Z",
      },
    ],
  },
  recupero: { fatte: 0, da_fare: 0, finestra: "00:30–06:30", per_minuto: 10, ultima_notte: null },
};

export const ADESSO = {
  ora: "2026-12-12T10:00:00Z",
  lavori: [],
  prossimo: { giro_at: null, recupero_at: null, podcast: null },
  modello: { stato: "caricato", controllato_at: null, ultima_risposta: null, irraggiungibile_da: null, secondi_medi: null, occupato: false, richieste_in_corso: 0 },
  stanotte: {
    finestra: "00:30–06:30", dalle: "00:30", alle: "06:30", in_corso: false, acceso: true, fatte: 0, da_fare: 0, totale: 0, classificate: 0, errori: 0,
    per_minuto: 10, misurato: false, fine_stimata: null, notti: 0, avvisi_oggi: 0,
  },
  ultima_ora: { classificate: 0, errori: 0 },
  ultime: [],
  regista: {
    attivo: true, modello: "gemma-4-12b", cambi_oggi: 2,
    in_corso: [{ lavoro: "umore", etichetta: "Umore dei social", classe: "b", modello: "gemma-4-12b", da_s: 5 }],
    in_coda: [{ lavoro: "giro", etichetta: "Notizie", classe: "a", modello: "gemma-4-12b", attesa_s: 2 }],
  },
};

export const UMORE = {
  fonte: "Bluesky", acceso: true, fermo: null, ultimo_giro_at: "2026-12-12T09:34:00Z", ultima_lettura_at: "2026-12-12T09:40:00Z",
  oggi: { raccolti: 415, letti: 120 },
  titoli: [
    { simbolo: "PGR", in_portafoglio: true, storico: true, avviso: true, menzioni: 15, tono_medio: "-0.60", media_30g: "1.20", rapporto: "12.50", segnali: ["picco_menzioni"] },
    { simbolo: "NVDA", in_portafoglio: false, storico: false, avviso: false, menzioni: 40, tono_medio: "0.50", media_30g: "0.00", rapporto: null, segnali: [] },
  ],
};

export const RICERCA = {
  notti: [{ notte: "2026-12-12", stato: "completata", inizio: null, fine: null, famiglie: 4, combinazioni: 1240, candidate: 3, scartate: 1237, secondi: 3600, processi: 4, avvisi: [] }],
  candidate: [],
  attesa: [],
  in_prova: [],
  non_funziona: [],
  suggerite: [],
  soglie: {},
};

export const LAB = {
  strategies: [], slots_free: 5, recent_runs: [], nights: [], laboratorio: null,
  prove: {
    aperte: 1, capitale_eur: "4000", totale_eur: "4120",
    items: [{ ref: "L7", portfolio_id: "lp7", name: "Prova L7", iniziata_at: "2026-12-02T08:00:00Z", finita_at: null, motivo: null, archiviata: false, equity_eur: "4120", cash_eur: "1000", positions: 2, linea: [] }],
  },
  consumption: { attempts_this_month: 0, runs_today: 0 },
  cage: { up: true, queued_jobs: 0, last_night: null, last_error: null },
  guard: {},
};

export const FLOW_AGENTS = {
  available: true, note: null, read_at: null, currency: "USD", runs: [],
  agents: [
    { key: "ceo", name: "CEO", paperclip_id: "1", status: "idle", status_it: "in attesa", today_usd: null, month_usd: null, cap_usd: null,
      runs: [{ id: "r1", ts: "2026-12-12T08:00:00Z", reason: "timer", reason_it: "sveglia programmata", outcome: "ok", latency_ms: null }] },
  ],
};

export const planciaHandlers = [
  http.get("*/api/sensori-pc", () => HttpResponse.json(SENSORS)),
  http.get("*/api/elaborazioni-gpu", () => HttpResponse.json(GPU)),
  http.get("*/api/elaborazioni-gpu/adesso", () => HttpResponse.json(ADESSO)),
  http.get("*/api/elaborazioni-gpu/umore", () => HttpResponse.json(UMORE)),
  http.get("*/api/elaborazioni-gpu/riassunti", () =>
    HttpResponse.json({ interruttore: true, modello: "m", stato: {}, serviti: [] })),
  http.get("*/api/conference-call", () => HttpResponse.json({ interruttore: false, modello: null, in_coda: 0, calls: [] })),
  http.get("*/api/podcast/episodi", () => HttpResponse.json({ items: [], in_corso: null })),
  http.get("*/api/ricerca", () => HttpResponse.json(RICERCA)),
  http.get("*/api/lab", () => HttpResponse.json(LAB)),
  http.get("*/api/flow/agents", () => HttpResponse.json(FLOW_AGENTS)),
  http.get("*/api/flow/health", () =>
    HttpResponse.json({ checked_at: "2026-12-12T10:00:00Z", nodes: { ng: { state: "ok", reason: "ultima previsione riuscita il 12/12 09:00" } } })),
  http.get("*/api/lab-istantanea", () =>
    HttpResponse.json({ sestante_on: true, titoli_sestante: 10, strumenti: [], fondamentali: { giorno: null, righe: 0 }, sestante: { giorno: "2026-12-12", ok: 10, errori: 0, senza_barre: 0 } })),
  http.get("*/api/agents", () => HttpResponse.json([])),
];
