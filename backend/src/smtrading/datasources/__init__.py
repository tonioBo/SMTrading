"""Free public data sources for the agents' read-only tools (spec 2026-12-01 «Nuove fonti
di dati gratuite»). Importing the package registers every source in `DATA_SOURCES`."""

from smtrading import smmesh as _smmesh  # noqa: F401  (registration: the GPU's bus, born off)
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
from smtrading.newsllm import client as _local_llm  # noqa: F401  (registration: the local model)
from smtrading.umore import fonti as _social  # noqa: F401  (registration: the social sources, born off)

__all__ = ["DATA_SOURCES"]
