import io
import re
from datetime import date

from pypdf import PdfReader
from resoconto_finto import mese_finto, mese_vuoto

from smtrading.resoconto import commento, pdf
from smtrading.resoconto.dati import Mese


def _text(raw):
    return re.sub(r"\s+", " ", " ".join(p.extract_text() for p in PdfReader(io.BytesIO(raw)).pages))


def test_the_sections_and_the_numbers():
    d = mese_finto()
    d["commento"] = {"testo": commento.frasi_fisse(d), "fonte": commento.FISSE}
    t = _text(pdf.render_pdf(d))
    for s in ("Resoconto di novembre 2026", "In breve: i conti reali", "Andamento del mese", "Operazioni chiuse",
              "Posizioni aperte", "Cosa è andato male", "Portafogli simulati",
              "+73,55 €", "+0,87%", "8.573,55 €", "+500,00 €", "NVDA", "+48,20 €", "−37,15 €",
              "aperture sospese", "Commento automatico a frasi fisse", "2,4 ore"):
        assert s in t, s
    assert "PARZIALE" not in t and "n.d." not in t


def test_real_and_simulated_are_never_on_the_same_page():
    pages = [p.extract_text() for p in PdfReader(io.BytesIO(pdf.render_pdf(mese_finto()))).pages]
    assert [i for i, p in enumerate(pages) if "Laboratorio" in p] == [len(pages) - 1]
    assert "Portafoglio Reale" not in pages[-1]


def test_the_running_month_is_marked_partial():
    t = _text(pdf.render_pdf(mese_finto(mese=Mese(date(2026, 11, 1), date(2026, 11, 12), True),
                                        to=date(2026, 11, 12))))
    assert "PARZIALE" in t and "12/11/2026" in t


def test_a_month_without_anything():
    t = _text(pdf.render_pdf(mese_vuoto()))
    for s in ("n.d.", "Grafico non disponibile", "Nessuna operazione chiusa nel mese", "Nessuna posizione aperta",
              "Niente da segnalare", "Dati non disponibili per: SPY, QQQ, VWCE"):
        assert s in t, s
    assert "simulati" not in t
    _text(pdf.render_pdf(mese_vuoto() | {"portfolios": []}))


def test_only_losses_or_only_gains_are_drawn():
    for scelte in ("migliori", "peggiori"):
        d = mese_finto()
        d["chiuse"] = {**d["chiuse"], scelte: []}
        _text(pdf.render_pdf(d))


def test_the_comment_of_the_model_is_said_to_be_the_models():
    t = _text(pdf.render_pdf(mese_finto(commento={"testo": "Prova è così.", "fonte": commento.MODELLO})))
    assert "Prova è così." in t and "scelte dal modello locale" in t


def test_file_names():
    assert pdf.filename(date(2026, 11, 1), False) == "resoconto-2026-11.pdf"
    assert pdf.filename(date(2026, 12, 1), True) == "resoconto-2026-12-parziale.pdf"


class _Foglio(pdf._Mensile):
    """Records the lines drawn."""

    def __init__(self, data):
        super().__init__(data)
        self.tracciate = []
        vera, foglio = self.pdf.polyline, self.pdf

        def polyline(punti, *a, **k):
            self.tracciate.append(((foglio.draw_color.serialize()), list(punti)))
            return vera(punti, *a, **k)

        self.pdf.polyline = polyline


def _linee(d):
    f = _Foglio(d)
    f.render()
    return f.tracciate


def test_the_chart_draws_the_returns_of_the_accounts_and_of_the_indices():
    d = mese_finto()
    linee = _linee(d)
    assert len(linee) == 4
    punti = linee[-1][1]  # the accounts' line is drawn last, on top
    pct = [float(c["return_pct"]) for c in d["total"]["curve"]]
    assert len(punti) == len(pct) == 30
    # the height is the percentage, on the same scale as the first index's line
    y0, scala = punti[0][1], (punti[-1][1] - punti[0][1]) / (pct[-1] - pct[0])
    assert all(abs((y - y0) - (v - pct[0]) * scala) < 1e-6 for (_, y), v in zip(punti, pct, strict=True))
    vwce = [float(p["pct"]) for p in d["benchmarks"][2]["series"]]
    ys = [y for _, y in linee[0][1]]
    assert abs((ys[-1] - ys[0]) / (vwce[-1] - vwce[0]) - scala) < 1e-6


def test_an_index_without_a_result_has_no_line():
    d = mese_finto()
    d["benchmarks"][2] |= {"change_pct": None, "diff_pp": None}
    assert len(_linee(d)) == 3


def test_the_close_used_for_an_index_is_dated():
    d = mese_finto()
    d["benchmarks"][2] |= {"as_of": date(2026, 11, 27), "expected": date(2026, 11, 27)}
    t = _text(pdf.render_pdf(d))
    assert "Ultima chiusura" in t and "27/11/2026" in t


def test_what_is_missing_is_at_the_top():
    prima = PdfReader(io.BytesIO(pdf.render_pdf(mese_finto(manca=["l'indice VWCE"])))).pages[0].extract_text()
    assert "INCOMPLETO" in prima and "l'indice VWCE" in prima
    assert "INCOMPLETO" not in _text(pdf.render_pdf(mese_finto()))


def test_the_simulated_start_on_a_new_page():
    pagine = [p.extract_text() for p in PdfReader(io.BytesIO(pdf.render_pdf(mese_finto()))).pages]
    assert "Cosa è andato male" not in pagine[-1] and pagine[-1].lstrip().startswith("Portafogli simulati")




def test_the_boxes_at_the_top():
    visti = {}

    class Riquadri(pdf._Mensile):
        def kpis(self, items):
            visti.update(items)
            super().kpis(items)

    Riquadri(mese_finto()).render()
    assert visti["Risultato del mese"] == "+73,55 €" and visti["In percentuale"] == "+0,87%"
    assert (visti["Versati meno prelevati"], visti["Valore alla fine"]) == ("+500,00 €", "8.573,55 €")
    assert (visti["Operazioni chiuse"], visti["Posizioni aperte"]) == ("7", "2")


def test_the_agents_costs_are_not_in_the_report():
    """Owner, 19/12: not in the PDF, the comment or the page (nor among the sentences the model may choose)."""
    d = mese_finto(manca=["l'indice QQQ"])
    testo = " ".join(f.testo for f in commento.frasi(d))
    d["commento"] = {"testo": testo, "fonte": commento.FISSE}
    for t in (testo, _text(pdf.render_pdf(d))):
        assert not re.search(r"agent|USD|abbonamento|a consumo|tolto il costo|costat", t, re.IGNORECASE), t
