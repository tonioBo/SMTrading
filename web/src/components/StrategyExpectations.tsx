import { useState } from "react";
import { Link } from "react-router-dom";
import { useStrategyExpectations } from "@/api/hooks/strategies";
import type { ExpectationVerdict, StrategyExpectation } from "@/api/types";
import { Pnl } from "@/components/Pnl";
import { StatusBadge, type StatusTone } from "@/components/StatusBadge";
import { StrategyStatusBadge } from "@/components/StrategyStatusBadge";
import { Card, CardContent } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { formatDate, formatDecimal } from "@/lib/format";
import { formatDay } from "@/lib/goals";
import { journalLink } from "@/lib/trades";
import { cn } from "@/lib/utils";

const VERDICT_TONE: Record<ExpectationVerdict, StatusTone> = {
  "in linea": "ok",
  "sotto le attese": "danger",
  "dati insufficienti": "neutral",
};
const SOURCE_LABELS: Record<string, string> = { approvazione: "dall'approvazione", quant: "dal Quant", backtest: "dal backtest" };

function pct(v: string | null, places = 1): string {
  return v == null ? "—" : `${formatDecimal(v, places)}%`;
}

function num(v: string | null, places = 1): string {
  return v == null ? "—" : formatDecimal(v, places);
}

/** The closed live trades, the open ones as a small «+N» beside them. */
function trades(s: StrategyExpectation): React.ReactNode {
  const open = s.live.open_trades;
  if (open === 0) return String(s.live.closed_trades);
  return (
    <span title={`${s.live.closed_trades} chiuse, ${open} ${open === 1 ? "aperta" : "aperte"}`}>
      {s.live.closed_trades}
      <span className="ml-1 text-xs font-normal text-muted">{`+${open}`}</span>
    </span>
  );
}

/** One metric, two values stacked: the backtest's (small, grey) above the live one. */
function Stacked({ expected, live }: { expected: string | null; live: React.ReactNode }) {
  return (
    <div className="flex flex-col items-end leading-tight">
      <span className="num text-xs text-muted" data-kind="backtest">{expected ?? " "}</span>
      <span className="num mt-1 whitespace-nowrap font-medium" data-kind="reale">{live}</span>
    </div>
  );
}

/** The labels of the two stacked lines, once per row. */
function Legend() {
  return (
    <div className="flex flex-col leading-tight">
      <span className="text-xs text-muted">Backtest</span>
      <span className="mt-1 font-medium">Reale</span>
    </div>
  );
}

function Verdict({ s }: { s: StrategyExpectation }) {
  return (
    <div className="min-w-[8rem] max-w-[9.5rem]">
      <StatusBadge tone={VERDICT_TONE[s.verdict]}>{s.verdict}</StatusBadge>
      {s.reasons.map((r) => (
        <div key={r} className="mt-1 text-xs text-muted">
          {r}
        </div>
      ))}
    </div>
  );
}

function Period({ s }: { s: StrategyExpectation }) {
  const e = s.expected;
  const source = e.source ? `metriche ${SOURCE_LABELS[e.source] ?? e.source}` : undefined;
  return (
    <div className="text-xs">
      <div className="whitespace-nowrap">{`approvata ${formatDate(s.approved_at)} · ${s.live.days} ${s.live.days === 1 ? "giorno" : "giorni"}`}</div>
      {e.from_date && e.to_date ? (
        <div className="mt-0.5 whitespace-nowrap text-muted" title={source}>{`backtest ${formatDay(e.from_date)} – ${formatDay(e.to_date)}`}</div>
      ) : (
        source && <div className="mt-0.5 text-muted">{source}</div>
      )}
    </div>
  );
}

/** The ref, its status and the CEO's note, two lines at most: a click shows it all. */
function Name({ s }: { s: StrategyExpectation }) {
  const [full, setFull] = useState(false);
  return (
    <div className="min-w-[10rem] max-w-[12rem]">
      <div className="flex flex-wrap items-center gap-2">
        <Link to={journalLink({ strategy: s.ref })} className="num font-semibold text-accent hover:underline">
          {s.ref}
        </Link>
        <StrategyStatusBadge status={s.status} />
      </div>
      {s.name && (
        <button
          type="button"
          title={full ? undefined : s.name}
          aria-expanded={full}
          aria-label={full ? `Nota ${s.ref}, riduci` : `Nota ${s.ref}, mostra tutta`}
          onClick={() => setFull(!full)}
          className={cn("mt-1 block text-left text-xs text-muted hover:text-fg", !full && "line-clamp-2")}
        >
          {s.name}
        </button>
      )}
    </div>
  );
}

