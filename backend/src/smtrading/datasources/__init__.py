"""Free public data sources for the agents' read-only tools (spec 2026-12-01 «Nuove fonti
di dati gratuite»). Importing the package registers every source in `DATA_SOURCES`."""

from smtrading.datasources import (  # noqa: F401  (registration)
    cboe,
    cftc,
    ecb,
    eurostat,
    feargreed,
    finra,
    forexfactory,
    fred,
    gdelt,
    kalshi,
    polymarket,
    sec_edgar,
)
from smtrading.datasources.base import DATA_SOURCES

__all__ = ["DATA_SOURCES"]
