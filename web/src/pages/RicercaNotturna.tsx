import { Link } from "react-router-dom";
import type { ReactNode } from "react";
import { useRicerca } from "@/api/hooks/ricerca";
import type { RicercaCandidata, RicercaNotte, RicercaOos } from "@/api/types";
import { ContiReali } from "@/components/ContiReali";
import { PageHeader } from "@/components/PageHeader";
import { StatusBadge, type StatusTone } from "@/components/StatusBadge";
import { Card, CardContent } from "@/components/ui/card";
import { formatDateTime, formatDecimal } from "@/lib/format";

const GIORNI_PROVA = 20;

const STATO: Record<RicercaCandidata["stato"], { label: string; tone: StatusTone }> = {
  in_attesa: { label: "in lista d'attesa", tone: "neutral" },
  in_prova: { label: "in prova", tone: "info" },
  proposta: { label: "proposta al CEO", tone: "ok" },
  ritirata: { label: "ritirata", tone: "warn" },
  scaduta: { label: "scaduta", tone: "neutral" },
};

const NOTTE_STATO: Record<RicercaNotte["stato"], { label: string; tone: StatusTone }> = {
  in_corso: { label: "in corso", tone: "info" },
  completata: { label: "completata", tone: "ok" },
  interrotta: { label: "interrotta a fine finestra", tone: "warn" },
};

/** «YYYY-MM-DD» as «dd/MM/yyyy». */
function day(iso: string | null | undefined): string {
  if (!iso) return "—";
  const [y, m, d] = iso.slice(0, 10).split("-");
  return d ? `${d}/${m}/${y}` : iso;
}

function durata(secondi: number): string {
  const min = Math.floor(Math.max(secondi, 0) / 60);
  const h = Math.floor(min / 60);
  return h ? `${h} h ${min % 60} min` : `${min} min`;
}

function intero(n: number): string {
  return formatDecimal(String(n), 0);
}

/** «+9,4%/anno» from a CAGR in percent. */
function annuo(v: string | null | undefined): string | null {
  if (v == null || v === "") return null;
  const s = formatDecimal(String(v), 1);
  return `${s.startsWith("-") ? "" : "+"}${s}%/anno`;
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="mb-6">
      <h2 className="mb-2 text-lg font-semibold">{title}</h2>
      {children}
    </section>
  );
}

function Empty({ children }: { children: ReactNode }) {
  return <p className="text-sm text-muted-foreground">{children}</p>;
}

function Confronto({ label, oos }: { label: string; oos: RicercaOos | null | undefined }) {
  const a = annuo(oos?.cagr_pct);
  if (!a) return null;
  return <span>{`${label}: ${a}`}</span>;
}

function Numeri({ c }: { c: RicercaCandidata }) {
  const m = c.metriche ?? {};
  const oos = m.oos ?? {}; // what the checks judge; oos_parametri was chosen on the whole history, never shown
  const fin = typeof m.finestre_positive === "string" ? m.finestre_positive.split("/") : null;
  const cagr = annuo(oos.cagr_pct);
  return (
    <div className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
      {cagr && <span className="font-medium">{`fuori campione ${cagr}`}</span>}
      {oos.max_drawdown_pct != null && <span>{`calo massimo ${formatDecimal(String(oos.max_drawdown_pct), 1)}%`}</span>}
      {oos.sharpe != null && <span>{`Sharpe ${formatDecimal(String(oos.sharpe), 2)}`}</span>}
      {fin && fin.length === 2 && <span>{`${fin[0]} finestre su ${fin[1]} positive`}</span>}
      {c.genitore_ref && <Confronto label={c.genitore_ref} oos={m.genitore_oos} />}
      <Confronto label="compra e tieni" oos={m.compra_tieni_oos} />
      <span>{`DSR ${formatDecimal(String(c.dsr), 2)}`}</span>
    </div>
  );
}

function CandidataRow({ c }: { c: RicercaCandidata }) {
  const st = STATO[c.stato];
  return (
    <li className="border-b border-border py-2 last:border-0">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-xs">{c.ref}</span>
        <span className="font-medium">{c.nome}</span>
        <StatusBadge tone={st.tone} title={c.motivo ?? undefined}>{st.label}</StatusBadge>
      </div>
      <p className="text-sm text-muted-foreground">{c.descrizione}</p>
      <Numeri c={c} />
    </li>
  );
}

function Notti({ notti }: { notti: RicercaNotte[] }) {
  if (!notti.length) return <Empty>Nessuna notte ancora</Empty>;
  return (
    <ul>
      {notti.map((n) => {
        const st = NOTTE_STATO[n.stato];
        return (
          <li key={n.notte} className="border-b border-border py-2 text-sm last:border-0">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <span className="font-medium">{day(n.notte)}</span>
              <StatusBadge tone={st.tone}>{st.label}</StatusBadge>
              <span>{`${intero(n.famiglie)} famiglie, ${intero(n.combinazioni)} combinazioni in ${durata(n.secondi)}`}</span>
              <span>{`candidate ${n.candidate}, scartate ${intero(n.scartate)}`}</span>
            </div>
            {n.avvisi.map((a) => (
              <p key={a} className="text-warn">{`Attenzione: ${a}`}</p>
            ))}
          </li>
        );
      })}
    </ul>
  );
}

