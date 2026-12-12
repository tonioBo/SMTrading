/** The TV screen «Sperimentatore»: the Laboratorio at a glance, read only and without
 * interaction (no rows to open: only what fits a compact line). Large type, high contrast,
 * sizes in `em` of the TV root like the other screens. The strategies by state (in prova,
 * attive, scartate) with their key numbers, the latest trials in one line each (a failure's
 * reason without its traceback: the server sends one line), last night, the next one and the
 * cage. Same words as the portal page (pages/Sperimentatore.tsx, lib/lab.ts). */
import type { TvLabData, TvLabRun, TvLabStrategy } from "@/api/tvTypes";
import { Linea } from "@/components/Linea";
import { formatClock, formatMoney } from "@/lib/format";
import { criteriaView, metricsText } from "@/lib/lab";
import { strategyStatus } from "@/lib/strategyStatus";
import { AutoScroll } from "@/tv/AutoScroll";
import { Empty, Panel, TV_COLORS, Waiting } from "@/tv/screens";
import { usePoll } from "@/tv/usePoll";

export const LAB_MS = 60_000;
/** the trials that fit the bottom row of a 16:9 screen */
export const RUNS_SHOWN = 7;
/** the strategies of each group that fit a column (the rest: «e altre N») */
export const GROUP_SHOWN: Record<string, number> = { in_prova: 3, attive: 3, scartate: 4 };

const INFO = "#7cc4ff";
const TONE_COLOR: Record<string, string> = { ok: TV_COLORS.ok, warn: TV_COLORS.warn, danger: TV_COLORS.bad, info: INFO, neutral: TV_COLORS.off };
const STATUS_COLOR: Record<string, string> = { ok: TV_COLORS.ok, attenzione: TV_COLORS.warn, problema: TV_COLORS.bad, spento: TV_COLORS.off };

const GROUP_TITLE: Record<string, string> = { in_prova: "In prova", attive: "Attive", scartate: "Scartate" };
const GROUP_EMPTY: Record<string, string> = {
  in_prova: "Nessuna strategia in prova",
  attive: "Nessuna strategia attiva",
  scartate: "Nessuna strategia scartata",
};
const RUN_STATUS: Record<string, { label: string; color: string }> = {
  queued: { label: "in coda", color: TV_COLORS.off },
  running: { label: "in corso", color: INFO },
  completed: { label: "completata", color: TV_COLORS.ok },
  failed: { label: "respinta", color: TV_COLORS.bad },
};
const LOOKAHEAD: Record<string, string> = {
  sbirciata: "guarda il futuro",
  non_deterministico: "non dà sempre lo stesso risultato",
  errore: "errore del codice",
};
const NIGHT: Record<string, { label: string; color: string }> = {
  ok: { label: "ok", color: TV_COLORS.ok },
  errore: { label: "codice in errore", color: TV_COLORS.bad },
  gabbia_ferma: { label: "gabbia ferma", color: TV_COLORS.warn },
};
const WEEKDAYS = ["domenica", "lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato"];
const ROME_DAY = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/Rome", year: "numeric", month: "2-digit", day: "2-digit" });

const runKind = (kind: string | null) => (kind === "holdout" ? "prova finale" : "prova sullo storico");
const dayLabel = (iso: string) => {
  const [, m, d] = iso.split("-");
  return `${d}/${m}`;
};

/** «oggi alle 22:40», «domani alle 22:40», «lunedì 14/12 alle 22:40» (Europe/Rome) */
export function nextNightText(iso: string, now: Date): string {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return iso;
  const day = ROME_DAY.format(at);
  const today = ROME_DAY.format(now);
  const tomorrow = ROME_DAY.format(new Date(now.getTime() + 24 * 3600_000));
  const time = formatClock(iso, at);
  if (day === today) return `oggi alle ${time}`;
  if (day === tomorrow) return `domani alle ${time}`;
  const weekday = WEEKDAYS[new Date(`${day}T12:00:00Z`).getUTCDay()];
  return `${weekday} ${dayLabel(day)} alle ${time}`;
}

/** The usage guard in one line: the nightly research's state, the usage and the threshold (of the 5 hours when the
 * 5-hour window paused it, else of the week). */
