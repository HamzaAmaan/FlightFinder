"""Command line interface: python -m flightfinder <command>."""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import UTC, datetime

from dotenv import load_dotenv

from flightfinder.config import (
    SEMICOLON_SEPARATED,
    Config,
    ConfigError,
    Secrets,
    active_overrides,
    load_config,
)
from flightfinder.models import Deal
from flightfinder.notifiers.email import GmailNotifier
from flightfinder.notifiers.formatting import Message, instant_message, money
from flightfinder.places import Places
from flightfinder.providers.base import ProviderError
from flightfinder.providers.google_flights import GoogleFlightsVerifier
from flightfinder.providers.travelpayouts import TravelpayoutsProvider
from flightfinder.scanner import ScanResult, maybe_send_digest, run_scan
from flightfinder.store import Store

log = logging.getLogger("flightfinder")


def _now() -> datetime:
    return datetime.now(UTC)


def _print_deals(result: ScanResult, config: Config, places: Places) -> None:
    if not result.deals:
        print("No deals found this run.")
        return
    for d in result.deals:
        o = d.offer
        v = d.verification.status if d.verification else "not checked"
        saving = f"{d.saving_pct:.0f}% off" if d.saving_pct is not None else "no history yet"
        tag = "INSTANT" if d.instant else "digest "
        if d.preferred_length:
            saving += " ★preferred"
        if o.distance_km is not None:
            saving += f" {d.band or ''} {o.distance_km:,.0f}km".replace("  ", " ")
        google = f" google={money(d.google_price_pp, o.currency)}pp" if d.google_price_pp is not None else ""
        print(
            f"[{tag}] {o.origin}->{places.name(o.destination)} ({o.destination}) "
            f"{o.depart_date}..{o.return_date} aviasales={money(o.price_pp, o.currency)}pp{google} "
            f"(total {money(d.price_pp * config.travellers, o.currency)}) {saving} [{v}]"
        )


