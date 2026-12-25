import socket
from ipaddress import IPv4Address
import threading
import time
import base64
import io
import wave
import hashlib
import shlex
import secrets
from pathlib import Path, PurePosixPath
from dataclasses import dataclass, field
from typing import Callable

from .const import MANAGED_SOUND_DIRECTORY_PREFIX, SOUND_ROOT, SYSTEM_SOUND_ROOT
from .device import normalize_mac

UART_PORT = 1886
UART_FIFO = "/tmp/ha_m1s_uart_fifo"
UART_CAT_PID = "/tmp/ha_m1s_uart_cat.pid"
UART_NC_PID = "/tmp/ha_m1s_uart_nc.pid"
ROUTER_MQTT_IO_PID = "/tmp/m1s_router_mqtt_io.pid"
ROUTER_MQTT_IO_CONF = "/data/m1s_router/mqtt_io.conf"
ROUTER_MQTT_UART_MAINTENANCE = "/tmp/m1s_router_mqtt_uart_maintenance"
ROUTER_MQTT_IO_OWNER_MARKER = "__M1S_ROUTER_MQTT_OWNS_UART__"
UART_REQUEST_LUX = bytes([0xA6, 0x00, 0x00, 0x00, 0xA6])
UART_REQUEST_REJOIN = bytes([0xA7, 0x52, 0x4A, 0x4E, 0xF1])
UART_RESPONSE_REJOIN = bytes([0xA7, 0x4F, 0x4B, 0x00, 0xA3])

UPLOAD_PORT = 12349
UPLOAD_TEMP = "/tmp/ha_m1s_sound_upload.wav"
UPLOAD_PID = "/tmp/ha_m1s_sound_upload_nc.pid"
UPLOAD_COMMAND_TIMEOUT = 30.0
UPLOAD_FINALIZE_TIMEOUT = 45.0
UPLOAD_SOCKET_CHUNK_SIZE = 64 * 1024
UPLOAD_BASE64_CHUNK_SIZE = 1024
UPLOAD_FAST_TELNET_READ_TIMEOUT = 0.02
UPLOAD_PROGRESS_CHUNKS = 16
SOUND_DELETE_BASE64_CHUNK_SIZE = 512
SOUND_DELETE_FINALIZE_TIMEOUT = 120.0
SOUND_STORAGE_MIN_FREE_BYTES = 8 * 1024 * 1024
ONLINE_CHECK_ATTEMPTS = 3
ONLINE_CHECK_TIMEOUT_SECONDS = 2.0
ONLINE_CHECK_RETRY_DELAY_SECONDS = 0.2


def _upload_cleanup_command() -> str:
    return (
        f"[ -f {UPLOAD_PID} ] && kill -9 \"$(cat {UPLOAD_PID})\" "
        f"2>/dev/null; rm -f {UPLOAD_PID} {UPLOAD_TEMP}"
    )

UART_STOP_COMMAND = (
    f"for f in {UART_CAT_PID} {UART_NC_PID}; do "
    '[ -f "$f" ] && kill -9 "$(cat "$f")" 2>/dev/null; '
    "done; "
    f"rm -f {UART_CAT_PID} {UART_NC_PID} {UART_FIFO}"
)

UART_START_COMMAND = (
    f"if {{ grep -q '^MQTT_IO_ENABLED=1$' {ROUTER_MQTT_IO_CONF} 2>/dev/null || "
    f"{{ [ -r {ROUTER_MQTT_IO_PID} ] && "
    f"kill -0 \"$(cat {ROUTER_MQTT_IO_PID})\" 2>/dev/null; }}; }} && "
    f"[ ! -e {ROUTER_MQTT_UART_MAINTENANCE} ]; then "
    f"echo {ROUTER_MQTT_IO_OWNER_MARKER}; "
    "elif ! netstat -lnt 2>/dev/null | grep -q ':1886 '; then "
    + UART_STOP_COMMAND
    + f"; mkfifo {UART_FIFO}; "
    + "stty -F /dev/ttyS1 115200 raw -echo; "
    + f"cat /dev/ttyS1 > {UART_FIFO} 2>/tmp/ha_m1s_uart_cat.log & "
    + f"echo $! > {UART_CAT_PID}; "
    + f"nc -l -p {UART_PORT} < {UART_FIFO} > /dev/ttyS1 "
      "2>/tmp/ha_m1s_uart_nc.log & "
    + f"echo $! > {UART_NC_PID}; "
    + "fi"
)

IAC = 255
DONT = 254
DO = 253
WONT = 252
WILL = 251


WIFI_LINE_BYTES = 384
WIFI_PACKET_LINES = 7
WIFI_TRANSFER_ATTEMPTS = 3


def _wifi_checksum(data: bytes) -> str:
    """Compare transfer integrity with the md5sum applet available on M1S."""
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def _wifi_ack_command(label: str, var: str, *, decode: bool) -> str:
    pipeline = "base64 -d|" if decode else ""
    return (
        f"printf '\\n{label}:%s:%s\\n' \"${{#{var}}}\" "
        f"\"$(printf %s \"${var}\"|{pipeline}md5sum|cut -d' ' -f1)\""
    )


def _wifi_packets(script: bytes) -> list[tuple[str, str]]:
    """Build idempotent in-memory packets, then verify the decoded script."""
    encoded = base64.b64encode(script).decode("ascii")
    size = WIFI_LINE_BYTES * WIFI_PACKET_LINES
    packets = []
    variables = []
    for index, offset in enumerate(range(0, len(encoded), size)):
        block = encoded[offset:offset + size]
        var = f"m1s_b{index}"
        variables.append(f"${{{var}}}")
        # Always overwrite this packet's first line. Repeating an ACK-lost
        # packet must not append its bytes to the previous copy.
        lines = [f"{var}='{block[:WIFI_LINE_BYTES]}'"]
        for pos in range(WIFI_LINE_BYTES, len(block), WIFI_LINE_BYTES):
            lines.append(f"{var}=${var}'{block[pos:pos + WIFI_LINE_BYTES]}'")
        # Echoed commands contain the format string, never the expected hash.
        lines[-1] += ";" + _wifi_ack_command(f"B{index}", var, decode=False)
        ack = f"B{index}:{len(block)}:{_wifi_checksum(block.encode('ascii'))}"
        packets.append(("\n".join(lines), ack))
    assemble = 'm1s_part="' + "".join(variables) + '"\n'
    assemble += _wifi_ack_command("WIFI_DATA", "m1s_part", decode=True)
    packets.append((assemble, f"WIFI_DATA:{len(encoded)}:{_wifi_checksum(script)}"))
    return packets


def _wifi_change_script(boot_gateway: str | None = None) -> bytes:
    """The reboot variant reuses preparation but cannot invoke the live switch."""
    source = Path(__file__).with_name("wifi_transaction.sh").read_text(encoding="utf-8")
    if boot_gateway is None:
        return source.encode()
    try:
        address = IPv4Address(boot_gateway.strip())
        if (address.is_loopback or address.is_multicast or address.is_link_local
                or address.is_reserved or address.packed[0] == 0
                or address.packed[-1] in (0, 255)):
            raise ValueError
    except (ValueError, AttributeError) as err:
        raise NetworkChangeError("wifi_boot_gateway", "Invalid target gateway") from err
    # Keep the entire live router script identical to 0.37.46. Only the
    # coordinator boot option assembles a different script, without live switch.
    shared, marker, _ = source.partition("\nstop_monitor() {")
    for name in ("native_identity", "owns_trial", "phase"):
        start = "\n" + name + "() {"
        _, found, tail = source.partition(start)
        body, end, _ = tail.partition("\n}\n")
        if not found or not end:
            raise NetworkChangeError("wifi_boot_failed", "Missing boot helper")
        shared += start + body + end
    boot = Path(__file__).with_name("wifi_boot_trial.sh").read_text(encoding="utf-8")
    if not marker or boot.count("@EXPECTED_GATEWAY@") != 1:
        raise NetworkChangeError("wifi_boot_failed", "Missing boot trial source")
    return (shared + "\n" + boot.replace("@EXPECTED_GATEWAY@", str(address))).encode()


