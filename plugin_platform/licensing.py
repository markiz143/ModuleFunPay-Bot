from __future__ import annotations

import asyncio
import base64
import html
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from plugin_platform import core_update, installer, trusted_keys
from plugin_platform import package as plugin_package
from plugin_platform.manifest import PLATFORM_API, PluginError

logger = logging.getLogger("plugin_platform.licensing")

LOADER_EXTENSION = ".mfloader"
HOSTED_LOADER = "hosting.mfloader"
MAX_LOADER_SIZE = 4096
RENEW_SECONDS, RETRY_SECONDS = 6 * 3600, 600
LINE_PING_SECONDS = 240
LATER_SECONDS = 300
CHECK_SECONDS = 30
WARN_SECONDS = 24 * 3600
_CLOCK_SLACK = 3600
_REQUEST_DOMAIN = b"module-funpay-bot-request-v1\0"
_LEASE_DOMAIN = b"module-funpay-lease-v1\0"
_SEAL_DOMAIN = b"module-funpay-seal-v1\0"
_SEAL_MAGIC = b"MFSEAL1\n"
_RAW = serialization.Encoding.Raw, serialization.PublicFormat.Raw

_NO_SITE = "Сайт не отвечает. Попробуйте позже."
_work = asyncio.Lock()
_open_line: aiohttp.ClientWebSocketResponse | None = None


@dataclass
class Report:
    installed: list[tuple[str, str, bool]] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    preparing: list[str] = field(default_factory=list)


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _file():
    return installer.plugins_dir() / "license.json"


def _read() -> dict[str, Any] | None:
    try:
        return json.loads(_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def _write(licence: dict[str, Any]) -> None:
    root = installer.plugins_dir()
    root.mkdir(parents=True, exist_ok=True)
    temporary = root / f"license-{secrets.token_hex(4)}.tmp"
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as stream:
        json.dump(licence, stream, ensure_ascii=False, indent=1)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, _file())


def connected() -> bool:
    try:
        return _read() is not None
    except ValueError:
        return False


def _hide(raw: bytes) -> str:
    from services.encryption_service import get_encryption_service

    return get_encryption_service().encrypt(_b64(raw))


def _show(hidden: str) -> bytes:
    from services.encryption_service import get_encryption_service

    return base64.b64decode(get_encryption_service().decrypt(hidden))


def _lease(licence: dict[str, Any]) -> dict[str, Any]:
    raw = base64.b64decode(licence["lease"]["body"], validate=True)
    signature = base64.b64decode(licence["lease"]["sign"], validate=True)
    for encoded in trusted_keys.LEASE_KEYS:
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(encoded)).verify(signature, _LEASE_DOMAIN + raw)
            break
        except InvalidSignature:
            continue
    else:
        raise PluginError("Ответ сайта подписан чужим ключом.")
    body = json.loads(raw)
    if body["install"] != licence["install"]:
        raise PluginError("Ответ сайта предназначен другому боту.")
    return body


def problem(slug: str) -> str | None:
    from bot.config import config

    try:
        licence = _read()
        if licence is None:
            return "Добавьте загрузчик с сайта."
        lease = _lease(licence)
    except PluginError as error:
        return str(error)
    except (ValueError, KeyError, TypeError):
        logger.exception("The licence file cannot be read")
        return "Файл лицензии повреждён. Скачайте новый загрузчик на сайте."
    now = time.time()
    own_bot = str(config.TELEGRAM_BOT_TOKEN).split(":")[0]
    if str(lease["bot_id"]) != own_bot or lease["telegram_id"] not in (config.ADMIN_IDS or []):
        return "Загрузчик добавлен для другого бота. Скачайте новый на сайте."
    if not lease["expires"]:
        return "Бот отвязан на сайте. Чтобы включить плагины, скачайте новый загрузчик."
    if now < lease["issued"] - _CLOCK_SLACK:
        return "Часы на сервере отстают. Исправьте время, и плагин включится сам."
    if now >= lease["expires"]:
        return "Давно нет связи с сайтом. Плагин включится сам, когда связь появится."
    plugin = lease["plugins"].get(slug)
    if plugin is None or (plugin["until"] and now >= plugin["until"]):
        return "Плагин отключён на сайте."
    return None


