import json
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet

from .marketplaces import Marketplace, Review


class Storage:
    def __init__(self, directory: Path):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / "signal.sqlite3"
        key_path = directory / "credentials.key"
        try:
            key = key_path.read_bytes()
        except FileNotFoundError:
            if self.path.exists():
                raise RuntimeError("Restore credentials.key for the existing Signal database") from None
            with os.fdopen(os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
                key = Fernet.generate_key()
                file.write(key)
        self.cipher = Fernet(key)
        self.path.touch(mode=0o600, exist_ok=True)

        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS connections (
                    marketplace TEXT PRIMARY KEY,
                    credentials BLOB NOT NULL,
                    last_synced_at TEXT NOT NULL,
                    partial INTEGER NOT NULL,
                    sync_error TEXT
                );
                CREATE TABLE IF NOT EXISTS reviews (
                    marketplace TEXT NOT NULL REFERENCES connections(marketplace) ON DELETE CASCADE,
                    external_id TEXT NOT NULL,
                    sku TEXT NOT NULL,
                    product_name TEXT NOT NULL,
                    rating INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    published_at TEXT NOT NULL,
                    PRIMARY KEY (marketplace, external_id)
                );
                CREATE INDEX IF NOT EXISTS reviews_by_date
                    ON reviews(published_at DESC, marketplace, external_id);
            """)

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.create_function("casefold", 1, str.casefold, deterministic=True)
            yield db

    def list_connections(self) -> list[dict]:
        with self.connection() as db:
            rows = db.execute("""
                SELECT c.marketplace, c.last_synced_at, c.partial, c.sync_error,
                       (SELECT COUNT(*) FROM reviews r WHERE r.marketplace = c.marketplace) AS review_count
                FROM connections c ORDER BY c.marketplace
            """)
            return [{**dict(row), "partial": bool(row["partial"])} for row in rows]

    def credentials(self, marketplace: Marketplace) -> tuple[str, str | None] | None:
        with self.connection() as db:
            row = db.execute("SELECT credentials FROM connections WHERE marketplace = ?", (marketplace,)).fetchone()
        if row is None:
            return None
        api_key, client_id = json.loads(self.cipher.decrypt(row["credentials"]))
        return api_key, client_id

    def save_import(self, marketplace: Marketplace, reviews: list[Review], partial: bool,
                    credentials: tuple[str, str | None] | None = None):
        now = datetime.now(timezone.utc).isoformat()
        with self.connection() as db:
            if credentials is not None:
                ciphertext = self.cipher.encrypt(json.dumps(credentials).encode())
                db.execute("INSERT INTO connections VALUES (?, ?, ?, ?, NULL)",
                           (marketplace, ciphertext, now, partial))
            else:
                db.execute("""
                    UPDATE connections SET last_synced_at = ?, partial = ?, sync_error = NULL
                    WHERE marketplace = ?
                """, (now, partial, marketplace))
            db.executemany("""
                INSERT INTO reviews (marketplace, external_id, sku, product_name, rating, text, published_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(marketplace, external_id) DO UPDATE SET sku = excluded.sku,
                    product_name = excluded.product_name, rating = excluded.rating, text = excluded.text,
                    published_at = excluded.published_at
            """, [(marketplace, r.external_id, r.sku, r.product_name, r.rating, r.text, r.published_at) for r in reviews])

    def sync_failed(self, marketplace: Marketplace, message: str):
        with self.connection() as db:
            db.execute("UPDATE connections SET sync_error = ? WHERE marketplace = ?", (message, marketplace))

    def disconnect(self, marketplace: Marketplace):
        with self.connection() as db:
            db.execute("DELETE FROM connections WHERE marketplace = ?", (marketplace,))

    def list_reviews(self, marketplace: Marketplace | None, q: str, rating: int | None,
                     limit: int, offset: int) -> dict:
        filters = """
            WHERE (? IS NULL OR marketplace = ?) AND (? IS NULL OR rating = ?)
              AND (? = '' OR instr(casefold(text || ' ' || product_name || ' ' || sku), ?) > 0)
        """
        params = (marketplace, marketplace, rating, rating, q, q.casefold())
        with self.connection() as db:
            db.execute("BEGIN")
            total = db.execute("SELECT COUNT(*) FROM reviews " + filters, params).fetchone()[0]
            rows = db.execute("SELECT * FROM reviews " + filters + """
                ORDER BY published_at DESC, marketplace, external_id LIMIT ? OFFSET ?
            """, (*params, limit, offset)).fetchall()
        return {"items": [dict(row) for row in rows], "total": total}
