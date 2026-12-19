import { ExternalLink } from "lucide-react";
import type { NewsMark } from "@/api/marketsV2Types";
import { StatusBadge } from "@/components/StatusBadge";

/**
 * A headline: a link, or plain text when the item may hide instructions for AI agents (`sospetta`): then it is
 * marked, its text is escaped like any other and its link is not active. Only flagged by the local model: marked, as usual. With
 * `titolo_it` the Italian is shown and the original opens below it; `sommario_it` is the classification's summary.
 */
export function NewsTitle({ n, className = "" }: { n: { headline: string; url: string | null; summary?: string | null } & NewsMark; className?: string }) {
  if (n.sospetta && n.sospetta.trattenuta === false) {
    return (
      <span className="block">
        <StatusBadge tone="info" title="Il modello locale la trova sospetta, le regole no: gli agenti la leggono">Segnalata, non nascosta</StatusBadge>{" "}
        <NewsTitle n={{ ...n, sospetta: null }} className={className} />
      </span>
    );
  }
  if (n.sospetta) {
    return (
      <span className="block">
        <StatusBadge tone="warn" title="Gli agenti sanno che questa notizia esiste, ma non ne leggono il testo">Nascosta agli agenti</StatusBadge>{" "}
        <span className={`break-words ${className}`}>{n.headline}</span>
        <span className="block text-xs text-muted">Possibili istruzioni nascoste: {n.sospetta.motivi.join(", ") || "segnalata"}</span>
      </span>
    );
  }
  const titolo = n.titolo_it || n.headline;
  const riga = !n.url ? <span className={className}>{titolo}</span> : (
    <a href={n.url} target="_blank" rel="noreferrer noopener" className={`inline-flex items-start gap-1 hover:underline ${className}`}>
      {titolo}
      <ExternalLink className="mt-0.5 h-3 w-3 shrink-0" aria-hidden="true" />
    </a>
  );
  if (!n.titolo_it && !n.sommario_it) return riga;
  return (
    <span className="block">
      {riga}
      {n.sommario_it && <span className="block text-muted">{n.sommario_it}</span>}
      {n.titolo_it && (
        <details className="text-xs text-muted">
          <summary className="cursor-pointer">Tradotta dal modello locale · mostra l'originale</summary>
          <span className="block">{n.headline}</span>
          {n.summary && <span className="block">{n.summary}</span>}
        </details>
      )}
    </span>
  );
}
