import argparse
import hashlib
import http.client
import ipaddress
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unicodedata
import urllib.error
import urllib.request
import time
import xml.etree.ElementTree as ET

from abc import ABC, abstractmethod
from collections import defaultdict, deque
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Deque, Generator, TextIO
from urllib.parse import urlencode, urljoin


USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"
DEFAULT_DB_PATH = Path("data/data_raw.db")
DEFAULT_TMDB_DIR = Path("data/tmdb")
TMDB_API_BASE_URL = "https://api.themoviedb.org/3"
TMDB_APPEND_TO_RESPONSE = "credits,external_ids,alternative_titles,content_ratings"

DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS channel (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    name   TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    url    TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS series_canonical (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    title          TEXT NOT NULL,
    english_title  TEXT NOT NULL DEFAULT '',
    normalized_key TEXT NOT NULL UNIQUE,
    thumbnail      TEXT NOT NULL DEFAULT '',
    episode_count  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS series (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id          INTEGER NOT NULL REFERENCES channel(id) ON DELETE CASCADE,
    title               TEXT NOT NULL,
    url                 TEXT NOT NULL,
    thumbnail           TEXT NOT NULL DEFAULT '',
    trail               TEXT NOT NULL DEFAULT '',
    episode_count       INTEGER NOT NULL DEFAULT 0,
    canonical_series_id INTEGER REFERENCES series_canonical(id),
    UNIQUE(channel_id, url)
);

CREATE TABLE IF NOT EXISTS episodes (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    series_id INTEGER NOT NULL REFERENCES series(id) ON DELETE CASCADE,
    name      TEXT NOT NULL,
    url       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_series_channel_id ON series(channel_id);
CREATE INDEX IF NOT EXISTS idx_episodes_series_id ON episodes(series_id);
"""

ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])"
)
CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")


class ImgSrcParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.src = None

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            self.src = dict(attrs).get("src")


def parse_img_src(raw_html: str) -> str:
    parser = ImgSrcParser()
    parser.feed(raw_html)

    return parser.src or ""


def sanitize_text(text: str) -> str:
    """Strip ANSI escape sequences and collapse control characters/whitespace."""
    cleaned = ANSI_ESCAPE_RE.sub("", text)
    cleaned = CONTROL_CHAR_RE.sub(" ", cleaned)
    return " ".join(cleaned.split())


def sanitize_url(url: str) -> str:
    """Strip ANSI escape sequences, control characters, and surrounding whitespace."""
    cleaned = ANSI_ESCAPE_RE.sub("", url)
    cleaned = CONTROL_CHAR_RE.sub("", cleaned)
    return cleaned.strip()


def child_text(el: ET.Element, tag: str) -> str:
    node = el.find(tag)
    return node.text.strip() if node is not None and node.text else ""


@dataclass(frozen=True)
class Episode:
    name: str
    url: str


@dataclass(frozen=True)
class Series:
    channel: str
    title: str
    url: str
    trail: list[str]
    thumbnail: str


class ExactHeader(str):
    def capitalize(self):
        return self

    def title(self):
        return self


@dataclass
class Link:
    url: str
    trail: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class FetchError:
    url: str
    message: str
    trail: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        text = self.message
        if self.url and self.url not in self.message:
            text = f"{text} ({self.url})"
        trail = [seg for seg in (sanitize_text(s) for s in self.trail) if seg]
        if trail:
            text = f"{text} [{' > '.join(trail)}]"
        return text


def pretty_xml(el: ET.Element) -> str:
    ET.indent(el, space="  ")
    return ET.tostring(el, encoding="unicode")


class Channel(ABC):
    def __init__(self, name: str, url: str):
        self.name = name
        self.url = url
        self.errors: list[FetchError] = []

    @abstractmethod
    def series(self) -> Generator[Series, None, None]:
        raise NotImplementedError

    @abstractmethod
    def episodes(self, url: str) -> list[Episode]:
        raise NotImplementedError

    def _headers(self, url: str) -> dict[str, str]:
        return {"user-agent": USER_AGENT}

    def _fetch(self, url: str) -> str:
        request = urllib.request.Request(url)
        for k, v in self._headers(url).items():
            request.add_unredirected_header(ExactHeader(k), v)
        try:
            with urllib.request.urlopen(request, timeout=30) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except (
            urllib.error.URLError,
            http.client.HTTPException,
            TimeoutError,
            OSError,
            ValueError,
        ) as err:
            raise RuntimeError(f"failed to fetch {url}: {err}") from err

    def _fetch_xml(self, url: str) -> ET.Element:
        xml = self._fetch(url).lstrip("\ufeff \t\r\n")
        if not xml:
            raise RuntimeError(f"empty XML response from {url}")
        if not xml.startswith("<"):
            raise RuntimeError(f"invalid XML response from {url}")
        try:
            return ET.fromstring(xml)
        except ET.ParseError as err:
            raise RuntimeError(f"invalid XML from {url}: {err}") from err

    def _try_fetch_xml(self, link: Link) -> ET.Element | None:
        """Fetch and parse XML, recording any error instead of aborting the channel."""
        url = sanitize_url(link.url)
        try:
            return self._fetch_xml(url)
        except Exception as err:  # noqa: BLE001
            message = sanitize_text(str(err)) or type(err).__name__
            self.errors.append(
                FetchError(
                    url=url,
                    message=message,
                    trail=[
                        seg for seg in (sanitize_text(s) for s in link.trail) if seg
                    ],
                )
            )
            return None


class AllRSSChannel(Channel):
    PAGE_RE = re.compile(r"^page\s*\d+$", re.IGNORECASE)

    def series(self) -> Generator[Series, None, None]:
        self.errors.clear()
        yield from self.__fetch_series(self.url)

    def __fetch_series(self, url: str):
        links: Deque[Link] = deque([Link(url=url, trail=[self.name])])
        visited: set[str] = set()

        while links:
            link = links.popleft()
            page_key = sanitize_url(link.url)
            if not page_key or page_key in visited:
                continue
            visited.add(page_key)
            xml = self._try_fetch_xml(link)
            if xml is None:
                continue

            for item in xml.findall(".//item"):
                if self.__is_promo(item):
                    continue

                if self.__is_subchannel(item) or self.__is_page_marker(item):
                    enc = item.find("enclosure")
                    if enc is None:
                        continue

                    raw_page_url = sanitize_url(enc.get("url") or "")
                    if raw_page_url:
                        next_url = urljoin(page_key, raw_page_url)
                        if next_url not in visited:
                            links.append(
                                Link(
                                    url=next_url,
                                    trail=link.trail
                                    + [sanitize_text(child_text(item, "title"))],
                                )
                            )
                            continue

                title = sanitize_text(child_text(item, "title"))
                if not title:
                    continue

                enc = item.find("enclosure")
                if enc is None:
                    continue
                series_url = sanitize_url(enc.get("url") or "")
                if not series_url:
                    continue

                series_url = urljoin(page_key, series_url)

                yield Series(
                    channel=self.name,
                    title=title,
                    url=series_url,
                    thumbnail=self.__extract_thumbnail(item),
                    trail=[
                        seg for seg in (sanitize_text(s) for s in link.trail) if seg
                    ],
                )

    def episodes(self, url: str) -> list[Episode]:
        return self.__fetch_episodes(url)

    def __fetch_episodes(self, url: str) -> list[Episode]:
        try:
            xml = self._fetch_xml(url)
        except Exception:  # noqa: BLE001
            return []

        episodes = []

        for item in xml.findall(".//item"):
            title = sanitize_text(child_text(item, "title"))
            if not title:
                continue
            enc = item.find("enclosure")
            if enc is None:
                continue
            episode_url = sanitize_url(enc.get("url") or "")
            if not episode_url.startswith(("http://", "https://")):
                continue
            episodes.append(
                Episode(
                    name=title,
                    url=episode_url,
                )
            )

        return episodes

    def __is_promo(self, el: ET.Element) -> bool:
        title = child_text(el, "title").lower()
        guid = child_text(el, "guid")
        return "try beta" in title or "newmode" in guid

    def __is_page_marker(self, el: ET.Element) -> bool:
        return AllRSSChannel.PAGE_RE.match(child_text(el, "title")) is not None

    def __is_subchannel(self, el: ET.Element) -> bool:
        enc = el.find("enclosure")
        return enc is not None and "channel=" in (enc.get("url") or "")

    def __extract_thumbnail(self, el: ET.Element) -> str:
        description = child_text(el, "description")
        if not description:
            return ""

        return parse_img_src(description)


class RSSGleezeChannel(Channel):
    SOURCE_RE = re.compile(r"/sources/[a-z]{3}/(year|category)", re.IGNORECASE)
    _public_ip: str | None = None

    @property
    def public_ip(self) -> str:
        """Lazily resolve and cache the caller's public IP for request signing."""
        if RSSGleezeChannel._public_ip is None:
            try:
                with urllib.request.urlopen("https://api.ipify.org", timeout=5) as resp:
                    candidate = resp.read().decode("utf-8", errors="replace").strip()
                ipaddress.ip_address(candidate)
                RSSGleezeChannel._public_ip = candidate
            except (
                urllib.error.URLError,
                http.client.HTTPException,
                TimeoutError,
                OSError,
                ValueError,
            ) as err:
                raise RuntimeError(f"failed to resolve public IP: {err}") from err
        assert RSSGleezeChannel._public_ip is not None
        return RSSGleezeChannel._public_ip

    def series(self) -> Generator[Series, None, None]:
        self.errors.clear()
        yield from self.__fetch_series(self.url)

    def __fetch_series(self, url: str) -> Generator[Series, None, None]:
        links: Deque[Link] = deque([Link(url=url, trail=[self.name])])
        visited: set[str] = set()

        while links:
            link = links.popleft()
            page_key = sanitize_url(link.url)
            if not page_key or page_key in visited:
                continue
            visited.add(page_key)
            xml = self._try_fetch_xml(link)
            if xml is None:
                continue

            for item in xml.findall(".//item"):
                if self.__is_recent(item) or self.__is_others(item):
                    continue

                if self.__is_subchannel(item) or self.__is_source(item):
                    raw_page_url = sanitize_url(child_text(item, "link"))
                    if raw_page_url:
                        next_url = urljoin(page_key, raw_page_url)
                        if next_url not in visited:
                            links.append(
                                Link(
                                    url=next_url,
                                    trail=link.trail
                                    + [sanitize_text(child_text(item, "title"))],
                                )
                            )
                    continue

                item_url = sanitize_url(child_text(item, "link"))
                if not item_url.startswith(("http://", "https://")):
                    continue

                yield Series(
                    channel=self.name,
                    title=sanitize_text(child_text(item, "title")),
                    url=item_url,
                    thumbnail=self.__extract_thumbnail(item),
                    trail=[
                        seg for seg in (sanitize_text(s) for s in link.trail) if seg
                    ],
                )

    def episodes(self, url: str) -> list[Episode]:
        return self.__fetch_episodes(url)

    def __fetch_episodes(self, url: str) -> list[Episode]:
        try:
            xml = self._fetch_xml(url)
        except Exception:  # noqa: BLE001
            return []

        episodes = []
        for item in xml.findall(".//item"):
            title = sanitize_text(child_text(item, "title"))
            if not title:
                continue
            url = sanitize_url(child_text(item, "link"))
            if not url.startswith(("http://", "https://")):
                continue
            episodes.append(Episode(name=title, url=url))
        return episodes

    def _headers(self, url: str) -> dict[str, str]:
        headers = super()._headers(url)
        headers["ver"] = "i2.020"

        payload = f"{url}Efg753Kfr#78edWdUe&59bNde{self.public_ip}"
        headers["uid"] = hashlib.md5(payload.encode("utf-8")).hexdigest()

        return headers

    def _fetch(self, url: str) -> str:
        url = url.replace("feed.ocry.com", "rss.gleeze.com")
        return super()._fetch(url)

    def __is_recent(self, el: ET.Element) -> bool:
        title = child_text(el, "title").lower()
        return "recent" in title

    def __is_others(self, el: ET.Element) -> bool:
        title = child_text(el, "title").lower()
        return title == "others"

    def __is_subchannel(self, el: ET.Element) -> bool:
        return "/channels/" in child_text(el, "link")

    def __is_source(self, el: ET.Element) -> bool:
        return RSSGleezeChannel.SOURCE_RE.search(child_text(el, "link")) is not None

    def __extract_thumbnail(self, el: ET.Element) -> str:
        description = child_text(el, "description")
        if not description:
            return ""

        class ImgSrcParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.src = None

            def handle_starttag(self, tag, attrs):
                if tag == "img":
                    self.src = dict(attrs).get("src")

        parser = ImgSrcParser()
        parser.feed(description)

        return parser.src or ""


CHANNELS: list[Channel] = [
    AllRSSChannel(
        name="HK Drama",
        url="https://vrss.stream/dramas/?channel=hk-drama&amp;nocache=1",
    ),
    AllRSSChannel(
        name="HK Variety & News",
        url="https://vrss.stream/dramas/?channel=hk-variety&amp;nocache=1",
    ),
    # AllRSSChannel(
    #     name="Korean Drama",
    #     url="https://vrss.stream/dramas/?subchannel=kr-rss&amp;nocache=1",
    # ),
    # AllRSSChannel(
    #     name="Korean Variety",
    #     url="https://vrss.stream/dramas/?channel=korean-variety&amp;nocache=1",
    # ),
    # AllRSSChannel(
    #     name="Chinese Drama",
    #     url="https://vrss.stream/dramas/?subchannel=cn-rss&amp;nocache=1",
    # ),
    # AllRSSChannel(
    #     name="Taiwanese Drama",
    #     url="https://vrss.stream/dramas/?subchannel=tw-rss&amp;nocache=1",
    # ),
    # AllRSSChannel(
    #     name="Japanese Drama",
    #     url="https://vrss.stream/dramas/?subchannel=jp-rss&amp;nocache=1",
    # ),
    # AllRSSChannel(
    #     name="Movies",
    #     url="https://vrss.stream/dramas/?channel=movies&amp;nocache=1",
    # ),
    # AllRSSChannel(
    #     name="Anime",
    #     url="https://vrss.stream/dramas/?channel=anime&amp;nocache=1",
    # ),
    # AllRSSChannel(
    #     name="HK Drama (English Subtitles)",
    #     url="https://vrss.stream/dramas/?channel=hk-drama-englishsubtitles&amp;nocache=1",
    # ),
    RSSGleezeChannel(
        name="香港電視劇",
        url="http://feed.ocry.com/channels/dramaHK",
    ),
    # RSSGleezeChannel(
    #     name="綜藝娛樂",
    #     url="http://feed.ocry.com/channels/variety.xml",
    # ),
    RSSGleezeChannel(
        name="香港綜藝",
        url="http://feed.ocry.com/channels/varietyHK",
    ),
    # RSSGleezeChannel(
    #     name="中日韓台劇 - 粵語",
    #     url="http://feed.ocry.com/channels/dramaAsia.xml",
    # ),
    # RSSGleezeChannel(
    #     name="電影 - Movie",
    #     url="http://feed.ocry.com/channels/movie.xml",
    # ),
    # RSSGleezeChannel(
    #     name="卡通/動漫",
    #     url="http://feed.ocry.com/channels/cartoon.xml",
    # ),
]


class Style:
    """Minimal ANSI styling that degrades cleanly in non-TTY / NO_COLOR environments."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    @classmethod
    def auto(cls, no_color: bool = False, stream: TextIO | None = None) -> "Style":
        target = sys.stdout if stream is None else stream
        if no_color or os.environ.get("NO_COLOR"):
            return cls(False)
        if os.environ.get("FORCE_COLOR"):
            return cls(True)
        isatty = getattr(target, "isatty", None)
        return cls(bool(isatty and isatty()) and os.environ.get("TERM") != "dumb")

    def _wrap(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.enabled else text

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def red(self, text: str) -> str:
        return self._wrap("31", text)

    def green(self, text: str) -> str:
        return self._wrap("32", text)

    def yellow(self, text: str) -> str:
        return self._wrap("33", text)

    def magenta(self, text: str) -> str:
        return self._wrap("35", text)

    def cyan(self, text: str) -> str:
        return self._wrap("36", text)


@dataclass(frozen=True)
class Glyphs:
    """Output chrome symbols with automatic ASCII fallback for non-UTF-8 streams."""

    header_prefix: str = "──"
    rule: str = "─"
    dot: str = "·"
    sep: str = " › "
    ok: str = "✓"
    err: str = "✗"
    warn: str = "!"

    @classmethod
    def for_stream(cls, stream: TextIO) -> "Glyphs":
        encoding = getattr(stream, "encoding", None)
        if not encoding:
            return cls()
        sample = "──·›✓✗!"
        try:
            sample.encode(encoding, errors="strict")
        except (UnicodeEncodeError, LookupError):
            return cls(
                header_prefix="--",
                rule="-",
                dot="|",
                sep=" > ",
                ok="OK",
                err="ERR",
                warn="!",
            )
        return cls()


@dataclass
class ChannelStats:
    name: str
    source: str
    url: str = ""
    count: int = 0
    elapsed: float = 0.0
    errors: list[str] = field(default_factory=list)
    interrupted: bool = False

    @property
    def error(self) -> str | None:
        if not self.errors:
            return None
        if len(self.errors) == 1:
            return self.errors[0]
        return f"{len(self.errors)} errors (first: {self.errors[0]})"

    @property
    def status(self) -> str:
        if self.interrupted:
            return "interrupted"
        if self.errors:
            return "partial" if self.count > 0 else "error"
        if self.count == 0:
            return "empty"
        return "ok"


def configure_stream_errors(stream: TextIO) -> None:
    reconfigure = getattr(stream, "reconfigure", None)
    if callable(reconfigure) and getattr(stream, "errors", None) == "strict":
        try:
            reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def silence_broken_pipe() -> None:
    try:
        devnull = open(os.devnull, "w", encoding="utf-8")
        if hasattr(sys.stdout, "fileno"):
            os.dup2(devnull.fileno(), sys.stdout.fileno())
            devnull.close()
        else:
            sys.stdout = devnull
    except (AttributeError, OSError, ValueError):
        pass


def char_width(ch: str) -> int:
    if unicodedata.combining(ch) or unicodedata.category(ch) in (
        "Mn",
        "Me",
        "Cf",
        "Cc",
    ):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def display_width(text: str) -> int:
    """Return terminal display width accounting for wide East Asian and zero-width chars."""
    plain = ANSI_ESCAPE_RE.sub("", text)
    return sum(char_width(ch) for ch in plain)


def pad_right(text: str, width: int) -> str:
    return text + (" " * max(0, width - display_width(text)))


def pad_left(text: str, width: int) -> str:
    return (" " * max(0, width - display_width(text))) + text


def terminal_columns(default: int = 80, max_cols: int = 100) -> int:
    cols = shutil.get_terminal_size((default, 24)).columns
    return min(cols if cols > 0 else default, max_cols)


def format_duration(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, rem = divmod(seconds, 60)
    if minutes < 60:
        return f"{int(minutes)}m {rem:.1f}s"
    hours, minutes = divmod(int(minutes), 60)
    return f"{hours}h {minutes}m {rem:.0f}s"


def channel_source_label(channel: Channel) -> str:
    name = type(channel).__name__
    return name.removesuffix("Channel") or name


def format_trail(trail: list[str], style: Style, glyphs: Glyphs | None = None) -> str:
    glyphs = glyphs or Glyphs()
    parts = [seg for seg in (sanitize_text(s) for s in trail) if seg]
    if not parts:
        return style.dim("(none)")
    if len(parts) == 1:
        return style.dim(parts[0])
    sep = style.dim(glyphs.sep)
    return sep.join([style.dim(parts[0]), *(style.yellow(seg) for seg in parts[1:])])


def print_channel_header(
    index: int,
    total: int,
    channel: Channel,
    style: Style,
    glyphs: Glyphs | None = None,
    file: TextIO | None = None,
) -> None:
    file = sys.stdout if file is None else file
    glyphs = glyphs or Glyphs.for_stream(file)
    idx_width = len(str(total))
    badge = f"[{index:>{idx_width}}/{total}]"
    source = sanitize_text(channel_source_label(channel))
    name = sanitize_text(channel.name) or "(unnamed)"
    url = sanitize_url(channel.url)

    cols = terminal_columns()
    plain_prefix = f"{glyphs.header_prefix} {badge} {name} {glyphs.dot} {source} "
    rule_len = max(4, cols - display_width(plain_prefix) - 1)

    header = (
        f"{style.dim(glyphs.header_prefix)} {style.cyan(badge)} {style.bold(name)} "
        f"{style.dim(glyphs.dot)} {style.magenta(source)} {style.dim(glyphs.rule * rule_len)}"
    )
    print(header, file=file)
    print(f"   {style.dim(url)}", file=file, flush=True)


def print_series_item(
    index: int,
    series: Series,
    style: Style,
    glyphs: Glyphs | None = None,
    file: TextIO | None = None,
) -> None:
    file = sys.stdout if file is None else file
    glyphs = glyphs or Glyphs.for_stream(file)
    title = sanitize_text(series.title) or style.dim("(untitled)")
    url = sanitize_url(series.url) or style.dim("(missing url)")
    thumbnail = sanitize_url(series.thumbnail) or style.dim("(missing thumbnail)")
    print(f"  {style.green(f'{index:>4}.')}  {style.bold(title)}", file=file)
    print(
        f"         {style.dim('trail    ')}  {format_trail(series.trail, style, glyphs)}",
        file=file,
    )
    print(f"         {style.dim('url      ')}  {style.cyan(url)}", file=file)
    print(f"         {style.dim('thumbnail')}  {style.cyan(thumbnail)}", file=file)


def print_channel_footer(
    stats: ChannelStats,
    style: Style,
    glyphs: Glyphs | None = None,
    file: TextIO | None = None,
) -> None:
    file = sys.stdout if file is None else file
    glyphs = glyphs or Glyphs.for_stream(file)
    elapsed = format_duration(stats.elapsed)
    if stats.interrupted:
        count_note = f" after {stats.count:,} series" if stats.count > 0 else ""
        err_note = f" with {len(stats.errors)} error(s)" if stats.errors else ""
        print(
            f"  {style.yellow(glyphs.warn)} "
            f"{style.yellow(f'interrupted{count_note}{err_note}')} "
            f"{style.dim(f'({elapsed})')}",
            file=file,
        )
    elif stats.errors:
        suffix = (
            f"after {stats.count:,} series in {elapsed}" if stats.count > 0 else elapsed
        )
        if len(stats.errors) == 1:
            err = sanitize_text(stats.errors[0]) or "unknown error"
            print(
                f"  {style.red(glyphs.err)} {style.red(err)} {style.dim(f'({suffix})')}",
                file=file,
            )
        else:
            print(
                f"  {style.red(glyphs.err)} {style.red(f'{len(stats.errors)} errors')} "
                f"{style.dim(f'({suffix})')}",
                file=file,
            )
            for raw_err in stats.errors:
                err = sanitize_text(raw_err) or "unknown error"
                print(
                    f"    {style.red(glyphs.dot)} {style.red(err)}",
                    file=file,
                )
    elif stats.count == 0:
        print(
            f"  {style.yellow(glyphs.warn)} {style.yellow('0 series')} {style.dim(f'in {elapsed}')}",
            file=file,
        )
    else:
        print(
            f"  {style.green(glyphs.ok)} {style.bold(f'{stats.count:,}')} series "
            f"{style.dim(f'in {elapsed}')}",
            file=file,
        )
    print(file=file, flush=True)


def _stats_detail_label(stats: ChannelStats) -> str:
    if stats.interrupted:
        return (
            f"{stats.count:,} series (interrupted)"
            if stats.count > 0
            else "interrupted"
        )
    if stats.errors:
        if stats.count > 0:
            suffix = f", {len(stats.errors)} errors" if len(stats.errors) > 1 else ""
            return f"{stats.count:,} series (partial{suffix})"
        return (
            f"failed ({len(stats.errors)} errors)"
            if len(stats.errors) > 1
            else "failed"
        )
    return f"{stats.count:,} series"


def print_summary(
    stats_list: list[ChannelStats],
    total_elapsed: float,
    style: Style,
    glyphs: Glyphs | None = None,
    file: TextIO | None = None,
) -> None:
    file = sys.stdout if file is None else file
    glyphs = glyphs or Glyphs.for_stream(file)
    if not stats_list:
        return

    names = [sanitize_text(s.name) or "(unnamed)" for s in stats_list]
    sources = [sanitize_text(s.source) for s in stats_list]
    details = [_stats_detail_label(s) for s in stats_list]
    durations = [format_duration(s.elapsed) for s in stats_list]

    name_width = max(display_width(n) for n in names)
    source_width = max(display_width(src) for src in sources)
    detail_width = max(display_width(d) for d in details)
    elapsed_width = max(display_width(d) for d in durations)
    status_width = max(
        display_width(glyphs.ok),
        display_width(glyphs.err),
        display_width(glyphs.warn),
    )

    total_series = sum(s.count for s in stats_list)
    failed = sum(1 for s in stats_list if s.status == "error")
    partial = sum(1 for s in stats_list if s.status == "partial")
    total_errors = sum(len(s.errors) for s in stats_list)
    interrupted = sum(1 for s in stats_list if s.interrupted)

    print(style.bold("Summary"), file=file)
    for s, name, src, detail_plain, elapsed_str in zip(
        stats_list, names, sources, details, durations
    ):
        padded_name = pad_right(name, name_width)
        padded_source = pad_right(src, source_width)
        padded_detail = pad_left(detail_plain, detail_width)
        padded_elapsed = pad_left(elapsed_str, elapsed_width)

        if s.interrupted:
            status = style.yellow(pad_right(glyphs.warn, status_width))
            detail = style.yellow(padded_detail)
        elif s.errors:
            status = style.red(pad_right(glyphs.err, status_width))
            detail = style.red(padded_detail)
        elif s.count == 0:
            status = style.yellow(pad_right(glyphs.warn, status_width))
            detail = style.yellow(padded_detail)
        else:
            status = style.green(pad_right(glyphs.ok, status_width))
            detail = padded_detail

        print(
            f"  {status} {padded_name}  {style.magenta(padded_source)}  "
            f"{detail}  {style.dim(padded_elapsed)}",
            file=file,
        )

    total_label = f"{total_series:,} series across {len(stats_list)} channel(s)"
    if failed:
        total_label += f", {style.red(f'{failed} failed')}"
    if partial:
        total_label += f", {style.red(f'{partial} partial')}"
    if total_errors > failed + partial:
        total_label += f", {style.red(f'{total_errors} errors')}"
    if interrupted:
        total_label += f", {style.yellow(f'{interrupted} interrupted')}"
    print(
        f"  {style.bold('Total')}: {total_label} "
        f"{style.dim(f'in {format_duration(total_elapsed)}')}",
        file=file,
    )

    errors = [
        (n, sanitize_text(err)) for n, s in zip(names, stats_list) for err in s.errors
    ]
    if errors:
        print(f"\n{style.bold('Errors')}", file=file)
        for name, err in errors:
            print(
                f"  {style.red(glyphs.err)} {style.bold(name)}: {style.red(err)}",
                file=file,
            )

    file.flush()


def series_record(series: Series, source: str) -> dict[str, object]:
    return {
        "channel": sanitize_text(series.channel),
        "source": sanitize_text(source),
        "title": sanitize_text(series.title),
        "trail": [seg for seg in (sanitize_text(s) for s in series.trail) if seg],
        "url": sanitize_url(series.url),
    }


def build_json_payload(
    stats_list: list[ChannelStats],
    records: list[dict[str, object]],
    total_channels: int,
    total_elapsed: float,
) -> dict[str, object]:
    return {
        "channels": [
            {
                "name": sanitize_text(s.name),
                "source": sanitize_text(s.source),
                "url": sanitize_url(s.url),
                "count": s.count,
                "elapsed": round(max(0.0, s.elapsed), 3),
                "status": s.status,
                "error": sanitize_text(s.error) if s.error is not None else None,
                "errors": [sanitize_text(err) for err in s.errors],
            }
            for s in stats_list
        ],
        "series": records,
        "summary": {
            "channels_total": total_channels,
            "channels_processed": len(stats_list),
            "channels_failed": sum(1 for s in stats_list if s.errors),
            "channels_partial": sum(1 for s in stats_list if s.status == "partial"),
            "channels_interrupted": sum(1 for s in stats_list if s.interrupted),
            "errors_total": sum(len(s.errors) for s in stats_list),
            "series_total": sum(s.count for s in stats_list),
            "elapsed": round(max(0.0, total_elapsed), 3),
        },
    }


def write_json_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            tmp_file.write(content)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def clear_db(conn: sqlite3.Connection) -> None:
    """Drop all user schema objects from the SQLite database."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        rows = conn.execute(
            """
            SELECT type, name
            FROM sqlite_master
            WHERE type IN ('view', 'trigger', 'table')
              AND name NOT LIKE 'sqlite_%'
            """
        ).fetchall()
        order = {"view": 0, "trigger": 1, "table": 2}
        rows.sort(key=lambda row: order[row[0]])
        with conn:
            for obj_type, name in rows:
                escaped = name.replace('"', '""')
                conn.execute(f'DROP {obj_type.upper()} IF EXISTS "{escaped}"')
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def ensure_series_columns(conn: sqlite3.Connection) -> None:
    """Backfill newer columns and indexes on existing ``series`` tables."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(series)").fetchall()}
    with conn:
        if "episode_count" not in cols:
            conn.execute(
                "ALTER TABLE series ADD COLUMN episode_count INTEGER NOT NULL DEFAULT 0"
            )
        if "canonical_series_id" not in cols:
            conn.execute(
                "ALTER TABLE series ADD COLUMN canonical_series_id INTEGER REFERENCES series_canonical(id)"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_series_canonical_series_id ON series(canonical_series_id)"
        )


def open_db(path: Path, *, clear: bool = False) -> sqlite3.Connection:
    """Open (and initialize schema in) the SQLite database at ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        if clear:
            clear_db(conn)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(DB_SCHEMA)
        ensure_series_columns(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def upsert_channel_row(conn: sqlite3.Connection, channel: Channel, source: str) -> int:
    """Insert or update a channel row and return its primary key id."""
    name = sanitize_text(channel.name)
    src = sanitize_text(source)
    url = sanitize_url(channel.url)
    with conn:
        row = conn.execute(
            """
            INSERT INTO channel (name, source, url)
            VALUES (?, ?, ?)
            ON CONFLICT(url) DO UPDATE SET
                name = excluded.name,
                source = excluded.source
            RETURNING id
            """,
            (name, src, url),
        ).fetchone()
    assert row is not None
    return int(row[0])


def upsert_series_row(conn: sqlite3.Connection, channel_id: int, series: Series) -> int:
    """Insert or update a series row and return its primary key id."""
    title = sanitize_text(series.title)
    url = sanitize_url(series.url)
    thumbnail = sanitize_url(series.thumbnail)
    trail = "/".join(seg for seg in (sanitize_text(s) for s in series.trail) if seg)
    with conn:
        row = conn.execute(
            """
            INSERT INTO series (channel_id, title, url, thumbnail, trail)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(channel_id, url) DO UPDATE SET
                title = excluded.title,
                thumbnail = excluded.thumbnail,
                trail = excluded.trail
            RETURNING id
            """,
            (channel_id, title, url, thumbnail, trail),
        ).fetchone()
    assert row is not None
    return int(row[0])


@dataclass(frozen=True)
class SeriesRow:
    id: int
    channel_id: int
    title: str
    url: str
    channel_name: str
    channel_source: str
    channel_url: str


CHANNEL_TYPES: dict[str, type[Channel]] = {
    "AllRSS": AllRSSChannel,
    "RSSGleeze": RSSGleezeChannel,
}


def channel_for_row(name: str, source: str, url: str) -> Channel:
    """Return the Channel instance matching a database channel row."""
    source_norm = sanitize_text(source)
    clean_url = sanitize_url(url)
    clean_name = sanitize_text(name)
    for ch in CHANNELS:
        if sanitize_url(ch.url) == clean_url and (
            not source_norm or channel_source_label(ch) == source_norm
        ):
            return ch
    cls = CHANNEL_TYPES.get(source_norm)
    if cls is not None:
        return cls(name=name, url=url)
    for ch in CHANNELS:
        if not source_norm and sanitize_text(ch.name) == clean_name:
            return ch
    raise ValueError(f"unknown channel source {source!r} for channel {name!r}")


def reset_episodes_data(conn: sqlite3.Connection) -> None:
    """Drop and recreate the ``episodes`` table and reset all series episode counts."""
    with conn:
        conn.execute("DROP TABLE IF EXISTS episodes")
        conn.execute("UPDATE series SET episode_count = 0")
    conn.executescript(DB_SCHEMA)


def iter_series_rows(conn: sqlite3.Connection) -> list[SeriesRow]:
    """Return every series row joined with its channel metadata in id order."""
    rows = conn.execute(
        """
        SELECT
            s.id,
            s.channel_id,
            s.title,
            s.url,
            c.name,
            c.source,
            c.url
        FROM series s
        JOIN channel c ON c.id = s.channel_id
        ORDER BY s.id ASC
        """
    ).fetchall()
    return [
        SeriesRow(
            id=int(row[0]),
            channel_id=int(row[1]),
            title=str(row[2]),
            url=str(row[3]),
            channel_name=str(row[4]),
            channel_source=str(row[5]),
            channel_url=str(row[6]),
        )
        for row in rows
    ]


def save_series_episodes(
    conn: sqlite3.Connection, series_id: int, episodes: list[Episode]
) -> None:
    """Replace episode rows for ``series_id`` and update its episode_count."""
    with conn:
        conn.execute("DELETE FROM episodes WHERE series_id = ?", (series_id,))
        conn.executemany(
            "INSERT INTO episodes (series_id, name, url) VALUES (?, ?, ?)",
            [
                (series_id, sanitize_text(ep.name), sanitize_url(ep.url))
                for ep in episodes
            ],
        )
        conn.execute(
            "UPDATE series SET episode_count = ? WHERE id = ?",
            (len(episodes), series_id),
        )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Scrape channel series listings.")
    parser.add_argument(
        "--mode",
        choices=("series", "episodes", "dedupe", "tmdb"),
        required=True,
        help="Run one of series/episodes/dedupe/tmdb",
    )
    parser.add_argument(
        "--format",
        choices=("text", "jsonl", "json"),
        default="text",
        help="Output format (default: text)",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress per-series output in text mode, or progress output in json/jsonl modes",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Write primary output to PATH instead of stdout",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"Write scraped data to SQLite database at PATH (default: {DEFAULT_DB_PATH})",
    )
    parser.add_argument(
        "--no-db",
        action="store_true",
        help="Disable writing scraped data to the SQLite database",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI color output",
    )
    parser.add_argument(
        "--tmdb-dir",
        type=Path,
        default=DEFAULT_TMDB_DIR,
        help=f"Directory to store per-series TMDB JSON files (default: {DEFAULT_TMDB_DIR})",
    )
    parser.add_argument(
        "--tmdb-api-key",
        default=None,
        help="TMDB v3 API key or v4 access token (defaults to TMDB_ACCESS_TOKEN or TMDB_API_KEY)",
    )
    parser.add_argument(
        "--tmdb-language",
        default="zh-HK",
        help="TMDB API language parameter (default: zh-HK)",
    )
    parser.add_argument(
        "--tmdb-delay",
        type=float,
        default=1.0,
        help="Minimum interval in seconds between TMDB API requests (default: 1.0)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-fetch TMDB data even if the target JSON file already exists",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    configure_stream_errors(sys.stdout)
    configure_stream_errors(sys.stderr)
    if args.mode == "series":
        return scrape_series(args)
    if args.mode == "episodes":
        return scrape_episodes(args)
    if args.mode == "dedupe":
        return dedupe_series(args)
    if args.mode == "tmdb":
        return scrape_tmdb(args)
    return 1


def _open_output_file(path: Path) -> TextIO:
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.open("w", encoding="utf-8", errors="replace")


def _write_json_output(
    output_path: Path | None, payload: dict[str, object], out_stream: TextIO
) -> bool:
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if output_path is not None:
        try:
            write_json_atomic(output_path, serialized)
        except OSError as err:
            print(
                f"error: cannot write output file {output_path}: {err}",
                file=sys.stderr,
            )
            return False
    else:
        out_stream.write(serialized)
        out_stream.flush()
    return True


def scrape_series(args: argparse.Namespace) -> int:
    db_conn: sqlite3.Connection | None = None
    out_handle: TextIO | None = None
    try:
        if not args.no_db:
            try:
                db_conn = open_db(args.db, clear=True)
            except (OSError, sqlite3.Error) as err:
                print(
                    f"error: cannot open database {args.db}: {err}",
                    file=sys.stderr,
                )
                return 1

        if args.output is not None and args.format in ("text", "jsonl"):
            try:
                out_handle = _open_output_file(args.output)
            except OSError as err:
                print(
                    f"error: cannot open output file {args.output}: {err}",
                    file=sys.stderr,
                )
                return 1

        out_stream: TextIO = out_handle if out_handle is not None else sys.stdout
        status_stream: TextIO = out_stream if args.format == "text" else sys.stderr
        style = Style.auto(args.no_color, stream=status_stream)
        glyphs = Glyphs.for_stream(status_stream)

        show_progress = not (args.format != "text" and args.quiet)
        show_items = args.format == "text" and not args.quiet

        started_at = time.monotonic()
        total_channels = len(CHANNELS)
        if show_progress:
            print(
                f"{style.bold('Scraping')} {style.cyan(str(total_channels))} channels\n",
                file=status_stream,
                flush=True,
            )

        stats_list: list[ChannelStats] = []
        json_records: list[dict[str, object]] = []
        interrupted = False

        try:
            for idx, channel in enumerate(CHANNELS, start=1):
                source = channel_source_label(channel)
                stats = ChannelStats(name=channel.name, source=source, url=channel.url)
                stats_list.append(stats)
                ch_start = time.monotonic()

                if show_progress:
                    print_channel_header(
                        idx, total_channels, channel, style, glyphs, file=status_stream
                    )
                channel_id = (
                    upsert_channel_row(db_conn, channel, source)
                    if db_conn is not None
                    else None
                )
                unexpected_err: Exception | None = None
                try:
                    for item_idx, series in enumerate(channel.series(), start=1):
                        stats.count = item_idx
                        if db_conn is not None and channel_id is not None:
                            upsert_series_row(db_conn, channel_id, series)
                        if args.format == "jsonl":
                            rec = series_record(series, source)
                            print(
                                json.dumps(rec, ensure_ascii=False),
                                file=out_stream,
                                flush=True,
                            )
                        elif args.format == "json":
                            json_records.append(series_record(series, source))
                        elif show_items:
                            print_series_item(
                                item_idx, series, style, glyphs, file=out_stream
                            )
                except KeyboardInterrupt:
                    stats.interrupted = True
                    raise
                except Exception as err:  # noqa: BLE001
                    unexpected_err = err
                finally:
                    stats.elapsed = time.monotonic() - ch_start
                    stats.errors.extend(
                        sanitize_text(str(fetch_err)) or "unknown error"
                        for fetch_err in getattr(channel, "errors", ())
                    )
                    if unexpected_err is not None:
                        stats.errors.append(
                            sanitize_text(str(unexpected_err))
                            or type(unexpected_err).__name__
                        )
                    if not show_progress and stats.errors and not stats.interrupted:
                        err_style = Style.auto(args.no_color, stream=sys.stderr)
                        err_glyphs = Glyphs.for_stream(sys.stderr)
                        for msg in stats.errors:
                            print(
                                f"{err_style.red(err_glyphs.err)} "
                                f"{err_style.bold(sanitize_text(channel.name))}: "
                                f"{err_style.red(msg)}",
                                file=sys.stderr,
                                flush=True,
                            )

                if show_progress:
                    print_channel_footer(stats, style, glyphs, file=status_stream)
        except KeyboardInterrupt:
            interrupted = True
            if stats_list and stats_list[-1].interrupted and show_progress:
                print_channel_footer(stats_list[-1], style, glyphs, file=status_stream)
            if args.format == "text" and out_stream is sys.stdout:
                out_stream.flush()
            err_style = Style.auto(args.no_color, stream=sys.stderr)
            print(f"\n{err_style.yellow('Interrupted.')}", file=sys.stderr, flush=True)

        total_elapsed = time.monotonic() - started_at

        if show_progress:
            print_summary(stats_list, total_elapsed, style, glyphs, file=status_stream)

        if args.format == "json":
            payload = build_json_payload(
                stats_list, json_records, total_channels, total_elapsed
            )
            if not _write_json_output(args.output, payload, out_stream):
                return 1

        if interrupted:
            return 130
        return 1 if any(s.error is not None for s in stats_list) else 0
    except BrokenPipeError:
        silence_broken_pipe()
        return 0
    finally:
        if db_conn is not None:
            db_conn.close()
        if out_handle is not None:
            out_handle.close()


def episode_series_record(row: SeriesRow, episodes: list[Episode]) -> dict[str, object]:
    return {
        "series_id": row.id,
        "channel": sanitize_text(row.channel_name),
        "source": sanitize_text(row.channel_source),
        "title": sanitize_text(row.title),
        "url": sanitize_url(row.url),
        "episode_count": len(episodes),
        "episodes": [
            {"name": sanitize_text(ep.name), "url": sanitize_url(ep.url)}
            for ep in episodes
        ],
    }


def print_series_episodes_item(
    index: int,
    total: int,
    row: SeriesRow,
    episodes: list[Episode],
    elapsed: float,
    error: str | None,
    style: Style,
    glyphs: Glyphs,
    *,
    file: TextIO,
) -> None:
    idx_width = len(str(total))
    badge = f"[{index:>{idx_width}}/{total}]"
    title = sanitize_text(row.title) or style.dim("(untitled)")
    channel_name = sanitize_text(row.channel_name) or "(unnamed)"
    source = sanitize_text(row.channel_source)
    elapsed_str = format_duration(elapsed)

    if error is not None:
        status = style.red(glyphs.err)
        detail = style.red(error)
    elif not episodes:
        status = style.yellow(glyphs.warn)
        detail = style.yellow("0 episodes")
    else:
        status = style.green(glyphs.ok)
        detail = f"{style.bold(f'{len(episodes):,}')} episodes"

    print(
        f"  {status} {style.cyan(badge)} {style.bold(title)} "
        f"{style.dim(glyphs.dot)} {style.dim(channel_name)} "
        f"{style.dim(glyphs.dot)} {style.magenta(source)} "
        f"{style.dim(glyphs.dot)} {detail} {style.dim(f'({elapsed_str})')}",
        file=file,
        flush=True,
    )


def scrape_episodes(args: argparse.Namespace) -> int:
    if args.no_db:
        print(
            "error: --no-db cannot be used with --mode episodes",
            file=sys.stderr,
        )
        return 1

    db_conn: sqlite3.Connection | None = None
    out_handle: TextIO | None = None
    try:
        try:
            db_conn = open_db(args.db, clear=False)
        except (OSError, sqlite3.Error) as err:
            print(
                f"error: cannot open database {args.db}: {err}",
                file=sys.stderr,
            )
            return 1

        if args.output is not None and args.format in ("text", "jsonl"):
            try:
                out_handle = _open_output_file(args.output)
            except OSError as err:
                print(
                    f"error: cannot open output file {args.output}: {err}",
                    file=sys.stderr,
                )
                return 1

        out_stream: TextIO = out_handle if out_handle is not None else sys.stdout
        status_stream: TextIO = out_stream if args.format == "text" else sys.stderr
        style = Style.auto(args.no_color, stream=status_stream)
        glyphs = Glyphs.for_stream(status_stream)

        show_progress = not (args.format != "text" and args.quiet)
        show_items = args.format == "text" and not args.quiet

        reset_episodes_data(db_conn)
        series_rows = iter_series_rows(db_conn)
        total_series = len(series_rows)
        started_at = time.monotonic()

        if show_progress:
            print(
                f"{style.bold('Scraping episodes')} for {style.cyan(f'{total_series:,}')} series\n",
                file=status_stream,
                flush=True,
            )

        channel_cache: dict[int, Channel] = {}
        json_records: list[dict[str, object]] = []
        errors: list[tuple[str, str]] = []
        processed_series = 0
        total_episodes = 0
        interrupted = False

        try:
            for idx, row in enumerate(series_rows, start=1):
                series_start = time.monotonic()
                episodes: list[Episode] = []
                series_err: str | None = None
                try:
                    channel = channel_cache.get(row.channel_id)
                    if channel is None:
                        channel = channel_for_row(
                            row.channel_name, row.channel_source, row.channel_url
                        )
                        channel_cache[row.channel_id] = channel
                    episodes = channel.episodes(sanitize_url(row.url))
                    save_series_episodes(db_conn, row.id, episodes)
                    processed_series += 1
                    total_episodes += len(episodes)
                except KeyboardInterrupt:
                    raise
                except Exception as err:  # noqa: BLE001
                    series_err = sanitize_text(str(err)) or type(err).__name__
                    errors.append(
                        (sanitize_text(row.title) or f"series {row.id}", series_err)
                    )
                    if not show_progress:
                        err_style = Style.auto(args.no_color, stream=sys.stderr)
                        err_glyphs = Glyphs.for_stream(sys.stderr)
                        print(
                            f"{err_style.red(err_glyphs.err)} "
                            f"{err_style.bold(sanitize_text(row.title))}: "
                            f"{err_style.red(series_err)}",
                            file=sys.stderr,
                            flush=True,
                        )

                series_elapsed = time.monotonic() - series_start
                if args.format == "jsonl":
                    rec = episode_series_record(row, episodes)
                    print(
                        json.dumps(rec, ensure_ascii=False),
                        file=out_stream,
                        flush=True,
                    )
                elif args.format == "json":
                    json_records.append(episode_series_record(row, episodes))
                elif show_items:
                    print_series_episodes_item(
                        idx,
                        total_series,
                        row,
                        episodes,
                        series_elapsed,
                        series_err,
                        style,
                        glyphs,
                        file=status_stream,
                    )
        except KeyboardInterrupt:
            interrupted = True
            if args.format == "text" and out_stream is sys.stdout:
                out_stream.flush()
            err_style = Style.auto(args.no_color, stream=sys.stderr)
            print(f"\n{err_style.yellow('Interrupted.')}", file=sys.stderr, flush=True)

        total_elapsed = time.monotonic() - started_at

        if show_progress:
            print(
                f"\n{style.bold('Total')}: {total_episodes:,} episodes across "
                f"{processed_series:,}/{total_series:,} series "
                f"{style.dim(f'in {format_duration(total_elapsed)}')}",
                file=status_stream,
            )
            if errors:
                print(f"\n{style.bold('Errors')}", file=status_stream)
                for title, msg in errors:
                    print(
                        f"  {style.red(glyphs.err)} {style.bold(title)}: {style.red(msg)}",
                        file=status_stream,
                    )
            status_stream.flush()

        if args.format == "json":
            payload: dict[str, object] = {
                "series": json_records,
                "summary": {
                    "series_total": total_series,
                    "series_processed": processed_series,
                    "episodes_total": total_episodes,
                    "errors_total": len(errors),
                    "interrupted": interrupted,
                    "elapsed": round(max(0.0, total_elapsed), 3),
                },
            }
            if not _write_json_output(args.output, payload, out_stream):
                return 1

        if interrupted:
            return 130
        return 1 if errors else 0
    except BrokenPipeError:
        silence_broken_pipe()
        return 0
    finally:
        if db_conn is not None:
            db_conn.close()
        if out_handle is not None:
            out_handle.close()


_DEDUP_PAREN_MARKER = (
    r"[\(\[【（]\s*(?:"
    r"(?:VIP\s*)?(?:粵語版?|國語版?|普通話版?|國粵雙語版?|雙語版?)"
    r"|VIP"
    r"|港版|台版|TVB版|翡翠台版"
    r"|TVB\s*Version|HK\s*Version|Full\s*Version|Cantonese|Mandarin"
    r"|HD|BD|中字|無字"
    r"|足本版?|完整版?|加長版?|未經刪剪版?|精選版?"
    r")\s*[\)\]】）]"
)
_DEDUP_BARE_MARKER = (
    r"(?:"
    r"VIP(?:粵語版?|國語版?|普通話版?)?"
    r"|粵語版?|國語版?|普通話版?|國粵雙語版?|雙語版?"
    r"|港版|翡翠台版|足本版?|未經刪剪版?"
    r"|連載|已完結"
    r")"
)
_DEDUP_DASH_LANG = r"-\s*粵"
_DEDUP_SUFFIX_RE = re.compile(
    rf"(?:[\s\-!！]*(?:{_DEDUP_PAREN_MARKER}|{_DEDUP_BARE_MARKER}|{_DEDUP_DASH_LANG}))+$",
    re.IGNORECASE,
)
_DEDUP_ENG_SUFFIX_RE = re.compile(
    r"(?:\s*\((?:TVB\s*Version|HK\s*Version|Full\s*Version|Cantonese|Mandarin)\))+$",
    re.IGNORECASE,
)
_DEDUP_NON_ALNUM_RE = re.compile(r"[\s\W_]+", re.UNICODE)


@dataclass(frozen=True)
class DedupSeriesRow:
    id: int
    channel_id: int
    channel_source: str
    title: str
    url: str
    thumbnail: str
    trail: str
    episode_count: int


def _has_cjk(text: str) -> bool:
    """Return True if ``text`` contains any CJK unified ideograph."""
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _clean_unicode(text: str) -> str:
    """Strip Unicode format chars (Cf), NFKC-normalize, and collapse spaces."""
    stripped = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    normalized = unicodedata.normalize("NFKC", stripped)
    return " ".join(normalized.split())


def split_series_title(raw_title: str, source: str) -> tuple[str, str]:
    """Split an AllRSS ``English - Chinese`` title into ``(english, title)``."""
    title = _clean_unicode(raw_title)
    if not title:
        return "", ""

    if source == "AllRSS":
        if title.endswith(" -") or title == "-":
            title = title[:-1].strip()
        if title.startswith("- "):
            title = title[2:].strip()

        if " - " in title:
            parts = title.split(" - ")
            for idx, part in enumerate(parts):
                if _has_cjk(part):
                    eng = " - ".join(parts[:idx]).strip()
                    zh = " - ".join(parts[idx:]).strip()
                    return eng, zh

    return "", title


def strip_edition_suffixes(title: str) -> str:
    """Remove trailing language, VIP, edition, and status suffixes."""
    current = title.strip()
    while current:
        # Preserve pure show titles like "今日VIP" or "友枱VIP".
        updated = _DEDUP_SUFFIX_RE.sub("", current).strip(" \t\r\n-")
        if not updated or updated == current:
            break
        current = updated
    return current


def strip_english_suffixes(english_title: str) -> str:
    """Remove parenthetical version tags from extracted English titles."""
    current = english_title.strip()
    while current:
        updated = _DEDUP_ENG_SUFFIX_RE.sub("", current).strip()
        if updated == current:
            break
        current = updated
    return current


def make_normalized_key(row: DedupSeriesRow) -> tuple[str, str, str] | None:
    """Return ``(normalized_key, clean_title, clean_english_title)`` or ``None`` if untitled."""
    eng, base = split_series_title(row.title, row.channel_source)
    clean_base = strip_edition_suffixes(base) if base else ""
    if not clean_base:
        clean_base = base

    if not clean_base:
        return None

    key = _DEDUP_NON_ALNUM_RE.sub("", clean_base).lower()
    if not key:
        return f"__symbol__:{row.id}", clean_base, strip_english_suffixes(eng)

    return key, clean_base, strip_english_suffixes(eng)


def pick_canonical_metadata(
    entries: list[tuple[DedupSeriesRow, str, str]],
) -> tuple[str, str, str, int]:
    """Choose ``(title, english_title, thumbnail, episode_count)`` for a group."""
    best_title_row = max(
        entries,
        key=lambda item: (
            1 if item[1] else 0,
            1 if item[0].episode_count > 0 else 0,
            1 if item[0].channel_source == "AllRSS" else 0,
            item[0].episode_count,
            -len(item[1]),
            -item[0].id,
        ),
    )
    title = best_title_row[1]

    eng_candidates = [item for item in entries if item[2]]
    english_title = ""
    if eng_candidates:
        best_eng = max(
            eng_candidates,
            key=lambda item: (
                1 if item[0].episode_count > 0 else 0,
                -len(item[2]),
                item[0].episode_count,
                -item[0].id,
            ),
        )
        english_title = best_eng[2]

    thumb_candidates = [item[0] for item in entries if item[0].thumbnail.strip()]
    thumbnail = ""
    if thumb_candidates:
        best_thumb = max(
            thumb_candidates,
            key=lambda r: (
                1 if r.channel_source == "AllRSS" else 0,
                1 if r.episode_count > 0 else 0,
                r.episode_count,
                -r.id,
            ),
        )
        thumbnail = best_thumb.thumbnail.strip()

    episode_count = max(item[0].episode_count for item in entries)
    return title, english_title, thumbnail, episode_count


def rebuild_canonical_series(
    conn: sqlite3.Connection,
) -> tuple[int, int, list[dict[str, object]]]:
    """Rebuild ``series_canonical`` and link titled ``series.canonical_series_id``."""
    rows = [
        DedupSeriesRow(
            id=int(r[0]),
            channel_id=int(r[1]),
            channel_source=str(r[2]),
            title=str(r[3]),
            url=str(r[4]),
            thumbnail=str(r[5]),
            trail=str(r[6]),
            episode_count=int(r[7]),
        )
        for r in conn.execute(
            """
            SELECT
                s.id,
                s.channel_id,
                c.source,
                s.title,
                s.url,
                s.thumbnail,
                s.trail,
                s.episode_count
            FROM series s
            JOIN channel c ON c.id = s.channel_id
            ORDER BY s.id ASC
            """
        ).fetchall()
    ]

    groups: dict[str, list[tuple[DedupSeriesRow, str, str]]] = defaultdict(list)
    skipped_ids: set[int] = set()
    for row in rows:
        normalized = make_normalized_key(row)
        if normalized is None:
            skipped_ids.add(row.id)
            continue
        key, clean_title, clean_eng = normalized
        groups[key].append((row, clean_title, clean_eng))

    conn.execute("PRAGMA foreign_keys = OFF")
    canonical_records: list[dict[str, object]] = []
    try:
        with conn:
            conn.execute("UPDATE series SET canonical_series_id = NULL")
            conn.execute("DELETE FROM series_canonical")
            conn.execute("DELETE FROM sqlite_sequence WHERE name = 'series_canonical'")

            updates: list[tuple[int, int]] = []
            for key, entries in groups.items():
                title, english_title, thumbnail, episode_count = (
                    pick_canonical_metadata(entries)
                )
                cur = conn.execute(
                    """
                    INSERT INTO series_canonical (
                        title, english_title, normalized_key, thumbnail, episode_count
                    )
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (title, english_title, key, thumbnail, episode_count),
                )
                canonical_id = cur.lastrowid
                assert canonical_id is not None
                series_ids = [row.id for row, _, _ in entries]
                for sid in series_ids:
                    updates.append((int(canonical_id), sid))
                canonical_records.append(
                    {
                        "id": int(canonical_id),
                        "title": title,
                        "english_title": english_title,
                        "normalized_key": key,
                        "thumbnail": thumbnail,
                        "episode_count": episode_count,
                        "series_ids": series_ids,
                    }
                )

            conn.executemany(
                "UPDATE series SET canonical_series_id = ? WHERE id = ?",
                updates,
            )
    finally:
        conn.execute("PRAGMA foreign_keys = ON")

    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        raise RuntimeError(f"Foreign key check failed: {fk_errors[:5]}")

    null_ids = {
        int(r[0])
        for r in conn.execute(
            "SELECT id FROM series WHERE canonical_series_id IS NULL"
        ).fetchall()
    }
    unexpected_nulls = null_ids - skipped_ids
    if unexpected_nulls:
        raise RuntimeError(
            f"{len(unexpected_nulls)} titled series rows have NULL canonical_series_id"
        )

    deduped_count = len(rows) - len(skipped_ids)
    return deduped_count, len(skipped_ids), canonical_records


def dedupe_series(args: argparse.Namespace) -> int:
    if args.no_db:
        print(
            "error: --no-db cannot be used with --mode dedupe",
            file=sys.stderr,
        )
        return 1

    db_conn: sqlite3.Connection | None = None
    out_handle: TextIO | None = None
    try:
        try:
            db_conn = open_db(args.db, clear=False)
        except (OSError, sqlite3.Error) as err:
            print(
                f"error: cannot open database {args.db}: {err}",
                file=sys.stderr,
            )
            return 1

        if args.output is not None and args.format in ("text", "jsonl"):
            try:
                out_handle = _open_output_file(args.output)
            except OSError as err:
                print(
                    f"error: cannot open output file {args.output}: {err}",
                    file=sys.stderr,
                )
                return 1

        out_stream: TextIO = out_handle if out_handle is not None else sys.stdout
        status_stream: TextIO = out_stream if args.format == "text" else sys.stderr
        style = Style.auto(args.no_color, stream=status_stream)
        glyphs = Glyphs.for_stream(status_stream)

        started_at = time.monotonic()
        deduped_rows, skipped_rows, canonical_records = rebuild_canonical_series(
            db_conn
        )
        elapsed = time.monotonic() - started_at

        merged_groups = sum(
            1 for rec in canonical_records if len(rec["series_ids"]) > 1
        )
        show_progress = not (args.format != "text" and args.quiet)

        if args.format == "jsonl":
            for rec in canonical_records:
                print(
                    json.dumps(rec, ensure_ascii=False),
                    file=out_stream,
                    flush=True,
                )
        elif args.format == "json":
            payload: dict[str, object] = {
                "canonical_series": canonical_records,
                "summary": {
                    "series_total": deduped_rows + skipped_rows,
                    "series_deduped": deduped_rows,
                    "series_skipped": skipped_rows,
                    "canonical_total": len(canonical_records),
                    "merged_groups": merged_groups,
                    "elapsed": round(max(0.0, elapsed), 3),
                },
            }
            if not _write_json_output(args.output, payload, out_stream):
                return 1

        if show_progress and (args.format != "text" or not args.quiet):
            skipped_note = f", {skipped_rows:,} skipped" if skipped_rows else ""
            print(
                f"{style.green(glyphs.ok)} Deduplicated "
                f"{style.cyan(f'{deduped_rows:,}')} series rows into "
                f"{style.cyan(f'{len(canonical_records):,}')} canonical series "
                f"({merged_groups:,} merged groups{skipped_note}) "
                f"{style.dim(f'in {format_duration(elapsed)}')}",
                file=status_stream,
                flush=True,
            )

        return 0
    except BrokenPipeError:
        silence_broken_pipe()
        return 0
    finally:
        if db_conn is not None:
            db_conn.close()
        if out_handle is not None:
            out_handle.close()


@dataclass(frozen=True)
class CanonicalSeriesRow:
    """Canonical series record loaded from ``series_canonical``."""

    id: int
    title: str
    english_title: str
    normalized_key: str
    thumbnail: str
    episode_count: int


def iter_canonical_series_rows(conn: sqlite3.Connection) -> list[CanonicalSeriesRow]:
    """Return every canonical series row ordered by id."""
    rows = conn.execute(
        """
        SELECT id, title, english_title, normalized_key, thumbnail, episode_count
        FROM series_canonical
        ORDER BY id ASC
        """
    ).fetchall()
    return [
        CanonicalSeriesRow(
            id=int(r[0]),
            title=str(r[1]),
            english_title=str(r[2]),
            normalized_key=str(r[3]),
            thumbnail=str(r[4]),
            episode_count=int(r[5]),
        )
        for r in rows
    ]


def canonical_series_md5(title: str) -> str:
    """Return the lowercase hex MD5 digest of a canonical series title."""
    return hashlib.md5(title.encode("utf-8")).hexdigest()


def _read_dotenv_values(path: Path) -> dict[str, str]:
    """Parse simple ``KEY=VALUE`` entries from a ``.env`` file if present."""
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def _classify_tmdb_credential(credential: str) -> tuple[str | None, str | None]:
    """Return ``(api_key, access_token)`` based on whether the credential is a JWT."""
    token = credential.strip()
    if not token:
        return None, None
    if token.startswith("eyJ"):
        return None, token
    return token, None


def resolve_tmdb_auth(
    cli_credential: str | None = None,
    env_path: Path = Path(".env"),
) -> tuple[str | None, str | None]:
    """Resolve TMDB v3 API key or v4 Bearer token from CLI, env, or ``.env``."""
    if cli_credential:
        creds = _classify_tmdb_credential(cli_credential)
        if creds != (None, None):
            return creds

    dotenv = _read_dotenv_values(env_path)
    for key in ("TMDB_ACCESS_TOKEN", "TMDB_READ_ACCESS_TOKEN"):
        val = (os.environ.get(key) or dotenv.get(key) or "").strip()
        if val:
            return None, val

    api_key_val = (
        os.environ.get("TMDB_API_KEY") or dotenv.get("TMDB_API_KEY") or ""
    ).strip()
    if api_key_val:
        return _classify_tmdb_credential(api_key_val)

    return None, None


class TMDBAuthError(RuntimeError):
    """Raised when TMDB rejects the supplied API key or access token."""


class TMDBClient:
    """Minimal standard-library client for TMDB v3 TV search and details."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        access_token: str | None = None,
        language: str = "zh-HK",
        min_interval: float = 1.0,
        timeout: float = 30.0,
        max_retries: int = 3,
    ) -> None:
        if not api_key and not access_token:
            raise ValueError("either api_key or access_token must be provided")
        self.api_key = api_key
        self.access_token = access_token
        self.language = language
        self.min_interval = max(0.0, float(min_interval))
        self.timeout = timeout
        self.max_retries = max_retries
        self._last_request_at: float | None = None

    def _throttle(self) -> None:
        """Sleep if needed so TMDB HTTP requests stay within ``min_interval``."""
        if self.min_interval > 0 and self._last_request_at is not None:
            remaining = self.min_interval - (time.monotonic() - self._last_request_at)
            if remaining > 0:
                time.sleep(remaining)
        self._last_request_at = time.monotonic()

    def _build_url(self, endpoint: str, params: dict[str, str] | None = None) -> str:
        query = dict(params or {})
        if self.api_key and not self.access_token:
            query["api_key"] = self.api_key
        base = f"{TMDB_API_BASE_URL}{endpoint}"
        return f"{base}?{urlencode(query)}" if query else base

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
        return headers

    def _request_json(
        self, endpoint: str, params: dict[str, str] | None = None
    ) -> dict[str, object]:
        url = self._build_url(endpoint, params)
        for attempt in range(self.max_retries + 1):
            self._throttle()
            req = urllib.request.Request(url, headers=self._headers())
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    raise RuntimeError(f"unexpected TMDB JSON type for {endpoint}")
                return parsed
            except urllib.error.HTTPError as err:
                body = err.read().decode("utf-8", errors="replace")
                detail = sanitize_text(body) or err.reason or f"HTTP {err.code}"
                if err.code in (401, 403):
                    raise TMDBAuthError(
                        f"TMDB authentication failed ({err.code}): {detail}"
                    ) from err
                if err.code == 429 and attempt < self.max_retries:
                    retry_after = (
                        err.headers.get("Retry-After") if err.headers else None
                    )
                    try:
                        wait = (
                            max(0.5, min(60.0, float(retry_after)))
                            if retry_after
                            else float(2**attempt)
                        )
                    except ValueError:
                        wait = float(2**attempt)
                    time.sleep(wait)
                    continue
                if err.code in (500, 502, 503, 504) and attempt < self.max_retries:
                    time.sleep(float(2**attempt))
                    continue
                raise RuntimeError(
                    f"TMDB HTTP {err.code} for {endpoint}: {detail}"
                ) from err
            except (
                urllib.error.URLError,
                http.client.HTTPException,
                TimeoutError,
                OSError,
                json.JSONDecodeError,
            ) as err:
                if attempt < self.max_retries:
                    time.sleep(float(2**attempt))
                    continue
                raise RuntimeError(
                    f"TMDB request failed for {endpoint}: {err}"
                ) from err
        raise RuntimeError(f"TMDB request exhausted retries for {endpoint}")

    def search_tv(self, query: str) -> dict[str, object]:
        """Search TMDB TV shows by ``query``."""
        return self._request_json(
            "/search/tv",
            {
                "query": query,
                "language": self.language,
                "include_adult": "false",
            },
        )

    def tv_details(self, tv_id: int) -> dict[str, object]:
        """Fetch full TMDB TV show details for ``tv_id``."""
        return self._request_json(
            f"/tv/{tv_id}",
            {
                "language": self.language,
                "append_to_response": TMDB_APPEND_TO_RESPONSE,
            },
        )

    def lookup_series(self, row: CanonicalSeriesRow) -> dict[str, object]:
        """Search TMDB TV for ``row`` (with ``english_title`` fallback) and fetch top details."""
        primary_query = row.title.strip()
        english_query = row.english_title.strip()

        query_used = primary_query
        query_source = "title"
        fallback_query: str | None = None

        search_payload = self.search_tv(primary_query)
        results = search_payload.get("results")
        if not isinstance(results, list):
            results = []

        if not results and english_query and english_query != primary_query:
            fallback_query = english_query
            fallback_payload = self.search_tv(english_query)
            fallback_results = fallback_payload.get("results")
            if isinstance(fallback_results, list) and fallback_results:
                search_payload = fallback_payload
                results = fallback_results
                query_used = english_query
                query_source = "english_title"

        tmdb_id: int | None = None
        details: dict[str, object] | None = None
        if (
            results
            and isinstance(results[0], dict)
            and results[0].get("id") is not None
        ):
            tmdb_id = int(results[0]["id"])
            details = self.tv_details(tmdb_id)

        record: dict[str, object] = {
            "canonical_series_id": row.id,
            "title": row.title,
            "english_title": row.english_title,
            "normalized_key": row.normalized_key,
            "md5": canonical_series_md5(row.title),
            "matched": tmdb_id is not None,
            "query": query_used,
            "query_source": query_source,
            "tmdb_id": tmdb_id,
            "search": search_payload,
            "details": details,
        }
        if fallback_query is not None:
            record["fallback_query"] = fallback_query
        return record


def _load_cached_tmdb_file(path: Path) -> tuple[bool, int | None] | None:
    """Return ``(matched, tmdb_id)`` if ``path`` is a valid cached TMDB JSON file."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    raw_id = data.get("tmdb_id")
    tmdb_id = (
        int(raw_id)
        if isinstance(raw_id, int) and not isinstance(raw_id, bool)
        else None
    )
    return bool(data.get("matched")), tmdb_id


def tmdb_series_record(
    row: CanonicalSeriesRow,
    md5_hash: str,
    out_file: Path,
    status: str,
    tmdb_id: int | None,
    matched: bool,
    error: str | None,
) -> dict[str, object]:
    """Build a compact summary record for ``--mode tmdb`` json/jsonl output."""
    return {
        "canonical_series_id": row.id,
        "title": sanitize_text(row.title),
        "english_title": sanitize_text(row.english_title),
        "md5": md5_hash,
        "file": str(out_file),
        "status": status,
        "matched": matched,
        "tmdb_id": tmdb_id,
        "error": error,
    }


def print_tmdb_series_item(
    index: int,
    total: int,
    row: CanonicalSeriesRow,
    md5_hash: str,
    status: str,
    tmdb_id: int | None,
    elapsed: float,
    error: str | None,
    style: Style,
    glyphs: Glyphs,
    *,
    file: TextIO,
) -> None:
    """Print one canonical series TMDB lookup status line."""
    idx_width = len(str(total))
    badge = f"[{index:>{idx_width}}/{total}]"
    title = sanitize_text(row.title) or style.dim("(untitled)")
    eng = sanitize_text(row.english_title)
    title_label = (
        f"{style.bold(title)} {style.dim(f'({eng})')}" if eng else style.bold(title)
    )
    elapsed_str = format_duration(elapsed)

    if status == "error":
        icon = style.red(glyphs.err)
        detail = style.red(error or "unknown error")
    elif status == "cached":
        icon = style.dim(glyphs.dot)
        match_note = f"tmdb:{tmdb_id}" if tmdb_id is not None else "no match"
        detail = style.dim(f"cached ({match_note})")
    elif status == "matched":
        icon = style.green(glyphs.ok)
        detail = f"{style.green(f'tmdb:{tmdb_id}')} {style.dim(f'-> {md5_hash}.json')}"
    else:
        icon = style.yellow(glyphs.warn)
        detail = f"{style.yellow('no match')} {style.dim(f'-> {md5_hash}.json')}"

    print(
        f"  {icon} {style.cyan(badge)} {title_label} "
        f"{style.dim(glyphs.dot)} {detail} {style.dim(f'({elapsed_str})')}",
        file=file,
        flush=True,
    )


def scrape_tmdb(args: argparse.Namespace) -> int:
    """Iterate all canonical series and save TMDB search/details as ``<md5>.json``."""
    if args.no_db:
        print(
            "error: --no-db cannot be used with --mode tmdb",
            file=sys.stderr,
        )
        return 1

    api_key, access_token = resolve_tmdb_auth(args.tmdb_api_key)
    if not api_key and not access_token:
        print(
            "error: TMDB credentials required; set TMDB_ACCESS_TOKEN or TMDB_API_KEY "
            "(or pass --tmdb-api-key)",
            file=sys.stderr,
        )
        return 1

    db_conn: sqlite3.Connection | None = None
    out_handle: TextIO | None = None
    try:
        try:
            db_conn = open_db(args.db, clear=False)
        except (OSError, sqlite3.Error) as err:
            print(
                f"error: cannot open database {args.db}: {err}",
                file=sys.stderr,
            )
            return 1

        canonical_rows = iter_canonical_series_rows(db_conn)
        if not canonical_rows:
            print(
                f"error: no canonical series found in {args.db}; run --mode dedupe first",
                file=sys.stderr,
            )
            return 1

        if args.output is not None and args.format in ("text", "jsonl"):
            try:
                out_handle = _open_output_file(args.output)
            except OSError as err:
                print(
                    f"error: cannot open output file {args.output}: {err}",
                    file=sys.stderr,
                )
                return 1

        out_stream: TextIO = out_handle if out_handle is not None else sys.stdout
        status_stream: TextIO = out_stream if args.format == "text" else sys.stderr
        style = Style.auto(args.no_color, stream=status_stream)
        glyphs = Glyphs.for_stream(status_stream)

        show_progress = not (args.format != "text" and args.quiet)
        show_items = args.format == "text" and not args.quiet

        tmdb_dir: Path = args.tmdb_dir
        tmdb_dir.mkdir(parents=True, exist_ok=True)
        client = TMDBClient(
            api_key=api_key,
            access_token=access_token,
            language=args.tmdb_language,
            min_interval=max(0.0, float(args.tmdb_delay)),
        )

        total_series = len(canonical_rows)
        started_at = time.monotonic()

        if show_progress:
            print(
                f"{style.bold('Fetching TMDB')} for {style.cyan(f'{total_series:,}')} "
                f"canonical series {style.dim('->')} {tmdb_dir}\n",
                file=status_stream,
                flush=True,
            )

        json_records: list[dict[str, object]] = []
        errors: list[tuple[str, str]] = []
        matched_count = 0
        unmatched_count = 0
        cached_count = 0
        processed_count = 0
        interrupted = False

        try:
            for idx, row in enumerate(canonical_rows, start=1):
                item_start = time.monotonic()
                clean_title = row.title.strip()
                md5_hash = canonical_series_md5(row.title) if clean_title else ""
                out_file = tmdb_dir / f"{md5_hash}.json" if md5_hash else tmdb_dir

                status = "error"
                tmdb_id: int | None = None
                matched = False
                item_err: str | None = None

                if not clean_title:
                    item_err = "empty canonical series title"
                    errors.append((f"canonical {row.id}", item_err))
                else:
                    cached = None if args.force else _load_cached_tmdb_file(out_file)
                    if cached is not None:
                        matched, tmdb_id = cached
                        status = "cached"
                        cached_count += 1
                        processed_count += 1
                    else:
                        try:
                            payload = client.lookup_series(row)
                            serialized = (
                                json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
                            )
                            write_json_atomic(out_file, serialized)
                            matched = bool(payload.get("matched"))
                            raw_id = payload.get("tmdb_id")
                            tmdb_id = (
                                int(raw_id)
                                if isinstance(raw_id, int)
                                and not isinstance(raw_id, bool)
                                else None
                            )
                            status = "matched" if matched else "unmatched"
                            if matched:
                                matched_count += 1
                            else:
                                unmatched_count += 1
                            processed_count += 1
                        except KeyboardInterrupt:
                            raise
                        except TMDBAuthError as err:
                            err_msg = sanitize_text(str(err)) or type(err).__name__
                            print(f"error: {err_msg}", file=sys.stderr, flush=True)
                            return 1
                        except Exception as err:  # noqa: BLE001
                            item_err = sanitize_text(str(err)) or type(err).__name__
                            errors.append(
                                (
                                    sanitize_text(row.title) or f"canonical {row.id}",
                                    item_err,
                                )
                            )
                            if not show_progress:
                                err_style = Style.auto(args.no_color, stream=sys.stderr)
                                err_glyphs = Glyphs.for_stream(sys.stderr)
                                print(
                                    f"{err_style.red(err_glyphs.err)} "
                                    f"{err_style.bold(sanitize_text(row.title))}: "
                                    f"{err_style.red(item_err)}",
                                    file=sys.stderr,
                                    flush=True,
                                )

                item_elapsed = time.monotonic() - item_start
                if args.format == "jsonl":
                    rec = tmdb_series_record(
                        row, md5_hash, out_file, status, tmdb_id, matched, item_err
                    )
                    print(
                        json.dumps(rec, ensure_ascii=False), file=out_stream, flush=True
                    )
                elif args.format == "json":
                    json_records.append(
                        tmdb_series_record(
                            row, md5_hash, out_file, status, tmdb_id, matched, item_err
                        )
                    )
                elif show_items:
                    print_tmdb_series_item(
                        idx,
                        total_series,
                        row,
                        md5_hash,
                        status,
                        tmdb_id,
                        item_elapsed,
                        item_err,
                        style,
                        glyphs,
                        file=status_stream,
                    )
        except KeyboardInterrupt:
            interrupted = True
            if args.format == "text" and out_stream is sys.stdout:
                out_stream.flush()
            err_style = Style.auto(args.no_color, stream=sys.stderr)
            print(f"\n{err_style.yellow('Interrupted.')}", file=sys.stderr, flush=True)

        total_elapsed = time.monotonic() - started_at

        if show_progress:
            print(
                f"\n{style.bold('Total')}: {processed_count:,}/{total_series:,} series "
                f"({matched_count:,} matched, {unmatched_count:,} unmatched, "
                f"{cached_count:,} cached, {len(errors):,} errors) "
                f"{style.dim(f'-> {tmdb_dir} in {format_duration(total_elapsed)}')}",
                file=status_stream,
            )
            if errors:
                print(f"\n{style.bold('Errors')}", file=status_stream)
                for title, msg in errors:
                    print(
                        f"  {style.red(glyphs.err)} {style.bold(title)}: {style.red(msg)}",
                        file=status_stream,
                    )
            status_stream.flush()

        if args.format == "json":
            payload: dict[str, object] = {
                "series": json_records,
                "summary": {
                    "series_total": total_series,
                    "series_processed": processed_count,
                    "matched_total": matched_count,
                    "unmatched_total": unmatched_count,
                    "cached_total": cached_count,
                    "errors_total": len(errors),
                    "tmdb_dir": str(tmdb_dir),
                    "interrupted": interrupted,
                    "elapsed": round(max(0.0, total_elapsed), 3),
                },
            }
            if not _write_json_output(args.output, payload, out_stream):
                return 1

        if interrupted:
            return 130
        return 1 if errors else 0
    except BrokenPipeError:
        silence_broken_pipe()
        return 0
    finally:
        if db_conn is not None:
            db_conn.close()
        if out_handle is not None:
            out_handle.close()


if __name__ == "__main__":
    sys.exit(main())
