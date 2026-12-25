"""Offline power-loss tests. All network IO, time and system restart are simulated."""
import hashlib
import importlib
import json
import os
import shutil
import time
import unittest
from unittest.mock import patch

import test_wifi_transaction as h
report = importlib.import_module(h.PACKAGE + ".wifi_boot_result")

GATEWAY = "198.51.100.1"
BOOT = """#!/bin/sh
log() { :; }
log "post_init start"
# Simulate fw_manager.sh -r after the synchronous recovery call.
cat props/persist.app.wifi_ssid > boot_ssid
sh /data/m1s_network/network_manager.sh boot
"""
ENV = r'''
reboot() { exit 97; }
df() { echo "flash 2048 1024 1024 50% /data"; }
fake_restart() {
    echo request >> restarts
    if [ "$FAIL" = refused ]; then return 1; fi
    exit 90
}
netstat() {
    if [ "$FAIL" = loopback ]; then echo 'tcp 0 0 127.0.0.1:23 0.0.0.0:* LISTEN'; return 0; fi
    [ "$FAIL" = telnet ] || echo 'tcp 0 0 0.0.0.0:23 0.0.0.0:* LISTEN'
}
sleep() {
    if [ "$1" = 5 ] && [ "$FAIL" = drift ]; then echo 198.51.100.182 > ip; fi
    if [ "$1" = 5 ] && [ "$FAIL" = lost ]; then echo 0 > id; fi
}
'''

