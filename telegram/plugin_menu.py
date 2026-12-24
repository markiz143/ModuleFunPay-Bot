from __future__ import annotations

import asyncio

from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from database.models import AccountStatus, FunPayAccount
from database.session import get_session_sync
from plugin_platform import registry
from services.selected_account import get_selected_account_id, narrow_to_selected


def plugins_for_menu(user_id: int) -> list[dict]:
    with get_session_sync() as session:
        return [
            {
                "slug": plugin.slug,
                "name": plugin.name,
                "icon": plugin.spec.icon,
                "callback": plugin.spec.menu_callback,
                "enabled": _enabled(session, user_id, plugin.spec.settings_model),
            }
            for plugin in registry.plugins()
        ]


def _enabled(session, user_id: int, settings_model) -> bool:
    if settings_model is None:
        return False
    query = (
        session.query(settings_model.id)
        .join(FunPayAccount, FunPayAccount.id == settings_model.account_id)
        .filter(FunPayAccount.user_id == user_id, settings_model.enabled.is_(True))
    )
    if session.query(FunPayAccount.id).filter(FunPayAccount.user_id == user_id).count() > 1:
        selected = get_selected_account_id(user_id)
        if selected is not None:
            query = query.filter(settings_model.account_id == selected)
    return query.first() is not None


def _active_accounts(user_id: int) -> list[dict]:
    with get_session_sync() as session:
        rows = session.query(FunPayAccount).filter(
            FunPayAccount.user_id == user_id, FunPayAccount.status == AccountStatus.ACTIVE).all()
        accounts = [{"id": row.id, "username": row.username} for row in rows]
    return narrow_to_selected(user_id, accounts)


async def choose_account(callback: CallbackQuery, title: str, open_prefix: str) -> int | None:
    accounts = await asyncio.to_thread(_active_accounts, callback.from_user.id)
    if len(accounts) == 1:
        return accounts[0]["id"]
    rows = [
        [InlineKeyboardButton(text=f"👤 {account['username']}", callback_data=f"{open_prefix}{account['id']}")]
        for account in accounts
    ]
    rows.append([InlineKeyboardButton(text="‹ Назад", callback_data="plg:list")])
    await callback.answer()
    await callback.message.edit_text(  # type: ignore[union-attr]
        f"{title}\n\nВыберите аккаунт:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    return None
