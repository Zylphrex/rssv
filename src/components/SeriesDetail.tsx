import { useEffect, useState } from "react";
import { useParams } from "@tanstack/react-router";
import Breadcrumbs from "./Breadcrumbs";
import { initDb, run } from "../workers/db";
import type { Channel, Series } from "../workers/types";
import Player, { type Mirror } from "./Player";

type Episode = {
  title: string;
  guid: string;
  url: string;
  type: string;
  thumbnail: string;
  pub_date: string;
  season: string;
};

type EpisodeFeed = {
  guid: string;
  title: string;
  episodes: Episode[];
};

type PlayerData = {
  url: string;
  title: string;
  mirrors: Mirror[];
};

export default function SeriesDetail() {
  const { seriesGuid } = useParams({ strict: false }) as {
    seriesGuid: string;
  };
  const [series, setSeries] = useState<Series | null>(null);
  const [channel, setChannel] = useState<Channel | null>(null);
  const [feed, setFeed] = useState<EpisodeFeed | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Episode | null>(null);
  const [player, setPlayer] = useState<PlayerData | null>(null);
  const [playerLoading, setPlayerLoading] = useState(false);
  const [playerError, setPlayerError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    initDb()
      .then(() =>
        Promise.all([
          run<Series | null>("seriesDetail", { seriesGuid }),
          run<Channel | null>("seriesChannel", { seriesGuid }),
        ]),
      )
      .then(([result, channel]) => {
        if (!cancelled) {
          setSeries(result);
          setChannel(channel);
        }
      })
      .catch((err) => {
        if (!cancelled)
          setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [seriesGuid]);

  useEffect(() => {
    let cancelled = false;
    fetch(`/api/series/${encodeURIComponent(seriesGuid)}`)
      .then((res) => {
        if (!res.ok) throw new Error(`feed returned ${res.status}`);
        return res.json() as Promise<EpisodeFeed>;
      })
      .then((result) => {
        if (!cancelled) setFeed(result);
      })
      .catch((err) => {
        if (!cancelled)
          setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [seriesGuid]);

  useEffect(() => {
    if (!selected) {
      setPlayer(null);
      setPlayerLoading(false);
      setPlayerError(null);
      return;
    }
    let cancelled = false;
    setPlayer(null);
    setPlayerLoading(true);
    setPlayerError(null);
    fetch(
      `/api/player/${encodeURIComponent(seriesGuid)}?episode=${encodeURIComponent(
        selected.guid,
      )}`,
    )
      .then((res) => {
        if (!res.ok) throw new Error(`player returned ${res.status}`);
        return res.json() as Promise<PlayerData>;
      })
      .then((result) => {
        if (!cancelled) {
          setPlayer(result);
          setPlayerLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setPlayerError(err instanceof Error ? err.message : String(err));
          setPlayerLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [selected, seriesGuid]);

  return (
    <div className="landing playlist-page">
      <Breadcrumbs
        items={[
          { label: "All channels", to: "/" },
          {
            label: channel ? channel.title : "…",
            to: channel ? "/channel/$channelGuid" : undefined,
            params: channel ? { channelGuid: channel.guid } : undefined,
          },
          { label: series ? series.title : "…" },
        ]}
      />
      {error ? (
        <p className="error">Failed to load series: {error}</p>
      ) : series === null ? (
        <p className="loading">Loading series…</p>
      ) : (
        <>
          <div className="playlist-layout">
            <div className="playlist-main">
              <article className="series-detail">
                <img
                  className="series-thumbnail"
                  src={series.thumbnail}
                  alt=""
                  loading="lazy"
                />
                <div className="series-meta">
                  <h1>{series.title}</h1>
                  <p className="series-tagline">Published {series.pub_date}</p>
                </div>
              </article>
              <section className="player-section">
                {selected ? (
                  playerLoading ? (
                    <p className="loading">Loading player…</p>
                  ) : playerError ? (
                    <p className="error">
                      Failed to load player: {playerError}
                    </p>
                  ) : player ? (
                    <Player
                      title={player.title}
                      mirrors={player.mirrors}
                      onClose={() => setSelected(null)}
                    />
                  ) : null
                ) : (
                  <div className="player-placeholder">
                    <p>Select an episode to start playing.</p>
                  </div>
                )}
              </section>
            </div>
            <aside className="playlist-sidebar">
              <header className="playlist-header">
                <h2>Episodes</h2>
                {feed && (
                  <span className="playlist-count">
                    {feed.episodes.length} episodes
                  </span>
                )}
              </header>
              {feed === null ? (
                <p className="loading">Loading episodes…</p>
              ) : feed.episodes.length === 0 ? (
                <p className="empty">No episodes yet.</p>
              ) : (
                <ul className="episode-list">
                  {feed.episodes.map(episode => (
                    <li
                      key={episode.guid}
                      className={`episode-item${selected?.guid === episode.guid ? " is-active" : ""
                        }`}
                    >
                      <button
                        type="button"
                        className="episode-link"
                        onClick={() => setSelected(episode)}
                      >
                        <img
                          className="episode-thumbnail"
                          src={episode.thumbnail}
                          alt=""
                          loading="lazy"
                        />
                        <span className="episode-info">
                          <span className="episode-title">{episode.title}</span>
                          <span className="episode-meta">
                            {episode.season ? `Season ${episode.season}` : ""}
                          </span>
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </aside>
          </div>
        </>
      )}
    </div>
  );
}
