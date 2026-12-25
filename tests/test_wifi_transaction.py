"""Offline, disposable M1S network. No sockets, radios or physical hub required."""
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

from shell_test_support import shell_command

ROOT = Path(__file__).resolve().parents[1] / "custom_components/aqara_m1s_zigbee_router"
PACKAGE = "m1s_wifi_test"
pkg = types.ModuleType(PACKAGE)
pkg.__path__ = [str(ROOT)]
device = types.ModuleType(PACKAGE + ".device")
device.normalize_mac = lambda value: value
sys.modules[PACKAGE] = pkg
sys.modules[device.__name__] = device
spec = importlib.util.spec_from_file_location(PACKAGE + ".client", ROOT / "client.py")
client = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = client
spec.loader.exec_module(client)

TOKEN = "1234567890abcdef12345678"
MAC = "02:00:00:00:00:42"
OLD = "Test vechi"
NEW = "Test nou"
PASS = "te$ t';! 12"
DHCP_SCRIPT = "#!/bin/sh\n# test handler\nexit 0\n"
OLD_CONF = """NETWORK_CONFIG_VERSION=1
MODE=static
STATIC_IP=192.0.2.42
NETMASK=255.255.255.0
GATEWAY=192.0.2.1
DNS1=192.0.2.1
DNS2=192.0.2.2
WIFI_MAC=02:00:00:00:00:42
BUTTON_TOPIC_ID=42
"""
POST = """#!/bin/sh
log() { :; }
log "post_init start"
cat props/persist.app.wifi_ssid > boot_ssid
sh /data/m1s_network/network_manager.sh boot
"""
MANAGER = """#!/bin/sh
case "$1" in
  wifi-prepare)
    sed -e 's/^MODE=.*/MODE=dhcp/' -e 's/^STATIC_IP=.*/STATIC_IP=/' -e 's/^GATEWAY=.*/GATEWAY=/' data/m1s_network/network.conf > new.conf
    mv new.conf data/m1s_network/network.conf
    ;;
  _activate-static|boot)
    if grep -q '^MODE=static$' data/m1s_network/network.conf; then
        sed -n 's/^STATIC_IP=//p' data/m1s_network/network.conf > ip
        sed -n 's/^GATEWAY=//p' data/m1s_network/network.conf > gw
    fi;;
  *) exit 1;;
esac
"""
# Substitute only platform IO and time. The test can also run the real
# two-process handshake under POSIX sh (including Git Bash).
MOCKS = r"""
which() { [ "$FAIL" != unsupported ]; }
getprop() { cat "props/$1" 2>/dev/null; }
setprop() {
    if [ "$FAIL" = write ] && [ "$1" = persist.app.wifi_passphrase ] && [ "$2" != old-secret ]; then return 1; fi
    printf %s "$2" > "props/$1"
}
sync() { :; }
sleep() {
    if [ "$1" = 5 ] && [ "$FAIL" = late_loss ]; then echo 0 > id; fi
    if [ -n "$child" ]; then command sleep 0.05; fi
}
ps() { :; }
pidof() { echo 4711; }
ifconfig() {
    if [ "$2" = 0.0.0.0 ]; then : > ip; return 0; fi
    echo "inet addr:$(cat ip) Mask:255.255.255.0"
}
route() { echo "0.0.0.0 $(cat gw) 0.0.0.0 UG 0 0 0 wlan0"; }
ping() {
    [ "$FAIL" != gateway ] || [ "$(cat id)" = 0 ] || return 1
    [ "$FAIL" != unstable ] || [ "$(cat id)" = 0 ] || {
       if [ -f seen_ping ]; then return 1; fi
       touch seen_ping
    }
}
udhcpc() {
    [ "$1" = -i ] && [ "$2" = wlan0 ] && [ "$3" = -s ] &&
        [ -x "$4" ] && [ "$5" = -n ] && [ "$6" = -q ] || return 1
    printf '%s\n' "$4" >> dhcp_calls
    if [ "$(cat id)" = 0 ]; then echo 192.0.2.42 > ip; echo 192.0.2.1 > gw; return 0; fi
    case "$FAIL" in
      dhcp) return 1;;
      missing) return 0;;
      stale) echo 192.0.2.128 > ip; echo 0 > id; return 0;;
      mismatch) echo 198.51.100.180 > ip; return 0;;
      ap) echo 192.168.49.1 > ip; echo 192.168.49.254 > gw; return 0;;
    esac
    echo 198.51.100.180 > ip
    echo 198.51.100.1 > gw
}
mbasis_cli() {
    [ "$#" = 7 ] && [ "$1" = -nwk ] && [ "$2" = -c ] && [ "$3" = wlan0 ] &&
        [ "$4" = "02:00:00:00:00:42" ] && [ "$7" = 0 ] || return 1
    [ "$(getprop persist.app.wifi_ssid)" = "$5" ] &&
        [ "$(getprop persist.app.wifi_passphrase)" = "$6" ] || return 1
    printf '%s\n' "$5" >> native_calls
    if [ "$5" = "Test vechi" ]; then
        [ "$FAIL" != restore_failed ] || return 1
        echo 0 > id
        echo 192.0.2.121 > ip
        echo 192.0.2.1 > gw
        return 0
    fi
    [ "$FAIL" != setup ] || return 1
    grep -q '^MODE=dhcp$' data/m1s_network/network.conf || return 1
    [ "$(cat data/m1s_wifi/safe/ssid)" = "Test vechi" ] || return 1
    [ "$(cat data/m1s_wifi/safe/pass)" = "old-secret" ] || return 1
    [ -s data/m1s_network/wifi-rescue-v1/armed ] || return 1
    printf %s "$6" > set_psk
    echo 1 > id
    case "$FAIL" in
      no_ack) echo 198.51.100.180 > ip; echo 198.51.100.1 > gw; return 1;;
      lost_props)
        setprop persist.app.wifi_ssid 'Test vechi' || return 1
        echo 198.51.100.180 > ip; echo 198.51.100.1 > gw;;
      reload)
        # Native supplicant replacement. Only the property store survives.
        getprop persist.app.wifi_ssid > reloaded_ssid
        getprop persist.app.wifi_passphrase > reloaded_pass
        echo 198.51.100.180 > ip; echo 198.51.100.1 > gw;;
      old_again)
        echo 0 > id; echo 192.0.2.121 > ip; echo 192.0.2.1 > gw;;
      restore_failed) echo 0 > ip;;
      late_loss) echo 198.51.100.180 > ip; echo 198.51.100.1 > gw;;
    esac
    return 0
}
wpa_cli() {
    [ "$1" = -i ] && [ "$2" = wlan0 ] && [ "$3" = status ] || return 1
    i=$(cat id)
    if [ "$i" = 0 ]; then echo 'ssid=Test vechi'
    elif [ "$FAIL" = wrongssid ]; then echo 'ssid=Somewhere else'
    elif [ "$FAIL" = reload ]; then
        if [ ! -e socket_recreated ]; then touch socket_recreated; return 1; fi
        echo "ssid=$(cat reloaded_ssid)"
    else echo 'ssid=Test nou'; fi
    # ID 0 is reused for different SSIDs after a native restart.
    echo "id=0"
    if [ "$i" = 1 ] && { [ "$FAIL" = badpass ] || [ "$FAIL" = restore_failed ]; }; then
        echo wpa_state=SCANNING
    else echo wpa_state=COMPLETED; fi
}
"""


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(0o700)


class WifiTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.net = self.root / "data/m1s_network"
        self.safe = self.root / "data/m1s_wifi/safe"
        self.post = self.root / "data/scripts/post_init.sh"
        self.trial = self.root / ("tmp/m1s_trial_" + TOKEN)
        self.lock = self.root / "tmp/m1s_wifi_switch"
        self.armed = self.net / "wifi-rescue-v1/armed"
        self.conf = self.net / "network.conf"
        self.handler = self.root / "etc/udhcp/simple.script"
        self.default = self.root / "usr/share/udhcpc/default.script"
        write(self.handler, DHCP_SCRIPT)
        self.result = self.root / "tmp/m1s_wifi_result"
        self.ssid = self.root / "props/persist.app.wifi_ssid"
        self.password = self.root / "props/persist.app.wifi_passphrase"
        self.initial_conf = OLD_CONF
        write(self.conf, self.initial_conf)
        write(self.net / "network_manager.sh", MANAGER)
        write(self.post, self.map(POST))
        write(self.safe.parent / "wifi_apply_candidate.sh", "#!/bin/sh\nexit 1\n")
        write(self.safe / "ssid", OLD)
        write(self.safe / "pass", "old-secret")
        write(self.root / "ip", "192.0.2.42")
        write(self.root / "gw", "192.0.2.1")
        write(self.root / "id", "0")
        write(self.root / "mac", MAC)
        write(self.root / "props/persist.sys.wlan_mac", MAC)
        write(self.root / "props/persist.sys.wlan_name", "wlan0")
        write(self.ssid, OLD)
        write(self.password, "old-secret")
        write(self.root / "props/persist.app.cloud_provisioned", "true")
        (self.root / "tmp").mkdir()

    def map(self, script):
        return (script.replace("/sys/class/net/wlan0/address", "mac")
                .replace("/etc/udhcp/", "./etc/udhcp/")
                .replace("/usr/share/udhcpc/", "./usr/share/udhcpc/")
                .replace("e218c81823fe35bac22251bf77306213",
                         hashlib.md5(DHCP_SCRIPT.encode()).hexdigest())
                .replace("/data/", "./data/").replace("/tmp/", "./tmp/")
                .replace("/bin/sh ", "sh ")
                .replace('"$mgr" wifi-prepare', 'sh "$mgr" wifi-prepare')
                .replace('"$mgr" _activate-static', 'sh "$mgr" _activate-static')
                .replace("186d81b3f459c43463d25103cda835ac",
                         hashlib.md5(MANAGER.encode()).hexdigest()))

    def run_sh(self, *args, fail="", ok=True):
        p = subprocess.run(shell_command(*args), cwd=self.root, timeout=60,
                           capture_output=True, text=True, env=dict(os.environ, FAIL=fail))
        if ok:
            self.assertEqual(p.returncode, 0, (p.stdout, p.stderr))
        return p

    def prepare(self, fail="", cut="", real=False, mac=MAC):
        script = self.map((ROOT / "wifi_transaction.sh").read_text(encoding="utf-8"))
        mocks = MOCKS
        if not real:
            # Hand worker scheduling to the test. The actual GO and worker
            # code below run unmodified, with no background process left over.
            a = script.index('    nohup ')
            b = script.index('    for attempt', a)
            script = script[:a] + '    pid=$$\n    printf %s "$token" > "$lock/ready"\n' + script[b:]
        else:
            mocks = mocks.replace('if [ -n "$child" ]; then command sleep 0.05; fi', 'command sleep 0.2')
        if cut:
            # Stop with no EXIT trap. Discard all volatile state before boot.
            self.assertIn(cut, script)
            script = script.replace(cut, cut.rstrip("& ") + '\n    if [ -e ./tmp/fault ]; then trap - 0; exit 92; fi\n', 1)
            write(self.root / "tmp/fault", "power cut")
        script = script.replace("export LC_ALL=C", "export LC_ALL=C\n" + mocks)
        write(self.trial / "run", script)
        write(self.trial / "ssid", NEW)
        write(self.trial / "pass", PASS)
        return self.run_sh(str(self.trial.relative_to(self.root).as_posix()) + "/run",
                           "prepare", TOKEN, mac, fail=fail, ok=False)

    def launch(self, fail="", cut="", authorize=True):
        p = self.prepare(fail=fail, cut=cut)
        self.assertIn("M1S_WIFI_READY_" + TOKEN, p.stdout, p.stderr)
        self.assertOld(self.initial_conf)
        self.assertTrue(self.armed.is_file())
        run = self.trial.relative_to(self.root).as_posix() + "/run"
        if authorize:
            self.assertIn("M1S_WIFI_STARTED_" + TOKEN,
                          self.run_sh(run, "start", TOKEN).stdout)
        # Windows locks an executing file against unlink. Execute identical
        # bytes outside the transient directory to emulate POSIX cleanup.
        shutil.copyfile(self.trial / "run", self.root / "runner")
        return self.run_sh("runner", "worker", TOKEN, fail=fail, ok=False)

    def reboot(self):
        volatile = (self.root / "tmp").resolve()
        self.assertEqual(volatile.parent, self.root.resolve())
        shutil.rmtree(volatile)
        (self.root / "tmp").mkdir()
        write(self.root / "ip", "")
        write(self.root / "id", "0")
        self.run_sh("data/scripts/post_init.sh")

    def assertOld(self, conf=OLD_CONF, ip="192.0.2.42"):
        self.assertEqual(self.ssid.read_text(), OLD)
        self.assertEqual(self.password.read_text(), "old-secret")
        self.assertEqual((self.safe / "ssid").read_text(), OLD)
        self.assertEqual((self.safe / "pass").read_text(), "old-secret")
        self.assertEqual(self.conf.read_text(), conf)
        self.assertEqual((self.root / "ip").read_text().strip(), ip)

    def test_confirm_new_network_then_boot(self):
        p = self.launch()
        self.assertEqual(p.returncode, 0, (p.stdout, p.stderr, self.result.read_text()))
        self.assertEqual((self.root / "dhcp_calls").read_text().splitlines(),
                         ["./etc/udhcp/simple.script"])
        self.assertEqual(self.result.read_text().strip(), "confirmed 198.51.100.180")
        self.assertEqual(self.ssid.read_text(), NEW)
        self.assertEqual(self.password.read_text(), PASS)
        self.assertEqual((self.safe / "ssid").read_text(), NEW)
        self.assertEqual((self.safe / "pass").read_text(), PASS)
        self.assertEqual((self.root / "set_psk").read_text(), PASS)
        self.assertIn("MODE=dhcp", self.conf.read_text())
        self.assertFalse(self.armed.exists())
        self.assertFalse(self.trial.exists())
        self.reboot()
        self.assertEqual((self.root / "boot_ssid").read_text(), NEW)
        self.assertIn("MODE=dhcp", self.conf.read_text())

    @unittest.skipIf(os.environ.get("M1S_TEST_BUSYBOX") and os.name == "nt",
                     "BusyBox for Windows has no nohup applet, use Git Bash")
    def test_detached_worker(self):
        prepared = self.prepare(real=True)
        self.assertIn("M1S_WIFI_READY_" + TOKEN, prepared.stdout, prepared.stderr)
        self.assertOld()
        run = self.trial.relative_to(self.root).as_posix() + "/run"
        self.run_sh(run, "start", TOKEN)
        for _ in range(250):
            if not self.lock.exists():
                break
            time.sleep(0.1)
        self.assertFalse(self.lock.exists())
        self.assertEqual(self.result.read_text().strip(), "confirmed 198.51.100.180")

    def test_native_reload_reuses_id_and_lease(self):
        p = self.launch(fail="reload")
        self.assertEqual(p.returncode, 0, (p.stderr, self.result.read_text()))
        self.assertEqual(self.result.read_text().strip(), "confirmed 198.51.100.180")
        self.assertEqual((self.root / "reloaded_ssid").read_text(), NEW)
        self.assertEqual((self.root / "reloaded_pass").read_text(), PASS)
        self.assertEqual((self.root / "native_calls").read_text().splitlines(), [NEW])
        self.assertFalse((self.root / "dhcp_calls").exists())
        self.assertFalse(self.armed.exists())
        steps = (self.root / "tmp/m1s_wifi_steps").read_text()
        self.assertTrue(steps.endswith("confirmed\n"))
        self.assertNotIn(PASS, steps)
        self.assertNotIn(NEW, steps)
        self.reboot()
        self.assertEqual((self.root / "boot_ssid").read_text(), NEW)
        self.assertIn("MODE=dhcp", self.conf.read_text())

    def test_lost_native_ack_with_verified_association(self):
        p = self.launch(fail="no_ack")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("native_no_ack", (self.root / "tmp/m1s_wifi_steps").read_text())
        self.assertEqual(self.result.read_text().strip(), "confirmed 198.51.100.180")
        self.assertEqual((self.root / "native_calls").read_text().splitlines(), [NEW])

    def test_native_network_reverts_before_or_after_dhcp(self):
        for fault in ("old_again", "late_loss", "lost_props"):
            with self.subTest(fault=fault):
                p = self.launch(fail=fault)
                self.assertNotEqual(p.returncode, 0)
                self.assertEqual(self.result.read_text().strip(), "restored")
                self.assertOld()
                self.assertFalse(self.armed.exists())
                self.assertEqual((self.root / "native_calls").read_text().splitlines()[-2:],
                                 [NEW, OLD])
                self.assertFalse((self.root / "dhcp_calls").exists())

                steps = (self.root / "tmp/m1s_wifi_steps").read_text()
                self.assertIn("failed state=COMPLETED profile=0 pid=4711", steps)
                for secret in (PASS, "old-secret", OLD, NEW):
                    self.assertNotIn(secret, steps)

    def test_old_profile_survives_failed_native_recovery(self):
        self.launch(fail="restore_failed")
        self.assertTrue(self.armed.exists())
        self.assertEqual(self.result.read_text().strip(), "restore_pending_boot")
        self.reboot()
        self.assertOld()
        self.assertFalse(self.armed.exists())

    def test_refuse_ambiguous_ssid_or_wrong_interface(self):
        write(self.root / "props/persist.sys.wlan_name", "wlan1")
        self.assertIn("M1S_WIFI_NATIVE", self.prepare().stdout)
        write(self.root / "props/persist.sys.wlan_name", "wlan0")
        with patch.object(sys.modules[__name__], "NEW", OLD):
            self.assertIn("M1S_WIFI_SAME_SSID", self.prepare().stdout)
        self.assertFalse((self.root / "native_calls").exists())
        self.assertFalse(self.armed.exists())
        self.assertOld()

    def test_restore_dhcp_mode(self):
        self.initial_conf = OLD_CONF.replace("MODE=static", "MODE=dhcp").replace(
            "STATIC_IP=192.0.2.42", "STATIC_IP=").replace("GATEWAY=192.0.2.1", "GATEWAY=")
        write(self.conf, self.initial_conf)
        self.launch(fail="gateway")
        self.assertEqual((self.root / "dhcp_calls").read_text().splitlines(),
                         ["./etc/udhcp/simple.script"])
        self.assertEqual((self.root / "ip").read_text().strip(), "192.0.2.121")
        self.assertOld(self.initial_conf, ip="192.0.2.121")
        self.assertFalse(self.armed.exists())
        self.assertEqual(self.result.read_text().strip(), "restored")

    def test_no_dhcp_handler_blocks_before_boot_hook_or_switch(self):
        self.handler.unlink()
        for state in ("absent", "unrecognized", "bad_syntax"):
            with self.subTest(state=state):
                if state == "unrecognized":
                    write(self.handler, "#!/bin/sh\nexit 1\n")
                elif state == "bad_syntax":
                    write(self.default, "#!/bin/sh\nif\n")
                p = self.prepare()
                self.assertIn("M1S_WIFI_DHCP", p.stdout)
                self.assertFalse(self.lock.exists())
                self.assertFalse(self.armed.exists())
                self.assertEqual(self.post.read_text(), self.map(POST))
                self.assertFalse((self.root / "dhcp_calls").exists())
                self.assertOld()

    def test_firmware_with_default_handler(self):
        self.handler.unlink()
        write(self.default, DHCP_SCRIPT)
        p = self.launch()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.root / "dhcp_calls").read_text().splitlines(),
                         ["./usr/share/udhcpc/default.script"])

    def test_awk_length_is_explicit_for_busybox_122(self):
        text = (ROOT / "wifi_transaction.sh").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"\blength\b(?!\s*\()")
        parser = text[text.index("ssid_text()"):text.index("associated()")]
        self.assertIn("length($0)", parser)
        p = self.run_sh("-c", parser + '\nssid_text "Test 2.4G"')
        self.assertEqual(p.stdout, "Test 2.4G")

    def test_reject_unsafe_preflight(self):
        for fault, code in (("unsupported", "UNSUPPORTED"), ("mac", "IDENTITY"),
                            ("lock", "BUSY"), ("snapshot", "UNSAFE"), ("boot", "BOOT")):
            with self.subTest(fault=fault):
                if fault == "lock":
                    self.lock.mkdir()
                if fault == "snapshot":
                    write(self.safe / "pass", "stale")
                if fault == "boot":
                    write(self.post, "#!/bin/sh\nexit 1\n")
                p = self.prepare(fail=fault, mac="00:00:00:00:00:00" if fault == "mac" else MAC)
                self.assertIn("M1S_WIFI_" + code, p.stdout, p.stderr)
                self.assertFalse(self.armed.exists())
                if fault == "lock":
                    self.lock.rmdir()
                if fault == "snapshot":
                    write(self.safe / "pass", "old-secret")
                self.assertOld()

    def test_trial_failures_and_second_attempt(self):
        for fail in ("setup", "dhcp", "stale", "badpass", "wrongssid", "missing",
                     "ap", "mismatch", "gateway", "unstable", "write", "lost_ack"):
            with self.subTest(fail=fail):
                p = self.launch(fail=fail, authorize=fail != "lost_ack")
                self.assertNotEqual(p.returncode, 0)
                self.assertEqual(self.result.read_text().strip(), "restored", p.stderr)
                self.assertOld()
                self.assertFalse(self.armed.exists())
                self.assertFalse(self.lock.exists())
                self.assertFalse(self.trial.exists())
                self.assertEqual(self.post.read_text().count("wifi-rescue-v1/armed"), 1)
                self.assertEqual(self.post.with_name("post_init.sh.before-wifi-v1").read_text(),
                                 self.map(POST))

    def test_upgrade_v44_hook_and_power_cut_before_commit(self):
        hook = """if [ -f /data/m1s_network/wifi-rescue-v1/armed ]; then /bin/sh /data/m1s_network/wifi-rescue-v1/run boot >/tmp/m1s_wifi_boot.log 2>&1; fi"""
        original = self.map(POST)
        previous = self.map(POST.replace("#!/bin/sh", "#!/bin/sh\n" + hook))
        write(self.post, previous)
        backup = self.post.with_name("post_init.sh.before-wifi-v1")
        write(backup, original)
        write(self.armed.parent / "run", "#!/bin/sh\nexit 1\n")
        p = self.launch(cut="phase validated")
        self.assertEqual(p.returncode, 92, p.stderr)
        self.assertTrue(self.armed.exists())
        self.assertEqual(self.post.read_text(), previous)
        self.assertEqual(backup.read_text(), original)
        self.assertEqual((self.safe / "ssid").read_text(), NEW)
        self.assertEqual(self.password.read_text(), PASS)
        self.assertIn("MODE=dhcp", self.conf.read_text())
        self.reboot()
        self.assertOld()
        self.assertFalse(self.armed.exists())
        self.assertEqual(self.result.read_text().strip(), "restored_at_boot")

    def test_power_loss(self):
        for cut in ('changed=yes', 'phase association', 'phase stability', 'sleep 5',
                    'phase native_connect', 'phase address_gateway', 'phase commit',
                    '"$mgr" wifi-prepare >/dev/null && [ "$(field MODE)" = dhcp ] &&',
                    'prop persist.app.wifi_ssid "$(cat "$1/ssid")" &&',
                    'replace_file "$1/ssid" "$safe/ssid" &&'):
            with self.subTest(cut=cut):
                p = self.launch(cut=cut)
                self.assertEqual(p.returncode, 92, p.stderr)
                self.assertTrue(self.armed.exists())
                self.reboot()
                self.assertOld()
                self.assertEqual((self.root / "boot_ssid").read_text(), OLD)
                self.assertEqual(self.result.read_text().strip(), "restored_at_boot")
                self.assertFalse(self.armed.exists())
                self.reboot()
                self.assertOld()

    def test_interrupt_restore_then_boot_again(self):
        self.launch(cut="sleep 5")
        write(self.ssid, NEW)
        write(self.password, PASS)
        write(self.conf, "MODE=dhcp\n")
        run = self.armed.parent / "run"
        text = run.read_text()
        write(run, text.replace('replace_file "$pending/network.conf" "$conf" &&',
                                'replace_file "$pending/network.conf" "$conf"; exit 92'))
        self.reboot()
        self.assertTrue(self.armed.exists())
        self.assertEqual(self.conf.read_text(), OLD_CONF)
        write(run, text)
        self.reboot()
        self.assertOld()
        self.assertFalse(self.armed.exists())


