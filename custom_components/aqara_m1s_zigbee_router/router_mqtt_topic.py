"""Apply the shared MQTT profile and reconcile a Router's MQTT IO agent."""

import base64
import hashlib
import ipaddress
from pathlib import Path
import shlex


def ensure_router_mqtt_topic(client, *, broker_config: bytes | None = None):
    """Commit a profile and reconcile broker and topic with at most one restart."""
    if getattr(client, "zigbee_role", "router") == "coordinator":
        return "not_used"
    if broker_config is None and not getattr(client, "mqtt_io_confirmed", False):
        return "not_used"
    address = str(ipaddress.IPv4Address(client.host))
    script = Path(__file__).with_name("router_mqtt_topic_sync.sh").read_bytes().replace(b"\r\n", b"\n")
    encoded = base64.b64encode(script).decode("ascii")
    # Do not send the complete >4 KB script to the interactive Telnet shell
    # in one burst: the hub can truncate pending input, including END markers.
    # Keep every transfer short and wait for its execution acknowledgement.
    lines = ["__m1s_topic_sync_payload=''"]
    for index in range(0, len(encoded), 400):
        chunk = encoded[index:index + 400]
        lines.append(
            '__m1s_topic_sync_payload="${__m1s_topic_sync_payload}"' + shlex.quote(chunk)
        )
    # Each acknowledged Telnet round trip costs ~0.7 s on a Gen 1 hub.
    # Stay below 2 KiB per packet including the Telnet frame. Verify the
    # complete decoded script before execution, even if a line was lost.
    commands = ["\n".join(lines[i:i + 4]) for i in range(0, len(lines), 4)]
    arguments = ""
    if broker_config is not None:
        # Send only quoted, encoded data. Never print a password or include
        # it in the command used to start the service.
        config = base64.b64encode(broker_config).decode("ascii")
        commands.append("__m1s_broker=''")
        for index in range(0, len(config), 400):
            commands.append('__m1s_broker="${__m1s_broker}"' + shlex.quote(config[index:index + 400]))
        arguments = (
            'M1S_BROKER_DATA="$__m1s_broker" M1S_BROKER_SUM='
            + hashlib.md5(broker_config, usedforsecurity=False).hexdigest() + " "
        )
    checksum = hashlib.md5(script, usedforsecurity=False).hexdigest()
    decode = "printf '%s' \"$__m1s_topic_sync_payload\" | base64 -d"
    commands.append(
        f"""[ "$({decode} | md5sum | cut -d' ' -f1)" = {checksum} ] && """
        + decode + " | " + arguments + "M1S_EXPECTED_IPV4=" + shlex.quote(address) + " /bin/sh"
    )
    output = client.run_isolated_commands(commands, timeout=45.0)
    lines = {line.strip() for line in output.splitlines()}
    if "M1S_ROUTER_TOPIC_SYNC_REPAIRED" in lines:
        return "repaired"
    if "M1S_ROUTER_TOPIC_SYNC_READY" in lines:
        return "ready"
    if broker_config is None and "M1S_ROUTER_TOPIC_SYNC_NOT_USED" in lines:
        return "not_used"
    if broker_config is not None and "M1S_ROUTER_BROKER_ONLY" in lines:
        return "broker_only"
    raise RuntimeError("Router MQTT settings or service reload was not confirmed; retry later")
