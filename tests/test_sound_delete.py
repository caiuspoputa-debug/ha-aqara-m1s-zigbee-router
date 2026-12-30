"""Local WAV deletion safety tests; no HA instance or live hub required."""
import importlib.util
import base64
import pathlib
import re
import subprocess
import sys
import types
import unittest
from unittest.mock import Mock

from shell_test_support import shell_command

ROOT = pathlib.Path(__file__).resolve().parents[1] / "custom_components/aqara_m1s_zigbee_router"
PACKAGE = "m1s_sound_delete_test"
pkg = types.ModuleType(PACKAGE)
pkg.__path__ = [str(ROOT)]
sys.modules[PACKAGE] = pkg
device = types.ModuleType(PACKAGE + ".device")
device.normalize_mac = lambda value: value
sys.modules[device.__name__] = device


def load(name):
    spec = importlib.util.spec_from_file_location(PACKAGE + "." + name, ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


client_module = load("client")


class SoundDeleteTests(unittest.TestCase):
    def setUp(self):
        self.client = client_module.AqaraM1SClient("192.0.2.1")
        self.client.run_command = Mock(side_effect=self._remote_result)

    def _remote_result(self, command, **_kwargs):
        tag = re.search(r"M1S_WAV_ ([a-f0-9]+)", command)[1]
        reply = "synced" if "answer synced" in command else (
            "removed" if "answer removed" in command else "1234")
        return f"{command}\nM1S_WAV_{tag}:{reply}\n"

    def test_direct_delete_validates_first_without_backup_or_recursion(self):
        paths = ["/data/musics/music-ch/custom.wav", "/data/musics/original/door bell.wav"]
        self.assertEqual(self.client.delete_sounds(paths), 2)
        commands = [call.args[0] for call in self.client.run_command.call_args_list]
        self.assertEqual(len(commands), 5)
        for i, command in enumerate(commands):
            self.assertNotIn("tar -czf", command)
            self.assertNotIn("rm -", command)
            self.assertNotIn("m1s_sound_backups", command)
            self.assertEqual('rm "$f"' in command, i in [2,3])
            if i in (2,3):
                self.assertIn('[ ! -L "$f" ]', command)
                self.assertIn('[ ! -e "$f" ]', command)
                self.assertFalse(self.client.run_command.call_args_list[i].kwargs["retry"])
            result = subprocess.run(shell_command("-n"), input=command, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_success_marker_is_failure(self):
        self.client.run_command.side_effect = lambda cmd, **kw: cmd
        with self.assertRaises(IOError):
            self.client.delete_sound("/data/musics/music-ch/custom.wav")

    def test_many_files_use_bounded_commands(self):
        paths = [f"/data/musics/music-ch/file {i:02d}.wav" for i in range(64)]
        self.assertEqual(self.client.delete_sounds(paths), 64)
        commands = [call.args[0] for call in self.client.run_command.call_args_list]
        self.assertEqual(len(commands), 129)
        self.assertLess(max(map(len, commands)), 760)

    def test_rejects_newline_in_path(self):
        with self.assertRaises(ValueError):
            self.client.delete_sound("/data/musics/music-ch/bad\nname.wav")
        self.client.run_command.assert_not_called()

    def test_rejects_unsafe_paths_before_transport(self):
        unsafe = [
            "relative.wav",
            "/tmp/outside.wav",
            "/data/musics/../secret.wav",
            "/data/musics/file.mp3",
            "/data/musics",
            "/data/musics/music-us/system.wav",
            "/data/musics/music-us/nested/system.WAV",
        ]
        for path in unsafe:
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.client.delete_sound(path)
        self.client.run_command.assert_not_called()

    def test_empty_selection_is_rejected(self):
        with self.assertRaises(ValueError):
            self.client.delete_sounds([])
        self.client.run_command.assert_not_called()

    def test_list_sounds_filters_and_deduplicates(self):
        self.client.run_command.side_effect = None
        self.client.run_command.return_value = (
            "/data/musics/music-ch/a.wav\n"
            "/tmp/not-a-sound.wav\n"
            "/data/musics/music-ch/a.wav\n"
            "/data/musics/music-us/system.wav\n"
            "/data/musics/music-us/nested/system.wav\n"
            "/data/musics/original/b.wav\n"
            "__M1S_SOUND_SCAN_0\n"
        )
        self.assertEqual(
            self.client.list_sounds(),
            ["/data/musics/music-ch/a.wav", "/data/musics/original/b.wav"],
        )

    def test_failed_or_incomplete_scan_is_not_an_empty_inventory(self):
        self.client.run_command.side_effect = None
        for output in ("", "__M1S_SOUND_SCAN_1", "/data/musics/music-ch/a.wav",
                       "/data/musics/music-ch/a.wav\n__M1S_SOUND_SCAN_2"):
            with self.subTest(output=output), self.assertRaises(OSError):
                self.client.run_command.return_value = output
                self.client.list_sounds()

    def test_successful_empty_scan_is_authoritative(self):
        self.client.run_command.side_effect = None
        self.client.run_command.return_value = "__M1S_SOUND_SCAN_0\n"
        self.assertEqual(self.client.list_sounds(), [])

    def test_telnet_echo_after_completion_does_not_hide_sounds(self):
        self.client.run_command.side_effect = None
        self.client.run_command.return_value = (
            '/data/musics/music-scene/door_bell_1.wav\n'
            '# printf "\\n%s%s\\n" "__M1S_SOUND_SCAN_" "$__m1s_sound_rc"\n'
            '__M1S_SOUND_SCAN_0\n# __m1s_rc=$?\n# printf end\n'
        )
        self.assertEqual(
            self.client.list_sounds(),
            ["/data/musics/music-scene/door_bell_1.wav"],
        )

    def test_system_sound_directory_is_not_managed_upload_space(self):
        self.assertFalse(
            self.client.is_managed_sound_path("/data/musics/music-us/system.wav")
        )
        self.assertTrue(
            self.client.is_managed_sound_path("/data/musics/music-ch/custom.wav")
        )

    def test_stop_if_next_file_not_confirmed(self):
        def wrong_ack(command, **kwargs):
            result = self._remote_result(command, **kwargs)
            return result.replace(":removed", ":failed") if "two.wav" in command else result

        self.client.run_command.side_effect = wrong_ack
        with self.assertRaisesRegex(OSError, "1/3"):
            self.client.delete_sounds([f"/data/musics/music-ch/{n}.wav" for n in ("one","two","three")])
        self.assertEqual(self.client.run_command.call_count, 5)


if __name__ == "__main__":
    unittest.main()
