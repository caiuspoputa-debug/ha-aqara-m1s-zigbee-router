"""Clock control for HA NEW. The PCM socket stays owned by the group manager."""
import asyncio
import logging
import statistics
import struct
import time
from .rt_servo import Servo

_LOG = logging.getLogger(__name__)
from .rt_install import BIN, address
PID = "/tmp/m1s_group_rt1.pid"
STOP = (
    f'if [ -f {PID} ]; then p=$(cat {PID}); '
    f'case "$(readlink /proc/$p/exe)" in {BIN}|{BIN[:-1]}1) kill "$p" 2>/dev/null ;; esac; '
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
        self.goal=None
        self.origin=0
        self.servo=Servo()
        self.delta=None

    @classmethod
    async def connect(cls,host):
        for _ in range(12):
            try:
                return cls(*await asyncio.wait_for(asyncio.open_connection(host,43822),.45))
            except OSError:
                await asyncio.sleep(.05)
        raise ConnectionError("RT control unavailable")

    def close(self):
        self.writer.close()

    async def query(self,pkt=b'Q'):
        async with self.lock:
            a=now()
            self.writer.write(pkt)
            line=await asyncio.wait_for(self.reader.readline(),1.0)
            b=now()
            if not line:
                raise ConnectionError("RT receiver closed")
            t,state,n,d,at,first,shift,rate,u=map(int,line.split())
            return b-a-(u-t),(t+u-a-b)/2,state,n,d,at,shift

    async def batch(self):
        rows=sorted([await self.query() for _ in range(11)])[:3]
        rt,_,state,n,d,at,shift=rows[0]
        offset=statistics.median(r[1] for r in rows)
        return rt,offset,state,d,at-offset-(n*1120-d)*31.25-self.origin*35000,shift/32000000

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

async def rejoin(manager,member,generation):
    """Prime only this writer. Convert its block zero to the group's sequence."""
    link=member.rt_link
    writer=member.writer
    stream=manager._generation
    def valid():
        return (manager._generation==stream and manager.desired_playing
                and member.generation==generation and member.writer is writer
                and member.rt_link is link and manager._eligible(member)
                and not member.detaching and not manager.rt_finishing)
    others=[m.rt_link for m in manager.ready_members if m is not member and m.rt_link]
    samples=await asyncio.gather(*(l.batch() for l in [link,*others]),return_exceptions=True)
    local=samples[0]
    if not valid() or not isinstance(local,tuple) or local[2]!=1 or local[0]>12000:
        raise ConnectionError("RT2 join clock unavailable")
    epochs=[r[4]-r[5] for r in samples[1:] if isinstance(r,tuple)
            and r[2]==2 and r[3] in (4480,8960) and r[0]<10000]
    if others and not epochs:
        raise ConnectionError("RT2 no reliable running reference")
    async with manager._fanout_lock:
        if not valid():
            raise ConnectionError("RT2 obsolete join")
        end=manager._transport_released_sequence
        history=manager._pcm_history
        if not history or end<=history[0][0]:
            raise ConnectionError("RT2 insufficient history")
        epoch=statistics.median(epochs) if epochs else now()+500000-(end-16)*35000
        start=max(history[0][0],int((now()+550000-epoch)//35000)+1,end-65)
        if end-start<5:
            raise ConnectionError("RT2 join window too short")
        data=b''.join(chunk for seq,chunk in history if start<=seq<end)
        if len(data)!=(end-start)*4480:
            raise ConnectionError("RT2 history discontinuity")
    goal=round(epoch+start*35000)
    await manager._write_member_burst(member,data,stage="single_rejoin")
    if not valid() or now()+50000>=goal:
        raise ConnectionError("RT2 missed local deadline")
    link.origin=start
    await link.arm(goal,local[1])
    async with manager._fanout_lock:
        if not valid():
            raise ConnectionError("RT2 superseded")
        member.shared_cursor=end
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
        valid=[(l,r) for l,r in zip(active,rows) if isinstance(r,tuple) and r[2]==2 and r[3] in (4480,8960) and r[0]<8000]
        if len(valid)<2:
            continue
        if previous in active and previous not in [l for l,_ in valid]:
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

