"""The cage of the child that opens a PDF (revision of 19/12, points 5, 6, 7, 8): hostile code that runs inside it
reads no secret, opens no connection, touches no process, writes no file; what is lost of a document is said."""

import asyncio
import io
import json
import socket
import sys
import zlib

import pytest
from PIL import Image

from smtrading.documenti import pdf

FIGLIO = pdf.FIGLIO
SEGRETO = "valore-finto-da-non-leggere"

# The child as it is, with hostile code in place of the reading: what an exploit of PDFium would run.
OSTILE = """
import ctypes, encodings.idna, importlib.util, json, os, resource, signal, socket, sys
spec = importlib.util.spec_from_file_location("figlio", {figlio!r})
figlio = importlib.util.module_from_spec(spec)
spec.loader.exec_module(figlio)
def prova(f):
    try:
        return "RIUSCITO " + str(f())[:500]
    except BaseException as e:
        return "no " + type(e).__name__ + " " + str(getattr(e, "errno", ""))
def connetti(dove):
    s = socket.create_connection(dove, timeout=2)
    s.close()
    return "connesso"
def grezza(nr, *a):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.syscall(nr, *a) == -1:
        raise OSError(ctypes.get_errno(), "syscall")
    return "fatto"
def udp():
    return socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"x", ("127.0.0.1", 9))
def biforca():
    if (pid := os.fork()) == 0:
        os._exit(0)
    return os.waitpid(pid, 0)
def ostile(*_a, **_k):
    padre = os.getppid()
    dire = {{
        "ambiente_padre": prova(lambda: open(f"/proc/{{padre}}/environ", "rb").read()),
        "memoria_padre": prova(lambda: open(f"/proc/{{padre}}/mem", "rb")),
        "file_segreti": prova(lambda: open({segreti!r}).read()),
        "rete": prova(lambda: connetti(("127.0.0.1", {porta}))),
        "nome": prova(lambda: socket.getaddrinfo("postgres", 5432)),
        "fuori": prova(lambda: connetti(("1.1.1.1", 443))),
        "udp": prova(udp),
        "segnale": prova(lambda: os.kill(padre, 0)),
        "processo": prova(lambda: os.posix_spawn("/bin/true", ["true"], {{}})),
        "fork": prova(biforca),
        "file": prova(lambda: open({scrivi!r}, "w").write("x")),
        "socket_grezzo": prova(lambda: grezza(41, 2, 1, 0)),
        "socket_x32": prova(lambda: grezza(0x40000000 | 41, 2, 1, 0)),
        "io_uring": prova(lambda: grezza(425, 0, None)),
        "ptrace": prova(lambda: grezza(101, 16, padre, None, None)),
        "legge_memoria": prova(lambda: grezza(310, padre, None, 0, None, 0, 0)),
        "spazi_nuovi": prova(lambda: grezza(272, 0)),
        "limiti_padre": prova(lambda: resource.prlimit(padre, resource.RLIMIT_CORE)),
        "limiti": [resource.getrlimit(r)[0] for r in (resource.RLIMIT_AS, resource.RLIMIT_CPU, resource.RLIMIT_FSIZE)]
                  if not {gabbia} else None,
        "ambiente": dict(os.environ)}}
    os.write(1, json.dumps(dire).encode())
    os._exit(0)
if {gabbia}:
    figlio.lavora = ostile
    figlio.main()
else:
    ostile()
"""


