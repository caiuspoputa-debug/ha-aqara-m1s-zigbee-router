"""Clock control for HA NEW. The PCM socket stays owned by the group manager."""
import asyncio
import logging
import statistics
import struct
import time
from .rt_servo import Servo

_LOG = logging.getLogger(__name__)
from .rt_install import BIN, REMOTE_ROOT, address

CONTROL_TIMEOUT = 1.0
PERIOD_US = 35_000
BUFFER_CHUNKS = 143
BUFFER_MS = BUFFER_CHUNKS * PERIOD_US // 1000
BUFFER_MARGIN_MS = 500
BUFFER_SAMPLE_US = 450_000
BUFFER_REFERENCE_US = 5_000_000
# A single network delay must not change the rate of the entire group.
# Allow ordinary drift and up to four full ALSA periods of disagreement.
MAX_PHASE_SPREAD_US = 4 * PERIOD_US

PID = "/tmp/m1s_group_rt1.pid"
STOP = (
    f'if [ -f {PID} ]; then p=$(cat {PID}); '
    f'case "$(readlink /proc/$p/exe)" in {BIN}|{REMOTE_ROOT}/group_rt2|{REMOTE_ROOT}/group_rt1) kill "$p" 2>/dev/null ;; esac; '
    f'rm -f {PID}; fi; '
)

def launch(host,peer):
    host,peer=address(host),address(peer)
    if host==peer:
        raise ValueError("Receiver address equals HA")
    log="/tmp/m1s_group_rt2.log"
    return (f'if test -x {BIN}; then '
            f'if test -f {log}; then mv {log} {log}.prev; fi; '
            f'{BIN} {host} {peer} </dev/null >{log} 2>&1 & echo $! >{PID}; '
            f'renice -3 -p "$(cat {PID})" >/dev/null 2>&1 || true; fi')

def now():
    return time.monotonic_ns() // 1000

