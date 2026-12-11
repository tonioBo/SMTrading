"""LibreHardwareMonitor's `data.json` (its web server, GET /data.json) turned into a flat list of `Sensore`.

The document is a tree: root «Sensor» → the computer → the hardware (depth 2: «Intel Core i5-10400», «NVIDIA GeForce
RTX 5060 Ti», the motherboard, each disk …, with `HardwareId`) → groups («Temperatures», a Super I/O chip …) → the
sensor leaves (`Type`, `SensorId`, `Value`/`Min`/`Max` as text with their unit, e.g. «61.0 °C»).

Kept: temperatures, fans, fan controls, powers and loads, without the noise (per-thread loads, the GPU's D3D engines,
«Distance to TjMax», the disks' activity, network adapters). A fan header with nothing connected (0 RPM, max 0) and
its control are `nascosto`: kept for the alerts, never shown nor stored. A repeated `SensorId` (LHM gives «GPU
Memory» and «GPU Bus» the same) gets a «#2» suffix, so the id is unique in a reading."""

import re
from dataclasses import asdict, dataclass
from typing import Any

TIPI = ("Temperature", "Fan", "Control", "Power", "Load")

_NUM = re.compile(r"^\s*(-?[\d.,]+)\s*(.*)$")
_FAN_N = re.compile(r"#\s*(\d+)")


@dataclass(frozen=True)
class Sensore:
    id: str
    hardware: str
    hardware_id: str
    tipo_hw: str  # cpu | gpu | motherboard | storage | memory | other
    tipo: str  # one of TIPI
    nome: str
    etichetta: str
    unita: str
    valore: float | None
    minimo: float | None
    massimo: float | None
    ruolo: str | None = None
    nascosto: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Sensore":
        return cls(**{k: d.get(k) for k in cls.__dataclass_fields__ if k in d})


def numero(text: Any) -> tuple[float | None, str]:
    """(the leading number, the unit) of «61.0 °C»; (None, "") when there is no number."""
    if not isinstance(text, str):
        return None, ""
    m = _NUM.match(text)
    if not m:
        return None, ""
    raw, unit = m.group(1), m.group(2).strip()
    if "." in raw and "," in raw:
        raw = raw.replace(",", "")  # 1,234.5
    elif "," in raw:
        raw = raw.replace(",", ".")  # 80,8 (a comma-decimal locale)
    try:
        return float(raw), unit
    except ValueError:
        return None, ""


def tipo_hw(hardware_id: str) -> str | None:
    """The kind of a hardware node from its id; None for what is never read (network adapters)."""
    h = hardware_id.lower()
    if h.startswith("/nic"):
        return None
    if h.startswith(("/intelcpu", "/amdcpu", "/cpu")):
        return "cpu"
    if h.startswith("/gpu"):
        return "gpu"
    if h.startswith(("/motherboard", "/lpc", "/mainboard")):
        return "motherboard"
    if h.startswith(("/ssd", "/hdd", "/nvme", "/storage")):
        return "storage"
    if h.startswith(("/ram", "/vram", "/memory")):
        return "memory"
    return "other"


def _rumore(kind: str, tipo: str, nome: str) -> bool:
    if tipo == "Load" and ("Thread" in nome or nome.startswith("D3D")):
        return True
    if tipo == "Temperature" and "Distance to TjMax" in nome:
        return True
    if kind == "storage" and tipo == "Load" and nome != "Used Space":
        return True
    return kind == "memory" and tipo != "Load"


def _ruolo(kind: str, tipo: str, nome: str, hardware_id: str) -> str | None:
    if kind == "cpu":
        return {("Temperature", "CPU Package"): "cpu_package", ("Temperature", "Core (Tctl/Tdie)"): "cpu_package",
                ("Temperature", "Core Max"): "cpu_core_max", ("Power", "CPU Package"): "cpu_potenza",
                ("Load", "CPU Total"): "cpu_carico"}.get((tipo, nome))
    if kind == "gpu":
        if tipo == "Fan":
            return "gpu_ventola"
        if tipo == "Control" and "Fan" in nome:
            return "gpu_ventola_pct"
        return {("Temperature", "GPU Core"): "gpu_core", ("Temperature", "GPU Memory Junction"): "gpu_memoria",
                ("Temperature", "GPU Hot Spot"): "gpu_hotspot", ("Power", "GPU Package"): "gpu_potenza",
                ("Load", "GPU Core"): "gpu_carico"}.get((tipo, nome))
    if kind == "storage":
        return {"Temperature": "disco", "Load": "disco_spazio"}.get(tipo) if (
            tipo != "Load" or nome == "Used Space") else None
    if kind == "motherboard":
        return {"Temperature": "scheda_madre", "Fan": "ventola_case", "Control": "ventola_case_pct"}.get(tipo)
    if kind == "memory" and tipo == "Load" and hardware_id.lower().startswith("/ram"):
        return "ram_carico"
    return None


