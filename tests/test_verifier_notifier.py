import time
from types import SimpleNamespace

import pytest
from conftest import make_offer

from flightfinder.config import Config, ConfigError, Secrets
from flightfinder.detector import evaluate
from flightfinder.models import Verification
from flightfinder.notifiers.email import GmailNotifier
from flightfinder.notifiers.formatting import digest_message, instant_message, money, subject_for
from flightfinder.places import Places
from flightfinder.providers.google_flights import GoogleFlightsVerifier, run_with_timeout
from flightfinder.store import RouteStats

CFG = Config()
PLACES = Places({"MAD": ["Madrid", "ES"]})


def fetcher(prices):
    return lambda q: [SimpleNamespace(price=p) for p in prices]


def test_verified_unverified_rejected():
    o = make_offer(price=40, transfers=0, origin_airport="MAN", destination_airport="MAD")
    v = GoogleFlightsVerifier(fetcher([39, 80])).verify(o, CFG)
    assert v.status == "verified" and v.price_pp == 39 and v.google_url.startswith("https://www.google.com/travel/flights")
    assert GoogleFlightsVerifier(fetcher([45])).verify(o, CFG).status == "verified"  # within 25%
    assert GoogleFlightsVerifier(fetcher([60])).verify(o, CFG).status == "rejected"
    assert GoogleFlightsVerifier(fetcher([])).verify(o, CFG).status == "unverified"

    def boom(q):
        raise RuntimeError("blocked")

    assert GoogleFlightsVerifier(boom).verify(o, CFG).status == "unverified"


def test_timeout_fails_soft():
    cfg = Config(verification={"timeout_seconds": 0.05})
    v = GoogleFlightsVerifier(lambda q: time.sleep(1) or []).verify(make_offer(), cfg)
    assert v.status == "unverified" and "no response" in v.note
    with pytest.raises(TimeoutError):
        run_with_timeout(lambda: time.sleep(1), 0.05)


def deal(price=38.0):
    d = evaluate(make_offer(price=price, airline="IB", transfers=0), RouteStats(100, 20), CFG.detection)
    d.verification = Verification("verified", price, "Google Flights shows £38 pp")
    return d


def test_formatting():
    d = deal()
    assert subject_for(d, PLACES) == "🚨 Madrid £38pp (62% off) from MAN"
    m = instant_message(d, 2, PLACES, "https://www.google.com/travel/flights?x=1")
    assert "£76 total for 2" in m.text and "£100 pp" in m.text and "cancelled" in m.text
    assert "Direct" in m.text and "Google Flights" in m.html
    assert "Aviasales (recent-search cache): £38 pp · £76 total for 2" in m.text
    assert "Google Flights (live check): £38 pp · £76 total for 2" in m.text
    assert "prices differ" not in m.text.lower()  # same price, no note


def test_both_prices_shown_when_they_differ():
    d = deal(38)
    d.verification = Verification("verified", 52, "Google Flights shows £52 pp")
    m = instant_message(d, 2, PLACES, "https://www.google.com/travel/flights?x=1")
    assert "Aviasales (recent-search cache): £38 pp · £76 total for 2" in m.text
    assert "Google Flights (live check): £52 pp · £104 total for 2" in m.text
    assert "prices differ" in m.text.lower() and "£52" in m.html and "£38" in m.html
    assert "£52pp" in subject_for(d, PLACES)  # headline uses the live price


def test_unverified_shows_cached_price_only():
    d = deal(38)
    d.verification = Verification("unverified", None, "could not check Google Flights (blocked)")
    m = instant_message(d, 2, PLACES, "https://g")
    assert "Aviasales (recent-search cache): £38 pp" in m.text
    assert "Google Flights (live check): Not verified" in m.text and "blocked" in m.text
    assert money(5, "CHF") == "CHF 5"


def test_digest_message():
    m = digest_message([(deal(), None), (deal(30), "https://g")], 2, PLACES, "Mon 05 Jan")
    assert "2 deals" in m.subject and m.text.count("per person") == 2 and "---" in m.text


class FakeSMTP:
    sent = []

    def login(self, u, p):
        self.creds = (u, p)

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)

    def quit(self):
        pass


def secrets(**kw):
    base = dict(provider_token="t", marker=None, gmail_address="me@gmail.com",
                gmail_app_password="pw", recipients=("a@x.com", "b@x.com"))
    base.update(kw)
    return Secrets(**base)


def test_gmail_notifier_builds_multipart():
    FakeSMTP.sent = []
    n = GmailNotifier(secrets(), smtp_factory=FakeSMTP)
    n.send(instant_message(deal(), 2, PLACES, None))
    msg = FakeSMTP.sent[0]
    assert msg["To"] == "a@x.com, b@x.com" and msg["From"] == "me@gmail.com"
    assert msg["Subject"] == "FlightFinder: 🚨 Madrid £38pp (62% off) from MAN"
    assert msg.get_body(("plain",)) and msg.get_body(("html",))


def test_gmail_requires_settings():
    with pytest.raises(ConfigError):
        GmailNotifier(secrets(gmail_app_password=None))


def test_subject_prefix_on_every_email_and_not_doubled():
    from flightfinder.notifiers.email import with_prefix
    from flightfinder.notifiers.formatting import Message

    FakeSMTP.sent = []
    n = GmailNotifier(secrets(), smtp_factory=FakeSMTP)
    n.send(digest_message([(deal(), None)], 2, PLACES, "Mon 05 Jan"))
    n.send(Message("⚠️ Scan failed", "x", "<p>x</p>"))
    subjects = [m["Subject"] for m in FakeSMTP.sent]
    assert subjects[0].startswith("FlightFinder: ✈️ Digest: 1 deal") and subjects[1] == "FlightFinder: ⚠️ Scan failed"
    assert with_prefix("FlightFinder: x") == "FlightFinder: x"
