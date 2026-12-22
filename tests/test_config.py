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


def _write(tmp_path, data):
    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump(data))
    return p


@pytest.fixture
def no_overrides(monkeypatch):
    monkeypatch.delenv("DESTINATIONS_INCLUDE", raising=False)
    monkeypatch.delenv("DESTINATIONS_EXCLUDE", raising=False)
    monkeypatch.delenv("ROUTE_CEILINGS", raising=False)
    monkeypatch.delenv("ROUTE_NIGHTS", raising=False)
    return monkeypatch


def test_destinations_come_from_yaml_when_vars_unset_or_blank(tmp_path, no_overrides):
    p = _write(tmp_path, {"destinations": {"include": ["MAD"], "exclude": ["DUB"]}})
    assert load_config(p).destinations.include == ["MAD"]
    no_overrides.setenv("DESTINATIONS_INCLUDE", "")  # how GitHub passes an unset variable
    no_overrides.setenv("DESTINATIONS_EXCLUDE", "  ")
    c = load_config(p)
    assert c.destinations.include == ["MAD"] and c.destinations.exclude == ["DUB"]


def test_destination_vars_replace_yaml_lists(tmp_path, no_overrides):
    p = _write(tmp_path, {"destinations": {"include": ["MAD"], "exclude": ["DUB", "GB"]}})
    no_overrides.setenv("DESTINATIONS_INCLUDE", "bcn, lis ROM jp")
    c = load_config(p)
    assert c.destinations.include == ["BCN", "LIS", "ROM", "JP"] and c.destinations.exclude == ["DUB", "GB"]
    no_overrides.setenv("DESTINATIONS_EXCLUDE", "AMS")
    c = load_config(p)
    assert c.destinations.exclude == ["AMS"]  # replaces the whole list, including GB


def test_legacy_country_lists_merge_into_include_exclude(tmp_path, no_overrides):
    p = _write(tmp_path, {"destinations": {"include": ["HND"], "include_countries": ["kr"],
                                           "exclude": [], "exclude_countries": ["GB", "JP"]}})
    d = load_config(p).destinations
    assert d.include == ["HND", "KR"] and d.exclude == ["GB", "JP"]
    with pytest.raises(ConfigError):
        load_config(_write(tmp_path, {"destinations": {"exclude_countries": ["GBR"]}}))


@pytest.mark.parametrize("bad", ["G", "GBRX", "G1", "M-AD"])
def test_destination_codes_must_be_2_or_3_letters(tmp_path, no_overrides, bad):
    with pytest.raises(ConfigError, match="2-letter country code"):
        load_config(_write(tmp_path, {"destinations": {"include": [bad]}}))


def test_default_excludes_gb():
    assert Config().destinations.exclude == ["GB"]


@pytest.mark.parametrize(
    "include, exclude, cases",
    [
        # anywhere except Japan
        ([], ["JP"], {("HND", "JP"): False, ("NRT", "JP"): False, ("MAD", "ES"): True}),
        # only Japan, minus Narita
        (["JP"], ["NRT"], {("HND", "JP"): True, ("NRT", "JP"): False, ("MAD", "ES"): False}),
        # Korea plus Haneda, Japan otherwise excluded (airport include beats country exclude)
        (["KR", "HND"], ["JP"], {("HND", "JP"): True, ("NRT", "JP"): False, ("ICN", "KR"): True}),
        # airport exclude beats airport include
        (["HND"], ["HND"], {("HND", "JP"): False}),
        # unknown country: country include can't match, country exclude can't apply
        (["JP"], [], {("XXX", None): False}),
        ([], ["JP"], {("XXX", None): True}),
    ],
)
def test_destinations_allows(include, exclude, cases):
    from flightfinder.config import Destinations

    d = Destinations(include=include, exclude=exclude)
    for (code, country), expected in cases.items():
        assert d.allows([code], country) is expected, (include, exclude, code)


def test_route_keys_accept_countries_and_order():
    from flightfinder.config import route_keys

    t = Trip(route_nights={"lk": "6,5-8", "MAN-LK": "9-11", "CMB": "10-12", "MAN-CMB": "13-15"})
    assert set(t.route_nights) == {"LK", "MAN-LK", "CMB", "MAN-CMB"}
    assert t.nights_for("MAN", ["CMB"], "LK").min == 13      # ORG-DST
    assert t.nights_for("BHX", ["CMB"], "LK").min == 10      # DST
    assert t.nights_for("MAN", ["KDY"], "LK").min == 9       # ORG-CC
    assert t.nights_for("BHX", ["KDY"], "LK").min == 5       # CC
    assert t.nights_for("BHX", ["KDY"], None).min == 3       # unknown country: global
    assert route_keys("MAN", ["TYO", "HND"], "JP") == ["MAN-TYO", "MAN-HND", "TYO", "HND", "MAN-JP", "JP"]
    for bad in ("LK-CMB", "GB-JP", "GBR-", "J"):
        with pytest.raises(ValueError):
            Trip(route_nights={bad: "5-8"})


