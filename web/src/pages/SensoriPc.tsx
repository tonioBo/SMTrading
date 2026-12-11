/**
 * «Sensori del PC» (Matteo 11/12): the Windows host's temperatures, fans, power and loads as the worker job reads them
 * from LibreHardwareMonitor every minute.
 *
 * Top to bottom: the hero (the verdict with its icon, what is not ok, the time of the reading with a dot that pings
 * at each new one, chips for CPU, GPU, the hottest disk and the total power); the fans, each an icon turning at a
 * speed that follows its RPM (still and grey when stopped; the GPU's fan at rest says so); a card per part with its
 * temperatures as gauges (the ok / attenzione / caldo bands, min and max of 24 hours), power and load bars and the
 * other sensors folded; the charts of the temperatures (area, attention threshold) over 24 hours, 7 or 30 days.
 * With «riduci movimento» nothing turns nor pulses. The page refreshes itself just after each reading and when the
 * tab is back; a viewer reads it too.
 */
import { useId, useState, type CSSProperties } from "react";
import { CircleCheck, CircleHelp, CircuitBoard, Cpu, Fan, Flame, HardDrive, MonitorCog, RefreshCw, TriangleAlert, type LucideIcon } from "lucide-react";
import { useSensoriPc, type PcSensor, type PcSensorGroup, type PcSensors, type Period, type Verdict } from "@/api/hooks/sensori";
import { PageHeader } from "@/components/PageHeader";
import { StatusBadge } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatClock } from "@/lib/format";
import { useReducedMotion } from "@/lib/reducedMotion";
import {
  BAR_ROLES,
  PERIODS,
  FAN_PCT_HINT,
  PERIOD_TEXT,
  VERDICT_LABEL,
  barMax,
  chartGeometry,
  chartSensors,
  fanViews,
  formatSensor,
  gaugeFraction,
  gaugeScale,
  gaugeSensors,
  heroChips,
  historyPoints,
  problems,
  stateText,
  stateTone,
  type FanView,
} from "@/lib/sensori";
import { cn } from "@/lib/utils";

const ICONS: Record<PcSensorGroup["chiave"], LucideIcon> = {
  cpu: Cpu,
  gpu: MonitorCog,
  scheda_madre: CircuitBoard,
  dischi: HardDrive,
  ventole: Fan,
};

const FAN_ROLES = ["ventola_case", "ventola_case_pct", "gpu_ventola", "gpu_ventola_pct"];

const STROKE: Record<string, string> = { ok: "stroke-gain", attenzione: "stroke-warn", caldo: "stroke-loss" };

// -- the hero ---------------------------------------------------------------------------------------------------

const HERO: Record<Verdict, { icon: LucideIcon; box: string; text: string; glow: string }> = {
  ok: { icon: CircleCheck, box: "border-gain/40 from-gain/15", text: "text-gain", glow: "bg-gain/25" },
  attenzione: { icon: TriangleAlert, box: "border-warn/50 from-warn/15", text: "text-warn", glow: "bg-warn/25" },
  caldo: { icon: Flame, box: "border-loss/50 from-loss/15", text: "text-loss", glow: "bg-loss/25" },
  sconosciuto: { icon: CircleHelp, box: "border-border from-border/30", text: "text-muted", glow: "bg-border/40" },
};

function LiveDot({ stamp, live, reduced }: { stamp: string | null; live: boolean; reduced: boolean }) {
  const colour = live ? "bg-gain" : "bg-loss";
  return (
    <span className="relative inline-flex h-2.5 w-2.5" aria-hidden>
      {!reduced && live && <span key={stamp ?? ""} data-testid="pulse" className={cn("sensori-ping absolute inline-flex h-full w-full rounded-full", colour)} />}
      <span className={cn("relative inline-flex h-2.5 w-2.5 rounded-full", colour)} />
    </span>
  );
}

