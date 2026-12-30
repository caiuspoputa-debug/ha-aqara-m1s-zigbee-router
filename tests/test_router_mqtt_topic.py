"""MQTT IP migration regressions with isolated shell and HA stand-ins."""

import asyncio
import base64
import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

from shell_test_support import shell_command, shell_path

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components/aqara_m1s_zigbee_router"
SCRIPT = COMPONENT / "router_mqtt_topic_sync.sh"
spec = importlib.util.spec_from_file_location("topic_recovery_under_test", COMPONENT / "router_mqtt_topic.py")
topic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(topic)


class WrapperTests(unittest.TestCase):
    def client(self, **changes):
        fields = dict(host="192.168.0.210", zigbee_role="router", mqtt_io_confirmed=True,
                      run_isolated_commands=Mock(return_value="M1S_ROUTER_TOPIC_SYNC_REPAIRED\n"))
        fields.update(changes)
        return types.SimpleNamespace(**fields)

    def test_repaired_topic_uses_isolated_client_and_short_lines(self):
        client = self.client()
        self.assertEqual(topic.ensure_router_mqtt_topic(client), "repaired")
        commands = client.run_isolated_commands.call_args.args[0]
        command = commands[-1]
        self.assertEqual(client.run_isolated_commands.call_args.kwargs["timeout"], 45)
        self.assertIn("M1S_EXPECTED_IPV4=192.168.0.210", command)
        self.assertLess(max(map(len, commands)), 1850)
        self.assertLess(max(map(len, "\n".join(commands).splitlines())), 512)
        self.assertLessEqual(max(len(cmd.splitlines()) for cmd in commands), 4)
        lines = "\n".join(commands[:-1]).splitlines()
        prefix = '__m1s_topic_sync_payload="${__m1s_topic_sync_payload}"'
        self.assertEqual(lines[0], "__m1s_topic_sync_payload=''")
        self.assertTrue(all(part.startswith(prefix) for part in lines[1:]))
        payload = "".join(part[len(prefix):] for part in lines[1:])
        self.assertEqual(base64.b64decode(payload), SCRIPT.read_bytes())

    def test_coordinator_never_receives_a_command(self):
        client = self.client(zigbee_role="coordinator")
        self.assertEqual(topic.ensure_router_mqtt_topic(client), "not_used")
        self.assertEqual(topic.ensure_router_mqtt_topic(client, broker_config=b'test'), "not_used")
        client.run_isolated_commands.assert_not_called()

    def test_credentials_use_bounded_lines_and_require_application(self):
        client = self.client(run_isolated_commands=Mock(return_value="M1S_ROUTER_TOPIC_SYNC_NOT_USED"))
        with self.assertRaises(RuntimeError):
            topic.ensure_router_mqtt_topic(client, broker_config=b'BROKER_HOST=test\n' + b'x' * 600)
        commands = client.run_isolated_commands.call_args.args[0]
        self.assertLess(max(map(len, "\n".join(commands).splitlines())), 512)
        self.assertNotIn("BROKER_HOST=test", "\n".join(commands))

    def test_disabled_or_unconfirmed_agent_is_not_enabled(self):
        client = self.client(mqtt_io_confirmed=False)
        self.assertEqual(topic.ensure_router_mqtt_topic(client), "not_used")
        client.run_isolated_commands.assert_not_called()

    def test_ready_and_legacy_runtime_are_accepted(self):
        for marker, expected in (("READY", "ready"), ("NOT_USED", "not_used")):
            self.assertEqual(topic.ensure_router_mqtt_topic(self.client(
                run_isolated_commands=Mock(return_value="M1S_ROUTER_TOPIC_SYNC_" + marker))), expected)

    def test_unknown_echo_and_unconfirmed_output_are_rejected(self):
        for output in ("", "echo M1S_ROUTER_TOPIC_SYNC_READY", "M1S_ROUTER_TOPIC_SYNC_DEFERRED"):
            with self.assertRaises(RuntimeError):
                topic.ensure_router_mqtt_topic(self.client(run_isolated_commands=Mock(return_value=output)))

    def test_invalid_host_is_rejected_before_transmission(self):
        for host in ("192.168.0.210;reboot", "not-an-ip", "192.168.0.210\n"):
            client = self.client(host=host)
            with self.assertRaises(ValueError):
                topic.ensure_router_mqtt_topic(client)
            client.run_isolated_commands.assert_not_called()


