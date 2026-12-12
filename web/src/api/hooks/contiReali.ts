import { useMutation, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";
import type { ConsensoReale } from "@/api/types";

/** The owner's yes (with its maximum amount and the TOTP; again to change the amount) or no / revoke for a RIC-n or
 * LAB-n strategy on the real accounts (admin only, the server checks everything). */
export function useContiReali(ref: string) {
  const qc = useQueryClient();
  const onSuccess = () => {
    void qc.invalidateQueries({ queryKey: ["ricerca"] });
    void qc.invalidateQueries({ queryKey: ["lab"] });
  };
  const r = encodeURIComponent(ref);
  const si = useMutation({
    mutationFn: (body: { totp: string; importo_eur: string }) => apiFetch<ConsensoReale>(`/api/conti-reali/${r}/si`, { method: "POST", body }),
    onSuccess,
  });
  const no = useMutation({ mutationFn: () => apiFetch<ConsensoReale>(`/api/conti-reali/${r}/no`, { method: "POST" }), onSuccess });
  return { si, no };
}
