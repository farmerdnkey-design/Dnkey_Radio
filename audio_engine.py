"""Continuous PCM playback and duration probing, independent of Discord.

The host supplies a mutable playback state (including its lock), a next-track
callback, a decoder factory, a duration reader, and a logger. Decoders expose
read() and cleanup(); the Discord adapter supplies FFmpegPCMAudio in production.
Phase 2 deliberately preserves the Phase 1 transition algorithm and state contract.
"""
import os
import subprocess
import threading
import time
from array import array
from collections import OrderedDict


def get_audio_duration(filepath, *, log):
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
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return max(0.0, float(result.stdout.strip()))
    except Exception as error:
        log(f"Could not read duration for '{filepath}': {error}")
        return 0.0


class BackgroundDurationCache:
    """One background probe worker shared by sessions; never wait in get().

    None means a lookup is pending; zero means duration is unavailable.
    Paths are cached for the current process, including failed lookups.
    Restart the worker to refresh metadata for in-place file replacements.
    """

    def __init__(self, probe, *, max_entries=4096):
        self._probe = probe
        self._max_entries = max(1, max_entries)
        self._condition = threading.Condition()
        self._cache = OrderedDict()
        self._pending = OrderedDict()
        self._active = None
        self._closed = False
        self._thread = None

    def _schedule(self, path, *, urgent=False):
        # Caller holds the condition. No filesystem operations in this path.
        if self._closed or path in self._cache or path == self._active:
            return
        self._pending[path] = None
        if urgent:
            self._pending.move_to_end(path, last=False)
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="duration-probe", daemon=True)
            self._thread.start()
        self._condition.notify()

    def prefetch(self, paths):
        with self._condition:
            for path in paths:
                self._schedule(path)

    def get(self, path):
        with self._condition:
            if path in self._cache:
                self._cache.move_to_end(path)
                return self._cache[path]
            if self._closed:
                return 0.0
            self._schedule(path, urgent=True)
            return None

    def _run(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or self._pending)
                if self._closed:
                    return
                path, _ = self._pending.popitem(last=False)
                self._active = path
            try:
                duration = max(0.0, float(self._probe(path)))
            except Exception:
                duration = 0.0
            with self._condition:
                self._active = None
                if self._closed:
                    return
                self._cache[path] = duration
                self._cache.move_to_end(path)
                while len(self._cache) > self._max_entries:
                    self._cache.popitem(last=False)

    def close(self):
        with self._condition:
            self._closed = True
            self._pending.clear()
            self._condition.notify_all()


_UNSET_DURATION = object()


