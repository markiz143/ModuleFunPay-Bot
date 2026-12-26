import logging
import time
import asyncio
import html
from io import BytesIO

from aiogram import Router, F, Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery, Message,
    InlineKeyboardMarkup, InlineKeyboardButton, LinkPreviewOptions,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select

from database.models import AccountStatus, FunPayAccount, MessageLog, OrderLog
from database.session import get_session
from services.account_service import AccountService
from services.funpay_message_limits import FunPayMessageLimitError, validate_funpay_message
from telegram.locales import get_strings
from telegram.refund_confirm import delete_later, refund_confirm_row, refund_confirm_text

logger = logging.getLogger("handlers.notification_callbacks")

router = Router()


class BuyerReplyState(StatesGroup):
    waiting_message = State()


_ACCOUNT_UNAVAILABLE_ALERT = "Аккаунт больше недоступен."
_ACCOUNT_ACTION_FAILED_ALERT = "Не удалось выполнить действие. Повторите позже."
_HISTORY_MESSAGE_LIMIT = 4000
_HISTORY_CODE_CHUNK_LIMIT = 3000
_history_request_versions: dict[int, int] = {}
_history_message_groups: dict[int, tuple[int, list[tuple[int, int]]]] = {}


def _parse_order_action(
    callback_data: str,
    prefix: str,
) -> tuple[int | None, str]:
    payload = callback_data.removeprefix(prefix)
    parts = payload.split(":", 1)
    if len(parts) == 2 and parts[0].isdigit():
        return int(parts[0]), parts[1]
    return None, payload


def _split_escaped_code_text(
    value: str,
    max_length: int = _HISTORY_CODE_CHUNK_LIMIT,
) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    current_length = 0

    for character in value:
        escaped = html.escape(character)
        if current and current_length + len(escaped) > max_length:
            chunks.append("".join(current))
            current = []
            current_length = 0
        current.append(escaped)
        current_length += len(escaped)

    if current or not chunks:
        chunks.append("".join(current))
    return chunks


def _pack_history_parts(
    header: str,
    blocks: list[str],
    max_length: int = _HISTORY_MESSAGE_LIMIT,
) -> list[str]:
    parts: list[str] = []
    current = header

    for block in blocks:
        if current != header and len(current) + len(block) > max_length:
            parts.append(current.rstrip())
            current = header
        current += block

    if current != header:
        parts.append(current.rstrip())
    return parts


def _begin_history_request(user_id: int) -> int:
    version = _history_request_versions.get(user_id, 0) + 1
    _history_request_versions[user_id] = version
    return version


def _is_latest_history_request(user_id: int, version: int) -> bool:
    return _history_request_versions.get(user_id) == version


def _history_close_markup(user_id: int, version: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text="❌ Закрыть",
            callback_data=f"ntf_close_history:{user_id}:{version}",
            style="danger",
        )
    )
    return builder.as_markup()


def _is_moderator_message(msg: dict, interlocutor_id: object, interlocutor_username: str | None) -> bool:
    author_id = msg.get("author_id")
    if interlocutor_id not in (None, "", 0) and author_id not in (None, ""):
        return str(author_id) != str(interlocutor_id)
    author_name = str(msg.get("author_name") or "").strip()
    partner = str(interlocutor_username or "").strip()
    return bool(author_name and partner and author_name.casefold() != partner.casefold())


def _build_history_parts(
    title: str,
    messages: list[dict],
    fp_account,
    interlocutor_username: str | None,
    interlocutor_id: object = None,
    looking: str = "",
) -> list[str]:
    from bs4 import BeautifulSoup

    header = f"📜 <b>{html.escape(title)}</b>\n\n{looking}"
    blocks: list[str] = []

    for msg in messages[-15:]:
        author_id = msg.get("author_id")
        by_bot = msg.get("by_bot", False)

        if author_id == fp_account.id:
            author = (
                "<i><b>🤖 Вы (MODULE):</b></i> "
                if by_bot
                else "<i><b>😎 Вы:</b></i> "
            )
        elif author_id == 0:
            author = "<i><b>🔰 FunPay:</b></i> "
        elif _is_moderator_message(msg, interlocutor_id, interlocutor_username):
            author_name = msg.get("author_name") or "FunPay"
            author = f"<i><b>🔰 {html.escape(str(author_name))} (МОДЕР):</b></i> "
        else:
            author_name = (
                msg.get("author_name")
                or interlocutor_username
                or "Покупатель"
            )
            author = f"<i><b>👤 {html.escape(str(author_name))}:</b></i> "

        time_str = ""
        if msg.get("time"):
            time_str = f"<i>({html.escape(str(msg['time']))})</i> "

        parser = BeautifulSoup(msg.get("html", ""), "lxml")
        if image_tag := parser.find("a", {"class": "chat-img-link"}):
            image_link = image_tag.get("href")
            if image_link and not image_link.startswith("http"):
                image_link = f"https://funpay.com{image_link}"
            if image_link:
                safe_image_link = html.escape(str(image_link), quote=True)
                blocks.append(
                    f"{time_str}{author}<a href='{safe_image_link}'>"
                    "📷 Изображение</a>\n\n"
                )
            else:
                blocks.append(f"{time_str}{author}📷 Изображение\n\n")
            continue

        raw_text = str(msg.get("text") or "")
        for index, escaped_text in enumerate(_split_escaped_code_text(raw_text)):
            prefix = f"{time_str}{author}" if index == 0 else ""
            blocks.append(f"{prefix}<code>{escaped_text}</code>\n\n")

    return _pack_history_parts(header, blocks)


async def _delete_history_group(bot: Bot, user_id: int) -> None:
    group = _history_message_groups.pop(user_id, None)
    if not group:
        return
    _, messages = group
    for chat_id, message_id in messages:
        try:
            await bot.delete_message(chat_id, message_id)
        except Exception:
            pass


async def _send_history_parts(
    callback: CallbackQuery,
    bot: Bot,
    parts: list[str],
    version: int,
) -> None:
    user_id = callback.from_user.id
    if not _is_latest_history_request(user_id, version):
        return

    await _delete_history_group(bot, user_id)
    markup = _history_close_markup(user_id, version)
    sent_messages: list[tuple[int, int]] = []

    for part in parts:
        if not _is_latest_history_request(user_id, version):
            for chat_id, message_id in sent_messages:
                try:
                    await bot.delete_message(chat_id, message_id)
                except Exception:
                    pass
            return
        sent = await bot.send_message(
            callback.message.chat.id,
            part,
            parse_mode="HTML",
            reply_markup=markup,
        )
        message_id = getattr(sent, "message_id", None)
        if message_id is not None:
            sent_messages.append((callback.message.chat.id, message_id))

    _history_message_groups[user_id] = (version, sent_messages)


async def _get_account_by_order(
    worker_manager,
    user_id: int,
    order_id: str,
    preferred_account_id: int | None = None,
):
    async with get_session() as session:
        account_ids: list[int] = []
        if preferred_account_id is not None:
            account_ids = [preferred_account_id]
        else:
            owner_result = await session.execute(
                select(OrderLog.account_id)
                .join(FunPayAccount, FunPayAccount.id == OrderLog.account_id)
                .where(
                    OrderLog.order_id == order_id,
                    FunPayAccount.user_id == user_id,
                )
                .order_by(OrderLog.id.desc())
            )
            account_ids = list(dict.fromkeys(owner_result.scalars().all()))

        query = select(FunPayAccount).where(FunPayAccount.user_id == user_id)
        if account_ids:
            query = query.where(FunPayAccount.id.in_(account_ids))
        result = await session.execute(query)
        loaded_accounts = result.scalars().all()
        if account_ids:
            accounts_by_id = {account.id: account for account in loaded_accounts}
            accounts = [
                accounts_by_id[account_id]
                for account_id in account_ids
                if account_id in accounts_by_id
            ]
        else:
            accounts = loaded_accounts

        for acc in accounts:
            if worker_manager is None:
                continue
            worker = worker_manager._account_workers.get(acc.id)
            if not worker:
                continue

            fp_account = worker.get("fp_account")
            if not fp_account:
                continue

            try:
                order_details = await asyncio.to_thread(
                    fp_account.get_order_details,
                    order_id,
                )
                chat_id = order_details.get("chat_id")
                if chat_id:
                    return (acc.id, fp_account, chat_id)
            except Exception as e:
                logger.debug(f"Заказ {order_id} не найден в аккаунте {acc.id}: {e}")
                continue

    return None


