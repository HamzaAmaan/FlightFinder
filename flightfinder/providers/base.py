"""Provider and verifier interfaces. Implement these to plug in other data sources."""
from __future__ import annotations

import time
from abc import ABC, abstractmethod

from flightfinder.config import Config
from flightfinder.models import Offer, Verification


class ProviderError(Exception):
    """A provider failed in a way the scan should report."""


class Provider(ABC):
    """Broad scan source: returns candidate round-trip fares for one passenger."""

    @abstractmethod
    def fetch_offers(self, config: Config, deadline: float | None = None) -> list[Offer]:
        """Return offers. `deadline` is a time.monotonic() value after which to stop."""


class Verifier(ABC):
    """Confirms a candidate fare against a second source."""

    @abstractmethod
    def verify(self, offer: Offer, config: Config) -> Verification: ...

    def booking_url(self, offer: Offer, config: Config) -> str | None:
        return None


def past(deadline: float | None) -> bool:
    return deadline is not None and time.monotonic() >= deadline
