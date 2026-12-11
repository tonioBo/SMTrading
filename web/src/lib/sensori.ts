/** «Sensori del PC»: labels, colours, formats and the refresh timing of the page. The thresholds themselves come from
 * the backend (`smtrading.sensoripc.soglie`, sent with each sensor), the only place they are defined. */
import type { PcSensor, PcSensorGroup, PcSensors, Period, SensorState, Verdict } from "@/api/hooks/sensori";
import type { StatusTone } from "@/components/StatusBadge";

export const VERDICT_LABEL: Record<Verdict, string> = {
  ok: "Tutto ok",
  attenzione: "Attenzione",
  caldo: "Caldo",
  sconosciuto: "Nessun dato",
};

export function stateTone(stato: Verdict | null | undefined): StatusTone {
  if (stato === "ok") return "ok";
  if (stato === "attenzione") return "warn";
  if (stato === "caldo") return "danger";
  return "neutral";
}

/** The text colour of a value (none when it is not judged). */
export function stateText(stato: SensorState | null | undefined): string {
  if (stato === "ok") return "text-gain";
  if (stato === "attenzione") return "text-warn";
  if (stato === "caldo") return "text-loss";
  return "";
}

/** The stroke colour of a chart line. */
export function stateStroke(stato: SensorState | null | undefined): string {
  if (stato === "attenzione") return "stroke-warn";
  if (stato === "caldo") return "stroke-loss";
  if (stato === "ok") return "stroke-gain";
  return "stroke-accent";
}

const UNITS: Record<string, string> = { RPM: "giri/min" };

function decimals(unita: string): number {
  return unita === "W" ? 1 : 0;
}

/** «61 °C», «1.224 giri/min», «33,9 W», «69 %»; «—» without a value. */
export function formatSensor(valore: number | null | undefined, unita: string): string {
  if (valore == null || Number.isNaN(valore)) return "—";
  const d = decimals(unita);
  const n = valore.toLocaleString("it-IT", { minimumFractionDigits: d, maximumFractionDigits: d });
  const u = UNITS[unita] ?? unita;
  return u ? `${n} ${u}` : n;
}

/** A case fan seen spinning that now reads 0. */
export function fanStopped(s: Pick<PcSensor, "ruolo" | "valore" | "massimo">): boolean {
  return s.ruolo === "ventola_case" && s.valore === 0 && (s.massimo ?? 0) > 0;
}

/** What is not ok, one line each («Processore: Temperatura del processore 85 °C»), the hottest first. */
export function problems(data: Pick<PcSensors, "gruppi">): string[] {
  const out: { rank: number; text: string }[] = [];
  for (const g of data.gruppi) {
    for (const s of [...g.principali, ...g.altri]) {
      if (s.stato === "attenzione" || s.stato === "caldo") {
        out.push({ rank: s.stato === "caldo" ? 2 : 1, text: `${g.titolo}: ${s.etichetta} ${formatSensor(s.valore, s.unita)}` });
      } else if (fanStopped(s)) {
        out.push({ rank: 1, text: `${s.etichetta} ferma (prima girava)` });
      }
    }
  }
  return out.sort((a, b) => b.rank - a.rank).map((p) => p.text);
}

/** Milliseconds until the next refresh: just after the job's next reading (`aggiornato_at` + its interval + 10 s,
 * the reading itself takes a few seconds), never sooner than 10 s nor later than the interval itself. */
export function nextRefreshMs(aggiornatoAt: string | null, now: Date, everyMinutes = 1): number {
  const every = Math.max(1, everyMinutes) * 60_000;
  if (!aggiornatoAt) return 60_000;
  const last = new Date(aggiornatoAt).getTime();
  if (Number.isNaN(last)) return every;
  const wait = last + every + 10_000 - now.getTime();
  return Math.min(every, Math.max(10_000, wait));
}

/** The history as [epoch ms, value] for the sparkline. */
export function historyPoints(points: [string, number][] | undefined): [number, number][] {
  return (points ?? []).map(([t, v]) => [new Date(t).getTime(), v] as [number, number]).filter(([t, v]) => !Number.isNaN(t) && Number.isFinite(v));
}

// ---------------------------------------------------------------------------------------------------------------
// The animated fans

/** A visual rotation: one turn every RPM_PER_TURN_S / rpm seconds (1200 giri/min → 1 s a turn). The real speed
 * (20 turns a second) would only flicker; this keeps the order of the speeds, clamped so it stays smooth. */
export const RPM_PER_TURN_S = 1200;
export const FAN_FASTEST_S = 0.35;
export const FAN_SLOWEST_S = 4;

/** Seconds per turn of the fan icon; null when the fan is still (0 or no reading). */
export function fanTurnSeconds(rpm: number | null | undefined): number | null {
  if (rpm == null || !Number.isFinite(rpm) || rpm <= 0) return null;
  const s = RPM_PER_TURN_S / rpm;
  return Math.round(Math.min(FAN_SLOWEST_S, Math.max(FAN_FASTEST_S, s)) * 100) / 100;
}