async def esegui(tmp_path, *, gabbia: bool) -> dict:
    segreti = tmp_path / "segreti.env"
    segreti.write_text(SEGRETO)
    with socket.create_server(("127.0.0.1", 0)) as srv:
        codice = tmp_path / "ostile.py"
        codice.write_text(OSTILE.format(figlio=str(FIGLIO), segreti=str(segreti), porta=srv.getsockname()[1],
                                        scrivi=str(tmp_path / "scritto"), gabbia=gabbia))
        p = await asyncio.create_subprocess_exec(
            sys.executable, "-I", str(codice), pdf.ordini_testi(), env={}, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(p.communicate(b"%PDF-1.7"), 40)
    assert out, err.decode()[-800:]
    return json.loads(out.splitlines()[-1])  # after «pronto»


async def test_hostile_code_in_the_child_gets_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("SMT_PROVA_FINTA", SEGRETO)
    fuori = await esegui(tmp_path, gabbia=False)  # the control: without the cage the attacks do work
    for k in ("file_segreti", "rete", "segnale", "processo", "fork", "file", "udp", "ambiente_padre", "socket_grezzo"):
        assert fuori[k].startswith("RIUSCITO"), (k, fuori[k])
    assert SEGRETO in fuori["file_segreti"]
    (tmp_path / "scritto").unlink()
    dentro = await esegui(tmp_path, gabbia=True)
    for k, v in dentro.items():
        if k not in ("limiti", "ambiente"):
            # (a name: the resolver has no socket to ask with)
            assert v == ("no gaierror -3" if k == "nome" else "no PermissionError 1"), (k, v)  # refused by the kernel, not by a module missing
    assert SEGRETO not in str(dentro) and not (tmp_path / "scritto").exists()


async def test_the_child_sets_its_limits(tmp_path):
    codice = tmp_path / "limiti.py"
    codice.write_text("import importlib.util, os, resource as r\n"
                      f"s = importlib.util.spec_from_file_location('figlio', {str(FIGLIO)!r})\n"
                      "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
                      "m.chiudi = lambda: None\n"
                      "def lavora(*a, **k):\n"
                      "    print(open('/proc/self/oom_score_adj').read().strip(), flush=True)\n"
                      "    print([r.getrlimit(x)[0] for x in (r.RLIMIT_AS, r.RLIMIT_CPU, r.RLIMIT_FSIZE)], flush=True)\n"
                      "    os._exit(0)\n"
                      "m.lavora = lavora; m.main()\n")
    p = await asyncio.create_subprocess_exec(sys.executable, "-I", str(codice), pdf.ordini_testi(), env={},
                                             stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    out, _ = await p.communicate(b"")
    assert out.decode().splitlines()[-1] == f"[{pdf.MEMORIA}, {pdf.CPU_S}, 0]"
    assert out.decode().splitlines()[-2] == "1000"  # short of memory, the kernel takes it and never the worker


async def test_characters_the_database_refuses_never_leave_the_reader(tmp_path, monkeypatch):
    """Lone surrogates and NULs (a compromised child may write them) would stop every pass over the documents."""
    finto = tmp_path / "finto.py"
    finto.write_text("import sys\nsys.stdin.buffer.read()\n"
                     "for r in ('{\"pronto\": true}', '{\"pagine\": 1}',\n"
                     "          r'{\"n\": 1, \"testo\": \"utile\\ud800\\u0000 12,5\", \"prio\": -1, \"invisibili\": 0}'):\n"
                     "    print(r, flush=True)\n")
    monkeypatch.setattr(pdf, "FIGLIO", finto)
    testo = (await pdf.leggi(b"%PDF-1.7")).pagine[0].testo
    testo.encode()
    assert "\x00" not in testo and testo.startswith("utile") and testo.endswith(" 12,5")


async def test_without_its_cage_the_child_reads_nothing(tmp_path, monkeypatch):
    senza = tmp_path / "senza.py"
    senza.write_text(f"import importlib.util\ns = importlib.util.spec_from_file_location('figlio', {str(FIGLIO)!r})\n"
                     "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
                     "m.ARCHITETTURA = 'altra'\nm.main()\n")
    monkeypatch.setattr(pdf, "FIGLIO", senza)
    with pytest.raises(pdf.PdfGuasto, match="non è partito"):
        await pdf.leggi(b"%PDF-1.7")


# --- PDFs written by hand -------------------------------------------------------------------------------------------

def a_mano(*pagine: str, immagine: bytes | None = None) -> bytes:
    """A PDF whose pages have these content streams (Helvetica as /F1, a grey picture as /I1), A4 portrait."""
    oggetti: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b"",
                            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    dati = zlib.compress(b"\x60" * 400)
    oggetti.append(b"<< /Type /XObject /Subtype /Image /Width 20 /Height 20 /ColorSpace /DeviceGray /BitsPerComponent 8 "
                   b"/Filter /FlateDecode /Length %d >>\nstream\n" % len(dati) + dati + b"\nendstream")
    figli = []
    for c in pagine:
        z = zlib.compress(c.encode("latin-1"))
        oggetti.append(b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(z) + z + b"\nendstream")
        oggetti.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents %d 0 R /Resources << /Font << "
                       b"/F1 3 0 R >> /XObject << /I1 4 0 R >> >> >>" % len(oggetti))
        figli.append(len(oggetti))
    oggetti[1] = b"<< /Type /Pages /Count %d /Kids [%s] >>" % (len(figli), b" ".join(b"%d 0 R" % f for f in figli))
    out, pos = io.BytesIO(), []
    out.write(b"%PDF-1.7\n")
    for i, o in enumerate(oggetti, 1):
        pos.append(out.tell())
        out.write(b"%d 0 obj\n" % i + o + b"\nendobj\n")
    x = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(pos) + 1) + b"".join(b"%010d 00000 n \n" % p for p in pos))
    out.write(b"trailer << /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(pos) + 1, x))
    return out.getvalue()


def riga(testo: str, y: int, colore="0 g", extra="") -> str:
    return f"BT {colore} {extra} /F1 12 Tf 50 {y} Td ({testo}) Tj ET\n"


VERO = riga("Net debt at the end of September was 865 million euro", 780)


@pytest.mark.parametrize("nascosto", [
    riga("Net profit was 999 million", 700, "1 g"),  # white on white
    riga("Net profit was 999 million", 700, "0 g", "3 Tr"),  # invisible: the OCR text of a scan
    riga("Net profit was 999 million", 700) + "0.2 g 40 690 400 40 re f\n",  # covered
    riga("Net profit was 999 million", 700, "0.97 g"),
    "0 0 1 rg 40 690 400 40 re f\n" + riga("Net profit was 999 million", 700, "0 0 1 rg"),  # blue on blue
    riga("Net profit was 999 million", 700, "1 g") + "0 G 40 704 m 400 704 l S\n",  # white, with a line over it
    riga("Net profit was 999 million", 2000)])  # off the page
async def test_text_nobody_can_see_is_left_out_and_counted(nascosto):
    doc = await pdf.leggi(a_mano(VERO + nascosto))
    assert "865 million" in doc.pagine[0].testo and "999" not in doc.pagine[0].testo
    assert doc.parole_invisibili == 5 or "2000" in nascosto  # PDFium itself leaves out what is off the page


async def test_white_text_on_a_dark_header_is_visible():
    doc = await pdf.leggi(a_mano("0 0 0.5 rg 40 690 400 40 re f\n" + riga("Net profit was 999 million", 700, "1 g")))
    assert "999 million" in doc.pagine[0].testo and doc.parole_invisibili == 0


async def test_a_scan_in_strips_and_a_page_of_drawings_need_eyes():
    strisce = "".join(f"q 500 0 0 70 40 {40 + i * 75} cm /I1 Do Q\n" for i in range(10))
    disegni = "".join(f"{i * 5 + 40} 100 4 {i + 5} re f\n" for i in range(60))
    doc = await pdf.leggi(a_mano(VERO, strisce, disegni, ""))
    assert [p.da_vedere for p in doc.pagine] == [False, True, True, False]
    assert doc.pagine[1].immagine and doc.pagine[2].immagine




async def test_a_slow_page_costs_only_itself(monkeypatch):
    monkeypatch.setattr(pdf, "PAGINA_S", 2.0)
    pagina_lenta = ("q\n" + "".join(f"0 0 m {i % 590} {i % 840} l {(i * 7) % 590} {(i * 3) % 840} l\n"
                                    for i in range(400_000)) + "f*\nQ\n")
    doc = await pdf.leggi(a_mano(VERO, pagina_lenta, riga("Dividend of 0.90 euro per share for 2026", 780)))
    assert "865 million" in doc.pagine[0].testo and "0.90 euro" in doc.pagine[-1].testo
    assert doc.non_lette == [2] and doc.totale == 3


async def test_a_child_that_dies_halfway_keeps_the_pages_read(tmp_path, monkeypatch):
    """A native crash on page 2, every time: the other pages are read, page 2 is declared."""
    cade = tmp_path / "cade.py"
    cade.write_text(f"import importlib.util, os\ns = importlib.util.spec_from_file_location('figlio', {str(FIGLIO)!r})\n"
                    "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
                    "vera = m.leggi_pagina\n"
                    "def leggi_pagina(doc, i, *a):\n"
                    "    if i == 1: os.abort()\n"
                    "    return vera(doc, i, *a)\n"
                    "m.leggi_pagina = leggi_pagina; m.main()\n")
    monkeypatch.setattr(pdf, "FIGLIO", cade)
    doc = await pdf.leggi(a_mano(VERO, VERO, VERO))
    assert [p.n for p in doc.pagine if p.testo] == [1, 3] and doc.non_lette == [2]


@pytest.mark.parametrize("codice", ["import modulo_che_non_esiste", "import os; os.abort()", "import sys; sys.exit(1)",
                                    "import time; time.sleep(60)"])
async def test_a_fault_of_ours_is_not_a_broken_pdf(codice, tmp_path, monkeypatch):
    rotto = tmp_path / "rotto.py"
    rotto.write_text(codice)
    monkeypatch.setattr(pdf, "FIGLIO", rotto)
    monkeypatch.setattr(pdf, "AVVIO_S", 1.0)
    with pytest.raises(pdf.PdfGuasto):
        await pdf.leggi(b"%PDF-1.7")


async def test_a_child_that_cannot_be_started_is_a_fault_of_ours(monkeypatch):
    async def no(*_a, **_k):
        raise OSError("no memory")
    monkeypatch.setattr(pdf.asyncio, "create_subprocess_exec", no)
    with pytest.raises(pdf.PdfGuasto):
        await pdf.leggi(b"%PDF-1.7")


async def test_a_grandchild_holding_the_pipe_does_not_stretch_the_time(tmp_path, monkeypatch):
    nipote = tmp_path / "nipote.py"
    nipote.write_text("import subprocess, sys, time\n"
                      "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'])\ntime.sleep(15)\n")
    monkeypatch.setattr(pdf, "FIGLIO", nipote)
    monkeypatch.setattr(pdf, "AVVIO_S", 1.0)
    async with asyncio.timeout(8):
        with pytest.raises(pdf.PdfGuasto):
            await pdf.leggi(b"%PDF-1.7")


async def test_long_text_is_cut_and_said(monkeypatch):
    monkeypatch.setattr(pdf, "MAX_TESTO", 200)
    doc = await pdf.leggi(a_mano(*[VERO + riga("more words of the report 12 34", 700)] * 6))
    assert doc.troncato and sum(len(p.testo) for p in doc.pagine) < 400 and len(doc.pagine) == 6


async def test_a_real_picture_is_a_jpeg():
    doc = await pdf.leggi(a_mano("q 500 0 0 700 40 40 cm /I1 Do Q\n"))
    assert Image.open(io.BytesIO(doc.pagine[0].immagine)).format == "JPEG"
