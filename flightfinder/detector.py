"""Deal detection: % below the route median plus fixed price ceilings, with re-alert dedupe."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from flightfinder.config import Detection, route_keys
from flightfinder.models import Deal, Offer
from flightfinder.store import RouteStats


def ceiling_for(offer: Offer, det: Detection) -> float | None:
    """Most specific route ceiling (ORG-DST, DST, ORG-CC, CC), else the general ceiling."""
    rc = det.route_ceilings
    for key in route_keys(offer.origin, offer.dest_codes, offer.destination_country):
        if key in rc:
            return rc[key]
    return det.ceiling_pp


def saving_pct(price: float, median: float) -> float:
    return (median - price) / median * 100 if median > 0 else 0.0


def evaluate(offer: Offer, stats: RouteStats | None, det: Detection) -> Deal | None:
    """Return a Deal if the offer qualifies under either rule, else None."""
    reasons: list[str] = []
    median: float | None = None
    saving: float | None = None
    instant = False

    if stats and stats.samples >= det.min_samples:
        median = stats.median_pp
        saving = saving_pct(offer.price_pp, median)
        if saving >= det.min_saving_pct:
            reasons.append(f"{saving:.0f}% below the usual {offer.currency} {median:.0f} pp")
        if saving >= det.instant_saving_pct:
            instant = True

    ceiling = ceiling_for(offer, det)
    if ceiling is not None and offer.price_pp <= ceiling:
        reasons.append(f"at or under the {offer.currency} {ceiling:.0f} pp ceiling")
    if det.instant_ceiling_pp is not None and offer.price_pp <= det.instant_ceiling_pp:
        reasons.append(f"at or under the instant ceiling of {offer.currency} {det.instant_ceiling_pp:.0f} pp")
        instant = True

    if not reasons:
        return None
    return Deal(offer=offer, median_pp=median, saving_pct=saving, reasons=reasons, instant=instant)


def detect(
    offers: list[Offer],
    stats: dict[tuple[str, str], RouteStats],
    det: Detection,
    best_alerted: Callable[[str], float | None],
) -> list[Deal]:
    """Find deals, collapse duplicate trips to the cheapest, and drop already-alerted ones."""
    cheapest: dict[str, Offer] = {}
    for o in offers:
        cur = cheapest.get(o.key)
        if cur is None or o.price_pp < cur.price_pp:
            cheapest[o.key] = o
    deals: list[Deal] = []
    for o in cheapest.values():
        deal = evaluate(o, stats.get(o.route), det)
        if deal is None:
            continue
        previous = best_alerted(o.key)
        if previous is not None and o.price_pp > previous - det.realert_drop:
            continue
        deals.append(deal)
    deals.sort(key=lambda d: (-(d.saving_pct or 0), d.price_pp))
    return deals


def reprice(deal: Deal, new_price_pp: float, det: Detection) -> Deal | None:
    """Re-evaluate a deal after verification changed its price; None if it no longer qualifies."""
    updated = replace(deal.offer, price_pp=new_price_pp)
    stats = None if deal.median_pp is None else RouteStats(deal.median_pp, det.min_samples)
    redone = evaluate(updated, stats, det)
    if redone is not None:
        redone.offer = deal.offer  # keep the original cached price alongside the verified one
        redone.verification = deal.verification
        redone.preferred_length = deal.preferred_length
    return redone
