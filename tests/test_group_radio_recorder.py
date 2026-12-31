"""Regression tests for the group Recorder filter and elastic radio queue."""
from __future__ import annotations

import ast
import asyncio
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from test_group_cohort_alignment import FakeHass, FakeWriter, ROOT, module as core
from test_rt2_buffer import cleanup, group, rt_group


def group_entity():
    """Load the entity's actual exclusion declaration and live attributes."""
    tree = ast.parse((ROOT / "media_group.py").read_bytes())
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == "AqaraM1SMediaGroup")
    cls.bases = []
    cls.body = [
        node for node in cls.body
        if (isinstance(node, ast.Assign) and node.targets[0].id == "_unrecorded_attributes")
        or getattr(node, "name", "") == "extra_state_attributes"
    ]
    ns = {}
    exec(compile(ast.Module([cls], []), "group_entity", "exec"), ns)
    return ns[cls.name]()


def size(values):
    return len(json.dumps(values, separators=(",", ":"), ensure_ascii=False).encode())


def sample_group(count):
    manager = core.AqaraM1SMediaGroupManager(FakeHass())
    manager.media_id = core.RADIO_BROWSER_MEDIA_PREFIX + "station"
    manager.media_title = "Test radio"
    manager.volume = 0.0455
    manager.muted = manager.desired_playing = manager.rt_enabled = True
    manager._sequence = 123456
    for i in range(count):
        member = core.GroupMember(
            entry_id=str(i).zfill(26), name=f"Aqara M1S Zigbee Router Room {i}",
            client=NS(host=f"192.0.2.{i+1}"), coordinator=NS(last_update_success=True),
            writer=FakeWriter(), generation=1, ready_for_fanout=True,
            shared_cursor=manager._sequence, local_audio=NS(applied_level=0.15),
        )
        member.selected = True
        member.state = "playing_group"
        member.rt_link = NS(
            buffer_ms=4900, buffer_at=core.rt_group.now(), remaining_ms=lambda: 4800,
            confirmed_age_ms=lambda: 120, delta=10000,
        )
        member.last_receiver_health = manager._parse_group_receiver_health(
            "ESTABLISHED\nstate: RUNNING\ndelay: 1200\navail: 480\n"
            "avail_max: 850\nbuffer_size: 1500"
        )
        member.last_receiver_health.update(probe_duration_seconds=0.052, sample_monotonic=15034.12)
        manager.members[member.entry_id] = member
    entity = group_entity()
    entity.manager = manager
    live = dict(
        entity.extra_state_attributes, media_content_id=manager.media_id,
        media_content_type=manager.media_type, media_title=manager.media_title,
        friendly_name="M1S Media Group", device_class="speaker", supported_features=123456,
    )
    recorded = {k: v for k, v in live.items() if k not in entity._unrecorded_attributes}
    return entity, live, recorded


class RecorderTests(unittest.TestCase):
    def test_group_history_keeps_resume_controls_and_members(self):
        for count in (1, 6, 12, 24):
            with self.subTest(count=count):
                entity, live, recorded = sample_group(count)
                self.assertIsInstance(entity._unrecorded_attributes, frozenset)
                self.assertLess(size(recorded), 12 * 1024)
                if count >= 12:
                    self.assertGreater(size(live), 16384)
                for key in ("last_media_id", "last_media_type", "last_media_title",
                            "volume_level", "is_volume_muted", "resume_after_restart",
                            "selected_hubs", "active_hubs", "ready_hubs", "muted_hubs",
                            "group_receiver", "rebuffer_events", "silence_fill_events"):
                    self.assertEqual(recorded[key], live[key])
                self.assertEqual(len(recorded["active_hubs"]), count)
                self.assertEqual(len(live["member_receiver_health"]), count)
                for key in ("member_diagnostics_by_entry_id", "member_receiver_health",
                            "rt2_remaining_ms", "stream_sequence", "source_buffer_ms"):
                    self.assertIn(key, entity.extra_state_attributes)
                    self.assertNotIn(key, recorded)
                self.assertFalse(any(isinstance(v, dict) for v in recorded.values()))


