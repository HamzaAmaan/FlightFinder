"""Provider-independent offer filtering driven by config."""
from __future__ import annotations

import calendar
from datetime import date

from flightfinder.config import Config
from flightfinder.models import Offer
from flightfinder.places import Places


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 + months, 12)
    m += 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def _dest_codes(offer: Offer) -> list[str]:
    """Destination codes to match settings against: the city/airport code, then the airport."""
    codes = [offer.destination]
    if offer.destination_airport and offer.destination_airport != offer.destination:
        codes.append(offer.destination_airport)
    return codes


def is_preferred_length(offer: Offer, config: Config) -> bool:
    """True when the trip matches the preferred nights set in trip.route_nights."""
    preferred = config.trip.nights_for(offer.origin, _dest_codes(offer)).preferred
    return preferred is not None and offer.nights == preferred


def keep(offer: Offer, config: Config, places: Places, today: date) -> bool:
    if offer.depart_date <= today or offer.depart_date > add_months(today, config.trip.months_ahead):
        return False
    nights = config.trip.nights_for(offer.origin, _dest_codes(offer))
    if not (nights.min <= offer.nights <= nights.max):
        return False
    stops = config.preferences.max_stops
    for t in (offer.transfers, offer.return_transfers):
        if t is not None and t > stops:
            return False
    d = config.destinations
    dest_codes = {offer.destination, offer.destination_airport or offer.destination}
    if offer.destination in config.origins or offer.destination == offer.origin:
        return False
    if d.include and not dest_codes & set(d.include):
        return False
    if dest_codes & set(d.exclude):
        return False
    country = places.country(offer.destination)
    if d.include_countries and country not in d.include_countries:
        return False
    if country and country in d.exclude_countries:
        return False
    return True


def apply_filters(offers: list[Offer], config: Config, places: Places, today: date) -> list[Offer]:
    return [o for o in offers if keep(o, config, places, today)]
