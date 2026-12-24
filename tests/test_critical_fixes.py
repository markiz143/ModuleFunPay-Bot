import pytest
import asyncio
import concurrent.futures
import threading
from unittest.mock import Mock, patch


class TestRunAsync:
    def test_run_async_basic(self):
        from telegram.utils import run_async

        async def sample_coro():
            await asyncio.sleep(0.01)
            return "success"

        result = run_async(sample_coro())
        assert result == "success"

    def test_run_async_with_timeout(self):
        from telegram.utils import run_async

        async def slow_coro():
            await asyncio.sleep(10)
            return "should not reach"

        with pytest.raises(TimeoutError):
            run_async(slow_coro(), timeout=0.1)

    def test_run_async_thread_local_reuse(self):
        from telegram.utils import run_async

        async def get_loop_id():
            return id(asyncio.get_event_loop())

        loop_id_1 = run_async(get_loop_id())

        loop_id_2 = run_async(get_loop_id())

        assert loop_id_1 == loop_id_2

    def test_run_async_different_threads(self):
        from telegram.utils import run_async

        results = []

        async def get_loop_id():
            return id(asyncio.get_event_loop())

        def thread_func():
            loop_id = run_async(get_loop_id())
            results.append(loop_id)

        thread1 = threading.Thread(target=thread_func)
        thread2 = threading.Thread(target=thread_func)

        thread1.start()
        thread2.start()
        thread1.join()
        thread2.join()

        assert len(results) == 2
        assert results[0] != results[1]


class TestWorkerManager:
    def test_worker_manager_init(self):
        from workers.manager import WorkerManager

        manager = WorkerManager()
        assert manager.bot is None
        assert len(manager._account_workers) == 0
        assert hasattr(manager, '_workers_lock')

    def test_stop_all_graceful_shutdown(self):
        from workers.manager import WorkerManager

        manager = WorkerManager()
        manager._stop_event.clear()

        worker_future = concurrent.futures.Future()
        worker_future.set_result(None)
        worker_stop = threading.Event()

        manager._account_workers = {
            1: {"poller": worker_future, "stop": worker_stop}
        }

        manager.stop_all(timeout=5.0)

        assert worker_stop.is_set()
        assert manager._stop_event.is_set()

    def test_restart_account_thread_safety(self):
        from workers.manager import WorkerManager

        manager = WorkerManager()

        assert hasattr(manager, '_workers_lock')
        assert isinstance(manager._workers_lock, type(threading.RLock()))

    def test_restart_account_retries_late_worker_shutdown(self):
        from workers.manager import WorkerManager

        manager = WorkerManager()
        manager._account_workers = {1: {}}
        manager._stop_account_workers = Mock(side_effect=[False, True])
        manager._get_active_accounts = Mock(return_value={1: {"user_id": 10}})
        manager._start_account_workers = Mock(return_value=True)
        manager.account_workers_running = Mock(return_value=True)

        assert manager.restart_account(1) is True
        assert manager._stop_account_workers.call_args_list == [
            ((1,), {"timeout": 30.0}),
            ((1,), {"timeout": 10.0}),
        ]
        manager._start_account_workers.assert_called_once_with(1, {"user_id": 10})

    def test_restart_account_fails_over_to_clean_process_restart(self):
        from workers.manager import WorkerManager

        manager = WorkerManager()
        manager._account_workers = {1: {}}
        manager._stop_account_workers = Mock(return_value=False)

        with patch("workers.manager.os._exit") as exit_mock:
            assert manager.restart_account(1) is False

        assert manager._stop_account_workers.call_count == 3
        exit_mock.assert_called_once_with(77)


class TestRunnerMemoryCleanup:
    def test_runner_cleanup_counter_init(self):
        from funpay_api.runner import Runner
        from funpay_api.account import Account

        mock_account = Mock(spec=Account)
        runner = Runner(mock_account)

        assert hasattr(runner, '_cleanup_counter')
        assert hasattr(runner, '_CLEANUP_THRESHOLD')
        assert runner._cleanup_counter == 0
        assert runner._CLEANUP_THRESHOLD == 1000

    @patch('funpay_api.runner.Runner._parse_chat_updates')
    def test_runner_cleanup_triggers(self, mock_parse):
        from funpay_api.runner import Runner
        from funpay_api.account import Account

        mock_account = Mock(spec=Account)
        runner = Runner(mock_account)

        for i in range(1100):
            runner._bot_message_ids[i] = [1, 2, 3]

        for i in range(100):
            runner._chat_last_msg[i] = 1

        runner._cleanup_counter = 99


