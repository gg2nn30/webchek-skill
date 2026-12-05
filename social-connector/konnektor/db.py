"""SQLite-Zugriff mit einer globalen Sperre (ThreadingHTTPServer)."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS nutzer (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    pw_hash TEXT NOT NULL,
    erstellt INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sitzungen (
    token_hash TEXT PRIMARY KEY,
    nutzer_id TEXT NOT NULL REFERENCES nutzer(id) ON DELETE CASCADE,
    csrf TEXT NOT NULL,
    ablauf INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS abos (
    nutzer_id TEXT PRIMARY KEY REFERENCES nutzer(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    gueltig_bis INTEGER
);
CREATE TABLE IF NOT EXISTS marken (
    id TEXT PRIMARY KEY,
    nutzer_id TEXT NOT NULL REFERENCES nutzer(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    plattformen TEXT NOT NULL,
    erstellt INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    redirect_uris TEXT NOT NULL,
    erstellt INTEGER NOT NULL,
    token_ausgestellt INTEGER NOT NULL DEFAULT 0,
    zuletzt_genutzt INTEGER
);
CREATE TABLE IF NOT EXISTS auth_codes (
    code_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
    nutzer_id TEXT NOT NULL REFERENCES nutzer(id) ON DELETE CASCADE,
    redirect_uri TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    scope TEXT NOT NULL,
    ablauf INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
    token_hash TEXT PRIMARY KEY,
    art TEXT NOT NULL,
    client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
    nutzer_id TEXT NOT NULL REFERENCES nutzer(id) ON DELETE CASCADE,
    scope TEXT NOT NULL,
    ablauf INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS medien (
    id TEXT PRIMARY KEY,
    nutzer_id TEXT NOT NULL REFERENCES nutzer(id) ON DELETE CASCADE,
    marke_id TEXT NOT NULL REFERENCES marken(id) ON DELETE CASCADE,
    art TEXT NOT NULL,
    dateiname TEXT NOT NULL,
    content_type TEXT,
    groesse INTEGER,
    pfad TEXT,
    status TEXT NOT NULL,
    upload_token_hash TEXT UNIQUE,
    upload_ablauf INTEGER,
    erstellt INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS entwuerfe (
    id TEXT PRIMARY KEY,
    nutzer_id TEXT NOT NULL REFERENCES nutzer(id) ON DELETE CASCADE,
    marke_id TEXT NOT NULL REFERENCES marken(id) ON DELETE CASCADE,
    plattform TEXT NOT NULL,
    format TEXT NOT NULL,
    text TEXT NOT NULL,
    medien TEXT NOT NULL,
    hashtags TEXT NOT NULL,
    geplant_fuer TEXT,
    status TEXT NOT NULL,
    hinweis TEXT,
    erstellt INTEGER NOT NULL,
    geaendert INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS hashtag_sets (
    id TEXT PRIMARY KEY,
    nutzer_id TEXT NOT NULL REFERENCES nutzer(id) ON DELETE CASCADE,
    marke_id TEXT NOT NULL REFERENCES marken(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    tags TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS statistiken (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nutzer_id TEXT NOT NULL REFERENCES nutzer(id) ON DELETE CASCADE,
    marke_id TEXT NOT NULL REFERENCES marken(id) ON DELETE CASCADE,
    plattform TEXT NOT NULL,
    datum TEXT NOT NULL,
    beitrag TEXT,
    impressionen INTEGER NOT NULL DEFAULT 0,
    reichweite INTEGER NOT NULL DEFAULT 0,
    likes INTEGER NOT NULL DEFAULT 0,
    kommentare INTEGER NOT NULL DEFAULT 0,
    shares INTEGER NOT NULL DEFAULT 0,
    saves INTEGER NOT NULL DEFAULT 0,
    follower INTEGER
);
CREATE TABLE IF NOT EXISTS markenstimmen (
    marke_id TEXT PRIMARY KEY REFERENCES marken(id) ON DELETE CASCADE,
    nutzer_id TEXT NOT NULL REFERENCES nutzer(id) ON DELETE CASCADE,
    daten TEXT NOT NULL,
    geaendert INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS vorschauen (
    token_hash TEXT PRIMARY KEY,
    entwurf_id TEXT NOT NULL REFERENCES entwuerfe(id) ON DELETE CASCADE,
    nutzer_id TEXT NOT NULL REFERENCES nutzer(id) ON DELETE CASCADE,
    inhalt_hash TEXT NOT NULL,
    ablauf INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS uebergaben (
    entwurf_id TEXT PRIMARY KEY REFERENCES entwuerfe(id) ON DELETE CASCADE,
    nutzer_id TEXT NOT NULL REFERENCES nutzer(id) ON DELETE CASCADE,
    adapter TEXT NOT NULL,
    extern_id TEXT,
    bestaetigt INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_entwuerfe_nutzer ON entwuerfe(nutzer_id, marke_id, status);
CREATE INDEX IF NOT EXISTS idx_statistiken ON statistiken(nutzer_id, marke_id, datum);
"""


class Datenbank:
    def __init__(self, pfad: str):
        self._sperre = threading.RLock()
        self.conn = sqlite3.connect(pfad, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        if pfad != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    def ausfuehren(self, sql: str, params=()) -> sqlite3.Cursor:
        with self._sperre:
            return self.conn.execute(sql, params)

    def eins(self, sql: str, params=()):
        with self._sperre:
            return self.conn.execute(sql, params).fetchone()

    def alle(self, sql: str, params=()) -> list:
        with self._sperre:
            return self.conn.execute(sql, params).fetchall()

    @contextmanager
    def transaktion(self):
        with self._sperre:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            self.conn.execute("COMMIT")
