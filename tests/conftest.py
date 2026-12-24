import asyncio
import importlib.util
import os
import sys
from unittest.mock import MagicMock, patch

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

os.environ["SALUT_TEST_MODE"] = "1"


@event.listens_for(Engine, "connect")
def _fast_disk(connection, _record):
    if "sqlite" not in type(connection).__module__:
        return
    cursor = connection.cursor()
    cursor.execute("PRAGMA synchronous=OFF")
    cursor.execute("PRAGMA journal_mode=MEMORY")
    cursor.close()


_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["PLUGIN_SOURCE_DIR"] = os.path.join(_ROOT, "plugin_sources")
os.environ["PLUGINS_DIR"] = os.path.join(_ROOT, "tests", "_no_installed_plugins")

TEST_ENCRYPTION_KEY = Fernet.generate_key().decode()

mock_config = MagicMock()
mock_config.DATABASE_URL = "sqlite:///:memory:"
mock_config.ENCRYPTION_KEY = TEST_ENCRYPTION_KEY
mock_config.DEBUG = False
mock_config.TELEGRAM_BOT_TOKEN = "test_token"
mock_config.ADMIN_IDS = []
mock_config.TESTING = True
mock_config.BOT_ROLE = "all"
mock_config.SHARD_ID = 0
mock_config.TOTAL_SHARDS = 1

sys.modules["bot.config"] = MagicMock(config=mock_config)

from database.models import Base
from plugin_platform import registry as _plugin_registry

_plugin_registry.plugins()
assert not _plugin_registry.load_errors()


@pytest.fixture(scope="session")
def event_loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture
async def async_engine():
    engine = create_async_engine("sqlite+aiosqlite://", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest_asyncio.fixture
async def async_session(async_engine):
    factory = async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)
    return factory


@pytest.fixture
def sync_engine():
    engine = create_engine("sqlite://", echo=False)
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def sync_session(sync_engine):
    factory = sessionmaker(bind=sync_engine)
    return factory


@pytest.fixture
def patch_sync_session(sync_session):
    from contextlib import contextmanager

    @contextmanager
    def _fake_get_session_sync():
        session = sync_session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    return patch(
        "workers.event_handlers.get_session_sync",
        _fake_get_session_sync,
    )


@pytest.fixture
def encryption():
    fernet = Fernet(TEST_ENCRYPTION_KEY.encode())

    class TestEncryption:
        def encrypt(self, data: str) -> str:
            return fernet.encrypt(data.encode()).decode()

        def decrypt(self, encrypted_data: str) -> str:
            return fernet.decrypt(encrypted_data.encode()).decode()

    return TestEncryption()


@pytest.fixture
def mock_fp_account():
    account = MagicMock()
    account.username = "TestSeller"
    account.send_review = MagicMock(return_value="<div>ok</div>")
    account.send_message = MagicMock(return_value={"success": True})
    account.get_order_details = MagicMock(return_value={
        "order_id": "ORD123",
        "status": "closed",
        "buyer": "TestBuyer",
        "review_stars": 5,
        "quantity": 1,
        "seller_amount": 100.0,
        "lot_name": "Test Lot",
    })
    account.get_lots = MagicMock(return_value=[])
    account.set_lot_active = MagicMock()
    return account


@pytest.fixture
def mock_bot():
    bot = MagicMock()
    bot.send_message = MagicMock()
    return bot


@pytest.fixture(autouse=True)
def _reset_vacation_state_cache():
    from services.vacation_control import invalidate_vacation_cache
    invalidate_vacation_cache()
    yield
    invalidate_vacation_cache()


if importlib.util.find_spec("tests.plugin_caches"):
    from tests.plugin_caches import _reset_ark_price_caches  # noqa: F401
