"""Code -> name and country lookup, from Travelpayouts' public reference files.

Airport and city codes (3 letters) map to [name, country_code]. Country codes (2 letters) map to
[country_name, ""]. The two never clash because of their lengths.
"""
from __future__ import annotations

import json
import logging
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
            if not cls(data).has_countries():
                stale = True  # cache from before country names were added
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
            if code:
                out[code] = [rec.get("name") or "", rec.get("country_code") or ""]
    return out
