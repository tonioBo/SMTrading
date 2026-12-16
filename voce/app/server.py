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
    voxcpm = None  # VoxCPM2 «voce B» (app.voxcpm), only when installed and switched on (VOCE_VOXCPM=1)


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


def _crea_voxcpm():
    """VoxCPM2 when VOCE_VOXCPM=1 (image VARIANTE=voxcpm): the engine object only, the model loads per episode."""
    if os.environ.get("VOCE_VOXCPM", "0").strip() != "1":
        return None
    from .voxcpm import VoxCPMTTS

    return VoxCPMTTS()


def crea_app(tts=None, voxcpm=None) -> FastAPI:
    """tts: inject a fake for tests; None -> load Kokoro in the background at startup.
    voxcpm: inject a fake VoxCPM2 for tests; None -> VOCE_VOXCPM decides (off: Kokoro alone, as before)."""

    @asynccontextmanager
    async def _vita(_app: FastAPI):
        if tts is not None:
            stato.tts, stato.errore = tts, None
        elif stato.tts is None:
            threading.Thread(target=_carica_tts, daemon=True).start()
        stato.voxcpm = voxcpm if voxcpm is not None else _crea_voxcpm()
        yield

    app = FastAPI(title="voce", docs_url=None, redoc_url=None, lifespan=_vita)

    def _pronto(motore: str | None = None):
        """The engine asked for (only installed ones: Kokoro, and VoxCPM2 when switched on)."""
        if stato.voxcpm is not None and motore == stato.voxcpm.motore:
            return stato.voxcpm
        if stato.tts is None:
            raise HTTPException(503, stato.errore or "modello in caricamento")
        if motore is not None and motore != stato.tts.motore:
            raise HTTPException(422, f"motore non installato: {motore}")
        return stato.tts

    @app.get("/salute")
    async def salute():
        if stato.tts is None:
            return JSONResponse({"ok": False, "errore": stato.errore or "modello in caricamento"}, status_code=503)
        motori = [{"motore": stato.tts.motore, "voce": stato.tts.voce}]
        if stato.voxcpm is not None:
            motori.append({"motore": stato.voxcpm.motore, "voce": stato.voxcpm.voce,
                           "caricato": stato.voxcpm.caricato})
        return {"ok": True, "voce": stato.tts.voce, "motore": stato.tts.motore, "motori": motori,
                # where the model runs: CUDAExecutionProvider (GPU) or CPUExecutionProvider, and why not the GPU
                "provider": getattr(stato.tts, "provider", None),
                "provider_nota": getattr(stato.tts, "provider_nota", None)}

    def _scheda(t, lavoro):
        """VoxCPM2's work: the card freed at the end, whatever happens; SchedaPiena is a 503."""
        if t is not stato.voxcpm:
            return lavoro()
        from .voxcpm import SchedaPiena

        try:
            return lavoro()
        except SchedaPiena as e:
            raise HTTPException(503, str(e)) from None
        finally:
            t.libera()

    @app.post("/parla")
    async def parla(req: Parla):
        t = _pronto(req.motore)
        async with _lock:
            audio = await asyncio.to_thread(_scheda, t, lambda: t.sintetizza(req.testo))
        if len(audio) == 0:
            raise HTTPException(422, "niente da leggere")
        return Response(mix.wav_bytes(audio, t.sr), media_type="audio/wav")

    @app.post("/episodio")
    async def episodio(req: Episodio):
        t = _pronto(req.motore)
        seed = req.seed if req.seed is not None else 0
        async with _lock:
            t0 = time.monotonic()

            def voci():
                pieni = [s for s in req.segmenti if (s.testo or "").strip()]
                if t is stato.voxcpm:  # one call: the voice of the first paragraph for the whole episode
                    return list(zip([s.tipo for s in pieni], t.sintetizza_episodio([s.testo for s in pieni]),
                                    strict=True))
                return [(s.tipo, t.sintetizza(s.testo)) for s in pieni]

            def lavoro():
                seg = _scheda(t, voci)
                t_voce = time.monotonic() - t0
                mp3, durata, secondi = mix.episodio(seg, t.sr, req.edizione, seed)
                return mp3, durata, secondi, t_voce

            mp3, durata, secondi, t_voce = await asyncio.to_thread(lavoro)
            log.info("episode %s (%s): %.1fs audio, tts %.1fs, total %.1fs", req.edizione, t.motore, durata, t_voce,
                     time.monotonic() - t0)
        return Response(mp3, media_type="audio/mpeg", headers={
            "X-Durata-Secondi": f"{durata:.2f}",
            "X-Segmenti-Secondi": json.dumps(secondi),
            "X-Elaborazione-Secondi": f"{time.monotonic() - t0:.1f}",
            "X-Motore": t.motore,
        })

    @app.post("/libera")
    async def libera():
        """VoxCPM2 out of the card (it is freed after every episode anyway): for an operator, or after a crash."""
        if stato.voxcpm is not None:
            async with _lock:
                await asyncio.to_thread(stato.voxcpm.libera)
        return {"ok": True, "caricato": bool(stato.voxcpm is not None and stato.voxcpm.caricato)}

    return app


app = crea_app()
