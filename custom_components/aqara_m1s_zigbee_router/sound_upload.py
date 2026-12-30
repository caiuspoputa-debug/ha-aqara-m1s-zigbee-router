from __future__ import annotations

import base64
import io
import stat
import zipfile
import zlib
from pathlib import Path
from typing import Any

from homeassistant.components.file_upload import process_uploaded_file
from homeassistant.core import HomeAssistant

from .const import UPLOAD_SOUND_ROOT

MAX_UPLOAD_SIZE = 20 * 1024 * 1024
MAX_BATCH_SIZE = 64 * 1024 * 1024
MAX_BATCH_FILES = 64


def _read_bounded(path: Path) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(MAX_BATCH_SIZE + 1)
    if len(data) > MAX_BATCH_SIZE:
        raise ValueError("Selection exceeds 64 MiB")
    return data


def _infer_uploaded_filename(content: bytes) -> str:
    """Identify an upload when an older selector omits the original filename."""
    if content.startswith(b"RIFF") and content[8:12] == b"WAVE":
        return "sound.wav"
    raise ValueError("The uploaded data is not a readable WAV file")


def _read_selected_file(
    hass: HomeAssistant,
    source: Any,
) -> tuple[str, bytes]:
    """Resolve one HA file-selector WAV upload."""
    value = source
    if isinstance(value, dict):
        if value.get("content"):
            encoded = str(value["content"]).split(",", 1)[-1]
            content = base64.b64decode(encoded, validate=True)
            if filename := value.get("filename"):
                return str(filename), content
            return _infer_uploaded_filename(content), content
        value = value.get("path") or value.get("file")

    if not isinstance(value, str):
        raise ValueError("The file selector did not return a readable file")

    if value.startswith("data:") and "," in value:
        _, encoded = value.split(",", 1)
        content = base64.b64decode(encoded, validate=True)
        return _infer_uploaded_filename(content), content

    try:
        with process_uploaded_file(hass, value) as uploaded_path:
            return uploaded_path.name, _read_bounded(uploaded_path)
    except ValueError:
        pass

    path = Path(value)
    if not hass.config.is_allowed_path(str(path)):
        raise ValueError("The selected upload path is not allowed by Home Assistant")
    return path.name, _read_bounded(path)


def read_uploaded_sound(
    hass: HomeAssistant,
    source: Any,
) -> tuple[str, bytes]:
    """Resolve one WAV upload for the existing service action."""
    filename, content = _read_selected_file(hass, source)
    return _validate_upload(filename, content)


def read_uploaded_sounds(
    hass: HomeAssistant,
    source: Any,
) -> list[tuple[str, bytes]]:
    """Read HA tokens exactly once. Never extract an archive onto a filesystem."""
    uploads = []
    for item in source if isinstance(source, list) else [source]:
        name, data = _read_selected_file(hass, item)
        if name.lower().endswith(".zip"):
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    for member in archive.infolist():
                        if (member.is_dir() or stat.S_ISLNK(member.external_attr >> 16)
                                or member.flag_bits & 1 or member.file_size > MAX_UPLOAD_SIZE
                                or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                                or member.orig_filename != member.filename):
                            raise ValueError("Only ordinary WAV files at ZIP root are allowed")
                        destination_for_filename(member.filename)
                        check_batch(uploads, member.file_size)
                        uploads.append(_validate_upload(member.filename, archive.read(member)))
            except (zipfile.BadZipFile, EOFError, zlib.error, NotImplementedError) as err:
                raise ValueError("Invalid ZIP") from err
        else:
            check_batch(uploads, len(data))
            uploads.append(_validate_upload(name, data))
    validate_selection(uploads)
    return uploads


def check_batch(uploads, additional_bytes):
    if (len(uploads) >= MAX_BATCH_FILES
            or sum(len(data) for _, data in uploads) + additional_bytes > MAX_BATCH_SIZE):
        raise ValueError("Select up to 64 WAV files, total maximum 64 MiB")


def validate_selection(uploads):
    if not uploads or len({name.casefold() for name, _ in uploads}) != len(uploads):
        raise ValueError("Empty selection or duplicate WAV names")
    if len(uploads) > MAX_BATCH_FILES or sum(len(data) for _, data in uploads) > MAX_BATCH_SIZE:
        raise ValueError("Selection exceeds WAV batch limit")


def destination_for_filename(filename: str) -> str:
    """The original music-ch target is fixed, including for archive entries."""
    if (not filename.lower().endswith(".wav") or filename.startswith(".")
            or "/" in filename or "\\" in filename or ":" in filename
            or any(ord(c) < 32 or ord(c) == 127 for c in filename)):
        raise ValueError("Invalid WAV filename")
    return f"{UPLOAD_SOUND_ROOT}/{filename}"


def _validate_upload(filename: str, content: bytes) -> tuple[str, bytes]:
    if len(content) > MAX_UPLOAD_SIZE:
        raise ValueError("WAV file is larger than the 20 MiB safety limit")
    destination_for_filename(filename)
    return Path(filename).name, content