class NetworkChangeError(RuntimeError):
    """Network change failed with a user-facing Home Assistant error key."""

    def __init__(self, error_key: str, message: str, *, trial_id: str | None = None) -> None:
        super().__init__(message)
        self.error_key = error_key
        self.trial_id = trial_id


class RouterMQTTResumeError(RuntimeError):
    """Router MQTT IO did not confirm recovery after maintenance."""


class RouterMQTTIOActiveError(RuntimeError):
    """Raised when the persistent Router MQTT agent owns the JN5189 UART."""


class SoundStorageError(RuntimeError):
    """Raised before upload when the hub cannot retain the free-space reserve."""

    def __init__(
        self,
        message: str,
        *,
        available_bytes: int | None = None,
        projected_bytes: int | None = None,
        reserve_bytes: int = SOUND_STORAGE_MIN_FREE_BYTES,
    ) -> None:
        super().__init__(message)
        self.available_bytes = available_bytes
        self.projected_bytes = projected_bytes
        self.reserve_bytes = reserve_bytes


@dataclass
class AqaraM1SClient:
    host: str
    port: int = 23
    username: str = "admin"
    password: str = ""
    timeout: float = 8.0
    zigbee_role: str = field(default="router", init=False)
    mqtt_io_confirmed: bool = field(default=False, init=False)
    coordinator_io_state: dict | None = field(default=None, init=False)
    _sock: socket.socket | None = field(default=None, init=False, repr=False)
    _uart_sock: socket.socket | None = field(default=None, init=False, repr=False)
    _uart_rx: bytearray = field(default_factory=bytearray, init=False, repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False)
    _command_id: int = field(default=0, init=False, repr=False)

    def _negotiate(self, data: bytes) -> bytes:
        out = bytearray()
        i = 0
        while i < len(data):
            if data[i] == IAC and i + 2 < len(data):
                i += 3
                continue
            out.append(data[i])
            i += 1
        return bytes(out)

    def _reply_negotiation(self, sock: socket.socket, data: bytes) -> None:
        i = 0
        replies = bytearray()
        while i < len(data):
            if data[i] == IAC and i + 2 < len(data):
                cmd = data[i + 1]
                opt = data[i + 2]
                if cmd == WILL:
                    replies += bytes([IAC, DONT, opt])
                elif cmd == DO:
                    replies += bytes([IAC, WONT, opt])
                i += 3
            else:
                i += 1
        if replies:
            sock.sendall(replies)

    def _read_some(self, sock: socket.socket, seconds: float = 0.5) -> str:
        end = time.monotonic() + seconds
        chunks = []
        while time.monotonic() < end:
            try:
                data = sock.recv(4096)
                if not data:
                    raise ConnectionError("Telnet connection closed by hub")
                self._reply_negotiation(sock, data)
                chunks.append(self._negotiate(data))
            except socket.timeout:
                break
        return b"".join(chunks).decode("latin1", errors="ignore")

    def _read_until_any(self, sock: socket.socket, markers, timeout: float = 8.0) -> str:
        end = time.monotonic() + timeout
        text = ""
        while time.monotonic() < end:
            text += self._read_some(sock, min(0.4, max(0.05, end - time.monotonic())))
            low = text.lower()
            for marker in markers:
                if marker.lower() in low:
                    return text
        return text

    def _close_locked(self) -> None:
        sock = self._sock
        self._sock = None
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def close(self) -> None:
        with self._lock:
            self._close_uart_locked()
            # Port 1886 is the persistent Zigbee2MQTT transport on a
            # Coordinator. Reloading or updating the HA integration must
            # never stop that remote relay. Router sideband tunnels are
            # temporary and remain eligible for cleanup on unload.
            if self.zigbee_role != "coordinator":
                try:
                    self._run_command_locked(UART_STOP_COMMAND)
                except Exception:
                    pass
            self._close_locked()

    def disconnect(self) -> None:
        """Close only this client's Telnet socket without changing hub services."""
        with self._lock:
            self._close_locked()

    def run_isolated_command(self, command: str, *, timeout: float) -> str:
        """Run a sideband command on a fresh Telnet client and only disconnect it."""
        isolated = type(self)(
            host=self.host,
            port=self.port,
            username=self.username,
            password=self.password,
            timeout=self.timeout,
        )
        try:
            return isolated.run_command(command, timeout=timeout)
        finally:
            isolated.disconnect()

    def run_isolated_commands(self, commands: list[str], *, timeout: float) -> str:
        """Run acknowledged commands on one fresh Telnet session.

        Keep session variables intact: do not reconnect/retry a single command
        after a failure. The caller can retry the whole sequence from scratch.
        """
        isolated = type(self)(
            host=self.host,
            port=self.port,
            username=self.username,
            password=self.password,
            timeout=self.timeout,
        )
        try:
            output = ""
            with isolated._lock:
                for command in commands:
                    output = isolated._run_command_locked(command, timeout=timeout)
            return output
        finally:
            isolated.disconnect()

    def _close_uart_locked(self) -> None:
        sock = self._uart_sock
        self._uart_sock = None
        self._uart_rx.clear()
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def _connect_uart_locked(self) -> socket.socket:
        if self._uart_sock is not None:
            return self._uart_sock

        output = self.run_command(UART_START_COMMAND)
        if ROUTER_MQTT_IO_OWNER_MARKER in output:
            raise RouterMQTTIOActiveError(
                "Persistent Router MQTT IO owns the JN5189 UART"
            )
        last_error: OSError | None = None
        for _ in range(20):
            try:
                sock = socket.create_connection(
                    (self.host, UART_PORT), timeout=1.0
                )
                sock.settimeout(0.25)
                self._uart_sock = sock
                return sock
            except OSError as err:
                last_error = err
                time.sleep(0.1)
        assert last_error is not None
        raise ConnectionError(
            f"Could not connect to the JN5189 UART tunnel on port {UART_PORT}"
        ) from last_error

    def _uart_send_locked(self, frame: bytes) -> None:
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                self._connect_uart_locked().sendall(frame)
                return
            except (OSError, ConnectionError) as err:
                last_error = err
                self._close_uart_locked()
                if attempt == 0:
                    continue
        assert last_error is not None
        raise last_error

    def _connect_locked(self, *, connect_timeout: float | None = None) -> socket.socket:
        if self._sock is not None:
            return self._sock

        sock = socket.create_connection(
            (self.host, int(self.port)),
            timeout=self.timeout if connect_timeout is None else float(connect_timeout),
        )
        sock.settimeout(0.35)

        try:
            initial = self._read_until_any(sock, ["login:", "#", "$"], timeout=4)
            if "login:" in initial.lower():
                sock.sendall((self.username + "\n").encode())
                after_user = self._read_until_any(sock, ["password:", "#", "$"], timeout=4)
                if "password:" in after_user.lower():
                    sock.sendall((self.password + "\n").encode())
                    prompt = self._read_until_any(sock, ["#", "$"], timeout=5)
                    if "#" not in prompt and "$" not in prompt:
                        raise ConnectionError("Telnet login did not reach a shell prompt")
            self._sock = sock
            return sock
        except Exception:
            try:
                sock.close()
            except OSError:
                pass
            raise

    def _run_command_locked(
        self, command: str, *, timeout: float | None = None,
        connect_timeout: float | None = None,
    ) -> str:
        command_timeout = self.timeout if timeout is None else float(timeout)
        sock = self._connect_locked(connect_timeout=connect_timeout)

        # Discard any delayed prompt/output left from the previous command.
        try:
            self._read_some(sock, 0.05)
        except ConnectionError:
            self._close_locked()
            raise

        self._command_id += 1
        marker = f"__M1S_{self._command_id}_{time.monotonic_ns()}__"
        begin = f"{marker}:BEGIN"
        end = f"{marker}:END:"
        wrapped = (
            f"__m1s_tag='{marker}'\n"
            "printf '%s:BEGIN\\n' \"$__m1s_tag\"\n"
            f"{command}\n"
            "__m1s_rc=$?\n"
            "printf '%s:END:%s\\n' \"$__m1s_tag\" \"$__m1s_rc\"\n"
        )
        sock.sendall(wrapped.encode())
        response = self._read_until_any(sock, [end], timeout=command_timeout)
        if begin not in response or end not in response:
            raise TimeoutError(
                f"Command did not finish within {command_timeout:.1f} seconds"
            )

        # The marker is assembled through a shell variable, so even on hubs
        # that echo Telnet input the literal BEGIN/END frames occur only in the
        # executed output. Return only the command payload between them.
        payload = response.rsplit(begin, 1)[1].split(end, 1)[0]
        return payload.strip("\r\n")

    def run_command(
        self, command: str, *, timeout: float | None = None,
        connect_timeout: float | None = None,
    ) -> str:
        with self._lock:
            last_error: Exception | None = None
            for attempt in range(2):
                try:
                    return self._run_command_locked(
                        command, timeout=timeout, connect_timeout=connect_timeout
                    )
                except (OSError, ConnectionError, TimeoutError) as err:
                    last_error = err
                    self._close_locked()
                    if attempt == 0:
                        continue
            assert last_error is not None
            raise last_error


    def wifi_recovery_available(self) -> bool:
        """Only accept actual output, never the Telnet command echo."""
        out = self.run_command(
            "test -x /data/m1s_network/network_manager.sh && "
            "test -x /data/m1s_wifi/wifi_apply_candidate.sh && "
            "printf '\\nM1S_WIFI_%s\\n' READY"
        )
        return "M1S_WIFI_READY" in out.splitlines()

    @staticmethod
    def _parse_network_block(output: str, begin: str, end: str) -> dict[str, str]:
        if begin not in output or end not in output:
            raise RuntimeError("Hub network manager returned an invalid response")
        body = output.split(begin, 1)[1].split(end, 1)[0]
        values: dict[str, str] = {}
        for line in body.splitlines():
            key, separator, value = line.strip().partition("=")
            if separator and key.replace("_", "").isalnum():
                values[key] = value
        return values

    def network_status(self, *, single_attempt: bool = False) -> dict[str, str]:
        """Read safe network state without exposing Wi-Fi credentials."""
        # Do not put a literal "missing" marker in this command. The stock
        # Telnet shell echoes input and that marker would appear even when its
        # conditional branch was not executed.
        command = "/data/m1s_network/network_manager.sh status 2>/dev/null"
        if single_attempt:
            with self._lock:
                try:
                    output = self._run_command_locked(command)
                except (OSError, TimeoutError):
                    self._close_locked()
                    raise
        else:
            output = self.run_command(command)
        values = self._parse_network_block(
            output, "M1S_NETWORK_STATUS_BEGIN", "M1S_NETWORK_STATUS_END"
        )
        values["wifi_mac"] = normalize_mac(values.get("wifi_mac"))
        if values.get("protocol") != "1" or not values["wifi_mac"]:
            raise RuntimeError("Hub network identity is incomplete")
        return values

    def set_static_ipv4(self, last_octet: int) -> tuple[str, dict[str, str]]:
        """Test a /24 address through an alias, verify MAC, then confirm it."""
        octet = int(last_octet)
        if octet < 2 or octet > 254:
            raise ValueError("The final IPv4 octet must be between 2 and 254")
        before = self.network_status()
        if before.get("pending") == "yes":
            raise NetworkChangeError(
                "network_manager_busy", "The hub already has an unconfirmed candidate"
            )
        self._prepare_network_manager()
        token = secrets.token_hex(12)
        output = self.run_command(
            "if [ -d /tmp/m1s_network.lock ] && "
            "[ ! -d /tmp/m1s_wifi_switch ] && "
            "[ ! -L /tmp/m1s_network.lock ] && "
            "[ ! -r /tmp/m1s_network.pending ] && "
            "! ps w 2>/dev/null | grep -q '[n]etwork_manager.sh candidate'; "
            "then rm -r /tmp/m1s_network.lock; fi; "
            f"/data/m1s_network/network_manager.sh candidate {octet} {token}"
        )
        candidate_errors = {
            "__M1S_NETWORK_BUSY__": (
                "network_manager_busy",
                "The hub network manager is already processing another change",
            ),
            "__M1S_NETWORK_ADDRESS_IN_USE__": (
                "network_address_in_use",
                "The selected IPv4 address is already in use",
            ),
            "__M1S_NETWORK_ALREADY_CURRENT__": (
                "network_already_current",
                "The selected IPv4 address is already active",
            ),
            "__M1S_NETWORK_IS_GATEWAY__": (
                "network_is_gateway", "The selected address is the router address",
            ),
            "__M1S_NETWORK_NOT_SLASH24__": (
                "network_subnet_unsupported", "The hub subnet must use mask 255.255.255.0",
            ),
            "__M1S_NETWORK_ALIAS_FAILED__": (
                "network_alias_failed", "The hub could not add the temporary address",
            ),
            "__M1S_NETWORK_ALIAS_VERIFY_FAILED__": (
                "network_alias_failed", "The hub could not verify the temporary address",
            ),
        }
        for marker, (error_key, message) in candidate_errors.items():
            if marker in output:
                raise NetworkChangeError(error_key, message)
        candidate = self._parse_network_block(
            output, "M1S_NETWORK_CANDIDATE_BEGIN", "M1S_NETWORK_CANDIDATE_END"
        )
        new_host = candidate.get("candidate_ip", "")
        expected_host = f"{before['current_ip'].rsplit('.', 1)[0]}.{octet}"
        if new_host != expected_host or candidate.get("token") != token:
            raise RuntimeError("Hub did not return the tested IPv4 address")

        verifier = AqaraM1SClient(
            host=new_host,
            port=self.port,
            username=self.username,
            password=self.password,
            timeout=min(self.timeout, 3.0),
        )
        try:
            verified: dict[str, str] | None = None
            last_error: Exception | None = None
            deadline = time.monotonic() + 35.0
            for _ in range(3):
                if time.monotonic() >= deadline:
                    break
                try:
                    verified = verifier.network_status(single_attempt=True)
                    break
                except (OSError, RuntimeError, TimeoutError) as err:
                    last_error = err
                    time.sleep(0.5)
            if verified is None:
                raise NetworkChangeError(
                    "network_candidate_unreachable",
                    "The candidate IPv4 address could not be reached",
                ) from last_error
            if verified.get("wifi_mac") != before.get("wifi_mac"):
                raise NetworkChangeError(
                    "network_identity_mismatch",
                    "The candidate IPv4 address belongs to a different device",
                )
            confirmed = verifier.run_command(
                f"/data/m1s_network/network_manager.sh confirm {token}"
            )
            if "__M1S_NETWORK_CONFIRMED__" not in confirmed:
                raise RuntimeError("Hub did not confirm the static IPv4 address")
            # Confirmation schedules activation; it is not proof of application.
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                try:
                    active = verifier.network_status(single_attempt=True)
                except (OSError, RuntimeError, TimeoutError):
                    pass
                else:
                    if active.get("wifi_mac") != before.get("wifi_mac"):
                        raise NetworkChangeError(
                            "network_identity_mismatch", "The active address changed identity"
                        )
                    if (
                        active.get("current_ip") == new_host
                        and active.get("mode") == "static"
                        and active.get("pending") == "no"
                    ):
                        return new_host, active
                time.sleep(0.5)
            raise NetworkChangeError(
                "network_activation_unconfirmed",
                f"The hub accepted {new_host} but its activation was not verified",
            )
        finally:
            verifier.disconnect()

    def _prepare_network_manager(self) -> None:
        """Repair the known v0.9 calculation bug only on explicit static submit."""
        script = Path(__file__).with_name("network_manager_compat.sh").read_text(
            encoding="utf-8"
        )
        encoded = base64.b64encode(script.encode()).decode("ascii")
        chunks = "\n".join(
            f"printf '%s' '{encoded[index:index + 512]}'"
            for index in range(0, len(encoded), 512)
        )
        output = self.run_command(
            "{\n" + chunks + "\n} | base64 -d | /bin/sh", timeout=15.0
        )
        lines = {line.strip() for line in output.splitlines()}
        if "M1S_NETWORK_COMPAT_READY" in lines:
            return
        if "M1S_NETWORK_COMPAT_BUSY" in lines:
            raise NetworkChangeError("network_manager_busy", "A candidate is already active")
        raise NetworkChangeError(
            "network_manager_update_required",
            "The known network-manager repair could not be verified",
        )

    def return_to_dhcp(self) -> None:
        """Persist DHCP and let the hub renew its lease after the ACK."""
        output = self.run_command(
            "if [ -d /tmp/m1s_wifi_switch ]; then printf '\\nM1S_%s\\n' BUSY; "
            "else /data/m1s_network/network_manager.sh dhcp; fi"
        )
        if "M1S_BUSY" in output.splitlines():
            raise NetworkChangeError("network_manager_busy", "Wi-Fi change in progress")
        if "__M1S_NETWORK_DHCP_SCHEDULED__" not in output:
            raise RuntimeError("Hub did not schedule DHCP mode")

    def _transfer_wifi_script_locked(self, script: bytes) -> None:
        """Retry only volatile transfer, before sending credentials or preparing Wi-Fi."""
        packets = _wifi_packets(script)
        for connection in range(WIFI_TRANSFER_ATTEMPTS):
            try:
                for command, ack in packets:
                    for _ in range(WIFI_TRANSFER_ATTEMPTS):
                        out = self._run_command_locked(command, timeout=8)
                        if ack in out.splitlines():
                            break
                    else:
                        raise NetworkChangeError(
                            "wifi_transfer_failed", "Wi-Fi packet verification failed"
                        )
                return
            except OSError as err:
                # A missing Telnet end marker may leave an incomplete shell
                # command. A new session is empty, so replay from packet zero.
                self._close_locked()
                if connection + 1 == WIFI_TRANSFER_ATTEMPTS:
                    raise NetworkChangeError(
                        "wifi_transfer_failed", "Wi-Fi transport unavailable"
                    ) from err

    def start_wifi_change(
        self, ssid: str, password: str, expected_mac: str, boot_gateway: str | None = None,
    ) -> str | None:
        """Arm a local rollback before authorizing a single Wi-Fi trial.

        Only the in-memory file transfer may be retried. The final request
        can lose its response when wlan0 disconnects. Never replay it.
        """
        if not ssid or not password or any(c in ssid + password for c in "\x00\r\n"):
            raise ValueError("Invalid Wi-Fi credentials")
        name, key = ssid.encode(), password.encode()
        if len(name) > 32 or not 8 <= len(key) <= 63:
            raise ValueError("Invalid SSID or WPA passphrase length")
        mac = normalize_mac(expected_mac)
        if not mac:
            raise NetworkChangeError("network_identity_mismatch", "Missing device MAC")

        script = _wifi_change_script(boot_gateway)
        token = secrets.token_hex(12)
        stage = (
            "umask 077\n"
            f"w=/tmp/m1s_trial_{token}\n"
            'if mkdir "$w"; then\n'
            '  if printf %s "$m1s_part" | base64 -d > "$w/run" &&\n'
            f'     [ "$(md5sum "$w/run" | cut -d " " -f 1)" = {_wifi_checksum(script)} ] &&\n'
            f'     printf %s {base64.b64encode(name).decode()} | base64 -d > "$w/ssid" &&\n'
            f'     printf %s {base64.b64encode(key).decode()} | base64 -d > "$w/pass" &&\n'
            f'     [ "$(md5sum "$w/ssid" | cut -d " " -f 1)" = {_wifi_checksum(name)} ] &&\n'
            f'     [ "$(md5sum "$w/pass" | cut -d " " -f 1)" = {_wifi_checksum(key)} ]; then\n'
            f'    /bin/sh "$w/run" prepare {token} {mac} || rm -r "$w"\n'
            '  else rm -r "$w"; fi\n'
            "fi"
        )
        # Keep prepare and start outside the retry boundary, even on timeout.
        session = type(self)(self.host, self.port, self.username, self.password, self.timeout)
        try:
            with session._lock:
                session._transfer_wifi_script_locked(script)
                result = session._run_command_locked(stage, timeout=30)
                answers = {line.strip() for line in result.splitlines()}
                for code, error in (
                    ("BUSY", "network_manager_busy"),
                    ("IDENTITY", "network_identity_mismatch"),
                    ("UNSUPPORTED", "wifi_unsupported"),
                    ("UNSAFE", "wifi_backup_unsafe"),
                    ("BOOT", "wifi_boot_failed"),
                    ("DHCP", "wifi_dhcp_unavailable"),
                    ("SAME_SSID", "wifi_same_ssid"),
                    ("NATIVE", "wifi_native_unavailable"),
                    ("WORKER", "wifi_worker_failed"),
                    ("BOOT_ROLE", "wifi_boot_role"),
                    ("BOOT_GATEWAY", "wifi_boot_gateway"),
                ):
                    if f"M1S_WIFI_{code}" in answers:
                        raise NetworkChangeError(error, "Wi-Fi preflight failed: " + code)
                if f"M1S_WIFI_READY_{token}" not in answers:
                    raise NetworkChangeError("wifi_change_failed", "Missing readiness response")
                trial_id = token if boot_gateway is not None else None
                try:
                    output = session._run_command_locked(
                        f'/bin/sh "$w/run" start {token}', timeout=10
                    )
                except OSError as err:
                    raise NetworkChangeError("wifi_uncertain", "Start not confirmed", trial_id=trial_id) from err
                if f"M1S_WIFI_STARTED_{token}" not in output.splitlines():
                    raise NetworkChangeError("wifi_uncertain", "Start not confirmed", trial_id=trial_id)
                return trial_id
        finally:
            session.disconnect()

    def list_sounds(self) -> list[str]:
        out = self.run_command(
            '__m1s_sound_rc=0\n'
            'if [ -d /data/musics ]; then\n'
            'find /data/musics -type f -name "*.wav" 2>/dev/null || __m1s_sound_rc=$?\n'
            'else\n__m1s_sound_rc=1\nfi\n'
            'printf "\\n%s%s\\n" "__M1S_SOUND_SCAN_" "$__m1s_sound_rc"'
        )
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        completed = [(index, line) for index, line in enumerate(lines)
                     if line.startswith("__M1S_SOUND_SCAN_")]
        if len(completed) != 1 or completed[0][1] != "__M1S_SOUND_SCAN_0":
            raise OSError("Sound directory scan failed or returned an incomplete result")
        sounds = []
        for line in lines[:completed[0][0]]:
            if self.is_deletable_sound_path(line):
                sounds.append(line)
        return sorted(set(sounds))

    def check_online(self) -> bool:
        """Return True when the hub's Telnet TCP endpoint is reachable.

        A short Telnet accept delay must not look like a complete hub outage.
        Retry inside this single watchdog check; if every connection attempt
        fails, the caller still marks the hub offline immediately so media
        group isolation semantics remain unchanged.
        """
        for attempt in range(ONLINE_CHECK_ATTEMPTS):
            try:
                sock = socket.create_connection(
                    (self.host, int(self.port)),
                    timeout=ONLINE_CHECK_TIMEOUT_SECONDS,
                )
            except OSError:
                if attempt + 1 < ONLINE_CHECK_ATTEMPTS:
                    time.sleep(ONLINE_CHECK_RETRY_DELAY_SECONDS)
                continue
            try:
                return True
            finally:
                try:
                    sock.close()
                except OSError:
                    pass
        return False

    @staticmethod
    def _safe_sound_path(path: str) -> str:
        if not isinstance(path, str) or any(char in path for char in "\r\n\t"):
            raise ValueError("Invalid sound path")
        candidate = PurePosixPath(path)
        if candidate.suffix.lower() != ".wav":
            raise ValueError("Only .wav files are supported")
        sound_root = PurePosixPath(SOUND_ROOT)
        if (
            not candidate.is_absolute()
            or candidate.parent.parent != sound_root
            or not candidate.parent.name.startswith(MANAGED_SOUND_DIRECTORY_PREFIX)
            or candidate.parent.name == MANAGED_SOUND_DIRECTORY_PREFIX
        ):
            raise ValueError(
                f"Sound file must be directly inside {SOUND_ROOT}/music-*"
            )
        if ".." in candidate.parts:
            raise ValueError("Invalid sound path")
        system_root = PurePosixPath(SYSTEM_SOUND_ROOT)
        if candidate == system_root or system_root in candidate.parents:
            raise ValueError(f"System sounds below {SYSTEM_SOUND_ROOT} are read-only")
        return str(candidate)

    @classmethod
    def is_managed_sound_path(cls, path: str) -> bool:
        try:
            cls._safe_sound_path(path)
        except (TypeError, ValueError):
            return False
        return True

    @staticmethod
    def _safe_deletable_sound_path(path: str) -> str:
        """Allow non-system WAV deletion below /data/musics only."""
        if not isinstance(path, str) or "\n" in path or "\r" in path:
            raise ValueError("Invalid sound path")
        candidate = PurePosixPath(path)
        root = PurePosixPath(SOUND_ROOT)
        if candidate.suffix.lower() != ".wav":
            raise ValueError("Only .wav files can be deleted")
        if not candidate.is_absolute() or candidate == root:
            raise ValueError("Invalid sound path")
        if ".." in candidate.parts:
            raise ValueError("Invalid sound path")
        try:
            candidate.relative_to(root)
        except ValueError as err:
            raise ValueError(f"Sound file must be inside {SOUND_ROOT}") from err
        system_root = PurePosixPath(SYSTEM_SOUND_ROOT)
        try:
            candidate.relative_to(system_root)
        except ValueError:
            pass
        else:
            raise ValueError(f"System sounds below {SYSTEM_SOUND_ROOT} cannot be deleted")
        return str(candidate)

    @classmethod
    def is_deletable_sound_path(cls, path: str) -> bool:
        try:
            cls._safe_deletable_sound_path(path)
        except (TypeError, ValueError):
            return False
        return True

    def coordinator_runtime_status(self) -> dict[str, str]:
        """Detect the dedicated Coordinator runtime and read its real state."""
        output = self.run_command(
            "if [ -x /data/m1s_coordinator/coordinator_status.sh ]; then "
            "/data/m1s_coordinator/coordinator_status.sh; "
            "else echo role=router; echo state=UNAVAILABLE; echo enabled=0; "
            "if [ -x /data/m1s_router/mqtt_io_service.sh ]; then "
            "echo mqtt_io_installed=1; else echo mqtt_io_installed=0; fi; "
            "if grep -q '^MQTT_IO_ENABLED=1$' "
            "/data/m1s_router/mqtt_io.conf 2>/dev/null; then "
            "echo mqtt_io_enabled=1; else echo mqtt_io_enabled=0; fi; "
            "if [ -r /tmp/m1s_router_mqtt_io.pid ] && "
            "kill -0 \"$(cat /tmp/m1s_router_mqtt_io.pid)\" 2>/dev/null; then "
            "echo mqtt_io_running=1; else echo mqtt_io_running=0; fi; fi"
        )
        status: dict[str, str] = {}
        for line in output.splitlines():
            key, separator, value = line.strip().partition("=")
            if separator and key in {
                "role", "state", "enabled", "port", "gpio33", "gpio18",
                "mqtt_io_installed", "mqtt_io_enabled", "mqtt_io_running",
            }:
                status[key] = value
        if status.get("role") != "router":
            if "state" not in status:
                raise RuntimeError("Hub returned no confirmed Zigbee role")
            status["role"] = "coordinator"
        return status

    def set_rgb(self, red: int, green: int, blue: int) -> None:
        values = [max(0, min(255, int(value))) for value in (red, green, blue)]
        if self.zigbee_role == "coordinator":
            raise RuntimeError("Coordinator RGB is MQTT-only")
        checksum = 0xA5 ^ values[0] ^ values[1] ^ values[2]
        frame = bytes([0xA5, *values, checksum])
        with self._lock:
            try:
                self._uart_send_locked(frame)
            except RouterMQTTIOActiveError:
                raise
            except Exception:
                # Keep RGB usable even if the optional TCP UART proxy cannot start.
                escaped = "".join(f"\\{value:03o}" for value in frame)
                output = self.run_command(
                    f"if grep -q '^MQTT_IO_ENABLED=1$' {ROUTER_MQTT_IO_CONF} "
                    f"2>/dev/null || {{ [ -r {ROUTER_MQTT_IO_PID} ] && "
                    f"kill -0 \"$(cat {ROUTER_MQTT_IO_PID})\" 2>/dev/null; }}; then "
                    f"echo {ROUTER_MQTT_IO_OWNER_MARKER}; else "
                    f"printf '{escaped}' > /dev/ttyS1; fi"
                )
                if ROUTER_MQTT_IO_OWNER_MARKER in output:
                    raise RouterMQTTIOActiveError(
                        "Persistent Router MQTT IO owns the JN5189 UART"
                    )

    def read_illuminance(self) -> dict[str, int]:
        """Read a validated A6 lux response from the JN5189 firmware."""
        if self.zigbee_role == "coordinator":
            raise RuntimeError("Coordinator illuminance is MQTT-only")
        with self._lock:
            last_error: Exception | None = None
            for attempt in range(2):
                try:
                    sock = self._connect_uart_locked()

                    # Discard a stale partial frame left by a previous failed read.
                    self._uart_rx.clear()
                    sock.settimeout(0.02)
                    while True:
                        try:
                            stale = sock.recv(256)
                            if not stale:
                                raise ConnectionError("UART tunnel closed")
                        except socket.timeout:
                            break

                    sock.sendall(UART_REQUEST_LUX)
                    deadline = time.monotonic() + 2.5
                    sock.settimeout(0.25)
                    while time.monotonic() < deadline:
                        try:
                            chunk = sock.recv(256)
                            if not chunk:
                                raise ConnectionError("UART tunnel closed")
                            self._uart_rx.extend(chunk)
                        except socket.timeout:
                            pass

                        while self._uart_rx:
                            try:
                                start = self._uart_rx.index(0xA6)
                            except ValueError:
                                self._uart_rx.clear()
                                break
                            if start:
                                del self._uart_rx[:start]
                            if len(self._uart_rx) < 8:
                                break
                            response = bytes(self._uart_rx[:8])
                            if response[7] == self._xor_checksum(response[:7]):
                                del self._uart_rx[:8]
                                return {
                                    "raw": int.from_bytes(response[1:3], "big"),
                                    "millivolts": int.from_bytes(response[3:5], "big"),
                                    "lux": int.from_bytes(response[5:7], "big"),
                                }
                            del self._uart_rx[0]
                    raise TimeoutError("No valid A6 lux response from JN5189")
                except (OSError, ConnectionError, TimeoutError) as err:
                    last_error = err
                    self._close_uart_locked()
                    if attempt == 0:
                        continue
            assert last_error is not None
            raise last_error

    def _coordinator_io(self, operation: str, values=()) -> dict:
        from .coordinator_io import request

        try:
            result = request(self, operation, values)
        except Exception:
            self.coordinator_io_state = None
            raise
        self.coordinator_io_state = result
        return result

    def rejoin_zigbee_network(self) -> None:
        """Write A7 once on the router. Pairing is confirmed in Zigbee2MQTT."""
        service = "/data/m1s_router/mqtt_io_service.sh"
        with self._lock:
            if self.zigbee_role != "router" or self.coordinator_runtime_status().get("role") != "router":
                raise RuntimeError("Rejoin requires a confirmed router")
            self._close_uart_locked()
            # Telnet echoes the shell source. Only match complete output lines,
            # and assemble the markers at runtime so an echo cannot match.
            output = self.run_command(
                f"if [ -e {ROUTER_MQTT_UART_MAINTENANCE} ] || "
                "netstat -lnt 2>/dev/null | grep -q ':1886 '; then "
                "printf 'M1S:%s\\n' BUSY; "
                f"elif grep -q '^MQTT_IO_ENABLED=1$' {ROUTER_MQTT_IO_CONF} 2>/dev/null || "
                f"{service} status >/dev/null 2>&1; then "
                f"if {service} uart-pause >/dev/null 2>&1; then "
                "printf 'M1S:%s\\n' PAUSED; else printf 'M1S:%s\\n' FAILED; fi; "
                "else printf 'M1S:%s\\n' LEGACY; fi",
                timeout=15.0,
            )
            lines = {line.strip() for line in output.splitlines()}
            paused = "M1S:PAUSED" in lines
            if not paused and "M1S:LEGACY" not in lines:
                raise RuntimeError("Router UART busy or MQTT pause failed")
            try:
                # The same raw UART as the TCP relay, without nc, FIFO or an
                # ACK reader. Never retry a potentially completed network reset.
                frame = "".join(f"\\{b:03o}" for b in UART_REQUEST_REJOIN)
                guard = (
                    f"test -e {ROUTER_MQTT_UART_MAINTENANCE}"
                    if paused else f"test ! -e {ROUTER_MQTT_UART_MAINTENANCE}"
                )
                result = self._run_command_locked(
                    f"if {guard} && ! {service} status >/dev/null 2>&1 && "
                    "stty -F /dev/ttyS1 115200 raw -echo && "
                    f"printf '{frame}' > /dev/ttyS1; then "
                    "printf 'M1S:%s\\n' WRITTEN; else printf 'M1S:%s\\n' FAILED; fi",
                    timeout=5.0,
                )
                if "M1S:WRITTEN" not in result.splitlines():
                    raise RuntimeError("A7 write unconfirmed")
            finally:
                if paused:
                    try:
                        # The hub's resume script cleans up the UART and starts
                        # the supervisor. Confirm the daemon, not just its echo.
                        status = self.run_command(
                            f"if [ -e {ROUTER_MQTT_UART_MAINTENANCE} ]; then "
                            f"{service} uart-resume; fi; "
                            f"for i in 1 2 3 4 5; do {service} status | "
                            "grep -q '^ROUTER_MQTT_IO_RUNNING ' && "
                            "{ printf 'M1S:%s\\n' RUNNING; break; }; sleep 1; done",
                            timeout=15.0,
                        )
                        if "M1S:RUNNING" not in status.splitlines():
                            raise RuntimeError("MQTT daemon not running")
                    except (OSError, RuntimeError) as err:
                        raise RouterMQTTResumeError("Check router MQTT IO") from err

    @staticmethod
    def _xor_checksum(data: bytes) -> int:
        checksum = 0
        for value in data:
            checksum ^= value
        return checksum

    @staticmethod
    def _validate_sound_content(content: bytes) -> None:
        try:
            with wave.open(io.BytesIO(content), "rb") as wav:
                valid = (
                    wav.getnchannels() == 1
                    and wav.getframerate() == 32000
                    and wav.getsampwidth() == 4
                    and wav.getcomptype() == "NONE"
                )
        except (EOFError, wave.Error) as err:
            raise ValueError("The selected file is not a valid WAV file") from err
        if not valid:
            raise ValueError(
                "WAV must be uncompressed PCM, mono, 32000 Hz, 32-bit little-endian"
            )

    def _sound_upload_capacity_locked(
        self,
        uploads: list[tuple[str, int]],
    ) -> dict[str, int]:
        """Reject one WAV before writing if /data would become too full."""
        if not uploads:
            raise ValueError("No sound files selected for upload")
        if len(uploads) != 1:
            raise ValueError("Upload accepts one WAV file at a time")

        destination, size = uploads[0]
        safe_destination = self._safe_sound_path(destination)
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ValueError("Invalid sound upload size")

        quoted_destination = shlex.quote(safe_destination)
        command = (
            "capacity_prefix='__M1S_SOUND_CAPACITY_'; invalid=0; "
            f"path={quoted_destination}; requested={size}; existing=0; "
            "if [ -f \"$path\" ]; then "
            "existing=$(wc -c < \"$path\" 2>/dev/null); "
            "case \"$existing\" in ''|*[!0-9]*) invalid=1 ;; esac; fi; "
            "available_kb=$(df -k /data 2>/dev/null | awk 'END {print $4}'); "
            "case \"$available_kb\" in ''|*[!0-9]*) invalid=1 ;; esac; "
            "if [ \"$invalid\" != 0 ]; then "
            "echo __M1S_SOUND_CAPACITY_VALIDATION_ERROR__; "
            "else growth=$((requested - existing)); "
            "available=$((available_kb * 1024)); projected=$((available - growth)); "
            f"reserve={SOUND_STORAGE_MIN_FREE_BYTES}; "
            "if [ \"$projected\" -lt \"$reserve\" ]; then "
            "printf '%s|%s|%s|%s|%s\\n' \"${capacity_prefix}LOW__\" "
            "\"$available\" \"$growth\" \"$projected\" \"$reserve\"; "
            "else printf '%s|%s|%s|%s|%s\\n' \"${capacity_prefix}OK__\" "
            "\"$available\" \"$growth\" \"$projected\" \"$reserve\"; fi; fi"
        )
        output = self.run_command(command, timeout=UPLOAD_COMMAND_TIMEOUT)

        for status in ("OK", "LOW"):
            marker = f"__M1S_SOUND_CAPACITY_{status}__|"
            for line in output.splitlines():
                clean_line = line.strip()
                if not clean_line.startswith(marker):
                    continue
                parts = clean_line.removeprefix(marker).split("|")
                if len(parts) != 4:
                    continue
                try:
                    available, growth, projected, reserve = map(int, parts)
                except ValueError:
                    continue
                result = {
                    "available_bytes": available,
                    "growth_bytes": growth,
                    "projected_bytes": projected,
                    "reserve_bytes": reserve,
                }
                if status == "LOW":
                    raise SoundStorageError(
                        "Upload would leave less than 8 MiB free on /data",
                        available_bytes=available,
                        projected_bytes=projected,
                        reserve_bytes=reserve,
                    )
                return result
        raise SoundStorageError(f"Sound storage capacity check failed: {output}")

    def validate_sound_upload_capacity(
        self,
        uploads: list[tuple[str, int]],
    ) -> dict[str, int]:
        """Public, serialized preflight for the selected WAV upload."""
        with self._lock:
            return self._sound_upload_capacity_locked(uploads)

    def upload_sounds(
        self,
        uploads: list[tuple[str, bytes]],
        progress: Callable[[int, int], None] | None = None,
    ) -> None:
        """Preflight and upload a complete batch under one client lock."""
        validated: list[tuple[str, bytes]] = []
        seen: set[str] = set()
        for destination, content in uploads:
            safe_destination = self._safe_sound_path(destination)
            if safe_destination in seen:
                raise ValueError(f"Duplicate sound upload destination: {safe_destination}")
            seen.add(safe_destination)
            self._validate_sound_content(content)
            validated.append((safe_destination, content))

        total_size = sum(len(content) for _, content in validated)
        uploaded_size = 0
        with self._lock:
            self._sound_upload_capacity_locked(
                [(destination, len(content)) for destination, content in validated]
            )
            for destination, content in validated:
                file_progress_high_water = 0

                def report_file_progress(current: int) -> None:
                    nonlocal file_progress_high_water
                    current = min(max(int(current), 0), len(content))
                    if current <= file_progress_high_water:
                        return
                    file_progress_high_water = current
                    if progress is not None:
                        progress(uploaded_size + current, total_size)

                try:
                    self._upload_sound_tcp_locked(
                        destination,
                        content,
                        report_file_progress,
                    )
                except Exception:
                    # BusyBox base64 is slower but provides a proven fallback.
                    self._upload_sound_base64_locked(
                        destination,
                        content,
                        report_file_progress,
                    )
                uploaded_size += len(content)
                if progress is not None:
                    progress(uploaded_size, total_size)

    def upload_sound(self, destination: str, content: bytes) -> None:
        self.upload_sounds([(destination, content)])

    def _upload_sound_tcp_locked(
        self,
        destination: str,
        content: bytes,
        progress: Callable[[int], None] | None = None,
    ) -> None:
        """Upload a WAV through a one-shot BusyBox nc listener and verify it."""
        parent = str(PurePosixPath(destination).parent)
        expected_size = len(content)
        expected_md5 = hashlib.md5(content).hexdigest()

        # Kill only stale upload listeners created for this dedicated port.
        # Do not use broad nc process kills because the hub can have unrelated nc services.
        start_command = (
            f"for p in $(ps w | grep '[n]c -l -p {UPLOAD_PORT}' | "
            "awk '{print $1}'); do kill -9 \"$p\" 2>/dev/null; done; "
            f'[ -f {UPLOAD_PID} ] && kill -9 "$(cat {UPLOAD_PID})" 2>/dev/null; '
            f"rm -f {UPLOAD_PID} {UPLOAD_TEMP}; mkdir -p '{parent}'; "
            f"nc -l -p {UPLOAD_PORT} > {UPLOAD_TEMP} "
            "2>/tmp/ha_m1s_sound_upload.log & "
            f"echo $! > {UPLOAD_PID}; "
            "i=0; while [ $i -lt 50 ]; do "
            f"netstat -lnt 2>/dev/null | grep -q ':{UPLOAD_PORT}' && "
            "echo __M1S_UPLOAD_LISTEN__ && break; "
            "sleep 0.1; i=$((i+1)); done"
        )
        output = self.run_command(start_command, timeout=UPLOAD_COMMAND_TIMEOUT)
        if "__M1S_UPLOAD_LISTEN__" not in output:
            raise ConnectionError("WAV upload listener did not start")

        upload_sock: socket.socket | None = None
        last_error: OSError | None = None
        for _ in range(30):
            try:
                upload_sock = socket.create_connection(
                    (self.host, UPLOAD_PORT), timeout=2.0
                )
                upload_sock.settimeout(
                    max(10.0, min(60.0, expected_size / 32768.0 + 10.0))
                )
                break
            except OSError as err:
                last_error = err
                time.sleep(0.1)
        if upload_sock is None:
            assert last_error is not None
            raise ConnectionError("Could not connect to WAV upload port") from last_error

        try:
            view = memoryview(content)
            sent_total = 0
            while sent_total < expected_size:
                sent = upload_sock.send(
                    view[sent_total : sent_total + UPLOAD_SOCKET_CHUNK_SIZE]
                )
                if sent <= 0:
                    raise ConnectionError("WAV upload socket closed during transfer")
                sent_total += sent
                if progress is not None:
                    progress(sent_total)
                # BusyBox nc on the M1S can close early when large payloads are
                # pushed at full host speed. A tiny pause keeps the receiver stable.
                time.sleep(0.002)
            upload_sock.shutdown(socket.SHUT_WR)
        finally:
            upload_sock.close()

        # nc is one-shot. Wait for it to close the file, then verify both size
        # and MD5 before replacing any existing destination file.
        finalize = (
            "i=0; while [ $i -lt 100 ]; do "
            f"pid=$(cat {UPLOAD_PID} 2>/dev/null); "
            f"size=$(wc -c < {UPLOAD_TEMP} 2>/dev/null || echo 0); "
            "[ -z \"$pid\" ] || ! kill -0 \"$pid\" 2>/dev/null || "
            f"[ \"${{size:-0}}\" -ge {expected_size} ] && break; "
            "sleep 0.2; i=$((i+1)); done; "
            f"actual=$(wc -c < {UPLOAD_TEMP} 2>/dev/null); "
            f"actual_md5=$(md5sum {UPLOAD_TEMP} 2>/dev/null | awk '{{print $1}}'); "
            f"if [ \"$actual\" = \"{expected_size}\" ] && "
            f"[ \"$actual_md5\" = \"{expected_md5}\" ]; then "
            f"mv {UPLOAD_TEMP} '{destination}'; chmod 664 '{destination}' 2>/dev/null; "
            f"rm -f {UPLOAD_PID}; echo __M1S_UPLOAD_OK__; "
            "else echo __M1S_UPLOAD_VERIFY_ERROR__:$actual:$actual_md5; fi"
        )
        try:
            output = self.run_command(finalize, timeout=UPLOAD_FINALIZE_TIMEOUT)
        except Exception:
            try:
                self.run_command(
                    _upload_cleanup_command(),
                    timeout=UPLOAD_COMMAND_TIMEOUT,
                )
            except Exception:
                pass
            raise
        if "__M1S_UPLOAD_OK__" not in output:
            self.run_command(
                _upload_cleanup_command(),
                timeout=UPLOAD_COMMAND_TIMEOUT,
            )
            raise IOError(f"WAV upload verification failed: {output}")
        if progress is not None:
            progress(expected_size)

    def _run_upload_chunk_locked(self, command: str) -> str:
        """Run one fallback chunk without waiting for the normal quiet period."""
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                sock = self._connect_locked()
                previous_timeout = sock.gettimeout()
                sock.settimeout(UPLOAD_FAST_TELNET_READ_TIMEOUT)
                try:
                    return self._run_command_locked(
                        command,
                        timeout=UPLOAD_COMMAND_TIMEOUT,
                    )
                finally:
                    if self._sock is sock:
                        sock.settimeout(previous_timeout)
            except (OSError, ConnectionError, TimeoutError) as err:
                last_error = err
                self._close_locked()
                if attempt == 0:
                    continue
        assert last_error is not None
        raise last_error

    def _upload_sound_base64_locked(
        self,
        destination: str,
        content: bytes,
        progress: Callable[[int], None] | None = None,
    ) -> None:
        """Fallback upload over Telnet using small base64 chunks, with MD5 check."""
        parent = str(PurePosixPath(destination).parent)
        encoded = base64.b64encode(content).decode("ascii")
        expected_size = len(content)
        expected_md5 = hashlib.md5(content).hexdigest()
        temp = "/tmp/ha_sound_upload.b64"
        decoded = "/tmp/ha_sound_upload_decoded.wav"
        self.run_command(
            f"mkdir -p '{parent}'; rm -f {temp} {decoded}; : > {temp}",
            timeout=UPLOAD_COMMAND_TIMEOUT,
        )
        for chunk_index, start in enumerate(
            range(0, len(encoded), UPLOAD_BASE64_CHUNK_SIZE),
            start=1,
        ):
            chunk = encoded[start : start + UPLOAD_BASE64_CHUNK_SIZE]
            self._run_upload_chunk_locked(
                f"printf '%s' '{chunk}' >> {temp}",
            )
            end = min(start + len(chunk), len(encoded))
            if progress is not None and (
                chunk_index % UPLOAD_PROGRESS_CHUNKS == 0 or end == len(encoded)
            ):
                progress(min(expected_size, (end * expected_size) // len(encoded)))
        output = self.run_command(
            f"base64 -d {temp} > {decoded} && "
            f"actual=$(wc -c < {decoded}); "
            f"actual_md5=$(md5sum {decoded} | awk '{{print $1}}'); "
            f"if [ \"$actual\" = \"{expected_size}\" ] && "
            f"[ \"$actual_md5\" = \"{expected_md5}\" ]; then "
            f"mv {decoded} '{destination}'; chmod 664 '{destination}' 2>/dev/null; "
            "echo __M1S_UPLOAD_OK__; "
            "else echo __M1S_UPLOAD_VERIFY_ERROR__:$actual:$actual_md5; fi; "
            f"rm -f {temp} {decoded}",
            timeout=UPLOAD_FINALIZE_TIMEOUT,
        )
        if "__M1S_UPLOAD_OK__" not in output:
            raise IOError(f"Base64 WAV upload verification failed: {output}")
        if progress is not None:
            progress(expected_size)

    def delete_sounds(self, paths: list[str]) -> int:
        """Delete one confirmed non-system WAV selection without a backup."""
        safe_paths = list(
            dict.fromkeys(self._safe_deletable_sound_path(path) for path in paths)
        )
        if not safe_paths:
            raise ValueError("No sound files selected")
        relative_paths = [path.removeprefix("/") for path in safe_paths]
        manifest = "".join(f"{path}\n" for path in relative_paths)
        encoded = base64.b64encode(manifest.encode("utf-8")).decode("ascii")
        token = secrets.token_hex(8)
        manifest_path = f"/tmp/ha_m1s_sound_delete_{token}.list"
        encoded_path = f"{manifest_path}.b64"
        quoted_manifest = shlex.quote(manifest_path)
        quoted_encoded = shlex.quote(encoded_path)
        cleanup = f"rm -f {quoted_manifest} {quoted_encoded}"

        setup_output = self.run_command(
            "stage_prefix='__M1S_DELETE_STAGE_'; "
            f"{cleanup}; : > {quoted_encoded} && "
            "printf '%s\\n' \"${stage_prefix}READY__\"",
            timeout=UPLOAD_COMMAND_TIMEOUT,
        )
        if "__M1S_DELETE_STAGE_READY__" not in setup_output:
            raise IOError(f"Sound deletion staging failed: {setup_output}")

        output = ""
        try:
            for index in range(0, len(encoded), SOUND_DELETE_BASE64_CHUNK_SIZE):
                chunk = encoded[index:index + SOUND_DELETE_BASE64_CHUNK_SIZE]
                chunk_output = self.run_command(
                    "chunk_prefix='__M1S_DELETE_CHUNK_'; "
                    f"printf '%s' '{chunk}' >> {quoted_encoded} && "
                    "printf '%s\\n' \"${chunk_prefix}OK__\"",
                    timeout=UPLOAD_COMMAND_TIMEOUT,
                )
                if "__M1S_DELETE_CHUNK_OK__" not in chunk_output:
                    raise IOError(f"Sound deletion manifest upload failed: {chunk_output}")

            command = (
                "delete_prefix='__M1S_SOUND_DELETE_'; "
                f"LIST={quoted_manifest}; ENCODED={quoted_encoded}; "
                "if ! base64 -d \"$ENCODED\" > \"$LIST\"; then "
                "echo __M1S_SOUND_MANIFEST_ERROR__; "
                "elif [ ! -s \"$LIST\" ]; then "
                "echo __M1S_SOUND_MANIFEST_EMPTY__; "
                "else "
                "rm -f \"$ENCODED\"; validate_failed=0; "
                "while IFS= read -r path; do "
                "case \"$path\" in "
                "data/musics/music-us/*) validate_failed=1; break ;; "
                "data/musics/*.wav|data/musics/*.WAV) ;; "
                "*) validate_failed=1; break ;; esac; "
                "if [ ! -f \"/$path\" ]; then validate_failed=1; break; fi; "
                "done < \"$LIST\"; sync; "
                "if [ \"$validate_failed\" != 0 ]; then "
                "echo __M1S_SOUND_DELETE_VALIDATION_ERROR__; "
                "else delete_failed=0; deleted=0; "
                "while IFS= read -r path; do "
                "if rm -f \"/$path\"; then deleted=$((deleted + 1)); "
                "else delete_failed=1; break; fi; "
                "done < \"$LIST\"; sync; "
                "if [ \"$delete_failed\" = 0 ]; then "
                "printf '%s:%s\\n' \"${delete_prefix}OK__\" \"$deleted\"; "
                "else echo __M1S_SOUND_DELETE_ERROR__:$deleted; fi; fi; fi; "
                "rm -f \"$LIST\" \"$ENCODED\""
            )
            output = self.run_command(command, timeout=SOUND_DELETE_FINALIZE_TIMEOUT)
        finally:
            try:
                self.run_command(cleanup, timeout=UPLOAD_COMMAND_TIMEOUT)
            except (OSError, ConnectionError, TimeoutError):
                pass

        marker = "__M1S_SOUND_DELETE_OK__:"
        for line in output.splitlines():
            clean_line = line.strip()
            if clean_line.startswith(marker):
                deleted_text = clean_line.removeprefix(marker).strip()
                if deleted_text.isdigit() and int(deleted_text) == len(safe_paths):
                    return int(deleted_text)
        raise IOError(f"Sound deletion failed: {output}")

    def delete_sound(self, path: str) -> int:
        return self.delete_sounds([path])

    def ensure_fast_button_polling(self) -> bool:
        """Migrate the existing hub GPIO watcher from 100 ms to 20 ms polling.

        Only physical-button timing is changed. The click window remains 0.8 s,
        HOLD remains 1.2 s and HOLD repeat remains 0.5 s by scaling the existing
        tick counters from 100 ms ticks to 20 ms ticks.
        """
        command = (
            "SCRIPT=/data/scripts/gpio_button_watch.sh; "
            "CONF=/data/scripts/gpio_button_watch.conf; "
            "if [ ! -f \"$SCRIPT\" ] || [ ! -f \"$CONF\" ]; then "
            "echo __M1S_BUTTON_TIMING_NOT_INSTALLED__; exit 0; fi; "
            "changed=0; "
            "if grep -q 'tenths \\* 100000' \"$SCRIPT\"; then "
            "cp \"$SCRIPT\" /tmp/gpio_button_watch.sh.v0301; "
            "sed -i 's/tenths \\* 100000/tenths * 20000/' /tmp/gpio_button_watch.sh.v0301; "
            "sed -i 's/RUN_SECONDS \\* 10 \\/ POLL_INTERVAL_TENTHS/RUN_SECONDS * 50 \\/ POLL_INTERVAL_TENTHS/' /tmp/gpio_button_watch.sh.v0301; "
            "if grep -q 'tenths \\* 20000' /tmp/gpio_button_watch.sh.v0301 && "
            "grep -q 'RUN_SECONDS \\* 50 \\/ POLL_INTERVAL_TENTHS' /tmp/gpio_button_watch.sh.v0301; then "
            "mv /tmp/gpio_button_watch.sh.v0301 \"$SCRIPT\"; chmod 755 \"$SCRIPT\"; changed=1; "
            "else rm -f /tmp/gpio_button_watch.sh.v0301; echo __M1S_BUTTON_TIMING_PATCH_FAILED__; exit 0; fi; "
            "fi; "
            "if ! grep -q 'tenths \\* 20000' \"$SCRIPT\"; then "
            "echo __M1S_BUTTON_TIMING_UNSUPPORTED__; exit 0; fi; "
            "grep -q '^DOUBLE_WINDOW_TENTHS=40$' \"$CONF\" || { sed -i 's/^DOUBLE_WINDOW_TENTHS=.*/DOUBLE_WINDOW_TENTHS=40/' \"$CONF\"; changed=1; }; "
            "grep -q '^HOLD_TENTHS=60$' \"$CONF\" || { sed -i 's/^HOLD_TENTHS=.*/HOLD_TENTHS=60/' \"$CONF\"; changed=1; }; "
            "grep -q '^HOLD_REPEAT_TENTHS=25$' \"$CONF\" || { sed -i 's/^HOLD_REPEAT_TENTHS=.*/HOLD_REPEAT_TENTHS=25/' \"$CONF\"; changed=1; }; "
            "if [ \"$changed\" = '1' ]; then "
            "cp \"$CONF\" /tmp/gpio_button_watch.conf.v0301; "
            "sed -i 's/^ENABLE_GPIO_BUTTON_WATCH=.*/ENABLE_GPIO_BUTTON_WATCH=1/' \"$CONF\"; "
            "sed -i 's/^DRY_RUN=.*/DRY_RUN=0/' \"$CONF\"; "
            "sed -i 's/^RUN_SECONDS=.*/RUN_SECONDS=0/' \"$CONF\"; "
            "self=$$; parent=$PPID; "
            "for p in $(ps w | grep '[g]pio_button_watch.sh' | grep -v 'SCRIPT=' | awk '{print $1}'); do "
            "[ \"$p\" = \"$self\" ] || [ \"$p\" = \"$parent\" ] || kill \"$p\" 2>/dev/null; done; "
            "\"$SCRIPT\" >> /tmp/gpio_button_watch_boot_guard.log 2>&1 & "
            "sleep 1; cp /tmp/gpio_button_watch.conf.v0301 \"$CONF\"; rm -f /tmp/gpio_button_watch.conf.v0301; "
            "fi; "
            "if grep -q 'tenths \\* 20000' \"$SCRIPT\" && "
            "grep -q '^DOUBLE_WINDOW_TENTHS=40$' \"$CONF\" && "
            "grep -q '^HOLD_TENTHS=60$' \"$CONF\" && "
            "grep -q '^HOLD_REPEAT_TENTHS=25$' \"$CONF\"; then "
            "echo __M1S_BUTTON_TIMING_OK__; else echo __M1S_BUTTON_TIMING_VERIFY_FAILED__; fi"
        )
        output = self.run_command(command, timeout=15.0)
        return "__M1S_BUTTON_TIMING_OK__" in output