async def _get_account_by_chat(
    worker_manager,
    user_id: int,
    chat_id: str,
    preferred_account_id: int | None = None,
):
    if worker_manager is None:
        return None

    async with get_session() as session:
        account_ids: list[int] = []
        if preferred_account_id is not None:
            account_ids = [preferred_account_id]
        else:
            owner_result = await session.execute(
                select(MessageLog.account_id)
                .join(FunPayAccount, FunPayAccount.id == MessageLog.account_id)
                .where(
                    MessageLog.chat_id == str(chat_id),
                    FunPayAccount.user_id == user_id,
                )
                .order_by(MessageLog.id.desc())
            )
            account_ids = list(dict.fromkeys(owner_result.scalars().all()))

        query = select(FunPayAccount).where(FunPayAccount.user_id == user_id)
        if account_ids:
            query = query.where(FunPayAccount.id.in_(account_ids))
        result = await session.execute(query)
        loaded_accounts = result.scalars().all()

    if account_ids:
        accounts_by_id = {account.id: account for account in loaded_accounts}
        accounts = [
            accounts_by_id[account_id]
            for account_id in account_ids
            if account_id in accounts_by_id
        ]
    else:
        accounts = loaded_accounts

    for account in accounts:
        worker = worker_manager._account_workers.get(account.id)
        fp_account = worker.get("fp_account") if worker else None
        if fp_account is None:
            continue

        if account_ids:
            return account.id, fp_account

        try:
            await asyncio.to_thread(_chat_history_retry, fp_account, chat_id)
        except Exception as error:
            logger.debug(
                "Чат %s не найден в аккаунте %s: %s",
                chat_id,
                account.id,
                error,
            )
            continue
        return account.id, fp_account

    return None


async def _render_saved_message_template(
    session,
    fp_account,
    account_id: int,
    template_text: str,
    chat_id,
    *,
    order_id: str | None = None,
) -> str:
    from database.models import AccountSettings, MessageLog
    from workers.event_handlers import _apply_template_vars

    resolved_order_id = order_id
    details = {}
    if resolved_order_id:
        try:
            details = await asyncio.to_thread(
                fp_account.get_order_details,
                resolved_order_id,
            )
        except Exception as exc:
            logger.debug(
                "Не удалось получить данные заказа %s для шаблона: %s",
                resolved_order_id,
                exc,
            )

    chat_name = (
        details.get("buyer")
        or details.get("username")
        or details.get("chat_name")
        or ""
    )
    if not chat_name and chat_id:
        result = await session.execute(
            select(MessageLog.chat_name)
            .where(
                MessageLog.account_id == account_id,
                MessageLog.chat_id == str(chat_id),
            )
            .order_by(MessageLog.id.desc())
            .limit(1)
        )
        chat_name = result.scalar_one_or_none() or ""

    # Прошлый заказ не подставляем: только если действие передало его номер.
    needs_order_fallback = bool(
        resolved_order_id
        and (
            not (details.get("buyer") or details.get("username") or details.get("chat_name"))
            or not (details.get("lot_name") or details.get("title") or details.get("description"))
            or (
                details.get("price") is None
                and details.get("seller_amount") is None
            )
        )
    )
    if needs_order_fallback:
        result = await session.execute(
            select(OrderLog)
            .where(
                OrderLog.account_id == account_id,
                OrderLog.order_id == resolved_order_id,
            )
            .limit(1)
        )
        order_log = result.scalar_one_or_none()
        if order_log:
            details.setdefault("order_id", order_log.order_id)
            details.setdefault("buyer", order_log.buyer)
            details.setdefault("lot_name", order_log.lot_name)
            details.setdefault("price", order_log.amount)
            chat_name = chat_name or order_log.buyer or ""

    settings_result = await session.execute(
        select(AccountSettings.timezone_offset).where(
            AccountSettings.account_id == account_id
        )
    )
    timezone_offset = settings_result.scalar_one_or_none()
    if timezone_offset is None:
        timezone_offset = 3.0

    price = details.get("price")
    if price is None:
        price = details.get("seller_amount", "")
    title = (
        details.get("lot_name")
        or details.get("title")
        or details.get("description")
        or ""
    )
    return _apply_template_vars(
        template_text,
        {
            "username": chat_name,
            "chat_id": str(chat_id or ""),
            "chat_name": chat_name,
            "order_id": str(resolved_order_id or details.get("order_id") or ""),
            "order_title": title,
            "amount": str(price),
        },
        fp_account,
        tz_offset=float(timezone_offset),
    )


async def _get_account_by_name(worker_manager, user_id: int, account_name: str):
    async with get_session() as session:
        result = await session.execute(
            select(FunPayAccount).where(FunPayAccount.user_id == user_id)
        )
        accounts = result.scalars().all()

        for acc in accounts:
            worker = worker_manager._account_workers.get(acc.id)
            if not worker:
                continue

            fp_account = worker.get("fp_account")
            if not fp_account:
                continue

            if fp_account.username == account_name:
                return (acc.id, fp_account)

    return None


async def _get_db_account_by_name(user_id: int, account_name: str):
    async with get_session() as session:
        result = await session.execute(
            select(FunPayAccount).where(
                FunPayAccount.user_id == user_id,
                FunPayAccount.username == account_name,
            )
        )
        return result.scalar_one_or_none()


class _AnsweredCallback:
    def __init__(self, callback: CallbackQuery, data: str):
        self.data = data
        self.from_user = callback.from_user
        self.message = callback.message
        self.id = getattr(callback, "id", None)

    async def answer(self, *args, **kwargs):
        return None


def _get_account_by_id(worker_manager, account_id: int):
    worker = worker_manager._account_workers.get(account_id)
    if worker:
        return worker.get("fp_account")
    return None


_TRANSIENT_MARKERS = (
    "Ошибка прокси", "timed out", "Max retries exceeded", "Connection aborted",
    "RemoteDisconnected", "Connection reset", "Bad Gateway",
)
_NOT_SENT_MARKERS = ("Ошибка прокси", "Unable to connect", "ConnectTimeout", "connect timeout")


def _is_transient_network_error(error: Exception) -> bool:
    text = str(error)
    return any(marker in text for marker in _TRANSIENT_MARKERS)


def _surely_not_sent(error: Exception) -> bool:
    # Запрос не дошёл до FunPay: повтор безопасен.
    text = str(error)
    return any(marker in text for marker in _NOT_SENT_MARKERS)


class MessageDeliveryUnknown(Exception):
    pass


def _chat_history_retry(fp_account, chat_id, attempts: int = 3) -> dict:
    for attempt in range(attempts):
        try:
            return fp_account.get_chat_history(chat_id)
        except Exception as error:
            if not _is_transient_network_error(error) or attempt == attempts - 1:
                raise
            logger.info("История чата: сбой сети, повтор %s: %s", attempt + 2, type(error).__name__)
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError("unreachable")


