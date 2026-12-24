from services.selected_account import narrow_to_selected
import logging

from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery
from aiogram.fsm.context import FSMContext

from services.account_service import AccountService
from services.settings_service import SettingsService
from telegram.keyboards.settings_keyboards import SettingsKeyboards
from telegram.handlers.settings.ui import (
    settings_screen,
    settings_text,
)
from telegram.settings_account_guard import settings_account_is_available, show_settings_account_unavailable
from telegram.keyboards.ui import account_unavailable_keyboard
from telegram.locales import all_texts, get_strings
from telegram.middlewares.settings_scope import SettingsScopeMiddleware
from telegram.utils import account_unavailable_text

logger = logging.getLogger("handlers.settings")

_last_account_cache: dict[int, int] = {}

router = Router()
router.callback_query.outer_middleware(SettingsScopeMiddleware())
router.message.outer_middleware(SettingsScopeMiddleware())

from telegram.handlers.settings.sales_orders import router as _so_router
from telegram.handlers.settings.messages_chat import router as _mc_router
from telegram.handlers.settings.lots_products import router as _lp_router
from telegram.handlers.settings.finances import router as _fin_router
from telegram.handlers.settings.notifications import router as _ntf_router
from telegram.handlers.settings.status import router as _st_router
from telegram.handlers.settings.import_export import router as _ie_router
from telegram.handlers.settings.other import router as _ot_router
from telegram.handlers.settings.lot_publish import router as _pub_router

router.include_routers(
    _so_router, _mc_router, _lp_router, _fin_router,
    _ntf_router, _st_router, _ie_router, _ot_router, _pub_router,
)


@router.message(F.text.func(lambda t: t in all_texts('mm_settings')))
async def handle_settings(message: Message, bot: Bot, state: FSMContext):
    await state.clear()
    await _show_account_select(message, bot)


@router.callback_query(F.data.startswith(f"{SettingsKeyboards.PREFIX_ACCOUNT}:"))
async def handle_select_account(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    await _show_settings_menu(callback, bot)


@router.callback_query(F.data.startswith(f"{SettingsKeyboards.PREFIX_MENU}:"))
async def handle_settings_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    await _show_settings_menu(callback, bot)


@router.callback_query(F.data.startswith("set:back:"))
async def handle_back_to_settings(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    await _show_settings_menu(callback, bot)


@router.callback_query(F.data == SettingsKeyboards.PREFIX_BACK_ACCOUNTS)
async def handle_back_accounts(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    await _back_to_account_select(callback, bot)


@router.callback_query(F.data == SettingsKeyboards.PREFIX_BACK_MAIN)
async def handle_back_main(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.answer()


@router.callback_query(F.data == SettingsKeyboards.PREFIX_GO_ACCOUNTS)
async def handle_go_accounts(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.answer()
    await bot.send_message(
        callback.message.chat.id,
        "👤 Перейдите в раздел «Мои аккаунты» для подключения.",
    )


async def _show_account_select(message: Message, bot: Bot):
    user_id = message.from_user.id
    s = get_strings(user_id)
    accounts = await AccountService.get_user_accounts(user_id)

    if not accounts:
        await message.answer(
            settings_text(s.acc_required_settings),
            reply_markup=SettingsKeyboards.no_accounts(s=s),
        )
        return

    accounts = narrow_to_selected(user_id, accounts)
    if len(accounts) == 1:
        account = accounts[0]
        _last_account_cache[user_id] = account.id
        if not settings_account_is_available(account):
            await message.answer(
                account_unavailable_text(),
                reply_markup=account_unavailable_keyboard(
                    account.id,
                    f"{SettingsKeyboards.PREFIX_MENU}:{account.id}",
                ),
            )
            return
        await SettingsService.get_or_create_settings(account.id)
        await message.answer(
            settings_screen(s.set_main_title),
            reply_markup=SettingsKeyboards.main_menu(account.id, has_multiple_accounts=False, s=s),
        )
        return

    last_account_id = _last_account_cache.get(user_id)
    if last_account_id:
        account = next((a for a in accounts if a.id == last_account_id), None)
        if account:
            logger.info(f"Используем кэшированный аккаунт {last_account_id} для пользователя {user_id}")
            if not settings_account_is_available(account):
                await message.answer(
                    account_unavailable_text(),
                    reply_markup=account_unavailable_keyboard(
                        account.id,
                        f"{SettingsKeyboards.PREFIX_MENU}:{account.id}",
                    ),
                )
                return
            await SettingsService.get_or_create_settings(account.id)
            await message.answer(
                settings_screen(s.set_main_title),
                reply_markup=SettingsKeyboards.main_menu(account.id, has_multiple_accounts=True, s=s),
            )
            return

    await message.answer(
        settings_screen(s.set_main_title, s.set_choose_account),
        reply_markup=SettingsKeyboards.account_select(accounts, s=s),
    )


async def _back_to_account_select(callback: CallbackQuery, bot: Bot):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    accounts = await AccountService.get_user_accounts(user_id)

    if not accounts:
        await callback.message.edit_text(
            s.acc_required_settings,
            reply_markup=SettingsKeyboards.no_accounts(s=s),
        )
    else:
        await callback.message.edit_text(
            s.set_main_title,
            reply_markup=SettingsKeyboards.account_select(accounts, s=s),
        )
    await callback.answer()


async def _show_settings_menu(callback: CallbackQuery, bot: Bot):
    user_id = callback.from_user.id
    s = get_strings(user_id)

    try:
        parts = callback.data.split(":")
        account_id = int(parts[-1])
    except (ValueError, IndexError):
        await callback.answer(s.err_invalid_input, show_alert=True)
        return

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    _last_account_cache[user_id] = account_id
    if not settings_account_is_available(account):
        await show_settings_account_unavailable(callback, account_id)
        await callback.answer()
        return
    await SettingsService.get_or_create_settings(account_id)

    accounts = await AccountService.get_user_accounts(user_id)
    accounts = narrow_to_selected(user_id, accounts)
    has_multiple = len(accounts) > 1

    try:
        await callback.message.edit_text(
            settings_screen(s.set_main_title),
            reply_markup=SettingsKeyboards.main_menu(account_id, has_multiple, s=s),
        )
    except Exception as e:
        if "message is not modified" not in str(e):
            raise
    await callback.answer()
