"""«Sensori del PC»: thresholds, the page's cards and verdict (pure), the job's place in «Salute del sistema»."""

import json
from pathlib import Path

import pytest

from smtrading.sensoripc import lettura, servizio, soglie

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "sensoripc" / "lhm_data.json"


@pytest.fixture(scope="module")
def sensori():
    return lettura.leggi(json.loads(FIXTURE.read_text(encoding="utf-8")))


@pytest.mark.parametrize("ruolo,valore,stato", [
    ("cpu_package", 79.9, "ok"), ("cpu_package", 80, "attenzione"), ("cpu_package", 89.9, "attenzione"),
    ("cpu_package", 90, "caldo"), ("gpu_core", 86.9, "attenzione"), ("gpu_core", 87, "caldo"),
    ("gpu_memoria", 89, "ok"), ("gpu_memoria", 90, "attenzione"), ("gpu_memoria", 100, "caldo"),
    ("disco", 59, "ok"), ("disco", 60, "attenzione"), ("disco", 70, "caldo"), ("scheda_madre", 59, "ok"),
    ("scheda_madre", 60, "attenzione"), ("scheda_madre", 127, None), ("scheda_madre", -55, None),
    ("disco", None, None), ("gpu_carico", 99, None), (None, 99, None),
])
def test_classifica(ruolo, valore, stato):
    assert soglie.classifica(ruolo, valore) == stato


def test_peggiore():
    assert soglie.peggiore([]) == "ok"
    assert soglie.peggiore([None, "ok", "attenzione"]) == "attenzione"
    assert soglie.peggiore(["caldo", "attenzione"]) == "caldo"


def test_cards_of_the_real_sample(sensori):
    cards = servizio.gruppi(sensori, set())
    assert [c["titolo"] for c in cards] == ["Processore", "Scheda video", "Scheda madre", "Dischi", "Ventole"]
    assert all(c["stato"] == "ok" for c in cards)
    gpu = cards[1]
    assert {s["ruolo"] for s in gpu["principali"]} >= {"gpu_core", "gpu_memoria", "gpu_ventola", "gpu_potenza"}
    assert "GPU Bus" in {s["nome"] for s in gpu["altri"]}
    disks = cards[3]
    assert [s["etichetta"] for s in disks["principali"] if s["ruolo"] == "disco"] == ["Disco 1", "Disco 2"]
    assert not any(s["etichetta"] in ("Ventola 5", "Ventola 6", "Ventola 7") for c in cards for s in c["principali"])


def _with(sensori, ruolo, **change):
    out = []
    for s in sensori:
        if s.ruolo == ruolo:
            s = lettura.Sensore.from_dict({**s.to_dict(), **change})
        out.append(s)
    return out


def test_hot_and_stopped_fan_make_the_verdict(sensori):
    cards = servizio.gruppi(_with(sensori, "gpu_core", valore=88.0), set())
    assert cards[1]["stato"] == "caldo" and cards[0]["stato"] == "ok"
    first_fan = next(s for s in sensori if s.ruolo == "ventola_case")
    stopped = [lettura.Sensore.from_dict({**s.to_dict(), "valore": 0.0}) if s.id == first_fan.id else s
               for s in sensori]
    assert servizio.gruppi(stopped, set())[4]["stato"] == "attenzione"


def test_key_values_leave_out_hidden_and_minor_sensors(sensori):
    valori = servizio.valori_chiave(sensori)
    assert "/lpc/nct6798d/0/fan/4" not in valori  # Fan #5, nothing connected
    assert valori["/gpu-nvidia/0/temperature/3"] == 46.0
    assert {s.ruolo for s in sensori if s.id in valori} <= set(servizio.CHIAVE)


def test_job_has_a_pass_interval_behind_the_gate():
    from smtrading.admin.system_health import GATED_JOBS, JOB_INTERVALS
    from smtrading.sensoripc.job import CHECK_S, JOB
    assert JOB_INTERVALS[JOB] == CHECK_S and JOB in GATED_JOBS


def test_history_is_averaged_per_bucket_at_the_bucket_last_reading():
    from datetime import UTC, datetime, timedelta

    t0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    rows = [(t0 + timedelta(minutes=m), {"/t": 60.0 + m, "/f": 1200}) for m in range(10)]
    rows.append((t0 + timedelta(minutes=10), None))
    got = servizio.storia_ridotta(rows, timedelta(minutes=5))
    assert got["/t"] == [[(t0 + timedelta(minutes=4)).isoformat(), 62.0],
                         [(t0 + timedelta(minutes=9)).isoformat(), 67.0]]
    assert [v for _, v in got["/f"]] == [1200, 1200]
    assert servizio.storia_ridotta([], timedelta(minutes=5)) == {}


def test_extremes_only_from_the_given_time():
    from datetime import UTC, datetime, timedelta

    t0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    rows = [(t0 - timedelta(hours=25), {"/t": 99.0}), (t0, {"/t": 61.0}), (t0 + timedelta(minutes=1), {"/t": 64.5}),
            (t0 + timedelta(minutes=2), {"/t": 58.0, "/x": "?"})]
    assert servizio.estremi(rows, t0 - timedelta(hours=24)) == {"/t": [58.0, 64.5]}


def test_periods_keep_the_charts_small():
    """At most ~360 points a sensor whatever the period (a reading a minute)."""
    for back, bucket in servizio.PERIODI.values():
        assert back / bucket <= 360
    assert servizio.PERIODO == "24h" and servizio.CHECK_MINUTES == 1
