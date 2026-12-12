# Dnkey Radio | Master Development Document
**Revision 0.3 · 11 December 2026 · Living project blueprint**

*Your music. Your community. No boundaries.*

## 01 — Project charter & current status
### Product vision
Build a creator-focused music ecosystem with a free, independently usable Windows desktop radio, optional cloud hosting, and consistent controls in Discord, the desktop app and a mobile-friendly website. Creators own their libraries and can share stations across authorized communities without maintaining a separate copy of their music for every server.

### Non-negotiable requirements
- Local hosting remains free; cloud login and subscriptions are optional for desktop users.
- Users can listen in any permitted voice channel; no dedicated voice channel is required.
- Commands remain supported for compatibility, but ordinary listening and setup should not require memorizing them.
- Preserve existing music, stations, settings, crossfade, queues, mixes, per-server playback and tray operation during updates.
- Creator ownership, consent-based sharing, community moderation, privacy and secure defaults are foundational.
- Purple and teal identity; Farmer Dnkey branding, Remember, You Matter, and 988 (US). No forced audio advertising.

### Status snapshot
| Item | Status / evidence |
| --- | --- |
| v1.0.0 standalone Windows x64 | Creator reports beta passed; stable baseline. |
| System tray & branding | Included in v1.0.0 source; creator reports beta passed. |
| Development branches | Creator reports core-refactor branch created and patch uploaded. Final corrected source commit still to be confirmed; exact remote contents not verified. |
| Phase 1 library extraction | Six local fixture tests rerun successfully; syntax checks passed. |
| Phase 1 Windows/live playback | Creator reports both self-tests and all 13 live acceptance checks passed on Dec 11, 2026. |
| Phase 2 audio extraction & duration fix | Creator reports 8/8 targeted live retests passed; 26/26 local regression tests passed. Latest log shows no blocking duration probe warnings, no unexpected disconnects, remaining first-decoder-read stalls. Full original acceptance coverage and multi-guild tests still to confirm. |
| Phase 3 voice lifecycle | Source prepared; 48/48 local tests (22 new simulated voice tests); Windows/live gate pending. |
| Public distribution review | Security and third-party license compliance not independently verified. |

### Immediate next action
Preserve the accepted Phase 2 duration-fix source and separate production installation. Build the complete Phase 3 source in a new development folder using the known-working Python/FFmpeg locations. Use a separate development bot token in a private test server, never the production token. Stop the earlier development instance before running the new one with the same token. Run the Phase 3 acceptance gate below; confirm final source files are committed to the feature branch.

---
## 02 — Roadmap & development workflow
Milestones are proposed sequencing, not delivery dates. Advance after acceptance criteria are met; use GitHub Issues for new ideas rather than expanding an active sprint without review.

| Version | Scope | Exit gate |
| --- | --- | --- |
| 1.0.0 | Standalone desktop, tray, diagnostics | Creator-reported beta pass; distribution review remains open. |
| 1.1 | Core refactor, library contract, SQLite and package optimization | Regression parity, safe migration, measured size reduction. |
| 1.2 | Studio UI, drag/drop, setup wizard, previews | New users complete setup and station tasks without editing files. |
| 1.3 | Persistent Discord panel, DJ policies, mobile listener controls | Desktop/mobile controls and permission tests pass. |
| 1.4 | Cloud engine, storage, authentication, tenant isolation | Linux voice prototype, load and security tests pass. |
| 1.5 | Closed cloud beta, responsive web, desktop account integration | Upload, sync, sharing basics and recovery validated. |
| 1.6 | Creator ecosystem, discovery, circles, collaboration | Access checks, moderation and revocation tested. |
| 2.0 | Public cloud service, operating plans, events and notifications | Cost, licensing, safety, uptime and support readiness. |

### GitHub branch strategy
| Branch | Use |
| --- | --- |
| `main` | Stable public code and release tags. |
| `develop` | Integration branch for upcoming releases. |
| `feature/core-refactor` | Current work; based on develop (verify ancestry). |
| `feature/package-optimization` | Future packaging work. |
| `feature/music-library`, `feature/desktop-ui` | Future database and Studio work. |
| `feature/discord-dashboard`, `feature/cloud-integration` | Future Discord and hosted features. |

