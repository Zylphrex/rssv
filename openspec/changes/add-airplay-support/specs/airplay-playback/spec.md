# Spec Delta

## Purpose

Enables Safari users on macOS, iOS, and iPadOS to discover and stream direct video mirrors to AirPlay receivers directly from the episode player with native HLS compatibility.

## ADDED Requirements

### Requirement: Native HLS playback priority
When loading an HLS (`.m3u8`) media mirror, the player SHALL prefer native browser HLS playback via a direct media source URL over MediaSource-based HLS playback whenever the browser reports native `application/vnd.apple.mpegurl` support.

#### Scenario: Browser supports native HLS
- **WHEN** an `.m3u8` mirror is loaded in a browser whose video element reports native support for `application/vnd.apple.mpegurl`
- **THEN** the player assigns the mirror URL directly as the video element source instead of attaching a MediaSource `blob:` stream

#### Scenario: Browser requires MediaSource HLS fallback
- **WHEN** an `.m3u8` mirror is loaded in a browser that does not natively play `application/vnd.apple.mpegurl`
- **THEN** the player falls back to MediaSource-based HLS playback when supported by the browser

### Requirement: AirPlay availability and picker control
The player SHALL detect AirPlay playback target availability on supported browsers and display an AirPlay button in the player header only when AirPlay targets are available and the active mirror is a direct media stream.

#### Scenario: AirPlay target available for a direct media mirror
- **WHEN** the active mirror is a playable direct media stream and the browser reports that at least one AirPlay target is available
- **THEN** the player renders an AirPlay button in the player header alongside the other player actions

#### Scenario: Activating the AirPlay picker
- **WHEN** the user activates the AirPlay button in the player header
- **THEN** the player invokes the browser's native AirPlay playback target picker for the active video element

#### Scenario: AirPlay unavailable or unsupported browser
- **WHEN** no AirPlay targets are available or the browser does not support AirPlay playback target selection
- **THEN** the player does not display the AirPlay header button

#### Scenario: Non-direct mirror active
- **WHEN** the active mirror is an embedded HTML page (`web/html`) or an unresolved RSS feed (`application/rss+xml`)
- **THEN** the player does not display the AirPlay header button

### Requirement: AirPlay wireless connection state
The player SHALL track whether the active video element is streaming wirelessly to an AirPlay receiver and reflect that state on the AirPlay header button.

#### Scenario: AirPlay playback starts
- **WHEN** the active video element transitions to wireless AirPlay playback
- **THEN** the AirPlay header button displays its connected state and updates its accessible label to indicate active AirPlay playback

#### Scenario: AirPlay playback stops
- **WHEN** the active video element exits wireless AirPlay playback
- **THEN** the AirPlay header button returns to its disconnected state and default accessible label

### Requirement: AirPlay listener lifecycle across mirror changes
The player SHALL re-evaluate AirPlay availability and wireless connection state whenever the active video mirror changes.

#### Scenario: Switching from an HTML mirror to a direct video mirror
- **WHEN** the user switches from a `web/html` mirror to a direct video mirror
- **THEN** AirPlay availability and wireless state tracking attach to the newly mounted video element and reveal the AirPlay button if targets are available

#### Scenario: Switching between direct video mirrors
- **WHEN** the user switches from one direct video mirror to another
- **THEN** AirPlay state updates to match the newly active video element and AirPlay controls remain responsive
