from datetime import timedelta

from conftest import NOW, make_offer

from flightfinder.config import Detection
from flightfinder.detector import detect, evaluate, reprice
from flightfinder.models import Verification
from flightfinder.store import RouteStats, Store


def seed(store, n=12, price=100.0, dest="MAD"):
    offers = [make_offer(dest=dest, price=price + i, days_out=20 + i) for i in range(n)]
    store.record_offers(offers, NOW - timedelta(days=1))
    return offers


def test_record_dedupes_unchanged_and_median():
    s = Store()
    offers = seed(s)
    assert s.record_offers(offers, NOW - timedelta(days=1, minutes=-5)) == 0  # unchanged within 12h
    assert s.record_offers(offers, NOW + timedelta(days=1)) == len(offers)  # unchanged but old
    stats = s.route_stats(NOW + timedelta(days=1), 60)[("MAN", "MAD")]
    assert stats.samples == 12 and stats.median_pp == 105.5  # one latest value per trip


def test_stats_use_latest_price_and_window():
    s = Store()
    o = make_offer(price=100)
    s.record_offers([o], NOW - timedelta(days=90))
    assert s.route_stats(NOW, 60) == {}
    s.record_offers([make_offer(price=100)], NOW - timedelta(days=2))
    s.record_offers([make_offer(price=50)], NOW - timedelta(days=1))
    assert s.route_stats(NOW, 60)[("MAN", "MAD")].median_pp == 50


def test_prune_and_meta():
    s = Store()
    s.record_offers([make_offer()], NOW - timedelta(days=200))
    assert s.prune(NOW, 120) == 1
    assert s.get_meta("x") is None
    s.set_meta("x", "1")
    s.set_meta("x", "2")
    assert s.get_meta("x") == "2"


def test_alert_dedupe_bookkeeping():
    s = Store()
    o = make_offer()
    assert s.best_alerted_price(o.key) is None
    s.add_alert(o, "digest", "pending", NOW, {})
    assert s.best_alerted_price(o.key) == 100
    assert len(s.pending_alerts()) == 1
    s.mark_sent([s.pending_alerts()[0]["id"]], NOW)
    assert s.pending_alerts() == []


DET = Detection(ceiling_pp=None, instant_ceiling_pp=None)


def test_percentage_rule_and_boundaries():
    stats = RouteStats(100, 10)
    assert evaluate(make_offer(price=61), stats, DET) is None  # 39%
    d = evaluate(make_offer(price=60), stats, DET)  # exactly 40%
    assert d and not d.instant and round(d.saving_pct) == 40
    d = evaluate(make_offer(price=40), stats, DET)  # exactly 60%
    assert d and d.instant


def test_cold_start_uses_only_ceilings():
    cheap = make_offer(price=30)
    assert evaluate(cheap, RouteStats(100, 9), DET) is None  # not enough samples
    det = Detection(ceiling_pp=50, instant_ceiling_pp=25)
    d = evaluate(cheap, None, det)
    assert d and not d.instant and d.saving_pct is None
    assert evaluate(make_offer(price=20), None, det).instant


def test_route_ceilings_override():
    det = Detection(ceiling_pp=50, instant_ceiling_pp=None, route_ceilings={"MAD": 200, "MAN-BCN": 10})
    assert evaluate(make_offer(price=150), None, det)
    assert evaluate(make_offer(dest="BCN", price=30), None, det) is None
    assert evaluate(make_offer(dest="ROM", price=45), None, det)


def test_detect_dedupes_and_realerts_on_drop():
    stats = {("MAN", "MAD"): RouteStats(100, 20)}
    o = make_offer(price=50)
    assert len(detect([o], stats, DET, lambda k: None)) == 1
    assert detect([o], stats, DET, lambda k: 55) == []  # drop of only 5 < 10
    assert len(detect([o], stats, DET, lambda k: 60)) == 1  # drop of 10
    cheaper = make_offer(price=45)
    out = detect([o, cheaper], stats, DET, lambda k: None)
    assert len(out) == 1 and out[0].price_pp == 45  # same trip collapses to cheapest


