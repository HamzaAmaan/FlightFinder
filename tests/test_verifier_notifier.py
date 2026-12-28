import time
from types import SimpleNamespace

import pytest
from conftest import make_offer

from flightfinder.config import Config, ConfigError, Secrets
from flightfinder.detector import evaluate
from flightfinder.models import Verification
from flightfinder.notifiers.email import GmailNotifier
from flightfinder.notifiers.formatting import (
    digest_message,
    instant_alert_message,
    instant_message,
    money,
    subject_for,
)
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
    assert "2 deals to 1 destination" in m.subject and m.text.count("per person") == 2
    assert "== Madrid (MAD) - ES 🇪🇸: from £30pp (70% off) · 2 options ==" in m.text  # no name: code
    assert "-" * 40 not in m.text  # one destination, no separator


def _deal_to(dest, price, origin="MAN", days_out=30):
    offer = make_offer(origin=origin, dest=dest, price=price, days_out=days_out)
    return evaluate(offer, RouteStats(100, 20), CFG.detection), None


def test_digest_groups_by_destination_across_origins_and_caps_options():
    places = Places({"MAD": ["Madrid", "ES"], "ROM": ["Rome", "IT"], "ES": ["Spain", ""], "IT": ["Italy", ""]})
    entries = [_deal_to("MAD", 45, "MAN"), _deal_to("MAD", 38, "STN", 40), _deal_to("ROM", 20),
               _deal_to("MAD", 50, "BHX", 50), _deal_to("MAD", 55, "LGW", 60)]
    m = digest_message(entries, 2, places, "Mon 05 Jan", max_options=2)
    assert "5 deals to 2 destinations" in m.subject and "best Rome 80% off" in m.subject
    text = m.text
    assert text.index("== Rome") < text.index("== Madrid")  # best saving first
    madrid = text[text.index("== Madrid (MAD) - Spain 🇪🇸: from £38pp (62% off) · 4 options =="):]
    summary, details = madrid.split("Details:", 1)
    # summary: one dates -> price line per shown option, cheapest first, plus the overflow line
    lines = [ln for ln in summary.splitlines() if ln.strip().startswith("•")]
    assert len(lines) == 2 and "STN  £38pp (£76 total)  62% off" in lines[0] and "MAN  £45pp" in lines[1]
    assert "…and 2 more options from £50pp" in summary
    # details: full block per shown option, with both links
    assert "· from STN (STN)" in details  # origin shown on each detail block
    assert details.count("per person") == 2 and details.count("Aviasales (recent-search cache)") == 2
    assert "(BHX)" not in madrid.split("-" * 40)[0]
    assert "<h2" in m.html and "Madrid (MAD) - Spain 🇪🇸: from £38pp" in m.html and "Details" in m.html


def test_instant_alert_message_subjects_and_layout():
    places = Places(
        {"MAD": ["Madrid", "ES"], "ROM": ["Rome", "IT"], "ATH": ["Athens", "GR"], "LIS": ["Lisbon", "PT"]}
    )
    single = instant_alert_message([_deal_to("MAD", 38)], 2, places)
    assert single.subject == "🚨 Madrid £38pp (62% off) from MAN"
    one_route = instant_alert_message([_deal_to("MAD", 40), _deal_to("MAD", 38, "STN")], 2, places, {"MAD": 1})
    assert one_route.subject == "🚨 Madrid from £38pp (62% off), 3 options"
    assert "1 more option will be in the daily digest." in one_route.text
    many = instant_alert_message(
        [_deal_to("MAD", 38), _deal_to("ROM", 20), _deal_to("ATH", 30), _deal_to("LIS", 35),
         _deal_to("MAD", 39, "STN")],
        2,
        places,
    )
    assert many.subject == (
        "🚨 5 deals: Rome from £20pp (80% off), Athens from £30pp (70% off), "
        "Lisbon from £35pp (65% off) +1 more"
    )
    t = many.text
    assert t.startswith("5 deals to 4 destinations for 2 traveller(s)")
    assert t.count("Details:") == 4 and t.count("-" * 40) == 3
    assert t.index("== Rome") < t.index("== Athens") < t.index("== Lisbon") < t.index("== Madrid")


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


