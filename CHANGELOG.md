# Changelog

## [8.7.1] - 2026-12-11

- Add the new color-wheel application icon to the Windows executable, tray and
  application windows, with multiple resolutions for Windows scaling.
- Bundle the icon for both source and packaged launches and show it in the README.
- Preserve the existing color picker behavior and palette layout.

## [8.7] - Public release preparation

- Make the existing application source available under a custom license that
  allows commercial artwork and free modification/sharing, but prohibits selling
  the software or modified versions without permission.
- Preserve the v8.7 application and native integration sources unchanged.
- Add pinned dependencies, explicit PyInstaller packaging, third-party notices,
  a real application screenshot, contributor documentation and CI artifacts.
- Exclude the unused FFmpeg video plugin from the public executable package.
- Remove obsolete development and commercial-distribution material from the
  prepared source tree. No application behavior or visual design was changed.

The public version follows the app's v8.7 identifier. The historical 1.x labels
below describe earlier internal milestones, not the current app version.

## [1.4.0] - 2026-08-27

### Added

- Direct, version-gated RGB integration for Clip Studio Paint 4.0.10 x64.
- Auto, Direct, and Legacy CV integration modes with visible diagnostics.
- Native x64 bridge with strict PE identity and function-signature validation.
- Runtime reconnect, clean detach, bounded IPC, and CSP restart handling.
- Coalesced color updates so rapid pen input cannot flood CSP.
- Automated coverage for serialization, profiles, fallback routing, stale
  results, coalescing, and the native boundary.

### Changed

- Auto now prefers Direct and safely falls back to the established CV backend.
- Build scripts compile and package the optional native bridge.
- Documentation now explains supported builds, limitations, and safety checks.

## [1.3.1] - 2026-08-24

### Fixed

- Preserved CSP foreground focus while using the picker with Huion tablets.
- Prevented the first pen tap from being consumed by a focus switch.
- Removed the delay when returning immediately to the CSP canvas.

## [1.3.0] - 2026-08-24

### Added

- System-tray open, close, quit, and safe minimize behavior.
- Ko-fi support link.
- Resizable numeric editor and Settings window.

### Changed

- Made HSV wheel brightness follow Value.
- Reworked HSV and OKLCH rendering with coalesced background workers.
- Updated CSP detection to work when CSP is behind another window.
- Consolidated the maintained application in the repository root.

### Removed

- Experimental grayscale preview functionality.

## [1.2.0] - 2026-08-22

- Organized the actively maintained picker in the repository root.
- Moved superseded single-mode implementations to `legacy/`.
- Added the project README, initial licensing, and Ko-fi link.

## [1.1.0] - 2026-08-22

- Combined HSV and OKLCH picking in one application.
- Reduced drag latency by caching CSP window discovery.
- Added faster interactive OKLCH disc resampling.

## [1.0.0] - 2026-08-22

- Initial combined HSV and OKLCH Windows picker release.
