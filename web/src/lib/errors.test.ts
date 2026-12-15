import { describe, expect, it } from "vitest";
import { ApiError } from "@/api/client";
import { errorDetail, errorMessage, serverText, telegramError } from "@/lib/errors";

const api = (code: string, message: string, status = 400) => new ApiError(status, code, message);

describe("errors · revisione 15/12 (1·I6, 2·I5): the server's English in Italian", () => {
  it("translates the known English messages, keeping the original as the detail", () => {
    const e = api("NOT_FOUND", "portfolio not found", 404);
    expect(errorMessage(e)).toBe("Portafoglio non trovato");
    expect(errorDetail(e)).toBe("portfolio not found");
    expect(errorMessage(api("INVALID_AMOUNT", "Notional must not be negative"))).toBe("Il controvalore non può essere negativo");
    expect(errorMessage(api("NOT_FOUND", "broker link 7f3a not found", 404))).toBe("Collegamento al broker non trovato");
    expect(errorMessage(api("PROVIDER_UNAVAILABLE", "quote unavailable", 503))).toBe("Prezzo non disponibile in questo momento");
    expect(errorMessage(api("REDUCE_ONLY", "portfolio is reduce-only"))).toBe("Il portafoglio accetta solo ordini che riducono le posizioni");
  });

  it("puts Sestante's messages in Italian and never shows «Neurograph» or its variable", () => {
    const off = api("PROVIDER_UNAVAILABLE", "Sestante is not configured or its tools are switched off (Sestante page, SMT_NEUROGRAPH_URL)", 503);
    expect(errorMessage(off)).toBe("Sestante non è configurato o è spento: vedi «Indirizzo di Sestante» in questa pagina");
    expect(errorDetail(off)).not.toMatch(/NEUROGRAPH|Neurograph/);
    const timeout = api("PROVIDER_UNAVAILABLE", "Sestante did not answer: ReadTimeout", 503);
    expect(errorMessage(timeout)).toBe("Sestante non risponde (il suo PC è acceso? la VPN è attiva?)");
    expect(serverText("PROVIDER_UNAVAILABLE", "Sestante did not answer: ConnectTimeout").text).toBe(
      "Sestante non risponde (il suo PC è acceso? la VPN è attiva?)",
    );
    expect(errorMessage(api("INVALID_ORDER", "errore di Neurograph"))).toBe("errore di Sestante");
  });

  it("an unknown English message gets the Italian of its code, the original as the detail", () => {
    const e = api("FORBIDDEN", "agent has no read permission on any portfolio", 403);
    expect(errorMessage(e)).toBe("Operazione non permessa");
    expect(errorDetail(e)).toBe("agent has no read permission on any portfolio");
    expect(errorMessage(api("RATE_LIMITED", "too many requests", 429))).toBe("Troppe richieste: riprova tra poco");
  });

  it("leaves an Italian message as it is, with no detail", () => {
    const e = api("INVALID_ORDER", "posizioni aperte su mercati chiusi");
    expect(errorMessage(e)).toBe("posizioni aperte su mercati chiusi");
    expect(errorDetail(e)).toBeNull();
    expect(errorMessage(api("INVALID_ORDER", "Deve restare una regola globale attiva per entrambi i lati"))).toBe(
      "Deve restare una regola globale attiva per entrambi i lati",
    );
    expect(errorMessage(new Error("boom"))).toBe("boom");
    expect(errorMessage(null, "Non riuscito")).toBe("Non riuscito");
  });

  it("names the frequent broker refusals in Italian", () => {
    expect(serverText(null, "insufficient buying power").text).toBe("Potere d'acquisto insufficiente presso il broker");
    expect(serverText(null, "asset AAPL is not tradable").text).toBe("Titolo non negoziabile presso il broker");
    expect(serverText(null, "market is closed").text).toBe("Mercato chiuso");
    expect(serverText(null, "insufficient buying power").detail).toBe("insufficient buying power");
  });
});

describe("telegramError (revisione 15/12 1·M9)", () => {
  it("puts Telegram's English description in Italian, the original in the details", () => {
    expect(telegramError("Errore Telegram (codice 400): Bad Request: message is too long")).toEqual({
      text: "Messaggio troppo lungo per Telegram",
      detail: "Errore Telegram (codice 400): Bad Request: message is too long",
    });
    expect(telegramError("Errore Telegram (codice 400): Bad Request: can't parse entities: x")).toEqual({
      text: "Formattazione del messaggio non accettata da Telegram",
      detail: "Errore Telegram (codice 400): Bad Request: can't parse entities: x",
    });
    expect(telegramError("Errore Telegram (codice 502): Bad Gateway").text).toBe("Errore Telegram (codice 502)");
    expect(telegramError("Token del bot non valido")).toEqual({ text: "Token del bot non valido", detail: null });
  });
});