function Hero({ data, reduced }: { data: PcSensors; reduced: boolean }) {
  const look = HERO[data.verdetto];
  const Icon = look.icon;
  const issues = problems(data);
  const chips = heroChips(data);
  return (
    <section role="region" aria-label="Stato complessivo" className={cn("relative overflow-hidden rounded-xl border bg-card bg-gradient-to-br via-card to-card p-5 sm:p-6", look.box)}>
      <div aria-hidden className={cn("pointer-events-none absolute -right-20 -top-24 h-64 w-64 rounded-full blur-3xl", look.glow)} />
      <div className="relative flex flex-col gap-4 sm:flex-row sm:items-start">
        <div className="flex min-w-0 flex-1 items-start gap-4">
          <div className={cn("flex h-14 w-14 shrink-0 items-center justify-center rounded-full border border-border/70 bg-bg/60", look.text)}>
            <Icon className="h-8 w-8" aria-hidden />
          </div>
          <div className="min-w-0">
            <p className="text-xs font-medium uppercase tracking-wider text-muted">Stato del PC</p>
            <p className={cn("text-3xl font-semibold leading-tight tracking-tight", look.text)}>{VERDICT_LABEL[data.verdetto]}</p>
            {data.verdetto === "sconosciuto" ? (
              <p className="mt-1 text-sm">Nessuna lettura ancora: la prima arriva entro un minuto dall'avvio del worker.</p>
            ) : issues.length === 0 ? (
              <p className="mt-1 text-sm">Temperature e ventole nella norma.</p>
            ) : (
              <ul className="mt-1 list-disc space-y-0.5 pl-5 text-sm" aria-label="Da controllare">
                {issues.map((p) => (
                  <li key={p}>{p}</li>
                ))}
              </ul>
            )}
          </div>
        </div>
        {data.letto_at && (
          <div className="flex items-center gap-2 self-start rounded-full border border-border/70 bg-bg/60 px-3 py-1 text-xs">
            <LiveDot stamp={data.aggiornato_at} live={data.raggiungibile} reduced={reduced} />
            <span>{`Ultimo aggiornamento ${formatClock(data.letto_at)}`}</span>
          </div>
        )}
      </div>
      {chips.length > 0 && (
        <ul className="relative mt-5 grid grid-cols-2 gap-2 sm:grid-cols-4" aria-label="In breve">
          {chips.map((c) => (
            <li key={c.key} className="rounded-lg border border-border/70 bg-bg/60 px-3 py-2 backdrop-blur">
              <div className="truncate text-xs text-muted">{c.label}</div>
              <div className={cn("num text-xl font-semibold", stateText(c.stato))}>{c.value}</div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

// -- the fans ---------------------------------------------------------------------------------------------------

const BLADES = 7;

function fanLabel(view: FanView): string {
  const s = view.sensor;
  const rpm = s.valore != null ? formatSensor(s.valore, s.unita) : "nessun valore";
  const pct = view.pct?.valore != null ? `, potenza richiesta ${formatSensor(view.pct.valore, "%")}` : "";
  return `${s.etichetta}: ${rpm}${pct}${view.state === "gira" ? "" : `, ${view.note}`}`;
}

function FanIcon({ view, reduced }: { view: FanView; reduced: boolean }) {
  const moving = view.turnSeconds != null && !reduced;
  const colour = view.state === "gira" ? "text-accent" : view.state === "riposo" ? "text-muted opacity-50" : view.gpu ? "text-loss" : "text-warn";
  const style: CSSProperties | undefined = moving ? { animationDuration: `${view.turnSeconds}s` } : undefined;
  return (
    <div role="img" aria-label={fanLabel(view)} className={cn("relative h-24 w-24", colour)}>
      <svg viewBox="0 0 100 100" className="absolute inset-0 h-full w-full" aria-hidden>
        <circle cx="50" cy="50" r="47" className="fill-current opacity-[0.06]" />
        <circle cx="50" cy="50" r="47" fill="none" className="stroke-current opacity-30" strokeWidth="2" />
        {[45, 135, 225, 315].map((a) => (
          <circle key={a} cx={50 + 41 * Math.cos((a * Math.PI) / 180)} cy={50 + 41 * Math.sin((a * Math.PI) / 180)} r="2" className="fill-current opacity-30" />
        ))}
      </svg>
      <div data-testid="fan-rotor" data-moving={moving ? "true" : "false"} className={cn("absolute inset-0", moving && "animate-spin motion-reduce:animate-none")} style={style}>
        <svg viewBox="0 0 100 100" className="h-full w-full" aria-hidden>
          {Array.from({ length: BLADES }, (_, i) => (
            <path key={i} transform={`rotate(${(i * 360) / BLADES} 50 50)`} d="M50 50 C 45 40, 46 22, 58 10 C 68 14, 70 30, 50 50 Z" className="fill-current opacity-80" />
          ))}
          <circle cx="50" cy="50" r="11" strokeWidth="2" className="fill-bg stroke-current" />
          <circle cx="50" cy="50" r="3.5" className="fill-current" />
        </svg>
      </div>
    </div>
  );
}

function FanTile({ view, reduced }: { view: FanView; reduced: boolean }) {
  const s = view.sensor;
  const pct = view.pct?.valore;
  const alarm = view.state === "ferma" ? (view.gpu ? "text-loss" : "text-warn") : "";
  return (
    <div data-testid={`ventola-${s.id}`} className={cn("flex min-w-0 flex-col items-center rounded-xl border border-border/60 bg-bg/40 p-4 text-center", view.state === "ferma" && "border-warn/60")}>
      <FanIcon view={view} reduced={reduced} />
      <div className="mt-3 w-full truncate text-sm font-medium" title={s.nome}>
        {view.gpu ? "Scheda video" : s.etichetta}
      </div>
      <div className={cn("num text-2xl font-semibold leading-tight", view.state === "riposo" && "text-muted", alarm)}>
        {formatSensor(s.valore, "")}
        <span className="ml-1 font-sans text-xs font-normal text-muted">giri/min</span>
      </div>
      <div className={cn("text-xs", alarm ? cn("font-medium", alarm) : "text-muted")}
           title={view.state === "gira" && view.pct ? FAN_PCT_HINT : undefined}>{view.note}</div>
      {pct != null && (
        <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-border/60" aria-hidden>
          <div className="h-full rounded-full bg-accent/80 transition-[width] duration-700 motion-reduce:transition-none" style={{ width: `${Math.min(100, Math.max(0, pct))}%` }} />
        </div>
      )}
    </div>
  );
}

function FansCard({ fans, group, reduced }: { fans: FanView[]; group: PcSensorGroup | undefined; reduced: boolean }) {
  const stato = fans.some((f) => f.state === "ferma") ? "attenzione" : (group?.stato ?? "ok");
  return (
    <Card role="region" aria-label="Ventole" className={cn(stato === "attenzione" && "border-warn/60", stato === "caldo" && "border-loss/60")}>
      <CardHeader className="flex flex-row items-start justify-between gap-2 space-y-0 pb-3">
        <div className="min-w-0">
          <CardTitle className="flex items-center gap-2 text-base">
            <Fan className="h-4 w-4 shrink-0 text-muted" aria-hidden />
            Ventole
          </CardTitle>
          {group && group.hardware.length > 0 && <p className="mt-1 truncate text-xs text-muted">{group.hardware.join(" · ")}</p>}
        </div>
        <StatusBadge tone={stateTone(stato)}>{VERDICT_LABEL[stato]}</StatusBadge>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
          {fans.map((f) => (
            <FanTile key={f.sensor.id} view={f} reduced={reduced} />
          ))}
        </div>
        {group && <p className="text-sm text-muted">{group.spiegazione}</p>}
      </CardContent>
    </Card>
  );
}

// -- the gauges and bars ----------------------------------------------------------------------------------------

const ARC_R = 40;

function arcPoint(f: number): [number, number] {
  const a = Math.PI * (1 - f);
  return [50 + ARC_R * Math.cos(a), 52 - ARC_R * Math.sin(a)];
}

function arc(f0: number, f1: number): string {
  const [x0, y0] = arcPoint(f0);
  const [x1, y1] = arcPoint(f1);
  return `M${x0.toFixed(2)},${y0.toFixed(2)} A${ARC_R},${ARC_R} 0 0 1 ${x1.toFixed(2)},${y1.toFixed(2)}`;
}

function Gauge({ s, range }: { s: PcSensor; range: [number, number] | undefined }) {
  const soglia = s.soglia!;
  const scale = gaugeScale(soglia);
  const f = gaugeFraction(s.valore, scale);
  const [nx, ny] = arcPoint(f);
  const stroke = STROKE[s.stato ?? "ok"];
  const label = `${s.etichetta}: ${formatSensor(s.valore, s.unita)}, ${VERDICT_LABEL[s.stato ?? "ok"].toLowerCase()} (attenzione da ${soglia.attenzione} °C, caldo da ${soglia.caldo} °C)`;
  return (
    <div className="min-w-0 rounded-lg border border-border/60 bg-bg/40 p-3" data-testid={`sensore-${s.id}`}>
      <div className="truncate text-xs text-muted" title={s.nome}>
        {s.etichetta}
      </div>
      <div className="relative mx-auto w-full max-w-[200px]">
        <svg viewBox="0 0 100 58" className="w-full" role="img" aria-label={label}>
          {scale.bands.map((b) => (
            <path key={b.stato} data-band={b.stato} d={arc(gaugeFraction(b.from, scale), gaugeFraction(b.to, scale))} fill="none" strokeWidth="7" className={cn(STROKE[b.stato], "opacity-25")} />
          ))}
          {f > 0 && <path d={arc(0, f)} fill="none" strokeWidth="7" strokeLinecap="round" className={stroke} />}
          <circle cx={nx} cy={ny} r="5" strokeWidth="2.5" className={cn("fill-bg", stroke)} />
        </svg>
        <div className="absolute inset-x-0 bottom-0 text-center">
          <span className={cn("num text-2xl font-semibold leading-none", stateText(s.stato))}>{formatSensor(s.valore, s.unita)}</span>
        </div>
      </div>
      <div className="mt-1 text-center text-[11px] text-muted">
        {range ? `24 h: min ${formatSensor(range[0], s.unita)} · max ${formatSensor(range[1], s.unita)}` : `min ${formatSensor(s.minimo, s.unita)} · max ${formatSensor(s.massimo, s.unita)}`}
      </div>
    </div>
  );
}

function Bar({ s }: { s: PcSensor }) {
  const max = barMax(s);
  const pct = s.valore == null ? 0 : Math.min(100, Math.max(0, (s.valore / max) * 100));
  return (
    <div className="min-w-0" data-testid={`sensore-${s.id}`}>
      <div className="flex items-baseline justify-between gap-2 text-xs">
        <span className="truncate text-muted" title={s.nome}>
          {s.etichetta}
        </span>
        <span className="num shrink-0 text-sm font-semibold">{formatSensor(s.valore, s.unita)}</span>
      </div>
      <div
        role="meter"
        aria-label={s.etichetta}
        aria-valuemin={0}
        aria-valuemax={max}
        aria-valuenow={s.valore ?? 0}
        aria-valuetext={formatSensor(s.valore, s.unita)}
        className="mt-1 h-2 overflow-hidden rounded-full bg-border/60"
      >
        <div
          className={cn("h-full rounded-full bg-gradient-to-r transition-[width] duration-700 motion-reduce:transition-none", s.unita === "W" ? "from-warn/60 to-warn" : "from-accent/60 to-accent")}
          style={{ width: `${pct}%` }}
        />
      </div>
    </div>
  );
}

function PartCard({ g, estremi }: { g: PcSensorGroup; estremi: PcSensors["estremi"] }) {
  const Icon = ICONS[g.chiave] ?? Cpu;
  const gauges = gaugeSensors(g);
  const bars = g.principali.filter((s) => BAR_ROLES.includes(s.ruolo ?? ""));
  const shown = new Set([...gauges, ...bars].map((s) => s.id));
  const others = [...g.principali, ...g.altri].filter((s) => !shown.has(s.id) && !FAN_ROLES.includes(s.ruolo ?? ""));
  return (
    <Card role="region" aria-label={g.titolo} className={cn(g.stato === "attenzione" && "border-warn/60", g.stato === "caldo" && "border-loss/60")}>
      <CardHeader className="flex flex-row items-start justify-between gap-2 space-y-0 pb-3">
        <div className="min-w-0">
          <CardTitle className="flex items-center gap-2 text-base">
            <Icon className="h-4 w-4 shrink-0 text-muted" aria-hidden />
            {g.titolo}
          </CardTitle>
          {g.hardware.length > 0 && <p className="mt-1 truncate text-xs text-muted">{g.hardware.join(" · ")}</p>}
        </div>
        <StatusBadge tone={stateTone(g.stato)}>{VERDICT_LABEL[g.stato]}</StatusBadge>
      </CardHeader>
      <CardContent className="space-y-4">
        {gauges.length > 0 && (
          <div className="grid grid-cols-2 gap-2">
            {gauges.map((s) => (
              <Gauge key={s.id} s={s} range={estremi[s.id]} />
            ))}
          </div>
        )}
        {bars.length > 0 && (
          <div className="grid gap-3 sm:grid-cols-2">
            {bars.map((s) => (
              <Bar key={s.id} s={s} />
            ))}
          </div>
        )}
        <p className="text-sm text-muted">{g.spiegazione}</p>
        {others.length > 0 && (
          <details className="text-sm">
            <summary className="cursor-pointer text-muted">{`Altri sensori (${others.length})`}</summary>
            <dl className="mt-2 grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-0.5">
              {others.map((s) => (
                <div key={s.id} className="contents">
                  <dt className="truncate text-muted" title={s.nome}>
                    {s.etichetta}
                  </dt>
                  <dd className={cn("num text-right", stateText(s.stato))}>{formatSensor(s.valore, s.unita)}</dd>
                </div>
              ))}
            </dl>
          </details>
        )}
      </CardContent>
    </Card>
  );
}

// -- the charts -------------------------------------------------------------------------------------------------

const CHART_W = 300;
const CHART_H = 90;

function axisTime(ms: number, periodo: Period): string {
  const d = new Date(ms);
  return periodo === "24h"
    ? d.toLocaleTimeString("it-IT", { hour: "2-digit", minute: "2-digit" })
    : d.toLocaleDateString("it-IT", { day: "2-digit", month: "2-digit" });
}

function capital(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function AreaChart({ s, titolo, points, periodo }: { s: PcSensor; titolo: string; points: [string, number][] | undefined; periodo: Period }) {
  const id = `sensori-grad-${useId().replace(/[^a-zA-Z0-9]/g, "")}`;
  const pts = historyPoints(points);
  const geo = chartGeometry(pts, CHART_W, CHART_H, s.soglia?.attenzione ?? null);
  const vs = pts.map((p) => p[1]);
  return (
    <div className="min-w-0 rounded-lg border border-border/60 bg-bg/40 p-3" data-testid={`grafico-${s.id}`}>
      <div className="flex items-baseline justify-between gap-2">
        <div className="min-w-0">
          <div className="truncate text-xs text-muted">{titolo}</div>
          <div className="truncate text-sm font-medium">{s.etichetta}</div>
        </div>
        <div className={cn("num shrink-0 text-lg font-semibold", stateText(s.stato))}>{formatSensor(s.valore, s.unita)}</div>
      </div>
      {geo.line ? (
        <>
          <div className="relative mt-2">
            <svg viewBox={`0 0 ${CHART_W} ${CHART_H}`} preserveAspectRatio="none" className={cn("h-24 w-full", stateText(s.stato) || "text-accent")} role="img" aria-label={`${capital(PERIOD_TEXT[periodo])}: ${s.etichetta}`}>
              <defs>
                <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="currentColor" stopOpacity="0.35" />
                  <stop offset="100%" stopColor="currentColor" stopOpacity="0" />
                </linearGradient>
              </defs>
              <path d={geo.area} fill={`url(#${id})`} />
              <path d={geo.line} fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
            </svg>
            {geo.threshold != null && s.soglia && (
              <div data-testid="soglia" className="pointer-events-none absolute inset-x-0 border-t border-dashed border-warn/70" style={{ top: `${geo.threshold * 100}%` }}>
                <span className="absolute -top-4 right-0 rounded bg-card/80 px-1 text-[10px] text-warn">{`attenzione ${s.soglia.attenzione} °C`}</span>
              </div>
            )}
          </div>
          <div className="mt-1 flex justify-between gap-2 text-[10px] text-muted">
            <span>{axisTime(pts[0][0], periodo)}</span>
            <span className="num">{`min ${formatSensor(Math.min(...vs), s.unita)} · max ${formatSensor(Math.max(...vs), s.unita)}`}</span>
            <span>{axisTime(pts[pts.length - 1][0], periodo)}</span>
          </div>
        </>
      ) : (
        <p className="mt-2 text-xs text-muted">Servono almeno due letture per il grafico.</p>
      )}
    </div>
  );
}

function Charts({ data, periodo, onPeriodo }: { data: PcSensors; periodo: Period; onPeriodo: (p: Period) => void }) {
  const charts = data.gruppi.flatMap((g) => chartSensors(g).map((s) => ({ g, s })));
  if (charts.length === 0) return null;
  const shown = data.periodo ?? periodo;
  return (
    <Card role="region" aria-label="Andamento">
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 space-y-0 pb-3">
        <div>
          <CardTitle className="text-base">Andamento</CardTitle>
          <p className="mt-1 text-xs text-muted">{`Temperature, ${PERIOD_TEXT[shown]}: la linea tratteggiata è la soglia di attenzione.`}</p>
        </div>
        <div className="flex flex-wrap gap-1" role="group" aria-label="Periodo">
          {PERIODS.map((p) => (
            <Button key={p.value} size="sm" variant={p.value === periodo ? "secondary" : "ghost"} aria-pressed={p.value === periodo} onClick={() => onPeriodo(p.value)}>
              {p.label}
            </Button>
          ))}
        </div>
      </CardHeader>
      <CardContent className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {charts.map(({ g, s }) => (
          <AreaChart key={s.id} s={s} titolo={g.titolo} points={data.storia[s.id]} periodo={shown} />
        ))}
      </CardContent>
    </Card>
  );
}

// -- the page ---------------------------------------------------------------------------------------------------

export default function SensoriPc() {
  const [periodo, setPeriodo] = useState<Period>("24h");
  const { data, isError, isFetching, refetch } = useSensoriPc(periodo);
  const reduced = useReducedMotion();
  const fans = data ? fanViews(data) : [];
  const fanGroup = data?.gruppi.find((g) => g.chiave === "ventole");
  return (
    <div className="space-y-6">
      <PageHeader title="Sensori del PC">
        <Button size="sm" variant="outline" onClick={() => void refetch()} disabled={isFetching} aria-label="Aggiorna">
          <RefreshCw className={cn(isFetching && !reduced && "animate-spin")} />
          <span className="max-sm:sr-only">Aggiorna</span>
        </Button>
      </PageHeader>
      {isError && <p className="text-loss">Impossibile leggere i sensori del PC</p>}
      {!data ? (
        !isError && <p className="text-sm text-muted">Caricamento…</p>
      ) : (
        <>
          {!data.raggiungibile && data.aggiornato_at && (
            <div role="alert" className="rounded-lg border border-loss/60 bg-loss/10 p-4 text-sm">
              <p className="font-semibold text-loss">LibreHardwareMonitor non risponde{data.errore ? ` (${data.errore})` : ""}.</p>
              <p className="mt-1">
                {`Ultimo tentativo alle ${formatClock(data.aggiornato_at)}. Controlla che sul PC LibreHardwareMonitor sia aperto con il server web attivo (porta 8085).`}
                {data.letto_at ? ` Sotto c'è l'ultima lettura riuscita, delle ${formatClock(data.letto_at)}.` : ""}
              </p>
            </div>
          )}
          <Hero data={data} reduced={reduced} />
          {fans.length > 0 && <FansCard fans={fans} group={fanGroup} reduced={reduced} />}
          <div className="grid gap-4 md:grid-cols-2">
            {data.gruppi
              .filter((g) => g.chiave !== "ventole")
              .map((g) => (
                <PartCard key={g.chiave} g={g} estremi={data.estremi ?? {}} />
              ))}
          </div>
          <Charts data={data} periodo={periodo} onPeriodo={setPeriodo} />
          <p className="text-xs text-muted">Letti dal PC ogni minuto; la pagina si aggiorna da sola. Sotto le lancette, minimo e massimo delle ultime 24 ore.</p>
        </>
      )}
    </div>
  );
}
