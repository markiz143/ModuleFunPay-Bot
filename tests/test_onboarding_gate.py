from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.onboarding_service import OnboardingService
from telegram.middlewares.onboarding_gate import OnboardingGateMiddleware


@pytest.mark.asyncio
async def test_gate_blocks_regular_updates_before_the_language_is_chosen(monkeypatch):
    monkeypatch.setattr(
        OnboardingService,
        "get_entry_stage",
        AsyncMock(return_value="language"),
    )
    middleware = OnboardingGateMiddleware()
    handler = AsyncMock()
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=100),
        data="plg:list",
        answer=AsyncMock(),
    )

    result = await middleware(handler, callback, {})

    assert result is None
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_gate_allows_onboarding_callbacks(monkeypatch):
    monkeypatch.setattr(
        OnboardingService,
        "get_entry_stage",
        AsyncMock(return_value="language"),
    )
    middleware = OnboardingGateMiddleware()
    handler = AsyncMock(return_value="handled")
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=100),
        data="onb:language:ru",
    )

    monkeypatch.setattr(
        "telegram.middlewares.onboarding_gate.CallbackQuery",
        type(callback),
    )
    result = await middleware(handler, callback, {})

    assert result == "handled"
    handler.assert_awaited_once_with(callback, {})


@pytest.mark.asyncio
async def test_gate_allows_all_updates_after_onboarding(monkeypatch):
    monkeypatch.setattr(
        OnboardingService,
        "get_entry_stage",
        AsyncMock(return_value="complete"),
    )
    middleware = OnboardingGateMiddleware()
    handler = AsyncMock(return_value="handled")
    event = SimpleNamespace(from_user=SimpleNamespace(id=100))

    result = await middleware(handler, event, {})

    assert result == "handled"


@pytest.mark.asyncio
async def test_gate_allows_media_without_text_after_onboarding(monkeypatch):
    monkeypatch.setattr(
        OnboardingService,
        "get_entry_stage",
        AsyncMock(return_value="complete"),
    )
    middleware = OnboardingGateMiddleware()
    handler = AsyncMock(return_value="handled")
    event = SimpleNamespace(
        from_user=SimpleNamespace(id=100),
        text=None,
        photo=[SimpleNamespace(file_id="photo-id")],
    )
    monkeypatch.setattr(
        "telegram.middlewares.onboarding_gate.Message",
        type(event),
    )

    result = await middleware(handler, event, {})

    assert result == "handled"
    handler.assert_awaited_once_with(event, {})


@pytest.mark.asyncio
async def test_gate_blocks_media_without_text_during_onboarding(monkeypatch):
    monkeypatch.setattr(
        OnboardingService,
        "get_entry_stage",
        AsyncMock(return_value="language"),
    )
    middleware = OnboardingGateMiddleware()
    handler = AsyncMock()
    event = SimpleNamespace(
        from_user=SimpleNamespace(id=100),
        text=None,
        document=SimpleNamespace(file_id="document-id"),
    )
    monkeypatch.setattr(
        "telegram.middlewares.onboarding_gate.Message",
        type(event),
    )

    result = await middleware(handler, event, {})

    assert result is None
    handler.assert_not_awaited()
