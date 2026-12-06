import { useState } from "react";
import { Link } from "react-router-dom";
import { ChevronDown, ChevronRight } from "lucide-react";
import { useIntradayTriggers } from "@/api/hooks/intraday";
import { useSignals } from "@/api/hooks/signals";
import type { IntradayOutcome, IntradayTrigger, SignalSymbol, SignalsResponse, StrategySignal } from "@/api/types";
import { selectClass } from "@/components/FormField";
import { PageHeader } from "@/components/PageHeader";
import { ExitBadge, SignalBadge } from "@/components/SignalBadges";
import { StatusBadge, type StatusTone } from "@/components/StatusBadge";
import { StrategyStatusBadge } from "@/components/StrategyStatusBadge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { formatDateTime, formatDecimal, formatQty } from "@/lib/format";
import { STRATEGY_LABELS } from "@/lib/signals";
import { exitFires, explainEntry, explainExit, symbolState, TYPE_WORDS } from "@/lib/signalWords";

const STATUS_TONE = { ok: "ok", "dati incompleti": "warn", "non supportata": "neutral" } as const satisfies Record<string, StatusTone>;

/** 2 decimals, 4 below 10 in absolute value (FX prices, small distances). */
function value(v: string | null): string {
  if (v == null || v === "") return "—";
  const n = Number(v);
  return formatDecimal(v, Number.isFinite(n) && Math.abs(n) < 10 ? 4 : 2);
}

