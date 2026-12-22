"""Core data types shared across the pipeline."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Literal


@dataclass(frozen=True)
class Offer:
    """A round-trip fare for ONE passenger."""

    origin: str
    destination: str
    depart_date: date
    return_date: date
    price_pp: float
    currency: str
    transfers: int | None = None
    return_transfers: int | None = None
    airline: str | None = None
    link: str = ""
    origin_airport: str | None = None
    destination_airport: str | None = None
    destination_country: str | None = None  # 2-letter code, filled in during filtering
    distance_km: float | None = None  # origin to destination, filled in during filtering

    @property
    def dest_codes(self) -> list[str]:
        """Destination codes to match settings against: city/airport code, then the airport."""
        codes = [self.destination]
        if self.destination_airport and self.destination_airport != self.destination:
            codes.append(self.destination_airport)
        return codes

    @property
    def nights(self) -> int:
        return (self.return_date - self.depart_date).days

    @property
    def route(self) -> tuple[str, str]:
        return (self.origin, self.destination)

    @property
    def key(self) -> str:
        return f"{self.origin}-{self.destination}-{self.depart_date}-{self.return_date}"


VerifyStatus = Literal["verified", "unverified", "rejected"]


@dataclass(frozen=True)
class Verification:
    status: VerifyStatus
    price_pp: float | None = None
    note: str = ""
    google_url: str | None = None


@dataclass
class Deal:
    offer: Offer
    median_pp: float | None
    saving_pct: float | None
    reasons: list[str] = field(default_factory=list)
    instant: bool = False
    verification: Verification | None = None
    preferred_length: bool = False  # trip matches the preferred nights for its route
    band: str | None = None  # distance band name, e.g. "long-haul", when known

    @property
    def cached_price_pp(self) -> float:
        """Price from the broad scan (Travelpayouts/Aviasales cache)."""
        return self.offer.price_pp

    @property
    def google_price_pp(self) -> float | None:
        """Live Google Flights price, when the check returned one."""
        v = self.verification
        return v.price_pp if v is not None and v.status == "verified" else None

    @property
    def price_pp(self) -> float:
        """Headline price: the live Google price when verified, else the cached price."""
        g = self.google_price_pp
        return g if g is not None else self.offer.price_pp


def deal_to_dict(deal: Deal, google_url: str | None = None) -> dict:
    o = deal.offer
    v = deal.verification
    return {
        "offer": {
            "origin": o.origin,
            "destination": o.destination,
            "depart_date": o.depart_date.isoformat(),
            "return_date": o.return_date.isoformat(),
            "price_pp": o.price_pp,
            "currency": o.currency,
            "transfers": o.transfers,
            "return_transfers": o.return_transfers,
            "airline": o.airline,
            "link": o.link,
            "origin_airport": o.origin_airport,
            "destination_airport": o.destination_airport,
            "destination_country": o.destination_country,
            "distance_km": o.distance_km,
        },
        "median_pp": deal.median_pp,
        "saving_pct": deal.saving_pct,
        "reasons": deal.reasons,
        "instant": deal.instant,
        "preferred_length": deal.preferred_length,
        "band": deal.band,
        "verification": None
        if v is None
        else {"status": v.status, "price_pp": v.price_pp, "note": v.note},
        "google_url": google_url,
    }


def deal_from_dict(data: dict) -> tuple[Deal, str | None]:
    od = dict(data["offer"])
    od["depart_date"] = date.fromisoformat(od["depart_date"])
    od["return_date"] = date.fromisoformat(od["return_date"])
    v = data.get("verification")
    deal = Deal(
        offer=Offer(**od),
        median_pp=data.get("median_pp"),
        saving_pct=data.get("saving_pct"),
        reasons=list(data.get("reasons", [])),
        instant=bool(data.get("instant")),
        verification=Verification(**v) if v else None,
        preferred_length=bool(data.get("preferred_length")),
        band=data.get("band"),
    )
    return deal, data.get("google_url")
