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


class Trip(_Base):
    months_ahead: int = Field(9, ge=1, le=11)
    min_nights: int = Field(3, ge=1)
    max_nights: int = Field(14, ge=1)

    @model_validator(mode="after")
    def _order(self) -> Trip:
        if self.min_nights > self.max_nights:
            raise ValueError("min_nights must be <= max_nights")
        return self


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
        out: dict[str, float] = {}
        for key, val in v.items():
            k = key.strip().upper()
            parts = k.split("-")
            if not (1 <= len(parts) <= 2 and all(IATA_RE.match(p) for p in parts)):
                raise ValueError(f"route_ceilings key '{key}' must be 'DST' or 'ORG-DST'")
            out[k] = float(val)
        return out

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
# KEY=PRICE pairs, e.g. "JFK=250,MAN-BKK=300". Replaces the whole mapping.
MAP_OVERRIDES = {
    "ROUTE_CEILINGS": ("detection", "route_ceilings"),
}


def env_list(name: str) -> list[str] | None:
    """Parse a comma- or space-separated env var. None when unset or blank."""
    raw = os.environ.get(name, "")
    items = [x for x in re.split(r"[,\s]+", raw) if x]
    return items or None


def parse_pairs(name: str, items: list[str]) -> dict[str, str]:
    """Turn ["JFK=250", "MAN-BKK:300"] into {"JFK": "250", "MAN-BKK": "300"}."""
    out: dict[str, str] = {}
    for item in items:
        key, sep, value = item.replace(":", "=").partition("=")
        if not sep or not key or not value:
            raise ConfigError(f"{name}: '{item}' should look like ROUTE=PRICE, e.g. JFK=250 or MAN-BKK=300")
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
