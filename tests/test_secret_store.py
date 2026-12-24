from contextlib import asynccontextmanager
from types import SimpleNamespace

from cryptography.fernet import Fernet
import pytest

from services import account_service as account_service_module
from services import encryption_service as encryption_service_module
from services.encryption_service import EncryptionService
from services.secret_store import (
    EncryptedFileSecretStore,
    SECRET_REF_PREFIX,
    SecretStoreError,
)


def _store(tmp_path):
    return EncryptedFileSecretStore(
        root=tmp_path / "vault",
        master_key=Fernet.generate_key(),
    )


def test_secret_store_keeps_plaintext_out_of_reference_and_file(tmp_path):
    store = _store(tmp_path)
    secret = "golden-key-that-must-not-leak"

    reference = store.put(secret)

    assert reference.startswith(SECRET_REF_PREFIX)
    assert secret not in reference
    assert store.get(reference) == secret
    assert secret.encode() not in next((tmp_path / "vault" / "secrets").iterdir()).read_bytes()


def test_secret_store_deletes_and_rejects_invalid_references(tmp_path):
    store = _store(tmp_path)
    reference = store.put("secret")

    store.delete(reference)

    with pytest.raises(SecretStoreError, match="не найден"):
        store.get(reference)
    with pytest.raises(SecretStoreError, match="идентификатор"):
        store.get(f"{SECRET_REF_PREFIX}../escape")


def test_encryption_service_resolves_secret_references_and_legacy_ciphertext(
    tmp_path,
    monkeypatch,
):
    store = _store(tmp_path)
    monkeypatch.setattr(encryption_service_module, "get_secret_store", lambda: store)
    service = EncryptionService()

    reference = service.store_secret("account-secret")
    legacy_ciphertext = service.encrypt("legacy-value")

    assert service.decrypt(reference) == "account-secret"
    assert service.decrypt(legacy_ciphertext) == "legacy-value"


@pytest.mark.asyncio
async def test_legacy_account_keys_are_migrated_to_secret_references(tmp_path, monkeypatch):
    store = _store(tmp_path)
    monkeypatch.setattr(encryption_service_module, "get_secret_store", lambda: store)
    service = EncryptionService()
    account = SimpleNamespace(golden_key_encrypted=service.encrypt("legacy-golden-key"))

    class Result:
        @staticmethod
        def scalars():
            return [account]

    class Session:
        @staticmethod
        async def execute(_query):
            return Result()

    @asynccontextmanager
    async def fake_session():
        yield Session()

    monkeypatch.setattr(account_service_module, "get_session", fake_session)
    monkeypatch.setattr(account_service_module, "get_encryption_service", lambda: service)

    migrated = await account_service_module.migrate_golden_keys_to_secret_store()

    assert migrated == 1
    assert account.golden_key_encrypted.startswith(SECRET_REF_PREFIX)
    assert service.decrypt(account.golden_key_encrypted) == "legacy-golden-key"


@pytest.mark.asyncio
async def test_broken_legacy_key_does_not_block_other_account_migration(
    tmp_path,
    monkeypatch,
):
    store = _store(tmp_path)
    monkeypatch.setattr(encryption_service_module, "get_secret_store", lambda: store)
    service = EncryptionService()
    broken = SimpleNamespace(id=1, golden_key_encrypted="broken")
    healthy = SimpleNamespace(id=2, golden_key_encrypted=service.encrypt("healthy-key"))

    class Result:
        @staticmethod
        def scalars():
            return [broken, healthy]

    class Session:
        @staticmethod
        async def execute(_query):
            return Result()

    @asynccontextmanager
    async def fake_session():
        yield Session()

    monkeypatch.setattr(account_service_module, "get_session", fake_session)
    monkeypatch.setattr(account_service_module, "get_encryption_service", lambda: service)

    migrated = await account_service_module.migrate_golden_keys_to_secret_store()

    assert migrated == 1
    assert broken.golden_key_encrypted == "broken"
    assert service.decrypt(healthy.golden_key_encrypted) == "healthy-key"
