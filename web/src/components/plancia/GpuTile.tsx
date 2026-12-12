import { Cpu } from "lucide-react";
import { useConferenceCalls } from "@/api/hooks/conferenceCall";
import { useGpu, useGpuAdesso, useGpuRiassunti } from "@/api/hooks/gpu";
import { usePodcastEpisodes } from "@/api/hooks/podcast";
import { formatDecimal } from "@/lib/format";
import { formatDay } from "@/lib/goals";
import { callsToday, modelReach, servedToday } from "@/lib/plancia";
import { Quiet, Row, Stat, Tile, TileBadge } from "./Tile";

const SPENTO = <span className="text-muted">spento</span>;

function Documenti() {
  const gpu = useGpu().data;
  if (!gpu) return <Row label="Documenti societari">—</Row>;
  const on = gpu.interruttori.documenti === true;
  return <Row label="Documenti societari">{on && gpu.documenti ? `${gpu.documenti.schede_oggi} schede oggi` : SPENTO}</Row>;
}

function Riassunti() {
  const data = useGpuRiassunti().data;
  if (!data) return <Row label="Riassunti per gli agenti">—</Row>;
  return <Row label="Riassunti per gli agenti">{data.interruttore ? `${servedToday(data.serviti, new Date())} oggi` : SPENTO}</Row>;
}

function ConferenceCall() {
  const data = useConferenceCalls().data;
  if (!data) return <Row label="Conference call">—</Row>;
  return (
    <Row label="Conference call">
      {data.interruttore ? `${callsToday(data.calls, new Date())} riassunte oggi · ${data.in_coda} in coda` : SPENTO}
    </Row>
  );
}

const EPISODE_STATE = { pronto: "pronto", inviato: "inviato", errore: "non riuscito" } as const;

function Podcast() {
  const data = usePodcastEpisodes().data;
  const last = data?.items[0];
  return (
    <Row label="Podcast">
      {data?.in_corso ? "in preparazione" : last ? `${formatDay(last.giorno).slice(0, 5)} ${last.edizione === "ita" ? "🇮🇹" : "🇺🇸"} ${EPISODE_STATE[last.stato]}` : "—"}
    </Row>
  );
}

/** The «Regista della scheda»: what is on the card now and the queue. */
function Regista() {
  const regista = useGpuAdesso().data?.regista;
  if (!regista) return null;
  const now = regista.in_corso?.[0];
  return (
    <div className="flex flex-wrap justify-between gap-2 rounded-md bg-bg px-3 py-2 text-xs text-muted">
      <span>
        {"Regista: ora sulla scheda "}
        <strong className="text-fg">{regista.attivo ? (now?.etichetta ?? "nessun lavoro") : "non attivo"}</strong>
      </span>
      <span>
        {"in coda "}
        <strong className="num text-fg">{regista.in_coda?.length ?? 0}</strong>
        {regista.cambi_oggi != null && (
          <>
            {" · cambi di modello oggi "}
            <strong className="num text-fg">{regista.cambi_oggi}</strong>
          </>
        )}
      </span>
    </div>
  );
}

/** «Elaborazioni GPU» with the «Regista della scheda»: the model, today's counts, the other jobs. */
export function GpuTile() {
  const { data, isError } = useGpu();
  const adesso = useGpuAdesso().data;
  const reach = modelReach(adesso?.modello.stato);
  const c = data?.classificazione;
  return (
    <Tile
      title="Elaborazioni GPU"
      icon={Cpu}
      badge={data && <TileBadge dot={reach.tone === "info" ? "neutral" : reach.tone}>{`${data.modello.nome}, ${reach.text}`}</TileBadge>}
      to="/elaborazioni-gpu"
      linkText="Apri Elaborazioni GPU"
    >
      {isError ? (
        <Quiet error>Elaborazioni GPU non disponibili</Quiet>
      ) : !data || !c ? (
        <Quiet>Caricamento…</Quiet>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <Stat value={c.oggi} label="notizie lette oggi" />
            <Stat value={c.errori_oggi} label="errori" tone={c.errori_oggi > 0 ? "loss" : undefined} />
            <Stat value={c.secondi_per_notizia == null ? "—" : `${formatDecimal(String(c.secondi_per_notizia), 1)} s`} label="a notizia" />
            <Stat value={c.gravi_oggi} label="gravi" tone={c.gravi_oggi > 0 ? "warn" : undefined} />
          </div>
          <div>
            <Documenti />
            <Riassunti />
            <ConferenceCall />
            <Podcast />
          </div>
          <Regista />
        </>
      )}
    </Tile>
  );
}
