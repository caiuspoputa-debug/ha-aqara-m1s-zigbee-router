"""Exercise actual transport code without requiring an HA installation."""
from __future__ import annotations
import ast, asyncio, logging, pathlib, sys, time, types, unittest
from collections import deque
from contextlib import suppress
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

root = pathlib.Path(__file__).resolve().parents[1] / "custom_components/aqara_m1s_zigbee_router"
pkg = types.ModuleType("m1s_rt2_test")
pkg.__path__ = [str(root)]
sys.modules["m1s_rt2_test"] = pkg
from m1s_rt2_test import rt_group
from m1s_rt2_test.const import CONF_ZIGBEE_ROLE, DOMAIN
from m1s_rt2_test.audio_batch import next_batch_boundary
from m1s_rt2_test.group_sync import decide_group_sync_recovery
_LOGGER = logging.getLogger("test")
source = ast.parse((root / "media_group.py").read_bytes())
manager = next(n for n in source.body if getattr(n, "name", "") == "AqaraM1SMediaGroupManager")
methods = set("""
    _apply_live_pcm_gain _publish_period _pace_frame _prefill_target _prime_initial_cohort
    _fanout_frame _flush_fanout_tail _broadcast_loop _write_member_burst _member_payload
    _member_writer_loop _member_chunk ffmpeg_running ready_members active_members
    _reconcile_loop _rt2_recovery_ms _schedule_rt_join
    _startup_configured_member_count _startup_membership_settled
    _startup_selected_members _startup_cohort_receivers_ready _startup_restore_timed_out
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
source_buffer = next(n for n in source.body if getattr(n, "name", "") == "GroupSourceBuffer")
exec(compile(ast.Module([source_buffer,manager],[]), "transport", "exec"))

def group(connections=(), radio=True):
    m = AqaraM1SMediaGroupManager()
    m.members = {i:NS(writer=w, rt_link=l, entry_id=i, generation=1, ready_for_fanout=False,
                       diagnostic_name=str(i), detaching=False, lag_peak_chunks=0,
                       lag_since_monotonic=None, prepare_task=None, consecutive_drain_timeouts=0,
                       rt_buffer_deferrals=0, stale_health_samples=0, aligned_since_monotonic=None,
                       selected=True, state="playing_group", was_online=True, receiver_health_task=None, prepare_failures=0,
                       last_health_probe_monotonic=float("inf"))
                 for i,(l,w) in enumerate(connections)}
    m.rt_enabled = m.desired_playing = True
    m._rt_epoch_us = None
    m.rt_rejoins = m.rt_history_rejoins = 0
    m.individual_intent, m.sound_intent = set(), set()
    m._shutting_down = m.rt_finishing = m._source_rebuffering = False
    m._cohort_realigning=False
    m._member_online=lambda member: True
    m.ffmpeg=NS(returncode=None)
    m.reconcile_task=None
    m._update_adaptive_sync_rates=lambda:None
    m._intent_generation = m._generation = 1
    m.media_id = RADIO_BROWSER_MEDIA_PREFIX+"test" if radio else "file"
    m.media_url = "https://example.invalid/radio" if radio else "file"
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

class StartupRestore(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.entries = [NS(data={CONF_ZIGBEE_ROLE: "router"}, disabled_by=None)
                        for _ in range(6)]
        self.entries.append(NS(data={CONF_ZIGBEE_ROLE: "coordinator"}, disabled_by=None))
        m = self.m = group([(None, object()) for _ in range(6)])
        m.hass.config_entries = NS(async_entries=Mock(return_value=self.entries))
        m.ffmpeg = None
        m.broadcast_task = None
        m.media_url = "test-station"
        m._lock = asyncio.Lock()
        m._signal_update = lambda: setattr(m, "_shutting_down", True)
        m._start_ffmpeg_locked = AsyncMock()
        m._membership_last_change_monotonic = 100
        m._startup_restore_pending = True
        m._startup_restore_deadline_monotonic = 100 + STARTUP_RESTORE_MAX_WAIT_SECONDS
        m._startup_restore_fallback_reason = None

    async def tick(self, elapsed):
        self.m._shutting_down = False
        with patch.dict(globals(), time=NS(monotonic=lambda: 100 + elapsed),
                        asyncio=NS(sleep=AsyncMock(), current_task=asyncio.current_task)):
            await self.m._reconcile_loop()

    async def test_six_routers_and_coordinator_start_together_after_settling(self):
        self.assertEqual(self.m._startup_configured_member_count(), 6)
        self.m.hass.config_entries.async_entries.assert_called_with(DOMAIN)
        await self.tick(STARTUP_COHORT_SETTLE_SECONDS - 0.1)
        self.m._start_ffmpeg_locked.assert_not_awaited()
        await self.tick(STARTUP_COHORT_SETTLE_SECONDS)
        self.m._start_ffmpeg_locked.assert_awaited_once()
        self.assertIsNone(self.m._startup_restore_fallback_reason)
        self.assertFalse(self.m._startup_restore_pending)

    async def test_missing_router_still_has_startup_window(self):
        self.entries.append(NS(data={CONF_ZIGBEE_ROLE: "router"}, disabled_by=None))
        await self.tick(29.9)
        self.m._start_ffmpeg_locked.assert_not_awaited()
        await self.tick(30)
        self.m._start_ffmpeg_locked.assert_awaited_once()
        self.assertIn("membership_not_settled", self.m._startup_restore_fallback_reason)

    async def test_disabled_entry_is_skipped_but_unknown_role_still_counts(self):
        self.entries.append(NS(data={}, disabled_by="user"))
        self.assertEqual(self.m._startup_configured_member_count(), 6)
        self.entries[-1].disabled_by = None
        await self.tick(3)
        self.m._start_ffmpeg_locked.assert_not_awaited()
        self.entries[-1].data[CONF_ZIGBEE_ROLE] = "coordinator"
        await self.tick(4)
        self.m._start_ffmpeg_locked.assert_awaited_once()

    async def test_selected_router_must_be_online(self):
        self.m._member_online = lambda member: member.entry_id != 2
        await self.tick(3)
        self.m._start_ffmpeg_locked.assert_not_awaited()
        self.m._member_online = lambda member: True
        await self.tick(4)
        self.m._start_ffmpeg_locked.assert_awaited_once()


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

class HistoryRecovery(unittest.IsolatedAsyncioTestCase):
    """Recreate loss of all six RT2 sockets without restarting the source."""
    def setup_group(self, count=6, end=54500, lead=143):
        self.stamp = 3_000_000_000
        self.end = end
        self.epoch = self.stamp - (end-lead)*35000
        self.sent = [bytearray() for _ in range(count)]
        async def prepared():
            return (1200,0,1,0,0,0)
        def link():
            l = NS(batch=prepared,goal=None,origin=0)
            async def arm(goal,offset):
                l.goal = goal
            l.arm = arm
            return l
        m = group([(link(),object()) for _ in range(count)])
        for i, member in m.members.items():
            member.client = NS(host=str(i))
        m._rt_epoch_us = self.epoch
        m._transport_batch_origin = 60
        m._rt_extra_chunks = lead-60
        m._transport_released_sequence = m._sequence = end
        m._pcm_history.extend((i,i.to_bytes(4,"little")*1120)
                              for i in range(max(0,end-171),end))
        async def burst(member,data,stage):
            self.assertFalse(m._fanout_lock.locked())
            self.sent[member.entry_id].extend(data)
            await asyncio.sleep(0)
        m._write_member_burst = burst
        m._start_member_writer = Mock()
        return m

    async def test_all_lost_parallel_and_staggered(self):
        for simultaneous in (True,False):
            m = self.setup_group()
            with patch.object(rt_group,"now",side_effect=lambda:self.stamp):
                if simultaneous:
                    await asyncio.gather(*(rt_group.rejoin(m,a,1) for a in m.members.values()))
                else:
                    for a in m.members.values():
                        await rt_group.rejoin(m,a,1)
                        self.stamp += 65_000
            self.assertEqual((m.rt_history_rejoins,m.rt_rejoins),(6,6))
            self.assertEqual(m._start_member_writer.call_count,6)
            self.assertEqual((m._rt_extra_chunks,m._transport_batch_origin,m._sequence),(83,60,self.end))
            for i,a in m.members.items():
                link = a.rt_link
                self.assertEqual(link.goal-link.origin*35000,self.epoch)
                self.assertEqual(a.shared_cursor,self.end)
                self.assertTrue(115 <= self.end-link.origin <= 143)
                self.assertEqual(self.sent[i],b"".join(v for j,v in m._pcm_history if j>=link.origin))
                self.assertEqual((self.end-link.origin)*35000+link.goal-3_000_000_000,5_005_000)

    async def test_partial_fill_then_progressive_growth(self):
        m = self.setup_group(1,end=87,lead=62)
        with patch.object(rt_group,"now",return_value=self.stamp):
            await rt_group.rejoin(m,m.members[0],1)
        self.assertEqual(len(self.sent[0])//4480,46)
        self.assertEqual(m._rt_extra_chunks,2)
        async def pace(t): pass
        m._pace_frame=pace
        q=asyncio.Queue()
        for _ in range(114):q.put_nowait(bytes(4480))
        for _ in range(800):
            await m._publish_period(bytes(4480),q,1,allow_fill=True)
        self.assertEqual((m._rt_extra_chunks,q.qsize()),(83,33))

    async def test_no_fabricated_reference_or_obsolete_audio(self):
        for fault in ("no_epoch","stop","replace","rebase","finish","hole","short","bad_peer","expired_peer"):
            m = self.setup_group(2)
            a,b = m.members.values()
            if fault=="no_epoch":m._rt_epoch_us=None
            if fault=="stop":m.desired_playing=False
            if fault=="finish":m.rt_finishing=True
            if fault=="hole":m._pcm_history.pop()
            if fault=="short":m._pcm_history=deque(list(m._pcm_history)[-4:])
            if fault=="replace":
                async def replace(*args,**kwargs):m._generation+=1
                m._write_member_burst=replace
            if fault=="rebase":
                async def rebase(*args,**kwargs):m._rt_epoch_us+=7000000
                m._write_member_burst=rebase
            if fault in ("bad_peer","expired_peer"):
                b.ready_for_fanout=True
                b.rt_link.origin=self.end-143
                b.rt_link.goal=self.stamp+(250000 if fault=="bad_peer" else 0)
            with patch.object(rt_group,"now",return_value=self.stamp):
                with self.assertRaises(ConnectionError,msg=fault):
                    await rt_group.rejoin(m,a,1)
            self.assertIsNone(a.rt_link.goal)
            self.assertEqual(m.rt_history_rejoins,0)
            m._start_member_writer.assert_not_called()

    async def test_healthy_peer_always_sets_the_clock(self):
        m = self.setup_group(2)
        a,b = m.members.values()
        b.ready_for_fanout=True
        async def peer():return (1200,0,2,4480,self.epoch+97000,0)
        b.rt_link.batch=peer
        with patch.object(rt_group,"now",return_value=self.stamp):
            await rt_group.rejoin(m,a,1)
        self.assertEqual(a.rt_link.goal-a.rt_link.origin*35000,self.epoch+97000)
        self.assertEqual(m.rt_history_rejoins,0)
        self.assertEqual(len(self.sent[1]),0)

    async def test_rebase_keeps_relative_timeline(self):
        m = self.setup_group(1)
        m._playout_epoch_monotonic=50
        m._rt_epoch_us=52_380_000
        with patch.dict(globals(),time=NS(monotonic=lambda:60.0),
                        asyncio=NS(sleep=AsyncMock())):
            await m._pace_frame(0)
        self.assertEqual(m._clock_rebase_count,1)
        self.assertEqual(m._rt_epoch_us-round(m._playout_epoch_monotonic*1e6),2_380_000)

class Recovery(unittest.IsolatedAsyncioTestCase):
    async def report(self, ms=4970, *, state=2, age=1000, delay=4480, now=None):
        reader=asyncio.StreamReader()
        writer=NS(write=Mock(),is_closing=lambda:False, close=Mock())
        link=rt_group.Link(reader,writer)
        suffix=f" {ms*32}" if ms is not None else ""
        reader.feed_data(f"900000 {state} 150 {delay} {900000-age} 10 0 0 900000{suffix}\n".encode())
        if now is None:
            await link.query()
        else:
            with patch.object(rt_group,'now',side_effect=[now,now+70000]):
                await link.query()
        return link

    def setup_members(self, links, lags):
        m=group([(l,NS(is_closing=lambda:False,write=Mock(),drain=AsyncMock())) for l in links])
        m._pcm_history.extend((i,bytes([i])) for i in range(150))
        m._transport_released_sequence=150
        for member,lag in zip(m.members.values(),lags):
            member.ready_for_fanout=True
            member.shared_cursor=150-lag//35
        m._schedule_isolate_member=Mock()
        return m

    async def check_once(self,m):
        m._signal_update=lambda:setattr(m,"_shutting_down",True)
        with patch.dict(globals(),RECONCILE_SECONDS=1.0,
                        asyncio=NS(sleep=AsyncMock(),current_task=asyncio.current_task)):
            await m._reconcile_loop()

    async def test_real_incident_and_individual_budget(self):
        for low in (None,1):
            links=[await self.report(450 if i==low else 4940) for i in range(6)]
            m=self.setup_members(links,[1155,1680,1575,0,1470,0])
            before=[v.shared_cursor for v in m.members.values()]
            await self.check_once(m)
            self.assertEqual(before,[v.shared_cursor for v in m.members.values()])
            if low is None:
                m._schedule_isolate_member.assert_not_called()
                self.assertEqual([v.rt_buffer_deferrals for v in m.members.values()],[1,1,1,0,1,0])
            else:
                m._schedule_isolate_member.assert_called_once()
                self.assertIs(m._schedule_isolate_member.call_args.args[0],m.members[low])

    async def test_bounded_age_and_round_trip(self):
        link=await self.report(4970,age=20000,now=1000000)
        with patch.object(rt_group,"now",return_value=1070000):
            self.assertEqual(link.recovery_ms(1680),2825)
            self.assertEqual(link.recovery_ms(0),4380)
            self.assertEqual(link.recovery_ms(4550),0)
        with patch.object(rt_group,"now",return_value=4000000):
            self.assertEqual(link.recovery_ms(1680),1450)
        with patch.object(rt_group,"now",return_value=5100000):
            self.assertEqual(link.recovery_ms(1155),350)
        with patch.object(rt_group,"now",return_value=5450000):
            self.assertEqual(link.recovery_ms(1155),0)

    async def test_control_loss_cannot_refill_or_erase_pcm(self):
        link=await self.report(4970,age=20000,now=1000000)
        deadline=link._reserve_until
        with patch.object(rt_group,"CONTROL_TIMEOUT",0.005):
            await link._sample_buffer()
        self.assertTrue(link._reply_due)
        link.reader.feed_data(b"900000 2 151 4480 900000 0 0 0 900000 160160\n")
        for line in (b"bad", b"1000000 2 150 4480 900000 0 0 0 1000000 160160",
                     b"2000000 2 151 4480 1100000 0 0 0 2000000 160160",
                     b"2100000 2 152 0 2100000 0 0 0 2100000 160160",
                     b"2200000 2 153 4480 2200000 0 0 0 2200000"):
            link.reader.feed_data(line+b"\n")
            with patch.object(rt_group,"now",return_value=3000000):
                await link._sample_buffer()
                self.assertEqual(link._reserve_until,deadline)
                self.assertEqual(link.recovery_ms(1785),2450)
        self.assertFalse(link._reply_due)
        with patch.object(rt_group,"now",return_value=6000000):
            self.assertEqual(link.recovery_ms(1785),0)
            link.reader.feed_data(b"4000000 2 175 4480 3999000 0 0 0 4000000 148800\n")
            await link.query()
            self.assertEqual(link.remaining_ms(),4649)

    async def test_confirmed_empty_stop_regression_and_smaller_report(self):
        for state,n,frames,remaining in ((2,151,0,0),(3,151,160000,0),(2,1,160000,0),(2,150,3200,100)):
            link=await self.report(now=1000000)
            link.reader.feed_data(f"2000000 {state} {n} 4480 1999000 0 0 0 2000000 {frames}\n".encode())
            with patch.object(rt_group,"now",return_value=2100000):
                await link.query()
                self.assertEqual(link.remaining_ms(),remaining)
                self.assertEqual(link.recovery_ms(1200),0)

    async def test_offline_control_gap_recovery_and_expiry(self):
        link=await self.report(4970,age=20000,now=1000000)
        m=self.setup_members([link],[1785])
        a=m.members[0]
        online=False
        m._member_online=m._eligible=lambda _:online
        with patch.object(rt_group,"now",return_value=5100000), patch.object(link,"sample_if_due"):
            await self.check_once(m)
            self.assertEqual(a.rt_last_recovery["budget_ms"],350)
            self.assertFalse(a.was_online)
            online=True
            m._shutting_down=False
            a.shared_cursor=150
            await self.check_once(m)
            self.assertTrue(a.was_online)
            self.assertEqual(a.state,"playing_group")
            m._schedule_isolate_member.assert_not_called()
        online=False
        m._shutting_down=False
        with patch.object(rt_group,"now",return_value=5500000), patch.object(link,"sample_if_due"):
            await self.check_once(m)
            m._schedule_isolate_member.assert_called_once()
            self.assertEqual(a.rt_last_recovery["reason"],"no_safe_reserve")

    async def test_explicit_intent_wins_even_during_offline(self):
        for intent in ("remove","individual_intent","sound_intent","finishing"):
            m=self.setup_members([await self.report()],[0])
            m._member_online=m._eligible=lambda _:False
            if intent=="remove":m.members[0].selected=False
            elif intent=="finishing":m.rt_finishing=True
            else:getattr(m,intent).add(0)
            await self.check_once(m)
            m._schedule_isolate_member.assert_called_once()

    async def test_missing_stale_closed_and_unhealthy(self):
        for kwargs in (dict(ms=None),dict(ms=0),dict(state=3),dict(age=110000),dict(delay=0)):
            link=await self.report(**kwargs)
            self.assertEqual(link.recovery_ms(1400),0)
        for scenario in ("stale","history","legacy","closed","control","reset","expired"):
            link=await self.report()
            m=self.setup_members([link],[1470])
            a=m.members[0]
            if scenario=="stale":a.stale_health_samples=1
            if scenario=="history":a.shared_cursor=-1
            if scenario=="legacy":m.rt_enabled=False
            if scenario=="closed":a.writer.is_closing=lambda:True
            if scenario=="control":link.reader.feed_eof()
            if scenario=="reset":link.reader.set_exception(ConnectionResetError())
            if scenario=="expired":link._reserve_until-=5100000
            await self.check_once(m)
            m._schedule_isolate_member.assert_called_once()
            self.assertEqual(a.rt_buffer_deferrals,0)

    async def test_tcp_retry_exactly_once_and_never_resend(self):
        for failure,ms,count,isolated in ((None,4970,3,False),(TimeoutError,4970,3,True),
                                           (None,120,2,True),(ConnectionError,4970,3,True)):
            link=await self.report(ms)
            m=self.setup_members([link],[210])
            a=m.members[0]
            a.writer.drain.side_effect=[TimeoutError,TimeoutError,failure]
            task=asyncio.create_task(m._member_writer_loop(a,1))
            for _ in range(40):
                await asyncio.sleep(0)
                if task.done():break
            self.assertEqual(a.writer.drain.await_count,count)
            self.assertEqual(a.writer.write.call_count,2)
            self.assertEqual(b"".join(c.args[0] for c in a.writer.write.call_args_list),bytes(range(144,150)))
            self.assertEqual(m._schedule_isolate_member.called,isolated)
            if not isolated:
                self.assertEqual(a.consecutive_drain_timeouts,0)
                a.generation+=1
                task.cancel()
            await asyncio.gather(task,return_exceptions=True)

    async def test_probe_coalescing_and_close(self):
        link=await self.report()
        m=group()
        link.sample_if_due(m.hass)
        self.assertEqual(len(m.tasks),0)
        link.buffer_at-=900000
        link.sample_if_due(m.hass)
        link.sample_if_due(m.hass)
        self.assertEqual(len(m.tasks),1)
        await asyncio.sleep(0)
        link.close()
        await cleanup(m)
        self.assertTrue(m.tasks[0].cancelled())
        self.assertEqual(link.recovery_ms(0),0)

    async def timed_read(self, link, start, end, remote, at, n, ms=4963, first=1000):
        link.reader.feed_data(
            f"{remote} 2 {n} 4480 {at} {first} 0 0 {remote} {ms*32}\n".encode()
        )
        with patch.object(rt_group, "now", side_effect=[start, end]):
            return await link.query()

    async def reference(self):
        link = rt_group.Link(asyncio.StreamReader(), NS(write=Mock(), close=Mock(),
                                                        is_closing=lambda:False))
        # Receiver clock is 20 seconds ahead, with 1 ms in each direction.
        await self.timed_read(link, 1_000_000, 1_002_000, 21_001_000, 21_000_000, 300)
        return link

    async def test_no_ack_does_not_invent_pcm_from_the_sender_cursor(self):
        link = await self.reference()
        m = self.setup_members([link], [1155])
        a = m.members[0]
        with patch.object(rt_group, "now", return_value=5_261_000):
            self.assertEqual(m._rt2_recovery_ms(a), 201)
        d = a.rt_last_recovery
        self.assertEqual([d[k] for k in ("lag_ms", "confirmed_ms", "sample_age_ms",
                                        "remaining_ms", "budget_ms")],
                         [1155, 4963, 4262, 701, 201])
        a.shared_cursor = 150
        with patch.object(rt_group, "now", return_value=6_000_000):
            self.assertEqual(m._rt2_recovery_ms(a), 0)
            self.assertEqual(a.rt_last_recovery["remaining_ms"], 0)

    async def test_request_latency_corrects_only_the_buffer(self):
        link = await self.reference()
        # 800 ms in transit, but the hub took its snapshot just 20 ms ago.
        row = await self.timed_read(link, 2_000_000, 2_805_000, 22_800_000, 22_785_000, 351)
        self.assertEqual(row, (805000, 20397500, 2, 351, 4480, 22785000, 0))
        self.assertTrue(4935 <= link.remaining_ms(2_805_000) <= 4943)
        self.assertTrue(20 <= link.confirmed_age_ms(2_805_000) <= 28)
        self.assertGreater(link._transit_credit_us, 780_000)
        self.assertIsNone(link.delta)
        self.assertIsNone(link.goal)
        self.assertFalse(link.servo.obs)
        self.assertEqual(link.remaining_ms(7_805_000), 0)

    async def test_reply_latency_is_still_debited(self):
        link = await self.reference()
        await self.timed_read(link, 2_000_000, 2_805_000, 22_001_000, 21_980_000, 328)
        self.assertEqual(link._transit_credit_us, 0)
        self.assertEqual(link.confirmed_age_ms(2_805_000), 826)
        self.assertEqual(link.remaining_ms(2_805_000), 4137)

    async def test_asymmetric_delays_do_not_overstate_known_reserve(self):
        for outbound in (1, 23, 140, 400, 800):
            for inbound in (1, 35, 155, 650, 800):
                if outbound + inbound >= 1000:
                    continue
                link = await self.reference()
                read = 2_000_000 + outbound * 1000
                received = read + inbound * 1000
                periods = (read - 1_000_000) // 35_000
                capture = 1_000_000 + periods * 35_000
                await self.timed_read(link, 2_000_000, received, read + 20_000_000,
                                      capture + 20_000_000, 300 + periods)
                real = 4963 - (received - capture) // 1000
                estimate = link.remaining_ms(received)
                self.assertLessEqual(estimate, real)
                self.assertGreaterEqual(estimate, real - 9)

    async def test_reference_must_be_recent_and_consistent(self):
        for start, n, first, t, at in (
            (7_005_000,494,1000,27_805_000,27_790_000), # stale reference
            (2_000_000,351,9999,22_800_000,22_785_000), # new playout
            (2_000_000,325,1000,22_800_000,22_785_000), # inconsistent progress
            (2_000_000,360,1000,23_114_000,23_100_000), # clock jump
        ):
            link = await self.reference()
            await self.timed_read(link, start, start+805_000, t, at, n, first=first)
            self.assertEqual(link._transit_credit_us, 0)
            self.assertEqual(link._reserve_until, start - (t-at) + 4_963_000)

    async def test_no_renewal_from_same_block_after_empty(self):
        link = await self.reference()
        for ms in (0, 4963):
            await self.timed_read(link, 2_000_000, 2_805_000, 22_800_000, 22_785_000, 351, ms)
            self.assertEqual(link.remaining_ms(2_805_000), 0)
            self.assertIsNone(link.confirmed_age_ms(2_805_000))
        await self.timed_read(link, 2_820_000, 2_822_000, 22_821_000, 22_820_000, 352, 410)
        self.assertEqual(link.remaining_ms(2_822_000), 407)
        with patch.object(rt_group, "now", return_value=2_822_000):
            self.assertEqual(link.recovery_ms(1155), 0)

    async def test_half_second_sample_coalesces_and_stops(self):
        link = await self.reference()
        m = group()
        with patch.object(rt_group, "now", return_value=1_010_000):
            link.sample_if_due(m.hass)
            first = link._next_probe
            link.sample_if_due(m.hass)
            self.assertTrue(first.cancelled())
            self.assertEqual(m.tasks, [])
        with patch.object(rt_group, "now", return_value=1_510_000):
            async with link.lock:
                link._probe_if_due(m.hass)
                self.assertEqual(m.tasks, [])
            link._probe_if_due(m.hass)
            link._probe_if_due(m.hass)
            self.assertEqual(len(m.tasks), 1)
            pending = link._next_probe
            link.close()
            self.assertTrue(pending.cancelled())
        await cleanup(m)

    async def test_no_extra_poll_during_natural_end(self):
        link = await self.reference()
        m = group()
        with patch.object(rt_group, "now", return_value=1_010_000):
            link.sample_if_due(m.hass)
            pending = link._next_probe
            link.reader.feed_data(b"21010000 3 300 4480 21000000 1000 0 0 21010000 0\n")
            audio = NS(drain=AsyncMock(), write_eof=Mock())
            await link.drain(audio)
            self.assertTrue(pending.cancelled())
            self.assertEqual(link.remaining_ms(), 0)
            audio.write_eof.assert_called_once()
            self.assertEqual(m.tasks, [])
        link.close()

if __name__=="__main__":
    unittest.main(verbosity=2)
