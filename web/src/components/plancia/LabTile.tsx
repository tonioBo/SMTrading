import { Link } from "react-router-dom";
import { FlaskConical } from "lucide-react";
import { useLabOverview } from "@/api/hooks/lab";
import { Linea } from "@/components/Linea";
import { Money } from "@/components/Money";
import { formatMoney } from "@/lib/format";
import { CRITERIA } from "@/lib/lab";
import { trialView } from "@/lib/plancia";
import { cn } from "@/lib/utils";
import { Quiet, Tile, TileBadge } from "./Tile";

const ROWS = 3;

/** Revisione 15/12 (I1): the trials' euros are not real money. */
function SimulatedTag() {
  return (
    <span className="rounded border border-muted/40 bg-muted/15 px-1 text-[10px] font-bold tracking-wide text-muted" title="Portafoglio simulato: nessun denaro reale">
      SIMULATO
    </span>
  );
}

/** «Laboratorio»: the trial portfolios (owner 12/12), open ones first: value against the share, days, endings. */
export function LabTile() {
  const { data, isError } = useLabOverview();
  const prove = data?.prove;
  const now = new Date();
  return (
    <Tile
      title="Laboratorio"
      icon={FlaskConical}
      badge={prove && <TileBadge>{`${prove.aperte} ${prove.aperte === 1 ? "strategia" : "strategie"} in prova`}</TileBadge>}
      to="/sperimentatore"
      linkText="Apri lo Sperimentatore"
    >
      {isError ? (
        <Quiet error>Laboratorio non disponibile</Quiet>
      ) : !data ? (
        <Quiet>Caricamento…</Quiet>
      ) : !prove || prove.items.length === 0 ? (
        <Quiet>Nessuna prova ancora: ogni strategia approvata come sperimentale riceve il suo portafoglio nascosto.</Quiet>
      ) : (
        <>
          <p className="text-sm text-muted">
            {`Ogni strategia in prova ha il suo portafoglio nascosto da ${formatMoney(String(CRITERIA.shareEur), "EUR")}, mosso solo dalle regole (importi simulati, nessun denaro reale). In prova ora: `}
            <Money value={prove.totale_eur} className="text-fg" />
            {" su "}
            <Money value={prove.capitale_eur} className="text-fg" />
          </p>
          <ul aria-label="Prove del Laboratorio">
            {prove.items.slice(0, ROWS).map((t) => {
              const v = trialView(t, now);
              return (
                <li key={t.portfolio_id} className="space-y-1.5 border-t border-border py-2 text-sm">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="flex items-center gap-1.5">
                      <Link to={`/portafogli/${t.portfolio_id}`} className="font-semibold hover:underline">{t.name ?? t.ref}</Link>
                      <SimulatedTag />
                    </span>
                    <span className="flex items-center gap-2">
                      <Linea points={t.linea} label={`Andamento di ${t.ref}`} width={72} height={20} />
                      <Money value={t.equity_eur} />
                    </span>
                  </div>
                  <div
                    role="meter"
                    aria-label={`Valore di ${t.ref} sul capitale`}
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={Math.round(v.fill)}
                    className="h-1.5 rounded-full bg-border"
                  >
                    <div
                      className={cn("h-full rounded-full", v.changePct != null && v.changePct < 0 ? "bg-loss" : "bg-muted")}
                      style={{ width: `${v.fill}%` }}
                    />
                  </div>
                  <div className="flex flex-wrap justify-between gap-2 text-xs text-muted">
                    <span>{v.detail}</span>
                    <span>{v.status}</span>
                  </div>
                </li>
              );
            })}
          </ul>
        </>
      )}
    </Tile>
  );
}
