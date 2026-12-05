import os
import sqlite3
import stat
import threading
from contextlib import closing

from retail_price_tracker_mcp.db import SCHEMA, TrackerDB
from retail_price_tracker_mcp.models import CheckResult, Product


def test_add_list_and_remove_product(tmp_path):
    db = TrackerDB(tmp_path / "tracker.db")
    product = db.add_product(
        Product(
            id=None,
            url="static://shirt",
            adapter="generic_static",
            name="Demo",
            target_price=390,
        )
    )
    assert product.id is not None
    assert db.list_products()[0].name == "Demo"
    assert db.deactivate_product(product.id)
    assert db.list_products(active_only=True) == []
    assert len(db.list_products(active_only=False)) == 1


def test_connection_uses_wal_and_busy_timeout(tmp_path):
    db = TrackerDB(tmp_path / "tracker.db")
    with db.connect() as conn:
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        busy_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    assert journal_mode.lower() == "wal"
    assert busy_timeout >= 1000


def test_foreign_keys_are_enforced(tmp_path):
    import sqlite3

    import pytest

    db = TrackerDB(tmp_path / "tracker.db")
    orphan = CheckResult(
        product_id=9999,
        name="Ghost",
        url="static://ghost",
        adapter="generic_static",
        current_price=100,
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.record_check(orphan)


def test_record_check_does_not_move_updated_at_backwards(tmp_path):
    db = TrackerDB(tmp_path / "tracker.db")
    product = db.add_product(Product(id=None, url="static://shirt", adapter="generic_static"))
    db.record_check(
        CheckResult(
            product_id=product.id or 0,
            name="Demo",
            url="static://shirt",
            adapter="generic_static",
            current_price=590,
            checked_at="2000-01-01T00:00:00+00:00",  # stale adapter clock
        )
    )
    refreshed = db.get_product(product.id or 0)
    assert refreshed is not None
    assert refreshed.updated_at >= product.created_at


def test_event_values_reflect_the_event_type(tmp_path):
    # A restock row must not be described by price numbers, and a sale row
    # should carry its label; otherwise the events table misleads later
    # analysis ("restock: 590 -> 590").
    db = TrackerDB(tmp_path / "tracker.db")
    product = db.add_product(Product(id=None, url="static://shirt", adapter="generic_static"))
    db.record_check(
        CheckResult(
            product_id=product.id or 0,
            name="Demo",
            url="static://shirt",
            adapter="generic_static",
            current_price=590,
            stock_status="Y",
            events=[
                {"event_type": "restock"},
                {"event_type": "sale_label", "label": "sale"},
                {"event_type": "price_drop"},
            ],
        )
    )
    with db.connect() as conn:
        rows = {
            row["event_type"]: row
            for row in conn.execute("SELECT event_type, old_value, new_value FROM events")
        }
    assert rows["restock"]["new_value"] == "Y"
    assert rows["sale_label"]["new_value"] == "sale"
    assert rows["price_drop"]["new_value"] == "590"


def test_record_history(tmp_path):
    db = TrackerDB(tmp_path / "tracker.db")
    product = db.add_product(Product(id=None, url="static://shirt", adapter="generic_static"))
    db.record_check(
        CheckResult(
            product_id=product.id or 0,
            name="Demo",
            url="static://shirt",
            adapter="generic_static",
            current_price=590,
        )
    )
    history = db.history(product.id or 0)
    assert history[0]["price"] == 590


def _journal_mode(path):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("PRAGMA journal_mode").fetchone()[0]


def test_concurrent_first_open_of_a_new_database(tmp_path):
    # The MCP server runs tools on worker threads and a cron job may start at
    # the same time: several openers racing on a database that does not exist
    # yet must all succeed. Before the fix ~20% of rounds hit "database is
    # locked" while switching the new file to WAL, so 50 rounds fail reliably.
    for round_no in range(50):
        path = tmp_path / f"round{round_no}" / "tracker.db"
        barrier = threading.Barrier(4)
        errors: list[BaseException] = []

        def open_db(path=path, barrier=barrier, errors=errors):
            barrier.wait()
            try:
                TrackerDB(path).list_products()
            except Exception as exc:  # noqa: BLE001 - collected for the assert
                errors.append(exc)

        threads = [threading.Thread(target=open_db) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == [], f"round {round_no}: {errors!r}"
        assert _journal_mode(path) == "wal"
        assert list(path.parent.glob(".*")) == []  # no initialization leftovers


def test_new_database_is_wal_with_sqlite_default_permissions(tmp_path):
    # Building the file under a temporary name must not change the mode
    # SQLite gives a file it creates itself: 0644 minus the umask.
    path = tmp_path / "tracker.db"
    TrackerDB(path)
    assert _journal_mode(path) == "wal"
    umask = os.umask(0)
    os.umask(umask)
    assert stat.S_IMODE(path.stat().st_mode) == 0o644 & ~umask


def test_existing_empty_file_is_initialized_as_wal(tmp_path):
    path = tmp_path / "tracker.db"
    path.touch()
    TrackerDB(path).list_products()
    assert _journal_mode(path) == "wal"


def test_existing_rollback_journal_database_switches_to_wal_and_keeps_rows(tmp_path):
    path = tmp_path / "tracker.db"
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
        conn.executescript(SCHEMA)
        conn.execute(
            "INSERT INTO products (url, adapter, created_at, updated_at) "
            "VALUES ('static://kept', 'generic_static', 'x', 'x')"
        )
        conn.commit()
    db = TrackerDB(path)
    assert _journal_mode(path) == "wal"
    assert [p.url for p in db.list_products()] == ["static://kept"]
