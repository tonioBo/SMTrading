import { describe, expect, it } from "vitest";
import type { PcSensor, PcSensors } from "@/api/hooks/sensori";
import type { GoalProgress, LabTrial, RicercaCandidata } from "@/api/types";
import {
  accountGoal,
  callsToday,
  modelReach,
  pcStrip,
  ricercaRows,
  romeDay,
  servedToday,
  sentinellaCase,
  tonePosition,
  totalGoal,
  trialView,
} from "@/lib/plancia";

const sensor = (over: Partial<PcSensor>): PcSensor => ({
  id: over.ruolo ?? "x", etichetta: "x", nome: "x", hardware: "x", tipo: "Temperature", unita: "°C", valore: 50,
  minimo: null, massimo: null, ruolo: null, stato: "ok", soglia: null, storia: false, ...over,
});

const sensors = (list: PcSensor[]): Pick<PcSensors, "gruppi"> => ({
  gruppi: [{ chiave: "cpu", titolo: "", hardware: [], spiegazione: "", stato: "ok", principali: list, altri: [] }],
});

describe("pcStrip", () => {
  it("reads CPU and GPU temperature, the fans and the local model", () => {
    const data = sensors([
      sensor({ ruolo: "cpu_package", valore: 61, stato: "ok" }),
      sensor({ ruolo: "gpu_core", valore: 78, stato: "attenzione" }),
      sensor({ ruolo: "ventola_case", tipo: "Fan", unita: "RPM", valore: 900, etichetta: "Ventola 1", stato: null }),
      sensor({ ruolo: "ventola_case", tipo: "Fan", unita: "RPM", valore: 0, massimo: 1000, etichetta: "Ventola 2", stato: null }),
    ]);
    const strip = pcStrip(data, "caricato");
    expect(strip.map((s) => [s.key, s.label, s.value, s.tone])).toEqual([
      ["cpu", "CPU", "61 °C", "ok"],
      ["gpu", "GPU", "78 °C", "warn"],
      ["ventole", "Ventole", "1 di 2 girano", "danger"],
      ["modello", "Modello locale", "raggiungibile, caricato", "ok"],
    ]);
  });

  it("says «nessun dato» without a reading", () => {
    const strip = pcStrip(undefined, undefined);
    expect(strip.map((s) => s.value)).toEqual(["—", "—", "—", "nessun dato"]);
    expect(strip.every((s) => s.tone === "neutral")).toBe(true);
  });
});

describe("modelReach", () => {
  it("maps the model's state", () => {
    expect(modelReach("dormiente")).toEqual({ text: "raggiungibile", tone: "ok" });
    expect(modelReach("irraggiungibile")).toEqual({ text: "non raggiungibile", tone: "danger" });
    expect(modelReach("spento")).toEqual({ text: "spento", tone: "neutral" });
  });
});

const goal = (over: Partial<GoalProgress>): GoalProgress => ({
  goal_id: "g", name: "Mese", horizon: "month", scope: "portfolio", portfolio_id: "eu", portfolio_name: "EU", kind: "min",
  period_start: "2026-12-01", period_end: "2026-12-31", start_eur: "100", current_eur: "110", target_eur: null,
  pct: "1", target_pct: "2", gap_eur: null, elapsed_pct: "40", status: "in_linea", as_of: null, ...over,
} as GoalProgress);

describe("goals of the real accounts", () => {
  it("picks the account's gain goal and the total one", () => {
    const goals = [
      goal({ goal_id: "risk", kind: "max_loss" }),
      goal({ goal_id: "eu" }),
      goal({ goal_id: "us", portfolio_id: "us" }),
      goal({ goal_id: "tot", scope: "total", portfolio_id: null }),
    ];
    expect(accountGoal(goals, "eu")?.goal_id).toBe("eu");
    expect(accountGoal(goals, "us")?.goal_id).toBe("us");
    expect(accountGoal(goals, "none")).toBeNull();
    expect(totalGoal(goals)?.goal_id).toBe("tot");
    expect(totalGoal(undefined)).toBeNull();
  });
});

