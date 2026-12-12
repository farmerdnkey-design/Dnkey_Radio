# Dnkey Radio Desktop

A portable Windows x64 Discord radio bot by Farmer Dnkey, with a desktop control center, local music stations, and true PCM crossfade.

**Remember, You Matter.** In the US, call or text 988 for crisis support.

## Download and run

Open this repository’s **Releases** page and download `DnkeyRadio-v1.0.0-Windows-x64.zip` from the release assets, not GitHub’s automatically generated source code ZIP. Extract the entire archive into a writable folder and double-click `DnkeyRadio.exe`. Windows does not need a separate Python, pip or FFmpeg installation. Do not move the EXE out of its accompanying folders.

1. Create your own bot in the [Discord Developer Portal](https://discord.com/developers/applications/), enable Message Content Intent and invite it with the bot scope and the appropriate channel permissions.
2. Open Configure, enter your own token, owner ID, radio name and station settings, and save.
3. Use Music Folder to add your own supported audio files to the configured station subfolders.
4. Run Diagnostics, then Start Radio. Join a normal voice channel and use `!join` or `!radio`.

Read [the user guide](USER_GUIDE.md) for permissions, migration and troubleshooting. Never share your bot token or `private_config.json`.

## Features

- Windows desktop controller with start, stop, restart, configuration, diagnostics and log export.
- Close the window to keep the bot running in the system tray. Click the Farmer Dnkey tray icon to restore it; use Exit Radio to shut down the application and bot.
- Local stations, custom mixes, independent per-server playback, queue and priority requests, true overlapping crossfade.
- Interactive Discord control panel, existing `!` command shortcuts, automatic disconnect when listeners leave and bounded crash recovery.
- Bundled Python runtime and voice dependencies, FFmpeg/FFprobe audio processing.

## Commands

`!radio` opens the control panel; `!radio <station>` starts a station. `!join`, `!stations`, `!tracks`, `!request`, `!next`, `!queue`, `!skip`, `!pause`, `!resume`, `!stop`, `!leave`, `!status` and `!radiohelp` provide shortcuts. Server administrators can use `!setchannel`. The configured owner can use `!restart` and `!shutdown`.

## Upgrading from the Python version

Stop the old bot before running the desktop edition. Copy your own `private_config.json`, `guild_settings.json` and `dnkeyRadio` music directory next to the new executable. Do not copy these files into public release archives or commit them to GitHub.

## Build from source

See [BUILDING.md](BUILDING.md) for the Windows builder. The builder captures the selected working environment's dependency versions and uses a separate build environment; it does not modify your old radio. See the lock files shipped with a compiled release for that specific build's dependency versions. See [THIRD_PARTY.md](THIRD_PARTY.md) for redistribution obligations.

## Support

Report bugs through GitHub Issues. Include Windows version, application version, steps to reproduce and a reviewed, redacted log. Do not attach tokens, private config or personal music. The application is unsigned unless the release publisher separately signs it; only run downloads you trust.
