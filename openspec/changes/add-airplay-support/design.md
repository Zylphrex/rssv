# Design

## Context

`src/components/Player.tsx` currently integrates Google Cast via `castjs` (loaded globally in `index.html`) for Chromium browsers and attaches `.m3u8` streams to `<video key={active.url} ref={videoRef} controls />`. For `.m3u8` URLs, `Hls.isSupported()` is checked before `video.canPlayType("application/vnd.apple.mpegurl")`. Because desktop Safari supports MSE, `Hls.isSupported()` returns `true` and attaches a `blob:` MediaSource URL, which prevents AirPlay receivers from fetching the stream.

See `proposal.md` for motivation and scope, and `specs/airplay-playback/spec.md` for behavioral requirements.

## Goals / Non-Goals

**Goals:**
- Allow `.m3u8` and direct video mirrors (`.mp4`, etc.) to AirPlay from Safari on macOS, iOS, and iPadOS.
- Provide an AirPlay button in `.player-actions` with visual and accessibility parity with `.player-cast`.
- Keep TypeScript compilation (`tsc -b`) and `oxlint` clean without weakening `tsconfig.app.json` strictness.

**Non-Goals:**
- Supporting AirPlay from non-WebKit browsers (Chrome, Firefox, Edge).
- Proxying mirrors that require custom HTTP headers (`Mirror.headers`) or transcoding unsupported containers (`.webm`, `.mkv`).
- Modifying existing Chromecast (`Castjs`) behavior or mirror sorting logic.

## Decisions

### 1. Prefer native HLS before `hls.js`
- **Decision**: In `Player.tsx`'s media-loading `useEffect`, check `video.canPlayType("application/vnd.apple.mpegurl")` before `Hls.isSupported()`.
- **Rationale**: Safari natively handles HLS playlists, passes the real HTTP(S) `.m3u8` URL to AirPlay receivers (avoiding `blob:` MediaSource URLs that AirPlay cannot stream), and avoids CORS restrictions that `hls.js` XHR requests are subject to.
- **Alternative considered**: Detecting AirPlay activation and dynamically tearing down `hls.js` to swap to `video.src`. Rejected as complex, causing playback stalls/restarts when opening AirPlay, and unnecessary when native HLS works for both local and AirPlay playback in Safari.

### 2. Use Safari's WebKit AirPlay APIs (`webkit*`) on `<video>`
- **Decision**: Use `video.webkitShowPlaybackTargetPicker()`, `webkitplaybacktargetavailabilitychanged` (checking `event.availability === "available"`), `webkitcurrentplaybacktargetiswirelesschanged`, and `video.webkitCurrentPlaybackTargetIsWireless`, guarded by feature detection (`typeof video.webkitShowPlaybackTargetPicker === "function"`). Add `x-webkit-airplay="allow"` and `playsInline` on `<video>`.
- **Rationale**: The WebKit `webkit*` AirPlay events and picker method are the mature, consistent mechanism across macOS and iOS Safari for both availability detection and triggering the system AirPlay popover from a custom button.
- **Alternative considered**: W3C `RemotePlayback` API (`video.remote.watchAvailability()` / `prompt()`). Rejected because Safari's `RemotePlayback` implementation does not uniformly expose AirPlay picker/state across all Safari versions in the way `webkitShowPlaybackTargetPicker` does.

### 3. Keep `<video key={active.url}>` and bind AirPlay listeners per `active` mirror
- **Decision**: Keep `<video key={active.url} ref={videoRef} ... />` as-is and attach AirPlay event listeners in a `useEffect` keyed on `active` (cleaning up listeners and resetting `airplayAvailable` / `airplayConnected` from the newly mounted element when `active` changes or becomes non-direct).
- **Rationale**: Keeping `key={active.url}` preserves clean `<video>` state isolation across mirror switches (no leftover buffer/error state from a prior mirror or `hls.js` instance). Re-binding on `active` ensures switching from a `web/html` mirror to a `<video>` mirror (or between video mirrors) properly attaches listeners to the new DOM element.
- **Alternative considered**: Removing `key={active.url}` to keep one `<video>` element mounted across mirror switches so an active AirPlay target stays connected. Rejected for now because switching between `hls.js` and direct sources on a reused `<video>` element risks stale media state; this can be revisited later if preserving AirPlay across mirror switches becomes a priority.

### 4. Reuse `isCastable` guard and add dedicated AirPlay TypeScript declarations
- **Decision**: Rename or alias `isCastable(type)` (or keep `isCastable` and reuse it as the shared direct-media check for both Cast and AirPlay) so `"web/html"` and `"application/rss+xml"` never show the AirPlay button. Add `src/types/airplay.d.ts` to declare WebKit's `HTMLVideoElement` extensions, `WebKitPlaybackTargetAvailabilityEvent`, and JSX `x-webkit-airplay` attribute.
- **Rationale**: Matches the existing `src/types/castjs.d.ts` pattern and keeps `Player.tsx` free of `any` casts.

### 5. UI integration in `.player-actions`
- **Decision**: Render a `.player-airplay` button inside `.player-actions` (with `.is-connected` when `airplayConnected` is true, mirroring `.player-cast` in `src/index.css`), using a standard AirPlay SVG icon.
- **Rationale**: Gives Safari users immediate visibility and connection-state feedback consistent with the Chromecast button. Because Google Cast is only available in Chromium and WebKit AirPlay is only available in Safari, only one remote-playback button appears in practice.

## Risks / Trade-offs

- **Native HLS tolerance in Safari vs `hls.js`** → If a third-party mirror serves an `.m3u8` that `hls.js` handles better than Safari's native stack, Safari will now use native HLS. Mitigation: This is standard behavior for Safari web players and can be verified on representative feed mirrors; non-Safari browsers are completely unaffected.
- **Switching mirrors disconnects active AirPlay** → Keeping `key={active.url}` unmounts `<video>` when changing mirror tabs, ending the current AirPlay session on the receiver. Mitigation: Documented as intentional isolation; user can re-pick AirPlay on the new mirror or we can later remove `key` if needed.
- **Mirrors requiring custom headers (`Mirror.headers`) or non-Apple codecs (`.webm`/`.mkv`)** → AirPlay receivers fetch media directly without custom headers and only support Apple-compatible containers/codecs. Mitigation: Out of scope (same limitation as Chromecast); `Player.tsx` continues to hide remote playback only for non-direct types (`web/html`, `application/rss+xml`).
