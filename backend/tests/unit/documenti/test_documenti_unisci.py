"""Revision of 19/12, point 1: joining a PDF's text to its press release never holds the worker's loop (the synthetic
stops are checked there every 0.5-2 s)."""

import asyncio
import time

from smtrading.documenti import job, pdf


def allegato(*testi: str) -> job.Allegato:
    return job.Allegato("https://x.it/a.pdf", pdf.Pdf(len(testi), [pdf.Pagina(i, t) for i, t in enumerate(testi, 1)]))


async def ritardo(f) -> tuple[float, float]:
    """(the longest stop of the loop while `f` runs, seconds it took)."""
    peggio, fine = 0.0, False

    async def battito():
        nonlocal peggio
        while not fine:
            t = time.perf_counter()
            await asyncio.sleep(0.005)
            peggio = max(peggio, time.perf_counter() - t - 0.005)
    b = asyncio.create_task(battito())
    await asyncio.sleep(0.02)
    t0 = time.perf_counter()
    await f()
    durata = time.perf_counter() - t0
    fine = True
    await b
    return peggio, durata


async def test_hostile_pdf_and_press_release_do_not_stop_the_loop():
    comunicato = "parole sempre diverse e numeri 12,5 " * 28_000  # 1 MB
    ostile = "\n".join(f"riga corta numero {i}" for i in range(900))[:20_000]
    peggio, durata = await ritardo(lambda: job.contenuto(comunicato, [allegato(*[ostile] * 80)]))
    print(f"ritardo {peggio:.3f} s, durata {durata:.2f} s")
    assert peggio < 0.25 and durata < 8


async def test_text_of_the_pdfs_has_a_ceiling_and_says_so():
    a, b = allegato("parola 1 " * 3000, "parola 2 " * 12_000), allegato("parola 3 " * 3000)
    c = await job.contenuto("comunicato", [a, b])
    assert len(c.testo) <= pdf.MAX_TESTO + 100
    assert a.dto()["testo_troncato"] is True and b.dto()["testo_troncato"] is True


async def test_lines_already_in_the_press_release_are_not_repeated_however_they_wrap():
    c = await job.contenuto("<p>Net debt at the end of September was 865 million euro, down from 939 million.</p>",
                            [allegato("Net debt at the end of September\nwas 865 million euro, down from 939 million.\n"
                                      "The dividend is 0.90 euro per share for this year.")])
    assert c.testo.count("865") == 1 and "0.90 euro" in c.testo
