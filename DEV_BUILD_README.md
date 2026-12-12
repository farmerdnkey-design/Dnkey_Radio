# Core refactor Phase 4 — complete development source

Baseline: conditionally accepted Phase 3 (single test guild; live multi-guild tests deferred). New shared playback controller and Discord adapters, 29 new tests plus 48 existing tests, all prior packaging fixes. See `CORE_REFACTOR_04.md` for scope and acceptance tests.

Extract into a NEW development folder. Run `Build Dnkey Radio.bat` with the same known-working Python executable and FFmpeg distribution directory. Source only: Python and FFmpeg binaries are not included. Configure the DEV token only; stop the earlier DEV worker first. Preserve separate private configuration, guild settings and logs. Production with a separate token may stay running. Confirm `Playback controller import: PASS` in worker diagnostics.

Local tests: `python -m unittest discover -s tests -v` (real WAV integration requires FFmpeg and FFprobe on PATH). Windows build and live Discord tests are pending. Commit source files, not ZIPs, credentials, logs, music or builds. Compare against independent GitHub changes before replacing files. Preserve the Phase 3 build for rollback.
