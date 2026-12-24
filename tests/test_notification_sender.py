import asyncio

import pytest

from workers import notification_sender


@pytest.mark.asyncio
async def test_send_notification_schedules_inside_running_loop(monkeypatch):
    sent = asyncio.Event()

    async def fake_send_notification_async(*args, **kwargs):
        sent.set()

    monkeypatch.setattr(
        notification_sender,
        "send_notification_async",
        fake_send_notification_async,
    )

    task = notification_sender.send_notification(
        bot=object(),
        user_id=1,
        account_id=2,
        event_type="ark_expiring",
        text_detailed="detailed",
        text_brief="brief",
    )

    assert isinstance(task, asyncio.Task)
    await task
    assert sent.is_set()
