"""Regression tests for the individual and group audio transports."""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import subprocess
import unittest

from shell_test_support import shell_command


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (
    ROOT
    / "custom_components"
    / "aqara_m1s_zigbee_router"
    / "media_player.py"
)
GROUP_SOURCE = SOURCE.with_name("media_group.py")
RECEIVER_COMMANDS_SHA256 = "ef2261bf9bbc5b686f763579bf9d6b4649e86a58f03d93bb2d6b5489a00a9967"


def evaluated_constants(source: Path = SOURCE) -> dict[str, object]:
    """Evaluate simple module constants without importing Home Assistant."""
    tree = ast.parse(source.read_text(encoding="utf-8"))
    namespace: dict[str, object] = {
        "__builtins__": {"int": int, "max": max},
    }
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name):
            continue
        try:
            namespace[target.id] = eval(
                compile(ast.Expression(node.value), str(source), "eval"),
                namespace,
                namespace,
            )
        except (NameError, TypeError, ValueError):
            continue
    return namespace


class AudioCleanShutdownTests(unittest.TestCase):
    def test_individual_volume_preserves_hundredth_percent_precision(self):
        tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        player_class = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef)
            and node.name == "AqaraM1SRadioPlayer"
        )
        method = next(
            node
            for node in player_class.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "_normalize_volume"
        )
        method.decorator_list = []
        module = ast.fix_missing_locations(
            ast.Module(body=[method], type_ignores=[])
        )
        namespace: dict[str, object] = {}
        exec(compile(module, str(SOURCE), "exec"), namespace)
        normalize = namespace["_normalize_volume"]

        self.assertEqual(normalize(0.0059), 0.0059)
        self.assertEqual(normalize(0.0060), 0.0060)
        self.assertEqual(normalize(0.0061), 0.0061)
        self.assertEqual(normalize(-1), 0.0)
        self.assertEqual(normalize(2), 1.0)

    def test_remote_commands_are_scoped_short_and_shell_valid(self):
        values = evaluated_constants()
        start = str(values["REMOTE_START_COMMAND"])
        stop = str(values["REMOTE_STOP_COMMAND"])

        # The stock Telnet shell accepts a command line up to roughly 1024
        # bytes. Keep the proven receiver command below 1000 with margin for LF.
        self.assertLessEqual(len(start), 1000)
        self.assertLessEqual(len(stop), 1000)
        self.assertIn("nc -l -p 12346", start)
        self.assertIn("aplay -t raw -f S32_LE -c 1 -r 32000", start)
        self.assertIn("--buffer-time=2000000", start)
        self.assertIn("--period-time=35000", start)
        self.assertIn("renice -3", start)
        self.assertNotIn("killall", start)
        self.assertNotIn("killall", stop)
        self.assertNotIn("audio_guard", start)
        self.assertNotIn("/proc/$NPID", start)

        for command in (start, stop):
            checked = subprocess.run(
                shell_command("-n", "-c", command),
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_shutdown_pre_stops_remote_before_local_writer(self):
        tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        radio_class = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "AqaraM1SRadioPlayer"
        )
        shutdown = next(
            node
            for node in radio_class.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_shutdown"
        )
        source = ast.unparse(shutdown)

        self.assertLess(source.index("REMOTE_STOP_COMMAND"), source.index("self._stop_locked"))
        self.assertIn("remote_cleanup=False", source)

    def test_no_active_polling_guard_was_added(self):
        source = SOURCE.read_text(encoding="utf-8")
        self.assertNotIn("REMOTE_GUARD", source)
        self.assertNotIn("idle_ticks", source)
        self.assertNotIn("m1s_audio_guard", source)

    def test_individual_buffering_and_rebase_diagnostics_are_exposed(self):
        source = SOURCE.read_text(encoding="utf-8")

        self.assertIn("self._attr_state = MediaPlayerState.BUFFERING", source)
        self.assertIn('"single_last_playout_rebase_lag_ms"', source)
        self.assertIn('"single_last_playout_rebase_cause"', source)
        self.assertIn('"single_last_tcp_drain_ms"', source)
        self.assertIn('likely_cause = "tcp_drain_timeout"', source)
        self.assertIn('likely_cause = "ha_scheduler_or_other_await"', source)

    def test_group_latest_request_wins_before_and_after_media_resolution(self):
        tree = ast.parse(GROUP_SOURCE.read_text(encoding="utf-8"))
        entity_class = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "AqaraM1SMediaGroup"
        )
        play = next(
            node
            for node in entity_class.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "async_play_media"
        )
        source = ast.unparse(play)

        self.assertLess(
            source.index("next_media_intent"),
            source.index("async_resolve_media"),
        )
        self.assertIn("intent_generation=intent_generation", source)

    def test_group_stop_releases_individual_players(self):
        tree = ast.parse(GROUP_SOURCE.read_text(encoding="utf-8"))
        manager_class = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef)
            and node.name == "AqaraM1SMediaGroupManager"
        )
        stop = next(
            node
            for node in manager_class.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_stop"
        )
        reset = next(
            node
            for node in manager_class.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "async_force_reset"
        )

        self.assertIn("_resume_suspended_individuals", ast.unparse(stop))
        self.assertIn("_resume_suspended_individuals", ast.unparse(reset))

    def test_group_recovery_is_bounded_and_faults_quarantine_one_member(self):
        values = evaluated_constants(GROUP_SOURCE)
        source = GROUP_SOURCE.read_text(encoding="utf-8")

        self.assertEqual(values["STARTUP_RESTORE_MAX_WAIT_SECONDS"], 30.0)
        self.assertEqual(values["GROUP_RECEIVER_STALE_CONFIRMATIONS"], 3)
        self.assertFalse(values["ADAPTIVE_SYNC_ENABLED"])
        self.assertTrue(values["PERIODIC_RECEIVER_RESYNC_ENABLED"])
        self.assertIn("confirmed stale ALSA receiver", source)
        self.assertIn("_schedule_isolate_member", source)
        self.assertNotIn("_schedule_receiver_cohort_resync", source)
        self.assertNotIn("_resync_receivers_preserve_source_locked", source)
        self.assertNotIn("automatic_hard_sync_loss", source)
        self.assertIn("timeout_partial_cohort", source)
        self.assertIn('"source_rebuffering"', source)

    def test_group_drain_timeout_fits_shared_history_budget(self):
        values = evaluated_constants(GROUP_SOURCE)

        self.assertLess(
            values["WRITER_DRAIN_TIMEOUT"] * 2,
            values["SHARED_FANOUT_SECONDS"],
        )
        self.assertIn(
            "action=isolate_member_keep_group_clock",
            GROUP_SOURCE.read_text(encoding="utf-8"),
        )

    def test_group_receiver_alignment_preserves_source_and_transport_format(self):
        values = evaluated_constants(GROUP_SOURCE)
        self.assertEqual(values["PCM_RATE"], 32000)
        self.assertEqual(values["PCM_CHANNELS"], 1)
        self.assertEqual(values["PCM_SAMPLE_BYTES"], 4)
        self.assertEqual(values["CHUNK_BYTES"], 4480)
        tree = ast.parse(GROUP_SOURCE.read_text(encoding="utf-8"))
        method = next(node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef)
                      and node.name == "_realign_receiver_cohort")
        source = ast.unparse(method)
        self.assertIn("_prime_initial_cohort", source)
        self.assertNotIn("_restart_stream_locked", source)
        self.assertNotIn("_stop_stream_locked", source)
        self.assertNotIn("process.terminate", source)
        self.assertNotIn("process.kill", source)
        audit = next(node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef)
                     and node.name == "_soft_receiver_resync_audit")
        self.assertNotIn("_read_group_receiver_health", ast.unparse(audit))

    def test_individual_receiver_and_pcm_clock_match_reviewed_baseline(self):
        values = evaluated_constants()
        expected = {
            "PCM_RATE": 32000, "PCM_CHANNELS": 1, "PCM_SAMPLE_BYTES": 4,
            "PCM_CHUNK_SECONDS": 0.035, "PCM_CHUNK_BYTES": 4480,
            "SINGLE_JITTER_BUFFER_SECONDS": 4.0,
            "SINGLE_PREBUFFER_SECONDS": 2.5, "SINGLE_REMOTE_PREFILL_SECONDS": 1.4,
        }
        self.assertEqual({key: values[key] for key in expected}, expected)
        commands = values["REMOTE_START_COMMAND"] + "\n" + values["REMOTE_STOP_COMMAND"]
        self.assertEqual(hashlib.sha256(commands.encode()).hexdigest(), RECEIVER_COMMANDS_SHA256)


if __name__ == "__main__":
    unittest.main()