def test_flag():
    from flightfinder.places import flag

    assert flag("JP") == "🇯🇵" and flag("gb") == "🇬🇧"
    assert flag(None) == "" and flag("") == "" and flag("JPN") == "" and flag("1A") == ""


def test_heading_shows_country_name_and_flag():
    from dataclasses import replace

    places = Places({"OSA": ["Osaka", "JP"], "JP": ["Japan", ""]})
    d = evaluate(make_offer(dest="OSA", price=585), None, Config(detection={"ceiling_pp": 600}).detection)
    m = digest_message([(d, None)], 2, places, "Mon 05 Jan")
    assert "== Osaka (OSA) - Japan 🇯🇵: from £585pp · 1 option ==" in m.text
    assert "Osaka (OSA) - Japan 🇯🇵: from £585pp" in m.html
    # country already attached to the offer wins over the place lookup
    d2 = evaluate(replace(make_offer(dest="KIX", price=585), destination_country="JP"), None,
                  Config(detection={"ceiling_pp": 600}).detection)
    assert "== KIX - Japan 🇯🇵:" in digest_message([(d2, None)], 2, places, "x").text
    # unknown country: no country part at all
    d3 = evaluate(make_offer(dest="XXX", price=585), None, Config(detection={"ceiling_pp": 600}).detection)
    assert "== XXX: from £585pp" in digest_message([(d3, None)], 2, places, "x").text


def test_email_shows_band_and_distance():
    from dataclasses import replace

    o = replace(make_offer(dest="NRT", price=390, airline="JL", transfers=1),
                destination_country="JP", distance_km=9574)
    d = evaluate(o, None, CFG.detection)
    m = digest_message([(d, None)], 2, Places({"NRT": ["Narita", "JP"], "JP": ["Japan", ""]}), "x")
    assert "Up to 1 stop · JL · Ultra long-haul · 9,574 km" in m.text
    assert "Ultra long-haul · 9,574 km" in m.html
    plain = evaluate(make_offer(dest="MAD", price=40), None, CFG.detection)  # no distance known
    assert " km" not in digest_message([(plain, None)], 2, PLACES, "x").text.split("Why flagged")[0]


# ---- fli-based Google Flights verifier -------------------------------------------------------

def test_round_trip_tuples_use_outbound_price():
    from flightfinder.providers.google_flights import _price

    out, back = SimpleNamespace(price=120.0), SimpleNamespace(price=60.0)
    assert _price((out, back)) == 120.0
    assert _price(SimpleNamespace(price=80)) == 80.0
    assert _price(SimpleNamespace(price=0)) is None and _price(SimpleNamespace()) is None
    v = GoogleFlightsVerifier(lambda f: [(SimpleNamespace(price=44.0), back), (SimpleNamespace(price=39.0), back)])
    assert v.verify(make_offer(price=40), CFG).price_pp == 39.0


def test_build_filters_maps_settings():
    from fli.models import MaxStops, SeatType, TripType

    from flightfinder.providers.google_flights import build_filters

    cfg = Config(preferences={"max_stops": 0, "cabin": "premium-economy"})
    f = build_filters(make_offer(origin="MAN", dest="MAD"), cfg, passengers=2)
    assert f.trip_type == TripType.ROUND_TRIP and len(f.flight_segments) == 2
    assert f.stops == MaxStops.NON_STOP and f.seat_type == SeatType.PREMIUM_ECONOMY
    assert f.passenger_info.adults == 2


def test_unknown_airport_is_unverified_and_city_code_falls_back():
    from dataclasses import replace

    from flightfinder.providers.google_flights import build_filters

    called = []
    v = GoogleFlightsVerifier(lambda f: called.append(f) or [])
    res = v.verify(make_offer(dest="ZZQ"), CFG)
    assert res.status == "unverified" and "doesn't know airport ZZQ" in res.note and not called
    # airport known, city code not: uses the airport
    o = replace(make_offer(dest="TYO"), destination_airport="HND")
    assert build_filters(o, CFG).flight_segments[0].arrival_airport[0][0].name == "HND"


