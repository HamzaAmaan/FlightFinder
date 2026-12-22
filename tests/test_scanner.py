import json
from datetime import timedelta

from conftest import NOW, make_offer

from flightfinder.config import Config
from flightfinder.models import Verification
from flightfinder.notifiers.email import Notifier
from flightfinder.places import Places
from flightfinder.providers.base import Provider, Verifier
from flightfinder.scanner import maybe_send_digest, run_scan
from flightfinder.store import Store

PLACES = Places({"MAD": ["Madrid", "ES"], "ROM": ["Rome", "IT"], "ATH": ["Athens", "GR"]})


class FakeProvider(Provider):
    def __init__(self, offers):
        self.offers = offers

    def fetch_offers(self, config, deadline=None):
        return self.offers


class FakeVerifier(Verifier):
    def __init__(self, status="verified", price=None):
        self.status, self.price, self.calls = status, price, 0

    def verify(self, offer, config):
        self.calls += 1
        return Verification(self.status, self.price or offer.price_pp, "fake", "https://g")

    def booking_url(self, offer, config):
        return "https://g"


class FakeNotifier(Notifier):
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send(self, message):
        if self.fail:
            raise RuntimeError("smtp down")
        self.sent.append(message)


def seeded_store(dest="MAD", n=12):
    s = Store()
    s.record_offers([make_offer(dest=dest, price=100 + i, days_out=20 + i) for i in range(n)], NOW - timedelta(days=2))
    return s


def run(offers, store=None, verifier=None, notifier=None, config=None, now=NOW, dry=False):
    store = store or seeded_store()
    notifier = notifier if notifier is not None else FakeNotifier()
    res = run_scan(config or Config(), FakeProvider(offers), verifier, notifier, store, PLACES, now, dry)
    return res, store, notifier


def test_instant_alert_sent_once_then_deduped():
    cheap = make_offer(dest="MAD", price=40, days_out=45)
    res, store, n = run([cheap], verifier=FakeVerifier())
    assert res.instant_sent == 1 and len(n.sent) == 1 and "Madrid" in n.sent[0].subject
    res2, _, n2 = run([cheap], store=store, verifier=FakeVerifier(), now=NOW + timedelta(hours=1))
    assert res2.deals_found == 0 and n2.sent == []
    cheaper = make_offer(dest="MAD", price=28, days_out=45)
    res3, _, n3 = run([cheaper], store=store, verifier=FakeVerifier(), now=NOW + timedelta(hours=2))
    assert res3.instant_sent == 1  # dropped by >= £10


def test_digest_queue_and_send_once_per_day():
    mid = make_offer(dest="MAD", price=55, days_out=45)  # ~48% off: digest only
    early = NOW.replace(hour=6)  # before 08:00 digest time (Europe/London == UTC in January)
    res, store, n = run([mid], now=early)
    assert res.queued == 1 and res.instant_sent == 0 and n.sent == []
    assert maybe_send_digest(Config(), store, n, PLACES, NOW) == 1
    assert "Digest" in n.sent[0].subject
    assert maybe_send_digest(Config(), store, n, PLACES, NOW + timedelta(hours=1)) == 0


def test_rejected_deals_are_dropped_and_unverified_flagged():
    cheap = make_offer(dest="MAD", price=40, days_out=45)
    res, store, n = run([cheap], verifier=FakeVerifier("rejected"))
    assert res.rejected == 1 and n.sent == [] and store.pending_alerts() == []
    res, store, n = run([cheap], verifier=FakeVerifier("unverified"))
    assert res.unverified == 1 and len(n.sent) == 1 and "Not verified" in n.sent[0].text


def test_verification_cap():
    offers = [make_offer(dest="MAD", price=30 + i, days_out=40 + i) for i in range(5)]
    v = FakeVerifier()
    cfg = Config(verification={"max_per_run": 2})
    res, _, _ = run(offers, verifier=v, config=cfg)
    assert v.calls == 2 and res.deals_found == 5


def test_notifier_failure_keeps_deal_for_digest():
    cheap = make_offer(dest="MAD", price=40, days_out=45)
    res, store, _ = run([cheap], notifier=FakeNotifier(fail=True), now=NOW.replace(hour=6))
    assert res.instant_sent == 0 and res.queued == 1 and res.errors


def test_several_destinations_go_in_one_instant_email():
    offers = [make_offer(dest=dst, price=20 + i, days_out=40 + i) for i, dst in enumerate(["MAD", "ROM", "ATH"])]
    res, _, n = run(offers, store=Store(), now=NOW.replace(hour=6))
    assert len(n.sent) == 1 and res.instant_emails == 1 and res.instant_sent == 3 and res.queued == 0
    assert n.sent[0].subject.startswith("🚨 3 deals:")
    assert all(f"== {name}" in n.sent[0].text for name in ("Madrid", "Rome", "Athens"))


def test_instant_cap_limits_destinations_and_rolls_into_digest():
    store = Store()
    offers = [make_offer(dest=dst, price=20 + i, days_out=40 + i) for i, dst in enumerate(["MAD", "ROM", "ATH"])]
    cfg = Config(email={"max_instant_per_run": 1})
    res, _, n = run(offers, store=store, config=cfg, now=NOW.replace(hour=6))
    assert res.instant_emails == 1 and res.instant_sent == 1 and res.queued == 2 and len(n.sent) == 1


