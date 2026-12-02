/** The TV screens «Mercati di oggi», «Ordini ed esecuzioni» and «Andamento della
 * campagna»: large type, high contrast, no interaction (readable from 3–4 m on a 4K TV).
 * Sizes are in `em` of the TV root. The campaign chart is an inline SVG drawn at the TV's
 * scale (the portal charts are sized and themed for a desk screen). */
import type { TvCampaignChartData, TvMarketsData, TvOrder, TvOrdersData } from "@/api/tvTypes";
import { formatClock, formatDecimal, formatMoney, formatPct, formatQty, signTone } from "@/lib/format";
import { Empty, Panel, TV_COLORS, Waiting } from "@/tv/screens";
import { usePoll } from "@/tv/usePoll";

export const MARKETS_MS = 30_000;
export const ORDERS_MS = 10_000;
export const CHART_MS = 60_000;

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
        {data.as_of && <span className="num ml-auto text-[0.6em] font-normal text-[#a9b5dc]">aggiornato alle {formatClock(data.as_of, now)}</span>}
      </div>
      <div className="grid min-h-0 flex-1 grid-cols-[1fr_1.25fr] gap-[1em]">
        <Panel title="Indici e materie prime">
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
                          <span className="truncate">{i.label}</span>
                          <span className="num whitespace-nowrap">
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
        <div className="flex min-h-0 flex-col gap-[1em]">
          <Panel title="Titoli seguiti">
            {data.followed.length === 0 ? (
              <Empty>Nessun titolo in portafoglio o in osservazione con un prezzo</Empty>
            ) : (
              <ul className="grid grid-cols-2 gap-x-[1.2em] gap-y-[0.1em] text-[1.15em]">
                {data.followed.slice(0, FOLLOWED_MAX).map((f) => (
                  <li key={f.symbol} className="flex items-baseline justify-between gap-[0.6em]">
                    <b>{f.symbol}</b>
                    <span className="num whitespace-nowrap">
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
  const size = o.qty ? formatQty(o.qty) : o.notional ? formatMoney(o.notional, "USD") : "";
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
      <div className="grid min-h-0 flex-1 grid-cols-[1.5fr_1fr] gap-[1em]">
        <Panel title="Decisioni degli agenti">
          {data.decisions.length === 0 ? (
            <Empty>Nessuna decisione</Empty>
          ) : (
            <ul className="flex flex-col gap-[0.55em]">
              {data.decisions.slice(0, 7).map((d) => (
                <li key={d.id} className="border-l-[0.25em] border-white/25 pl-[0.6em]">
                  <div className="flex items-baseline gap-[0.6em] text-[1.35em]">
                    <span className="num text-[0.8em] text-[#a9b5dc]">{formatClock(d.at, now)}</span>
                    <b style={{ color: d.orders[0] ? sideColor(d.orders[0].side) : "#ffffff" }}>{d.action}</b>
                    <b>{d.symbols.join(", ")}</b>
                    {d.confidence != null && <span className="num text-[#cfd8f5]">fiducia {d.confidence}%</span>}
                    {expectedText(d.expected) && <span className="num text-[#cfd8f5]">{expectedText(d.expected)}</span>}
                    <span className="ml-auto truncate text-[0.75em] text-[#a9b5dc]">{d.agent}</span>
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
          {data.decisions.length > 7 && <div className="mt-[0.3em] text-[1em] text-[#a9b5dc]">e altre {data.decisions.length - 7}</div>}
        </Panel>
        <div className="flex min-h-0 flex-col gap-[1em]">
          <Panel title="Ordini">
            {data.orders.length === 0 ? (
              <Empty>Nessun ordine</Empty>
            ) : (
              <ul className="flex flex-col gap-[0.25em] text-[1.2em]">
                {data.orders.slice(0, 9).map((o) => (
                  <li key={o.id} className="flex items-baseline gap-[0.5em]">
                    <span className="num text-[#a9b5dc]">{formatClock(o.at, now)}</span>
                    <b style={{ color: sideColor(o.side) }}>{o.side_label}</b>
                    <span className="truncate" style={{ color: STATUS_COLOR[o.status] }}>
                      {orderLine(o)}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
          <Panel title="Esecuzioni" className="flex-1">
            {data.fills.length === 0 ? (
              <Empty>Nessuna esecuzione</Empty>
            ) : (
              <ul className="flex flex-col gap-[0.25em] text-[1.2em]">
                {data.fills.slice(0, 9).map((f, i) => (
                  <li key={`${f.at}|${f.order_id}|${i}`} className="flex justify-between gap-[0.8em]">
                    <span>
                      <span className="num text-[#a9b5dc]">{formatClock(f.at, now)}</span> <b style={{ color: sideColor(f.side) }}>{f.side_label}</b> {f.symbol}
                    </span>
                    <span className="num whitespace-nowrap">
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

export interface SvgLine {
  key: string;
  label: string;
  color: string;
  values: (number | null)[];
  dashed?: boolean;
  bold?: boolean;
}

const W = 1600;
const PAD = { l: 210, r: 30, t: 24, b: 64 };

/** a line chart over `slots` days (index 0 = the first day), y from the values */
export function LineSvg({ lines, slots, labels, format, height, ariaLabel, width = W }: { lines: SvgLine[]; slots: number; labels: { at: number; text: string }[]; format: (v: number) => string; height: number; ariaLabel: string; width?: number }) {
  const W = width; // a narrow panel gets a narrow drawing, so the labels keep their size
  const all = lines.flatMap((l) => l.values.filter((v): v is number => v != null));
  let lo = Math.min(...all);
  let hi = Math.max(...all);
  if (!all.length) [lo, hi] = [0, 1];
  if (hi - lo < 1e-9) [lo, hi] = [lo - 1, hi + 1];
  const pad = (hi - lo) * 0.08;
  lo -= pad;
  hi += pad;
  const x = (i: number) => PAD.l + (slots > 1 ? (i / (slots - 1)) * (W - PAD.l - PAD.r) : 0);
  const y = (v: number) => PAD.t + (1 - (v - lo) / (hi - lo)) * (height - PAD.t - PAD.b);
  const ticks = [0, 1, 2, 3].map((k) => lo + ((hi - lo) * k) / 3);
  const path = (vs: (number | null)[]) => {
    let d = "";
    let pen = false;
    vs.forEach((v, i) => {
      if (v == null) {
        pen = false;
        return;
      }
      d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
      pen = true;
    });
    return d;
  };
  return (
    <svg role="img" aria-label={ariaLabel} viewBox={`0 0 ${W} ${height}`} className="h-full w-full" preserveAspectRatio="xMidYMid meet">
      {ticks.map((t) => (
        <g key={t}>
          <line x1={PAD.l} x2={W - PAD.r} y1={y(t)} y2={y(t)} stroke="rgba(255,255,255,.12)" strokeWidth={2} />
          <text x={PAD.l - 14} y={y(t) + 10} textAnchor="end" fontSize={30} fill="#a9b5dc">
            {format(t)}
          </text>
        </g>
      ))}
      {labels.map((l) => (
        <text key={`${l.at}|${l.text}`} x={x(l.at)} y={height - 14} textAnchor={l.at === 0 ? "start" : l.at >= slots - 1 ? "end" : "middle"} fontSize={30} fill="#a9b5dc">
          {l.text}
        </text>
      ))}
      {lines.map((l) => (
        <path
          key={l.key}
          data-line={l.key}
          d={path(l.values)}
          fill="none"
          stroke={l.color}
          strokeWidth={l.bold ? 7 : 4}
          strokeDasharray={l.dashed ? "18 12" : undefined}
          strokeLinejoin="round"
          strokeLinecap="round"
        />
      ))}
      {lines
        .filter((l) => l.bold)
        .map((l) => {
          const i = l.values.reduce<number>((acc, v, k) => (v != null ? k : acc), -1);
          return i >= 0 ? <circle key={`${l.key}-dot`} cx={x(i)} cy={y(l.values[i]!)} r={11} fill={l.color} /> : null;
        })}
    </svg>
  );
}

const PORTFOLIO_COLORS = ["#7aa2ff", "#ffb86b", "#c792ea", "#5ce1e6", "#ff8fab", "#b5e48c", "#f6e05e", "#9aa5ce"];
const num = (v: string | null) => (v == null ? null : Number(v));
const euro = (v: number) => formatMoney(v.toFixed(0), "EUR").replace(",00", "");

export function CampaignChartScreen() {
  const { data, failed } = usePoll<TvCampaignChartData>(() => "/api/tv-display/campaign_chart", CHART_MS);
  if (!data) return <Waiting failed={failed} />;
  const { campaign, goal } = data;
  const slots = Math.max(campaign.total_days, data.days.length, 2);
  const total = data.total.map(num);
  const start = goal ? Number(goal.start_eur) : null;
  const target = goal ? Number(goal.target_eur) : null;
  const lines: SvgLine[] = [];
  if (start != null && target != null) {
    lines.push({ key: "path", label: "Rotta verso l'obiettivo", color: "#a9b5dc", dashed: true, values: Array.from({ length: slots }, (_, i) => start + ((target - start) * i) / (slots - 1)) });
    lines.push({ key: "target", label: "Obiettivo", color: TV_COLORS.warn, dashed: true, values: Array.from({ length: slots }, () => target) });
  }
  lines.push({ key: "total", label: "Valore totale", color: TV_COLORS.ok, bold: true, values: total });
  const startDay = campaign.start;
  const shift = (k: number) => {
    const d = new Date(`${startDay}T12:00:00Z`);
    d.setUTCDate(d.getUTCDate() + k);
    return d.toISOString().slice(0, 10);
  };
  const today = data.days.length - 1;
  const labels = [{ at: 0, text: dayLabel(startDay) }, { at: slots - 1, text: dayLabel(campaign.end) }];
  if (today > 2 && today < slots - 3) labels.push({ at: today, text: `oggi ${dayLabel(shift(today))}` });
  // the portfolios compared: change in percent since their first value of the campaign
  const compared: SvgLine[] = data.portfolios.map((p, i) => {
    const vs = p.values.map(num);
    const base = vs.find((v) => v != null && v > 0) ?? null;
    return { key: p.id, label: p.name, color: PORTFOLIO_COLORS[i % PORTFOLIO_COLORS.length], values: vs.map((v) => (v == null || base == null ? null : (v / base - 1) * 100)) };
  });
  // «Gemelli senza agenti»: each twin dashed in its original's colour, starting where the
  // original was when the twin started (same value), on the original's own scale
  const twinLines: SvgLine[] = data.portfolios.flatMap((p, i) => {
    if (!p.twin) return [];
    const vs = p.twin.values.map(num);
    const own = num(p.twin.start_eur) ?? vs.find((v) => v != null && v > 0) ?? null;
    const origBase = p.values.map(num).find((v) => v != null && v > 0) ?? null;
    const anchor = num(p.twin.original_start_eur ?? null) ?? own;
    const scale = own && anchor && origBase ? anchor / origBase / own : null;
    return [{ key: `twin-${p.id}`, label: `gemello ${p.name}`, color: compared[i].color, dashed: true, values: vs.map((v) => (v == null || scale == null ? null : (v * scale - 1) * 100)) }];
  });
  const anyTwin = twinLines.length > 0;
  const lastOf = (vs: (string | null)[]) => [...vs].reverse().find((x) => x != null) ?? null;
  const last = [...total].reverse().find((v) => v != null) ?? null;
  return (
    <div className="grid min-h-0 flex-1 grid-cols-[2.2fr_1fr] gap-[1em]">
      <Panel title="Valore totale verso l'obiettivo">
        <div className="mb-[0.3em] flex flex-wrap items-baseline gap-x-[1.2em] text-[1.3em]">
          <span className="num text-[2.2em] font-semibold leading-none">{last != null ? formatMoney(last.toFixed(2), "EUR") : "—"}</span>
          {goal && (
            <span className="num" style={{ color: tone(goal.pct) }}>
              {goal.pct != null ? formatPct(goal.pct) : "—"} su {formatPct(goal.target_pct)}
            </span>
          )}
          {goal && <span className="num text-[#a9b5dc]">obiettivo {formatMoney(goal.target_eur, "EUR")}</span>}
          <span className="text-[#cfd8f5]">{campaign.state === "in_corso" ? `giorno ${campaign.day} di ${campaign.total_days}` : campaign.state === "prima" ? "non ancora iniziata" : "conclusa"}</span>
        </div>
        {data.days.length === 0 ? (
          <Empty>La campagna inizia il {dayLabel(campaign.start)}</Empty>
        ) : (
          <div className="min-h-0 flex-1">
            <LineSvg lines={lines} slots={slots} labels={labels} format={euro} height={760} ariaLabel="Andamento del valore totale" />
          </div>
        )}
        <div className="mt-[0.3em] flex gap-[1.5em] text-[1.05em] text-[#cfd8f5]">
          {lines.map((l) => (
            <span key={l.key} className="flex items-center gap-[0.4em]">
              <span className="inline-block h-[0.25em] w-[1.6em] rounded" style={{ background: l.color }} aria-hidden />
              {l.label}
            </span>
          ))}
        </div>
      </Panel>
      <Panel title="Portafogli a confronto">
        {compared.length === 0 || data.days.length === 0 ? (
          <Empty>Nessun portafoglio con valori</Empty>
        ) : (
          <>
            <div className="min-h-0 flex-1">
              <LineSvg lines={[...compared, ...twinLines]} slots={slots} labels={labels.slice(0, 2)} format={(v) => formatPct(v.toFixed(1), 1)} height={640} width={760} ariaLabel="Portafogli a confronto, variazione in percentuale" />
            </div>
            <ul className="mt-[0.3em] flex flex-col gap-[0.2em] text-[1.15em]">
              {data.portfolios.map((p, i) => {
                const v = lastOf(p.values);
                // with twins, whole euros: «Portafoglio X 10.018 € · gemello 9.990 €» fits the narrow panel
                const money = (x: string | null) => (x == null ? "—" : anyTwin ? euro(Number(x)) : formatMoney(x, "EUR"));
                const tv = p.twin ? (p.twin.value_eur ?? lastOf(p.twin.values)) : null;
                return (
                  <li key={p.id} className="flex items-baseline justify-between gap-[0.6em]">
                    <span className="flex min-w-0 items-center gap-[0.4em]">
                      <span className="inline-block h-[0.6em] w-[0.6em] shrink-0 rounded-full" style={{ background: compared[i].color }} aria-hidden />
                      <span className="truncate">{p.name}</span>
                    </span>
                    <span className="num whitespace-nowrap">
                      {money(v)}
                      {p.twin && <span className="text-[#a9b5dc]"> · gemello {money(tv)}</span>}
                    </span>
                  </li>
                );
              })}
            </ul>
            {anyTwin && (
              <p className="mt-[0.2em] flex items-center gap-[0.4em] text-[0.95em] text-[#a9b5dc]">
                <span className="inline-block w-[1.6em] border-t-[0.2em] border-dashed border-[#a9b5dc]" aria-hidden />
                gemello senza agenti: parte dal valore del suo originale e applica solo le regole approvate
              </p>
            )}
          </>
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
