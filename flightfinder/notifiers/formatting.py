"""Email subject/body formatting for instant alerts and daily digests."""
from __future__ import annotations

from dataclasses import dataclass
from html import escape

from flightfinder.models import Deal
from flightfinder.places import Places, flag

WARNING = (
    "Mistake fares are often cancelled by the airline. If you book, book now, "
    "don't pay for non-refundable extras (hotels, transfers) until the ticket is confirmed."
)

CURRENCY_SYMBOLS = {"GBP": "£", "EUR": "€", "USD": "$"}


def money(amount: float, currency: str) -> str:
    sym = CURRENCY_SYMBOLS.get(currency.upper())
    return f"{sym}{amount:,.0f}" if sym else f"{currency.upper()} {amount:,.0f}"


@dataclass
class Message:
    subject: str
    text: str
    html: str


def _price_rows(deal: Deal, travellers: int, google_url: str | None) -> list[dict]:
    """One row per price source, each with its own link."""
    o, v, cur = deal.offer, deal.verification, deal.offer.currency
    rows = [{
        "source": "Aviasales",
        "label": "recent-search cache",
        "price": f"{money(o.price_pp, cur)} pp · {money(o.price_pp * travellers, cur)} total for {travellers}",
        "url": o.link or None,
    }]
    g = deal.google_price_pp
    if g is not None:
        price = f"{money(g, cur)} pp · {money(g * travellers, cur)} total for {travellers}"
    else:
        price = "Not verified on Google Flights yet, check the price before booking"
        if v is not None and v.note:
            price += f" ({v.note})"
    rows.append({"source": "Google Flights", "label": "live check", "price": price, "url": google_url})
    return rows


def _price_note(deal: Deal) -> str | None:
    g, c = deal.google_price_pp, deal.cached_price_pp
    if g is None or round(g) == round(c):
        return None
    return (
        "The prices differ because Aviasales shows a fare seen in a recent search, while Google Flights "
        "is a live search and may pick different flights for the same dates. Prices can also change "
        "between this check and when you book."
    )


def _details(deal: Deal, travellers: int, places: Places, google_url: str | None) -> dict:
    o = deal.offer
    usual = money(deal.median_pp, o.currency) if deal.median_pp else None
    return {
        "origin_code": o.origin,
        "origin": places.name(o.origin),
        "dates": f"{o.depart_date:%a %d %b %Y} – {o.return_date:%a %d %b %Y} ({o.nights} nights)",
        "dates_short": f"{o.depart_date:%a %d %b} – {o.return_date:%a %d %b} ({o.nights}n)",
        "pp": money(deal.price_pp, o.currency),
        "total": money(deal.price_pp * travellers, o.currency),
        "travellers": travellers,
        "usual": usual,
        "saving": f"{deal.saving_pct:.0f}%" if deal.saving_pct is not None else None,
        "stops": _stops(o.transfers, o.return_transfers),
        "airline": o.airline,
        "prices": _price_rows(deal, travellers, google_url),
        "price_note": _price_note(deal),
        "reasons": "; ".join(deal.reasons),
        "preferred": deal.preferred_length,
        "distance": _distance_text(deal),
    }


def _distance_text(deal: Deal) -> str | None:
    """'Long-haul · 5,570 km', '5,570 km' without a band, or None when the distance is unknown."""
    km = deal.offer.distance_km
    if km is None:
        return None
    text = f"{km:,.0f} km"
    return f"{deal.band[:1].upper()}{deal.band[1:]} · {text}" if deal.band else text


def _stops(out: int | None, back: int | None) -> str | None:
    if out is None and back is None:
        return None
    worst = max(x for x in (out, back) if x is not None)
    return "Direct" if worst == 0 else f"Up to {worst} stop{'s' if worst > 1 else ''}"


def subject_for(deal: Deal, places: Places) -> str:
    o = deal.offer
    dest = places.name(o.destination)
    pct = f" ({deal.saving_pct:.0f}% off)" if deal.saving_pct is not None else ""
    return f"🚨 {dest} {money(deal.price_pp, o.currency)}pp{pct} from {o.origin}"


