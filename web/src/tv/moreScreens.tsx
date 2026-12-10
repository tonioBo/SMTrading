/** The TV screens «Mercati di oggi», «Ordini ed esecuzioni» and «Andamento della
 * campagna»: large type, high contrast, no interaction (readable from 3–4 m on a 4K TV).
 * Sizes are in `em` of the TV root. The campaign chart is an inline SVG drawn at the TV's
 * scale (the portal charts are sized and themed for a desk screen), in the dashboard
 * «Andamento»'s language (tv/campaignTrend.ts on lib/totalTrend.ts): the «Totale» gain in
 * €, the goal's pace dashed, AVANTI/INDIETRO today, the portfolios ranked by € gained. */
import { useId } from "react";
import type { TvCampaignChartData, TvMarketsData, TvOrder, TvOrdersData } from "@/api/tvTypes";
import { formatClock, formatDecimal, formatMoney, formatPct, formatQty, signTone } from "@/lib/format";
import { chartNumber, signedNumber, type ChartPoint } from "@/lib/lineChart";
import { campaignTrend } from "@/tv/campaignTrend";
import { Empty, Panel, RealTag, TV_COLORS, Waiting } from "@/tv/screens";
import { usePoll } from "@/tv/usePoll";

export const MARKETS_MS = 30_000;
export const ORDERS_MS = 10_000;
export const CHART_MS = 60_000;
/** what the «Ordini ed esecuzioni» lists show; more than fits scrolls (AutoScroll) */
export const DECISIONS_SHOWN = 12;
export const ROWS_SHOWN = 20;

const tone = (v: string | null | undefined) => {
  const t = signTone(v);
  return t === "gain" ? TV_COLORS.ok : t === "loss" ? TV_COLORS.bad : undefined;
};

/** a tile's colour for a change in percent: grey at 0, full green/red from ±3% */
export function changeBg(pct: string | null | undefined): string {
  const n = Number(pct);
  if (pct == null || !Number.isFinite(n)) return "rgb(60,66,88)";
  const t = Math.min(1, Math.abs(n) / 3);
  const to = n >= 0 ? [22, 150, 98] : [196, 44, 72];
  const from = [60, 66, 88];
  const c = from.map((x, i) => Math.round(x + (to[i] - x) * t));
  return `rgb(${c.join(",")})`;
}

const dayLabel = (iso: string) => {
  const [, m, d] = iso.split("-");
  return `${d}/${m}`;
};

// -- Mercati di oggi ---------------------------------------------------------------------

// 6 rows × 2 columns: leaves room for the 11 sectors of the map on a 16:9 screen
const FOLLOWED_MAX = 12;
// 3 rows × 4 columns: the map never pushes the screen past its bottom edge
export const SECTOR_TILES_MAX = 12;