class SourceTests(unittest.IsolatedAsyncioTestCase):
    def test_only_confirmed_online_radio_can_expand(self):
        url = "https://example.invalid/audio"
        for source, resolved in (
            ("media-source://media_source/local/usb/track.mp3", url),
            ("file:///media/usb/track.wav", "file:///media/usb/track.wav"),
            (url, url), (core.RADIO_BROWSER_MEDIA_PREFIX + "test", "file:///media/test"),
            ("https://example.invalid/stream/session/2.wav", url),
            ("https://example.invalid/audio/abc/def/1", url),
        ):
            with self.subTest(source=source):
                q = core.GroupSourceBuffer(source, resolved)
                q.playing = True
                for _ in range(114):
                    q.put_nowait(b"block")
                with self.assertRaises(asyncio.QueueFull):
                    q.put_nowait(b"excess")
                self.assertEqual(q.limit_chunks, 114)

    async def test_radio_starts_small_grows_only_on_surplus_and_blocks_at_cap(self):
        q = core.GroupSourceBuffer(core.RADIO_BROWSER_MEDIA_PREFIX + "id", "https://test.invalid")
        for i in range(114):
            await q.put(bytes([i]))
        self.assertTrue(q.full())
        self.assertEqual(q.limit_chunks, 114)
        q.playing = True
        self.assertEqual(q.get_nowait(), b"\x00")
        self.assertEqual(q.limit_chunks, 114)
        await q.put(b"extra")
        self.assertEqual(q.limit_chunks, 143)
        while not q.full():
            await q.put(b"extra")
        self.assertEqual(q.qsize(), 428)
        self.assertLessEqual(q.qsize() * core.GROUP_TRANSPORT_PERIOD_MS, 15000)
        pending = asyncio.create_task(q.put(b"last"))
        await asyncio.sleep(0)
        self.assertFalse(pending.done())
        self.assertEqual(q.get_nowait(), b"\x01")
        await asyncio.wait_for(pending, 1)
        self.assertEqual(q.qsize(), 428)

    async def test_icy_confirmation_is_local_to_this_stream(self):
        manager = core.AqaraM1SMediaGroupManager(FakeHass())
        manager.desired_playing = True
        manager.media_id = manager.media_url = "https://example.invalid/live"
        manager._signal_update = lambda: None
        manager._source_queue = q = core.GroupSourceBuffer(manager.media_id, manager.media_url)
        callbacks = []

        async def watch(session, url, callback):
            callbacks.append(callback)

        with patch.object(core, "watch_icy_metadata", watch, create=True), patch.object(
            core, "async_get_clientsession", lambda hass: None, create=True
        ):
            manager._start_metadata(manager._generation)
            await manager.metadata_task
        callbacks[0](None, None, None)
        manager.update_external_metadata(manager.media_id, "Track", "Artist", "Channel")
        self.assertFalse(q.radio)
        callbacks[0](None, None, "Radio test")
        self.assertTrue(q.radio)
        manager._generation += 1
        manager._source_queue = core.GroupSourceBuffer(manager.media_id, manager.media_url)
        callbacks[0]("Old song", None, "Radio test")
        self.assertFalse(manager._source_queue.radio)

    async def test_real_broadcast_gap_refill_twelve_identical_receivers(self):
        """Virtual 35 ms ticks, real queue, producer, fanout and TCP batch writers."""
        asyncio.get_running_loop().set_debug(False)
        reader = asyncio.StreamReader()
        blocks = 1000
        payload = b"".join(i.to_bytes(4, "little") * 1120 for i in range(1, blocks + 1))
        startup = core.GROUP_PREBUFFER_CHUNKS
        self.assertEqual(startup, 71)
        self.assertEqual(core.PLAYOUT_REBASE_THRESHOLD_SECONDS, 4)
        self.assertEqual(core.SHARED_FANOUT_SECONDS, 6)
        self.assertEqual(rt_group.BUFFER_CHUNKS, 143)
        self.assertEqual(rt_group.BUFFER_MS, 5005)
        reader.feed_data(payload[:startup * core.CHUNK_BYTES])

        class Sink:
            def __init__(self):
                self.data = bytearray()
                self.eof = False

            def write(self, data):
                assert not self.eof
                self.data.extend(data)

            async def drain(self):
                pass

        async def finish(writer):
            writer.eof = True

        connections = [(NS(drain=finish, writer=NS(is_closing=lambda: True)), Sink())
                       for _ in range(12)]
        m = group(connections)
        ticks = []
        observed = []
        # 60 blocks of RT2 prefill, one dequeued for playback, 428 in HA.
        end = (60 + 1 + 428) * core.CHUNK_BYTES

        async def arm(links):
            self.assertEqual(len(links), 12)
            self.assertEqual(m._source_queue.limit_chunks, 114)
            self.assertFalse(m._source_queue.playing)
            for _, sink in connections:
                self.assertEqual(sink.data, payload[:60 * core.CHUNK_BYTES])
            reader.feed_data(payload[startup * core.CHUNK_BYTES:end])
            return 5000000

        async def pace(tick):
            ticks.append(tick)
            if tick in (60, 361):
                # The sender catches up in a burst, then stops sending.
                for _ in range(4000):
                    if m._source_queue.qsize() == 428:
                        break
                    await asyncio.sleep(0)
                observed.append(m._source_queue.qsize())
            if tick == 360:  # no new source data for 300 periods = 10.5 seconds
                observed.append(m._source_queue.qsize())
                reader.feed_data(payload[end:])
                reader.feed_eof()
            for _ in range(5):
                await asyncio.sleep(0)

        m._pace_frame = pace
        try:
            with patch.object(rt_group, "start", arm):
                await asyncio.wait_for(m._broadcast_loop(NS(stdout=reader), 1), 15)
            self.assertEqual(m._last_failure, "ffmpeg_stream_ended")
            self.assertEqual(len(observed), 3)
            self.assertEqual((observed[0], observed[2]), (428, 428))
            self.assertTrue(0 < observed[1] <= 128)
            self.assertEqual(m._rt_extra_chunks, 143 - 60)
            self.assertEqual(ticks, list(range(60, blocks - m._rt_extra_chunks)))
            self.assertEqual((m._sequence, m._rebuffer_events, m._silence_fill_events),
                             (blocks, 0, 0))
            self.assertEqual(m._clock_rebase_count, 0)
            self.assertEqual(m._rt_epoch_us, 5000000)
            self.assertIsNone(m._source_queue)
            for _, sink in connections:
                self.assertTrue(sink.eof)
                self.assertTrue(sink.data == payload)
        finally:
            await cleanup(m)

    async def test_cancel_full_queue_does_not_replace_next_session(self):
        m = group()
        reader = asyncio.StreamReader()
        reader.feed_data(bytes(core.CHUNK_BYTES * 500))
        waiting = asyncio.Event()

        async def prime(q, generation):
            while not q.full():
                await asyncio.sleep(0)
            waiting.set()
            await asyncio.Event().wait()

        m._prime_initial_cohort = prime
        task = asyncio.create_task(m._broadcast_loop(NS(stdout=reader), 1))
        try:
            await asyncio.wait_for(waiting.wait(), 3)
            m._generation += 1
            replacement = core.GroupSourceBuffer("file", "file")
            m._source_queue = replacement
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertIs(m._source_queue, replacement)
            self.assertEqual(replacement.qsize(), 0)
            self.assertTrue(all(t.done() for t in m.tasks))
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await cleanup(m)
