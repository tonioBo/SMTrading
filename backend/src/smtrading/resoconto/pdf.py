"""The monthly report's PDF, from `resoconto.dati.raccogli` plus `commento`: the look and the number formats of the
«Resoconto» (`reports.pdf`: fpdf2, DejaVu Sans), shorter and in plain words. The line chart is the return net of
deposits and withdrawals, day by day: its last point is the month's return in the summary."""

import math
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from smtrading.reports.pdf import (
    ACCENT,
    GRID,
    INK,
    MUTED,
    NA,
    _num,
    _text,
    _verdict,
    _Writer,
    day,
    money,
    pct,
    signed_money,
    when,
)
from smtrading.resoconto.commento import MODELLO, punti

# checked with the colour-blind validator on white (19/12): light blue, orange, green, violet
COLORI = {"total": (42, 120, 214), "SPY": (235, 104, 52), "QQQ": (27, 175, 122), "VWCE.DE": (74, 58, 167)}
GUADAGNO, PERDITA = (42, 120, 214), (235, 104, 52)
NOMI_INDICI = {"SPY": "SPY (500 società USA)", "QQQ": "QQQ (Nasdaq 100)", "VWCE.DE": "VWCE (azioni di tutto il mondo)"}
MAX_RIGHE = 40
MAX_VOCI = 12


def _corto(s: Any, n: int) -> str:
    s = "" if s is None else str(s)
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _durata(minuti: int) -> str:
    return f"{minuti} minuti" if minuti < 120 else f"{_num(Decimal(minuti) / 60, 1)} ore"


