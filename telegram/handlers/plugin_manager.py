from __future__ import annotations

import asyncio
import html
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.owners import is_bot_owner
from plugin_platform import installer, licensing, registry
from plugin_platform.manifest import PluginError
from plugin_platform.package import EXTENSION, MAX_PACKAGE_SIZE
from telegram.keyboards.ui import colored_button as _btn
from telegram.states import PluginManagerSG

logger = logging.getLogger("telegram.plugin_manager")

router = Router(name="plugin_manager")

PREFIX = "plgm"
ADD = f"{PREFIX}:add"
LIST = f"{PREFIX}:list"
CARD = f"{PREFIX}:card:"
REMOVE = f"{PREFIX}:del:"
REMOVE_YES = f"{PREFIX}:del_yes:"
CHECK = f"{PREFIX}:check"
PLUGINS_LIST = "plg:list"


_RESTARTS = "Бот перезапускается. Через минуту всё будет в разделе «Мои плагины»."


def _markup(*rows: list) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=list(rows))


def plugin_manager_rows(user_id: int) -> list[list]:
    if not is_bot_owner(user_id):
        return []
    rows = [[_btn("➕ Добавить плагин", ADD)]]
    if installer.installed() or licensing.connected():
        rows.append([_btn("🗂 Установленные плагины", LIST)])
    return rows


async def _owner(callback: CallbackQuery) -> bool:
    await callback.answer()
    return is_bot_owner(callback.from_user.id)


async def _edit(callback: CallbackQuery, text: str, markup: InlineKeyboardMarkup) -> None:
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text, reply_markup=markup)


def _add_text(error: str | None = None) -> str:
    text = (
        "➕ <b>Добавить плагин</b>\n\n"
        "Пришлите загрузчик, который скачали на сайте в разделе «Мои плагины».\n"
        "Это делается один раз: дальше покупки и обновления придут сами."
    )
    return f"{text}\n\n❌ <b>Не получилось</b>\n{html.escape(error)}" if error else text


