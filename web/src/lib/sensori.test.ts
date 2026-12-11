import { describe, expect, it } from "vitest";
import type { PcSensor, PcSensorGroup } from "@/api/hooks/sensori";
import { VERDICT_LABEL, fanStopped, formatSensor, historyPoints, nextRefreshMs, problems, stateText, stateTone } from "@/lib/sensori";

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

  it("refreshes just after the job's next reading, between 30 s and 5 minutes", () => {
    const now = new Date("2026-12-11T12:00:00Z");
    expect(nextRefreshMs("2026-12-11T11:58:00Z", now)).toBe(3 * 60_000 + 20_000);
    expect(nextRefreshMs("2026-12-11T11:50:00Z", now)).toBe(30_000); // late: soon again
    expect(nextRefreshMs("2026-12-11T12:00:00Z", now)).toBe(5 * 60_000); // never more than the interval
    expect(nextRefreshMs(null, now)).toBe(60_000);
  });

  it("turns the history into points", () => {
    expect(historyPoints([["2026-12-11T12:00:00Z", 61], ["bad", 2]])).toEqual([[Date.parse("2026-12-11T12:00:00Z"), 61]]);
    expect(historyPoints(undefined)).toEqual([]);
  });
});