class _Mensile(_Writer):
    # -- primitives ------------------------------------------------------------------

    def _posto(self, h: float) -> None:
        if self.pdf.get_y() + h > self.pdf.h - 18:
            self.pdf.add_page()

    def linee(self) -> None:
        """The return of the real accounts net of the flows against the indices, with the names at the lines' ends."""
        d, pdf = self.data, self.pdf
        pts = [(c["day"], float(c["return_pct"])) for c in d["total"]["curve"] if c["return_pct"] is not None]
        if len(pts) < 2:
            self.empty("Grafico non disponibile: servono almeno due giorni con un valore.")
            return
        series = [("Conti reali", COLORI["total"], pts)]
        for b in d["benchmarks"]:
            p = [(x["day"], float(x["pct"])) for x in b["series"] if x["pct"] is not None]
            if len(p) >= 2:
                series.append((b["label"], COLORI[b["symbol"]], p))
        values = [v for _, _, s in series for _, v in s] + [0.0]
        lo, hi = min(values), max(values)
        if hi - lo < 1:
            lo, hi = lo - 0.5, hi + 0.5
        step = next(x for e in range(-1, 4) for x in (10.0 ** e, 2 * 10.0 ** e, 5 * 10.0 ** e) if (hi - lo) / x <= 5)
        lo, hi = math.floor(lo / step) * step, math.ceil(hi / step) * step
        self._posto(82)
        x0, y0, w, h = pdf.l_margin + 14, pdf.get_y() + 2, self.width - 40, 60
        first, last = d["from"].toordinal(), max(s[-1][0] for _, _, s in series).toordinal()
        span = max(1, last - first)

        def px(g: date) -> float:
            return x0 + (g.toordinal() - first) / span * w

        def py(v: float) -> float:
            return y0 + h - (v - lo) / (hi - lo) * h

        pdf.set_font("dejavu", "", 6.5)
        pdf.set_text_color(*MUTED)
        pdf.set_line_width(0.15)
        pdf.set_draw_color(*GRID)
        for i in range(round((hi - lo) / step) + 1):
            v = lo + step * i
            pdf.line(x0, py(v), x0 + w, py(v))
            pdf.set_xy(pdf.l_margin, py(v) - 1.5)
            pdf.cell(13, 3, _text(_num(Decimal(str(v)), 1) + "%"), align="R")
        pdf.set_draw_color(*MUTED)
        pdf.set_line_width(0.25)
        pdf.line(x0, py(0), x0 + w, py(0))
        for i, g in enumerate((date.fromordinal(first), date.fromordinal(first + span // 2), date.fromordinal(last))):
            pdf.set_xy(px(g) - (0, 12, 24)[i], y0 + h + 1)
            pdf.cell(24, 3, day(g), align="LCR"[i])
        ends = []
        for k, (name, color, s) in reversed(list(enumerate(series))):  # the accounts' line on top
            pdf.set_draw_color(*color)
            pdf.set_line_width(0.8 if k == 0 else 0.5)
            pdf.polyline([(px(g), py(v)) for g, v in s])
            ends.append([py(s[-1][1]), name, color, s[-1][1]])
        # the names at the ends, pushed apart so that they never overlap
        ends.sort()
        gap = 6.4
        for i in range(1, len(ends)):
            ends[i][0] = max(ends[i][0], ends[i - 1][0] + gap)
        over = ends[-1][0] - (y0 + h)
        if over > 0:
            for i, e in enumerate(reversed(ends)):
                e[0] = min(e[0], y0 + h - i * gap)
        for y, name, color, v in ends:
            pdf.set_fill_color(*color)
            pdf.rect(x0 + w + 2, y - 2.2, 1.6, 5, style="F")
            pdf.set_text_color(*INK)
            pdf.set_font("dejavu", "B", 6.8)
            pdf.set_xy(x0 + w + 4.2, y - 2.6)
            pdf.cell(22, 3, _text(name))
            pdf.set_font("dejavu", "", 6.8)
            pdf.set_xy(x0 + w + 4.2, y + 0.3)
            pdf.cell(22, 3, _text(pct(Decimal(str(v)))))
        pdf.set_xy(pdf.l_margin, y0 + h + 6)
        self.text("Guadagno o perdita in percentuale dall'inizio del mese. Versamenti e prelievi non contano.", 7,
                  color=MUTED, h=3.6)

    def barre(self, righe: list[tuple[str, Decimal]]) -> None:
        """One horizontal bar per operation from a common zero, the amount beside it."""
        pdf = self.pdf
        passo, spess = 6.2, 3.6
        self._posto(passo * len(righe) + 6)
        vals = [float(v) for _, v in righe]
        lo, hi = min([*vals, 0.0]), max([*vals, 0.0])
        nomi, importo = 46.0, 24.0  # the room of the names and of the amounts, on both sides
        x0 = pdf.l_margin + nomi + (importo if lo < 0 else 0)
        w = self.width - nomi - importo * ((lo < 0) + (hi > 0))
        zero = x0 + (-lo) / (hi - lo) * w
        y = pdf.get_y() + 1
        top = y
        for (nome, v), f in zip(righe, vals, strict=True):
            lung = max(abs(f) / (hi - lo) * w, 0.4)
            pdf.set_fill_color(*(GUADAGNO if f > 0 else PERDITA))
            pdf.rect(zero if f > 0 else zero - lung, y + (passo - spess) / 2, lung, spess, style="F")
            pdf.set_font("dejavu", "", 7.2)
            pdf.set_text_color(*INK)
            pdf.set_xy(pdf.l_margin, y)
            pdf.cell(nomi, passo, _text(nome))
            pdf.set_xy(zero + lung + 1 if f > 0 else zero - lung - importo - 1, y)
            pdf.cell(importo, passo, _text(signed_money(v)), align="L" if f > 0 else "R")
            y += passo
        pdf.set_draw_color(*MUTED)
        pdf.set_line_width(0.25)
        pdf.line(zero, top, zero, y)
        pdf.set_xy(pdf.l_margin, y + 3)

    # -- sections --------------------------------------------------------------------

    def testata(self) -> None:
        d, pdf = self.data, self.pdf
        pdf.add_page()
        pdf.set_font("dejavu", "B", 18)
        pdf.set_text_color(*ACCENT)
        pdf.multi_cell(0, 9, _text(d["title"]), align="L", new_x="LMARGIN", new_y="NEXT")
        if d["mese"].parziale:
            self.text(f"PARZIALE: il mese è ancora in corso, dati fino al {day(d['to'])}", 10, bold=True)
        else:
            self.text(f"Dal {day(d['from'])} al {day(d['to'])}", 10)
        self.text(f"Preparato il {when(d['generated_at'], self.zone)}. Importi in euro al cambio di quel momento.", 8,
                  color=MUTED)

    def in_breve(self) -> None:
        d = self.data
        t, c, k = d["total"], d["costi"], d["chiuse"]
        self.heading("In breve: i conti reali")
        if not d["portfolios"]:
            self.empty("Nessun conto reale attivo.")
        self.kpis([("Risultato del mese", signed_money(t["change_eur"])), ("In percentuale", pct(t["return_pct"])),
                   ("Valore alla fine", money(t["end_eur"])),
                   ("Versati meno prelevati", signed_money(t["flows_eur"]))])
        self.kpis([("Costo degli agenti", money(c["cost_eur"])),
                   ("Risultato tolto il costo", signed_money(c["netto_eur"])),
                   ("Operazioni chiuse", str(k["chiuse"])), ("Posizioni aperte", str(len(d["posizioni"])))])
        com = d.get("commento") or {}
        if com.get("testo"):
            self.text(com["testo"], 9.5, h=5.2)
            self.pdf.ln(1)
            self.text("Commento scritto dal modello locale sui numeri di questo resoconto; i numeri sono stati "
                      "controllati uno per uno. Non è un consiglio." if com.get("fonte") == MODELLO
                      else "Commento automatico a frasi fisse, sui numeri di questo resoconto.", 7, color=MUTED, h=3.6)

    def andamento(self) -> None:
        d = self.data
        self.heading("Andamento del mese e confronto con gli indici")
        self.linee()
        self.pdf.ln(1)
        noti = [b for b in d["benchmarks"] if b["change_pct"] is not None]
        if noti:
            self.table(["Indice (in euro)", "Nel mese", "Differenza dei nostri conti", "Esito"],
                       [[NOMI_INDICI.get(b["symbol"], b["label"]), pct(b["change_pct"]), NA if b["diff_pp"] is None else punti(b["diff_pp"]),
                         _verdict(b["diff_pp"])] for b in noti], [62, 30, 45, 45], "LRRL")
        mancanti = [b["label"] for b in d["benchmarks"] if b["change_pct"] is None]
        if mancanti:
            self.empty(f"Dati non disponibili per: {', '.join(mancanti)}.")

    def conti(self, titolo: str, portafogli: list[dict[str, Any]], totale: dict[str, Any], riga: str) -> None:
        self.heading(titolo)
        rows = [[_corto(p["name"], 60), money(p["start_eur"]), money(p["end_eur"]), signed_money(p["flows_eur"]),
                 signed_money(p["change_eur"]), pct(p["return_pct"])] for p in portafogli]
        if len(rows) > 1:
            rows.append([riga, money(totale["start_eur"]), money(totale["end_eur"]),
                         signed_money(totale["flows_eur"]), signed_money(totale["change_eur"]),
                         pct(totale["return_pct"])])
        self.table(["Conto", "Inizio", "Fine", "Versamenti", "Risultato", "In %"], rows, [52, 28, 28, 27, 27, 20],
                   "LRRRRR")

    def operazioni(self) -> None:
        k = self.data["chiuse"]
        self.heading("Operazioni chiuse")
        if not k["chiuse"]:
            self.empty("Nessuna operazione chiusa nel mese.")
            return
        self.text(f"{k['chiuse']} chiuse: {k['in_guadagno']} in guadagno, {k['in_perdita']} in perdita"
                  + (f", {k['senza_valore']} senza un valore (manca il cambio)" if k["senza_valore"] else "")
                  + ". Sotto, le migliori e le peggiori, tolte le commissioni.", 8.5)
        scelte = [*k["migliori"], *reversed(k["peggiori"])]
        if not scelte:
            return
        self.pdf.ln(1)
        self.barre([(_corto(f"{t['symbol']} · {when(t['closed_at'], self.zone)[:5]}", 28), t["net_pnl_eur"])
                    for t in scelte])
        self.table(["Titolo", "Conto", "Tipo", "Aperta", "Chiusa", "Quantità", "Risultato netto"],
                   [[t["symbol"], _corto(t["portfolio"], 40), "rialzo" if t["direction"] == "long" else "ribasso",
                     when(t["opened_at"], self.zone)[:10], when(t["closed_at"], self.zone)[:10],
                     _num(t["qty"], 4).rstrip("0").rstrip(","), signed_money(t["net_pnl_eur"])] for t in scelte],
                   [24, 46, 17, 22, 22, 22, 29], "LLLLLRR")

    def posizioni(self) -> None:
        d = self.data
        items = d["posizioni"]
        self.heading("Posizioni aperte")
        if not items:
            self.empty("Nessuna posizione aperta.")
            return
        self.text(f"Alla preparazione del resoconto ({when(d['generated_at'], self.zone)}).", 8, color=MUTED)
        self.table(["Titolo", "Conto", "Quantità", "Valore", "Guadagno o perdita", "In %", "Stop"],
                   [[p["symbol"], _corto(p["portfolio_name"], 40),
                     _num(p["qty"], 4).rstrip("0").rstrip(","), money(p["value_eur"]), signed_money(p["pnl_eur"]),
                     pct(p["pnl_pct"]), "sì" if p["stop"] else "no"] for p in items[:MAX_RIGHE]],
                   [24, 46, 22, 27, 32, 19, 12], "LLRRRRC")
        if len(items) > MAX_RIGHE:
            self.empty(f"Mostrate {MAX_RIGHE} posizioni su {len(items)}.")

    def costo_agenti(self) -> None:
        d = self.data
        c = d["costi"]
        self.heading("Quanto sono costati gli agenti")
        if not c["agents"]:
            self.empty("Nessun costo registrato nel mese.")
            return
        self.text(f"Valore del lavoro degli agenti: {_num(c['cost_usd'])} USD ({money(c['cost_eur'])}). Di questi, "
                  f"fatturati a consumo: {_num(c['billed_usd'])} USD ({money(c['billed_eur'])}); il resto è compreso "
                  "nell'abbonamento, il cui prezzo non è contato qui.", 8.5)
        self.table(["", "Importo"], [
            ["Risultato dei conti reali", signed_money(d["total"]["change_eur"])],
            ["Tolto tutto il valore del lavoro degli agenti", signed_money(c["netto_eur"])],
            ["Tolta solo la parte fatturata a consumo", signed_money(c["netto_fatturato_eur"])]], [120, 62], "LR")
        self.table(["Agente", "Costo (USD)", "A consumo (USD)", "Esecuzioni"],
                   [[a["agent"], _num(a["cost_usd"]), _num(a["billed_usd"]), str(a["runs"])] for a in c["agents"]],
                   [80, 35, 35, 32], "LRRR")

    def guasti(self) -> None:
        g = self.data["guasti"]
        self.heading("Cosa è andato male")
        if not (g["rifiuti"] or g["veti"] or g["blocchi"] or g["fermi"] or g["buchi"]):
            self.empty("Niente da segnalare: nessun ordine rifiutato, nessun blocco, nessun fermo.")
            return
        if g["rifiuti"]:
            self.text(f"Ordini rifiutati: {g['rifiuti_totale']}", 9, bold=True)
            self.table(["Motivo", "Quanti"], [[r["motivo"], str(r["n"])] for r in g["rifiuti"]], [150, 32], "LR")
        if g["veti"]:
            self.text(f"Proposte fermate dal controllo del rischio (veti): {g['veti']}", 9, bold=True)
            self.pdf.ln(1)
        righe: list[tuple[datetime, str, str]] = []
        for b in g["blocchi"]:
            fino = f"fino al {when(b['al'], self.zone)}" if b["al"] else "ancora attivo"
            righe.append((b["dal"], "Nuovi acquisti bloccati",
                          f"{b['portafoglio'] or 'tutti i conti'}, {fino}: {_corto(b['motivo'], 160)}"))
        righe += [(f["at"], "Fermo d'emergenza", _corto(f["testo"], 200)) for f in g["fermi"]]
        righe += [(b["dal"], "Sistema interrotto",
                   f"nessun valore dei conti registrato per {_durata(b['minuti'])}") for b in g["buchi"]]
        if righe:
            righe.sort(key=lambda r: r[0])
            self.table(["Quando", "Cosa", "Dettagli"],
                       [[when(q, self.zone), cosa, det] for q, cosa, det in righe[:MAX_VOCI * 2]], [32, 42, 108],
                       "LLL")
            if len(righe) > MAX_VOCI * 2:
                self.empty(f"Mostrati i primi {MAX_VOCI * 2} su {len(righe)}.")

    def simulati(self) -> None:
        s = self.data["simulati"]
        if not s or not s["portfolios"]:
            return
        self.pdf.add_page()
        self.conti("Portafogli simulati (soldi finti)", s["portfolios"], s["total"], "Totale simulati")
        self.text("Portafogli di prova: non sono mai sommati ai conti reali e non entrano in nessun numero delle "
                  f"pagine precedenti. Operazioni chiuse nel mese: {s['operations']['trades_closed']}, risultato "
                  f"{signed_money(s['operations']['net_pnl_eur'])} tolte le commissioni.", 8.5, color=MUTED)

    def render(self) -> bytes:
        d = self.data
        self.testata()
        self.in_breve()
        self.andamento()
        if d["portfolios"]:
            self.conti("I conti reali uno per uno", d["portfolios"], d["total"], "Totale conti reali")
        self.operazioni()
        self.posizioni()
        self.costo_agenti()
        self.guasti()
        self.simulati()
        return bytes(self.pdf.output())


def render_pdf(data: dict[str, Any]) -> bytes:
    return _Mensile(data).render()


def filename(mese: date, parziale: bool) -> str:
    return f"resoconto-{mese:%Y-%m}{'-parziale' if parziale else ''}.pdf"


__all__ = ["filename", "render_pdf"]
