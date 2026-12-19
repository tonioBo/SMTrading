/**
 * The card «Modelli» of «Elaborazioni GPU» (10/12, the 16 GB NVIDIA card): which local model each job uses — the news
 * classification, the podcast's narration, the European sources' translation (uso 5), the «umore dei social» (uso 9),
 * the agents' digests (uso 4), the companies' documents (uso 6), the «prima dei conti» cards (uso 7) and the summary
 * of the results conference calls (uso 8) — among the ones the home PC serves (llama-swap, the backend's whitelist).
 * Admins change it, after a confirmation that says what changes; viewers read only. The default stays the 4B model,
 * but a job of UNSET_JOBS (or of the backend's `opzionali`) has none until chosen: «nessuno», it does nothing.
 */
import { useState } from "react";
import { toast } from "sonner";
import { ApiError } from "@/api/client";
import { useIsAdmin } from "@/api/hooks/auth";
import { type GpuJob, type GpuStatus, UNSET_JOBS, useSaveGpuModels } from "@/api/hooks/gpu";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { selectClass } from "@/components/FormField";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";

const JOBS: Record<GpuJob, { label: string; what: string }> = {
  classificazione: {
    label: "Classificazione delle notizie",
    what: "Il nuovo modello legge le notizie dal prossimo giro. È una nuova versione della classificazione: il "
      + "Laboratorio e gli agenti vedono solo le notizie lette dal nuovo modello, le altre vengono rilette di notte "
      + "dal recupero notturno (se acceso). La sentinella usa subito le letture del nuovo modello.",
  },
  podcast: {
    label: "Racconto delle notizie nel podcast",
    what: "Il nuovo modello racconta le notizie dal prossimo episodio; i numeri restano quelli di SMTrading.",
  },
  fonti_eu: {
    label: "Traduzione fonti europee",
    what: "Il modello traduce in italiano le notizie delle fonti europee accese e le collega ai titoli del conto "
      + "Europa, dal prossimo minuto. Senza modello la traduzione è spenta.",
  },
  umore: {
    label: "Umore dei social",
    what: "Il nuovo modello legge i post dei social dal prossimo giro. Senza un modello scelto il lavoro non fa nulla.",
  },
  riassunti: {
    label: "Riassunti per gli agenti",
    what: "Il nuovo modello prepara i riassunti dal prossimo giro (se l'interruttore è acceso). «Nessuno»: i "
      + "riassunti si fermano e gli agenti tornano alle liste di notizie.",
  },
  documenti: {
    label: "Documenti societari",
    what: "Il nuovo modello legge i documenti societari dal prossimo passaggio (se il lavoro è acceso); le schede già "
      + "scritte restano, nessun documento viene riletto.",
  },
  visione: {
    label: "Immagini dei documenti",
    what: "Il modello che vede le immagini legge tabelle e grafici dei PDF delle società (se l'interruttore «PDF dei "
      + "comunicati» è acceso). I numeri letti così restano segnati come «non verificati». Senza modello si legge solo il "
      + "testo dei PDF.",
  },
  prima_dei_conti: {
    label: "Schede «prima dei conti»",
    what: "Il modello prepara le prossime schede «prima dei conti» (se il loro interruttore è acceso). Senza modello il "
      + "lavoro resta fermo.",
  },
  conference_call: {
    label: "Riassunto delle conference call",
    what: "Il nuovo modello riassume le prossime conference call (le schede già pronte restano). Senza un modello "
      + "scelto il lavoro non fa nulla; parte solo con il suo interruttore acceso.",
  },
  voci: {
    label: "Voci non confermate",
    what: "Il nuovo modello rilegge le prossime notizie che sembrano voci. Conviene lo stesso modello della "
      + "classificazione: niente cambio di modello sulla scheda. Senza modello il lavoro non fa nulla.",
  },
  traduzione_notizie: {
    label: "Notizie in italiano",
    what: "Il nuovo modello traduce i titoli delle prossime notizie; quelli già tradotti restano. Conviene lo stesso "
      + "modello della classificazione: niente cambio di modello sulla scheda. Senza modello il lavoro non fa nulla.",
  },
  resoconto_mensile: {
    label: "Resoconto mensile",
    what: "Il nuovo modello sceglie quali frasi già pronte aggiungere al commento dei prossimi resoconti: non scrive "
      + "testo suo. Senza modello il resoconto esce lo stesso, con le frasi fisse.",
  },
  dati_macro: {
    label: "Dati macro rispetto alle attese",
    what: "Il nuovo modello legge le notizie dei prossimi dati macro. Senza modello il lavoro non fa nulla.",
  },
  banche_centrali: {
    label: "Banche centrali",
    what: "Il nuovo modello legge i prossimi documenti di Fed e BCE; quelli già letti restano. Senza modello il "
      + "lavoro non fa nulla.",
  },
  legami: {
    label: "Legami tra aziende",
    what: "Il nuovo modello legge i prossimi bilanci annuali (uno all'ora); i legami già trovati restano. Senza "
      + "modello il lavoro non fa nulla.",
  },
};
const NONE = "";

