"""HTTP API of «voce» (port 8095: SMTrading's internal network; with the VoxCPM2 variant also published on
127.0.0.1:8095 for the PC's SMMesh node, docker-compose.voxcpm.yml).

- `/salute`, `/parla`, `/episodio`, `/libera`: SMTrading's own API (Kokoro, and VoxCPM2 when switched on).
- `/v1/models`, `/v1/audio/speech`, `/v1/unload`: the OpenAI-shaped adapter the SMMesh node calls (contract with
  SMMesh 0.5.0, 17/12): only VoxCPM2 («voxcpm2», never Kokoro); `/v1/audio/speech` answers `audio/wav`; extra body
  fields `segmenti`/`edizione`/`seed` make it read and mix a whole episode in one request (the WAV is the mixed
  episode before the loudness: `/codifica` makes the MP3). Errors in OpenAI's shape `{"error": {...}}`; under
  9.5 GB free on the card: 503 `vram_insufficient`.
- `/codifica`: a mixed episode's WAV -> the episode's MP3 (loudness, duration), on the CPU: SMTrading's backend
  sends here the voice B's WAV that came back through the bus."""

import asyncio
import json
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import mix

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("voce")

MAX_CARATTERI = int(os.environ.get("VOCE_MAX_CARATTERI", "12000"))
MAX_WAV_BYTES = 200 * 2**20  # /codifica: ~40 minutes of 16-bit mono at 44.1 kHz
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
        return _controlla_segmenti(v)


def _controlla_segmenti(v: list[Segmento]) -> list[Segmento]:
    totale = sum(len(s.testo or "") for s in v)
    if totale > MAX_CARATTERI:
        raise ValueError(f"testo troppo lungo: {totale} caratteri (max {MAX_CARATTERI})")
    if not any((s.testo or "").strip() for s in v):
        raise ValueError("nessun segmento con testo")
    return v


class Speech(BaseModel):
    """OpenAI's `POST /v1/audio/speech` (the SMMesh node's request), with SMTrading's extra fields: `segmenti` (the
    episode's script: read and mixed in one request), `edizione`, `seed`. Other extra fields are ignored."""

    model_config = ConfigDict(extra="allow")
    model: str
    input: str = ""
    voice: str | None = None
    response_format: str = "wav"
    edizione: Literal["usa", "ita"] = "usa"
    seed: int | None = Field(default=None, ge=0, le=2**31 - 1)
    segmenti: list[Segmento] | None = Field(default=None, min_length=1, max_length=20)

    @field_validator("segmenti")
    @classmethod
    def _segmenti(cls, v: list[Segmento] | None) -> list[Segmento] | None:
        return None if v is None else _controlla_segmenti(v)

    @model_validator(mode="after")
    def _testo(self) -> "Speech":
        if self.segmenti is None:
            if not self.input.strip():
                raise ValueError("niente da leggere")
            if len(self.input) > MAX_CARATTERI:
                raise ValueError(f"testo troppo lungo: {len(self.input)} caratteri (max {MAX_CARATTERI})")
        return self


def errore_openai(status: int, code: str, messaggio: str) -> JSONResponse:
    """An error in OpenAI's shape (what the SMMesh node reads: `error.code`)."""
    tipo = "server_error" if status >= 500 else "invalid_request_error"
    return JSONResponse({"error": {"message": messaggio, "type": tipo, "code": code}}, status_code=status)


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

    # -- the OpenAI-shaped adapter for the SMMesh node (contract 0.5.0, 17/12): VoxCPM2 only ------------------

    @app.get("/v1/models")
    async def modelli():
        data = [{"id": stato.voxcpm.motore, "object": "model"}] if stato.voxcpm is not None else []
        return {"object": "list", "data": data}

    @app.post("/v1/audio/speech")
    async def speech(req: Speech):
        t = stato.voxcpm
        if t is None or req.model != t.motore:
            return errore_openai(404, "model_not_found", f"modello {req.model!r} non servito qui")
        if req.response_format != "wav":
            return errore_openai(400, "unsupported_response_format", "solo response_format «wav»")
        from .voxcpm import SchedaPiena

        seed = req.seed if req.seed is not None else 0
        async with _lock:
            t0 = time.monotonic()

            def voce():
                try:
                    if req.segmenti is not None:  # one call: the voice of the first paragraph for the whole episode
                        pieni = [s for s in req.segmenti if (s.testo or "").strip()]
                        return list(zip([s.tipo for s in pieni], t.sintetizza_episodio([s.testo for s in pieni]),
                                        strict=True))
                    return t.sintetizza(req.input)
                finally:
                    t.libera()  # the card freed before the mix (CPU), whatever happens

            def lavoro():
                v = voce()
                if req.segmenti is None:
                    return mix.wav_bytes(v, t.sr), None
                pcm, secondi = mix.episodio_pcm(v, t.sr, req.edizione, seed)
                return mix.wav_bytes(mix.sotto_picco(pcm), mix.SR), secondi

            try:
                wav, secondi = await asyncio.to_thread(lavoro)
            except SchedaPiena as e:
                return errore_openai(503, "vram_insufficient", str(e))
            log.info("v1/audio/speech (%s, %s): %d bytes, %.1fs", t.motore,
                     "episodio" if secondi is not None else "testo", len(wav), time.monotonic() - t0)
        headers = {"X-Motore": t.motore, "X-Elaborazione-Secondi": f"{time.monotonic() - t0:.1f}"}
        if secondi is not None:
            headers["X-Segmenti-Secondi"] = json.dumps(secondi)
        return Response(wav, media_type="audio/wav", headers=headers)

    @app.post("/v1/unload")
    async def unload():
        """The node frees the card: VoxCPM2 out (as /libera); 200 also when it was not loaded."""
        if stato.voxcpm is not None:
            async with _lock:
                await asyncio.to_thread(stato.voxcpm.libera)
        return {"ok": True, "caricato": False}

    @app.post("/codifica")
    async def codifica(request: Request):
        """A mixed episode's WAV (the voice B back from the bus) -> the MP3 at -16 LUFS, on the CPU."""
        dati = await request.body()
        if len(dati) > MAX_WAV_BYTES:
            raise HTTPException(413, f"WAV troppo grande ({len(dati)} byte)")
        async with _lock:
            t0 = time.monotonic()
            try:
                mp3, durata = await asyncio.to_thread(mix.codifica, dati)
            except ValueError as e:
                raise HTTPException(422, str(e)) from None
        return Response(mp3, media_type="audio/mpeg", headers={
            "X-Durata-Secondi": f"{durata:.2f}", "X-Elaborazione-Secondi": f"{time.monotonic() - t0:.1f}"})

    return app


app = crea_app()
