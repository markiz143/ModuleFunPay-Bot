from contextlib import asynccontextmanager

import pytest
from sqlalchemy import func, select, text

from database.models import AccountSettings, SettingsImportBackup
from services import settings_transfer
from services.settings_transfer import SettingsTransferError


def _session_provider(factory):
    @asynccontextmanager
    async def provider():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    return provider


def _payload(*, settings=None, collections=None, **extra):
    return {
        "format": settings_transfer.FORMAT_NAME,
        "version": settings_transfer.FORMAT_VERSION,
        "settings": settings or {},
        "collections": collections or {},
        "credentials_included": False,
        **extra,
    }


async def _insert_account(session, account_id: int = 1):
    await session.execute(
        text(
            "INSERT INTO funpay_accounts "
            "(id, user_id, username, golden_key_encrypted, "
            "proxy_encrypted, status) "
            "VALUES (:id, 100, 'seller', 'key', 'proxy', 'ACTIVE')"
        ),
        {"id": account_id},
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("timezone_offset", 999),
        ("auto_refund_stars_threshold", -5),
        ("auto_delivery_delay", -100),
        ("dnd_start", "99:99"),
        ("notification_format", "unsupported"),
    ],
)
def test_import_rejects_values_unavailable_in_the_interface(field, value):
    with pytest.raises(SettingsTransferError):
        settings_transfer.normalize_payload({field: value})


def test_import_rejects_unknown_sections_fields_and_lists():
    with pytest.raises(SettingsTransferError, match="неизвестный раздел"):
        settings_transfer.normalize_payload(
            _payload(
                settings={"notification_format": "brief"},
                unexpected_section={},
            )
        )

    with pytest.raises(SettingsTransferError, match="неизвестное поле"):
        settings_transfer.normalize_payload(
            _payload(settings={"unknown_setting": True})
        )

    with pytest.raises(SettingsTransferError, match="неизвестный список"):
        settings_transfer.normalize_payload(
            _payload(
                settings={"notification_format": "brief"},
                collections={"unknown_collection": []},
            )
        )


def test_import_rejects_oversized_file_before_json_parsing():
    content = b"{" + b"x" * settings_transfer.MAX_IMPORT_BYTES

    with pytest.raises(SettingsTransferError, match="больше 2 МБ"):
        settings_transfer.parse_import_bytes(content)


def test_import_limits_total_collection_rows():
    message_templates = [
        {"name": f"template-{index}", "text": "text", "is_active": True}
        for index in range(500)
    ]
    chat_commands = [
        {
            "command": f"!command-{index}",
            "response_text": "text",
            "is_active": True,
            "notify_on_use": False,
            "response_delay": 0,
        }
        for index in range(500)
    ]
    review_templates = [
        {"stars": 5, "template_text": "text", "is_active": True}
    ]

    with pytest.raises(SettingsTransferError, match="больше 1000"):
        settings_transfer.normalize_payload(
            _payload(
                settings={"notification_format": "brief"},
                collections={
                    "message_templates": message_templates,
                    "chat_commands": chat_commands,
                    "review_response_templates": review_templates,
                },
            )
        )


@pytest.mark.asyncio
async def test_import_rejects_enabled_feature_without_prerequisites(
    async_session,
    monkeypatch,
):
    async with async_session() as session:
        await _insert_account(session)
        session.add(
            AccountSettings(
                account_id=1,
                auto_withdrawal_enabled=False,
                withdrawal_method=None,
            )
        )
        await session.commit()

    monkeypatch.setattr(
        settings_transfer,
        "get_session",
        _session_provider(async_session),
    )

    with pytest.raises(SettingsTransferError, match="автовывод"):
        await settings_transfer.apply_import(
            1,
            _payload(settings={"auto_withdrawal_enabled": True}),
        )


@pytest.mark.asyncio
async def test_failed_import_rolls_back_settings_and_backup(
    async_session,
    monkeypatch,
):
    async with async_session() as session:
        await _insert_account(session)
        session.add(
            AccountSettings(
                account_id=1,
                notification_format="detailed",
            )
        )
        await session.commit()

    monkeypatch.setattr(
        settings_transfer,
        "get_session",
        _session_provider(async_session),
    )

    async def fail_after_mutation(session, account_id, _clean):
        settings = await session.scalar(
            select(AccountSettings).where(
                AccountSettings.account_id == account_id
            )
        )
        settings.notification_format = "brief"
        await session.flush()
        raise RuntimeError("simulated import failure")

    monkeypatch.setattr(
        settings_transfer,
        "_apply_clean_payload_in_session",
        fail_after_mutation,
    )

    with pytest.raises(RuntimeError, match="simulated import failure"):
        await settings_transfer.apply_import(
            1,
            _payload(settings={"notification_format": "brief"}),
        )

    async with async_session() as session:
        settings = await session.scalar(
            select(AccountSettings).where(
                AccountSettings.account_id == 1
            )
        )
        backup_count = await session.scalar(
            select(func.count(SettingsImportBackup.id)).where(
                SettingsImportBackup.account_id == 1
            )
        )

    assert settings.notification_format == "detailed"
    assert backup_count == 0