ETICHETTE = {
    "cpu_package": "Temperatura del processore", "cpu_core_max": "Core più caldo",
    "cpu_potenza": "Consumo del processore", "cpu_carico": "Carico del processore",
    "gpu_core": "Temperatura della scheda video", "gpu_memoria": "Memoria della scheda video",
    "gpu_hotspot": "Punto più caldo della scheda video", "gpu_potenza": "Consumo della scheda video",
    "gpu_carico": "Carico della scheda video", "gpu_ventola": "Ventola della scheda video",
    "gpu_ventola_pct": "Ventola della scheda video (%)", "ram_carico": "Memoria RAM usata",
}


def naturale(text: str) -> tuple:
    """A sort key reading the numbers in a text as numbers («Disco 2» before «Disco 10»)."""
    return tuple(int(p) if p.isdigit() else p for p in re.split(r"(\d+)", text))


def _numero_nome(nome: str) -> str | None:
    m = _FAN_N.search(nome)
    return m.group(1) if m else None


def leggi(data: Any) -> list[Sensore]:
    """Every kept sensor of the document, in its order; [] for a document that is not LHM's."""
    grezzi: list[dict[str, Any]] = []

    def walk(node: Any, depth: int, hw: dict[str, str] | None) -> None:
        if not isinstance(node, dict):
            return
        if depth == 2:
            hid = str(node.get("HardwareId") or "")
            kind = tipo_hw(hid) if hid else "other"
            if kind is None:
                return
            hw = {"hardware": str(node.get("Text") or ""), "hardware_id": hid, "tipo_hw": kind}
        tipo, sid = node.get("Type"), node.get("SensorId")
        if hw is not None and tipo in TIPI and isinstance(sid, str):
            nome = str(node.get("Text") or "")
            if not _rumore(hw["tipo_hw"], tipo, nome):
                valore, unita = numero(node.get("Value"))
                grezzi.append({**hw, "id": sid, "tipo": tipo, "nome": nome, "unita": unita, "valore": valore,
                               "minimo": numero(node.get("Min"))[0], "massimo": numero(node.get("Max"))[0]})
        children = node.get("Children")
        if isinstance(children, list):
            for child in children:
                walk(child, depth + 1, hw)

    walk(data, 0, None)

    seen: dict[str, int] = {}
    for g in grezzi:
        n = seen[g["id"]] = seen.get(g["id"], 0) + 1
        if n > 1:
            g["id"] = f"{g['id']}#{n}"
    hidden_fans = {(g["hardware_id"], g["nome"]) for g in grezzi
                   if g["tipo"] == "Fan" and (g["valore"] or 0) == 0 and (g["massimo"] or 0) == 0}
    disks = sorted({g["hardware_id"] for g in grezzi if g["tipo_hw"] == "storage"}, key=naturale)
    out: list[Sensore] = []
    for g in grezzi:
        ruolo = _ruolo(g["tipo_hw"], g["tipo"], g["nome"], g["hardware_id"])
        nascosto = g["tipo"] in ("Fan", "Control") and (g["hardware_id"], g["nome"]) in hidden_fans
        out.append(Sensore(**g, ruolo=ruolo, nascosto=nascosto, etichetta=_etichetta(g, ruolo, disks)))
    return out


def _etichetta(g: dict[str, Any], ruolo: str | None, disks: list[str]) -> str:
    if ruolo in ETICHETTE:
        return ETICHETTE[ruolo]
    if ruolo in ("disco", "disco_spazio"):
        n = disks.index(g["hardware_id"]) + 1
        return f"Disco {n}" if ruolo == "disco" else f"Disco {n}: spazio usato"
    if ruolo in ("ventola_case", "ventola_case_pct"):
        n = _numero_nome(g["nome"]) or "?"
        return f"Ventola {n}" if ruolo == "ventola_case" else f"Ventola {n} (%)"
    if ruolo == "scheda_madre":
        n = _numero_nome(g["nome"])
        return f"Sensore {n}" if n else g["nome"]
    return g["nome"]