function guardText(g: NonNullable<TvLabData["guard"]>): { text: string; color?: string } {
  const fiveHour = g.state === "pausa" && g.paused_for === "five_hour";
  const week = g.week_pct == null ? "" : ` · settimana ${Math.round(g.week_pct)}%,`;
  const five = g.five_hour_pct == null ? "" : ` · 5 ore ${Math.round(g.five_hour_pct)}%,`;
  const tail = fiveHour
    ? `${five || " ·"} si ferma oltre il ${g.five_hour_threshold ?? 95}%`
    : `${week || " ·"} si ferma oltre il ${g.threshold}%`;
  const warnings = [g.state && g.data_old ? "dato vecchio" : "", g.state && g.stale ? "guardia senza controlli recenti" : ""].filter(Boolean);
  const extra = warnings.length ? ` (${warnings.join(", ")})` : "";
  switch (g.state) {
    case "attiva":
      return { text: `Ricerca notturna attiva${tail}${extra}`, color: warnings.length ? TV_COLORS.warn : undefined };
    case "pausa":
      if (fiveHour)
        return {
          text: `Ricerca notturna in pausa per le 5 ore${g.five_hour_resets_at ? ` fino alle ${formatClock(g.five_hour_resets_at)}` : ""}${tail}${extra}`,
          color: TV_COLORS.warn,
        };
      return { text: `Ricerca notturna in pausa per consumo${g.since ? ` dal ${formatClock(g.since, new Date(0))}` : ""}${tail}${extra}`, color: TV_COLORS.warn };
    case "spenta":
      return { text: `Ricerca notturna spenta a mano${tail}${extra}`, color: TV_COLORS.warn };
    default:
      return { text: `Guardia del consumo: nessun controllo ancora${tail}`, color: TV_COLORS.off };
  }
}

/** the key metrics of a run (return, max drawdown, trades) in words */
const keyMetrics = (m: Record<string, string | number> | null) => metricsText(m);

function RunText({ label, run }: { label: string; run: TvLabRun | null }) {
  if (!run) return null;
  const st = RUN_STATUS[run.status] ?? { label: run.status, color: TV_COLORS.off };
  return (
    <div className="truncate text-[0.95em] leading-[1.3]">
      <span className="text-[#a9b5dc]">{label}: </span>
      {run.status === "completed" ? (
        <span>{keyMetrics(run.metrics)}</span>
      ) : run.reason ? (
        <span style={{ color: TV_COLORS.bad }}>{run.reason}</span>
      ) : (
        <span style={{ color: st.color }}>{st.label}</span>
      )}
    </div>
  );
}

function Criteria({ s }: { s: TvLabStrategy }) {
  if (!s.criteria) return <div className="text-[0.95em] text-[#a9b5dc]">criteri non ancora misurati</div>;
  const items = criteriaView(s.criteria).filter((c) => c.key !== "vivo_vs_storico");
  return (
    <div className="flex flex-wrap gap-x-[0.7em] text-[0.95em] leading-[1.3]">
      {items.map((c) => (
        <span key={c.key} style={{ color: c.met ? TV_COLORS.ok : "#cfd8f5" }}>
          {c.text}
        </span>
      ))}
      {s.criteria.all_met && <b style={{ color: TV_COLORS.ok }}>criteri rispettati</b>}
    </div>
  );
}

function StrategyRow({ s, group }: { s: TvLabStrategy; group: string }) {
  const st = strategyStatus(s.status);
  return (
    <li aria-label={s.ref} className="border-t border-white/10 py-[0.3em] first:border-t-0 first:pt-0">
      <div className="flex items-baseline gap-[0.5em] text-[1.2em] leading-[1.25]">
        <b className="num">{s.ref}</b>
        {group !== "in_prova" && (
          <span className="text-[0.8em] font-semibold" style={{ color: TONE_COLOR[st.tone] }}>
            {st.label}
          </span>
        )}
        {s.over_cap && (
          <span className="text-[0.8em] font-semibold" style={{ color: TV_COLORS.warn }}>
            oltre il limite
          </span>
        )}
        <span className="min-w-0 flex-1 truncate text-[0.85em] text-[#cfd8f5]">{s.description ?? ""}</span>
      </div>
      {group === "in_prova" && (
        <>
          <RunText label="storico" run={s.development} />
          <RunText label="finale" run={s.holdout} />
          {!s.development && !s.holdout && <div className="text-[0.95em] text-[#a9b5dc]">nessuna prova ancora</div>}
        </>
      )}
      {group === "attive" && (
        <>
          <Criteria s={s} />
          {s.nights_without_signals > 0 && (
            <div className="text-[0.95em]" style={{ color: TV_COLORS.warn }}>
              {`${s.nights_without_signals} ${s.nights_without_signals === 1 ? "notte" : "notti"} di fila senza segnali`}
            </div>
          )}
        </>
      )}
      {group === "scartate" &&
        (s.reason ? (
          <div className="truncate text-[0.95em] text-[#cfd8f5]">{s.reason}</div>
        ) : s.development?.reason ? (
          <div className="truncate text-[0.95em]" style={{ color: TV_COLORS.bad }}>
            {s.development.reason}
          </div>
        ) : null)}
    </li>
  );
}

