import { XMLParser } from "fast-xml-parser";

export const USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36";
export const MAX_DEPTH = 3;

const parser = new XMLParser({
  ignoreAttributes: false,
  attributeNamePrefix: "@_",
});

export function text(value: unknown): string {
  if (value == null) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number") return String(value);
  if (typeof value === "object") {
    const obj = value as { "#text"?: unknown };
    return text(obj["#text"]);
  }
  return "";
}

export function isPromo(title: string, guid: string): boolean {
  return title.toLowerCase().includes("try beta") || guid.includes("newmode");
}

const PAGE_RE = /^page\s*\d+$/i;

export function isPageMarker(title: string): boolean {
  return PAGE_RE.test(title);
}

export function thumbnailFromDescription(description: string): string {
  const match = description.match(/src=["']([^"']+)["']/);
  return match ? match[1] : "";
}

export async function fetchXml(url: string): Promise<string> {
  const response = await fetch(url, { headers: { "User-Agent": USER_AGENT } });
  if (!response.ok) {
    throw new Error(`url returned ${response.status}`);
  }
  return response.text();
}

export type Episode = {
  title: string;
  guid: string;
  url: string;
  type: string;
  thumbnail: string;
  pub_date: string;
  season: string;
};

export async function parseEpisodes(xml: string) {
  const parsed = parser.parse(xml);
  const channel = parsed.rss?.channel;
  if (!channel) throw new Error("feed is not an RSS document");
  const rawItems = Array.isArray(channel.item) ? channel.item : [channel.item];
  const episodes: Episode[] = [];

  const pageMarkers = [];

  for (const item of rawItems) {
    if (item === null) {
      continue;
    }

    const title = text(item.title);

    if (isPageMarker(title)) {
      const feedUrl = text(item.enclosure?.["@_url"]);
      pageMarkers.push(feedUrl);
      continue;
    }

    const guid = text(item.guid);
    const episode = {
      title,
      guid,
      url: text(item.enclosure?.["@_url"]),
      type: text(item.enclosure?.["@_type"]),
      thumbnail:
        thumbnailFromDescription(text(item.description)) ||
        text(item["itunes:image"]?.["@_href"]),
      pub_date: text(item.pubDate),
      season: text(item["itunes:season"]),
    };

    if (isPromo(episode.title, episode.guid) || !episode.url) {
      continue;
    }

    episodes.push(episode);
  }

  for (const pageMarker of pageMarkers) {
    const xml = await fetchXml(pageMarker);
    const parsed = await parseEpisodes(xml);
    for (const episode of parsed.episodes.reverse()) {
      episodes.push(episode);
    }
  }

  episodes.reverse(); // Reverse the order of episodes to have the latest first

  return { title: text(channel.title), episodes };
}

export type Mirror = {
  title: string | null;
  url: string;
  type: string;
  bookmark: string;
  headers: string;
  guid: string;
  mirrors: Mirror[];
};

function mirrorFromItem(item: Record<string, unknown>): Mirror | null {
  const enclosure = (item.enclosure ?? {}) as Record<string, unknown>;
  const mirror: Mirror = {
    title: text(item.title) || text(enclosure["@_title"]) || null,
    url: text(enclosure["@_url"]),
    type: text(enclosure["@_type"]),
    bookmark: text(enclosure["@_bookmark"]),
    headers: text(enclosure["@_h"]),
    guid: text(item.guid),
    mirrors: [],
  };
  if (isPromo(mirror.title ?? "", mirror.guid) || !mirror.url) return null;
  return mirror;
}

export async function parseFeed(
  xml: string,
  depth: number,
): Promise<{ title: string; mirrors: Mirror[] }> {
  const parsed = parser.parse(xml);
  const channel = parsed.rss?.channel;
  if (!channel) throw new Error("feed is not an RSS document");
  const rawItems = Array.isArray(channel.item) ? channel.item : [channel.item];
  const mirrors: Mirror[] = [];

  for (const item of rawItems) {
    if (item == null) continue;
    const mirror = mirrorFromItem(item as Record<string, unknown>);
    if (!mirror) continue;

    if (mirror.type === "application/rss+xml" && depth < MAX_DEPTH) {
      try {
        const nested = await parseFeed(await fetchXml(mirror.url), depth + 1);
        mirror.mirrors = nested.mirrors;
      } catch {
        // Unresolvable feed mirrors are dropped: the response should only
        // contain direct playback links.
        continue;
      }
      if (mirror.mirrors.length === 0) {
        continue;
      }
    }
    mirror.url = processUrls(mirror.url);
    mirrors.push(mirror);
  }
  return { title: text(channel.title), mirrors };
}

function processUrls(url: string): string {
  if (url.startsWith("http://www.dailymotion.com/")) {
    url = `https://${url.slice(7)}`;
  }
  return url;
}