describe("tonePosition", () => {
  it("places -2..+2 on 0..100", () => {
    expect(tonePosition("-2.00")).toBe(0);
    expect(tonePosition("0.00")).toBe(50);
    expect(tonePosition("-1.00")).toBe(25);
    expect(tonePosition("3")).toBe(100);
    expect(tonePosition(null)).toBeNull();
  });
});

describe("days and counts", () => {
  const now = new Date("2026-12-12T09:00:00Z");
  it("romeDay is the day in Rome", () => {
    expect(romeDay(new Date("2026-12-11T23:30:00Z"))).toBe("2026-12-12");
  });
  it("servedToday reads today's digests", () => {
    expect(servedToday([{ giorno: "2026-12-12", chiamate: 3, riassunti: 7, risparmio_pct: null }], now)).toBe(7);
    expect(servedToday([], now)).toBe(0);
  });
  it("callsToday counts the calls summarised today", () => {
    const calls = [
      { id: 1, simbolo: "A", stato: "pronta", creata_at: null, riassunta_at: "2026-12-12T08:00:00Z" },
      { id: 2, simbolo: "B", stato: "pronta", creata_at: null, riassunta_at: "2026-12-10T08:00:00Z" },
      { id: 3, simbolo: "C", stato: "in_coda", creata_at: null, riassunta_at: null },
    ];
    expect(callsToday(calls, now)).toBe(1);
  });
});

describe("sentinellaCase", () => {
  it("says why the grave news matters", () => {
    expect(sentinellaCase("portafoglio")).toBe("titolo in portafoglio");
    expect(sentinellaCase("osservazione")).toBe("titolo in osservazione");
    expect(sentinellaCase("indiretto")).toBe("tocca un titolo in portafoglio");
    expect(sentinellaCase(null)).toBe("titolo non in portafoglio");
  });
});

const trial = (over: Partial<LabTrial>): LabTrial => ({
  ref: "L1", portfolio_id: "p", name: "Prova L1", iniziata_at: "2026-12-02T08:00:00Z", finita_at: null, motivo: null,
  archiviata: false, equity_eur: "4200", cash_eur: "100", positions: 2, linea: [], ...over,
});

describe("trialView", () => {
  const now = new Date("2026-12-12T09:00:00Z");
  it("an open trial: value against the 4.000 € share, the days since its start", () => {
    const v = trialView(trial({}), now);
    expect(v).toMatchObject({ open: true, fill: 100, changePct: 5, status: "in corso" });
    expect(v.detail).toBe("giorno 11 · 2 posizioni aperte");
  });
  it("an ended trial says why", () => {
    const v = trialView(trial({ finita_at: "2026-12-10T08:00:00Z", motivo: "stallo", equity_eur: "3000" }), now);
    expect(v).toMatchObject({ open: false, fill: 75, changePct: -25 });
    expect(v.status).toBe("finita il 10/12: 60 giorni di borsa senza i criteri");
  });
});

const cand = (over: Partial<RicercaCandidata>): RicercaCandidata => ({
  ref: "R1", nome: "Variante", descrizione: "", stato: "in_attesa", motivo: null, strategia: "trend", params: {},
  simboli: [], valuta: "EUR", genitore_ref: null, notte: "2026-12-12", metriche: {}, controlli: {}, dsr: 1,
  criteri: null, portafoglio: null, in_attesa_dal: "2026-12-12T05:00:00Z", in_prova_dal: null, proposta_at: null,
  approvata_at: null, reale_dal: null, chiusa_at: null, ...over,
});

describe("ricercaRows", () => {
  it("the trials first, then the proposals, then the newest waiting", () => {
    const rows = ricercaRows({
      candidate: [cand({ ref: "A", in_attesa_dal: "2026-12-10T05:00:00Z" }), cand({ ref: "B" }), cand({ ref: "P", stato: "proposta" })],
      in_prova: [cand({ ref: "T", stato: "in_prova", criteri: { trading_days: 4 } as RicercaCandidata["criteri"] })],
    }, 3);
    expect(rows.map((r) => [r.ref, r.status])).toEqual([
      ["T", "in prova, giorno 4 di 20"],
      ["P", "proposta al CEO"],
      ["B", "in lista d'attesa"],
    ]);
  });
});
