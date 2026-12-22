"""Email subject/body formatting for instant alerts and daily digests."""
from __future__ import annotations

from dataclasses import dataclass
from html import escape

from flightfinder.models import Deal
from flightfinder.places import Places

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
        "dest": places.name(o.destination),
        "origin": places.name(o.origin),
        "route": f"{o.origin} → {o.destination}",
        "dates": f"{o.depart_date:%a %d %b %Y} – {o.return_date:%a %d %b %Y} ({o.nights} nights)",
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
    }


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


def _deal_text(d: dict) -> str:
    lines = [
        f"{d['origin']} to {d['dest']}  ({d['route']})",
        d["dates"],
        f"{d['pp']} per person  |  {d['total']} total for {d['travellers']}",
    ]
    if d["usual"]:
        lines.append(f"Usual price: {d['usual']} pp" + (f"  |  Saving: {d['saving']}" if d["saving"] else ""))
    meta = [x for x in (d["stops"], d["airline"]) if x]
    if meta:
        lines.append(" · ".join(meta))
    lines.append(f"Why flagged: {d['reasons']}")
    lines.append("")
    for r in d["prices"]:
        lines.append(f"{r['source']} ({r['label']}): {r['price']}")
        if r["url"]:
            lines.append(f"  {r['url']}")
    if d["price_note"]:
        lines.append(d["price_note"])
    return "\n".join(lines)


def _deal_html(d: dict) -> str:
    rows = [
        f"<h3 style='margin:0 0 4px'>{escape(d['origin'])} → {escape(d['dest'])} "
        f"<span style='color:#888;font-weight:normal'>({escape(d['route'])})</span></h3>",
        f"<div>{escape(d['dates'])}</div>",
        f"<div style='font-size:20px;margin:6px 0'><b>{escape(d['pp'])}</b> per person · "
        f"{escape(d['total'])} total for {d['travellers']}</div>",
    ]
    if d["usual"]:
        s = f" · <b style='color:#0a7d32'>{escape(d['saving'])} off</b>" if d["saving"] else ""
        rows.append(f"<div>Usual price: {escape(d['usual'])} pp{s}</div>")
    meta = [x for x in (d["stops"], d["airline"]) if x]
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
    rows.append(f"<table style='margin-top:8px;border-collapse:collapse'>{''.join(cells)}</table>")
    if d["price_note"]:
        rows.append(f"<div style='color:#888;font-size:12px;margin-top:4px'>{escape(d['price_note'])}</div>")
    return "<div style='margin:0 0 18px;padding:0 0 14px;border-bottom:1px solid #ddd'>" + "".join(rows) + "</div>"


def _wrap_html(body: str) -> str:
    return (
        "<html><body style='font-family:-apple-system,Segoe UI,Arial,sans-serif;max-width:640px'>"
        f"{body}<p style='color:#a33;font-size:13px'>{escape(WARNING)}</p></body></html>"
    )


Entry = tuple[Deal, str | None]  # (deal, Google Flights URL)


@dataclass
class RouteGroup:
    """All deals to one destination, from any origin, cheapest first."""

    destination: str
    entries: list[Entry]

    @property
    def cheapest(self) -> Deal:
        return self.entries[0][0]

    @property
    def best_saving(self) -> float:
        return max((d.saving_pct or 0) for d, _ in self.entries)


def group_by_route(entries: list[Entry]) -> list[RouteGroup]:
    """Group by destination. Groups are ordered by best saving, then cheapest price."""
    buckets: dict[str, list[Entry]] = {}
    for deal, url in entries:
        buckets.setdefault(deal.offer.destination, []).append((deal, url))
    groups = [
        RouteGroup(dest, sorted(items, key=lambda e: (e[0].price_pp, e[0].offer.depart_date)))
        for dest, items in buckets.items()
    ]
    groups.sort(key=lambda g: (-g.best_saving, g.cheapest.price_pp))
    return groups


def _from_phrase(group: RouteGroup) -> str:
    d = group.cheapest
    pct = f" ({d.saving_pct:.0f}% off)" if d.saving_pct is not None else ""
    return f"from {money(d.price_pp, d.offer.currency)}pp{pct}"


def _options(n: int) -> str:
    return f"{n} option{'s' if n != 1 else ''}"


def _group_heading(group: RouteGroup, places: Places, total: int) -> str:
    return f"{places.name(group.destination)}: {_from_phrase(group)}, {_options(total)}"


def _overflow_line(extra: list[Entry]) -> str:
    cheapest = min(extra, key=lambda e: e[0].price_pp)[0]
    n = len(extra)
    price = money(cheapest.price_pp, cheapest.offer.currency)
    return f"…and {n} more option{'s' if n != 1 else ''} from {price}pp"


def _render_group(
    group: RouteGroup, travellers: int, places: Places, max_options: int, extra_note: str | None
) -> tuple[str, str]:
    """Plain-text and HTML for one route group."""
    shown, extra = group.entries[:max_options], group.entries[max_options:]
    total = len(group.entries)
    parts = [_details(d, travellers, places, u) for d, u in shown]
    heading = _group_heading(group, places, total)
    notes = []
    if extra:
        notes.append(_overflow_line(extra))
    if extra_note:
        notes.append(extra_note)
    text = "\n\n".join(_deal_text(p) for p in parts)
    html = "".join(_deal_html(p) for p in parts)
    if total > 1:
        text = f"== {heading} ==\n\n{text}"
        html = f"<h2 style='margin:18px 0 8px'>{escape(heading)}</h2>{html}"
    if notes:
        text += "\n" + "\n".join(notes)
        html += "".join(f"<p style='color:#555'>{escape(n)}</p>" for n in notes)
    return text, html


def instant_route_message(
    entries: list[Entry], travellers: int, places: Places, queued_extra: int = 0
) -> Message:
    """One instant email for one destination. `queued_extra` options were held back for the digest."""
    group = group_by_route(entries)[0]
    total = len(group.entries) + queued_extra
    if total == 1:
        subject = subject_for(group.cheapest, places)
    else:
        subject = f"🚨 {places.name(group.destination)} {_from_phrase(group)}, {_options(total)}"
    plural = "s" if queued_extra != 1 else ""
    note = f"{queued_extra} more option{plural} will be in the daily digest." if queued_extra else None
    text, html = _render_group(group, travellers, places, len(group.entries), note)
    return Message(subject=subject, text=text + "\n\n" + WARNING, html=_wrap_html(html))


def instant_message(deal: Deal, travellers: int, places: Places, google_url: str | None) -> Message:
    return instant_route_message([(deal, google_url)], travellers, places)


def digest_message(
    deals: list[Entry], travellers: int, places: Places, date_label: str, max_options: int = 10
) -> Message:
    groups = group_by_route(deals)
    n, k = len(deals), len(groups)
    subject = f"✈️ Digest: {n} deal{'s' if n != 1 else ''} to {k} destination{'s' if k != 1 else ''} ({date_label})"
    best = groups[0]
    if best.best_saving:
        subject += f", best {places.name(best.destination)} {best.best_saving:.0f}% off"
    rendered = [_render_group(g, travellers, places, max_options, None) for g in groups]
    text = "\n\n---\n\n".join(t for t, _ in rendered) + "\n\n" + WARNING
    heading = (
        f"<h1 style='font-size:20px'>{n} deal{'s' if n != 1 else ''} to {k} "
        f"destination{'s' if k != 1 else ''} for {travellers} traveller(s)</h1>"
    )
    html = _wrap_html(heading + "".join(h for _, h in rendered))
    return Message(subject=subject, text=text, html=html)