export function GpuModelli({ s }: { s: GpuStatus }) {
  const admin = useIsAdmin();
  const save = useSaveGpuModels();
  const [asking, setAsking] = useState<{ job: GpuJob; nome: string } | null>(null);
  const m = s.modelli;
  if (!m) return null;
  const choices = (job: GpuJob) => m.per_lavoro?.[job] ?? m.disponibili;
  const label = (nome: string | null | undefined) =>
    nome ? ([...m.disponibili, ...Object.values(m.per_lavoro ?? {}).flat()].find((d) => d.nome === nome)?.etichetta ?? nome) : "nessuno (lavoro fermo)";
  const optional = new Set<GpuJob>([...UNSET_JOBS, ...(m.opzionali ?? [])]);
  const jobs = (Object.keys(JOBS) as GpuJob[]).filter((job) => job in m.scelti);  // an older backend: not its new jobs
  const confirm = () => {
    if (!asking) return;
    save.mutate({ [asking.job]: asking.nome === NONE ? null : asking.nome }, {
      onSuccess: () => {
        toast.success(`${JOBS[asking.job].label}: ${label(asking.nome)}`);
        setAsking(null);
      },
      onError: (e) => toast.error(e instanceof ApiError ? e.message : "Salvataggio non riuscito"),
    });
  };

  return (
    <Card>
      <CardHeader><CardTitle>Modelli</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        <p className="max-w-3xl text-sm text-muted">
          Il modello locale che usa ciascun lavoro. Il PC ne tiene in memoria uno alla volta: se due lavori usano modelli
          diversi, il passaggio dall'uno all'altro costa qualche secondo. I modelli più grandi girano solo sulla scheda
          NVIDIA da 16 GB.
        </p>
        <div className="flex flex-wrap gap-6">
          {jobs.map((job) => {
            const cur = m.scelti[job] ?? NONE;
            return (
              <div key={job} className="space-y-1">
                <Label htmlFor={`gpu-modello-${job}`}>{JOBS[job].label}</Label>
                {admin ? (
                  <select id={`gpu-modello-${job}`} className={`${selectClass} w-96 max-w-full`} value={cur}
                    onChange={(e) => e.target.value !== cur && (e.target.value || optional.has(job))
                      && setAsking({ job, nome: e.target.value })}>
                    {(optional.has(job) || !m.scelti[job]) && <option value={NONE}>{label(null)}</option>}
                    {choices(job).map((d) => <option key={d.nome} value={d.nome}>{d.etichetta}</option>)}
                  </select>
                ) : (
                  <p id={`gpu-modello-${job}`} className="text-sm" data-testid={`gpu-modello-${job}`}>{label(cur)}</p>
                )}
              </div>
            );
          })}
        </div>
      </CardContent>
      {asking && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && setAsking(null)}
          title={asking.nome ? `${JOBS[asking.job].label}: passare a ${asking.nome}?` : `${JOBS[asking.job].label}: togliere il modello?`}
          description={JOBS[asking.job].what}
          confirmLabel="Cambia modello"
          pending={save.isPending}
          error={save.error ? (save.error instanceof ApiError ? save.error.message : "Salvataggio non riuscito") : null}
          onConfirm={confirm}
        />
      )}
    </Card>
  );
}
