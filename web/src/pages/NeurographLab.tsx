/**
 * «Sestante»: the agents' Sestante tools tried by hand on one instrument (admin only). One chart with every
 * signal: the candles, the forecast's range (q10, median, q90) `horizon` bars ahead, the bracket's entry, stop and
 * target; beside it the numbers of get_forecast and get_bracket_odds as the agents receive them.
 * Risk measures only: the page places no order. Below, «Strumenti esposti agli agenti» (the tools that call Sestante
 * and their use) and «Raccolta per il Sestante»: the market data forwarded to Sestante.
 */
import { useIsAdmin, useMe } from "@/api/hooks/auth";
import { useMemo, useState, type FormEvent, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { ApiError } from "@/api/client";
import { ErrorText } from "@/components/ErrorText";
import { serverText } from "@/lib/errors";
import { assetClassLabel } from "@/lib/labels";
import { useBracketOdds, useNeurographLab, type BracketOdds, type Forecast, type ForecastEvent, type Level, type Regime } from "@/api/hooks/neurographLab";
import { ChartBoundary, PriceChart } from "@/components/charts";
import type { PriceOverlay } from "@/components/charts/types";
import { FormField, selectClass } from "@/components/FormField";
import { IndirizzoSestante } from "@/components/IndirizzoSestante";
import { IstantaneaLab } from "@/components/IstantaneaLab";
import { NeurographRaccolta } from "@/components/NeurographRaccolta";
import { StoricoNeurograph } from "@/components/StoricoNeurograph";
import { StrumentiNeurograph } from "@/components/StrumentiNeurograph";
import { PageHeader } from "@/components/PageHeader";
import { PostaSestante } from "@/components/PostaSestante";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { formatPct } from "@/lib/format";
import { EVENT_LABEL, fanLines, pctOf } from "@/lib/neurographLab";
import { toCandles, type PriceLine } from "@/lib/priceChart";

/** the candles shown before the forecast (the tool sends 600 to Sestante) */
const SHOWN = { "1d": 90, "1h": 160 } as const;
const BAND = "#7189e0";
const MEDIAN = "#d18a1c";
const DASH = "—";
const price = (v: string) => (Number.isFinite(Number(v)) ? Number(v).toLocaleString("it-IT", { maximumFractionDigits: 4 }) : v);

function Tile({ label, value, sub }: { label: string; value: string; sub?: ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border border-border bg-card p-3">
      <div className="text-xs font-medium uppercase tracking-wide text-muted">{label}</div>
      <div className="num mt-1 break-words text-lg font-semibold">{value}</div>
      {sub && <div className="mt-0.5 break-words text-xs text-muted">{sub}</div>}
    </div>
  );
}

/** Revisione 15/12 (2·I5): Sestante's refusals in Italian (`serverText`), the original
 * in the details; never the environment variable nor «Neurograph». */
function ErrorLine({ error }: { error: unknown }) {
  if (error instanceof ApiError && error.code === "NOT_FOUND") return <>Strumento non presente nel catalogo.</>;
  if (!(error instanceof ApiError)) return <>Richiesta non riuscita.</>;
  return <ErrorText error={error} />;
}

function events(list: ForecastEvent[]): string {
  return list.map((e) => `${EVENT_LABEL[e.type] ?? e.type} ${e.date.split("-").reverse().slice(0, 2).join("/")} (fra ${e.in_bars} barre)`).join(" · ");
}

function ForecastTiles({ f }: { f: Forecast }) {
  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <Tile label="Modello" value={f.model} sub={`${f.bars_used} barre usate`} />
      <Tile label="Volatilità attesa" value={`${f.sigma_pct.replace(".", ",")} %`} sub={`deviazione del rendimento a ${f.horizon} barre`} />
      <Tile label="Forchetta 80 %" value={`${price(f.range80_price[0])} – ${price(f.range80_price[1])}`} sub={`${formatPct(f.range80_pct[0])} / ${formatPct(f.range80_pct[1])}`} />
      <Tile label="Eventi nell'orizzonte" value={f.events.length ? String(f.events.length) : "nessuno"} sub={f.events.length ? events(f.events) : undefined} />
    </div>
  );
}

const LIVELLO: Record<string, string> = { low: "bassa", normal: "normale", high: "alta" };
const liv = (l: Level) => (l ? LIVELLO[l] : DASH);
const pct = (v: number | null, segno = true) =>
  v == null ? DASH : `${segno && v > 0 ? "+" : ""}${v.toLocaleString("it-IT", { maximumFractionDigits: 1, minimumFractionDigits: 1 })} %`;