def test_booking_url_includes_travellers_and_locale():
    from dataclasses import replace

    v = GoogleFlightsVerifier()
    url = v.booking_url(make_offer(origin="MAN", dest="MAD"), Config(travellers=2))
    assert url.startswith("https://www.google.com/travel/flights?tfs=") and "curr=GBP" in url and "gl=GB" in url
    assert url != v.booking_url(make_offer(origin="MAN", dest="MAD"), Config(travellers=1))  # passengers encoded
    fallback = v.booking_url(replace(make_offer(dest="TYO"), destination_airport=None), CFG)
    assert fallback.startswith("https://www.google.com/travel/flights?q=Flights%20from%20MAN%20to%20TYO")


def test_corporate_ca_is_passed_to_fli(monkeypatch, tmp_path):
    from pathlib import Path

    import certifi

    from flightfinder.providers.google_flights import _use_corporate_ca

    text = Path(certifi.where()).read_text()
    pem = tmp_path / "corp.pem"
    pem.write_text(text[: text.index("-----END CERTIFICATE-----") + 25] + "\n")
    monkeypatch.delenv("FLI_CA_BUNDLE", raising=False)
    monkeypatch.delenv("CORPORATE_CA_CERT", raising=False)
    import os

    _use_corporate_ca()
    assert "FLI_CA_BUNDLE" not in os.environ
    monkeypatch.setenv("CORPORATE_CA_CERT", str(pem))
    _use_corporate_ca()
    assert os.environ["FLI_CA_BUNDLE"].endswith(".pem")


def test_total_shown_before_per_person():
    m = instant_message(deal(36), 2, PLACES, None)
    assert "£72 total for 2  |  £36 per person" in m.text
    assert "<b>£72</b> total for 2 · £36 per person" in m.html


def test_overview_lists_every_destination_before_the_breakdown():
    places = Places({"MAD": ["Madrid", "ES"], "ROM": ["Rome", "IT"], "ATH": ["Athens", "GR"],
                     "ES": ["Spain", ""], "IT": ["Italy", ""], "GR": ["Greece", ""]})
    entries = [_deal_to("MAD", 38), _deal_to("MAD", 40, "STN", 40), _deal_to("ROM", 20), _deal_to("ATH", 30)]
    bar = "=" * 40
    for m in (instant_alert_message(entries, 2, places), digest_message(entries, 2, places, "Mon 05 Jan")):
        t = m.text
        assert t.startswith("4 deals to 3 destinations for 2 traveller(s)")
        head, rest = t.split(bar)
        # one overview line per destination, best saving first, with country, flag and option count
        lines = [ln for ln in head.splitlines() if " - " in ln and "from £" in ln]
        assert lines == [
            "Rome (ROM) - Italy 🇮🇹: from £20pp (80% off) · 1 option",
            "Athens (ATH) - Greece 🇬🇷: from £30pp (70% off) · 1 option",
            "Madrid (MAD) - Spain 🇪🇸: from £38pp (62% off) · 2 options",
        ]
        assert "Details:" not in head and "per person" not in head
        # the breakdown follows the bar and still has every heading, summary and detail block
        assert rest.count("\n== ") == 3 and rest.count("Details:") == 3 and "• " in rest
        assert "<hr" in m.html and m.html.index("<hr") < m.html.index("<h2")
        assert "Rome (ROM) - Italy 🇮🇹: from £20pp (80% off) · 1 option</div>" in m.html


def test_overview_skipped_for_a_single_destination_and_counts_held_back_options():
    one = digest_message([_deal_to("MAD", 38), _deal_to("MAD", 40, "STN", 40)], 2, PLACES, "x")
    assert "=" * 40 not in one.text and "<hr" not in one.html
    many = [_deal_to("MAD", 38 + i, "STN", 30 + i) for i in range(3)] + [_deal_to("ROM", 20)]
    m = instant_alert_message(many, 2, Places({"MAD": ["Madrid", "ES"], "ROM": ["Rome", "IT"]}), {"MAD": 2})
    assert "Madrid (MAD) - ES 🇪🇸: from £38pp (62% off) · 5 options" in m.text.split("=" * 40)[0]