class IsolatedSessionTests(unittest.TestCase):
    def setUp(self):
        import test_coordinator_profile as support
        self.client_type = support.client_module.AqaraM1SClient

    def test_commands_share_one_session_and_disconnect_without_service_cleanup(self):
        client = self.client_type("192.168.0.203")
        calls = []
        def execute(instance, command, *, timeout):
            calls.append((instance, command, timeout))
            return "READY" if command == "execute" else ""
        with patch.object(self.client_type, "_run_command_locked", execute), \
             patch.object(self.client_type, "disconnect") as disconnect, \
             patch.object(self.client_type, "close") as close:
            result = client.run_isolated_commands(["init", "append", "execute"], timeout=45)
        self.assertEqual(result, "READY")
        self.assertEqual([c[1] for c in calls], ["init", "append", "execute"])
        self.assertTrue(all(c[0] is calls[0][0] for c in calls))
        self.assertIsNot(calls[0][0], client)
        disconnect.assert_called_once()
        close.assert_not_called()

    def test_partial_upload_aborts_without_retry_or_execution(self):
        client = self.client_type("192.168.0.203")
        with patch.object(self.client_type, "_run_command_locked", side_effect=["", TimeoutError("lost ack")]) as execute, \
             patch.object(self.client_type, "disconnect") as disconnect:
            with self.assertRaises(TimeoutError):
                client.run_isolated_commands(["init", "append", "execute"], timeout=45)
        self.assertEqual([c.args[0] for c in execute.call_args_list], ["init", "append"])
        disconnect.assert_called_once()


class ShellTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="mqtt-ip-test-", dir=ROOT.parent)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.base = self.root / "data/m1s_router"
        self.base.mkdir(parents=True)
        (self.root / "tmp").mkdir()
        self.bin = self.root / "commands"
        self.bin.mkdir()
        # This is the applet subset of BusyBox 1.22 on M1S routers.
        for unavailable in ("cmp", "rmdir"):
            self.write_executable(self.bin / unavailable, """#!/bin/sh
echo unavailable >> "$M1S_TOPIC_SYNC_ROOT/missing_utility"
exit 127
""")
        self.addCleanup(self.check_applet_compatibility)
        self.conf = self.base / "mqtt_io.conf"
        self.conf.write_text("MQTT_IO_ENABLED=1\nTOPIC_ID=AUTO\n")
        self.runtime = self.root / "tmp/m1s_router_mqtt_io_runtime.conf"
        self.runtime.write_text("TOPIC_ID=46\n")
        self.log = self.root / "tmp/m1s_router_mqtt_io.log"
        self.log.write_text("MQTT connected and command topics subscribed\ninitial state, lux and telemetry published\n")
        self.write_executable(self.bin / "ifconfig", """#!/bin/sh
echo "inet addr:${TEST_CURRENT_IP:-192.168.0.210}  Bcast:192.168.0.255"
""")
        self.write_executable(self.bin / "netstat", """#!/bin/sh
printf '%s\n' "${TEST_LISTENER:-}"
""")
        self.write_executable(self.base / "mqtt_io_service.sh", """#!/bin/sh
root="$M1S_TOPIC_SYNC_ROOT"
case "$1" in
status)
    [ "${TEST_RUNNING:-1}" = 1 ] || exit 1
    echo "${TEST_STATUS:-ROUTER_MQTT_IO_RUNNING supervisor=10 daemon=11}"
    ;;
restart)
    echo restart >> "$root/restarts"
    [ "${TEST_RESTART_FAIL:-0}" = 0 ] || exit 1
    if [ "${TEST_UPDATE_TOPIC:-1}" = 1 ]; then
        # Like the kit resolver, rebuild the runtime file even for a fixed topic.
        . "$root/data/m1s_router/mqtt_io.conf"
        case "$TOPIC_ID" in AUTO|auto|'') TOPIC_ID="${M1S_EXPECTED_IPV4##*.}";; esac
        printf 'TOPIC_ID=%s\n' "$TOPIC_ID" > "$root/tmp/m1s_router_mqtt_io_runtime.conf"
    fi
    if [ "${TEST_FRESH_LOG:-1}" = 1 ]; then
        echo 'MQTT connected and command topics subscribed' >> "$root/tmp/m1s_router_mqtt_io.log"
        echo 'initial state, lux and telemetry published' >> "$root/tmp/m1s_router_mqtt_io.log"
    fi
    ;;
*) exit 1 ;;
esac
""")
        tested = SCRIPT
        if os.environ.get("M1S_TEST_BUSYBOX"):
            # Standalone BusyBox ash prefers built-in applets over PATH. Keep
            # the fixture isolated from the test laptop's real IP and ports.
            tested = self.root / "isolated.sh"
            self.write_executable(tested, "".join(
                f'{name}() {{ "$M1S_TOPIC_SYNC_ROOT/commands/{name}" "$@"; }}\n'
                for name in ("ifconfig", "netstat", "cmp", "rmdir")
            ) + SCRIPT.read_text())
        args = shell_command(shell_path(tested))
        args[0] = shutil.which(args[0]) or args[0]
        self.args = args
        self.environment = dict(os.environ, M1S_TOPIC_SYNC_ROOT=shell_path(self.root),
                                M1S_EXPECTED_IPV4="192.168.0.210", M1S_TOPIC_SYNC_WAIT_SECONDS="0")
        self.environment["PATH"] = shell_path(self.bin) + ":/usr/bin:/bin"

    def write_executable(self, path, content):
        path.write_text(content, newline="\n")
        path.chmod(0o755)

    def check_applet_compatibility(self):
        self.assertFalse((self.root / "missing_utility").exists())

    def run_script(self, **environment):
        return subprocess.run(self.args, env=dict(self.environment, **environment),
                              capture_output=True, text=True, timeout=10)

    def assert_not_restarted(self):
        self.assertFalse((self.root / "restarts").exists())

    def broker_fixture(self):
        button = self.root / "data/m1s_button"
        button.mkdir()
        self.broker = button / "m1s_button.conf"
        self.broker.write_text("BROKER_HOST=old\n")
        self.write_executable(button / "m1s_mqtt_publish.sh", "#!/bin/sh\n")
        self.runtime.write_text("TOPIC_ID=210\n")
        self.profile = b"BROKER_HOST=192.0.2.50\nBROKER_PORT=1883\nMQTT_USERNAME=test\nMQTT_PASSWORD='sample;123'\n"
        self.pending = self.root / "tmp/m1s_router_mqtt_reload.pending"

    def push(self, profile=None, **changes):
        def execute(commands, timeout):
            result = subprocess.run(
                [*self.args[:-1], "-s"], input="\n".join(commands) + "\n",
                env=dict(self.environment, **changes), capture_output=True, text=True, timeout=15)
            self.assertNotIn("sample;123", result.stdout + result.stderr)
            return result.stdout
        client = types.SimpleNamespace(host="192.168.0.210", zigbee_role="router",
                                       mqtt_io_confirmed=True, run_isolated_commands=execute)
        return topic.ensure_router_mqtt_topic(client, broker_config=profile or self.profile)

    def test_broker_change_same_topic_retry_unchanged_and_credential_rotation(self):
        self.broker_fixture()
        self.assertEqual(self.push(), "repaired")
        self.assertFalse(self.pending.exists())
        self.assertEqual(self.broker.read_bytes(), self.profile)
        self.assertEqual(self.push(), "ready")
        self.assertEqual((self.root / "restarts").read_text(), "restart\n")
        current = self.profile
        for old, new in [(b"1883", b"1884"), (b"test", b"user"), (b"sample", b"new-password")]:
            updated = current.replace(old, new)
            self.assertEqual(self.push(updated), "repaired")
            self.assertEqual((self.broker.parent / "m1s_button.conf.before_shared").read_bytes(), current)
            self.assertEqual(self.push(updated), "ready")
            current = updated
        self.assertEqual((self.root / "restarts").read_text(), "restart\n" * 4)

    def test_broker_and_ip_change_only_restart_once(self):
        self.broker_fixture()
        self.runtime.write_text("TOPIC_ID=120\n")
        self.assertEqual(self.push(), "repaired")
        self.assertEqual(self.runtime.read_text(), "TOPIC_ID=210\n")
        self.assertEqual((self.root / "restarts").read_text(), "restart\n")

    def test_upgrade_recovers_when_previous_integration_only_saved_file(self):
        self.broker_fixture()
        self.broker.write_bytes(self.profile)
        os.utime(self.runtime, (10000, 10000))
        self.assertEqual(self.push(), "repaired")
        self.assertEqual(self.push(), "ready")
        self.assertEqual((self.root / "restarts").read_text(), "restart\n")

    def test_stale_legacy_directory_and_old_topic_after_migration(self):
        self.broker_fixture()
        self.broker.write_bytes(self.profile)
        self.runtime.write_text("TOPIC_ID=225\n")
        legacy = self.root / "tmp/m1s_router_topic_sync.lock"
        legacy.mkdir()
        os.utime(legacy, (10000, 10000))
        self.assertEqual(self.push(), "repaired")
        self.assertTrue(legacy.is_dir())
        self.assertEqual(self.runtime.read_text(), "TOPIC_ID=210\n")
        self.assertEqual(self.push(), "ready")
        self.assertFalse((self.root / "tmp/m1s_router_topic_sync.pid").exists())
        self.assertFalse((self.broker.parent / "m1s_button.conf.before_shared").exists())
        self.assertEqual((self.root / "restarts").read_text(), "restart\n")

    def test_live_lock_defers_dead_lock_recovers(self):
        self.broker_fixture()
        pid = self.root / "tmp/m1s_router_topic_sync.pid"
        pid.write_text(str(os.getpid()))
        with self.assertRaises(RuntimeError):
            self.push()
        self.assertEqual(pid.read_text(), str(os.getpid()))
        self.assert_not_restarted()
        pid.write_text("99999999")
        self.assertEqual(self.push(), "repaired")
        self.assertFalse(pid.exists())

    def test_nonempty_old_lock_is_untouched(self):
        self.broker_fixture()
        legacy = self.root / "tmp/m1s_router_topic_sync.lock"
        legacy.mkdir()
        note = legacy / "owner"
        note.write_text("other")
        os.utime(legacy, (10000, 10000))
        with self.assertRaises(RuntimeError):
            self.push()
        self.assertEqual(note.read_text(), "other")
        self.assert_not_restarted()

    def test_manual_topic_gets_broker_reload_without_changing_id(self):
        self.broker_fixture()
        self.conf.write_text("MQTT_IO_ENABLED=1\nTOPIC_ID=106\n")
        self.runtime.write_text("TOPIC_ID=106\n")
        self.assertEqual(self.push(), "repaired")
        self.assertEqual(self.runtime.read_text(), "TOPIC_ID=106\n")
        self.assertEqual(self.push(), "broker_only")
        self.assertEqual((self.root / "restarts").read_text(), "restart\n")

    def test_coordinator_and_wrong_device_never_receive_credentials(self):
        self.broker_fixture()
        with self.assertRaises(RuntimeError):
            self.push(TEST_CURRENT_IP="192.168.0.99")
        folder = self.root / "data/m1s_coordinator"
        folder.mkdir()
        (folder / "dedicated_mode").touch()
        with self.assertRaises(RuntimeError):
            self.push()
        self.assertEqual(self.broker.read_text(), "BROKER_HOST=old\n")
        self.assert_not_restarted()

    def test_optional_agent_stays_disabled(self):
        self.broker_fixture()
        self.conf.write_text("MQTT_IO_ENABLED=0\nTOPIC_ID=AUTO\n")
        self.assertEqual(self.push(), "broker_only")
        self.assertEqual(self.broker.read_bytes(), self.profile)
        self.assert_not_restarted()
        self.assertFalse(self.pending.exists())

    def test_broker_saved_during_alert_is_reloaded_when_idle(self):
        self.broker_fixture()
        with self.assertRaises(RuntimeError):
            self.push(TEST_LISTENER="tcp 0 0 0.0.0.0:12347 0.0.0.0:* LISTEN")
        self.assert_not_restarted()
        self.assertEqual(self.broker.read_bytes(), self.profile)
        self.assertTrue(self.pending.exists())
        self.assertEqual(self.push(), "repaired")
        self.assertFalse(self.pending.exists())

    def test_failed_service_retry_with_identical_profile(self):
        self.broker_fixture()
        with self.assertRaises(RuntimeError):
            self.push(TEST_RESTART_FAIL="1")
        self.assertTrue(self.pending.exists())
        self.assertEqual(self.push(), "repaired")
        self.assertEqual((self.root / "restarts").read_text(), "restart\n" * 2)

    def test_late_publication_without_restart_loop(self):
        self.broker_fixture()
        with self.assertRaises(RuntimeError):
            self.push(TEST_FRESH_LOG="0")
        with self.log.open("a") as log:
            log.write("MQTT connected and command topics subscribed\n")
        with self.assertRaises(RuntimeError):
            self.push()
        with self.log.open("a") as log:
            log.write("initial state, lux and telemetry published\n")
        self.assertEqual(self.push(), "repaired")
        self.assertEqual((self.root / "restarts").read_text(), "restart\n")
        self.assertFalse(self.pending.exists())

    def test_waiting_supervisor_does_not_confirm_or_repeat_reload(self):
        self.broker_fixture()
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                self.push(TEST_STATUS="ROUTER_MQTT_IO_WAITING supervisor=10")
        self.assertTrue(self.pending.exists())
        self.assertEqual(self.push(), "repaired")
        self.assertEqual((self.root / "restarts").read_text(), "restart\n")

    def test_partial_config_does_not_change_live_broker(self):
        self.broker_fixture()
        result = self.run_script(M1S_BROKER_DATA="YmFk", M1S_BROKER_SUM="incorrect")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.broker.read_text(), "BROKER_HOST=old\n")
        self.assert_not_restarted()
        self.assertFalse(list(self.broker.parent.glob(".mqtt.*")))
        self.assertFalse((self.root / "tmp/m1s_router_topic_sync.pid").exists())

    def test_missing_line_in_packet_never_executes(self):
        self.broker_fixture()
        def drop_line(commands, timeout):
            lines = commands[0].splitlines()
            self.assertEqual(len(lines), 4)
            commands[0] = "\n".join(lines[:2] + lines[3:])
            result = subprocess.run(
                [*self.args[:-1], "-s"], input="\n".join(commands) + "\n",
                env=self.environment, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            return result.stdout
        client = types.SimpleNamespace(host="192.168.0.210", zigbee_role="router",
                                       mqtt_io_confirmed=True, run_isolated_commands=drop_line)
        with self.assertRaises(RuntimeError):
            topic.ensure_router_mqtt_topic(client, broker_config=self.profile)
        self.assertEqual(self.broker.read_text(), "BROKER_HOST=old\n")
        self.assert_not_restarted()

    def test_ip_change_repairs_topic_and_confirms_new_publication(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("M1S_ROUTER_TOPIC_SYNC_REPAIRED", result.stdout)
        self.assertEqual(self.runtime.read_text(), "TOPIC_ID=210\n")
        self.assertEqual(self.conf.read_text(), "MQTT_IO_ENABLED=1\nTOPIC_ID=AUTO\n")
        self.assertEqual((self.root / "restarts").read_text(), "restart\n")
        self.assertFalse((self.root / "tmp/m1s_router_topic_sync.lock").exists())

    def test_slow_boot_defers_until_ring_frame(self):
        proc = self.root / "proc"
        proc.mkdir()
        (proc / "uptime").write_text("33.3 14.0\n")
        boot = self.root / "tmp/post_init.log"
        for state in ("Telnet start requested", "JN5189 Router reset released"):
            boot.write_text(state + "\n")
            self.assertIn("SYNC_DEFERRED", self.run_script().stdout)
            self.assert_not_restarted()
        boot.write_text("JN5189 Router reset released\nRing light OFF sent\n")
        self.assertIn("SYNC_REPAIRED", self.run_script().stdout)

    def test_older_boot_without_markers_has_bounded_grace(self):
        (self.root / "proc").mkdir()
        uptime = self.root / "proc/uptime"
        uptime.write_text("119.9 1")
        self.assertIn("SYNC_DEFERRED", self.run_script().stdout)
        uptime.write_text("120.0 2")
        self.assertIn("SYNC_REPAIRED", self.run_script().stdout)

    def test_early_lux_failure_retries_once_then_waits_for_fresh_publish(self):
        self.broker_fixture()
        self.broker.write_bytes(self.profile)
        self.pending.write_text("3\n")
        warning = "MQTT connected and command topics subscribed\nWARN initial lux refresh unavailable\n"
        with self.log.open("a") as log:
            log.write(warning)
        with self.assertRaises(RuntimeError):
            self.push(TEST_LISTENER="tcp 0 0 0.0.0.0:12349 0.0.0.0:* LISTEN")
        self.assert_not_restarted()
        with self.assertRaises(RuntimeError):
            self.push(TEST_FRESH_LOG="0")
        with self.log.open("a") as log:
            log.write(warning)
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                self.push()
        self.assertEqual((self.root / "restarts").read_text(), "restart\n")
        with self.log.open("a") as log:
            log.write("MQTT connected and command topics subscribed\ninitial state, lux and telemetry published\n")
        self.assertEqual(self.push(), "repaired")
        self.assertEqual(self.push(), "ready")
        self.assertFalse(self.pending.exists())
        self.assertFalse((self.root/"tmp/m1s_router_mqtt_lux.retried").exists())

    def test_failed_lux_recovery_is_not_replayed(self):
        self.broker_fixture()
        self.broker.write_bytes(self.profile)
        self.pending.write_text("1")
        self.log.write_text("MQTT connected and command topics subscribed\nWARN initial lux refresh unavailable\n")
        for _ in range(3):
            with self.assertRaises(RuntimeError):
                self.push(TEST_RESTART_FAIL="1")
        self.assertEqual((self.root / "restarts").read_text(), "restart\n")

    def test_initial_lux_failure_without_pending_is_also_repaired(self):
        self.runtime.write_text("TOPIC_ID=210\n")
        self.log.write_text("MQTT connected and command topics subscribed\nWARN initial lux refresh unavailable\n")
        self.assertIn("SYNC_REPAIRED", self.run_script().stdout)
        self.assertIn("SYNC_READY", self.run_script().stdout)
        self.assertEqual((self.root / "restarts").read_text(), "restart\n")

    def test_correct_topic_is_idempotent(self):
        self.runtime.write_text("TOPIC_ID=210\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("M1S_ROUTER_TOPIC_SYNC_READY", result.stdout)
        self.assert_not_restarted()

    def test_disabled_agent_is_not_started(self):
        self.conf.write_text("MQTT_IO_ENABLED=0\nTOPIC_ID=AUTO\n")
        self.assertIn("M1S_ROUTER_TOPIC_SYNC_NOT_USED", self.run_script().stdout)
        self.assert_not_restarted()

    def test_explicit_topic_is_not_overwritten(self):
        self.conf.write_text("MQTT_IO_ENABLED=1\nTOPIC_ID=106\n")
        self.assertIn("M1S_ROUTER_TOPIC_SYNC_NOT_USED", self.run_script().stdout)
        self.assert_not_restarted()

    def test_missing_legacy_agent_is_skipped(self):
        self.conf.unlink()
        self.assertIn("M1S_ROUTER_TOPIC_SYNC_NOT_USED", self.run_script().stdout)
        self.assert_not_restarted()

    def test_dedicated_coordinator_marker_blocks_restart(self):
        directory = self.root / "data/m1s_coordinator"
        directory.mkdir()
        (directory / "dedicated_mode").touch()
        self.assertIn("M1S_ROUTER_TOPIC_SYNC_NOT_USED", self.run_script().stdout)
        self.assert_not_restarted()

    def test_live_coordinator_role_blocks_restart(self):
        directory = self.root / "data/m1s_coordinator"
        directory.mkdir()
        self.write_executable(directory / "coordinator_status.sh", "#!/bin/sh\necho role=coordinator\n")
        self.assertIn("M1S_ROUTER_TOPIC_SYNC_NOT_USED", self.run_script().stdout)
        self.assert_not_restarted()

    def test_unconfirmed_or_alias_address_does_not_restart(self):
        self.assertNotEqual(self.run_script(TEST_CURRENT_IP="192.168.0.46").returncode, 0)
        self.assert_not_restarted()

    def test_active_wav_receivers_and_uart_tunnel_are_deferred(self):
        for port in (12347, 12348, 1886):
            result = self.run_script(TEST_LISTENER="tcp 0 0 0.0.0.0:" + str(port) + " 0.0.0.0:* LISTEN")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("M1S_ROUTER_TOPIC_SYNC_DEFERRED", result.stdout)
            self.assert_not_restarted()

    def test_uart_maintenance_and_concurrent_recovery_are_deferred(self):
        (self.root / "tmp/m1s_router_mqtt_uart_maintenance").touch()
        self.assertNotEqual(self.run_script().returncode, 0)
        self.assert_not_restarted()
        (self.root / "tmp/m1s_router_mqtt_uart_maintenance").unlink()
        (self.root / "tmp/m1s_router_topic_sync.lock").mkdir()
        self.assertNotEqual(self.run_script().returncode, 0)
        self.assert_not_restarted()

    def test_old_log_markers_never_confirm_a_new_restart(self):
        result = self.run_script(TEST_FRESH_LOG="0")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("M1S_ROUTER_TOPIC_SYNC_REPAIRED", result.stdout)

    def test_wrong_runtime_topic_and_failed_restart_are_rejected(self):
        for changes in ({"TEST_UPDATE_TOPIC": "0"}, {"TEST_RESTART_FAIL": "1"}):
            result = self.run_script(**changes)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("M1S_ROUTER_TOPIC_SYNC_REPAIRED", result.stdout)

    def test_broker_button_identity_and_audio_files_are_preserved(self):
        protected = (self.root / "data/m1s_button/m1s_button.conf",
                     self.root / "data/m1s_network/network.conf", self.root / "data/musics/alert.wav")
        for path in protected:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("unchanged-local-fixture\n")
        self.assertEqual(self.run_script().returncode, 0)
        for path in protected:
            self.assertEqual(path.read_text(), "unchanged-local-fixture\n")


class CoordinatorRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import test_coordinator_profile as support
        self.support = support
        self.topic_module = support.load("router_mqtt_topic")

    def coordinator(self, settings=None, confirmed=True):
        client = types.SimpleNamespace(host="192.168.0.210", zigbee_role="router", mqtt_io_confirmed=confirmed)
        hass = types.SimpleNamespace(loop=types.SimpleNamespace(time=lambda: 100), data={},
                                     async_create_task=asyncio.create_task,
                                     async_add_executor_job=AsyncMock(side_effect=lambda fn, *args: fn(*args)))
        coordinator = self.support.coordinator_module.AqaraM1SRouterCoordinator(hass, client)
        coordinator._set_visual_availability = Mock()
        coordinator._schedule_lux_refresh = Mock()
        coordinator._schedule_post_online_cleanup = Mock()
        manager = types.SimpleNamespace(settings=settings, revision=1)
        self.enterContext(patch.object(self.support.coordinator_module, "async_detect_hub_connectivity",
                                      AsyncMock(return_value=(True, "telnet"))))
        self.enterContext(patch.object(self.support.shared_mqtt, "get_shared_mqtt", AsyncMock(return_value=manager)))
        return coordinator, manager

    async def test_reload_repairs_without_saved_shared_credentials(self):
        coordinator, _ = self.coordinator()
        with patch.object(self.topic_module, "ensure_router_mqtt_topic", return_value="repaired") as repair:
            result = await coordinator._async_update_data()
            self.assertTrue(result["online"])
            await coordinator._mqtt_task
            repair.assert_called_once_with(coordinator.client)
        self.assertEqual(coordinator.mqtt_sync_state, "applied")
        self.assertEqual(coordinator._mqtt_applied, (1, 1, "192.168.0.210"))

    async def test_success_is_not_repeated_on_every_poll(self):
        coordinator, _ = self.coordinator()
        with patch.object(self.topic_module, "ensure_router_mqtt_topic", return_value="ready") as repair:
            await coordinator._async_update_data()
            await coordinator._mqtt_task
            await coordinator._async_update_data()
            repair.assert_called_once()

    async def test_host_change_triggers_a_new_check(self):
        coordinator, _ = self.coordinator()
        with patch.object(self.topic_module, "ensure_router_mqtt_topic", return_value="ready") as repair:
            await coordinator._async_update_data()
            await coordinator._mqtt_task
            coordinator.client.host = "192.168.0.211"
            await coordinator._async_update_data()
            await coordinator._mqtt_task
            self.assertEqual(repair.call_count, 2)
        self.assertEqual(coordinator._mqtt_applied, (1, 1, "192.168.0.211"))

    async def test_failure_preserves_hub_availability_and_backs_off(self):
        coordinator, _ = self.coordinator()
        with patch.object(self.topic_module, "ensure_router_mqtt_topic", side_effect=RuntimeError("deferred")) as repair:
            result = await coordinator._async_update_data()
            await coordinator._mqtt_task
            self.assertTrue(result["online"])
            self.assertEqual(coordinator._mqtt_retry_at, 160)
            self.assertIsNone(coordinator._mqtt_applied)
            await coordinator._async_update_data()
            repair.assert_called_once()
        coordinator.hass.loop.time = lambda: 161
        with patch.object(self.topic_module, "ensure_router_mqtt_topic", return_value="repaired"):
            await coordinator._async_update_data()
            await coordinator._mqtt_task
        self.assertEqual(coordinator.mqtt_sync_state, "applied")

    async def test_shared_configuration_and_topic_are_reconciled_once(self):
        settings = dict(host="192.0.2.50", port=1883, username="test", password="sample")
        coordinator, manager = self.coordinator(settings=settings)
        with patch.object(self.topic_module, "ensure_router_mqtt_topic", return_value="repaired") as repair:
            await coordinator._async_update_data()
            await coordinator._mqtt_task
            await coordinator._async_update_data()
            repair.assert_called_once()
            self.assertIn(b"BROKER_HOST=192.0.2.50\n", repair.call_args.kwargs["broker_config"])
            manager.revision += 1
            manager.settings = dict(settings, host="192.0.2.51")
            await coordinator._async_update_data()
            await coordinator._mqtt_task
            self.assertEqual(repair.call_count, 2)
            self.assertIn(b"BROKER_HOST=192.0.2.51\n", repair.call_args.kwargs["broker_config"])
        self.assertEqual(coordinator.mqtt_sync_state, "applied")

    async def test_legacy_disabled_agent_does_not_schedule_recovery(self):
        coordinator, _ = self.coordinator(confirmed=False)
        await coordinator._async_update_data()
        self.assertIsNone(coordinator._mqtt_task)


if __name__ == "__main__":
    unittest.main()