# ---- one option, in full ---------------------------------------------------------------------

PREFERRED_MARK = "★ preferred length"


def _detail_title(d: dict) -> str:
    title = f"{d['dates']} · from {d['origin']} ({d['origin_code']})"
    return f"{title} · {PREFERRED_MARK}" if d["preferred"] else title


def _deal_text(d: dict) -> str:
    lines = [
        _detail_title(d),
        f"{d['total']} total for {d['travellers']}  |  {d['pp']} per person",
    ]
    if d["usual"]:
        lines.append(f"Usual price: {d['usual']} pp" + (f"  |  Saving: {d['saving']}" if d["saving"] else ""))
    meta = [x for x in (d["stops"], d["airline"], d["distance"]) if x]
    if meta:
        lines.append(" · ".join(meta))
    lines.append(f"Why flagged: {d['reasons']}")
    for r in d["prices"]:
        lines.append(f"{r['source']} ({r['label']}): {r['price']}")
        if r["url"]:
            lines.append(f"  {r['url']}")
    if d["price_note"]:
        lines.append(d["price_note"])
    return "\n".join(lines)


def _deal_html(d: dict) -> str:
    rows = [
        f"<div style='font-weight:bold'>{escape(_detail_title(d))}</div>",
        f"<div style='font-size:18px;margin:4px 0'><b>{escape(d['total'])}</b> total for {d['travellers']} · "
        f"{escape(d['pp'])} per person</div>",
    ]
    if d["usual"]:
        s = f" · <b style='color:#0a7d32'>{escape(d['saving'])} off</b>" if d["saving"] else ""
        rows.append(f"<div>Usual price: {escape(d['usual'])} pp{s}</div>")
    meta = [x for x in (d["stops"], d["airline"], d["distance"]) if x]
    if meta:
        rows.append(f"<div>{escape(' · '.join(meta))}</div>")
    rows.append(f"<div style='color:#555'>Why flagged: {escape(d['reasons'])}</div>")
    cells = []
    for r in d["prices"]:
        name = escape(r["source"])
        if r["url"]:
            name = f"<a href='{escape(r['url'], quote=True)}'>{name}</a>"
        cells.append(
            f"<tr><td style='padding:2px 10px 2px 0;white-space:nowrap'><b>{name}</b>"
            f"<br><span style='color:#888;font-size:12px'>{escape(r['label'])}</span></td>"
            f"<td style='padding:2px 0'>{escape(r['price'])}</td></tr>"
        )
    rows.append(f"<table style='margin-top:6px;border-collapse:collapse'>{''.join(cells)}</table>")
    if d["price_note"]:
        rows.append(f"<div style='color:#888;font-size:12px;margin-top:4px'>{escape(d['price_note'])}</div>")
    return "<div style='margin:0 0 14px;padding:0 0 12px;border-bottom:1px solid #eee'>" + "".join(rows) + "</div>"


def _wrap_html(body: str) -> str:
    return (
        "<html><head><meta charset='utf-8'></head>"
        "<body style='font-family:-apple-system,Segoe UI,Arial,sans-serif;max-width:680px'>"
        f"{body}<p style='color:#a33;font-size:13px'>{escape(WARNING)}</p></body></html>"
    )


# ---- grouping --------------------------------------------------------------------------------

Entry = tuple[Deal, str | None]  # (deal, Google Flights URL)


@dataclass
class RouteGroup:
    """All deals to one destination, from any origin. Preferred trip lengths first, then cheapest."""

    destination: str
    entries: list[Entry]

    @property
    def cheapest(self) -> Deal:
        return min(self.entries, key=lambda e: e[0].price_pp)[0]

    @property
    def best_saving(self) -> float:
        return max((d.saving_pct or 0) for d, _ in self.entries)