def test_destination_vars_work_without_destinations_block(tmp_path, no_overrides):
    no_overrides.setenv("DESTINATIONS_EXCLUDE", "DUB")
    assert load_config(_write(tmp_path, {"travellers": 2})).destinations.exclude == ["DUB"]


def test_invalid_destination_var_is_rejected(tmp_path, no_overrides):
    no_overrides.setenv("DESTINATIONS_INCLUDE", "MAD,Madrid")
    with pytest.raises(ConfigError, match="airport/city code"):
        load_config(_write(tmp_path, {}))


def test_route_ceilings_var(tmp_path, no_overrides):
    p = _write(tmp_path, {"detection": {"route_ceilings": {"JFK": 300}, "ceiling_pp": 40}})
    assert load_config(p).detection.route_ceilings == {"JFK": 300.0}
    no_overrides.setenv("ROUTE_CEILINGS", "")
    assert load_config(p).detection.route_ceilings == {"JFK": 300.0}
    no_overrides.setenv("ROUTE_CEILINGS", "bkk=350, MAN-NYC:220.5")
    c = load_config(p)
    assert c.detection.route_ceilings == {"BKK": 350.0, "MAN-NYC": 220.5}  # replaces, not merges
    assert c.detection.ceiling_pp == 40


@pytest.mark.parametrize("value", ["JFK", "JFK=", "=250", "JFK=cheap", "NEWYORK=250"])
def test_route_ceilings_var_rejects_bad_values(tmp_path, no_overrides, value):
    no_overrides.setenv("ROUTE_CEILINGS", value)
    with pytest.raises(ConfigError):
        load_config(_write(tmp_path, {}))


# ---- trip.route_nights / ROUTE_NIGHTS ------------------------------------------------------

from flightfinder.config import NightRange, Trip, parse_nights  # noqa: E402


@pytest.mark.parametrize(
    "value, expected",
    [
        ("6,5-8", {"min": 5, "max": 8, "preferred": 6}),
        ("5-8,6", {"min": 5, "max": 8, "preferred": 6}),
        ("5 - 8", {"min": 5, "max": 8}),
        ("6", {"min": 6, "max": 6, "preferred": 6}),
    ],
)
def test_parse_nights(value, expected):
    assert parse_nights(value) == expected


@pytest.mark.parametrize("value", ["", "a", "6,7", "5-8,6-9", "6;5-8", "5-"])
def test_parse_nights_rejects(value):
    with pytest.raises(ValueError):
        parse_nights(value)


def test_route_nights_yaml_forms_and_validation(tmp_path, no_overrides):
    p = _write(tmp_path, {"trip": {"route_nights": {"cmb": "6,5-8", "MAN-PKR": 14, "BKK": {"min": 9, "max": 12}}}})
    rn = load_config(p).trip.route_nights
    assert rn["CMB"] == NightRange(min=5, max=8, preferred=6)
    assert rn["MAN-PKR"] == NightRange(min=14, max=14, preferred=14)
    assert rn["BKK"].preferred is None
    for bad in ({"CMB": "9,5-8"}, {"CMB": "8-5"}, {"COLOMBO": "5-8"}, {"CMB": "x"}):
        with pytest.raises(ConfigError):
            load_config(_write(tmp_path, {"trip": {"route_nights": bad}}))


def test_nights_for_precedence():
    t = Trip(min_nights=3, max_nights=14, route_nights={"CMB": "6,5-8", "MAN-CMB": "10-12"})
    assert t.nights_for("MAN", ["CMB"]) == NightRange(min=10, max=12)  # route beats destination
    assert t.nights_for("BHX", ["CMB"]).preferred == 6
    assert t.nights_for("BHX", ["XYZ", "CMB"]).min == 5  # matches the airport code too
    assert t.nights_for("BHX", ["MAD"]) == NightRange(min=3, max=14)  # global


def test_route_nights_var(tmp_path, no_overrides):
    p = _write(tmp_path, {"trip": {"route_nights": {"BKK": "10-12"}}})
    no_overrides.setenv("ROUTE_NIGHTS", "")
    assert set(load_config(p).trip.route_nights) == {"BKK"}
    no_overrides.setenv("ROUTE_NIGHTS", "CMB=6,5-8; pkr = 14,13-16 ;")
    rn = load_config(p).trip.route_nights
    assert set(rn) == {"CMB", "PKR"}  # replaces, not merges
    assert rn["PKR"] == NightRange(min=13, max=16, preferred=14)
    no_overrides.setenv("ROUTE_NIGHTS", "CMB")
    with pytest.raises(ConfigError, match="CMB=6,5-8"):
        load_config(p)
    no_overrides.setenv("ROUTE_NIGHTS", "CMB=9,5-8")
    with pytest.raises(ConfigError):
        load_config(p)
