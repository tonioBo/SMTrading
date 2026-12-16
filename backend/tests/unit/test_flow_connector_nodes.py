"""The connectors on the «Fiume dei flussi» (01/12): each enabled connector a small node
around its hub (providers around «Prezzi», data sources around «Fonti dati»), its link to
the hub, what it gives, and its health in plain Italian."""

from datetime import UTC, datetime
from types import SimpleNamespace as C

from smtrading.datasources import DATA_SOURCES
from smtrading.flow.health import connector_node
from smtrading.flow.map import (
    CAPABILITY_IT,
    DATA_SOURCE_LABELS,
    PRICE_SOURCE_LABELS,
    connector_description,
    connector_hub,
    connector_key,
    connector_label,
    link_key,
    served_label,
)
from smtrading.marketdata.registry import PROVIDERS
from smtrading.marketdata.types import Capability

TZ = "Europe/Rome"


def test_hubs_labels_and_keys():
    assert connector_key("yahoo") == "conn:yahoo"
    assert connector_hub("yahoo") == "px" and connector_hub("rssnews") == "px"
    assert all(connector_hub(n) == "ds" for n in DATA_SOURCES if n not in ("local_llm", "smmesh"))
    assert connector_hub("smmesh") == "gpu" and connector_label("smmesh") == "SMMesh (bus della scheda)"
    assert connector_hub("local_llm") == "gpu" and connector_label("local_llm") == "Modello locale"
    assert connector_label("twelvedata") == "Twelve Data"
    assert connector_label("sec_edgar") == "SEC EDGAR"
    assert connector_label("ignoto") == "ignoto"


def test_every_connector_has_a_name():
    assert set(PROVIDERS) <= set(PRICE_SOURCE_LABELS)
    assert set(DATA_SOURCES) <= set(DATA_SOURCE_LABELS)


def test_what_a_connector_gives():
    assert all(c.value in CAPABILITY_IT for c in Capability)
    d = connector_description("frankfurter")
    assert d.startswith("Dà ") and "cambi" in d
    assert connector_description("fred") == DATA_SOURCES["fred"].description
    for name in [*PROVIDERS, *DATA_SOURCES]:
        assert connector_description(name)


def test_pulse_labels():
    assert served_label("quote") == "prezzi" and served_label("bars") == "barre"
    assert served_label("read") == "lettura" and served_label("altro") == "altro"


def test_the_link_runs_connector_to_hub():
    assert link_key("conn:yahoo", "px") == "conn:yahoo|px"
    assert link_key("px", "conn:yahoo") == "conn:yahoo|px"
    assert link_key("conn:fred", "ds") == "conn:fred|ds"


def _c(health, error=None, checked=None, name="yahoo"):
    return C(name=name, health_status=health, last_error=error, last_checked_at=checked)


def test_health_of_a_connector():
    at = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
    n = connector_node(_c("ok", checked=at), TZ)
    assert n["state"] == "ok" and "Yahoo" in n["reason"] and "01/12 10:30" in n["reason"]
    n = connector_node(_c("error", "HTTP 503", at), TZ)
    assert n["state"] == "errore" and "HTTP 503" in n["reason"]
    n = connector_node(_c("limited", "HTTP 429"), TZ)
    assert n["state"] == "attenzione" and "quota esaurita" in n["reason"]
    assert connector_node(_c("unknown"), TZ)["state"] == "sconosciuto"


def test_a_stored_error_is_masked():
    n = connector_node(_c("error", "GET https://x.test/a?apikey=SECRET123 failed"), TZ)
    assert "SECRET123" not in n["reason"]
