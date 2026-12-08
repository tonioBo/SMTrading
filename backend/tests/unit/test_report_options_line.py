"""The «Resoconto» PDF says something about options only when the period had option
operations (plan Task 15): without them the report is the same as before."""

import io
from decimal import Decimal as D

from pypdf import PdfReader
from test_report_pdf import _data

from smtrading.reports import pdf


def _text(data) -> str:
    return "".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.render_pdf(data))).pages)


def test_report_has_no_options_line_without_positions():
    data = _data()
    assert "options" not in data["operations"]
    assert "Opzioni" not in _text(data)


def test_report_options_line_with_option_operations():
    data = _data()
    data["operations"]["options"] = {"fills": 3, "contracts": 6, "realized_pnl_eur": D("42.5")}
    text = _text(data)
    assert "Opzioni" in text and "6 contratti" in text
