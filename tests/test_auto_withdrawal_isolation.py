from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from funpay_api.account import Account as FPAccount
from workers import auto_withdrawal
from workers.auto_withdrawal import _build_withdrawal_account


def test_withdrawal_account_has_an_independent_session_and_runner_lock():
    source = FPAccount(
        golden_key="test-golden-key",
        user_agent="test-agent",
        requests_timeout=17,
        proxy={"http": "http://127.0.0.1:8080", "https": "http://127.0.0.1:8080"},
    )

    isolated = _build_withdrawal_account(source)
    try:
        assert isolated is not source
        assert isolated._session is not source._session
        assert isolated._runner_request_lock is not source._runner_request_lock
        assert isolated.golden_key == source.golden_key
        assert isolated.user_agent == source.user_agent
        assert isolated.requests_timeout == source.requests_timeout
        assert isolated.proxy == source.proxy
    finally:
        isolated._session.close()
        source._session.close()


def test_on_amount_key_does_not_collide_when_the_same_balance_recurs(monkeypatch):
    moments = iter(
        [
            datetime(2026, 8, 9, 12, 0, tzinfo=timezone.utc),
            datetime(2026, 8, 17, 12, 0, tzinfo=timezone.utc),
        ]
    )

    class SequenceDateTime:
        @classmethod
        def now(cls, tz=None):
            value = next(moments)
            return value.astimezone(tz) if tz else value.replace(tzinfo=None)

    monkeypatch.setattr(auto_withdrawal, "datetime", SequenceDateTime)
    first = auto_withdrawal._withdrawal_operation_key(2, "on_amount", "sbp", 567, 567, 3)
    second = auto_withdrawal._withdrawal_operation_key(2, "on_amount", "sbp", 567, 567, 3)

    assert first != second


@pytest.mark.asyncio
async def test_completed_withdrawal_gets_local_id_when_funpay_omits_it(monkeypatch):
    completed = {}
    monkeypatch.setattr(
        auto_withdrawal,
        "_finish_withdrawal_operation",
        lambda log_id, status, **fields: completed.update(
            {"log_id": log_id, "status": status, **fields}
        ),
    )
    monkeypatch.setattr(auto_withdrawal, "_send_success_notification", lambda *a, **k: None)
    account = SimpleNamespace(withdraw=AsyncMock(return_value={"amount": 97.0}))

    await auto_withdrawal._perform_reserved_withdrawal(
        bot=object(),
        account_id=7,
        fp_account=SimpleNamespace(username="seller"),
        aacc=account,
        user_id=9,
        amount=100.0,
        method="card",
        address="0000",
        method_display="Карта",
        bank_id=None,
        operation_key="operation-key",
        withdrawal_log_id=321,
    )

    assert completed["status"] == "completed"
    assert completed["withdrawal_id"] == "local-321"
