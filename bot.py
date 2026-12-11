import asyncio
import json
import os
import random
import subprocess
import sys
import threading
from array import array
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import discord
from discord.ext import commands

from config_loader import ConfigError, load_config
from runtime_paths import BASE_DIR, MUSIC_ROOT
from music_library import FolderMusicLibrary, SUPPORTED_FORMATS, song_title


# ============================================================
# LOAD USER CONFIGURATION
# ============================================================

try:
    CONFIG = load_config()
except (ConfigError, ValueError, json.JSONDecodeError) as error:
    print(f"Configuration error: {error}")
    print("Open Configure in Dnkey Radio, save settings, then start again.")
    raise SystemExit(12)

RADIO_NAME = CONFIG["radio_name"]
BOT_TOKEN = CONFIG["bot_token"]
OWNER_ID = CONFIG["owner_id"]
MAX_VOICE_INSTANCES = CONFIG["max_voice_instances"]
EMPTY_CHANNEL_TIMEOUT = CONFIG["empty_channel_timeout"]
CROSSFADE_ENABLED = CONFIG.get("crossfade_enabled", True)
CROSSFADE_SECONDS = float(CONFIG.get("crossfade_seconds", 4))

SETTINGS_FILE = BASE_DIR / "guild_settings.json"

STATIONS = {
    station["key"].lower(): {
        "name": station["name"],
        "folder": station["folder"],
    }
    for station in CONFIG["stations"]
}

EXIT_CODE = 0

guild_states = {}
guild_settings = {}


# ============================================================
# DISCORD SETUP
# ============================================================

intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True

bot = commands.Bot(
    command_prefix="!", intents=intents,
    allowed_mentions=discord.AllowedMentions.none(),
)


# ============================================================
# LOGGING
# ============================================================

def log(message):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{timestamp}] {message}", flush=True)


# ============================================================
# PERSISTENT GUILD SETTINGS
# ============================================================

def load_guild_settings():
    global guild_settings

    if not SETTINGS_FILE.exists():
        guild_settings = {}
        return

    try:
        guild_settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception as error:
        log(f"Could not load guild settings: {error}")
        guild_settings = {}


def save_guild_settings():
    try:
        SETTINGS_FILE.write_text(
            json.dumps(guild_settings, indent=4),
            encoding="utf-8",
        )
    except Exception as error:
        log(f"Could not save guild settings: {error}")


def get_guild_settings(guild_id):
    key = str(guild_id)
    if key not in guild_settings:
        guild_settings[key] = {"bot_channel_id": None}
    return guild_settings[key]


# ============================================================
# PER-SERVER RADIO STATE
# ============================================================

def get_state(guild_id):
    if guild_id not in guild_states:
        guild_states[guild_id] = {
            "playlist": [],
            "current_index": 0,
            "current_song": None,
            "stop_requested": False,
            "stations": [],
            "queue": [],
            "audio_source": None,
            "lock": threading.RLock(),
        }
    return guild_states[guild_id]


def active_voice_instances():
    return sum(
        1
        for voice_client in bot.voice_clients
        if voice_client.is_connected()
    )


# ============================================================
# BOT TEXT MESSAGES
# ============================================================

async def get_bot_text_channel(ctx):
    if ctx.guild is None:
        return ctx.channel

    settings = get_guild_settings(ctx.guild.id)
    channel_id = settings.get("bot_channel_id")

    if channel_id:
        channel = ctx.guild.get_channel(channel_id)
        if channel is not None:
            return channel

    return ctx.channel


async def bot_message(ctx, message):
    if isinstance(ctx, MenuContext):
        await menu_reply(ctx.interaction, message)
        return
    channel = await get_bot_text_channel(ctx)
    while message:
        if len(message) <= 1900:
            chunk, message = message, ""
        else:
            split = message.rfind("\n", 0, 1900)
            if split <= 0:
                split = 1900
            chunk, message = message[:split], message[split:].lstrip("\n")
        await channel.send(chunk, silent=True, delete_after=30)


# ============================================================
# MUSIC HELPERS
# ============================================================

library = FolderMusicLibrary(MUSIC_ROOT, STATIONS)
station_folder = library.station_folder
songs_in_station = library.songs_in_station
build_playlist = library.build_playlist
station_display_name = library.station_display_name
search_library = library.search_library


def current_mode_name(state):
    stations = state["stations"]
    if not stations:
        return "None"
    if len(stations) == 1:
        return station_display_name(stations[0])
    return "Mix: " + " + ".join(station_display_name(key) for key in stations)


def get_audio_duration(filepath):
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                filepath,
            ],
            capture_output=True,
            text=True,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return max(0.0, float(result.stdout.strip()))
    except Exception as error:
        log(f"Could not read duration for '{filepath}': {error}")
        return 0.0


def pop_next_track(guild_id):
    state = get_state(guild_id)

    with state["lock"]:
        if state["queue"]:
            return state["queue"].pop(0)

        if not state["playlist"]:
            return None

        if state["current_index"] >= len(state["playlist"]):
            random.shuffle(state["playlist"])
            if len(state["playlist"]) > 1 and state["playlist"][0] == state["current_song"]:
                state["playlist"][0], state["playlist"][1] = state["playlist"][1], state["playlist"][0]
            state["current_index"] = 0
            log(f"Guild {guild_id}: playlist reshuffled.")

        filepath = state["playlist"][state["current_index"]]
        state["current_index"] += 1
        return filepath


# ============================================================
# TRUE CROSSFADE AUDIO SOURCE
# ============================================================

