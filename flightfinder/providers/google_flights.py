"""Google Flights verifier using the unofficial `fast-flights` library.

Fails soft: any error or timeout yields an "unverified" result rather than an exception.
Prices are requested for ONE adult so they are comparable to the per-person cached fares.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from flightfinder.config import Config
from flightfinder.models import Offer, Verification
from flightfinder.providers.base import Verifier
from flightfinder.tls import ca_bundle

log = logging.getLogger(__name__)


def build_query(offer: Offer, config: Config, passengers: int = 1) -> Any:
    from fast_flights import FlightQuery, Passengers, create_query

    origin = offer.origin_airport or offer.origin
    dest = offer.destination_airport or offer.destination
    return create_query(
        flights=[
            FlightQuery(date=offer.depart_date.isoformat(), from_airport=origin, to_airport=dest),
            FlightQuery(date=offer.return_date.isoformat(), from_airport=dest, to_airport=origin),
        ],
        seat=config.preferences.cabin,
        trip="round-trip",
        passengers=Passengers(adults=passengers),
        currency=config.preferences.currency,
        max_stops=config.preferences.max_stops,
    )


class NoResultsPage(RuntimeError):
    """Google returned a page without flight data (bot check, consent page or layout change)."""


def _default_fetch(query: Any) -> list[Any]:
    try:
        return _fetch(query)
    except AttributeError as exc:  # fast-flights fails this way when the results script is missing
        raise NoResultsPage("Google returned no results page (likely a bot check)") from exc


def _fetch(query: Any) -> list[Any]:
    from fast_flights import get_flights

    bundle = ca_bundle()
    if bundle is None:
        return list(get_flights(query))
    # Same request fast-flights makes, plus the corporate CA bundle.
    from fast_flights.fetcher import URL
    from fast_flights.parser import parse
    from primp import Client

    client = Client(
        impersonate="chrome_145",
        impersonate_os="macos",
        referer=True,
        cookie_store=True,
        ca_cert_file=bundle,
    )
    return list(parse(client.get(URL, params=query.params()).text))


def run_with_timeout(fn: Callable[[], Any], timeout: float) -> Any:
    """Run fn in a daemon thread so a hung request cannot block process exit."""
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError(f"no response within {timeout:.0f}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


class GoogleFlightsVerifier(Verifier):
    def __init__(self, fetch: Callable[[Any], list[Any]] | None = None) -> None:
        self._fetch = fetch or _default_fetch

    def booking_url(self, offer: Offer, config: Config) -> str | None:
        try:
            return build_query(offer, config, config.travellers).url()
        except Exception:  # noqa: BLE001
            return None

    def verify(self, offer: Offer, config: Config) -> Verification:
        url = self.booking_url(offer, config)
        try:
            query = build_query(offer, config)
            results = run_with_timeout(lambda: self._fetch(query), config.verification.timeout_seconds)
        except Exception as exc:  # noqa: BLE001 - library is unofficial; never raise
            log.warning("google flights verification failed for %s: %s", offer.key, exc)
            return Verification("unverified", None, f"could not check Google Flights ({exc})", url)
        prices = [float(f.price) for f in results if getattr(f, "price", 0) and f.price > 0]
        if not prices:
            return Verification("unverified", None, "Google Flights returned no priced results", url)
        best = min(prices)
        limit = offer.price_pp * (1 + config.verification.tolerance_pct / 100)
        if best > limit:
            return Verification(
                "rejected",
                best,
                f"Google Flights shows {offer.currency} {best:.0f} pp vs cached {offer.price_pp:.0f}",
                url,
            )
        return Verification("verified", best, f"Google Flights shows {offer.currency} {best:.0f} pp", url)
