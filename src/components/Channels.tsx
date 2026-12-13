import { useEffect, useState } from "react";
import { Link } from "@tanstack/react-router";
import Breadcrumbs from "./Breadcrumbs";
import { initDb, run } from "../workers/db";
import type { Channel } from "../workers/types";

export default function Channels() {
  const [channels, setChannels] = useState<Channel[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    initDb()
      .then(() => run<Channel[]>("channels"))
      .then((result) => {
        if (!cancelled) setChannels(result);
      })
      .catch((err) => {
        if (!cancelled)
          setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <div className="landing">
      <Breadcrumbs items={[{ label: "All channels" }]} />
      {error ? (
        <p className="error">Failed to load channels: {error}</p>
      ) : channels === null ? (
        <p className="loading">Loading channels…</p>
      ) : (
        <main className="channel-grid">
          {channels.map((channel) => (
            <Link
              key={channel.guid}
              className="channel-card"
              to="/channel/$channelGuid"
              params={{ channelGuid: channel.guid }}
            >
              <img
                className="channel-thumbnail"
                src={channel.thumbnail}
                alt=""
                loading="lazy"
              />
              <span className="channel-title">{channel.title}</span>
            </Link>
          ))}
        </main>
      )}
    </div>
  );
}
