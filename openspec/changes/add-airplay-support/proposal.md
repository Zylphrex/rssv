# Proposal

## Why

The player currently supports remote playback to Chromecast devices via Castjs, leaving Safari users on macOS, iOS, and iPadOS without a first-class way to stream episodes to AirPlay receivers. In addition, the player prioritizes `hls.js` MediaSource (`blob:`) playback over native Safari HLS, which prevents AirPlay from streaming `.m3u8` mirrors even via Safari's built-in video controls.

## What Changes

- Prefer native HTML5 HLS playback over `hls.js` MediaSource playback when the browser natively supports `application/vnd.apple.mpegurl`, enabling AirPlay receivers to fetch `.m3u8` streams directly.
- Add AirPlay availability detection, wireless playback state tracking, and a dedicated AirPlay picker button in the player header for direct-media mirrors (`isCastable` types) on WebKit/Safari browsers.
- Keep AirPlay event listeners bound cleanly across mirror selection changes and disconnect/update smoothly when switching mirrors or closing the player.
- Add TypeScript declarations for WebKit's AirPlay `<video>` properties and events.

## Capabilities

### New Capabilities
- `airplay-playback`: Native HLS stream compatibility, WebKit AirPlay target availability detection, player header picker control, and active wireless playback state handling for direct-media video mirrors.

### Modified Capabilities
<!-- No existing specs exist in openspec/specs/. -->

## Impact

- **UI & Player**: `src/components/Player.tsx` (HLS attachment order, AirPlay state/events, header action button, `<video>` element attributes/lifecycle) and `src/index.css` (`.player-airplay` styling matching `.player-cast`).
- **Types**: New `src/types/airplay.d.ts` (mirroring `src/types/castjs.d.ts` conventions).
- **Dependencies**: None (uses built-in Safari/WebKit APIs; no external SDK required).
- **Platform Scope**: AirPlay features activate only on WebKit/Safari browsers with AirPlay support and remain hidden on unsupported browsers; Chromecast behavior on Chromium browsers is unchanged.
