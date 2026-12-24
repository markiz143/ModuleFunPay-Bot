import redis.asyncio as aioredis

import pytest

from telegram import bot as telegram_bot


def test_settings_fsm_storage_expires_abandoned_input(monkeypatch):
    captured = {}

    class StopAfterStorage(RuntimeError):
        pass

    class FakeStorage:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    def stop_dispatcher(*, storage):
        captured["storage"] = storage
        raise StopAfterStorage

    monkeypatch.setattr(aioredis, "from_url", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(telegram_bot, "RedisStorage", FakeStorage)
    monkeypatch.setattr(telegram_bot, "Dispatcher", stop_dispatcher)

    with pytest.raises(StopAfterStorage):
        telegram_bot.create_dispatcher("redis://localhost/15")

    assert captured["state_ttl"] == 30 * 60
    assert captured["data_ttl"] == 30 * 60
    assert isinstance(captured["storage"], FakeStorage)
