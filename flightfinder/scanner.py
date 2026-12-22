"""Scan orchestration: provider -> filter -> detect -> verify -> dedupe -> notify."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime

from flightfinder.config import Config
from flightfinder.detector import detect, reprice
from flightfinder.filters import apply_filters, is_preferred_length
from flightfinder.models import Deal, deal_from_dict, deal_to_dict
from flightfinder.notifiers.email import Notifier
from flightfinder.notifiers.formatting import Entry, digest_message, group_by_route, instant_alert_message
from flightfinder.places import Places
from flightfinder.providers.base import Provider, Verifier, past
from flightfinder.store import Store

log = logging.getLogger(__name__)


@dataclass
class ScanResult:
    offers_fetched: int = 0
    offers_kept: int = 0
    deals_found: int = 0
    verified: int = 0
    unverified: int = 0
    rejected: int = 0
    instant_sent: int = 0
    instant_emails: int = 0
    queued: int = 0
    digest_sent: int = 0
    errors: list[str] = field(default_factory=list)
    deals: list[Deal] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"fetched={self.offers_fetched} kept={self.offers_kept} deals={self.deals_found} "
            f"verified={self.verified} unverified={self.unverified} rejected={self.rejected} "
            f"instant_sent={self.instant_sent} instant_emails={self.instant_emails} "
            f"queued={self.queued} digest_sent={self.digest_sent} "
            f"errors={len(self.errors)}"
        )


def _verify_deals(
    deals: list[Deal],
    config: Config,
    verifier: Verifier | None,
    deadline: float | None,
    result: ScanResult,
    urls: dict[str, str | None],
) -> list[Deal]:
    if verifier is None or not config.verification.enabled:
        return deals
    budget = config.verification.max_per_run
    out: list[Deal] = []
    ordered = sorted(deals, key=lambda d: not d.instant)  # instant deals get verified first
    for deal in ordered:
        urls[deal.offer.key] = verifier.booking_url(deal.offer, config)
        if budget <= 0 or past(deadline):
            out.append(deal)
            continue
        budget -= 1
        v = verifier.verify(deal.offer, config)
        deal.verification = v
        if v.status == "rejected":
            result.rejected += 1
            log.info("rejected %s: %s", deal.offer.key, v.note)
            continue
        if v.status == "verified":
            result.verified += 1
            if v.price_pp is not None and v.price_pp != deal.offer.price_pp:
                deal = reprice(deal, v.price_pp, config.detection)  # type: ignore[assignment]
                if deal is None:
                    result.rejected += 1
                    continue
        else:
            result.unverified += 1
        out.append(deal)
    out.sort(key=lambda d: (-(d.saving_pct or 0), d.price_pp))
    return out


def plan_instant(entries: list[Entry], config: Config) -> tuple[list[Entry], dict[str, int]]:
    """Pick which instant deals go in this scan's email.

    Returns the entries to show and, per destination, how many options were held back for the
    digest because of email.max_options_per_route. Destinations beyond email.max_instant_per_run
    (when set) are left out entirely and also go to the digest.
    """
    max_opts = config.email.max_options_per_route
    groups = group_by_route(entries)
    if config.email.max_instant_per_run is not None:
        groups = groups[: config.email.max_instant_per_run]
    shown = [e for g in groups for e in g.entries[:max_opts]]
    queued = {g.destination: len(g.entries) - max_opts for g in groups if len(g.entries) > max_opts}
    return shown, queued


def run_scan(
    config: Config,
    provider: Provider,
    verifier: Verifier | None,
    notifier: Notifier | None,
    store: Store,
    places: Places,
    now: datetime,
    dry_run: bool = False,
) -> ScanResult:
    result = ScanResult()
    start = time.monotonic()
    deadline = start + config.schedule.max_runtime_seconds
    today = now.astimezone(config.tz).date()

    if not dry_run:
        store.expire_pending(today.isoformat())

    offers = provider.fetch_offers(config, deadline)
    result.offers_fetched = len(offers)
    kept = apply_filters(offers, config, places, today)
    result.offers_kept = len(kept)

    stats = store.route_stats(now, config.detection.history_days)
    deals = detect(kept, stats, config.detection, store.best_alerted_price)
    for deal in deals:
        deal.preferred_length = is_preferred_length(deal.offer, config)
    result.deals_found = len(deals)

    urls: dict[str, str | None] = {}
    deals = _verify_deals(deals, config, verifier, deadline, result, urls)
    result.deals = deals

    if dry_run:
        return result

    store.record_offers(kept, now)

    # One instant email per scan, grouped by destination. Options beyond the per-route cap,
    # destinations beyond the per-email cap, and everything if the send fails go to the digest.
    sent: set[int] = set()
    if notifier is not None:
        shown, queued = plan_instant([(d, urls.get(d.offer.key)) for d in deals if d.instant], config)
        if shown:
            try:
                notifier.send(instant_alert_message(shown, config.travellers, places, queued))
            except Exception as exc:  # noqa: BLE001 - keep the deals for the digest instead
                log.error("instant email failed: %s", exc)
                result.errors.append(f"instant email failed: {exc}")
            else:
                result.instant_emails = 1
                for deal, url in shown:
                    store.add_alert(deal.offer, "instant", "sent", now, deal_to_dict(deal, url))
                    sent.add(id(deal))
                    result.instant_sent += 1

    for deal in deals:
        if id(deal) in sent:
            continue
        store.add_alert(deal.offer, "digest", "pending", now, deal_to_dict(deal, urls.get(deal.offer.key)))
        result.queued += 1

    if notifier is not None:
        try:
            result.digest_sent = maybe_send_digest(config, store, notifier, places, now)
        except Exception as exc:  # noqa: BLE001
            log.error("digest failed: %s", exc)
            result.errors.append(f"digest failed: {exc}")

    store.prune(now, config.detection.history_days * 2)
    return result


def maybe_send_digest(
    config: Config,
    store: Store,
    notifier: Notifier,
    places: Places,
    now: datetime,
    force: bool = False,
) -> int:
    """Send the digest once per local day, after digest_time. Returns deals included."""
    local = now.astimezone(config.tz)
    hh, mm = (int(x) for x in config.schedule.digest_time.split(":"))
    if not force:
        if (local.hour, local.minute) < (hh, mm):
            return 0
        if store.get_meta("last_digest_date") == local.date().isoformat():
            return 0
    rows = store.pending_alerts()
    if not rows:
        return 0
    best: dict[str, tuple[Deal, str | None, float]] = {}
    for r in rows:
        deal, url = deal_from_dict(json.loads(r["payload"]))
        cur = best.get(r["offer_key"])
        if cur is None or r["price_pp"] < cur[2]:
            best[r["offer_key"]] = (deal, url, r["price_pp"])
    entries = sorted(best.values(), key=lambda e: (-(e[0].saving_pct or 0), e[0].price_pp))
    shown = [(d, u) for d, u, _ in entries[: config.email.max_digest_deals]]  # None = all
    label = f"{local:%a %d %b}"
    notifier.send(digest_message(shown, config.travellers, places, label, config.email.max_options_per_route))
    store.mark_sent([r["id"] for r in rows], now)
    store.set_meta("last_digest_date", local.date().isoformat())
    return len(shown)
