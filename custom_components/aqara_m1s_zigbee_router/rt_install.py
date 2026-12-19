"""Install only on configured M1S audio routers. No LAN discovery."""
import asyncio
import base64
import hashlib
from ipaddress import IPv4Address
import logging
import re
import secrets
from .local_audio import ASSET_ROOT, REMOTE_ROOT, STORAGE_RESERVE_BYTES

_LOG = logging.getLogger(__name__)
# Stage independently, including while a previous HA release is playing.
BIN = REMOTE_ROOT + "/group_rt2_5s"

def address(value):
    ip = IPv4Address(value)
    if ip.is_multicast or ip.is_unspecified or ip.is_loopback or ip.is_reserved:
        raise ValueError("Invalid M1S IPv4 endpoint")
    return str(ip)

def provision(audio):
    if audio.client.zigbee_role == "coordinator":
        raise ValueError("Dedicated coordinator")
    address(audio.client.host)
    raw = (ASSET_ROOT / "group_rt2").read_bytes()
    if raw[:6] != b'\x7fELF\x01\x01' or len(raw)>150000:
        raise ValueError("Invalid M1S receiver image")
    digest = hashlib.sha256(raw).hexdigest()
    client = audio._isolated()
    def run(command):
        return audio._command(client, command, timeout=15).replace("\r","")
    def matches(path):
        return any(line.startswith(digest+" ") for line in run("sha256sum "+path+" 2>/dev/null").splitlines())
    try:
        # Derive the permitted sender from the actual route used by HA.
        with client._lock:
            sock = client._connect_locked()
            peer = address(sock.getsockname()[0])
        if matches(BIN):
            if "RT_OK" not in run(f"test -x {BIN} && echo RT_OK").splitlines():
                raise RuntimeError("RT2 exists but is not executable")
            return peer
        space = run("df -k /data | tail -1")
        match = re.search(r"(?m)^\S+\s+\d+\s+\d+\s+(\d+)\s+\d+%\s+/data\s*$",space)
        if not match or int(match[1])*1024 < STORAGE_RESERVE_BYTES+len(raw):
            raise RuntimeError("Insufficient verified /data space")
        token = secrets.token_hex(6)
        temp = BIN+"."+token
        stage = "/tmp/rt-"+token
        data = base64.b64encode(raw).decode("ascii")
        try:
            run(f"umask 077; mkdir -p {REMOTE_ROOT}; touch {stage}")
            for i in range(0,len(data),2880):
                run("\n".join("echo "+data[j:j+360]+" >>"+stage
                              for j in range(i,min(i+2880,len(data)),360)))
            run(f"umask 077; base64 -d {stage} >{temp}")
            if not matches(temp):
                raise RuntimeError("RT2 transfer checksum mismatch")
            run(f"chmod 700 {temp} && mv {temp} {BIN}")
            if not matches(BIN):
                raise RuntimeError("RT2 installation failed")
            _LOG.info("RT2 installed and verified on configured router %s",audio.client.host)
            return peer
        finally:
            run(f"rm -f {temp} {stage}")
    finally:
        client.disconnect()

async def ensure(manager,m):
    async with m.rt_install_lock:
        if m.rt_peer:
            return m.rt_peer
        try:
            m.rt_peer=await manager.hass.async_add_executor_job(provision,m.local_audio)
            m.rt_install_error=None
        except Exception as exc:
            m.rt_install_error=str(exc)
            _LOG.warning("RT2 provisioning %s: %s",m.client.host,exc)
            raise
        return m.rt_peer

async def prepare_new(manager,m):
    try:
        await ensure(manager,m)
    except Exception:
        return  # retry on first group play

