# v1.1 — Core refactor, Phase 2: audio engine

Baseline: `DnkeyRadio_Core_Refactor_01_Complete.zip`, the complete Phase 1 development source. The creator reported both runtime checks and all 13 live acceptance checks passed on December 11, 2026. The remote branch and local Windows installation were not independently inspected.

## Scope

- Add `audio_engine.py`: the existing continuous PCM playback, FFprobe duration lookup, linear crossfade, skip handling and decoder cleanup, with injectable state, next-track callback, decoder factory, duration reader and logger.
- Replace `bot.py`: a thin Discord AudioSource adapter supplies the same FFmpegPCMAudio options, guild state, configured fade duration and queue/playlist callback. All other 70 top-level functions/classes are unchanged (AST comparison).
- Replace `worker.py`: add an audio-engine import and PCM smoke test to the existing runtime self-test. No credentials needed.
- Replace `build_windows.ps1`: require `audio_engine.py` in source preflight. Preserve explicit CFFI binary inclusion, absolute asset paths, prior dependency pins, and existing build process.
- Add `tests/test_audio_engine.py`: 13 deterministic unit tests and one optional FFmpeg/FFprobe WAV integration test. The six existing library tests remain unchanged.

No new dependencies, UI changes, configuration schema changes, music changes, Discord command changes or playlist policy changes. The audio engine is importable without discord.py or a bot token, but the Discord voice adapter still lives in bot.py. Queue selection and per-guild state remain in the bot for now; Phase 2 does not yet implement shared desktop/cloud controls. This is intentionally a behavior-preserving refactor, not a fix for existing edge cases.

## Local validation (completed)

From the source root:

```
python -m unittest discover -s tests -v
python -m py_compile bot.py audio_engine.py music_library.py worker.py
```

20/20 tests passed in the development container (6 existing library, 13 new audio unit, 1 real local FFmpeg/FFprobe integration). Tests cover exact overlap samples, promotion, disabled fades, skips, EOF, empty next track, unknown duration, cleanup ownership, repeated cleanup, PCM padding, independent states and duration-probe errors. The integration uses two generated WAV tracks and a test decoder, not Discord's FFmpegPCMAudio wrapper. All 14 extracted methods other than construction and decoder injection match the Phase 1 implementation after normalizing callback names. Python syntax checks passed. No Windows build or live Discord session was executed here.

## Windows acceptance gate (pending)

1. Preserve your tested Phase 1 folder and production radio. Extract this complete source ZIP into a new development source directory. Use the same known-working Python and FFmpeg locations. Run `Build Dnkey Radio.bat`.
2. Confirm the worker self-test includes `Audio engine PCM: PASS` as well as the previous native voice and FFmpeg checks. Open the new desktop executable and run Diagnostics.
3. Configure the new installation with the development bot token and test-only guild settings; stop the previous development instance if it uses the same token. Keep production separate.
4. Repeat all 13 Phase 1 acceptance checks. In particular, listen through several full crossfades, skip before and during a transition, play queued songs, pause/resume, test crossfade off and on, switch stations during playback, stop/restart, and leave a channel empty. Check for repeated songs, silence, frozen playback or decoder processes that remain after stopping. Use a second test server for simultaneous sessions if available; otherwise record that test as pending.
5. Record outcomes. Commit the extracted source changes (not the ZIP, private config, logs, music, environments or binaries) to `feature/core-refactor` after checking the diff. Do not overwrite unrelated branch changes. Keep `main` untouched; merge the feature branch only when the agreed integration gate passes.

Suggested commit: `refactor: extract independent PCM and crossfade engine`

Next phase: isolate Discord connection management and per-guild session lifecycle. Do not introduce SQLite or the drag-and-drop UI until the underlying refactor passes testing.
