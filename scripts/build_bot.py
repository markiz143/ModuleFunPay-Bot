"""Builds the files of a new version of the bot for the site. Works on Windows, makes everything for Linux too.

    python scripts/build_bot.py release D:/keys/plugin-signing.key --site https://…    dist/bot-1.25.0.mfcore + two dist/<id>.mflibs
    python scripts/build_bot.py setup --site https://…                                 for new people:
        dist/ModuleFunPay.exe    the installer          dist/ModuleFunPay.zip    the same in an archive
        dist/ModuleFunPay.tar.gz    for the install command on a Linux server

The code is taken from the last commit, so uncommitted edits never get into a release. Paid plugins, tests and
scripts are not in the list below and must never be. The version is ``bot.__version__``: raise it before a release.
``setup`` takes Python and PostgreSQL for Windows from this computer, Python for Linux is downloaded once.
An old archive is fine, the bot updates itself after the start.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CODE = ("bot", "database", "funpay_api", "launcher", "plugin_platform", "services", "telegram", "workers", "requirements.txt",
        "LICENSE")
POSTGRES = Path(r"C:\Program Files\PostgreSQL\16")
POSTGRES_BIN = ("initdb.exe", "pg_ctl.exe", "postgres.exe", "psql.exe", "icudt67.dll", "icuin67.dll", "icuio67.dll",
                "icutu67.dll", "icuuc67.dll", "libcrypto-3-x64.dll", "libiconv-2.dll", "libintl-9.dll", "liblz4.dll",
                "libpq.dll", "libssl-3-x64.dll", "libwinpthread-1.dll", "libxml2.dll", "libxslt.dll", "libzstd.dll", "zlib1.dll")
RUNTIME = ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")
SKIP_PYTHON = {"__pycache__", "site-packages", "test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3"}
LINUX_PYTHON = ("https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"
                "cpython-3.11.18%2B20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz",
                "5f30d27b1b62ad31d6a229d8da25a8d331fecde5ee64f8aef0ed53be0dadd0a3")
LINUX_PIP = ("--implementation", "cp", "--python-version", "3.11", "--platform", "manylinux_2_28_x86_64",
             "--platform", "manylinux_2_17_x86_64", "--platform", "manylinux2014_x86_64")
DATE = (1980, 1, 1, 0, 0, 0)


def add(archive: zipfile.ZipFile, name: str, data: bytes) -> None:
    entry = zipfile.ZipInfo(name, DATE)
    entry.compress_type = zipfile.ZIP_DEFLATED
    archive.writestr(entry, data)


def add_folder(archive: zipfile.ZipFile, source: Path, prefix: str, skip: set[str] = frozenset()) -> None:  # type: ignore[assignment]
    for path in sorted(source.rglob("*")):
        parts = path.relative_to(source).parts
        if path.is_file() and not skip.intersection(parts) and path.suffix not in {".pyc", ".lib", ".pdb"}:
            add(archive, "/".join((prefix, *parts)).lstrip("/"), path.read_bytes())


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


def code_files() -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(git("-c", "core.autocrlf=false", "archive", "--format=zip", "HEAD", *CODE))) as archive:
        return {entry.filename: archive.read(entry) for entry in archive.infolist() if not entry.is_dir()}


def version_of(files: dict[str, bytes]) -> str:
    found = re.search(rb'^__version__ = "([\d.]+)"', files["bot/__init__.py"], re.M)
    assert found
    return found[1].decode()


def libraries(requirements: bytes, cache: Path, system: str = "win32") -> tuple[str, Path]:
    linux = system == "linux"
    folder = cache / f"libs-{'linux-' * linux}{hashlib.sha256(requirements).hexdigest()[:16]}"
    if not folder.exists():
        wanted, temporary = cache / "requirements.txt", folder.with_suffix(".part")
        wanted.write_bytes(requirements)
        shutil.rmtree(temporary, ignore_errors=True)
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-compile",
                        "--only-binary=:all:", *(LINUX_PIP if linux else ()), "--target", str(temporary), "-r", str(wanted)], check=True)
        shutil.rmtree(temporary / "bin", ignore_errors=True)
        temporary.rename(folder)
    installed = sorted(path.name for path in folder.glob("*.dist-info"))
    tag = f"cp311-{'linux64' if linux else 'win64'}"
    return hashlib.sha256("\n".join([tag, *installed]).encode()).hexdigest()[:16], folder


Libraries = dict[str, tuple[str, Path]]


def about(files: dict[str, bytes], libs: Libraries, site: str) -> bytes:
    return json.dumps({"version": version_of(files), "libs": ids(libs), "site": site}).encode()


def ids(libs: Libraries) -> dict[str, str]:
    return {system: name for system, (name, _) in libs.items()}


RESOURCES = """param($folder, $target)
$ErrorActionPreference = 'Stop'
$writer = New-Object System.Resources.ResourceWriter $target
foreach ($font in Get-ChildItem $folder -Filter *.ttf) {
    $writer.AddResource("font/$($font.Name)", (New-Object System.IO.MemoryStream (,[System.IO.File]::ReadAllBytes($font.FullName))))
}
$writer.Close()
"""


def window(files: dict[str, bytes], out: Path, payload: Path | None = None) -> bytes:
    framework = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319"
    names = sorted(files)
    with tempfile.TemporaryDirectory(dir=out) as name:
        folder = Path(name)
        for source in names:
            (folder / Path(source).name).write_bytes(files[source])
        (folder / "resources.ps1").write_text(RESOURCES, encoding="utf-8")
        for command in (
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(folder / "resources.ps1"),
             str(folder), str(folder / "ModuleFunPay.g.resources")],
            [str(framework / "csc.exe"), "/nologo", "/codepage:65001", "/target:winexe", "/optimize+", "/platform:x64",
             "/out:ModuleFunPay.exe", "/win32icon:icon.ico", f"/lib:{framework / 'WPF'}",
             *(f"/reference:{library}.dll" for library in ("PresentationCore", "PresentationFramework", "WindowsBase",
                                                           "System.Xaml", "System.Web.Extensions", "System.Core",
                                                           "Microsoft.CSharp", "System.IO.Compression")),
             *([f"/resource:{payload},payload.zip"] if payload else []),
             *(f"/resource:{Path(source).name}" for source in names if not source.endswith((".cs", ".ttf"))),
             "/resource:ModuleFunPay.g.resources",
             "window.cs"],
        ):
            result = subprocess.run(command, cwd=folder, capture_output=True)
            if result.returncode:
                raise SystemExit("Окно не собралось:\n" + (result.stdout + result.stderr).decode("cp866", "replace"))
        return (folder / "ModuleFunPay.exe").read_bytes()


def add_window(files: dict[str, bytes], out: Path) -> dict[str, bytes]:
    sources = {name: files.pop(name) for name in sorted(files) if name.startswith("launcher/window/")}
    files["launcher/window.exe"] = window(sources, out)
    files["launcher/window.id"] = hashlib.sha256(b"".join(sources.values())).hexdigest().encode()
    return sources


def release(args: argparse.Namespace, files: dict[str, bytes], libs: Libraries) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from plugin_platform import core_package

    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(args.key.read_bytes(), validate=True))
    version, payload = version_of(files), args.out / "payload.tmp"
    with zipfile.ZipFile(payload, "w") as archive:
        for name, data in sorted(files.items()):
            add(archive, name, data)
        add(archive, "version.json", about(files, libs, args.site))
    core = args.out / f"bot-{version}.mfcore"
    core_package.build("core", version, ids(libs), payload, key, core)
    made = [core]
    for name, folder in libs.values():
        made.append(args.out / f"{name}.mflibs")
        if not made[-1].exists():
            with zipfile.ZipFile(payload, "w") as archive:
                add_folder(archive, folder, "", {"__pycache__"})
            core_package.build("libs", name, {}, payload, key, made[-1])
    payload.unlink()
    for path in made:
        core_package.read(path)
        print(f"Готово: {path} ({path.stat().st_size / 1048576:.1f} МБ)")


def linux_python(cache: Path) -> Path:
    url, digest = LINUX_PYTHON
    target = cache / f"python-linux-{digest[:16]}.tar.gz"
    if not target.exists():
        with urllib.request.urlopen(url, timeout=60) as answer:
            data = answer.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise SystemExit("Python для Linux скачался повреждённым.")
        target.write_bytes(data)
    return target


def setup_linux(args: argparse.Namespace, files: dict[str, bytes], libs: Libraries) -> None:
    target, version, (name, folder) = args.out / "ModuleFunPay.tar.gz", version_of(files), libs["linux"]
    temporary = target.with_suffix(".tmp")

    def put(path: str, data: bytes) -> None:
        entry = tarfile.TarInfo(path)
        entry.size, entry.mode = len(data), 0o644
        archive.addfile(entry, io.BytesIO(data))

    with tarfile.open(temporary, "w:gz", compresslevel=6) as archive:
        with tarfile.open(linux_python(args.out)) as python:
            for entry in python:
                entry.name = f"program/{entry.name}"
                if entry.islnk():
                    entry.linkname = f"program/{entry.linkname}"
                if not SKIP_PYTHON.intersection(entry.name.split("/")) and "/include/" not in entry.name:
                    archive.addfile(entry, python.extractfile(entry) if entry.isreg() else None)
        put("program/start.py", files["launcher/start.py"])
        for path, data in sorted(files.items()):
            if path != "launcher/window.exe":
                put(f"versions/{version}/{path}", data)
        put(f"versions/{version}/version.json", about(files, libs, args.site))
        for source in sorted(folder.rglob("*")):
            if source.is_file() and "__pycache__" not in source.parts:
                put(f"libs/{name}/{source.relative_to(folder).as_posix()}", source.read_bytes())
    os.replace(temporary, target)
    print(f"Готово: {target} ({target.stat().st_size / 1048576:.1f} МБ)")


def setup(args: argparse.Namespace, files: dict[str, bytes], libs: Libraries, sources: dict[str, bytes]) -> None:
    python, target, (name_of_libs, folder) = Path(sys.base_prefix), args.out / "ModuleFunPay.zip", libs["win32"]
    version, temporary = version_of(files), target.with_suffix(".tmp")
    with zipfile.ZipFile(temporary, "w") as archive:
        add(archive, "ModuleFunPay/Запуск.exe", files["launcher/window.exe"])
        add(archive, "ModuleFunPay/program/window.id", files["launcher/window.id"])
        add(archive, "ModuleFunPay/program/start.py", files["launcher/start.py"])
        for name in ("python.exe", "python3.dll", "python311.dll", "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
            add(archive, f"ModuleFunPay/program/python/{name}", (python / name).read_bytes())
        for name in ("Lib", "DLLs"):
            add_folder(archive, python / name, f"ModuleFunPay/program/python/{name}", SKIP_PYTHON)
        for name in POSTGRES_BIN:
            add(archive, f"ModuleFunPay/program/postgres/bin/{name}", (POSTGRES / "bin" / name).read_bytes())
        for name in RUNTIME:
            add(archive, f"ModuleFunPay/program/postgres/bin/{name}",
                (Path(os.environ["SystemRoot"]) / "System32" / name).read_bytes())
        add(archive, "ModuleFunPay/program/postgres/LICENSE.txt", (POSTGRES / "server_license.txt").read_bytes())
        add_folder(archive, POSTGRES / "lib", "ModuleFunPay/program/postgres/lib", {"pkgconfig", "bitcode"})
        add_folder(archive, POSTGRES / "share", "ModuleFunPay/program/postgres/share", {"locale", "doc"})
        for name, data in sorted(files.items()):
            add(archive, f"ModuleFunPay/versions/{version}/{name}", data)
        add(archive, f"ModuleFunPay/versions/{version}/version.json", about(files, libs, args.site))
        add_folder(archive, folder, f"ModuleFunPay/libs/{name_of_libs}", {"__pycache__"})
    os.replace(temporary, target)
    installer = target.with_suffix(".exe")
    installer.write_bytes(window(sources, args.out, target))
    for path in (installer, target):
        print(f"Готово: {path} ({path.stat().st_size / 1048576:.1f} МБ), версия {version}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("release", "setup"):
        command = commands.add_parser(name)
        if name == "release":
            command.add_argument("key", type=Path)
        command.add_argument("--site", required=True)
        command.add_argument("--out", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    args.out = args.out.resolve()
    if sys.version_info[:2] != (3, 11) or sys.platform != "win32":
        raise SystemExit("Нужен Python 3.11 на Windows: библиотеки собираются под него.")
    args.out.mkdir(parents=True, exist_ok=True)
    files = code_files()
    sources = add_window(files, args.out)
    libs = {system: libraries(files["requirements.txt"], args.out, system) for system in ("win32", "linux")}
    if args.command == "release":
        release(args, files, libs)
    else:
        with ThreadPoolExecutor() as pool:
            for job in (pool.submit(setup, args, files, libs, sources), pool.submit(setup_linux, args, files, libs)):
                job.result()


if __name__ == "__main__":
    main()
