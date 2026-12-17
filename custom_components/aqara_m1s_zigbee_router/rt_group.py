"""Clock control for HA NEW. The PCM socket stays owned by the group manager."""
import asyncio
import logging
import statistics
import struct
import time
from .rt_servo import Servo

_LOG = logging.getLogger(__name__)
HOSTS = frozenset(f"192.168.0.{i}" for i in range(221,227))
BIN = "/data/m1s_audio_03714/group_rt1"
PID = "/tmp/m1s_group_rt1.pid"
STOP = (
    f'if [ -f {PID} ]; then p=$(cat {PID}); '
    f'if [ "$(readlink /proc/$p/exe)" = "{BIN}" ]; then kill "$p" 2>/dev/null; fi; '
    f'rm -f {PID}; fi; '
)

def launch(host):
    if host not in HOSTS:
        raise ValueError("Unsupported receiver")
    return (f'if test -x {BIN}; then {BIN} {host} 192.168.0.250 '
            f'</dev/null >/tmp/m1s_group_rt1.log 2>&1 & echo $! >{PID}; fi')

def now():
    return time.monotonic_ns() // 1000

class Link:
    def __init__(self,reader,writer):
        self.reader,self.writer=reader,writer
        self.lock=asyncio.Lock()
        self.goal=None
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
        return rt,offset,state,d,at-offset-(n*1120-d)*31.25,shift/32000000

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

async def monitor(manager,links,generation):
    previous=None
    while manager._generation==generation:
        await asyncio.sleep(5)
        active=[l for l in links if not l.writer.is_closing()]
        if not active:
            return
        rows=await asyncio.gather(*(l.batch() for l in active),return_exceptions=True)
        valid=[(l,r) for l,r in zip(active,rows) if isinstance(r,tuple) and r[2]==2 and r[3]==4480 and r[0]<8000]
        if len(valid)<2:
            continue
        if previous in active and previous not in [l for l,_ in valid]:
            continue
        master,ref=valid[0]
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

