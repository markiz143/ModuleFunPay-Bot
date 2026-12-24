import json
import logging
from typing import Optional, Dict, Any
from datetime import datetime, timedelta

from database.session import get_session_sync
from database.models import UserFSMState

logger = logging.getLogger("telegram.fsm_manager")


class FSMManager:
    def __init__(self):
        self._cache: Dict[int, Dict[str, Any]] = {}
        self._cache_timeout = timedelta(hours=24)

    def get_state(self, user_id: int) -> Optional[str]:
        if user_id in self._cache:
            return self._cache[user_id].get("state")

        try:
            with get_session_sync() as session:
                fsm_state = session.query(UserFSMState).filter_by(user_id=user_id).first()
                if fsm_state:
                    if self._is_state_expired(fsm_state.updated_at):
                        logger.debug(f"FSM state for user {user_id} expired, clearing")
                        self.clear_state(user_id)
                        return None

                    data = json.loads(fsm_state.data) if fsm_state.data else {}
                    self._cache[user_id] = {"state": fsm_state.state, "data": data}
                    return fsm_state.state
        except Exception as e:
            logger.error(f"Failed to get FSM state for user {user_id}: {e}")

        return None

    def set_state(self, user_id: int, state: str, data: Optional[Dict] = None):
        data = data or {}

        self._cache[user_id] = {"state": state, "data": data}

        try:
            with get_session_sync() as session:
                fsm_state = session.query(UserFSMState).filter_by(user_id=user_id).first()
                if not fsm_state:
                    fsm_state = UserFSMState(user_id=user_id)
                    session.add(fsm_state)

                fsm_state.state = state
                fsm_state.data = json.dumps(data, ensure_ascii=False)
                session.commit()
                logger.debug(f"FSM state saved for user {user_id}: {state}")
        except Exception as e:
            logger.error(f"Failed to save FSM state for user {user_id}: {e}")

    def get_state_data(self, user_id: int) -> Dict:
        if user_id in self._cache:
            return self._cache[user_id].get("data", {})

        self.get_state(user_id)
        return self._cache.get(user_id, {}).get("data", {})

    def update_state_data(self, user_id: int, key: str, value: Any):
        data = self.get_state_data(user_id)
        data[key] = value

        if user_id in self._cache:
            self._cache[user_id]["data"] = data

        try:
            with get_session_sync() as session:
                fsm_state = session.query(UserFSMState).filter_by(user_id=user_id).first()
                if fsm_state:
                    fsm_state.data = json.dumps(data, ensure_ascii=False)
                    session.commit()
        except Exception as e:
            logger.error(f"Failed to update FSM state data for user {user_id}: {e}")

    def clear_state(self, user_id: int):
        self._cache.pop(user_id, None)

        try:
            with get_session_sync() as session:
                session.query(UserFSMState).filter_by(user_id=user_id).delete()
                session.commit()
                logger.debug(f"FSM state cleared for user {user_id}")
        except Exception as e:
            logger.error(f"Failed to clear FSM state for user {user_id}: {e}")

    def cleanup_expired_states(self):
        try:
            cutoff_time = datetime.now() - self._cache_timeout

            with get_session_sync() as session:
                deleted = session.query(UserFSMState).filter(
                    UserFSMState.updated_at < cutoff_time
                ).delete()
                session.commit()

                if deleted > 0:
                    logger.info(f"Cleaned up {deleted} expired FSM states")

                expired_users = [
                    uid for uid in self._cache.keys()
                    if uid not in [s.user_id for s in session.query(UserFSMState).all()]
                ]
                for uid in expired_users:
                    self._cache.pop(uid, None)

        except Exception as e:
            logger.error(f"Failed to cleanup expired FSM states: {e}")

    def _is_state_expired(self, updated_at: datetime) -> bool:
        if updated_at.tzinfo is None:
            from datetime import timezone
            updated_at = updated_at.replace(tzinfo=timezone.utc)

        now = datetime.now(updated_at.tzinfo)
        return (now - updated_at) > self._cache_timeout


fsm_manager = FSMManager()


def get_fsm_manager() -> FSMManager:
    return fsm_manager
