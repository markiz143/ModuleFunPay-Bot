"""Build and sign a plugin file.

    python scripts/build_plugin.py keygen D:/keys/plugin-signing.key
    python scripts/build_plugin.py build plugin_sources/auto_smm D:/keys/plugin-signing.key --out dist

``keygen`` writes the private key to a file outside the repository (it is never printed) and shows the public
key for plugin_platform/trusted_keys.py. Whoever has the private key can run code on every bot: keep it on one
computer with a backup, never on the server.
"""

from __future__ import annotations

import argparse
import base64
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from plugin_platform import package, trusted_keys  # noqa: E402
from plugin_platform.manifest import PluginError  # noqa: E402


def public_text(key: Ed25519PrivateKey) -> str:
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


def keygen(path: Path) -> str:
    path = path.resolve()
    if ROOT in path.parents:
        raise SystemExit("Закрытый ключ нельзя хранить в папке проекта.")
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    raw = key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    # Существующий ключ не перезаписываем.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(base64.b64encode(raw))
    return public_text(key)


def build(source: Path, key_path: Path, out: Path) -> Path:
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(key_path.read_bytes(), validate=True))
    manifest, data = package.build(source, key)
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"{manifest.slug}-{manifest.version}{package.EXTENSION}"
    target.write_bytes(data)
    if public_text(key) not in trusted_keys.TRUSTED_KEYS:
        print("Внимание: открытого ключа нет в plugin_platform/trusted_keys.py, бот не примет этот файл.")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    keygen_parser = commands.add_parser("keygen")
    keygen_parser.add_argument("path", type=Path)
    build_parser = commands.add_parser("build")
    build_parser.add_argument("source", type=Path)
    build_parser.add_argument("key", type=Path)
    build_parser.add_argument("--out", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    if args.command == "keygen":
        try:
            print("Открытый ключ:", keygen(args.path))
        except FileExistsError:
            raise SystemExit("Файл ключа уже есть, он не изменён.") from None
        return
    try:
        print("Готово:", build(args.source, args.key, args.out))
    except PluginError as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
