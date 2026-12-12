"""In-process playback service. No Discord imports, UI messages, or credentials.

Adapters supply trusted guild/member objects. This is not a remote API or an
identity provider. Mutations run on one event loop; queue consumption by the
PCM thread uses the existing per-state RLock. Voice transport/idle lifecycle
remains owned by VoiceManager.
"""
import asyncio
import random
from contextlib import asynccontextmanager
from dataclasses import dataclass

from voice_manager import VoiceRequestError


class PlaybackError(ValueError):
    """Expected, user-displayable control rejection."""


@dataclass(frozen=True)
class PlaybackSnapshot:
    mode: str
    stations: tuple
    current_song: str | None
    queue: tuple
    prepared_track: str | None
    playlist_count: int
    connected: bool
    playing: bool
    paused: bool
    channel_name: str | None


@dataclass(frozen=True)
class StartResult:
    mode: str
    channel_name: str
    track_count: int


class PlaybackController:
    def __init__(self, *, get_state, library, voice_manager, source_factory,
                 prefetch, is_voice_channel, log, queue_limit=100,
                 stop_delay=0.4, stop_timeout=3.0):
        self.get_state = get_state
        self.library = library
        self.voice_manager = voice_manager
        self.source_factory = source_factory
        self.prefetch = prefetch
        self.is_voice_channel = is_voice_channel
        self.log = log
        self.queue_limit = queue_limit
        self.stop_delay = stop_delay
        self.stop_timeout = stop_timeout
        self._locks = {}
        self._requests = set()
        self._closing = False

    @asynccontextmanager
    async def _operation(self, guild):
        if guild is None:
            raise PlaybackError('Use radio commands inside a Discord server.')
        if self._closing or self.voice_manager.closing:
            raise PlaybackError('The radio is shutting down.')
        task = asyncio.current_task()
        self._requests.add(task)
        try:
            async with self._locks.setdefault(guild.id, asyncio.Lock()):
                if self._closing or self.voice_manager.closing:
                    raise PlaybackError('The radio is shutting down.')
                yield
        finally:
            self._requests.discard(task)

    async def close(self):
        self._closing = True
        tasks = [task for task in self._requests if task is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def require_voice(self, guild, member, *, connected=True, playing=False):
        if guild is None:
            raise PlaybackError('Use radio commands inside a Discord server.')
        channel = getattr(getattr(member, 'voice', None), 'channel', None)
        if not self.is_voice_channel(channel):
            raise PlaybackError('Join a regular voice channel first.')
        voice = guild.voice_client
        if voice and voice.is_connected():
            if voice.channel != channel:
                raise PlaybackError("Join the radio's current voice channel first.")
            if playing and not (voice.is_playing() or voice.is_paused()):
                raise PlaybackError('Start a station or mix before requesting songs.')
            return voice
        if connected or playing:
            raise PlaybackError('Start playback with !radio first.')
        return None

    def mode_name(self, state):
        with state['lock']:
            keys = tuple(state['stations'])
        names = [self.library.station_display_name(key) for key in keys]
        return 'None' if not names else names[0] if len(names) == 1 else 'Mix: ' + ' + '.join(names)

    def snapshot(self, guild):
        voice = guild.voice_client
        connected = bool(voice and voice.is_connected())
        playing = bool(connected and voice.is_playing())
        paused = bool(connected and voice.is_paused())
        state = self.get_state(guild.id)
        with state['lock']:
            source = state.get('audio_source')
            return PlaybackSnapshot(self.mode_name(state), tuple(state['stations']),
                state['current_song'] if playing or paused else None,
                tuple(state['queue']),
                source.next_path if source and source.next_source is not None else None,
                len(state['playlist']), connected, playing, paused,
                voice.channel.name if connected and voice.channel else None)

    def pop_next_track(self, guild_id):
        # Called from PCM thread; never acquire the event-loop operation lock.
        state = self.get_state(guild_id)
        with state['lock']:
            if state['queue']:
                filepath = state['queue'].pop(0)
            elif not state['playlist']:
                return None
            else:
                if state['current_index'] >= len(state['playlist']):
                    random.shuffle(state['playlist'])
                    if len(state['playlist']) > 1 and state['playlist'][0] == state['current_song']:
                        state['playlist'][0], state['playlist'][1] = state['playlist'][1], state['playlist'][0]
                    self.log(f'Guild {guild_id}: playlist reshuffled.')
                    state['current_index'] = 0
                filepath = state['playlist'][state['current_index']]
                state['current_index'] += 1
            index = state['current_index']
            upcoming = state['queue'][:3] + state['playlist'][index:index+3]
        self.prefetch([filepath, *upcoming])
        return filepath

    async def _ensure(self, guild, member):
        self.require_voice(guild, member, connected=False)
        try:
            return await self.voice_manager.ensure(guild, member)
        except VoiceRequestError as error:
            raise PlaybackError(str(error)) from error

    async def join(self, guild, member):
        async with self._operation(guild):
            voice = await self._ensure(guild, member)
            return voice.channel.name

    async def leave(self, guild, member):
        async with self._operation(guild):
            self.require_voice(guild, member)
            try:
                return await self.voice_manager.leave(guild, member)
            except VoiceRequestError as error:
                raise PlaybackError(str(error)) from error

    async def _stop_previous(self, guild, voice, state):
        with state['lock']:
            state['stop_requested'] = True
            previous = state.get('audio_source')
        if voice.is_playing() or voice.is_paused():
            voice.stop()
            await asyncio.sleep(self.stop_delay)
        # Do not reset shared state while the old PCM thread can still use it.
        if previous is not None:
            deadline = asyncio.get_running_loop().time() + self.stop_timeout
            while True:
                with state['lock']:
                    pending = state.get('audio_source') is previous
                if not pending:
                    break
                if asyncio.get_running_loop().time() >= deadline:
                    raise PlaybackError('Previous audio is still stopping. Try again shortly.')
                await asyncio.sleep(.025)

    def _begin(self, guild, voice, state):
        try:
            source = self.source_factory(guild.id)
        except Exception as error:
            self.log(f'Guild {guild.id}: could not create audio source: {error}')
            with state['lock']:
                state['current_song'] = None
                state['stop_requested'] = True
            raise PlaybackError('Could not start audio playback. Check FFmpeg/FFprobe.') from error
        if source.current_source is None:
            source.cleanup()
            with state['lock']:
                state['stop_requested'] = True
                state['current_song'] = None
            raise PlaybackError('Could not start audio playback. Check FFmpeg/FFprobe.')
        with state['lock']:
            state['audio_source'] = source
        def after_playback(error):
            if error:
                self.log(f'Guild {guild.id}: voice playback error: {error}')
            self.log(f"Guild {guild.id}: audio player ended (stop_requested={state['stop_requested']}, error={type(error).__name__ if error else 'none'}).")
            source.cleanup()
        try:
            voice.play(source, after=after_playback)
        except Exception as error:
            source.cleanup()
            with state['lock']:
                state['stop_requested'] = True
            self.log(f'Guild {guild.id}: could not start playback: {error}')
            raise PlaybackError('Could not start audio playback. Check FFmpeg/FFprobe.') from error

    async def _start_locked(self, guild, member, keys, *, clear_queue):
        if not keys or any(key not in self.library.stations for key in keys):
            raise PlaybackError('Unknown station. Use `!stations` to see the available choices.')
        playlist = self.library.build_playlist(keys)
        if not playlist:
            raise PlaybackError('No supported music files were found for that station selection.')
        voice = await self._ensure(guild, member)
        state = self.get_state(guild.id)
        await self._stop_previous(guild, voice, state)
        # Idle disconnect/voice moves can occur while waiting for cleanup.
        if self.require_voice(guild, member) is not voice:
            raise PlaybackError('The voice connection changed. Try again.')
        with state['lock']:
            state['playlist'] = playlist
            state['current_index'] = 0
            state['current_song'] = None
            state['stop_requested'] = False
            state['stations'] = list(keys)
            if clear_queue:
                state['queue'] = []
        self._begin(guild, voice, state)
        return StartResult(self.mode_name(state), voice.channel.name, len(playlist))

    async def start(self, guild, member, station_keys):
        async with self._operation(guild):
            self.require_voice(guild, member, connected=False)
            return await self._start_locked(guild, member, tuple(station_keys), clear_queue=True)

    async def shuffle(self, guild, member):
        async with self._operation(guild):
            self.require_voice(guild, member, connected=False)
            state = self.get_state(guild.id)
            with state['lock']:
                keys = tuple(state['stations'])
            if not keys:
                raise PlaybackError('No station is active yet. Start one with `!radio`.')
            return await self._start_locked(guild, member, keys, clear_queue=False)

    async def control(self, guild, member, action):
        async with self._operation(guild):
            voice = self.require_voice(guild, member)
            state = self.get_state(guild.id)
            if action == 'toggle_pause':
                action = 'resume' if voice.is_paused() else 'pause'
            if action == 'pause':
                if not voice.is_playing():
                    raise PlaybackError('Nothing is playing.')
                voice.pause()
            elif action == 'resume':
                if not voice.is_paused():
                    raise PlaybackError('Nothing is paused.')
                voice.resume()
            elif action in ('skip', 'stop'):
                if not (voice.is_playing() or voice.is_paused()):
                    raise PlaybackError('Nothing is currently playing.')
                if action == 'skip':
                    if voice.is_paused():
                        voice.resume()
                    with state['lock']:
                        source = state.get('audio_source')
                    if source:
                        source.request_skip()
                    else:
                        voice.stop()
                else:
                    with state['lock']:
                        state['stop_requested'] = True
                        state['current_song'] = None
                    voice.stop()
            else:
                raise PlaybackError('Unknown playback action.')
            return action

    async def enqueue(self, guild, member, station, filepath, *, priority=False):
        async with self._operation(guild):
            self.require_voice(guild, member, playing=True)
            if station not in self.library.stations or filepath not in self.library.songs_in_station(station):
                raise PlaybackError('That track was removed. Refresh the library and try again.')
            state = self.get_state(guild.id)
            with state['lock']:
                if len(state['queue']) >= self.queue_limit:
                    raise PlaybackError(f'The request queue is full ({self.queue_limit} songs).')
                if priority:
                    state['queue'].insert(0, filepath)
                    position = 1
                else:
                    state['queue'].append(filepath)
                    position = len(state['queue'])
                source = state.get('audio_source')
                transitioning = bool(source and source.next_source is not None)
            self.prefetch([filepath])
            return position, transitioning

    async def remove(self, guild, member, position, *, expected=None):
        async with self._operation(guild):
            self.require_voice(guild, member)
            state = self.get_state(guild.id)
            with state['lock']:
                if expected is not None and tuple(state['queue']) != expected:
                    raise PlaybackError('The queue changed. Refresh and select the request again.')
                if not 1 <= position <= len(state['queue']):
                    raise PlaybackError("That queue position doesn't exist. Use `!queue` first.")
                return state['queue'].pop(position-1)

    async def clear(self, guild, member, *, expected=None):
        async with self._operation(guild):
            self.require_voice(guild, member)
            state = self.get_state(guild.id)
            with state['lock']:
                if expected is not None and tuple(state['queue']) != expected:
                    raise PlaybackError('The queue changed. Refresh before clearing it.')
                count = len(state['queue'])
                state['queue'].clear()
                return count
