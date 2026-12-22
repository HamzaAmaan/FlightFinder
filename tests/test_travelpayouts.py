import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from flightfinder.config import Config
from flightfinder.filters import apply_filters
from flightfinder.places import Places
from flightfinder.providers.base import ProviderError
from flightfinder.providers.travelpayouts import TravelpayoutsProvider, month_starts, parse_item

FIX = json.loads((Path(__file__).parent / "fixtures" / "prices_for_dates_sample.json").read_text())


class FakeResp:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


class FakeSession:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, params, headers))
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(r, Exception):
            raise r
        return r


def test_parse_item_valid_and_invalid():
    ok = parse_item(FIX["data"][0], "GBP", marker="123")
    assert ok.origin == "MAN" and ok.destination == "MAD" and ok.price_pp == 38 and ok.nights == 5
    assert ok.link.startswith("https://www.aviasales.com/search/") and "marker=123" in ok.link
    # London city code origin is normalised to the airport code
    assert parse_item(FIX["data"][1], "GBP").origin == "STN"
    assert parse_item(FIX["data"][4], "GBP") is None  # zero price
    assert parse_item(FIX["data"][5], "GBP") is None  # no return date


def test_month_starts_rolls_year():
    assert month_starts(date(2026, 11, 20), 3) == ["2026-11", "2026-12", "2027-01", "2027-02"]


def test_fetch_sends_token_and_params():
    s = FakeSession([FakeResp(200, FIX)])
    c = Config(origins=["MAN"])
    p = TravelpayoutsProvider("tok", session=s, sleep=lambda _: None)
    offers = p.fetch_offers(c)
    assert offers and s.calls[0][2]["X-Access-Token"] == "tok"
    params = s.calls[0][1]
    assert params["origin"] == "MAN" and params["currency"] == "gbp" and params["one_way"] == "false"
    assert len(s.calls) == c.trip.months_ahead + 1


def test_retries_then_succeeds():
    s = FakeSession([FakeResp(500), FakeResp(429), FakeResp(200, FIX)])
    p = TravelpayoutsProvider("tok", session=s, sleep=lambda _: None)
    assert p._get({"origin": "MAN"})["success"] is True
    assert len(s.calls) == 3


def test_bad_token_raises():
    p = TravelpayoutsProvider("bad", session=FakeSession([FakeResp(401, {})]), sleep=lambda _: None)
    with pytest.raises(ProviderError, match="token"):
        p.fetch_offers(Config(origins=["MAN"]))


def test_all_failures_raise_but_partial_failures_do_not():
    boom = requests.ConnectionError("down")
    p = TravelpayoutsProvider("t", session=FakeSession([boom]), sleep=lambda _: None, max_attempts=2)
    with pytest.raises(ProviderError, match="every"):
        p.fetch_offers(Config(origins=["MAN"], trip={"months_ahead": 1}))
    s = FakeSession([boom, boom, FakeResp(200, FIX)])
    p = TravelpayoutsProvider("t", session=s, sleep=lambda _: None, max_attempts=2)
    assert p.fetch_offers(Config(origins=["MAN"], trip={"months_ahead": 1}))
    assert p.errors


def test_deadline_stops_early():
    s = FakeSession([FakeResp(200, FIX)])
    p = TravelpayoutsProvider("t", session=s, sleep=lambda _: None)
    assert p.fetch_offers(Config(origins=["MAN"]), deadline=0.0) == []
    assert s.calls == []


def test_filters():
    offers = [parse_item(i, "GBP") for i in FIX["data"]]
    offers = [o for o in offers if o]
    places = Places(
        {"MAD": ["Madrid", "ES"], "BCN": ["Barcelona", "ES"], "JFK": ["New York", "US"], "DUB": ["Dublin", "IE"]}
    )
    today = date(2027, 1, 5)
    c = Config()
    kept = {o.destination for o in apply_filters(offers, c, places, today)}
    assert kept == {"MAD", "BCN"}  # JFK has too many stops, DUB is a 1-night trip
    c2 = Config(destinations={"include": ["MAD"]})
    assert {o.destination for o in apply_filters(offers, c2, places, today)} == {"MAD"}
    c3 = Config(destinations={"exclude": ["MAD"], "exclude_countries": []})
    assert "MAD" not in {o.destination for o in apply_filters(offers, c3, places, today)}
    c4 = Config(destinations={"include_countries": ["ES"]})
    assert {o.destination for o in apply_filters(offers, c4, places, today)} == {"MAD", "BCN"}
    c5 = Config(trip={"min_nights": 1, "max_nights": 30, "months_ahead": 1})
    assert apply_filters(offers, c5, places, today) == []  # all depart > 1 month out


