"""Configuration loading and validation."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

IATA_RE = re.compile(r"^[A-Z]{3}$")  # airport or city code, e.g. HND, LON
COUNTRY_RE = re.compile(r"^[A-Z]{2}$")  # ISO 3166-1 alpha-2 country code, e.g. JP, GB
# Route-setting keys: DST, ORG-DST, CC or ORG-CC (DST/ORG 3 letters, CC 2 letters).
ROUTE_KEY_RE = re.compile(r"^(?:[A-Z]{3}(?:-(?:[A-Z]{3}|[A-Z]{2}))?|[A-Z]{2})$")


def is_country(code: str) -> bool:
    return bool(COUNTRY_RE.match(code))


def route_keys(origin: str, destinations: list[str], country: str | None) -> list[str]:
    """Keys to look up for a trip, most specific first: ORG-DST, DST, ORG-CC, CC."""
    keys = [f"{origin}-{d}" for d in destinations] + list(destinations)
    if country:
        keys += [f"{origin}-{country}", country]
    return keys


class ConfigError(Exception):
    """Raised when configuration or required secrets are invalid."""


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _upper_list(values: list[str]) -> list[str]:
    return [v.strip().upper() for v in values]


class Destinations(_Base):
    """Which destinations to scan. Codes: 3 letters = airport/city, 2 letters = country."""

    include: list[str] = Field(default_factory=list)  # empty = anywhere
    exclude: list[str] = Field(default_factory=lambda: ["GB"])
    # Older settings, still accepted: merged into include / exclude.
    include_countries: list[str] = Field(default_factory=list)
    exclude_countries: list[str] = Field(default_factory=list)

    @field_validator("include", "exclude", "include_countries", "exclude_countries")
    @classmethod
    def _upper(cls, v: list[str]) -> list[str]:
        return _upper_list(v)

    @field_validator("include", "exclude")
    @classmethod
    def _codes(cls, v: list[str]) -> list[str]:
        for code in v:
            if not (IATA_RE.match(code) or COUNTRY_RE.match(code)):
                raise ValueError(
                    f"'{code}' must be a 3-letter airport/city code (e.g. HND) or a 2-letter country code (e.g. JP)"
                )
        return v

    @field_validator("include_countries", "exclude_countries")
    @classmethod
    def _countries(cls, v: list[str]) -> list[str]:
        for code in v:
            if not COUNTRY_RE.match(code):
                raise ValueError(f"'{code}' is not a 2-letter country code")
        return v

    @model_validator(mode="after")
    def _merge_legacy(self) -> Destinations:
        self.include = list(dict.fromkeys(self.include + self.include_countries))
        self.exclude = list(dict.fromkeys(self.exclude + self.exclude_countries))
        self.include_countries, self.exclude_countries = [], []
        return self

    @staticmethod
    def _split(codes: list[str]) -> tuple[set[str], set[str]]:
        return {c for c in codes if not is_country(c)}, {c for c in codes if is_country(c)}

    def allows(self, codes: list[str], country: str | None) -> bool:
        """Airport/city rules beat country rules; an exclude beats an include at the same level."""
        inc_air, inc_cty = self._split(self.include)
        exc_air, exc_cty = self._split(self.exclude)
        here = set(codes)
        if here & exc_air:
            return False
        if here & inc_air:
            return True  # e.g. include HND even though JP is excluded
        if country and country in exc_cty:
            return False
        if self.include:
            return country is not None and country in inc_cty
        return True


def _route_key(key: str) -> str:
    """Normalise and validate a DST, ORG-DST, CC or ORG-CC key."""
    k = key.strip().upper()
    if not ROUTE_KEY_RE.match(k):
        raise ValueError(
            f"'{key}' must be DST, ORG-DST, CC or ORG-CC "
            "(3-letter airport/city codes, 2-letter country codes), e.g. CMB, MAN-CMB, LK, MAN-LK"
        )
    return k


def parse_nights(value: str) -> dict[str, int]:
    """Parse 'PREFERRED,MIN-MAX', 'MIN-MAX' or 'N' (exactly N nights) into a NightRange dict."""
    preferred: int | None = None
    bounds: tuple[int, int] | None = None
    for part in (p.strip() for p in str(value).split(",")):
        m = re.fullmatch(r"(\d+)\s*-\s*(\d+)", part)
        if m and bounds is None:
            bounds = (int(m.group(1)), int(m.group(2)))
        elif part.isdigit() and preferred is None:
            preferred = int(part)
        else:
            raise ValueError(
                f"nights '{value}' should look like 6,5-8 (preferred, then range), 5-8 or 6"
            )
    if bounds is None:
        if preferred is None:
            raise ValueError(f"nights '{value}' is empty")
        bounds = (preferred, preferred)
    out = {"min": bounds[0], "max": bounds[1]}
    if preferred is not None:
        out["preferred"] = preferred
    return out


class NightRange(_Base):
    """Trip length for one destination or route, in nights."""

    min: int = Field(ge=1)
    max: int = Field(ge=1)
    preferred: int | None = None

    @model_validator(mode="before")
    @classmethod
    def _from_shorthand(cls, v):
        if isinstance(v, bool):
            raise ValueError("nights must be a number or a string like 6,5-8")
        if isinstance(v, int):
            return {"min": v, "max": v, "preferred": v}
        if isinstance(v, str):
            return parse_nights(v)
        return v

    @model_validator(mode="after")
    def _check(self) -> NightRange:
        if self.min > self.max:
            raise ValueError(f"night range {self.min}-{self.max}: min must be <= max")
        if self.preferred is not None and not self.min <= self.preferred <= self.max:
            raise ValueError(f"preferred {self.preferred} nights is outside {self.min}-{self.max}")
        return self


class Trip(_Base):
    months_ahead: int = Field(9, ge=1, le=11)
    min_nights: int = Field(3, ge=1)
    max_nights: int = Field(14, ge=1)
    # Per destination ('CMB') or route ('MAN-CMB') trip length; replaces min/max_nights there.
    route_nights: dict[str, NightRange] = Field(default_factory=dict)

    @field_validator("route_nights", mode="before")
    @classmethod
    def _keys(cls, v):
        if not isinstance(v, dict):
            raise ValueError("route_nights must be a mapping like {CMB: '6,5-8'}")
        return {_route_key(str(k)): val for k, val in v.items()}

    @model_validator(mode="after")
    def _order(self) -> Trip:
        if self.min_nights > self.max_nights:
            raise ValueError("min_nights must be <= max_nights")
        return self

    def nights_for(self, origin: str, destinations: list[str], country: str | None = None) -> NightRange:
        """Most specific match (ORG-DST, DST, ORG-CC, CC), else the global range."""
        for key in route_keys(origin, destinations, country):
            if (r := self.route_nights.get(key)) is not None:
                return r
        return NightRange(min=self.min_nights, max=self.max_nights)


class Preferences(_Base):
    cabin: Literal["economy", "premium-economy", "business", "first"] = "economy"
    max_stops: int = Field(1, ge=0, le=2)
    currency: str = "GBP"
    market: str = "gb"

    @field_validator("currency")
    @classmethod
    def _cur(cls, v: str) -> str:
        v = v.strip().upper()
        if len(v) != 3:
            raise ValueError("currency must be a 3-letter code")
        return v

    @field_validator("market")
    @classmethod
    def _mkt(cls, v: str) -> str:
        return v.strip().lower()


class DistanceBand(_Base):
    """Ceilings for trips shorter than max_km (None = no upper limit). Prices are per person."""

    max_km: float | None = Field(default=None, gt=0)
    ceiling_pp: float = Field(gt=0)
    instant_ceiling_pp: float | None = Field(default=None, gt=0)
    name: str | None = None

    @model_validator(mode="after")
    def _check(self) -> DistanceBand:
        if self.instant_ceiling_pp is not None and self.instant_ceiling_pp > self.ceiling_pp:
            raise ValueError(
                f"instant_ceiling_pp ({self.instant_ceiling_pp:g}) must be <= ceiling_pp ({self.ceiling_pp:g})"
            )
        return self


def _default_bands() -> list[DistanceBand]:
    return [
        DistanceBand(max_km=1500, ceiling_pp=50, instant_ceiling_pp=25, name="short-haul"),
        DistanceBand(max_km=4000, ceiling_pp=120, instant_ceiling_pp=60, name="medium-haul"),
        DistanceBand(max_km=8000, ceiling_pp=250, instant_ceiling_pp=150, name="long-haul"),
        DistanceBand(max_km=None, ceiling_pp=400, instant_ceiling_pp=250, name="ultra long-haul"),
    ]


class DistanceBands(_Base):
    """Price ceilings by flight distance. Used when no route_ceilings entry matches."""

    enabled: bool = True
    bands: list[DistanceBand] = Field(default_factory=_default_bands)

    @model_validator(mode="after")
    def _check(self) -> DistanceBands:
        if not self.bands:
            raise ValueError("distance_bands.bands needs at least one band")
        limits = [b.max_km for b in self.bands]
        if limits[-1] is not None:
            raise ValueError("the last distance band must have no max_km (it covers everything further)")
        if any(x is None for x in limits[:-1]):
            raise ValueError("only the last distance band may leave out max_km")
        finite = [x for x in limits[:-1] if x is not None]
        if any(b <= a for a, b in zip(finite, finite[1:], strict=False)):
            raise ValueError("distance band max_km values must increase")
        return self

    def band_for(self, km: float) -> tuple[DistanceBand, str]:
        """The band a distance falls in, and its display name."""
        lower = 0.0
        for band in self.bands:
            if band.max_km is None or km < band.max_km:
                return band, band.name or _band_label(lower, band.max_km)
            lower = band.max_km
        raise AssertionError("unreachable: the last band is open-ended")


def _band_label(lower: float, upper: float | None) -> str:
    if upper is None:
        return f"over {lower:,.0f} km"
    if lower == 0:
        return f"under {upper:,.0f} km"
    return f"{lower:,.0f}-{upper:,.0f} km"


def parse_distance_ceilings(items: list[str]) -> dict:
    """['1500=50/25', 'max=400/250'] -> a DistanceBands dict. ['off'] disables the bands."""
    if len(items) == 1 and items[0].lower() in {"off", "false", "none", "disabled", "0"}:
        return {"enabled": False}
    bands = []
    for item in items:
        key, sep, value = item.partition("=")
        if not sep:
            raise ConfigError(f"DISTANCE_CEILINGS: '{item}' is missing '=' (e.g. 1500=50/25)")
        ceiling, _, instant = value.partition("/")
        try:
            max_km = None if key.lower() in {"max", "*", "inf"} else float(key)
            band = {"max_km": max_km, "ceiling_pp": float(ceiling)}
            if instant:
                band["instant_ceiling_pp"] = float(instant)
        except ValueError:
            raise ConfigError(
                f"DISTANCE_CEILINGS: '{item}' should look like KM=CEILING/INSTANT, e.g. 1500=50/25 "
                "or max=400/250 (or set it to off)"
            ) from None
        bands.append(band)
    return {"enabled": True, "bands": bands}


def parse_resend_day(items: list[str]) -> int | None:
    """['1'] -> 1, ['off'] -> None. Range is checked by the config model (1-28)."""
    value = " ".join(items).strip().lower()
    if value in {"off", "false", "none", "disabled", "0"}:
        return None
    if not value.isdigit():
        raise ConfigError(f"RESEND_DAY: '{value}' should be a day of the month from 1 to 28, or off")
    return int(value)


class Detection(_Base):
    min_saving_pct: float = Field(40, gt=0, lt=100)
    instant_saving_pct: float = Field(60, gt=0, lt=100)
    min_samples: int = Field(10, ge=1)
    history_days: int = Field(60, ge=1)
    ceiling_pp: float | None = 50
    instant_ceiling_pp: float | None = 25
    route_ceilings: dict[str, float] = Field(default_factory=dict)
    distance_bands: DistanceBands = Field(default_factory=DistanceBands)
    realert_drop: float = Field(10, ge=0)

    @field_validator("route_ceilings")
    @classmethod
    def _keys(cls, v: dict[str, float]) -> dict[str, float]:
        return {_route_key(key): float(val) for key, val in v.items()}

    @model_validator(mode="after")
    def _order(self) -> Detection:
        if self.instant_saving_pct < self.min_saving_pct:
            raise ValueError("instant_saving_pct must be >= min_saving_pct")
        return self


class Verification(_Base):
    enabled: bool = True
    max_per_run: int = Field(8, ge=0)
    timeout_seconds: float = Field(25, gt=0)
    tolerance_pct: float = Field(25, ge=0)


class Schedule(_Base):
    scan_interval_minutes: int = Field(60, ge=1)
    digest_time: str = "08:00"
    timezone: str = "Europe/London"
    max_runtime_seconds: int = Field(100, ge=10)

    @field_validator("digest_time")
    @classmethod
    def _time(cls, v: str) -> str:
        if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", v):
            raise ValueError("digest_time must be HH:MM (24h)")
        return v

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"unknown timezone '{v}'") from exc
        return v


class EmailSettings(_Base):
    # Destinations in the one instant email per scan. None (unset) = no limit.
    max_instant_per_run: int | None = Field(None, ge=0)
    # Deals in the daily digest. None (unset) = no limit.
    max_digest_deals: int | None = Field(None, ge=1)
    max_options_per_route: int = Field(10, ge=1)  # date/airport options shown per destination
    # Day of the month (1-28) on which deals already sent are forgotten so current deals are
    # emailed again. Runs once per month on the first scan on or after this day. None = off.
    resend_day: int | None = Field(1, ge=1, le=28)


class ProviderSettings(_Base):
    results_per_query: int = Field(500, ge=1, le=1000)
    request_delay_seconds: float = Field(0.4, ge=0)
    database_path: str = "data/flightfinder.db"


class Config(_Base):
    travellers: int = Field(2, ge=1, le=9)
    origins: list[str] = Field(
        default_factory=lambda: ["BHX", "MAN", "LHR", "LGW", "STN", "LTN", "LCY", "SEN"]
    )
    destinations: Destinations = Field(default_factory=Destinations)
    trip: Trip = Field(default_factory=Trip)
    preferences: Preferences = Field(default_factory=Preferences)
    detection: Detection = Field(default_factory=Detection)
    verification: Verification = Field(default_factory=Verification)
    schedule: Schedule = Field(default_factory=Schedule)
    email: EmailSettings = Field(default_factory=EmailSettings)
    provider: ProviderSettings = Field(default_factory=ProviderSettings)

    @field_validator("origins")
    @classmethod
    def _origins(cls, v: list[str]) -> list[str]:
        v = _upper_list(v)
        if not v:
            raise ValueError("at least one origin is required")
        for code in v:
            if not IATA_RE.match(code):
                raise ValueError(f"'{code}' is not a 3-letter IATA code")
        return list(dict.fromkeys(v))

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.schedule.timezone)


@dataclass(frozen=True)
class Secrets:
    provider_token: str | None
    marker: str | None
    gmail_address: str | None
    gmail_app_password: str | None
    recipients: tuple[str, ...]

    @classmethod
    def from_env(cls) -> Secrets:
        recips = [r.strip() for r in os.environ.get("ALERT_RECIPIENTS", "").split(",") if r.strip()]
        return cls(
            provider_token=os.environ.get("TRAVELPAYOUTS_TOKEN") or None,
            marker=os.environ.get("TRAVELPAYOUTS_MARKER") or None,
            gmail_address=os.environ.get("GMAIL_ADDRESS") or None,
            gmail_app_password=(os.environ.get("GMAIL_APP_PASSWORD") or "").replace(" ", "") or None,
            recipients=tuple(recips),
        )

    def require_provider(self) -> str:
        if not self.provider_token:
            raise ConfigError("TRAVELPAYOUTS_TOKEN is not set")
        return self.provider_token

    def require_email(self) -> None:
        missing = [
            name
            for name, val in (
                ("GMAIL_ADDRESS", self.gmail_address),
                ("GMAIL_APP_PASSWORD", self.gmail_app_password),
                ("ALERT_RECIPIENTS", self.recipients),
            )
            if not val
        ]
        if missing:
            raise ConfigError(f"missing email settings: {', '.join(missing)}")


# Environment variables that replace a config.yaml setting when set to a non-empty value.
# Used for GitHub Actions repository variables (an unset variable arrives as "").
LIST_OVERRIDES = {
    "DESTINATIONS_INCLUDE": ("destinations", "include"),
    "DESTINATIONS_EXCLUDE": ("destinations", "exclude"),
}
# KEY=VALUE pairs. Replaces the whole mapping. Values are validated by the config model.
MAP_OVERRIDES = {
    "ROUTE_CEILINGS": ("detection", "route_ceilings"),  # JFK=250,MAN-BKK=300
    "ROUTE_NIGHTS": ("trip", "route_nights"),  # CMB=6,5-8;PKR=14,13-16 (values contain commas)
}
# Price ceilings by distance: KM=CEILING/INSTANT;...;max=CEILING/INSTANT, or "off".
SPECIAL_OVERRIDES = {
    "DISTANCE_CEILINGS": ("detection", "distance_bands"),
    "RESEND_DAY": ("email", "resend_day"),  # 1-28, or "off"
}
SEMICOLON_SEPARATED = {"ROUTE_NIGHTS", "DISTANCE_CEILINGS"}


def env_list(name: str) -> list[str] | None:
    """Parse a comma- or space-separated env var (';' for SEMICOLON_SEPARATED). None when blank."""
    raw = os.environ.get(name, "")
    if name in SEMICOLON_SEPARATED:
        items = [re.sub(r"\s+", "", x) for x in raw.split(";")]
        items = [x for x in items if x]
    else:
        items = [x for x in re.split(r"[,\s]+", raw) if x]
    return items or None


def parse_pairs(name: str, items: list[str]) -> dict[str, str]:
    """Turn ["JFK=250", "MAN-BKK:300"] into {"JFK": "250", "MAN-BKK": "300"}."""
    out: dict[str, str] = {}
    for item in items:
        key, sep, value = item.replace(":", "=").partition("=")
        if not sep or not key or not value:
            example = "CMB=6,5-8" if name == "ROUTE_NIGHTS" else "JFK=250 or MAN-BKK=300"
            raise ConfigError(f"{name}: '{item}' should look like ROUTE=VALUE, e.g. {example}")
        out[key] = value
    return out


def active_overrides() -> dict[str, list[str]]:
    """Env overrides that are set, as their raw items (for applying and for display)."""
    names = [*LIST_OVERRIDES, *MAP_OVERRIDES, *SPECIAL_OVERRIDES]
    return {name: items for name in names if (items := env_list(name)) is not None}


def _apply_overrides(raw: dict) -> None:
    for name, items in active_overrides().items():
        if name in SPECIAL_OVERRIDES:
            section, key = SPECIAL_OVERRIDES[name]
            value: object = (
                parse_resend_day(items) if name == "RESEND_DAY" else parse_distance_ceilings(items)
            )
        elif name in MAP_OVERRIDES:
            section, key = MAP_OVERRIDES[name]
            value = parse_pairs(name, items)
        else:
            section, key = LIST_OVERRIDES[name]
            value = items
        block = raw.get(section)
        if not isinstance(block, dict):
            block = raw[section] = {}
        block[key] = value


def load_config(path: str | Path = "config.yaml") -> Config:
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"config file not found: {p}")
    try:
        raw = yaml.safe_load(p.read_text()) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {p}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{p} must contain a mapping at the top level")
    _apply_overrides(raw)
    try:
        return Config.model_validate(raw)
    except Exception as exc:  # pydantic.ValidationError
        raise ConfigError(f"invalid config in {p}:\n{exc}") from exc
