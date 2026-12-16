/**
 * The «Podcast» card of «Elaborazioni GPU»: the daily audio podcast on Telegram (🇪🇺 Europa at 18:00, all the
 * European markets of the real eToro account, edition code «ita»; 🇺🇸 Wall Street at 22:30), its switches (the whole podcast and each edition, on by default; independent from the
 * local model: without it the episode is told with the templates), the voice service, the last episodes with a
 * player, and for admins the generation on demand («Genera ora (prova)» without Telegram, «Genera e invia»).
 * Viewers read only.
 */
import { useState } from "react";
import { toast } from "sonner";
import { ApiError } from "@/api/client";
import { useIsAdmin } from "@/api/hooks/auth";
import { type GpuStatus, type PodcastSwitch, useSaveGpuSwitches } from "@/api/hooks/gpu";
import {
  audioUrl,
  type Edizione,
  type PodcastEpisode,
  useGeneratePodcast,
  usePodcast,
  usePodcastEpisodes,
} from "@/api/hooks/podcast";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { StatusBadge, type StatusTone } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import { formatDateTime } from "@/lib/format";

const STATI: Record<PodcastEpisode["stato"], { label: string; tone: StatusTone }> = {
  inviato: { label: "inviato su Telegram", tone: "ok" },
  pronto: { label: "pronto (non inviato)", tone: "neutral" },
  errore: { label: "senza audio", tone: "warn" },
};

const PARTI: Record<string, string> = {
  apertura: "Apertura", conti: "I nostri conti", segnali: "Segnali e decisioni", notizie: "Notizie", chiusura: "Chiusura",
};

function durata(s: number | null): string {
  if (s == null) return "—";
  const m = Math.floor(s / 60);
  const r = Math.round(s % 60);
  return `${m}:${String(r).padStart(2, "0")}`;
}

function Episode({ e }: { e: PodcastEpisode }) {
  const [open, setOpen] = useState(false);
  const st = STATI[e.stato];
  return (
    <li className="space-y-1 border-b border-border py-2 last:border-0" data-testid={`podcast-ep-${e.id}`}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
        <span className="font-medium">{e.titolo}</span>
        <StatusBadge tone={st.tone}>{st.label}</StatusBadge>
        <span className="text-muted">
          {durata(e.durata_s)} · {e.origine === "programma" ? "programmato" : "a richiesta"}
          {e.created_at ? ` · ${formatDateTime(e.created_at).slice(0, 16)}` : ""}
          {e.narrazione.parti && e.narrazione.parti.length > 0 ? " · con il modello locale" : " · solo modelli di testo"}
        </span>
      </div>
      {e.errore && <p className="text-xs text-loss">{e.errore}</p>}
      {e.audio_bytes ? (
        <audio controls preload="none" src={audioUrl(e.id)} className="w-full max-w-xl" aria-label={`Ascolta ${e.titolo}`} />
      ) : null}
      <button type="button" className="text-xs text-primary underline" onClick={() => setOpen((v) => !v)}>
        {open ? "Nascondi il copione" : "Mostra il copione"}
      </button>
      {open && (
        <div className="space-y-2 text-sm">
          {e.copione.map((s, i) => (
            <p key={i}><span className="font-semibold">{PARTI[s.tipo] ?? s.tipo}.</span> {s.testo}</p>
          ))}
          {e.narrazione.mancanti && e.narrazione.mancanti.length > 0 && (
            <p className="text-xs text-muted">Dati non letti: {e.narrazione.mancanti.join(", ")}</p>
          )}
        </div>
      )}
    </li>
  );
}