function RegimeTiles({ r }: { r: Regime }) {
  const v = r.volatility, m = r.movement, t = r.together, g = r.open_gap;
  return (
    <div className="space-y-2" data-testid="regime">
      <p className="text-xs font-medium uppercase tracking-wide text-muted">Il rischio di adesso (get_regime: una descrizione, non una previsione)</p>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Tile label="Volatilità rispetto alla storia" value={liv(v.level)} sub={v.percentile == null ? undefined : `${Math.round(100 * v.percentile)}° percentile del titolo`} />
        <Tile label="Movimento" value={`${pct(m.return_20_pct)} a 20 barre`} sub={`${pct(m.return_60_pct)} a 60 barre`} />
        <Tile label="Dal massimo dell'anno" value={pct(m.from_high_252_pct)} sub={m.position_252 == null ? undefined : `al ${Math.round(100 * m.position_252)} % dell'intervallo dell'anno`} />
        <Tile label="La classe si muove insieme" value={t ? liv(t.level) : DASH} sub={t ? `correlazione media ${t.avg_correlation_20.toLocaleString("it-IT")} · ${t.symbols} titoli` : "solo con barre giornaliere"} />
      </div>
      {g && (
        <p className="text-xs text-muted">
          {g.available
            ? `Apertura europea: dalla seduta americana del ${g.us_session.split("-").reverse().join("/")} (${pct(g.us_session_pct)}) il salto atteso dell'indice europeo è ${pct(g.expected_eu_index_gap_pct)}. Avviene prima dell'apertura: non si opera, è contesto per gli ordini messi prima.`
            : `Apertura europea: ${g.reason}.`}
        </p>
      )}
    </div>
  );
}

