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


def _details(deal: Deal, travellers: int, places: Places, google_url: str | None) -> dict:
    o = deal.offer
    v = deal.verification
    usual = money(deal.median_pp, o.currency) if deal.median_pp else None
    if v is not None and v.status == "verified":
        verification = f"Verified: {v.note}"
    else:
        verification = "Not verified on Google Flights yet, check the price before booking"
        if v is not None and v.note:
            verification += f" ({v.note})"
    return {
        "dest": places.name(o.destination),
        "origin": places.name(o.origin),
        "route": f"{o.origin} → {o.destination}",
        "dates": f"{o.depart_date:%a %d %b %Y} – {o.return_date:%a %d %b %Y} ({o.nights} nights)",
        "pp": money(o.price_pp, o.currency),
        "total": money(o.price_pp * travellers, o.currency),
        "travellers": travellers,
        "usual": usual,
        "saving": f"{deal.saving_pct:.0f}%" if deal.saving_pct is not None else None,
        "stops": _stops(o.transfers, o.return_transfers),
        "airline": o.airline,
        "verification": verification,
        "links": [(n, u) for n, u in (("Aviasales", o.link), ("Google Flights", google_url)) if u],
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
    return f"🚨 {dest} {money(o.price_pp, o.currency)}pp{pct} from {o.origin}"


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
    lines.append(d["verification"])
    lines += [f"{n}: {u}" for n, u in d["links"]]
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
    rows.append(f"<div style='color:#555'>{escape(d['verification'])}</div>")
    if d["links"]:
        links = " · ".join(f"<a href='{escape(u, quote=True)}'>{escape(n)}</a>" for n, u in d["links"])
        rows.append(f"<div style='margin-top:6px'>{links}</div>")
    return "<div style='margin:0 0 18px;padding:0 0 14px;border-bottom:1px solid #ddd'>" + "".join(rows) + "</div>"


def _wrap_html(body: str) -> str:
    return (
        "<html><body style='font-family:-apple-system,Segoe UI,Arial,sans-serif;max-width:640px'>"
        f"{body}<p style='color:#a33;font-size:13px'>{escape(WARNING)}</p></body></html>"
    )


def instant_message(deal: Deal, travellers: int, places: Places, google_url: str | None) -> Message:
    d = _details(deal, travellers, places, google_url)
    return Message(
        subject=subject_for(deal, places),
        text=_deal_text(d) + "\n\n" + WARNING,
        html=_wrap_html(_deal_html(d)),
    )


def digest_message(
    deals: list[tuple[Deal, str | None]], travellers: int, places: Places, date_label: str
) -> Message:
    n = len(deals)
    best = max(deals, key=lambda x: x[0].saving_pct or 0)[0]
    subject = f"✈️ FlightFinder digest: {n} deal{'s' if n != 1 else ''} ({date_label})"
    if best.saving_pct:
        subject += f", best {places.name(best.offer.destination)} {best.saving_pct:.0f}% off"
    parts = [_details(d, travellers, places, g) for d, g in deals]
    text = "\n\n---\n\n".join(_deal_text(p) for p in parts) + "\n\n" + WARNING
    heading = f"<h2>{n} deal{'s' if n != 1 else ''} for {travellers} traveller(s)</h2>"
    html = _wrap_html(heading + "".join(_deal_html(p) for p in parts))
    return Message(subject=subject, text=text, html=html)
