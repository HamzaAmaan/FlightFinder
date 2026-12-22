"""SQLite persistence: price history, alerts sent/pending, and small key/value metadata."""
from __future__ import annotations

import json
import sqlite3
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from flightfinder.models import Offer

SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    depart_date TEXT NOT NULL,
    return_date TEXT NOT NULL,
    price_pp REAL NOT NULL,
    currency TEXT NOT NULL,
    observed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_obs_route ON observations(origin, destination, observed_at);
CREATE INDEX IF NOT EXISTS idx_obs_key
    ON observations(origin, destination, depart_date, return_date, observed_at);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    offer_key TEXT NOT NULL,
    depart_date TEXT NOT NULL,
    price_pp REAL NOT NULL,
    kind TEXT NOT NULL,            -- 'instant' | 'digest'
    status TEXT NOT NULL,          -- 'sent' | 'pending'
    created_at TEXT NOT NULL,
    sent_at TEXT,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alert_key ON alerts(offer_key);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

REPEAT_OBSERVATION_AFTER = timedelta(hours=12)


@dataclass(frozen=True)
class RouteStats:
    median_pp: float
    samples: int


class Store:
    def __init__(self, path: str | Path = ":memory:") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.commit()
        self.conn.close()

    # ---- metadata -------------------------------------------------------------------------
    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.conn.commit()

    # ---- price history --------------------------------------------------------------------
    def record_offers(self, offers: list[Offer], now: datetime) -> int:
        """Store observations. Skips repeats of an unchanged price seen within 12 hours."""
        inserted = 0
        now_s = now.isoformat()
        for o in offers:
            row = self.conn.execute(
                "SELECT price_pp, observed_at FROM observations WHERE origin=? AND destination=? "
                "AND depart_date=? AND return_date=? ORDER BY observed_at DESC LIMIT 1",
                (o.origin, o.destination, o.depart_date.isoformat(), o.return_date.isoformat()),
            ).fetchone()
            if row and row["price_pp"] == o.price_pp:
                try:
                    age = now - datetime.fromisoformat(row["observed_at"])
                except ValueError:
                    age = REPEAT_OBSERVATION_AFTER
                if age < REPEAT_OBSERVATION_AFTER:
                    continue
            self.conn.execute(
                "INSERT INTO observations VALUES(?,?,?,?,?,?,?)",
                (
                    o.origin,
                    o.destination,
                    o.depart_date.isoformat(),
                    o.return_date.isoformat(),
                    o.price_pp,
                    o.currency,
                    now_s,
                ),
            )
            inserted += 1
        self.conn.commit()
        return inserted

    def route_stats(self, now: datetime, history_days: int) -> dict[tuple[str, str], RouteStats]:
        """Median price per route, using the latest price seen for each distinct trip."""
        since = (now - timedelta(days=history_days)).isoformat()
        rows = self.conn.execute(
            "SELECT o.origin, o.destination, o.price_pp FROM observations o "
            "JOIN (SELECT origin, destination, depart_date, return_date, MAX(observed_at) AS m "
            "      FROM observations WHERE observed_at >= ? "
            "      GROUP BY origin, destination, depart_date, return_date) latest "
            "ON o.origin=latest.origin AND o.destination=latest.destination "
            "AND o.depart_date=latest.depart_date AND o.return_date=latest.return_date "
            "AND o.observed_at=latest.m",
            (since,),
        ).fetchall()
        grouped: dict[tuple[str, str], list[float]] = defaultdict(list)
        for r in rows:
            grouped[(r["origin"], r["destination"])].append(r["price_pp"])
        return {k: RouteStats(statistics.median(v), len(v)) for k, v in grouped.items()}

    def prune(self, now: datetime, keep_days: int) -> int:
        cutoff = (now - timedelta(days=keep_days)).isoformat()
        cur = self.conn.execute("DELETE FROM observations WHERE observed_at < ?", (cutoff,))
        self.conn.execute(
            "DELETE FROM alerts WHERE status='sent' AND depart_date < ?", (now.date().isoformat(),)
        )
        self.conn.commit()
        return cur.rowcount

    # ---- alerts ---------------------------------------------------------------------------
    def best_alerted_price(self, offer_key: str) -> float | None:
        row = self.conn.execute(
            "SELECT MIN(price_pp) AS p FROM alerts WHERE offer_key=?", (offer_key,)
        ).fetchone()
        return row["p"] if row and row["p"] is not None else None

    def add_alert(
        self, offer: Offer, kind: str, status: str, now: datetime, payload: dict
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO alerts(offer_key, depart_date, price_pp, kind, status, created_at, sent_at, payload) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                offer.key,
                offer.depart_date.isoformat(),
                offer.price_pp,
                kind,
                status,
                now.isoformat(),
                now.isoformat() if status == "sent" else None,
                json.dumps(payload),
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def clear_sent_alerts(self) -> int:
        """Forget which deals were already emailed (pending digest deals and price history stay)."""
        cur = self.conn.execute("DELETE FROM alerts WHERE status='sent'")
        self.conn.commit()
        return cur.rowcount

    def pending_alerts(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM alerts WHERE status='pending' ORDER BY created_at"
        ).fetchall()

    def mark_sent(self, ids: list[int], now: datetime) -> None:
        self.conn.executemany(
            "UPDATE alerts SET status='sent', sent_at=? WHERE id=?", [(now.isoformat(), i) for i in ids]
        )
        self.conn.commit()

    def expire_pending(self, today_iso: str) -> None:
        """Drop pending alerts whose trips have already departed."""
        self.conn.execute(
            "DELETE FROM alerts WHERE status='pending' AND depart_date <= ?", (today_iso,)
        )
        self.conn.commit()
