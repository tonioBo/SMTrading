/**
 * «Strumenti esposti agli agenti» (the «Neurograph» page, admin only): the MCP tools that call Neurograph, derived on
 * the server from the «Fiume dei flussi» map, each with what it gives and how much the agents used it (calls and
 * errors in the last 24 hours and 7 days, the last call, who called it).
 */
import { useNeurographTools } from "@/api/hooks/neurographLab";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatDateTime } from "@/lib/format";

const n = (v: number) => v.toLocaleString("it-IT");

export function StrumentiNeurograph() {
  const q = useNeurographTools();
  const d = q.data;
  return (
    <Card data-testid="strumenti-neurograph">
      <CardHeader>
        <CardTitle>Strumenti esposti agli agenti</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <p className="max-w-3xl text-muted">
          Gli strumenti degli agenti che chiamano Neurograph, con quanto li hanno usati. Un errore è una chiamata che non è
          andata a buon fine (anche per un parametro sbagliato dell'agente).
          {d && d.agents.length > 0 && <> Li possono usare tutti gli agenti attivi: {d.agents.join(", ")}.</>}
        </p>
        {q.isError && <p className="text-loss" role="alert">Elenco non disponibile.</p>}
        {!d && !q.isError && <div className="h-24 animate-pulse rounded-lg bg-card" aria-busy="true" />}
        {d && (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="text-muted">
                  <th className="px-2 py-1 font-medium">Strumento</th>
                  <th className="px-2 py-1 text-right font-medium">24 ore</th>
                  <th className="px-2 py-1 text-right font-medium">7 giorni</th>
                  <th className="px-2 py-1 font-medium">Ultima chiamata</th>
                  <th className="px-2 py-1 font-medium">Usato da (7 giorni)</th>
                </tr>
              </thead>
              <tbody>
                {d.tools.map((t) => (
                  <tr key={t.name} className="border-t border-border align-top">
                    <td className="px-2 py-1.5">
                      <div className="font-mono text-fg">{t.name}</div>
                      <div className="text-muted">{t.label_it}</div>
                    </td>
                    <td className="num px-2 py-1.5 text-right">
                      {n(t.calls_24h)}
                      {t.errors_24h > 0 && <div className="text-loss">{n(t.errors_24h)} errori</div>}
                    </td>
                    <td className="num px-2 py-1.5 text-right">
                      {n(t.calls_7d)}
                      {t.errors_7d > 0 && <div className="text-loss">{n(t.errors_7d)} errori</div>}
                    </td>
                    <td className="px-2 py-1.5">{t.last_call ? formatDateTime(t.last_call) : "mai"}</td>
                    <td className="px-2 py-1.5">{t.used_by_7d.length > 0 ? t.used_by_7d.join(", ") : "nessuno"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
