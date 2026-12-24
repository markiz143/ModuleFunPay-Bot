from cryptography.fernet import Fernet, InvalidToken
from bot.config import config
from services.secret_store import get_secret_store


class EncryptionService:
    def __init__(self):
        if not config.ENCRYPTION_KEY:
            raise ValueError("ENCRYPTION_KEY не установлен в .env")
        self._fernet = Fernet(config.ENCRYPTION_KEY.encode())

    def encrypt(self, data: str) -> str:
        return self._fernet.encrypt(data.encode()).decode()

    def decrypt(self, encrypted_data: str) -> str:
        secret_store = get_secret_store()
        if secret_store.is_reference(encrypted_data):
            return secret_store.get(encrypted_data)

        try:
            return self._fernet.decrypt(encrypted_data.encode()).decode()
        except InvalidToken:
            raise ValueError("Не удалось расшифровать данные")

    def store_secret(self, data: str) -> str:
        return get_secret_store().put(data)

    def delete_secret(self, reference: str | None) -> None:
        get_secret_store().delete(reference)

    @staticmethod
    def is_secret_reference(value: str | None) -> bool:
        return get_secret_store().is_reference(value)

    @staticmethod
    def generate_key() -> str:
        return Fernet.generate_key().decode()


encryption_service: EncryptionService | None = None


def get_encryption_service() -> EncryptionService:
    global encryption_service
    if encryption_service is None:
        encryption_service = EncryptionService()
    return encryption_service