def cmd_check_config(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    print(config.model_dump_json(indent=2))
    overrides = active_overrides()
    print("\nOverrides from environment:")
    if not overrides:
        print("  none (using config.yaml)")
    for name, items in overrides.items():
        sep = "; " if name in SEMICOLON_SEPARATED else ", "
        print(f"  {name} = {sep.join(items)}")
    secrets = Secrets.from_env()
    print("\nSecrets present:")
    print(f"  TRAVELPAYOUTS_TOKEN : {'yes' if secrets.provider_token else 'NO'}")
    print(f"  GMAIL_ADDRESS       : {'yes' if secrets.gmail_address else 'NO'}")
    print(f"  GMAIL_APP_PASSWORD  : {'yes' if secrets.gmail_app_password else 'NO'}")
    print(f"  ALERT_RECIPIENTS    : {len(secrets.recipients)} address(es)")
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    secrets = Secrets.from_env()
    store = Store(config.provider.database_path)
    now = _now()
    try:
        last = store.get_meta("last_scan_at")
        if last and not (args.force or args.dry_run):
            elapsed = (now - datetime.fromisoformat(last)).total_seconds() / 60
            if elapsed < config.schedule.scan_interval_minutes * 0.75:
                print(
                    f"Skipping: last scan {elapsed:.0f} min ago, "
                    f"interval is {config.schedule.scan_interval_minutes} min (use --force)."
                )
                return 0
        provider = TravelpayoutsProvider(secrets.require_provider(), secrets.marker)
        verifier = GoogleFlightsVerifier() if config.verification.enabled else None
        notifier = None
        if not args.dry_run:
            secrets.require_email()
            notifier = GmailNotifier(secrets)
        places = Places.load(store, now)
        result = run_scan(config, provider, verifier, notifier, store, places, now, args.dry_run)
        print(result.summary())
        if args.dry_run:
            _print_deals(result, config, places)
        else:
            store.set_meta("last_scan_at", now.isoformat())
        for err in provider.errors:
            print(f"provider warning: {err}", file=sys.stderr)
        return 1 if result.errors else 0
    finally:
        store.close()


def cmd_stats(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    store = Store(config.provider.database_path)
    try:
        stats = store.route_stats(_now(), config.detection.history_days)
        places = Places.load(store, _now())
        if not stats:
            print("No history yet. Run `scan` first.")
            return 0
        rows = sorted(stats.items(), key=lambda kv: -kv[1].samples)[: args.limit]
        print(f"{'route':<12}{'destination':<28}{'median pp':>10}{'samples':>9}")
        for (o, d), s in rows:
            print(f"{o + '-' + d:<12}{places.name(d)[:26]:<28}{s.median_pp:>10.0f}{s.samples:>9}")
        print(f"\n{len(stats)} routes tracked.")
        return 0
    finally:
        store.close()


def cmd_test_notify(args: argparse.Namespace) -> int:
    from datetime import date, timedelta

    from flightfinder.models import Offer, Verification

    config = load_config(args.config)
    secrets = Secrets.from_env()
    notifier = GmailNotifier(secrets)
    start = date.today() + timedelta(days=60)
    offer = Offer(
        "MAN", "MAD", start, start + timedelta(days=5), 38.0, config.preferences.currency,
        transfers=0, return_transfers=0, airline="IB",
        link="https://www.aviasales.com/", origin_airport="MAN", destination_airport="MAD",
    )
    deal = Deal(offer, 100.0, 62.0, ["TEST: sample alert, not a real fare"], True,
                Verification("verified", 38.0, "sample"))
    notifier.send(instant_message(deal, config.travellers, Places({"MAD": ["Madrid", "ES"]}), "https://www.google.com/travel/flights"))
    print(f"Sample alert sent to {', '.join(secrets.recipients)}")
    return 0


def cmd_send_digest(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    secrets = Secrets.from_env()
    store = Store(config.provider.database_path)
    try:
        now = _now()
        places = Places.load(store, now)
        n = maybe_send_digest(config, store, GmailNotifier(secrets), places, now, force=args.force)
        print(f"Digest sent with {n} deal(s)." if n else "Nothing to send.")
        return 0
    finally:
        store.close()


def cmd_preview(args: argparse.Namespace) -> int:
    import webbrowser

    from flightfinder.preview import write_previews

    config = load_config(args.config)
    previews = write_previews(config, args.out)
    for p in previews:
        print(f"{p.name}: {p.subject}")
        for path in p.paths:
            print(f"  {path}")
    print("\nOpen the .html in a browser, or the .eml in Apple Mail/Outlook to see it as an email.")
    if args.open:
        for p in previews:
            webbrowser.open(p.paths[0].resolve().as_uri())
    return 0


def cmd_notify_failure(args: argparse.Namespace) -> int:
    secrets = Secrets.from_env()
    notifier = GmailNotifier(secrets)
    body = f"The FlightFinder scan failed.\n\n{args.message}\n"
    notifier.send(Message("⚠️ Scan failed", body, f"<pre>{body}</pre>"))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="flightfinder", description=__doc__)
    p.add_argument("--config", default="config.yaml")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("check-config", help="validate and print the resolved config").set_defaults(fn=cmd_check_config)
    s = sub.add_parser("scan", help="run one scan")
    s.add_argument("--dry-run", action="store_true", help="no emails, no writes; print deals")
    s.add_argument("--force", action="store_true", help="ignore scan_interval_minutes")
    s.set_defaults(fn=cmd_scan)
    st = sub.add_parser("stats", help="show tracked routes and medians")
    st.add_argument("--limit", type=int, default=30)
    st.set_defaults(fn=cmd_stats)
    sub.add_parser("test-notify", help="send a sample alert email").set_defaults(fn=cmd_test_notify)
    d = sub.add_parser("send-digest", help="send the pending digest now")
    d.add_argument("--force", action="store_true")
    d.set_defaults(fn=cmd_send_digest)
    pv = sub.add_parser("preview", help="write sample instant and digest emails to files (sends nothing)")
    pv.add_argument("--out", default="previews", help="output folder (default: previews/)")
    pv.add_argument("--open", action="store_true", help="open the HTML previews in your browser")
    pv.set_defaults(fn=cmd_preview)
    nf = sub.add_parser("notify-failure", help="email a failure notice")
    nf.add_argument("message", nargs="?", default="See the GitHub Actions run for details.")
    nf.set_defaults(fn=cmd_notify_failure)
    return p


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        return args.fn(args)
    except (ConfigError, ProviderError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

