"""SQLite persistence for scraped allrss.se content.

Stores the scrape results of scripts/scrape.py: channels and their
series listings. A series may appear on several channels, so the
relationship is many-to-many: a canonical `series` row (keyed by
guid) carries the series metadata (enclosure, thumbnail, pub date),
and `channel_series` is a pure join table.

Inserts are upserts (idempotent): channels are keyed by guid,
series by guid.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from models import Channel, Series

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    guid         TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    thumbnail    TEXT NOT NULL DEFAULT '',
    enclosure_url  TEXT NOT NULL DEFAULT '',
    enclosure_type TEXT NOT NULL DEFAULT '',
    enclosure_title TEXT NOT NULL DEFAULT '',
    enclosure_bookmark TEXT NOT NULL DEFAULT '',
    enclosure_headers TEXT NOT NULL DEFAULT '',
    enclosure_subtitle TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS series (
    guid   TEXT PRIMARY KEY,
    title  TEXT NOT NULL,
    thumbnail  TEXT NOT NULL DEFAULT '',
    pub_date   TEXT NOT NULL DEFAULT '',
    enclosure_url  TEXT NOT NULL DEFAULT '',
    enclosure_type TEXT NOT NULL DEFAULT '',
    enclosure_title TEXT NOT NULL DEFAULT '',
    enclosure_bookmark TEXT NOT NULL DEFAULT '',
    enclosure_headers TEXT NOT NULL DEFAULT '',
    enclosure_subtitle TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS channel_series (
    channel_guid TEXT NOT NULL REFERENCES channels(guid) ON DELETE CASCADE,
    series_guid  TEXT NOT NULL REFERENCES series(guid) ON DELETE CASCADE,
    series_index INTEGER NOT NULL,
    PRIMARY KEY (channel_guid, series_guid)
);

CREATE INDEX IF NOT EXISTS idx_channel_series_channel ON channel_series(channel_guid);
CREATE INDEX IF NOT EXISTS idx_channel_series_series ON channel_series(series_guid);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    return conn


def get_counts(conn: sqlite3.Connection) -> tuple[int, int, int]:
    """Return (channels, series, channel_series) row counts."""
    channels = conn.execute("SELECT COUNT(*) FROM channels").fetchone()[0]
    series = conn.execute("SELECT COUNT(*) FROM series").fetchone()[0]
    links = conn.execute("SELECT COUNT(*) FROM channel_series").fetchone()[0]
    return channels, series, links


def upsert_channel(conn: sqlite3.Connection, ch: Channel) -> str:
    enc = ch.enclosure
    conn.execute(
        """
        INSERT INTO channels
            (guid, title, thumbnail, enclosure_url, enclosure_type,
             enclosure_title, enclosure_bookmark, enclosure_headers,
             enclosure_subtitle)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(guid) DO UPDATE SET
            title = excluded.title,
            thumbnail = excluded.thumbnail,
            enclosure_url = excluded.enclosure_url,
            enclosure_type = excluded.enclosure_type,
            enclosure_title = excluded.enclosure_title,
            enclosure_bookmark = excluded.enclosure_bookmark,
            enclosure_headers = excluded.enclosure_headers,
            enclosure_subtitle = excluded.enclosure_subtitle
        """,
        (
            ch.guid,
            ch.title,
            ch.thumbnail,
            enc.url,
            enc.type,
            enc.title,
            enc.bookmark,
            enc.headers,
            enc.subtitle,
        ),
    )
    return ch.guid


def upsert_series(conn: sqlite3.Connection, s: Series) -> str:
    enc = s.enclosure
    conn.execute(
        """
        INSERT INTO series
            (guid, title, enclosure_url, enclosure_type, enclosure_title,
             enclosure_bookmark, enclosure_headers, enclosure_subtitle,
             thumbnail, pub_date)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(guid) DO UPDATE SET
            title = excluded.title,
            enclosure_url = excluded.enclosure_url,
            enclosure_type = excluded.enclosure_type,
            enclosure_title = excluded.enclosure_title,
            enclosure_bookmark = excluded.enclosure_bookmark,
            enclosure_headers = excluded.enclosure_headers,
            enclosure_subtitle = excluded.enclosure_subtitle,
            thumbnail = excluded.thumbnail,
            pub_date = excluded.pub_date
        """,
        (
            s.guid,
            s.title,
            enc.url,
            enc.type,
            enc.title,
            enc.bookmark,
            enc.headers,
            enc.subtitle,
            s.thumbnail,
            s.pub_date,
        ),
    )
    return s.guid


def upsert_channel_series(
    conn: sqlite3.Connection, channel_guid: str, series_index: int, s: Series
) -> None:
    upsert_series(conn, s)
    conn.execute(
        """
        INSERT INTO channel_series (channel_guid, series_guid, series_index)
        VALUES (?, ?, ?)
        ON CONFLICT(channel_guid, series_guid) DO UPDATE SET
            series_index = excluded.series_index
        """,
        (channel_guid, s.guid, series_index),
    )
