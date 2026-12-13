"""Data models for scraped allrss.se content.

Two levels, mirroring the feed hierarchy:

    Channel <-> Series

A series may appear on several channels (each channel lists it under
its own guid), so the relationship is many-to-many; see scripts/db.py
for how it is persisted.

See scripts/scrape.py for the level-0 fetch; deeper levels are scraped
from each item's enclosure URL.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class Enclosure:
    """The <enclosure> attachment carried by every <item>."""

    url: str = ""
    type: str = ""
    title: str = ""
    bookmark: str = ""
    headers: str = ""
    subtitle: str = ""


@dataclass(slots=True)
class Channel:
    """A channel from the top-level index (allrss.se/dramas/)."""

    title: str
    enclosure: Enclosure
    thumbnail: str
    guid: str


@dataclass(slots=True)
class Series:
    """A film/drama listing from a channel feed (?channel=...)."""

    title: str
    enclosure: Enclosure
    thumbnail: str
    guid: str
    pub_date: str = ""
