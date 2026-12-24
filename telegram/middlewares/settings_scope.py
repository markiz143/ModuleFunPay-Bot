from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject
from sqlalchemy import select

from database.models import (
    AutoDeliveryProduct,
    AutoResponderRule,
    ChatCommand,
    MessageTemplate,
    ReviewResponseTemplate,
)
from database.session import get_session
from services.account_service import AccountService
from telegram.settings_account_guard import (
    settings_account_is_available,
    show_settings_account_unavailable,
)


_OBJECT_ACTIONS = {
    "set_ad": {
        "del_product": AutoDeliveryProduct,
    },
    "set_ar": {
        "rule": AutoResponderRule,
        "rule_toggle": AutoResponderRule,
        "edit_kw": AutoResponderRule,
        "edit_resp": AutoResponderRule,
        "rule_delay": AutoResponderRule,
        "rule_delay_set": AutoResponderRule,
        "rule_delay_random": AutoResponderRule,
        "rule_delay_custom": AutoResponderRule,
        "rule_del_confirm": AutoResponderRule,
        "rule_del": AutoResponderRule,
    },
    "set_cc": {
        "cmd": ChatCommand,
        "cmd_toggle": ChatCommand,
        "edit_name": ChatCommand,
        "edit_resp": ChatCommand,
        "cmd_delay": ChatCommand,
        "cmd_delay_set": ChatCommand,
        "cmd_delay_random": ChatCommand,
        "cmd_delay_custom": ChatCommand,
        "cmd_notify": ChatCommand,
        "cmd_notify_text": ChatCommand,
        "cmd_notify_text_del_confirm": ChatCommand,
        "cmd_notify_text_del": ChatCommand,
        "cmd_del_confirm": ChatCommand,
        "cmd_del": ChatCommand,
    },
    "set_mt": {
        "tmpl": MessageTemplate,
        "toggle": MessageTemplate,
        "edit_name": MessageTemplate,
        "edit_text": MessageTemplate,
        "del_confirm": MessageTemplate,
        "del": MessageTemplate,
    },
    "set_rv": {
        "edit_tpl": ReviewResponseTemplate,
        "tpl_toggle": ReviewResponseTemplate,
        "change_tpl": ReviewResponseTemplate,
        "del_tpl_confirm": ReviewResponseTemplate,
        "del_tpl": ReviewResponseTemplate,
    },
}


def _first_integer_token(parts: list[str]) -> tuple[int, int] | None:
    for index, value in enumerate(parts):
        if value.isdecimal():
            parsed = int(value)
            if parsed > 0:
                return index, parsed
    return None


async def _object_belongs_to_account(
    callback_data: str,
    account_token_index: int,
    account_id: int,
) -> bool:
    parts = callback_data.split(":")
    if len(parts) < 2:
        return True

    model = _OBJECT_ACTIONS.get(parts[0], {}).get(parts[1])
    if model is None:
        return True

    object_index = account_token_index + 1
    if object_index >= len(parts) or not parts[object_index].isdecimal():
        return False

    object_id = int(parts[object_index])
    async with get_session() as session:
        result = await session.execute(
            select(model.id).where(
                model.id == object_id,
                model.account_id == account_id,
            )
        )
        return result.scalar_one_or_none() is not None


class SettingsScopeMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        state = data.get("state")

        if isinstance(event, CallbackQuery):
            callback_data = event.data or ""
            callback_parts = callback_data.split(":")
            callback_prefix = callback_parts[0] if callback_parts else ""
            if callback_prefix != "set" and not callback_prefix.startswith("set_"):
                return await handler(event, data)

            parsed = _first_integer_token(callback_parts)
            if parsed is None:
                return await handler(event, data)

            token_index, account_id = parsed
            account = await AccountService.get_account_by_id(
                account_id,
                event.from_user.id,
            )
            if account is None:
                if state is not None:
                    await state.clear()
                await event.answer(
                    "Этот аккаунт недоступен или принадлежит другому пользователю.",
                    show_alert=True,
                )
                return None

            if not settings_account_is_available(account):
                if state is not None:
                    await state.clear()
                await show_settings_account_unavailable(event, account_id)
                return None

            if not await _object_belongs_to_account(
                callback_data,
                token_index,
                account_id,
            ):
                if state is not None:
                    await state.clear()
                await event.answer(
                    "Этот элемент больше недоступен.",
                    show_alert=True,
                )
                return None

            if state is not None:
                state_data = await state.get_data()
                state_account_id = state_data.get("account_id")
                if (
                    state_account_id is not None
                    and int(state_account_id) != account_id
                ):
                    await state.clear()

            data["settings_account"] = account
            data["settings_account_id"] = account_id
            return await handler(event, data)

        if isinstance(event, Message) and state is not None:
            state_data = await state.get_data()
            account_id = state_data.get("account_id")
            if account_id is not None:
                account = await AccountService.get_account_by_id(
                    int(account_id),
                    event.from_user.id,
                )
                if account is None:
                    await state.clear()
                    await event.answer(
                        "Этот аккаунт недоступен или принадлежит другому пользователю."
                    )
                    return None
                if not settings_account_is_available(account):
                    await state.clear()
                    await event.answer(
                        "Аккаунт недоступен. Проверьте Golden Key или прокси "
                        "в разделе «Мои аккаунты»."
                    )
                    return None
                data["settings_account"] = account
                data["settings_account_id"] = int(account_id)

        return await handler(event, data)
