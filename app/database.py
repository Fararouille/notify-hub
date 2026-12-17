"""
Database access layer for Notify Hub.

Plain SQLite with thread-local connections so the API and the delivery
worker never share a connection across threads.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app.config import settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS subscriptions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    channel         TEXT NOT NULL,
    events          TEXT NOT NULL DEFAULT '*',
    target          TEXT NOT NULL,
    webhook_format  TEXT NOT NULL DEFAULT 'json',
    subject_template TEXT,
    body_template   TEXT,
    enabled         INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS deliveries (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    subscription_id INTEGER,
    event           TEXT NOT NULL,
    subject         TEXT NOT NULL,
    body            TEXT NOT NULL,
    data            TEXT,
    status          TEXT NOT NULL DEFAULT 'pending',
    attempts        INTEGER NOT NULL DEFAULT 0,
    detail          TEXT,
    sent_subject    TEXT,
    sent_body       TEXT,
    next_attempt_at TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    sent_at         TEXT,
    FOREIGN KEY (subscription_id) REFERENCES subscriptions(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_deliveries_status ON deliveries(status);
CREATE INDEX IF NOT EXISTS idx_deliveries_sub ON deliveries(subscription_id);
"""

SUBSCRIPTION_COLUMNS = (
    "id, name, channel, events, target, webhook_format, "
    "subject_template, body_template, enabled, created_at"
)

DELIVERY_COLUMNS = (
    "id, subscription_id, event, subject, body, data, status, attempts, "
    "detail, sent_subject, sent_body, next_attempt_at, created_at, sent_at"
)

