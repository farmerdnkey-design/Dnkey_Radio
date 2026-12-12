"""Exercise actual adapter function bodies without Discord or credentials.
Not a substitute for live interaction tests: Discord's UI objects are mocked.
"""
import ast
import copy
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
from playback_controller import PlaybackError

TREE = ast.parse((Path(__file__).resolve().parents[1]/'bot.py').read_text(encoding='utf-8'))


def adapter(name, scope, owner=None):
    body = TREE.body if owner is None else next(n.body for n in TREE.body if isinstance(n,ast.ClassDef) and n.name==owner)
    fn = copy.deepcopy(next(n for n in body if isinstance(n,ast.AsyncFunctionDef) and n.name==name))
    fn.decorator_list = []
    code = compile(ast.fix_missing_locations(ast.Module(body=[fn],type_ignores=[])), 'bot.py', 'exec')
    exec(code, scope)
    return scope[name]


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.controller = NS(start=AsyncMock(return_value=NS(mode='Mix: A + B', channel_name='lounge',track_count=2)),
                             control=AsyncMock(return_value='resume'), enqueue=AsyncMock(return_value=(1,True)),
                             remove=AsyncMock(), clear=AsyncMock())
        self.guild,self.actor=NS(id=1),NS(id=2)
        self.ctx=NS(guild=self.guild, author=self.actor)
        self.response=NS(defer=AsyncMock(),edit_message=AsyncMock(),is_done=Mock(return_value=True))
        self.interaction=NS(guild=self.guild,user=self.actor,response=self.response,edit_original_response=AsyncMock())
        self.scope=dict(playback_controller=self.controller,PlaybackError=PlaybackError,
                        bot_message=AsyncMock(),menu_reply=AsyncMock(),refresh_dashboard=AsyncMock(),
                        require_radio_voice=Mock(),RADIO_NAME='Radio',CROSSFADE_ENABLED=True,CROSSFADE_SECONDS=4,
                        safe_title=lambda s:s,song_title=lambda s:s,log=Mock(),MenuContext=lambda i:self.ctx)
    async def test_prefix_start_uses_shared_result(self):
        await adapter('start_radio',self.scope)(self.ctx, ['a','b'])
        self.controller.start.assert_awaited_once_with(self.guild,self.actor,['a','b'])
        self.assertIn('Mix: A + B',self.scope['bot_message'].call_args.args[1])
    async def test_prefix_control_rejection_is_user_message(self):
        self.controller.control.side_effect=PlaybackError('Join first')
        await adapter('playback_action',self.scope)(self.ctx,'skip')
        self.controller.control.assert_awaited_once_with(self.guild,self.actor,'skip')
        self.assertIn('Join first',self.scope['bot_message'].call_args.args[1])
    async def test_dashboard_toggle_resolves_at_execution(self):
        action=adapter('playback_action',self.scope)
        self.scope['playback_action']=action
        await adapter('playback',self.scope,'DashboardView')(NS(),self.interaction,'toggle_pause')
        self.controller.control.assert_awaited_once_with(self.guild,self.actor,'toggle_pause')
        self.assertIn('resumed',self.scope['bot_message'].call_args.args[1])
    async def test_song_menu_uses_validated_priority_request(self):
        view=NS(busy=False,selected=('a','song.mp3'),close_menu=AsyncMock())
        await adapter('submit',self.scope,'SongView')(view,self.interaction,priority=True)
        self.response.defer.assert_awaited_once()
        self.controller.enqueue.assert_awaited_once_with(self.guild,self.actor,'a','song.mp3',priority=True)
        self.assertIn('prepared crossfade',self.scope['menu_reply'].call_args.args[1]);view.close_menu.assert_awaited_once()
    async def test_queue_menu_removal_uses_original_snapshot(self):
        view=NS(busy=False,selected=0,snapshot=('song.mp3',),refresh=AsyncMock())
        await adapter('remove',self.scope,'QueueView')(view,self.interaction)
        self.controller.remove.assert_awaited_once_with(self.guild,self.actor,1,expected=('song.mp3',))
        self.assertFalse(view.busy);view.refresh.assert_awaited_once()
    async def test_queue_menu_stale_clear_rejected(self):
        view=NS(busy=False,confirm_clear=True,snapshot=('song.mp3',),refresh=AsyncMock())
        self.controller.clear.side_effect=PlaybackError('Queue changed')
        await adapter('clear',self.scope,'QueueView')(view,self.interaction)
        self.controller.clear.assert_awaited_once_with(self.guild,self.actor,expected=('song.mp3',))
        self.assertFalse(view.busy);view.refresh.assert_not_awaited()
    async def test_queue_redraw_edits_deferred_message(self):
        view=NS(rebuild=Mock(),content=lambda:'queue')
        await adapter('redraw',self.scope,'QueueView')(view,self.interaction)
        self.interaction.edit_original_response.assert_awaited_once_with(content='queue',view=view)
        self.response.edit_message.assert_not_awaited()

if __name__=='__main__': unittest.main()
