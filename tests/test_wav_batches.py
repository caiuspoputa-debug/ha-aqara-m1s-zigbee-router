"""Run the actual hub commands in an isolated filesystem. No physical device."""
import hashlib
import pathlib
import subprocess
import tempfile
import shlex
import io
import wave
import unittest
from unittest.mock import patch

from shell_test_support import shell_command
from test_sound_storage import client_module as module, valid_wav


class HubOperations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.music = self.root / "musics"
        self.ch = self.music / "music-ch"
        self.ch.mkdir(parents=True)
        self.system = self.music / "music-us"
        self.system.mkdir()
        self.stock = self.system / "system.wav"
        self.stock.write_bytes(b"untouched")
        self.base = "/data/musics/music-ch/"
        self.free = 20 * 1024
        self.commands = []
        self.client = module.AqaraM1SClient("192.0.2.1")
        self.client.run_command = self.shell
        self.client._send_wav_tcp = self.send

    def tearDown(self):
        self.assertEqual(self.stock.read_bytes(), b"untouched")
        self.assertEqual(list(self.ch.glob("*.part")), [])

    def shell(self, command, **kwargs):
        self.commands.append(command)
        self.assertLess(max(map(len, command.splitlines())), 770)
        script = ("df() { echo 'ubi0_0 62000 100 " + str(self.free) + " 10% /data'; }\n"
                  "sync() { :; }\n" + command.replace("/data/musics", self.music.as_posix()))
        r = subprocess.run(shell_command("-s"), input=script, text=True,
                           timeout=10, capture_output=True)
        return command + "\n" + r.stdout

    def send(self, stage, content, progress):
        temp = pathlib.Path(shlex.split(stage)[0].split("=", 1)[1]
                            .replace("/data/musics", self.music.as_posix()))
        self.assertEqual(temp.parent, self.ch)
        self.assertEqual(temp.suffix, ".part")
        temp.write_bytes(content)
        progress(len(content))

    def test_batch_and_replacement_with_real_shell(self):
        paths = ["one.wav", "two bells.WAV", "O'Brian $(false) ș.wav"]
        (self.ch / paths[0]).write_bytes(b"old")
        uploads = [(self.base + name, valid_wav(400 + i)) for i, name in enumerate(paths)]
        self.client.upload_sounds(uploads)
        self.assertEqual(sum("sha256sum" in s for s in self.commands), 6)
        for name, (_, data) in zip(paths, uploads):
            self.assertEqual((self.ch / name).read_bytes(), data)
        self.assertEqual(self.client.delete_sounds([p for p, _ in uploads]), 3)
        self.assertTrue(self.ch.is_dir())
        self.assertEqual(list(self.ch.iterdir()), [])

    def test_corrupt_tcp_retries_then_decodes_on_hub(self):
        attempts = []
        def corrupt(stage, data, report):
            attempts.append(stage)
            self.send(stage, data[:-1], report)
        self.client._send_wav_tcp = corrupt
        with patch.object(module.time, "sleep"):
            self.client.upload_sound(self.base + "a.wav", valid_wav())
        self.assertEqual(len(set(attempts)), 3)
        self.assertEqual((self.ch / "a.wav").read_bytes(), valid_wav())

    def test_corruption_does_not_replace_old_or_reach_next(self):
        original = self.ch / "x.wav"
        original.write_bytes(b"old")
        def corrupt(stage, data, report):
            self.send(stage, b"x" * len(data), report)
        self.client._send_wav_tcp = self.client._send_wav_base64 = corrupt
        with patch.object(module.time, "sleep"), self.assertRaises(OSError):
            self.client.upload_sounds([(self.base + name, valid_wav()) for name in ("x.wav", "y.wav")])
        self.assertEqual(original.read_bytes(), b"old")
        self.assertFalse((self.ch / "y.wav").exists())

    def test_bad_final_hash_aborts_without_retry(self):
        def bad_reply(command, **kwargs):
            result = self.shell(command, **kwargs)
            return result.replace(hashlib.sha256(valid_wav()).hexdigest(), "0"*64) if "mv -f" in command else result
        self.client.run_command = bad_reply
        with self.assertRaisesRegex(OSError, "Final WAV"):
            self.client.upload_sounds([(self.base + name, valid_wav()) for name in ("x.wav", "y.wav")])
        self.assertEqual(sum("mv -f" in s for s in self.commands), 1)
        self.assertFalse((self.ch / "y.wav").exists())

    def test_both_real_hub_pcm_formats_are_written_without_conversion(self):
        def wav(rate, width, channels=1):
            buf = io.BytesIO()
            with wave.open(buf, "wb") as w:
                w.setnchannels(channels)
                w.setframerate(rate)
                w.setsampwidth(width)
                w.writeframes(bytes(range(128))*16)
            return buf.getvalue()
        samples = [wav(16000, 2), wav(32000, 4)]
        self.client.upload_sounds([(self.base + str(i) + ".wav", b) for i, b in enumerate(samples)])
        for i, b in enumerate(samples):
            self.assertEqual((self.ch / f"{i}.wav").read_bytes(), b)
        for bad in (wav(16000, 2)[:-1], wav(16000, 2, 2), wav(8000, 1)):
            with self.assertRaises(ValueError):
                self.client.upload_sound(self.base + "bad.wav", bad)

    def test_validate_entire_batch_before_write(self):
        for bad in (valid_wav()[:-10], b"bad"):
            with self.assertRaises(ValueError):
                self.client.upload_sounds([(self.base+"a.wav",valid_wav()), (self.base+"b.wav",bad)])
        with self.assertRaises(ValueError):
            self.client.upload_sounds([(self.base+"a.wav",valid_wav())]*2)
        self.assertFalse(self.commands)

    def test_check_actual_free_before_next_wav(self):
        def reduced(*args):
            self.send(*args)
            self.free = 8192
        self.client._send_wav_tcp = reduced
        with self.assertRaises(module.SoundStorageError):
            self.client.upload_sounds([(self.base + name, valid_wav()) for name in ("x.wav", "y.wav")])
        self.assertTrue((self.ch / "x.wav").exists())
        self.assertFalse((self.ch / "y.wav").exists())

    def test_low_space_batch_rejected_even_when_individual_would_fit(self):
        self.free = 8192 + 64 + 4
        with self.assertRaises(module.SoundStorageError):
            self.client.upload_sounds([(self.base + name, valid_wav()) for name in ("x.wav", "y.wav")])
        self.assertEqual(list(self.ch.iterdir()), [])

    def test_replacement_requires_space_for_staging(self):
        self.free = 8192 + 65
        (self.ch / "x.wav").write_bytes(b"x"*8192)
        with self.assertRaises(module.SoundStorageError):
            self.client.upload_sound(self.base + "x.wav", valid_wav(1900))
        self.assertEqual((self.ch / "x.wav").read_bytes(), b"x"*8192)

    def test_no_write_or_delete_through_symlinks(self):
        (self.ch / "link.wav").symlink_to(self.stock)
        (self.music / "music-alias").symlink_to(self.system)
        for path in (self.base+"link.wav", "/data/musics/music-alias/system.wav"):
            with self.assertRaises(OSError):
                self.client.delete_sound(path)
            with self.assertRaises(OSError):
                self.client.upload_sound(path, valid_wav())

    def test_no_partial_delete_if_member_missing(self):
        (self.ch/"first.wav").write_bytes(b"first")
        with self.assertRaises(OSError):
            self.client.delete_sounds([self.base+"first.wav", self.base+"missing.wav"])
        self.assertTrue((self.ch/"first.wav").exists())

    def test_replaced_file_after_selection_is_not_deleted(self):
        path = self.ch / "first.wav"
        path.write_bytes(b"first")
        def replace_before_delete(command, **kwargs):
            if 'rm "$f"' in command:
                path.rename(self.ch/"other.wav")
                path.write_bytes(b"new")
            return self.shell(command, **kwargs)
        self.client.run_command = replace_before_delete
        with self.assertRaises(OSError):
            self.client.delete_sound(self.base + "first.wav")
        self.assertEqual(path.read_bytes(), b"new")