STATUS_PENDING = "pending"
STATUS_SENT = "sent"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class SQLiteDatabase:
    """Thread-safe SQLite wrapper."""

    def __init__(self, path: Optional[str] = None) -> None:
        self.path = path or settings.sqlite_path
        self._local = threading.local()
        self._write_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Connection handling
    # ------------------------------------------------------------------
    @property
    def connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            self._local.conn = conn
        return conn

    def init_db(self) -> None:
        with self._write_lock:
            conn = self.connection
            conn.executescript(SCHEMA_SQL)
            conn.commit()
            logger.info("Database ready at %s", self.path)

    # ------------------------------------------------------------------
    # Subscriptions
    # ------------------------------------------------------------------
    @staticmethod
    def _sub_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
        sub = {key: row[key] for key in row.keys()}
        sub["enabled"] = bool(sub["enabled"])
        sub["events"] = [e.strip() for e in (sub["events"] or "*").split(",") if e.strip()]
        return sub

    def create_subscription(self, sub: Dict[str, Any]) -> Dict[str, Any]:
        values = dict(sub)
        if isinstance(values.get("events"), (list, tuple)):
            values["events"] = ",".join(values["events"])
        cols = ", ".join(values.keys())
        placeholders = ", ".join("?" for _ in values)
        with self._write_lock:
            cur = self.connection.execute(
                f"INSERT INTO subscriptions ({cols}) VALUES ({placeholders})",
                tuple(values.values()),
            )
            self.connection.commit()
            sub_id = cur.lastrowid
        logger.info("Created subscription %s (%s)", sub_id, values.get("channel"))
        return self.get_subscription(sub_id)  # type: ignore[return-value]

    def get_subscription(self, sub_id: int) -> Optional[Dict[str, Any]]:
        row = self.connection.execute(
            f"SELECT {SUBSCRIPTION_COLUMNS} FROM subscriptions WHERE id = ?", (sub_id,)
        ).fetchone()
        return self._sub_to_dict(row) if row else None

    def list_subscriptions(
        self, channel: Optional[str] = None, enabled: Optional[bool] = None
    ) -> List[Dict[str, Any]]:
        clauses, params = [], []
        if channel:
            clauses.append("channel = ?")
            params.append(channel)
        if enabled is not None:
            clauses.append("enabled = ?")
            params.append(1 if enabled else 0)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.connection.execute(
            f"SELECT {SUBSCRIPTION_COLUMNS} FROM subscriptions {where} ORDER BY id",
            tuple(params),
        ).fetchall()
        return [self._sub_to_dict(r) for r in rows]

    def update_subscription(self, sub_id: int, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not fields:
            return self.get_subscription(sub_id)
        values = dict(fields)
        if isinstance(values.get("events"), (list, tuple)):
            values["events"] = ",".join(values["events"])
        if "enabled" in values:
            values["enabled"] = 1 if values["enabled"] else 0
        assignments = ", ".join(f"{k} = ?" for k in values)
        with self._write_lock:
            cur = self.connection.execute(
                f"UPDATE subscriptions SET {assignments} WHERE id = ?",
                (*values.values(), sub_id),
            )
            self.connection.commit()
            if cur.rowcount == 0:
                return None
        return self.get_subscription(sub_id)

    def delete_subscription(self, sub_id: int) -> bool:
        with self._write_lock:
            cur = self.connection.execute("DELETE FROM subscriptions WHERE id = ?", (sub_id,))
            self.connection.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Deliveries
    # ------------------------------------------------------------------
    @staticmethod
    def _delivery_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
        delivery = {key: row[key] for key in row.keys()}
        if delivery.get("data"):
            try:
                delivery["data"] = json.loads(delivery["data"])
            except (TypeError, ValueError):
                delivery["data"] = {}
        else:
            delivery["data"] = {}
        return delivery

    def create_deliveries(
        self, subscription_ids: List[int], event: str, subject: str, body: str, data: Any
    ) -> List[Dict[str, Any]]:
        if not subscription_ids:
            return []
        payload = json.dumps(data or {}, ensure_ascii=False, default=str)
        now = _now()
        ids: List[int] = []
        with self._write_lock:
            conn = self.connection
            for sub_id in subscription_ids:
                cur = conn.execute(
                    """
                    INSERT INTO deliveries
                        (subscription_id, event, subject, body, data, status,
                         attempts, next_attempt_at, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (sub_id, event, subject, body, payload, STATUS_PENDING, now, now),
                )
                ids.append(cur.lastrowid)
            conn.commit()
        return [self.get_delivery(i) for i in ids if i]  # type: ignore[misc]

    def get_delivery(self, delivery_id: int) -> Optional[Dict[str, Any]]:
        row = self.connection.execute(
            f"SELECT {DELIVERY_COLUMNS} FROM deliveries WHERE id = ?", (delivery_id,)
        ).fetchone()
        return self._delivery_to_dict(row) if row else None

    def list_deliveries(
        self,
        status: Optional[str] = None,
        event: Optional[str] = None,
        subscription_id: Optional[int] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        clauses, params = [], []
        if status:
            clauses.append("d.status = ?")
            params.append(status)
        if event:
            clauses.append("d.event = ?")
            params.append(event)
        if subscription_id:
            clauses.append("d.subscription_id = ?")
            params.append(subscription_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = self.connection

        total = conn.execute(
            f"SELECT COUNT(*) AS c FROM deliveries d {where}", tuple(params)
        ).fetchone()["c"]

        rows = conn.execute(
            f"""
            SELECT {', '.join('d.' + c for c in DELIVERY_COLUMNS.split(', '))},
                   s.name AS subscription_name, s.channel AS channel
            FROM deliveries d
            LEFT JOIN subscriptions s ON s.id = d.subscription_id
            {where}
            ORDER BY d.id DESC LIMIT ? OFFSET ?
            """,
            (*params, limit, offset),
        ).fetchall()

        return {
            "total": total,
            "limit": limit,
            "offset": offset,
            "items": [self._delivery_to_dict(r) for r in rows],
        }

    def claim_pending(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Fetch deliveries that are due for an attempt (oldest first)."""
        now = _now()
        rows = self.connection.execute(
            f"""
            SELECT {DELIVERY_COLUMNS} FROM deliveries
            WHERE status = ? AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
            ORDER BY id ASC LIMIT ?
            """,
            (STATUS_PENDING, now, limit),
        ).fetchall()
        return [self._delivery_to_dict(r) for r in rows]

    def mark_sent(
        self, delivery_id: int, detail: str = "", sent_subject: str = "", sent_body: str = ""
    ) -> None:
        """Record a successful attempt along with the exact message that went out."""
        with self._write_lock:
            self.connection.execute(
                """
                UPDATE deliveries
                   SET status = ?, attempts = attempts + 1, sent_at = ?,
                       detail = ?, sent_subject = ?, sent_body = ?,
                       next_attempt_at = NULL
                 WHERE id = ?
                """,
                (STATUS_SENT, _now(), detail, sent_subject, sent_body, delivery_id),
            )
            self.connection.commit()

    def mark_failed(self, delivery_id: int, error: str, attempts: int, retry_at: Optional[str]) -> None:
        status = STATUS_FAILED if retry_at is None else STATUS_PENDING
        with self._write_lock:
            self.connection.execute(
                """
                UPDATE deliveries
                   SET status = ?, attempts = ?, detail = ?, next_attempt_at = ?
                 WHERE id = ?
                """,
                (status, attempts, error, retry_at, delivery_id),
            )
            self.connection.commit()

    def mark_cancelled(self, delivery_id: int, reason: str) -> None:
        with self._write_lock:
            self.connection.execute(
                """
                UPDATE deliveries
                   SET status = ?, detail = ?, next_attempt_at = NULL
                 WHERE id = ?
                """,
                (STATUS_CANCELLED, reason, delivery_id),
            )
            self.connection.commit()

    def requeue(self, delivery_id: int) -> Optional[Dict[str, Any]]:
        """Put a failed/cancelled delivery back on the queue."""
        with self._write_lock:
            cur = self.connection.execute(
                """
                UPDATE deliveries
                   SET status = ?, next_attempt_at = ?, attempts = 0, detail = NULL
                 WHERE id = ?
                """,
                (STATUS_PENDING, _now(), delivery_id),
            )
            self.connection.commit()
            if cur.rowcount == 0:
                return None
        return self.get_delivery(delivery_id)

    def counts_by_status(self) -> Dict[str, int]:
        rows = self.connection.execute(
            "SELECT status, COUNT(*) AS c FROM deliveries GROUP BY status"
        ).fetchall()
        result = {STATUS_PENDING: 0, STATUS_SENT: 0, STATUS_FAILED: 0, STATUS_CANCELLED: 0}
        for row in rows:
            result[row["status"]] = row["c"]
        return result

    def stats(self) -> Dict[str, Any]:
        conn = self.connection
        return {
            "subscriptions": conn.execute(
                "SELECT COUNT(*) AS c FROM subscriptions"
            ).fetchone()["c"],
            "enabled_subscriptions": conn.execute(
                "SELECT COUNT(*) AS c FROM subscriptions WHERE enabled = 1"
            ).fetchone()["c"],
            "deliveries": self.counts_by_status(),
        }

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None


db = SQLiteDatabase()