/** °C of the GPU core from which its stopped fan is a problem (mirror of the backend's `allarmi.GPU_FAN_HOT`). Owner
 * 11/12: the card keeps its fan stopped until about 50-60 °C even under load (zero-RPM mode), so the load alone is no
 * reason; under load and cool it reads «ferma (scheda fresca)», neutral. */
export const GPU_FAN_HOT = 60;
/** Load (%) from which a cool stopped GPU fan reads «scheda fresca» rather than «a riposo» (wording only). */
export const GPU_WORKING_LOAD = 50;

export type FanState = "gira" | "riposo" | "ferma";

export interface FanView {
  sensor: PcSensor;
  /** its control (%), when LHM gives one */
  pct: PcSensor | null;
  gpu: boolean;
  /** gira: spinning; riposo: the GPU's fan stopped while the card is cool (normal); ferma: stopped while it should spin */
  state: FanState;
  /** what to write under it */
  note: string;
  turnSeconds: number | null;
}

function allSensors(data: Pick<PcSensors, "gruppi">): PcSensor[] {
  return data.gruppi.flatMap((g) => [...g.principali, ...g.altri]);
}

function byRole(all: PcSensor[], ruolo: string): PcSensor | undefined {
  return all.find((s) => s.ruolo === ruolo && s.valore != null);
}

/** The case fans (by their number) then the GPU's, each with its % control and its state. */
export function fanViews(data: Pick<PcSensors, "gruppi">): FanView[] {
  const all = allSensors(data);
  const gpuLoad = byRole(all, "gpu_carico")?.valore ?? 0;
  const gpuTemp = byRole(all, "gpu_core")?.valore;
  const gpuHot = gpuTemp != null && gpuTemp >= GPU_FAN_HOT;
  const out: FanView[] = [];
  for (const s of all) {
    if (s.ruolo !== "ventola_case" && s.ruolo !== "gpu_ventola") continue;
    const gpu = s.ruolo === "gpu_ventola";
    const pct = gpu
      ? (all.find((x) => x.ruolo === "gpu_ventola_pct") ?? null)
      : (all.find((x) => x.ruolo === "ventola_case_pct" && x.etichetta === `${s.etichetta} (%)`) ?? null);
    const spinning = (s.valore ?? 0) > 0;
    let state: FanState = "gira";
    let note = pct?.valore != null ? `potenza richiesta ${formatSensor(pct.valore, "%")}` : "in funzione";
    if (!spinning && gpu) {
      state = gpuHot ? "ferma" : "riposo";
      note = gpuHot ? "ferma con la scheda calda" : gpuLoad >= GPU_WORKING_LOAD ? "ferma (scheda fresca)" : "ferma (a riposo)";
    } else if (!spinning) {
      state = fanStopped(s) ? "ferma" : "riposo";
      note = fanStopped(s) ? "ferma: prima girava" : "ferma";
    }
    out.push({ sensor: s, pct, gpu, state, note, turnSeconds: spinning ? fanTurnSeconds(s.valore) : null });
  }
  return out;
}

// ---------------------------------------------------------------------------------------------------------------
// The temperature gauges

export interface GaugeBand {
  from: number;
  to: number;
  stato: SensorState;
}

export interface GaugeScale {
  lo: number;
  hi: number;
  bands: GaugeBand[];
}

/** The gauge's scale for a threshold: from 20 °C to 15 °C past «caldo» (rounded to 5), the three bands on it. */
export function gaugeScale(soglia: { attenzione: number; caldo: number }): GaugeScale {
  const lo = 20;
  const hi = Math.ceil((soglia.caldo + 15) / 5) * 5;
  return {
    lo,
    hi,
    bands: [
      { from: lo, to: soglia.attenzione, stato: "ok" },
      { from: soglia.attenzione, to: soglia.caldo, stato: "attenzione" },
      { from: soglia.caldo, to: hi, stato: "caldo" },
    ],
  };
}

/** The band a value falls in (the same rule as the backend's `soglie.classifica`: «attenzione» from its threshold,
 * «caldo» from its own); null without a value. */
export function gaugeBand(valore: number | null | undefined, soglia: { attenzione: number; caldo: number }): SensorState | null {
  if (valore == null || !Number.isFinite(valore)) return null;
  if (valore >= soglia.caldo) return "caldo";
  if (valore >= soglia.attenzione) return "attenzione";
  return "ok";
}

/** Where a value sits on the scale, 0…1 (clamped). */
export function gaugeFraction(valore: number | null | undefined, scale: Pick<GaugeScale, "lo" | "hi">): number {
  if (valore == null || !Number.isFinite(valore) || scale.hi <= scale.lo) return 0;
  return Math.min(1, Math.max(0, (valore - scale.lo) / (scale.hi - scale.lo)));
}

/** The temperatures to show as gauges: those with a threshold and a judged value (a nonsense reading is not), without
 * the CPU's «Core Max» (it follows the package). */
export function gaugeSensors(g: Pick<PcSensorGroup, "principali">): PcSensor[] {
  return g.principali.filter((s) => s.tipo === "Temperature" && s.soglia != null && s.stato != null && s.ruolo !== "cpu_core_max");
}

