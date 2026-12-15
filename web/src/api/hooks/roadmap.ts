import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";

/** «Roadmap»: the curated file of SMTrading's road plus the live numbers
 * (`GET /api/roadmap`, every portal user). The text changes only with a release; the
 * numbers are read again every 5 minutes. */
export const ROADMAP_MS = 5 * 60_000;

export type RoadmapStatus = "fatto" | "in_corso" | "prossimo" | "futuro";
export type RoadmapOwner = "smtrading" | "neurograph" | "entrambi" | "matteo";
export type RoadmapKind = "lavoro" | "esercitazione" | "esperimento" | "strumento" | "criterio" | "prova";

export interface RoadmapItem {
  title: string;
  status: RoadmapStatus;
  detail: string;
  /** repository paths of the specs, plans and documents behind the item */
  refs: string[];
  owner?: RoadmapOwner;
  /** YYYY-MM-DD */
  date?: string;
  kind?: RoadmapKind;
}

export interface RoadmapStage {
  id: string;
  title: string;
  status: RoadmapStatus;
  owner: RoadmapOwner;
  /** null: the start is not known */
  start: string | null;
  end?: string | null;
  what: string;
  why: string;
  items: RoadmapItem[];
}

export interface RoadmapLive {
  /** the real accounts, latest valuation each (null: no snapshot yet); 15/12: no campaign day nor campaign goal */
  equity: { current_eur: string; as_of: string; portfolios: number } | null;
  drills: { done: number; planned: number; next: { title: string; date: string } | null };
  go_no_go: { date: string; days_left: number };
  neurograph: { tools: string[]; count: number };
  /** short notes on the numbers that are missing */
  notes: string[];
}

export interface Roadmap {
  updated: string;
  summary: string;
  go_no_go: string;
  stages: RoadmapStage[];
  glossary: { term: string; meaning: string }[];
  live: RoadmapLive;
}

export function useRoadmap() {
  return useQuery({
    queryKey: ["roadmap"],
    queryFn: () => apiFetch<Roadmap>("/api/roadmap"),
    staleTime: ROADMAP_MS,
    refetchInterval: ROADMAP_MS,
    refetchIntervalInBackground: false,
  });
}
