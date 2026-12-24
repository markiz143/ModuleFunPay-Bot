import asyncio
from types import SimpleNamespace

import pytest

from telegram.handlers.settings import sales_orders


@pytest.mark.asyncio
async def test_active_order_count_cache_miss_does_not_block_menu(monkeypatch):
    started = asyncio.Event()

    async def no_redis():
        return None

    async def refresh(_account, account_id):
        assert account_id == 77
        started.set()

    monkeypatch.setattr("services.redis_client.get_redis_async", no_redis)
    monkeypatch.setattr(sales_orders, "_refresh_active_orders_count", refresh)
    sales_orders._active_orders_count_local_cache.clear()
    sales_orders._active_orders_count_refresh_tasks.clear()

    count = await sales_orders._get_active_orders_count_cached(
        SimpleNamespace(id=77),
        77,
    )

    assert count == 0
    await asyncio.wait_for(started.wait(), timeout=0.2)
    await asyncio.gather(
        *sales_orders._active_orders_count_refresh_tasks.values(),
        return_exceptions=True,
    )
    sales_orders._active_orders_count_refresh_tasks.clear()