def group_by_route(entries: list[Entry]) -> list[RouteGroup]:
    """Group by destination. Groups are ordered by best saving, then cheapest price."""
    buckets: dict[str, list[Entry]] = {}
    for deal, url in entries:
        buckets.setdefault(deal.offer.destination, []).append((deal, url))
    groups = [
        RouteGroup(
            dest,
            sorted(items, key=lambda e: (not e[0].preferred_length, e[0].price_pp, e[0].offer.depart_date)),
        )
        for dest, items in buckets.items()
    ]
    groups.sort(key=lambda g: (-g.best_saving, g.cheapest.price_pp))
    return groups


def _from_phrase(group: RouteGroup) -> str:
    d = group.cheapest
    pct = f" ({d.saving_pct:.0f}% off)" if d.saving_pct is not None else ""
    return f"from {money(d.price_pp, d.offer.currency)}pp{pct}"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


def _country_label(group: RouteGroup, places: Places) -> str:
    """' - Japan 🇯🇵' for the group's destination, or '' when the country is unknown."""
    cc = group.cheapest.offer.destination_country or places.country(group.destination)
    if not cc:
        return ""
    return f" - {places.country_name(cc) or cc} {flag(cc)}".rstrip()


def _group_heading(group: RouteGroup, places: Places, total: int) -> str:
    dest = places.name(group.destination)
    code = f" ({group.destination})" if dest != group.destination else ""
    return f"{dest}{code}{_country_label(group, places)}: {_from_phrase(group)} · {_plural(total, 'option')}"


def _overflow_line(extra: list[Entry]) -> str:
    cheapest = min(extra, key=lambda e: e[0].price_pp)[0]
    n = len(extra)
    price = money(cheapest.price_pp, cheapest.offer.currency)
    return f"…and {n} more option{'s' if n != 1 else ''} from {price}pp"


def _summary_line(d: dict) -> str:
    saving = f"  {d['saving']} off" if d["saving"] else ""
    star = "  ★" if d["preferred"] else ""
    return f"{d['dates_short']}  {d['origin_code']}  {d['pp']}pp ({d['total']} total){saving}{star}"


def _render_group(
    group: RouteGroup, travellers: int, places: Places, max_options: int, queued: int = 0
) -> tuple[str, str]:
    """Route heading, then a dates -> price summary, then full details per option.

    `queued` options were held back for the digest: counted in the heading and mentioned.
    """
    shown, extra = group.entries[:max_options], group.entries[max_options:]
    parts = [_details(d, travellers, places, u) for d, u in shown]
    heading = _group_heading(group, places, len(group.entries) + queued)
    notes = [_overflow_line(extra)] if extra else []
    if queued:
        notes.append(f"{queued} more option{'s' if queued != 1 else ''} will be in the daily digest.")

    # plain text
    text = [f"== {heading} ==", *(f"  • {_summary_line(p)}" for p in parts), *(f"  {n}" for n in notes)]
    text += ["", "Details:"]
    text += ["\n" + _deal_text(p) for p in parts]

    # html
    rows = "".join(
        f"<tr><td style='padding:3px 12px 3px 0'>{escape(p['dates_short'])}</td>"
        f"<td style='padding:3px 12px 3px 0'>{escape(p['origin_code'])}</td>"
        f"<td style='padding:3px 12px 3px 0'><b>{escape(p['pp'])}pp</b> ({escape(p['total'])} total)</td>"
        f"<td style='padding:3px 12px 3px 0;color:#0a7d32'>{escape(p['saving'] + ' off') if p['saving'] else ''}</td>"
        f"<td style='padding:3px 0;color:#b8860b'>{escape(PREFERRED_MARK) if p['preferred'] else ''}</td></tr>"
        for p in parts
    )
    html = (
        "<div style='margin:22px 0 10px;padding:12px;border:1px solid #ddd;border-radius:6px'>"
        f"<h2 style='margin:0 0 8px;font-size:19px'>{escape(heading)}</h2>"
        f"<table style='border-collapse:collapse;font-size:14px'>{rows}</table>"
        + "".join(f"<div style='color:#555;margin-top:4px'>{escape(n)}</div>" for n in notes)
        + "<div style='margin:12px 0 6px;color:#888;font-size:12px;text-transform:uppercase'>Details</div>"
        + "".join(_deal_html(p) for p in parts)
        + "</div>"
    )
    return "\n".join(text), html


