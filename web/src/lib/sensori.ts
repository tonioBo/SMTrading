/** «Sensori del PC»: labels, colours, formats and the refresh timing of the page. The thresholds themselves come from
 * the backend (`smtrading.sensoripc.soglie`, sent with each sensor), the only place they are defined. */
import type { PcSensor, PcSensors, SensorState, Verdict } from "@/api/hooks/sensori";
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

/** Milliseconds until the next refresh: just after the job's next reading (`aggiornato_at` + its interval + 20 s),
 * never sooner than 30 s nor later than the interval itself. */
export function nextRefreshMs(aggiornatoAt: string | null, now: Date, everyMinutes = 5): number {
  const every = Math.max(1, everyMinutes) * 60_000;
  if (!aggiornatoAt) return 60_000;
  const last = new Date(aggiornatoAt).getTime();
  if (Number.isNaN(last)) return every;
  const wait = last + every + 20_000 - now.getTime();
  return Math.min(every, Math.max(30_000, wait));
}

/** The history as [epoch ms, value] for the sparkline. */
export function historyPoints(points: [string, number][] | undefined): [number, number][] {
  return (points ?? []).map(([t, v]) => [new Date(t).getTime(), v] as [number, number]).filter(([t, v]) => !Number.isNaN(t) && Number.isFinite(v));
}