def _looking_lot_line(fp_account, chat_id) -> str:
    try:
        looking = fp_account.get_chat_looking_lot(chat_id) or {}
    except Exception as error:
        logger.info("История чата: лот покупателя не получен: %s", type(error).__name__)
        return ""
    title = str(looking.get("text") or "").strip()
    if not title:
        return ""
    label = "👁 Сейчас смотрит:"
    link = str(looking.get("link") or "")
    if link.startswith("https://funpay.com/"):
        return f"{label} <a href='{html.escape(link, quote=True)}'>{html.escape(title)}</a>\n\n"
    return f"{label} <b>{html.escape(title)}</b>\n\n"


def _history_with_looking(fp_account, chat_id) -> tuple[dict, str]:
    return _chat_history_retry(fp_account, chat_id), _looking_lot_line(fp_account, chat_id)


def _message_landed(fp_account, chat_id, text: str) -> bool:
    history = _chat_history_retry(fp_account, chat_id, attempts=2)
    own_id = str(getattr(fp_account, "id", ""))
    wanted = (text or "").strip()
    return any(
        str(item.get("author_id")) == own_id and (item.get("text") or "").strip() == wanted
        for item in (history.get("messages") or [])[-15:]
    )


def _send_message_reliably(fp_account, chat_id, text: str, attempts: int = 3) -> dict:
    for attempt in range(attempts):
        try:
            return fp_account.send_message(chat_id, text)
        except Exception as error:
            if not _is_transient_network_error(error) or attempt == attempts - 1:
                raise
            if not _surely_not_sent(error):
                try:
                    if _message_landed(fp_account, chat_id, text):
                        return {"success": True, "message_id": None}
                except Exception as check_error:
                    raise MessageDeliveryUnknown(str(error)) from check_error
            logger.info("Отправка сообщения: сбой сети, повтор %s: %s", attempt + 2, type(error).__name__)
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError("unreachable")


PROXY_FAILED_TEXT = (
    "❌ Прокси аккаунта сейчас не отвечает. "
    "Попробуйте ещё раз через минуту. Если повторяется — смените прокси в настройках аккаунта."
)


@router.callback_query(F.data.startswith("ntf_chat:"))
async def handle_open_chat(callback: CallbackQuery, bot: Bot, **kwargs):
    worker_manager = kwargs.get("worker_manager")
    try:
        s = get_strings(callback.from_user.id)
        order_id = callback.data.split(":", 1)[1]
        result = await _get_account_by_order(worker_manager, callback.from_user.id, order_id)

        if not result:
            await callback.answer(s.err_account_not_found, show_alert=True)
            return

        account_id, fp_account, chat_id = result

        try:
            messages = await asyncio.to_thread(
                _chat_history_retry,
                fp_account,
                chat_id,
            )
            if not messages:
                await callback.answer("📭 История чата пуста")
                return

            text = f"💬 <b>Чат по заказу #{order_id}</b>\n\n"
            for msg in messages[-10:]:
                author = "Вы" if msg["author_id"] == fp_account.id else "Покупатель"
                msg_text = html.escape((msg["text"] or "")[:100])
                text += f"<b>{author}:</b> {msg_text}\n\n"

            builder = InlineKeyboardBuilder()
            builder.row(InlineKeyboardButton(text="✏️ Написать", callback_data=f"ntf_write:{order_id}"))
            builder.row(InlineKeyboardButton(text="🔗 Открыть на FunPay", url=f"https://funpay.com/orders/{order_id}/"))

            await bot.send_message(callback.message.chat.id, text, reply_markup=builder.as_markup())
            await callback.answer()

        except Exception as e:
            logger.error(f"Ошибка получения истории чата: {e}")
            await callback.answer(s.err_something_wrong, show_alert=True)

    except Exception as e:
        logger.error(f"Ошибка в handle_open_chat: {e}")
        s = get_strings(callback.from_user.id)
        await callback.answer(s.err_something_wrong, show_alert=True)


@router.callback_query(F.data.startswith("ntf_order:"))
async def handle_order_details(callback: CallbackQuery, bot: Bot, **kwargs):
    markup = getattr(callback.message, "reply_markup", None)
    confirm_data = callback.data.replace("ntf_order:", "ntf_refund_confirm:", 1)
    if markup and any(
        button.callback_data == confirm_data
        for row in markup.inline_keyboard for button in row
    ):
        await handle_refund_cancel(callback, bot)
        return
    worker_manager = kwargs.get("worker_manager")
    try:
        s = get_strings(callback.from_user.id)
        order_id = callback.data.split(":", 1)[1]
        result = await _get_account_by_order(worker_manager, callback.from_user.id, order_id)

        if not result:
            await callback.answer(s.err_account_not_found, show_alert=True)
            return

        account_id, fp_account, chat_id = result

        try:
            details = await asyncio.to_thread(
                fp_account.get_order_details,
                order_id,
            )

            text = f"📦 <b>Заказ #{order_id}</b>\n\n"
            text += f"<b>Лот:</b> {details.get('lot_name', 'Неизвестно')}\n"
            text += f"<b>Покупатель:</b> {details.get('buyer', 'Неизвестно')}\n"
            text += f"<b>Сумма:</b> {details.get('price', 0)} {details.get('currency', '₽')}\n"
            text += f"<b>Количество:</b> {details.get('quantity', 1)}\n"
            text += f"<b>Дата:</b> {details.get('date', 'Неизвестно')}\n"
            text += f"<b>Статус:</b> "

            status = details.get('status', 'paid')
            if status == 'paid':
                text += "🟢 Активен\n"
            elif status == 'closed':
                text += "✅ Завершён\n"
            elif status == 'refunded':
                text += "🔴 Возврат\n"

            builder = InlineKeyboardBuilder()
            builder.row(
                InlineKeyboardButton(text="💬 Чат", callback_data=f"ntf_chat:{order_id}"),
                InlineKeyboardButton(text="✏️ Написать", callback_data=f"ntf_write:{order_id}")
            )
            builder.row(InlineKeyboardButton(text="🔗 Открыть на FunPay", url=f"https://funpay.com/orders/{order_id}/"))

            await bot.send_message(callback.message.chat.id, text, reply_markup=builder.as_markup())
            await callback.answer()

        except Exception as e:
            logger.error(f"Ошибка получения деталей заказа: {e}")
            await callback.answer(s.err_something_wrong, show_alert=True)

    except Exception as e:
        logger.error(f"Ошибка в handle_order_details: {e}")
        s = get_strings(callback.from_user.id)
        await callback.answer(s.err_something_wrong, show_alert=True)


@router.callback_query(F.data.startswith("ntf_write:"))
async def handle_write_message(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    **kwargs,
):
    worker_manager = kwargs.get("worker_manager")
    try:
        s = get_strings(callback.from_user.id)
        preferred_account_id, order_id = _parse_order_action(
            callback.data,
            "ntf_write:",
        )
        result = await _get_account_by_order(
            worker_manager,
            callback.from_user.id,
            order_id,
            preferred_account_id,
        )

        if not result:
            await callback.answer(s.err_account_not_found, show_alert=True)
            return

        account_id, fp_account, chat_id = result

        await state.set_state(BuyerReplyState.waiting_message)
        await state.set_data({
            "account_id": account_id,
            "chat_id": chat_id,
            "order_id": order_id,
        })

        builder = InlineKeyboardBuilder()
        builder.add(InlineKeyboardButton(text="❌ Отмена", callback_data=f"ntf_cancel_reply:{callback.from_user.id}"))

        prompt_msg = await bot.send_message(
            callback.message.chat.id,
            s.notif_cb_write_buyer + ":\n\nОтправьте текст, который хотите передать.",
            parse_mode="HTML",
            reply_markup=builder.as_markup()
        )

        await state.update_data(prompt_message_id=prompt_msg.message_id)

        await callback.answer()

    except Exception as e:
        logger.error(f"Ошибка в handle_write_message: {e}")
        s = get_strings(callback.from_user.id)
        await callback.answer(s.err_something_wrong, show_alert=True)


