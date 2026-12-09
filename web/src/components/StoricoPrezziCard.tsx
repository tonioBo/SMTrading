/**
 * «Storico dei prezzi e dei dati» in «Salute del sistema»: the space of the three price tables, the rows written today, the
 * backfill of the past (daily and minute bars) and the evening refresh of the daily bars, the writers of each process; and
 * the kept data (news, macro, sentiment, prediction quotes, calendar events): rows, space and last write per kind, the
 * rows of today and the backfill of the macro series.
 */
import { useStoricoStatus, type StoricoBackfillKind, type StoricoDati, type StoricoDatiKind, type StoricoStatus } from "@/api/hooks/storico";
import { StatusBadge } from "@/components/StatusBadge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatBytes, formatDateTime } from "@/lib/format";

const TABLE_LABEL = { price_ticks: "Prezzi ricevuti", bars_1m: "Candele al minuto", bars_1d: "Candele giornaliere" } as const;
const years = (days: number) => {
  const y = Math.round(days / 365);
  return y === 1 ? "1 anno" : `${y} anni`;
};
/** The labels of the two backfills, with their targets when the server says them. */
function kindLabels(o: StoricoStatus["obiettivi"]) {
  if (!o) return { "1d": "Giornaliere", "1m": "Al minuto" };
  return {
    "1d": `Giornaliere (fin dove c'è, al massimo ${o.anni_1d} anni)`,
    "1m": `Al minuto (${years(o.giorni_1m)} per tutto il catalogo, ${years(o.giorni_1m_seguiti)} per i titoli seguiti)`,
  };
}
const FEED_LABEL: Record<string, string> = { sip: "tutte le borse (flusso completo)", iex: "solo IEX" };

const n = (v: number) => v.toLocaleString("it-IT");
/** Bytes, in GB from 1 GB up (the tables grow by tens of GB a year). */
const size = (b: number) =>
  b >= 1024 ** 3 ? `${(Math.round((b / 1024 ** 3) * 10) / 10).toLocaleString("it-IT")} GB` : formatBytes(b);
const date = (iso: string | null) => (iso ? iso.slice(0, 10).split("-").reverse().join("/") : "—");

const DATI_LABEL: Record<StoricoDatiKind, string> = {
  notizie: "Notizie",
  macro: "Dati macro e tassi",
  sentimento: "Sentiment",
  previsioni: "Mercati di previsione",
  eventi: "Calendario e trimestrali",
};

function Dati({ d }: { d: StoricoDati }) {
  const r = d.recupero_macro;
  return (
    <div>
      <p className="text-xs font-medium uppercase tracking-wide text-muted">Notizie e dati delle fonti (dal 04/12)</p>
      <ul className="space-y-0.5" aria-label="Dati">
        {(Object.keys(DATI_LABEL) as StoricoDatiKind[]).map((k) => {
          const t = d.tipi[k];
          if (!t) return null;
          return (
            <li key={k}>
              {DATI_LABEL[k]}: {n(t.righe)} righe, <span className="num">{size(t.byte)}</span>
              {d.righe_oggi[k] > 0 && <>, {n(d.righe_oggi[k])} oggi</>}
              {" · "}
              {t.ultima_scrittura ? `ultima scrittura ${formatDateTime(t.ultima_scrittura)}` : "nessuna scrittura"}
            </li>
          );
        })}
      </ul>
      <p className="text-xs text-muted">
        Recupero delle serie macro dal 2000 (di notte): {n(r.fatte)} di {n(r.voci)} fatte, {n(r.righe)} righe
        {r.in_errore > 0 && <>, {n(r.in_errore)} in errore</>}
      </p>
    </div>
  );
}

function Backfill({ label, k }: { label: string; k: StoricoBackfillKind }) {
  return (
    <li>
      <span className="font-medium">{label}</span>: {k.percentuale == null ? "non iniziato" : `${String(k.percentuale).replace(".", ",")}% dei simboli`} ·{" "}
      {n(k.fatti)} fatti, {n(k.da_fare)} da fare{k.errori > 0 && `, ${n(k.errori)} in errore`}
      {(k.sospesi ?? 0) > 0 && `, ${n(k.sospesi ?? 0)} sospesi (titolo tolto dal catalogo)`} · {n(k.candele)} candele in {n(k.chiamate)} chiamate
      {k.fino_a && <> · arrivato al {date(k.fino_a)}</>}
      {k.con_nota > 0 && <> · {n(k.con_nota)} con una nota</>}
    </li>
  );
}

export function StoricoPrezziCard() {
  const { data, isError } = useStoricoStatus();
  const labels = kindLabels(data?.obiettivi);
  const feed = data?.ultima_passata?.flusso ?? data?.obiettivi?.flusso;
  return (
    <Card role="region" aria-label="Storico dei prezzi e dei dati">
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 space-y-0 pb-2">
        <CardTitle className="text-base">Storico dei prezzi e dei dati</CardTitle>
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
                <Backfill label={labels["1d"]} k={data.recupero["1d"]} />
                <Backfill label={labels["1m"]} k={data.recupero["1m"]} />
              </ul>
              {feed && (
                <p className="text-xs text-muted">
                  Candele delle azioni USA: {FEED_LABEL[feed] ?? feed}
                  {data.ultima_passata?.flusso_nota && <> · {String(data.ultima_passata.flusso_nota)}</>}
                </p>
              )}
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
            {data.dati && <Dati d={data.dati} />}
          </>
        )}
      </CardContent>
    </Card>
  );
}