### Change workflow
1. Create a scoped issue and branch from develop; record requirements and acceptance criteria.
2. Make small commits with tests; review the diff and keep secrets, music, logs and build outputs out of Git.
3. Build and test in a separate installation. Open a pull request to develop only when its gate passes.
4. Release from reviewed code to main, tag the exact commit, attach tested binaries and required license materials. Retain rollback packages.

---
## 03 — Current sprint: core refactor (v1.1)
### Scope and sequence
| ID | Work item | Status |
| --- | --- | --- |
| CORE-01 | Extract folder-backed music catalog and search | Passed 6/6 local tests and 13/13 creator-reported live checks; corrected Windows packaging passed. |
| CORE-02 | Extract audio/crossfade engine without behavior change | Accepted targeted retest; 26/26 local, 8/8 creator-reported performance checks; outstanding original checks and multi-guild integration deferred. |
| CORE-03 | Isolate Discord connections and guild session lifecycle | Implemented in development source; 48/48 local tests; Windows/live testing pending. |
| CORE-04 | Define shared playback service and storage-independent library contract | Planned |
| CORE-05 | Separate configuration, migration and persistence | Planned |
| LIB-01 | Add SQLite catalog, track IDs and station membership | Planned |
| LIB-02 | Import legacy station folders; back up and validate migration | Planned |
| PKG-01 | Inventory bundled files; optimize and retest | Planned |

CORE-01 patch: replace `bot.py`, add `music_library.py`, `tests/test_music_library.py` and `CORE_REFACTOR_01.md`. No audio files moved or new dependencies added. The folder library preserves scanning, filename search, labels and shuffled playlists. See patch notes for exact scope; this is not the SQLite implementation yet.

### Phase 1 acceptance record (December 11, 2026)
- Local fixture tests: 6/6 passed; creator reports worker/desktop checks passed after CFFI and logo fixes.
- Creator reports 13/13 live checks passed: desktop launch, Discord login, music/station detection, voice join, playback, station switching, custom mixes, search, play-next and queue, crossfade, empty-channel disconnect, tray/background operation, stop/restart.
- Complete tested source baseline: `DnkeyRadio_Core_Refactor_01_Complete.zip`. Actual GitHub commit/ancestry not verified. Separate test server and development token recommended. Multiple-guild concurrency, clean-machine testing, log export and license review are not independently established by these results.

### Phase 2 scope & acceptance checklist
- `audio_engine.py` isolates PCM playback, decoder factory, FFprobe duration, mixing, transition state and cleanup. A thin Discord AudioSource adapter remains in `bot.py`; queue policy and guild lifecycle stay in the bot. No new dependencies, schema, UI or command changes.
- [x] Local combined regression tests: 20/20 (6 library + 13 audio unit + 1 FFmpeg WAV integration); Python syntax verified; 70 other top-level bot functions/classes unchanged by AST comparison.
- [ ] Confirm frozen worker prints `Audio engine PCM: PASS`; desktop diagnostics and branding/tray checks pass.
- [ ] Repeat the 13 Phase 1 live checks with the development bot. Listen through several crossfades, test skip before/during fade, fade disabled/enabled, pause/resume, queue, station switching and cleanup after stop/restart.
- [ ] Test two development guilds simultaneously if available; confirm isolation. Record any remaining test gaps.
- [ ] Commit reviewed source changes to `feature/core-refactor` with no secrets, personal files or build outputs. Preserve tested Phase 1 for rollback; merge to develop only after the agreed feature-branch integration gate.

### Phase 2 final targeted acceptance (December 11, 2026)
- Accepted source: `DnkeyRadio_Core_Refactor_02_Duration_Fix.zip`. Creator reports 8/8: Windows/diagnostics, three natural transitions each with crossfade enabled and disabled, skip, queue/play-next, station switching, no noticeable stutters, no unexpected disconnects.
- Diagnostic logs: duration lookups previously blocked the audio thread for 50–58 ms; background duration cache introduced, no subsequent duration-probe timing warnings recorded. Remaining first decoder reads around 40–50 ms; FFmpeg version differed between runs, so no controlled overall speed claim. Decoder preloading/buffering remains a future optimization; preserve the accepted build.
- 26/26 local tests, including real local FFmpeg WAV integration. Not every original acceptance item was independently confirmed (including simultaneous multi-guild playback); retest during Phase 3/final integration.