def test_same_destination_from_several_airports_is_one_email():
    origins = ["MAN", "STN", "BHX"]
    # Under the £25 instant ceiling, so all three are instant without needing price history.
    offers = [make_offer(origin=o, dest="MAD", price=20 + i, days_out=40 + i) for i, o in enumerate(origins)]
    res, store, n = run(offers, store=Store(), now=NOW.replace(hour=6))
    assert len(n.sent) == 1 and res.instant_emails == 1 and res.instant_sent == 3 and res.queued == 0
    assert n.sent[0].subject == "🚨 Madrid from £20pp, 3 options"
    assert all(code in n.sent[0].text for code in ("MAN", "STN", "BHX"))


def test_options_beyond_route_cap_go_to_digest():
    offers = [make_offer(dest="MAD", price=30 + i, days_out=40 + i) for i in range(4)]
    cfg = Config(email={"max_options_per_route": 2})
    res, store, n = run(offers, config=cfg, now=NOW.replace(hour=6))
    assert len(n.sent) == 1 and res.instant_sent == 2 and res.queued == 2
    assert "4 options" in n.sent[0].subject and "2 more options will be in the daily digest." in n.sent[0].text
    assert len(store.pending_alerts()) == 2


def test_dry_run_writes_nothing():
    cheap = make_offer(dest="MAD", price=40, days_out=45)
    store = seeded_store()
    before = store.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    res, _, n = run([cheap], store=store, dry=True)
    assert res.deals_found == 1 and n.sent == []
    assert store.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == before
    assert store.conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == 0


def test_cold_start_ceiling_deal_goes_through():
    cheap = make_offer(dest="ATH", price=20, days_out=45)
    res, _, n = run([cheap], store=Store())
    assert res.instant_sent == 1 and "ATH" in json.dumps(n.sent[0].text) or "Athens" in n.sent[0].text


def test_history_accumulates_across_scans():
    s = Store()
    offers = [make_offer(dest="ROM", price=200 + i, days_out=30 + i) for i in range(3)]
    run(offers, store=s, notifier=FakeNotifier())
    run(offers, store=s, notifier=FakeNotifier(), now=NOW + timedelta(days=1))
    assert s.route_stats(NOW + timedelta(days=1), 60)[("MAN", "ROM")].samples == 3


def test_instant_cap_unset_means_no_limit():
    from flightfinder.scanner import plan_instant

    entries = [(make_offer(dest=d, price=20, days_out=40), None) for d in ["MAD", "ROM", "ATH", "LIS", "BCN"]]
    entries = [(evaluate_instant(o), u) for o, u in entries]
    assert Config().email.max_instant_per_run is None
    shown, queued = plan_instant(entries, Config())
    assert len(shown) == 5 and queued == {}
    shown, _ = plan_instant(entries, Config(email={"max_instant_per_run": 2}))
    assert len(shown) == 2


def evaluate_instant(offer):
    from flightfinder.detector import evaluate

    return evaluate(offer, None, Config().detection)


def _queue_digest(n):
    store = Store()
    # £40: under the £50 ceiling (a deal) but over the £25 instant ceiling, so it goes to the digest
    dests = ["MAD", "ROM", "ATH", "LIS", "BCN"][:n]
    offers = [make_offer(dest=d, price=40, days_out=40 + i) for i, d in enumerate(dests)]
    run(offers, store=store, notifier=FakeNotifier(), now=NOW.replace(hour=6))  # before digest time: queued
    return store


def test_digest_uncapped_when_unset():
    assert Config().email.max_digest_deals is None
    store = _queue_digest(5)
    assert len(store.pending_alerts()) == 5
    assert maybe_send_digest(Config(), store, FakeNotifier(), PLACES, NOW) == 5


def test_digest_cap_when_set():
    store = _queue_digest(5)
    n = FakeNotifier()
    assert maybe_send_digest(Config(email={"max_digest_deals": 2}), store, n, PLACES, NOW) == 2
    assert store.pending_alerts() == []  # all marked sent, extras dropped


def test_preferred_length_marked_listed_first_and_kept_in_digest():
    from flightfinder.models import deal_from_dict, deal_to_dict

    cfg = Config(trip={"route_nights": {"CMB": "6,5-8"}}, destinations={"exclude_countries": []})
    # 6-night trip is dearer than the 5-night one but should still be listed first
    offers = [make_offer(dest="CMB", price=20, nights=5, days_out=40),
              make_offer(dest="CMB", price=24, nights=6, days_out=50),
              make_offer(dest="CMB", price=21, nights=9, days_out=60)]  # outside 5-8: filtered out
    res, store, n = run(offers, store=Store(), config=cfg, now=NOW.replace(hour=6))
    assert res.offers_kept == 2 and len(n.sent) == 1
    text = n.sent[0].text
    summary = text.split("Details:")[0]
    lines = [ln for ln in summary.splitlines() if ln.strip().startswith("•")]
    assert "£24pp" in lines[0] and lines[0].rstrip().endswith("★") and "★" not in lines[1]
    assert "from £20pp" in summary  # heading still shows the cheapest
    assert "★ preferred length" in text and "★ preferred length" in n.sent[0].html
    pref = next(d for d in res.deals if d.preferred_length)
    assert deal_from_dict(deal_to_dict(pref))[0].preferred_length is True