def test_reprice_keeps_cached_price_and_rescores():
    deal = evaluate(make_offer(price=40), RouteStats(100, 10), DET)
    deal.verification = Verification("verified", 45, "fake")
    redone = reprice(deal, 45, DET)
    assert redone.cached_price_pp == 40 and redone.google_price_pp == 45 and redone.price_pp == 45
    assert round(redone.saving_pct) == 55
    assert reprice(deal, 90, DET) is None


def test_route_ceilings_by_country():
    det = Detection(ceiling_pp=50, instant_ceiling_pp=None,
                    route_ceilings={"JP": 400, "MAN-JP": 350, "HND": 300, "MAN-HND": 250})
    from dataclasses import replace

    def ceiling(origin, dest, country):
        from flightfinder.detector import ceiling_for
        return ceiling_for(replace(make_offer(origin=origin, dest=dest), destination_country=country), det)

    assert ceiling("MAN", "HND", "JP") == 250   # ORG-DST
    assert ceiling("BHX", "HND", "JP") == 300   # DST
    assert ceiling("MAN", "KIX", "JP") == 350   # ORG-CC
    assert ceiling("BHX", "KIX", "JP") == 400   # CC
    assert ceiling("BHX", "KIX", None) == 50    # country unknown: general ceiling
    def kix(origin):
        return replace(make_offer(origin=origin, dest="KIX", price=380), destination_country="JP")

    assert evaluate(kix("BHX"), None, det)  # under the JP ceiling of 400
    assert evaluate(kix("MAN"), None, det) is None  # over the MAN-JP ceiling of 350


def test_places_download_includes_countries_and_refreshes_old_cache():
    import json
    from datetime import datetime

    from flightfinder.places import Places

    class Resp:
        def __init__(self, body):
            self.body = body

        def raise_for_status(self):
            pass

        def json(self):
            return self.body

    files = {
        "countries": [{"code": "JP", "name": "Japan"}],
        "airports": [{"code": "KIX", "name": "Kansai", "country_code": "JP"}],
        "cities": [{"code": "OSA", "name": "Osaka", "country_code": "JP"}],
    }

    class Session:
        calls = 0

        def get(self, url, timeout=None):
            Session.calls += 1
            return Resp(files[url.rsplit("/", 1)[1].removesuffix(".json")])

    s = Store()
    now = datetime(2027, 1, 5)
    # an old cache without country names, fetched recently, is still refreshed
    s.set_meta("places_json", json.dumps({"OSA": ["Osaka", "JP"]}))
    s.set_meta("places_fetched_at", now.isoformat())
    p = Places.load(s, now, Session())
    assert Session.calls == 3
    assert p.name("OSA") == "Osaka" and p.country("KIX") == "JP" and p.country_name("JP") == "Japan"
    # now cached with countries: no further download
    Places.load(s, now, Session())
    assert Session.calls == 3


# ---- distance bands in detection -----------------------------------------------------------

def _far(price, km, dest="NRT", origin="BHX", country="JP"):
    from dataclasses import replace

    return replace(make_offer(origin=origin, dest=dest, price=price), destination_country=country, distance_km=km)


def test_band_ceilings_and_instant():
    det = Detection()
    d = evaluate(_far(390, 9600), None, det)
    assert d and not d.instant and d.band == "ultra long-haul"
    assert "at or under the ultra long-haul (9,600 km) GBP 400 pp ceiling" in d.reasons
    d = evaluate(_far(240, 9600), None, det)
    assert d.instant and "at or under the ultra long-haul instant ceiling of GBP 250 pp" in d.reasons
    assert evaluate(_far(410, 9600), None, det) is None
    # the same £100 fare is a deal medium-haul but not short-haul
    assert evaluate(_far(100, 2500, dest="ATH", country="GR"), None, det)
    assert evaluate(_far(100, 1200, dest="MAD", country="ES"), None, det) is None


