import asyncio
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock

import pytest

from telegram.handlers.settings import notifications
from workers import notification_sender


@pytest.mark.asyncio
async def test_notification_queue_waits_instead_of_dropping_on_overload(
    monkeypatch,
):
    queue = asyncio.Queue(maxsize=1)
    await queue.put(("existing",))
    monkeypatch.setattr(
        notification_sender,
        "_get_delivery_queue",
        lambda: queue,
    )
    monkeypatch.setattr(
        notification_sender,
        "_should_send",
        lambda *_args: (True, "detailed", None),
    )

    send_task = asyncio.create_task(
        notification_sender.send_notification_async(
            SimpleNamespace(),
            100,
            1,
            "new_order",
            "detailed",
            "brief",
        )
    )
    await asyncio.sleep(0)
    assert send_task.done() is False

    assert await queue.get() == ("existing",)
    await send_task
    queued = await queue.get()
    assert queued[1:3] == (100, "detailed")


@pytest.mark.asyncio
async def test_enable_all_notifications_is_one_atomic_settings_update(
    monkeypatch,
):
    update = AsyncMock()
    refresh = AsyncMock()
    replacement = SimpleNamespace()
    callback = SimpleNamespace(
        data="set_ntf:all_on:1",
        model_copy=MagicMock(return_value=replacement),
    )
    monkeypatch.setattr(
        notifications.SettingsService,
        "update_settings",
        update,
    )
    monkeypatch.setattr(
        notifications,
        "_show_notifications_menu",
        refresh,
    )

    await notifications._set_all(
        callback,
        SimpleNamespace(),
        True,
    )

    update.assert_awaited_once_with(
        1,
        {
            field: True
            for field, _label, _emoji in notifications.NOTIFICATION_TYPES
        },
    )
    refresh.assert_awaited_once_with(replacement, ANY)


@pytest.mark.asyncio
async def test_dnd_cannot_start_with_equal_start_and_end(monkeypatch):
    toggle = AsyncMock()
    callback = SimpleNamespace(
        data="set_ntf:dnd_toggle:1",
        from_user=SimpleNamespace(id=100),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    monkeypatch.setattr(
        notifications.SettingsService,
        "get_or_create_settings",
        AsyncMock(
            return_value=SimpleNamespace(
                dnd_enabled=False,
                dnd_start="23:00",
                dnd_end="23:00",
            )
        ),
    )
    monkeypatch.setattr(
        notifications.SettingsService,
        "toggle_setting",
        toggle,
    )

    await notifications._toggle_dnd(callback, SimpleNamespace())

    toggle.assert_not_awaited()
    text = callback.message.edit_text.await_args.args[0]
    assert "Начало и конец периода не могут совпадать" in text
