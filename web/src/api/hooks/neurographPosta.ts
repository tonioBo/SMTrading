import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";

/** «Posta di Sestante» (`/api/neurograph-posta`, every user, read only): the mailbox between the two Claude sessions
 * and Sestante's guide, read by the server from Sestante (a copy kept a few minutes). Sestante down: `raggiungibile`
 * false with the notice and the last copy, if any. Nothing is ever sent from the portal. */

export interface PostaMessaggio {
  numero: number | null;
  oggetto: string;
  mittente: string | null;
  /** ISO time as Sestante writes it (often without an offset); null when missing or malformed */
  quando: string | null;
  /** null when the state line is missing */
  aperta: boolean | null;
  corpo: string;
}

interface Stato {
  raggiungibile: boolean;
  /** when the copy shown was read from Sestante */
  aggiornata: string | null;
  avviso: string | null;
}

export interface Posta extends Stato {
  introduzione: string;
  aperti: number;
  messaggi: PostaMessaggio[];
}

export interface Guida extends Stato {
  testo: string | null;
}

const EVERY = 5 * 60_000;

export function usePostaSestante() {
  return useQuery({
    queryKey: ["neurograph-posta"],
    queryFn: () => apiFetch<Posta>("/api/neurograph-posta"),
    staleTime: EVERY,
    refetchInterval: EVERY,
  });
}

export function useGuidaSestante(enabled = true) {
  return useQuery({
    queryKey: ["neurograph-posta", "guida"],
    queryFn: () => apiFetch<Guida>("/api/neurograph-posta/guida"),
    staleTime: EVERY,
    refetchInterval: EVERY,
    enabled,
  });
}
