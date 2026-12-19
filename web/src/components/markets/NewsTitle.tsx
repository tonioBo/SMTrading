import { ExternalLink } from "lucide-react";
import type { NewsMark } from "@/api/marketsV2Types";
import { StatusBadge } from "@/components/StatusBadge";

/**
 * A headline: a link, or plain text when the item may hide instructions for AI agents (`sospetta`): then it is
 * marked, its text is escaped like any other and its link is not active. Only flagged by the local model: marked, as usual.
 */
export function NewsTitle({ n, className = "" }: { n: { headline: string; url: string | null } & NewsMark; className?: string }) {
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
  if (!n.url) return <span className={className}>{n.headline}</span>;
  return (
    <a href={n.url} target="_blank" rel="noreferrer noopener" className={`inline-flex items-start gap-1 hover:underline ${className}`}>
      {n.headline}
      <ExternalLink className="mt-0.5 h-3 w-3 shrink-0" aria-hidden="true" />
    </a>
  );
}
