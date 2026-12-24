from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, text

from database.models import AccountSettings, AutoRefundLog, PendingAutoRefund
from workers import auto_refund


def _session_provider(factory):
    @asynccontextmanager
    async def provider():
        async with factory() as session:
            yield session

    return provider


@asynccontextmanager
async def _acquired_lock(*_args, **_kwargs):
    yield True


async def _prepare_refund(
    async_session,
    *,
    enabled: bool = True,
    attempt_count: int = 0,
):
    async with async_session() as session:
        await session.execute(
            text(
                "INSERT INTO funpay_accounts "
                "(id, user_id, username, golden_key_encrypted, "
                "proxy_encrypted, status) "
                "VALUES (1, 100, 'seller', 'key', NULL, 'ACTIVE')"
            )
        )
        session.add(
            AccountSettings(
                account_id=1,
                auto_refund_enabled=enabled,
                auto_refund_stars_threshold=3,
                auto_refund_max_amount=1000,
            )
        )
        session.add(
            PendingAutoRefund(
                account_id=1,
                user_id=100,
                order_id="ORDER-1",
                buyer="buyer",
                stars=1,
                amount=100,
                lot_name="Test lot",
                scheduled_at=datetime.now(timezone.utc) - timedelta(seconds=1),
                status="pending",
                attempt_count=attempt_count,
            )
        )
        await session.commit()


def _patch_refund_runtime(monkeypatch, async_session, async_account):
    monkeypatch.setattr(
        auto_refund,
        "get_session",
        _session_provider(async_session),
    )
    monkeypatch.setattr(auto_refund, "redis_lock_async", _acquired_lock)
    monkeypatch.setattr(
        auto_refund,
        "get_encryption_service",
        lambda: SimpleNamespace(decrypt=lambda value: value),
    )
    monkeypatch.setattr(
        auto_refund,
        "Account",
        lambda *_args, **_kwargs: SimpleNamespace(),
    )
    monkeypatch.setattr(
        auto_refund,
        "AsyncAccount",
        lambda _account: async_account,
    )


@pytest.mark.asyncio
async def test_uncertain_refund_result_is_not_retried_and_is_sanitized(
    async_session,
    monkeypatch,
):
    await _prepare_refund(async_session)
    async_account = SimpleNamespace(
        get=AsyncMock(),
        get_order_details=AsyncMock(return_value={"status": "paid"}),
        refund=AsyncMock(side_effect=RuntimeError("secret network details")),
    )
    _patch_refund_runtime(monkeypatch, async_session, async_account)
    manager = SimpleNamespace(bot=None)

    await auto_refund._process_pending_refunds(manager)
    await auto_refund._process_pending_refunds(manager)

    async_account.refund.assert_awaited_once_with("ORDER-1")
    async with async_session() as session:
        item = (
            await session.execute(select(PendingAutoRefund))
        ).scalar_one()
        log = (
            await session.execute(select(AutoRefundLog))
        ).scalar_one()

    assert item.status == "unknown"
    assert item.last_error == "Результат возврата требует ручной проверки."
    assert log.error_message == "Результат возврата требует ручной проверки."
    assert "secret network details" not in log.error_message


@pytest.mark.asyncio
async def test_changed_refund_settings_are_rechecked_before_execution(
    async_session,
    monkeypatch,
):
    await _prepare_refund(async_session, enabled=False)
    async_account = SimpleNamespace(
        get=AsyncMock(),
        get_order_details=AsyncMock(),
        refund=AsyncMock(),
    )
    _patch_refund_runtime(monkeypatch, async_session, async_account)

    await auto_refund._process_pending_refunds(SimpleNamespace(bot=None))

    async_account.get.assert_not_awaited()
    async_account.refund.assert_not_awaited()
    async with async_session() as session:
        item = (
            await session.execute(select(PendingAutoRefund))
        ).scalar_one()
    assert item.status == "cancelled"


def test_refund_preflight_retries_are_bounded():
    item = SimpleNamespace(
        attempt_count=0,
        last_error=None,
        status="pending",
        scheduled_at=None,
    )

    for _ in range(auto_refund.MAX_RETRY_ATTEMPTS):
        auto_refund._schedule_retry(item, "Временная ошибка.")

    assert item.attempt_count == auto_refund.MAX_RETRY_ATTEMPTS
    assert item.status == "failed"
    assert item.last_error == "Временная ошибка."
