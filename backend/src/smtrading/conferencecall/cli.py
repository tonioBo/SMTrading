"""The owner's manual path of uso n. 8 from the command line (`python -m smtrading.cli conference-call …`, run in
the worker's container so that a file copied there can be read):

    conference-call --simbolo ACME (--file AUDIO | --audio-url URL | --testo-url URL | --testo-file FILE)
                    [--periodo 2026-Q3] [--data AAAA-MM-GG]

- `--file`: an audio file, transcribed NOW by the speech-to-text server (`conferencecall.asr`; exit 1 when it is not
  configured or does not answer), the transcript queued for the summary;
- `--testo-file`: a transcript (text, HTML or PDF) read now and queued;
- `--audio-url` / `--testo-url`: queued as they are, the worker job downloads them.

The summary is made by the worker job when its switch is on and its model chosen. Prints one JSON line
{id, simbolo, nuova, stato}; exit 1 on an error (plain Italian on stderr)."""

import argparse
import json
from datetime import date
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading import smmesh
from smtrading.conferencecall import fonti, servizio
from smtrading.conferencecall import settings as cc
from smtrading.conferencecall.asr import AsrClient, AsrUnavailable


def add_parser(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("conference-call", help="queue a results conference call (uso n. 8: transcribed and "
                                               "summarised by the local model when its job is on)")
    p.add_argument("--simbolo", required=True)
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("--file", help="an audio file, transcribed now by the speech-to-text server")
    which.add_argument("--audio-url", dest="audio_url", help="https link to the call's audio")
    which.add_argument("--testo-url", dest="testo_url", help="https link to a transcript (HTML, text or PDF)")
    which.add_argument("--testo-file", dest="testo_file", help="a transcript file (text, HTML or PDF)")
    p.add_argument("--periodo", help="e.g. 2026-Q3")
    p.add_argument("--data", type=date.fromisoformat, help="the call's day, AAAA-MM-GG")


def _read(path: str, cap: int) -> bytes:
    f = Path(path)
    if not f.is_file():
        raise servizio.RichiestaNonValida(f"file non trovato: {path}")
    if f.stat().st_size > cap:
        raise servizio.RichiestaNonValida("file troppo grande")
    return f.read_bytes()


async def run(args: argparse.Namespace, sessionmaker: async_sessionmaker[AsyncSession],
              http: httpx.AsyncClient, redis: Any = None) -> tuple[int, str]:
    """(exit code, the JSON line or the error)."""
    kw: dict = {}
    try:
        if args.file:
            data = _read(args.file, fonti.MAX_AUDIO_BYTES)
            async with sessionmaker() as s:
                cfg = await cc.load_asr(s)
                mesh = await smmesh.load(s)
            kw = {"trascrizione_asr": await AsrClient(cfg, http, redis, mesh=mesh).trascrivi(data,
                                                                                              Path(args.file).name),
                  "modello_asr": cfg.model}
        elif args.testo_file:
            kw = {"testo": fonti.testo_da(_read(args.testo_file, fonti.MAX_TEXT_BYTES), "", args.testo_file)}
        elif args.audio_url:
            kw = {"audio_url": args.audio_url}
        else:
            kw = {"testo_url": args.testo_url}
        async with sessionmaker() as s:
            row, new = await servizio.richiedi(s, symbol=args.simbolo, fonte="manuale", periodo=args.periodo,
                                               data_call=args.data, richiesta_da="cli", **kw)
            await s.commit()
    except (servizio.RichiestaNonValida, fonti.FonteError, AsrUnavailable) as e:
        return 1, json.dumps({"errore": str(e)}, ensure_ascii=False)
    return 0, json.dumps({"id": row.id, "simbolo": row.symbol, "nuova": new, "stato": row.stato,
                          "trascritta": row.trascrizione is not None}, ensure_ascii=False)
