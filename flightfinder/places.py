"""Code -> name and country lookup, from Travelpayouts' public reference files.

Airport and city codes (3 letters) map to [name, country_code, lat, lon] (coordinates may be
missing). Country codes (2 letters) map to [country_name, ""]. The two never clash because of their
lengths.
"""
from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timedelta

import requests

from flightfinder.store import Store
from flightfinder.tls import make_session

log = logging.getLogger(__name__)

DATA_URL = "https://api.travelpayouts.com/data/en/{name}.json"
REFRESH_AFTER = timedelta(days=30)


class Places:
    """Resolves codes to display names and countries. Falls back to the code when unknown."""

    def __init__(self, data: dict[str, list[str]] | None = None) -> None:
        # code -> [name, country_code]
        self._data = data or {}

    def name(self, code: str) -> str:
        entry = self._data.get(code.upper())
        return entry[0] if entry and entry[0] else code

    def country(self, code: str) -> str | None:
        entry = self._data.get(code.upper())
        return entry[1] if entry and len(entry) > 1 and entry[1] else None

    def country_name(self, country_code: str) -> str | None:
        """'JP' -> 'Japan', or None when unknown."""
        entry = self._data.get(country_code.upper())
        return entry[0] if entry and entry[0] else None

    def has_countries(self) -> bool:
        return any(len(code) == 2 for code in self._data)

    def has_coordinates(self) -> bool:
        return any(len(entry) >= 4 for code, entry in self._data.items() if len(code) == 3)

    def coords(self, code: str) -> tuple[float, float] | None:
        """(lat, lon) for an airport or city code, or None when unknown."""
        entry = self._data.get(code.upper())
        if not entry or len(entry) < 4 or entry[2] is None or entry[3] is None:
            return None
        return float(entry[2]), float(entry[3])

    def distance_km(self, origin: str, destinations: list[str]) -> float | None:
        """Great-circle distance from origin to the first destination code with coordinates."""
        start = self.coords(origin)
        if start is None:
            return None
        for code in destinations:
            end = self.coords(code)
            if end is not None:
                return haversine_km(start, end)
        return None

    def __len__(self) -> int:
        return len(self._data)

    @classmethod
    def load(cls, store: Store, now: datetime, session: requests.Session | None = None) -> Places:
        """Load from the store cache, refreshing from the network when older than 30 days."""
        cached = store.get_meta("places_json")
        fetched = store.get_meta("places_fetched_at")
        data: dict[str, list[str]] = json.loads(cached) if cached else {}
        stale = True
        if fetched and data:
            try:
                stale = now - datetime.fromisoformat(fetched) > REFRESH_AFTER
            except ValueError:
                stale = True
            cached_places = cls(data)
            if not cached_places.has_countries() or not cached_places.has_coordinates():
                stale = True  # cache from before country names / coordinates were added
        if stale:
            try:
                fresh = _download(session or make_session())
                if fresh:
                    data = fresh
                    store.set_meta("places_json", json.dumps(data, separators=(",", ":")))
                    store.set_meta("places_fetched_at", now.isoformat())
            except Exception as exc:  # noqa: BLE001 - names are optional, never fail the scan
                log.warning("could not refresh place names: %s", exc)
        return cls(data)


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance between two (lat, lon) points, in km."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(min(1.0, h)))


def _coords(rec: dict) -> tuple[float | None, float | None]:
    """Read {"coordinates": {"lat": .., "lon": ..}}, tolerating missing or non-numeric values."""
    c = rec.get("coordinates") or {}
    try:
        lat, lon = float(c["lat"]), float(c["lon"])
    except (KeyError, TypeError, ValueError):
        return None, None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else (None, None)


def flag(country_code: str | None) -> str:
    """'JP' -> the Japanese flag emoji (regional indicator letters). '' when not a 2-letter code."""
    if not country_code or len(country_code) != 2 or not country_code.isalpha():
        return ""
    return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in country_code.upper())


def _download(session: requests.Session) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for file in ("countries", "airports", "cities"):  # cities last so city names win for shared codes
        resp = session.get(DATA_URL.format(name=file), timeout=30)
        resp.raise_for_status()
        for rec in resp.json():
            code = rec.get("code")
            if not code:
                continue
            if file == "countries":
                out[code] = [rec.get("name") or "", ""]
            else:
                out[code] = [rec.get("name") or "", rec.get("country_code") or "", *_coords(rec)]
    return out
