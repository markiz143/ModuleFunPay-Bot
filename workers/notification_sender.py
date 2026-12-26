import asyncio
import html
import logging
import re

from aiogram.types import LinkPreviewOptions

from database.session import get_session_sync
from database.models import AccountSettings, FunPayAccount
from plugin_platform import registry
from telegram.keyboards.ui import section_separator

logger = logging.getLogger("workers.notifications")


EVENT_TYPE_TO_FIELD = {
    "new_order": "notify_new_order",
    "new_message": "notify_new_message",
    "order_confirmed": "notify_order_confirmed",
    "item_delivered": "notify_item_delivered",
    "review": "notify_review",
    "refund": "notify_refund",
    "low_stock_warning": "notify_low_stock_warning",
    "low_stock": "notify_low_stock",
    "account_down": "notify_account_down",
    "account_restored": "notify_account_restored",
    "proxy_down": "notify_proxy_down",
    "proxy_restored": "notify_proxy_restored",
    "lot_raised": "notify_lot_raised",
    "daily_report": "notify_daily_report",
    "reminder_sent": "notify_reminder_sent",
    "auto_withdrawal": "notify_auto_withdrawal",
    "balance_notification": "balance_notification_enabled",
    "auto_refund": "notify_auto_refund",
}

CORE_NOTIFICATION_EVENT_TYPES = frozenset(EVENT_TYPE_TO_FIELD)

_SUCCESS_NOTIFICATION_CALLBACKS = (
    "ntf_add_items:",
    "ntf_check_proxy:",
    "ntf_reconnect:",
)
_DANGER_NOTIFICATION_CALLBACKS = ("ntf_refund:",)

_DELIVERY_QUEUE_SIZE = 500
_delivery_queues: dict[int, asyncio.Queue] = {}
_delivery_workers: dict[int, asyncio.Task] = {}


def is_in_dnd(settings: AccountSettings) -> bool:
    if not settings.dnd_enabled:
        return False

    from workers.event_handlers import _now_for_settings
    now = _now_for_settings(settings)
    current_time = now.hour * 60 + now.minute

    try:
        start_h, start_m = map(int, settings.dnd_start.split(":"))
        end_h, end_m = map(int, settings.dnd_end.split(":"))
    except (ValueError, AttributeError):
        return False

    start_minutes = start_h * 60 + start_m
    end_minutes = end_h * 60 + end_m

    if start_minutes <= end_minutes:
        return start_minutes <= current_time < end_minutes
    else:
        return current_time >= start_minutes or current_time < end_minutes


def _should_send(account_id: int, event_type: str) -> tuple[bool, str | None, dict | None]:
    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        if not settings:
            return False, None, None

        field_name = EVENT_TYPE_TO_FIELD.get(event_type)
        if field_name and not getattr(settings, field_name, True):
            return False, None, None

        if not registry.notification_allowed(session, account_id, event_type):
            return False, None, None

        if getattr(settings, "vacation_enabled", False) and getattr(settings, "vacation_mute_notifications", True):
            if event_type not in ("account_down", "proxy_down"):
                return False, None, None

        if event_type != "account_down" and is_in_dnd(settings):
            return False, None, None

        format_mode = "brief" if settings.notification_format == "brief" else "detailed"
        account = session.query(FunPayAccount).filter_by(id=account_id).first()
        account_context = None
        if account:
            account_count = session.query(FunPayAccount).filter_by(user_id=account.user_id).count()
            account_context = {
                "account_name": account.username,
                "show_account": account_count >= 2,
            }
        return True, format_mode, account_context


def _add_account_reference(text: str, account_name: str) -> str:
    if not account_name or not text:
        return text
    escaped = html.escape(account_name, quote=False)
    if escaped in text or account_name in text:
        return text
    first, newline, rest = text.partition("\n")
    return f"{first} — <b>{escaped}</b>{newline}{rest}"