class CrossfadeAudioEngine:
    """
    Continuous PCM source that decodes two tracks during the transition and
    linearly mixes their PCM samples for a true overlap crossfade.
    """

    FRAME_SECONDS = 0.020

    def __init__(self, guild_id, *, state, next_track, source_factory,
                 duration_reader, log, fade_seconds):
        self.guild_id = guild_id
        self.state = state
        self._next_track = next_track
        self._source_factory = source_factory
        self._duration_reader = duration_reader
        self._log = log
        self.fade_seconds = fade_seconds
        self.fade_frames = max(0, int(self.fade_seconds / self.FRAME_SECONDS))

        self.current_path = None
        self.current_source = None
        self.current_duration = 0.0
        self._current_duration_pending = False
        self.current_total_frames = 0
        self.current_frame = 0

        self.next_path = None
        self.next_source = None
        self.next_duration = 0.0
        self.next_frame = 0

        self.skip_requested = False
        self.closed = False
        self._slow_log_times = {}
        self._slow_suppressed = {}
        self._inside_read = False

        self._load_first_track()

    def is_opus(self):
        return False

    def _timed(self, label, operation, *args):
        # Only measure operations on the playback thread. Report exceptions
        # unchanged, and throttle diagnostics to avoid adding excessive I/O.
        if not self._inside_read:
            return operation(*args)
        started = time.perf_counter()
        try:
            return operation(*args)
        finally:
            self._report_slow(label, started)

    def _report_slow(self, label, started):
        now = time.perf_counter()
        elapsed = (now - started) * 1000
        if elapsed < 40:
            return
        if now - self._slow_log_times.get(label, float('-inf')) < 5:
            self._slow_suppressed[label] = self._slow_suppressed.get(label, 0) + 1
            return
        self._slow_log_times[label] = now
        suppressed = self._slow_suppressed.pop(label, 0)
        suffix = f"; {suppressed} additional slow calls suppressed" if suppressed else ""
        self._log(f"Guild {self.guild_id}: AUDIO TIMING {label} took {elapsed:.1f}ms "
                  f"(20ms frame target; frame={self.current_frame}{suffix}).")

    def _new_ffmpeg_source(self, filepath):
        return self._timed('decoder startup', self._source_factory, filepath)

    def _load_first_track(self):
        filepath = self._next_track(self.guild_id)
        if filepath:
            self._set_current(filepath)

    def _set_current(self, filepath, source=None, duration=_UNSET_DURATION, frame_index=0):
        self.current_path = filepath
        self.current_source = source or self._new_ffmpeg_source(filepath)
        if duration is _UNSET_DURATION:
            duration = self._timed('duration lookup', self._duration_reader, filepath)
        self._apply_duration(duration)
        self.current_frame = frame_index

        with self.state["lock"]:
            self.state["current_song"] = filepath

        self._log(f"Guild {self.guild_id}: now playing {os.path.basename(filepath)}")

    def _apply_duration(self, duration):
        self._current_duration_pending = duration is None
        self.current_duration = 0.0 if duration is None else duration
        self.current_total_frames = (
            max(1, int(self.current_duration / self.FRAME_SECONDS))
            if self.current_duration > 0 else 0
        )

    def _refresh_pending_duration(self):
        if self._current_duration_pending and self.current_path is not None:
            self._apply_duration(self._timed('duration lookup', self._duration_reader, self.current_path))

    def _prepare_next(self):
        if self.next_source is not None:
            return True

        filepath = self._next_track(self.guild_id)
        if not filepath:
            return False

        try:
            self.next_path = filepath
            self.next_source = self._new_ffmpeg_source(filepath)
            self.next_duration = self._timed('duration lookup', self._duration_reader, filepath)
            self.next_frame = 0
            self._log(
                f"Guild {self.guild_id}: crossfade prepared -> "
                f"{os.path.basename(filepath)}"
            )
            return True
        except Exception as error:
            self._log(f"Guild {self.guild_id}: could not prepare next track: {error}")
            self._cleanup_next()
            return False

    def request_skip(self):
        self.skip_requested = True

    def _cleanup_source(self, source):
        if source is not None:
            try:
                self._timed('decoder cleanup', source.cleanup)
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

        frame_a = CrossfadeAudioEngine._normalize_frame(frame_a, size)
        frame_b = CrossfadeAudioEngine._normalize_frame(frame_b, size)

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
        filepath = self._next_track(self.guild_id)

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
        started = time.perf_counter()
        self._inside_read = True
        try:
            return self._read_frame()
        finally:
            self._inside_read = False
            self._report_slow('total frame read', started)

    def _read_frame(self):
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

        # A background result may arrive after a cold-start or immediate skip.
        # Do not delay PCM if it is still pending; EOF remains the fallback.
        self._refresh_pending_duration()

        # Start decoding the next track when we enter the fade window.
        fade_start_frame = max(0, self.current_total_frames - self.fade_frames)
        in_fade_window = (
            self.fade_frames > 0
            and self.current_total_frames > 0
            and self.current_frame >= fade_start_frame
        )

        if in_fade_window:
            self._prepare_next()

        current_data = self._timed('current decoder read', self.current_source.read)

        # Decoder reached EOF before our duration estimate.
        if not current_data:
            if self.next_source is not None:
                self._promote_next()
                return self._read_frame()

            if not self._hard_advance():
                return b""
            return self._read_frame()

        self.current_frame += 1

        if self.next_source is not None and in_fade_window:
            next_data = self._timed('next decoder read', self.next_source.read)

            if next_data:
                self.next_frame += 1
                fade_position = max(0, self.current_frame - fade_start_frame)
                alpha = min(1.0, fade_position / max(1, self.fade_frames))
                output = self._timed('PCM mix', self._mix_pcm, current_data, next_data, alpha)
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
