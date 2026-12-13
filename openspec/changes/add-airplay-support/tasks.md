# Tasks

## 1. WebKit AirPlay Type Declarations

- [x] 1.1 Create `src/types/airplay.d.ts` declaring `WebKitPlaybackTargetAvailabilityEvent`, `HTMLVideoElement` extensions (`webkitShowPlaybackTargetPicker`, `webkitCurrentPlaybackTargetIsWireless`, and AirPlay event listener signatures), and React's `x-webkit-airplay` attribute on `<video>`, then verify `pnpm build` (`tsc -b`) and `pnpm lint` pass cleanly.

## 2. Native HLS Priority & AirPlay Integration in Player

- [x] 2.1 Update the HLS loading order in `src/components/Player.tsx` so `video.canPlayType("application/vnd.apple.mpegurl")` is checked before `Hls.isSupported()`, and verify in Safari Web Inspector (or unit/build check) that `.m3u8` mirrors set `video.src` to the direct stream URL instead of a `blob:` MediaSource URL while non-Safari browsers still use `hls.js`.
- [x] 2.2 Add `x-webkit-airplay="allow"` and `playsInline` to the `<video>` element in `src/components/Player.tsx`, plus a `useEffect` keyed on `active` that feature-detects `webkitShowPlaybackTargetPicker`, binds `webkitplaybacktargetavailabilitychanged` and `webkitcurrentplaybacktargetiswirelesschanged`, resets AirPlay state on mirror switches/non-direct mirrors, and cleans up listeners on unmount; verify `pnpm lint` and `pnpm build` succeed.
- [x] 2.3 Render the AirPlay header button (`.player-airplay`, with `.is-connected` state, accessible `title`/`aria-label`, and AirPlay icon SVG) in `.player-actions` inside `src/components/Player.tsx` when `airplayAvailable && active && isCastable(active.type)`, wiring `onClick` to `videoRef.current?.webkitShowPlaybackTargetPicker()`; verify `pnpm lint` and `pnpm build` pass.

## 3. AirPlay Button Styling

- [x] 3.1 Style `.player-airplay` and `.player-airplay.is-connected` in `src/index.css` to match `.player-cast` layout, hover, and active colors, and verify `pnpm build` and `pnpm lint` succeed with no CSS or build errors.

## 4. End-to-End Verification

- [ ] 4.1 Verify in Safari on macOS or iOS with an AirPlay target on the network that: (a) the AirPlay header button appears only on direct-media mirrors and hides on `web/html` mirrors, (b) clicking it opens the AirPlay picker and streams both `.mp4` and `.m3u8` mirrors with `.is-connected` styling active, (c) switching mirrors re-binds AirPlay availability without stale state, and (d) Chromium Chromecast playback remains unaffected.
