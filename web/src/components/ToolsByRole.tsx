import { Fragment, useState } from "react";
import { useToolsByRole } from "@/api/hooks/agents";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

/** Read-only: the SMTrading tools each agent role sees (one source of truth in the backend). */
export function ToolsByRole() {
  const { data, isLoading, isError } = useToolsByRole();
  const [open, setOpen] = useState<string | null>(null);
  return (
    <Card className="mt-6">
      <CardContent className="space-y-3 pt-6">
        <div>
          <h2 className="text-base font-semibold">Strumenti per ruolo</h2>
          <p className="text-sm text-muted">
            Ogni agente vede e usa solo gli strumenti del suo ruolo. Un agente con un nome diverso dai ruoli conosciuti vede tutti gli strumenti.
          </p>
        </div>
        {isError && <p className="text-loss">Impossibile caricare gli strumenti per ruolo</p>}
        {isLoading && <p className="text-sm text-muted">Caricamento…</p>}
        {data && (
          <Table aria-label="Strumenti per ruolo">
            <TableHeader>
              <TableRow>
                <TableHead>Ruolo</TableHead>
                <TableHead>Agenti</TableHead>
                <TableHead className="text-right">Strumenti</TableHead>
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.roles.map((r) => {
                const isOpen = open === r.role;
                return (
                  <Fragment key={r.role}>
                    <TableRow>
                      <TableCell className="font-medium">{r.label}</TableCell>
                      <TableCell className="text-xs">{r.agents.length ? r.agents.join(", ") : "—"}</TableCell>
                      <TableCell className="num text-right">{`${r.tools.length} di ${data.total_tools}`}</TableCell>
                      <TableCell className="text-right">
                        <Button variant="ghost" size="sm" aria-expanded={isOpen} aria-label={`Strumenti di ${r.label}`} onClick={() => setOpen(isOpen ? null : r.role)}>
                          {isOpen ? "Chiudi" : "Vedi"}
                        </Button>
                      </TableCell>
                    </TableRow>
                    {isOpen && (
                      <TableRow>
                        <TableCell colSpan={4}>
                          <p className="font-mono text-xs leading-relaxed">{r.tools.join(" · ")}</p>
                          {r.hidden.length > 0 && <p className="mt-2 text-xs text-muted">{`Non visibili: ${r.hidden.join(" · ")}`}</p>}
                        </TableCell>
                      </TableRow>
                    )}
                  </Fragment>
                );
              })}
              {data.full_catalog_agents.length > 0 && (
                <TableRow>
                  <TableCell className="font-medium">Senza ruolo (tutti gli strumenti)</TableCell>
                  <TableCell className="text-xs">{data.full_catalog_agents.join(", ")}</TableCell>
                  <TableCell className="num text-right">{`${data.total_tools} di ${data.total_tools}`}</TableCell>
                  <TableCell />
                </TableRow>
              )}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}