function Group({ g }: { g: TvLabData["groups"][number] }) {
  const title = GROUP_TITLE[g.key] ?? g.key;
  const shown = g.items.slice(0, GROUP_SHOWN[g.key] ?? 3);
  const more = g.count - shown.length;
  return (
    <section aria-label={title} className="flex min-h-0 flex-col overflow-hidden rounded-[0.8em] border border-white/15 bg-white/[.05] p-[0.9em]">
      <h2 className="mb-[0.5em] flex shrink-0 items-baseline gap-[0.5em] text-[1.05em] font-semibold uppercase tracking-[.12em] text-[#a9b5dc]">
        {title}
        <span className="num text-[1.2em] text-white">{g.count}</span>
      </h2>
      {g.items.length === 0 ? (
        <Empty>{GROUP_EMPTY[g.key] ?? "Nessuna strategia"}</Empty>
      ) : (
        <AutoScroll>
          <ul className="flex flex-col">
            {shown.map((s) => (
              <StrategyRow key={s.ref} s={s} group={g.key} />
            ))}
          </ul>
        </AutoScroll>
      )}
      {more > 0 && <div className="mt-auto shrink-0 pt-[0.3em] text-[1em] text-[#a9b5dc]">{`e altre ${more}`}</div>}
    </section>
  );
}

