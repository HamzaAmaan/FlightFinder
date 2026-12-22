"""Render sample instant and digest emails to files, for checking the layout before pushing.

Uses the real formatting and Gmail message-building code with made-up fares, and your
config.yaml settings (travellers, currency, email limits). Nothing is sent.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from flightfinder.config import Config, Secrets
from flightfinder.detector import evaluate, reprice
from flightfinder.filters import is_preferred_length, with_place_data
from flightfinder.models import Deal, Offer, Verification
from flightfinder.notifiers.email import GmailNotifier
from flightfinder.notifiers.formatting import Entry, Message, digest_message, instant_alert_message
from flightfinder.places import Places
from flightfinder.scanner import plan_instant
from flightfinder.store import RouteStats

PLACES = Places({
    # code: [name, country, lat, lon]
    "MAD": ["Madrid", "ES", 40.472, -3.561], "ROM": ["Rome", "IT", 41.900, 12.496],
    "LIS": ["Lisbon", "PT", 38.774, -9.134], "BCN": ["Barcelona", "ES", 41.297, 2.078],
    "ATH": ["Athens", "GR", 37.936, 23.947], "NYC": ["New York", "US", 40.713, -74.006],
    "TYO": ["Tokyo", "JP", 35.690, 139.692],
    "MAN": ["Manchester", "GB", 53.354, -2.275], "BHX": ["Birmingham", "GB", 52.454, -1.748],
    "STN": ["London Stansted", "GB", 51.885, 0.235], "LGW": ["London Gatwick", "GB", 51.148, -0.190],
    "LTN": ["London Luton", "GB", 51.875, -0.368], "LHR": ["London Heathrow", "GB", 51.470, -0.454],
    "ES": ["Spain", ""], "IT": ["Italy", ""], "PT": ["Portugal", ""], "GR": ["Greece", ""],
    "US": ["United States", ""], "GB": ["United Kingdom", ""], "JP": ["Japan", ""],
})
GOOGLE_URL = "https://www.google.com/travel/flights"

# (origin, destination, cached price pp, days from today, nights, usual price or None,
#  Google price or None for "not verified", stops, airline)
SAMPLES = [
    ("STN", "MAD", 38, 50, 5, 100, None, 0, "FR"),
    ("MAN", "MAD", 40, 41, 5, 100, 40, 0, "IB"),
    ("BHX", "MAD", 39, 70, 4, 100, 40, 0, "FR"),
    ("BHX", "ROM", 22, 44, 4, 90, 24, 0, "FR"),
    ("LGW", "LIS", 19, 60, 3, None, None, 0, "U2"),
    ("MAN", "BCN", 55, 35, 6, 110, None, 0, "VY"),
    ("STN", "BCN", 58, 80, 4, 110, 58, 0, "FR"),
    ("LTN", "ATH", 79, 95, 7, 150, 81, 0, "W6"),
    ("LHR", "NYC", 240, 120, 9, 520, 252, 1, "AA"),
    ("LHR", "TYO", 390, 150, 12, 900, None, 1, "JL"),
]


@dataclass
class Preview:
    name: str
    subject: str
    paths: list[Path]


def _deal(sample: tuple, config: Config, today: date) -> Deal | None:
    origin, dest, price, days, nights, usual, google, stops, airline = sample
    depart = today + timedelta(days=days)
    offer = Offer(
        origin, dest, depart, depart + timedelta(days=nights), float(price), config.preferences.currency,
        transfers=stops, return_transfers=stops, airline=airline,
        link=f"https://www.aviasales.com/search/{origin}{depart:%d%m}{dest}{depart + timedelta(days=nights):%d%m}1",
        origin_airport=origin, destination_airport=dest,
    )
    offer = with_place_data(offer, PLACES)  # country and distance, as a scan does
    det = config.detection
    stats = RouteStats(float(usual), max(det.min_samples, 20)) if usual else None
    deal = evaluate(offer, stats, det)
    if deal is None:
        return None
    deal.preferred_length = is_preferred_length(offer, config)
    if google is None:
        deal.verification = Verification("unverified", None, "sample: check skipped")
        return deal
    deal.verification = Verification("verified", float(google), f"sample: Google shows {google}")
    return reprice(deal, float(google), det) if google != price else deal


def sample_deals(config: Config, today: date | None = None) -> tuple[list[Entry], list[Entry]]:
    """(instant entries, digest entries) built the same way a scan builds them."""
    today = today or date.today()
    deals = [d for d in (_deal(s, config, today) for s in SAMPLES) if d is not None]
    entries = [(d, GOOGLE_URL) for d in deals]
    instant = [e for e in entries if e[0].instant]
    digest = [e for e in entries if not e[0].instant]
    return instant, digest


def _write(name: str, message: Message, out_dir: Path, notifier: GmailNotifier) -> Preview:
    out_dir.mkdir(parents=True, exist_ok=True)
    email = notifier.build(message)
    paths = [out_dir / f"{name}.html", out_dir / f"{name}.txt", out_dir / f"{name}.eml"]
    paths[0].write_text(message.html, encoding="utf-8")
    paths[1].write_text(f"Subject: {email['Subject']}\n\n{message.text}\n", encoding="utf-8")
    paths[2].write_bytes(email.as_bytes())
    return Preview(name, str(email["Subject"]), paths)


def write_previews(config: Config, out_dir: str | Path = "previews", today: date | None = None) -> list[Preview]:
    out = Path(out_dir)
    notifier = GmailNotifier(Secrets(None, None, "flightfinder@example.com", "preview", ("you@example.com",)))
    instant, digest = sample_deals(config, today)
    shown, queued = plan_instant(instant, config)
    label = f"{today or date.today():%a %d %b}"
    previews = []
    if shown:
        msg = instant_alert_message(shown, config.travellers, PLACES, queued)
        previews.append(_write("instant", msg, out, notifier))
    if digest:
        msg = digest_message(digest, config.travellers, PLACES, label, config.email.max_options_per_route)
        previews.append(_write("digest", msg, out, notifier))
    return previews
