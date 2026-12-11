"""Il servizio di previsione di SMTrading (PC di casa, scheda NVIDIA): modelli pre-addestrati di serie storiche
(Chronos-Bolt, Chronos-2, TimesFM 2.5) per il «banco di prova» (smtrading.banco, uso «previsione») e, più avanti,
per i lavori che li sceglieranno.

    GET  /salute   → {ok, dispositivo, caricato, modelli: [{modello, descrizione, scaricato}], non_serviti}
    POST /prevedi  {modello, serie: [chiusure, la più vecchia prima], orizzonte}
                   → {modello, previsione: [orizzonte valori, la mediana], secondi}
                   404 {errore} per un modello che non serve (sconosciuto, o in NON_SERVITI con il motivo),
                   422 per una richiesta sbagliata, 503 {errore} se il modello non si scarica o non si carica.

Come llama-swap: un modello alla volta sulla scheda (chiederne un altro libera il primo), caricato alla prima
richiesta e liberato dopo TTL_S secondi senza richieste. I pesi si scaricano da Hugging Face alla prima richiesta (o
prima, con `--scarica`) a una revisione fissa, e se ne controllano dimensione e SHA-256 prima di usarli.

Avvio (install.ps1 lo registra all'accesso): `python servizio.py --servi` (127.0.0.1:8093, log in servizio.log).
Altro: `--scarica` scarica e verifica tutti i modelli; `--prova` li carica uno per uno e prevede una serie finta.
Le librerie pesanti (torch, chronos, timesfm, huggingface_hub) si importano solo quando servono: il modulo si prova
senza (backend/tests/unit/banco/test_previsione_servizio.py, con un modello finto)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import gc
import hashlib
import logging
import math
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

HOST = "127.0.0.1"
PORTA = 8093
TTL_S = 600.0
MAX_SERIE = 8192
MAX_ORIZZONTE = 256
FILE_CONFIG = "config.json"
FILE_PESI = "model.safetensors"
CARTELLA = Path(os.environ.get("SMT_PREVISIONE_MODELLI") or Path(__file__).resolve().parent / "modelli")
log = logging.getLogger("previsione")


@dataclass(frozen=True)
class Spec:
    famiglia: str  # "chronos" (Chronos-Bolt e Chronos-2, stessa libreria) o "timesfm"
    repo: str
    revisione: str  # il commit di Hugging Face: sempre gli stessi file
    byte: int  # dimensione di model.safetensors
    sha256: str  # SHA-256 di model.safetensors (l'oggetto LFS di Hugging Face)
    descrizione: str


# I modelli serviti, con i nomi del banco (smtrading.banco.usi.PREVISIONE). Licenza Apache 2.0 per tutti.
MODELLI: dict[str, Spec] = {
    "chronos-bolt-small": Spec("chronos", "amazon/chronos-bolt-small", "772f3d25d38aec6d914c8949dab4462e2d46f5d8",
                               190888824, "06a6a19bbe74bc10a9cd193bd4bf2bf638ae07f7e0d51653ae7ab8ea968a21dd",
                               "Chronos-Bolt small (48M, 0,2 GB)"),
    "chronos-bolt-base": Spec("chronos", "amazon/chronos-bolt-base", "5d9f166d69f47aef3401367a7b842e78fe97b121",
                              821203576, "31f875483a3215bc6880a0837ea608a13ce55f88ad90538c3cdd0b29aeb60b36",
                              "Chronos-Bolt base (205M, 0,8 GB)"),
    "chronos-2": Spec("chronos", "amazon/chronos-2", "29ec3766d36d6f73f0696f85560a422f50e8498c",
                      477930472, "ddcda3c7508bf2528087723e98a20707cc04b7f370ae275a9fd88078ddba4f42",
                      "Chronos-2 (120M, 0,5 GB)"),
    "timesfm-2.5-200m": Spec("timesfm", "google/timesfm-2.5-200m-pytorch", "1d952420fba87f3c6dee4f240de0f1a0fbc790e3",
                             925181104, "2f776efe6245e42b24bc4153ffdf61810140210e4bd3b01fb21f7aa779ab6ce8",
                             "TimesFM 2.5 (200M, 0,9 GB)"),
}
NON_SERVITI: dict[str, str] = {
    "moirai-2.0-r-small": "Moirai 2.0 ha una licenza non commerciale (CC BY-NC 4.0) e la sua libreria (uni2ts) vuole "
                          "torch < 2.5, che non ha il codice per la RTX 5060 Ti",
}

Previsore = Callable[[list[float], int], list[float]]
Caricatore = Callable[[Spec, Path], Previsore]
Scaricatore = Callable[[Spec, Path], Path]


class ErroreModello(Exception):
    """Il modello non si scarica, non passa il controllo o non si carica: 503 con il motivo."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for blocco in iter(lambda: f.read(1 << 20), b""):
            h.update(blocco)
    return h.hexdigest()