def _remove_single_account_reference(text: str, account_name: str, event_type: str) -> str:
    escaped_name = html.escape(account_name, quote=False)
    account_url = r"https://funpay\.com/users/[^\"/]+"
    token = (
        rf'(?:<a href="{account_url}/?">(?:{re.escape(account_name)}|'
        rf'{re.escape(escaped_name)})</a>|<code>(?:{re.escape(account_name)}|'
        rf'{re.escape(escaped_name)})</code>|{re.escape(account_name)}|'
        rf'{re.escape(escaped_name)})'
    )

    text = re.sub(
        rf'(?m)^(?:📱|👤|📲|├|└)\s*Аккаунт:\s*{token}\s*\n?',
        "",
        text,
    )
    text = re.sub(rf'\s+(?:—|•)\s*{token}', "", text)
    text = re.sub(rf'Аккаунт\s+{token}', "Аккаунт", text)
    text = re.sub(rf'Прокси аккаунта\s+{token}', "Прокси", text)
    if event_type == "auto_withdrawal":
        text = re.sub(rf':\s*{token}(?=\s|$)', "", text)

    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _ensure_notification_divider(text: str) -> str:
    lines = text.splitlines()
    if len(lines) < 2:
        return text
    for line in lines[1:4]:
        stripped = line.strip()
        if not stripped:
            continue
        if re.fullmatch(r"[━─—-]{4,}", stripped):
            return text
        break

    title = re.sub(r"<[^>]+>", "", html.unescape(lines[0])).strip()
    separator = section_separator(title)
    lines.insert(1, separator)
    return "\n".join(lines)


def _prepare_notification_text(
    text: str,
    format_mode: str | None,
    event_type: str,
    account_context: dict | None,
) -> str:
    if account_context and not account_context.get("show_account", False):
        text = _remove_single_account_reference(
            text,
            str(account_context.get("account_name") or ""),
            event_type,
        )
    elif account_context:
        text = _add_account_reference(text, str(account_context.get("account_name") or ""))
    if format_mode == "detailed":
        text = _ensure_notification_divider(text)
    return text


def _prepare_notification_keyboard(keyboard, event_type: str):
    if keyboard is None or event_type not in CORE_NOTIFICATION_EVENT_TYPES:
        return keyboard

    colored_rows = []
    for row in keyboard.inline_keyboard:
        colored_row = []
        for button in row:
            style = getattr(button, "style", None)
            callback_data = button.callback_data or ""
            if not style:
                if callback_data.startswith(_DANGER_NOTIFICATION_CALLBACKS):
                    style = "danger"
                elif callback_data.startswith(_SUCCESS_NOTIFICATION_CALLBACKS):
                    style = "success"
                else:
                    style = "primary"
            colored_row.append(button.model_copy(update={"style": style}))
        colored_rows.append(colored_row)

    return keyboard.model_copy(update={"inline_keyboard": colored_rows})


_OWN_TAGS = re.compile(r"</?(?:b|i|u|s|code|pre|a|blockquote)(?:\s[^<>]*)?>")


def _preview_for(image_url: str | None) -> LinkPreviewOptions:
    if not image_url:
        return LinkPreviewOptions(is_disabled=True)
    return LinkPreviewOptions(url=image_url, prefer_large_media=True, show_above_text=False)


async def _deliver_notification(
    bot,
    user_id: int,
    text: str,
    keyboard=None,
    image_url: str | None = None,
):
    parse_mode: str | None = "HTML"
    for attempt in range(3):
        try:
            await bot.send_message(
                user_id,
                text,
                parse_mode=parse_mode,
                link_preview_options=_preview_for(image_url),
                reply_markup=keyboard,
            )
            return True
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if attempt == 2:
                logger.error(
                    "Уведомление user=%s не отправлено после трёх попыток: %s",
                    user_id,
                    error,
                )
                return False
            if parse_mode and "can't parse entities" in str(error).lower():
                # A stray "<" in a lot title or a message must not cost the seller the notification.
                parse_mode = None
                text = html.unescape(_OWN_TAGS.sub("", text))
                continue
            retry_after = getattr(error, "retry_after", None)
            try:
                delay = float(retry_after) if retry_after is not None else 0.5 * (2 ** attempt)
            except (TypeError, ValueError):
                delay = 0.5 * (2 ** attempt)
            await asyncio.sleep(max(0.1, min(delay, 30.0)))
    return False


