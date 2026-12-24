import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


class Config:
    TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_PROXY_URL: str = os.getenv("TELEGRAM_PROXY_URL", "").strip()

    DATABASE_URL: str = os.getenv("DATABASE_URL", "postgresql://localhost:5432/salut_bot")

    REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")

    ENCRYPTION_KEY: str = os.getenv("ENCRYPTION_KEY", "")

    ADMIN_IDS: list[int] = [
        int(id.strip())
        for id in os.getenv("ADMIN_IDS", "").split(",")
        if id.strip().isdigit()
    ]

    DEBUG: bool = os.getenv("DEBUG", "false").lower() == "true"

    FUNPAY_BASE_URL: str = "https://funpay.com"
    REQUEST_TIMEOUT: int = 30

    SHARD_ID: int = int(os.getenv("SHARD_ID", "0"))
    TOTAL_SHARDS: int = int(os.getenv("TOTAL_SHARDS", "1"))

    BOT_ROLE: str = os.getenv("BOT_ROLE", "all").strip().lower() or "all"

    TIMING_ENABLED: bool = os.getenv("TIMING_ENABLED", "false").lower() == "true"

    SAFE_TEST_MODE: bool = os.getenv("SAFE_TEST_MODE", "false").lower() == "true"

    @classmethod
    def validate(cls) -> None:
        errors = []

        if not cls.TELEGRAM_BOT_TOKEN:
            errors.append("TELEGRAM_BOT_TOKEN не установлен")

        if not cls.DATABASE_URL:
            errors.append("DATABASE_URL не установлен")

        if not cls.ADMIN_IDS:
            errors.append("ADMIN_IDS не установлен: укажите свой Telegram ID, бот отвечает только ему")

        if not cls.ENCRYPTION_KEY:
            errors.append("ENCRYPTION_KEY не установлен")

        if cls.BOT_ROLE not in ("all", "ui", "worker"):
            errors.append(f"BOT_ROLE должен быть all, ui или worker (сейчас {cls.BOT_ROLE!r})")
        if cls.BOT_ROLE == "all" and cls.TOTAL_SHARDS > 1:
            errors.append("TOTAL_SHARDS > 1 требует BOT_ROLE=worker (+ один процесс BOT_ROLE=ui)")

        if cls.TOTAL_SHARDS < 1:
            errors.append(f"TOTAL_SHARDS должен быть >= 1 (сейчас {cls.TOTAL_SHARDS})")
        if not (0 <= cls.SHARD_ID < cls.TOTAL_SHARDS):
            errors.append(
                f"SHARD_ID={cls.SHARD_ID} вне диапазона [0, {cls.TOTAL_SHARDS - 1}]"
            )

        if errors:
            raise ValueError("Ошибки конфигурации:\n" + "\n".join(errors))


config = Config()
