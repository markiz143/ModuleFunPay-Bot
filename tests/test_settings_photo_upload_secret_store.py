from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import funpay_api.account as funpay_account
import services.encryption_service as encryption_module
from telegram.handlers.settings import messages_chat, sales_orders

REF_KEY = "secret-store:ref-golden"
REF_PROXY = "secret-store:ref-proxy"


class FakeEncryption:
    def decrypt(self, value):
        return {REF_KEY: "real-golden-key", REF_PROXY: "user:pass@1.2.3.4:8000"}[value]


class FakeFunPayAccount:
    created = []

    def __init__(self, golden_key, proxy=None):
        self.golden_key, self.proxy = golden_key, proxy
        FakeFunPayAccount.created.append(self)

    def get(self):
        return self

    def upload_image(self, image, type_="chat"):
        assert type_ == "chat"
        return 777


@pytest.mark.parametrize("module", [messages_chat, sales_orders])
@pytest.mark.asyncio
async def test_photo_upload_works_for_keys_in_secret_store(monkeypatch, module):
    FakeFunPayAccount.created.clear()
    monkeypatch.setattr(encryption_module, "get_encryption_service", lambda: FakeEncryption())
    monkeypatch.setattr(funpay_account, "Account", FakeFunPayAccount)
    monkeypatch.setattr(funpay_account, "parse_proxy", lambda raw: {"https": raw})
    monkeypatch.setattr(module, "show_settings_message_loading", AsyncMock(return_value=(1, 2)), raising=False)
    account = SimpleNamespace(golden_key_encrypted=REF_KEY, proxy_encrypted=REF_PROXY)
    monkeypatch.setattr(module.AccountService, "get_account_by_id", AsyncMock(return_value=account))

    bot = SimpleNamespace(
        get_file=AsyncMock(return_value=SimpleNamespace(file_path="photos/1.jpg")),
        download_file=AsyncMock(return_value=b"jpeg-bytes"),
        delete_message=AsyncMock(),
    )
    message = SimpleNamespace(photo=[SimpleNamespace(file_id="tg-file-1")], chat=SimpleNamespace(id=5),
                              message_id=9, from_user=SimpleNamespace(id=5))

    image_id, telegram_file_id = await module._upload_photo_to_funpay(message, bot, 3, 5)

    assert (image_id, telegram_file_id) == (777, "tg-file-1")
    assert FakeFunPayAccount.created[0].golden_key == "real-golden-key"
    assert FakeFunPayAccount.created[0].proxy == {"https": "user:pass@1.2.3.4:8000"}


def test_settings_handlers_no_longer_decrypt_with_raw_fernet():
    import inspect
    for module in (messages_chat, sales_orders):
        assert "Fernet(config.ENCRYPTION_KEY" not in inspect.getsource(module)
