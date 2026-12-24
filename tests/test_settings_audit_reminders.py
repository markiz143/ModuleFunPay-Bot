from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
import threading

import pytest
from sqlalchemy import select

from database.models import AccountSettings, OrderReminderLog
from services.reminder_delivery import reserve_reminder
from workers import order_reminder


def _session_provider(factory):
    @asynccontextmanager
    async def provider():
        async with factory() as session:
            yield session

    return provider


@pytest.mark.asyncio
async def test_paid_order_loader_reads_every_page():
    first_page = [
        {"order_id": f"ORDER-{index}"}
        for index in range(100)
    ]
    second_page = [
        {"order_id": f"ORDER-{index}"}
        for index in range(100, 120)
    ]
    account = SimpleNamespace(
        get_sales=AsyncMock(
            side_effect=[first_page, second_page]
        )
    )

    orders = await order_reminder._get_all_paid_orders(
        account,
        threading.Event(),
    )

    assert len(orders) == 120
    assert account.get_sales.await_args_list[0].kwargs["start"] == 0
    assert account.get_sales.await_args_list[1].kwargs["start"] == 100


@pytest.mark.asyncio
async def test_timezone_aware_order_date_is_processed_once(
    async_session,
    monkeypatch,
):
    async with async_session() as session:
        session.add(
            AccountSettings(
                account_id=1,
                reminder_enabled=True,
                reminder_delay=60,
                reminder_template="Заказ $order_id",
                timezone_offset=3.0,
            )
        )
        await session.commit()

    order = {
        "order_id": "ORDER-1",
        "buyer": "buyer",
        "parsed_date": datetime.now(timezone.utc) - timedelta(hours=2),
    }
    async_account = SimpleNamespace(
        get_sales=AsyncMock(return_value=[order]),
        get_order_details=AsyncMock(return_value={"chat_id": 777}),
        send_message=AsyncMock(return_value={"success": True}),
    )
    stop_event = threading.Event()

    async def stop_after_iteration(_event, _seconds):
        stop_event.set()
        return True

    monkeypatch.setattr(
        order_reminder,
        "get_session",
        _session_provider(async_session),
    )
    monkeypatch.setattr(
        order_reminder,
        "AsyncAccount",
        lambda _account: async_account,
    )
    monkeypatch.setattr(
        order_reminder,
        "sleep_or_stop",
        stop_after_iteration,
    )
    monkeypatch.setattr(order_reminder.asyncio, "sleep", AsyncMock())

    await order_reminder.order_reminder_loop(
        SimpleNamespace(bot=None),
        1,
        SimpleNamespace(username="seller"),
        100,
        stop_event,
    )

    async_account.send_message.assert_awaited_once()
    async with async_session() as session:
        log = (
            await session.execute(
                select(OrderReminderLog).where(
                    OrderReminderLog.order_id == "ORDER-1"
                )
            )
        ).scalar_one()
    assert log.status == "success"


@pytest.mark.asyncio
async def test_uncertain_reminder_is_not_sent_again(
    async_session,
    monkeypatch,
):
    async with async_session() as session:
        session.add(
            AccountSettings(
                account_id=1,
                reminder_enabled=True,
                reminder_delay=0,
                reminder_template="Заказ $order_id",
                timezone_offset=3.0,
            )
        )
        await session.commit()

    order = {
        "order_id": "ORDER-1",
        "buyer": "buyer",
        "parsed_date": datetime.now(timezone.utc) - timedelta(hours=2),
    }
    async_account = SimpleNamespace(
        get_sales=AsyncMock(return_value=[order]),
        get_order_details=AsyncMock(return_value={"chat_id": 777}),
        send_message=AsyncMock(side_effect=RuntimeError("private network detail")),
    )
    stop_event = threading.Event()
    iterations = 0

    async def run_twice(_event, _seconds):
        nonlocal iterations
        iterations += 1
        if iterations >= 2:
            stop_event.set()
            return True
        return False

    monkeypatch.setattr(
        order_reminder,
        "get_session",
        _session_provider(async_session),
    )
    monkeypatch.setattr(
        order_reminder,
        "AsyncAccount",
        lambda _account: async_account,
    )
    monkeypatch.setattr(
        order_reminder,
        "sleep_or_stop",
        run_twice,
    )

    await order_reminder.order_reminder_loop(
        SimpleNamespace(bot=None),
        1,
        SimpleNamespace(username="seller"),
        100,
        stop_event,
    )

    async_account.send_message.assert_awaited_once()
    async with async_session() as session:
        log = (
            await session.execute(
                select(OrderReminderLog).where(
                    OrderReminderLog.order_id == "ORDER-1"
                )
            )
        ).scalar_one()
    assert log.status == "unknown"
    assert log.error_message == "Не удалось подтвердить результат отправки."


@pytest.mark.asyncio
async def test_successful_manual_reminder_blocks_automatic_duplicate(async_session):
    async with async_session() as session:
        session.add(OrderReminderLog(
            account_id=1,
            order_id="ORDER-MANUAL",
            buyer="buyer",
            reminder_type="manual",
            status="success",
        ))
        await session.commit()

    async with async_session() as session:
        reserved = await reserve_reminder(
            session,
            account_id=1,
            order_id="ORDER-MANUAL",
            buyer="buyer",
            reminder_type="auto",
        )

    assert reserved is None


@pytest.mark.asyncio
async def test_failed_reminder_can_be_retried_by_other_delivery_mode(async_session):
    async with async_session() as session:
        session.add(OrderReminderLog(
            account_id=1,
            order_id="ORDER-RETRY",
            buyer="buyer",
            reminder_type="manual",
            status="error",
        ))
        await session.commit()

    async with async_session() as session:
        reserved = await reserve_reminder(
            session,
            account_id=1,
            order_id="ORDER-RETRY",
            buyer="buyer",
            reminder_type="auto",
        )

    assert reserved is not None
    assert reserved.status == "pending"
    assert reserved.reminder_type == "auto"
