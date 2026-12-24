from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plugin_platform import package as plugin_package
from plugin_platform.manifest import PluginError, PluginManifest, version_key

logger = logging.getLogger("plugin_platform.installer")

_lock = threading.Lock()
_started_with: int | None = None


@dataclass(frozen=True)
class InstallResult:
    manifest: PluginManifest
    previous_version: str | None


@dataclass(frozen=True)
class InstalledPlugin:
    slug: str
    name: str
    version: str


@dataclass(frozen=True)
class SealedPlugin:
    manifest: PluginManifest
    data: bytes
    install: str


@dataclass(frozen=True)
class SealedEntry:
    version: str
    install: str
    file: Path


SEALED_FILE = "plugin.sealed"


def files_allowed() -> bool:
    return os.getenv("PLUGIN_ALLOW_FILES", "").strip() == "1"


def plugins_dir() -> Path:
    configured = os.getenv("PLUGINS_DIR", "").strip()
    return Path(configured) if configured else Path(__file__).resolve().parent.parent / "data" / "plugins"


def _read_state() -> dict[str, Any]:
    path = plugins_dir() / "state.json"
    if not path.exists():
        return {"revision": 0, "plugins": {}, "removed": []}
    state = json.loads(path.read_text(encoding="utf-8"))
    return {"revision": int(state["revision"]), "plugins": dict(state["plugins"]),
            "removed": list(state.get("removed", []))}


def _safe_state() -> dict[str, Any]:
    try:
        return _read_state()
    except Exception:
        logger.exception("Plugin state file cannot be read")
        return {"revision": -1, "plugins": {}, "removed": []}


def _write_state(state: dict[str, Any]) -> None:
    state["revision"] += 1
    root = plugins_dir()
    temporary = root / f"state-{secrets.token_hex(4)}.tmp"
    with open(temporary, "w", encoding="utf-8") as stream:
        json.dump(state, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, root / "state.json")


def active_plugin_dirs() -> dict[str, Path]:
    global _started_with
    state = _safe_state()
    if _started_with is None:
        _started_with = state["revision"]
    return {slug: plugins_dir() / slug / entry["dir"] for slug, entry in state["plugins"].items()}


def restart_needed() -> bool:
    if _started_with is None:
        return False
    try:
        return _read_state()["revision"] != _started_with
    except Exception:
        return False


def known_slugs() -> frozenset[str]:
    state = _safe_state()
    return frozenset(state["plugins"]) | frozenset(state["removed"])


def removed_slugs() -> frozenset[str]:
    return frozenset(_safe_state()["removed"])


def sealed_entries() -> dict[str, SealedEntry]:
    return {slug: SealedEntry(entry["version"], entry["install"], plugins_dir() / slug / entry["dir"] / SEALED_FILE)
            for slug, entry in _safe_state()["plugins"].items() if entry.get("install")}


def installed() -> list[InstalledPlugin]:
    entries = _safe_state()["plugins"]
    return [InstalledPlugin(slug, entry["name"], entry["version"]) for slug, entry in sorted(entries.items())]


def cleanup() -> None:
    root = plugins_dir()
    if not root.is_dir():
        return
    try:
        entries = _read_state()["plugins"]
    except Exception:
        return
    for folder in root.iterdir():
        if not folder.is_dir():
            continue
        active = entries.get(folder.name, {}).get("dir")
        if active is None:
            shutil.rmtree(folder, ignore_errors=True)
            continue
        for version_dir in folder.iterdir():
            if version_dir.name != active:
                shutil.rmtree(version_dir, ignore_errors=True)


def install(data: bytes, *, broken: frozenset[str] = frozenset()) -> InstallResult:
    verified = plugin_package.verify(data)
    manifest = verified.manifest
    manifest.check_compatible()
    with _lock:
        state = _state_to_change()
        current = state["plugins"].get(manifest.slug)
        if current is not None:
            old, new = version_key(current["version"]), version_key(manifest.version)
            if new < old:
                raise PluginError(f"Уже установлена более новая версия: {current['version']}.")
            if new == old and manifest.slug not in broken:
                raise PluginError(f"Эта версия уже установлена: {current['version']}.")
        folder = f"{manifest.version}-{secrets.token_hex(4)}"
        target = plugins_dir() / manifest.slug / folder
        try:
            plugin_package.unpack(verified, target)
            state["plugins"][manifest.slug] = {"name": manifest.name, "version": manifest.version, "dir": folder}
            state["removed"] = [slug for slug in state["removed"] if slug != manifest.slug]
            _write_state(state)
        except BaseException:
            shutil.rmtree(target, ignore_errors=True)
            raise
    logger.info("Plugin %s %s installed", manifest.slug, manifest.version)
    return InstallResult(manifest, current["version"] if current else None)


def _state_to_change() -> dict[str, Any]:
    try:
        return _read_state()
    except Exception as error:
        raise PluginError("Список плагинов на сервере повреждён. Напишите в поддержку.") from error


def install_sealed(plugins: list[SealedPlugin]) -> None:
    targets: list[Path] = []
    with _lock:
        state = _state_to_change()
        try:
            for plugin in plugins:
                manifest = plugin.manifest
                folder = f"{manifest.version}-{secrets.token_hex(4)}"
                target = plugins_dir() / manifest.slug / folder
                targets.append(target)
                target.mkdir(parents=True)
                (target / SEALED_FILE).write_bytes(plugin.data)
                state["plugins"][manifest.slug] = {"name": manifest.name, "version": manifest.version, "dir": folder,
                                                   "install": plugin.install}
                state["removed"] = [slug for slug in state["removed"] if slug != manifest.slug]
            _write_state(state)
        except BaseException:
            for target in targets:
                shutil.rmtree(target, ignore_errors=True)
            raise
    for plugin in plugins:
        logger.info("Plugin %s %s installed from the site", plugin.manifest.slug, plugin.manifest.version)


def request_restart() -> None:
    with _lock:
        _write_state(_state_to_change())


def remove(slug: str) -> InstalledPlugin:
    with _lock:
        state = _read_state()
        entry = state["plugins"].pop(slug, None)
        if entry is None:
            raise PluginError("Этот плагин уже удалён.")
        if slug not in state["removed"]:
            state["removed"].append(slug)
        _write_state(state)
    logger.info("Plugin %s removed", slug)
    return InstalledPlugin(slug, entry["name"], entry["version"])