function Runs({ runs, now }: { runs: TvLabData["runs"]; now: Date }) {
  if (runs.length === 0) return <Empty>Nessuna prova ancora</Empty>;
  return (
    <ul aria-label="Ultime prove" className="flex flex-col">
      {runs.slice(0, RUNS_SHOWN).map((r) => {
        const st = RUN_STATUS[r.status] ?? { label: r.status, color: TV_COLORS.off };
        return (
          <li key={r.id} className="flex items-baseline gap-[0.6em] border-t border-white/10 py-[0.15em] text-[1.1em] leading-[1.3] first:border-t-0">
            <span className="num w-[6.4em] shrink-0 whitespace-nowrap text-[#a9b5dc]">{formatClock(r.at, now)}</span>
            <b className="num w-[4.2em] shrink-0">{r.ref ?? "—"}</b>
            <span className="w-[9.5em] shrink-0 whitespace-nowrap text-[#cfd8f5]">{runKind(r.kind)}</span>
            <b className="w-[6em] shrink-0 whitespace-nowrap" style={{ color: st.color }}>
              {st.label}
            </b>
            <span className="min-w-0 flex-1 truncate">
              {r.lookahead && <b style={{ color: TV_COLORS.bad }}>{`${LOOKAHEAD[r.lookahead] ?? r.lookahead} · `}</b>}
              {r.status === "completed" ? (
                <span>{keyMetrics(r.metrics)}</span>
              ) : r.reason ? (
                <span style={{ color: TV_COLORS.bad }}>{r.reason}</span>
              ) : null}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

function Night({ night }: { night: TvLabData["night"] }) {
  if (!night) return <Empty>Nessuna notte ancora</Empty>;
  const bad = night.items.filter((n) => n.status !== "ok");
  return (
    <div className="flex flex-col gap-[0.3em]">
      <div className="text-[1em] text-[#a9b5dc]">{`notte del ${dayLabel(night.day)}`}</div>
      <div className="flex flex-wrap gap-x-[0.8em] text-[1.3em] font-semibold">
        {(["ok", "errore", "gabbia_ferma"] as const)
          .filter((k) => night.counts[k] > 0)
          .map((k) => (
            <span key={k} style={{ color: NIGHT[k].color }}>{`${night.counts[k]} ${NIGHT[k].label}`}</span>
          ))}
      </div>
      {bad.length === 0 ? (
        <div className="text-[1.1em]" style={{ color: TV_COLORS.ok }}>
          Segnali calcolati per tutte le strategie
        </div>
      ) : (
        <ul className="flex flex-col gap-[0.2em] text-[1.05em]">
          {bad.slice(0, 5).map((n) => (
            <li key={n.ref} className="leading-[1.25]">
              <b className="num">{n.ref}</b> <span style={{ color: NIGHT[n.status]?.color ?? TV_COLORS.off }}>{NIGHT[n.status]?.label ?? n.status}</span>
              {n.message && <div className="truncate text-[0.9em] text-[#cfd8f5]">{n.message}</div>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function LabScreen() {
  const { data, failed } = usePoll<TvLabData>(() => "/api/tv-display/lab", LAB_MS);
  if (!data) return <Waiting failed={failed} />;
  const now = new Date(data.now);
  const { cage } = data;
  const cageColor = cage.up === false ? TV_COLORS.warn : (STATUS_COLOR[cage.status ?? ""] ?? TV_COLORS.off);
  const cageText = cage.up == null ? "Gabbia: nessuna notte ancora" : cage.up ? "Gabbia attiva" : "Gabbia ferma";
  const guard = data.guard ? guardText(data.guard) : null;
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-[0.8em]">
      <div className="flex items-start gap-[1.2em]">
        <div role="status" aria-label="Stato del Laboratorio" className="flex min-w-0 flex-1 flex-col gap-[0.15em]">
          <div className="flex min-w-0 items-baseline gap-[0.6em] text-[1.4em]">
            <span className="inline-block h-[0.6em] w-[0.6em] shrink-0 self-center rounded-full" style={{ background: cageColor }} aria-hidden />
            <b className="shrink-0" style={{ color: cageColor }}>
              {cageText}
            </b>
            {cage.summary && <span className="min-w-0 truncate text-[0.8em] text-[#cfd8f5]">{cage.summary}</span>}
          </div>
          <div className="flex flex-wrap gap-x-[1.2em] text-[1.1em] text-[#a9b5dc]">
            {cage.queued_jobs != null && cage.queued_jobs > 0 && <span>{`${cage.queued_jobs} ${cage.queued_jobs === 1 ? "lavoro" : "lavori"} in coda`}</span>}
            <span>{`posti liberi ${data.slots_free} di ${data.slots}`}</span>
            {data.prove && data.prove.aperte > 0 && (
              <span>{`${data.prove.aperte} ${data.prove.aperte === 1 ? "prova" : "prove"} nei portafogli nascosti ${formatMoney(data.prove.totale_eur, "EUR")} su ${formatMoney(data.prove.capitale_eur, "EUR")}`}</span>
            )}
            {data.prove?.items
              .filter((t) => !t.finita_at)
              .map((t) => (
                <span key={t.ref} className="inline-flex items-center gap-[0.4em]">
                  {`${t.ref} ${t.equity_eur ? formatMoney(t.equity_eur, "EUR") : "—"}`}
                  <Linea points={t.linea} label={`Andamento di ${t.ref}`} width={90} height={20} />
                </span>
              ))}
            {data.laboratorio && (
              <span>
                {`vecchio Laboratorio ${data.laboratorio.name} ${data.laboratorio.equity_eur ? formatMoney(data.laboratorio.equity_eur, "EUR") : "—"} · ${data.laboratorio.positions} ${data.laboratorio.positions === 1 ? "posizione aperta" : "posizioni aperte"}`}
              </span>
            )}
          </div>
          {guard && (
            <div role="status" aria-label="Guardia del consumo" className="truncate text-[1.1em] text-[#a9b5dc]" style={{ color: guard.color }}>
              {guard.text}
            </div>
          )}
        </div>
        <div role="status" aria-label="Prossima notte" className="shrink-0 text-[1.4em] font-semibold" style={{ color: data.night_running ? INFO : undefined }}>
          {data.night_running ? "Notte in corso" : `Prossima notte: ${nextNightText(data.next_night, now)}`}
        </div>
      </div>
      <div className="grid min-h-0 flex-1 grid-cols-3 grid-rows-[minmax(0,1.2fr)_minmax(0,1fr)] gap-[1em]">
        {data.groups.map((g) => (
          <Group key={g.key} g={g} />
        ))}
        <Panel title="Ultime prove" scroll className="col-span-2">
          <Runs runs={data.runs} now={now} />
        </Panel>
        <Panel title="Ultima notte" scroll>
          <Night night={data.night} />
        </Panel>
      </div>
      {data.notes.length > 0 && (
        <ul className="text-[1em] text-[#a9b5dc]">
          {data.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
