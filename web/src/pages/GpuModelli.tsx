/**
 * The card «Modelli» of «Elaborazioni GPU» (10/12, the 16 GB NVIDIA card): which local model each job uses — the news
 * classification and the podcast's narration — among the ones the home PC serves (llama-swap, the backend's whitelist).
 * Admins change it, after a confirmation that says what changes; viewers read only. The default stays the 4B model.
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
  prima_dei_conti: {
    label: "Schede «prima dei conti»",
    what: "Il modello prepara le prossime schede «prima dei conti» (se il loro interruttore è acceso). Senza modello il "
      + "lavoro resta fermo.",
  },
};
const NONE = "";

export function GpuModelli({ s }: { s: GpuStatus }) {
  const admin = useIsAdmin();
  const save = useSaveGpuModels();
  const [asking, setAsking] = useState<{ job: GpuJob; nome: string } | null>(null);
  const m = s.modelli;
  if (!m) return null;
  const label = (nome: string | null | undefined) =>
    nome ? m.disponibili.find((d) => d.nome === nome)?.etichetta ?? nome : "nessuno: lavoro fermo";
  // an older backend without a job: not shown
  const jobs = (Object.keys(JOBS) as GpuJob[]).filter((j) => j in m.scelti);

  const confirm = () => {
    if (!asking) return;
    save.mutate({ [asking.job]: asking.nome === NONE ? null : asking.nome }, {
      onSuccess: () => {
        toast.success(`${JOBS[asking.job].label}: ${asking.nome || "nessun modello"}`);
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
          {jobs.map((job) => (
            <div key={job} className="space-y-1">
              <Label htmlFor={`gpu-modello-${job}`}>{JOBS[job].label}</Label>
              {admin ? (
                <select id={`gpu-modello-${job}`} className={`${selectClass} w-96 max-w-full`} value={m.scelti[job] ?? NONE}
                  onChange={(e) => e.target.value !== (m.scelti[job] ?? NONE) && setAsking({ job, nome: e.target.value })}>
                  {UNSET_JOBS.includes(job) && <option value={NONE}>— nessuno (lavoro fermo) —</option>}
                  {m.disponibili.map((d) => <option key={d.nome} value={d.nome}>{d.etichetta}</option>)}
                </select>
              ) : (
                <p id={`gpu-modello-${job}`} className="text-sm" data-testid={`gpu-modello-${job}`}>{label(m.scelti[job])}</p>
              )}
            </div>
          ))}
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
