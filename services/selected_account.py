from __future__ import annotations

import logging
from typing import Any, Sequence, TypeVar

from database.models import FunPayAccount, User
from database.session import get_session_sync

logger = logging.getLogger("services.selected_account")

T = TypeVar("T")


def _account_id(item: Any) -> int | None:
    value = item.get("id") if isinstance(item, dict) else getattr(item, "id", None)
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def get_selected_account_id(user_id: int) -> int | None:
    try:
        with get_session_sync() as session:
            own = [
                int(account_id)
                for (account_id,) in session.query(FunPayAccount.id)
                .filter(FunPayAccount.user_id == int(user_id))
                .order_by(FunPayAccount.created_at, FunPayAccount.id)
                .all()
            ]
            if not own:
                return None
            user = session.get(User, int(user_id))
            pinned = getattr(user, "selected_account_id", None) if user else None
            if pinned and int(pinned) in own:
                return int(pinned)
            return own[0]
    except Exception as error:  # noqa: BLE001 - a missing pin must never break a menu
        logger.debug("selected account lookup failed: %s", type(error).__name__)
        return None


def set_selected_account(user_id: int, account_id: int) -> bool:
    with get_session_sync() as session:
        account = session.get(FunPayAccount, int(account_id))
        user = session.get(User, int(user_id))
        if account is None or user is None or int(account.user_id) != int(user_id):
            return False
        user.selected_account_id = int(account_id)
        session.commit()
        return True


def narrow_to_selected(user_id: int, accounts: Sequence[T]) -> list[T]:
    items = list(accounts)
    if len(items) < 2:
        return items
    selected = get_selected_account_id(user_id)
    if selected is None:
        return items
    chosen = [item for item in items if _account_id(item) == selected]
    return chosen or items
