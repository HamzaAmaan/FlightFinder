"""Provider-independent offer filtering driven by config."""
from __future__ import annotations

import calendar
from dataclasses import replace
from datetime import date

from flightfinder.config import Config
from flightfinder.models import Offer
from flightfinder.places import Places


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 + months, 12)
    m += 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def with_country(offer: Offer, places: Places) -> Offer:
    """Fill in the destination's 2-letter country code from the place data, when known."""
    if offer.destination_country:
        return offer
    country = next((c for c in (places.country(x) for x in offer.dest_codes) if c), None)
    return replace(offer, destination_country=country) if country else offer


def nights_range(offer: Offer, config: Config):
    return config.trip.nights_for(offer.origin, offer.dest_codes, offer.destination_country)


def is_preferred_length(offer: Offer, config: Config) -> bool:
    """True when the trip matches the preferred nights set in trip.route_nights."""
    preferred = nights_range(offer, config).preferred
    return preferred is not None and offer.nights == preferred


def keep(offer: Offer, config: Config, today: date) -> bool:
    """`offer` should already have its country (see with_country) for country rules to apply."""
    if offer.depart_date <= today or offer.depart_date > add_months(today, config.trip.months_ahead):
        return False
    nights = nights_range(offer, config)
    if not (nights.min <= offer.nights <= nights.max):
        return False
    stops = config.preferences.max_stops
    for t in (offer.transfers, offer.return_transfers):
        if t is not None and t > stops:
            return False
    if offer.destination in config.origins or offer.destination == offer.origin:
        return False
    return config.destinations.allows(offer.dest_codes, offer.destination_country)


def apply_filters(offers: list[Offer], config: Config, places: Places, today: date) -> list[Offer]:
    """Kept offers, each with destination_country filled in where known."""
    out = []
    for o in offers:
        o = with_country(o, places)
        if keep(o, config, today):
            out.append(o)
    return out
