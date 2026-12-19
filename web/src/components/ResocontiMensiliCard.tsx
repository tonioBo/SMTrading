/**
 * «Resoconti mensili» on «Portafogli»: the PDF of each month (real accounts, charts, what went wrong) to
 * download, newest first; an admin prepares one at once, also of the month still running (marked «parziale»). The
 * automatic one of the 1st of the month has its switch on «Elaborazioni GPU». Hidden with an older backend.
 */
import { FileDown } from "lucide-react";
import { toast } from "sonner";
import { ApiError } from "@/api/client";
import { type ResocontoMensile, resocontoPdfUrl, usePreparaResoconto, useResocontiMensili } from "@/api/hooks/resoconti";
import { AdminOnly } from "@/components/AdminOnly";
import { Pnl } from "@/components/Pnl";
import { StatusBadge } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatDateTime } from "@/lib/format";

const when = (iso: string) => formatDateTime(iso).slice(0, 16);

function Riga({ r }: { r: ResocontoMensile }) {
  const nome = r.nome.charAt(0).toUpperCase() + r.nome.slice(1);
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-border py-2 text-sm last:border-0"
      data-testid={`resoconto-${r.id}`}>
      <span className="font-medium">{nome}</span>
      {r.parziale && <StatusBadge tone="warn">parziale</StatusBadge>}
      <span>Conti reali: <Pnl value={r.sintesi.risultato_eur} pct={r.sintesi.risultato_pct} /></span>
      <span className="text-muted">
        preparato il {when(r.creato_at)} · {r.commento.fonte === "modello" ? "frasi scelte dal modello" : "commento a frasi fisse"}
        {r.sintesi.manca?.length ? ` · mancano: ${r.sintesi.manca.join("; ")}` : ""}
      </span>
      <Button asChild size="sm" variant="outline" className="ml-auto">
        <a href={resocontoPdfUrl(r.id)} download aria-label={`Scarica il resoconto di ${r.nome}${r.parziale ? " (parziale)" : ""}`}>
          <FileDown />
          Scarica PDF
        </a>
      </Button>
    </li>
  );
}

export function ResocontiMensiliCard() {
  const { data, isLoading, isError } = useResocontiMensili();
  const prepara = usePreparaResoconto();
  if (isError || (!isLoading && !data?.items)) return null;
  const busy = prepara.isPending || Boolean(data?.in_corso);
  const avvia = (mese: "scorso" | "corrente") =>
    prepara.mutate(mese, {
      onSuccess: () => toast.success("Resoconto in preparazione: comparirà qui fra poco"),
      onError: (e) => toast.error(e instanceof ApiError ? e.message : "Preparazione non avviata"),
    });

  return (
    <Card className="mt-6">
      <CardHeader><CardTitle>Resoconti mensili</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        <p className="max-w-3xl text-sm text-muted">
          Il mese in un PDF: risultato dei conti reali senza versamenti e prelievi, confronto con gli indici, operazioni
          e cosa è andato male. I portafogli simulati sono in una pagina a parte.{" "}
          {data && (data.interruttore
            ? "Si prepara da solo il primo giorno del mese alle 7:30, con un avviso su Telegram."
            : "La preparazione automatica è spenta: si accende dalla pagina Elaborazioni GPU.")}
        </p>
        <AdminOnly>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" disabled={busy} onClick={() => avvia("scorso")}>
              Prepara il mese scorso
            </Button>
            <Button size="sm" variant="outline" disabled={busy} onClick={() => avvia("corrente")}>
              Prepara il mese in corso (parziale)
            </Button>
          </div>
        </AdminOnly>
        {data?.in_corso && <p role="status" className="text-sm">Resoconto in preparazione…</p>}
        {!data?.in_corso && data?.stato.esito === "attesa" && (
          <p role="status" className="text-sm">
            Il resoconto automatico è in attesa di: {data.stato.manca?.join("; ")}. Riprova da solo fino al 3 del mese.
          </p>
        )}
        {!data?.in_corso && data?.stato.esito === "errore" && (
          <p role="alert" className="text-sm text-loss">
            L'ultima preparazione non è riuscita{data.stato.at ? ` (${when(data.stato.at)})` : ""}: riprova fra poco.
          </p>
        )}
        {data && (data.items.length === 0
          ? <p className="text-sm text-muted">Nessun resoconto ancora pronto.</p>
          : <ul>{data.items.map((r) => <Riga key={r.id} r={r} />)}</ul>)}
      </CardContent>
    </Card>
  );
}
