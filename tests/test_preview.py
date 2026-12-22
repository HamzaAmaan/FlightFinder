from datetime import date
from email import message_from_bytes, policy

from flightfinder.cli import main
from flightfinder.config import Config
from flightfinder.preview import sample_deals, write_previews

TODAY = date(2027, 1, 5)


def test_samples_cover_instant_and_digest():
    instant, digest = sample_deals(Config(), TODAY)
    assert instant and digest
    assert all(d.instant for d, _ in instant) and not any(d.instant for d, _ in digest)
    assert len({d.offer.destination for d, _ in instant}) > 1  # several destinations in one email
    statuses = {d.verification.status for d, _ in instant + digest}
    assert statuses == {"verified", "unverified"}


def test_write_previews_files(tmp_path):
    previews = {p.name: p for p in write_previews(Config(), tmp_path, TODAY)}
    assert set(previews) == {"instant", "digest"}
    inst = previews["instant"]
    assert inst.subject.startswith("FlightFinder: 🚨 ")
    html = (tmp_path / "instant.html").read_text()
    assert "<h2" in html and "Details" in html and "Madrid (MAD)" in html
    assert "Aviasales" in (tmp_path / "instant.txt").read_text()
    eml = message_from_bytes((tmp_path / "instant.eml").read_bytes(), policy=policy.default)
    assert eml.get_body(("html",)) and eml.get_body(("plain",)) and eml["Subject"].startswith("FlightFinder:")
    assert previews["digest"].subject.startswith("FlightFinder: ✈️ Digest:")


def test_preview_respects_instant_cap(tmp_path):
    cfg = Config(email={"max_instant_per_run": 1})
    write_previews(cfg, tmp_path, TODAY)
    assert (tmp_path / "instant.txt").read_text().count("Details:") == 1


def test_preview_cli(tmp_path, capsys):
    assert main(["preview", "--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "instant: FlightFinder:" in out and "digest: FlightFinder:" in out
    assert (tmp_path / "digest.eml").exists()
