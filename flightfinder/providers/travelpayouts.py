"""Travelpayouts / Aviasales Data API provider.

Endpoint and fields follow the public "Aviasales Data API" documentation
(GET /aviasales/v3/prices_for_dates, auth via the X-Access-Token header).
Prices come from a cache of recent Aviasales searches, are per passenger, and may be stale.
NOTE: the response shape was built from documentation and a third-party wrapper; confirm it
with `python scripts/spike.py` using your real token (see README).
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime
from urllib.parse import urlparse

import requests

from flightfinder.config import Config
from flightfinder.models import Offer
from flightfinder.providers.base import Provider, ProviderError, past
from flightfinder.tls import make_session

log = logging.getLogger(__name__)

BASE_URL = "https://api.travelpayouts.com"
AVIASALES = "https://www.aviasales.com"
PRICES_FOR_DATES = "/aviasales/v3/prices_for_dates"


def month_starts(today: date, months_ahead: int) -> list[str]:
    """YYYY-MM strings from the current month through `months_ahead` months out."""
    out = []
    y, m = today.year, today.month
    for _ in range(months_ahead + 1):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return out


def _to_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def parse_item(item: dict, currency: str, marker: str | None = None) -> Offer | None:
    """Convert one API record to an Offer, or None if unusable."""
    depart = _to_date(item.get("departure_at"))
    ret = _to_date(item.get("return_at"))
    price = item.get("price")
    origin, dest = item.get("origin"), item.get("destination")
    if not (depart and ret and origin and dest) or not isinstance(price, int | float) or price <= 0:
        return None
    link = item.get("link") or ""
    if link.startswith("/"):
        link = AVIASALES + link
        if marker:
            link += ("&" if "?" in link else "?") + f"marker={marker}"
    return Offer(
        origin=str(item.get("origin_airport") or origin).upper(),
        destination=str(dest).upper(),
        depart_date=depart,
        return_date=ret,
        price_pp=float(price),
        currency=currency.upper(),
        transfers=item.get("transfers"),
        return_transfers=item.get("return_transfers"),
        airline=item.get("airline"),
        link=link,
        origin_airport=item.get("origin_airport"),
        destination_airport=item.get("destination_airport"),
    )


def _foreign_redirect(resp) -> str | None:
    """Host we were redirected to, if the response came from somewhere other than the API."""
    urls = [getattr(r, "url", "") for r in getattr(resp, "history", None) or []] + [getattr(resp, "url", "")]
    api = urlparse(BASE_URL).hostname
    for url in urls:
        host = urlparse(url or "").hostname
        if host and host != api:
            return host
    return None


class TravelpayoutsProvider(Provider):
    def __init__(
        self,
        token: str,
        marker: str | None = None,
        session: requests.Session | None = None,
        sleep=time.sleep,
        max_attempts: int = 3,
    ) -> None:
        self.token = token
        self.marker = marker
        self.session = session or make_session()
        self._sleep = sleep
        self.max_attempts = max_attempts
        self.errors: list[str] = []

    def _get(self, params: dict) -> dict:
        last: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                resp = self.session.get(
                    BASE_URL + PRICES_FOR_DATES,
                    params=params,
                    headers={"X-Access-Token": self.token, "Accept-Encoding": "gzip"},
                    timeout=20,
                )
                redirected_to = _foreign_redirect(resp)
                if redirected_to:
                    raise ProviderError(
                        f"request was redirected to {redirected_to}; a corporate proxy or firewall is "
                        "probably blocking api.travelpayouts.com (try another network)"
                    )
                if resp.status_code in (401, 403):
                    raise ProviderError(f"Travelpayouts rejected the token (HTTP {resp.status_code})")
                if resp.status_code == 429 or resp.status_code >= 500:
                    raise requests.HTTPError(f"HTTP {resp.status_code}")
                resp.raise_for_status()
                body = resp.json()
                if isinstance(body, dict) and body.get("success") is False:
                    raise ProviderError(f"Travelpayouts error: {body.get('error') or body}")
                return body
            except ProviderError:
                raise
            except (requests.RequestException, ValueError) as exc:
                last = exc
                log.warning("travelpayouts attempt %d/%d failed: %s", attempt, self.max_attempts, exc)
                if attempt < self.max_attempts:
                    self._sleep(2**attempt)
        raise ProviderError(f"Travelpayouts request failed: {last}")

    def fetch_offers(self, config: Config, deadline: float | None = None) -> list[Offer]:
        offers: list[Offer] = []
        currency = config.preferences.currency
        months = month_starts(date.today(), config.trip.months_ahead)
        queries = [(o, m) for m in months for o in config.origins]
        failures = 0
        for origin, month in queries:
            if past(deadline):
                log.warning("deadline reached; skipping remaining %s queries", "Travelpayouts")
                break
            params = {
                "origin": origin,
                "departure_at": month,
                "one_way": "false",
                "sorting": "price",
                "direct": "true" if config.preferences.max_stops == 0 else "false",
                "currency": currency.lower(),
                "market": config.preferences.market,
                "limit": config.provider.results_per_query,
                "page": 1,
            }
            try:
                body = self._get(params)
            except ProviderError as exc:
                if "rejected the token" in str(exc) or "redirected to" in str(exc):
                    raise
                failures += 1
                self.errors.append(f"{origin} {month}: {exc}")
                log.error("%s %s: %s", origin, month, exc)
                continue
            for item in body.get("data", []) or []:
                offer = parse_item(item, currency, self.marker)
                if offer:
                    offers.append(offer)
            self._sleep(config.provider.request_delay_seconds)
        if failures and failures == len(queries):
            raise ProviderError("every Travelpayouts query failed: " + "; ".join(self.errors[:3]))
        return offers
