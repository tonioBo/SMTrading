/**
 * The card «Fonti europee» of «Elaborazioni GPU» (uso 5, 11/12): official European news sources for the European
 * account, written into the news archive and translated into Italian by the local model (its own job in «Modelli»).
 * The use's switch and one per source, all off after deploy; each source shows the outcome of its terms check, the
 * doubtful ones are the owner's call. Admins switch, viewers read.
 */
import { toast } from "sonner";
import { ApiError } from "@/api/client";
import { useIsAdmin } from "@/api/hooks/auth";
import { type FonteEu, useFontiEu, useSaveFontiEu } from "@/api/hooks/gpu";
import { StatusBadge, type StatusTone } from "@/components/StatusBadge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import { formatDateTime } from "@/lib/format";

const TERMINI: Record<FonteEu["esito_termini"], { label: string; tone: StatusTone }> = {
  consentita: { label: "termini: consentita", tone: "ok" },
  dubbia: { label: "termini: da decidere", tone: "warn" },
  da_verificare: { label: "termini: da verificare", tone: "warn" },
};

export function FontiEuCard() {
  const admin = useIsAdmin();
  const { data } = useFontiEu();
  const save = useSaveFontiEu();
  if (!data) return null;
  const send = (body: { fonti_eu?: boolean; fonti?: Record<string, boolean> }) =>
    save.mutate(body, { onError: (e) => toast.error(e instanceof ApiError ? e.message : "Salvataggio non riuscito") });
  const t = data.traduzione;
  return (
    <Card>
      <CardHeader><CardTitle>Fonti europee</CardTitle></CardHeader>
      <CardContent className="space-y-3 text-sm">
        <p className="max-w-3xl text-muted">
          Notizie ufficiali europee per il conto Europa, nella lingua originale, nell'archivio delle notizie ogni{" "}
          {data.raccolta.ogni_minuti} minuti; il modello locale le traduce in italiano e le collega ai titoli del conto.
          Gli agenti le leggono con get_news_europa. Informazione, mai un ordine.
        </p>
        <label className="flex items-center gap-2">
          <Switch checked={data.acceso} disabled={!admin || save.isPending}
            onCheckedChange={(v) => send({ fonti_eu: v })} aria-label="Fonti europee" />
          <span>Fonti europee: {data.acceso ? "acceso" : "spento"}</span>
        </label>
        <ul className="space-y-2">
          {data.fonti.map((f) => (
            <li key={f.codice} className="space-y-0.5" data-testid={`fonte-${f.codice}`}>
              <label className="flex flex-wrap items-center gap-2">
                <Switch checked={f.acceso} disabled={!admin || save.isPending}
                  onCheckedChange={(v) => send({ fonti: { [f.codice]: v } })} aria-label={f.nome} />
                <span>{f.nome} ({f.lingua})</span>
                <StatusBadge tone={TERMINI[f.esito_termini].tone} title={f.termini}>{TERMINI[f.esito_termini].label}</StatusBadge>
                {f.ultima && (
                  <span className="text-muted">
                    {f.ultima.errore ? `ultima lettura: ${f.ultima.errore}` : `ultima lettura: ${f.ultima.voci} voci, ${f.ultima.nuove} nuove`}
                  </span>
                )}
              </label>
              <p className="max-w-3xl text-xs text-muted">{f.termini}</p>
            </li>
          ))}
        </ul>
        <p data-testid="fonti-eu-traduzione">
          Traduzione: {data.modello ? `modello ${data.modello}` : "nessun modello scelto (spenta)"}
          {t?.at && ` · ultima ${formatDateTime(t.at)}: ${t.tradotte ?? 0} tradotte, ${t.errori ?? 0} errori (${t.esito ?? "ok"})`}
          {data.in_coda != null && ` · in coda ${data.in_coda}`} · oggi {data.oggi} notizie
        </p>
      </CardContent>
    </Card>
  );
}
