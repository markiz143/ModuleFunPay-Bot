from __future__ import annotations

import json
import os
from pathlib import Path
import re
import threading
import uuid

from cryptography.fernet import Fernet, InvalidToken


SECRET_REF_PREFIX = "secret://funpay-golden-key/"
_SECRET_ID_RE = re.compile(r"^[0-9a-f]{32}$")


class SecretStoreError(ValueError):
    pass


class EncryptedFileSecretStore:
    def __init__(
        self,
        root: str | Path | None = None,
        master_key: str | bytes | None = None,
    ) -> None:
        project_root = Path(__file__).resolve().parents[1]
        configured_root = root or os.getenv("SECRET_STORE_PATH")
        self._root = Path(configured_root) if configured_root else project_root / "data" / "secret-store"
        if not self._root.is_absolute():
            self._root = project_root / self._root
        self._root = self._root.resolve()
        self._secrets_dir = self._root / "secrets"
        self._key_file = self._root / "master.key"
        self._lock = threading.RLock()

        self._secrets_dir.mkdir(parents=True, exist_ok=True)
        self._restrict_permissions(self._root, 0o700)
        self._restrict_permissions(self._secrets_dir, 0o700)

        key = master_key or os.getenv("SECRET_STORE_MASTER_KEY")
        if not key:
            key = self._load_or_create_local_key()
        if isinstance(key, str):
            key = key.encode("ascii")
        try:
            self._fernet = Fernet(key)
        except (TypeError, ValueError) as exc:
            raise SecretStoreError("Некорректный ключ защищённого хранилища") from exc

    @staticmethod
    def is_reference(value: str | None) -> bool:
        return bool(value and value.startswith(SECRET_REF_PREFIX))

    def put(self, value: str) -> str:
        if not value:
            raise SecretStoreError("Нельзя сохранить пустой секрет")

        secret_id = uuid.uuid4().hex
        payload = json.dumps(
            {"id": secret_id, "type": "funpay-golden-key", "value": value},
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode("utf-8")
        encrypted = self._fernet.encrypt(payload)
        destination = self._path_for_id(secret_id)
        temporary = destination.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")

        with self._lock:
            try:
                with open(temporary, "xb") as stream:
                    stream.write(encrypted)
                    stream.flush()
                    os.fsync(stream.fileno())
                self._restrict_permissions(temporary, 0o600)
                os.replace(temporary, destination)
                self._restrict_permissions(destination, 0o600)
            finally:
                temporary.unlink(missing_ok=True)

        return f"{SECRET_REF_PREFIX}{secret_id}"

    def get(self, reference: str) -> str:
        secret_id = self._id_from_reference(reference)
        path = self._path_for_id(secret_id)
        try:
            encrypted = path.read_bytes()
            payload = json.loads(self._fernet.decrypt(encrypted).decode("utf-8"))
        except FileNotFoundError as exc:
            raise SecretStoreError("Секрет аккаунта не найден") from exc
        except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SecretStoreError("Секрет аккаунта повреждён или недоступен") from exc

        if payload.get("id") != secret_id or payload.get("type") != "funpay-golden-key":
            raise SecretStoreError("Секрет аккаунта не прошёл проверку целостности")
        value = payload.get("value")
        if not isinstance(value, str) or not value:
            raise SecretStoreError("Секрет аккаунта имеет неверный формат")
        return value

    def delete(self, reference: str | None) -> None:
        if not self.is_reference(reference):
            return
        secret_id = self._id_from_reference(reference or "")
        with self._lock:
            self._path_for_id(secret_id).unlink(missing_ok=True)

    def _load_or_create_local_key(self) -> bytes:
        try:
            key = self._key_file.read_bytes().strip()
            if key:
                return key
        except FileNotFoundError:
            pass

        key = Fernet.generate_key()
        try:
            descriptor = os.open(self._key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return self._key_file.read_bytes().strip()

        with os.fdopen(descriptor, "wb") as stream:
            stream.write(key)
            stream.flush()
            os.fsync(stream.fileno())
        self._restrict_permissions(self._key_file, 0o600)
        return key

    @staticmethod
    def _restrict_permissions(path: Path, mode: int) -> None:
        try:
            path.chmod(mode)
        except OSError:
            pass

    @staticmethod
    def _id_from_reference(reference: str) -> str:
        if not reference.startswith(SECRET_REF_PREFIX):
            raise SecretStoreError("Некорректная ссылка на секрет")
        secret_id = reference[len(SECRET_REF_PREFIX):]
        if not _SECRET_ID_RE.fullmatch(secret_id):
            raise SecretStoreError("Некорректный идентификатор секрета")
        return secret_id

    def _path_for_id(self, secret_id: str) -> Path:
        if not _SECRET_ID_RE.fullmatch(secret_id):
            raise SecretStoreError("Некорректный идентификатор секрета")
        return self._secrets_dir / f"{secret_id}.bin"


_secret_store: EncryptedFileSecretStore | None = None
_secret_store_lock = threading.Lock()


def get_secret_store() -> EncryptedFileSecretStore:
    global _secret_store
    if _secret_store is None:
        with _secret_store_lock:
            if _secret_store is None:
                _secret_store = EncryptedFileSecretStore()
    return _secret_store
