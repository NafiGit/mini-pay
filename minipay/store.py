"""Storage behind a tiny interface: get, put, list, and a key value meta table.

Every entity (plan, subscription, payment...) is a JSON object with an "id"
and an "entity" field. The engine never writes SQL, so you can swap this for
another store (Redis, Postgres, a dict) by writing the same five methods.
"""

import json
import secrets
import sqlite3
import string
import threading

ALPHABET = string.ascii_letters + string.digits


def new_id(prefix):
    """Razorpay style id: a prefix, an underscore and 14 random characters."""
    return prefix + "_" + "".join(secrets.choice(ALPHABET) for _ in range(14))


class SqliteStore:
    def __init__(self, path=":memory:"):
        self.path = path
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS objects (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                seq INTEGER NOT NULL,
                data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS objects_kind ON objects(kind, seq);
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)

    def get(self, kind, id):
        row = self.db.execute("SELECT data FROM objects WHERE id=? AND kind=?", (id, kind)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, obj):
        """Insert or replace. Keeps the original insert order for listing."""
        with self.lock:
            row = self.db.execute("SELECT seq FROM objects WHERE id=?", (obj["id"],)).fetchone()
            seq = row[0] if row else self.db.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM objects").fetchone()[0]
            self.db.execute("INSERT OR REPLACE INTO objects VALUES (?, ?, ?, ?)",
                            (obj["id"], obj["entity"], seq, json.dumps(obj)))
        return obj

    def list(self, kind, **match):
        """All objects of one kind, oldest first, filtered by exact field values."""
        rows = self.db.execute("SELECT data FROM objects WHERE kind=? ORDER BY seq", (kind,))
        out = [json.loads(r[0]) for r in rows]
        return [o for o in out if all(o.get(k) == v for k, v in match.items())]

    def meta_get(self, key, default=None):
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def meta_set(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, json.dumps(value)))