class StartupTests(unittest.TestCase):
    def setUp(self):
        self.t = t = h.WifiTest()
        t.setUp()
        self.addCleanup(t.doCleanups)
        self.root = t.root
        self.rescue = t.armed.parent
        self.role = self.root / "data/m1s_coordinator/dedicated_mode"
        h.write(self.role, "")
        h.write(self.root / "bin/wifi_start.sh", "#!/bin/sh\nexit 1\n")
        h.write(t.post, t.map(BOOT))
        h.write(t.trial / "ssid", h.NEW)
        h.write(t.trial / "pass", h.PASS)
        self.src = h.client._wifi_change_script(GATEWAY).decode()
        self.assertNotIn("native_connect()", self.src)
        self.assertNotIn("select_network", self.src)
        self.assertNotIn("killall", self.src)
        self.assertIn('mv "$ticket" "$consumed" && sync', self.src)

    def simulate(self, cut="", detached=False):
        t=self.t
        s=t.map(self.src).replace("/bin/wifi_start.sh","./bin/wifi_start.sh")
        s=s.replace("reboot && sleep", "fake_restart && sleep")
        s=s.replace("\n        reboot\n","\n        fake_restart\n")
        # Never dispatch a real restart, including in an accidental future edit.
        self.assertNotRegex(s, r'(?m)^\s*reboot\b')
        self.assertNotIn('mbasis_cli -nwk',s)
        if not detached:
            a=s.index("    nohup ")
            b=s.index("    for attempt",a)
            s=s[:a]+'    stage_candidate || return 1\n    pid=$$\n    printf %s "$token" > "$lock/ready"\n'+s[b:]
            a=s.index("    nohup ")
            b=s.index("    for attempt",a)
            s=s[:a]+('    guard_pid=$$\n    if [ "$FAIL" != no_guard ]; then '
                     'printf %s "$token" > "$lock/watching"; fi\n')+s[b:]
        if cut:
            self.assertIn(cut,s)
            # Power loss after the operation. Boot runs again without this fault.
            s=s.replace(cut,cut+"\n    if [ -e fault ]; then exit 92; fi\n",1)
        env = ENV if not detached else ENV + "\nsleep() { command sleep 0.15; }\n"
        h.write(t.trial/"run",s.replace("export LC_ALL=C","export LC_ALL=C\n"+h.MOCKS+env))
        self.runfile=t.trial.relative_to(self.root).as_posix()+"/run"
        if cut: h.write(self.root/"fault","cut")

    def send(self,cmd,fail="",runner=None):
        args=[runner or self.runfile,cmd,h.TOKEN]
        if cmd=="prepare": args.append(h.MAC)
        return self.t.run_sh(*args,fail=fail,ok=False)

    def arm(self,cut="",fail="",go=True):
        self.simulate(cut)
        p=self.send("prepare")
        self.assertIn("M1S_WIFI_READY_"+h.TOKEN,p.stdout,p.stderr)
        self.assertTrue(self.t.armed.exists())
        if go:
            self.assertIn("M1S_WIFI_STARTED_"+h.TOKEN,self.send("start").stdout)
        shutil.copyfile(self.t.trial/"run",self.root/"runner")
        p=self.send("worker",fail,"runner")
        # No SSID, static IP or safe profile change on the original boot.
        self.t.assertOld(self.t.initial_conf)
        return p

    def power(self,fail="",activate=True):
        t=self.t
        volatile=(self.root/"tmp").resolve()
        self.assertEqual(volatile.parent,self.root.resolve())
        shutil.rmtree(volatile)
        volatile.mkdir()
        h.write(self.root/"ip","")
        h.write(self.root/"gw","")
        h.write(self.root/"id","0")
        p=t.run_sh("data/scripts/post_init.sh",fail=fail,ok=False)
        self.assertEqual(p.returncode,0,p.stderr)
        if activate and (self.root/"boot_ssid").read_text()==h.NEW:
            h.write(self.root/"id","1")
            h.write(self.root/"ip","198.51.100.180")
            h.write(self.root/"gw",GATEWAY)

    def guard(self,fail=""):
        return self.send("guard",fail,"data/m1s_network/wifi-rescue-v1/run")

    def report(self, trial=h.TOKEN):
        query = self.t.map(report.REPORT)
        p = self.t.run_sh("-c", h.MOCKS + ENV + "\n" + query)
        self.assertNotIn(h.PASS, p.stdout)
        self.assertNotIn("old-secret",p.stdout)
        return report.parse_report(p.stdout, h.MAC, trial)

    def restored(self, ip="192.0.2.42"):
        self.t.assertOld(self.t.initial_conf, ip)
        self.assertEqual((self.root/"boot_ssid").read_text(),h.OLD)
        self.assertFalse(self.t.armed.exists())
        self.assertFalse((self.rescue/"once").exists())
        self.assertFalse((self.rescue/"next/pass").exists())
        self.assertEqual(self.t.post.read_text().count("wifi-rescue-v1/armed"),1)

    def reboot_count(self):
        path=self.root/"restarts"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def test_native_boot_success_then_restart(self):
        self.assertEqual(self.arm().returncode,90)
        self.assertTrue((self.rescue/"once").exists())
        self.power()
        self.assertTrue(self.t.armed.exists())
        self.assertEqual((self.root/"boot_ssid").read_text(),h.NEW)
        self.assertEqual((self.t.safe/"ssid").read_text(),h.OLD)
        self.assertIn("MODE=dhcp",self.t.conf.read_text())
        self.assertIn("BUTTON_TOPIC_ID=42",self.t.conf.read_text())
        p=self.guard()
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertIn("confirmed 198.51.100.180",self.t.result.read_text())
        self.assertFalse(self.t.armed.exists())
        self.assertFalse((self.rescue/"next/pass").exists())
        self.assertEqual((self.t.safe/"pass").read_text(),h.PASS)
        self.assertEqual(self.report(),("confirmed","198.51.100.180"))
        self.assertIsNone(self.report("f"*24))
        self.power()
        self.assertEqual((self.root/"boot_ssid").read_text(),h.NEW)
        self.assertEqual(self.reboot_count(),1)

    def test_cuts(self):
        for point in ["phase ticket_consumed", "phase protected", "phase dhcp_staged",
                      'prop persist.app.wifi_ssid "$(cat "$1/ssid")" &&',
                      "phase station_staged", "phase waiting_for_sta", "phase stability",
                      "phase commit", 'replace_file "$1/ssid" "$safe/ssid" &&', "phase validated"]:
            with self.subTest(point=point):
                self.assertEqual(self.arm(cut=point).returncode,90)
                self.power()
                if point in ("phase waiting_for_sta","phase stability","phase commit",
                             'replace_file "$1/ssid" "$safe/ssid" &&',"phase validated"):
                    self.assertEqual(self.guard().returncode,92)
                self.assertTrue(self.t.armed.exists())
                self.assertFalse((self.rescue/"once").exists())
                self.assertFalse(self.t.result.exists() and "confirmed" in self.t.result.read_text())
                (self.root/"fault").unlink()
                self.power()
                self.restored()
                h.write(self.t.trial/"ssid",h.NEW)
                h.write(self.t.trial/"pass",h.PASS)

    def test_failures(self):
        for reason in ("badpass","no_ap","no_dhcp","stale_ip","gateway","wrong_gateway",
                       "lost","drift","telnet","loopback","wrongssid","wrong_mac"):
            with self.subTest(reason=reason):
                n=self.reboot_count()
                self.assertEqual(self.arm().returncode,90)
                self.power()
                if reason=="no_ap": h.write(self.root/"id","0")
                if reason=="no_dhcp": h.write(self.root/"ip","")
                if reason=="stale_ip": h.write(self.root/"ip","192.0.2.42")
                if reason=="wrong_gateway": h.write(self.root/"gw","198.51.100.2")
                if reason=="wrong_mac": h.write(self.root/"mac","02:00:00:00:00:99")
                p=self.guard(reason)
                self.assertEqual(p.returncode,90,p.stderr)
                h.write(self.root/"mac",h.MAC)
                self.assertTrue(self.t.armed.exists())
                self.assertIsNone(self.report())
                self.power()
                self.restored()
                self.power()
                self.assertEqual(self.reboot_count(),n+2)
                self.restored()
                logged_id,reason_log=(self.rescue/"last_boot_trial").read_text().strip().split()
                self.assertEqual(logged_id,h.TOKEN)
                self.assertEqual(self.report(),(reason_log,"192.0.2.42"))
                self.assertRegex(reason_log, r"^rollback_(association|lease|identity|gateway|stability|telnet)$")
                if reason in ("telnet","loopback"):
                    self.assertEqual(reason_log,"rollback_telnet")
                if reason=="no_dhcp":
                    self.assertEqual(reason_log,"rollback_lease")
                h.write(self.t.trial/"ssid",h.NEW)
                h.write(self.t.trial/"pass",h.PASS)

    def test_interrupted_recovery(self):
        # Cut power halfway through writing the old configuration at rollback,
        # then do it again during the next boot. Never grant another trial.
        self.arm(cut='replace_file "$pending/network.conf" "$conf" &&')
        self.power()
        self.assertEqual(self.guard("lost").returncode,92)
        self.assertTrue(self.t.armed.exists())
        self.assertEqual(self.t.ssid.read_text(),h.NEW)
        self.power()
        self.assertTrue(self.t.armed.exists())
        self.assertFalse((self.rescue/"once").exists())
        (self.root/"fault").unlink()
        self.power()
        self.restored()
        self.assertEqual(self.reboot_count(),1)

    def test_partial_property_write(self):
        self.arm()
        self.power("write")
        self.restored()
        self.assertEqual(self.report(),("rollback_profile","192.0.2.42"))
        self.assertEqual(self.reboot_count(),1)

    def test_no_guard_no_switch(self):
        self.arm()
        self.power("no_guard")
        self.restored()
        self.assertEqual(self.report(),("rollback_guard","192.0.2.42"))
        self.assertFalse(self.t.lock.exists())
        self.assertEqual(self.reboot_count(),1)

    def test_authorized_before_reboot_allows_only_one_start(self):
        # If power vanishes after authorization but before reboot, the next
        # boot is the single trial. A second cut forces recovery.
        self.assertEqual(self.arm(cut='mv "$ticket.new" "$ticket" && sync || break').returncode,92)
        self.assertEqual(self.reboot_count(),0)
        (self.root/"fault").unlink()
        self.power()
        self.assertTrue(self.t.armed.exists())
        self.assertEqual(self.t.ssid.read_text(),h.NEW)
        self.assertFalse((self.rescue/"once").exists())
        self.power()
        self.restored()
        self.assertEqual(self.report(),("rollback_interrupted","192.0.2.42"))
        self.assertEqual(self.reboot_count(),0)

    def test_old_dhcp_mode(self):
        self.t.initial_conf=h.OLD_CONF.replace("MODE=static","MODE=dhcp").replace(
            "STATIC_IP=192.0.2.42","STATIC_IP=").replace("GATEWAY=192.0.2.1","GATEWAY=")
        h.write(self.t.conf,self.t.initial_conf)
        self.arm()
        self.power()
        self.power()
        self.restored(ip="")

    def test_wrong_ticket(self):
        self.arm()
        h.write(self.rescue/"once","a"*24)
        self.power()
        self.restored()

    @unittest.skipIf(os.name=="nt","requires detached POSIX shell processes")
    def test_worker_and_guard_detached(self):
        # Run both independent background processes with their actual handshake.
        self.simulate(detached=True)
        p=self.send("prepare")
        self.assertIn("M1S_WIFI_READY_"+h.TOKEN,p.stdout,p.stderr)
        self.assertIn("M1S_WIFI_STARTED_"+h.TOKEN,self.send("start").stdout)
        for _ in range(120):
            if self.reboot_count(): break
            time.sleep(.05)
        self.assertEqual(self.reboot_count(),1)
        self.t.assertOld()
        self.power()
        for _ in range(120):
            if not self.t.lock.exists(): break
            time.sleep(.05)
        self.assertFalse(self.t.armed.exists())
        self.assertFalse(self.t.lock.exists())
        self.assertEqual(self.t.result.read_text().strip(),"confirmed 198.51.100.180")
        self.assertEqual(self.reboot_count(),1)
        self.assertEqual(self.t.password.read_text(),h.PASS)

    def test_corrupted_candidate(self):
        self.arm()
        h.write(self.rescue/"next/pass","modified")
        self.power()
        self.restored()
        self.assertEqual(self.reboot_count(),1)

    def test_cut_before_go(self):
        self.simulate()
        self.assertIn("M1S_WIFI_READY_",self.send("prepare").stdout)
        self.power()
        self.restored()
        self.assertEqual(self.reboot_count(),0)

    def test_no_authorization(self):
        self.assertNotEqual(self.arm(go=False).returncode,0)
        self.assertFalse(self.t.armed.exists())
        self.assertEqual(self.reboot_count(),0)

    def test_refused_restart(self):
        self.assertNotEqual(self.arm(fail="refused").returncode,0)
        self.assertFalse(self.t.armed.exists())
        self.assertFalse((self.rescue/"once").exists())

    def test_role_and_gateway(self):
        self.simulate()
        h.write(self.root/"gw",GATEWAY)
        self.assertIn("M1S_WIFI_BOOT_GATEWAY",self.send("prepare").stdout)
        self.role.unlink()
        self.assertIn("M1S_WIFI_BOOT_ROLE",self.send("prepare").stdout)
        self.assertFalse(self.t.armed.exists())
        self.assertEqual(self.reboot_count(),0)

    def test_transport(self):
        for gateway in ("", "192.168.1.1; exit", "::1", "127.0.0.1", "192.168.1.255"):
            with self.assertRaises(h.client.NetworkChangeError):
                h.client._wifi_change_script(gateway)
        script=self.src.encode()
        blocks=h.client._wifi_packets(script)
        self.assertTrue(all(len(command.splitlines())<=7 for command,_ in blocks))
        self.assertLess(max(len(line) for command,_ in blocks for line in command.splitlines()),490)
        self.assertIn(hashlib.md5(script).hexdigest(),blocks[-1][1])
        self.assertNotIn("@EXPECTED_GATEWAY@",self.src)
        self.assertNotIn(h.PASS,self.src)

    def test_original_live_wifi_bytes(self):
        self.assertEqual(hashlib.sha256(h.client._wifi_change_script()).hexdigest(),
                         "91698cbe7c537ed7916be795e0d0a598be8c31e2588aa786a008abad76091ef0")

    def test_result_validation_and_translations(self):
        line=f"M1S_WIFI_RESULT {h.MAC} {h.TOKEN} rollback_lease 192.0.2.42"
        self.assertEqual(report.parse_report(line,h.MAC,None),("rollback_lease","192.0.2.42"))
        for data in (line+"\n"+line, line.replace("lease","garbage"),
                     line.replace(h.MAC,"02:00:00:00:00:99"),line.replace(h.TOKEN,"a"*24),
                     line.replace("192.0.2.42","?"),""):
            self.assertIsNone(report.parse_report(data,h.MAC,h.TOKEN))
        for path in (h.ROOT/"strings.json",*list((h.ROOT/"translations").glob("*.json"))):
            options=json.loads(path.read_text(encoding="utf-8"))["options"]
            self.assertIn("wifi_last_boot",options["step"]["init"]["menu_options"])
            self.assertIn("checking_wifi_boot",options["progress"])
            for code in report.CODES:
                self.assertIn("{ip}",options["abort"]["wifi_result_"+code])

    def test_boot_dispatch_never_replays_start(self):
        blocks=dict(h.client._wifi_packets(self.src.encode()))
        seen=[]
        def fake(_,command,**kwargs):
            seen.append(command)
            if command in blocks:
                # Lose the first receipt to force retransmission of just that packet.
                return "" if len(seen)==1 else blocks[command]
            if " prepare " in command:
                return "M1S_WIFI_READY_"+h.TOKEN
            if " start " in command:
                raise TimeoutError
            self.fail("unexpected command")
        with patch.object(h.client.secrets,"token_hex",return_value=h.TOKEN), \
             patch.object(h.client.AqaraM1SClient,"_run_command_locked",fake), \
             self.assertRaises(h.client.NetworkChangeError) as err:
            h.client.AqaraM1SClient("192.0.2.42").start_wifi_change(h.NEW,h.PASS,h.MAC,GATEWAY)
        self.assertEqual(err.exception.error_key,"wifi_uncertain")
        self.assertEqual(seen[:-2],[next(iter(blocks)),*blocks])
        self.assertEqual(sum(" prepare " in cmd for cmd in seen),1)
        self.assertEqual(sum(" start " in cmd for cmd in seen),1)