async def _notification_delivery_worker(queue: asyncio.Queue) -> None:
    while True:
        item = await queue.get()
        try:
            await _deliver_notification(*item)
            await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.error(f"Ошибка очереди уведомлений: {error}")
        finally:
            queue.task_done()


def _get_delivery_queue() -> asyncio.Queue:
    loop = asyncio.get_running_loop()
    key = id(loop)
    queue = _delivery_queues.get(key)
    worker = _delivery_workers.get(key)
    if queue is None or worker is None or worker.done():
        queue = asyncio.Queue(maxsize=_DELIVERY_QUEUE_SIZE)
        _delivery_queues[key] = queue
        _delivery_workers[key] = loop.create_task(_notification_delivery_worker(queue))
    return queue


async def send_notification_async(
    bot,
    user_id: int,
    account_id: int,
    event_type: str,
    text_detailed: str,
    text_brief: str,
    keyboard_detailed=None,
    keyboard_brief=None,
    image_url: str | None = None,
):
    should_send, format_mode, account_context = _should_send(account_id, event_type)
    if not should_send:
        return

    if format_mode == "brief":
        text, keyboard = text_brief, keyboard_brief
    else:
        text, keyboard = text_detailed, keyboard_detailed
    text = _prepare_notification_text(text, format_mode, event_type, account_context)
    keyboard = _prepare_notification_keyboard(keyboard, event_type)

    queue = _get_delivery_queue()
    item = (bot, user_id, text, keyboard, image_url)
    await queue.put(item)


async def deliver_notification_confirmed(
    bot,
    user_id: int,
    account_id: int,
    event_type: str,
    text_detailed: str,
    text_brief: str,
    keyboard_detailed=None,
    keyboard_brief=None,
    image_url: str | None = None,
    suppressed_is_success: bool = True,
) -> bool:
    should_send, format_mode, account_context = _should_send(account_id, event_type)
    if not should_send:
        return suppressed_is_success

    if format_mode == "brief":
        text, keyboard = text_brief, keyboard_brief
    else:
        text, keyboard = text_detailed, keyboard_detailed
    text = _prepare_notification_text(text, format_mode, event_type, account_context)
    keyboard = _prepare_notification_keyboard(keyboard, event_type)

    return await _deliver_notification(
        bot,
        user_id,
        text,
        keyboard,
        image_url,
    )


def send_notification(
    bot,
    user_id: int,
    account_id: int,
    event_type: str,
    text_detailed: str,
    text_brief: str,
    keyboard_detailed=None,
    keyboard_brief=None,
    image_url: str | None = None,
):
    try:
        loop = asyncio.get_running_loop()
        return loop.create_task(send_notification_async(
            bot, user_id, account_id, event_type,
            text_detailed, text_brief, keyboard_detailed, keyboard_brief, image_url,
        ))
    except RuntimeError:
        pass

    from services.async_runtime import runtime
    try:
        runtime.submit(send_notification_async(
            bot, user_id, account_id, event_type,
            text_detailed, text_brief, keyboard_detailed, keyboard_brief, image_url,
        ))
    except Exception as e:
        logger.error(f"Не удалось запланировать уведомление user={user_id}: {e}")


def get_user_id_for_account(account_id: int) -> int | None:
    with get_session_sync() as session:
        account = session.query(FunPayAccount).filter_by(id=account_id).first()
        if account:
            return account.user_id
    return None