// ---------------------------------------------------------------------------------------------------------------
// The hero's chips and the power/load bars

export interface Chip {
  key: string;
  label: string;
  value: string;
  stato: SensorState | null;
}

/** CPU °C, GPU °C, the hottest disk, the total power (CPU + GPU): the ones that exist. */
export function heroChips(data: Pick<PcSensors, "gruppi">): Chip[] {
  const all = allSensors(data);
  const out: Chip[] = [];
  const cpu = byRole(all, "cpu_package");
  if (cpu) out.push({ key: "cpu", label: "Processore", value: formatSensor(cpu.valore, cpu.unita), stato: cpu.stato });
  const gpu = byRole(all, "gpu_core");
  if (gpu) out.push({ key: "gpu", label: "Scheda video", value: formatSensor(gpu.valore, gpu.unita), stato: gpu.stato });
  const disks = all.filter((s) => s.ruolo === "disco" && s.valore != null && s.stato != null);
  if (disks.length) {
    const hot = disks.reduce((a, b) => ((b.valore ?? 0) > (a.valore ?? 0) ? b : a));
    out.push({ key: "disco", label: disks.length > 1 ? "Disco più caldo" : "Disco", value: formatSensor(hot.valore, hot.unita), stato: hot.stato });
  }
  const watts = ["cpu_potenza", "gpu_potenza"].map((r) => byRole(all, r)?.valore).filter((v): v is number => v != null);
  if (watts.length) out.push({ key: "potenza", label: "Consumo", value: formatSensor(Math.round(watts.reduce((a, b) => a + b, 0)), "W").replace(",0", ""), stato: null });
  return out;
}

/** The full scale of a power/load bar: 100 for a %, else the largest of a default (CPU 150 W, GPU 200 W), the
 * value and the maximum LHM has seen. */
export function barMax(s: Pick<PcSensor, "unita" | "ruolo" | "valore" | "massimo">): number {
  if (s.unita === "%") return 100;
  const base = s.ruolo === "gpu_potenza" ? 200 : 150;
  return Math.max(base, s.valore ?? 0, s.massimo ?? 0);
}

/** The bars of a card: its power and load values (CPU/GPU W and %, RAM %, a disk's used space). */
export const BAR_ROLES = ["cpu_potenza", "cpu_carico", "ram_carico", "gpu_potenza", "gpu_carico", "disco_spazio"];

// ---------------------------------------------------------------------------------------------------------------
// The charts

export const PERIODS: { value: Period; label: string }[] = [
  { value: "24h", label: "24 ore" },
  { value: "7g", label: "7 giorni" },
  { value: "30g", label: "30 giorni" },
];

export const PERIOD_TEXT: Record<Period, string> = { "24h": "ultime 24 ore", "7g": "ultimi 7 giorni", "30g": "ultimi 30 giorni" };

/** The temperatures charted on a card: those with a history and a threshold, not «Core Max» nor the GPU's memory
 * and hot spot (they follow its core). */
export function chartSensors(g: Pick<PcSensorGroup, "principali">): PcSensor[] {
  return g.principali.filter((s) => s.storia && s.tipo === "Temperature" && s.soglia != null && !["cpu_core_max", "gpu_memoria", "gpu_hotspot"].includes(s.ruolo ?? ""));
}

export interface ChartGeometry {
  line: string;
  area: string;
  /** the attention threshold's height, 0 (top) … 1, null when off the scale */
  threshold: number | null;
  lo: number;
  hi: number;
}

/** The area chart in a `w`×`h` box: the values' range widened to show the attention threshold when it is near
 * (within 15 °C over the top), a little margin; "" paths with fewer than 2 points. */
export function chartGeometry(points: [number, number][], w: number, h: number, attenzione: number | null): ChartGeometry {
  if (points.length < 2) return { line: "", area: "", threshold: null, lo: 0, hi: 0 };
  const vs = points.map((p) => p[1]);
  let lo = Math.min(...vs);
  let hi = Math.max(...vs);
  if (attenzione != null && attenzione > hi && attenzione - hi <= 15) hi = attenzione;
  const pad = Math.max(1, (hi - lo) * 0.1);
  lo = Math.floor(lo - pad);
  hi = Math.ceil(hi + pad);
  const t0 = points[0][0];
  const t1 = points[points.length - 1][0];
  const x = (t: number) => (t1 === t0 ? 0 : ((t - t0) / (t1 - t0)) * w);
  const y = (v: number) => (1 - (v - lo) / (hi - lo)) * h;
  const line = points.map(([t, v], i) => `${i ? "L" : "M"}${x(t).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
  const area = `${line} L${x(t1).toFixed(1)},${h} L${x(t0).toFixed(1)},${h} Z`;
  const threshold = attenzione != null && attenzione >= lo && attenzione <= hi ? (hi - attenzione) / (hi - lo) : null;
  return { line, area, threshold, lo, hi };
}

/** The tooltip of a fan's «potenza richiesta» (its control %). */
export const FAN_PCT_HINT =
  "Quanta potenza la scheda madre (o la scheda video) chiede alla ventola; il numero grande sono i giri reali al minuto.";