@router.callback_query(F.data.startswith("ntf_templates:"))
async def handle_templates(callback: CallbackQuery, bot: Bot, **kwargs):
    worker_manager = kwargs.get("worker_manager")
    try:
        s = get_strings(callback.from_user.id)
        preferred_account_id, order_id = _parse_order_action(
            callback.data,
            "ntf_templates:",
        )
        account_id = preferred_account_id
        if account_id is not None:
            async with get_session() as session:
                owned_account = (
                    await session.execute(
                        select(FunPayAccount).where(
                            FunPayAccount.id == account_id,
                            FunPayAccount.user_id == callback.from_user.id,
                        )
                    )
                ).scalar_one_or_none()
            if owned_account is None:
                await callback.answer(
                    s.err_account_not_found,
                    show_alert=True,
                )
                return
        else:
            result = await _get_account_by_order(
                worker_manager,
                callback.from_user.id,
                order_id,
            )
            if not result:
                await callback.answer(
                    s.err_account_not_found,
                    show_alert=True,
                )
                return
            account_id = result[0]

        from database.models import MessageTemplate
        async with get_session() as session:
            tmpl_result = await session.execute(
                select(MessageTemplate).where(
                    MessageTemplate.account_id == account_id,
                    MessageTemplate.is_active == True
                ).order_by(MessageTemplate.name)
            )
            templates = tmpl_result.scalars().all()

            if not templates:
                await callback.answer("📋 Заготовок пока нет. Добавьте их: Настройки → Общение → Заготовки.", show_alert=True)
                return

            text = "📋 <b>Заготовки:</b>"
            builder = InlineKeyboardBuilder()

            for tmpl in templates[:10]:
                builder.row(InlineKeyboardButton(
                    text=f"📤 {tmpl.name}",
                    callback_data=(
                        f"ntf_send_tmpl:{account_id}:{order_id}:{tmpl.id}"
                    ),
                ))

            builder.row(InlineKeyboardButton(text="❌ Отмена", callback_data="ntf_cancel_templates"))

            await bot.send_message(callback.message.chat.id, text, reply_markup=builder.as_markup(), parse_mode="HTML")
            await callback.answer()

    except Exception as e:
        logger.error(f"Ошибка в handle_templates: {e}")
        s = get_strings(callback.from_user.id)
        await callback.answer(s.err_something_wrong, show_alert=True)


@router.callback_query(F.data.startswith("ntf_history:"))
async def handle_history(callback: CallbackQuery, bot: Bot, **kwargs):
    worker_manager = kwargs.get("worker_manager")
    user_id = callback.from_user.id
    version = _begin_history_request(user_id)
    await callback.answer()
    try:
        s = get_strings(callback.from_user.id)
        order_id = callback.data.split(":", 1)[1]
        result = await _get_account_by_order(worker_manager, user_id, order_id)

        if not result:
            if _is_latest_history_request(user_id, version):
                await bot.send_message(callback.message.chat.id, s.err_account_not_found)
            return

        _, fp_account, chat_id = result

        try:
            chat_history, looking = await asyncio.to_thread(
                _history_with_looking,
                fp_account,
                chat_id,
            )
            if not _is_latest_history_request(user_id, version):
                return
            messages = chat_history.get("messages", [])
            interlocutor_username = chat_history.get("interlocutor_username")

            if not messages:
                await bot.send_message(callback.message.chat.id, "📭 История чата пуста")
                return

            parts = _build_history_parts(
                f"История чата (заказ #{order_id})",
                messages,
                fp_account,
                interlocutor_username,
                interlocutor_id=chat_history.get("interlocutor_id"),
                looking=looking,
            )
            await _send_history_parts(callback, bot, parts, version)

        except Exception as e:
            logger.error(f"Ошибка получения истории: {e}")
            if _is_latest_history_request(user_id, version):
                await bot.send_message(callback.message.chat.id, s.err_something_wrong)

    except Exception as e:
        logger.error(f"Ошибка в handle_history: {e}")
        if _is_latest_history_request(user_id, version):
            s = get_strings(user_id)
            await bot.send_message(callback.message.chat.id, s.err_something_wrong)


