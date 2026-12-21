"""Live API spike. Run once with your real token to confirm response shapes.

    python scripts/spike.py

Saves raw responses to tests/fixtures/live_*.json so you can compare them with the parser.
Requires TRAVELPAYOUTS_TOKEN (env or .env). Google Flights needs no key.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path

import requests
from dotenv import load_dotenv

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def travelpayouts() -> None:
    token = os.environ.get("TRAVELPAYOUTS_TOKEN")
    if not token:
        print("TRAVELPAYOUTS_TOKEN not set; skipping Travelpayouts.")
        return
    month = (date.today() + timedelta(days=45)).strftime("%Y-%m")
    params = {
        "origin": "MAN", "departure_at": month, "one_way": "false", "sorting": "price",
        "currency": "gbp", "market": "gb", "limit": 20, "page": 1,
    }
    r = requests.get(
        "https://api.travelpayouts.com/aviasales/v3/prices_for_dates",
        params=params, headers={"X-Access-Token": token}, timeout=20,
    )
    print("Travelpayouts HTTP", r.status_code, "| rate-limit headers:",
          {k: v for k, v in r.headers.items() if "limit" in k.lower()})
    body = r.json()
    FIXTURES.mkdir(parents=True, exist_ok=True)
    (FIXTURES / "live_prices_for_dates.json").write_text(json.dumps(body, indent=2))
    data = body.get("data") or []
    print(f"success={body.get('success')} currency={body.get('currency')} records={len(data)}")
    if data:
        print("first record keys:", sorted(data[0]))
        print(json.dumps(data[0], indent=2))


def google() -> None:
    from fast_flights import FlightQuery, Passengers, create_query, get_flights

    d = date.today() + timedelta(days=60)
    q = create_query(
        flights=[
            FlightQuery(date=d.isoformat(), from_airport="MAN", to_airport="MAD"),
            FlightQuery(date=(d + timedelta(days=5)).isoformat(), from_airport="MAD", to_airport="MAN"),
        ],
        seat="economy", trip="round-trip", passengers=Passengers(adults=1), currency="GBP", max_stops=1,
    )
    try:
        res = get_flights(q)
    except Exception as exc:  # noqa: BLE001
        print("Google Flights failed:", type(exc).__name__, exc)
        return
    print(f"Google Flights: {len(res)} results; cheapest price field = {min((f.price for f in res), default=None)}")
    print("URL:", q.url())


if __name__ == "__main__":
    load_dotenv()
    travelpayouts()
    google()
    sys.exit(0)
