import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";

/** The daily audio podcast (`/api/podcast`), shown on «Elaborazioni GPU»: two editions (🇮🇹 18:00, 🇺🇸 22:30),
 * the last episodes with their audio, and the generation on demand (admin). */

export type Edizione = "ita" | "usa";

export interface PodcastEdizione {
  codice: Edizione;
  nome: string;
  bandiera: string;
  ora: string;
  limite: string;
}

export interface PodcastState {
  edizioni: PodcastEdizione[];
  /** `motori`: the engines installed in the voice service (one today: nothing to choose) */
  voce: { raggiungibile: boolean; motore: string | null; voce: string | null; motori?: { motore: string; voce: string }[] };
  in_corso: Edizione | null;
}

export interface PodcastEpisode {
  id: number;
  edizione: Edizione;
  giorno: string;
  stato: "pronto" | "inviato" | "errore";
  titolo: string;
  sommario: string;
  copione: { tipo: string; testo: string }[];
  narrazione: { parti?: string[]; mancanti?: string[] };
  durata_s: number | null;
  segmenti_s: Record<string, number> | null;
  audio_bytes: number | null;
  errore: string | null;
  origine: "programma" | "richiesta";
  created_at: string | null;
}

const key = ["podcast"] as const;

export function usePodcast() {
  return useQuery({
    queryKey: key,
    queryFn: () => apiFetch<PodcastState>("/api/podcast"),
    refetchInterval: 30_000,
  });
}

export function usePodcastEpisodes() {
  return useQuery({
    queryKey: [...key, "episodi"],
    queryFn: () => apiFetch<{ items: PodcastEpisode[]; in_corso: Edizione | null }>("/api/podcast/episodi?limit=10"),
    refetchInterval: (q) => (q.state.data?.in_corso ? 10_000 : 60_000),
  });
}

export function useGeneratePodcast() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ edizione, invia }: { edizione: Edizione; invia: boolean }) =>
      apiFetch<{ avviato: Edizione }>(`/api/podcast/${edizione}/genera`, { method: "POST", body: { invia } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: key }),
  });
}

export const audioUrl = (id: number) => `/api/podcast/episodi/${id}/audio`;
