"""Exercise actual transport code without requiring an HA installation."""
from __future__ import annotations
import ast, asyncio, logging, pathlib, sys, time, types, unittest
from collections import deque
from contextlib import suppress
from types import SimpleNamespace as NS
from unittest.mock import patch

root = pathlib.Path(__file__).resolve().parents[1] / "custom_components/aqara_m1s_zigbee_router"
pkg = types.ModuleType("m1s_rt2_test")
pkg.__path__ = [str(root)]
sys.modules["m1s_rt2_test"] = pkg
from m1s_rt2_test import rt_group
from m1s_rt2_test.audio_batch import next_batch_boundary
_LOGGER = logging.getLogger("test")
source = ast.parse((root / "media_group.py").read_bytes())
manager = next(n for n in source.body if getattr(n, "name", "") == "AqaraM1SMediaGroupManager")
methods = set("""
    _apply_live_pcm_gain _publish_period _pace_frame _prefill_target _prime_initial_cohort
    _fanout_frame _flush_fanout_tail _broadcast_loop _write_member_burst _member_payload
    _member_writer_loop _member_chunk ffmpeg_running ready_members active_members
""".split())
manager.bases = []
manager.body = [n for n in manager.body if getattr(n, "name", "") in methods]
for n in source.body:
    if isinstance(n, ast.Assign) and isinstance(n.targets[0],ast.Name):
        if n.targets[0].id.isupper() and not n.targets[0].id.startswith("GROUP_START"):
            try:
                exec(compile(ast.Module([n],[]), "constants", "exec"))
            except NameError:
                pass
exec(compile(ast.Module([manager],[]), "transport", "exec"))

def group(connections=(), radio=True):
    m = AqaraM1SMediaGroupManager()
    m.members = {i:NS(writer=w, rt_link=l, entry_id=i, generation=1, ready_for_fanout=False,
                       diagnostic_name=str(i), detaching=False, lag_peak_chunks=0,
                       lag_since_monotonic=None, prepare_task=None, consecutive_drain_timeouts=0)
                 for i,(l,w) in enumerate(connections)}
    m.rt_enabled = m.desired_playing = True
    m._shutting_down = m.rt_finishing = m._source_rebuffering = False
    m._intent_generation = m._generation = 1
    m.media_id = RADIO_BROWSER_MEDIA_PREFIX+"test" if radio else "file"
    m._rt_extra_chunks = m._sequence = m._transport_released_sequence = m._transport_batch_origin = 0
    m._fanout_lock = asyncio.Lock()
    m._fanout_condition = asyncio.Condition(m._fanout_lock)
    m._pcm_history = deque(maxlen=round(SHARED_FANOUT_SECONDS/CHUNK_SECONDS))
    m._last_failure = m.rt_task = m._playout_epoch_monotonic = None
    m._silence_fill_events = m._rebuffer_events = m._clock_rebase_count = 0
    m._last_timing_samples = {}
    m._receiver_timing_guard = NS(reset=lambda:None)
    m._cohort_alignment = NS(mark_attempt=lambda t:None)
    m._schedule_watchdog_restart = m._signal_update = lambda:None
    m._reset_member_drift_diagnostics = lambda member:None
    m._eligible = m.media_intent_is_current = lambda *_:True
    m.tasks = []
    def task(coro, name):
        t = asyncio.create_task(coro,name=name)
        m.tasks.append(t)
        return t
    m.hass = NS(async_create_background_task=task)
    m._start_member_writer = lambda member,g:task(m._member_writer_loop(member,g),"test writer")
    def fail(member,reason):
        raise AssertionError(reason)
    m._schedule_isolate_member = fail
    return m

async def cleanup(m):
    for member in m.members.values():
        member.generation += 1
    for t in m.tasks:
        if not t.done():
            t.cancel()
    for r in await asyncio.gather(*m.tasks,return_exceptions=True):
        if isinstance(r,Exception):
            raise r

