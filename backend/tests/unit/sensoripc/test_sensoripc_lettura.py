"""«Sensori del PC»: LibreHardwareMonitor's `data.json` turned into a flat list of sensors (a real sample of 11/12,
network adapters and memory modules removed, the computer's name replaced)."""

import json
from pathlib import Path

import pytest

from smtrading.sensoripc import lettura

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "sensoripc" / "lhm_data.json"


@pytest.fixture(scope="module")
def sensori():
    return lettura.leggi(json.loads(FIXTURE.read_text(encoding="utf-8")))


def by_role(sensori, ruolo):
    return [s for s in sensori if s.ruolo == ruolo]


@pytest.mark.parametrize("text,value,unit", [
    ("61.0 °C", 61.0, "°C"), ("1033.5 B/s", 1033.5, "B/s"), ("1224 RPM", 1224.0, "RPM"), ("80,8 %", 80.8, "%"),
    ("-55.0 °C", -55.0, "°C"), ("", None, ""), (None, None, ""), ("n/a", None, ""), ("1,234.5 MHz", 1234.5, "MHz"),
])
def test_numero(text, value, unit):
    assert lettura.numero(text) == (value, unit)


def test_cpu_values_units_and_roles(sensori):
    pkg, = by_role(sensori, "cpu_package")
    assert (pkg.valore, pkg.minimo, pkg.massimo, pkg.unita) == (61.0, 56.0, 68.0, "°C")
    assert pkg.tipo == "Temperature" and pkg.tipo_hw == "cpu" and pkg.hardware == "Intel Core i5-10400"
    assert pkg.id == "/intelcpu/0/temperature/8" and pkg.etichetta == "Temperatura del processore"
    assert by_role(sensori, "cpu_core_max")[0].valore == 61.0
    assert by_role(sensori, "cpu_potenza")[0].valore == 33.9 and by_role(sensori, "cpu_potenza")[0].unita == "W"
    assert by_role(sensori, "cpu_carico")[0].valore == 68.5


def test_gpu_values(sensori):
    assert by_role(sensori, "gpu_core")[0].valore == 39.6
    assert by_role(sensori, "gpu_memoria")[0].valore == 46.0
    assert by_role(sensori, "gpu_potenza")[0].valore == 43.2
    assert by_role(sensori, "gpu_carico")[0].valore == 92.0
    fan, = by_role(sensori, "gpu_ventola")
    assert fan.valore == 998 and fan.unita == "RPM" and fan.tipo_hw == "gpu"
    assert by_role(sensori, "gpu_ventola_pct")[0].valore == 30.0


def test_kept_types_and_noise_left_out(sensori):
    assert {s.tipo for s in sensori} <= {"Temperature", "Fan", "Control", "Power", "Load"}
    names = {s.nome for s in sensori}
    assert not any("Thread" in n or n.startswith("D3D") or "Distance to TjMax" in n for n in names)
    assert "Read Activity" not in names and "Used Space" in names
    assert {s.tipo_hw for s in sensori} == {"cpu", "gpu", "motherboard", "storage", "memory"}


def test_sensor_ids_are_unique(sensori):
    """LHM gives «GPU Memory» and «GPU Bus» the same id: the second gets a suffix."""
    ids = [s.id for s in sensori]
    assert len(ids) == len(set(ids))
    bus = next(s for s in sensori if s.nome == "GPU Bus")
    assert bus.id == "/gpu-nvidia/0/load/3#2"


def test_unused_fan_headers_hidden_with_their_controls(sensori):
    fans = [s for s in sensori if s.tipo == "Fan" and s.tipo_hw == "motherboard"]
    hidden = sorted(s.nome for s in fans if s.nascosto)
    assert hidden == ["Fan #5", "Fan #6", "Fan #7"]
    visible = [s for s in fans if not s.nascosto]
    assert [s.etichetta for s in visible] == ["Ventola 1", "Ventola 2", "Ventola 3", "Ventola 4"]
    assert [s.valore for s in visible] == [1224, 1463, 1143, 1125]
    assert all(s.ruolo == "ventola_case" for s in visible)
    controls = {s.nome: s for s in sensori if s.tipo == "Control" and s.tipo_hw == "motherboard"}
    assert controls["Fan #5"].nascosto and not controls["Fan #1"].nascosto
    assert controls["Fan #2"].etichetta == "Ventola 2 (%)"


def test_a_spinning_fan_that_stopped_is_not_hidden():
    data = {"Text": "Sensor", "Children": [{"Text": "PC", "Children": [{
        "Text": "Board", "HardwareId": "/motherboard", "Children": [{"Text": "Fans", "Children": [
            {"Text": "Fan #2", "Type": "Fan", "SensorId": "/lpc/x/0/fan/1", "Value": "0 RPM", "Min": "0 RPM",
             "Max": "1500 RPM"}]}]}]}]}
    fan, = lettura.leggi(data)
    assert fan.valore == 0 and not fan.nascosto and fan.etichetta == "Ventola 2"


def test_disks_numbered_by_hardware_id(sensori):
    disks = by_role(sensori, "disco")
    assert [(d.hardware_id, d.etichetta, d.valore) for d in disks] == [
        ("/ssd/0", "Disco 1", 44.0), ("/ssd/2", "Disco 2", 43.0)]
    assert all(d.tipo_hw == "storage" for d in disks)


def test_motherboard_and_memory(sensori):
    mb = by_role(sensori, "scheda_madre")
    assert len(mb) == 6 and mb[0].etichetta == "Sensore 1" and mb[0].tipo_hw == "motherboard"
    assert mb[0].hardware == "ASUS PRIME Z490M-PLUS"
    ram, = by_role(sensori, "ram_carico")
    assert ram.tipo_hw == "memory" and ram.valore == 36.5


def test_roundtrip_dict(sensori):
    for s in sensori:
        assert lettura.Sensore.from_dict(s.to_dict()) == s


def test_bad_documents_give_no_sensors():
    assert lettura.leggi({}) == []
    assert lettura.leggi({"Children": "x"}) == []
    assert lettura.leggi([]) == []


def test_network_adapters_left_out():
    data = {"Text": "Sensor", "Children": [{"Text": "PC", "Children": [{
        "Text": "Ethernet", "HardwareId": "/nic/%7Bx%7D", "Children": [{"Text": "Load", "Children": [
            {"Text": "Network Utilization", "Type": "Load", "SensorId": "/nic/%7Bx%7D/load/1", "Value": "1.0 %"}]}]}]}]}
    assert lettura.leggi(data) == []
