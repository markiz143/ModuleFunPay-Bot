from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

logger = logging.getLogger(__name__)


def _env_float(name: str, default: float, minimum: float, maximum: float) -> float:
    try:
        value = float(os.getenv(name, "") or default)
    except ValueError:
        value = default
    return max(minimum, min(maximum, value))


def keepalive_seconds() -> float:
    return _env_float("TELEGRAM_KEEPALIVE_SEC", 120.0, 15.0, 600.0)


def keepwarm_interval() -> float:
    return _env_float("TELEGRAM_KEEPWARM_SEC", 20.0, 0.0, 600.0)


def keepwarm_connections() -> int:
    return int(_env_float("TELEGRAM_KEEPWARM_CONNECTIONS", 2, 1, 6))


def configure_session_keepalive(session: Any) -> bool:
    init = getattr(session, "_connector_init", None)
    if not isinstance(init, dict):
        return False
    init["keepalive_timeout"] = keepalive_seconds()
    return True


async def keep_telegram_connections_warm(bot: Any) -> None:
    interval = keepwarm_interval()
    if interval <= 0:
        return
    connections = keepwarm_connections()
    logger.info(
        "Telegram keep-warm: %d connection(s) every %.0f s, keepalive %.0f s",
        connections, interval, keepalive_seconds(),
    )
    failures = 0
    while True:
        await asyncio.sleep(interval)
        # Не wait_for: он может проглотить отмену, и цикл не остановится.
        pings = asyncio.ensure_future(
            asyncio.gather(*(bot.get_me() for _ in range(connections)))
        )
        try:
            done, _pending = await asyncio.wait({pings}, timeout=max(10.0, interval))
            if not done:
                raise TimeoutError("Telegram keep-warm ping timed out")
            pings.result()
            failures = 0
        except asyncio.CancelledError:
            raise
        except Exception as error:
            failures += 1
            if failures in (1, 10) or failures % 100 == 0:
                logger.warning(
                    "Telegram keep-warm ping failed (%d in a row): %s",
                    failures, type(error).__name__,
                )
        finally:
            if not pings.done():
                pings.cancel()
