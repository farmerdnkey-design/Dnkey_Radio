"""Async voice lifecycle tests; no Discord account or network required."""
import asyncio
import threading
import unittest
from types import SimpleNamespace as NS

from voice_manager import VoiceManager, VoiceRequestError, VoiceReadinessError, wait_for_voice_audio


class FakeVoice:
    def __init__(self, guild, channel, ready=True):
        self.guild, self.channel = guild, channel
        self.connected = True
        self.playing = self.paused = False
        self.stops = self.disconnects = 0
        self._connection = NS(dave_protocol_version=1, can_encrypt=ready, dave_session=object())

    def is_connected(self): return self.connected
    def is_playing(self): return self.playing
    def is_paused(self): return self.paused
    def stop(self):
        self.stops += 1
        self.playing = self.paused = False

    async def disconnect(self, *, force=False):
        self.disconnects += 1
        self.connected = False
        if self.guild.voice_client is self:
            self.guild.voice_client = None
        if self in self.guild.bot.voice_clients:
            self.guild.bot.voice_clients.remove(self)


class FakeChannel:
    def __init__(self, guild, name):
        self.guild, self.name = guild, name
        self.members = []
        self.calls = 0
        self.voices = []
        self.outcomes = []
        self.gate = None
        self.started = asyncio.Event()

    async def connect(self, *, self_deaf, timeout, reconnect):
        assert self_deaf and reconnect
        self.calls += 1
        outcome = self.outcomes.pop(0) if self.outcomes else True
        voice = FakeVoice(self.guild, self, ready=outcome is True)
        self.voices.append(voice)
        self.guild.voice_client = voice
        self.guild.bot.voice_clients.append(voice)
        self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        if isinstance(outcome, Exception):
            raise outcome
        return voice


class ManagerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = NS(voice_clients=[], user=NS(id=100))
        self.states = {}
        self.messages = []
        self.manager = VoiceManager(self.bot, get_state=self.get_state,
                                    log=self.messages.append, radio_name='Radio',
                                    max_instances=2, empty_timeout=.045,
                                    readiness_timeout=.015, retry_delay=0)
        self.addAsyncCleanup(self.manager.close)

    def get_state(self, gid):
        return self.states.setdefault(gid, dict(lock=threading.RLock(), stop_requested=False, current_song='song'))

    def make_guild(self, gid):
        guild = NS(id=gid, bot=self.bot, voice_client=None)
        channel = FakeChannel(guild, f'room-{gid}')
        member = NS(id=gid+1000, bot=False, guild=guild, voice=NS(channel=channel))
        channel.members = [member]
        return guild, channel, member

    def move(self, member, target):
        old = member.voice.channel
        if old is not None and member in old.members:
            old.members.remove(member)
        member.voice.channel = target
        if target is not None:
            target.members.append(member)
        self.manager.voice_state_changed(member, NS(channel=old), NS(channel=target))

    async def test_no_guild_or_voice(self):
        guild, _, member = self.make_guild(1)
        with self.assertRaisesRegex(VoiceRequestError, 'inside a server'):
            await self.manager.ensure(None, member)
        member.voice.channel = None
        with self.assertRaisesRegex(VoiceRequestError, 'Join the voice channel'):
            await self.manager.ensure(guild, member)

    async def test_reuse_connected_voice(self):
        g,c,m = self.make_guild(1)
        v = await self.manager.ensure(g,m)
        self.assertIs(await self.manager.ensure(g,m),v)
        self.assertEqual(c.calls,1)
        self.assertEqual(self.manager.active_count(),1)

    async def test_other_channel_cannot_hijack(self):
        g,c,m = self.make_guild(1)
        v = await self.manager.ensure(g,m)
        other = FakeChannel(g,'other')
        outsider = NS(voice=NS(channel=other))
        with self.assertRaisesRegex(VoiceRequestError,'current voice channel'):
            await self.manager.ensure(g,outsider)
        with self.assertRaises(VoiceRequestError):
            await self.manager.leave(g,outsider)
        self.assertIs(g.voice_client,v)
        self.assertEqual(other.calls,0)

    async def test_same_guild_concurrent_requests(self):
        g,c,m = self.make_guild(1)
        c.gate = asyncio.Event()
        a = asyncio.create_task(self.manager.ensure(g,m))
        await c.started.wait()
        b = asyncio.create_task(self.manager.ensure(g,m))
        await asyncio.sleep(0)
        self.assertEqual(c.calls,1)
        c.gate.set()
        v1,v2 = await asyncio.gather(a,b)
        self.assertIs(v1,v2)
        self.assertEqual(c.calls,1)

    async def test_capacity_counts_pending_and_registered_once(self):
        self.manager.max_instances = 1
        g,c,m = self.make_guild(1)
        g2,c2,m2 = self.make_guild(2)
        c.gate = asyncio.Event()
        task = asyncio.create_task(self.manager.ensure(g,m))
        await c.started.wait()
        c.voices[0].connected = False
        self.assertEqual(self.manager.reserved_count(),1)
        with self.assertRaisesRegex(VoiceRequestError,'slots'):
            await self.manager.ensure(g2,m2)
        c.voices[0].connected = True
        c.gate.set()
        await task
        await self.manager.leave(g,m)
        await self.manager.ensure(g2,m2)
        self.assertEqual(c2.calls,1)

    async def test_independent_guilds(self):
        g,c,m = self.make_guild(1)
        g2,c2,m2 = self.make_guild(2)
        a,b = await asyncio.gather(self.manager.ensure(g,m),self.manager.ensure(g2,m2))
        a.playing = b.playing = True
        await self.manager.leave(g,m)
        self.assertEqual(a.stops,1)
        self.assertTrue(self.get_state(1)['stop_requested'])
        self.assertTrue(b.playing)
        self.assertFalse(self.get_state(2)['stop_requested'])
        self.assertEqual(self.manager.active_count(),1)

    async def test_dave_retry(self):
        g,c,m = self.make_guild(1)
        c.outcomes = [False,True]
        v = await self.manager.ensure(g,m)
        self.assertEqual(c.calls,2)
        self.assertEqual(c.voices[0].disconnects,1)
        self.assertIs(v,c.voices[1])
        self.assertEqual(self.manager.reserved_count(),1)

    async def test_timeout_retry_and_release_slot(self):
        g,c,m = self.make_guild(1)
        c.outcomes = [TimeoutError(),TimeoutError()]
        with self.assertRaisesRegex(VoiceRequestError,'two attempts'):
            await self.manager.ensure(g,m)
        self.assertEqual(c.calls,2)
        self.assertEqual([v.disconnects for v in c.voices],[1,1])
        self.assertEqual(self.manager.reserved_count(),0)

    async def test_unexpected_failure_cleans_without_retry(self):
        g,c,m = self.make_guild(1)
        c.outcomes = [PermissionError('denied')]
        with self.assertRaises(PermissionError):
            await self.manager.ensure(g,m)
        self.assertEqual(c.calls,1)
        self.assertEqual(self.manager.reserved_count(),0)

    async def test_readiness_api_missing_and_disconnected(self):
        g,c,m = self.make_guild(1)
        v = FakeVoice(g,c)
        v._connection = None
        with self.assertRaisesRegex(VoiceReadinessError,'API unavailable'):
            await wait_for_voice_audio(v,log=self.messages.append)
        v.connected=False
        with self.assertRaisesRegex(VoiceReadinessError,'disconnected'):
            await wait_for_voice_audio(v,log=self.messages.append)

    async def test_recovering_player_not_destroyed(self):
        g,c,m = self.make_guild(1)
        v = await self.manager.ensure(g,m)
        v.connected=False
        v.playing=True
        with self.assertRaisesRegex(VoiceRequestError,'recovering'):
            await self.manager.ensure(g,m)
        self.assertEqual(v.disconnects,0)
        self.assertEqual(c.calls,1)

    async def test_connected_unready_player_not_destroyed(self):
        g,c,m = self.make_guild(1)
        v = await self.manager.ensure(g,m)
        v.paused=True
        v._connection.can_encrypt=False
        with self.assertRaisesRegex(VoiceRequestError,'encryption'):
            await self.manager.ensure(g,m)
        self.assertEqual(v.disconnects,0)

    async def test_idle_disconnect_once(self):
        g,c,m = self.make_guild(1)
        v = await self.manager.ensure(g,m)
        v.playing=True
        self.move(m,None)
        self.manager.reconcile_listeners(g)
        self.manager.reconcile_listeners(g)
        await asyncio.sleep(.09)
        self.assertEqual(v.disconnects,1)
        self.assertEqual(v.stops,1)
        self.assertIsNone(self.get_state(1)['current_song'])
        self.assertEqual(sum('is empty' in s for s in self.messages),1)

    async def test_return_resets_idle_timer(self):
        g,c,m = self.make_guild(1)
        v = await self.manager.ensure(g,m)
        self.move(m,None)
        await asyncio.sleep(.02)
        self.move(m,c)
        self.move(m,None)
        await asyncio.sleep(.03)
        self.assertEqual(v.disconnects,0)
        await asyncio.sleep(.05)
        self.assertEqual(v.disconnects,1)

    async def test_stale_timer_does_not_disconnect_replacement(self):
        g,c,m = self.make_guild(1)
        v = await self.manager.ensure(g,m)
        self.move(m,None)
        await v.disconnect(force=True)
        self.move(m,c)
        new = await self.manager.ensure(g,m)
        await asyncio.sleep(.09)
        self.assertEqual(new.disconnects,0)
        self.assertTrue(new.connected)

    async def test_close_cancels_pending_join_and_releases_slot(self):
        g,c,m = self.make_guild(1)
        c.gate = asyncio.Event()
        task = asyncio.create_task(self.manager.ensure(g,m))
        await c.started.wait()
        await self.manager.close()
        self.assertTrue(task.cancelled())
        self.assertEqual(self.manager.reserved_count(),0)
        with self.assertRaisesRegex(VoiceRequestError,'shutting down'):
            await self.manager.ensure(g,m)

    async def test_close_cancels_empty_timer(self):
        g,c,m = self.make_guild(1)
        v = await self.manager.ensure(g,m)
        self.move(m,None)
        await self.manager.close()
        await asyncio.sleep(.08)
        self.assertEqual(v.disconnects,1)
        self.assertFalse(self.manager._idle_tasks)

    async def test_member_moves_during_handshake(self):
        g,c,m = self.make_guild(1)
        c.gate = asyncio.Event()
        task = asyncio.create_task(self.manager.ensure(g,m))
        await c.started.wait()
        self.move(m,None)
        c.gate.set()
        with self.assertRaisesRegex(VoiceRequestError,'changed'):
            await task
        await asyncio.sleep(.09)
        self.assertIsNone(g.voice_client)

    async def test_failed_cleanup_does_not_retry_over_registered_client(self):
        g,c,m = self.make_guild(1)
        c.outcomes = [False, True]
        c.gate = asyncio.Event()
        task = asyncio.create_task(self.manager.ensure(g,m))
        await c.started.wait()
        voice = c.voices[0]
        original = voice.disconnect
        async def broken_disconnect(**kwargs):
            raise RuntimeError('cleanup failed')
        voice.disconnect = broken_disconnect
        c.gate.set()
        try:
            with self.assertRaisesRegex(VoiceRequestError,'clean up'):
                await task
            self.assertEqual(c.calls,1)
            self.assertEqual(self.manager.reserved_count(),1)
        finally:
            voice.disconnect = original

    async def test_bot_move_invalidates_old_empty_timer(self):
        g,c,m = self.make_guild(1)
        v = await self.manager.ensure(g,m)
        self.move(m,None)
        other = FakeChannel(g,'other')
        other.members.append(NS(bot=False))
        v.channel = other
        self.manager.voice_state_changed(NS(guild=g,bot=True,id=self.bot.user.id), NS(channel=c), NS(channel=other))
        await asyncio.sleep(.09)
        self.assertEqual(v.disconnects,0)
        self.assertTrue(v.connected)

    async def test_stale_client_replaced_after_failed_readiness(self):
        g,c,m = self.make_guild(1)
        v = await self.manager.ensure(g,m)
        v._connection.can_encrypt=False
        replacement = await self.manager.ensure(g,m)
        self.assertIsNot(v,replacement)
        self.assertEqual(v.disconnects,1)
        self.assertEqual(c.calls,2)

    async def test_encryption_becomes_ready_before_deadline(self):
        g,c,m = self.make_guild(1)
        v = FakeVoice(g,c,ready=False)
        async def enable():
            await asyncio.sleep(.005)
            v._connection.can_encrypt=True
        task = asyncio.create_task(enable())
        await wait_for_voice_audio(v, timeout=.1, log=self.messages.append, poll_interval=.005)
        await task
        self.assertTrue(any('DAVE audio ready' in s for s in self.messages))