class Buffer(unittest.IsolatedAsyncioTestCase):
    async def test_real_broadcast(self):
        asyncio.get_running_loop().set_debug(False)
        for radio,blocks in [(True,1036),(False,1123),(False,8)]:
            payload = b"".join(i.to_bytes(4,"little")*1120 for i in range(blocks))
            reader=asyncio.StreamReader()
            reader.feed_data(payload)
            reader.feed_eof()
            class Sink:
                def __init__(self):
                    self.data=bytearray()
                    self.eof=False
                def write(self,data):
                    assert not self.eof
                    self.data.extend(data)
                async def drain(self): pass
            async def finish(w):
                w.eof=True
            conns=[(NS(drain=finish,writer=NS(is_closing=lambda:True)),Sink()) for _ in range(6)]
            m=group(conns,radio)
            ticks=[]
            async def pace(t):
                ticks.append(t)
                for _ in range(4): await asyncio.sleep(0)
            m._pace_frame=pace
            async def arm(links):
                assert len(links)==6
                for l,w in conns:
                    assert len(w.data)//4480==min(blocks,60 if radio else 40)
            with patch.object(rt_group,"start",arm):
                try:
                    await asyncio.wait_for(m._broadcast_loop(NS(stdout=reader),1),15)
                    self.assertEqual(m._last_failure,"ffmpeg_stream_ended")
                    self.assertEqual(m._sequence,blocks)
                    self.assertEqual(m._silence_fill_events,0)
                    self.assertEqual(m._rt_extra_chunks,143-(60 if radio else 40) if blocks>8 else 0)
                    self.assertEqual(ticks,list(range(m._transport_batch_origin,blocks-m._rt_extra_chunks)))
                    for _,w in conns:
                        self.assertTrue(w.eof and w.data==payload)
                finally:
                    await cleanup(m)

    async def test_live_and_legacy(self):
        for enabled,available in [(True,RT_SOURCE_RESERVE),(False,95),(True,95)]:
            m=group()
            m.rt_enabled=enabled
            q=asyncio.Queue()
            for _ in range(available):q.put_nowait(b"extra")
            m._transport_batch_origin=m._sequence=m._prefill_target()
            async def pace(t): pass
            m._pace_frame=pace
            for _ in range(15):
                await m._publish_period(b"normal",q,1,allow_fill=True)
            self.assertEqual(m._rt_extra_chunks,0)
            await m._publish_period(b"normal",q,1,allow_fill=True)
            self.assertEqual(m._rt_extra_chunks,int(enabled and available>RT_SOURCE_RESERVE))
            seq=m._sequence
            await m._publish_period(b"obsolete",q,2,allow_fill=True)
            self.assertEqual(seq,m._sequence)
            m.ffmpeg=NS(returncode=0)
            m.broadcast_task=NS(done=lambda:False)
            self.assertEqual(m.ffmpeg_running,enabled)

    async def test_rejoin_full(self):
        m=group()
        m._transport_released_sequence=500
        m._pcm_history.extend((i,i.to_bytes(4,"little")*1120) for i in range(329,500))
        m.rt_rejoins=0
        epoch=rt_group.now()-(500-143)*35000
        async def running():return (1200,0,2,4480,epoch,0)
        async def standby():return (1200,0,1,0,0,0)
        sent=[]
        async def arm(goal,offset):
            self.assertEqual(len(sent[0]),65*4480)
            self.assertEqual(goal,epoch+link.origin*35000)
        async def transfer(member,data,stage):
            self.assertFalse(m._fanout_lock.locked())
            sent.append(data)
        link=NS(batch=standby,arm=arm)
        member=NS(writer=object(),rt_link=link,generation=1,detaching=False,client=NS(host="joining"))
        m.members[0]=NS(writer=object(),rt_link=NS(batch=running),ready_for_fanout=True,detaching=False)
        m._write_member_burst=transfer
        m._start_member_writer=lambda *_:None
        await rt_group.rejoin(m,member,1)
        self.assertTrue(370<=link.origin<=376)
        self.assertEqual(b"".join(sent),b"".join(data for i,data in m._pcm_history if i>=link.origin))
        self.assertEqual(member.shared_cursor,500)

    async def test_wire(self):
        for suffix,expected in [(b"",None),(b" 156800",4900)]:
            reader=asyncio.StreamReader()
            reader.feed_data(b"0 2 5 4480 0 0 0 0 0"+suffix+b"\n")
            link=rt_group.Link(reader,NS(write=lambda _:None))
            self.assertEqual(len(await link.query()),7)
            self.assertEqual(link.buffer_ms,expected)

if __name__=="__main__":
    unittest.main(verbosity=2)
