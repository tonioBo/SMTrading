import { errorDetail, errorMessage } from "@/lib/errors";

/**
 * An error in Italian (`errorMessage`) and, when the server's text was translated, the
 * original under a closed «dettagli» (revisione 15/12, 1·I6): the words for Matteo, the
 * exact text for whoever has to look into it.
 */
export function ErrorText({ error, fallback, detail }: { error?: unknown; fallback?: string; detail?: string | null }) {
  const original = detail !== undefined ? detail : errorDetail(error);
  return (
    <>
      {error !== undefined ? errorMessage(error, fallback) : fallback}
      {original && <ErrorDetails text={original} />}
    </>
  );
}

/** The original text under a closed «dettagli». */
export function ErrorDetails({ text }: { text: string }) {
  return (
    <details className="mt-0.5 text-xs text-muted">
      <summary className="cursor-pointer select-none">dettagli</summary>
      <span className="break-words font-mono">{text}</span>
    </details>
  );
}
