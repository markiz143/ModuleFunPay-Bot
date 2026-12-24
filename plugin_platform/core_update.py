from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import shutil
import sys
import time
from pathlib import Path

import aiohttp

from plugin_platform import core_package
from plugin_platform.manifest import PluginError, version_key

logger = logging.getLogger("plugin_platform.core_update")

RESTART_CODE = 75
FAILED_SECONDS = 24 * 3600
CHECK_SECONDS, RETRY_SECONDS, LATER_SECONDS = 6 * 3600, 1800, 300

_news: asyncio.Event | None = None
_ready_to_restart = False


def home() -> Path | None:
    value = os.getenv("MF_HOME", "").strip()
    return Path(value) if value else None


def site() -> str:
    return os.getenv("MF_SITE", "").strip() if home() else ""


def restart_needed() -> bool:
    return _ready_to_restart


def started() -> None:
    root = home()
    if root is not None:
        (root / "data" / "ready").write_text(os.getenv("MF_RUN", ""), encoding="ascii")


def news() -> None:
    if _news is not None:
        asyncio.get_running_loop().call_later(secrets.randbelow(LATER_SECONDS), _news.set)


def _failed(root: Path, version: str) -> bool:
    try:
        failed = json.loads((root / "data" / "launcher.json").read_text(encoding="utf-8"))["failed"]
    except (OSError, ValueError, KeyError):
        return False
    return time.time() - failed.get(version, 0) < FAILED_SECONDS


async def _download(session: aiohttp.ClientSession, url: str, target: Path, limit: int) -> None:
    async with session.get(url, allow_redirects=False) as answer:
        if answer.status != 200:
            raise PluginError("Сайт не отвечает. Попробуйте позже.")
        size = 0
        with open(target, "wb") as output:
            async for chunk in answer.content.iter_chunked(256 * 1024):
                size += len(chunk)
                if size > limit:
                    raise PluginError("Файл обновления повреждён.")
                await asyncio.to_thread(output.write, chunk)


async def _get(session: aiohttp.ClientSession, server: str, kind: str, name: str, target: Path) -> core_package.CoreFile:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.parent / f"{secrets.token_hex(8)}.download"
    try:
        await _download(session, f"{server}/bot/v1/{kind}/{name}", temporary, core_package.MAX_FILE[kind] + 8192)
        file = await asyncio.to_thread(core_package.read, temporary)
        if (file.kind, file.name) != (kind, name):
            raise PluginError("Файл обновления повреждён.")
        await asyncio.to_thread(core_package.unpack, temporary, target)
        return file
    finally:
        temporary.unlink(missing_ok=True)


async def check() -> str | None:
    from bot import __version__
    from plugin_platform.licensing import _server

    root = home()
    if root is None or not site():
        return None
    server = _server(site())
    timeout = aiohttp.ClientTimeout(total=3600, connect=15, sock_read=60)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"{server}/bot/v1/core", allow_redirects=False) as answer:
                if answer.status != 200:
                    raise PluginError("Сайт не отвечает. Попробуйте позже.")
                version = json.loads(await answer.text()).get("version")
            if not isinstance(version, str) or not core_package.VERSION.fullmatch(version):
                return None
            if version_key(version) <= version_key(__version__) or _failed(root, version):
                return None
            folder = root / "versions" / version
            if folder.exists():
                await asyncio.to_thread(shutil.rmtree, folder)
            file = await _get(session, server, "core", version, folder)
            libs = file.libs[sys.platform]
            if not (root / "libs" / libs).is_dir():
                await _get(session, server, "libs", libs, root / "libs" / libs)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, KeyError) as error:
        raise PluginError("Сайт не отвечает. Попробуйте позже.") from error
    temporary = root / "data" / "update.tmp"
    temporary.write_text(json.dumps({"version": version}), encoding="utf-8")
    os.replace(temporary, root / "data" / "update.json")
    return version


async def run() -> None:
    global _news, _ready_to_restart
    if not site():
        return
    _news = asyncio.Event()
    await asyncio.sleep(20)
    while True:
        _news.clear()
        pause = CHECK_SECONDS
        try:
            version = await check()
            if version:
                logger.info("Version %s is ready, restarting", version)
                _ready_to_restart = True
                return
        except PluginError as error:
            logger.warning("No update: %s", error)
            pause = RETRY_SECONDS
        except Exception:
            logger.exception("Update check failed")
            pause = RETRY_SECONDS
        try:
            await asyncio.wait_for(_news.wait(), pause + secrets.randbelow(pause // 10))
        except asyncio.TimeoutError:
            pass
