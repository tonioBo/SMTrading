/**
 * «Storico dei prezzi e dei dati per il Sestante» (the «Sestante» page, admin only): the switch and the kinds of the nightly
 * «storico» send (the price history and, since 04/12, the kept news and data of SMTrading's database, one day per file, each
 * kind off until chosen), with how many days each kind has sent.
 */
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { ApiError } from "@/api/client";
import { useSaveStoricoNeurograph, useStoricoNeurograph } from "@/api/hooks/storico";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import { formatDateTime } from "@/lib/format";

const TIPO_LABEL: Record<string, string> = {
  "1d": "candele giornaliere",
  "1m": "candele al minuto",
  prezzi: "tutti i prezzi ricevuti (file grandi)",
  notizie: "notizie (titolo, sito, ora, link, simboli)",
  macro: "dati macro e tassi",
  sentimento: "sentiment (Fear & Greed, VIX, CFTC, tono)",
  previsioni: "mercati di previsione",
  eventi: "calendario e trimestrali",
};

const day = (iso: string) => iso.split("-").reverse().join("/");

export function StoricoNeurograph() {
  const q = useStoricoNeurograph();
  const save = useSaveStoricoNeurograph();
  const [tipi, setTipi] = useState<string[]>([]);

  useEffect(() => {
    if (q.data) setTipi(q.data.tipi);
  }, [q.data]);

  const s = q.data;
  if (!s) return null;
  const dirty = tipi.join() !== s.tipi.join();
  const put = (body: Parameters<typeof save.mutate>[0], ok: string) =>
    save.mutate(body, {
      onSuccess: () => toast.success(ok),
      onError: (e) => toast.error(e instanceof ApiError ? e.message : "Salvataggio non riuscito"),
    });
  const last = s.stato.ultimo_invio;

  return (
    <Card data-testid="storico-neurograph">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center justify-between gap-2">
          Storico dei prezzi e dei dati per il Sestante
          <label className="flex items-center gap-2 text-sm font-normal">
            <Switch
              checked={s.on}
              disabled={save.isPending}
              onCheckedChange={(on) => put({ on }, on ? "Invio dello storico acceso" : "Invio dello storico spento")}
              aria-label="Storico dei prezzi e dei dati per il Sestante"
            />
            {s.on ? "acceso" : "spento"}
          </label>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        <p className="max-w-3xl text-muted">
          Ogni notte, tra l&apos;1 e le 7, SMTrading manda al Sestante lo storico che conserva nel suo database: un giorno per file, prima i più
          recenti, poi il passato recuperato. Un giorno completato più tardi dal recupero viene rimandato. È SMTrading a chiamare il Sestante: il Sestante
          non legge il database. La raccolta qui sopra resta la copia delle risposte del giorno; lo storico è la versione ordinata, giorno per giorno.
          Notizie, dati macro, sentiment, mercati di previsione e calendari partono spenti: si accendono uno per uno qui sotto.
        </p>
        {!s.chiave && <p className="text-warn" role="status">Manca la chiave di invio al Sestante: lo storico resta fermo anche se acceso.</p>}
        <fieldset className="space-y-2">
          <legend className="text-xs font-medium uppercase tracking-wide text-muted">Cosa mandare</legend>
          <div className="grid grid-cols-1 gap-1 sm:grid-cols-3">
            {s.tipi_ammessi.map((t) => (
              <label key={t} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  className="h-4 w-4 accent-[rgb(var(--accent))]"
                  checked={tipi.includes(t)}
                  onChange={(e) => setTipi(e.target.checked ? s.tipi_ammessi.filter((x) => x === t || tipi.includes(x)) : tipi.filter((x) => x !== t))}
                />
                {TIPO_LABEL[t] ?? t}
              </label>
            ))}
          </div>
        </fieldset>
        <Button type="button" size="sm" disabled={!dirty || save.isPending} onClick={() => put({ tipi }, "Storico salvato")}>
          Salva
        </Button>
        <div className="space-y-1 border-t border-border pt-3 text-xs text-muted" data-testid="storico-neurograph-stato">
          {s.tipi_ammessi.map((t) => {
            const k = s.stato.tipi[t];
            if (!k) return null;
            return (
              <p key={t}>
                {TIPO_LABEL[t] ?? t}: <span className="num text-fg">{k.confermati.toLocaleString("it-IT")}</span> giorni ricevuti
                {k.ultimo_giorno && <> (l&apos;ultimo del {day(k.ultimo_giorno)})</>}
                {k.da_rimandare > 0 && <>, {k.da_rimandare.toLocaleString("it-IT")} da rimandare</>}
                {k.rifiutati > 0 && <>, {k.rifiutati.toLocaleString("it-IT")} rifiutati</>}
              </p>
            );
          })}
          <p>
            Ultimo invio:{" "}
            {last
              ? `${TIPO_LABEL[last.tipo] ?? last.tipo} del ${day(last.giorno)} · ${last.esito === "confirmed" ? "ricevuto" : `non riuscito (${last.http ?? "nessuna risposta"}: ${last.messaggio})`} · ${last.righe.toLocaleString("it-IT")} righe · ${formatDateTime(last.at)}`
              : "nessuno"}
          </p>
        </div>
      </CardContent>
    </Card>
  );
}
