import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "@tanstack/react-router";
import { useVirtualizer } from "@tanstack/react-virtual";
import Breadcrumbs from "./Breadcrumbs";
import { useLocalStorageState } from "../hooks/useLocalStorageState";
import { initDb, run } from "../workers/db";
import type { Channel, PaginatedResult, Series } from "../workers/types";

const PAGE_SIZE = 60;
const MIN_CARD_WIDTH = 220;
const GAP = 20;
const CARD_ROW_HEIGHT = 240;
const LIST_ROW_HEIGHT = 92;
const LOADER_HEIGHT = 56;
const OVERSCAN = 4;

export default function ChannelSeries() {
  const { channelGuid } = useParams({ strict: false }) as {
    channelGuid: string;
  };
  const [channel, setChannel] = useState<Channel | null>(null);
  const [items, setItems] = useState<Series[]>([]);
  const [total, setTotal] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  const [view, setView] = useLocalStorageState<"card" | "list">(
    "channel-series-view",
    "list",
  );
  const [error, setError] = useState<string | null>(null);

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const pageRef = useRef(0);
  const loadingRef = useRef(false);
  const genRef = useRef(0);
  const loadedChannelRef = useRef("");
  const channelRef = useRef(channelGuid);
  channelRef.current = channelGuid;
  const searchRef = useRef(search);
  searchRef.current = search;

  const [columns, setColumns] = useState(1);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const update = () => {
      const count = Math.floor((el.clientWidth + GAP) / (MIN_CARD_WIDTH + GAP));
      setColumns(Math.max(1, count));
    };
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (loadedChannelRef.current === channelGuid) return;
    loadedChannelRef.current = channelGuid;
    initDb()
      .then(() => run<Channel | null>("channel", { channelGuid }))
      .then(
        (result) => {
          if (loadedChannelRef.current === channelGuid) setChannel(result);
        },
        (err) => setError(err instanceof Error ? err.message : String(err)),
      );
  }, [channelGuid]);

  const loadMore = useCallback(async () => {
    if (loadingRef.current) return;
    loadingRef.current = true;
    const gen = genRef.current;
    setLoading(true);
    setError(null);
    try {
      const next = pageRef.current + 1;
      const result = await run<PaginatedResult<Series>>("series", {
        channelGuid: channelRef.current,
        page: next,
        pageSize: PAGE_SIZE,
        search: searchRef.current,
      });
      if (genRef.current !== gen) return;
      pageRef.current = next;
      setItems((prev) => {
        const map = new Map(prev.map((s) => [s.guid, s]));
        for (const series of result.items) map.set(series.guid, series);
        return [...map.values()];
      });
      setTotal(result.total);
    } catch (err) {
      if (genRef.current !== gen) return;
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (genRef.current === gen) setLoading(false);
      loadingRef.current = false;
    }
  }, []);

  useEffect(() => {
    genRef.current += 1;
    pageRef.current = 0;
    loadingRef.current = false;
    setItems([]);
    setTotal(null);
    setLoading(true);
    setError(null);
    scrollRef.current?.scrollTo({ top: 0 });
    let cancelled = false;
    initDb()
      .then(() => {
        if (!cancelled) loadMore();
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : String(err));
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [channelGuid, search, loadMore]);

  const hasMore = total == null || items.length < total;
  const rowColumns = view === "card" ? columns : 1;

  const rows = useMemo(() => {
    const out: Series[][] = [];
    for (let i = 0; i < items.length; i += rowColumns) {
      out.push(items.slice(i, i + rowColumns));
    }
    return out;
  }, [items, rowColumns]);

  const virtualizer = useVirtualizer({
    count: rows.length + (hasMore ? 1 : 0),
    getScrollElement: () => scrollRef.current,
    estimateSize: (index) =>
      index < rows.length
        ? view === "card"
          ? CARD_ROW_HEIGHT
          : LIST_ROW_HEIGHT
        : LOADER_HEIGHT,
    overscan: OVERSCAN,
    getItemKey: (index) =>
      index < rows.length ? (rows[index][0]?.guid ?? `row-${index}`) : "loader",
    onChange: (instance) => {
      const last = instance.range?.endIndex;
      if (last != null && last >= instance.options.count - 2) loadMore();
    },
  });

  useEffect(() => {
    const el = scrollRef.current;
    if (!el || loading || !hasMore || error) return;
    if (el.scrollHeight <= el.clientHeight) loadMore();
  }, [items, loading, hasMore, error, loadMore]);

  const isEmpty = total === 0 && !loading;

  return (
    <div className="landing landing--channel">
      <Breadcrumbs
        items={[
          { label: "All channels", to: "/" },
          { label: channel ? channel.title : "…" },
        ]}
      />
      <header className="landing-header">
        <h1>{channel ? channel.title : "Loading…"}</h1>
        <div className="landing-controls">
          <input
            className="search-bar"
            type="search"
            placeholder="Search series by title…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <div className="view-toggle" role="group" aria-label="View">
            <button
              title="Card view"
              aria-label="Card view"
              className={view === "card" ? "active" : undefined}
              aria-pressed={view === "card"}
              onClick={() => setView("card")}
            >
              <svg
                width="16"
                height="16"
                viewBox="0 0 16 16"
                fill="currentColor"
                aria-hidden="true"
              >
                <rect x="1" y="1" width="6" height="6" rx="1" />
                <rect x="9" y="1" width="6" height="6" rx="1" />
                <rect x="1" y="9" width="6" height="6" rx="1" />
                <rect x="9" y="9" width="6" height="6" rx="1" />
              </svg>
            </button>
            <button
              title="List view"
              aria-label="List view"
              className={view === "list" ? "active" : undefined}
              aria-pressed={view === "list"}
              onClick={() => setView("list")}
            >
              <svg
                width="16"
                height="16"
                viewBox="0 0 16 16"
                fill="currentColor"
                aria-hidden="true"
              >
                <rect x="1" y="2" width="4" height="3" rx="1" />
                <rect x="1" y="7" width="4" height="3" rx="1" />
                <rect x="1" y="12" width="4" height="3" rx="1" />
                <rect x="7" y="2.5" width="8" height="2" rx="1" />
                <rect x="7" y="7.5" width="8" height="2" rx="1" />
                <rect x="7" y="12.5" width="8" height="2" rx="1" />
              </svg>
            </button>
          </div>
        </div>
        {total != null && <p className="landing-tagline">{total} series</p>}
      </header>
      {error && <p className="error">Failed to load series: {error}</p>}
      {isEmpty ? (
        <p className="loading">No series found.</p>
      ) : (
        <div ref={scrollRef} className="virtual-scroll">
          <div
            className="virtual-inner"
            style={{ height: virtualizer.getTotalSize() }}
          >
            {virtualizer.getVirtualItems().map((virtualRow) => {
              const row = rows[virtualRow.index];
              if (!row) {
                return (
                  <div
                    key={virtualRow.key}
                    className="virtual-row virtual-loader"
                    style={{ transform: `translateY(${virtualRow.start}px)` }}
                  >
                    <p className="loading">
                      {total == null && !error
                        ? "Loading series…"
                        : "Loading more…"}
                    </p>
                  </div>
                );
              }
              return (
                <div
                  key={virtualRow.key}
                  className={`virtual-row${view === "list" ? " is-list" : ""}`}
                  data-index={virtualRow.index}
                  ref={virtualizer.measureElement}
                  style={{ transform: `translateY(${virtualRow.start}px)` }}
                >
                  {view === "card" ? (
                    <div
                      className="channel-grid"
                      style={{
                        gridTemplateColumns: `repeat(${rowColumns}, minmax(0, 1fr))`,
                      }}
                    >
                      {row.map((series) => (
                        <Link
                          key={series.guid}
                          to="/channel/$channelGuid/series/$seriesGuid"
                          params={{ channelGuid, seriesGuid: series.guid }}
                          search={{ episode: undefined }}
                          className="channel-card"
                        >
                          <img
                            className="channel-thumbnail"
                            src={series.thumbnail}
                            alt=""
                            loading="lazy"
                          />
                          <span className="channel-title">{series.title}</span>
                        </Link>
                      ))}
                    </div>
                  ) : (
                    <div className="channel-list">
                      {row.map((series) => (
                        <Link
                          key={series.guid}
                          to="/channel/$channelGuid/series/$seriesGuid"
                          params={{ channelGuid, seriesGuid: series.guid }}
                          search={{ episode: undefined }}
                          className="channel-list-item"
                        >
                          <img
                            className="channel-list-thumbnail"
                            src={series.thumbnail}
                            alt=""
                            loading="lazy"
                          />
                          <span className="channel-title">{series.title}</span>
                        </Link>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}

