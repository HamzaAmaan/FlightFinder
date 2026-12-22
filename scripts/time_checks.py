"""Time the scan's slow steps and suggest a verification.max_per_run value.

    python scripts/time_checks.py              # Travelpayouts step + 10 Google Flights checks
    python scripts/time_checks.py --checks 20
    python scripts/time_checks.py --skip-travelpayouts

Run it on a normal network (not a corporate proxy, which blocks both services). Uses config.yaml
and .env. Sends no email and writes nothing to the database.
"""
from __future__ import annotations

import argparse
import statistics
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

from flightfinder.config import ConfigError, Secrets, load_config  # noqa: E402
from flightfinder.models import Offer  # noqa: E402
from flightfinder.providers.base import ProviderError  # noqa: E402
from flightfinder.providers.google_flights import GoogleFlightsVerifier  # noqa: E402
from flightfinder.providers.travelpayouts import TravelpayoutsProvider  # noqa: E402

FALLBACK_ROUTES = [("MAN", "MAD"), ("STN", "BCN"), ("LGW", "LIS"), ("BHX", "FCO"), ("LHR", "JFK"),
                   ("MAN", "DXB"), ("LHR", "BKK"), ("LHR", "HND"), ("STN", "ATH"), ("LGW", "AMS")]


def time_travelpayouts(config) -> tuple[float | None, list[Offer]]:
    secrets = Secrets.from_env()
    if not secrets.provider_token:
        print("Travelpayouts: skipped (TRAVELPAYOUTS_TOKEN not set)")
        return None, []
    provider = TravelpayoutsProvider(secrets.provider_token, secrets.marker)
    queries = len(config.origins) * (config.trip.months_ahead + 1)
    months = config.trip.months_ahead + 1
    print(f"Travelpayouts: {queries} requests ({len(config.origins)} origins x {months} months)...")
    start = time.monotonic()
    try:
        offers = provider.fetch_offers(config, deadline=None)  # no deadline: measure the full step
    except ProviderError as exc:
        print(f"Travelpayouts: FAILED after {time.monotonic() - start:.1f}s: {exc}")
        return None, []
    took = time.monotonic() - start
    print(f"Travelpayouts: {took:.1f}s for {queries} requests ({took / queries:.2f}s each), {len(offers)} fares")
    for err in provider.errors[:3]:
        print(f"  warning: {err}")
    return took, offers


def sample_offers(config, offers: list[Offer], n: int) -> list[Offer]:
    """Real fares from the Travelpayouts step if we have them (cheapest, varied), else fallbacks."""
    if offers:
        picked, seen = [], set()
        for o in sorted(offers, key=lambda o: o.price_pp):
            if o.destination not in seen and config.trip.min_nights <= o.nights <= config.trip.max_nights:
                picked.append(o)
                seen.add(o.destination)
            if len(picked) == n:
                return picked
    start = date.today() + timedelta(days=45)
    return [
        Offer(org, dst, start + timedelta(days=7 * i), start + timedelta(days=7 * i + 5), 100.0,
              config.preferences.currency, origin_airport=org, destination_airport=dst)
        for i, (org, dst) in enumerate((FALLBACK_ROUTES * (n // len(FALLBACK_ROUTES) + 1))[:n])
    ]


def time_google(config, offers: list[Offer]) -> list[tuple[str, float]]:
    verifier = GoogleFlightsVerifier()
    results = []
    timeout = config.verification.timeout_seconds
    print(f"\nGoogle Flights: {len(offers)} checks (timeout {timeout:.0f}s each)...")
    for o in offers:
        start = time.monotonic()
        v = verifier.verify(o, config)
        took = time.monotonic() - start
        price = f"£{v.price_pp:.0f}" if v.price_pp else "-"
        route = f"{o.origin}-{o.destination} {o.depart_date}"
        print(f"  {route}: {v.status:10} {took:5.1f}s  google={price:6} {v.note[:60]}")
        results.append((v.status, took))
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--checks", type=int, default=10, help="Google Flights checks to time (default 10)")
    parser.add_argument("--skip-travelpayouts", action="store_true")
    parser.add_argument("--config", default="config.yaml")
    args = parser.parse_args()
    load_dotenv(".env")
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    tp_time, offers = (None, []) if args.skip_travelpayouts else time_travelpayouts(config)
    results = time_google(config, sample_offers(config, offers, args.checks))

    times = [t for _, t in results]
    ok = [t for s, t in results if s != "unverified"]
    print("\nSummary")
    print(f"  Google checks: {len(ok)}/{len(results)} got an answer (verified or rejected)")
    if not ok:
        print("  No check succeeded, so there's no timing to go on. Google is blocking or the network")
        print("  is filtering requests. Try another network; on GitHub the result may differ.")
        return 1
    avg = statistics.mean(times)
    print(f"  per check: median {statistics.median(ok):.1f}s, mean incl. failures {avg:.1f}s, max {max(times):.1f}s")
    budget = config.schedule.max_runtime_seconds
    left = budget - (tp_time or 0)
    print(f"  scan time limit (schedule.max_runtime_seconds): {budget}s")
    if tp_time is not None:
        print(f"  Travelpayouts step uses {tp_time:.0f}s of it, leaving {max(left, 0):.0f}s for checks")
    if left <= 0:
        print("  No time left for checks. Raise max_runtime_seconds or reduce origins/months.")
        return 0
    fits = int(left // avg)
    suggest = max(1, int(fits * 0.8))  # 20% headroom for slow scans
    print(f"  about {fits} checks fit; suggested verification.max_per_run: {suggest}")
    if tp_time is None:
        print("  (Travelpayouts not timed, so this assumes the whole limit is free for checks.)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
