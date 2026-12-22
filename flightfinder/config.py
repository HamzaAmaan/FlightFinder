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

IATA_RE = re.compile(r"^[A-Z]{3}$")


class ConfigError(Exception):
    """Raised when configuration or required secrets are invalid."""


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _upper_list(values: list[str]) -> list[str]:
    return [v.strip().upper() for v in values]


class Destinations(_Base):
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    include_countries: list[str] = Field(default_factory=list)
    exclude_countries: list[str] = Field(default_factory=lambda: ["GB"])

    @field_validator("include", "exclude", "include_countries", "exclude_countries")
    @classmethod
    def _upper(cls, v: list[str]) -> list[str]:
        return _upper_list(v)

    @field_validator("include", "exclude")
    @classmethod
    def _iata(cls, v: list[str]) -> list[str]:
        for code in v:
            if not IATA_RE.match(code):
                raise ValueError(f"'{code}' is not a 3-letter IATA code")
        return v


def _route_key(key: str) -> str:
    """Normalise and validate a 'DST' or 'ORG-DST' key."""
    k = key.strip().upper()
    parts = k.split("-")
    if not (1 <= len(parts) <= 2 and all(IATA_RE.match(p) for p in parts)):
        raise ValueError(f"'{key}' must be 'DST' or 'ORG-DST' (3-letter IATA codes)")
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

    def nights_for(self, origin: str, destinations: list[str]) -> NightRange:
        """Range for a trip: route key first, then destination key, else the global range."""
        for dest in destinations:
            if (r := self.route_nights.get(f"{origin}-{dest}")) is not None:
                return r
        for dest in destinations:
            if (r := self.route_nights.get(dest)) is not None:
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


class Detection(_Base):
    min_saving_pct: float = Field(40, gt=0, lt=100)
    instant_saving_pct: float = Field(60, gt=0, lt=100)
    min_samples: int = Field(10, ge=1)
    history_days: int = Field(60, ge=1)
    ceiling_pp: float | None = 50
    instant_ceiling_pp: float | None = 25
    route_ceilings: dict[str, float] = Field(default_factory=dict)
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
SEMICOLON_SEPARATED = {"ROUTE_NIGHTS"}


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
    names = [*LIST_OVERRIDES, *MAP_OVERRIDES]
    return {name: items for name in names if (items := env_list(name)) is not None}


def _apply_overrides(raw: dict) -> None:
    for name, items in active_overrides().items():
        if name in MAP_OVERRIDES:
            section, key = MAP_OVERRIDES[name]
            value: object = parse_pairs(name, items)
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