class TransportTests(unittest.TestCase):
    def send(self, response="ready", ssid=NEW, password=PASS):
        script = (ROOT / "wifi_transaction.sh").read_text().encode()
        self.blocks = client._wifi_packets(script)
        expected = dict(self.blocks)
        self.attempts = []
        self.bad_block = self.blocks[3][0]

        def fake_session(_, command, **kwargs):
            self.commands.append(command)
            if command in expected:
                self.attempts.append(command)
                ack = expected[command]
                if command == self.bad_block:
                    if response == "bad_ack":
                        return command + "\n" + ack[:-1] + "!"
                    if response == "no_transport":
                        raise ConnectionError
                    if self.attempts.count(command) == 1:
                        if response == "lost_ack":
                            return command
                        if response == "wrong_index":
                            return expected[self.blocks[2][0]]
                        if response == "disconnect":
                            raise TimeoutError
                if command == self.blocks[-1][0] and response == "bad_total":
                    return ""
                return command + "\r\n" + ack + "\r\n# "
            if " prepare " in command:
                if response == "prepare_timeout":
                    raise TimeoutError
                if response == "echo":
                    return command
                if response == "busy":
                    return "M1S_WIFI_BUSY"
                if response in ("dhcp", "same_ssid", "native"):
                    return "M1S_WIFI_" + response.upper()
                return "M1S_WIFI_READY_" + TOKEN
            if " start " in command:
                if response == "timeout":
                    raise TimeoutError
                return "M1S_WIFI_STARTED_" + TOKEN
            self.fail("Unexpected transfer command")
        self.commands = []
        with patch.object(client.secrets, "token_hex", return_value=TOKEN), \
             patch.object(client.AqaraM1SClient, "_run_command_locked", fake_session):
            client.AqaraM1SClient("192.0.2.42").start_wifi_change(ssid, password, MAC)

    def test_start_is_not_replayed(self):
        for response, code in (("echo", "wifi_change_failed"), ("busy", "network_manager_busy"),
                               ("same_ssid", "wifi_same_ssid"),
                               ("native", "wifi_native_unavailable"),
                               ("dhcp", "wifi_dhcp_unavailable"), ("timeout", "wifi_uncertain")):
            with self.subTest(response=response):
                with self.assertRaises(client.NetworkChangeError) as error:
                    self.send(response)
                self.assertEqual(error.exception.error_key, code)
                self.assertEqual(sum(" start " in c for c in self.commands), int(response=="timeout"))

    def test_retry_replaces_only_the_unconfirmed_packet(self):
        for fault in ("lost_ack", "wrong_index"):
            with self.subTest(fault=fault):
                self.send(fault)
                expected = [cmd for cmd, ack in self.blocks]
                expected.insert(3, self.bad_block)
                self.assertEqual(self.attempts, expected)
                self.assertEqual(sum(" prepare " in c for c in self.commands), 1)
                self.assertEqual(sum(" start " in c for c in self.commands), 1)

    def test_broken_session_restarts_only_the_memory_transfer(self):
        self.send("disconnect")
        expected = [cmd for cmd, ack in self.blocks]
        self.assertEqual(self.attempts, expected[:4] + expected)
        self.assertEqual(sum(" prepare " in c for c in self.commands), 1)
        self.assertEqual(sum(" start " in c for c in self.commands), 1)

    def test_never_retry_prepare(self):
        with self.assertRaises(TimeoutError):
            self.send("prepare_timeout")
        self.assertEqual(sum(" prepare " in c for c in self.commands), 1)
        self.assertFalse(any(" start " in c for c in self.commands))

    def test_bounded_transfer_failure_never_stages_credentials(self):
        for fault in ("bad_ack", "bad_total", "no_transport"):
            with self.subTest(fault=fault):
                with self.assertRaises(client.NetworkChangeError) as error:
                    self.send(fault)
                self.assertEqual(error.exception.error_key, "wifi_transfer_failed")
                broken = self.blocks[-1][0] if fault == "bad_total" else self.bad_block
                self.assertEqual(self.attempts.count(broken), 3)
                self.assertEqual(self.commands, self.attempts)
                self.assertFalse(any("/tmp/" in c for c in self.commands))

    def test_corrupted_packet_replaced_in_real_shell(self):
        self.send()
        damaged = self.bad_block.replace("='", "='A", 1)
        cmds = self.attempts.copy()
        cmds.insert(3, damaged)
        # Replaying a good packet after a lost reply must also be idempotent.
        cmds.insert(6, cmds[6])
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(shell_command("-s"), input=("\n".join(cmds) + "\n").encode(),
                                    cwd=tmp, capture_output=True, timeout=20, check=True)
            self.assertEqual(list(Path(tmp).iterdir()), [])
        replies = [line for line in result.stdout.decode().splitlines() if line]
        self.assertNotEqual(replies[3], self.blocks[3][1])
        self.assertEqual(replies[4], self.blocks[3][1])
        self.assertEqual(replies[6], replies[7])
        self.assertEqual(replies[-1], self.blocks[-1][1])

    def test_staged_bytes_and_boundaries(self):
        self.send()
        cmds = "\n".join(self.commands)
        self.assertNotIn(PASS, cmds)
        self.assertNotIn("wifi-prepare", cmds)
        self.assertLess(max(map(len, cmds.splitlines())), 512)
        self.assertEqual(max(len(c.splitlines()) for c in self.attempts), 7)
        self.assertLessEqual(max(map(len, self.attempts)) + 160, 3072)
        with tempfile.TemporaryDirectory() as tmp:
            payload = "\n".join(self.attempts) + '\nprintf %s "$m1s_part" | base64 -d\n'
            p = subprocess.run(shell_command("-s"), input=payload.encode(), cwd=tmp,
                               capture_output=True, timeout=20, check=True)
            script = (ROOT / "wifi_transaction.sh").read_text().encode()
            self.assertTrue(p.stdout.endswith(script))
            acks = p.stdout[:-len(script)].decode().splitlines()
            self.assertEqual([ack for ack in acks if ack], [ack for cmd, ack in self.blocks])
        for bad in ("", "a" * 33, "a\nb", "a\rb", "a\x00b"):
            with self.assertRaises(ValueError):
                self.send(ssid=bad)
            self.assertEqual(self.commands, [])