def cartella_di(spec: Spec, base: Path) -> Path:
    return base / spec.repo.replace("/", "--") / spec.revisione


def verifica(cartella: Path, spec: Spec, completa: bool = True) -> str | None:
    """None se i pesi in `cartella` sono quelli attesi, altrimenti il perché. Lo SHA-256 (qualche secondo) si calcola
    una volta: poi lo ricorda il file `.verificato` accanto."""
    pesi = cartella / FILE_PESI
    if not pesi.is_file() or not (cartella / FILE_CONFIG).is_file():
        return "non scaricato"
    if pesi.stat().st_size != spec.byte:
        return f"{FILE_PESI} è di {pesi.stat().st_size} byte invece di {spec.byte}"
    segno = cartella / ".verificato"
    if not completa or (segno.is_file() and segno.read_text(encoding="utf-8").strip() == spec.sha256):
        return None
    if sha256_file(pesi) != spec.sha256:
        return f"{FILE_PESI} ha uno SHA-256 diverso da quello di Hugging Face"
    segno.write_text(spec.sha256, encoding="utf-8")
    return None


def _hf_download(spec: Spec, cartella: Path) -> None:
    from huggingface_hub import hf_hub_download

    for nome in (FILE_CONFIG, FILE_PESI):
        hf_hub_download(repo_id=spec.repo, filename=nome, revision=spec.revisione, local_dir=str(cartella))


def scarica(spec: Spec, base: Path, download: Callable[[Spec, Path], None] = _hf_download) -> Path:
    """La cartella con i pesi verificati di `spec`, scaricati se mancano. Pesi sbagliati: cancellati, ErroreModello."""
    cartella = cartella_di(spec, base)
    if verifica(cartella, spec) is None:
        return cartella
    cartella.mkdir(parents=True, exist_ok=True)
    log.info("scarico %s@%s", spec.repo, spec.revisione[:12])
    try:
        download(spec, cartella)
    except Exception as e:  # noqa: BLE001 — rete, Hugging Face, disco: il motivo va al chiamante
        raise ErroreModello(f"download di {spec.repo} non riuscito ({type(e).__name__}: {e})") from None
    perche = verifica(cartella, spec)
    if perche:
        shutil.rmtree(cartella, ignore_errors=True)
        raise ErroreModello(f"{spec.repo}: {perche}; file cancellati")
    return cartella


def dispositivo_vero() -> str:
    import torch

    return torch.cuda.get_device_name(0) if torch.cuda.is_available() else "cpu"


