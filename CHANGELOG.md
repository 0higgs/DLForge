# Changelog

## v0.5.6 - 2026-12-18

- Extended stale-proxy recovery to the yt-dlp core update checker and
  downloader.
- The updater now retries with the current Windows proxy configuration and a
  direct connection, then remembers the successful route for all update files.
- Replaced the GitHub REST API check with the official stable Release redirect
  to avoid shared proxy exit IPs exhausting the unauthenticated API quota.
- Added concise Chinese guidance when every update route is unavailable.
- Added regression tests and a real check with an injected dead localhost
  proxy.

## v0.5.5 - 2026-11-23

- Added automatic recovery from stale `HTTP_PROXY`, `HTTPS_PROXY`, and related
  process-level proxy environment variables.
- When a proxy connection is refused, DLForge now retries with the current
  Windows network/proxy settings and then attempts a direct connection once.
- The successful connection mode is retained for the subsequent download so
  parsing and downloading use the same route.
- Replaced raw proxy stack traces with actionable Chinese guidance when the
  configured proxy, Windows network route, and direct connection all fail.
- Added regression tests for proxy-environment cleanup, Windows-network retry,
  direct fallback, download route persistence, and the final error message.

## v0.5.4 - 2026-11-23

- Fixed Windows `WinError 448` during parsing when the user's `PATH` contains a
  Microsoft Store or other untrusted junction.
- Isolated packaged yt-dlp and FFmpeg processes from external Python and user
  `PATH` entries so the installed app remains self-contained.
- Bundled the pinned Deno 2.9.8 runtime and passed its absolute path to yt-dlp,
  enabling the JavaScript challenge solver required for full YouTube support.
- Added SHA-256 verification and MIT license material for the bundled Deno
  archive.
- Added regression tests for subprocess isolation and explicit Deno selection.

## v0.5.3 - 2026-11-23

- Added automatic background checks for new stable yt-dlp releases.
- Added an in-app confirmation prompt and a manual core update check.
- Downloaded updates are restricted to the official yt-dlp GitHub repository,
  verified against the official SHA2-256SUMS file, self-tested, and installed
  with an atomic replacement.
- Core replacement is blocked while parsing or downloading, and the previous
  executable remains untouched whenever verification or installation fails.
- Updated the installer-bundled yt-dlp core from 2026.07.04 to 2026.10.26.
- Added regression tests for version comparison, trusted release assets, checksum
  parsing, successful replacement, and rollback-safe checksum failures.

## v0.5.2 - 2026-10-12

- Added default-on clipboard monitoring that automatically detects copied HTTP(S)
  video links and starts inspection while the app is idle.
- Added robust URL extraction for Bilibili, Douyin, and other platform share text,
  ignoring surrounding descriptions, instructions, Chinese punctuation, and
  zero-width characters.
- Queued newly copied links while inspection or downloading is in progress, then
  processed them automatically when the app becomes idle.
- Added a visible switch to turn automatic clipboard recognition on or off.
- Added regression tests for clipboard polling and mixed-text URL extraction.
- Updated the release pipeline to publish versioned installers, SHA-256 files,
  and the corresponding FFmpeg source archive directly to GitHub Releases.

## v0.5.1 - 2026-08-02

- Added separate live progress bars for the current episode and the complete task.
- Added current episode number, per-episode percentage, completed episode count,
  overall percentage, speed, and per-episode ETA to the task area.
- Fixed garbled Chinese titles and saved paths in logs by detecting UTF-8 and
  localized Windows subprocess output instead of forcing UTF-8 replacement.
- Changed playlist exit handling to report partial success accurately, such as
  `59/60 episodes completed`, instead of marking every saved file as failed.
- Added one-click retry for failed playlist episodes. Failed entries are selected
  automatically and the primary action changes to a retry button.
- Cleared the previous task log when a new download begins so cancelled and restarted
  jobs are no longer presented as one continuous task.
- Added regression tests for Windows Chinese output, playlist item tracking, saved
  file events, and combined episode/overall progress calculations.

## v0.5.0 - 2026-08-02

- Added a distinctive purple-blue download/anvil/media icon across the app,
  executable, installer UI, shortcuts, and uninstall entry.
- Added a guided Windows installer with Start menu and optional desktop shortcuts.
- Added a fully offline installer containing yt-dlp, FFmpeg, and ffprobe.
- Kept all media tools private to DLForge, without requiring Python or changing PATH.
- Added complete uninstall cleanup for installer-managed tools.
- Pinned yt-dlp and FFmpeg downloads with SHA-256 verification.
- Added the GPLv3 text, the original Gyan build manifest, exact binary hashes,
  and an exact-revision FFmpeg source bundle for the binary Release.

## v0.4.0 - 2026-08-02

- Reworked the interface so the primary download controls remain visible.
- Added explicit single-video and playlist download scopes.
- Improved playlist parsing, item selection, and mouse-wheel scrolling.
- Made cancellation terminate the complete yt-dlp/FFmpeg process tree.
- Added frozen-app dependency discovery without requiring Python on end-user systems.
- Added reproducible Windows build and packaging scripts.

The GitHub Release publishes the offline Windows installer, its SHA-256
file, and the exact-revision FFmpeg source bundle together.