class Link:
    def __init__(self,reader,writer):
        self.reader,self.writer=reader,writer
        self.lock=asyncio.Lock()
        self._reply_due = False
        self.goal=None
        self.origin=0
        self.servo=Servo()
        self.delta=None
        self.buffer_ms=None
        self.buffer_at=0
        self._reserve_until = 0
        self._reserve_block = 0
        self._reserve_at = None
        self._buffer_task = None
        self._buffer_ref = None
        self._confirmed_us = None
        self._confirmed_ms = None
        self._transit_credit_us = 0
        self._next_probe = None

    @classmethod
    async def connect(cls,host):
        for _ in range(12):
            try:
                return cls(*await asyncio.wait_for(asyncio.open_connection(host,43822),.45))
            except OSError:
                await asyncio.sleep(.05)
        raise ConnectionError("RT control unavailable")

    def _stop_sampling(self):
        if self._next_probe is not None:
            self._next_probe.cancel()
            self._next_probe = None
        if self._buffer_task is not None:
            self._buffer_task.cancel()
            self._buffer_task = None

    def close(self):
        self._stop_sampling()
        self._invalidate_reserve()
        self.writer.close()

    def control_closed(self):
        return (self.writer.is_closing() or self.reader.at_eof()
                or self.reader.exception() is not None)

    def _invalidate_reserve(self):
        self._reserve_until = 0
        self._confirmed_us = self._confirmed_ms = self._buffer_ref = None
        self._transit_credit_us = 0

    def confirmed_age_ms(self, stamp=None):
        """Age used for the reserve, including time on both sides of the link."""
        if self._confirmed_us is None:
            return None
        return max(0, ((now() if stamp is None else stamp) - self._confirmed_us) // 1000)

    def reserve_details(self, stamp):
        return {
            "confirmed_ms": self._confirmed_ms,
            "sample_age_ms": self.confirmed_age_ms(stamp),
            "timing_credit_ms": self._transit_credit_us // 1000,
        }

    def _record_reserve(self, a, b, t, u, at, n, first, duration):
        # With no usable reference, charge the full round trip as in 0.37.41.
        # A previous fast request was sent at HA time a0 BEFORE the receiver
        # read it at t0. Thus a0 + (at - t0) is another conservative time
        # for the new PCM snapshot, even when THIS request was delayed.
        earliest = a - (u - at)
        stamp = earliest
        ref = self._buffer_ref
        if ref is not None and b - a > 8_000:
            a0, t0, at0, n0, first0 = ref
            elapsed = b - a0
            if (0 < elapsed <= BUFFER_REFERENCE_US and first == first0
                    and t0 < at <= t <= u and n > n0
                    and abs(at - at0 - (n - n0) * PERIOD_US) <= 2 * PERIOD_US):
                # Allow 2 ms plus 2 ms/s for relative monotonic clock drift.
                # Reject contradictory bounds, including an apparent future sample.
                floor = a0 + (at - t0) - 2_000 - elapsed // 500
                if earliest < floor <= b - (u - at):
                    stamp = floor
        if 0 <= b - a <= 8_000 and at <= t <= u:
            self._buffer_ref = a, t, at, n, first
        self._confirmed_us = stamp
        self._confirmed_ms = self.buffer_ms
        self._transit_credit_us = stamp - earliest
        self._reserve_until = stamp + duration

    def remaining_ms(self, stamp=None):
        """Conservative PCM remaining on this connection, even during silence."""
        if not self._reserve_until or self.control_closed():
            return 0
        stamp = now() if stamp is None else stamp
        return max(0, min(BUFFER_MS, (self._reserve_until - stamp) // 1000))

    def recovery_ms(self, lag_ms, *, remaining=None):
        """Bound waiting by measured PCM, assuming no further packets arrive."""
        if remaining is None:
            remaining = self.remaining_ms()
        # Current reserve already reflects missing packets. Do not subtract
        # lag twice. Bound it separately so a stuck writer cannot wait forever.
        return max(0, min(remaining, BUFFER_MS - lag_ms) - BUFFER_MARGIN_MS)

    def sample_if_due(self, hass):
        """Use the existing control channel. Never wait in the fanout loop."""
        # The manager calls once per second. Take one extra sample half-way
        # through, even if a writer is stalled. Never build up a timer chain.
        if self._next_probe is not None:
            self._next_probe.cancel()
        if self.control_closed():
            return
        self._next_probe = asyncio.get_running_loop().call_later(
            0.5, self._probe_if_due, hass
        )
        self._probe_if_due(hass)

    def _probe_if_due(self, hass):
        if (self.lock.locked() or self.control_closed()
                or now() - self.buffer_at < BUFFER_SAMPLE_US
                or (self._buffer_task is not None and not self._buffer_task.done())):
            return
        self._buffer_task = hass.async_create_background_task(
            self._sample_buffer(), "m1s_rt2_buffer"
        )

    async def _sample_buffer(self):
        if self.lock.locked() or self.writer.is_closing():
            return
        try:
            await self.query()
        except TimeoutError:
            # Keep aging the last confirmed sample. The next query will
            # discard the delayed response via the existing ordered protocol.
            pass
        except (OSError, ValueError, RuntimeError) as exc:
            # A missed measurement neither empties nor refills the ring.
            _LOG.debug("RT2 buffer sample unavailable: %s", exc)

    async def _read_reply(self):
        # RT2.29 sends one line for every Q, S and R, without a request ID.
        # Read in this task so cancellation cannot happen between consuming a
        # line in a child task and clearing _reply_due in the parent.
        async with asyncio.timeout(CONTROL_TIMEOUT):
            line = await self.reader.readline()
            self._reply_due = False
        if not line or not line.endswith(b'\n'):
            self._invalidate_reserve()
            raise ConnectionError("RT receiver closed")
        return line

    async def query(self, pkt=b'Q'):
        async with self.lock:
            if self._reply_due:
                # The previous read timed out or was cancelled. TCP preserves
                # order. A second timeout here must not enqueue another query.
                await self._read_reply()
                _LOG.debug("RT2 discarded a delayed control reply")
            a = now()
            self.writer.write(pkt)
            self._reply_due = True
            line = await self._read_reply()
            b = now()
            t, state, n, d, at, first, shift, rate, u, *extra = map(int, line.split())
            if state != 2 or n < self._reserve_block or (extra and extra[0] == 0):
                self._invalidate_reserve()
            if len(extra)>1 or (extra and not 0 <= extra[0] <= BUFFER_CHUNKS*1120):
                raise ConnectionError("RT2 invalid buffer report")
            self.buffer_ms = round(extra[0]/32) if state == 2 and extra else None
            self.buffer_at = b
            rtt = b - a - (u - t)
            # A status response can still be useful for ready()/drain() even
            # when its timing is unsuitable for the servo.
            if (u < t or rtt < 0 or b - a > CONTROL_TIMEOUT * 1_000_000
                    or (state == 2 and not 0 <= u - at <= 3 * PERIOD_US)):
                rtt = float("inf")
            if self.buffer_ms is not None:
                # Only a new, trustworthy ALSA period can replenish the
                # reserve. Never renew a deadline from repeated status reads.
                duration = extra[0] * 1000 // 32
                if (duration and rtt < float("inf") and d in (4480, 8960)
                        and n > self._reserve_block
                        and (self._reserve_at is None or at > self._reserve_at)):
                    self._reserve_block, self._reserve_at = n, at
                    self._record_reserve(a, b, t, u, at, n, first, duration)
                else:
                    # A zero report is also a watermark: a second read of
                    # this exact period must not revive the empty ring.
                    if not duration and n > self._reserve_block:
                        self._reserve_block, self._reserve_at = n, at
                    self._reserve_until = min(self._reserve_until, a + duration)
            return rtt, (t + u - a - b) / 2, state, n, d, at, shift

    async def batch(self):
        rows = [await self.query() for _ in range(11)]
        state = rows[-1][2]
        # Do not mix PREPARED and PLAYING or take a stale PCM timestamp
        # simply because that individual reply happened to arrive fastest.
        good = sorted(r for r in rows if r[2] == state and r[0] < float("inf")
                      and (state != 2 or r[3] >= 1 and r[4] in (4480, 8960)))[:3]
        if len(good) < 3:
            raise ConnectionError("RT2 insufficient fresh clock samples")
        offset = statistics.median(r[1] for r in good)
        # Keep the existing best-RTT estimator for a clean group. If one
        # period timestamp is an outlier, take a coherent sample instead.
        def epoch(row):
            return row[5] - (row[3] * 1120 - row[4]) * 31.25 - self.origin * PERIOD_US
        best = good[0]
        if state == 2:
            middle = statistics.median(epoch(r) for r in good)
            coherent = [r for r in good if abs(epoch(r) - middle) < PERIOD_US / 2]
            if len(coherent) < 2:
                raise ConnectionError("RT2 inconsistent PCM timestamps")
            best = coherent[0]
        return (max(best[0], good[1][0]), offset, state, best[4],
                epoch(best) - offset, best[6] / 32_000_000)

    async def ready(self):
        for _ in range(15):
            if (await self.query())[2]==1:
                return
            await asyncio.sleep(.04)
        raise TimeoutError("RT mixer or ALSA unavailable")

    async def arm(self,goal,offset):
        await self.query(b'S'+struct.pack('<q',goal+round(offset)))
        self.goal=goal

    async def drain(self,writer):
        self._stop_sampling()
        await writer.drain()
        writer.write_eof()
        while (await self.query())[2]!=3:
            await asyncio.sleep(.04)

async def start(links):
    readings=await asyncio.gather(*(l.batch() for l in links))
    if any(r[2]!=1 for r in readings):
        raise ConnectionError("RT receiver is not ready")
    goal=now()+300000
    await asyncio.gather(*(l.arm(goal,r[1]) for l,r in zip(links,readings)))
    return goal

def _running_clocks(samples, max_rtt):
    """Keep only reliable, mutually plausible references for sync and join."""
    valid = [(link, row) for link, row in samples
             if isinstance(row, tuple) and row[2] == 2
             and row[3] in (4480, 8960) and 0 <= row[0] < max_rtt]
    if len(valid) < 2:
        return valid
    # Compare audible positions after compensating for resampling, including
    # each late joiner's origin. For two conflicting clocks neither can vote.
    center = statistics.median(r[4] - r[5] for _, r in valid)
    tolerance = MAX_PHASE_SPREAD_US / 2 if len(valid) == 2 else MAX_PHASE_SPREAD_US
    agreed = [(link, r) for link, r in valid if abs(r[4] - r[5] - center) <= tolerance]
    if len(agreed) != len(valid):
        _LOG.debug("RT2 clock agreement: %d of %d running receivers", len(agreed), len(valid))
    if len(agreed) <= len(valid) // 2:
        return []
    return agreed

async def rejoin(manager,member,generation):
    """Prime only this writer. Convert its block zero to the group's sequence."""
    link=member.rt_link
    writer=member.writer
    stream=manager._generation
    history_epoch = None
    def valid():
        return (manager._generation==stream and manager.desired_playing
                and (history_epoch is None or manager._rt_epoch_us == history_epoch)
                and member.generation==generation and member.writer is writer
                and member.rt_link is link and manager._eligible(member)
                and not member.detaching and not manager.rt_finishing)
    others=[m.rt_link for m in manager.ready_members if m is not member and m.rt_link]
    samples=await asyncio.gather(*(l.batch() for l in [link,*others]),return_exceptions=True)
    local=samples[0]
    if not valid() or not isinstance(local,tuple) or local[2]!=1 or local[0]>12000:
        raise ConnectionError("RT2 join clock unavailable")
    async with manager._fanout_lock:
        if not valid():
            raise ConnectionError("RT2 obsolete join")
        current = [m.rt_link for m in manager.ready_members if m is not member and m.rt_link]
        peers = ((l, r) for l, r in zip(others, samples[1:]) if l in current)
        epochs = [r[4] - r[5] for _, r in _running_clocks(peers, 10000)]
        end=manager._transport_released_sequence
        history=manager._pcm_history
        if not history or end<=history[0][0]:
            raise ConnectionError("RT2 insufficient history")
        stamp = now()
        if epochs:
            epoch = statistics.median(epochs)
        else:
            # No running receiver left. Restore the original common timeline
            # from HA's rolling PCM history. Concurrent arrivals use the same
            # epoch, even if a sibling has been armed but hasn't started yet.
            history_epoch = epoch = manager._rt_epoch_us
            if epoch is None or any(
                peer.goal is None or peer.goal <= stamp
                or peer.goal - peer.origin * PERIOD_US != epoch
                for peer in current
            ):
                raise ConnectionError("RT2 no reliable running reference")
        start=max(history[0][0],int((stamp+550000-epoch)//PERIOD_US)+1,end-BUFFER_CHUNKS)
        if end-start<5:
            raise ConnectionError("RT2 join window too short")
        data=b''.join(chunk for seq,chunk in history if start<=seq<end)
        if len(data)!=(end-start)*4480:
            raise ConnectionError("RT2 history discontinuity")
    goal=round(epoch+start*PERIOD_US)
    # Arm after at most the original 65 blocks. Send the remaining history
    # only to the joining socket, without extending the shared start barrier.
    prefix = 65 * 4480
    await manager._write_member_burst(member,data[:prefix],stage="single_rejoin")
    if not valid() or now()+50000>=goal:
        raise ConnectionError("RT2 missed local deadline")
    link.origin=start
    await link.arm(goal,local[1])
    for pos in range(prefix, len(data), 12 * 4480):
        if not valid():
            raise ConnectionError("RT2 superseded during catch-up")
        await manager._write_member_burst(member,data[pos:pos+12*4480],stage="single_catchup")
    async with manager._fanout_lock:
        if not valid() or not manager._pcm_history or end < manager._pcm_history[0][0]:
            raise ConnectionError("RT2 superseded")
        member.shared_cursor=end
        if not epochs:
            manager.rt_history_rejoins += 1
        member.ready_for_fanout=True
        member.state="playing_group"
        member.join_at_sequence=None
        member.aligned_since_monotonic=time.monotonic()
        member.last_error=None
        manager._reset_member_drift_diagnostics(member)
        manager._start_member_writer(member,generation)
        manager.rt_rejoins+=1
        manager.rt_last_rejoin=member.client.host
    _LOG.info("RT2 joined only %s at block %s",member.client.host,start)

async def monitor(manager,generation):
    previous=None
    while manager._generation==generation:
        await asyncio.sleep(5)
        if manager._generation!=generation or manager.rt_finishing:
            return
        active=[m.rt_link for m in manager.ready_members if m.rt_link and not m.rt_link.writer.is_closing()]
        if not active:
            continue
        rows=await asyncio.gather(*(l.batch() for l in active),return_exceptions=True)
        if manager._generation != generation or manager.rt_finishing:
            return
        current = [m.rt_link for m in manager.ready_members if m.rt_link and not m.rt_link.writer.is_closing()]
        peers = ((l, r) for l, r in zip(active, rows) if l in current)
        valid = _running_clocks(peers, 8000)
        for link in active:
            link.delta = None
        if len(valid)<2:
            continue
        if previous in current and previous not in [l for l,_ in valid]:
            continue
        master,ref=next(((l,r) for l,r in valid if l is previous),valid[0])
        if previous is not master:
            for l in active:
                l.servo=Servo()
            previous=master
        master.delta=0
        async def adjust(l,r):
            raw=r[4]-ref[4]
            applied=r[5]-ref[5]
            l.delta=round((raw-applied)/1000,3)
            cmd=0 if l is master else l.servo.step(now()/1e6,raw,applied,True)
            await l.query(b'R'+struct.pack('<i',cmd))
        await asyncio.gather(*(adjust(l,r) for l,r in valid),return_exceptions=True)