function StepsTable({ f }: { f: Forecast }) {
  const keys = Object.keys(f.steps[0]?.price ?? {});
  return (
    <details className="text-sm">
      <summary className="cursor-pointer text-muted">Tabella dei quantili per barra</summary>
      <div className="mt-2 overflow-x-auto">
        <table className="num w-full text-right text-xs">
          <thead>
            <tr className="text-muted">
              <th className="px-2 py-1 text-left font-medium">Barra</th>
              {keys.map((k) => (
                <th key={k} className="px-2 py-1 font-medium">{k}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {f.steps.map((s) => (
              <tr key={s.step} className="border-t border-border">
                <td className="px-2 py-1 text-left">+{s.step}</td>
                {keys.map((k) => (
                  <td key={k} className="px-2 py-1">{s.price[k]}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

function OddsTiles({ o }: { o: BracketOdds }) {
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Tile label="Prima l'obiettivo" value={pctOf(o.p_target_first)} sub={`+${o.gain_pct.replace(".", ",")} % dall'entrata`} />
        <Tile label="Prima lo stop" value={pctOf(o.p_stop_first)} sub={`−${o.loss_pct.replace(".", ",")} % dall'entrata`} />
        <Tile label="Nessuno dei due" value={pctOf(o.p_neither)} sub={`entro ${o.horizon} barre`} />
        <Tile label="Esito atteso dopo i costi" value={`${o.expected_pct_after_costs.replace(".", ",")} %`} sub={`uscita in media dopo ${o.avg_bars_to_exit.replace(".", ",")} barre · ${o.model}`} />
      </div>
      <p className="text-xs text-muted">
        Solo dalle distanze e dalla volatilità attesa, senza direzione: su 100 bracket simili circa {Math.round(100 * Number(o.p_target_first))} toccano
        prima l'obiettivo e {Math.round(100 * Number(o.p_stop_first))} prima lo stop. Serve a confrontare distanze e dimensioni; da solo non giustifica un ordine.
      </p>
    </div>
  );
}

/** revisione 15/12 (2·M3): the menu hides it from a viewer, and so does the page (no 403s) */
export default function NeurographLab() {
  const admin = useIsAdmin();
  const me = useMe();
  if (me.isLoading) return <PageHeader title="Sestante · prova degli strumenti" />;
  if (!admin) {
    return (
      <>
        <PageHeader title="Sestante · prova degli strumenti" />
        <p className="text-sm text-muted">Questa pagina è riservata agli amministratori.</p>
      </>
    );
  }
  return <SestanteLab />;
}

function SestanteLab() {
  const [params, setParams] = useSearchParams();
  const symbol = (params.get("simbolo") ?? "").toUpperCase();
  const timeframe = params.get("tf") === "1h" ? "1h" : "1d";
  const horizon = Math.min(20, Math.max(1, Number(params.get("orizzonte")) || 5));
  const [draft, setDraft] = useState(symbol);
  // the horizon is applied with «Calcola», like the symbol (2·M3: each key asked Sestante)
  const [horizonDraft, setHorizonDraft] = useState(String(horizon));
  const lab = useNeurographLab(symbol, timeframe, horizon);
  const odds = useBracketOdds(symbol);
  const [side, setSide] = useState<"buy" | "sell">("buy");
  const [stop, setStop] = useState("");
  const [target, setTarget] = useState("");
  const [entry, setEntry] = useState("");
  const [bracketHorizon, setBracketHorizon] = useState(10);
  const [shown, setShown] = useState({ band: true, median: true });

  const data = lab.data;
  const candles = useMemo(() => toCandles(data?.bars ?? []).slice(-SHOWN[timeframe]), [data, timeframe]);
  const fan = useMemo(() => fanLines(candles, data?.forecast ?? null, timeframe, data?.asset_class ?? ""), [candles, data, timeframe]);
  const overlays = useMemo<PriceOverlay[]>(() => {
    const out: PriceOverlay[] = [];
    if (shown.band && fan.q90.length) out.push({ key: "q90", label: "q90", color: BAND, data: fan.q90 });
    if (shown.median && fan.q50.length) out.push({ key: "q50", label: "mediana", color: MEDIAN, data: fan.q50 });
    if (shown.band && fan.q10.length) out.push({ key: "q10", label: "q10", color: BAND, data: fan.q10 });
    return out;
  }, [fan, shown]);
  const lines = useMemo<PriceLine[]>(() => {
    const o = odds.data;
    if (!o || o.symbol !== symbol) return [];
    return [
      { price: Number(o.entry), kind: "entry", title: "Entrata" },
      { price: Number(o.stop), kind: "stop", title: "Stop" },
      { price: Number(o.target), kind: "target", title: "Obiettivo" },
    ];
  }, [odds.data, symbol]);

  const set = (patch: Record<string, string>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) next.set(k, v);
    setParams(next, { replace: true });
  };
  const open = (e: FormEvent) => {
    e.preventDefault();
    const s = draft.trim().toUpperCase();
    if (s) {
      odds.reset();
      const h = Math.min(20, Math.max(1, Number(horizonDraft) || 5));
      setHorizonDraft(String(h));
      set({ simbolo: s, orizzonte: String(h) });
    }
  };
  const ask = (e: FormEvent) => {
    e.preventDefault();
    const n = (v: string) => Number(v.replace(",", "."));
    odds.mutate({ side, stop: n(stop), target: n(target), entry: entry.trim() ? n(entry) : undefined, timeframe, horizon: bracketHorizon });
  };

  return (
    <div className="space-y-6">
      <PageHeader title="Sestante · prova degli strumenti" />
      <p className="max-w-3xl text-sm text-muted">
        Gli strumenti che gli agenti chiamano sul Sestante, provati a mano su uno strumento del catalogo:{" "}
        <span className="text-fg">get_forecast</span> (la forchetta di rischio, cioè dove starà il prezzo 8 volte su 10) e{" "}
        <span className="text-fg">get_bracket_odds</span> (quante volte un bracket tocca prima l'obiettivo o lo stop) e{" "}
        <span className="text-fg">get_regime</span> (il rischio di adesso: volatilità rispetto alla storia, movimento, quanto la classe si muove insieme).
        Sono misure di rischio senza direzione: la pagina non manda ordini.
      </p>

      <Card>
        <CardContent className="pt-6">
          <form onSubmit={open} className="grid grid-cols-2 items-end gap-3 sm:grid-cols-4">
            <FormField label="Simbolo">
              <Input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="AAPL, EURUSD, BTC-USD" autoComplete="off" />
            </FormField>
            <FormField label="Barre">
              <select className={selectClass} value={timeframe} onChange={(e) => set({ tf: e.target.value })}>
                <option value="1d">giornaliere</option>
                <option value="1h">orarie</option>
              </select>
            </FormField>
            <FormField label="Orizzonte (barre)">
              <Input type="number" min={1} max={20} value={horizonDraft} onChange={(e) => setHorizonDraft(e.target.value)} />
            </FormField>
            <Button type="submit" disabled={!draft.trim()}>Calcola</Button>
          </form>
        </CardContent>
      </Card>

      {!symbol && <p className="text-sm text-muted">Scegli uno strumento per vedere i segnali.</p>}
      {lab.isError && <div className="text-sm text-loss" role="alert"><ErrorLine error={lab.error} /></div>}
      {symbol && lab.isPending && <div className="h-80 animate-pulse rounded-lg bg-card" aria-busy="true" />}

      {data && (
        <Card>
          <CardHeader>
            <CardTitle className="flex flex-wrap items-baseline gap-x-2">
              {data.symbol}
              <span className="text-sm font-normal text-muted">{data.name} · {assetClassLabel(data.asset_class)}</span>
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            {data.error && (
              <div className="text-sm text-warn" role="status">
                {serverText(data.error.code, data.error.message).text}. Le barre restano.
                <ErrorText detail={serverText(data.error.code, data.error.message).detail} />
              </div>
            )}
            {data.forecast && <ForecastTiles f={data.forecast} />}
            {data.regime && <RegimeTiles r={data.regime} />}
            {candles.length < 2 ? (
              <p className="text-sm text-muted">Nessuna barra disponibile.</p>
            ) : (
              <ChartBoundary resetKey={`${symbol}-${timeframe}-${horizon}`} className="h-[340px]">
                <PriceChart candles={candles} timeframe={timeframe} overlays={overlays} lines={lines} ariaLabel={`Prezzo di ${data.symbol} e forchetta del Sestante`} />
              </ChartBoundary>
            )}
            <div className="flex flex-wrap items-center gap-1 text-xs" role="group" aria-label="Segnali sul grafico">
              <Button type="button" size="sm" variant={shown.band ? "secondary" : "ghost"} aria-pressed={shown.band} onClick={() => setShown((s) => ({ ...s, band: !s.band }))}>
                <span className="mr-1.5 inline-block h-0.5 w-3" style={{ background: BAND }} aria-hidden />
                Forchetta 80 % (q10–q90)
              </Button>
              <Button type="button" size="sm" variant={shown.median ? "secondary" : "ghost"} aria-pressed={shown.median} onClick={() => setShown((s) => ({ ...s, median: !s.median }))}>
                <span className="mr-1.5 inline-block h-0.5 w-3" style={{ background: MEDIAN }} aria-hidden />
                Mediana
              </Button>
              {lines.length > 0 && <span className="text-muted">linee tratteggiate: entrata, stop e obiettivo del bracket</span>}
            </div>
            {data.forecast && (
              <>
                <p className="text-xs text-muted">
                  Otto volte su dieci il prezzo fra {data.forecast.horizon} barre dovrebbe stare dentro la forchetta (le linee blu). Serve per dimensionare, mettere
                  stop e livelli di allerta; da sola non giustifica un ordine.{data.forecast.events.length > 0 && " Gli eventi in calendario nell'orizzonte sono già dentro la forchetta."} Le
                  date oltre l'ultima barra sono indicative: ogni passo è una barra.
                </p>
                <StepsTable f={data.forecast} />
              </>
            )}
          </CardContent>
        </Card>
      )}

      {data && (
        <Card>
          <CardHeader>
            <CardTitle>Bracket: chi tocca prima</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <form onSubmit={ask} className="grid grid-cols-2 items-end gap-3 sm:grid-cols-3 lg:grid-cols-6">
              <FormField label="Lato">
                <select className={selectClass} value={side} onChange={(e) => setSide(e.target.value === "sell" ? "sell" : "buy")}>
                  <option value="buy">acquisto</option>
                  <option value="sell">vendita</option>
                </select>
              </FormField>
              <FormField label="Entrata" hint="vuota: ultima chiusura">
                <Input inputMode="decimal" value={entry} onChange={(e) => setEntry(e.target.value)} placeholder={data.forecast?.last_close ?? ""} />
              </FormField>
              <FormField label="Stop">
                <Input inputMode="decimal" value={stop} onChange={(e) => setStop(e.target.value)} required />
              </FormField>
              <FormField label="Obiettivo">
                <Input inputMode="decimal" value={target} onChange={(e) => setTarget(e.target.value)} required />
              </FormField>
              <FormField label="Orizzonte (barre)">
                <Input type="number" min={1} max={20} value={bracketHorizon} onChange={(e) => setBracketHorizon(Math.min(20, Math.max(1, Number(e.target.value) || 10)))} />
              </FormField>
              <Button type="submit" disabled={odds.isPending || !stop || !target}>{odds.isPending ? "Calcolo…" : "Calcola le probabilità"}</Button>
            </form>
            {odds.isError && <div className="text-sm text-loss" role="alert"><ErrorLine error={odds.error} /></div>}
            {odds.data && odds.data.symbol === symbol ? <OddsTiles o={odds.data} /> : <p className="text-sm text-muted">{DASH}</p>}
          </CardContent>
        </Card>
      )}

      <StrumentiNeurograph />
      <PostaSestante />
      <IndirizzoSestante />
      <NeurographRaccolta />
      <IstantaneaLab />
      <StoricoNeurograph />
    </div>
  );
}
