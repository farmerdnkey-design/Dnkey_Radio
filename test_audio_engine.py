"""PCM regression tests independent of Discord or credentials."""
from array import array
from collections import deque
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave

from audio_engine import BackgroundDurationCache, CrossfadeAudioEngine, get_audio_duration


def frame(value):
    return array('h', [value] * 1920).tobytes()


class FakeDecoder:
    def __init__(self, frames):
        self.frames = deque(frames)
        self.cleaned = 0

    def read(self):
        return self.frames.popleft() if self.frames else b''

    def cleanup(self):
        self.cleaned += 1


class AudioEngineTests(unittest.TestCase):
    def make_engine(self, tracks, *, fade=0.04, durations=None, guild=1):
        remaining = deque(tracks)
        sources = {}
        state = {'lock': threading.RLock(), 'current_song': None,
                 'audio_source': None, 'stop_requested': False}
        messages = []
        def factory(path):
            source = FakeDecoder(tracks[path])
            sources[path] = source
            return source
        engine = CrossfadeAudioEngine(
            guild, state=state,
            next_track=lambda gid: remaining.popleft() if remaining else None,
            source_factory=factory,
            duration_reader=lambda path: (durations or {}).get(path, len(tracks[path]) * 0.02),
            log=messages.append, fade_seconds=fade)
        state['audio_source'] = engine
        self.addCleanup(engine.cleanup)
        return engine, state, sources, messages

    def two_tracks(self, **kwargs):
        return self.make_engine({'a': [frame(1000)] * 4, 'b': [frame(3000)] * 4}, **kwargs)

    def test_true_overlap_and_promotion(self):
        e, state, sources, _ = self.two_tracks()
        self.assertEqual([e.read() for _ in range(4)],
                         [frame(1000), frame(1000), frame(2000), frame(3000)])
        self.assertEqual(state['current_song'], 'b')
        self.assertEqual(e.current_frame, 2)
        self.assertEqual(sources['a'].cleaned, 1)
        self.assertEqual([e.read(), e.read(), e.read()], [frame(3000), frame(3000), b''])
        self.assertIsNone(state['current_song'])
        self.assertEqual(sources['b'].cleaned, 1)

    def test_crossfade_disabled(self):
        e, _, _, _ = self.two_tracks(fade=0)
        self.assertEqual([e.read() for _ in range(9)], [frame(1000)] * 4 + [frame(3000)] * 4 + [b''])

    def test_skip_before_preparation(self):
        e, state, sources, _ = self.two_tracks()
        e.request_skip()
        self.assertEqual(e.read(), frame(3000))
        self.assertEqual(state['current_song'], 'b')
        self.assertEqual(sources['a'].cleaned, 1)

    def test_skip_after_preparation(self):
        e, state, sources, _ = self.two_tracks()
        for _ in range(3):
            e.read()
        self.assertEqual(e.next_frame, 1)
        e.request_skip()
        self.assertEqual(e.read(), frame(3000))
        self.assertEqual(state['current_song'], 'b')
        self.assertEqual(e.current_frame, 2)
        self.assertEqual(sources['a'].cleaned, 1)

    def test_stop_and_cleanup(self):
        e, state, sources, _ = self.two_tracks()
        for _ in range(3):
            e.read()
        state['stop_requested'] = True
        self.assertEqual(e.read(), b'')
        e.cleanup()
        e.cleanup()
        self.assertEqual([s.cleaned for s in sources.values()], [1, 1])
        self.assertIsNone(state['audio_source'])
        self.assertIsNone(state['current_song'])
        self.assertEqual(e.read(), b'')

    def test_old_source_cleanup_preserves_new_state(self):
        e, state, _, _ = self.two_tracks()
        replacement = object()
        state.update(audio_source=replacement, current_song='replacement')
        e.cleanup()
        self.assertIs(state['audio_source'], replacement)
        self.assertEqual(state['current_song'], 'replacement')

    def test_unknown_duration_uses_eof(self):
        e, state, _, _ = self.two_tracks(durations={'a': 0, 'b': 0})
        self.assertEqual([e.read() for _ in range(5)], [frame(1000)] * 4 + [frame(3000)])
        self.assertEqual(state['current_song'], 'b')

    def test_early_eof_promotes_prepared_track(self):
        e, state, _, _ = self.make_engine({'a': [frame(1000)] * 3, 'b': [frame(3000)] * 4}, durations={'a': 0.08})
        self.assertEqual([e.read() for _ in range(4)], [frame(1000), frame(1000), frame(2000), frame(3000)])
        self.assertEqual(state['current_song'], 'b')

    def test_empty_next_track_does_not_interrupt_current(self):
        e, _, sources, _ = self.make_engine({'a': [frame(1000)] * 4, 'empty': []})
        self.assertEqual([e.read() for _ in range(5)], [frame(1000)] * 4 + [b''])
        self.assertEqual(sources['empty'].cleaned, 1)

    def test_no_tracks(self):
        e, _, _, _ = self.make_engine({})
        self.assertIsNone(e.current_source)
        self.assertEqual(e.read(), b'')

    def test_pcm_frame_padding_and_gain(self):
        mix = CrossfadeAudioEngine._mix_pcm
        self.assertEqual(mix(frame(-32768), frame(32767), 0), frame(-32768))
        self.assertEqual(mix(frame(-32768), frame(32767), 1), frame(32767))
        self.assertEqual(mix(frame(1000), b'', 0.5), frame(500))
        self.assertEqual(len(mix(b'\x01', b'', 0.5)), 3840)

    def test_sessions_are_independent(self):
        a, state_a, _, _ = self.two_tracks(guild=1)
        b, state_b, _, _ = self.two_tracks(guild=2)
        a.request_skip()
        self.assertEqual(a.read(), frame(3000))
        self.assertEqual(b.read(), frame(1000))
        self.assertEqual((state_a['current_song'], state_b['current_song']), ('b', 'a'))

    def test_slow_decoder_diagnostics_preserve_pcm_and_throttle(self):
        e, _, sources, logs = self.two_tracks(fade=0)
        clock = [100.0]
        original = sources['a'].read
        def slow_read():
            clock[0] += 0.055
            return original()
        sources['a'].read = slow_read
        with patch('audio_engine.time.perf_counter', side_effect=lambda: clock[0]):
            self.assertEqual(e.read(), frame(1000))
            self.assertEqual(e.read(), frame(1000))
        self.assertEqual(sum('AUDIO TIMING current decoder read' in x for x in logs), 1)
        self.assertEqual(sum('AUDIO TIMING total frame read' in x for x in logs), 1)
        self.assertEqual(e._slow_suppressed['current decoder read'], 1)

    def test_pending_duration_does_not_block_pcm_and_can_enable_fade(self):
        durations = {'a': None, 'b': 0.08}
        e, state, _, _ = self.two_tracks(durations=durations)
        self.assertEqual(e.read(), frame(1000))
        self.assertEqual(e.current_total_frames, 0)
        durations['a'] = 0.08
        self.assertEqual([e.read() for _ in range(3)], [frame(1000), frame(2000), frame(3000)])
        self.assertEqual(state['current_song'], 'b')

    def test_pending_duration_survives_promotion(self):
        durations = {'a': 0.08, 'b': None}
        e, state, _, _ = self.two_tracks(durations=durations)
        self.assertEqual([e.read() for _ in range(4)], [frame(1000), frame(1000), frame(2000), frame(3000)])
        self.assertEqual(state['current_song'], 'b')
        self.assertEqual(e.current_total_frames, 0)
        durations['b'] = 0.08
        self.assertEqual(e.read(), frame(3000))
        self.assertEqual(e.current_total_frames, 4)

    def test_duration_probe_command_and_failure(self):
        logs = []
        with patch('audio_engine.subprocess.run') as run:
            run.return_value.stdout = '4.25\n'
            self.assertEqual(get_audio_duration('file with spaces.wav', log=logs.append), 4.25)
            self.assertEqual(run.call_args.args[0][-1], 'file with spaces.wav')
            self.assertTrue(run.call_args.kwargs['check'])
            run.side_effect = OSError('missing ffprobe')
            self.assertEqual(get_audio_duration('bad.wav', log=logs.append), 0)
            self.assertIn('missing ffprobe', logs[0])


