import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { FlowExchange } from "@/api/types";
import { ExchangeTrail } from "./ExchangeTrail";
import { trailLines } from "./replay";

const NAMES: Record<string, string> = { "agent:ceo": "CEO SMTrading", "agent:pm": "Portfolio Manager", "agent:rm": "Risk Manager" };
const label = (k: string) => NAMES[k] ?? k;

function ex(over: Partial<FlowExchange> = {}): FlowExchange {
  return {
    id: "pc:a1",
    ts: "2026-11-30T16:33:58Z", // 17:33:58 in Rome
    kind: "exchange",
    who: "agent:ceo",
    path: ["agent:ceo", "agent:pm"],
    hops: ["compito SAN-599: STRATEGIA APPROVATA STR-203 · MOD"],
    outcome: "ok",
    latency_ms: null,
    symbol: null,
    act: "task",
    act_it: "compito",
    issue: "SAN-599",
    subject: "STRATEGIA APPROVATA STR-203 · MOD",
    ...over,
  };
}

const LIST = [
  ex(),
  ex({ id: "pc:a2", ts: "2026-11-30T16:40:00Z", who: "agent:pm", path: ["agent:pm", "agent:ceo"], act: "reply", act_it: "risposta" }),
  ex({ id: "pc:a6", ts: "2026-11-30T17:00:00Z", who: "agent:pm", path: ["agent:pm", "agent:rm"], act: "handoff", act_it: "passaggio", issue: "SAN-610", subject: "APPROVA STRATEGIA STR-204" }),
];

describe("ExchangeTrail", () => {
  it("lists who → who, the time and the short subject, newest first", () => {
    render(<ExchangeTrail exchanges={LIST} label={label} until={null} note={null} />);
    const items = within(screen.getByRole("list", { name: "Scambi tra agenti" })).getAllByRole("listitem");
    expect(items.map((i) => i.textContent)).toEqual([
      "18:00:00 Portfolio Manager → Risk Manager passaggio · APPROVA STRATEGIA STR-204 SAN-610",
      "17:40:00 Portfolio Manager → CEO SMTrading risposta · STRATEGIA APPROVATA STR-203 · MOD SAN-599",
      "17:33:58 CEO SMTrading → Portfolio Manager compito · STRATEGIA APPROVATA STR-203 · MOD SAN-599",
    ]);
  });

  it("in replay shows only what happened up to the time shown", () => {
    expect(trailLines(LIST, Date.parse("2026-11-30T16:45:00Z")).map((e) => e.id)).toEqual(["pc:a2", "pc:a1"]);
    render(<ExchangeTrail exchanges={LIST} label={label} until={Date.parse("2026-11-30T16:00:00Z")} note={null} />);
    expect(screen.getByText("nessuno scambio fino all'ora mostrata")).toBeInTheDocument();
  });

  it("keeps the newest few", () => {
    const many = Array.from({ length: 10 }, (_, i) => ex({ id: `pc:m${i}`, ts: new Date(Date.parse("2026-11-30T10:00:00Z") + i * 60_000).toISOString() }));
    expect(trailLines(many, null, 3).map((e) => e.id)).toEqual(["pc:m9", "pc:m8", "pc:m7"]);
  });

  it("says why when Paperclip is not readable", () => {
    render(<ExchangeTrail exchanges={[]} label={label} until={null} note="Paperclip HTTP 503: scambi non disponibili" />);
    expect(screen.getByText("Paperclip HTTP 503: scambi non disponibili")).toBeInTheDocument();
  });
});
