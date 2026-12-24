from __future__ import annotations

import asyncio
import functools
import logging
from typing import Any, TYPE_CHECKING

from services.rate_limiter import wait_for

if TYPE_CHECKING:
    from funpay_api.account import Account

logger = logging.getLogger("funpay_api.async")


_RATE_PER_SEC = 1.0
_RATE_BURST = 60
_RATE_MAX_WAIT = 30.0

_NON_HTTP_METHODS = frozenset({
    "_default_user_agent",
    "_create_session",
    "_build_cookies",
    "_parse_funpay_date",
    "_parse_order_item",
    "_build_subcategory_map",
    "_find_field_label",
})


class AsyncAccount:
    __slots__ = ("_sync",)

    def __init__(self, sync_account: "Account"):
        self._sync = sync_account

    @property
    def sync(self) -> "Account":
        return self._sync

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._sync, name)

        if not callable(attr):
            return attr

        if name.startswith("_") or name in _NON_HTTP_METHODS:
            @functools.wraps(attr)
            async def _plain(*args, **kwargs):
                return await asyncio.to_thread(attr, *args, **kwargs)

            return _plain

        account_id = self._sync.id

        @functools.wraps(attr)
        async def _wrapped(*args, **kwargs):
            if account_id is not None:
                bucket = f"funpay:{account_id}"
                ok = await asyncio.to_thread(
                    wait_for,
                    bucket,
                    _RATE_PER_SEC,
                    _RATE_BURST,
                    1.0,
                    _RATE_MAX_WAIT,
                )
                if not ok:
                    logger.warning(
                        f"[{account_id}] rate-limit timeout on {name}, proceeding anyway"
                    )
            return await asyncio.to_thread(attr, *args, **kwargs)

        return _wrapped

    def __repr__(self) -> str:
        return f"<AsyncAccount id={self._sync.id} username={self._sync.username!r}>"
