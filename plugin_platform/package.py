from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import stat
import struct
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from plugin_platform import trusted_keys
from plugin_platform.manifest import PluginError, PluginManifest

EXTENSION = ".mfplugin"
MAGIC = b"MFPLUG1\n"
_SIGNATURE_DOMAIN = b"module-funpay-plugin-v1\0"
_SIGNATURE_SIZE = 64
_MAX_HEADER = 16 * 1024
MAX_PACKAGE_SIZE = 20 * 1024 * 1024
MAX_UNPACKED_SIZE = 60 * 1024 * 1024
MAX_FILES = 2000

_SAFE_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*")
_WINDOWS_DEVICES = {"con", "prn", "aux", "nul", *(f"com{n}" for n in range(10)), *(f"lpt{n}" for n in range(10))}
_SKIP_DIRS = {"__pycache__"}


@dataclass(frozen=True)
class PluginPackage:
    manifest: PluginManifest
    payload: bytes


def _check_signature(signature: bytes, header: bytes) -> None:
    for encoded in trusted_keys.TRUSTED_KEYS:
        try:
            key = Ed25519PublicKey.from_public_bytes(base64.b64decode(encoded, validate=True))
            key.verify(signature, _SIGNATURE_DOMAIN + header)
            return
        except InvalidSignature:
            continue
    raise PluginError("Подпись файла неверная. Скачайте плагин ещё раз из официального источника.")


def verify(data: bytes) -> PluginPackage:
    if len(data) > MAX_PACKAGE_SIZE:
        raise PluginError("Файл слишком большой.")
    start = len(MAGIC) + 4
    if len(data) < start or not data.startswith(MAGIC):
        raise PluginError("Это не файл плагина.")
    (header_size,) = struct.unpack(">I", data[len(MAGIC):start])
    if not 0 < header_size <= _MAX_HEADER or len(data) <= start + header_size + _SIGNATURE_SIZE:
        raise PluginError("Файл плагина повреждён.")
    header = data[start:start + header_size]
    payload_start = start + header_size + _SIGNATURE_SIZE
    _check_signature(data[start + header_size:payload_start], header)
    payload = data[payload_start:]
    fields = json.loads(header)
    if fields["size"] != len(payload) or fields["sha256"] != hashlib.sha256(payload).hexdigest():
        raise PluginError("Файл плагина повреждён.")
    return PluginPackage(manifest=PluginManifest.from_dict(fields["manifest"]), payload=payload)


def _safe_target(root: Path, name: str) -> Path:
    parts = name.split("/")
    for part in parts:
        if (not _SAFE_PART.fullmatch(part) or part.endswith(".")
                or part.split(".")[0].lower() in _WINDOWS_DEVICES):
            raise PluginError("В файле плагина опасный путь. Установка отменена.")
    target = root.joinpath(*parts)
    if root.resolve() not in target.resolve().parents:
        raise PluginError("В файле плагина опасный путь. Установка отменена.")
    return target


def read_files(package: PluginPackage) -> dict[str, bytes]:
    root, files = Path("plugin").resolve(), {}
    try:
        with zipfile.ZipFile(io.BytesIO(package.payload)) as archive:
            entries = [entry for entry in archive.infolist() if not entry.is_dir()]
            if len(entries) > MAX_FILES or sum(entry.file_size for entry in entries) > MAX_UNPACKED_SIZE:
                raise PluginError("Плагин слишком большой.")
            names = [entry.filename.lower() for entry in entries]
            if len(set(names)) != len(names):
                raise PluginError("Файл плагина повреждён.")
            for entry in entries:
                _safe_target(root, entry.filename)
            for entry in entries:
                mode = entry.external_attr >> 16
                if stat.S_IFMT(mode) not in (0, stat.S_IFREG):
                    raise PluginError("В файле плагина опасный путь. Установка отменена.")
                content = archive.read(entry)
                if entry.filename.endswith(".py"):
                    compile(content, entry.filename, "exec", dont_inherit=True)
                files[entry.filename] = content
    except SyntaxError as error:
        raise PluginError("Плагин не подходит к версии Python на этом сервере.") from error
    except (zipfile.BadZipFile, zlib.error, OSError, RuntimeError, NotImplementedError, ValueError) as error:
        raise PluginError("Не удалось распаковать плагин.") from error
    if "plugin.json" not in files or "plugin.py" not in files:
        raise PluginError("Файл плагина повреждён.")
    if PluginManifest.from_json(files["plugin.json"]) != package.manifest:
        raise PluginError("Файл плагина повреждён.")
    return files


def unpack(package: PluginPackage, target_dir: Path) -> None:
    files = read_files(package)
    try:
        target_dir.mkdir(parents=True)
        for name, content in files.items():
            target = _safe_target(target_dir, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
    except OSError as error:
        raise PluginError("Не удалось распаковать плагин.") from error


def build(source_dir: Path, private_key: Ed25519PrivateKey) -> tuple[PluginManifest, bytes]:
    manifest = PluginManifest.from_json((source_dir / "plugin.json").read_bytes())
    files = sorted(
        path for path in source_dir.rglob("*")
        if path.is_file() and path.suffix != ".pyc"
        and not _SKIP_DIRS.intersection(path.relative_to(source_dir).parts)
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            name = str(PurePosixPath(*path.relative_to(source_dir).parts))
            _safe_target(source_dir, name)
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | 0o644) << 16
            content = path.read_bytes()
            if path.suffix in {".py", ".json"}:
                content = content.replace(b"\r\n", b"\n")
            archive.writestr(entry, content)
    payload = buffer.getvalue()
    header = json.dumps(
        {"manifest": manifest.to_dict(), "sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload)},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    signature = private_key.sign(_SIGNATURE_DOMAIN + header)
    return manifest, MAGIC + struct.pack(">I", len(header)) + header + signature + payload
