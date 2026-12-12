import asyncio
import threading
import unittest
from types import SimpleNamespace as NS
from dataclasses import FrozenInstanceError
from unittest.mock import patch
from playback_controller import PlaybackController, PlaybackError
from voice_manager import VoiceRequestError


class Library:
    stations = {'a': ['a.mp3', 'b.mp3'], 'b': ['c.mp3'], 'empty': []}
    def build_playlist(self, keys):
        return [p for k in keys for p in self.stations[k]]
    def songs_in_station(self, key):
        return self.stations[key]
    def station_display_name(self, key):
        return key.upper()


class Channel:
    def __init__(self, name):
        self.name = name


class Source:
    def __init__(self, state, controller, gid):
        self.state = state
        self.current_source = object()
        self.next_source = self.next_path = None
        self.skips = 0
        self.cleaned = False
        state['current_song'] = controller.pop_next_track(gid)
    def cleanup(self):
        self.cleaned = True
        with self.state['lock']:
            if self.state.get('audio_source') is self:
                self.state['audio_source'] = None
                self.state['current_song'] = None
    def request_skip(self):
        self.skips += 1


class Voice:
    def __init__(self, channel):
        self.channel = channel
        self.playing = self.paused = False
        self.connected = True
        self.source = None
        self.after = None
        self.stops = 0
        self.fail_play = False
        self.delay_cleanup = False
    def is_connected(self): return self.connected
    def is_playing(self): return self.playing
    def is_paused(self): return self.paused
    def play(self, source, after):
        if self.fail_play:
            raise RuntimeError('play failed')
        if self.playing or self.paused:
            raise RuntimeError('already playing')
        self.source, self.after = source, after
        self.playing = True
    def stop(self):
        self.stops += 1
        self.playing = self.paused = False
        if self.after and not self.delay_cleanup:
            self.finish()
    def finish(self):
        after, self.after = self.after, None
        if after:
            after(None)
    def pause(self): self.playing, self.paused = False, True
    def resume(self): self.playing, self.paused = True, False


class Manager:
    closing = False
    def __init__(self):
        self.calls = []
        self.gate = None
        self.entered = asyncio.Event()
        self.error = None
    async def ensure(self, guild, member):
        self.calls.append(guild.id)
        self.entered.set()
        if self.gate is not None and guild.id == 1:
            await self.gate.wait()
        if self.error:
            raise self.error
        if guild.voice_client is None:
            guild.voice_client = Voice(member.voice.channel)
        return guild.voice_client
    async def leave(self, guild, member):
        voice = guild.voice_client
        voice.stop()
        guild.voice_client = None
        return voice.channel.name


class ControllerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.states, self.logs, self.prefetched = {}, [], []
        self.vm = Manager()
        self.c = PlaybackController(get_state=self.state, library=Library(), voice_manager=self.vm,
            source_factory=lambda gid: Source(self.state(gid), self.c, gid),
            prefetch=self.prefetched.extend, is_voice_channel=lambda x: isinstance(x, Channel),
            log=self.logs.append, queue_limit=2, stop_delay=0, stop_timeout=.06)
        self.addAsyncCleanup(self.c.close)
        self.g, self.m = self.guild(1)
    def state(self, gid=1):
        return self.states.setdefault(gid, dict(lock=threading.RLock(), playlist=[], current_index=0,
            current_song=None, stations=[], queue=[], audio_source=None, stop_requested=False))
    def guild(self, gid):
        return NS(id=gid, voice_client=None), NS(voice=NS(channel=Channel(f'room-{gid}')))
    async def start(self, keys=('a',)):
        return await self.c.start(self.g, self.m, keys)
    async def test_start_and_snapshot(self):
        r = await self.start(('a','b'))
        self.assertEqual((r.mode, r.channel_name, r.track_count), ('Mix: A + B','room-1',3))
        snap = self.c.snapshot(self.g)
        self.assertEqual(snap.current_song,'a.mp3')
        self.assertTrue(snap.playing)
        self.assertEqual(snap.stations, ('a','b'))
        with self.assertRaises(FrozenInstanceError): snap.playing = False
    async def test_join_leave(self):
        self.assertEqual(await self.c.join(self.g,self.m),'room-1')
        self.assertTrue(self.c.snapshot(self.g).connected)
        self.assertEqual(await self.c.leave(self.g,self.m),'room-1')
        self.assertFalse(self.c.snapshot(self.g).connected)
    async def test_pause_resume_toggle_skip_stop(self):
        await self.start(); source = self.g.voice_client.source
        self.assertEqual(await self.c.control(self.g,self.m,'pause'),'pause')
        self.assertTrue(self.c.snapshot(self.g).paused)
        self.assertEqual(await self.c.control(self.g,self.m,'toggle_pause'),'resume')
        await self.c.control(self.g,self.m,'pause')
        await self.c.control(self.g,self.m,'skip')
        self.assertEqual(source.skips,1)
        self.assertTrue(self.g.voice_client.playing)
        await self.c.control(self.g,self.m,'stop')
        self.assertFalse(self.c.snapshot(self.g).playing)
        self.assertIsNone(self.c.snapshot(self.g).current_song)
    async def test_priority_queue_prefetch_and_limit(self):
        await self.start()
        self.assertEqual(await self.c.enqueue(self.g,self.m,'a','b.mp3'),(1,False))
        self.assertEqual(await self.c.enqueue(self.g,self.m,'b','c.mp3',priority=True),(1,False))
        with self.assertRaisesRegex(PlaybackError,'full'): await self.c.enqueue(self.g,self.m,'a','a.mp3')
        self.assertEqual(self.c.pop_next_track(1),'c.mp3')
        self.assertEqual(self.c.pop_next_track(1),'b.mp3')
        self.assertIn('c.mp3',self.prefetched)
    async def test_prepare_is_not_pending_queue(self):
        await self.start(); source = self.g.voice_client.source
        source.next_source, source.next_path = object(),'prepared.mp3'
        self.assertEqual(await self.c.enqueue(self.g,self.m,'a','b.mp3'),(1,True))
        await self.c.clear(self.g,self.m)
        self.assertEqual(self.c.snapshot(self.g).prepared_track,'prepared.mp3')
    async def test_switch_clears_queue(self):
        await self.start(); old = self.g.voice_client.source
        await self.c.enqueue(self.g,self.m,'a','b.mp3')
        await self.start(('b',))
        self.assertTrue(old.cleaned)
        self.assertEqual(self.c.snapshot(self.g).queue,())
        self.assertEqual(self.c.snapshot(self.g).current_song,'c.mp3')
    async def test_shuffle_keeps_requests(self):
        await self.start(); await self.c.enqueue(self.g,self.m,'a','b.mp3')
        await self.c.enqueue(self.g,self.m,'b','c.mp3')
        await self.c.shuffle(self.g,self.m)
        self.assertEqual(self.c.snapshot(self.g).current_song,'b.mp3')
        self.assertEqual(self.c.snapshot(self.g).queue,('c.mp3',))
    async def test_shuffle_without_station(self):
        with self.assertRaisesRegex(PlaybackError,'No station'): await self.c.shuffle(self.g,self.m)
    async def test_unknown_or_empty_station(self):
        for keys in [('missing',),(),('empty',)]:
            with self.assertRaises(PlaybackError): await self.start(keys)
        self.assertIsNone(self.g.voice_client)
    async def test_missing_track_rejected(self):
        await self.start()
        for key,path in [('a','bad.mp3'),('bad','a.mp3'),('a','c.mp3')]:
            with self.assertRaisesRegex(PlaybackError,'removed'): await self.c.enqueue(self.g,self.m,key,path)
    async def test_stale_queue_remove_and_clear(self):
        await self.start(); await self.c.enqueue(self.g,self.m,'a','b.mp3')
        stale = self.c.snapshot(self.g).queue
        await self.c.enqueue(self.g,self.m,'b','c.mp3')
        with self.assertRaisesRegex(PlaybackError,'changed'): await self.c.remove(self.g,self.m,1,expected=stale)
        with self.assertRaisesRegex(PlaybackError,'changed'): await self.c.clear(self.g,self.m,expected=stale)
        self.assertEqual(await self.c.remove(self.g,self.m,2),'c.mp3')
        self.assertEqual(await self.c.clear(self.g,self.m),1)
    async def test_wrong_channel_rejected_all_mutations(self):
        await self.start(); self.m.voice.channel = Channel('other')
        calls = [lambda:self.start(), lambda:self.c.join(self.g,self.m),lambda:self.c.leave(self.g,self.m),
                 lambda:self.c.shuffle(self.g,self.m),lambda:self.c.control(self.g,self.m,'skip'),
                 lambda:self.c.enqueue(self.g,self.m,'a','b.mp3'),lambda:self.c.remove(self.g,self.m,1),lambda:self.c.clear(self.g,self.m)]
        for call in calls:
            with self.assertRaisesRegex(PlaybackError,'current voice channel'): await call()
        self.assertTrue(self.g.voice_client.playing)
    async def test_no_voice_and_idle_errors(self):
        with self.assertRaises(PlaybackError): await self.c.control(self.g,self.m,'skip')
        await self.c.join(self.g,self.m)
        with self.assertRaisesRegex(PlaybackError,'Start a station'): await self.c.enqueue(self.g,self.m,'a','b.mp3')
        with self.assertRaisesRegex(PlaybackError,'Nothing'): await self.c.control(self.g,self.m,'pause')
        self.m.voice.channel = None
        with self.assertRaisesRegex(PlaybackError,'regular voice'): await self.start()
    async def test_voice_failure_user_message(self):
        self.vm.error = VoiceRequestError('All slots in use')
        with self.assertRaisesRegex(PlaybackError,'All slots'): await self.start()
    async def test_play_failure_cleanup(self):
        await self.c.join(self.g,self.m); self.g.voice_client.fail_play = True
        with self.assertRaisesRegex(PlaybackError,'Could not start'): await self.start()
        self.assertIsNone(self.state()['audio_source']); self.assertTrue(self.state()['stop_requested'])
    async def test_stop_waits_for_old_source(self):
        await self.start(); v = self.g.voice_client; v.delay_cleanup = True
        old = v.source
        task = asyncio.create_task(self.start(('b',)))
        await asyncio.sleep(.01)
        self.assertFalse(task.done()); self.assertIs(self.state()['audio_source'],old)
        v.finish(); await task
        self.assertTrue(old.cleaned); self.assertEqual(self.c.snapshot(self.g).current_song,'c.mp3')
    async def test_cleanup_timeout_does_not_start_second_source(self):
        await self.start(); v = self.g.voice_client; v.delay_cleanup = True
        old = v.source
        with self.assertRaisesRegex(PlaybackError,'still stopping'): await self.start(('b',))
        self.assertIs(self.state()['audio_source'],old); self.assertTrue(self.state()['stop_requested'])
        v.finish()
    async def test_same_guild_serialization_and_independent_guild(self):
        self.vm.gate = asyncio.Event()
        first = asyncio.create_task(self.start()); await self.vm.entered.wait()
        second = asyncio.create_task(self.start(('b',)))
        g2,m2 = self.guild(2)
        await asyncio.wait_for(self.c.start(g2,m2,('a',)),.2)
        self.assertEqual(self.vm.calls,[1,2]); self.assertFalse(second.done())
        self.vm.gate.set(); await asyncio.gather(first,second)
        self.assertEqual(self.vm.calls,[1,2,1]); self.assertEqual(self.c.snapshot(self.g).mode,'B')
        self.assertEqual(self.c.snapshot(g2).mode,'A')
    async def test_permission_rechecked_after_wait(self):
        self.vm.gate = asyncio.Event()
        first = asyncio.create_task(self.start()); await self.vm.entered.wait()
        other = NS(voice=NS(channel=self.m.voice.channel))
        second = asyncio.create_task(self.c.control(self.g,other,'pause'))
        await asyncio.sleep(0); other.voice.channel=Channel('other')
        self.vm.gate.set(); await first
        with self.assertRaisesRegex(PlaybackError,'current voice channel'): await second
        self.assertTrue(self.g.voice_client.playing)
    async def test_shutdown_cancels_waiting_actions(self):
        self.vm.gate=asyncio.Event(); first=asyncio.create_task(self.start()); await self.vm.entered.wait()
        second=asyncio.create_task(self.start()); await asyncio.sleep(0)
        await self.c.close()
        self.assertTrue(first.cancelled());self.assertTrue(second.cancelled())
        with self.assertRaisesRegex(PlaybackError,'shutting down'): await self.start()
    async def test_rotation_avoids_immediate_repeat(self):
        state=self.state();state.update(playlist=['a.mp3','b.mp3'],current_index=2,current_song='a.mp3')
        with patch('playback_controller.random.shuffle'):
            self.assertEqual(self.c.pop_next_track(1),'b.mp3')
    async def test_remove_invalid_index(self):
        await self.start();await self.c.enqueue(self.g,self.m,'a','b.mp3')
        for pos in (0,2,-1):
            with self.assertRaisesRegex(PlaybackError,'position'): await self.c.remove(self.g,self.m,pos)
        self.assertEqual(self.c.snapshot(self.g).queue,('b.mp3',))

if __name__=='__main__': unittest.main()