OVERVIEW_BAR = "=" * 40


def _overview(groups: list[RouteGroup], places: Places, queued: dict[str, int]) -> tuple[str, str]:
    """One line per destination, then a horizontal bar. Empty when there's only one destination
    (the breakdown right below would just repeat it)."""
    if len(groups) < 2:
        return "", ""
    lines = [_group_heading(g, places, len(g.entries) + queued.get(g.destination, 0)) for g in groups]
    text = "\n".join(lines) + "\n\n" + OVERVIEW_BAR + "\n\n"
    html = (
        "<div style='margin:8px 0;font-size:15px;line-height:1.6'>"
        + "".join(f"<div>{escape(line)}</div>" for line in lines)
        + "</div><hr style='margin:20px 0;border:0;border-top:2px solid #bbb'>"
    )
    return text, html


def _messages(groups: list[RouteGroup], travellers: int, places: Places, max_options: int,
              queued: dict[str, int]) -> tuple[str, str]:
    """Overview of every destination, a bar, then the breakdown for each destination."""
    rendered = [
        _render_group(g, travellers, places, max_options, queued.get(g.destination, 0))
        for g in groups
    ]
    overview_text, overview_html = _overview(groups, places, queued)
    text = "\n\n" + overview_text + ("\n\n" + "-" * 40 + "\n\n").join(t for t, _ in rendered)
    return text, overview_html + "".join(h for _, h in rendered)


def _deals_heading(n: int, k: int, travellers: int) -> str:
    return f"{_plural(n, 'deal')} to {_plural(k, 'destination')} for {travellers} traveller(s)"


# ---- emails ----------------------------------------------------------------------------------

def instant_alert_message(
    entries: list[Entry], travellers: int, places: Places, queued: dict[str, int] | None = None
) -> Message:
    """One instant email for the whole scan, grouped by destination.

    `queued` maps destination -> options held back for the digest (mentioned, not shown).
    """
    queued = queued or {}
    groups = group_by_route(entries)
    n, k = len(entries), len(groups)
    if k == 1:
        g = groups[0]
        total = len(g.entries) + queued.get(g.destination, 0)
        if total == 1:
            subject = subject_for(g.cheapest, places)
        else:
            subject = f"🚨 {places.name(g.destination)} {_from_phrase(g)}, {_plural(total, 'option')}"
    else:
        names = ", ".join(f"{places.name(g.destination)} {_from_phrase(g)}" for g in groups[:3])
        more = f" +{k - 3} more" if k > 3 else ""
        subject = f"🚨 {_plural(n, 'deal')}: {names}{more}"
    text, html = _messages(groups, travellers, places, max(len(g.entries) for g in groups), queued)
    head = _deals_heading(n, k, travellers)
    return Message(
        subject=subject,
        text=head + text + "\n\n" + WARNING,
        html=_wrap_html(f"<h1 style='font-size:20px'>{escape(head)}</h1>" + html),
    )


def instant_message(deal: Deal, travellers: int, places: Places, google_url: str | None) -> Message:
    return instant_alert_message([(deal, google_url)], travellers, places)


def digest_message(
    deals: list[Entry], travellers: int, places: Places, date_label: str, max_options: int = 10
) -> Message:
    groups = group_by_route(deals)
    n, k = len(deals), len(groups)
    subject = f"✈️ Digest: {_plural(n, 'deal')} to {_plural(k, 'destination')} ({date_label})"
    best = groups[0]
    if best.best_saving:
        subject += f", best {places.name(best.destination)} {best.best_saving:.0f}% off"
    text, html = _messages(groups, travellers, places, max_options, {})
    head = _deals_heading(n, k, travellers)
    return Message(
        subject=subject,
        text=head + text + "\n\n" + WARNING,
        html=_wrap_html(f"<h1 style='font-size:20px'>{escape(head)}</h1>" + html),
    )
