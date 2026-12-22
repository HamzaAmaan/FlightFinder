"""Google Flights verifier using the unofficial `fli` library (PyPI package `flights`).

`fli` talks to Google Flights' own data endpoints instead of scraping the rendered page, which
gets past the "Verifying..." bot check that blocked the previous library. It is still unofficial,
so it fails soft: any error, block or timeout yields an "unverified" result, never an exception.
Prices are requested for ONE adult so they are comparable to the per-person cached fares.
"""
from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Iterable
from typing import Any

from flightfinder.config import Config
from flightfinder.models import Offer, Verification
from flightfinder.providers.base import Verifier
from flightfinder.tls import ca_bundle

log = logging.getLogger(__name__)

TOP_N = 1  # outbound options expanded into return flights: 1 + TOP_N requests per check

_STOPS = {0: "NON_STOP", 1: "ONE_STOP_OR_FEWER", 2: "TWO_OR_FEWER_STOPS"}
_SEATS = {"economy": "ECONOMY", "premium-economy": "PREMIUM_ECONOMY", "business": "BUSINESS", "first": "FIRST"}


class UnknownAirport(ValueError):
    """Google Flights (fli) doesn't recognise any of the trip's airport codes."""


def _resolve(codes: Iterable[str | None]):
    from fli.core.parsers import ParseError, resolve_airport

    tried = []
    for code in codes:
        if not code or code in tried:
            continue
        tried.append(code)
        try:
            return resolve_airport(code)
        except ParseError:
            continue
    raise UnknownAirport(f"Google Flights doesn't know airport {'/'.join(tried) or '?'}")


def build_filters(offer: Offer, config: Config, passengers: int = 1) -> Any:
    """A fli round-trip search for exactly this trip, cabin and stop limit."""
    from fli.core.builders import build_flight_segments
    from fli.models import FlightSearchFilters, MaxStops, PassengerInfo, SeatType, SortBy

    origin = _resolve([offer.origin_airport, offer.origin])
    # the exact airport first; city codes such as TYO are a fallback
    dest = _resolve([offer.destination_airport, offer.destination])
    segments, trip_type = build_flight_segments(
        origin, dest, offer.depart_date.isoformat(), offer.return_date.isoformat()
    )
    return FlightSearchFilters(
        trip_type=trip_type,
        passenger_info=PassengerInfo(adults=passengers),
        flight_segments=segments,
        stops=getattr(MaxStops, _STOPS[config.preferences.max_stops]),
        seat_type=getattr(SeatType, _SEATS[config.preferences.cabin]),
        sort_by=SortBy.CHEAPEST,
    )


def _locale(config: Config) -> dict[str, str]:
    return {"currency": config.preferences.currency, "language": "en-GB", "country": config.preferences.market.upper()}


def _use_corporate_ca() -> None:
    """Point fli at the corporate CA bundle when CORPORATE_CA_CERT is set (fli reads FLI_CA_BUNDLE)."""
    bundle = ca_bundle()
    if bundle and not os.environ.get("FLI_CA_BUNDLE"):
        os.environ["FLI_CA_BUNDLE"] = bundle


def _default_fetch(filters: Any, config: Config | None = None) -> list[Any]:
    from fli.search import SearchFlights

    _use_corporate_ca()
    locale = _locale(config) if config is not None else {}
    return list(SearchFlights().search(filters, top_n=TOP_N, **locale) or [])


def _price(result: Any) -> float | None:
    """Round trips come back as (outbound, return) tuples with the full price on the outbound."""
    first = result[0] if isinstance(result, tuple) else result
    price = getattr(first, "price", None)
    return float(price) if isinstance(price, int | float) and price > 0 else None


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
    def __init__(self, fetch: Callable[..., Iterable[Any]] | None = None) -> None:
        """`fetch(filters)` returns search results; injectable for tests."""
        self._fetch = fetch

    def booking_url(self, offer: Offer, config: Config) -> str | None:
        """Google Flights search link for this trip and all travellers. Never raises."""
        try:
            from fli.search._tfs import build_tfs, page_url

            filters = build_filters(offer, config, config.travellers)
            return page_url(build_tfs(filters), **_locale(config))
        except Exception:  # noqa: BLE001 - fall back to the public text-query link
            pass
        try:
            from fli.core.links import google_flights_url

            loc = _locale(config)
            return google_flights_url(
                offer.origin_airport or offer.origin,
                offer.destination_airport or offer.destination,
                offer.depart_date.isoformat(),
                offer.return_date.isoformat(),
                currency=loc["currency"],
                country=loc["country"],
            )
        except Exception:  # noqa: BLE001
            return None

    def verify(self, offer: Offer, config: Config) -> Verification:
        url = self.booking_url(offer, config)
        try:
            filters = build_filters(offer, config)
            fetch = self._fetch or (lambda f: _default_fetch(f, config))
            results = run_with_timeout(lambda: fetch(filters), config.verification.timeout_seconds)
        except Exception as exc:  # noqa: BLE001 - library is unofficial; never raise
            log.warning("google flights verification failed for %s: %s", offer.key, exc)
            return Verification("unverified", None, f"could not check Google Flights ({exc})", url)
        prices = [p for p in (_price(r) for r in results or []) if p is not None]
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
