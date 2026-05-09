import sqlite3
import os

DB_PATH = os.getenv("DB_PATH", "nonpaper.db")


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    conn = get_db()
    cur = conn.cursor()
    cur.executescript("""
        CREATE TABLE IF NOT EXISTS videos (
            id              TEXT PRIMARY KEY,
            title           TEXT NOT NULL,
            description     TEXT DEFAULT '',
            published_at    TEXT DEFAULT '',
            thumbnail_url   TEXT DEFAULT '',
            transcript_fetched  INTEGER DEFAULT 0,
            transcript_error    INTEGER DEFAULT 0
        );

        CREATE INDEX IF NOT EXISTS idx_videos_published ON videos(published_at DESC);

        CREATE TABLE IF NOT EXISTS segments (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            video_id    TEXT NOT NULL REFERENCES videos(id),
            text        TEXT NOT NULL,
            start_time  REAL NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_segments_video ON segments(video_id);

        -- Full-text search on video titles and descriptions
        CREATE VIRTUAL TABLE IF NOT EXISTS videos_fts USING fts5(
            video_id    UNINDEXED,
            title,
            description,
            tokenize    = 'unicode61'
        );

        -- Full-text search on transcript segments
        -- start_time stored as text (FTS only stores text); cast on retrieval
        CREATE VIRTUAL TABLE IF NOT EXISTS segments_fts USING fts5(
            video_id    UNINDEXED,
            start_time  UNINDEXED,
            text,
            tokenize    = 'unicode61'
        );

        -- ── Tahmin/İddia takipçisi ─────────────────────────────────
        CREATE TABLE IF NOT EXISTS claims (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            claim_text      TEXT    NOT NULL,
            video_id        TEXT,                         -- kaynak video (nullable)
            timecode        REAL,                         -- saniye
            claim_date      TEXT    DEFAULT '',           -- YYYY-MM-DD
            category        TEXT    DEFAULT '',           -- siyaset/ekonomi/dış/sosyal/...
            status          TEXT    DEFAULT 'pending',    -- pending|realized|failed|partial
            outcome_text    TEXT    DEFAULT '',
            outcome_date    TEXT    DEFAULT '',
            created_at      TEXT    DEFAULT CURRENT_TIMESTAMP,
            updated_at      TEXT    DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX IF NOT EXISTS idx_claims_status   ON claims(status);
        CREATE INDEX IF NOT EXISTS idx_claims_category ON claims(category);
        CREATE INDEX IF NOT EXISTS idx_claims_date     ON claims(claim_date DESC);
    """)

    # Migration: quote_text kolonunu ekle (varsa atlar)
    try:
        cur.execute("ALTER TABLE claims ADD COLUMN quote_text TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass  # zaten var

    conn.commit()
    conn.close()
