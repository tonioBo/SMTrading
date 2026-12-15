import { ErrorDetails } from "@/components/ErrorText";
import { serverText } from "@/lib/errors";
import { cn } from "@/lib/utils";

/** Why an order was refused, as text (a tooltip is not seen on the phone): the broker's or
 * the server's words in Italian, the original under «dettagli» (revisione 15/12, 1·I5 I6). */
export function RejectReason({ code, message, className }: { code?: string | null; message: string; className?: string }) {
  const { text, detail } = serverText(code, message);
  return (
    <div className={cn("text-xs", className)}>
      {text}
      {detail && <ErrorDetails text={detail} />}
    </div>
  );
}
