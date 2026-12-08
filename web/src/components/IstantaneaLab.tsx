/**
 * «Istantanea notturna per il laboratorio» (the «Sestante» page, admin only): the switch of the nightly Sestante
 * snapshot (off by default: on only after Sestante's answer and the owner's yes) and what the last nights kept.
 * The fundamentals (Finnhub or Yahoo) are kept every night regardless; this switch only adds Sestante's answers.
 */
import { toast } from "sonner";
import { ApiError } from "@/api/client";
import {
  useLabIstantanea,
  useSaveLabIstantanea,
} from "@/api/hooks/labIstantanea";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import { formatDate, formatDecimal } from "@/lib/format";

const num = (n: number) => formatDecimal(String(n), 0);

export function IstantaneaLab() {
  const q = useLabIstantanea();
  const save = useSaveLabIstantanea();
  const s = q.data;
  if (!s) return null;
  const title = `Istantanea notturna per il laboratorio: ${s.titoli_sestante} titoli × ${s.strumenti.length} strumenti`;
  const toggle = (on: boolean) =>
    save.mutate(
      { sestante_on: on },
      {
        onSuccess: () =>
          toast.success(
            on
              ? "Istantanea di Sestante accesa"
              : "Istantanea di Sestante spenta",
          ),
        onError: (e) =>
          toast.error(
            e instanceof ApiError ? e.message : "Salvataggio non riuscito",
          ),
      },
    );
  const f = s.fondamentali;
  const n = s.sestante;

  return (
    <Card data-testid="istantanea-lab">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center justify-between gap-2">
          {title}
          <label className="flex items-center gap-2 text-sm font-normal">
            <Switch
              checked={s.sestante_on}
              disabled={save.isPending}
              onCheckedChange={toggle}
              aria-label="Istantanea notturna per il laboratorio"
            />
            {s.sestante_on ? "accesa" : "spenta"}
          </label>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 text-sm">
        <p className="max-w-3xl text-muted">
          Ogni notte fra le 23:45 e le 05:00 SMTrading chiede a Sestante
          previsione, regime e tendenza dei {s.titoli_sestante} titoli USA più
          scambiati del mese, una chiamata alla volta con almeno un secondo fra
          una e l'altra (circa 30–40 minuti), con le nostre barre, e salva le
          risposte con l'ora in cui sono arrivate, la versione del modello che
          le ha date e l'impronta delle barre mandate: fra qualche anno il
          laboratorio avrà uno storico «come si sapeva allora». Dopo 20 errori
          di fila si ferma fino alla notte dopo. Ritmo e finestra li ha
          approvati Sestante (8/12); parte spenta e la accende una persona. I
          fondamentali delle azioni USA ed europee (Finnhub o Yahoo) si salvano
          ogni notte in ogni caso.
        </p>
        <p>
          Fondamentali dell'ultima notte:{" "}
          {f.giorno
            ? `${formatDate(f.giorno)}: ${num(f.righe)} titoli`
            : "nessuno ancora"}
        </p>
        <p>
          Risposte di Sestante dell'ultima notte:{" "}
          {n.giorno
            ? `${formatDate(n.giorno)}: ${num(n.ok)} ok, ${num(n.errori)} errori di Sestante` +
              (n.senza_barre
                ? `, ${num(n.senza_barre)} senza abbastanza barre (nessuna chiamata)`
                : "")
            : "nessuna ancora"}
        </p>
      </CardContent>
    </Card>
  );
}