@router.callback_query(F.data == ADD)
async def show_add(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _owner(callback):
        return
    await state.set_state(PluginManagerSG.waiting_file)
    await state.set_data({"prompt_id": callback.message.message_id if callback.message else None})
    await _edit(callback, _add_text(), _markup([_btn("‹ Назад", f"{PREFIX}:back")]))


@router.callback_query(F.data == f"{PREFIX}:back")
async def leave_add(callback: CallbackQuery, state: FSMContext) -> None:
    if await state.get_state() == PluginManagerSG.waiting_file.state:
        await state.clear()
    from telegram.bot import _handle_plugins_list

    await _handle_plugins_list(callback)


def _rows(report: licensing.Report) -> str:
    rows = [f"🧩 {html.escape(name)} {version}" for name, version, _ in report.installed]
    rows += [f"⏳ {html.escape(name)}: готовится, бот поставит его сам" for name in report.preparing]
    rows += [f"❌ {html.escape(name)}: {html.escape(reason)}" for name, reason in report.failed]
    return "\n".join(rows)


async def _install(message: Message, bot: Bot) -> str:
    document = message.document
    name = (document.file_name or "").lower() if document else ""
    is_loader = name.endswith(licensing.LOADER_EXTENSION)
    if document is None or not (is_loader or (installer.files_allowed() and name.endswith(EXTENSION))):
        raise PluginError("Нужен файл-загрузчик с сайта.")
    if (document.file_size or 0) > (licensing.MAX_LOADER_SIZE if is_loader else MAX_PACKAGE_SIZE):
        raise PluginError("Файл слишком большой.")
    try:
        buffer = await bot.download(document)
    except Exception as error:
        raise PluginError("Не удалось скачать файл. Пришлите его ещё раз.") from error
    if buffer is None:
        raise PluginError("Не удалось скачать файл. Пришлите его ещё раз.")
    if is_loader and message.from_user is not None:
        me = await bot.me()
        report = await licensing.activate(buffer.read(), message.from_user.id, me.id, me.username or "")
        text = f"✅ <b>Загрузчик добавлен</b>\n\n{_rows(report)}"
        return f"{text}\n\n{_RESTARTS}" if report.installed else text
    result = await asyncio.to_thread(installer.install, buffer.read(), broken=frozenset(registry.load_errors()))
    title = "Плагин обновлён" if result.previous_version else "Плагин установлен"
    return f"✅ <b>{title}</b>\n\n🧩 {html.escape(result.manifest.name)} {result.manifest.version}\n\n{_RESTARTS}"


@router.message(PluginManagerSG.waiting_file)
async def receive_file(message: Message, bot: Bot, state: FSMContext) -> None:
    if message.from_user is None or not is_bot_owner(message.from_user.id):
        await state.clear()
        return
    prompt_id = (await state.get_data()).get("prompt_id")
    back = _markup([_btn("‹ Назад", f"{PREFIX}:back")])
    try:
        text = await _install(message, bot)
    except PluginError as error:
        text, markup = _add_text(str(error)), back
    except Exception:
        logger.exception("Plugin installation failed")
        text, markup = _add_text("Не удалось установить плагин. Подробности в журнале бота."), back
    else:
        await state.clear()
        markup = _markup([_btn("‹ Назад", PLUGINS_LIST)])
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass
    if prompt_id:
        try:
            await bot.edit_message_text(text, chat_id=message.chat.id, message_id=prompt_id, reply_markup=markup)
            return
        except TelegramBadRequest as error:
            if "not modified" in str(error).lower():
                return
    sent = await bot.send_message(message.chat.id, text, reply_markup=markup)
    if await state.get_state() == PluginManagerSG.waiting_file.state:
        await state.update_data(prompt_id=sent.message_id)


@router.callback_query(F.data == LIST)
async def show_installed(callback: CallbackQuery) -> None:
    if not await _owner(callback):
        return
    errors = registry.load_errors()
    rows = [
        [_btn(f"🧩 {plugin.name} {plugin.version}", f"{CARD}{plugin.slug}",
              "danger" if plugin.slug in errors else None)]
        for plugin in installer.installed()
    ]
    text = "🗂 <b>Установленные плагины</b>"
    if not rows:
        text += "\n\nПлагинов пока нет."
    if licensing.connected():
        rows.append([_btn("🔄 Проверить обновления", CHECK)])
    await _edit(callback, text, _markup(*rows, [_btn("‹ Назад", PLUGINS_LIST)]))


@router.callback_query(F.data == CHECK)
async def check_updates(callback: CallbackQuery) -> None:
    if not await _owner(callback):
        return
    back = _markup([_btn("‹ Назад", LIST)])
    try:
        report = await licensing.refresh()
    except PluginError as error:
        await _edit(callback, f"❌ <b>Не получилось</b>\n\n{html.escape(str(error))}", back)
        return
    text = "🔄 <b>Проверка обновлений</b>\n\n" + (_rows(report) or "Новых версий нет.")
    if report.installed:
        text += f"\n\n{_RESTARTS}"
    await _edit(callback, text, back)


def _find(slug: str) -> installer.InstalledPlugin | None:
    return next((plugin for plugin in installer.installed() if plugin.slug == slug), None)


@router.callback_query(F.data.startswith(CARD))
async def show_card(callback: CallbackQuery) -> None:
    if not await _owner(callback):
        return
    plugin = _find((callback.data or "")[len(CARD):])
    if plugin is None:
        await show_installed(callback)
        return
    error = registry.load_errors().get(plugin.slug)
    text = f"🧩 <b>{html.escape(plugin.name)}</b>\n\n📦 Версия: <code>{plugin.version}</code>"
    if error:
        text += f"\n\n❌ Плагин не запустился: {html.escape(error)}"
    await _edit(callback, text, _markup(
        [_btn("🗑 Удалить плагин", f"{REMOVE}{plugin.slug}", "danger")],
        [_btn("‹ Назад", LIST)],
    ))


@router.callback_query(F.data.startswith(REMOVE))
async def confirm_remove(callback: CallbackQuery) -> None:
    if not await _owner(callback):
        return
    plugin = _find((callback.data or "")[len(REMOVE):])
    if plugin is None:
        await show_installed(callback)
        return
    await _edit(
        callback,
        f"🗑 <b>Удалить {html.escape(plugin.name)}?</b>\n\n"
        "Настройки, лоты и история заказов сохранятся. Чтобы вернуть плагин, пришлите боту новый загрузчик с сайта.\n\n"
        "⚠️ Пока плагина нет, бот не ведёт его заказы, в том числе уже начатые.",
        _markup(
            [_btn("🗑 Удалить", f"{REMOVE_YES}{plugin.slug}", "danger")],
            [_btn("‹ Назад", f"{CARD}{plugin.slug}")],
        ),
    )


@router.callback_query(F.data.startswith(REMOVE_YES))
async def do_remove(callback: CallbackQuery) -> None:
    if not await _owner(callback):
        return
    try:
        plugin = await asyncio.to_thread(installer.remove, (callback.data or "")[len(REMOVE_YES):])
    except PluginError:
        await show_installed(callback)
        return
    await _edit(
        callback,
        f"✅ <b>{html.escape(plugin.name)} удалён</b>\n\nБот перезапускается, это займёт до минуты.",
        _markup([_btn("‹ Назад", PLUGINS_LIST)]),
    )
