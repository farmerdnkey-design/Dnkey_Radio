# Core refactor Phase 2 — complete development source

Built from the complete Phase 1 package that passed creator-reported Windows and live acceptance testing. Preserves branding, tray support and all existing CFFI/path packaging fixes. Includes the extracted PCM audio engine, a thin Discord adapter and new regression tests. See `CORE_REFACTOR_02.md` for validation and scope.

Extract into a new empty development directory, leaving the tested Phase 1 and stable production folders intact. Run `Build Dnkey Radio.bat` using the same known-working Python executable and FFmpeg distribution folder. The package contains source only, not Python, FFmpeg binaries or an executable. Configure only your development bot token in the resulting release and stop the old development bot instance first if using its token. Production may continue running with its separate token.

Local tests: `python -m unittest discover -s tests -v` (the WAV integration is skipped if FFmpeg/FFprobe are not on PATH). Windows build and live playback still require verification. Commit source files, not ZIPs, tokens, logs, music or builds. Compare against any independent GitHub changes before replacing files.