function paramsText(params: Record<string, unknown>): string {
  const entries = Object.entries(params);
  return entries.length === 0 ? "—" : entries.map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : String(v)}`).join(", ");
}

/** «filtro: Chiusura sopra SMA 200 (183,20) · attuale 190,00 · ok», «filtro: ATR 14 al
 * massimo 3% del prezzo · attuale 4,20% · blocca l'ingresso» per entry filter. */
function filterTexts(s: SignalSymbol): { text: string; passed: boolean }[] {
  return (s.filters ?? []).map((f) => {
    const pct = f.rule.startsWith("ATR");
    const threshold = pct ? "" : ` (${value(f.threshold)})`;
    const current = pct ? (f.value == null || f.value === "" ? "—" : `${formatDecimal(f.value, 2)}%`) : value(f.value);
    return { text: `filtro: ${f.rule}${threshold} · attuale ${current} · ${f.passed ? "ok" : "blocca l'ingresso"}`, passed: f.passed };
  });
}

/** The outcome of a trigger in plain words. */
const OUTCOME_LABELS: Record<IntradayOutcome, { text: string; tone: StatusTone }> = {
  pending: { text: "in corso", tone: "neutral" },
  woken: { text: "compito aperto", tone: "ok" },
  issue_open: { text: "già un compito aperto", tone: "neutral" },
  capped: { text: "saltato per tetto", tone: "warn" },
  no_agent: { text: "nessun agente", tone: "neutral" },
  telegram: { text: "solo Telegram", tone: "info" },
  late: { text: "dopo l'orario", tone: "warn" },
  failed: { text: "non riuscito", tone: "danger" },
};

type Group = SignalsResponse["portfolios"][number];

const typeWord = (type: string | null) => (type == null ? "—" : (TYPE_WORDS[type] ?? STRATEGY_LABELS[type] ?? type));
const groupKey = (p: Group) => p.portfolio_id ?? "none";
const groupName = (p: Group) => (p.portfolio_id == null ? "Senza portafoglio" : (p.portfolio_name ?? "—"));
const isActive = (s: SignalSymbol, type: string | null) => exitFires(s) || symbolState(s, type) === "ready";

/** «2 pronti a entrare · 1 in posizione · 5 in attesa» of a strategy. */
function counts(strategy: StrategySignal): string {
  const n = { ready: 0, held: 0, waiting: 0 };
  for (const s of strategy.symbols) n[symbolState(s, strategy.type)] += 1;
  return `${n.ready} pronti a entrare · ${n.held} in posizione · ${n.waiting} in attesa`;
}

function SymbolDetail({ s, type, intraday }: { s: SignalSymbol; type: string | null; intraday: boolean }) {
  const exit = explainExit(s, type);
  return (
    <li className="space-y-1 border-t border-border py-2 first:border-t-0">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{s.symbol}</span>
        <SignalBadge s={s} type={type} />
        <ExitBadge type={type} s={s} />
        {intraday && <StatusBadge tone="info">in giornata</StatusBadge>}
        <span className="num ml-auto text-xs text-muted">
          {`${s.last == null || s.last === "" ? "—" : formatQty(s.last)} · ${s.as_of ? formatDateTime(s.as_of) : "—"}`}
        </span>
      </div>
      <p className="num break-words text-sm">{explainEntry(s, type)}</p>
      {filterTexts(s).map((f) => (
        <p key={f.text} className={`num break-words text-xs ${f.passed ? "text-muted" : "text-warn"}`}>
          {f.text}
        </p>
      ))}
      {exit && <p className="num break-words text-xs text-muted">{exit}</p>}
    </li>
  );
}

function StrategyRow({ strategy, symbols, open, onToggle }: { strategy: StrategySignal; symbols: SignalSymbol[]; open: boolean; onToggle: () => void }) {
  const Icon = open ? ChevronDown : ChevronRight;
  return (
    <li className="border-t border-border first:border-t-0">
      <button
        type="button"
        aria-expanded={open}
        onClick={onToggle}
        className="flex w-full flex-wrap items-center gap-x-2 gap-y-1 py-2 text-left text-sm hover:bg-muted/5"
      >
        <Icon className="h-4 w-4 shrink-0 text-muted" aria-hidden />
        <span className="num font-semibold">{strategy.ref}</span>
        <span className="min-w-0 break-words">{strategy.name}</span>
        <span className="text-muted" title={strategy.type ?? undefined}>
          {typeWord(strategy.type)}
        </span>
        {strategy.lab_status && <StrategyStatusBadge status={strategy.lab_status} />}
        <StatusBadge tone="neutral">{strategy.timeframe ?? "—"}</StatusBadge>
        {strategy.status !== "ok" && <StatusBadge tone={STATUS_TONE[strategy.status as keyof typeof STATUS_TONE] ?? "neutral"}>{strategy.status}</StatusBadge>}
        <span className="num w-full pl-6 text-xs text-muted sm:ml-auto sm:w-auto sm:pl-0">{counts(strategy)}</span>
      </button>
      {open && (
        <div className="pb-3 pl-6">
          <p className="num break-words text-xs text-muted">{`parametri: ${paramsText(strategy.params)}`}</p>
          {symbols.length > 0 && (
            <ul aria-label={`Segnali ${strategy.ref}`}>
              {symbols.map((s) => (
                <SymbolDetail key={s.symbol} s={s} type={strategy.type} intraday={strategy.intraday === true} />
              ))}
            </ul>
          )}
        </div>
      )}
    </li>
  );
}

interface ActiveItem {
  group: Group;
  strategy: StrategySignal;
  s: SignalSymbol;
  exit: boolean;
}

/** «Segnali attivi adesso»: the exits that fire first, then the entries ready to go. */
function ActiveList({ items }: { items: ActiveItem[] }) {
  return (
    <Card className="mb-4">
      <CardHeader className="pb-2">
        <CardTitle>{`Segnali attivi adesso (${items.length})`}</CardTitle>
      </CardHeader>
      <CardContent>
        {items.length === 0 ? (
          <p className="text-sm text-muted">Nessun segnale attivo adesso</p>
        ) : (
          <ul aria-label="Segnali attivi adesso">
            {items.map(({ group, strategy, s, exit }) => (
              <li key={`${groupKey(group)}-${strategy.ref}-${s.symbol}-${exit}`} className="space-y-1 border-t border-border py-2 first:border-t-0">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <StatusBadge tone={exit ? "danger" : "ok"}>{exit ? "uscita" : "ingresso"}</StatusBadge>
                  <span className="font-medium">{s.symbol}</span>
                  <span className="min-w-0 break-words text-muted">
                    {`${group.portfolio_code ?? groupName(group)} · ${strategy.ref} · ${typeWord(strategy.type)} · ${strategy.timeframe ?? "—"}`}
                  </span>
                </div>
                <p className="num break-words text-sm">{exit ? explainExit(s, strategy.type) : explainEntry(s, strategy.type)}</p>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

const numberText = (v: string | null) => (v == null || v === "" ? "—" : value(v));

/** «Ultimi scatti»: the signals that fired on an intraday timeframe and what became of them. */
function TriggersTable({ triggers }: { triggers: IntradayTrigger[] }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Ultimi scatti</CardTitle>
      </CardHeader>
      <CardContent>
        <Table aria-label="Ultimi scatti">
          <TableHeader>
            <TableRow>
              <TableHead>Ora barra</TableHead>
              <TableHead>Portafoglio</TableHead>
              <TableHead>Strategia</TableHead>
              <TableHead>Simbolo</TableHead>
              <TableHead>Regola</TableHead>
              <TableHead className="text-right">Valore / soglia</TableHead>
              <TableHead>Esito</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {triggers.map((t) => {
              const outcome = OUTCOME_LABELS[t.outcome] ?? { text: t.outcome, tone: "neutral" as const };
              return (
                <TableRow key={t.id}>
                  <TableCell className="whitespace-nowrap text-muted">{formatDateTime(t.bar_close)}</TableCell>
                  <TableCell>{t.portfolio_name}</TableCell>
                  <TableCell>{`${t.strategy_ref} ${t.strategy_name}`}</TableCell>
                  <TableCell className="font-medium">{t.symbol}</TableCell>
                  <TableCell>{t.rule === "entry" ? "entrata" : "uscita"}</TableCell>
                  <TableCell className="num text-right">{`${numberText(t.value)} / ${numberText(t.threshold)}`}</TableCell>
                  <TableCell>
                    <StatusBadge tone={outcome.tone} title={t.error ?? undefined}>
                      {outcome.text}
                    </StatusBadge>
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  );
}

export default function Signals() {
  const { data, isError, isLoading } = useSignals();
  const triggers = useIntradayTriggers();
  const [onlyDay, setOnlyDay] = useState(false);
  const [onlyActive, setOnlyActive] = useState(false);
  const [portfolio, setPortfolio] = useState("");
  const [query, setQuery] = useState("");
  const [toggled, setToggled] = useState<Record<string, boolean>>({});
  const q = query.trim().toUpperCase();
  const narrowed = q !== "" || onlyActive;
  const all = data?.portfolios ?? [];
  const groups = all
    .filter((p) => portfolio === "" || groupKey(p) === portfolio)
    .map((p) => ({
      group: p,
      strategies: p.strategies
        .filter((st) => !onlyDay || st.intraday === true)
        .map((st) => ({
          strategy: st,
          symbols: st.symbols.filter((s) => (q === "" || s.symbol.toUpperCase().includes(q)) && (!onlyActive || isActive(s, st.type))),
        }))
        .filter((x) => !narrowed || x.symbols.length > 0),
    }))
    .filter((g) => g.strategies.length > 0);
  const active: ActiveItem[] = [];
  for (const g of groups) {
    for (const { strategy, symbols } of g.strategies) {
      for (const s of symbols) {
        if (exitFires(s)) active.push({ group: g.group, strategy, s, exit: true });
        if (symbolState(s, strategy.type) === "ready") active.push({ group: g.group, strategy, s, exit: false });
      }
    }
  }
  active.sort((a, b) => Number(b.exit) - Number(a.exit));
  const toggle = (key: string, open: boolean) => setToggled((t) => ({ ...t, [key]: !open }));
  const empty = onlyDay ? "Nessuna strategia in giornata" : "Nessun simbolo corrisponde ai filtri";
  return (
    <div>
      <PageHeader title="Segnali">
        {data?.as_of && <span className="text-xs text-muted">{`ultimo aggiornamento ${formatDateTime(data.as_of)}`}</span>}
      </PageHeader>
      <div className="mb-4 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
        <select aria-label="Portafoglio" className={`${selectClass} w-full sm:w-56`} value={portfolio} onChange={(e) => setPortfolio(e.target.value)}>
          <option value="">Tutti i portafogli</option>
          {all.map((p) => (
            <option key={groupKey(p)} value={groupKey(p)}>
              {p.portfolio_code ? `${groupName(p)} (${p.portfolio_code})` : groupName(p)}
            </option>
          ))}
        </select>
        <Input aria-label="Cerca simbolo" placeholder="Cerca simbolo" className="w-full sm:w-44" value={query} onChange={(e) => setQuery(e.target.value)} />
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={onlyActive} onChange={(e) => setOnlyActive(e.target.checked)} className="h-4 w-4 accent-[rgb(var(--accent))]" />
          Solo segnali attivi
        </label>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={onlyDay} onChange={(e) => setOnlyDay(e.target.checked)} className="h-4 w-4 accent-[rgb(var(--accent))]" />
          Solo in giornata
        </label>
      </div>
      {isError && <p className="text-loss">Impossibile caricare i segnali</p>}
      {isLoading ? (
        <p className="text-sm text-muted">Caricamento…</p>
      ) : (
        data &&
        (all.length === 0 ? (
          <p className="text-sm text-muted">Nessuna strategia approvata</p>
        ) : (
          <>
            <ActiveList items={active} />
            {groups.length === 0 ? (
              <p className="text-sm text-muted">{empty}</p>
            ) : (
              <div className="space-y-4">
                {groups.map(({ group, strategies }) => {
                  const key = groupKey(group);
                  const open = toggled[key] ?? true;
                  const Icon = open ? ChevronDown : ChevronRight;
                  const watched = new Set(group.strategies.flatMap((st) => st.symbols.map((s) => s.symbol))).size;
                  const now = group.strategies.reduce((n, st) => n + st.symbols.filter((s) => isActive(s, st.type)).length, 0);
                  return (
                    <Card key={key}>
                      <CardHeader className="pb-2">
                        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                          <button type="button" aria-expanded={open} onClick={() => toggle(key, open)} className="flex min-w-0 items-center gap-2 text-left">
                            <Icon className="h-4 w-4 shrink-0 text-muted" aria-hidden />
                            <CardTitle className="break-words">{group.portfolio_code ? `${groupName(group)} · ${group.portfolio_code}` : groupName(group)}</CardTitle>
                          </button>
                          <span className="num text-xs text-muted">{`${group.strategies.length} strategie · ${watched} simboli · ${now} segnali adesso`}</span>
                          {group.portfolio_id != null && (
                            <Link to={`/portafogli/${group.portfolio_id}`} className="ml-auto text-xs text-accent hover:underline">
                              apri il portafoglio
                            </Link>
                          )}
                        </div>
                      </CardHeader>
                      {open && (
                        <CardContent>
                          <ul aria-label={`Strategie ${groupName(group)}`}>
                            {strategies.map(({ strategy, symbols }) => {
                              const sk = `${key}/${strategy.ref}`;
                              const sOpen = toggled[sk] ?? narrowed;
                              return <StrategyRow key={strategy.ref} strategy={strategy} symbols={symbols} open={sOpen} onToggle={() => toggle(sk, sOpen)} />;
                            })}
                          </ul>
                        </CardContent>
                      )}
                    </Card>
                  );
                })}
              </div>
            )}
          </>
        ))
      )}
      {(triggers.data?.length ?? 0) > 0 && (
        <div className="mt-6">
          <TriggersTable triggers={triggers.data ?? []} />
        </div>
      )}
    </div>
  );
}