class CrossfadeAudioSource(discord.AudioSource):
    """
    Continuous PCM source that decodes two tracks during the transition and
    linearly mixes their PCM samples for a true overlap crossfade.
    """

    FRAME_SECONDS = 0.020

    def __init__(self, guild_id):
        self.guild_id = guild_id
        self.state = get_state(guild_id)
        self.fade_seconds = CROSSFADE_SECONDS if CROSSFADE_ENABLED else 0.0
        self.fade_frames = max(0, int(self.fade_seconds / self.FRAME_SECONDS))

        self.current_path = None
        self.current_source = None
        self.current_duration = 0.0
        self.current_total_frames = 0
        self.current_frame = 0

        self.next_path = None
        self.next_source = None
        self.next_duration = 0.0
        self.next_frame = 0

        self.skip_requested = False
        self.closed = False

        self._load_first_track()

    def is_opus(self):
        return False

    def _new_ffmpeg_source(self, filepath):
        return discord.FFmpegPCMAudio(
            filepath,
            before_options="-nostdin",
            options="-vn",
        )

    def _load_first_track(self):
        filepath = pop_next_track(self.guild_id)
        if filepath:
            self._set_current(filepath)

    def _set_current(self, filepath, source=None, duration=None, frame_index=0):
        self.current_path = filepath
        self.current_source = source or self._new_ffmpeg_source(filepath)
        self.current_duration = duration if duration is not None else get_audio_duration(filepath)
        self.current_total_frames = (
            max(1, int(self.current_duration / self.FRAME_SECONDS))
            if self.current_duration > 0
            else 0
        )
        self.current_frame = frame_index

        with self.state["lock"]:
            self.state["current_song"] = filepath

        log(f"Guild {self.guild_id}: now playing {os.path.basename(filepath)}")

    def _prepare_next(self):
        if self.next_source is not None:
            return True

        filepath = pop_next_track(self.guild_id)
        if not filepath:
            return False

        try:
            self.next_path = filepath
            self.next_source = self._new_ffmpeg_source(filepath)
            self.next_duration = get_audio_duration(filepath)
            self.next_frame = 0
            log(
                f"Guild {self.guild_id}: crossfade prepared -> "
                f"{os.path.basename(filepath)}"
            )
            return True
        except Exception as error:
            log(f"Guild {self.guild_id}: could not prepare next track: {error}")
            self._cleanup_next()
            return False

    def request_skip(self):
        self.skip_requested = True

    def _cleanup_source(self, source):
        if source is not None:
            try:
                source.cleanup()
            except Exception:
                pass

    def _cleanup_current(self):
        self._cleanup_source(self.current_source)
        self.current_source = None

    def _cleanup_next(self):
        self._cleanup_source(self.next_source)
        self.next_source = None
        self.next_path = None
        self.next_duration = 0.0
        self.next_frame = 0

    def _promote_next(self):
        if self.next_source is None or self.next_path is None:
            return False

        self._cleanup_current()

        filepath = self.next_path
        source = self.next_source
        duration = self.next_duration
        frame_index = self.next_frame

        self.next_path = None
        self.next_source = None
        self.next_duration = 0.0
        self.next_frame = 0

        self._set_current(
            filepath,
            source=source,
            duration=duration,
            frame_index=frame_index,
        )
        return True

    @staticmethod
    def _normalize_frame(frame, size):
        if not frame:
            return b"\x00" * size
        if len(frame) < size:
            return frame + (b"\x00" * (size - len(frame)))
        if len(frame) > size:
            return frame[:size]
        return frame

    @staticmethod
    def _mix_pcm(frame_a, frame_b, alpha):
        size = max(len(frame_a), len(frame_b), 3840)
        if size % 2:
            size += 1

        frame_a = CrossfadeAudioSource._normalize_frame(frame_a, size)
        frame_b = CrossfadeAudioSource._normalize_frame(frame_b, size)

        samples_a = array("h")
        samples_b = array("h")
        samples_a.frombytes(frame_a)
        samples_b.frombytes(frame_b)

        gain_a = 1.0 - alpha
        gain_b = alpha
        mixed = array("h")

        for a, b in zip(samples_a, samples_b):
            value = int((a * gain_a) + (b * gain_b))
            if value > 32767:
                value = 32767
            elif value < -32768:
                value = -32768
            mixed.append(value)

        return mixed.tobytes()

    def _hard_advance(self):
        self._cleanup_next()
        filepath = pop_next_track(self.guild_id)

        if not filepath:
            self._cleanup_current()
            self.current_path = None
            with self.state["lock"]:
                self.state["current_song"] = None
            return False

        self._cleanup_current()
        self._set_current(filepath)
        return True

    def read(self):
        if self.closed or self.state["stop_requested"]:
            return b""

        if self.current_source is None:
            if not self._hard_advance():
                return b""

        if self.skip_requested:
            self.skip_requested = False
            if self.next_source is not None:
                self._promote_next()
            elif not self._hard_advance():
                return b""

        # Start decoding the next track when we enter the fade window.
        fade_start_frame = max(0, self.current_total_frames - self.fade_frames)
        in_fade_window = (
            self.fade_frames > 0
            and self.current_total_frames > 0
            and self.current_frame >= fade_start_frame
        )

        if in_fade_window:
            self._prepare_next()

        current_data = self.current_source.read()

        # Decoder reached EOF before our duration estimate.
        if not current_data:
            if self.next_source is not None:
                self._promote_next()
                return self.read()

            if not self._hard_advance():
                return b""
            return self.read()

        self.current_frame += 1

        if self.next_source is not None and in_fade_window:
            next_data = self.next_source.read()

            if next_data:
                self.next_frame += 1
                fade_position = max(0, self.current_frame - fade_start_frame)
                alpha = min(1.0, fade_position / max(1, self.fade_frames))
                output = self._mix_pcm(current_data, next_data, alpha)
            else:
                # If the next file is bad/empty, drop it and keep playing current.
                self._cleanup_next()
                output = current_data
        else:
            output = current_data

        # Once the current track reaches the estimated end, the already-decoded
        # next track becomes current without stopping the Discord voice player.
        if (
            self.current_total_frames > 0
            and self.current_frame >= self.current_total_frames
            and self.next_source is not None
        ):
            self._promote_next()

        return output

    def cleanup(self):
        self.closed = True
        self._cleanup_current()
        self._cleanup_next()
        with self.state["lock"]:
            if self.state.get("audio_source") is self:
                self.state["audio_source"] = None
                self.state["current_song"] = None


# ============================================================
# VOICE CONNECTION
# ============================================================

async def ensure_voice_connection(ctx):
    if ctx.guild is None:
        await bot_message(ctx, "❌ Radio commands must be used inside a server.")
        return None

    if not ctx.author.voice or not ctx.author.voice.channel:
        await bot_message(
            ctx,
            f"❌ Join the voice channel you want {RADIO_NAME} to play in first.",
        )
        return None

    target_channel = ctx.author.voice.channel
    voice_client = ctx.guild.voice_client

    if voice_client:
        if voice_client.channel != target_channel:
            await bot_message(ctx, "❌ Join the radio's current voice channel first.")
            return None
        if voice_client.is_connected():
            try:
                await wait_for_voice_audio(voice_client)
                return voice_client
            except VoiceReadinessError as error:
                log(f"Guild {ctx.guild.id}: existing voice connection not ready: {error}")
                if voice_client.is_playing() or voice_client.is_paused():
                    await bot_message(ctx, "❌ Voice encryption is not ready. Try again shortly.")
                    return None
        await voice_client.disconnect(force=True)

    if active_voice_instances() >= MAX_VOICE_INSTANCES:
        await bot_message(
            ctx,
            f"❌ All **{MAX_VOICE_INSTANCES}** radio voice slots are currently in use.",
        )
        return None

    # A completed transport handshake does not guarantee DAVE is ready.
    # Retry a failed readiness check once, never send unready audio.
    for attempt in (1, 2):
        log(f"Voice connection attempt {attempt}/2 for guild {ctx.guild.id}.")
        voice_client = await target_channel.connect(self_deaf=True, timeout=30.0)
        try:
            await wait_for_voice_audio(voice_client)
            return voice_client
        except VoiceReadinessError as error:
            log(f"Guild {ctx.guild.id}: {error}")
            await voice_client.disconnect(force=True)
            if attempt == 1:
                await asyncio.sleep(2)
            else:
                await bot_message(ctx, "❌ Discord voice encryption was not ready after two attempts. "
                                  "Check dnkey_radio.log for DAVE diagnostics.")
                return None
        except Exception:
            await voice_client.disconnect(force=True)
            raise


class VoiceReadinessError(RuntimeError):
    pass


