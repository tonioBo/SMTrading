import { describe, expect, it } from "vitest";
import type { PcSensor, PcSensorGroup } from "@/api/hooks/sensori";
import {
  FAN_FASTEST_S,
  FAN_SLOWEST_S,
  GPU_FAN_HOT,
  VERDICT_LABEL,
  barMax,
  chartGeometry,
  chartSensors,
  fanStopped,
  fanTurnSeconds,
  fanViews,
  formatSensor,
  gaugeBand,
  gaugeFraction,
  gaugeScale,
  gaugeSensors,
  heroChips,
  historyPoints,
  nextRefreshMs,
  problems,
  stateText,
  stateTone,
} from "@/lib/sensori";

const sensor = (over: Partial<PcSensor>): PcSensor => ({
  id: "/x", etichetta: "x", nome: "x", hardware: "hw", tipo: "Temperature", unita: "°C", valore: 50, minimo: 40, massimo: 60,
  ruolo: null, stato: null, soglia: null, storia: false, ...over,
});

const group = (titolo: string, principali: PcSensor[], altri: PcSensor[] = []): PcSensorGroup => ({
  chiave: "cpu", titolo, hardware: [], spiegazione: "", stato: "ok", principali, altri,
});

describe("sensori", () => {
  it("labels and colours the verdict", () => {
    expect(VERDICT_LABEL).toEqual({ ok: "Tutto ok", attenzione: "Attenzione", caldo: "Caldo", sconosciuto: "Nessun dato" });
    expect([stateTone("ok"), stateTone("attenzione"), stateTone("caldo"), stateTone("sconosciuto"), stateTone(null)]).toEqual(["ok", "warn", "danger", "neutral", "neutral"]);
    expect([stateText("ok"), stateText("attenzione"), stateText("caldo"), stateText(null)]).toEqual(["text-gain", "text-warn", "text-loss", ""]);
  });

  it("formats values in Italian with their unit", () => {
    expect(formatSensor(61, "°C")).toBe("61 °C");
    expect(formatSensor(39.6, "°C")).toBe("40 °C");
    expect(formatSensor(1224, "RPM")).toBe("1224 giri/min") // it-IT groups from 5 digits;
    expect(formatSensor(33.9, "W")).toBe("33,9 W");
    expect(formatSensor(68.5, "%")).toBe("69 %");
    expect(formatSensor(null, "°C")).toBe("—");
  });

  it("lists what is not ok, the hot ones first, and the stopped fans", () => {
    const data = {
      gruppi: [
        group("Processore", [sensor({ etichetta: "Temperatura del processore", valore: 84, stato: "attenzione" })]),
        group("Scheda video", [sensor({ etichetta: "Temperatura della scheda video", valore: 88, stato: "caldo" })], [sensor({ stato: "ok" })]),
        group("Ventole", [sensor({ etichetta: "Ventola 2", tipo: "Fan", unita: "RPM", ruolo: "ventola_case", valore: 0, massimo: 1500 })]),
      ],
    };
    expect(problems(data)).toEqual([
      "Scheda video: Temperatura della scheda video 88 °C",
      "Processore: Temperatura del processore 84 °C",
      "Ventola 2 ferma (prima girava)",
    ]);
    expect(problems({ gruppi: [group("Processore", [sensor({ stato: "ok" })])] })).toEqual([]);
  });

  it("a fan is stopped only when it was seen spinning", () => {
    expect(fanStopped({ ruolo: "ventola_case", valore: 0, massimo: 1200 })).toBe(true);
    expect(fanStopped({ ruolo: "ventola_case", valore: 0, massimo: 0 })).toBe(false);
    expect(fanStopped({ ruolo: "gpu_ventola", valore: 0, massimo: 1200 })).toBe(false);
  });

  it("refreshes just after the job's next reading (a minute), between 10 s and the interval", () => {
    const now = new Date("2026-12-11T12:00:00Z");
    expect(nextRefreshMs("2026-12-11T11:59:30Z", now)).toBe(40_000); // the next reading at 12:00:30, + 10 s
    expect(nextRefreshMs("2026-12-11T11:58:00Z", now)).toBe(10_000); // late: soon again
    expect(nextRefreshMs("2026-12-11T12:00:00Z", now)).toBe(60_000); // never more than the interval
    expect(nextRefreshMs("2026-12-11T11:58:00Z", now, 5)).toBe(3 * 60_000 + 10_000);
    expect(nextRefreshMs(null, now)).toBe(60_000);
  });

  it("turns the history into points", () => {
    expect(historyPoints([["2026-12-11T12:00:00Z", 61], ["bad", 2]])).toEqual([[Date.parse("2026-12-11T12:00:00Z"), 61]]);
    expect(historyPoints(undefined)).toEqual([]);
  });

  it("turns a fan's speed into the icon's turn time, proportional and clamped", () => {
    expect(fanTurnSeconds(1200)).toBe(1);
    expect(fanTurnSeconds(600)).toBe(2);
    expect(fanTurnSeconds(2400)).toBe(0.5);
    expect(fanTurnSeconds(1500)! < fanTurnSeconds(1000)!).toBe(true); // faster fan, shorter turn
    expect(fanTurnSeconds(10_000)).toBe(FAN_FASTEST_S);
    expect(fanTurnSeconds(50)).toBe(FAN_SLOWEST_S);
    expect([fanTurnSeconds(0), fanTurnSeconds(null), fanTurnSeconds(Number.NaN), fanTurnSeconds(-5)]).toEqual([null, null, null, null]);
  });

  it("pairs each fan with its control and tells a GPU fan at rest from a stopped one", () => {
    const caseFan = (n: number, valore: number, massimo = 1500) => sensor({ id: `/f/${n}`, etichetta: `Ventola ${n}`, tipo: "Fan", unita: "RPM", ruolo: "ventola_case", valore, massimo });
    const pct = (n: number, valore: number) => sensor({ id: `/c/${n}`, etichetta: `Ventola ${n} (%)`, tipo: "Control", unita: "%", ruolo: "ventola_case_pct", valore });
    const gpuGroup = (rpm: number, load: number, temp: number) =>
      group("Scheda video", [
        sensor({ id: "/g/t", ruolo: "gpu_core", valore: temp, stato: "ok" }),
        sensor({ id: "/g/l", ruolo: "gpu_carico", tipo: "Load", unita: "%", valore: load }),
        sensor({ id: "/g/f", etichetta: "Ventola della scheda video", ruolo: "gpu_ventola", tipo: "Fan", unita: "RPM", valore: rpm, massimo: 1500 }),
        sensor({ id: "/g/p", ruolo: "gpu_ventola_pct", tipo: "Control", unita: "%", valore: rpm ? 40 : 0 }),
      ]);
    const fans = group("Ventole", [caseFan(1, 1200), caseFan(2, 0)], [pct(1, 45), pct(2, 0)]);
    const views = fanViews({ gruppi: [gpuGroup(0, 3, 40), fans] });
    expect(views.map((v) => [v.sensor.etichetta, v.state, v.note, v.turnSeconds, v.pct?.id ?? null])).toEqual([
      ["Ventola della scheda video", "riposo", "ferma (a riposo)", null, "/g/p"],
      ["Ventola 1", "gira", "potenza richiesta 45 %", 1, "/c/1"],
      ["Ventola 2", "ferma", "ferma: prima girava", null, "/c/2"],
    ]);
    // owner 11/12: zero-RPM mode keeps the fan stopped under load while the card is cool (92 % at 38 °C): normal
    expect(fanViews({ gruppi: [gpuGroup(0, 92, 38)] })[0]).toMatchObject({ state: "riposo", note: "ferma (scheda fresca)" });
    expect(fanViews({ gruppi: [gpuGroup(0, 92, 65)] })[0]).toMatchObject({ state: "ferma", note: "ferma con la scheda calda" });
    expect(fanViews({ gruppi: [gpuGroup(0, 5, GPU_FAN_HOT)] })[0]).toMatchObject({ state: "ferma" });
    expect(fanViews({ gruppi: [gpuGroup(1400, 90, 75)] })[0]).toMatchObject({ state: "gira", gpu: true, note: "potenza richiesta 40 %" });
    expect(fanViews({ gruppi: [group("Ventole", [caseFan(3, 0, 0)])] })[0]).toMatchObject({ state: "riposo", note: "ferma" });
  });

  it("draws the gauge's bands from the thresholds and classifies a value like the backend", () => {
    const soglia = { attenzione: 80, caldo: 90 };
    expect(gaugeScale(soglia)).toEqual({
      lo: 20,
      hi: 105,
      bands: [
        { from: 20, to: 80, stato: "ok" },
        { from: 80, to: 90, stato: "attenzione" },
        { from: 90, to: 105, stato: "caldo" },
      ],
    });
    expect(gaugeScale({ attenzione: 60, caldo: 70 }).hi).toBe(85);
    expect([79.9, 80, 89.9, 90, 120].map((v) => gaugeBand(v, soglia))).toEqual(["ok", "attenzione", "attenzione", "caldo", "caldo"]);
    expect(gaugeBand(null, soglia)).toBeNull();
    expect(gaugeFraction(62.5, { lo: 20, hi: 105 })).toBeCloseTo(0.5);
    expect([gaugeFraction(5, { lo: 20, hi: 105 }), gaugeFraction(200, { lo: 20, hi: 105 }), gaugeFraction(null, { lo: 20, hi: 105 })]).toEqual([0, 1, 0]);
    const g = group("Processore", [
      sensor({ id: "a", ruolo: "cpu_package", soglia, storia: true, stato: "ok" }),
      sensor({ id: "b", ruolo: "cpu_core_max", soglia, storia: true, stato: "ok" }),
      sensor({ id: "n", ruolo: "scheda_madre", soglia, valore: 127, stato: null }), // nonsense: no gauge
      sensor({ id: "c", ruolo: "cpu_carico", tipo: "Load", unita: "%" }),
    ]);
    expect(gaugeSensors(g).map((s) => s.id)).toEqual(["a"]);
    expect(chartSensors(g).map((s) => s.id)).toEqual(["a"]);
  });

  it("sums up the hero's chips and the bars' scales", () => {
    const data = {
      gruppi: [
        group("Processore", [sensor({ ruolo: "cpu_package", valore: 61, stato: "ok" }), sensor({ ruolo: "cpu_potenza", tipo: "Power", unita: "W", valore: 33.9 })]),
        group("Scheda video", [sensor({ ruolo: "gpu_core", valore: 46, stato: "ok" }), sensor({ ruolo: "gpu_potenza", tipo: "Power", unita: "W", valore: 20.4 })]),
        group("Dischi", [sensor({ ruolo: "disco", valore: 38, stato: "ok" }), sensor({ ruolo: "disco", valore: 44, stato: "ok" })]),
      ],
    };
    expect(heroChips(data).map((c) => [c.label, c.value])).toEqual([
      ["Processore", "61 °C"],
      ["Scheda video", "46 °C"],
      ["Disco più caldo", "44 °C"],
      ["Consumo", "54 W"],
    ]);
    expect(heroChips({ gruppi: [] })).toEqual([]);
    expect(barMax({ unita: "%", ruolo: "cpu_carico", valore: 30, massimo: 100 })).toBe(100);
    expect(barMax({ unita: "W", ruolo: "cpu_potenza", valore: 34, massimo: 90 })).toBe(150);
    expect(barMax({ unita: "W", ruolo: "gpu_potenza", valore: 180, massimo: 230 })).toBe(230);
  });

  it("lays out the area chart with the attention threshold in view when it is near", () => {
    const pts: [number, number][] = [[0, 60], [1, 70]];
    const g = chartGeometry(pts, 100, 50, 80);
    expect(g.lo).toBeLessThan(60);
    expect(g.hi).toBeGreaterThan(80);
    expect(g.threshold).toBeGreaterThan(0);
    expect(g.threshold).toBeLessThan(1);
    expect(g.line.startsWith("M0.0,")).toBe(true);
    expect(g.area.endsWith("Z")).toBe(true);
    expect(chartGeometry(pts, 100, 50, 200).threshold).toBeNull(); // far over the values: not drawn
    expect(chartGeometry([[0, 1]], 100, 50, 80)).toEqual({ line: "", area: "", threshold: null, lo: 0, hi: 0 });
  });
});