def carica_vero(spec: Spec, cartella: Path) -> Previsore:
    """Il modello vero sulla scheda (sul processore se CUDA manca): una funzione (serie, orizzonte) → mediana."""
    import numpy as np
    import torch

    dev = "cuda" if torch.cuda.is_available() else "cpu"
    if spec.famiglia == "chronos":
        from chronos import BaseChronosPipeline

        pipe = BaseChronosPipeline.from_pretrained(str(cartella), device_map=dev)

        def prevedi_chronos(serie: list[float], orizzonte: int) -> list[float]:
            q, _ = pipe.predict_quantiles([torch.tensor(serie, dtype=torch.float32)], prediction_length=orizzonte,
                                          quantile_levels=[0.5])
            # Bolt: un tensore (serie, orizzonte, quantili); Chronos-2: una lista di (variabili, orizzonte, quantili)
            return np.asarray(q[0][..., 0].float().cpu()).reshape(-1).tolist()

        return prevedi_chronos
    if spec.famiglia == "timesfm":
        import timesfm

        model = timesfm.TimesFM_2p5_200M_torch.from_pretrained(str(cartella), torch_compile=False)
        model.compile(timesfm.ForecastConfig(max_context=1024, max_horizon=MAX_ORIZZONTE, normalize_inputs=True,
                                             use_continuous_quantile_head=True, force_flip_invariance=True,
                                             infer_is_positive=True, fix_quantile_crossing=True))

        def prevedi_timesfm(serie: list[float], orizzonte: int) -> list[float]:
            punti, _ = model.forecast(horizon=orizzonte, inputs=[np.asarray(serie, dtype=np.float32)])
            return np.asarray(punti[0]).reshape(-1)[:orizzonte].tolist()

        return prevedi_timesfm
    raise ErroreModello(f"famiglia sconosciuta: {spec.famiglia}")


class Gestore:
    """Un modello alla volta: caricato alla prima richiesta, liberato da un altro o dopo `ttl_s` senza richieste."""

    def __init__(self, caricatore: Caricatore = carica_vero, base: Path = CARTELLA, ttl_s: float = TTL_S,
                 scaricatore: Scaricatore = scarica, dispositivo: Callable[[], str] = dispositivo_vero,
                 orologio: Callable[[], float] = time.monotonic):
        self.caricatore, self.base, self.ttl_s = caricatore, base, ttl_s
        self.scaricatore, self._dispositivo, self.orologio = scaricatore, dispositivo, orologio
        self.lock = threading.Lock()
        self.nome: str | None = None
        self.previsore: Previsore | None = None
        self.ultimo = 0.0
        self._dev: str | None = None

    def dispositivo(self) -> str:
        if self._dev is None:
            try:
                self._dev = self._dispositivo()
            except Exception as e:  # noqa: BLE001 — torch assente o rotto: lo dice /salute
                return f"sconosciuto ({type(e).__name__})"
        return self._dev

    def prevedi(self, nome: str, serie: list[float], orizzonte: int) -> list[float]:
        with self.lock:
            if self.nome != nome:
                self._libera()
                spec = MODELLI[nome]
                cartella = self.scaricatore(spec, self.base)
                t0 = time.monotonic()
                try:
                    self.previsore = self.caricatore(spec, cartella)
                except ErroreModello:
                    raise
                except Exception as e:  # noqa: BLE001 — CUDA, file, librerie: 503 con il motivo
                    raise ErroreModello(f"{nome} non si carica ({type(e).__name__}: {e})") from None
                self.nome = nome
                log.info("caricato %s in %.1f s", nome, time.monotonic() - t0)
            out = [float(x) for x in self.previsore(serie, orizzonte)]
            self.ultimo = self.orologio()
        if len(out) != orizzonte or not all(math.isfinite(x) for x in out):
            raise ErroreModello(f"{nome}: previsione non valida ({len(out)} valori invece di {orizzonte})")
        return out

    def libera_se_inattivo(self) -> bool:
        with self.lock:
            if self.nome is not None and self.orologio() - self.ultimo >= self.ttl_s:
                log.info("libero %s dopo %.0f s senza richieste", self.nome, self.ttl_s)
                self._libera()
                return True
        return False

    def _libera(self) -> None:
        self.nome, self.previsore = None, None
        gc.collect()
        torch = sys.modules.get("torch")  # solo se un modello vero l'ha importato
        if torch is not None and torch.cuda.is_available():
            torch.cuda.empty_cache()


Valore = Annotated[float, Field(allow_inf_nan=False)]