async def wait_for_voice_audio(voice, timeout=30.0):
    """Wait for the installed discord.py DAVE readiness flag before playback."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline = started + timeout
    previous = None
    while True:
        if not voice.is_connected():
            raise VoiceReadinessError("Discord disconnected before playback could start.")
        connection = getattr(voice, "_connection", None)
        if not hasattr(connection, "dave_protocol_version") or not hasattr(connection, "can_encrypt"):
            raise VoiceReadinessError("DAVE readiness API unavailable; check discord.py[voice] version.")
        protocol = connection.dave_protocol_version
        ready = bool(connection.can_encrypt)
        session = getattr(connection, "dave_session", None)
        status = (protocol, session is not None, ready)
        if status != previous:
            log(f"DAVE status: protocol={protocol}, session_present={status[1]}, "
                f"can_encrypt={ready}, elapsed={loop.time() - started:.1f}s.")
            previous = status
        if ready:
            log(f"DAVE audio ready after {loop.time() - started:.1f}s.")
            return
        if loop.time() >= deadline:
            raise VoiceReadinessError(
                f"Discord voice encryption did not become ready after {loop.time() - started:.1f}s "
                f"(protocol={protocol}, session_present={status[1]}, can_encrypt={ready})."
            )
        await asyncio.sleep(0.2)


# ============================================================
# PLAYBACK CONTROL
# ============================================================

async def begin_playback(guild_id):
    guild = bot.get_guild(guild_id)
    if guild is None or guild.voice_client is None:
        return False

    state = get_state(guild_id)
    state["stop_requested"] = False

    try:
        source = CrossfadeAudioSource(guild_id)
    except Exception as error:
        log(f"Guild {guild_id}: could not create audio source: {error}")
        return False

    if source.current_source is None:
        source.cleanup()
        return False

    state["audio_source"] = source

    def after_playback(error):
        if error:
            log(f"Guild {guild_id}: voice playback error: {error}")
        source.cleanup()

    try:
        guild.voice_client.play(source, after=after_playback)
    except Exception as error:
        source.cleanup()
        log(f"Guild {guild_id}: could not start playback: {error}")
        return False
    return True


async def start_radio(ctx, station_keys, mode_name):
    playlist = build_playlist(station_keys)
    if not playlist:
        await bot_message(ctx, "❌ No supported music files were found for that station selection.")
        return
    voice_client = await ensure_voice_connection(ctx)
    if voice_client is None:
        return

    state = get_state(ctx.guild.id)
    state["stop_requested"] = True

    if voice_client.is_playing() or voice_client.is_paused():
        voice_client.stop()
        await asyncio.sleep(0.4)

    with state["lock"]:
        state["playlist"] = playlist
        state["current_index"] = 0
        state["current_song"] = None
        state["stop_requested"] = False
        state["stations"] = list(station_keys)
        state["queue"] = []

    started = await begin_playback(ctx.guild.id)
    if not started:
        await bot_message(ctx, "❌ Could not start audio playback. Check FFmpeg/FFprobe.")
        return

    fade_text = (
        f" • {CROSSFADE_SECONDS:g}s crossfade"
        if CROSSFADE_ENABLED and CROSSFADE_SECONDS > 0
        else ""
    )

    await bot_message(
        ctx,
        f"📻 **{mode_name}** is ON in **{voice_client.channel.name}** — "
        f"**{len(playlist)} songs** loaded{fade_text}.",
    )

    log(
        f"Guild {ctx.guild.id}: {ctx.author} started {mode_name} "
        f"in '{voice_client.channel.name}'."
    )


# ============================================================
# EVENTS
# ============================================================

@bot.event
async def on_ready():
    global panel_registered, panel_task
    if not panel_registered:
        load_guild_settings()
        bot.add_view(DashboardView())
        panel_registered = True
    if panel_task is None or panel_task.done():
        panel_task = asyncio.create_task(dashboard_loop())

    log(f"Logged in as {bot.user} (ID: {bot.user.id})")
    log(f"Configured display name: {RADIO_NAME}")
    log(f"Maximum simultaneous voice instances: {MAX_VOICE_INSTANCES}")
    log(
        f"Crossfade: {'enabled' if CROSSFADE_ENABLED else 'disabled'} "
        f"({CROSSFADE_SECONDS:g}s)"
    )
    log("Configured stations:")

    for key, station in STATIONS.items():
        log(f"  {key}: {station['name']} -> {station['folder']}")

    log("Registered commands:")
    for command in sorted(bot.commands, key=lambda cmd: cmd.name):
        log(f"  !{command.name}")

    log(f"{RADIO_NAME} is ready.")


@bot.event
async def on_voice_state_update(member, before, after):
    if member.bot or member.guild is None:
        return

    voice_client = member.guild.voice_client
    if voice_client is None or not voice_client.is_connected():
        return

    channel = voice_client.channel
    humans = [person for person in channel.members if not person.bot]
    if humans:
        return

    guild_id = member.guild.id
    log(
        f"Guild {guild_id}: '{channel.name}' is empty. "
        f"Waiting {EMPTY_CHANNEL_TIMEOUT} seconds."
    )

    await asyncio.sleep(EMPTY_CHANNEL_TIMEOUT)

    voice_client = member.guild.voice_client
    if voice_client is None or not voice_client.is_connected():
        return

    channel = voice_client.channel
    humans = [person for person in channel.members if not person.bot]
    if humans:
        return

    state = get_state(guild_id)
    state["stop_requested"] = True
    state["current_song"] = None

    if voice_client.is_playing() or voice_client.is_paused():
        voice_client.stop()

    log(f"Guild {guild_id}: no listeners returned; disconnecting.")
    await voice_client.disconnect()


@bot.event
async def on_command_completion(ctx):
    try:
        await asyncio.sleep(2)
        await ctx.message.delete()
    except discord.Forbidden:
        log("Could not delete command message: missing Manage Messages permission.")
    except discord.NotFound:
        pass
    except Exception as error:
        log(f"Could not delete command message: {error}")


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        return
    if isinstance(error, commands.CheckFailure):
        await bot_message(ctx, "❌ " + (str(error) or "You do not have permission to use that command."))
        return

    if isinstance(error, commands.MissingRequiredArgument):
        await bot_message(
            ctx,
            "❌ That command is missing required information. Try `!radiohelp`.",
        )
        return

    if isinstance(error, commands.CommandInvokeError):
        log(f"Command error from {ctx.author}: {error.original}")
        await bot_message(ctx, "⚠️ Command failed. Check the bot console for details.")
        return

    log(f"Unhandled command error: {error}")


# ============================================================
# SERVER SETUP COMMANDS
# ============================================================

@bot.command(name="setchannel")
@commands.has_permissions(manage_guild=True)
async def setchannel(ctx):
    if ctx.guild is None:
        return

    settings = get_guild_settings(ctx.guild.id)
    if settings.get("panel_message_id"):
        try:
            await publish_dashboard(ctx.guild, ctx.channel, move=True)
        except discord.HTTPException:
            await ctx.send("Could not move the radio panel. Check channel permissions.", silent=True, delete_after=30)
            return
    settings["bot_channel_id"] = ctx.channel.id
    save_guild_settings()

    await ctx.send(
        f"📻 This channel is now the {RADIO_NAME} control channel.",
        silent=True,
        delete_after=30,
    )


@bot.command(name="clearchannel")
@commands.has_permissions(manage_guild=True)
async def clearchannel(ctx):
    if ctx.guild is None:
        return

    settings = get_guild_settings(ctx.guild.id)
    settings["bot_channel_id"] = None
    save_guild_settings()

    await ctx.send(
        "📻 Dedicated radio control channel cleared.",
        silent=True,
        delete_after=30,
    )


# ============================================================
# STATION COMMANDS
# ============================================================

@bot.command(name="stations")
async def stations(ctx):
    lines = [f"📻 **{RADIO_NAME} Stations**", ""]

    for key, station in STATIONS.items():
        count = len(songs_in_station(key))
        lines.append(f"`!radio {key}` — **{station['name']}** ({count} songs)")

    if len(STATIONS) >= 2:
        lines.extend([
            "",
            "🔀 **Station mixing**",
            "`!radio` — select one or more stations, or use Mix All",
        ])

    await bot_message(ctx, "\n".join(lines))


@bot.command(name="radio")
async def radio(ctx, station: str = None):
    if station is None:
        await show_dashboard(ctx)
        return
    station = station.lower()

    if station not in STATIONS:
        await bot_message(
            ctx,
            "❌ Unknown station. Use `!stations` to see the available choices.",
        )
        return

    try:
        require_radio_voice(ctx.guild, ctx.author, connected=False)
    except ValueError as error:
        await bot_message(ctx, str(error))
        return
    await start_radio(ctx, [station], station_display_name(station))


@bot.command(name="mix")
async def mix(ctx, *stations_requested):
    """Legacy shortcut: open the unified station menu instead of parsing keys."""
    if not STATIONS:
        await bot_message(ctx, "No stations are configured.")
        return
    await send_menu(ctx, StationView(ctx))


# ============================================================
# QUEUE COMMANDS
# ============================================================

@bot.command(name="next")
async def play_next_requested(ctx, *, song: str = ""):
    """Browse or search for a priority song request."""
    await open_song_menu(ctx, song, priority=True)


@bot.command(name="request")
async def request_song(ctx, *, song: str = ""):
    """Browse or search for a normal song request."""
    await open_song_menu(ctx, song)


@bot.command(name="tracks")
async def tracks(ctx, station: str = None):
    """Browse a station, or the entire music library."""
    await open_song_menu(ctx, station=station, browse=True)


@bot.command(name="queue")
async def show_queue(ctx):
    if ctx.guild is None:
        return

    state = get_state(ctx.guild.id)
    with state["lock"]:
        queued = list(state["queue"])
        source = state.get("audio_source")
        transitioning_to = source.next_path if source and source.next_source else None

    lines = ["🎶 **Upcoming Queue**"]

    if transitioning_to:
        lines.append(f"Crossfading next: **{song_title(transitioning_to)}**")

    if not queued:
        lines.append("No requested songs are queued. Random station playback will continue.")
    else:
        for index, filepath in enumerate(queued[:10], start=1):
            lines.append(f"`{index}.` {song_title(filepath)}")
        if len(queued) > 10:
            lines.append(f"…and {len(queued) - 10} more")

    await bot_message(ctx, "\n".join(lines))


@bot.command(name="remove")
async def remove_from_queue(ctx, position: int):
    if ctx.guild is None:
        return

    state = get_state(ctx.guild.id)
    with state["lock"]:
        if position < 1 or position > len(state["queue"]):
            removed = None
        else:
            removed = state["queue"].pop(position - 1)

    if removed is None:
        await bot_message(ctx, "❌ That queue position doesn't exist. Use `!queue` first.")
    else:
        await bot_message(ctx, f"🗑️ Removed **{song_title(removed)}** from the queue.")


@bot.command(name="clearqueue")
async def clear_queue(ctx):
    if ctx.guild is None:
        return

    state = get_state(ctx.guild.id)
    with state["lock"]:
        count = len(state["queue"])
        state["queue"].clear()

    await bot_message(ctx, f"🧹 Cleared **{count}** requested song(s) from the queue.")


# ============================================================
# PLAYBACK COMMANDS
# ============================================================

@bot.command(name="join")
async def join(ctx):
    voice_client = await ensure_voice_connection(ctx)
    if voice_client:
        await bot_message(ctx, f"🔊 Joined **{voice_client.channel.name}**")


@bot.command(name="leave")
async def leave(ctx):
    if ctx.guild is None or ctx.guild.voice_client is None:
        await bot_message(ctx, "❌ I'm not connected to a voice channel.")
        return

    state = get_state(ctx.guild.id)
    state["stop_requested"] = True
    state["current_song"] = None

    voice_client = ctx.guild.voice_client
    if voice_client.is_playing() or voice_client.is_paused():
        voice_client.stop()

    channel_name = voice_client.channel.name
    await voice_client.disconnect()
    await bot_message(ctx, f"👋 Disconnected from **{channel_name}**.")


@bot.command(name="skip")
async def skip(ctx):
    if ctx.guild is None or ctx.guild.voice_client is None:
        await bot_message(ctx, "❌ I'm not connected to voice.")
        return

    voice_client = ctx.guild.voice_client
    state = get_state(ctx.guild.id)
    source = state.get("audio_source")

    if voice_client.is_playing() or voice_client.is_paused():
        if voice_client.is_paused():
            voice_client.resume()
        if source:
            source.request_skip()
            await bot_message(ctx, "⏭️ Skipped.")
        else:
            voice_client.stop()
            await bot_message(ctx, "⏭️ Skipped.")
    else:
        await bot_message(ctx, "❌ Nothing is currently playing.")


@bot.command(name="pause")
async def pause(ctx):
    if ctx.guild and ctx.guild.voice_client and ctx.guild.voice_client.is_playing():
        ctx.guild.voice_client.pause()
        await bot_message(ctx, f"⏸️ {RADIO_NAME} paused.")
    else:
        await bot_message(ctx, "❌ Nothing is playing.")


@bot.command(name="resume")
async def resume(ctx):
    if ctx.guild and ctx.guild.voice_client and ctx.guild.voice_client.is_paused():
        ctx.guild.voice_client.resume()
        await bot_message(ctx, f"▶️ {RADIO_NAME} resumed.")
    else:
        await bot_message(ctx, "❌ Nothing is paused.")


@bot.command(name="stop")
async def stop(ctx):
    if ctx.guild is None or ctx.guild.voice_client is None:
        await bot_message(ctx, "❌ I'm not connected to voice.")
        return

    voice_client = ctx.guild.voice_client
    state = get_state(ctx.guild.id)

    if voice_client.is_playing() or voice_client.is_paused():
        state["stop_requested"] = True
        state["current_song"] = None
        voice_client.stop()
        await bot_message(ctx, f"⏹️ {RADIO_NAME} stopped.")
    else:
        await bot_message(ctx, "❌ Nothing is currently playing.")


@bot.command(name="shuffle")
async def shuffle(ctx):
    if ctx.guild is None:
        return

    state = get_state(ctx.guild.id)
    if not state["stations"]:
        await bot_message(
            ctx,
            "❌ No station is active yet. Start one with `!radio`.",
        )
        return

    voice_client = await ensure_voice_connection(ctx)
    if voice_client is None:
        return

    state["stop_requested"] = True
    if voice_client.is_playing() or voice_client.is_paused():
        voice_client.stop()
        await asyncio.sleep(0.4)

    with state["lock"]:
        state["playlist"] = build_playlist(state["stations"])
        state["current_index"] = 0
        state["current_song"] = None
        state["stop_requested"] = False

    await begin_playback(ctx.guild.id)

    await bot_message(
        ctx,
        f"🔀 **{current_mode_name(state)}** reshuffled — "
        f"**{len(state['playlist'])} songs**.",
    )


@bot.command(name="nowplaying", aliases=["np"])
async def nowplaying(ctx):
    if ctx.guild is None:
        return

    state = get_state(ctx.guild.id)
    current_song = state["current_song"]

    if not current_song:
        await bot_message(ctx, f"📻 {RADIO_NAME} isn't playing anything.")
        return

    filename = os.path.basename(current_song)
    status = "⏸️ Paused" if (
        ctx.guild.voice_client and ctx.guild.voice_client.is_paused()
    ) else "🎵 Playing"

    await bot_message(
        ctx,
        f"📻 **{current_mode_name(state)}**\n{status}: **{Path(filename).stem}**",
    )


@bot.command(name="songs")
async def songs(ctx):
    if ctx.guild is None:
        return

    state = get_state(ctx.guild.id)
    if state["stations"]:
        count = sum(len(songs_in_station(key)) for key in state["stations"])
        await bot_message(
            ctx,
            f"📻 **{current_mode_name(state)}** contains **{count} songs**.",
        )
    else:
        total = sum(len(songs_in_station(key)) for key in STATIONS)
        await bot_message(
            ctx,
            f"📻 {RADIO_NAME} has **{total} total songs** across all stations.",
        )


@bot.command(name="status")
async def status(ctx):
    voice_count = active_voice_instances()

    if ctx.guild:
        state = get_state(ctx.guild.id)
        local_mode = current_mode_name(state)
        voice_name = (
            ctx.guild.voice_client.channel.name
            if ctx.guild.voice_client
            else "Not connected"
        )
        queue_count = len(state["queue"])
    else:
        local_mode = "N/A"
        voice_name = "N/A"
        queue_count = 0

    await bot_message(
        ctx,
        f"📻 **{RADIO_NAME} Status**\n"
        f"Server station: **{local_mode}**\n"
        f"Voice channel: **{voice_name}**\n"
        f"Requested queue: **{queue_count}**\n"
        f"Active voice instances: **{voice_count}/{MAX_VOICE_INSTANCES}**",
    )


# ============================================================
# OWNER COMMANDS
# ============================================================

shutdown_requested = asyncio.Event()


def request_shutdown(code=0):
    global EXIT_CODE
    EXIT_CODE = code
    shutdown_requested.set()


@bot.command(name="restart")
async def restart(ctx):
    if ctx.author.id != OWNER_ID:
        await bot_message(ctx, f"❌ You are not authorized to restart {RADIO_NAME}.")
        return
    await bot_message(ctx, f"🔄 **Restarting {RADIO_NAME}...**")
    log(f"Restart requested by {ctx.author}.")
    asyncio.get_running_loop().call_later(0.25, request_shutdown, 2)


@bot.command(name="shutdown")
async def shutdown(ctx):
    if ctx.author.id != OWNER_ID:
        await bot_message(ctx, f"❌ You are not authorized to shut down {RADIO_NAME}.")
        return
    await bot_message(ctx, f"🛑 **{RADIO_NAME} shutting down...**")
    log(f"Shutdown requested by {ctx.author}.")
    asyncio.get_running_loop().call_later(0.25, request_shutdown, 0)


# ============================================================
# HELP
# ============================================================

@bot.command(name="radiohelp")
async def radiohelp(ctx):
    station_examples = "\n".join(
        f"`!radio {key}` — {station['name']}"
        for key, station in STATIONS.items()
    )

    message = f"""