@router.callback_query(F.data.startswith("ntf_refund:"))
async def handle_refund(callback: CallbackQuery, bot: Bot, **kwargs):
    try:
        s = get_strings(callback.from_user.id)
        account_id, order_id = _parse_order_action(
            callback.data,
            "ntf_refund:",
        )
        action_payload = f"{account_id}:{order_id}" if account_id is not None else order_id

        builder = InlineKeyboardBuilder()
        builder.row(*refund_confirm_row(
            f"ntf_refund_confirm:{action_payload}",
            f"ntf_refund_cancel:{action_payload}",
        ))

        await bot.send_message(
            callback.message.chat.id,
            refund_confirm_text(order_id),
            reply_markup=builder.as_markup(),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        await callback.answer()

    except Exception as e:
        logger.error(f"Ошибка в handle_refund: {e}")
        s = get_strings(callback.from_user.id)
        await callback.answer(s.err_something_wrong, show_alert=True)


@router.callback_query(F.data.startswith("ntf_refund_cancel:"))
async def handle_refund_cancel(callback: CallbackQuery, bot: Bot, **kwargs):
    try:
        await bot.delete_message(callback.message.chat.id, callback.message.message_id)
        await callback.answer()
    except Exception as error:
        logger.warning("Could not dismiss refund prompt: %s", type(error).__name__)
        await callback.answer("Не удалось закрыть сообщение. Попробуйте ещё раз.", show_alert=True)


@router.callback_query(F.data.startswith("ntf_chat_id:"))
async def handle_open_chat_by_id(callback: CallbackQuery, bot: Bot, **kwargs):
    worker_manager = kwargs.get("worker_manager")
    try:
        s = get_strings(callback.from_user.id)
        preferred_account_id, chat_id = _parse_order_action(
            callback.data,
            "ntf_chat_id:",
        )
        account_result = await _get_account_by_chat(
            worker_manager,
            callback.from_user.id,
            chat_id,
            preferred_account_id,
        )
        if not account_result:
            await callback.answer(s.err_account_not_found, show_alert=True)
            return
        account_id, fp_account = account_result

        try:
            messages = await asyncio.to_thread(
                _chat_history_retry,
                fp_account,
                chat_id,
            )
            if not messages:
                await callback.answer("📭 История чата пуста")
                return

            text = f"💬 <b>Чат {chat_id}</b>\n\n"
            for msg in messages[-10:]:
                author = "Вы" if msg["author_id"] == fp_account.id else "Собеседник"
                msg_text = html.escape((msg["text"] or "")[:100])
                text += f"<b>{author}:</b> {msg_text}\n\n"

            builder = InlineKeyboardBuilder()
            builder.row(InlineKeyboardButton(
                text="✏️ Ответить",
                callback_data=f"ntf_reply:{account_id}:{chat_id}",
            ))

            await bot.send_message(callback.message.chat.id, text, reply_markup=builder.as_markup())
            await callback.answer()

        except Exception as e:
            logger.error(f"Ошибка получения чата: {e}")
            await callback.answer(s.err_something_wrong, show_alert=True)

    except Exception as e:
        logger.error(f"Ошибка в handle_open_chat_by_id: {e}")
        s = get_strings(callback.from_user.id)
        await callback.answer(s.err_something_wrong, show_alert=True)


@router.callback_query(F.data.startswith("ntf_reply:"))
async def handle_reply(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    **kwargs,
):
    worker_manager = kwargs.get("worker_manager")
    try:
        s = get_strings(callback.from_user.id)
        preferred_account_id, chat_id = _parse_order_action(
            callback.data,
            "ntf_reply:",
        )
        account_result = await _get_account_by_chat(
            worker_manager,
            callback.from_user.id,
            chat_id,
            preferred_account_id,
        )
        if not account_result:
            await callback.answer(s.err_account_not_found, show_alert=True)
            return
        account_id, _ = account_result

        await state.set_state(BuyerReplyState.waiting_message)
        await state.set_data({
            "account_id": account_id,
            "chat_id": chat_id,
        })

        builder = InlineKeyboardBuilder()
        builder.add(InlineKeyboardButton(text="❌ Отмена", callback_data=f"ntf_cancel_reply:{callback.from_user.id}"))

        prompt_msg = await bot.send_message(
            callback.message.chat.id,
            s.notif_cb_write_buyer + ":\n\nОтправьте текст или изображение для отправки в чат.",
            parse_mode="HTML",
            reply_markup=builder.as_markup()
        )

        await state.update_data(prompt_message_id=prompt_msg.message_id)

        await callback.answer()

    except Exception as e:
        logger.error(f"Ошибка в handle_reply: {e}")
        s = get_strings(callback.from_user.id)
        await callback.answer(s.err_something_wrong, show_alert=True)


@router.callback_query(F.data.startswith("ntf_templates_chat:"))
async def handle_templates_chat(callback: CallbackQuery, bot: Bot, **kwargs):
    worker_manager = kwargs.get("worker_manager")
    try:
        s = get_strings(callback.from_user.id)
        preferred_account_id, chat_id = _parse_order_action(
            callback.data,
            "ntf_templates_chat:",
        )
        account_result = await _get_account_by_chat(
            worker_manager,
            callback.from_user.id,
            chat_id,
            preferred_account_id,
        )
        if not account_result:
            await callback.answer(s.err_account_not_found, show_alert=True)
            return
        account_id, _ = account_result

        async with get_session() as session:
            from database.models import MessageTemplate
            tmpl_result = await session.execute(
                select(MessageTemplate).where(
                    MessageTemplate.account_id == account_id,
                    MessageTemplate.is_active == True
                ).order_by(MessageTemplate.name)
            )
            templates = tmpl_result.scalars().all()

            if not templates:
                await callback.answer("📋 Заготовок пока нет. Добавьте их: Настройки → Общение → Заготовки.", show_alert=True)
                return

            text = "📋 <b>Заготовки:</b>"
            builder = InlineKeyboardBuilder()

            for tmpl in templates[:10]:
                builder.row(InlineKeyboardButton(
                    text=f"📤 {tmpl.name}",
                    callback_data=f"ntf_send_tmpl_chat:{account_id}:{chat_id}:{tmpl.id}"
                ))

            builder.row(InlineKeyboardButton(text="❌ Отмена", callback_data="ntf_cancel_templates"))

            await bot.send_message(callback.message.chat.id, text, reply_markup=builder.as_markup(), parse_mode="HTML")
            await callback.answer()

    except Exception as e:
        logger.error(f"Ошибка в handle_templates_chat: {e}")
        s = get_strings(callback.from_user.id)
        await callback.answer(s.err_something_wrong, show_alert=True)


@router.callback_query(F.data.startswith("ntf_history_chat:"))
async def handle_history_chat(callback: CallbackQuery, bot: Bot, **kwargs):
    worker_manager = kwargs.get("worker_manager")
    user_id = callback.from_user.id
    version = _begin_history_request(user_id)
    await callback.answer()
    try:
        s = get_strings(user_id)
        preferred_account_id, chat_id = _parse_order_action(
            callback.data,
            "ntf_history_chat:",
        )
        account_result = await _get_account_by_chat(
            worker_manager,
            user_id,
            chat_id,
            preferred_account_id,
        )
        history_result = None
        if account_result:
            _, fp_account = account_result
            chat_history, looking = await asyncio.to_thread(
                _history_with_looking,
                fp_account,
                chat_id,
            )
            history_result = (fp_account, chat_history, looking)

        if not _is_latest_history_request(user_id, version):
            return
        if history_result is None:
            await bot.send_message(callback.message.chat.id, s.err_account_not_found)
            return

        fp_account, chat_history, looking = history_result
        messages = chat_history.get("messages", [])
        interlocutor_username = chat_history.get("interlocutor_username")

        if not messages:
            await bot.send_message(callback.message.chat.id, "📭 История чата пуста")
            return

        parts = _build_history_parts(
            "История чата",
            messages,
            fp_account,
            interlocutor_username,
            interlocutor_id=chat_history.get("interlocutor_id"),
            looking=looking,
        )
        await _send_history_parts(callback, bot, parts, version)

    except Exception as e:
        logger.error(f"Ошибка в handle_history_chat: {e}")
        if _is_latest_history_request(user_id, version):
            s = get_strings(user_id)
            await bot.send_message(
                callback.message.chat.id,
                PROXY_FAILED_TEXT if _is_transient_network_error(e) else s.err_something_wrong,
            )


@router.callback_query(F.data.startswith("ntf_add_items:"))
async def handle_add_items(callback: CallbackQuery, bot: Bot, **kwargs):
    try:
        s = get_strings(callback.from_user.id)
        lot_id = callback.data.split(":", 1)[1]

        text = (
            "📦 <b>Добавление товаров</b>\n\n"
            f"Для добавления товаров в лот #{lot_id} перейдите в раздел "
            "<b>Мои аккаунты</b> → выберите аккаунт → <b>Управление лотами</b>.\n\n"
            "Там вы сможете добавить товары через интерфейс бота."
        )

        await bot.send_message(callback.message.chat.id, text)
        await callback.answer()

    except Exception as e:
        logger.error(f"Ошибка в handle_add_items: {e}")
        s = get_strings(callback.from_user.id)
        await callback.answer(s.err_something_wrong, show_alert=True)


@router.callback_query(F.data.startswith("ntf_lot:"))
async def handle_lot_details(callback: CallbackQuery, bot: Bot, **kwargs):
    worker_manager = kwargs.get("worker_manager")
    try:
        s = get_strings(callback.from_user.id)
        lot_id = int(callback.data.split(":", 1)[1])

        async with get_session() as session:
            result = await session.execute(
                select(FunPayAccount).where(FunPayAccount.user_id == callback.from_user.id)
            )
            accounts = result.scalars().all()

            fp_account = None
            for acc in accounts:
                worker = worker_manager._account_workers.get(acc.id)
                if worker and worker.get("fp_account"):
                    fp_account = worker["fp_account"]
                    break

            if not fp_account:
                await callback.answer(s.err_account_not_found, show_alert=True)
                return

        try:
            lots = await asyncio.to_thread(fp_account.get_lots)
            lot = next((l for l in lots if l["lot_id"] == lot_id), None)

            if not lot:
                await callback.answer(s.err_not_found, show_alert=True)
                return

            text = f"📦 <b>Лот #{lot_id}</b>\n\n"
            text += f"<b>Описание:</b> {lot['description']}\n"
            text += f"<b>Цена:</b> {lot['price']} ₽\n"
            text += f"<b>Статус:</b> {'🟢 Активен' if lot['active'] else '🔴 Неактивен'}\n"

            builder = InlineKeyboardBuilder()
            if lot['url']:
                builder.row(InlineKeyboardButton(text="🔗 Открыть на FunPay", url=f"https://funpay.com{lot['url']}"))

            await bot.send_message(callback.message.chat.id, text, reply_markup=builder.as_markup())
            await callback.answer()

        except Exception as e:
            logger.error(f"Ошибка получения деталей лота: {e}")
            await callback.answer(s.err_something_wrong, show_alert=True)

    except Exception as e:
        logger.error(f"Ошибка в handle_lot_details: {e}")
        s = get_strings(callback.from_user.id)
        await callback.answer(s.err_something_wrong, show_alert=True)


@router.callback_query(F.data.startswith("ntf_reconnect:"))
async def handle_reconnect(callback: CallbackQuery, bot: Bot, state: FSMContext, **kwargs):
    worker_manager = kwargs.get("worker_manager")
    try:
        account_name = callback.data.split(":", 1)[1]
        account = await _get_db_account_by_name(callback.from_user.id, account_name)

        if not account:
            await callback.answer(_ACCOUNT_UNAVAILABLE_ALERT, show_alert=True)
            return

        await callback.answer()

        from telegram.handlers.accounts import _check_account
        from telegram.keyboards.inline import AccountKeyboards

        check_callback = _AnsweredCallback(
            callback,
            f"{AccountKeyboards.PREFIX_CHECK}:{account.id}",
        )
        await _check_account(check_callback, bot, state)

        checked = await AccountService.get_account_by_id(account.id, callback.from_user.id)
        if worker_manager and checked and checked.status == AccountStatus.ACTIVE:
            started = await asyncio.to_thread(worker_manager.restart_account, account.id)
            if not started:
                await bot.send_message(
                    callback.from_user.id,
                    "⚠️ Соединение с FunPay восстановлено, но автоматика ещё "
                    "перезапускается. Бот продолжит восстановление автоматически.",
                )

    except Exception as e:
        logger.error(f"Ошибка в handle_reconnect: {e}")
        await callback.answer(_ACCOUNT_ACTION_FAILED_ALERT, show_alert=True)


@router.callback_query(F.data.startswith("ntf_update_key:"))
async def handle_update_key(callback: CallbackQuery, bot: Bot, state: FSMContext, **kwargs):
    try:
        account_name = callback.data.split(":", 1)[1]
        account = await _get_db_account_by_name(callback.from_user.id, account_name)

        if not account:
            await callback.answer(_ACCOUNT_UNAVAILABLE_ALERT, show_alert=True)
            return

        await callback.answer()

        from telegram.handlers.accounts import _start_change_key
        from telegram.keyboards.inline import AccountKeyboards

        key_callback = _AnsweredCallback(
            callback,
            f"{AccountKeyboards.PREFIX_CHANGE_KEY}:{account.id}",
        )
        await _start_change_key(key_callback, bot, state)

    except Exception as e:
        logger.error(f"Ошибка в handle_update_key: {e}")
        await callback.answer(_ACCOUNT_ACTION_FAILED_ALERT, show_alert=True)


@router.callback_query(F.data.startswith("ntf_account:"))
async def handle_account_details(callback: CallbackQuery, bot: Bot, state: FSMContext, **kwargs):
    try:
        account_name = callback.data.split(":", 1)[1]
        account = await _get_db_account_by_name(callback.from_user.id, account_name)

        if not account:
            await callback.answer(_ACCOUNT_UNAVAILABLE_ALERT, show_alert=True)
            return

        await callback.answer()

        from telegram.handlers.accounts import _show_account_card
        from telegram.keyboards.inline import AccountKeyboards

        account_callback = _AnsweredCallback(
            callback,
            f"{AccountKeyboards.PREFIX_ACCOUNT}:{account.id}",
        )
        await _show_account_card(account_callback, bot, state)

    except Exception as e:
        logger.error(f"Ошибка в handle_account_details: {e}")
        await callback.answer(_ACCOUNT_ACTION_FAILED_ALERT, show_alert=True)


@router.callback_query(F.data.startswith("ntf_check_proxy:"))
async def handle_check_proxy(callback: CallbackQuery, bot: Bot, state: FSMContext, **kwargs):
    try:
        account_name = callback.data.split(":", 1)[1]
        account = await _get_db_account_by_name(callback.from_user.id, account_name)

        if not account:
            await callback.answer(_ACCOUNT_UNAVAILABLE_ALERT, show_alert=True)
            return

        await callback.answer()

        from telegram.handlers.accounts import _check_proxy_only
        from telegram.keyboards.inline import AccountKeyboards

        proxy_callback = _AnsweredCallback(
            callback,
            f"{AccountKeyboards.PREFIX_CHECK_PROXY}:{account.id}",
        )
        await _check_proxy_only(
            proxy_callback,
            bot,
            state,
            kwargs.get("worker_manager"),
        )

    except Exception as e:
        logger.error(f"Ошибка в handle_check_proxy: {e}")
        await callback.answer(_ACCOUNT_ACTION_FAILED_ALERT, show_alert=True)


@router.callback_query(F.data.startswith("ntf_update_proxy:"))
async def handle_update_proxy(callback: CallbackQuery, bot: Bot, state: FSMContext, **kwargs):
    try:
        account_name = callback.data.split(":", 1)[1]
        account = await _get_db_account_by_name(callback.from_user.id, account_name)

        if not account:
            await callback.answer(_ACCOUNT_UNAVAILABLE_ALERT, show_alert=True)
            return

        await callback.answer()

        from telegram.handlers.accounts import _start_edit_proxy
        from telegram.keyboards.inline import AccountKeyboards

        proxy_callback = _AnsweredCallback(
            callback,
            f"{AccountKeyboards.PREFIX_EDIT_PROXY}:{account.id}",
        )
        await _start_edit_proxy(proxy_callback, bot, state)

    except Exception as e:
        logger.error(f"Ошибка в handle_update_proxy: {e}")
        await callback.answer(_ACCOUNT_ACTION_FAILED_ALERT, show_alert=True)


@router.message(BuyerReplyState.waiting_message, F.content_type.in_({"text"}))
async def handle_reply_text(
    message: Message,
    bot: Bot,
    state: FSMContext,
    **kwargs,
):
    worker_manager = kwargs.get("worker_manager")
    user_id = message.from_user.id
    reply_data = await state.get_data()

    if not reply_data:
        return

    account_id = reply_data.get("account_id")
    chat_id = reply_data.get("chat_id")
    prompt_message_id = reply_data.get("prompt_message_id")
    text = message.text

    if not text or not chat_id:
        await message.answer("❌ Ошибка: некорректные данные")
        await state.clear()
        return

    try:
        validate_funpay_message(text)
    except FunPayMessageLimitError as exc:
        await message.answer(html.escape(str(exc)))
        return

    owned_account = await AccountService.get_account_by_id(account_id, user_id)
    if not owned_account:
        await message.answer("❌ Аккаунт больше недоступен.")
        await state.clear()
        return

    fp_account = _get_account_by_id(worker_manager, account_id)
    if not fp_account:
        await message.answer("❌ Аккаунт не найден")
        await state.clear()
        return

    try:
        result = await asyncio.to_thread(_send_message_reliably, fp_account, chat_id, text)

        if result.get("success"):
            try:
                await bot.delete_message(message.chat.id, message.message_id)
            except Exception:
                pass

            if prompt_message_id:
                try:
                    await bot.delete_message(message.chat.id, prompt_message_id)
                except Exception:
                    pass

            success_msg = await message.answer(
                f"✅ <b>Сообщение отправлено</b>\n\n"
                f"<blockquote><code>{html.escape(text)}</code></blockquote>",
                parse_mode="HTML"
            )

            async def _delete_after_delay():
                await asyncio.sleep(3)
                try:
                    await bot.delete_message(success_msg.chat.id, success_msg.message_id)
                except Exception:
                    pass

            asyncio.create_task(_delete_after_delay())
        else:
            await message.answer("❌ Ошибка отправки сообщения")

    except MessageDeliveryUnknown as e:
        logger.error(f"Отправка сообщения не подтверждена: {e}")
        await message.answer(
            "⚠️ FunPay не ответил вовремя. Откройте чат и проверьте — сообщение могло уйти."
        )
    except Exception as e:
        logger.error(f"Ошибка отправки сообщения: {e}")
        if _is_transient_network_error(e):
            await message.answer(PROXY_FAILED_TEXT)
        else:
            await message.answer(
                "❌ Не удалось отправить сообщение. "
                "Проверьте аккаунт и попробуйте снова."
            )

    await state.clear()


@router.message(BuyerReplyState.waiting_message, F.content_type.in_({"photo"}))
async def handle_reply_photo(
    message: Message,
    bot: Bot,
    state: FSMContext,
    **kwargs,
):
    worker_manager = kwargs.get("worker_manager")
    user_id = message.from_user.id
    reply_data = await state.get_data()

    if not reply_data:
        return

    account_id = reply_data.get("account_id")
    chat_id = reply_data.get("chat_id")
    prompt_message_id = reply_data.get("prompt_message_id")

    if not chat_id:
        await message.answer("❌ Ошибка: некорректные данные")
        await state.clear()
        return

    owned_account = await AccountService.get_account_by_id(account_id, user_id)
    if not owned_account:
        await message.answer("❌ Аккаунт больше недоступен.")
        await state.clear()
        return

    fp_account = _get_account_by_id(worker_manager, account_id)
    if not fp_account:
        await message.answer("❌ Аккаунт не найден")
        await state.clear()
        return

    try:
        photo = message.photo[-1]
        file = await bot.get_file(photo.file_id)
        file_bytes = await bot.download_file(file.file_path)

        image_bytes = BytesIO(file_bytes.read() if hasattr(file_bytes, 'read') else file_bytes)
        result = await asyncio.to_thread(
            fp_account.send_image,
            chat_id,
            image_bytes,
        )

        if result.get("success") and message.caption:
            try:
                await asyncio.to_thread(_send_message_reliably, fp_account, chat_id, message.caption)
            except Exception as error:
                logger.error("Подпись к изображению не отправлена: %s", type(error).__name__)
                await message.answer("⚠️ Изображение отправлено, а подпись к нему — нет. Отправьте её отдельно.")

        if result.get("success"):
            try:
                await bot.delete_message(message.chat.id, message.message_id)
            except Exception:
                pass

            if prompt_message_id:
                try:
                    await bot.delete_message(message.chat.id, prompt_message_id)
                except Exception:
                    pass

            success_msg = await message.answer(
                "✅ <b>Изображение отправлено</b>",
                parse_mode="HTML"
            )

            async def _delete_after_delay():
                await asyncio.sleep(3)
                try:
                    await bot.delete_message(success_msg.chat.id, success_msg.message_id)
                except Exception:
                    pass

            asyncio.create_task(_delete_after_delay())
        else:
            await message.answer("❌ Ошибка отправки изображения")

    except Exception as e:
        logger.error(f"Ошибка отправки изображения: {e}")
        await message.answer(
            "❌ Не удалось отправить изображение. "
            "Проверьте аккаунт и попробуйте снова."
        )

    await state.clear()


@router.callback_query(F.data.startswith("ntf_send_tmpl:"))
async def handle_send_template(callback: CallbackQuery, bot: Bot, **kwargs):
    worker_manager = kwargs.get("worker_manager")
    try:
        parts = callback.data.split(":")
        if len(parts) not in {3, 4}:
            await callback.answer("❌ Ошибка данных", show_alert=True)
            return

        if len(parts) == 4:
            preferred_account_id = int(parts[1])
            order_id = parts[2]
            template_id = int(parts[3])
        else:
            preferred_account_id = None
            order_id = parts[1]
            template_id = int(parts[2])

        result = await _get_account_by_order(
            worker_manager,
            callback.from_user.id,
            order_id,
            preferred_account_id,
        )
        if not result:
            await callback.answer("❌ Заказ не найден", show_alert=True)
            return

        account_id, fp_account, chat_id = result

        from database.models import MessageTemplate
        async with get_session() as session:
            tmpl_result = await session.execute(
                select(MessageTemplate).where(
                    MessageTemplate.id == template_id,
                    MessageTemplate.account_id == account_id
                )
            )
            template = tmpl_result.scalar_one_or_none()

            if not template:
                await callback.answer("❌ Заготовка не найдена", show_alert=True)
                return

            try:
                rendered_text = await _render_saved_message_template(
                    session,
                    fp_account,
                    account_id,
                    template.text,
                    chat_id,
                    order_id=order_id,
                )
                await asyncio.to_thread(
                    fp_account.send_message,
                    chat_id,
                    rendered_text,
                )

                try:
                    await bot.delete_message(callback.message.chat.id, callback.message.message_id)
                except Exception:
                    pass

                success_msg = await bot.send_message(
                    callback.message.chat.id,
                    f"✅ <b>Заготовка отправлена</b>\n\n"
                    f"<b>{html.escape(template.name)}</b>\n\n"
                    f"<blockquote><code>{html.escape(rendered_text)}</code></blockquote>",
                    parse_mode="HTML"
                )

                async def _delete_after_delay():
                    await asyncio.sleep(3)
                    try:
                        await bot.delete_message(success_msg.chat.id, success_msg.message_id)
                    except Exception:
                        pass

                asyncio.create_task(_delete_after_delay())

                await callback.answer("✅ Отправлено")
            except Exception as e:
                logger.error(f"Ошибка отправки шаблона: {e}")
                await callback.answer("❌ Ошибка отправки", show_alert=True)

    except Exception as e:
        logger.error(f"Ошибка в handle_send_template: {e}")
        await callback.answer("❌ Ошибка", show_alert=True)


@router.callback_query(F.data.startswith("ntf_send_tmpl_chat:"))
async def handle_send_template_chat(callback: CallbackQuery, bot: Bot, **kwargs):
    worker_manager = kwargs.get("worker_manager")
    try:
        parts = callback.data.split(":")
        if len(parts) == 4:
            preferred_account_id = int(parts[1])
            chat_id = parts[2]
            template_id = int(parts[3])
        elif len(parts) == 3:
            preferred_account_id = None
            chat_id = parts[1]
            template_id = int(parts[2])
        else:
            await callback.answer("❌ Ошибка данных", show_alert=True)
            return

        account_result = await _get_account_by_chat(
            worker_manager,
            callback.from_user.id,
            chat_id,
            preferred_account_id,
        )
        if not account_result:
            await callback.answer("❌ Аккаунт не найден", show_alert=True)
            return
        account_id, fp_account = account_result

        async with get_session() as session:
            from database.models import MessageTemplate
            tmpl_result = await session.execute(
                select(MessageTemplate).where(
                    MessageTemplate.id == template_id,
                    MessageTemplate.account_id == account_id
                )
            )
            template = tmpl_result.scalar_one_or_none()

            if not template:
                await callback.answer("❌ Заготовка не найдена", show_alert=True)
                return

            try:
                rendered_text = await _render_saved_message_template(
                    session,
                    fp_account,
                    account_id,
                    template.text,
                    chat_id,
                )
                await asyncio.to_thread(
                    fp_account.send_message,
                    chat_id,
                    rendered_text,
                )

                try:
                    await bot.delete_message(callback.message.chat.id, callback.message.message_id)
                except Exception:
                    pass

                success_msg = await bot.send_message(
                    callback.message.chat.id,
                    f"✅ <b>Заготовка отправлена</b>\n\n"
                    f"<b>{html.escape(template.name)}</b>\n\n"
                    f"<blockquote><code>{html.escape(rendered_text)}</code></blockquote>",
                    parse_mode="HTML"
                )

                async def _delete_after_delay():
                    await asyncio.sleep(3)
                    try:
                        await bot.delete_message(success_msg.chat.id, success_msg.message_id)
                    except Exception:
                        pass

                asyncio.create_task(_delete_after_delay())

                await callback.answer("✅ Отправлено")
            except Exception as e:
                logger.error(f"Ошибка отправки шаблона: {e}")
                await callback.answer("❌ Ошибка отправки", show_alert=True)

    except Exception as e:
        logger.error(f"Ошибка в handle_send_template_chat: {e}")
        await callback.answer("❌ Ошибка", show_alert=True)


@router.callback_query(F.data.startswith("ntf_cancel_reply:"))
async def handle_cancel_reply(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    **kwargs,
):
    try:
        user_id = int(callback.data.split(":", 1)[1])

        if callback.from_user.id != user_id:
            await callback.answer("❌ Ошибка доступа", show_alert=True)
            return

        await state.clear()

        try:
            await bot.delete_message(callback.message.chat.id, callback.message.message_id)
        except Exception:
            pass

        await callback.answer("❌ Отменено")

    except Exception as e:
        logger.error(f"Ошибка в handle_cancel_reply: {e}")
        await callback.answer("❌ Ошибка", show_alert=True)


@router.callback_query(F.data == "ntf_cancel_templates")
async def handle_cancel_templates(callback: CallbackQuery, bot: Bot, **kwargs):
    try:
        try:
            await bot.delete_message(callback.message.chat.id, callback.message.message_id)
        except Exception:
            pass

        await callback.answer("❌ Отменено")

    except Exception as e:
        logger.error(f"Ошибка в handle_cancel_templates: {e}")
        await callback.answer("❌ Ошибка", show_alert=True)


@router.callback_query(F.data.startswith("ntf_close_history"))
async def handle_close_history(callback: CallbackQuery, bot: Bot, **kwargs):
    try:
        parts = callback.data.split(":")
        target_user_id = callback.from_user.id
        target_version = None
        if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
            target_user_id = int(parts[1])
            target_version = int(parts[2])
        if target_user_id != callback.from_user.id:
            await callback.answer("❌ Ошибка доступа", show_alert=True)
            return

        group = _history_message_groups.get(target_user_id)
        if group and (target_version is None or group[0] == target_version):
            await _delete_history_group(bot, target_user_id)
        else:
            try:
                await bot.delete_message(
                    callback.message.chat.id,
                    callback.message.message_id,
                )
            except Exception:
                pass

        await callback.answer()

    except Exception as e:
        logger.error(f"Ошибка в handle_close_history: {e}")
        await callback.answer("❌ Ошибка", show_alert=True)


@router.callback_query(F.data.startswith("ntf_refund_confirm:"))
async def handle_refund_confirm(callback: CallbackQuery, bot: Bot, **kwargs):
    worker_manager = kwargs.get("worker_manager")
    await _process_refund(callback, bot, worker_manager)


async def _process_refund(callback: CallbackQuery, bot: Bot, worker_manager):
    try:
        preferred_account_id, order_id = _parse_order_action(
            callback.data,
            "ntf_refund_confirm:",
        )
        user_id = callback.from_user.id

        async with get_session() as session:
            order_query = select(OrderLog).where(OrderLog.order_id == order_id)
            if preferred_account_id is not None:
                order_query = order_query.where(
                    OrderLog.account_id == preferred_account_id
                )
            order_result = await session.execute(order_query)
            order_log = order_result.scalar_one_or_none()

            if not order_log:
                await callback.answer("❌ Заказ не найден", show_alert=True)
                return

            account_id = order_log.account_id

            acc_result = await session.execute(
                select(FunPayAccount).where(
                    FunPayAccount.id == account_id,
                    FunPayAccount.user_id == user_id
                )
            )
            account = acc_result.scalar_one_or_none()

            if not account:
                await callback.answer("❌ Аккаунт не найден", show_alert=True)
                return

        fp_account = _get_account_by_id(worker_manager, account_id)
        if not fp_account:
            await bot.send_message(
                callback.message.chat.id,
                "❌ <b>Ошибка возврата</b>\n\n"
                f"Аккаунт не активен. Возврат по заказу #{order_id} невозможен.\n\n"
                f"Оформите возврат вручную на FunPay:\n"
                f"https://funpay.com/orders/{order_id}/",
                parse_mode="HTML"
            )
            await callback.answer()
            return

        new_msg = None
        attempts = 3
        success = False

        while attempts > 0:
            try:
                await asyncio.to_thread(fp_account.refund, order_id)
                success = True
                break
            except Exception as e:
                logger.warning(f"Попытка возврата #{order_id} не удалась: {e}")
                if not new_msg:
                    new_msg = await bot.send_message(
                        callback.message.chat.id,
                        f"❌ Не удалось вернуть средства по заказу <code>#{order_id}</code>.\n"
                        f"Осталось попыток: <code>{attempts - 1}</code>",
                        parse_mode="HTML"
                    )
                else:
                    await bot.edit_message_text(
                        f"❌ Не удалось вернуть средства по заказу <code>#{order_id}</code>.\n"
                        f"Осталось попыток: <code>{attempts - 1}</code>",
                        chat_id=new_msg.chat.id,
                        message_id=new_msg.message_id,
                        parse_mode="HTML"
                    )
                attempts -= 1
                if attempts > 0:
                    await asyncio.sleep(1)

        if success:
            try:
                await bot.delete_message(callback.message.chat.id, callback.message.message_id)
            except Exception as error:
                logger.debug("Refund prompt was not deleted: %s", type(error).__name__)
            if new_msg:
                await bot.edit_message_text(
                    f"✅ Средства по заказу <code>#{order_id}</code> возвращены.",
                    chat_id=new_msg.chat.id,
                    message_id=new_msg.message_id,
                    parse_mode="HTML"
                )
                done_chat_id, done_message_id = new_msg.chat.id, new_msg.message_id
            else:
                done_msg = await bot.send_message(
                    callback.message.chat.id,
                    f"✅ Средства по заказу <code>#{order_id}</code> возвращены.",
                    parse_mode="HTML"
                )
                done_chat_id = getattr(getattr(done_msg, "chat", None), "id", callback.message.chat.id)
                done_message_id = getattr(done_msg, "message_id", None)
            if done_message_id is not None:
                delete_later(bot, done_chat_id, done_message_id)

            async with get_session() as session:
                order_query = select(OrderLog).where(OrderLog.order_id == order_id)
                if preferred_account_id is not None:
                    order_query = order_query.where(
                        OrderLog.account_id == preferred_account_id
                    )
                order_result = await session.execute(order_query)
                order_log = order_result.scalar_one_or_none()
                if order_log:
                    order_log.status = "refunded"
                    await session.commit()

        else:
            await bot.edit_message_text(
                f"❌ Не удалось вернуть средства по заказу <code>#{order_id}</code>.\n\n"
                f"Оформите возврат вручную на FunPay:\n"
                f"https://funpay.com/orders/{order_id}/",
                chat_id=new_msg.chat.id,
                message_id=new_msg.message_id,
                parse_mode="HTML"
            )

        await callback.answer()

    except Exception as e:
        logger.error(f"Ошибка в _process_refund: {e}")
        await callback.answer("❌ Ошибка", show_alert=True)
