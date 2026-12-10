"""HTTP API of «voce» (port 8095, internal network only)."""

import asyncio
import json
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, field_validator

from . import mix

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("voce")

MAX_CARATTERI = int(os.environ.get("VOCE_MAX_CARATTERI", "12000"))
Tipo = Literal["apertura", "conti", "segnali", "notizie", "chiusura"]


class Segmento(BaseModel):
    tipo: Tipo
    testo: str | None = ""


class Episodio(BaseModel):
    edizione: Literal["usa", "ita"] = "usa"
    motore: str | None = None  # one of /salute's `motori`; None: the default (the first installed)
    seed: int | None = Field(default=None, ge=0, le=2**31 - 1)
    segmenti: list[Segmento] = Field(min_length=1, max_length=20)

    @field_validator("segmenti")
    @classmethod
    def _non_vuoti(cls, v: list[Segmento]) -> list[Segmento]:
        totale = sum(len(s.testo or "") for s in v)
        if totale > MAX_CARATTERI:
            raise ValueError(f"testo troppo lungo: {totale} caratteri (max {MAX_CARATTERI})")
        if not any((s.testo or "").strip() for s in v):
            raise ValueError("nessun segmento con testo")
        return v


class Parla(BaseModel):
    testo: str = Field(min_length=1, max_length=4000)
    motore: str | None = None


class Stato:
    tts = None
    errore: str | None = None


stato = Stato()
_lock = asyncio.Lock()


def _carica_tts() -> None:
    try:
        from .tts import KokoroTTS

        t0 = time.monotonic()
        stato.tts = KokoroTTS()
        log.info("model ready in %.1fs", time.monotonic() - t0)
    except Exception as e:  # noqa: BLE001
        stato.errore = repr(e)
        log.exception("model load failed")


def crea_app(tts=None) -> FastAPI:
    """tts: inject a fake for tests; None -> load Kokoro in the background at startup."""

    @asynccontextmanager
    async def _vita(_app: FastAPI):
        if tts is not None:
            stato.tts, stato.errore = tts, None
        elif stato.tts is None:
            threading.Thread(target=_carica_tts, daemon=True).start()
        yield

    app = FastAPI(title="voce", docs_url=None, redoc_url=None, lifespan=_vita)

    def _pronto(motore: str | None = None):
        """The engine asked for (only installed ones: today Kokoro; more engines plug in here)."""
        if stato.tts is None:
            raise HTTPException(503, stato.errore or "modello in caricamento")
        if motore is not None and motore != stato.tts.motore:
            raise HTTPException(422, f"motore non installato: {motore}")
        return stato.tts

    @app.get("/salute")
    async def salute():
        if stato.tts is None:
            return JSONResponse({"ok": False, "errore": stato.errore or "modello in caricamento"}, status_code=503)
        return {"ok": True, "voce": stato.tts.voce, "motore": stato.tts.motore,
                "motori": [{"motore": stato.tts.motore, "voce": stato.tts.voce}],
                # where the model runs: CUDAExecutionProvider (GPU) or CPUExecutionProvider, and why not the GPU
                "provider": getattr(stato.tts, "provider", None),
                "provider_nota": getattr(stato.tts, "provider_nota", None)}

    @app.post("/parla")
    async def parla(req: Parla):
        t = _pronto(req.motore)
        async with _lock:
            audio = await asyncio.to_thread(t.sintetizza, req.testo)
        if len(audio) == 0:
            raise HTTPException(422, "niente da leggere")
        return Response(mix.wav_bytes(audio, t.sr), media_type="audio/wav")

    @app.post("/episodio")
    async def episodio(req: Episodio):
        t = _pronto(req.motore)
        seed = req.seed if req.seed is not None else 0
        async with _lock:
            t0 = time.monotonic()

            def lavoro():
                seg = [(s.tipo, t.sintetizza(s.testo)) for s in req.segmenti if (s.testo or "").strip()]
                t_voce = time.monotonic() - t0
                mp3, durata, secondi = mix.episodio(seg, t.sr, req.edizione, seed)
                return mp3, durata, secondi, t_voce

            mp3, durata, secondi, t_voce = await asyncio.to_thread(lavoro)
            log.info("episode %s: %.1fs audio, tts %.1fs, total %.1fs", req.edizione, durata, t_voce,
                     time.monotonic() - t0)
        return Response(mp3, media_type="audio/mpeg", headers={
            "X-Durata-Secondi": f"{durata:.2f}",
            "X-Segmenti-Secondi": json.dumps(secondi),
            "X-Elaborazione-Secondi": f"{time.monotonic() - t0:.1f}",
        })

    return app


app = crea_app()
