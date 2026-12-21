from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from flightfinder.config import Config
from flightfinder.models import Offer

NOW = datetime(2027, 1, 5, 9, 0, tzinfo=UTC)
TODAY = NOW.date()


@pytest.fixture
def config() -> Config:
    return Config()


def make_offer(
    origin="MAN", dest="MAD", price=100.0, days_out=30, nights=5, transfers=0, **kw
) -> Offer:
    depart = TODAY + timedelta(days=days_out)
    return Offer(
        origin=origin,
        destination=dest,
        depart_date=kw.pop("depart", depart),
        return_date=kw.pop("ret", depart + timedelta(days=nights)),
        price_pp=price,
        currency="GBP",
        transfers=transfers,
        return_transfers=transfers,
        link="https://www.aviasales.com/search/x",
        **kw,
    )


@pytest.fixture
def offer() -> Offer:
    return make_offer()

