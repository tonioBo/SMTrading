from decimal import Decimal

from smtrading.brokers.base import BrokerAdapter
from smtrading.common.errors import ErrorCode, SMTError

ADAPTERS: dict[str, type[BrokerAdapter]] = {}


def register(cls: type[BrokerAdapter]) -> type[BrokerAdapter]:
    ADAPTERS[cls.kind] = cls
    return cls


def adapter_class(kind: str) -> type[BrokerAdapter]:
    _load()
    try:
        return ADAPTERS[kind]
    except KeyError:
        raise SMTError(ErrorCode.INVALID_ORDER, f"unknown broker kind {kind}") from None


def _load() -> None:
    from smtrading.brokers import (  # noqa: F401  (registers on import)
        alpaca_paper,
        etoro_demo,
        t212_demo,
    )
    from smtrading.brokers.live import alpaca_live, etoro_live, t212_live  # noqa: F401


def exact_step(link, instrument) -> Decimal | None:
    """`exact_position_step` of an enabled link's adapter for `instrument` (configuration
    only, no adapter opened); None without a link or for an unknown kind."""
    if link is None or not link.enabled:
        return None
    try:
        cls = adapter_class(link.kind)
    except SMTError:
        return None
    return cls.exact_position_step(instrument)
