"""SQLite state store: single source of truth for recipients, sends, suppression.

Why SQLite: atomic row claiming (no double-sends), crash-safe resume, safe for
parallel workers/agents, and the model never has to hold the list in context.
"""
import json
import os
import sqlite3
import threading

from .util import now_iso, today_utc

SCHEMA = """
CREATE TABLE IF NOT EXISTS recipients(
  id TEXT PRIMARY KEY,
  email TEXT UNIQUE NOT NULL,
  name TEXT,
  fields TEXT DEFAULT '{}',
  status TEXT DEFAULT 'pending',   -- pending|ready|sending|sent|failed|bounced|skipped|suppressed|invalid|unknown
  batch INTEGER,
  step INTEGER DEFAULT 0,
  subject TEXT, body_text TEXT, body_html TEXT, snippet TEXT,
  source TEXT DEFAULT 'template',  -- template|llm  (llm = bespoke, never overwritten by render)
  variant TEXT,
  attempts INTEGER DEFAULT 0,
  last_error TEXT, message_id TEXT, sent_at TEXT,
  flags TEXT DEFAULT '', src_line INTEGER
);
CREATE INDEX IF NOT EXISTS idx_status ON recipients(status);
CREATE INDEX IF NOT EXISTS idx_batch ON recipients(batch);
CREATE TABLE IF NOT EXISTS events(ts TEXT, id TEXT, step INTEGER, kind TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS suppression(email TEXT PRIMARY KEY, reason TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS cache(handle TEXT PRIMARY KEY, kind TEXT, ts TEXT, payload TEXT);
"""


class Store:
    def __init__(self, workdir):
        self.workdir = workdir
        os.makedirs(workdir, exist_ok=True)
        self.path = os.path.join(workdir, "state.db")
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    # -- low level -------------------------------------------------------
    def q(self, sql, args=()):
        with self._lock:
            return self.db.execute(sql, args).fetchall()

    def one(self, sql, args=()):
        with self._lock:
            return self.db.execute(sql, args).fetchone()

    def x(self, sql, args=()):
        with self._lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur.rowcount

    def many(self, sql, rows):
        with self._lock:
            self.db.executemany(sql, rows)
            self.db.commit()

    # -- meta / cache ----------------------------------------------------
    def get_meta(self, k, default=None):
        r = self.one("SELECT v FROM meta WHERE k=?", (k,))
        return r["v"] if r else default

    def set_meta(self, k, v):
        self.x("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))

    def add_meter(self, nchars):
        with self._lock:
            cur = int(self.get_meta("emitted_chars", 0))
            self.set_meta("emitted_chars", cur + nchars)

    def cache_put(self, handle, kind, payload):
        self.x(
            "INSERT INTO cache(handle,kind,ts,payload) VALUES(?,?,?,?) "
            "ON CONFLICT(handle) DO UPDATE SET payload=excluded.payload, ts=excluded.ts",
            (handle, kind, now_iso(), json.dumps(payload, ensure_ascii=False)),
        )

    def cache_get(self, handle):
        r = self.one("SELECT payload FROM cache WHERE handle=?", (handle,))
        return json.loads(r["payload"]) if r else None

    # -- events ----------------------------------------------------------
    def event(self, rid, step, kind, detail=""):
        self.x("INSERT INTO events VALUES(?,?,?,?,?)", (now_iso(), rid, step, kind, str(detail)[:500]))

    def sent_today(self):
        r = self.one("SELECT COUNT(*) c FROM events WHERE kind='sent' AND ts LIKE ?", (today_utc() + "%",))
        return r["c"]

    # -- suppression -----------------------------------------------------
    def suppress(self, email, reason="manual"):
        e = email.strip().lower()
        self.x("INSERT OR IGNORE INTO suppression VALUES(?,?,?)", (e, reason, now_iso()))
        self.x("UPDATE recipients SET status='suppressed' WHERE email=? AND status IN ('pending','ready','failed')", (e,))

    def is_suppressed(self, email):
        return self.one("SELECT 1 FROM suppression WHERE email=?", (email.strip().lower(),)) is not None

    # -- stats -----------------------------------------------------------
    def counts(self):
        return {r["status"]: r["c"] for r in self.q("SELECT status, COUNT(*) c FROM recipients GROUP BY status")}

    def total(self):
        return self.one("SELECT COUNT(*) c FROM recipients")["c"]

    def close(self):
        with self._lock:
            self.db.close()