class TestFSMManager:
    @pytest.fixture
    def fsm_manager(self):
        from telegram.fsm_manager import FSMManager
        return FSMManager()

    def test_set_and_get_state(self, fsm_manager):
        user_id = 12345

        fsm_manager.set_state(user_id, "waiting_for_input", {"key": "value"})

        state = fsm_manager.get_state(user_id)
        assert state == "waiting_for_input"

        data = fsm_manager.get_state_data(user_id)
        assert data == {"key": "value"}

    def test_clear_state(self, fsm_manager):
        user_id = 12345

        fsm_manager.set_state(user_id, "some_state")

        fsm_manager.clear_state(user_id)

        state = fsm_manager.get_state(user_id)
        assert state is None

    def test_update_state_data(self, fsm_manager):
        user_id = 12345

        fsm_manager.set_state(user_id, "state1", {"key1": "value1"})

        fsm_manager.update_state_data(user_id, "key2", "value2")

        data = fsm_manager.get_state_data(user_id)
        assert data == {"key1": "value1", "key2": "value2"}

    def test_cache_usage(self, fsm_manager):
        user_id = 12345

        fsm_manager.set_state(user_id, "cached_state")

        assert user_id in fsm_manager._cache
        assert fsm_manager._cache[user_id]["state"] == "cached_state"


class TestCallbackValidator:
    def test_parse_account_id_valid(self):
        from telegram.callback_validator import parse_account_id
        from aiogram.types import CallbackQuery

        mock_call = Mock(spec=CallbackQuery)
        mock_call.data = "acc:123"

        account_id = parse_account_id(mock_call, "acc")
        assert account_id == 123

    def test_parse_account_id_invalid_format(self):
        from telegram.callback_validator import parse_account_id
        from aiogram.types import CallbackQuery

        mock_call = Mock(spec=CallbackQuery)
        mock_call.data = "invalid"

        account_id = parse_account_id(mock_call, "acc")
        assert account_id is None

    def test_parse_account_id_invalid_number(self):
        from telegram.callback_validator import parse_account_id
        from aiogram.types import CallbackQuery

        mock_call = Mock(spec=CallbackQuery)
        mock_call.data = "acc:not_a_number"

        account_id = parse_account_id(mock_call, "acc")
        assert account_id is None

    def test_parse_two_ids_valid(self):
        from telegram.callback_validator import parse_two_ids
        from aiogram.types import CallbackQuery

        mock_call = Mock(spec=CallbackQuery)
        mock_call.data = "set_ad:123:456"

        ids = parse_two_ids(mock_call, "set_ad")
        assert ids == (123, 456)

    def test_parse_callback_with_action(self):
        from telegram.callback_validator import parse_callback_with_action
        from aiogram.types import CallbackQuery

        mock_call = Mock(spec=CallbackQuery)
        mock_call.data = "profile:123:edit"

        result = parse_callback_with_action(mock_call, "profile")
        assert result == (123, "edit")


class TestMigrations:
    def test_migration_structure(self):
        from database.migrations import MIGRATIONS, Migration

        assert len(MIGRATIONS) > 0

        for migration in MIGRATIONS:
            assert isinstance(migration, Migration)
            assert migration.version > 0
            assert migration.name
            assert callable(migration.up)

    def test_migration_versions_unique(self):
        from database.migrations import MIGRATIONS

        versions = [m.version for m in MIGRATIONS]
        assert len(versions) == len(set(versions))

    def test_migration_versions_sequential(self):
        from database.migrations import BASELINE, MIGRATIONS

        versions = sorted([m.version for m in MIGRATIONS])
        expected = list(range(BASELINE + 1, BASELINE + 1 + len(MIGRATIONS)))
        assert versions == expected


class TestIntegration:
    def test_fsm_manager_singleton(self):
        from telegram.fsm_manager import get_fsm_manager

        manager1 = get_fsm_manager()
        manager2 = get_fsm_manager()

        assert manager1 is manager2

    def test_base_handler_fsm_integration(self):
        from telegram.handlers.base import BaseHandler
        from aiogram import Bot

        mock_bot = Mock(spec=Bot)
        handler = BaseHandler(mock_bot)

        assert hasattr(handler, 'get_state')
        assert hasattr(handler, 'set_state')
        assert hasattr(handler, 'clear_state')
        assert hasattr(handler, 'get_state_data')


if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])
