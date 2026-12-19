"""Offline regression tests for the RT2.29 line protocol (no Home Assistant)."""
import asyncio
from collections import deque
from pathlib import Path
import struct
import sys
import types
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

pkg = types.ModuleType("m1s_rt2_test")
pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/aqara_m1s_zigbee_router")]
sys.modules["m1s_rt2_test"] = pkg
from m1s_rt2_test import rt_group as rt


class ClockWire:
    """One reply per request. A timed-out read leaves a reply queued in TCP."""
    def __init__(self, misses):
        self.base = self.t = 20_000_000
        self.misses = misses
        self.queue = deque()
        self.fast = 2
        self.writes = 0

    def write(self, packet):
        self.writes += 1
        t = self.t + 500
        n = 4 + (t - self.base) // 35000
        at = self.base + (n - 4) * 35000
        self.queue.append(f"{t} 2 {n} 4480 {at} {self.base} 0 0 {t+10}\n".encode())

    async def readline(self):
        if self.misses:
            self.misses -= 1
            self.t += 1_000_000
            raise TimeoutError()
        self.t += 120 if self.fast > 0 and len(self.queue) > 1 else 1010
        self.fast -= 1
        return self.queue.popleft()


def sample(phase=0, applied=0, rtt=1800, delay=4480):
    return rtt, 0, 2, delay, 40_000_000 + phase + applied, applied


class ClockTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_five_second_error(self):
        for count in (0, 1, 2, 3):
            wire = ClockWire(count)
            link = rt.Link(wire, wire)
            with patch.object(rt, "now", lambda: wire.t):
                for _ in range(count):
                    with self.assertRaises(TimeoutError):
                        await link.query()
                    wire.t += 5_000_000
                self.assertEqual(wire.writes, min(count, 1))
                for _ in range(3):
                    reading = await link.batch()
                    self.assertEqual(reading[4] - wire.base, 0)
                    self.assertFalse(wire.queue)
                    await link.query(b'R' + bytes(4))
                    wire.t += 5_000_000
                    wire.fast = 2

    async def test_control_timeout_with_real_tcp(self):
        # The hub receives R and sends only half a line. No next Q is allowed
        # while the other half of the old acknowledgement is outstanding.
        resume = asyncio.Event()
        done = asyncio.Event()
        packets = []
        async def server(reader, writer):
            try:
                packets.append(await reader.readexactly(5))
                writer.write(b"100 2 4 4480 ")
                await writer.drain()
                await resume.wait()
                writer.write(b"100 100 0 0 101\n")
                for n in (51, 52):
                    packets.append(await reader.readexactly(1))
                    writer.write(f"1000 2 {n} 4480 999 10 0 0 1000\n".encode())
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()
                done.set()
        listener = await asyncio.start_server(server, '127.0.0.1', 0)
        async with listener:
            reader, writer = await asyncio.open_connection(*listener.sockets[0].getsockname())
            link = rt.Link(reader, writer)
            try:
                cmd = b'R' + struct.pack('<i', -3000)
                with patch.object(rt, "CONTROL_TIMEOUT", .04):
                    for packet in (cmd, b'Q'):
                        with self.assertRaises(TimeoutError):
                            await link.query(packet)
                resume.set()
                results = await asyncio.gather(link.query(), link.query())
                self.assertEqual([row[3] for row in results], [51, 52])
                self.assertEqual(packets, [cmd, b'Q', b'Q'])
                self.assertFalse(link._reply_due)
            finally:
                resume.set()
                link.close()
                await writer.wait_closed()
                await asyncio.wait_for(done.wait(), 2)

    async def test_cancel_during_monitor_does_not_break_end_of_track(self):
        reader = asyncio.StreamReader()
        sent = asyncio.Event()
        writes = []
        def write(pkt):
            writes.append(pkt)
            sent.set()
            if len(writes) == 2:
                reader.feed_data(b"41 3 10 0 0 0 0 0 41\n")
        link = rt.Link(reader, NS(write=write))
        task = asyncio.create_task(link.query())
        await sent.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        reader.feed_data(b"33 2 10 4480 32 0 0 0 33\n")
        pcm = NS(drain=lambda: asyncio.sleep(0))
        pcm.write_eof = lambda: setattr(pcm, "finished", True)
        await asyncio.wait_for(link.drain(pcm), 1)
        self.assertTrue(pcm.finished)
        self.assertEqual(writes, [b'Q', b'Q'])

    async def test_bad_line_consumed_only_once(self):
        reader = asyncio.StreamReader()
        lines = iter([b'bad line\n', b'10 1 0 0 0 0 0 0 10\n'])
        link = rt.Link(reader, NS(write=lambda _: reader.feed_data(next(lines))))
        with self.assertRaises(ValueError):
            await link.query()
        await link.ready()

    async def test_stale_pcm_or_impossible_rtt(self):
        for at, sent in ((1, 500000), (500000, 900000), (500000, 499999)):
            reader = asyncio.StreamReader()
            def write(_):
                reader.feed_data(f"500000 2 10 4480 {at} 0 0 0 {sent}\n".encode())
            link = rt.Link(reader, NS(write=write))
            with self.assertRaises(ConnectionError):
                await link.batch()

    async def test_one_outlier_and_join_origin(self):
        link = rt.Link(None, None)
        link.origin = 100
        replies = iter([(500, 300, 2, 4, 4480, 110000, 0)] +
                       [(1000, 300, 2, 4, 4480, 1000000, 0)] * 10)
        async def query():
            return next(replies)
        link.query = query
        row = await link.batch()
        self.assertEqual(row[4], 1000000 - 300 - 100 * 35000)

    def test_conflicting_clocks(self):
        self.assertEqual(rt._running_clocks([(0, sample()), (1, sample(5000000))], 8000), [])
        peers = [(0, sample()), (1, sample(2000, applied=900000, delay=8960)),
                 (2, sample(5012816)), (3, TimeoutError()), (4, sample(rtt=14000))]
        self.assertEqual(rt._running_clocks(peers, 10000), peers[:2])

    async def test_monitor_six_hubs(self):
        values = [0, -1591, 2303, -96047, 427, -78]
        links = [rt.Link(None, NS(is_closing=lambda: False)) for _ in values]
        manager = NS(_generation=1, rt_finishing=False,
                     ready_members=[NS(rt_link=link) for link in links])
        commands = [[] for _ in links]
        cycle = 0
        for i, link in enumerate(links):
            async def batch(index=i):
                if cycle == 2 and index == 3:
                    return sample(4915616)
                if cycle == 3 and index == 0:
                    return sample(5012816)
                if cycle == 4 and index == 1:
                    raise TimeoutError()
                return sample(values[index])
            async def query(packet, index=i):
                self.assertEqual(packet[0:1], b'R')
                commands[index].append((cycle, struct.unpack('<i', packet[1:])[0]))
            link.batch = batch
            link.query = query
        async def tick(_):
            nonlocal cycle
            if cycle == 2:
                self.assertIsNone(links[3].delta)
            if cycle == 3:
                self.assertTrue(all(link.delta is None for link in links))
            cycle += 1
            if cycle > 5:
                manager.rt_finishing = True
        with patch.object(rt, 'asyncio', NS(sleep=tick, gather=asyncio.gather)):
            await rt.monitor(manager, 1)
        self.assertEqual([i for i, _ in commands[3]], [1, 4, 5])
        self.assertEqual([i for i, _ in commands[1]], [1, 2, 5])
        self.assertTrue(all(v < 0 for _, v in commands[3]))
        self.assertEqual(links[3].delta, -96.047)
        self.assertEqual([link.delta for link in links], [v / 1000 for v in values])
        self.assertTrue(all(abs(o[2]) < 140000 for l in links for o in l.servo.obs))

    async def test_common_start_and_generation_change(self):
        arms = []
        links = []
        for i in range(6):
            link = rt.Link(None, NS(is_closing=lambda: False))
            async def query(packet=b'Q', index=i):
                if packet[:1] == b'S':
                    arms.append(struct.unpack('<q', packet[1:])[0] - 100 * index)
                return (500, index * 100, 1, 0, 0, 0, 0)
            link.query = query
            links.append(link)
        await rt.start(links)
        self.assertEqual(len(arms), 6)
        self.assertEqual(len(set(arms)), 1)
        manager = NS(_generation=1, rt_finishing=False,
                     ready_members=[NS(rt_link=l) for l in links])
        async def invalidate():
            manager._generation = 2
            return sample()
        for link in links:
            link.batch = invalidate
        with patch.object(rt, 'asyncio', NS(sleep=lambda _: asyncio.sleep(0), gather=asyncio.gather)):
            await rt.monitor(manager, 1)
        self.assertTrue(all(link.delta is None for link in links))


if __name__ == '__main__':
    unittest.main(verbosity=2)
