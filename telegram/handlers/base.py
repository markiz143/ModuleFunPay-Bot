from typing import Optional, Dict, Any
from datetime import datetime, timedelta
import logging

from telegram.fsm_manager import get_fsm_manager

logger = logging.getLogger("handlers.base")


class BaseHandler:
    _user_context: Dict[int, Dict[str, Any]] = {}

    CACHE_TTL = timedelta(hours=24)

    def __init__(self, bot: Any):
        self.bot = bot
        self._fsm = get_fsm_manager()

    def get_state(self, user_id: int) -> Optional[str]:
        return self._fsm.get_state(user_id)

    def set_state(self, user_id: int, state: str, data: Optional[Dict] = None):
        self._fsm.set_state(user_id, state, data)

    def get_state_data(self, user_id: int) -> Dict[str, Any]:
        return self._fsm.get_state_data(user_id)

    def update_state_data(self, user_id: int, key: str, value: Any):
        self._fsm.update_state_data(user_id, key, value)

    def clear_state(self, user_id: int):
        self._fsm.clear_state(user_id)

    @classmethod
    def get_last_account(cls, user_id: int) -> Optional[int]:
        context = cls._user_context.get(user_id)
        if not context:
            return None

        last_used = context.get("last_used_at")
        if last_used and datetime.now() - last_used > cls.CACHE_TTL:
            logger.debug(f"Кэш для пользователя {user_id} истёк")
            return None

        return context.get("last_account_id")

    @classmethod
    def set_last_account(cls, user_id: int, account_id: int):
        if user_id not in cls._user_context:
            cls._user_context[user_id] = {}

        cls._user_context[user_id]["last_account_id"] = account_id
        cls._user_context[user_id]["last_used_at"] = datetime.now()

        usage = cls._user_context[user_id].get("account_usage", {})
        usage[str(account_id)] = usage.get(str(account_id), 0) + 1
        cls._user_context[user_id]["account_usage"] = usage

        logger.debug(f"Сохранён последний аккаунт {account_id} для пользователя {user_id}")

    @classmethod
    def get_frequent_accounts(cls, user_id: int, limit: int = 3) -> list[int]:
        context = cls._user_context.get(user_id)
        if not context:
            return []

        usage = context.get("account_usage", {})
        if not usage:
            return []

        sorted_accounts = sorted(
            usage.items(),
            key=lambda x: x[1],
            reverse=True
        )

        return [int(acc_id) for acc_id, _ in sorted_accounts[:limit]]

    @classmethod
    def clear_cache(cls, user_id: int):
        if user_id in cls._user_context:
            del cls._user_context[user_id]
            logger.debug(f"Кэш очищен для пользователя {user_id}")

    def _cleanup_input(self, message, state_data=None):
        try:
            self.bot.delete_message(message.chat.id, message.message_id)
        except Exception:
            pass
        if state_data is None:
            state_data = self.get_state_data(message.from_user.id)
        from telegram.states import StateData
        return state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    def register(self):
        raise NotImplementedError("Subclasses must implement register() method")
