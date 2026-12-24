from datetime import datetime, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from database.models import DeliveryLog
from services.settings_transfer import SettingsTransferError, normalize_payload
from services.timezone_defaults import (
    local_day_bounds_utc,
    timezone_for_settings,
)
from telegram.handlers.settings.sales_orders import (
    _apply_log_date_filter,
    _log_date_label,
)
from workers import auto_withdrawal


def test_local_day_bounds_follow_dst_transitions():
    new_york = ZoneInfo("America/New_York")

    spring_start, spring_end = local_day_bounds_utc(
        datetime(2026, 3, 8),
        new_york,
    )
    autumn_start, autumn_end = local_day_bounds_utc(
        datetime(2026, 11, 1),
        new_york,
    )

    assert (spring_end - spring_start).total_seconds() == 23 * 3600
    assert (autumn_end - autumn_start).total_seconds() == 25 * 3600


def test_account_timezone_prefers_iana_name_over_legacy_offset():
    settings = SimpleNamespace(
        timezone_name="America/New_York",
        timezone_offset=-5,
    )

    selected = timezone_for_settings(settings)

    assert datetime(2026, 7, 30, tzinfo=timezone.utc).astimezone(
        selected
    ).utcoffset().total_seconds() == -4 * 3600


def test_account_timezone_ignores_non_string_placeholder():
    settings = SimpleNamespace(
        timezone_name=object(),
        timezone_offset=3,
    )

    selected = timezone_for_settings(settings)

    assert datetime(2026, 7, 30, tzinfo=timezone.utc).astimezone(
        selected
    ).utcoffset().total_seconds() == 3 * 3600


def test_sales_log_filter_uses_account_local_midnight(sync_session):
    timestamps = (
        datetime(2026, 7, 29, 3, 59, tzinfo=timezone.utc),
        datetime(2026, 7, 29, 4, 0, tzinfo=timezone.utc),
        datetime(2026, 7, 30, 3, 59, tzinfo=timezone.utc),
        datetime(2026, 7, 30, 4, 0, tzinfo=timezone.utc),
    )
    with sync_session() as session:
        for index, created_at in enumerate(timestamps):
            session.add(
                DeliveryLog(
                    account_id=1,
                    order_id=f"TZ-{index}",
                    lot_name="Тест",
                    buyer="buyer",
                    created_at=created_at,
                )
            )
        session.commit()

        query = _apply_log_date_filter(
            select(DeliveryLog).order_by(DeliveryLog.created_at),
            DeliveryLog.created_at,
            datetime(2026, 7, 29),
            ZoneInfo("America/New_York"),
        )
        rows = session.execute(query).scalars().all()

    assert [row.order_id for row in rows] == ["TZ-1", "TZ-2"]


def test_log_date_labels_use_account_calendar_day():
    new_york = ZoneInfo("America/New_York")
    created_at = datetime(2026, 7, 30, 0, 30, tzinfo=timezone.utc)
    now = datetime(2026, 7, 30, 12, 0, tzinfo=timezone.utc)

    key, label = _log_date_label(created_at, new_york, now=now)

    assert key.isoformat() == "2026-07-29"
    assert label == "Вчера"


def test_legacy_import_infers_timezone_name_from_offset():
    normalized = normalize_payload({"timezone_offset": 2.0})

    assert normalized["settings"]["timezone_offset"] == 2.0
    assert normalized["settings"]["timezone_name"] == "Europe/Kyiv"


def test_import_rejects_mismatched_timezone_pair():
    with pytest.raises(
        SettingsTransferError,
        match="не соответствует",
    ):
        normalize_payload(
            {
                "timezone_offset": 3.0,
                "timezone_name": "America/New_York",
            }
        )


def test_withdrawal_operation_day_follows_mapped_dst_timezone(monkeypatch):
    fixed_now = datetime(2026, 7, 30, 4, 30, tzinfo=timezone.utc)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now.astimezone(tz)

    monkeypatch.setattr(auto_withdrawal, "datetime", FrozenDateTime)

    operation_key = auto_withdrawal._withdrawal_operation_key(
        account_id=7,
        schedule="daily",
        method="sbp",
        balance=1500.0,
        available=1000.0,
        timezone_offset=-5,
    )

    assert operation_key == "7:daily:2026-07-30:sbp"