### Phase 3 scope & acceptance gate
- `voice_manager.py`: per-guild locks for connections/leave, slot reservations during pending/reconnecting transports, DAVE readiness and bounded retry, one cancellable empty-channel timer per connection, cleanup on shutdown. Keep discord.py's existing transport reconnect; autonomous playback resume after terminal connection loss is deferred. No new dependencies or audio algorithm changes.
- [x] 48/48 local tests (26 prior + 22 simulated voice tests); Python syntax passes; unchanged audio, library, desktop, branding and config files verified byte-for-byte against Phase 2.
- [ ] Windows worker/desktop self-tests including `Voice manager import: PASS`; repeat basic playback, queue, crossfade and pause/skip; join/leave both test lounges; reject controls from another channel.
- [ ] Empty timer reset on listener return, no duplicate disconnect, safe channel change, stop/restart while connected and timer pending.
- [ ] Two private test guilds: simultaneous independent sessions, capacity enforcement at one slot and release after leave, duplicate connection requests. Record any not tested.
- [ ] Review latest logs and commit tested source to feature branch. Preserve stable production and Phase 2 rollback; no main merge.
- See `CORE_REFACTOR_03.md` for detailed procedures and limitations. Real voice transport/DAVE, Windows and GitHub remote contents not independently verified.

### Development environment
Production and development must use separate bot tokens, installation directories, private configs, guild settings, logs and future databases. Test in a private server with multiple voice channels and permission roles. Shared read-only music is acceptable; no simultaneous instances using the same bot token. Later consider visibly marked DEV builds and an explicit test-guild allowlist. Keep main stable; Phase 3 is not a public release.

### Optimization goals
Measure compressed and extracted size by component. The reported current download is about 200 MB; target under 75 MB is aspirational, not a promise. Inspect duplicate runtimes, unused FFmpeg programs and shared or audio-only builds; preserve all seven supported formats (.mp3, .wav, .ogg, .flac, .m4a, .aac, .opus), native voice dependencies, crossfade and licensing. Avoid removing DLLs by guesswork.

---
## 04 — Dnkey Radio Studio: desktop experience
### Interface and onboarding
| Screen | Primary tasks |
| --- | --- |
| Home | Online state, start/stop, active sessions, playback and diagnostics. |
| Music Library | Import, preview, search, metadata, artwork, duplicates and missing files. |
| My Stations | Drag/drop, reorder, shuffle, create mixes and smart stations. |
| Discord Servers | Select server/channel by name, control panels and DJ policy. |
| Discover / My Account | Optional cloud discovery, profile, sharing, storage and plan. |
| Settings / Help | Preferences, backup, updates, accessible guidance and advanced settings. |

Guided first run: choose Local, Cloud or Hybrid (when available); name radio; guide local bot setup or authorize cloud bot with Discord; import songs/folders; create stations; run checks; start. Offer plain-language fixes with redacted technical logs and links to relevant setup steps. Local mode must work without cloud login.

### Station builder behavior
- Drop a folder to create a named station; drop individual songs into an existing station or the library. Support multi-select and a keyboard/button alternative to dragging.
- Drag tracks to reorder; combine stations into live mixes. Prevent circular mix references and define duplicate handling.
- Store one track record per file; stations reference IDs rather than copying audio. Offer managed copies or original file references. Station deletion must not delete source audio.
- Add metadata, embedded art, search, audio preview, watched folders, tags, smart stations, missing-file recovery, backup/restore and import/export.
- Refresh Discord menus when library changes; avoid disrupting playing audio. Preserve legacy folders and configs until migration is verified.

### Usability targets (to test, not promises)
| Task | Goal |
| --- | --- |
| First-time setup | Under 5 min excluding uploads/Discord approval. |
| Create a station | Under 30 seconds. |
| Add music / start listening | One drop / two or three clicks. |
| Mobile playback / app update | No typed commands / guided one-click update. |
| Cloud transition | No manual re-entry of stations and settings. |

Use consistent terminology, visible status, undo, autosave, light/dark themes, scalable text, keyboard navigation and readable contrast. Test with first-time users. Tkinter + tkinterdnd2 is a candidate; validate Windows packaging before choosing. Prefer a small dependency footprint.

