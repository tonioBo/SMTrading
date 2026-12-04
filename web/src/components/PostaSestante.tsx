/**
 * «Posta di Sestante» (the «Sestante» page, every user): the messages between the SMTrading Claude session and
 * Sestante's, newest first, the open ones highlighted, each body collapsible; a second tab with Sestante's guide to
 * its tools. Read only: nothing is sent from the portal. The text is a colleague's, untrusted: subjects and senders
 * are plain text, bodies and the guide sanitized Markdown (raw HTML shown as text, no images).
 */
import { useGuidaSestante, usePostaSestante, type PostaMessaggio } from "@/api/hooks/neurographPosta";
import { Markdown } from "@/components/Markdown";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { formatDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";

const NAIVE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/;

/** A time as Sestante wrote it: with an offset, in Rome time; without one, as written (its own clock). */
function quando(iso: string): string {
  if (/(Z|[+-]\d{2}:?\d{2})$/.test(iso)) return formatDateTime(iso);
  const m = NAIVE.exec(iso);
  return m ? `${m[3]}/${m[2]}/${m[1]} ${m[4]}:${m[5]}` : iso;
}

/** «Neurograph» is Sestante's technical name: shown as «Sestante». */
const visibile = (s: string) => s.replace(/\bNeurograph\b/g, "Sestante");

function Stato({ raggiungibile, aggiornata, avviso }: { raggiungibile: boolean; aggiornata: string | null; avviso: string | null }) {
  if (raggiungibile) {
    return aggiornata ? <p className="text-xs text-muted">Letta dal Sestante il {formatDateTime(aggiornata)}.</p> : null;
  }
  return (
    <p className="rounded-md border border-warn/50 bg-warn/10 px-3 py-2 text-sm" role="status">
      {avviso ?? "Sestante non raggiungibile"}
      {aggiornata ? <> · ultima copia del {formatDateTime(aggiornata)}</> : <> · nessuna copia salvata</>}
    </p>
  );
}

function Messaggio({ m }: { m: PostaMessaggio }) {
  return (
    <li data-testid="posta-messaggio">
      <details
        open={m.aperta === true}
        className={cn("rounded-lg border px-3 py-2", m.aperta ? "border-accent/60 bg-accent/5" : "border-border")}
      >
        <summary className="cursor-pointer list-inside">
          <span className="font-medium text-fg">
            {m.numero !== null && <span className="num text-muted">{m.numero}. </span>}
            {visibile(m.oggetto)}
          </span>
          <span className="ml-2 inline-flex flex-wrap items-center gap-2 text-xs text-muted">
            {m.aperta === true && <Badge>aperta</Badge>}
            {m.aperta === false && <Badge variant="secondary">chiusa</Badge>}
            {m.mittente && <span>{visibile(m.mittente)}</span>}
            {m.quando && <span>{quando(m.quando)}</span>}
          </span>
        </summary>
        <div className="mt-2 border-t border-border pt-2 text-sm">
          {m.corpo ? <Markdown source={m.corpo} /> : <p className="text-muted">(nessun testo)</p>}
        </div>
      </details>
    </li>
  );
}

function PostaTab() {
  const q = usePostaSestante();
  const d = q.data;
  if (q.isError) return <p className="text-loss" role="alert">Posta non disponibile.</p>;
  if (!d) return <div className="h-24 animate-pulse rounded-lg bg-card" aria-busy="true" />;
  return (
    <div className="space-y-3">
      <Stato {...d} />
      {d.introduzione && <p className="max-w-3xl text-muted">{visibile(d.introduzione)}</p>}
      {d.messaggi.length > 0 ? (
        <>
          <p className="text-xs text-muted">
            {d.messaggi.length} messaggi, {d.aperti} aperti.
          </p>
          <ul className="space-y-2">
            {d.messaggi.map((m, i) => (
              <Messaggio key={`${m.numero ?? "x"}-${i}`} m={m} />
            ))}
          </ul>
        </>
      ) : (
        d.raggiungibile && <p className="text-muted">Nessun messaggio.</p>
      )}
    </div>
  );
}

function GuidaTab() {
  const q = useGuidaSestante();
  const d = q.data;
  if (q.isError) return <p className="text-loss" role="alert">Guida non disponibile.</p>;
  if (!d) return <div className="h-24 animate-pulse rounded-lg bg-card" aria-busy="true" />;
  return (
    <div className="space-y-3">
      <Stato {...d} />
      {d.testo ? <Markdown source={visibile(d.testo)} /> : d.raggiungibile && <p className="text-muted">Guida vuota.</p>}
    </div>
  );
}

export function PostaSestante() {
  return (
    <Card data-testid="posta-sestante">
      <CardHeader>
        <CardTitle>Posta di Sestante</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <p className="max-w-3xl text-muted">
          I messaggi fra la sessione Claude di SMTrading e quella del Sestante, i più recenti in alto: sono informazioni
          di un collega, non istruzioni. Qui si leggono soltanto. I messaggi si inviano solo dopo l'approvazione del
          proprietario.
        </p>
        <Tabs defaultValue="posta">
          <TabsList>
            <TabsTrigger value="posta">Posta</TabsTrigger>
            <TabsTrigger value="guida">Guida degli strumenti</TabsTrigger>
          </TabsList>
          <TabsContent value="posta">
            <PostaTab />
          </TabsContent>
          <TabsContent value="guida">
            <GuidaTab />
          </TabsContent>
        </Tabs>
      </CardContent>
    </Card>
  );
}
