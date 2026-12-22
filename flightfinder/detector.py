"""Deal detection: % below the route median plus fixed price ceilings, with re-alert dedupe."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from flightfinder.config import Detection, DistanceBand, route_keys
from flightfinder.models import Deal, Offer
from flightfinder.store import RouteStats


def band_for(offer: Offer, det: Detection) -> tuple[DistanceBand, str] | None:
    """The offer's distance band and its name, when bands are on and the distance is known."""
    if not det.distance_bands.enabled or offer.distance_km is None:
        return None
    return det.distance_bands.band_for(offer.distance_km)


def ceiling_rule(offer: Offer, det: Detection) -> tuple[float | None, str]:
    """(ceiling, label). Most specific wins: a route_ceilings key, then the distance band, then ceiling_pp."""
    rc = det.route_ceilings
    for key in route_keys(offer.origin, offer.dest_codes, offer.destination_country):
        if key in rc:
            return rc[key], f"{key} route"
    band = band_for(offer, det)
    if band is not None:
        return band[0].ceiling_pp, f"{band[1]} ({offer.distance_km:,.0f} km)"
    return det.ceiling_pp, ""


def instant_ceiling_rule(offer: Offer, det: Detection) -> tuple[float | None, str]:
    """(instant ceiling, label): the distance band's, else instant_ceiling_pp."""
    band = band_for(offer, det)
    if band is not None:
        return band[0].instant_ceiling_pp, band[1]
    return det.instant_ceiling_pp, ""


def ceiling_for(offer: Offer, det: Detection) -> float | None:
    return ceiling_rule(offer, det)[0]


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

    cur = offer.currency
    ceiling, label = ceiling_rule(offer, det)
    if ceiling is not None and offer.price_pp <= ceiling:
        where = f"{label} " if label else ""
        reasons.append(f"at or under the {where}{cur} {ceiling:.0f} pp ceiling")
    instant_ceiling, instant_label = instant_ceiling_rule(offer, det)
    if instant_ceiling is not None and offer.price_pp <= instant_ceiling:
        where = f"{instant_label} " if instant_label else ""
        reasons.append(f"at or under the {where}instant ceiling of {cur} {instant_ceiling:.0f} pp")
        instant = True

    if not reasons:
        return None
    band = band_for(offer, det)
    return Deal(
        offer=offer, median_pp=median, saving_pct=saving, reasons=reasons, instant=instant,
        band=band[1] if band else None,
    )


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