---
## 05 — Discord & mobile experience
### Always-available controls
Provide one maintained control message in an admin-selected or optionally created text channel (e.g., #radio-control); optional #radio-chat. Do not create or require a dedicated voice channel. Users join their preferred permitted channel, then use the panel to connect. Show the current voice channel, station, track, queue and connection status.

Controls: join/play, pause/resume, skip/vote skip, disconnect, station selector, custom mixes, browse/search, queue/add next, shuffle and volume. Use Discord-native buttons, selects, paginated results and dialogs; avoid assuming native sliders exist. Keep legacy prefix commands as an alternative. Register persistent views on startup, retain message/channel IDs, restore or recreate missing panels with appropriate permissions, and rate-limit edits. Private search responses should not overwrite another user's selections.

### Proposed permission model
| Action | Listener | DJ | Server admin | Host owner |
| --- | --- | --- | --- | --- |
| Browse/select allowed stations, request | Yes* | Yes | Yes | Yes |
| Vote skip | Yes* | Yes | Yes | Yes |
| Force skip, change station/volume, clear queue | Optional* | Yes | Yes | Yes |
| Set panel and community policy | No | No | Yes | Within authorized server |
| Global host restart/diagnostics | No | No | No | Yes |

*Server policy applies. Active playback controls require same voice channel by default; moderation exceptions must be explicit. Verify identity, guild and channel permissions on every interaction; never rely only on a hidden button. A universal bot has one active voice connection per guild; do not move it away from listeners without authorization.

### Mobile owner management
Listener controls work through Discord mobile once implemented and tested. Optional private owner panel: active sessions, reload library, sanitized logs, diagnostics, restart worker and disconnect all (confirmation for disruptive actions). A stopped bot cannot receive Discord commands; a fully offline PC cannot be restarted by Discord. Cloud web controls manage hosted playback even when the user's PC is off. Remote local-host management is a separate, authenticated feature; no exposed unauthenticated ports.

---
## 06 — Cloud architecture & integration
### One platform, three clients
Desktop Studio / responsive web / Discord panel → authenticated control API → radio service → catalog, permissions and audio storage. The shared core owns playback, mixing, crossfade, queue and session state; presentation layers call it rather than implementing independent playback rules.

| Component | Proposed design |
| --- | --- |
| Desktop | SQLite catalog, local files, optional cloud API client; no required login. |
| Website | Discord sign-in, upload, library/stations, account, server policy, discovery and mobile controls. |
| Backend | Authenticated API, server-side access checks, validation, audit trail and quotas. |
| Database | Durable user, guild, track, station, membership, access and session records. |
| Storage | Private object storage, bounded audio cache and authorized retrieval. |
| Radio worker | Reuse tested Python/Discord/FFmpeg logic; validate Linux, DAVE and concurrent playback. |
| Operations | Health checks, worker recovery, backups, monitoring, rate limits and cost alerts. |

### Local, Cloud and Hybrid
Local: files and bot stay on PC; no internet hosting account needed (Discord playback still needs internet). Cloud: hosted files and bot run on service infrastructure while PC is off. Hybrid: select stations to upload; retain local files, sync metadata and allowed edits. Show local-only/cloud-only/synced states, progress, retry and conflicts. Never implicitly publish files or delete originals. Use stable IDs, versioned records and explicit deletion semantics; same API for website and desktop. Avoid two engines using the same bot token or controlling the same active session.

### Conceptual data model (not yet implemented)
- Account / creator profile; guild installation and policy; membership / role.
- Track (owner, source, checksum, metadata, storage key); station (owner, visibility); station-track membership/order; station mix sources.
- Station grants (user/guild), contributor roles, follows, circles, approvals and blocks.
- Playback session (guild, voice channel, selected station, state); queue entries, audit events, quotas, sync versions.

Initial architecture: universal cloud bot with isolated per-guild sessions and user libraries. Individually branded hosted bots are later exploration, not a launch requirement. A private Linux prototype should validate resource use and compatibility before committing to production services.

---
## 07 — Creator ecosystem, permissions & safety
### Personal libraries and sharing
Users can upload music without being server administrators. Once an administrator installs the bot, regular members can select/share their own stations in permitted communities, subject to creator grants, membership, server policy and voice-channel rules. Upload once, share by reference; no separate copy per guild. A server can disallow a station even if the creator has shared it.

| Creator visibility | Meaning |
| --- | --- |
| Private | Only owner/authorized collaborators can select; playback still follows guild rules. |
| Invite only | Specific users may access. |
| Shared servers | Approved members of selected guilds may access, subject to guild policy. |
| Public | Discoverable and selectable where community policy and rights allow. |

Server policy options: open member sharing, moderator approval, DJ-only additions, approved-stations-only, or server-library-only. Station sharing grants playback, not raw-file downloads or editing. Revocation must prevent new playback and handle queued/current tracks according to an explicit policy. Collaborative stations give separate contributor, moderator and manager roles; contributors do not acquire ownership of others' tracks.

### Creator features backlog
Creator profiles, station directory/search, follow/favorites, Creator Circles, community mixes, collaborative playlists, listening history, play/follower statistics, live DJ, dedications, listening parties, opt-in new-release notifications, explicit-content filters and desktop-to-cloud migration. Add these in stages; start with original/rightsholder-authorized music from consenting collaborators.

### Safety and privacy requirements
- Discord OAuth via secure server-side flow and protected desktop handoff; no bot token or client secret in a distributed client. Protect local secrets with OS-backed storage where practical. Validate permissions at every API call and playback request.
- Enforce tenant isolation, private objects, upload quotas/type/size validation, safe media processing, rate limits, audit logs, account deletion/export and backup restoration tests.
- Establish copyright/streaming rights policy, reporting and takedown, moderation, content labels and abuse handling before public hosting. Uploading a file does not itself grant streaming rights.
- Redact tokens and private information from logs; avoid public music URLs, unnecessary listener tracking and unauthorized data sharing. Protect minors' privacy and confirm applicable service policies/legal obligations.

---
## 08 — Operations, release gates & living records
### Hosting and economics (not finalized)
Budget for compute, storage, requests, bandwidth, domain, backups, monitoring, support and licensing. Capacity depends on concurrent voice sessions, codec work, crossfade and bandwidth, not just registered accounts. Begin with a small private test and measure CPU/RAM/transfer per active session; benchmark multiple guilds and fault recovery. Compare providers and current rates before purchasing.

Earlier brainstorm: free desktop; cloud free tier (500 MB, 2 stations, 1 guild) and optional supporter tier (illustrative $4.99/month, 10 GB, 10 stations, 5 guilds). These are not commitments. Determine sustainable quotas, concurrency limits and billing after load tests and rights review. No forced audio ads. No service provider, production budget or launch date chosen.

### Definition of done for each public release
- [ ] Reviewed scope, migration backup and rollback path; unit/integration tests and live regression results recorded.
- [ ] Windows target build validated; clean-machine test without Python/FFmpeg installed. For cloud, validate Linux, authentication, isolation, load, backups and recovery.
- [ ] Confirm archive contents, hashes, version/tag alignment, no tokens/logs/music; review dependency security and license obligations (FFmpeg, Python, bundled libraries, pystray and others). Include required notices and corresponding source. Review signing and update integrity.
- [ ] Publish tested release assets, changelog, install/migration instructions, known limitations and support route. Keep main stable and previous release available.

### Open decisions and risks
| ID | Decision / risk | Next action |
| --- | --- | --- |
| D-01 | Phase 1 uploaded as ZIP or files? | Verify actual branch and final corrected source commit before merging. |
| D-02 | Exact FFmpeg/runtime size and licenses | Inventory and audit actual release. |
| D-03 | GUI toolkit, database and sync contract | Prototype and test before implementation. |
| D-04 | Cloud hosting, quotas, rights, moderation | Benchmark and validate policy/legal requirements. |
| D-05 | Mixed local/cloud sessions and conflicts | Define ownership, sync and revocation rules. |

### Revision history & source basis
| Date / revision | Record |
| --- | --- |
| 2026-12-11 / 0.3 | Record Phase 2 targeted pass, duration cache findings and decoder backlog; add Phase 3 source/test results and live acceptance gate. |
| 2026-12-11 / 0.2 | Record creator-reported Phase 1 live pass and packaging fixes; add development isolation policy, Phase 2 scope, 20 local test passes and pending Windows/live gate. |
| 2026-12-11 / 0.1 | Initial blueprint from project discussion; reviewed v1.0.0 source archive (VALIDATION.md, RELEASE_NOTES.md, THIRD_PARTY.md) and CORE_REFACTOR_01 patch notes/module; reran six fixture tests and syntax compilation. |

Update this document whenever a decision, milestone, test outcome or blocker changes. Keep the GitHub Markdown copy as the canonical living version; link issues and pull requests as they are created. This document does not change any code, branch or deployment. Remote GitHub contents, licensing and Windows/live results were not independently verified; Phase 1 and Phase 2 live/build outcomes are creator-reported. Phase 3 local tests were run in the development container; Phase 3 Windows/live results remain pending.
