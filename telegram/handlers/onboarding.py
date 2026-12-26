from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from services.onboarding_service import OnboardingService
from telegram.keyboards.main_menu import MainMenu
from telegram.keyboards.onboarding_keyboards import OnboardingKeyboards
from telegram.locales import get_strings, set_lang


router = Router(name="onboarding")
MAIN_MENU_PLACEHOLDER = "🏠 Главное меню"

LANGUAGE_TEXT = "🌐 <b>Выберите язык</b>"

ACCOUNT_TEXT = (
    "🔗 <b>Подключение аккаунта FunPay</b>\n\n"
    "Остался один шаг — добавить аккаунт FunPay.\n\n"
    "🔑 <b>Как подключить:</b>\n"
    "<blockquote><b>1.</b> Отправьте <code>Golden Key</code> — ключ входа в FunPay\n"
    "<b>2.</b> Отправьте прокси для этого аккаунта\n"
    "<b>3.</b> Готово — появится карточка аккаунта</blockquote>\n\n"
    "На каждом шаге бот покажет подсказку, разбираться заранее не нужно.\n\n"
    "Обычно это занимает минуту."
)


async def send_account_step(message: Message) -> None:
    await OnboardingService.mark_started(message.from_user.id)
    await message.answer(
        ACCOUNT_TEXT,
        reply_markup=OnboardingKeyboards.account(),
        parse_mode="HTML",
    )


async def send_language_selection(message: Message) -> None:
    await message.answer(
        LANGUAGE_TEXT,
        reply_markup=OnboardingKeyboards.language(),
        parse_mode="HTML",
    )


async def send_entry_screen(message: Message, stage: str) -> None:
    if stage == "language":
        await send_language_selection(message)
        return
    await send_account_step(message)


async def reveal_main_menu(
    message: Message,
    user_id: int,
    *,
    screen_text: str | None = None,
) -> None:
    s = get_strings(user_id)
    await message.answer(
        screen_text or getattr(s, "base_main_menu", MAIN_MENU_PLACEHOLDER),
        reply_markup=MainMenu.get_keyboard(user_id, s=s),
    )


@router.callback_query(F.data.startswith("onb:language:"))
async def select_language(callback: CallbackQuery) -> None:
    await callback.answer()
    language = callback.data.rsplit(":", 1)[-1]
    updated = await OnboardingService.select_language(
        callback.from_user.id,
        language,
    )
    if not updated:
        return
    set_lang(callback.from_user.id, language)
    await OnboardingService.mark_started(callback.from_user.id)
    await callback.message.edit_text(
        ACCOUNT_TEXT,
        reply_markup=OnboardingKeyboards.account(),
        parse_mode="HTML",
    )


# "onb:welcome" is on messages sent before the greeting was removed.
@router.callback_query(F.data.in_({"onb:account", "onb:welcome"}))
async def show_account(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_text(
        ACCOUNT_TEXT,
        reply_markup=OnboardingKeyboards.account(),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "onb:connect")
async def connect_account(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    await callback.answer()
    from telegram.handlers.accounts import _start_add_account
    await _start_add_account(callback, bot, state)
    user_id = callback.from_user.id
    await OnboardingService.mark_completed(user_id)


async def _skip_onboarding(callback: CallbackQuery) -> None:
    await callback.answer()
    user_id = callback.from_user.id
    await OnboardingService.mark_completed(user_id)
    try:
        await callback.message.delete()
    except Exception:
        pass
    await reveal_main_menu(callback.message, user_id)


@router.callback_query(F.data == "onb:skip")
async def skip_onboarding(callback: CallbackQuery) -> None:
    await _skip_onboarding(callback)


@router.callback_query(F.data == "onb:exit")
async def exit_legacy_onboarding(callback: CallbackQuery) -> None:
    await _skip_onboarding(callback)
