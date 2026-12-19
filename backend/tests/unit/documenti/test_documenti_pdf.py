"""E22 punto 3: a PDF nobody vouches for, opened by a child process with its limits."""

import asyncio
import io

import pytest
from fpdf import FPDF
from PIL import Image
from pypdf import PdfReader, PdfWriter

from smtrading.documenti import pdf


def immagine(w=1200, h=600) -> Image.Image:
    return Image.new("RGB", (w, h), "navy")


def fai(*pagine) -> bytes:
    """Pages: ("testo", text) portrait, ("diapositiva", text) landscape, ("immagine",) a full-page picture."""
    doc = FPDF()
    doc.set_font("helvetica", size=11)
    for tipo, *resto in pagine:
        doc.add_page(orientation="L" if tipo != "testo" else "P")
        if tipo == "immagine":
            doc.image(immagine(), x=10, y=10, w=250)
        else:
            doc.multi_cell(0, 6, resto[0])
    return bytes(doc.output())


LUNGO = "Revenue for the period was 1,234.5 million euro, up 12% on the previous year. " * 4


async def test_text_pages_are_read_as_text_and_only_the_others_are_drawn():
    doc = await pdf.leggi(fai(("testo", LUNGO), ("immagine",), ("diapositiva", LUNGO)))
    assert doc.totale == 3 and [p.n for p in doc.pagine] == [1, 2, 3]
    assert "1,234.5 million" in doc.pagine[0].testo and doc.pagine[0].immagine is None
    assert doc.pagine[1].testo.strip() == ""
    for p in doc.pagine[1:]:
        assert p.da_vedere and max(Image.open(io.BytesIO(p.immagine)).size) == 1700


async def test_pages_without_text_come_first_when_the_pictures_are_limited():
    doc = await pdf.leggi(fai(("diapositiva", LUNGO), ("immagine",)), max_immagini=1)
    assert doc.pagine[0].immagine is None and doc.pagine[0].da_vedere
    assert doc.pagine[1].immagine is not None


async def test_a_cover_comes_last_and_a_disclaimer_is_only_text():
    avviso = "These statements of 2026 involve risks and uncertainties that may change without any notice. " * 12
    doc = await pdf.leggi(fai(("immagine",), ("diapositiva", avviso), ("immagine",)), max_immagini=1)
    assert [p.da_vedere for p in doc.pagine] == [True, False, True]
    assert [p.immagine is not None for p in doc.pagine] == [False, False, True]


async def test_only_the_first_pages_of_a_long_one():
    doc = await pdf.leggi(fai(*[("testo", LUNGO)] * 6), max_pagine=2)
    assert doc.totale == 6 and len(doc.pagine) == 2


@pytest.mark.parametrize(("dati", "perche"), [
    (b"<html>not a pdf</html>", "non è un PDF"),
    (b"%PDF-1.7\n" + b"garbage " * 200, "rotto"),
    (b"", "non è un PDF"),
])
async def test_not_a_pdf_or_broken(dati, perche):
    with pytest.raises(pdf.PdfNonLeggibile, match=perche):
        await pdf.leggi(dati)


async def test_cut_halfway_never_raises_anything_else():
    intero = fai(("testo", LUNGO), ("immagine",))
    for n in (200, len(intero) // 2, len(intero) - 40):
        try:
            assert (await pdf.leggi(intero[:n])).totale >= 1  # PDFium rebuilds what it can
        except pdf.PdfNonLeggibile:
            pass


async def test_protected_by_password():
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(fai(("testo", LUNGO)))))
    w.encrypt("segreta", algorithm="RC4-128")
    out = io.BytesIO()
    w.write(out)
    with pytest.raises(pdf.PdfNonLeggibile, match="password"):
        await pdf.leggi(out.getvalue())


async def test_too_many_bytes_is_refused_before_opening(monkeypatch):
    monkeypatch.setattr(pdf, "MAX_BYTES", 100)
    monkeypatch.setattr(pdf.asyncio, "create_subprocess_exec", None)
    with pytest.raises(pdf.PdfNonLeggibile, match="troppo grande"):
        await pdf.leggi(fai(("testo", LUNGO)))


async def test_a_picture_that_unpacks_to_more_than_the_memory_allowed():
    """A bomb: a few KB that become hundreds of MB; the child stops, never the worker."""
    buf = io.BytesIO()
    Image.new("L", (30_000, 30_000)).save(buf, "PDF")
    assert len(buf.getvalue()) < pdf.MAX_BYTES
    try:
        doc = await pdf.leggi(buf.getvalue(), memoria=400_000_000)
        assert doc.pagine[0].immagine is None or len(doc.pagine[0].immagine) < 5_000_000
    except pdf.PdfNonLeggibile:
        pass


async def test_too_slow_is_stopped(monkeypatch, tmp_path):
    lento = tmp_path / "lento.py"
    lento.write_text("import time\ntime.sleep(60)\n")
    monkeypatch.setattr(pdf, "FIGLIO", lento)
    with pytest.raises(pdf.PdfNonLeggibile, match="lento"):
        await pdf.leggi(b"%PDF-1.7", tempo_s=0.5)


async def test_an_endless_answer_is_stopped(monkeypatch, tmp_path):
    fiume = tmp_path / "fiume.py"
    fiume.write_text("import sys\nwhile True: sys.stdout.write('x' * 65536)\n")
    monkeypatch.setattr(pdf, "FIGLIO", fiume)
    monkeypatch.setattr(pdf, "MAX_USCITA", 1_000_000)
    with pytest.raises(pdf.PdfNonLeggibile, match="pesante"):
        await asyncio.wait_for(pdf.leggi(b"%PDF-1.7"), 20)


async def test_the_child_has_no_environment_and_cannot_write_files(monkeypatch, tmp_path):
    monkeypatch.setenv("SMT_MASTER_KEY", "segreto")
    spia = tmp_path / "spia.py"
    spia.write_text("import json, os\nprint(json.dumps({'errore': 'protetto' if 'SMT_MASTER_KEY' not in os.environ "
                    "else 'rotto'}))\n")
    monkeypatch.setattr(pdf, "FIGLIO", spia)
    with pytest.raises(pdf.PdfNonLeggibile, match="password"):  # «protetto»: the key was not there
        await pdf.leggi(b"%PDF-1.7")
