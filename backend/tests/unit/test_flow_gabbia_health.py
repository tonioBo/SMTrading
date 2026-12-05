"""The «Gabbia del Laboratorio» node of the river: its worker job and the «Laboratorio» health section."""

from smtrading.flow.health import gabbia_node


def _sections(job_status="ok", lab=None):
    return {"services": {"status": "ok", "heartbeat_age_s": 3,
                         "jobs": [{"name": "lab nightly", "status": job_status, "note": None}]},
            **({"lab": lab} if lab is not None else {})}


def test_regular():
    n = gabbia_node(_sections(lab={"status": "ok", "summary": "Segnali di 2 strategie calcolati",
                                   "reasons": []}))
    assert n["state"] == "ok" and "Segnali di 2 strategie" in n["reason"]


def test_cage_down_last_night_is_attention():
    n = gabbia_node(_sections(lab={"status": "attenzione", "summary": "x",
                                   "reasons": ["Laboratorio: gabbia ferma nella notte del 04/12"]}))
    assert n["state"] == "attenzione" and "gabbia ferma" in n["reason"]


def test_job_not_started():
    n = gabbia_node({"services": {"status": "ok", "heartbeat_age_s": 3, "jobs": []}})
    assert n["state"] == "sconosciuto" and "non avviato" in n["reason"]
