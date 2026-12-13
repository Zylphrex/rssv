#!/usr/bin/env python3
"""Scrape the channel index and every channel's series listing from allrss.se/dramas/.

For each channel (level-0 index), walks its feed (level-1) page by page,
following the 'Page N' marker items, and recursively descends into
sub-channel feeds. Collects every Series entry.
Skips 'Try beta now' promo items and page-marker items.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from db import connect, get_counts, upsert_channel, upsert_channel_series
from models import Channel, Enclosure, Series

INDEX_URL = "https://allrss.se/dramas/"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"
DB_PATH = "data/series.db"

SKIP_CHANNELS = (
    "recently",  # all duplicates
    "今日更新 - 暴风影视",  # all broken
)

RSS_NS = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
PAGE_RE = re.compile(r"^page\s*\d+$", re.IGNORECASE)
CHANNEL_GUID_RE = re.compile(r"^dramas:[a-z0-9]+$")
SERIES_GUID_RE = re.compile(r"^(?:f:)?\d+$")


@dataclass(slots=True)
class IndexResult:
    channels: list[Channel] = field(default_factory=list)
    skipped_titles: list[str] = field(default_factory=list)
    invalid_guids: list[str] = field(default_factory=list)


class Style:
    """Minimal ANSI styling that degrades cleanly in non-TTY / NO_COLOR environments."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    @classmethod
    def auto(cls, no_color: bool = False) -> Style:
        if no_color or "NO_COLOR" in os.environ:
            return cls(False)
        if os.environ.get("FORCE_COLOR"):
            return cls(True)
        return cls(sys.stdout.isatty() and os.environ.get("TERM") != "dumb")

    def _wrap(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.enabled else text

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def cyan(self, text: str) -> str:
        return self._wrap("36", text)

    def green(self, text: str) -> str:
        return self._wrap("32", text)

    def yellow(self, text: str) -> str:
        return self._wrap("33", text)

    def red(self, text: str) -> str:
        return self._wrap("31", text)


def display_width(text: str) -> int:
    width = 0
    for ch in text:
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def pad_right(text: str, width: int) -> str:
    pad = max(0, width - display_width(text))
    return text + (" " * pad)


def truncate_display(text: str, max_width: int) -> str:
    if display_width(text) <= max_width:
        return text
    if max_width <= 1:
        return "…"[:max_width]
    out: list[str] = []
    used = 0
    for ch in text:
        w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if used + w > max_width - 1:
            break
        out.append(ch)
        used += w
    return "".join(out) + "…"


def format_duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, rem = divmod(seconds, 60)
    if minutes < 60:
        return f"{int(minutes)}m {rem:.1f}s"
    hours, minutes = divmod(int(minutes), 60)
    return f"{hours}h {minutes}m {rem:.0f}s"


def format_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise RuntimeError(f"failed to fetch {url}: {err}") from err


def parse_xml(xml: str, url: str) -> ET.Element:
    try:
        return ET.fromstring(xml)
    except ET.ParseError as err:
        raise RuntimeError(f"invalid XML from {url}: {err}") from err


def child_text(el: ET.Element, tag: str) -> str:
    node = el.find(tag)
    return node.text.strip() if node is not None and node.text else ""


def enclosure_from_item(item: ET.Element) -> Enclosure:
    enc = item.find("enclosure")
    if enc is None:
        return Enclosure()
    return Enclosure(
        url=enc.get("url") or "",
        type=enc.get("type") or "",
        title=enc.get("title") or "",
        bookmark=enc.get("bookmark") or "",
        headers=enc.get("h") or "",
        subtitle=enc.get("sub") or "",
    )


def thumb_from_desc(el: ET.Element) -> str:
    desc = el.findtext("description") or ""
    start = desc.find("src='")
    if start == -1:
        start = desc.find('src="')
        quote = '"'
    else:
        quote = "'"
    if start == -1:
        return ""
    start += len("src='") if quote == "'" else len('src="')
    end = desc.find(quote, start)
    return desc[start:end] if end != -1 else ""


def is_promo(el: ET.Element) -> bool:
    title = child_text(el, "title").lower()
    guid = child_text(el, "guid")
    return "try beta" in title or "newmode" in guid


def is_page_marker(el: ET.Element) -> bool:
    return PAGE_RE.match(child_text(el, "title")) is not None


def is_subchannel(el: ET.Element) -> bool:
    enc = el.find("enclosure")
    return enc is not None and "channel=" in (enc.get("url") or "")


def channel_from_item(item: ET.Element) -> Channel:
    enclosure = enclosure_from_item(item)
    return Channel(
        title=child_text(item, "title"),
        enclosure=enclosure,
        thumbnail=thumb_from_desc(item) or child_text(item, RSS_NS + "image"),
        guid=child_text(item, "guid"),
    )


def get_channels(index_url: str = INDEX_URL) -> IndexResult:
    xml = fetch(index_url)
    root = parse_xml(xml, index_url)
    result = IndexResult()
    seen: set[tuple[str, str]] = set()

    for item in root.findall(".//item"):
        if is_promo(item):
            continue
        ch = channel_from_item(item)
        if ch.title.lower() in SKIP_CHANNELS:
            result.skipped_titles.append(ch.title)
            continue
        if not CHANNEL_GUID_RE.match(ch.guid):
            result.invalid_guids.append(ch.guid)
            continue
        key = (ch.guid, ch.enclosure.url)
        if key in seen:
            continue
        seen.add(key)
        result.channels.append(ch)
    return result


def series_from_item(item: ET.Element) -> Series:
    enclosure = enclosure_from_item(item)
    return Series(
        title=child_text(item, "title"),
        enclosure=enclosure,
        thumbnail=thumb_from_desc(item),
        guid=child_text(item, "guid"),
        pub_date=child_text(item, "pubDate"),
    )


def fetch_series_pages(
    feed_url: str,
    on_series: Callable[[Series], None],
    on_page: Callable[[], None] | None = None,
    delay: float = 0.5,
    max_pages: int = 100,
) -> int:
    url = feed_url
    count = 0
    for _ in range(max_pages):
        xml = fetch(url)
        root = parse_xml(xml, url)
        if on_page is not None:
            on_page()
        next_url = None
        for item in root.findall(".//item"):
            if is_promo(item):
                continue
            if is_page_marker(item):
                enc = item.find("enclosure")
                if enc is not None:
                    next_url = enc.get("url")
                continue
            if is_subchannel(item):
                enc = item.find("enclosure")
                sub_url = enc.get("url") if enc is not None else ""
                if sub_url:
                    count += fetch_series_pages(
                        sub_url, on_series, on_page, delay, max_pages
                    )
                continue
            series = series_from_item(item)
            if series.title or series.enclosure.url:
                on_series(series)
                count += 1
        if not next_url:
            break
        url = next_url
        if delay > 0:
            time.sleep(delay)
    return count


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Scrape channels and series from allrss.se/dramas/ into SQLite."
    )
    parser.add_argument("--db", default=DB_PATH, help=f"SQLite output path (default: {DB_PATH})")
    parser.add_argument(
        "--delay",
        type=float,
        default=0.5,
        help="Delay in seconds between paginated requests (default: 0.5)",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=100,
        help="Maximum pages to follow per feed (default: 100)",
    )
    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print every scraped series and skipped item",
    )
    verbosity.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Only print errors and the final summary",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI color output",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)

    style = Style.auto(args.no_color)
    is_tty = sys.stdout.isatty()
    live_progress = is_tty and not args.verbose and not args.quiet

    started_at = time.monotonic()
    conn = connect(args.db)
    try:
        before_channels, before_series, before_links = get_counts(conn)

        if not args.quiet:
            print(
                f"{style.bold('Scraping')} {style.cyan(INDEX_URL)} {style.dim('->')} {args.db}"
            )

        index = get_channels()
        channels = index.channels

        if not args.quiet:
            skip_note = ""
            if index.skipped_titles:
                skipped_list = ", ".join(index.skipped_titles)
                skip_note = style.dim(f" (skipped {len(index.skipped_titles)}: {skipped_list})")
            print(f"Found {style.bold(str(len(channels)))} channels{skip_note}")
            if index.invalid_guids:
                invalid_list = ", ".join(repr(g) for g in index.invalid_guids)
                print(
                    style.yellow(
                        f"  Skipped {len(index.invalid_guids)} invalid channel guid(s): {invalid_list}"
                    )
                )
            print()

        for ch in channels:
            upsert_channel(conn, ch)

        total_channels = len(channels)
        idx_width = len(str(total_channels))
        title_width = min(max((display_width(ch.title) for ch in channels), default=0), 36)
        guid_width = max((len(ch.guid) for ch in channels), default=0)

        total_pages = 0
        total_invalid = 0
        total_dupes = 0

        for pos, ch in enumerate(channels, start=1):
            ch_start = time.monotonic()
            seen: set[tuple[str, str]] = set()
            ch_series = 0
            ch_pages = 0
            ch_invalid = 0
            ch_dupes = 0

            prefix = f"[{pos:>{idx_width}}/{total_channels}]"
            padded_title = pad_right(truncate_display(ch.title, title_width), title_width)
            padded_guid = f"{ch.guid:<{guid_width}}"

            if args.verbose:
                print(f"{style.cyan(prefix)} {style.bold(ch.title)} {style.dim(f'({ch.guid})')}")

            def render_live() -> None:
                if not live_progress:
                    return
                cols = shutil.get_terminal_size((80, 24)).columns
                raw = (
                    f"  {prefix} {padded_title}  {padded_guid}  "
                    f"page {ch_pages} · {ch_series:,} series..."
                )
                line = truncate_display(raw, max(20, cols - 1))
                sys.stdout.write(f"\r\x1b[2K{style.dim(line)}")
                sys.stdout.flush()

            def on_page() -> None:
                nonlocal ch_pages
                ch_pages += 1
                render_live()

            def on_series(s: Series) -> None:
                nonlocal ch_series, ch_invalid, ch_dupes
                if not SERIES_GUID_RE.match(s.guid):
                    ch_invalid += 1
                    if args.verbose:
                        print(f"    {style.yellow('!')} skip invalid guid {s.guid!r} ({s.title})")
                    return
                key = (s.guid, s.enclosure.url)
                if key in seen:
                    ch_dupes += 1
                    if args.verbose:
                        print(f"    {style.dim('·')} duplicate {s.guid}  {s.title}")
                    return
                seen.add(key)
                upsert_channel_series(conn, ch.guid, ch_series, s)
                ch_series += 1
                if args.verbose:
                    label = s.title or style.dim(s.enclosure.url or "(untitled)")
                    print(f"    {style.green('+')} {style.dim(f'{s.guid:<10}')} {label}")
                else:
                    render_live()

            fetch_series_pages(
                ch.enclosure.url,
                on_series=on_series,
                on_page=on_page,
                delay=args.delay,
                max_pages=args.max_pages,
            )

            total_pages += ch_pages
            total_invalid += ch_invalid
            total_dupes += ch_dupes
            ch_elapsed = format_duration(time.monotonic() - ch_start)

            if not args.quiet:
                if live_progress:
                    sys.stdout.write("\r\x1b[2K")
                notes: list[str] = []
                if ch_invalid:
                    notes.append(style.yellow(f"{ch_invalid} invalid"))
                if ch_dupes:
                    dupe_word = "dupe" if ch_dupes == 1 else "dupes"
                    notes.append(style.dim(f"{ch_dupes} {dupe_word}"))
                note_str = f"  ({', '.join(notes)})" if notes else ""
                if args.verbose:
                    print(
                        f"  {style.green('✓')} {ch_series:,} series across {ch_pages} pages "
                        f"in {ch_elapsed}{note_str}"
                    )
                else:
                    print(
                        f"  {style.green('✓')} {style.dim(prefix)} {padded_title}  "
                        f"{style.dim(padded_guid)}  {ch_series:>6,} series  "
                        f"{style.dim(f'{ch_pages:>3}p  {ch_elapsed:>6}')}{note_str}"
                    )

        conn.commit()
        after_channels, after_series, after_links = get_counts(conn)
    except KeyboardInterrupt:
        conn.rollback()
        if live_progress:
            sys.stdout.write("\r\x1b[2K")
            sys.stdout.flush()
        print(f"\n{style.yellow('Interrupted.')}", file=sys.stderr)
        return 130
    finally:
        conn.close()

    elapsed = format_duration(time.monotonic() - started_at)
    db_size = format_bytes(Path(args.db).stat().st_size)
    new_series = after_series - before_series
    new_channels = after_channels - before_channels

    new_series_str = (
        style.green(f" (+{new_series:,} new)")
        if new_series > 0
        else style.dim(" (+0 new)")
    )
    new_channels_str = (
        style.green(f" (+{new_channels} new)")
        if new_channels > 0
        else ""
    )

    if not args.quiet:
        print()
    print(style.bold("Summary"))
    print(
        f"  Channels : {len(channels)} scraped{new_channels_str}"
        + (f", {len(index.skipped_titles)} skipped" if index.skipped_titles else "")
    )
    print(
        f"  Series   : {after_series:,} unique{new_series_str} · "
        f"{after_links:,} channel entries · {total_pages:,} pages"
    )
    if total_invalid or total_dupes:
        parts = []
        if total_invalid:
            parts.append(f"{total_invalid:,} invalid guid(s)")
        if total_dupes:
            parts.append(f"{total_dupes:,} duplicate(s)")
        print(f"  Filtered : {', '.join(parts)}")
    print(f"  Database : {args.db} ({db_size})")
    print(f"  Elapsed  : {elapsed}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as err:  # noqa: BLE001
        print(f"error: {err}", file=sys.stderr)
        sys.exit(1)
