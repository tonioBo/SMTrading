/**
 * «Storico dei prezzi» in «Salute del sistema»: the space of the three tables, the rows written today, the backfill of
 * the past (daily and minute bars) and the evening refresh of the daily bars, and the writers of each process.
 */
import { useStoricoStatus, type StoricoBackfillKind } from "@/api/hooks/storico";
import { StatusBadge } from "@/components/StatusBadge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatBytes, formatDateTime } from "@/lib/format";

const TABLE_LABEL = { price_ticks: "Prezzi ricevuti", bars_1m: "Candele al minuto", bars_1d: "Candele giornaliere" } as const;
const KIND_LABEL = { "1d": "Giornaliere (10 anni)", "1m": "Al minuto (1 anno)" } as const;

const n = (v: number) => v.toLocaleString("it-IT");
/** Bytes, in GB from 1 GB up (the tables grow by tens of GB a year). */
const size = (b: number) =>
  b >= 1024 ** 3 ? `${(Math.round((b / 1024 ** 3) * 10) / 10).toLocaleString("it-IT")} GB` : formatBytes(b);
const date = (iso: string | null) => (iso ? iso.slice(0, 10).split("-").reverse().join("/") : "—");

function Backfill({ label, k }: { label: string; k: StoricoBackfillKind }) {
  return (
    <li>
      <span className="font-medium">{label}</span>: {k.percentuale == null ? "non iniziato" : `${String(k.percentuale).replace(".", ",")}% dei simboli`} ·{" "}
      {n(k.fatti)} fatti, {n(k.da_fare)} da fare{k.errori > 0 && `, ${n(k.errori)} in errore`} · {n(k.candele)} candele in {n(k.chiamate)} chiamate
      {k.fino_a && <> · arrivato al {date(k.fino_a)}</>}
      {k.con_nota > 0 && <> · {n(k.con_nota)} con una nota</>}
    </li>
  );
}

export function StoricoPrezziCard() {
  const { data, isError } = useStoricoStatus();
  return (
    <Card role="region" aria-label="Storico dei prezzi">
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 space-y-0 pb-2">
        <CardTitle className="text-base">Storico dei prezzi</CardTitle>
        {data && <StatusBadge tone={data.attivo ? "ok" : "neutral"}>{data.attivo ? "attivo" : "spento"}</StatusBadge>}
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        {isError && <p className="text-loss">Stato dello storico non leggibile</p>}
        {!data ? (
          !isError && <p className="text-muted">Caricamento…</p>
        ) : (
          <>
            <ul className="space-y-0.5" aria-label="Spazio">
              {(Object.keys(TABLE_LABEL) as (keyof typeof TABLE_LABEL)[]).map((t) => (
                <li key={t}>
                  {TABLE_LABEL[t]}: <span className="num">{size(data.spazio[t].byte)}</span>, circa {n(data.spazio[t].righe_stimate)} righe
                </li>
              ))}
              <li className="text-muted">Totale: {size(data.byte_totali)}</li>
            </ul>
            <p>
              Scritte oggi: {n(data.righe_oggi.prezzi)} prezzi, {n(data.righe_oggi["1m"])} candele al minuto, {n(data.righe_oggi["1d"])} giornaliere
            </p>
            <div>
              <p className="text-xs font-medium uppercase tracking-wide text-muted">Recupero del passato (di notte)</p>
              <ul className="space-y-0.5" aria-label="Recupero">
                <Backfill label={KIND_LABEL["1d"]} k={data.recupero["1d"]} />
                <Backfill label={KIND_LABEL["1m"]} k={data.recupero["1m"]} />
              </ul>
            </div>
            <p>
              Aggiornamento serale delle giornaliere ({date(data.aggiornamento_serale.giorno)}): {n(data.aggiornamento_serale.aggiornati)} di{" "}
              {n(data.aggiornamento_serale.simboli)} simboli
            </p>
            {data.scrittura.length > 0 && (
              <p className="text-xs text-muted">
                Scrittura:{" "}
                {data.scrittura
                  .map((w) => `${w.processo} ${n(w.prezzi.scritti)} prezzi scritti, ${n(w.prezzi.in_coda)} in coda${w.prezzi.scartati + w.candele.scartati > 0 ? `, ${n(w.prezzi.scartati + w.candele.scartati)} scartati` : ""}${w.prezzi.errori + w.candele.errori > 0 ? `, ${n(w.prezzi.errori + w.candele.errori)} errori` : ""}`)
                  .join(" · ")}
              </p>
            )}
            {data.ultima_passata && <p className="text-xs text-muted">Ultima passata del recupero: {formatDateTime(data.ultima_passata.at)}</p>}
          </>
        )}
      </CardContent>
    </Card>
  );
}