class Richiesta(BaseModel):
    modello: str
    serie: list[Valore] = Field(min_length=2, max_length=MAX_SERIE)
    orizzonte: int = Field(ge=1, le=MAX_ORIZZONTE)


def crea_app(gestore: Gestore | None = None, intervallo_s: float = 30.0) -> FastAPI:
    g = gestore or Gestore()

    @contextlib.asynccontextmanager
    async def ciclo(_app: FastAPI):
        async def guardia() -> None:
            while True:
                await asyncio.sleep(intervallo_s)
                await asyncio.to_thread(g.libera_se_inattivo)

        task = asyncio.create_task(guardia())
        try:
            yield
        finally:
            task.cancel()

    app = FastAPI(title="SMTrading previsione", lifespan=ciclo, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.gestore = g

    @app.get("/salute")
    async def salute() -> dict[str, Any]:
        modelli = [{"modello": n, "descrizione": s.descrizione,
                    "scaricato": verifica(cartella_di(s, g.base), s, completa=False) is None}
                   for n, s in MODELLI.items()]
        return {"ok": True, "dispositivo": await asyncio.to_thread(g.dispositivo), "caricato": g.nome,
                "modelli": modelli, "non_serviti": NON_SERVITI}

    @app.post("/prevedi")
    async def prevedi(r: Richiesta) -> JSONResponse:
        if r.modello in NON_SERVITI:
            return JSONResponse({"errore": f"modello non servito: {NON_SERVITI[r.modello]}"}, status_code=404)
        if r.modello not in MODELLI:
            return JSONResponse({"errore": f"modello sconosciuto: {r.modello} (ci sono: {', '.join(MODELLI)})"},
                                status_code=404)
        t0 = time.monotonic()
        try:
            out = await asyncio.to_thread(g.prevedi, r.modello, list(r.serie), r.orizzonte)
        except ErroreModello as e:
            log.warning("%s: %s", r.modello, e)
            return JSONResponse({"errore": str(e)}, status_code=503)
        except Exception as e:
            log.exception("%s: errore", r.modello)
            return JSONResponse({"errore": f"{type(e).__name__}: {e}"}, status_code=500)
        return JSONResponse({"modello": r.modello, "previsione": out, "secondi": round(time.monotonic() - t0, 3)})

    return app


app = crea_app()


def _log_su_file(path: Path) -> None:
    from logging.handlers import RotatingFileHandler

    h = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    for nome in ("previsione", "uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(nome)
        lg.handlers, lg.propagate = [h], False
        lg.setLevel(logging.INFO)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Servizio di previsione di SMTrading")
    azione = p.add_mutually_exclusive_group(required=True)
    azione.add_argument("--servi", action="store_true", help=f"ascolta su {HOST}:{PORTA} (log in servizio.log)")
    azione.add_argument("--scarica", action="store_true", help="scarica e verifica tutti i modelli")
    azione.add_argument("--prova", action="store_true", help="carica ogni modello e prevede una serie finta")
    p.add_argument("--porta", type=int, default=PORTA)
    a = p.parse_args(argv)
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    if a.servi:
        import uvicorn

        _log_su_file(Path(__file__).resolve().parent / "servizio.log")
        uvicorn.run(app, host=HOST, port=a.porta, log_config=None, access_log=False)
        return 0
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    errori = 0
    g = Gestore()
    for nome, spec in MODELLI.items():
        try:
            if a.scarica:
                scarica(spec, CARTELLA)
                print(f"ok: {nome} ({spec.descrizione}) scaricato e verificato")
            else:
                serie = [100 + 0.1 * i + math.sin(i / 3) for i in range(300)]
                t0 = time.monotonic()
                out = g.prevedi(nome, serie, 5)
                print(f"ok: {nome} su {g.dispositivo()}: {[round(x, 2) for x in out]} in "
                      f"{time.monotonic() - t0:.1f} s (caricamento compreso)")
        except ErroreModello as e:
            errori += 1
            print(f"ERRORE: {nome}: {e}")
    return 1 if errori else 0


if __name__ == "__main__":
    sys.exit(main())
