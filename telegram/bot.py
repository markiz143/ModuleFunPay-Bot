import logging

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    Message,
)

from bot.config import config
from database.models import AccountStatus
from plugin_platform import registry
from services.account_service import AccountService
from services.onboarding_service import OnboardingService
from telegram.keyboards.inline import AccountKeyboards
from telegram.keyboards.ui import account_unavailable_keyboard, colored_button
from telegram.locales import all_texts, get_strings
from telegram.plugin_menu import plugins_for_menu
from telegram.utils import account_unavailable_text

logger = logging.getLogger("telegram.bot")


def _installed_plugin_routers() -> list:
    routers = []
    for plugin in registry.plugins():
        try:
            routers.append(plugin.spec.router())
        except Exception:
            logger.exception("Screens of plugin %s were not loaded", plugin.slug)
    return routers


def create_bot() -> Bot:
    kwargs = {}
    if config.TELEGRAM_PROXY_URL:
        from telegram.telegram_session import make_telegram_session

        kwargs["session"] = make_telegram_session(config.TELEGRAM_PROXY_URL)

    bot = Bot(
        token=config.TELEGRAM_BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        **kwargs,
    )
    from telegram.connection_keepwarm import configure_session_keepalive

    configure_session_keepalive(getattr(bot, "session", None))
    configure_session_keepalive(getattr(getattr(bot, "session", None), "fallback", None))
    from telegram import page_jump

    page_jump.install(bot)
    from telegram.locales import translator

    translator.install(bot)
    from telegram import expandable_quotes

    expandable_quotes.install(bot)
    from telegram import start_effect

    start_effect.install(bot)
    from telegram import repeat_error

    repeat_error.install(bot)
    return bot


NO_ACCOUNT_PLUGIN = "plg:noacc"


async def _plugins_account_gate(user_id: int):
    accounts = await AccountService.get_user_accounts(user_id)
    if not accounts:
        return None
    if not any(
        getattr(account, "status", AccountStatus.ACTIVE) == AccountStatus.ACTIVE
        for account in accounts
    ):
        account = accounts[0]
        return (
            account_unavailable_text(),
            account_unavailable_keyboard(account.id, "plg:list"),
        )
    return None


async def _handle_plugins_list(callback: CallbackQuery) -> None:
    await callback.answer()

    account_gate = await _plugins_account_gate(callback.from_user.id)
    if account_gate:
        text, keyboard = account_gate
        await callback.message.edit_text(
            text,
            reply_markup=keyboard,
            parse_mode="HTML",
        )
        return

    text, kb = _build_plugins_menu(
        callback.from_user.id, no_account=await _has_no_accounts(callback.from_user.id)
    )
    await callback.message.edit_text(text, reply_markup=kb)


def create_dispatcher(redis_url: str) -> Dispatcher:
    from services.redis_client import make_async_client
    from telegram.middlewares.debounce import DebounceMiddleware
    from telegram.middlewares.expected_input import ExpectedInputMiddleware
    from telegram.middlewares.fast_callback_answer import FastCallbackAnswerMiddleware
    from telegram.middlewares.menu_escape import MenuEscapeMiddleware
    from telegram.middlewares.onboarding_gate import OnboardingGateMiddleware
    from telegram.middlewares.owner_only import OwnerOnlyMiddleware

    redis_client = make_async_client(redis_url, decode_responses=False)
    storage = RedisStorage(
        redis=redis_client,
        state_ttl=30 * 60,
        data_ttl=30 * 60,
    )
    dp = Dispatcher(storage=storage)

    from telegram.middlewares.ui_db_scope import UiDbScopeMiddleware
    dp.update.outer_middleware(UiDbScopeMiddleware())

    from telegram.locales.translator import current_user_middleware
    dp.update.outer_middleware(current_user_middleware)

    if config.TIMING_ENABLED:
        from telegram.middlewares.timing import TimingMiddleware
        dp.callback_query.outer_middleware(TimingMiddleware())
        logger.info("TimingMiddleware enabled — full callback path will be profiled")

    owner_only = OwnerOnlyMiddleware()
    dp.message.outer_middleware(owner_only)
    dp.callback_query.outer_middleware(owner_only)

    onboarding_gate = OnboardingGateMiddleware()
    dp.message.outer_middleware(onboarding_gate)
    dp.callback_query.outer_middleware(onboarding_gate)
    dp.message.outer_middleware(MenuEscapeMiddleware())
    dp.message.outer_middleware(ExpectedInputMiddleware())
    from telegram import repeat_error

    dp.message.outer_middleware(repeat_error.message_middleware)

    dp.callback_query.outer_middleware(DebounceMiddleware())
    dp.callback_query.outer_middleware(FastCallbackAnswerMiddleware())

    from telegram.reset_confirm import ResetConfirmMiddleware

    dp.callback_query.outer_middleware(ResetConfirmMiddleware())
    from telegram.middlewares.funpay_text_limit import FunPayTextLimitMiddleware

    dp.message.outer_middleware(FunPayTextLimitMiddleware())
    from telegram.middlewares.template_variables import TemplateVariablesMiddleware

    dp.message.outer_middleware(TemplateVariablesMiddleware())

    from telegram.handlers.accounts import router as accounts_router
    from telegram.handlers.statistics import router as stats_router
    from telegram.handlers.settings import router as settings_router
    from telegram.handlers.notification_callbacks import router as notif_router
    from telegram.handlers.onboarding import router as onboarding_router
    from telegram.handlers.information import router as information_router
    from telegram.handlers.plugin_manager import router as plugin_manager_router

    from telegram.bot_profile import router as support_router
    from telegram.page_jump import router as page_jump_router
    from telegram.file_message import router as file_message_router

    dp.include_routers(
        support_router,
        page_jump_router,
        file_message_router,
        plugin_manager_router,
        accounts_router,
        stats_router,
        settings_router,
        notif_router,
        onboarding_router,
        information_router,
        *_installed_plugin_routers(),
    )

    _register_base_handlers(dp)

    from aiogram.exceptions import TelegramBadRequest
    from aiogram.types import ErrorEvent

    @dp.errors()
    async def _global_error_handler(event: ErrorEvent):
        exc = event.exception
        if isinstance(exc, TelegramBadRequest):
            msg = str(exc).lower()
            if "message is not modified" in msg or "query is too old" in msg:
                return True
        logger.error(
            "Unhandled Telegram update error: %s",
            str(exc),
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        return False

    return dp


def _register_base_handlers(dp: Dispatcher) -> None:
    from aiogram.filters import CommandStart, Command

    @dp.message(CommandStart())
    async def handle_start(message: Message):
        from telegram import start_effect
        from telegram.handlers.onboarding import reveal_main_menu, send_account_step, send_entry_screen

        start_effect.arm_for_message(message)
        user = await AccountService.get_or_create_user(
            telegram_id=message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
            last_name=message.from_user.last_name,
        )
        stage = await OnboardingService.get_entry_stage(user.id)
        if stage == "language":
            await send_entry_screen(message, stage)
        elif not user.onboarding_completed:
            await send_account_step(message)
        else:
            await reveal_main_menu(message, message.from_user.id)

    @dp.message(Command("help"))
    async def handle_help(message: Message):
        s = get_strings(message.from_user.id)
        await message.answer(s.base_help_text)

    @dp.message(F.text.func(lambda t: t in all_texts('mm_plugins')))
    async def handle_plugins(message: Message):
        account_gate = await _plugins_account_gate(message.from_user.id)
        if account_gate:
            text, keyboard = account_gate
            await message.answer(
                text,
                reply_markup=keyboard,
                parse_mode="HTML",
            )
            return
        text, kb = _build_plugins_menu(
            message.from_user.id, no_account=await _has_no_accounts(message.from_user.id)
        )
        await message.answer(text, reply_markup=kb)

    dp.callback_query.register(_handle_plugins_list, F.data == "plg:list")
    dp.callback_query.register(_handle_plugin_without_account, F.data.startswith(f"{NO_ACCOUNT_PLUGIN}:"))


def _build_plugins_kb(
    user_id: int,
    *,
    plugins: list[dict] | None = None,
    no_account: bool = False,
) -> InlineKeyboardMarkup:
    from telegram.handlers.plugin_manager import plugin_manager_rows

    plugins = plugins_for_menu(user_id) if plugins is None else plugins
    buttons = [
        colored_button(
            text=f"{plugin['icon']} {plugin['name']}",
            callback_data=f"{NO_ACCOUNT_PLUGIN}:{plugin['slug']}" if no_account else plugin["callback"],
            style="success" if plugin.get("enabled") else "primary",
        )
        for plugin in plugins
    ]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows + plugin_manager_rows(user_id))


def _build_plugins_menu(
    user_id: int, *, no_account: bool = False
) -> tuple[str, InlineKeyboardMarkup]:
    plugins = plugins_for_menu(user_id)
    text = "🧩 <b>Мои плагины</b>"
    if not plugins:
        text += (
            "\n\nПлагинов пока нет. Купите нужный на сайте, скачайте загрузчик "
            "и нажмите «➕ Добавить плагин»."
        )
    return text, _build_plugins_kb(user_id, plugins=plugins, no_account=no_account)


async def _has_no_accounts(user_id: int) -> bool:
    return not await AccountService.get_user_accounts(user_id)


async def _handle_plugin_without_account(callback: CallbackQuery) -> None:
    await callback.answer()
    s = get_strings(callback.from_user.id)
    await callback.message.edit_text(
        s.acc_required_plugins,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [colored_button(text=s.acc_add_btn, callback_data=AccountKeyboards.PREFIX_ADD, style="success")],
            [colored_button(text="‹ Назад", callback_data="plg:list")],
        ]),
        parse_mode="HTML",
    )
