/** «Plancia», the portal's home (owner 12/12, proposal A): the pure parts of its strip and tiles. */
import type { GpuAdesso, GpuNotizia, GpuRiassunti } from "@/api/hooks/gpu";
import type { ConferenceCallItem } from "@/api/hooks/conferenceCall";
import type { PcSensors } from "@/api/hooks/sensori";
import type { GoalProgress, LabTrial, RicercaCandidata, RicercaOverview } from "@/api/types";
import type { StatusTone } from "@/components/StatusBadge";
import { CRITERIA, TRIAL_END } from "@/lib/lab";
import { fanViews, heroChips, stateTone } from "@/lib/sensori";

export interface StripItem {
  key: "cpu" | "gpu" | "ventole" | "modello";
  label: string;
  value: string;
  tone: StatusTone;
}

type ModelState = GpuAdesso["modello"]["stato"];

/** The local model as the worker last saw it. */
export function modelReach(stato: ModelState | undefined): { text: string; tone: StatusTone } {
  switch (stato) {
    case "caricato":
      return { text: "raggiungibile, caricato", tone: "ok" };
    case "dormiente":
      return { text: "raggiungibile", tone: "ok" };
    case "irraggiungibile":
      return { text: "non raggiungibile", tone: "danger" };
    case "spento":
      return { text: "spento", tone: "neutral" };
    default:
      return { text: "nessun dato", tone: "neutral" };
  }
}

/** The PC strip: CPU and GPU temperature, the fans spinning, the local model reachable. */
export function pcStrip(sensors: Pick<PcSensors, "gruppi"> | undefined, model: ModelState | undefined): StripItem[] {
  const chips = sensors ? heroChips(sensors) : [];
  const chip = (key: "cpu" | "gpu", label: string): StripItem => {
    const c = chips.find((x) => x.key === key);
    return { key, label, value: c?.value ?? "—", tone: c ? stateTone(c.stato) : "neutral" };
  };
  const fans = sensors ? fanViews(sensors) : [];
  const spinning = fans.filter((f) => f.state === "gira").length;
  const fan: StripItem = fans.length
    ? { key: "ventole", label: "Ventole", value: `${spinning} di ${fans.length} girano`, tone: fans.some((f) => f.state === "ferma") ? "danger" : "ok" }
    : { key: "ventole", label: "Ventole", value: "—", tone: "neutral" };
  const reach = modelReach(model);
  return [chip("cpu", "CPU"), chip("gpu", "GPU"), fan, { key: "modello", label: "Modello locale", value: reach.text, tone: reach.tone }];
}

const gainGoal = (g: GoalProgress) => g.kind === "min" || g.kind === "cap";

/** The first gain goal (minimum or cap) of one account: its progress is net of deposits (owner 11/12). */
export function accountGoal(goals: GoalProgress[] | undefined, portfolioId: string): GoalProgress | null {
  return goals?.find((g) => g.scope === "portfolio" && g.portfolio_id === portfolioId && gainGoal(g)) ?? null;
}

/** The first gain goal over the total (only the real accounts count in it, owner 09/12). */
export function totalGoal(goals: GoalProgress[] | undefined): GoalProgress | null {
  return goals?.find((g) => g.scope === "total" && gainGoal(g)) ?? null;
}

/** An average tone -2..+2 as a position 0..100 on its bar (null without a tone). */
export function tonePosition(tono: string | null): number | null {
  if (tono == null) return null;
  const n = Number(tono);
  if (!Number.isFinite(n)) return null;
  return Math.min(100, Math.max(0, ((n + 2) / 4) * 100));
}

const ROME_DAY = new Intl.DateTimeFormat("sv-SE", { timeZone: "Europe/Rome", year: "numeric", month: "2-digit", day: "2-digit" });

/** «YYYY-MM-DD» of a moment in Rome. */
export function romeDay(d: Date): string {
  return ROME_DAY.format(d);
}

/** The digests served to the agents today. */
export function servedToday(serviti: GpuRiassunti["serviti"], now: Date): number {
  return serviti.find((s) => s.giorno === romeDay(now))?.riassunti ?? 0;
}

/** The conference calls summarised today. */
export function callsToday(calls: ConferenceCallItem[], now: Date): number {
  const today = romeDay(now);
  return calls.filter((c) => c.riassunta_at && romeDay(new Date(c.riassunta_at)) === today).length;
}

/** Why a grave news item matters to us (the sentinel's case). */
export function sentinellaCase(per: GpuNotizia["avviso_per"]): string {
  if (per === "portafoglio") return "titolo in portafoglio";
  if (per === "osservazione") return "titolo in osservazione";
  if (per === "indiretto") return "tocca un titolo in portafoglio";
  return "titolo non in portafoglio";
}

const DAY_MS = 86_400_000;

function dayMonth(iso: string): string {
  const [, m, d] = romeDay(new Date(iso)).split("-");
  return `${d}/${m}`;
}

export interface TrialView {
  open: boolean;
  /** the value against the trial's share (0..100) */
  fill: number;
  /** the change on the share, % */
  changePct: number | null;
  detail: string;
  status: string;
}

/** A Laboratorio trial on its hidden 4.000 € portfolio: value against the share, the days, how it ended. */
export function trialView(t: LabTrial, now: Date): TrialView {
  const value = t.equity_eur == null ? null : Number(t.equity_eur);
  const fill = value == null ? 0 : Math.min(100, Math.max(0, (value / CRITERIA.shareEur) * 100));
  const changePct = value == null ? null : Math.round(((value - CRITERIA.shareEur) / CRITERIA.shareEur) * 10_000) / 100;
  const end = t.finita_at ? new Date(t.finita_at) : now;
  const day = Math.max(1, Math.floor((Date.parse(romeDay(end)) - Date.parse(romeDay(new Date(t.iniziata_at)))) / DAY_MS) + 1);
  const positions = `${t.positions} ${t.positions === 1 ? "posizione aperta" : "posizioni aperte"}`;
  if (!t.finita_at) return { open: true, fill, changePct, detail: `giorno ${day} · ${positions}`, status: "in corso" };
  const why = TRIAL_END[t.motivo ?? ""] ?? t.motivo ?? "finita";
  return { open: false, fill, changePct, detail: `${day} giorni`, status: `finita il ${dayMonth(t.finita_at)}: ${why}` };
}

const GIORNI_PROVA = CRITERIA.days;

export interface RicercaRow {
  ref: string;
  nome: string;
  strategia: string;
  status: string;
  tone: StatusTone;
}

/** The night research's candidates worth a look: those in trial, then the proposals to the CEO, then the newest
 * waiting; at most `n`. */
export function ricercaRows(data: Pick<RicercaOverview, "candidate" | "in_prova">, n: number): RicercaRow[] {
  const row = (c: RicercaCandidata, status: string, tone: StatusTone): RicercaRow => ({ ref: c.ref, nome: c.nome, strategia: c.strategia, status, tone });
  const trials = data.in_prova.map((c) =>
    row(c, c.criteri ? `in prova, giorno ${c.criteri.trading_days} di ${GIORNI_PROVA}` : "in prova", "info"));
  const proposals = data.candidate.filter((c) => c.stato === "proposta").map((c) => row(c, "proposta al CEO", "ok"));
  const waiting = data.candidate
    .filter((c) => c.stato === "in_attesa")
    .sort((a, b) => b.in_attesa_dal.localeCompare(a.in_attesa_dal))
    .map((c) => row(c, "in lista d'attesa", "neutral"));
  return [...trials, ...proposals, ...waiting].slice(0, n);
}