def feature_open(slug: str, code: str) -> bool:
    try:
        licence = _read()
        if licence is None:
            return False
        opens = _lease(licence)["plugins"][slug]["features"][code]
    except (PluginError, ValueError, KeyError, TypeError):
        return False
    return opens == 0 or time.time() >= opens


def _unseal(sealed: bytes, licence: dict[str, Any], slug: str, version: str) -> bytes:
    start = len(_SEAL_MAGIC)
    if len(sealed) < start + 44 or not sealed.startswith(_SEAL_MAGIC):
        raise PluginError("Файл плагина повреждён.")
    public, nonce, body = sealed[start:start + 32], sealed[start + 32:start + 44], sealed[start + 44:]
    label = _SEAL_DOMAIN + json.dumps([licence["install"], slug, version]).encode()
    try:
        own = X25519PrivateKey.from_private_bytes(_show(licence["seal_key"]))
        shared = own.exchange(X25519PublicKey.from_public_bytes(public))
        secret = HKDF(hashes.SHA256(), 32, salt=public + own.public_key().public_bytes(*_RAW), info=label).derive(shared)
        return ChaCha20Poly1305(secret).decrypt(nonce, body, label)
    except (InvalidTag, ValueError) as error:
        raise PluginError("Файл плагина сделан для другого бота. Скачайте новый загрузчик на сайте.") from error


def _open(sealed: bytes, licence: dict[str, Any], slug: str, version: str) -> plugin_package.PluginPackage:
    opened = plugin_package.verify(_unseal(sealed, licence, slug, version))
    if opened.manifest.slug != slug or opened.manifest.version != version:
        raise PluginError("Файл плагина повреждён.")
    opened.manifest.check_compatible()
    return opened


def open_installed(slug: str) -> dict[str, bytes]:
    refusal = problem(slug)
    if refusal:
        raise PluginError(refusal)
    licence, entry = _read(), installer.sealed_entries()[slug]
    assert licence is not None
    if entry.install != licence["install"]:
        raise PluginError("Плагин ещё скачивается с сайта.")
    return plugin_package.read_files(_open(entry.file.read_bytes(), licence, slug, entry.version))


def _server(url: Any) -> str:
    # Только https: код плагина нельзя передавать открыто.
    parts = urlsplit(url) if isinstance(url, str) else urlsplit("")
    local = parts.hostname in {"localhost", "127.0.0.1"}
    if not parts.hostname or parts.scheme not in ({"https", "http"} if local else {"https"}) or parts.username:
        raise PluginError("Загрузчик повреждён. Скачайте новый на сайте.")
    return f"{parts.scheme}://{parts.netloc}"