def test_proxy_redirect_is_reported_not_retried():
    resp = FakeResp(403, None)
    resp.url = "https://gateway.zscaler.net/_sm_ccik?x=1"
    resp.history = [SimpleNamespace(url="https://api.travelpayouts.com/aviasales/v3/prices_for_dates")]
    s = FakeSession([resp])
    p = TravelpayoutsProvider("tok", session=s, sleep=lambda _: None)
    with pytest.raises(ProviderError, match="gateway.zscaler.net"):
        p.fetch_offers(Config(origins=["MAN", "BHX"]))
    assert len(s.calls) == 1


def test_route_nights_filter():
    from conftest import make_offer

    places = Places({"CMB": ["Colombo", "LK"], "PKR": ["Pokhara", "NP"], "MAD": ["Madrid", "ES"]})
    today = date(2027, 1, 5)
    cfg = Config(trip={"min_nights": 3, "max_nights": 14, "route_nights": {"CMB": "6,5-8", "PKR": "14,13-16"}})

    def kept(dest, nights):
        return bool(apply_filters([make_offer(dest=dest, nights=nights, days_out=30)], cfg, places, today))

    assert [n for n in range(1, 20) if kept("CMB", n)] == [5, 6, 7, 8]
    assert [n for n in range(1, 20) if kept("PKR", n)] == [13, 14, 15, 16]  # beyond global max 14
    assert [n for n in range(1, 20) if kept("MAD", n)] == list(range(3, 15))  # global range

    # DESTINATIONS_INCLUDE wins: a route_nights entry doesn't add a destination
    only_mad = Config(destinations={"include": ["MAD"]}, trip={"route_nights": {"CMB": "6,5-8"}})
    assert apply_filters([make_offer(dest="CMB", nights=6, days_out=30)], only_mad, places, today) == []


def test_filters_use_country_codes_and_attach_country():
    from conftest import make_offer

    places = Places({"HND": ["Tokyo Haneda", "JP"], "NRT": ["Tokyo Narita", "JP"], "ICN": ["Seoul", "KR"],
                     "CMB": ["Colombo", "LK"]})
    today = date(2027, 1, 5)
    offers = [make_offer(dest=d, nights=6, days_out=30) for d in ("HND", "NRT", "ICN", "CMB")]
    cfg = Config(destinations={"include": [], "exclude": ["JP"]})
    kept = apply_filters(offers, cfg, places, today)
    assert {o.destination for o in kept} == {"ICN", "CMB"}
    assert {o.destination_country for o in kept} == {"KR", "LK"}
    cfg = Config(destinations={"include": ["KR", "HND"], "exclude": ["JP"]})
    assert {o.destination for o in apply_filters(offers, cfg, places, today)} == {"ICN", "HND"}
    # country nights rule
    cfg = Config(trip={"route_nights": {"LK": "10-12"}})
    assert {o.destination for o in apply_filters(offers, cfg, places, today)} == {"HND", "NRT", "ICN"}


def test_filters_attach_distance():
    from conftest import make_offer

    places = Places({"MAN": ["Manchester", "GB", 53.354, -2.275], "NRT": ["Narita", "JP", 35.77, 140.39],
                     "TYO": ["Tokyo", "JP", 35.69, 139.69]})
    o = make_offer(origin="MAN", dest="TYO", nights=6, days_out=30, destination_airport="NRT")
    (kept,) = apply_filters([o], Config(), places, date(2027, 1, 5))
    assert kept.destination_country == "JP" and 9000 < kept.distance_km < 10000
    assert isinstance(kept.distance_km, int)
