from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import struct
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from plugin_platform import trusted_keys
from plugin_platform.manifest import PluginError

MAGIC = b"MFCORE1\n"
MAX_FILE = {"core": 50 * 1024 * 1024, "libs": 300 * 1024 * 1024}
MAX_UNPACKED = 1024 * 1024 * 1024
VERSION = re.compile(r"\d{1,5}(\.\d{1,5}){1,3}")
LIBS = re.compile(r"[0-9a-f]{16}")
_DOMAIN = b"module-funpay-core-v1\0"
_BAD = "Файл обновления повреждён."
_PART = re.compile(r"[^\x00-\x1f<>:\"|?*\\/]+")


@dataclass(frozen=True)
class CoreFile:
    kind: str
    name: str
    libs: dict[str, str]
    size: int
    sha256: str
    start: int


def _exactly(stream: BinaryIO, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise PluginError(_BAD)
    return data


def read(path: Path) -> CoreFile:
    with open(path, "rb") as stream:
        if stream.read(len(MAGIC)) != MAGIC:
            raise PluginError(_BAD)
        (size,) = struct.unpack(">I", _exactly(stream, 4))
        if not 0 < size <= 4096:
            raise PluginError(_BAD)
        header, signature = _exactly(stream, size), _exactly(stream, 64)
        for encoded in trusted_keys.TRUSTED_KEYS:
            try:
                Ed25519PublicKey.from_public_bytes(base64.b64decode(encoded)).verify(signature, _DOMAIN + header)
                break
            except InvalidSignature:
                continue
        else:
            raise PluginError("Обновление подписано чужим ключом.")
        fields = json.loads(header)
        result = CoreFile(fields["kind"], fields["name"], fields["libs"], fields["size"], fields["sha256"], stream.tell())
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        if stream.tell() - result.start != result.size or digest.hexdigest() != result.sha256:
            raise PluginError(_BAD)
    names = {"core": VERSION, "libs": LIBS}
    if result.kind not in names or not names[result.kind].fullmatch(result.name) or not all(map(LIBS.fullmatch, result.libs.values())):
        raise PluginError(_BAD)
    return result


def unpack(path: Path, target: Path) -> None:
    temporary = target.with_name(target.name + ".part")
    shutil.rmtree(temporary, ignore_errors=True)
    try:
        with zipfile.ZipFile(path) as archive:
            entries = [entry for entry in archive.infolist() if not entry.is_dir()]
            if sum(entry.file_size for entry in entries) > MAX_UNPACKED:
                raise PluginError(_BAD)
            for entry in entries:
                if not all(_PART.fullmatch(part) and part.strip(". ") for part in entry.filename.split("/")):
                    raise PluginError(_BAD)
            for entry in entries:
                destination = temporary.joinpath(*entry.filename.split("/"))
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as source, open(destination, "wb") as output:
                    shutil.copyfileobj(source, output, 1024 * 1024)
        temporary.rename(target)
    except (zipfile.BadZipFile, zlib.error, OSError, RuntimeError, NotImplementedError, ValueError) as error:
        raise PluginError("Не удалось распаковать обновление.") from error
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def build(kind: str, name: str, libs: dict[str, str], payload: Path, key: Ed25519PrivateKey, target: Path) -> None:
    digest = hashlib.sha256(payload.read_bytes()).hexdigest()
    fields: dict[str, Any] = {"kind": kind, "name": name, "libs": libs, "size": payload.stat().st_size, "sha256": digest}
    header = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
    with open(target, "wb") as output, open(payload, "rb") as source:
        output.write(MAGIC + struct.pack(">I", len(header)) + header + key.sign(_DOMAIN + header))
        shutil.copyfileobj(source, output)
