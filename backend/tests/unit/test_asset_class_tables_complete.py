"""Every per-asset-class table knows every class (us_option included, spec opzioni §3)."""

from decimal import Decimal

from smtrading.fees.broker_presets import CLASS_LABELS
from smtrading.instruments import discovery
from smtrading.instruments.models import AssetClass
from smtrading.risk.settings import DEFAULT_SPREAD_BPS, DEFAULT_STALE_QUOTE_S


def test_every_per_class_table_has_us_option():
    classes = {ac.value for ac in AssetClass}
    assert "us_option" in classes
    assert set(DEFAULT_STALE_QUOTE_S) == classes
    assert set(DEFAULT_SPREAD_BPS) == classes
    assert set(CLASS_LABELS) == classes
    for ac in AssetClass:
        discovery.sizes(ac, "USD")  # never a KeyError
    assert DEFAULT_STALE_QUOTE_S["us_option"] == 900
    assert DEFAULT_SPREAD_BPS["us_option"] == 0
    assert discovery.sizes(AssetClass.us_option, "USD") == (Decimal(100), Decimal("0.01"), False)
    assert CLASS_LABELS["us_option"] == "Opzioni USA"


def test_occ_symbols_classified_as_options():
    shape = discovery.classify_symbol("AAPL250117C00150000")
    assert shape.asset_class == AssetClass.us_option and shape.currency == "USD"
    assert discovery.classify_symbol("AAPL").asset_class == AssetClass.us_equity