📻 **{RADIO_NAME} Commands**
Use `!radio` to open the shared control panel. All commands below are optional shortcuts.

**Stations**
`!stations` — show available stations
`!radio` — open the shared radio control panel
{station_examples}

**Requests / Queue**
`!tracks [station]` — browse songs
`!request [song name]` — search and append a request
`!next [song name]` — search and prioritize a request
`!queue` — show requested upcoming songs
`!remove 2` — remove queue item #2
`!clearqueue` — clear requested songs

**Playback**
`!skip` `!pause` `!resume` `!stop` `!shuffle`
`!np` — show the current song
`!songs` — show song count
`!leave` — disconnect from voice
`!status` — show current radio status

**Server Setup**
`!setchannel` — use the current text channel for radio controls/status
`!clearchannel` — clear the dedicated control-channel setting

**Owner**
`!restart`
`!shutdown`

🎚️ Crossfade: **{'On' if CROSSFADE_ENABLED else 'Off'}** ({CROSSFADE_SECONDS:g}s)
💡 Join the voice channel you want music in before using `!radio`.
"""

    await bot_message(ctx, message)


# ============================================================
# INTERACTIVE PREFIX COMMAND MENUS
# ============================================================

QUEUE_LIMIT = 100
MENU_TIMEOUT = 120
PAGE_SIZE = 25


def safe_title(value):
    return discord.utils.escape_mentions(discord.utils.escape_markdown(str(value)))


class MenuContext:
    """Reuse the existing playback functions from a component interaction."""
    def __init__(self, interaction):
        self.interaction = interaction
        self.guild = interaction.guild
        self.author = interaction.user
        self.channel = interaction.channel


async def menu_reply(interaction, message):
    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True)
    else:
        await interaction.response.send_message(message, ephemeral=True)


def require_radio_voice(guild, member, *, connected=True, playing=False):
    if guild is None:
        raise ValueError("Use radio commands inside a Discord server.")
    channel = getattr(getattr(member, "voice", None), "channel", None)
    if not isinstance(channel, discord.VoiceChannel):
        raise ValueError("Join a regular voice channel first.")
    voice = guild.voice_client
    if voice and voice.is_connected():
        if voice.channel != channel:
            raise ValueError("Join the radio's current voice channel first.")
        if playing and not (voice.is_playing() or voice.is_paused()):
            raise ValueError("Start a station or mix before requesting songs.")
        return voice
    if connected or playing:
        raise ValueError("Start playback with !radio first.")
    return None


@bot.check
async def protect_prefix_controls(ctx):
    name = ctx.command.name
    starting = {"mix", "join", "shuffle"}
    controlling = {"next", "request", "remove", "clearqueue", "skip", "pause", "resume", "stop", "leave"}
    if name in starting or name in controlling:
        try:
            require_radio_voice(ctx.guild, ctx.author, connected=name in controlling,
                                playing=name in {"next", "request"})
        except ValueError as error:
            raise commands.CheckFailure(str(error)) from error
    return True


def enqueue_track(guild_id, filepath, *, priority=False):
    state = get_state(guild_id)
    with state["lock"]:
        if len(state["queue"]) >= QUEUE_LIMIT:
            raise ValueError(f"The request queue is full ({QUEUE_LIMIT} songs).")
        if priority:
            state["queue"].insert(0, filepath)
            position = 1
        else:
            state["queue"].append(filepath)
            position = len(state["queue"])
        source = state.get("audio_source")
        transitioning = bool(source and source.next_source is not None)
        return position, transitioning


def station_options(selected=None, *, all_option=False):
    options = []
    if all_option:
        options.append(discord.SelectOption(label="All stations", value="all", default=selected is None))
    # Configuration currently supports up to five stations. Use short index values
    # to avoid Discord's value length limit and clashes with a station named 'all'.
    for i, (key, station) in enumerate(STATIONS.items()):
        options.append(discord.SelectOption(label=str(station["name"])[:100], value=str(i),
                                            default=selected == key))
    return options


class RadioMenu(discord.ui.View):
    def __init__(self, ctx):
        super().__init__(timeout=MENU_TIMEOUT)
        self.owner_id = ctx.author.id
        self.guild_id = ctx.guild.id
        self.message = None
        self.busy = False

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id or interaction.guild_id != self.guild_id:
            await menu_reply(interaction, "This menu belongs to another listener. Open your own with !request or !radio.")
            return False
        if self.busy:
            await menu_reply(interaction, "This menu is processing a selection.")
            return False
        return True

    async def on_timeout(self):
        self.stop()
        if self.message:
            try:
                await self.message.delete()
            except discord.HTTPException:
                pass

    async def close_menu(self):
        self.stop()
        if self.message:
            try:
                await self.message.delete()
            except discord.HTTPException:
                pass

    async def on_error(self, interaction, error, item):
        self.busy = False
        log(f"Radio menu error: {error!r}")
        await menu_reply(interaction, "❌ The menu could not complete that action. Try again.")


class StationView(RadioMenu):
    """One menu for single stations, custom mixes and all-station mixes."""
    def __init__(self, ctx):
        super().__init__(ctx)
        self.selected = [key for key in get_state(self.guild_id)['stations'] if key in STATIONS]
        self.rebuild()

    def rebuild(self):
        self.clear_items()
        self.choice = discord.ui.Select(
            row=0, placeholder="Choose one or more stations",
            options=[discord.SelectOption(
                label=str(station_display_name(key))[:100], value=str(i),
                description=f"{len(songs_in_station(key))} songs",
                default=key in self.selected,
            ) for i, key in enumerate(STATIONS)],
            min_values=0, max_values=len(STATIONS),
        )
        self.choice.callback = self.choose
        self.add_item(self.choice)
        self.add_button("Start Mix" if len(self.selected) > 1 else "Start Radio",
                        self.start, style=discord.ButtonStyle.success,
                        disabled=not self.selected)
        self.add_button("Mix All", self.select_all,
                        disabled=len(STATIONS) < 2 or len(self.selected) == len(STATIONS))
        self.add_button("Clear Selection", self.clear_selection, disabled=not self.selected)
        self.add_button("Cancel", self.cancel, style=discord.ButtonStyle.danger)

    def add_button(self, label, callback, *, style=discord.ButtonStyle.secondary, disabled=False):
        button = discord.ui.Button(label=label, row=1, style=style, disabled=disabled)
        button.callback = callback
        self.add_item(button)

    def content(self):
        names = " + ".join(safe_title(station_display_name(key)) for key in self.selected)
        count = sum(len(songs_in_station(key)) for key in self.selected)
        mode = "Custom mix" if len(self.selected) > 1 else "Single station"
        if len(self.selected) > 1 and len(self.selected) == len(STATIONS):
            mode = "All stations mix"
        selection = (f"**{mode}:** {names}\n**Songs available:** {count}"
                     if self.selected else "No stations selected yet.")
        return (f"📻 **{safe_title(RADIO_NAME)} — Tune in**\n"
                "Select one or more stations, or press **Mix All**. "
                "Press **Start Radio / Start Mix** to confirm.\n\n"
                f"{selection}\n\n"
                "Changing stations restarts the rotation and clears pending song requests.")

    async def redraw(self, interaction):
        self.rebuild()
        await interaction.response.edit_message(content=self.content(), view=self)

    async def choose(self, interaction):
        keys = list(STATIONS)
        self.selected = [keys[int(value)] for value in self.choice.values]
        await self.redraw(interaction)

    async def select_all(self, interaction):
        self.selected = list(STATIONS)
        await self.redraw(interaction)

    async def clear_selection(self, interaction):
        self.selected = []
        await self.redraw(interaction)

    async def cancel(self, interaction):
        self.busy = True
        await interaction.response.defer()
        await self.close_menu()

    async def start(self, interaction):
        if self.busy:
            await menu_reply(interaction, "This menu is processing a selection.")
            return
        keys = list(self.selected)
        if not keys:
            await menu_reply(interaction, "Choose at least one station first.")
            return
        try:
            require_radio_voice(interaction.guild, interaction.user, connected=False)
            if not any(songs_in_station(key) for key in keys):
                raise ValueError("The selected stations contain no supported music files.")
        except ValueError as error:
            await menu_reply(interaction, f"❌ {error}")
            return
        self.busy = True
        mode = " + ".join(station_display_name(key) for key in keys)
        if len(keys) > 1:
            mode = "Mix: " + mode
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            await start_radio(MenuContext(interaction), keys, mode)
            await refresh_dashboard(interaction.guild)
        finally:
            await self.close_menu()


class SongSearchModal(discord.ui.Modal, title="Search radio songs"):
    query = discord.ui.TextInput(label="Song title or filename", required=False, max_length=100,
                                 placeholder="Leave blank to show every song")

    def __init__(self, view):
        super().__init__(timeout=MENU_TIMEOUT)
        self.menu = view
        self.query.default = view.query[:100]

    async def on_submit(self, interaction):
        menu = self.menu
        if menu.is_finished() or not await menu.interaction_check(interaction):
            if not interaction.response.is_done():
                await menu_reply(interaction, "This menu expired. Open Request Song on the radio panel.")
            return
        menu.query = str(self.query.value).strip()
        menu.page = 0
        menu.selected = None
        menu.rebuild()
        await interaction.response.edit_message(content=menu.content(), view=menu)


class SongView(RadioMenu):
    def __init__(self, ctx, *, station=None, query="", priority=False):
        super().__init__(ctx)
        self.station = station
        self.query = query
        self.priority = priority
        self.page = 0
        self.selected = None
        self.rebuild()

    def rebuild(self):
        self.clear_items()
        self.matches = search_library(self.station, self.query)
        self.pages = max(1, (len(self.matches) + PAGE_SIZE - 1) // PAGE_SIZE)
        self.page = max(0, min(self.page, self.pages - 1))
        self.visible = self.matches[self.page * PAGE_SIZE:(self.page + 1) * PAGE_SIZE]
        if self.selected not in self.visible:
            self.selected = None
        self.station_select = discord.ui.Select(row=0, placeholder="Filter by station",
                                                options=station_options(self.station, all_option=True))
        self.station_select.callback = self.change_station
        self.add_item(self.station_select)
        if self.visible:
            options = [discord.SelectOption(label=song_title(path)[:100], value=str(i),
                                            description=(station_display_name(key) + " • " + Path(path).suffix)[:100],
                                            default=(key, path) == self.selected)
                       for i, (key, path) in enumerate(self.visible)]
            self.song_select = discord.ui.Select(row=1, placeholder="Choose a song", options=options)
            self.song_select.callback = self.choose_song
            self.add_item(self.song_select)
        self.add_button("Previous", self.previous, row=2, disabled=self.page == 0)
        self.add_button("Next page", self.next_page, row=2, disabled=self.page + 1 >= self.pages)
        self.add_button("Search", self.search, row=2)
        self.add_button("Reset", self.reset, row=2)
        self.add_button("Add to queue", self.add_queue, row=3, disabled=self.selected is None,
                        style=discord.ButtonStyle.secondary if self.priority else discord.ButtonStyle.primary)
        self.add_button("Play next", self.add_next, row=3, disabled=self.selected is None,
                        style=discord.ButtonStyle.primary if self.priority else discord.ButtonStyle.secondary)
        self.add_button("Close", self.cancel, row=3)

    def add_button(self, label, callback, *, row, disabled=False, style=discord.ButtonStyle.secondary):
        button = discord.ui.Button(label=label, row=row, disabled=disabled, style=style)
        button.callback = callback
        self.add_item(button)

    def content(self):
        station = station_display_name(self.station) if self.station else "All stations"
        title = "Play Next" if self.priority else "Song Library"
        search = safe_title(self.query)[:150] or "All songs"
        selected = (f"\nSelected: **{safe_title(song_title(self.selected[1]))[:150]}**"
                    if self.selected else "\nChoose a song from the dropdown.")
        return (f"🎶 **{safe_title(RADIO_NAME)} — {title}**\n"
                f"Station: **{safe_title(station)}** | Search: **{search}**\n"
                f"{len(self.matches)} matching songs • Page {self.page + 1}/{self.pages}"
                + (selected if self.matches else "\nNo matches. Change your search or station."))

    async def redraw(self, interaction):
        self.rebuild()
        await interaction.response.edit_message(content=self.content(), view=self)

    async def change_station(self, interaction):
        value = self.station_select.values[0]
        self.station = None if value == "all" else list(STATIONS)[int(value)]
        self.page = 0
        self.selected = None
        await self.redraw(interaction)

    async def choose_song(self, interaction):
        self.selected = self.visible[int(self.song_select.values[0])]
        await self.redraw(interaction)

    async def previous(self, interaction):
        self.page -= 1
        self.selected = None
        await self.redraw(interaction)

    async def next_page(self, interaction):
        self.page += 1
        self.selected = None
        await self.redraw(interaction)

    async def search(self, interaction):
        await interaction.response.send_modal(SongSearchModal(self))

    async def reset(self, interaction):
        self.query = ""
        self.page = 0
        self.selected = None
        await self.redraw(interaction)

    async def add_queue(self, interaction):
        await self.submit(interaction, priority=False)

    async def add_next(self, interaction):
        await self.submit(interaction, priority=True)

    async def submit(self, interaction, *, priority):
        if self.selected is None:
            await menu_reply(interaction, "Choose a song first.")
            return
        try:
            require_radio_voice(interaction.guild, interaction.user, playing=True)
            key, path = self.selected
            if path not in songs_in_station(key):
                raise ValueError("That track was removed. Refresh the library and try again.")
            position, transitioning = enqueue_track(self.guild_id, path, priority=priority)
        except ValueError as error:
            await menu_reply(interaction, f"❌ {error}")
            return
        self.busy = True
        action = "Play Next" if priority else f"queue position {position}"
        note = " A prepared crossfade will play before pending requests." if transitioning else ""
        try:
            await menu_reply(interaction, f"🎶 **{safe_title(song_title(path))[:150]}** added to {action}.{note}")
            await refresh_dashboard(interaction.guild)
        finally:
            await self.close_menu()

    async def cancel(self, interaction):
        self.busy = True
        await interaction.response.defer()
        await self.close_menu()


async def send_menu(ctx, view):
    # A prefix invocation is a regular message. The menu is public but only the
    # invoking listener can use it; confirmations from buttons are private.
    channel = await get_bot_text_channel(ctx)
    view.message = await channel.send(view.content(), view=view, silent=True)


async def open_song_menu(ctx, query="", *, station=None, priority=False, browse=False):
    if ctx.guild is None:
        await bot_message(ctx, "Use this command inside a Discord server.")
        return
    if not STATIONS:
        await bot_message(ctx, "No stations are configured.")
        return
    if station is not None:
        station = station.lower()
        if station not in STATIONS:
            await bot_message(ctx, "Unknown station. Use !stations to see the available choices.")
            return
    if not browse:
        try:
            require_radio_voice(ctx.guild, ctx.author, playing=True)
        except ValueError as error:
            await bot_message(ctx, f"❌ {error}")
            return
    await send_menu(ctx, SongView(ctx, station=station, query=query, priority=priority))


# ============================================================
# SHARED RADIO DASHBOARD (PREFIX COMMANDS ONLY)
# ============================================================

PANEL_REFRESH_SECONDS = 15
panel_locks = {}
panel_cache = {}
panel_task = None
panel_registered = False


def panel_lock(guild_id):
    return panel_locks.setdefault(guild_id, asyncio.Lock())


def panel_embed(guild):
    state = get_state(guild.id)
    voice = guild.voice_client
    connected = bool(voice and voice.is_connected())
    paused = connected and voice.is_paused()
    playing = connected and voice.is_playing()
    with state['lock']:
        current = state['current_song'] if paused or playing else None
        mode = current_mode_name(state)
        queued = list(state['queue'])
        source = state.get('audio_source')
        transition = source.next_path if source and (playing or paused) else None
        count = len(state['playlist'])
    status = 'Paused' if paused else 'On air' if playing else 'Ready / stopped' if connected else 'Offline'
    embed = discord.Embed(title=f'📻 {RADIO_NAME}'[:256],
                          description='Choose your stations, request a song or control playback below.',
                          color=0x8254C7)
    embed.add_field(name='Status', value=status, inline=True)
    embed.add_field(name='Voice channel', value=safe_title(voice.channel.name)[:200] if connected else 'Not connected', inline=True)
    embed.add_field(name='Now playing', value=safe_title(song_title(current))[:250] if current else 'Nothing playing', inline=False)
    embed.add_field(name='Station / Mix', value=safe_title(mode)[:500], inline=False)
    upcoming = []
    if transition:
        upcoming.append('Prepared: ' + safe_title(song_title(transition))[:120])
    upcoming.extend(f'{i}. {safe_title(song_title(path))[:100]}' for i, path in enumerate(queued[:5], 1))
    if len(queued) > 5:
        upcoming.append(f'… and {len(queued)-5} more')
    embed.add_field(name=f'Requests ({len(queued)})', value='\n'.join(upcoming) or 'No requests — station rotation continues when playing.', inline=False)
    embed.set_footer(text=f'{count} tracks in rotation • Crossfade: {CROSSFADE_SECONDS:g}s' if CROSSFADE_ENABLED else f'{count} tracks in rotation • Crossfade off')
    return embed


def panel_message(guild):
    settings = get_guild_settings(guild.id)
    channel = guild.get_channel(settings.get('panel_channel_id') or 0)
    message_id = settings.get('panel_message_id')
    if channel and message_id and hasattr(channel, 'get_partial_message'):
        return channel.get_partial_message(message_id)
    return None


async def refresh_dashboard(guild, *, force=False):
    async with panel_lock(guild.id):
        message = panel_message(guild)
        if not message:
            return False
        embed = panel_embed(guild)
        signature = (message.id, embed.to_dict())
        if not force and panel_cache.get(guild.id) == signature:
            return True
        try:
            await message.edit(embed=embed, view=DashboardView())
            panel_cache[guild.id] = signature
            return True
        except discord.NotFound:
            settings = get_guild_settings(guild.id)
            settings.pop('panel_message_id', None)
            settings.pop('panel_channel_id', None)
            panel_cache.pop(guild.id, None)
            save_guild_settings()
        except discord.HTTPException as error:
            log(f'Guild {guild.id}: dashboard refresh failed: {error}')
        return False


async def publish_dashboard(guild, channel, *, move=False):
    async with panel_lock(guild.id):
        old = panel_message(guild)
        if old and (not move or old.channel.id == channel.id):
            try:
                existing = await old.channel.fetch_message(old.id)
                return existing
            except discord.NotFound:
                old = None
        # Publish before deleting old panel, so permission errors do not lose it.
        embed = panel_embed(guild)
        message = await channel.send(embed=embed, view=DashboardView(), silent=True)
        settings = get_guild_settings(guild.id)
        settings['panel_channel_id'] = channel.id
        settings['panel_message_id'] = message.id
        if move:
            settings['bot_channel_id'] = channel.id
        save_guild_settings()
        panel_cache[guild.id] = (message.id, embed.to_dict())
        if old:
            try:
                await old.delete()
            except discord.HTTPException:
                pass  # Stale panels are rejected by the interaction check.
        return message


async def dashboard_loop():
    while not bot.is_closed():
        await bot.wait_until_ready()
        for guild in list(bot.guilds):
            if not get_guild_settings(guild.id).get('panel_message_id'):
                continue
            try:
                await refresh_dashboard(guild)
            except Exception as error:
                log(f'Guild {guild.id}: dashboard update failed: {error!r}')
        await asyncio.sleep(PANEL_REFRESH_SECONDS)


async def show_dashboard(ctx):
    if ctx.guild is None:
        await bot_message(ctx, 'Use !radio inside a Discord server.')
        return
    channel = await get_bot_text_channel(ctx)
    try:
        message = await publish_dashboard(ctx.guild, channel)
        await refresh_dashboard(ctx.guild, force=True)
        if message.channel.id != ctx.channel.id or message.id < ctx.message.id:
            await ctx.channel.send(f'📻 Open the [radio control panel]({message.jump_url}).', silent=True, delete_after=30)
    except discord.Forbidden:
        await ctx.channel.send('I need permission to send messages, embed links and read message history in the radio channel.', silent=True, delete_after=30)


async def private_menu(interaction, view):
    await interaction.response.send_message(view.content(), view=view, ephemeral=True)
    view.message = await interaction.original_response()


class QueueView(RadioMenu):
    """Private, paginated queue editor. Refuse stale removals if playback advanced."""
    PAGE = 10

    def __init__(self, ctx):
        super().__init__(ctx)
        self.page = 0
        self.selected = None
        self.confirm_clear = False
        self.rebuild()

    def rebuild(self):
        self.clear_items()
        state = get_state(self.guild_id)
        with state['lock']:
            self.snapshot = tuple(state['queue'])
            source = state.get('audio_source')
            self.transition = source.next_path if source else None
        self.pages = max(1, (len(self.snapshot) + self.PAGE - 1)//self.PAGE)
        self.page = min(max(0, self.page), self.pages-1)
        start = self.page * self.PAGE
        visible = self.snapshot[start:start+self.PAGE]
        if visible:
            self.selector = discord.ui.Select(row=0, placeholder='Select a request to remove', options=[
                discord.SelectOption(label=f'{i+1}. {song_title(path)}'[:100], value=str(i), default=self.selected==i)
                for i, path in enumerate(visible, start)])
            self.selector.callback = self.choose
            self.add_item(self.selector)
        self.button('Previous', self.previous, 1, disabled=self.page==0)
        self.button('Next page', self.next_page, 1, disabled=self.page+1>=self.pages)
        self.button('Refresh', self.refresh, 1)
        self.button('Remove selected', self.remove, 2, disabled=self.selected is None, style=discord.ButtonStyle.danger)
        self.button('Confirm clear' if self.confirm_clear else 'Clear queue', self.clear, 2,
                    disabled=not self.snapshot, style=discord.ButtonStyle.danger if self.confirm_clear else discord.ButtonStyle.secondary)
        self.button('Close', self.cancel, 2)

    def button(self, label, callback, row, *, disabled=False, style=discord.ButtonStyle.secondary):
        item = discord.ui.Button(label=label, row=row, disabled=disabled, style=style)
        item.callback = callback
        self.add_item(item)

    def content(self):
        lines = [f'🎶 **Upcoming requests — {len(self.snapshot)} songs**', f'Page {self.page+1}/{self.pages}']
        if self.transition:
            lines.append('Already prepared for crossfade: ' + safe_title(song_title(self.transition))[:120])
        start = self.page*self.PAGE
        lines.extend(f'{i+1}. {safe_title(song_title(path))[:110]}' for i,path in enumerate(self.snapshot[start:start+self.PAGE],start))
        if not self.snapshot:
            lines.append('No pending requests.')
        if self.selected is not None:
            lines.append(f'Selected request #{self.selected+1}.')
        if self.confirm_clear:
            lines.append('Press **Confirm clear** to remove all pending requests. The prepared crossfade is not affected.')
        return '\n'.join(lines)

    async def redraw(self, interaction):
        self.rebuild()
        await interaction.response.edit_message(content=self.content(), view=self)

    async def choose(self, interaction):
        self.selected = int(self.selector.values[0])
        self.confirm_clear = False
        # Keep original snapshot for the remove confirmation, even if the queue advances.
        for item in self.children:
            if isinstance(item, discord.ui.Button) and item.label == 'Remove selected':
                item.disabled = False
            if isinstance(item, discord.ui.Button) and item.label == 'Confirm clear':
                item.label = 'Clear queue'
                item.style = discord.ButtonStyle.secondary
        for option in self.selector.options:
            option.default = int(option.value)==self.selected
        await interaction.response.edit_message(content=self.content(), view=self)

    async def previous(self, interaction):
        self.page -= 1
        await self.refresh(interaction)

    async def next_page(self, interaction):
        self.page += 1
        await self.refresh(interaction)

    async def refresh(self, interaction):
        self.selected = None
        self.confirm_clear = False
        await self.redraw(interaction)

    async def remove(self, interaction):
        try:
            require_radio_voice(interaction.guild, interaction.user)
            state = get_state(self.guild_id)
            with state['lock']:
                if self.selected is None or tuple(state['queue']) != self.snapshot or self.selected >= len(self.snapshot):
                    raise ValueError('The queue changed. Refresh and select the request again.')
                state['queue'].pop(self.selected)
        except ValueError as error:
            await menu_reply(interaction, str(error))
            return
        await self.refresh(interaction)
        await refresh_dashboard(interaction.guild)

    async def clear(self, interaction):
        try:
            require_radio_voice(interaction.guild, interaction.user)
            if not self.confirm_clear:
                self.confirm_clear = True
                self.selected = None
                # Do not refresh the snapshot during confirmation.
                for item in self.children:
                    if isinstance(item, discord.ui.Button) and item.label == 'Clear queue':
                        item.label = 'Confirm clear'
                        item.style = discord.ButtonStyle.danger
                    elif isinstance(item, discord.ui.Button) and item.label == 'Remove selected':
                        item.disabled = True
                await interaction.response.edit_message(content=self.content(), view=self)
                return
            state = get_state(self.guild_id)
            with state['lock']:
                if tuple(state['queue']) != self.snapshot:
                    raise ValueError('The queue changed. Refresh before clearing it.')
                state['queue'].clear()
        except ValueError as error:
            await menu_reply(interaction, str(error))
            return
        await self.refresh(interaction)
        await refresh_dashboard(interaction.guild)

    async def cancel(self, interaction):
        await interaction.response.defer()
        await self.close_menu()


class AdminView(RadioMenu):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.pending = None
        self.admin = ctx.author.guild_permissions.manage_guild
        self.is_owner = ctx.author.id == OWNER_ID
        self.rebuild()

    def rebuild(self):
        self.clear_items()
        if self.admin:
            self.channel_select = discord.ui.ChannelSelect(channel_types=[discord.ChannelType.text], row=0,
                                                           placeholder='Choose a new radio control channel')
            self.channel_select.callback = self.move
            self.add_item(self.channel_select)
            self.button('Clear dedicated channel', self.clear_channel, 1)
        if self.is_owner:
            self.button('Restart bot', self.restart, 2, danger=True)
            self.button('Shut down bot', self.shutdown, 2, danger=True)
            if self.pending:
                self.button('Confirm ' + self.pending, self.confirm, 3, danger=True)
        self.button('Close', self.cancel, 4)

    def button(self, label, callback, row, *, danger=False):
        item = discord.ui.Button(label=label, row=row, style=discord.ButtonStyle.danger if danger else discord.ButtonStyle.secondary)
        item.callback = callback
        self.add_item(item)

    def content(self):
        settings = get_guild_settings(self.guild_id)
        channel = settings.get('bot_channel_id')
        lines = ['⚙️ **Radio settings**', f'Control channel: {f"<# {channel}>".replace(" ", "") if channel else "Not configured"}',
                 f'Crossfade: {CROSSFADE_SECONDS:g}s' if CROSSFADE_ENABLED else 'Crossfade: off',
                 f'Empty channel timeout: {EMPTY_CHANNEL_TIMEOUT}s',
                 f'Voice slots: {active_voice_instances()}/{MAX_VOICE_INSTANCES}',
                 'Playback defaults are configured in your existing setup GUI.']
        if self.pending:
            lines.append(f'Confirm {self.pending} — this affects every server using the bot.')
        return '\n'.join(lines)

    async def move(self, interaction):
        if not interaction.user.guild_permissions.manage_guild:
            await menu_reply(interaction, 'Manage Server permission is required.')
            return
        channel = interaction.guild.get_channel(self.channel_select.values[0].id)
        if not isinstance(channel, discord.TextChannel):
            await menu_reply(interaction, 'Choose a regular text channel.')
            return
        # A server administrator must also be able to see the target channel.
        if not channel.permissions_for(interaction.user).view_channel:
            await menu_reply(interaction, 'You cannot access that channel.')
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            message = await publish_dashboard(interaction.guild, channel, move=True)
            # If panel was already there, still set the dedicated channel.
            get_guild_settings(self.guild_id)['bot_channel_id'] = channel.id
            save_guild_settings()
            await menu_reply(interaction, f'Radio control channel: {message.jump_url}')
            await self.close_menu()
        except discord.HTTPException:
            await menu_reply(interaction, 'Could not publish there. Check my channel permissions.')

    async def clear_channel(self, interaction):
        if not interaction.user.guild_permissions.manage_guild:
            await menu_reply(interaction, 'Manage Server permission is required.')
            return
        get_guild_settings(self.guild_id)['bot_channel_id'] = None
        save_guild_settings()
        await interaction.response.edit_message(content=self.content(), view=self)

    async def restart(self, interaction):
        await self.ask(interaction, 'restart')

    async def shutdown(self, interaction):
        await self.ask(interaction, 'shutdown')

    async def ask(self, interaction, action):
        if interaction.user.id != OWNER_ID:
            await menu_reply(interaction, 'Only the bot owner can do this.')
            return
        self.pending = action
        self.rebuild()
        await interaction.response.edit_message(content=self.content(), view=self)

    async def confirm(self, interaction):
        if interaction.user.id != OWNER_ID or self.pending not in ('restart', 'shutdown'):
            await menu_reply(interaction, 'Not authorized.')
            return
        self.busy = True
        await interaction.response.defer(ephemeral=True, thinking=True)
        await bot.get_command(self.pending).callback(MenuContext(interaction))

    async def cancel(self, interaction):
        await interaction.response.defer()
        await self.close_menu()


class DashboardView(discord.ui.View):
    """Shared persistent view; authorization uses the clicking member, not the creator."""
    def __init__(self):
        super().__init__(timeout=None)
        items = [
            ('Stations / Mix', 'stations', self.stations, 0, discord.ButtonStyle.primary),
            ('Request Song', 'request', self.request, 0, discord.ButtonStyle.primary),
            ('View Queue', 'queue', self.queue, 0, discord.ButtonStyle.secondary),
            ('Pause / Resume', 'pause', self.pause, 1, discord.ButtonStyle.success),
            ('Skip', 'skip', self.skip, 1, discord.ButtonStyle.secondary),
            ('Stop', 'stop', self.stop_audio, 1, discord.ButtonStyle.danger),
            ('Disconnect', 'leave', self.leave, 1, discord.ButtonStyle.danger),
            ('Join Voice', 'join', self.join, 2, discord.ButtonStyle.secondary),
            ('Reshuffle', 'shuffle', self.shuffle, 2, discord.ButtonStyle.secondary),
            ('Refresh', 'refresh', self.refresh, 2, discord.ButtonStyle.secondary),
            ('Settings', 'settings', self.settings, 2, discord.ButtonStyle.secondary),
        ]
        for label, key, callback, row, style in items:
            item = discord.ui.Button(label=label, custom_id='dnkey:panel:v1:'+key, row=row, style=style)
            item.callback = callback
            self.add_item(item)

    async def interaction_check(self, interaction):
        if not interaction.guild or not interaction.message or get_guild_settings(interaction.guild.id).get('panel_message_id') != interaction.message.id:
            await menu_reply(interaction, 'This panel is no longer active. Use !radio to open the current panel.')
            return False
        return True

    async def on_error(self, interaction, error, item):
        log(f'Dashboard error: {error!r}')
        await menu_reply(interaction, 'Could not complete that action. Check the bot console.')

    async def stations(self, interaction):
        if not STATIONS:
            await menu_reply(interaction, 'No stations configured. Run the setup GUI.')
            return
        await private_menu(interaction, StationView(MenuContext(interaction)))

    async def request(self, interaction):
        if not STATIONS:
            await menu_reply(interaction, 'No stations configured.')
            return
        await private_menu(interaction, SongView(MenuContext(interaction)))

    async def queue(self, interaction):
        await private_menu(interaction, QueueView(MenuContext(interaction)))

    async def playback(self, interaction, command, *, connected=True):
        try:
            require_radio_voice(interaction.guild, interaction.user, connected=connected)
        except ValueError as error:
            await menu_reply(interaction, str(error))
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await bot.get_command(command).callback(MenuContext(interaction))
        await refresh_dashboard(interaction.guild)

    async def pause(self, interaction):
        voice = interaction.guild.voice_client
        await self.playback(interaction, 'resume' if voice and voice.is_paused() else 'pause')

    async def skip(self, interaction):
        await self.playback(interaction, 'skip')

    async def stop_audio(self, interaction):
        await self.playback(interaction, 'stop')

    async def leave(self, interaction):
        await self.playback(interaction, 'leave')

    async def join(self, interaction):
        await self.playback(interaction, 'join', connected=False)

    async def shuffle(self, interaction):
        await self.playback(interaction, 'shuffle', connected=False)

    async def refresh(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        success = await refresh_dashboard(interaction.guild, force=True)
        await menu_reply(interaction, 'Panel refreshed.' if success else 'Could not refresh the panel. Try !radio or check channel permissions.')

    async def settings(self, interaction):
        if not (interaction.user.guild_permissions.manage_guild or interaction.user.id == OWNER_ID):
            await menu_reply(interaction, 'Radio settings require Manage Server permission or bot ownership.')
            return
        await private_menu(interaction, AdminView(MenuContext(interaction)))



# ============================================================
# START BOT
# ============================================================

async def run_radio(stop_event=None):
    """Run one bot session; the desktop supervisor handles intentional restart."""
    global EXIT_CODE
    EXIT_CODE = 0
    discord.utils.setup_logging()
    async with bot:
        runner = asyncio.create_task(bot.start(BOT_TOKEN))
        async def watch_stop():
            while not shutdown_requested.is_set():
                if stop_event is not None and stop_event.is_set():
                    request_shutdown(0)
                    break
                await asyncio.sleep(0.2)
        monitor = asyncio.create_task(watch_stop())
        try:
            done, _ = await asyncio.wait((runner, monitor), return_when=asyncio.FIRST_COMPLETED)
            if runner in done:
                await runner
            else:
                for state in guild_states.values():
                    state["stop_requested"] = True
                for voice_client in list(bot.voice_clients):
                    try:
                        voice_client.stop()
                        await asyncio.wait_for(voice_client.disconnect(force=True), timeout=5)
                    except Exception as error:
                        log(f"Voice cleanup: {error}")
                if panel_task is not None:
                    panel_task.cancel()
                    await asyncio.gather(panel_task, return_exceptions=True)
                await bot.close()
                if not runner.done():
                    runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
    return EXIT_CODE


def main(stop_event=None):
    code = 1
    try:
        code = asyncio.run(run_radio(stop_event))
    except discord.PrivilegedIntentsRequired:
        log("Enable Message Content Intent in Discord Developer Portal > Bot, then restart.")
        code = 10
    except discord.LoginFailure:
        log("Discord rejected the bot token. Check Configure.")
        code = 11
    except KeyboardInterrupt:
        code = 0
    except Exception:
        import traceback
        traceback.print_exc()
    finally:
        log(f"{RADIO_NAME} exiting with code {code}.")
    return code


if __name__ == "__main__":
    sys.exit(main())
