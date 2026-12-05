from __future__ import annotations

import json
import os
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from typing import Any

from .models import CheckResult, Product, utc_now_iso


def _event_values(
    event: dict[str, Any], old_price: int | None, result: CheckResult
) -> tuple[str | None, str | None]:
    """old/new values describing the event itself, not always the price."""
    event_type = event.get("event_type")
    if event_type in ("restock", "stock_status"):
        return None, result.stock_status
    if event_type == "sale_label":
        label = event.get("label") or result.sale_label
        return None, None if label is None else str(label)
    if event_type == "unsupported_live_fetch":
        return None, None
    # Price-shaped events (price_drop, below_target, ...) keep the transition.
    return (
        None if old_price is None else str(old_price),
        None if result.current_price is None else str(result.current_price),
    )


SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  url TEXT NOT NULL UNIQUE,
  adapter TEXT NOT NULL,
  name TEXT,
  target_price INTEGER,
  notify_on_sale INTEGER NOT NULL DEFAULT 1,
  sizes_json TEXT NOT NULL DEFAULT '[]',
  current_price INTEGER,
  currency TEXT NOT NULL DEFAULT 'TWD',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS price_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  product_id INTEGER NOT NULL REFERENCES products(id),
  price INTEGER,
  currency TEXT NOT NULL DEFAULT 'TWD',
  sale_label TEXT,
  stock_status TEXT,
  checked_at TEXT NOT NULL,
  raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  product_id INTEGER NOT NULL REFERENCES products(id),
  event_type TEXT NOT NULL,
  old_value TEXT,
  new_value TEXT,
  created_at TEXT NOT NULL,
  raw_json TEXT NOT NULL DEFAULT '{}'
);
"""


class TrackerDB:
    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        # The busy timeout makes a contending writer wait instead of failing
        # fast. WAL is not set here: it is stored in the file, so _init sets it
        # once rather than every connection asking for it again.
        conn.execute("PRAGMA busy_timeout=5000")
        # SQLite leaves declared foreign keys unenforced per-connection unless
        # asked; without this, orphan history/event rows insert silently.
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        # sqlite3's own context manager only commits/rolls back; closing is on
        # us, and a lingering read connection blocks WAL checkpointing.
        conn = self.connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init(self) -> None:
        # WAL lets the MCP server and a cron job read/write concurrently.
        if not self.path.exists():
            self._create()
        with closing(self.connect()) as conn:
            # A file this process did not create (an empty file, or a
            # database from before WAL was enabled) is switched here.
            if conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                conn.execute("PRAGMA journal_mode=WAL")
            with conn:
                conn.executescript(SCHEMA)

    def _create(self) -> None:
        # Switching a brand-new file to WAL fails with "database is locked"
        # whenever another connection opens it at the same moment, and the
        # busy timeout does not cover it (measured: 57 of 60 rounds failed with
        # four processes). So the database is built under a private name and
        # published with os.link, which creates the final name atomically and
        # never overwrites: no one can open it before it is WAL with a schema.
        tmp = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.init")
        try:
            with closing(sqlite3.connect(tmp)) as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript(SCHEMA)
            # FileExistsError: another opener published it first; use theirs.
            with suppress(FileExistsError):
                os.link(tmp, self.path)
        finally:
            # Closing the last connection checkpoints and removes -wal/-shm;
            # the suffixes are listed for an exception raised before that.
            for suffix in ("", "-wal", "-shm"):
                Path(f"{tmp}{suffix}").unlink(missing_ok=True)

    def add_product(self, product: Product) -> Product:
        now = utc_now_iso()
        with self._transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO products
                  (url, adapter, name, target_price, notify_on_sale, sizes_json,
                   current_price, currency, active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                  adapter=excluded.adapter,
                  name=COALESCE(excluded.name, products.name),
                  target_price=excluded.target_price,
                  notify_on_sale=excluded.notify_on_sale,
                  sizes_json=excluded.sizes_json,
                  active=1,
                  updated_at=excluded.updated_at
                RETURNING *
                """,
                (
                    product.url,
                    product.adapter,
                    product.name,
                    product.target_price,
                    int(product.notify_on_sale),
                    json.dumps(product.sizes),
                    product.current_price,
                    product.currency,
                    now,
                    now,
                ),
            )
            row = cur.fetchone()
        return self._row_to_product(row)

    def list_products(self, active_only: bool = True) -> list[Product]:
        sql = "SELECT * FROM products"
        params: tuple[Any, ...] = ()
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY id"
        with self._transaction() as conn:
            return [self._row_to_product(row) for row in conn.execute(sql, params)]

    def get_product(self, product_id: int) -> Product | None:
        with self._transaction() as conn:
            row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        return self._row_to_product(row) if row else None

    def get_product_by_url(self, url: str) -> Product | None:
        with self._transaction() as conn:
            row = conn.execute("SELECT * FROM products WHERE url = ?", (url,)).fetchone()
        return self._row_to_product(row) if row else None

    def deactivate_product(self, product_id: int) -> bool:
        with self._transaction() as conn:
            cur = conn.execute(
                "UPDATE products SET active = 0, updated_at = ? WHERE id = ?",
                (utc_now_iso(), product_id),
            )
            return cur.rowcount > 0

    def record_check(self, result: CheckResult) -> None:
        with self._transaction() as conn:
            previous = conn.execute(
                "SELECT current_price FROM products WHERE id = ?", (result.product_id,)
            ).fetchone()
            old_price = previous["current_price"] if previous else None
            conn.execute(
                """
                INSERT INTO price_history
                  (product_id, price, currency, sale_label, stock_status, checked_at, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result.product_id,
                    result.current_price,
                    result.currency,
                    result.sale_label,
                    result.stock_status,
                    result.checked_at,
                    json.dumps(result.raw, ensure_ascii=False),
                ),
            )
            # A check without a price learned nothing about the price; keep the
            # stored baseline so future price_drop detection still has one.
            if result.current_price is not None:
                conn.execute(
                    "UPDATE products SET current_price = ?, currency = ?, updated_at = ? "
                    "WHERE id = ?",
                    (result.current_price, result.currency, utc_now_iso(), result.product_id),
                )
            for event in result.events:
                old_value, new_value = _event_values(event, old_price, result)
                conn.execute(
                    """
                    INSERT INTO events
                      (product_id, event_type, old_value, new_value, created_at, raw_json)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        result.product_id,
                        str(event.get("event_type", "unknown")),
                        old_value,
                        new_value,
                        result.checked_at,
                        json.dumps(event, ensure_ascii=False),
                    ),
                )

    def last_stock_status(self, product_id: int) -> str | None:
        """Most recent stock observation, skipping checks that learned nothing."""
        with self._transaction() as conn:
            row = conn.execute(
                """
                SELECT stock_status
                FROM price_history
                WHERE product_id = ? AND stock_status IS NOT NULL
                ORDER BY checked_at DESC, id DESC
                LIMIT 1
                """,
                (product_id,),
            ).fetchone()
        return str(row["stock_status"]) if row else None

    def last_sale_label(self, product_id: int) -> str | None:
        """Sale label of the most recent check that observed the listing.

        A failed check stores neither a price nor a label; skipping it keeps a
        sale that spans the failure from reading as a fresh one.
        """
        with self._transaction() as conn:
            row = conn.execute(
                """
                SELECT sale_label
                FROM price_history
                WHERE product_id = ? AND (price IS NOT NULL OR sale_label IS NOT NULL)
                ORDER BY checked_at DESC, id DESC
                LIMIT 1
                """,
                (product_id,),
            ).fetchone()
        return str(row["sale_label"]) if row and row["sale_label"] is not None else None

    def history(
        self,
        product_id: int,
        limit: int | None = 200,
        since: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT price, currency, sale_label, stock_status, checked_at, raw_json
            FROM price_history
            WHERE product_id = ?
        """
        params: list[Any] = [product_id]
        if since is not None:
            # checked_at is a fixed-width UTC ISO-8601 string, so lexicographic
            # comparison matches chronological order.
            sql += " AND checked_at >= ?"
            params.append(since)
        sql += " ORDER BY checked_at DESC, id DESC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        with self._transaction() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) | {"raw": json.loads(row["raw_json"])} for row in rows]

    @staticmethod
    def _row_to_product(row: sqlite3.Row) -> Product:
        return Product(
            id=int(row["id"]),
            url=str(row["url"]),
            adapter=str(row["adapter"]),
            name=row["name"],
            target_price=row["target_price"],
            notify_on_sale=bool(row["notify_on_sale"]),
            sizes=json.loads(row["sizes_json"] or "[]"),
            current_price=row["current_price"],
            currency=str(row["currency"]),
            active=bool(row["active"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )
