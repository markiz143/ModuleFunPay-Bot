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

ONBOARDING_DIVIDER = "━━━━━━━━━━━━━"

WELCOME_TEXT = (
    "👋 <b>Добро пожаловать в Module FunPay</b>\n"
    f"{ONBOARDING_DIVIDER}\n"
    "<b>Module</b> работает с вашим аккаунтом FunPay круглосуточно: отвечает "
    "покупателям, выдаёт товары и следит за заказами, пока вы заняты своими "
    "делами. Так продавец экономит до <b>80%</b> времени и не пропускает заказы.\n\n"
    "📲 <b>Как начать</b>\n"
    "<blockquote><b>1️⃣ Подключите аккаунт FunPay\n"
    "2️⃣ Включите нужные функции и плагины\n"
    "3️⃣ Бот работает</b></blockquote>\n"
    "⚙️ <b>Что уже умеет</b>\n"
    "<blockquote expandable><b>📤 Выдаёт товар сразу после оплаты\n\n"
    "💬 Здоровается с покупателями и отвечает на вопросы и команды в чате\n\n"
    "⭐ Отвечает на отзывы и напоминает покупателю подтвердить заказ\n\n"
    "🚀 Поднимает лоты и выводит деньги по расписанию\n\n"
    "🔔 Присылает уведомления о заказах и отчёт за день\n\n"
    "🧩 Плагины</b></blockquote>\n"
    "Бот бесплатный, с открытым кодом. Плагины к нему продаются на нашем сайте."
)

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


async def send_welcome(message: Message) -> None:
    await OnboardingService.mark_started(message.from_user.id)
    await message.answer(
        WELCOME_TEXT,
        reply_markup=OnboardingKeyboards.welcome(),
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
    await send_welcome(message)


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
        WELCOME_TEXT,
        reply_markup=OnboardingKeyboards.welcome(),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "onb:welcome")
async def show_welcome(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_text(
        WELCOME_TEXT,
        reply_markup=OnboardingKeyboards.welcome(),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "onb:account")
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