function InProva({ c }: { c: RicercaCandidata }) {
  const k = c.criteri;
  return (
    <li className="border-b border-border py-2 last:border-0">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-xs">{c.ref}</span>
        {c.portafoglio ? (
          <Link to={`/portafogli/${c.portafoglio.id}`} className="text-accent hover:underline">{c.portafoglio.name}</Link>
        ) : (
          <span>{c.nome}</span>
        )}
        <StatusBadge tone={STATO[c.stato].tone}>{STATO[c.stato].label}</StatusBadge>
      </div>
      <ContiReali refName={c.ref} nome={c.nome} consenso={c.consenso} note={c.genitore_ref ? `È una messa a punto di ${c.genitore_ref}: se il CEO l'ha adottata lì, il tuo sì e l'importo valgono anche per ${c.genitore_ref}.` : undefined} />
      {k ? (
        <p className="text-sm">
          {`${k.trading_days} giorni su ${GIORNI_PROVA}, ${k.closed_trades} operazioni chiuse, netto ${formatDecimal(k.net_pnl_eur, 2)} €, calo massimo ${formatDecimal(k.max_drawdown_pct, 1)}%`}
        </p>
      ) : (
        <p className="text-sm text-muted-foreground">{`in prova dal ${day(c.in_prova_dal)}`}</p>
      )}
    </li>
  );
}

export default function RicercaNotturna() {
  const q = useRicerca();
  const data = q.data;
  const best = data ? [...data.candidate].sort((a, b) => b.dsr - a.dsr) : [];
  return (
    <div>
      <PageHeader title="Ricerca notturna" />
      <p className="mb-4 text-sm text-muted-foreground">
        Ogni notte dalle 22:30 alle 06:30 SMTrading prova in massa varianti delle strategie approvate e combinazioni nuove
        sullo storico, con i controlli contro la fortuna. Le candidate migliori vanno in prova su un portafoglio nascosto
        da 4.000 €; dopo 20 giorni di borsa con i criteri rispettati arrivano al CEO, che decide da solo per i portafogli di
        prova. Sui conti reali serve il tuo sì: dopo altri 20 giorni buoni ricevi un avviso su Telegram e qui scegli tu se
        ammetterle e fino a quanti euro.
      </p>
      {q.isLoading && <Empty>Caricamento…</Empty>}
      {q.isError && <Empty>Ricerca notturna non disponibile.</Empty>}
      {data && (
        <>
          <Card className="mb-6">
            <CardContent className="pt-4">
              <Section title="Ultime notti">
                <Notti notti={data.notti} />
              </Section>
            </CardContent>
          </Card>
          <Section title="Candidate">
            {best.length ? <ul>{best.map((c) => <CandidataRow key={c.ref} c={c} />)}</ul> : <Empty>Nessuna candidata.</Empty>}
          </Section>
          <Section title="In prova">
            {data.in_prova.length ? <ul>{data.in_prova.map((c) => <InProva key={c.ref} c={c} />)}</ul> : <Empty>Nessuna candidata in prova.</Empty>}
          </Section>
          <Section title="Lista d'attesa">
            {data.attesa.length ? (
              <ol className="text-sm">
                {data.attesa.map((c) => (
                  <li key={c.ref} className="flex flex-wrap gap-2 py-1">
                    <span className="font-mono text-xs">{c.ref}</span>
                    <span>{c.nome}</span>
                    <span className="text-muted-foreground">{`DSR ${formatDecimal(String(c.dsr), 2)}, dal ${formatDateTime(c.in_attesa_dal)}`}</span>
                  </li>
                ))}
              </ol>
            ) : (
              <Empty>Lista d'attesa vuota.</Empty>
            )}
          </Section>
          <Section title="Non funziona">
            {data.non_funziona.length ? (
              <ul className="text-sm">
                {data.non_funziona.map((f) => (
                  <li key={f.chiave} className="border-b border-border py-1 last:border-0">
                    <span className="font-medium">{f.nome}</span>
                    {" — "}
                    <span>{f.motivo ?? "—"}</span>
                    <span className="text-muted-foreground">{` (${day(f.quando)}, ${f.prove_totali} prove)`}</span>
                  </li>
                ))}
              </ul>
            ) : (
              <Empty>Nessuna famiglia scartata negli ultimi 30 giorni.</Empty>
            )}
          </Section>
        </>
      )}
    </div>
  );
}
