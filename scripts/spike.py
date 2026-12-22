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

from dotenv import load_dotenv

from flightfinder.tls import ca_bundle, make_session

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
    r = make_session().get(
        "https://api.travelpayouts.com/aviasales/v3/prices_for_dates",
        params=params, headers={"X-Access-Token": token}, timeout=20,
    )
    print("Travelpayouts HTTP", r.status_code, "| rate-limit headers:",
          {k: v for k, v in r.headers.items() if "limit" in k.lower()})
    hosts = {u.split("/")[2] for u in [h.url for h in r.history] + [r.url]}
    if hosts - {"api.travelpayouts.com"}:
        print(f"Redirected via {sorted(hosts)}: a corporate proxy/firewall is blocking the API. "
              "Run this from another network.")
        return
    try:
        body = r.json()
    except ValueError:
        print("Response was not JSON:", r.text[:200])
        return
    FIXTURES.mkdir(parents=True, exist_ok=True)
    (FIXTURES / "live_prices_for_dates.json").write_text(json.dumps(body, indent=2))
    data = body.get("data") or []
    print(f"success={body.get('success')} currency={body.get('currency')} records={len(data)}")
    if data:
        print("first record keys:", sorted(data[0]))
        print(json.dumps(data[0], indent=2))


def google() -> None:
    from flightfinder.config import load_config
    from flightfinder.models import Offer
    from flightfinder.providers.google_flights import GoogleFlightsVerifier

    config = load_config("config.yaml")
    d = date.today() + timedelta(days=60)
    offer = Offer("MAN", "MAD", d, d + timedelta(days=5), 100.0, config.preferences.currency,
                  origin_airport="MAN", destination_airport="MAD")
    verifier = GoogleFlightsVerifier()
    v = verifier.verify(offer, config)
    price = f"{v.price_pp:.0f}" if v.price_pp else "-"
    print(f"Google Flights (fli): status={v.status} cheapest={price} note={v.note}")
    print("URL:", verifier.booking_url(offer, config))


if __name__ == "__main__":
    load_dotenv()
    print("Corporate CA bundle:", ca_bundle() or "not set (normal TLS)")
    travelpayouts()
    google()
    sys.exit(0)