def test_ceiling_precedence_route_then_band_then_flat():
    from flightfinder.detector import ceiling_rule, instant_ceiling_rule

    det = Detection(route_ceilings={"JP": 500})
    assert ceiling_rule(_far(0, 9600), det) == (500, "JP route")            # route beats band
    assert instant_ceiling_rule(_far(0, 9600), det) == (250, "ultra long-haul")  # band instant kept
    assert ceiling_rule(_far(0, 9600, dest="BKK", country="TH"), det)[0] == 400  # band
    assert ceiling_rule(_far(0, None, dest="BKK", country="TH"), det) == (50, "")  # unknown distance
    off = Detection(distance_bands={"enabled": False})
    assert ceiling_rule(_far(0, 9600, dest="BKK", country="TH"), off) == (50, "")
    assert instant_ceiling_rule(_far(0, 9600, dest="BKK", country="TH"), off) == (25, "")
    assert evaluate(_far(60, 9600), None, off) is None  # over the flat £50, band not used
    assert evaluate(_far(20, 9600), None, off).instant  # under the flat £25 instant


def test_band_ceiling_never_decreases_with_distance():
    from flightfinder.detector import ceiling_for

    det = Detection()
    ceilings = [ceiling_for(_far(0, km, dest="XXX", country=None), det) for km in range(0, 20001, 250)]
    assert ceilings == sorted(ceilings)


def test_haversine_and_places_distance():
    from flightfinder.places import Places, haversine_km

    assert abs(haversine_km((51.470, -0.454), (40.641, -73.778)) - 5540) < 30  # LHR-JFK
    assert haversine_km((10, 10), (10, 10)) == 0
    p = Places({"LHR": ["Heathrow", "GB", 51.470, -0.454], "JFK": ["JFK", "US", 40.641, -73.778],
                "NYC": ["New York", "US", 40.713, -74.006], "OLD": ["Old", "US"], "NUL": ["Null", "US", None, None]})
    assert abs(p.distance_km("LHR", ["JFK", "NYC"]) - 5540) < 30
    assert p.distance_km("LHR", ["OLD", "NYC"]) is not None  # skips codes without coordinates
    assert p.distance_km("LHR", ["OLD", "NUL"]) is None and p.distance_km("XXX", ["JFK"]) is None


def test_places_download_reads_coordinates_and_refreshes_cache_without_them():
    import json
    from datetime import datetime

    from flightfinder.places import Places

    class Resp:
        def __init__(self, body):
            self.body = body

        def raise_for_status(self):
            pass

        def json(self):
            return self.body

    files = {
        "countries": [{"code": "JP", "name": "Japan"}],
        "airports": [{"code": "NRT", "name": "Narita", "country_code": "JP",
                      "coordinates": {"lat": 35.77, "lon": 140.39}},
                     {"code": "BAD", "name": "Bad", "country_code": "JP", "coordinates": {"lat": "x"}}],
        "cities": [{"code": "TYO", "name": "Tokyo", "country_code": "JP", "coordinates": None}],
    }

    class Session:
        calls = 0

        def get(self, url, timeout=None):
            Session.calls += 1
            return Resp(files[url.rsplit("/", 1)[1].removesuffix(".json")])

    s = Store()
    now = datetime(2027, 1, 5)
    s.set_meta("places_json", json.dumps({"JP": ["Japan", ""], "TYO": ["Tokyo", "JP"]}))  # no coordinates
    s.set_meta("places_fetched_at", now.isoformat())
    p = Places.load(s, now, Session())
    assert Session.calls == 3
    assert p.coords("NRT") == (35.77, 140.39) and p.coords("BAD") is None and p.coords("TYO") is None


def test_clear_sent_alerts_keeps_pending_and_history():
    s = Store()
    s.record_offers([make_offer()], NOW)
    s.add_alert(make_offer(dest="MAD"), "instant", "sent", NOW, {})
    s.add_alert(make_offer(dest="ROM"), "digest", "pending", NOW, {})
    assert s.clear_sent_alerts() == 1
    assert s.best_alerted_price(make_offer(dest="MAD").key) is None
    assert len(s.pending_alerts()) == 1
    assert s.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 1