const METRICS: { label: string; expected: (s: StrategyExpectation) => string; live: (s: StrategyExpectation) => React.ReactNode }[] = [
  { label: "Operazioni", expected: (s) => (s.expected.trades == null ? "—" : String(s.expected.trades)), live: trades },
  { label: "Operazioni al mese", expected: (s) => num(s.expected.trades_per_month, 2), live: (s) => num(s.live.trades_per_month, 2) },
  { label: "Vincenti", expected: (s) => pct(s.expected.win_rate_pct), live: (s) => pct(s.live.win_rate_pct) },
  { label: "Media per operazione", expected: (s) => pct(s.expected.avg_trade_pct, 2), live: (s) => pct(s.live.avg_trade_pct, 2) },
  { label: "Max drawdown", expected: (s) => pct(s.expected.max_drawdown_pct), live: (s) => pct(s.live.max_drawdown_pct) },
];

/** «Strategie» → «Previsto contro reale»: the backtest's promise against the live trades. */
export function StrategyExpectations() {
  const { data, isError, isLoading } = useStrategyExpectations();
  const rows = data?.strategies ?? [];
  if (isError) return <p className="text-loss">Impossibile caricare il confronto con il backtest</p>;
  if (isLoading) return <p className="text-sm text-muted">Caricamento…</p>;
  if (!data) return null;
  if (rows.length === 0) return <p className="text-sm text-muted">Nessuna strategia approvata</p>;
  return (
    <Card>
      <CardContent className="space-y-3 pt-6">
        <p className="text-sm text-muted">
          {`Per ogni strategia approvata, ogni misura ha due valori: sopra, piccolo e in grigio, quanto prometteva il backtest; sotto, in evidenza, quanto ha fatto davvero con le operazioni aperte dopo l'approvazione (al netto dei costi). Il giudizio arriva con almeno ${data.min_trades} operazioni chiuse.`}
        </p>
        <div className="hidden xl:block">
          <Table aria-label="Previsto contro reale" className="font-sans [&_td]:px-1.5 [&_th]:px-1.5">
            <TableHeader>
              <TableRow>
                <TableHead>Strategia</TableHead>
                <TableHead>
                  <span className="sr-only">Valori</span>
                </TableHead>
                {METRICS.map((m) => (
                  <TableHead key={m.label} className="text-right leading-tight">
                    {m.label}
                  </TableHead>
                ))}
                <TableHead className="text-right">Risultato</TableHead>
                <TableHead>Giudizio</TableHead>
                <TableHead>Periodo</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((s) => (
                <TableRow key={s.ref}>
                  <TableCell className="align-top">
                    <Name s={s} />
                  </TableCell>
                  <TableCell>
                    <Legend />
                  </TableCell>
                  {METRICS.map((m) => (
                    <TableCell key={m.label} className="text-right" data-metric={m.label}>
                      <Stacked expected={m.expected(s)} live={m.live(s)} />
                    </TableCell>
                  ))}
                  <TableCell className="text-right">
                    <Stacked expected={null} live={<Pnl value={s.live.pnl_eur} />} />
                  </TableCell>
                  <TableCell className="align-top">
                    <Verdict s={s} />
                  </TableCell>
                  <TableCell className="align-top">
                    <Period s={s} />
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          <p className="mt-2 text-xs text-muted">
            Operazioni: quelle del backtest contro quelle chiuse dall'approvazione; accanto, in piccolo, «+N» le ancora aperte. Risultato: in euro, solo il reale.
          </p>
        </div>
        <ul className="space-y-3 xl:hidden" aria-label="Previsto contro reale (schede)">
          {rows.map((s) => (
            <li key={s.ref} className="rounded-lg border border-border p-3">
              <div className="flex items-start justify-between gap-2">
                <Name s={s} />
                <StatusBadge tone={VERDICT_TONE[s.verdict]}>{s.verdict}</StatusBadge>
              </div>
              <dl className="mt-3 grid grid-cols-[minmax(0,1fr)_auto_auto] gap-x-4 gap-y-1 text-sm">
                <dt className="sr-only">Misura</dt>
                <dd className="col-start-2 text-right text-xs text-muted">Backtest</dd>
                <dd className="text-right text-xs font-medium">Reale</dd>
                {METRICS.map((m) => (
                  <div key={m.label} className="contents">
                    <dt className="text-muted">{m.label}</dt>
                    <dd className="num text-right text-muted">{m.expected(s)}</dd>
                    <dd className="num whitespace-nowrap text-right font-medium">{m.live(s)}</dd>
                  </div>
                ))}
                <dt className="text-muted">Risultato</dt>
                <dd className="text-right text-muted">—</dd>
                <dd className="text-right">
                  <Pnl value={s.live.pnl_eur} />
                </dd>
              </dl>
              {s.reasons.map((r) => (
                <p key={r} className="mt-2 text-xs text-muted">
                  {r}
                </p>
              ))}
              <div className="mt-2 border-t border-border pt-2">
                <Period s={s} />
              </div>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}