class BackgroundDurationCacheTests(unittest.TestCase):
    def wait_for_result(self, cache, path):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            result = cache.get(path)
            if result is not None:
                return result
            time.sleep(0.005)
        self.fail("background probe did not complete")

    def test_lookup_returns_while_probe_is_blocked_and_deduplicates(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []
        def probe(path):
            calls.append((path, threading.get_ident()))
            entered.set()
            release.wait(2)
            return 4.25
        cache = BackgroundDurationCache(probe)
        self.addCleanup(cache.close)
        try:
            cache.prefetch(['a', 'a'])
            self.assertTrue(entered.wait(1))
            self.assertIsNone(cache.get('a'))
            self.assertIsNone(cache.get('a'))
            self.assertFalse(release.is_set())
            release.set()
            self.assertEqual(self.wait_for_result(cache, 'a'), 4.25)
            self.assertEqual(cache.get('a'), 4.25)
            self.assertEqual(len(calls), 1)
            self.assertNotEqual(calls[0][1], threading.get_ident())
        finally:
            release.set()

    def test_failed_probe_is_cached(self):
        calls = []
        def probe(path):
            calls.append(path)
            raise OSError('unavailable')
        cache = BackgroundDurationCache(probe)
        self.addCleanup(cache.close)
        self.assertEqual(self.wait_for_result(cache, 'bad'), 0.0)
        self.assertEqual(cache.get('bad'), 0.0)
        self.assertEqual(calls, ['bad'])

    def test_pcm_continues_during_uncached_track_probe(self):
        release = threading.Event()
        entered = threading.Event()
        def probe(path):
            entered.set()
            release.wait(2)
            return 0.08
        cache = BackgroundDurationCache(probe)
        self.addCleanup(cache.close)
        pending = deque(['a', 'b'])
        state = {'lock': threading.RLock(), 'current_song': None, 'audio_source': None, 'stop_requested': False}
        e = CrossfadeAudioEngine(1, state=state, next_track=lambda _: pending.popleft() if pending else None,
                                 source_factory=lambda p: FakeDecoder([frame(1000 if p == 'a' else 3000)] * 4),
                                 duration_reader=cache.get, log=lambda _: None, fade_seconds=0)
        self.addCleanup(e.cleanup)
        try:
            self.assertTrue(entered.wait(1))
            self.assertEqual([e.read() for _ in range(5)], [frame(1000)] * 4 + [frame(3000)])
            self.assertEqual(state['current_song'], 'b')
        finally:
            release.set()


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg and FFprobe not on PATH')
class FFmpegIntegrationTests(unittest.TestCase):
    def test_generated_wav_crossfade(self):
        # Real local decoding, not Discord's wrapper or voice transport.
        with tempfile.TemporaryDirectory() as folder:
            tracks = []
            for name, value in [('a', 1000), ('b', 3000)]:
                path = str(Path(folder) / (name + '.wav'))
                with wave.open(path, 'wb') as output:
                    output.setnchannels(2)
                    output.setsampwidth(2)
                    output.setframerate(48000)
                    output.writeframes(frame(value) * 4)
                tracks.append(path)
            pending = deque(tracks)
            state = {'lock': threading.RLock(), 'current_song': None, 'audio_source': None, 'stop_requested': False}
            logs = []
            def decoder(path):
                pcm = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', path, '-vn', '-f', 's16le', '-ar', '48000', '-ac', '2', '-'], capture_output=True, check=True, timeout=15).stdout
                return FakeDecoder([pcm[i:i+3840] for i in range(0, len(pcm), 3840)])
            e = CrossfadeAudioEngine(1, state=state, next_track=lambda _: pending.popleft() if pending else None,
                                     source_factory=decoder, duration_reader=lambda p: get_audio_duration(p, log=logs.append),
                                     log=logs.append, fade_seconds=0.04)
            state['audio_source'] = e
            try:
                self.assertAlmostEqual(e.current_duration, 0.08)
                self.assertEqual([e.read() for _ in range(7)], [frame(1000), frame(1000), frame(2000), frame(3000), frame(3000), frame(3000), b''])
            finally:
                e.cleanup()


if __name__ == '__main__':
    unittest.main()
