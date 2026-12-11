# v1.1 — Core refactor, step 1

Baseline: DnkeyRadio_v1.0.0_GitHub_Source.zip, not a live repository checkout. Apply only to `feature/core-refactor` (branched from `develop`). If `bot.py` has changed since v1.0.0, compare before replacing it.

## Changes

- Replace root `bot.py` with the included version.
- Add root `music_library.py` and `tests/test_music_library.py`.
- Keep the existing configuration, Windows builder, desktop interface, assets and worker unchanged.
- FolderMusicLibrary isolates the folder-backed station catalog, filename search, track labels and randomized playlist construction from Discord. The bot keeps the same helper names and behavior. No music files are moved, copied or modified. No new dependencies are required.
- This is not the SQLite migration or drag-and-drop UI yet.

## Validation

From the repository root, using the Python environment that already runs the radio:

```
python -m unittest discover -s tests -v
python -m py_compile bot.py music_library.py
```

Six fixture tests passed in the development container. Python AST comparison found all 72 remaining top-level bot functions/classes unchanged. Neither a Windows build nor a live Discord session was tested in the container.

On Windows, run the usual builder and test the separate development release with a test bot or after stopping the stable bot (do not run both with the same token). Check station listings, search, queue, mixes, normal playback, crossfade, voice disconnect, restart and tray behavior. The worker's native self-test alone does not test playback or the library. Do not commit credentials, logs, music or binaries.

Suggested commit message: `refactor: extract folder-backed music library`

Once the development build passes regression testing, open a pull request from `feature/core-refactor` to `develop`; keep `main` unchanged. Next step: introduce a storage-independent library contract and test SQLite migration against existing station settings before changing the UI.
