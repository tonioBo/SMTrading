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
    assert "Prova è così." in t and "modello locale" in t


def test_file_names():
    assert pdf.filename(date(2026, 11, 1), False) == "resoconto-2026-11.pdf"
    assert pdf.filename(date(2026, 12, 1), True) == "resoconto-2026-12-parziale.pdf"


def test_the_agents_costs_are_not_in_the_report():
    """Owner, 19/12: not in the PDF, the comment or the page."""
    d = mese_finto()
    testo = commento.frasi_fisse(d) + " " + commento.fatti(d)
    d["commento"] = {"testo": testo, "fonte": commento.FISSE}
    for t in (testo, _text(pdf.render_pdf(d))):
        assert not re.search(r"agent|USD|abbonamento|a consumo|tolto il costo|costat", t, re.IGNORECASE), t
