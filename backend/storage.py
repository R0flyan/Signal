import json
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet

from .marketplaces import Marketplace, Review
from .ml import BATCH_SIZE, VERSION, Engine, Prediction, TOPICS
from .llm import QWEN_VERSION


VERSIONS = {"rubert": VERSION, "qwen": QWEN_VERSION}
WITH_ANALYSIS = """
    FROM reviews r LEFT JOIN (SELECT * FROM review_analysis WHERE engine = ? AND version = ?) a
    USING (marketplace, external_id)
"""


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
            columns = {r["name"] for r in db.execute("PRAGMA table_info(review_analysis)")}
            # Migrate the original RuBERT cache atomically, retaining its version and quotes.
            migrate = bool(columns) and "engine" not in columns
            before = """
                DROP TRIGGER IF EXISTS invalidate_analysis;
                ALTER TABLE review_issues RENAME TO old_review_issues;
                ALTER TABLE review_analysis RENAME TO old_review_analysis;
            """ if migrate else ""
            after = """
                INSERT INTO review_analysis SELECT marketplace, external_id, 'rubert', version,
                    sentiment, score, topic, evidence, truncated FROM old_review_analysis;
                INSERT INTO review_issues SELECT marketplace, external_id, 'rubert', topic, evidence
                    FROM old_review_issues;
                DROP TABLE old_review_issues;
                DROP TABLE old_review_analysis;
            """ if migrate else ""
            db.executescript("BEGIN IMMEDIATE;" + before + """
                CREATE TABLE IF NOT EXISTS review_analysis (
                    marketplace TEXT NOT NULL,
                    external_id TEXT NOT NULL,
                    engine TEXT NOT NULL,
                    version TEXT NOT NULL,
                    sentiment TEXT NOT NULL,
                    score REAL,
                    topic TEXT,
                    evidence TEXT,
                    truncated INTEGER NOT NULL,
                    PRIMARY KEY (marketplace, external_id, engine),
                    FOREIGN KEY (marketplace, external_id)
                        REFERENCES reviews(marketplace, external_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS review_issues (
                    marketplace TEXT NOT NULL,
                    external_id TEXT NOT NULL,
                    engine TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    evidence TEXT NOT NULL,
                    PRIMARY KEY (marketplace, external_id, engine, topic),
                    FOREIGN KEY (marketplace, external_id, engine)
                        REFERENCES review_analysis(marketplace, external_id, engine) ON DELETE CASCADE
                );
                CREATE TRIGGER IF NOT EXISTS invalidate_analysis AFTER UPDATE OF text ON reviews
                WHEN OLD.text <> NEW.text
                BEGIN
                    DELETE FROM review_analysis
                    WHERE marketplace = NEW.marketplace AND external_id = NEW.external_id;
                END;
            """ + after + "COMMIT;")

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.create_function("casefold", 1, str.casefold, deterministic=True)
            db.create_function("has_text", 1, lambda text: bool(text.strip()), deterministic=True)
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

    def pending_analysis(self, engine: Engine = "rubert") -> list[sqlite3.Row]:
        with self.connection() as db:
            return db.execute("SELECT r.marketplace, r.external_id, r.text " + WITH_ANALYSIS + """
                WHERE a.version IS NULL AND has_text(r.text)
                ORDER BY published_at DESC, marketplace, external_id LIMIT ?
            """, (engine, VERSIONS[engine], 1 if engine == "qwen" else BATCH_SIZE)).fetchall()

    def save_analysis(self, rows: list[sqlite3.Row], predictions: list[Prediction], engine: Engine = "rubert"):
        # A sync or disconnect may have changed the source while the CPU was busy.
        with self.connection() as db:
            for row, p in zip(rows, predictions, strict=True):
                key = (row["marketplace"], row["external_id"])
                # REPLACE cascades to the previous version's issues only on a text match.
                saved = db.execute("""
                    INSERT OR REPLACE INTO review_analysis
                        (marketplace, external_id, engine, version, sentiment, score, topic, evidence, truncated)
                    SELECT marketplace, external_id, ?, ?, ?, ?, ?, ?, ? FROM reviews
                    WHERE marketplace = ? AND external_id = ? AND text = ?
                """, (engine, VERSIONS[engine], p.sentiment, p.score, p.topic, p.evidence, p.truncated, *key, row["text"]))
                if saved.rowcount:
                    db.executemany("""
                        INSERT INTO review_issues (marketplace, external_id, engine, topic, evidence) VALUES (?, ?, ?, ?, ?)
                    """, [(*key, engine, topic, quote) for topic, quote in p.issues.items()])

    def analysis_summary(self, marketplace: Marketplace | None, engine: Engine = "rubert") -> dict:
        params = (engine, VERSIONS[engine], marketplace, marketplace)
        with self.connection() as db:
            db.execute("BEGIN")
            groups = db.execute("""
                SELECT a.sentiment, has_text(r.text) AS written, COUNT(*) AS n,
                       SUM(r.rating <= 3) AS low, SUM(r.rating >= 4 AND a.topic IS NOT NULL) AS high
                """ + WITH_ANALYSIS + """
                WHERE (? IS NULL OR r.marketplace = ?) GROUP BY a.sentiment, written
            """, params).fetchall()
            # Count each review once above, and once per distinct topic here.
            counts = db.execute("""
                SELECT i.topic, COUNT(*) AS n FROM review_issues i
                JOIN review_analysis a USING (marketplace, external_id, engine)
                WHERE a.engine = ? AND a.version = ? AND (? IS NULL OR i.marketplace = ?) GROUP BY i.topic
            """, params).fetchall()
            partial = db.execute("""
                SELECT 1 FROM connections WHERE (? IS NULL OR marketplace = ?)
                    AND (partial OR sync_error IS NOT NULL) LIMIT 1
            """, (marketplace, marketplace)).fetchone()
        sentiments = {"negative": 0, "neutral": 0, "positive": 0}
        if engine == "qwen":
            sentiments["mixed"] = 0
        topics = dict.fromkeys(TOPICS, 0)
        topics.update({row["topic"]: row["n"] for row in counts})
        total = skipped = low = high = 0
        for row in groups:
            total += row["n"]
            low += row["low"]
            high += row["high"]
            if not row["written"]:
                skipped += row["n"]
            if row["sentiment"]:
                sentiments[row["sentiment"]] += row["n"]
        analyzed = sum(sentiments.values())
        return {"total": total, "analyzed": analyzed, "skipped": skipped, "pending": total - analyzed - skipped,
                "low_ratings": low, "issues_with_high_rating": high, "partial": bool(partial),
                "sentiments": sentiments, "topics": topics}

    def list_reviews(self, marketplace: Marketplace | None, q: str, rating: int | None,
                     limit: int, offset: int, sentiment: str | None = None, topic: str | None = None,
                     engine: Engine = "rubert") -> dict:
        filters = """
            WHERE (? IS NULL OR marketplace = ?) AND (? IS NULL OR rating = ?)
              AND (? = '' OR instr(casefold(text || ' ' || product_name || ' ' || sku), ?) > 0)
              AND (? IS NULL OR a.sentiment = ?)
              AND (? IS NULL OR EXISTS (
                  SELECT 1 FROM review_issues i WHERE i.marketplace = a.marketplace
                      AND i.external_id = a.external_id AND i.engine = a.engine AND i.topic = ?
              ))
        """
        params = (engine, VERSIONS[engine], marketplace, marketplace, rating, rating, q, q.casefold(),
                  sentiment, sentiment, topic, topic)
        with self.connection() as db:
            db.execute("BEGIN")
            total = db.execute("SELECT COUNT(*) " + WITH_ANALYSIS + filters, params).fetchone()[0]
            rows = db.execute("""
                SELECT r.*, a.sentiment, a.score, a.topic, a.evidence, a.truncated,
                       (SELECT json_group_object(i.topic, i.evidence) FROM review_issues i
                        WHERE i.marketplace = a.marketplace AND i.external_id = a.external_id AND i.engine = a.engine) AS issues
            """ + WITH_ANALYSIS + filters + """
                ORDER BY published_at DESC, marketplace, external_id LIMIT ? OFFSET ?
            """, (*params, limit, offset)).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            result = {k: item.pop(k) for k in ("sentiment", "score", "topic", "evidence", "truncated")}
            result["issues"] = json.loads(item.pop("issues"))
            result["truncated"] = bool(result["truncated"])
            item["analysis"] = result if result["sentiment"] else None
            items.append(item)
        return {"items": items, "total": total}
