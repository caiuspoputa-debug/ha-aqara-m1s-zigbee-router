"""Use HA's single-use upload token contract for local WAV and ZIP tests."""
import base64
from contextlib import contextmanager
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import zipfile

from test_sound_storage import valid_wav

ROOT = Path(__file__).resolve().parents[1] / "custom_components/aqara_m1s_zigbee_router"
PACKAGE = "m1s_sound_selection_test"


@contextmanager
def process(hass, token):
    path = hass.tokens.pop(token)
    try:
        yield path
    finally:
        path.unlink()


def load():
    pkg = types.ModuleType(PACKAGE)
    pkg.__path__ = [str(ROOT)]
    upload = types.ModuleType("homeassistant.components.file_upload")
    upload.process_uploaded_file = process
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = object
    spec = importlib.util.spec_from_file_location(PACKAGE+".sound_upload", ROOT/"sound_upload.py")
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {PACKAGE: pkg, core.__name__:core, upload.__name__:upload}):
        spec.loader.exec_module(mod)
    return mod


sound = load()


def bundle(names):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in names:
            z.writestr(name, valid_wav())
    return dict(filename="sounds.zip", content=base64.b64encode(buf.getvalue()).decode())


class Selections(unittest.TestCase):
    def test_wav_and_zip_in_order_consume_token_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"Călin.WAV"
            path.write_bytes(valid_wav())
            client = types.SimpleNamespace(tokens={"uuid":path})
            items = sound.read_uploaded_sounds(client, ["uuid", bundle(["B.wav", "A.wav"])])
            self.assertEqual([name for name, _ in items], ["Călin.WAV", "B.wav", "A.wav"])
            self.assertFalse(path.exists())
            self.assertEqual(sound.destination_for_filename(items[0][0]),"/data/musics/music-ch/Călin.WAV")

    def test_zip_path_or_ambiguous_names_rejected(self):
        for names in [[], ["A.WAV","a.wav"], ["../name.wav"], ["/data/x.wav"], ["x/one.wav"],
                      ["bad\\a.wav"], ["a.wav","other.exe"], ["F:xx.wav"]]:
            with self.subTest(names=names), self.assertRaises(ValueError):
                sound.read_uploaded_sounds(None, bundle(names))

    def test_budget_and_file_count_before_archive_read(self):
        with patch.object(sound, "MAX_BATCH_SIZE", 2000), self.assertRaises(ValueError):
            sound.read_uploaded_sounds(None, bundle(["one.wav","two.wav"]))
        with self.assertRaises(ValueError):
            sound.read_uploaded_sounds(None, bundle([f"x{i}.wav" for i in range(65)]))

    def test_reject_damaged_zip(self):
        with self.assertRaises(ValueError):
            sound.read_uploaded_sounds(None, dict(filename="a.zip", content="AAAA"))
