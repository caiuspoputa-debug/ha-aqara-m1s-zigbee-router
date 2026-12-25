"""Read the outcome of an Only Coordinator boot trial on the configured host."""

from __future__ import annotations

import asyncio
from ipaddress import IPv4Address
import re

from .client import AqaraM1SClient
from .device import normalize_mac

# No write, rescan, Wi-Fi control or service commands. The separate socket
# does not hold the normal HA client's lock while the hub is rebooting.
REPORT = r"""(
d=/data/m1s_network/wifi-rescue-v1
conf=/data/m1s_network/network.conf
[ -f /data/m1s_coordinator/dedicated_mode ] || exit 0
[ -s "$d/last_boot_trial" ] || exit 0
read -r id status extra < "$d/last_boot_trial" || exit 0
[ -z "$extra" ] || exit 0
mac=$(cat /sys/class/net/wlan0/address) || exit 0
ip=$(ifconfig wlan0 | sed -n 's/.*inet addr:\([^ ]*\).*/\1/p' | head -n 1)
if [ -f "$d/armed" ]; then
    [ "$(cat "$d/armed")" = "$id" ] || exit 0
    [ "$status" = restore_incomplete ] || exit 0
else
    [ "$(cat "$d/done" 2>/dev/null)" = "$id" ] || exit 0
    wpa_cli -i wlan0 status 2>/dev/null | grep -q '^wpa_state=COMPLETED$' || exit 0
    if grep -q '^MODE=static$' "$conf"; then
        [ "$(sed -n 's/^STATIC_IP=//p' "$conf")" = "$ip" ] || exit 0
    fi
    [ ! -f "$d/armed" ] || exit 0
fi
printf '\nM1S_WIFI_RESULT %s %s %s %s\n' "$mac" "$id" "$status" "$ip"
)"""

CODES = frozenset({
    "confirmed", "cancelled", "restore_incomplete", "rollback_interrupted",
    "rollback_precheck", "rollback_guard", "rollback_dhcp_setup",
    "rollback_association", "rollback_identity", "rollback_lease",
    "rollback_gateway", "rollback_profile", "rollback_telnet",
    "rollback_stability", "rollback_commit", "rollback_startup",
})
WAIT_SECONDS = 360
INTERVAL = 8


def parse_report(text: str, mac: str, trial_id: str | None) -> tuple[str, str] | None:
    """Accept only a single complete result for this device and this request."""
    rows = [line.strip().split() for line in text.splitlines()
            if line.strip().startswith("M1S_WIFI_RESULT ")]
    if len(rows) != 1 or len(rows[0]) != 5:
        return None
    _, address, received, code, ip = rows[0]
    if not normalize_mac(mac) or normalize_mac(address) != normalize_mac(mac):
        return None
    if not re.fullmatch(r"[a-f0-9]{24}", received) or code not in CODES:
        return None
    if trial_id is not None and received != trial_id:
        return None
    try:
        current = IPv4Address(ip)
    except ValueError:
        return None
    if current.is_unspecified or current.is_loopback or current.is_multicast:
        return None
    return code, str(current)


def read_report(client: AqaraM1SClient, mac: str, trial_id: str | None):
    isolated = AqaraM1SClient(client.host, client.port, client.username, client.password, 4)
    try:
        with isolated._lock:
            output = isolated._run_command_locked(REPORT, timeout=4, connect_timeout=2)
        return parse_report(output, mac, trial_id)
    except (OSError, RuntimeError, ValueError):
        return None
    finally:
        isolated.disconnect()


async def wait_for_report(hass, client, mac: str, trial_id: str):
    """Stop when HA sees the same trial, on timeout, or on dialog cancellation."""
    deadline = asyncio.get_running_loop().time() + WAIT_SECONDS
    while (remaining := deadline - asyncio.get_running_loop().time()) > 0:
        await asyncio.sleep(min(INTERVAL, remaining))
        result = await hass.async_add_executor_job(read_report, client, mac, trial_id)
        if result is not None:
            return result
    return None