export function MarketsScreen() {
  const { data, failed } = usePoll<TvMarketsData>(() => "/api/tv-display/markets", MARKETS_MS);
  if (!data) return <Waiting failed={failed} />;
  const now = new Date(data.now);
  const groups = [...new Set(data.indices.map((i) => i.group))];
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-[0.8em]">
      <div
        role="status"
        aria-label="Stato dei mercati"
        className="flex items-baseline gap-[0.6em] text-[1.6em] font-semibold"
        style={{ color: data.open ? TV_COLORS.ok : TV_COLORS.warn }}
      >
        <span className="inline-block h-[0.6em] w-[0.6em] rounded-full" style={{ background: data.open ? TV_COLORS.ok : TV_COLORS.warn }} aria-hidden />
        {data.open ? "Mercati aperti" : data.closed_note}
        {data.as_of && <span className="num ml-auto shrink-0 whitespace-nowrap text-[0.6em] font-normal text-[#a9b5dc]">aggiornato alle {formatClock(data.as_of, now)}</span>}
      </div>
      <div className="grid min-h-0 flex-1 grid-cols-[minmax(0,1fr)_minmax(0,1.25fr)] gap-[1em]">
        <Panel title="Indici e materie prime" scroll>
          {data.indices.length === 0 ? (
            <Empty>Indici non disponibili</Empty>
          ) : (
            <div className="flex flex-col gap-[0.3em]">
              {groups.map((g) => (
                <div key={g}>
                  <div className="text-[0.85em] leading-[1.2] text-[#a9b5dc]">{g}</div>
                  <ul className="flex flex-col">
                    {data.indices
                      .filter((i) => i.group === g)
                      .map((i) => (
                        <li key={i.code} className="flex items-baseline justify-between gap-[1em] text-[1.12em] leading-[1.25]">
                          <span className="min-w-0 truncate">{i.label}</span>
                          <span className="num shrink-0 whitespace-nowrap">
                            {i.value != null ? `${formatDecimal(i.value, i.decimals)}${i.unit}` : "—"}{" "}
                            <b className="inline-block min-w-[5.5em] text-right" style={{ color: tone(i.change_pct) }}>
                              {i.change_pct != null ? formatPct(i.change_pct) : ""}
                            </b>
                          </span>
                        </li>
                      ))}
                  </ul>
                </div>
              ))}
            </div>
          )}
        </Panel>
        <div className="flex min-h-0 min-w-0 flex-col gap-[1em]">
          <Panel title="Titoli seguiti" scroll className="max-h-[55%]">
            {data.followed.length === 0 ? (
              <Empty>Nessun titolo in portafoglio o in osservazione con un prezzo</Empty>
            ) : (
              <ul className="grid grid-cols-2 gap-x-[1.2em] gap-y-[0.1em] text-[1.15em]">
                {data.followed.slice(0, FOLLOWED_MAX).map((f) => (
                  <li key={f.symbol} className="flex items-baseline justify-between gap-[0.6em]">
                    <b className="min-w-0 truncate">{f.symbol}</b>
                    <span className="num shrink-0 whitespace-nowrap">
                      {formatDecimal(f.last, 2)}{" "}
                      <b style={{ color: tone(f.change_pct) }}>{formatPct(f.change_pct)}</b>
                    </span>
                  </li>
                ))}
              </ul>
            )}
            {data.followed.length + data.followed_more > FOLLOWED_MAX && (
              <div className="mt-[0.3em] text-[1em] text-[#a9b5dc]">e altri {data.followed.length + data.followed_more - FOLLOWED_MAX}</div>
            )}
          </Panel>
          <Panel title={data.sectors ? `Mappa dei settori · ${data.sectors.label}` : "Mappa dei settori"} className="flex-1">
            {!data.sectors || data.sectors.tiles.length === 0 ? (
              <Empty>Mappa dei settori non disponibile</Empty>
            ) : (
              <ul aria-label="Mappa dei settori" className="grid min-h-0 flex-1 auto-rows-fr grid-cols-4 gap-[0.3em]">
                {data.sectors.tiles.slice(0, SECTOR_TILES_MAX).map((t) => (
                  <li
                    key={t.sector}
                    className="flex min-h-0 min-w-0 flex-col justify-center overflow-hidden rounded-[0.4em] px-[0.5em] py-[0.15em] text-white"
                    style={{ background: changeBg(t.avg_change_pct) }}
                  >
                    <span className="line-clamp-2 text-[0.95em] font-semibold leading-[1.1]">{t.sector}</span>
                    <span className="num text-[1.15em] font-bold leading-[1.2]">{formatPct(t.avg_change_pct)}</span>
                    <span className="text-[0.75em] leading-[1.1] opacity-90">
                      {t.up} su, {t.down} giù
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        </div>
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

// -- Ordini ed esecuzioni ----------------------------------------------------------------

const sideColor = (side: string) => (side === "buy" ? TV_COLORS.ok : TV_COLORS.bad);
const STATUS_COLOR: Record<string, string> = { filled: TV_COLORS.ok, rejected: TV_COLORS.bad, canceled: TV_COLORS.off, expired: TV_COLORS.off };

function orderLine(o: TvOrder): string {
  const size = o.contracts != null ? `${o.contracts} contr.` : o.qty ? formatQty(o.qty) : o.notional ? formatMoney(o.notional, "USD") : "";
  const filled = o.avg_fill_price && Number(o.filled_qty) > 0 ? ` a ${formatDecimal(o.avg_fill_price, 2)}` : "";
  return `${size} ${o.symbol} · ${o.status_label}${filled}`.trim();
}

function expectedText(e: TvOrdersData["decisions"][number]["expected"]): string | null {
  if (!e || e.return_pct == null) return null;
  const pct = formatPct(String(e.return_pct), 1);
  return e.horizon_days ? `atteso ${pct} in ${e.horizon_days} ${e.horizon_days === 1 ? "giorno" : "giorni"}` : `atteso ${pct}`;
}

export function OrdersScreen() {
  const { data, failed } = usePoll<TvOrdersData>(() => "/api/tv-display/orders", ORDERS_MS);
  if (!data) return <Waiting failed={failed} />;
  const now = new Date(data.now);
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-[0.8em]">
      <div role="status" aria-label="Giorno mostrato" className="text-[1.6em] font-semibold" style={{ color: data.today ? TV_COLORS.ok : TV_COLORS.warn }}>
        {data.today ? "Oggi" : `Oggi ancora nulla: ultimi del ${dayLabel(data.day)}`}
      </div>
      <div className="grid min-h-0 flex-1 grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)] gap-[1em]">
        <Panel title="Decisioni degli agenti" scroll>
          {data.decisions.length === 0 ? (
            <Empty>Nessuna decisione</Empty>
          ) : (
            <ul className="flex flex-col gap-[0.55em]">
              {data.decisions.slice(0, DECISIONS_SHOWN).map((d) => (
                <li key={d.id} className="border-l-[0.25em] border-white/25 pl-[0.6em]">
                  {/* one line that wraps between its parts, never inside one (a part that
                      does not fit goes on the next line, the agent's name truncates) */}
                  <div className="flex flex-wrap items-baseline gap-x-[0.6em] text-[1.35em] [&>*]:whitespace-nowrap">
                    <span className="num text-[0.8em] text-[#a9b5dc]">{formatClock(d.at, now)}</span>
                    <b style={{ color: d.orders[0] ? sideColor(d.orders[0].side) : "#ffffff" }}>{d.action}</b>
                    <b className="min-w-0 truncate">{d.symbols.join(", ")}</b>
                    <RealTag on={d.real} />
                    {d.confidence != null && <span className="num text-[#cfd8f5]">fiducia {d.confidence}%</span>}
                    {expectedText(d.expected) && <span className="num text-[#cfd8f5]">{expectedText(d.expected)}</span>}
                    <span className="ml-auto min-w-0 truncate text-[0.75em] text-[#a9b5dc]">{d.agent}</span>
                  </div>
                  {d.reason && <div className="line-clamp-2 text-[1.1em] text-[#cfd8f5]">{d.reason}</div>}
                  {d.orders.length > 0 && (
                    <div className="text-[1.05em] text-[#a9b5dc]">
                      {d.orders.map((o) => (
                        <span key={o.id} className="mr-[1em]">
                          → <span style={{ color: STATUS_COLOR[o.status] }}>{o.side_label} {orderLine(o)}</span>
                        </span>
                      ))}
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
          {data.decisions.length > DECISIONS_SHOWN && <div className="mt-[0.3em] text-[1em] text-[#a9b5dc]">e altre {data.decisions.length - DECISIONS_SHOWN}</div>}
        </Panel>
        <div className="flex min-h-0 min-w-0 flex-col gap-[1em]">
          <Panel title="Ordini" scroll className="max-h-[55%]">
            {data.orders.length === 0 ? (
              <Empty>Nessun ordine</Empty>
            ) : (
              <ul className="flex flex-col gap-[0.25em] text-[1.2em]">
                {data.orders.slice(0, ROWS_SHOWN).map((o) => (
                  <li key={o.id} className="flex items-baseline gap-[0.5em]">
                    <span className="num shrink-0 text-[#a9b5dc]">{formatClock(o.at, now)}</span>
                    <b className="shrink-0" style={{ color: sideColor(o.side) }}>{o.side_label}</b>
                    <span className="min-w-0 truncate" style={{ color: STATUS_COLOR[o.status] }}>
                      {orderLine(o)}
                    </span>
                    <RealTag on={o.real} />
                  </li>
                ))}
              </ul>
            )}
          </Panel>
          <Panel title="Esecuzioni" scroll className="flex-1">
            {data.fills.length === 0 ? (
              <Empty>Nessuna esecuzione</Empty>
            ) : (
              <ul className="flex flex-col gap-[0.25em] text-[1.2em]">
                {data.fills.slice(0, ROWS_SHOWN).map((f, i) => (
                  <li key={`${f.at}|${f.order_id}|${i}`} className="flex flex-wrap items-baseline justify-between gap-x-[0.8em]">
                    <span className="flex min-w-[10em] flex-1 items-baseline">
                      <span className="min-w-0 truncate">
                        <span className="num text-[#a9b5dc]">{formatClock(f.at, now)}</span> <b style={{ color: sideColor(f.side) }}>{f.side_label}</b> {f.symbol}
                      </span>
                      <RealTag on={f.real} />
                    </span>
                    <span className="num ml-auto shrink-0 whitespace-nowrap">
                      {formatQty(f.qty)} × {formatDecimal(f.price, 2)}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        </div>
      </div>
    </div>
  );
}

// -- Andamento della campagna ------------------------------------------------------------

const W = 1600;
const PAD = { l: 230, r: 40, t: 28, b: 70 };

const signedEur = (v: number, places = 2) => `${signedNumber(v, places)} €`;
const signedPct = (v: number) => `${signedNumber(v, 2)}%`;
const toneOf = (v: number) => (Number(v.toFixed(2)) < 0 ? TV_COLORS.bad : TV_COLORS.ok);
const shortDay = (t: number) => {
  const d = new Date(t);
  return `${String(d.getDate()).padStart(2, "0")}/${String(d.getMonth() + 1).padStart(2, "0")}`;
};

/**
 * The gain in € over the campaign (x: time from its start to its end): green above 0 €,
 * red below, the 0 € line solid, the goal's expected gain dashed; whole euros on the y
 * axis, the start, today and the end on the x axis. Drawn at the TV's scale.
 */
export function GainSvg({ gain, goal, from, to, height, ariaLabel }: { gain: ChartPoint[]; goal: ChartPoint[]; from: number; to: number; height: number; ariaLabel: string }) {
  const id = useId().replace(/:/g, "");
  const values = [0, ...gain.map((p) => p.v), ...goal.map((p) => p.v)];
  let lo = Math.min(...values);
  let hi = Math.max(...values);
  if (hi - lo < 1) [lo, hi] = [lo - 1, hi + 1];
  const pad = (hi - lo) * 0.08;
  lo -= pad;
  hi += pad;
  const span = Math.max(to - from, 1);
  const x = (t: number) => PAD.l + ((Math.min(Math.max(t, from), to) - from) / span) * (W - PAD.l - PAD.r);
  const y = (v: number) => PAD.t + (1 - (v - lo) / (hi - lo)) * (height - PAD.t - PAD.b);
  const ticks = [0, 1, 2, 3].map((k) => lo + ((hi - lo) * k) / 3);
  const line = (pts: ChartPoint[]) => pts.map((p, i) => `${i ? "L" : "M"}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join("");
  const zero = y(0);
  const last = gain[gain.length - 1];
  const area = gain.length > 0 ? `${line(gain)}L${x(last.t).toFixed(1)},${zero.toFixed(1)}L${x(gain[0].t).toFixed(1)},${zero.toFixed(1)}Z` : "";
  const today = last ? x(last.t) : null;
  const labels = [
    { at: x(from), text: shortDay(from), anchor: "start" },
    { at: x(to), text: shortDay(to - 1), anchor: "end" },
  ];
  if (today != null && today - x(from) > 180 && x(to) - today > 180) labels.push({ at: today, text: `oggi ${shortDay(last.t)}`, anchor: "middle" });
  return (
    <svg role="img" aria-label={ariaLabel} viewBox={`0 0 ${W} ${height}`} className="h-full w-full" preserveAspectRatio="xMidYMid meet">
      <defs>
        <clipPath id={`${id}-up`}>
          <rect x={0} y={0} width={W} height={Math.max(zero, 0)} />
        </clipPath>
        <clipPath id={`${id}-down`}>
          <rect x={0} y={zero} width={W} height={Math.max(height - zero, 0)} />
        </clipPath>
      </defs>
      {ticks.map((t) => (
        <g key={t}>
          <line x1={PAD.l} x2={W - PAD.r} y1={y(t)} y2={y(t)} stroke="rgba(255,255,255,.10)" strokeWidth={2} />
          <text x={PAD.l - 16} y={y(t) + 11} textAnchor="end" fontSize={32} fill={TV_COLORS.muted}>
            {signedEur(t, 0)}
          </text>
        </g>
      ))}
      {labels.map((l) => (
        <text key={l.text} x={l.at} y={height - 16} textAnchor={l.anchor} fontSize={32} fill={TV_COLORS.muted}>
          {l.text}
        </text>
      ))}
      <path data-area="up" d={area} fill={TV_COLORS.ok} fillOpacity={0.22} clipPath={`url(#${id}-up)`} />
      <path data-area="down" d={area} fill={TV_COLORS.bad} fillOpacity={0.22} clipPath={`url(#${id}-down)`} />
      <line data-line="zero" x1={PAD.l} x2={W - PAD.r} y1={zero} y2={zero} stroke="rgba(255,255,255,.55)" strokeWidth={3} />
      {goal.length > 0 && <path data-line="goal" d={line(goal)} fill="none" stroke={TV_COLORS.warn} strokeWidth={5} strokeDasharray="20 14" strokeLinecap="round" />}
      <path data-line="gain" d={line(gain)} fill="none" stroke={TV_COLORS.ok} strokeWidth={7} strokeLinejoin="round" strokeLinecap="round" clipPath={`url(#${id}-up)`} />
      <path data-line="gain-down" d={line(gain)} fill="none" stroke={TV_COLORS.bad} strokeWidth={7} strokeLinejoin="round" strokeLinecap="round" clipPath={`url(#${id}-down)`} />
      {last && <circle cx={x(last.t)} cy={y(last.v)} r={12} fill={toneOf(last.v)} />}
    </svg>
  );
}

export function CampaignChartScreen() {
  const { data, failed } = usePoll<TvCampaignChartData>(() => "/api/tv-display/campaign_chart", CHART_MS);
  if (!data) return <Waiting failed={failed} />;
  const { campaign } = data;
  const trend = campaignTrend(data);
  const twins = new Map(data.portfolios.filter((p) => p.twin).map((p) => [p.id, p.twin!]));
  const state = campaign.state === "in_corso" ? `giorno ${campaign.day} di ${campaign.total_days}` : campaign.state === "prima" ? "non ancora iniziata" : "conclusa";
  const head = trend?.head;
  const pace = head?.goal;
  return (
    <div className="grid min-h-0 flex-1 grid-cols-[minmax(0,2.1fr)_minmax(0,1fr)] gap-[1em]">
      <Panel title={trend?.realOnly ? "Guadagno dei conti reali" : "Guadagno del totale"}>
        {!trend || !head ? (
          <>
            <div className="mb-[0.3em] text-[1.3em] text-[#cfd8f5]">{state}</div>
            <Empty>{data.days.length === 0 ? `La campagna inizia il ${dayLabel(campaign.start)}` : "Nessun valore nei giorni della campagna"}</Empty>
          </>
        ) : (
          <>
            <div className="flex flex-wrap items-baseline gap-x-[0.6em] text-[1.4em]" data-testid="tv-trend-headline">
              <span className="font-medium">{trend.realOnly ? "Conti reali:" : "Totale:"}</span>
              <span className="num text-[2em] font-semibold leading-none" style={{ color: toneOf(head.gain_eur) }}>
                {signedEur(head.gain_eur)}
                {head.gain_pct != null && <span className="text-[0.6em]"> ({signedPct(head.gain_pct)})</span>}
              </span>
              <span className="text-[#cfd8f5]">
                {head.since} · {state}
              </span>
            </div>
            {pace && (
              <div className="mt-[0.3em] text-[1.35em]" data-testid="tv-trend-goal">
                <span className="text-[#a9b5dc]">Obiettivo oggi: </span>
                <span className="num">
                  {signedPct(pace.expected_pct)} ({signedEur(pace.expected_eur)})
                </span>
                <span className="text-[#a9b5dc]"> → </span>
                <b className="num whitespace-nowrap" style={{ color: pace.gap_eur >= 0 ? TV_COLORS.ok : TV_COLORS.bad }}>
                  {pace.gap_eur >= 0 ? "AVANTI" : "INDIETRO"} di {chartNumber(Math.abs(pace.gap_eur), 2)} €
                </b>
                <span className="ml-[0.6em] text-[0.8em] text-[#a9b5dc]">
                  {pace.name}: {signedPct(pace.target_pct)} entro il {shortDay(pace.end)}
                </span>
              </div>
            )}
            <div className="mt-[0.3em] min-h-0 flex-1">
              <GainSvg gain={trend.gain} goal={trend.goal} from={trend.from} to={trend.to} height={720} ariaLabel={`Guadagno del totale in euro ${head.since}${trend.goal.length > 0 ? ", con la linea dell'obiettivo" : ""}`} />
            </div>
            <div className="mt-[0.3em] flex flex-wrap gap-x-[1.5em] text-[1.05em] text-[#cfd8f5]">
              <span className="flex items-center gap-[0.4em]">
                <span className="inline-block h-[0.25em] w-[1.6em] rounded" style={{ background: TV_COLORS.ok }} aria-hidden />
                {trend.realOnly ? "guadagno dei conti reali" : "guadagno del totale"} (rosso sotto zero)
              </span>
              {trend.goal.length > 0 && (
                <span className="flex items-center gap-[0.4em]">
                  <span className="inline-block w-[1.6em] border-t-[0.2em] border-dashed" style={{ borderColor: TV_COLORS.warn }} aria-hidden />
                  dove dovremmo essere, giorno per giorno
                </span>
              )}
              {data.equity && (
                <span className="num ml-auto text-[#a9b5dc]">
                  {trend.realOnly ? "valore dei conti reali" : "valore totale"} {formatMoney(data.equity.current_eur, "EUR")}
                </span>
              )}
            </div>
          </>
        )}
      </Panel>
      <Panel title={head ? `Portafogli ${head.since}` : "Portafogli"} scroll>
        {!trend || trend.rank.rows.length === 0 ? (
          <Empty>Nessun portafoglio con valori</Empty>
        ) : (
          <ol className="flex flex-col gap-[0.7em]" aria-label="Classifica dei portafogli">
            {trend.rank.rows.map((r) => {
              const twin = twins.get(r.id);
              return (
                <li key={r.id} className="text-[1.2em]" data-testid="tv-rank-row">
                  <div className="flex items-baseline justify-between gap-[0.6em]">
                    <span className="min-w-0 truncate">{r.name}</span>
                    <span className="num shrink-0 whitespace-nowrap">
                      <b style={{ color: toneOf(r.change_eur) }}>{signedEur(r.change_eur)}</b>
                      {r.change_pct != null && <span className="ml-[0.4em] text-[0.8em] text-[#a9b5dc]">{signedPct(r.change_pct)}</span>}
                    </span>
                  </div>
                  <div className="relative mt-[0.2em] h-[0.7em] rounded bg-white/10" aria-hidden>
                    {trend.rank.axis > 0 && <span className="absolute inset-y-[-0.1em] w-[0.1em] bg-white/60" style={{ left: `${trend.rank.axis}%` }} />}
                    <span
                      className="absolute inset-y-0 rounded"
                      style={{ left: `${r.left}%`, width: `${Math.max(r.width, r.change_eur === 0 ? 0 : 0.8)}%`, background: r.change_eur < 0 ? TV_COLORS.bad : TV_COLORS.ok }}
                      data-testid="tv-rank-bar"
                    />
                  </div>
                  {twin && (
                    <div className="num mt-[0.15em] text-[0.8em] text-[#a9b5dc]" data-testid="tv-rank-twin">
                      gemello senza agenti {twin.change_pct != null ? formatPct(twin.change_pct) : "—"} · con agenti {twin.original_change_pct != null ? formatPct(twin.original_change_pct) : "—"}
                      {twin.since ? ` dal ${shortDay(Date.parse(twin.since))}` : ""}
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
        )}
        {twins.size > 0 && <p className="mt-[0.6em] text-[0.95em] text-[#a9b5dc]">gemello senza agenti: parte dal valore del suo originale e applica solo le regole approvate</p>}
        {trend && trend.real.rows.length > 0 && (
          <section className="mt-[0.8em]" data-testid="tv-real-section" aria-label="Conti reali, a parte">
            <div className="text-[1.1em] text-[#cfd8f5]">
              Conti reali <RealTag on /> <span className="text-[0.85em] text-[#a9b5dc]">denaro vero, non sommati nel totale</span>
            </div>
            <ol className="mt-[0.3em] flex flex-col gap-[0.4em]" aria-label="Conti reali">
              {trend.real.rows.map((r) => (
                <li key={r.id} className="flex items-baseline justify-between gap-[0.6em] text-[1.15em]" data-testid="tv-real-row">
                  <span className="min-w-0 truncate">{r.name}</span>
                  <span className="num shrink-0 whitespace-nowrap">
                    <b style={{ color: toneOf(r.change_eur) }}>{signedEur(r.change_eur)}</b>
                    {r.change_pct != null && <span className="ml-[0.4em] text-[0.8em] text-[#a9b5dc]">{signedPct(r.change_pct)}</span>}
                  </span>
                </li>
              ))}
            </ol>
          </section>
        )}
        {data.notes.length > 0 && (
          <ul className="mt-auto pt-[0.5em] text-[0.95em] text-[#a9b5dc]">
            {data.notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        )}
      </Panel>
    </div>
  );
}
