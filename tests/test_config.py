import pytest
import yaml

from flightfinder.config import Config, ConfigError, Secrets, load_config


def test_defaults():
    c = Config()
    assert c.travellers == 2
    assert c.origins == ["BHX", "MAN", "LHR", "LGW", "STN", "LTN", "LCY", "SEN"]
    assert c.trip.months_ahead == 9 and (c.trip.min_nights, c.trip.max_nights) == (3, 14)
    assert c.preferences.currency == "GBP" and c.preferences.max_stops == 1


def test_overrides_and_normalisation(tmp_path):
    p = tmp_path / "c.yaml"
    data = {"travellers": 3, "origins": ["man", "bhx", "man"], "preferences": {"currency": "eur"}}
    p.write_text(yaml.safe_dump(data))
    c = load_config(p)
    assert c.travellers == 3 and c.origins == ["MAN", "BHX"] and c.preferences.currency == "EUR"


@pytest.mark.parametrize(
    "data",
    [
        {"origins": ["MANC"]},
        {"origins": []},
        {"travellers": 0},
        {"trip": {"min_nights": 10, "max_nights": 3}},
        {"detection": {"min_saving_pct": 70, "instant_saving_pct": 60}},
        {"schedule": {"digest_time": "8am"}},
        {"schedule": {"timezone": "Mars/Base"}},
        {"detection": {"route_ceilings": {"NOPE1": 5}}},
        {"unknown_key": 1},
    ],
)
def test_rejects_bad_values(tmp_path, data):
    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump(data))
    with pytest.raises(ConfigError):
        load_config(p)


def test_missing_file():
    with pytest.raises(ConfigError):
        load_config("nope.yaml")


def test_repo_config_is_valid():
    assert load_config("config.yaml").travellers == 2


def test_secrets(monkeypatch):
    monkeypatch.setenv("GMAIL_ADDRESS", "a@gmail.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "abcd efgh ijkl mnop")
    monkeypatch.setenv("ALERT_RECIPIENTS", "a@gmail.com, b@x.com")
    monkeypatch.delenv("TRAVELPAYOUTS_TOKEN", raising=False)
    s = Secrets.from_env()
    assert s.gmail_app_password == "abcdefghijklmnop" and s.recipients == ("a@gmail.com", "b@x.com")
    s.require_email()
    with pytest.raises(ConfigError):
        s.require_provider()