export function PodcastCard({ s }: { s: GpuStatus }) {
  const admin = useIsAdmin();
  const state = usePodcast();
  const eps = usePodcastEpisodes();
  const save = useSaveGpuSwitches();
  const gen = useGeneratePodcast();
  const [asking, setAsking] = useState<{ name: PodcastSwitch; on: boolean; label: string } | null>(null);
  const [sending, setSending] = useState<Edizione | null>(null);
  // on by default, but the voice B (off by default: it takes the whole card for an episode)
  const sw = (n: PodcastSwitch) => (n === "podcast_voce_b" ? s.interruttori[n] === true : s.interruttori[n] !== false);
  const hasVoceB = s.interruttori.podcast_voce_b !== undefined;
  const editions = state.data?.edizioni ?? [];
  const running = state.data?.in_corso ?? eps.data?.in_corso ?? null;
  const voce = state.data?.voce;

  const generate = (edizione: Edizione, invia: boolean) =>
    gen.mutate({ edizione, invia }, {
      onSuccess: () => {
        setSending(null);
        toast.success(invia ? "Episodio in preparazione: arriverà su Telegram fra qualche minuto"
          : "Episodio di prova in preparazione: comparirà qui fra qualche minuto");
      },
      onError: (e) => toast.error(e instanceof ApiError ? e.message : "Generazione non avviata"),
    });

  const confirmSwitch = () => {
    if (!asking) return;
    save.mutate({ [asking.name]: asking.on }, {
      onSuccess: () => {
        toast.success(`${asking.label}: ${asking.on ? "acceso" : "spento"}`);
        setAsking(null);
      },
      onError: (e) => toast.error(e instanceof ApiError ? e.message : "Salvataggio non riuscito"),
    });
  };

  const SwitchLine = ({ name, label }: { name: PodcastSwitch; label: string }) => (
    <label className="flex items-center gap-2 text-sm">
      <Switch checked={sw(name)} disabled={!admin || (name !== "podcast" && !sw("podcast"))}
        onCheckedChange={(v) => setAsking({ name, on: v, label })} aria-label={label} />
      <span>{label}: {sw(name) ? "acceso" : "spento"}</span>
    </label>
  );

  return (
    <Card>
      <CardHeader><CardTitle>Podcast audio su Telegram</CardTitle></CardHeader>
      <CardContent className="space-y-4">
        <p className="max-w-3xl text-sm text-muted">
          Ogni giorno di borsa un episodio di qualche minuto, con sigla e voce italiana: i nostri conti reali, le
          operazioni, i segnali e le decisioni degli agenti, le notizie. I numeri li scrive SMTrading; il modello locale,
          se acceso, racconta le notizie in italiano (spento: il copione usa solo i modelli di testo). Solo lettura sui conti.
        </p>
        <div className="flex flex-wrap gap-x-6 gap-y-2">
          <SwitchLine name="podcast" label="Podcast" />
          {(editions.length ? editions : [{ codice: "ita", nome: "Europa", bandiera: "🇪🇺", ora: "18:00" },
            { codice: "usa", nome: "Wall Street", bandiera: "🇺🇸", ora: "22:30" }]).map((e) => (
            <SwitchLine key={e.codice} name={`podcast_${e.codice}` as PodcastSwitch}
              label={`${e.bandiera} ${e.nome} (${e.ora})`} />
          ))}
          {hasVoceB && (
            <SwitchLine name="podcast_voce_b"
              label="Voce B tramite SMMesh (VoxCPM2; se il bus non risponde la puntata resta senza audio e arriva un avviso)" />
          )}
        </div>
        <div className="space-y-1 text-sm">
          {editions.map((e) => (
            <div key={e.codice} className="flex flex-wrap justify-between gap-x-4">
              <span className="text-muted">{e.bandiera} {e.nome}</span>
              <span>ogni giorno di borsa alle {e.ora}; se il sistema è fermo, inviato al più tardi entro le {e.limite}</span>
            </div>
          ))}
          <div className="flex flex-wrap justify-between gap-x-4">
            <span className="text-muted">Voce</span>
            <span data-testid="podcast-voce">
              {voce == null ? "—" : voce.raggiungibile
                ? ((voce.motori?.length ?? 1) > 1
                  ? `${voce.voce ?? "?"} (${voce.motore ?? "?"}), italiana femminile; installate: ${voce.motori!.map((m) => `${m.voce} (${m.motore})`).join(", ")}`
                  : `${voce.voce ?? "?"} (${voce.motore ?? "?"}), italiana femminile: l'unica installata`)
                : "servizio voce non raggiungibile"}
            </span>
          </div>
        </div>
        {admin && (
          <div className="flex flex-wrap items-center gap-2">
            {(editions.length ? editions : []).map((e) => (
              <span key={e.codice} className="flex flex-wrap gap-2">
                <Button size="sm" variant="outline" disabled={running !== null || gen.isPending}
                  onClick={() => generate(e.codice, false)}>
                  {e.bandiera} Genera ora (prova)
                </Button>
                <Button size="sm" disabled={running !== null || gen.isPending} onClick={() => setSending(e.codice)}>
                  {e.bandiera} Genera e invia
                </Button>
              </span>
            ))}
            {running && <span className="text-sm text-muted" data-testid="podcast-in-corso">Episodio in preparazione…</span>}
          </div>
        )}
        <div>
          <h3 className="text-sm font-semibold">Ultimi episodi</h3>
          {eps.isLoading && <p className="text-sm text-muted">Caricamento…</p>}
          {eps.isError && <p role="alert" className="text-sm text-loss">Impossibile leggere gli episodi: riprova tra poco.</p>}
          {eps.data && eps.data.items.length === 0 && <p className="text-sm text-muted">Nessun episodio ancora.</p>}
          {eps.data && eps.data.items.length > 0 && <ul>{eps.data.items.map((e) => <Episode key={e.id} e={e} />)}</ul>}
        </div>
      </CardContent>
      {asking && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && setAsking(null)}
          title={`${asking.on ? "Accendere" : "Spegnere"}: ${asking.label}?`}
          description={asking.name === "podcast"
            ? "L'interruttore di tutto il podcast: spento, nessuna edizione parte."
            : "Solo questa edizione; l'altra resta com'è."}
          confirmLabel={asking.on ? "Accendi" : "Spegni"}
          destructive={!asking.on}
          pending={save.isPending}
          error={save.error ? (save.error instanceof ApiError ? save.error.message : "Salvataggio non riuscito") : null}
          onConfirm={confirmSwitch}
        />
      )}
      {sending && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && setSending(null)}
          title="Generare e inviare l'episodio su Telegram?"
          description="Un episodio in più, adesso, nel gruppo Telegram (quello programmato parte comunque all'ora solita)."
          confirmLabel="Genera e invia"
          pending={gen.isPending}
          error={null}
          onConfirm={() => generate(sending, true)}
        />
      )}
    </Card>
  );
}
