import { useEffect, useMemo, useRef, useState } from "react";
import Hls from "hls.js";
import type { CastjsInstance } from "../types/castjs";
import type { WebKitPlaybackTargetAvailabilityEvent } from "../types/airplay";

const CAST_RECEIVER = "CC1AD845";

function isCastable(type: string): boolean {
  return type !== "web/html" && type !== "application/rss+xml";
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

type PlayerProps = {
  title: string;
  mirrors: Mirror[];
  onClose: () => void;
};

type PlayableMirror = {
  mirror: Mirror;
};

function flatten(mirrors: Mirror[]): PlayableMirror[] {
  const result: PlayableMirror[] = [];
  for (const mirror of mirrors) {
    if (mirror.mirrors.length > 0) {
      result.push(...flatten(mirror.mirrors));
    } else {
      result.push({ mirror });
    }
  }
  return result;
}

function isHlsUrl(url: string): boolean {
  return /\.m3u8($|\?)/i.test(url);
}

type MirrorTabProps = {
  mirror: Mirror;
  index: number;
  activeIndex: number;
  onSelect: (index: number) => void;
};

function MirrorTab({ mirror, index, activeIndex, onSelect }: MirrorTabProps) {
  return (
    <button
      className={`mirror-tab${index === activeIndex ? " is-active" : ""}`}
      onClick={() => onSelect(index)}
    >
      <span>{mirror.title ?? `Mirror ${index + 1}`}</span>
      <span className="mirror-type">{mirror.type}</span>
    </button>
  );
}

function sortMirrors(mirrors: Mirror[]): Mirror[] {
  return mirrors
    .map((mirror) => {
      return {
        ...mirror,
        mirrors:
          mirror.mirrors.length > 0
            ? sortMirrors(mirror.mirrors)
            : mirror.mirrors,
      };
    })
    .toSorted((a, b) => {
      const aCastable = isCastable(a.type);
      const bCastable = isCastable(b.type);
      if (aCastable) return -1;
      if (bCastable) return 1;
      return 0;
    });
}

export default function Player({ title, mirrors, onClose }: PlayerProps) {
  const sortedMirrors = useMemo(() => sortMirrors(mirrors), []);
  const [activeIndex, setActiveIndex] = useState(0);
  const videoRef = useRef<HTMLVideoElement>(null);
  const castRef = useRef<CastjsInstance | null>(null);
  const wasPlayingRef = useRef(false);
  const [castAvailable, setCastAvailable] = useState(false);
  const [castConnected, setCastConnected] = useState(false);
  const [castDevice, setCastDevice] = useState("");
  const [airplayAvailable, setAirplayAvailable] = useState(false);
  const [airplayConnected, setAirplayConnected] = useState(false);
  const playable = useMemo(() => flatten(sortedMirrors), [sortedMirrors]);
  const indexOf = useMemo(() => {
    const map = new Map<Mirror, number>();
    playable.forEach((entry, index) => map.set(entry.mirror, index));
    return map;
  }, [playable]);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.Castjs !== "function") {
      return;
    }
    const cjs = new window.Castjs({ receiver: CAST_RECEIVER, debug: true });
    castRef.current = cjs;
    const onAvailable = () => setCastAvailable(true);
    const onConnect = () => {
      setCastConnected(true);
      setCastDevice(cjs.device());
      const video = videoRef.current;
      wasPlayingRef.current = video ? !video.paused : false;
      video?.pause();
    };
    const onDisconnect = () => {
      setCastConnected(false);
      const video = videoRef.current;
      if (video && wasPlayingRef.current) {
        video.play().catch(() => { });
      }
      wasPlayingRef.current = false;
    };
    cjs.on("available", onAvailable);
    cjs.on("connect", onConnect);
    cjs.on("disconnect", onDisconnect);
    return () => {
      cjs.off("available", onAvailable);
      cjs.off("connect", onConnect);
      cjs.off("disconnect", onDisconnect);
      cjs.disconnect();
      castRef.current = null;
    };
  }, []);

  const active = playable[activeIndex]?.mirror;

  const handleCast = () => {
    const cjs = castRef.current;
    if (!cjs || !active || !isCastable(active.type)) return;
    if (cjs.connected() && cjs.src() === active.url) {
      cjs.disconnect();
      return;
    }
    cjs.cast(active.url, {
      title,
      time: videoRef.current?.currentTime,
    });
  };

  const handleAirplay = () => {
    const video = videoRef.current;
    if (!video || !active || !isCastable(active.type)) return;
    video.webkitShowPlaybackTargetPicker?.();
  };

  useEffect(() => {
    const video = videoRef.current;
    if (
      !active ||
      !isCastable(active.type) ||
      !video ||
      typeof video.webkitShowPlaybackTargetPicker !== "function"
    ) {
      setAirplayAvailable(false);
      setAirplayConnected(false);
      return;
    }

    setAirplayConnected(Boolean(video.webkitCurrentPlaybackTargetIsWireless));

    const onAvailabilityChanged = (
      event: WebKitPlaybackTargetAvailabilityEvent,
    ) => {
      setAirplayAvailable(event.availability === "available");
    };
    const onWirelessChanged = () => {
      setAirplayConnected(Boolean(video.webkitCurrentPlaybackTargetIsWireless));
    };

    video.addEventListener(
      "webkitplaybacktargetavailabilitychanged",
      onAvailabilityChanged,
    );
    video.addEventListener(
      "webkitcurrentplaybacktargetiswirelesschanged",
      onWirelessChanged,
    );

    return () => {
      video.removeEventListener(
        "webkitplaybacktargetavailabilitychanged",
        onAvailabilityChanged,
      );
      video.removeEventListener(
        "webkitcurrentplaybacktargetiswirelesschanged",
        onWirelessChanged,
      );
      setAirplayAvailable(false);
      setAirplayConnected(false);
    };
  }, [active]);

  useEffect(() => {
    const video = videoRef.current;
    if (!active || !isCastable(active.type) || !video) return;

    if (
      !isHlsUrl(active.url) ||
      video.canPlayType("application/vnd.apple.mpegurl")
    ) {
      video.src = active.url;
      return;
    }
    if (Hls.isSupported()) {
      const hls = new Hls();
      hls.loadSource(active.url);
      hls.attachMedia(video);
      return () => hls.destroy();
    }
  }, [active]);

  return (
    <div className="player">
      <div className="player-header">
        <h2>{title}</h2>
        <div className="player-actions">
          {(castRef.current?.available() || castAvailable) &&
            active &&
            isCastable(active.type) && (
              <button
                className={`player-cast${castConnected ? " is-connected" : ""}`}
                onClick={handleCast}
                title={
                  castConnected
                    ? `Stop casting${castDevice ? ` (${castDevice})` : ""}`
                    : "Cast"
                }
                aria-label={
                  castConnected
                    ? `Stop casting${castDevice ? ` (${castDevice})` : ""}`
                    : "Cast"
                }
              >
                <svg
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="currentColor"
                  aria-hidden="true"
                >
                  <path d="M1 18v3h3c0-1.66-1.34-3-3-3zm0-4v2c2.76 0 5 2.24 5 5h2c0-3.87-3.13-7-7-7zm0-4v2c4.97 0 9 4.03 9 9h2c0-6.08-4.93-11-11-11zm20-7H3c-1.1 0-2 .9-2 2v3h2V5h18v14h-7v2h7c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2zM5 7v2h12v6h-3v2h5V7H5z" />
                </svg>
              </button>
            )}
          {airplayAvailable && active && isCastable(active.type) && (
            <button
              className={`player-airplay${airplayConnected ? " is-connected" : ""}`}
              onClick={handleAirplay}
              title={airplayConnected ? "AirPlay (connected)" : "AirPlay"}
              aria-label={airplayConnected ? "AirPlay (connected)" : "AirPlay"}
            >
              <svg
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="currentColor"
                aria-hidden="true"
              >
                <path d="M6 22h12l-6-6-6 6zM21 3H3c-1.1 0-2 .9-2 2v12c0 1.1.9 2 2 2h4v-2H3V5h18v12h-4v2h4c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2z" />
              </svg>
            </button>
          )}
          <button
            className="player-close"
            onClick={onClose}
            aria-label="Close player"
          >
            ✕
          </button>
        </div>
      </div>
      {active ? (
        <>
          <div className="player-stage">
            {active.type === "web/html" ? (
              <iframe
                src={active.url}
                title={active.title || title}
                allowFullScreen
              />
            ) : active.type === "application/rss+xml" ? (
              <p className="player-unavailable">
                This mirror could not be resolved to a direct link.
              </p>
            ) : (
              <video
                key={active.url}
                ref={videoRef}
                controls
                playsInline
                x-webkit-airplay="allow"
              />
            )}
          </div>
          <div className="mirror-list">
            {sortedMirrors.map((mirror) =>
              mirror.mirrors.length > 0 ? (
                <div className="mirror-group" key={mirror.url}>
                  <span className="mirror-group-title">
                    {mirror.title ?? mirror.type}
                  </span>
                  <div className="mirror-group-list">
                    {mirror.mirrors.map((sub) => (
                      <MirrorTab
                        key={sub.url}
                        mirror={sub}
                        index={indexOf.get(sub) ?? -1}
                        activeIndex={activeIndex}
                        onSelect={setActiveIndex}
                      />
                    ))}
                  </div>
                </div>
              ) : (
                <MirrorTab
                  key={mirror.url}
                  mirror={mirror}
                  index={indexOf.get(mirror) ?? -1}
                  activeIndex={activeIndex}
                  onSelect={setActiveIndex}
                />
              ),
            )}
          </div>
        </>
      ) : (
        <p className="empty">No mirrors found for this episode.</p>
      )}
    </div>
  );
}
