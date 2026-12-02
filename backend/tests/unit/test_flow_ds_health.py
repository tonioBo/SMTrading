"""«Fonti dati» node health: from the data-source connectors (on/off, last health), the
names of the map; FRED without its key never makes the node look broken."""

from types import SimpleNamespace as C

from smtrading.flow.health import ds_node


def _c(name, enabled=True, health="unknown", error=None):
    return C(name=name, enabled=enabled, health_status=health, last_error=error)


def test_all_off_is_unknown():
    n = ds_node([_c("ecb", False), _c("fred", False)])
    assert n["state"] == "sconosciuto" and "disattivate" in n["reason"]


def test_never_read_is_unknown():
    assert ds_node([_c("ecb"), _c("forexfactory")])["state"] == "sconosciuto"


def test_ok_names_the_sources_read():
    n = ds_node([_c("ecb", health="ok"), _c("sec_edgar", health="ok"), _c("fred")])
    assert n["state"] == "ok"
    assert "BCE" in n["reason"] and "SEC EDGAR" in n["reason"] and "FRED" not in n["reason"]


def test_an_error_is_attention_with_the_source_name():
    n = ds_node([_c("ecb", health="ok"),
                 _c("forexfactory", health="error", error="HTTP 503")])
    assert n["state"] == "attenzione"
    assert n["reason"].startswith("ForexFactory") and "HTTP 503" in n["reason"]


def test_ignores_other_connectors():
    assert ds_node([_c("yahoo", health="error", error="x"), _c("ecb", health="ok")])["state"] == "ok"


def test_phase_two_and_three_sources_are_named():
    n = ds_node([_c("gdelt", health="error", error="HTTP 429"), _c("cftc", health="ok")])
    assert n["state"] == "attenzione" and n["reason"].startswith("GDELT")
    n = ds_node([_c("cftc", health="ok"), _c("feargreed", health="ok")])
    assert "CFTC" in n["reason"] and "alternative.me" in n["reason"]
