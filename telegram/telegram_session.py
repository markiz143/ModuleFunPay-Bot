from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
from typing import Any, cast

import aiohttp
from aiohttp import ClientError, ClientTimeout
from aiohttp.abc import AbstractResolver, ResolveResult
from aiohttp.resolver import DefaultResolver
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramNetworkError

logger = logging.getLogger("telegram.session")

TELEGRAM_HOST = "api.telegram.org"
DEFAULT_DIRECT_IPS = ("149.154.167.220",)
_REST_MIN_SEC = 60.0
_REST_MAX_SEC = 600.0


def direct_enabled() -> bool:
    return os.getenv("TELEGRAM_DIRECT", "1").strip().lower() not in ("0", "false", "no", "off")


def direct_ips() -> tuple[str, ...]:
    raw = os.getenv("TELEGRAM_DIRECT_IPS", "")
    ips = tuple(part.strip() for part in raw.split(",") if part.strip())
    return ips or DEFAULT_DIRECT_IPS


def direct_connect_timeout() -> float:
    try:
        value = float(os.getenv("TELEGRAM_DIRECT_CONNECT_SEC", "") or 3.0)
    except ValueError:
        value = 3.0
    return max(1.0, min(15.0, value))


class PinnedTelegramResolver(AbstractResolver):
    def __init__(self, ips: tuple[str, ...]):
        self._ips = ips
        self._default: AbstractResolver | None = None

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET,
    ) -> list[ResolveResult]:
        if host != TELEGRAM_HOST:
            if self._default is None:
                self._default = DefaultResolver()
            return await self._default.resolve(host, port, family)
        return [
            {
                "hostname": host,
                "host": ip,
                "port": port,
                "family": socket.AF_INET,
                "proto": 0,
                "flags": socket.AI_NUMERICHOST,
            }
            for ip in self._ips
        ]

    async def close(self) -> None:
        if self._default is not None:
            await self._default.close()


def _never_connected(error: BaseException | None) -> bool:
    return isinstance(error, (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError))


class DirectFirstSession(AiohttpSession):
    def __init__(self, proxy: Any, *, ips: tuple[str, ...] | None = None,
                 connect_timeout: float | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._connector_init["resolver"] = PinnedTelegramResolver(ips or direct_ips())
        self._connect_timeout = connect_timeout or direct_connect_timeout()
        self.fallback = AiohttpSession(proxy=proxy, **kwargs)
        self._rest_until = 0.0
        self._rest_sec = _REST_MIN_SEC
        self._direct_ok = 0
        self._via_proxy = 0

    @property
    def proxy(self):  # type: ignore[override]
        return self.fallback.proxy

    @proxy.setter
    def proxy(self, proxy) -> None:
        self.fallback.proxy = proxy

    def direct_available(self) -> bool:
        return time.monotonic() >= self._rest_until

    def _direct_failed(self, error: BaseException | None) -> None:
        self._rest_until = time.monotonic() + self._rest_sec
        logger.warning(
            "Telegram напрямую недоступен (%s): %.0f с работаем через прокси",
            type(error).__name__ if error else "?", self._rest_sec,
        )
        self._rest_sec = min(_REST_MAX_SEC, self._rest_sec * 2)

    def _direct_worked(self) -> None:
        self._direct_ok += 1
        if self._rest_sec != _REST_MIN_SEC:
            logger.info("Telegram снова доступен напрямую")
        self._rest_sec = _REST_MIN_SEC

    async def _direct_request(self, bot, method, timeout):
        session = await self.create_session()
        url = self.api.api_url(token=bot.token, method=method.__api_method__)
        form = self.build_form_data(bot=bot, method=method)
        total = self.timeout if timeout is None else timeout
        try:
            async with session.post(
                url,
                data=form,
                timeout=ClientTimeout(total=total, sock_connect=self._connect_timeout),
            ) as resp:
                raw_result = await resp.text()
        except asyncio.TimeoutError as e:
            raise TelegramNetworkError(method=method, message="Request timeout error") from e
        except ClientError as e:
            raise TelegramNetworkError(method=method, message=f"{type(e).__name__}: {e}") from e
        response = self.check_response(bot=bot, method=method, status_code=resp.status, content=raw_result)
        return response.result

    async def make_request(self, bot, method, timeout=None):  # type: ignore[override]
        if self.direct_available():
            try:
                result = await self._direct_request(bot, method, timeout)
            except TelegramNetworkError as error:
                if not _never_connected(error.__cause__):
                    raise
                self._direct_failed(error.__cause__)
            else:
                self._direct_worked()
                return result
        self._via_proxy += 1
        return await self.fallback.make_request(bot, method, timeout)

    async def stream_content(self, url, headers=None, timeout=30, chunk_size=65536, raise_for_status=True):  # type: ignore[override]
        source = super() if self.direct_available() else self.fallback
        async for chunk in cast(Any, source).stream_content(
            url, headers=headers, timeout=timeout, chunk_size=chunk_size, raise_for_status=raise_for_status,
        ):
            yield chunk

    async def close(self) -> None:
        await super().close()
        await self.fallback.close()


def make_telegram_session(proxy_url: str | None) -> AiohttpSession | None:
    if not proxy_url:
        return None
    if not direct_enabled():
        return AiohttpSession(proxy=proxy_url)
    logger.info("Telegram: напрямую (%s), прокси — запасной путь", ", ".join(direct_ips()))
    return DirectFirstSession(proxy_url)