async def _ask(server: str, path: str, body: dict[str, Any], sign_key: Ed25519PrivateKey, install: str = "",
               limit: int = 256 * 1024) -> bytes:
    raw = json.dumps(body, ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json", "X-Sign": _b64(sign_key.sign(_REQUEST_DOMAIN + raw)),
               "X-Install": install}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120, connect=15)) as session:
            async with session.post(f"{server}/bot/v1/{path}", data=raw, headers=headers,
                                    allow_redirects=False) as answer:
                chunks, size = [], 0
                async for chunk in answer.content.iter_chunked(64 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise PluginError(_NO_SITE)
                    chunks.append(chunk)
                data, status = b"".join(chunks), answer.status
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as error:
        raise PluginError(_NO_SITE) from error
    if status == 200:
        return data
    if status == 400:
        try:
            raise PluginError(str(json.loads(data)["error"])[:300])
        except (ValueError, KeyError, TypeError):
            pass
    raise PluginError(_NO_SITE)


def _state_body() -> dict[str, Any]:
    from bot import __version__

    return {"core": __version__, "api": PLATFORM_API,
            "plugins": {slug: entry.version for slug, entry in installer.sealed_entries().items()}}


async def activate(data: bytes, telegram_id: int, bot_id: int, bot_name: str) -> Report:
    try:
        loader = json.loads(data)
        if loader["type"] != "module-funpay-loader" or loader["v"] != 1:
            raise ValueError
        server, code = _server(loader["server"]), str(loader["code"])
    except (ValueError, KeyError, TypeError) as error:
        raise PluginError("Это не загрузчик. Скачайте его на сайте, в разделе «Мои плагины».") from error
    async with _work:
        seal, sign = X25519PrivateKey.generate(), Ed25519PrivateKey.generate()
        answer = await _ask(server, "activate", {
            **_state_body(), "plugins": {}, "code": code, "telegram_id": telegram_id, "bot_id": bot_id,
            "bot_name": bot_name, "seal_key": _b64(seal.public_key().public_bytes(*_RAW)),
            "sign_key": _b64(sign.public_key().public_bytes(*_RAW)),
        }, sign)
        lease = json.loads(answer)
        licence = {"server": server, "install": json.loads(base64.b64decode(lease["body"]))["install"],
                   "seal_key": _hide(seal.private_bytes_raw()), "sign_key": _hide(sign.private_bytes_raw()),
                   "lease": lease}
        _lease(licence)
        await asyncio.to_thread(_write, licence)
        if _open_line is not None:
            await _open_line.close()
        return await _fetch(licence, everything=True)


async def refresh() -> Report:
    async with _work:
        licence = _read()
        if licence is None:
            raise PluginError("Добавьте загрузчик с сайта.")
        sign = Ed25519PrivateKey.from_private_bytes(_show(licence["sign_key"]))
        answer = await _ask(licence["server"], "lease", _state_body(), sign, licence["install"])
        fresh = {**licence, "lease": json.loads(answer)}
        if _lease(fresh)["issued"] < _lease(licence)["issued"]:
            raise PluginError(_NO_SITE)
        await asyncio.to_thread(_write, fresh)
        return await _fetch(fresh, everything=False)


async def _fetch(licence: dict[str, Any], *, everything: bool) -> Report:
    report, ready = Report(), []
    sign = Ed25519PrivateKey.from_private_bytes(_show(licence["sign_key"]))
    entries, removed = installer.sealed_entries(), installer.removed_slugs()
    for slug, plugin in _lease(licence)["plugins"].items():
        version, entry = plugin["version"], entries.get(slug)
        if not everything and slug in removed:
            continue
        if version is None:
            if entry is None:
                report.preparing.append(plugin["name"])
            continue
        if entry is not None and entry.version == version and entry.install == licence["install"]:
            continue
        try:
            sealed = await _ask(licence["server"], "plugin", {"slug": slug, "version": version}, sign,
                                licence["install"], limit=plugin_package.MAX_PACKAGE_SIZE + 1024)
            opened = await asyncio.to_thread(_open, sealed, licence, slug, version)
            await asyncio.to_thread(plugin_package.read_files, opened)
        except PluginError as error:
            logger.warning("Plugin %s %s was not installed: %s", slug, version, error)
            report.failed.append((plugin["name"], str(error)))
            continue
        ready.append(installer.SealedPlugin(opened.manifest, sealed, licence["install"]))
        report.installed.append((plugin["name"], version, entry is not None))
    if ready:
        await asyncio.to_thread(installer.install_sealed, ready)
    return report


async def _line(session: aiohttp.ClientSession, licence: dict[str, Any] | None, news: asyncio.Event) -> None:
    global _open_line
    from bot import __version__
    from bot.config import config

    if licence is None:
        body = {"core": __version__, **({"owner": config.ADMIN_IDS[0]} if config.ADMIN_IDS else {})}
        server, hello = _server(core_update.site()), {"body": json.dumps(body)}
    else:
        sign = Ed25519PrivateKey.from_private_bytes(_show(licence["sign_key"]))
        raw = json.dumps({"install": licence["install"], "mark": _lease(licence).get("mark", ""), "core": __version__})
        server, hello = licence["server"], {"body": raw, "sign": _b64(sign.sign(_REQUEST_DOMAIN + raw.encode()))}
    async with session.ws_connect(f"{server}/bot/v1/line", heartbeat=LINE_PING_SECONDS, max_msg_size=4096) as line:
        _open_line = line
        try:
            await line.send_json(hello)
            async for message in line:
                if message.type != aiohttp.WSMsgType.TEXT:
                    break
                if message.data == "now":
                    news.set()
                elif message.data == "later":
                    asyncio.get_running_loop().call_later(secrets.randbelow(LATER_SECONDS), news.set)
                elif message.data == "core":
                    core_update.news()
        finally:
            _open_line = None


async def listen(news: asyncio.Event) -> None:
    pause = 5
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, connect=15)) as session:
        while True:
            started = time.monotonic()
            try:
                licence = _read()
                if licence is not None and not _lease(licence)["expires"]:
                    licence = None
                if licence is None and not core_update.site():
                    await asyncio.sleep(CHECK_SECONDS)
                    continue
                await _line(session, licence, news)
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as error:
                logger.info("The line to the site is closed: %s", type(error).__name__)
            except Exception:
                logger.exception("The line to the site failed")
            pause = 5 if time.monotonic() - started > 60 else min(pause * 2, 300)
            await asyncio.sleep(pause + secrets.randbelow(pause))


