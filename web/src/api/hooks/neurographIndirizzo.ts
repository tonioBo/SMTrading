import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api/client";

/** «Indirizzo di Sestante» (`/api/neurograph-indirizzo`, admin only): every connection detail of Sestante, from which
 * every Sestante URL is derived. The export key is never here (server configuration). */

export interface IndirizzoValori {
  schema: "http" | "https";
  host: string;
  porta: number;
  percorso_serie: string;
  percorso_dati: string;
  percorso_posta: string;
  percorso_guida: string;
  timeout_strumenti_s: number;
  timeout_posta_s: number;
  strumenti_on: boolean;
  invio_on: boolean;
  posta_on: boolean;
}

export type Uso = "serie" | "dati" | "posta" | "guida";

export interface IndirizzoSetting {
  /** «portale»: the value saved here; «server»: the server's configuration (nothing saved yet) */
  origine: "portale" | "server";
  valori: IndirizzoValori;
  predefiniti: IndirizzoValori;
  url: Record<Uso, string>;
  /** the URLs in use (null: switched off or not configured) */
  attivi: Record<Uso, string | null>;
  chiave_impostata: boolean;
  nota_chiave: string;
}

export interface ProvaRisultato {
  uso: Uso;
  nome: string;
  url: string;
  ok: boolean;
  esito: string;
}

const key = ["neurograph-indirizzo"];

export function useIndirizzoSestante() {
  return useQuery({
    queryKey: key,
    queryFn: () => apiFetch<IndirizzoSetting>("/api/neurograph-indirizzo"),
    retry: false,
  });
}

export function useSaveIndirizzoSestante() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: IndirizzoValori) =>
      apiFetch<IndirizzoSetting>("/api/neurograph-indirizzo", { method: "PUT", body }),
    onSuccess: (data) => {
      qc.setQueryData(key, data);
      void qc.invalidateQueries({ queryKey: ["neurograph-posta"] });
    },
  });
}

export function useProvaIndirizzoSestante() {
  return useMutation({
    mutationFn: (body: IndirizzoValori) =>
      apiFetch<{ risultati: ProvaRisultato[] }>("/api/neurograph-indirizzo/prova", { method: "POST", body }),
  });
}

const PATH_OF: Record<Uso, keyof IndirizzoValori> = {
  serie: "percorso_serie",
  dati: "percorso_dati",
  posta: "percorso_posta",
  guida: "percorso_guida",
};

/** The full URLs of the form's values, as the server derives them (IPv6 hosts in brackets). */
export function previewUrls(v: IndirizzoValori): Record<Uso, string> {
  const host = v.host.includes(":") && !v.host.startsWith("[") ? `[${v.host}]` : v.host;
  const base = `${v.schema}://${host}:${v.porta}`;
  return Object.fromEntries(
    (Object.keys(PATH_OF) as Uso[]).map((u) => [u, base + String(v[PATH_OF[u]])]),
  ) as Record<Uso, string>;
}

const LABEL = /^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/;
const PATH = /^\/[A-Za-z0-9._~\-/]*$/;

/** The form's mistakes, field by field (the server checks again): host an IP or a name with no credentials, port
 * 1–65535, paths from «/» with no «//», «..», «?», «#» or «@», timeouts in range. */
export function validaIndirizzo(v: IndirizzoValori): Partial<Record<keyof IndirizzoValori, string>> {
  const err: Partial<Record<keyof IndirizzoValori, string>> = {};
  const h = v.host.trim().replace(/^\[(.*)\]$/, "$1");
  const ipv6 = h.includes(":") && /^[0-9A-Fa-f:.]+$/.test(h);
  const name = h.length <= 253 && h.split(".").every((p) => LABEL.test(p)) && !/^[\d.]+$/.test(h);
  const ipv4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(h);
  if (!h) err.host = "Indicare un indirizzo IP o un nome";
  else if (ipv4 ? ipv4.slice(1).some((n) => Number(n) > 255) : !(ipv6 || name))
    err.host = "Solo un indirizzo IP o un nome (lettere, cifre, trattini, punti), senza credenziali";
  if (!Number.isInteger(v.porta) || v.porta < 1 || v.porta > 65535) err.porta = "Da 1 a 65535";
  for (const k of Object.values(PATH_OF)) {
    const p = String(v[k]);
    if (!p.startsWith("/")) err[k] = "Deve iniziare con «/»";
    else if (p.startsWith("//") || p.split("/").includes("..") || !PATH.test(p))
      err[k] = "Solo lettere, cifre e . _ ~ - /";
  }
  if (!Number.isInteger(v.timeout_strumenti_s) || v.timeout_strumenti_s < 1 || v.timeout_strumenti_s > 120)
    err.timeout_strumenti_s = "Da 1 a 120 secondi";
  if (!Number.isInteger(v.timeout_posta_s) || v.timeout_posta_s < 1 || v.timeout_posta_s > 60)
    err.timeout_posta_s = "Da 1 a 60 secondi";
  return err;
}