def _changed(known: dict[str, str | None]) -> dict[str, str | None]:
    result = {}
    for slug in installer.sealed_entries():
        reason = problem(slug)
        if slug in known and (known[slug] is None) != (reason is None):
            result[slug] = reason
        known[slug] = reason
    return result


async def _tell(bot, text: str) -> None:
    licence = _read()
    if licence is None:
        return
    try:
        await bot.send_message(_lease(licence)["telegram_id"], text)
    except Exception as error:
        logger.warning("The owner did not get the message: %s", type(error).__name__)


async def _take_hosted_loader(bot) -> bool:
    from bot.config import config

    root = core_update.home()
    file = root / "data" / HOSTED_LOADER if root else None
    if file is None or not file.exists() or not config.ADMIN_IDS:
        return True
    me = await bot.me()
    try:
        report = await activate(file.read_bytes(), config.ADMIN_IDS[0], me.id, me.username or "")
    except PluginError as error:
        logger.warning("The loader of the hosting was not added: %s", error)
        if str(error) == _NO_SITE:
            return False
    else:
        logger.info("The loader of the hosting was added")
        await _tell_installed(bot, report)
    file.unlink(missing_ok=True)
    return True


async def _tell_installed(bot, report: Report) -> None:
    rows = "\n".join(f"🧩 {html.escape(name)} {version}" for name, version, update in report.installed if not update)
    if rows:
        await _tell(bot, f"✅ <b>Плагины установлены</b>\n\n{rows}\n\nБот перезапускается, это займёт до минуты.")


async def _renew(bot, warned: list[bool]) -> int:
    pause, report = RENEW_SECONDS, Report()
    try:
        report = await refresh()
        warned.clear()
    except PluginError as error:
        logger.warning("The licence was not renewed: %s", error)
        pause = RETRY_SECONDS
        licence = _read()
        left = _lease(licence)["expires"] - time.time() if licence else 0
        if 0 < left < WARN_SECONDS and not warned:
            warned.append(True)
            await _tell(bot, "⚠️ <b>Нет связи с сайтом</b>\n\n"
                             f"Плагины остановятся через {max(1, round(left / 3600))} ч, если связь не появится.\n"
                             "Проверьте интернет на сервере.")
    await _tell_installed(bot, report)
    return RETRY_SECONDS if report.failed else pause


async def _apply(bot, known: dict[str, str | None]) -> None:
    changed = _changed(known)
    names = {plugin.slug: plugin.name for plugin in installer.installed()}
    for slug, reason in changed.items():
        name = html.escape(names.get(slug, slug))
        await _tell(bot, f"❌ <b>{name} остановлен</b>\n\n{html.escape(reason)}" if reason else
                    f"✅ <b>{name} снова работает</b>")
    if changed:
        await asyncio.to_thread(installer.request_restart)


async def run(bot) -> None:
    from plugin_platform import registry

    news = asyncio.Event()
    line = asyncio.create_task(listen(news))
    try:
        await _loop(bot, dict(registry.licence_problems()), news)
    finally:
        line.cancel()


async def _loop(bot, known: dict[str, str | None], news: asyncio.Event) -> None:
    warned: list[bool] = []
    next_talk, hosted = 0.0, False
    await asyncio.sleep(5)
    while True:
        try:
            if not hosted:
                hosted = await _take_hosted_loader(bot)
            if news.is_set():
                news.clear()
                next_talk = 0.0
            if connected():
                if time.monotonic() >= next_talk:
                    next_talk = time.monotonic() + RETRY_SECONDS
                    pause = await _renew(bot, warned)
                    next_talk = time.monotonic() + pause + secrets.randbelow(pause // 10)
                await _apply(bot, known)
        except Exception:
            logger.exception("Licence check failed")
        try:
            await asyncio.wait_for(news.wait(), CHECK_SECONDS)
        except asyncio.TimeoutError:
            pass
