import asyncio
import html
import json
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from html import escape
from math import ceil

from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, LinkPreviewOptions
from aiogram.fsm.context import FSMContext

from services.account_service import AccountService
from services.reminder_templates import (
    REMINDER_TEMPLATE_VARIABLES_HTML,
    render_reminder_template,
)
from services.reminder_delivery import finish_reminder, reserve_reminder
from services.settings_service import (
    SettingsService,
)
from database.default_messages import (
    template_has_item,
    DEFAULT_AUTO_REFUND_MESSAGE_TEMPLATE,
    DEFAULT_DELIVERY_TEMPLATE,
    DEFAULT_REMINDER_TEMPLATE,
    DEFAULT_REVIEW_RESPONSE_TEMPLATE,
)
from services.timezone_defaults import (
    local_day_bounds_utc,
    timezone_for_settings,
    to_account_time,
)
from telegram.keyboards.settings_sales_kb import SalesKeyboards
from telegram.refund_confirm import refund_confirm_text, refund_done_toast
from telegram.handlers.settings.ui import (
    settings_error,
    settings_screen,
    settings_text,
)
from telegram.settings_account_guard import settings_account_is_available, show_settings_account_unavailable
from telegram.locales import get_strings
from telegram.states import (
    ReviewSG, ReminderSG, AutoRefundSG, DeliverySG, StateData
)
from database.models import (
    AutoRefundLog,
    AutoDeliveryLotConfig,
    AutoDeliveryProduct,
    DeliveryLog,
    OrderReminderLog,
    ReviewLog,
)
from database.session import get_session
from sqlalchemy import and_, delete, func, select

logger = logging.getLogger("handlers.settings.sales")

router = Router()


_SALES_LOG_MODELS = {
    SalesKeyboards.PREFIX_AD: DeliveryLog,
    SalesKeyboards.PREFIX_RV: ReviewLog,
    SalesKeyboards.PREFIX_AF: AutoRefundLog,
    SalesKeyboards.PREFIX_RM: OrderReminderLog,
}


@router.callback_query(F.data.regexp(r"^(set_ad|set_rv|set_af|set_rm):log_clear:\d+$"))
async def handle_clear_sales_log(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    prefix, _, account_id_raw = callback.data.split(":")
    account_id = int(account_id_raw)
    model = _SALES_LOG_MODELS[prefix]
    account = await AccountService.get_account_by_id(account_id, callback.from_user.id)
    if not account:
        await callback.answer("Аккаунт не найден.", show_alert=True)
        return
    async with get_session() as session:
        result = await session.execute(
            delete(model).where(model.account_id == account_id)
        )
        await session.commit()
    await callback.answer(f"Удалено записей: {int(result.rowcount or 0)}")
    callback = callback.model_copy(update={"data": f"{prefix}:log:{account_id}:1"})
    show_log = {
        SalesKeyboards.PREFIX_AD: _show_delivery_log,
        SalesKeyboards.PREFIX_RV: _show_review_log,
        SalesKeyboards.PREFIX_AF: _show_auto_refund_log,
        SalesKeyboards.PREFIX_RM: _show_reminder_log,
    }[prefix]
    await show_log(callback, bot, state)


def _has_custom_standard_template(value: str | None, default: str, *media) -> bool:
    return (value or default) != default or any(bool(item) for item in media)


async def _reset_standard_template(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    *,
    field: str,
    default: str,
    menu_callback: str,
    show_menu,
    media_fields: tuple[str, ...] = (),
) -> None:
    account_id = int(callback.data.split(":")[-1])
    await SettingsService.update_setting(account_id, field, default)
    for media_field in media_fields:
        await SettingsService.update_setting(account_id, media_field, None)
    callback = callback.model_copy(
        update={"data": f"{menu_callback}:{account_id}"}
    )
    await show_menu(callback, bot, state)


def _lot_title_link(lot_id: int, lot_name: str) -> str:
    lot_url = f"https://funpay.com/lots/offer?id={lot_id}"
    return (
        f'<a href="{escape(lot_url, quote=True)}">'
        f"{escape(lot_name)}</a>"
    )


def _decode_products_file(downloaded: object) -> str:
    if hasattr(downloaded, "seek"):
        downloaded.seek(0)
    raw = downloaded.read() if hasattr(downloaded, "read") else downloaded
    if isinstance(raw, str):
        return raw
    if not isinstance(raw, (bytes, bytearray)):
        raise TypeError("Unsupported downloaded file type")
    try:
        return bytes(raw).decode("utf-8-sig")
    except UnicodeDecodeError:
        return bytes(raw).decode("cp1251")


_orders_cache: dict[tuple[int, int, str], dict] = {}


def _log_date_label(
    created_at: datetime | None,
    account_timezone=timezone.utc,
    *,
    now: datetime | None = None,
) -> tuple[object, str]:
    if not created_at:
        return "unknown", "Без даты"
    local_created_at = to_account_time(created_at, account_timezone)
    log_date = local_created_at.date()
    today = (
        to_account_time(now, account_timezone).date()
        if now is not None
        else datetime.now(account_timezone).date()
    )
    if log_date == today:
        return log_date, "Сегодня"
    if log_date == today - timedelta(days=1):
        return log_date, "Вчера"
    return log_date, local_created_at.strftime("%d.%m.%Y")


def _short_log_text(value: object, limit: int = 140) -> str:
    compact = " ".join(str(value or "").split())
    if len(compact) > limit:
        compact = compact[: limit - 1] + "…"
    return escape(compact)


def _short_log_multiline(value: object, limit: int = 180) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return escape(text)


def _render_grouped_logs(
    title: str,
    logs: list,
    block_factory,
    timestamp_attr: str = "created_at",
    account_timezone=timezone.utc,
) -> str:
    if not logs:
        return title
    groups: list[tuple[str, list[str]]] = []
    last_key = object()
    for log in logs:
        created_at = getattr(log, timestamp_attr, None)
        key, label = _log_date_label(created_at, account_timezone)
        time_text = (
            to_account_time(created_at, account_timezone).strftime("%H:%M")
            if created_at
            else "--:--"
        )
        block = block_factory(log, time_text)
        if not groups or key != last_key:
            groups.append((label, [block]))
            last_key = key
        else:
            groups[-1][1].append(block)
    return title + "\n\n" + "\n\n".join(
        f"📅 <b>{label}</b>\n" + "\n\n".join(blocks)
        for label, blocks in groups
    )


def _delivery_items_preview(log) -> str | None:
    encrypted = getattr(log, "items_encrypted", None)
    if not encrypted:
        return None
    try:
        from services.encryption_service import get_encryption_service

        raw = get_encryption_service().decrypt(encrypted)
        values = json.loads(raw)
        if not isinstance(values, list):
            values = [raw]
        preview = "; ".join(str(value) for value in values[:3])
        if len(values) > 3:
            preview += f"; ещё {len(values) - 3}"
        return _short_log_text(preview, 180)
    except Exception:
        return None


def _normalize_lot_search(value: str) -> str:
    normalized = value.casefold().replace("ё", "е")
    return " ".join(re.findall(r"[a-zа-я0-9]+", normalized))


def _match_configured_lots(lots: list[dict], query: str) -> list[dict]:
    raw_query = query.strip()
    id_match = re.fullmatch(r"\d+", raw_query)
    if id_match:
        lot_id = int(raw_query)
        return [lot for lot in lots if int(lot.get("lot_id", 0)) == lot_id]

    normalized_query = _normalize_lot_search(raw_query)
    if not normalized_query:
        return []

    exact_matches = [
        lot
        for lot in lots
        if _normalize_lot_search(str(lot.get("lot_name") or ""))
        == normalized_query
    ]
    if exact_matches:
        return sorted(
            exact_matches,
            key=lambda lot: (str(lot.get("lot_name") or "").casefold(), lot["lot_id"]),
        )

    ranked: list[tuple[float, str, int, dict]] = []
    query_tokens = set(normalized_query.split())
    for lot in lots:
        name = str(lot.get("lot_name") or f"Лот #{lot.get('lot_id', '')}")
        normalized_name = _normalize_lot_search(name)
        if not normalized_name:
            continue

        if normalized_query in normalized_name:
            score = 2.0 - (normalized_name.find(normalized_query) / 1000)
        else:
            name_tokens = set(normalized_name.split())
            token_overlap = (
                len(query_tokens & name_tokens) / len(query_tokens)
                if query_tokens
                else 0.0
            )
            similarity = SequenceMatcher(
                None,
                normalized_query,
                normalized_name,
            ).ratio()
            token_similarity = max(
                (
                    SequenceMatcher(None, query_token, name_token).ratio()
                    for query_token in query_tokens
                    for name_token in name_tokens
                ),
                default=0.0,
            )
            if (
                similarity < 0.45
                and token_overlap < 0.5
                and token_similarity < 0.72
            ):
                continue
            score = similarity + token_overlap + (token_similarity / 2)

        ranked.append(
            (
                score,
                name.casefold(),
                int(lot.get("lot_id") or 0),
                lot,
            )
        )

    ranked.sort(key=lambda item: (-item[0], item[1], item[2]))
    return [item[3] for item in ranked]


class _EditableSettingsMessage:
    def __init__(self, bot: Bot, chat_id: int, message_id: int) -> None:
        self._bot = bot
        self._chat_id = chat_id
        self._message_id = message_id

    async def edit_text(self, text: str, **kwargs):
        return await self._bot.edit_message_text(
            text,
            chat_id=self._chat_id,
            message_id=self._message_id,
            **kwargs,
        )


class _SyntheticSettingsCallback:
    def __init__(
        self,
        *,
        bot: Bot,
        message: Message,
        message_id: int,
        data: str,
    ) -> None:
        self.from_user = message.from_user
        self.data = data
        self.message = _EditableSettingsMessage(
            bot,
            message.chat.id,
            message_id,
        )

    async def answer(self, *args, **kwargs) -> None:
        return None


DELIVERY_TEMPLATE_VARIABLES_HTML = (
    "<b>Переменные:</b>\n"
    "• <code>$date</code> — дата ДД.ММ.ГГГГ\n"
    "• <code>$date_text</code> — дата без года\n"
    "• <code>$full_date_text</code> — полная дата\n"
    "• <code>$time</code> — время ЧЧ:ММ\n"
    "• <code>$full_time</code> — время ЧЧ:ММ:СС\n"
    "• <code>$username</code> — ник покупателя\n"
    "• <code>$order_id</code> — ID заказа\n"
    "• <code>$order_link</code> — ссылка на заказ\n"
    "• <code>$order_title</code> — название заказа\n"
    "• <code>$item</code> — выданный товар\n"
    "• <code>$amount</code> — сумма заказа\n"
    "• <code>$my_name</code> — ваш ник"
)
ORDER_TEMPLATE_VARIABLES_HTML = DELIVERY_TEMPLATE_VARIABLES_HTML.replace(
    "• <code>$item</code> — выданный товар\n",
    "",
)


def _account_link(account) -> str:
    if account.funpay_user_id:
        url = f"https://funpay.com/users/{account.funpay_user_id}/"
        return f'<a href="{url}">{account.username}</a>'
    return account.username


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _delivery_template_note(template: str) -> str:
    if template_has_item(template):
        return ""
    return "\n\n💡 В шаблоне нет <code>$item</code>, поэтому товар добавится в конец сообщения."


def _review_templates_text(star: int, templates: list) -> str:
    heading = f"<b>{'⭐' * star}</b>\u2060"
    if not templates:
        return heading
    template_lines = [
        (
            f"{'🟢' if template.is_active else '🔴'} "
            f"{index}. {escape(_shorten(template.template_text, max(40, 2500 // len(templates))))}"
        )
        for index, template in enumerate(templates, 1)
    ]
    templates_text = "\n\n".join(template_lines)
    return (
        f"{heading}\n\n"
        f"Текущие шаблоны:\n"
        f"<blockquote><code>{templates_text}</code></blockquote>"
    )


def _reviews_menu_text(settings, today_count: int) -> str:
    template = (
        settings.review_response_template
        or DEFAULT_REVIEW_RESPONSE_TEMPLATE
    )
    return (
        "⭐ <b>Автоответы на отзывы</b>\n\n"
        "Текущий шаблон:\n"
        f"<blockquote><code>{escape(template)}</code></blockquote>\n\n"
        f"⭐ Ответов за сегодня: <code>{today_count}</code>"
    )


def _reminder_menu_text(settings, pending_count: int) -> str:
    template = settings.reminder_template or DEFAULT_REMINDER_TEMPLATE
    return (
        "🔔 <b>Напоминания о подтверждении</b>\n\n"
        "Текущий шаблон:\n"
        f"<blockquote><code>{escape(template)}</code></blockquote>\n\n"
        f"📦 Ожидают подтверждения: <code>{pending_count}</code>"
    )


def _auto_refund_message_text(settings, s) -> str:
    title = s.af_message_title
    template_parts: list[str] = []
    current_template = (
        settings.auto_refund_message_template
        or DEFAULT_AUTO_REFUND_MESSAGE_TEMPLATE
    )
    if current_template:
        template_parts.append(
            f"<code>{escape(current_template)}</code>"
        )
    if settings.auto_refund_message_image_id:
        template_parts.append("📷 Изображение")
    if not template_parts:
        return title
    template_body = "\n\n".join(template_parts)
    return (
        f"{title}\n\n"
        "Текущий шаблон:\n"
        f"<blockquote>{template_body}</blockquote>"
    )


async def _upload_photo_to_funpay(message: Message, bot: Bot, account_id: int, user_id: int) -> tuple[int | None, str | None]:
    if not message.photo:
        return None, None

    try:
        photo = message.photo[-1]
        telegram_file_id = photo.file_id
        file_info = await bot.get_file(telegram_file_id)
        downloaded_file = await bot.download_file(file_info.file_path)

        account = await AccountService.get_account_by_id(account_id, user_id)
        if not account:
            return None, None

        from funpay_api.account import Account as FunPayAccount, parse_proxy
        from services.encryption_service import get_encryption_service

        # Ключ может лежать в secret_store: читать только через сервис шифрования.
        enc = get_encryption_service()
        golden_key = enc.decrypt(account.golden_key_encrypted)
        proxy = parse_proxy(enc.decrypt(account.proxy_encrypted)) if account.proxy_encrypted else None

        fp_account = FunPayAccount(golden_key, proxy=proxy)
        await asyncio.to_thread(fp_account.get)
        image_id = await asyncio.to_thread(
            fp_account.upload_image,
            downloaded_file,
            type_="chat",
        )
        logger.info(f"Uploaded image to FunPay, image_id={image_id}, telegram_file_id={telegram_file_id}")
        return image_id, telegram_file_id
    except Exception as e:
        logger.error(f"Ошибка загрузки фото на FunPay: {e}")
        raise


async def _cleanup_input(message: Message, bot: Bot, state: FSMContext) -> int | None:
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass
    data = await state.get_data()
    return data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_SALES + ":") and ":" in d and d.count(":") == 1))
async def handle_sales_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_sales_menu(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_SALES + ":orders:")))
async def handle_active_orders(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_active_orders(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_SALES + ":order_detail:")))
async def handle_order_detail(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_order_detail(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_SALES + ":order_refund:")))
async def handle_order_refund(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await show_order_refund_confirm(callback)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_SALES + ":order_refund_confirm:")))
async def handle_order_refund_confirmed(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    worker_manager=None,
):
    if await refund_active_order(callback, worker_manager=worker_manager):
        account_id, order_id, page = callback.data.split(":")[2:5]
        await _show_order_detail(
            callback, bot, state, answer_callback=False,
            data=f"{SalesKeyboards.PREFIX_SALES}:order_detail:{account_id}:{order_id}:{page}",
        )


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_SALES_ORDERS_PAGE_INPUT + ":")))
async def handle_orders_page_input(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_orders_page_input(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":") and d.count(":") == 1))
async def handle_auto_delivery(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_auto_delivery(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":toggle:")))
async def handle_ad_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_auto_delivery(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":products:") and "products_page_input" not in d))
async def handle_ad_products(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_products_management(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":products_page_input:")))
async def handle_ad_products_page_input(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_products_page_input(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":search_lot:")))
async def handle_ad_search_lot(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_product_search(callback, bot, state)


@router.callback_query(
    F.data.func(
        lambda d: d.startswith(
            SalesKeyboards.PREFIX_AD + ":configured_search:"
        )
    )
)
async def handle_ad_configured_search(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    await _show_configured_lot_search(callback, bot, state)


@router.callback_query(
    F.data.func(
        lambda d: d.startswith(
            SalesKeyboards.PREFIX_AD + ":configured_search_page:"
        )
    )
)
async def handle_ad_configured_search_page(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    await _show_configured_lot_search_page(callback, bot, state)


@router.callback_query(
    F.data.func(
        lambda d: d.startswith(
            SalesKeyboards.PREFIX_AD + ":configured_search_page_input:"
        )
    )
)
async def handle_ad_configured_search_page_input(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    await _start_configured_lot_search_page_input(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":lot:")))
async def handle_ad_lot(callback: CallbackQuery, bot: Bot, state: FSMContext):
    if ":from_lots:" in callback.data:
        await state.set_state(None)
    else:
        await state.clear()
    await _show_lot_detail(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":add:")))
async def handle_ad_add(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_add_products(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":view:")))
async def handle_ad_view(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_products_page(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":del_product:")))
async def handle_ad_del_product(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _delete_product(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":clear_confirm:")))
async def handle_ad_clear_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_clear_confirm(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":clear:")))
async def handle_ad_clear(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _clear_products(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":lot_toggle:")))
async def handle_ad_lot_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_lot_delivery(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":del_lot_confirm:")))
async def handle_ad_del_lot_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_delete_lot_confirm(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":del_lot:") and "del_lot_confirm" not in d))
async def handle_ad_del_lot(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _delete_lot(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":template:")))
async def handle_ad_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_delivery_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":tpl_toggle:")))
async def handle_ad_tpl_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_delivery_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":lot_template:")))
async def handle_ad_lot_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_lot_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":lot_tpl_toggle:")))
async def handle_ad_lot_tpl_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_lot_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":edit_lot_tpl:")))
async def handle_ad_edit_lot_tpl(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_edit_lot_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":clear_lot_tpl:")))
async def handle_ad_clear_lot_tpl(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _clear_lot_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":lot_post_msg:")))
async def handle_ad_lot_post_msg(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_lot_post_message(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":lot_post_toggle:")))
async def handle_ad_lot_post_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_lot_post_message(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":edit_lot_post:")))
async def handle_ad_edit_lot_post(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_edit_lot_post_message(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":clear_lot_post:")))
async def handle_ad_clear_lot_post(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _confirm_clear_lot_post_message(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":clear_lot_post_confirm:")))
async def handle_ad_clear_lot_post_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _clear_lot_post_message(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":edit_template:")))
async def handle_ad_edit_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_edit_delivery_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":reset_template:")))
async def handle_ad_reset_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _reset_standard_template(
        callback, bot, state,
        field="auto_delivery_template",
        default=DEFAULT_DELIVERY_TEMPLATE,
        menu_callback=f"{SalesKeyboards.PREFIX_AD}:template",
        show_menu=_show_delivery_template,
    )


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":delay:") and "delay_" not in d))
async def handle_ad_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_delivery_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":delay_set:")))
async def handle_ad_delay_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_delivery_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":delay_random:")))
async def handle_ad_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_delivery_delay_random(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":delay_custom:")))
async def handle_ad_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_delivery_delay_custom(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":multi:") and "multi_toggle" not in d))
async def handle_ad_multi(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_multi_delivery(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":multi_toggle:")))
async def handle_ad_multi_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_multi_delivery(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":quantity:") and "quantity_toggle" not in d))
async def handle_ad_quantity(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_quantity_delivery(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":quantity_toggle:")))
async def handle_ad_quantity_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_quantity_delivery(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":deactivate:") and "deactivate_toggle" not in d))
async def handle_ad_deactivate(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_deactivate_on_zero(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":deactivate_toggle:")))
async def handle_ad_deactivate_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_deactivate_on_zero(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AD + ":log:")))
async def handle_ad_log(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.set_state(None)
    await _show_delivery_log(callback, bot, state)


@router.callback_query(F.data.func(
    lambda d: any(
        d.startswith(f"{prefix}:log_page_input:")
        for prefix in (
            SalesKeyboards.PREFIX_AD,
            SalesKeyboards.PREFIX_RV,
            SalesKeyboards.PREFIX_AF,
            SalesKeyboards.PREFIX_RM,
        )
    )
))
async def handle_sales_log_page_input(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    await _start_sales_log_page_input(callback, bot, state)


@router.callback_query(F.data.func(
    lambda d: any(
        d.startswith(f"{prefix}:log_date_input:")
        for prefix in (
            SalesKeyboards.PREFIX_AD,
            SalesKeyboards.PREFIX_RV,
            SalesKeyboards.PREFIX_AF,
            SalesKeyboards.PREFIX_RM,
        )
    )
))
async def handle_sales_log_date_input(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    await _start_sales_log_date_input(callback, bot, state)


@router.callback_query(F.data.func(
    lambda d: any(
        d.startswith(f"{prefix}:log_date_reset:")
        for prefix in (
            SalesKeyboards.PREFIX_AD,
            SalesKeyboards.PREFIX_RV,
            SalesKeyboards.PREFIX_AF,
            SalesKeyboards.PREFIX_RM,
        )
    )
))
async def handle_sales_log_date_reset(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    await _reset_sales_log_date(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":") and d.count(":") == 1))
async def handle_reviews(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_reviews_menu(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":toggle:")))
async def handle_rv_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_reviews(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":edit_general:")))
async def handle_rv_edit_general(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_review_general_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":reset_general:")))
async def handle_rv_reset_general(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _reset_standard_template(
        callback, bot, state,
        field="review_response_template",
        default=DEFAULT_REVIEW_RESPONSE_TEMPLATE,
        menu_callback=SalesKeyboards.PREFIX_RV,
        show_menu=_show_reviews_menu,
    )


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":stars:")))
async def handle_rv_stars(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_review_stars_menu(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":star:")))
async def handle_rv_star(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_star_templates(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":add_tpl:")))
async def handle_rv_add_tpl(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_add_review_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":edit_tpls:")))
async def handle_rv_edit_tpls(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_edit_templates_list(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":edit_tpl:")))
async def handle_rv_edit_tpl(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_template_actions(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":change_tpl:")))
async def handle_rv_change_tpl(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_change_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":tpl_toggle:")))
async def handle_rv_tpl_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_review_template_active(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":del_tpl:")))
async def handle_rv_del_tpl(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_delete_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":del_tpl_confirm:")))
async def handle_rv_del_tpl_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _delete_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":del_all_tpls:")))
async def handle_rv_del_all(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_delete_all_templates(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":del_all_confirm:")))
async def handle_rv_del_all_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _delete_all_templates(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":delay:") and "delay_" not in d))
async def handle_rv_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_review_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":delay_set:")))
async def handle_rv_delay_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_review_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":delay_random:")))
async def handle_rv_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_review_delay_random(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":delay_custom:")))
async def handle_rv_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_review_delay_custom(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":log:")))
async def handle_rv_log(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.set_state(None)
    await _show_review_log(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RV + ":log_stars:")))
async def handle_rv_log_stars(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    await _cycle_review_log_stars(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":") and d.count(":") == 1))
async def handle_auto_refund(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_auto_refund_menu(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":toggle:")))
async def handle_af_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_auto_refund(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":stars:") and "stars_set" not in d))
async def handle_af_stars(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_auto_refund_stars(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":stars_set:")))
async def handle_af_stars_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_auto_refund_stars(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":delay:")))
async def handle_af_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_auto_refund_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":delay_set:")))
async def handle_af_delay_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_auto_refund_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":delay_custom:")))
async def handle_af_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_auto_refund_delay_custom(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":delay_random:")))
async def handle_af_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_auto_refund_delay_random(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":max_amount:")))
async def handle_af_max_amount(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_auto_refund_max_amount(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":max_amount_set:")))
async def handle_af_max_amount_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_auto_refund_max_amount(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":max_amount_custom:")))
async def handle_af_max_amount_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_auto_refund_max_amount_custom(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":delete_review:")))
async def handle_af_delete_review(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_auto_refund_delete_review(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":message:") and "message_toggle" not in d and "message_edit" not in d and "message_clear" not in d))
async def handle_af_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_auto_refund_message(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":message_toggle:")))
async def handle_af_message_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_auto_refund_message(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":message_edit:")))
async def handle_af_message_edit(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_auto_refund_message_edit(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":message_clear_confirm:")))
async def handle_af_message_clear_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _confirm_auto_refund_message_clear(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":message_clear:")))
async def handle_af_message_clear(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _clear_auto_refund_message(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_AF + ":log:")))
async def handle_af_log(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.set_state(None)
    await _show_auto_refund_log(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":") and d.count(":") == 1))
async def handle_reminders(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_reminder_menu(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":toggle:")))
async def handle_rm_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_reminder(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":delay:") and "delay_set" not in d and "delay_custom" not in d))
async def handle_rm_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_reminder_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":delay_set:")))
async def handle_rm_delay_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_reminder_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":delay_custom:")))
async def handle_rm_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_reminder_delay_custom(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":template:")))
async def handle_rm_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_reminder_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":edit_template:")))
async def handle_rm_edit_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_edit_reminder_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":clear_template_confirm:")))
async def handle_rm_clear_template_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _clear_reminder_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":clear_template:")))
async def handle_rm_clear_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _clear_reminder_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":manual:")))
async def handle_rm_manual(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_reminder_manual_menu(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":send_all:") and "confirm" not in d))
async def handle_rm_send_all(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _confirm_send_all(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":send_all_confirm:")))
async def handle_rm_send_all_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _send_all_reminders(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":send_custom:") and "confirm" not in d))
async def handle_rm_send_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_send_custom(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":send_custom_confirm:")))
async def handle_rm_send_custom_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _send_custom_reminders(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":min_age:") and "min_age_set" not in d and "min_age_custom" not in d))
async def handle_rm_min_age(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_reminder_min_age(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":min_age_set:")))
async def handle_rm_min_age_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_reminder_min_age(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":min_age_custom:")))
async def handle_rm_min_age_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_reminder_min_age_custom(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(SalesKeyboards.PREFIX_RM + ":log:")))
async def handle_rm_log(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.set_state(None)
    await _show_reminder_log(callback, bot, state)


@router.callback_query(F.data == "noop")
async def handle_noop(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await callback.answer()


@router.message(DeliverySG.waiting_lot_search)
async def handle_lot_search(message: Message, bot: Bot, state: FSMContext):
    await _process_lot_search(message, bot, state)


@router.message(DeliverySG.waiting_configured_lot_search)
async def handle_configured_lot_search(
    message: Message,
    bot: Bot,
    state: FSMContext,
):
    await _process_configured_lot_search(message, bot, state)


@router.message(DeliverySG.waiting_configured_lot_search_page)
async def handle_configured_lot_search_page(
    message: Message,
    bot: Bot,
    state: FSMContext,
):
    await _process_configured_lot_search_page(message, bot, state)


@router.message(DeliverySG.waiting_add_products, F.text)
async def handle_add_products_text(message: Message, bot: Bot, state: FSMContext):
    await _process_add_products(message, bot, state)


@router.message(DeliverySG.waiting_add_products, F.document)
@router.message(DeliverySG.waiting_add_products_file, F.document)
async def handle_add_products_file(message: Message, bot: Bot, state: FSMContext):
    await _process_add_products_file(message, bot, state)


@router.message(DeliverySG.waiting_delivery_template)
async def handle_delivery_template(message: Message, bot: Bot, state: FSMContext):
    await _process_delivery_template(message, bot, state)


@router.message(DeliverySG.waiting_lot_delivery_template)
async def handle_lot_delivery_template(message: Message, bot: Bot, state: FSMContext):
    await _process_lot_template(message, bot, state)


@router.message(DeliverySG.waiting_lot_post_delivery_message)
async def handle_lot_post_delivery_message(message: Message, bot: Bot, state: FSMContext):
    await _process_lot_post_message(message, bot, state)


@router.message(DeliverySG.waiting_products_page)
async def handle_products_page_input(message: Message, bot: Bot, state: FSMContext):
    await _process_products_page_input(message, bot, state)


@router.message(DeliverySG.waiting_orders_page)
async def handle_orders_page_text(message: Message, bot: Bot, state: FSMContext):
    await _process_orders_page_input(message, bot, state)


@router.message(DeliverySG.waiting_log_page)
async def handle_sales_log_page_text(
    message: Message,
    bot: Bot,
    state: FSMContext,
):
    await _process_sales_log_page_input(message, bot, state)


@router.message(DeliverySG.waiting_log_date)
async def handle_sales_log_date_text(
    message: Message,
    bot: Bot,
    state: FSMContext,
):
    await _process_sales_log_date_input(message, bot, state)


@router.message(DeliverySG.waiting_delivery_delay_custom)
async def handle_delivery_delay_custom(message: Message, bot: Bot, state: FSMContext):
    await _process_delivery_delay_custom(message, bot, state)


@router.message(DeliverySG.waiting_delivery_delay_random)
async def handle_delivery_delay_random(message: Message, bot: Bot, state: FSMContext):
    await _process_delivery_delay_random(message, bot, state)


@router.message(ReviewSG.waiting_template)
async def handle_review_template(message: Message, bot: Bot, state: FSMContext):
    await _process_review_template(message, bot, state)


@router.message(ReviewSG.waiting_general_template)
async def handle_review_general_template(message: Message, bot: Bot, state: FSMContext):
    await _process_review_general_template(message, bot, state)


@router.message(ReviewSG.waiting_delay_custom)
async def handle_review_delay_custom(message: Message, bot: Bot, state: FSMContext):
    await _process_review_delay_custom(message, bot, state)


@router.message(ReviewSG.waiting_delay_random)
async def handle_review_delay_random(message: Message, bot: Bot, state: FSMContext):
    await _process_review_delay_random(message, bot, state)


@router.message(AutoRefundSG.waiting_delay_custom)
async def handle_auto_refund_delay_custom(message: Message, bot: Bot, state: FSMContext):
    await _process_auto_refund_delay_custom(message, bot, state)


@router.message(AutoRefundSG.waiting_delay_random)
async def handle_auto_refund_delay_random(message: Message, bot: Bot, state: FSMContext):
    await _process_auto_refund_delay_random(message, bot, state)


@router.message(AutoRefundSG.waiting_max_amount_custom)
async def handle_auto_refund_max_amount_custom(message: Message, bot: Bot, state: FSMContext):
    await _process_auto_refund_max_amount_custom(message, bot, state)


@router.message(AutoRefundSG.waiting_message_template)
async def handle_auto_refund_message_template(message: Message, bot: Bot, state: FSMContext):
    await _process_auto_refund_message_template(message, bot, state)


@router.message(ReminderSG.waiting_template)
async def handle_reminder_template(message: Message, bot: Bot, state: FSMContext):
    await _process_reminder_template(message, bot, state)


@router.message(ReminderSG.waiting_delay_custom)
async def handle_reminder_delay_custom(message: Message, bot: Bot, state: FSMContext):
    await _process_reminder_delay_custom(message, bot, state)


@router.message(ReminderSG.waiting_min_age_custom)
async def handle_reminder_min_age_custom(message: Message, bot: Bot, state: FSMContext):
    await _process_reminder_min_age_custom(message, bot, state)


@router.message(ReminderSG.waiting_custom_message)
async def handle_reminder_custom_message(message: Message, bot: Bot, state: FSMContext):
    await _process_reminder_custom_message(message, bot, state)


def _account_link(account) -> str:
    if account.funpay_user_id:
        url = f"https://funpay.com/users/{account.funpay_user_id}/"
        return f'<a href="{url}">{account.username}</a>'
    return account.username


async def _upload_photo_to_funpay(message: Message, bot: Bot, account_id: int, user_id: int) -> tuple[int | None, str | None]:
    if not message.photo:
        return None, None

    try:
        photo = message.photo[-1]
        telegram_file_id = photo.file_id
        file_info = await bot.get_file(telegram_file_id)
        downloaded_file = await bot.download_file(file_info.file_path)

        account = await AccountService.get_account_by_id(account_id, user_id)
        if not account:
            return None, None

        from funpay_api.account import Account as FunPayAccount, parse_proxy
        from services.encryption_service import get_encryption_service

        # Ключ может лежать в secret_store: читать только через сервис шифрования.
        enc = get_encryption_service()
        golden_key = enc.decrypt(account.golden_key_encrypted)
        proxy = parse_proxy(enc.decrypt(account.proxy_encrypted)) if account.proxy_encrypted else None

        fp_account = FunPayAccount(golden_key, proxy=proxy)
        await asyncio.to_thread(fp_account.get)
        image_id = await asyncio.to_thread(
            fp_account.upload_image,
            downloaded_file,
            type_="chat",
        )
        logger.info(f"Uploaded image to FunPay, image_id={image_id}, telegram_file_id={telegram_file_id}")
        return image_id, telegram_file_id
    except Exception as e:
        logger.error(f"Ошибка загрузки фото на FunPay: {e}")
        raise


_ACTIVE_ORDERS_COUNT_TTL = 60.0
_active_orders_count_local_cache: dict[int, tuple[float, int]] = {}
_active_orders_count_refresh_tasks: dict[int, asyncio.Task] = {}


async def _refresh_active_orders_count(account, account_id: int) -> None:
    try:
        from services.redis_client import get_redis_async
        from services.statistics_service import StatisticsService

        data = await asyncio.to_thread(StatisticsService.get_active_orders, account)
        count = len(data.get("orders", [])) if data.get("success") else 0
        _active_orders_count_local_cache[account_id] = (time.monotonic(), count)
        redis = await get_redis_async()
        if redis is not None:
            try:
                await redis.set(f"orders:active:count:{account_id}", count, ex=60)
            except Exception:
                pass
    except Exception as exc:
        logger.debug("Не удалось обновить счётчик активных заказов %s: %s", account_id, exc)
    finally:
        _active_orders_count_refresh_tasks.pop(account_id, None)


async def _get_active_orders_count_cached(account, account_id: int) -> int:
    cached_local = _active_orders_count_local_cache.get(account_id)
    if cached_local and time.monotonic() - cached_local[0] < _ACTIVE_ORDERS_COUNT_TTL:
        return cached_local[1]

    from services.redis_client import get_redis_async
    cache_key = f"orders:active:count:{account_id}"
    r = await get_redis_async()
    if r is not None:
        try:
            cached = await r.get(cache_key)
            if cached is not None:
                count = int(cached)
                _active_orders_count_local_cache[account_id] = (time.monotonic(), count)
                return count
        except Exception:
            pass

    task = _active_orders_count_refresh_tasks.get(account_id)
    if task is None or task.done():
        _active_orders_count_refresh_tasks[account_id] = asyncio.create_task(
            _refresh_active_orders_count(account, account_id)
        )
    return cached_local[1] if cached_local else 0


async def _show_sales_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return
    if not settings_account_is_available(account):
        await show_settings_account_unavailable(callback, account_id)
        await callback.answer()
        return

    settings = await SettingsService.get_or_create_settings(account_id)

    active_orders_count = await _get_active_orders_count_cached(account, account_id)

    await callback.message.edit_text(
        settings_screen(s.sales_menu_title),
        reply_markup=SalesKeyboards.sales_menu(
            account_id, settings.auto_delivery_enabled, settings.review_response_enabled,
            settings.reminder_enabled, active_orders_count,
            af_enabled=settings.auto_refund_enabled, s=s
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _show_active_orders(callback: CallbackQuery, bot: Bot, state: FSMContext):
    from services.account_service import AccountService
    from services.statistics_service import StatisticsService

    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    page = int(parts[3]) if len(parts) > 3 else 1

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        if callback.id != "fake":
            await callback.answer(s.err_account_not_found, show_alert=True)
        return

    if callback.id != "fake":
        await callback.answer()
    try:
        await callback.message.edit_text(
            settings_screen("📦 <b>Активные заказы</b>", "⏳ Загружаем активные заказы…"),
            reply_markup=None,
        )
    except Exception:
        pass
    data = await asyncio.to_thread(StatisticsService.get_active_orders, account)
    if not data.get("success"):
        await callback.message.edit_text(
            s.err_something_wrong,
            reply_markup=SalesKeyboards.empty_list_back(account_id, s=s),
        )
        return

    orders = data.get("orders", [])

    for o in orders:
        oid = o.get("order_id")
        if oid:
            _orders_cache[(user_id, account_id, oid)] = o

    if not orders:
        await callback.message.edit_text(
            settings_text(s.orders_title),
            reply_markup=SalesKeyboards.empty_list_back(account_id, s=s),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
            parse_mode="HTML",
        )
        return

    per_page = 10
    total_pages = (len(orders) + per_page - 1) // per_page
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    end_idx = start_idx + per_page
    page_orders = orders[start_idx:end_idx]

    def _mono(text: str) -> str:
        return f"<code>{text}</code>"

    text = (
        f"{s.orders_title}\n\n"
        f"Незавершённых заказов: {_mono(str(len(orders)))}"
    )
    await callback.message.edit_text(
        settings_text(text),
        reply_markup=SalesKeyboards.active_orders_list(account_id, page_orders, page, total_pages, s=s),
        link_preview_options=LinkPreviewOptions(is_disabled=True))


async def _show_order_detail(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    *,
    answer_callback: bool = True,
    data: str | None = None,
    back_callback: str | None = None,
    refund_callback: str | None = None,
):
    from services.account_service import AccountService
    from services.statistics_service import StatisticsService

    user_id = callback.from_user.id
    s = get_strings(user_id)
    if answer_callback:
        await callback.answer()
    parts = (data or callback.data or "").split(":")
    if len(parts) < 4:
        return
    try:
        account_id = int(parts[2])
    except ValueError:
        return

    current_page = 1
    if len(parts) > 4:
        try:
            current_page = int(parts[-1])
            order_id = ":".join(parts[3:-1])
        except ValueError:
            order_id = ":".join(parts[3:])
            current_page = 1
    else:
        order_id = parts[3]

    if not order_id or order_id == "None":
        await callback.message.edit_text(
            "❌ ID заказа не найден.",
            reply_markup=SalesKeyboards.order_detail_back(
                account_id,
                current_page,
                order_id=order_id,
                back_callback=back_callback,
                s=s,
            ),
        )
        return

    account = await AccountService.get_account_by_id(account_id, callback.from_user.id)
    if not account:
        return

    data = StatisticsService.get_order_detail(account, order_id)
    if not data.get("success"):
        error_msg = data.get("error", "Неизвестная ошибка")
        logger.error(f"Ошибка загрузки заказа {order_id}: {error_msg}")

        def _mono(text: str) -> str:
            return f"<code>{text}</code>"

        await callback.message.edit_text(
            settings_text(f"❌ Не удалось загрузить детали заказа.\n\n"
            f"Ошибка: {_mono(error_msg)}"),
            reply_markup=SalesKeyboards.order_detail_back(
                account_id,
                current_page,
                order_id=order_id,
                back_callback=back_callback,
                s=s,
            ),
        )
        return

    order = data["order"]
    username = data.get("username", account.username)

    cached = _orders_cache.get((callback.from_user.id, account_id, order_id))
    if cached:
        if not order.get("date") and cached.get("date"):
            full_date = cached["date"]
            date_parts = full_date.rsplit(",", 1)
            if len(date_parts) == 2:
                order["date"] = date_parts[0].strip()
                order["time"] = date_parts[1].strip()
            else:
                order["date"] = full_date
        if not order.get("buyer") and cached.get("buyer"):
            order["buyer"] = cached["buyer"]
        if not order.get("price") and cached.get("price"):
            order["price"] = cached["price"]
            order["currency"] = cached.get("currency", "₽")

    status_map = {
        "paid": "Ожидает подтверждения",
        "closed": "Завершён",
        "refunded": "Возвращён",
    }
    status_emoji_map = {
        "paid": "📦",
        "closed": "✅",
        "refunded": "↩️",
    }
    status = order.get("status", "paid")
    status_text = status_map.get(status, status)
    title_emoji = status_emoji_map.get(status, "📦")

    lot_name = order.get("lot_name", order.get("description", "Заказ"))
    order_url = order.get("url") or f"https://funpay.com/orders/{escape(order_id)}/"
    lot_url = order.get("lot_url")
    if not lot_url and order.get("lot_id"):
        lot_url = f"https://funpay.com/lots/offer?id={order['lot_id']}"
    title_link = f'<a href="{escape(str(order_url), quote=True)}">{escape(lot_name)}</a>'
    buyer = str(order.get("buyer", "") or "")
    buyer_id = order.get("buyer_id")
    if buyer and buyer_id:
        buyer_link = f'<a href="https://funpay.com/users/{int(buyer_id)}/">{escape(buyer)}</a>'
    else:
        buyer_link = escape(buyer) or "—"
    order_link = (
        f'<a href="{order_url}">#{escape(order.get("order_id", order_id))}</a>'
    )

    def _mono(text: str) -> str:
        return f"<code>{text}</code>"

    def _fmt_price(price: float, currency: str = "₽") -> str:
        if price == int(price):
            return f"{int(price):,} {currency}".replace(",", " ")
        return f"{price:,.2f} {currency}".replace(",", " ")

    price_val = order.get("price", 0)
    price_currency = order.get("currency", "₽")
    price_formatted = _fmt_price(price_val, price_currency)

    date_str = str(order.get("date", "") or "").strip()
    time_str = str(order.get("time", "") or "").strip()
    date_lines = ""
    if date_str:
        date_lines += f"📅 Дата: {_mono(escape(date_str))}\n"
    if time_str:
        date_lines += f"🕐 Время: {_mono(escape(time_str))}\n"

    text = (
        f"{title_emoji} <b>{'Заказ' if status == 'paid' else 'Продажа' if status == 'closed' else 'Возврат'}"
        f" — {title_link}</b>\n\n"
        f"🆔 Заказ: {order_link}\n"
        f"👤 Покупатель: {buyer_link}\n"
        f"💰 Сумма: {_mono(price_formatted)}\n"
    ) + date_lines + (
        f"{status_emoji_map.get(status, '⏳')}"
        f" Статус: {_mono(status_text)}"
    )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=SalesKeyboards.order_detail_back(
            account_id,
            current_page,
            order_id=order_id,
            order_url=order_url,
            can_refund=status == "paid",
            back_callback=back_callback,
            refund_callback=refund_callback,
            s=s,
        ),
        link_preview_options=LinkPreviewOptions(is_disabled=True))


async def show_order_refund_confirm(
    callback: CallbackQuery,
    *,
    confirm: str | None = None,
    cancel: str | None = None,
) -> None:
    parts = callback.data.split(":")
    if len(parts) != 5:
        await callback.answer("Некорректный заказ", show_alert=True)
        return
    try:
        account_id = int(parts[2])
        page = max(1, int(parts[4]))
    except ValueError:
        await callback.answer("Некорректный заказ", show_alert=True)
        return
    order_id = parts[3]
    account = await AccountService.get_account_by_id(
        account_id,
        callback.from_user.id,
    )
    if not account:
        await callback.answer("Аккаунт не найден", show_alert=True)
        return

    from services.statistics_service import StatisticsService

    data = await asyncio.to_thread(
        StatisticsService.get_order_detail,
        account,
        order_id,
    )
    order = data.get("order") if data.get("success") else None
    if not order or order.get("status") != "paid":
        await callback.answer(
            "Возврат доступен только для активного заказа",
            show_alert=True,
        )
        return

    await callback.answer()
    await callback.message.edit_text(
        settings_text(refund_confirm_text(order_id)),
        reply_markup=SalesKeyboards.order_refund_confirm(
            account_id,
            order_id,
            page,
            s=get_strings(callback.from_user.id),
            confirm=confirm,
            cancel=cancel,
        ),
        parse_mode="HTML",
    )


async def refund_active_order(callback: CallbackQuery, *, worker_manager=None) -> bool:
    parts = callback.data.split(":")
    if len(parts) != 5:
        await callback.answer("Некорректный заказ", show_alert=True)
        return False
    try:
        account_id = int(parts[2])
    except ValueError:
        await callback.answer("Некорректный заказ", show_alert=True)
        return False
    order_id = parts[3]
    account = await AccountService.get_account_by_id(
        account_id,
        callback.from_user.id,
    )
    if not account:
        await callback.answer("Аккаунт не найден", show_alert=True)
        return False
    if worker_manager is None:
        await callback.answer("FunPay сейчас недоступен", show_alert=True)
        return False

    try:
        fp_account = await asyncio.to_thread(worker_manager.get_account, account_id)
        if fp_account is None:
            raise RuntimeError("аккаунт FunPay не запущен")
        refunded = await asyncio.to_thread(fp_account.refund, order_id)
        if refunded is False:
            raise RuntimeError("FunPay отклонил возврат")
    except Exception as error:
        logger.exception("[%s] Ручной возврат заказа %s не выполнен", account_id, order_id)
        await callback.answer(
            f"Возврат не выполнен: {error}",
            show_alert=True,
        )
        return False

    await callback.answer(refund_done_toast(order_id))
    return True


async def _start_orders_page_input(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await callback.answer()
    parts = callback.data.split(":")
    if len(parts) < 3:
        return
    try:
        account_id = int(parts[1])
        total_pages = int(parts[2])
    except ValueError:
        return

    user_id = callback.from_user.id
    s = get_strings(user_id)
    await state.set_state(DeliverySG.waiting_orders_page)
    await state.update_data({
        "account_id": account_id,
        "total_pages": total_pages,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    await callback.message.edit_text(
        settings_text(f"📄 <b>Переход на страницу</b>\n\n"
        f"Всего страниц: <code>{total_pages}</code>\n\n"
        f"Введите номер страницы:"),
        reply_markup=SalesKeyboards.orders_page_input_cancel(account_id, s=s),
    )


async def _process_orders_page_input(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get("account_id")
    total_pages = state_data.get("total_pages", 1)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id:
        await state.clear()
        if prompt_msg_id:
            await bot.edit_message_text(s.err_account_not_found, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(message.chat.id, s.err_account_not_found)
        return

    try:
        page = int(message.text.strip())
        if page < 1 or page > total_pages:
            raise ValueError
    except ValueError:
        if prompt_msg_id:
            await bot.edit_message_text(
                s.err_invalid_input,
                chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.orders_page_input_cancel(account_id, s=s))
        else:
            await bot.send_message(message.chat.id, s.err_invalid_input)
        return

    await state.clear()

    from types import SimpleNamespace
    fake_callback = SimpleNamespace()
    fake_callback.from_user = message.from_user
    if prompt_msg_id:
        fake_callback.message = SimpleNamespace()
        fake_callback.message.chat = message.chat
        fake_callback.message.message_id = prompt_msg_id
        fake_callback.message.edit_text = lambda *a, **kw: bot.edit_message_text(
            *a, chat_id=message.chat.id, message_id=prompt_msg_id, **kw
        )
    else:
        msg = await bot.send_message(
            message.chat.id,
            f"📄 Переход на страницу {page}...",
        )
        fake_callback.message = msg
    fake_callback.data = f"{SalesKeyboards.PREFIX_SALES}:orders:{account_id}:{page}"
    fake_callback.id = "fake"

    async def _noop_answer(*a, **kw):
        pass
    fake_callback.answer = _noop_answer

    await _show_active_orders(fake_callback, bot, state)


async def _show_auto_delivery(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    lots_count = await SettingsService.get_lots_with_delivery_count(account_id)
    today_count = await SettingsService.get_today_delivery_count(account_id)

    text = (
        f"🤖 <b>Автовыдача</b>\n\n"
        f"📤 Выдач за сегодня: <code>{today_count}</code>"
    )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=SalesKeyboards.auto_delivery_menu(
            account_id,
            enabled=settings.auto_delivery_enabled,
            lots_count=lots_count,
            today_count=today_count,
            delay=settings.auto_delivery_delay,
            delay_random_min=settings.auto_delivery_delay,
            delay_random_max=settings.auto_delivery_delay_max,
            s=s,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _toggle_auto_delivery(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    if not settings.auto_delivery_enabled:
        async with get_session() as session:
            result = await session.execute(
                select(AutoDeliveryProduct.id)
                .join(
                    AutoDeliveryLotConfig,
                    and_(
                        AutoDeliveryLotConfig.account_id
                        == AutoDeliveryProduct.account_id,
                        AutoDeliveryLotConfig.lot_id
                        == AutoDeliveryProduct.lot_id,
                    ),
                )
                .where(
                    AutoDeliveryProduct.account_id == account_id,
                    AutoDeliveryProduct.is_delivered.is_(False),
                    AutoDeliveryLotConfig.enabled.is_(True),
                )
                .limit(1)
            )
            if result.scalar_one_or_none() is None:
                await callback.answer(
                    "Сначала добавьте товар и включите хотя бы один лот с автовыдачей.",
                    show_alert=True,
                )
                return

    await SettingsService.toggle_setting(account_id, "auto_delivery_enabled")
    callback = callback.model_copy(update={'data': f"{SalesKeyboards.PREFIX_AD}:{account_id}"})
    await _show_auto_delivery(callback, bot, state)


async def _show_products_management(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    page = int(parts[3]) if len(parts) > 3 else 1
    await state.clear()

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    lots = await SettingsService.get_lots_with_products(account_id)
    name = _account_link(account)

    if lots:
        try:
            from services.encryption_service import get_encryption_service
            from funpay_api.account import Account, parse_proxy
            encryption = get_encryption_service()
            golden_key = encryption.decrypt(account.golden_key_encrypted)
            proxy = None
            if account.proxy_encrypted:
                proxy = parse_proxy(encryption.decrypt(account.proxy_encrypted))
            fp = Account(golden_key=golden_key, proxy=proxy)
            await asyncio.to_thread(fp.get)
            fp_lots = await asyncio.to_thread(fp.get_lots)
            fp_names = {}
            for fl in fp_lots:
                lid = fl.get("lot_id")
                desc = fl.get("description") or ""
                if lid and desc:
                    fp_names[lid] = desc
            for lot in lots:
                real_name = fp_names.get(lot["lot_id"])
                if real_name:
                    lot["lot_name"] = real_name
            await SettingsService.update_lot_names(account_id, fp_names)
        except Exception as e:
            logger.warning(f"Не удалось загрузить названия лотов: {e}")

    per_page = 10
    total_pages = max(1, (len(lots) + per_page - 1) // per_page)
    page = max(1, min(page, total_pages))
    page_lots = lots[(page - 1) * per_page: page * per_page]

    if not lots:
        text = "📦 <b>Управление товарами</b>"
    else:
        text = (
            f"📦 Управление товарами\n\n"
            f"Лоты с автовыдачей <code>({len(lots)})</code>:"
        )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=SalesKeyboards.products_management(
            account_id, page_lots, page, total_pages, s=s
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _show_configured_lot_search(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    await state.set_state(DeliverySG.waiting_configured_lot_search)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
        "configured_lot_search_results": [],
        "configured_lot_search_query": "",
    })

    await callback.message.edit_text(
        settings_text(
            "🔍 <b>Поиск лота с автовыдачей</b>\n\n"
            "Можно указать <code>ID</code>, точное название "
            "или часть названия лота.\n\n"
            "⬇️ Отправьте название или ID:"
        ),
        reply_markup=SalesKeyboards.configured_lot_search(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _render_configured_lot_search_results(
    message,
    *,
    account_id: int,
    page: int,
    state: FSMContext,
    s,
) -> None:
    data = await state.get_data()
    results = list(data.get("configured_lot_search_results") or [])
    query = str(data.get("configured_lot_search_query") or "")
    per_page = 10
    total_pages = max(1, ceil(len(results) / per_page))
    page = max(1, min(page, total_pages))
    page_lots = results[(page - 1) * per_page:page * per_page]

    text = (
        "🔍 <b>Результаты поиска</b>\n\n"
        f"Запрос: <code>{escape(query)}</code>\n"
        f"Найдено: <code>{len(results)}</code>"
    )
    await message.edit_text(
        settings_text(text),
        reply_markup=SalesKeyboards.configured_lot_search_results(
            account_id,
            page_lots,
            page,
            total_pages,
            s=s,
        ),
        parse_mode="HTML",
    )


async def _process_configured_lot_search(
    message: Message,
    bot: Bot,
    state: FSMContext,
):
    user_id = message.from_user.id
    s = get_strings(user_id)
    query = (message.text or "").strip()
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id or not prompt_msg_id:
        await state.clear()
        await bot.send_message(user_id, s.err_something_wrong)
        return

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await state.clear()
        await bot.edit_message_text(
            s.err_account_not_found,
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
        )
        return

    lots = await SettingsService.get_lots_with_products(account_id)
    matches = _match_configured_lots(lots, query)
    if not matches:
        await bot.edit_message_text(
            settings_error(
                "Лоты не найдены",
                "Измените запрос и попробуйте снова.",
            ),
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=SalesKeyboards.configured_lot_search(
                account_id,
                s=s,
            ),
            parse_mode="HTML",
        )
        return

    await state.update_data({
        "configured_lot_search_results": matches,
        "configured_lot_search_query": query,
    })
    await state.set_state(DeliverySG.waiting_configured_lot_search)
    await _render_configured_lot_search_results(
        _EditableSettingsMessage(bot, message.chat.id, prompt_msg_id),
        account_id=account_id,
        page=1,
        state=state,
        s=s,
    )


async def _show_configured_lot_search_page(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    page = int(parts[3])
    state_data = await state.get_data()

    if (
        state_data.get(StateData.SETTINGS_ACCOUNT_ID) != account_id
        or not state_data.get("configured_lot_search_results")
    ):
        callback = callback.model_copy(update={
            "data": (
                f"{SalesKeyboards.PREFIX_AD}:"
                f"configured_search:{account_id}"
            )
        })
        await _show_configured_lot_search(callback, bot, state)
        return

    await state.set_state(DeliverySG.waiting_configured_lot_search)
    await _render_configured_lot_search_results(
        callback.message,
        account_id=account_id,
        page=page,
        state=state,
        s=s,
    )
    await callback.answer()


async def _start_configured_lot_search_page_input(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    total_pages = int(parts[3])
    current_page = int(parts[4])

    await state.set_state(DeliverySG.waiting_configured_lot_search_page)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
        "configured_lot_search_total_pages": total_pages,
        "configured_lot_search_current_page": current_page,
    })
    await callback.message.edit_text(
        settings_text(
            "📄 <b>Переход к странице</b>\n\n"
            f"Всего страниц: <code>{total_pages}</code>\n\n"
            "⬇️ Отправьте номер страницы:"
        ),
        reply_markup=SalesKeyboards.configured_lot_search_page_cancel(
            account_id,
            current_page,
            s=s,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_configured_lot_search_page(
    message: Message,
    bot: Bot,
    state: FSMContext,
):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    total_pages = int(
        state_data.get("configured_lot_search_total_pages") or 1
    )
    current_page = int(
        state_data.get("configured_lot_search_current_page") or 1
    )

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        page = int((message.text or "").strip())
        if not 1 <= page <= total_pages:
            raise ValueError
    except ValueError:
        await bot.edit_message_text(
            settings_error(
                "Неверный номер страницы",
                f"Введите число от <code>1</code> "
                f"до <code>{total_pages}</code>.",
            ),
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=SalesKeyboards.configured_lot_search_page_cancel(
                account_id,
                current_page,
                s=s,
            ),
            parse_mode="HTML",
        )
        return

    await state.set_state(DeliverySG.waiting_configured_lot_search)
    await _render_configured_lot_search_results(
        _EditableSettingsMessage(bot, message.chat.id, prompt_msg_id),
        account_id=account_id,
        page=page,
        state=state,
        s=s,
    )


async def _show_product_search(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])

    await state.set_state(DeliverySG.waiting_lot_search)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    await callback.message.edit_text(
        settings_text("➕ Добавить товар\n\n"
        "Отправьте полное <code>название</code> лота\n"
        "или <code>ID</code> лота для поиска.\n\n"
        "⬇️ Отправьте название или ID:"),
        reply_markup=SalesKeyboards.product_search(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_lot_search(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    query = message.text.strip()
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_account_not_found, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_account_not_found)
        await state.clear()
        return

    from services.encryption_service import get_encryption_service
    from funpay_api.account import Account, parse_proxy

    try:
        encryption = get_encryption_service()
        golden_key = encryption.decrypt(account.golden_key_encrypted)
        proxy = None
        if account.proxy_encrypted:
            proxy = parse_proxy(encryption.decrypt(account.proxy_encrypted))

        fp_account = Account(golden_key=golden_key, proxy=proxy)
        await asyncio.to_thread(fp_account.get)
        lots = await asyncio.to_thread(fp_account.get_lots)
    except Exception as e:
        logger.error(f"Lot search API error for account {account_id}: {e}")
        if prompt_msg_id:
            await bot.edit_message_text(
                "❌ Ошибка подключения к FunPay. Попробуйте позже.",
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.product_search(account_id, s=s))
        else:
            await bot.send_message(
                user_id,
                "❌ Ошибка подключения к FunPay. Попробуйте позже.",
            )
        await state.clear()
        return

    found = None
    import re
    url_match = re.search(r"id=(\d+)", query)
    if url_match:
        search_id = int(url_match.group(1))
        for lot in lots:
            if lot.get("lot_id") == search_id:
                found = lot
                break
    else:
        for lot in lots:
            lot_id_str = str(lot.get("lot_id", ""))
            lot_name = lot.get("description") or lot.get("name") or ""
            if query.lower() in lot_name.lower() or query == lot_id_str:
                found = lot
                break

    await state.clear()

    if not found:
        if prompt_msg_id:
            await bot.edit_message_text(
                s.ad_lot_not_found, chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.product_search(account_id, s=s),
            )
        else:
            await bot.send_message(
                user_id,
                s.ad_lot_not_found,
                reply_markup=SalesKeyboards.product_search(account_id, s=s),
            )
        return

    lot_id = found["lot_id"]
    lot_name = (found.get("description") or "").strip()
    if not lot_name:
        try:
            info = await asyncio.to_thread(fp_account.get_lot_info, lot_id, found.get("node_id"))
            lot_name = ((info or {}).get("description") or "").strip()
        except Exception:
            logger.debug("Unable to load lot title for lot=%s", lot_id, exc_info=True)
    lot_name = lot_name or f"Лот #{lot_id}"
    count = await SettingsService.get_products_count(account_id, lot_id)

    created = await SettingsService.ensure_lot_delivery_config(account_id, lot_id, lot_name)
    if not created:
        text = (
            f"📦 Лот <b>{html.escape(lot_name)}</b> уже добавлен в автовыдачу.\n"
            f"Товаров: {count} шт."
        )
        kb = SalesKeyboards.lot_found(account_id, lot_id, lot_name, count, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb, parse_mode="HTML")
        else:
            await bot.send_message(user_id, text, reply_markup=kb, parse_mode="HTML")
        return

    text = (
        f"✅ Лот <b>{html.escape(lot_name)}</b> добавлен в автовыдачу.\n"
        "Откройте его и добавьте товары."
    )
    kb = SalesKeyboards.lot_found(account_id, lot_id, lot_name, count, s=s)
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb, parse_mode="HTML")
    else:
        await bot.send_message(user_id, text, reply_markup=kb, parse_mode="HTML")


async def _show_lot_detail(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])

    list_page = 1
    if len(parts) >= 5 and parts[4].isdigit():
        list_page = int(parts[4])

    back_to_lot_page = None
    if len(parts) >= 6 and parts[4] == "from_lots":
        back_to_lot_page = int(parts[5])

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    count = await SettingsService.get_products_count(account_id, lot_id)
    delivered = await SettingsService.get_products_total_delivered(account_id, lot_id)

    lot_config = await SettingsService.get_lot_delivery_config(account_id, lot_id)
    enabled = lot_config.enabled if lot_config else True

    lot_name = lot_config.lot_name if lot_config else None
    if not lot_name and back_to_lot_page is not None:
        try:
            from telegram.handlers.settings.lots_products import _cached_lot_name

            lot_name = _cached_lot_name(account_id, lot_id)
        except Exception:
            logger.debug(
                "Unable to resolve cached lot name for account=%s lot=%s",
                account_id,
                lot_id,
                exc_info=True,
            )
    lot_name = lot_name or f"Лот #{lot_id}"

    text = (
        f"📦 {_lot_title_link(lot_id, lot_name)}\n\n"
        f"📦 Товаров: <code>{count} шт.</code>\n"
        f"📤 Выдано: <code>{delivered} шт.</code>"
    )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=SalesKeyboards.lot_detail(
            account_id, lot_id, count, enabled,
            multi_delivery=lot_config.multi_delivery if lot_config else False,
            quantity_delivery=lot_config.quantity_delivery if lot_config else True,
            deactivate_on_zero=lot_config.deactivate_on_zero if lot_config else True,
            back_to_lot_page=back_to_lot_page,
            page=list_page,
            s=s,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


def _delivery_lot_name(account_id: int, lot_id: int, lot_config) -> str:
    placeholder = f"Лот #{lot_id}"
    if lot_config and lot_config.lot_name not in ("", placeholder):
        return lot_config.lot_name
    from telegram.handlers.settings.lots_products import _cached_lot_name

    return _cached_lot_name(account_id, lot_id) or placeholder


async def _start_add_products(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])

    lot_config = await SettingsService.get_lot_delivery_config(account_id, lot_id)
    lot_name = _delivery_lot_name(account_id, lot_id, lot_config)

    await state.set_state(DeliverySG.waiting_add_products)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_LOT_ID: lot_id,
        StateData.SETTINGS_LOT_NAME: lot_name,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    text = (
        f"➕ Добавление товаров\n\n"
        f"Отправьте товары для автовыдачи.\n"
        f"Каждый товар с новой строки.\n\n"
        f"Или отправьте файл <code>.txt</code> с товарами.\n\n"
        f"⬇️ Отправьте товары:"
    )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=SalesKeyboards.add_products(account_id, lot_id, s=s),
        parse_mode="HTML")
    await callback.answer()


async def _process_add_products(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    lot_id = state_data.get(StateData.SETTINGS_LOT_ID)
    lot_name = state_data.get(StateData.SETTINGS_LOT_NAME, f"Лот #{lot_id}")
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not account_id or not lot_id:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    items = [line.strip() for line in message.text.strip().split("\n") if line.strip()]
    if not items:
        if prompt_msg_id:
            await bot.edit_message_text(
                s.ad_lot_not_found, chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.add_products(account_id, lot_id, s=s),
            )
        else:
            await bot.send_message(user_id, s.ad_lot_not_found)
        return

    try:
        added = await SettingsService.add_products(account_id, lot_id, lot_name, items)
        total = await SettingsService.get_products_count(account_id, lot_id)
    except Exception:
        # The goods stay in the chat: the seller only has to send them again.
        logger.exception("Failed to add products for lot %s", lot_id)
        await message.answer(settings_error(
            "Не удалось добавить товары",
            "FunPay не ответил или лот удалён. Попробуйте отправить товары ещё раз через минуту.",
        ), parse_mode="HTML")
        return
    duplicates = len(items) - added
    await state.clear()
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    text = (
        f"✅ Товары добавлены!\n\n"
        f"➕ Добавлено: <code>{added} шт.</code>\n"
        f"📦 Всего: <code>{total} шт.</code>\n"
        f"🔄 Дубликатов: <code>{duplicates}</code>"
    )
    kb = SalesKeyboards.products_added(account_id, lot_id, s=s)
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb, parse_mode="HTML")
    else:
        await bot.send_message(user_id, text, reply_markup=kb, parse_mode="HTML")


async def _process_add_products_file(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    lot_id = state_data.get(StateData.SETTINGS_LOT_ID)
    lot_name = state_data.get(StateData.SETTINGS_LOT_NAME, f"Лот #{lot_id}")
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not account_id or not lot_id:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    try:
        if not message.document:
            raise ValueError("Document is missing")
        document_size = getattr(message.document, "file_size", None)
        if (
            document_size is not None
            and document_size > 2 * 1024 * 1024
        ):
            raise ValueError("Document is larger than 2 MB")
        file_info = await bot.get_file(message.document.file_id)
        downloaded = await bot.download_file(file_info.file_path)
        content = _decode_products_file(downloaded)
        items = [line.strip() for line in content.split("\n") if line.strip()]
        if len(content.encode("utf-8")) > 2 * 1024 * 1024:
            raise ValueError("Document is larger than 2 MB")
        if len(items) > 10_000:
            raise ValueError("Too many products")
        if any(len(item) > 10_000 for item in items):
            raise ValueError("Product is too long")
    except Exception:
        logger.exception("Failed to read products file for lot %s", lot_id)
        if prompt_msg_id:
            await bot.edit_message_text(
                settings_error("Не удалось прочитать файл", "Проверьте формат файла и попробуйте снова."), chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.add_products(account_id, lot_id, s=s),
                parse_mode="HTML",
            )
        else:
            await bot.send_message(
                user_id,
                settings_error(
                    "Не удалось прочитать файл",
                    "Проверьте формат файла и попробуйте снова.",
                ),
                parse_mode="HTML",
            )
        return

    if not items:
        if prompt_msg_id:
            await bot.edit_message_text(
                s.err_invalid_input, chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.add_products(account_id, lot_id, s=s),
            )
        else:
            await bot.send_message(user_id, s.err_invalid_input)
        return

    try:
        added = await SettingsService.add_products(
            account_id,
            lot_id,
            lot_name,
            items,
        )
        total = await SettingsService.get_products_count(account_id, lot_id)
    except Exception:
        logger.exception("Failed to import products for lot %s", lot_id)
        error_text = settings_error(
            "Не удалось добавить товары",
            "Попробуйте снова через несколько секунд.",
        )
        if prompt_msg_id:
            await bot.edit_message_text(
                error_text,
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.add_products(account_id, lot_id, s=s),
                parse_mode="HTML",
            )
        else:
            await bot.send_message(user_id, error_text, parse_mode="HTML")
        return

    duplicates = len(items) - added
    await state.clear()
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    text = (
        f"✅ Товары добавлены из файла!\n\n"
        f"➕ Добавлено: <code>{added} шт.</code>\n"
        f"📦 Всего: <code>{total} шт.</code>\n"
        f"🔄 Дубликатов: <code>{duplicates}</code>"
    )
    kb = SalesKeyboards.products_added(account_id, lot_id, s=s)
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb, parse_mode="HTML")
    else:
        await bot.send_message(user_id, text, reply_markup=kb, parse_mode="HTML")


async def _show_products_page(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    page = int(parts[4])

    from services.encryption_service import get_encryption_service
    encryption = get_encryption_service()

    products, total_pages = await SettingsService.get_products_page(
        account_id,
        lot_id,
        page,
    )
    valid_page = max(1, min(page, total_pages))
    if valid_page != page:
        page = valid_page
        products, total_pages = await SettingsService.get_products_page(
            account_id,
            lot_id,
            page,
        )
    if not products:
        text = "📋 Товары"
    else:
        lines = ["📋 Товары\n"]
        offset = (page - 1) * 6
        for i, p in enumerate(products, start=offset + 1):
            try:
                content = encryption.decrypt(p.content_encrypted)
            except Exception:
                content = "[ошибка расшифровки]"
            lines.append(f"{i}. <code>{escape(_shorten(content, 500))}</code>")
        text = "\n".join(lines)

    await bot.edit_message_text(settings_text(text), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.products_list(account_id, lot_id, page, total_pages, products, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _delete_product(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    product_id = int(parts[3])
    lot_id = int(parts[4])
    page = int(parts[5])

    await SettingsService.delete_product(product_id)
    await callback.answer("✅ Товар удалён")
    callback = callback.model_copy(update={'data': f"{SalesKeyboards.PREFIX_AD}:view:{account_id}:{lot_id}:{page}"})
    await _show_products_page(callback, bot, state)


async def _show_clear_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])

    count = await SettingsService.get_products_count(account_id, lot_id)
    text = (
        f"⚠️ Очистка товаров\n\n"
        f"Удалить все товары: <code>{count}</code> шт.?\n\n"
        f"Это действие необратимо."
    )
    await bot.edit_message_text(settings_text(text), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.clear_products_confirm(account_id, lot_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _clear_products(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    deleted = await SettingsService.clear_products(account_id, lot_id)
    await callback.answer(f"✅ Удалено {deleted} товаров")
    callback = callback.model_copy(
        update={
            "data": (
                f"{SalesKeyboards.PREFIX_AD}:view:"
                f"{account_id}:{lot_id}:1"
            )
        }
    )
    await _show_products_page(callback, bot, state)


async def _toggle_lot_delivery(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    lot_config = await SettingsService.get_lot_delivery_config(account_id, lot_id)
    lot_name = _delivery_lot_name(account_id, lot_id, lot_config)
    await SettingsService.toggle_lot_delivery(account_id, lot_id, lot_name)
    callback = callback.model_copy(update={'data': f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}"})
    await _show_lot_detail(callback, bot, state)


async def _show_delete_lot_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])

    lot_config = await SettingsService.get_lot_delivery_config(account_id, lot_id)
    lot_name = _delivery_lot_name(account_id, lot_id, lot_config)
    count = await SettingsService.get_products_count(account_id, lot_id)

    text = (
        f"⚠️ Удаление лота из автовыдачи\n\n"
        f"Лот: {_lot_title_link(lot_id, lot_name)}\n"
        f"Товаров: <code>{count} шт.</code>\n\n"
        f"Все товары будут удалены и автовыдача\n"
        f"для этого лота прекратится.\n\n"
        f"Это действие необратимо."
    )
    await bot.edit_message_text(settings_text(text), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.delete_lot_confirm(account_id, lot_id, s=s),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _delete_lot(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])

    deleted = await SettingsService.clear_products(account_id, lot_id)
    await SettingsService.delete_lot_config(account_id, lot_id)

    await callback.answer(f"✅ Лот удалён ({deleted} товаров)")
    callback = callback.model_copy(update={'data': f"{SalesKeyboards.PREFIX_AD}:products:{account_id}"})
    await _show_products_management(callback, bot, state)


async def _start_products_page_input(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    total_pages = int(parts[3])

    await state.set_state(DeliverySG.waiting_products_page)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        "total_pages": total_pages,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    await callback.message.edit_text(
        settings_text(f"📄 Переход к странице\n\n"
        f"Всего страниц: <code>{total_pages}</code>\n\n"
        f"Введите номер страницы.\n\n⬇️ Отправьте число:"),
        reply_markup=SalesKeyboards.products_page_input_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_products_page_input(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    total_pages = state_data.get("total_pages", 1)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    try:
        page = int(message.text.strip())
        if page < 1 or page > total_pages:
            raise ValueError
    except ValueError:
        if prompt_msg_id:
            await bot.edit_message_text(
                s.err_invalid_input, chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.products_page_input_cancel(account_id, s=s))
        else:
            await bot.send_message(user_id, s.err_invalid_input)
        return

    await state.clear()

    lots = await SettingsService.get_lots_with_products(account_id)
    account = await AccountService.get_account_by_id(account_id, user_id)
    name = _account_link(account) if account else "—"

    if lots and account:
        try:
            from services.encryption_service import get_encryption_service
            from funpay_api.account import Account, parse_proxy
            encryption = get_encryption_service()
            golden_key = encryption.decrypt(account.golden_key_encrypted)
            proxy = None
            if account.proxy_encrypted:
                proxy = parse_proxy(encryption.decrypt(account.proxy_encrypted))
            fp = Account(golden_key=golden_key, proxy=proxy)
            await asyncio.to_thread(fp.get)
            fp_lots = await asyncio.to_thread(fp.get_lots)
            fp_names = {}
            for fl in fp_lots:
                lid = fl.get("lot_id")
                desc = fl.get("description") or ""
                if lid and desc:
                    fp_names[lid] = desc
            for lot in lots:
                real_name = fp_names.get(lot["lot_id"])
                if real_name:
                    lot["lot_name"] = real_name
            await SettingsService.update_lot_names(account_id, fp_names)
        except Exception as e:
            logger.warning(f"Не удалось загрузить названия лотов: {e}")

    per_page = 10
    total_pages_calc = max(1, (len(lots) + per_page - 1) // per_page)
    page = max(1, min(page, total_pages_calc))
    page_lots = lots[(page - 1) * per_page: page * per_page]

    if not lots:
        text = (
            f"📦 Управление товарами\n\n"
            f"Нет лотов с товарами.\n"
            f"Нажмите «Добавить товар» чтобы начать."
        )
    else:
        text = (
            f"📦 Управление товарами\n\n"
            f"Лоты с автовыдачей ({len(lots)}):"
        )

    kb = SalesKeyboards.products_management(
        account_id, page_lots, page, total_pages_calc, s=s
    )
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id,
            reply_markup=kb, parse_mode="HTML",
        )
    else:
        await bot.send_message(
            user_id, text, reply_markup=kb,
            parse_mode="HTML", link_preview_options=LinkPreviewOptions(is_disabled=True),
        )


async def _show_lot_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])

    lot_config = await SettingsService.get_lot_delivery_config(account_id, lot_id)
    has_template = bool(lot_config and lot_config.delivery_template)

    if has_template:
        template_text = lot_config.delivery_template
    else:
        settings = await SettingsService.get_or_create_settings(account_id)
        template_text = settings.auto_delivery_template or "$item"

    text = (
        "📝 Шаблон выдачи\n\n"
        f"Текущий шаблон:\n"
        f"<blockquote><code>{escape(template_text)}</code></blockquote>"
    )

    await bot.edit_message_text(settings_text(text), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.lot_template(
            account_id,
            lot_id,
            has_template,
            s=s,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _toggle_lot_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    callback = callback.model_copy(update={'data': f"{SalesKeyboards.PREFIX_AD}:lot_template:{account_id}:{lot_id}"})
    await _show_lot_template(callback, bot, state)


async def _start_edit_lot_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    lot_config = await SettingsService.get_lot_delivery_config(account_id, lot_id)
    if lot_config and lot_config.delivery_template:
        template_text = lot_config.delivery_template
    else:
        settings = await SettingsService.get_or_create_settings(account_id)
        template_text = settings.auto_delivery_template or "$item"

    await state.set_state(DeliverySG.waiting_lot_delivery_template)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_LOT_ID: lot_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    await callback.message.edit_text(
        settings_text(
            "✏️ Редактирование шаблона\n\n"
            "Текущий шаблон:\n"
            f"<blockquote><code>{escape(template_text)}</code></blockquote>\n\n"
            f"{DELIVERY_TEMPLATE_VARIABLES_HTML}"
        ),
        reply_markup=SalesKeyboards.lot_template_cancel(account_id, lot_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_lot_template(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    lot_id = state_data.get(StateData.SETTINGS_LOT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id or not lot_id:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    template = message.text.strip()
    await SettingsService.update_lot_template(account_id, lot_id, template)
    await state.clear()

    text = (
        "📝 Шаблон выдачи\n\n"
        "Текущий шаблон:\n"
        f"<blockquote><code>{escape(template)}</code></blockquote>"
        f"{_delivery_template_note(template)}"
    )
    kb = SalesKeyboards.lot_template(
        account_id,
        lot_id,
        has_template=True,
        s=s,
    )
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb, parse_mode="HTML")
    else:
        await bot.send_message(user_id, text, reply_markup=kb, parse_mode="HTML")


async def _clear_lot_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])

    await SettingsService.update_lot_template(account_id, lot_id, None)
    s = get_strings(callback.from_user.id)
    await callback.answer(s.msg_saved)
    callback = callback.model_copy(update={'data': f"{SalesKeyboards.PREFIX_AD}:lot_template:{account_id}:{lot_id}"})
    await _show_lot_template(callback, bot, state)


async def _show_lot_post_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])

    lot_config = await SettingsService.get_lot_delivery_config(account_id, lot_id)
    has_message = bool(lot_config and lot_config.post_delivery_message)
    message_enabled = lot_config.post_delivery_message_enabled if lot_config else False

    if has_message:
        message_text = lot_config.post_delivery_message
        import re
        display_text = re.sub(r'\$photo=\[[^\]]+\]', '\n📷 Изображение', message_text).strip()
        text = (
            "💬 Сообщение после выдачи\n\n"
            "Текущее сообщение:\n"
            f"<blockquote><code>{escape(display_text)}</code></blockquote>"
        )
    else:
        text = "💬 Сообщение после выдачи"

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=SalesKeyboards.lot_post_message(account_id, lot_id, has_message, message_enabled, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _toggle_lot_post_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    await SettingsService.toggle_lot_setting(account_id, lot_id, "post_delivery_message_enabled")
    callback = callback.model_copy(update={'data': f"{SalesKeyboards.PREFIX_AD}:lot_post_msg:{account_id}:{lot_id}"})
    await _show_lot_post_message(callback, bot, state)


async def _start_edit_lot_post_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])

    lot_config = await SettingsService.get_lot_delivery_config(account_id, lot_id)
    current_message = (
        lot_config.post_delivery_message
        if lot_config and lot_config.post_delivery_message
        else None
    )
    if current_message:
        import re
        display_text = re.sub(
            r'\$photo=\[[^\]]+\]',
            '\n📷 Изображение',
            current_message,
        ).strip()
        current_block = (
            "Текущее сообщение:\n"
            f"<blockquote><code>{escape(display_text)}</code></blockquote>\n\n"
        )
    else:
        current_block = ""

    await state.set_state(DeliverySG.waiting_lot_post_delivery_message)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_LOT_ID: lot_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    text = (
        "✏️ Редактирование сообщения\n\n"
        f"{current_block}"
        f"{ORDER_TEMPLATE_VARIABLES_HTML}"
    )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=SalesKeyboards.lot_post_message_cancel(account_id, lot_id, s=s),
        parse_mode="HTML")
    await callback.answer()


async def _process_lot_post_message(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    lot_id = state_data.get(StateData.SETTINGS_LOT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id or not lot_id:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    if message.content_type == "photo":
        try:
            funpay_image_id, telegram_file_id = await _upload_photo_to_funpay(message, bot, account_id, user_id)
        except Exception as e:
            if prompt_msg_id:
                await bot.edit_message_text(
                    settings_error("Не удалось загрузить фото", "Проверьте файл и попробуйте снова."), chat_id=message.chat.id, message_id=prompt_msg_id,
                    reply_markup=SalesKeyboards.lot_post_message_cancel(account_id, lot_id, s=s),
                )
            else:
                await bot.send_message(user_id, settings_error("Не удалось загрузить фото", "Проверьте файл и попробуйте снова."))
            await state.clear()
            return

        caption = message.caption.strip() if message.caption else ""
        post_message = f"{caption}\n$photo=[{funpay_image_id}]" if caption else f"$photo=[{funpay_image_id}]"
    else:
        post_message = message.text.strip()

    await SettingsService.update_lot_post_message(account_id, lot_id, post_message)
    await state.clear()

    lot_config = await SettingsService.get_lot_delivery_config(account_id, lot_id)
    has_message = bool(lot_config and lot_config.post_delivery_message)
    message_enabled = lot_config.post_delivery_message_enabled if lot_config else False

    import re
    display_message = re.sub(r'\$photo=\[[^\]]+\]', '\n📷 Изображение', post_message).strip()

    text = (
        "💬 Сообщение после выдачи\n\n"
        "Текущее сообщение:\n"
        f"<blockquote><code>{escape(display_message)}</code></blockquote>"
    )

    kb = SalesKeyboards.lot_post_message(account_id, lot_id, has_message, message_enabled, s=s)
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb, parse_mode="HTML")
    else:
        await bot.send_message(user_id, text, reply_markup=kb, parse_mode="HTML")


async def _confirm_clear_lot_post_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])

    text = (
        f"⚠️ Подтверждение удаления\n\n"
        f"Вы уверены, что хотите удалить сообщение после выдачи?\n\n"
        f"Это действие нельзя отменить."
    )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=SalesKeyboards.clear_lot_post_message_confirm(account_id, lot_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _clear_lot_post_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])

    await SettingsService.update_lot_post_message(account_id, lot_id, None)
    await callback.answer("✅ Сообщение удалено")
    callback = callback.model_copy(update={'data': f"{SalesKeyboards.PREFIX_AD}:lot_post_msg:{account_id}:{lot_id}"})
    await _show_lot_post_message(callback, bot, state)


async def _show_delivery_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    template = settings.auto_delivery_template or DEFAULT_DELIVERY_TEMPLATE

    text = (
        f"📝 <b>Шаблон сообщения при выдаче</b>\n\n"
        f"Текущий шаблон:\n"
        f"<blockquote><code>{escape(template)}</code></blockquote>"
    )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=SalesKeyboards.delivery_template(
            account_id,
            s=s,
            has_custom=_has_custom_standard_template(
                settings.auto_delivery_template,
                DEFAULT_DELIVERY_TEMPLATE,
            ),
        ),
        parse_mode="HTML")
    await callback.answer()


async def _toggle_delivery_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    callback = callback.model_copy(update={'data': f"{SalesKeyboards.PREFIX_AD}:template:{account_id}"})
    await _show_delivery_template(callback, bot, state)


async def _start_edit_delivery_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    template = settings.auto_delivery_template or DEFAULT_DELIVERY_TEMPLATE

    await state.set_state(DeliverySG.waiting_delivery_template)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    await callback.message.edit_text(
        settings_text("✏️ <b>Изменение шаблона</b>\n\n"
        "Текущий шаблон:\n"
        f"<blockquote><code>{escape(template)}</code></blockquote>\n\n"
        "Доступные переменные:\n"
        "• <code>$date</code> — дата ДД.ММ.ГГГГ\n"
        "• <code>$date_text</code> — дата <i>1 января</i>\n"
        "• <code>$full_date_text</code> — <i>1 января 2001 года</i>\n"
        "• <code>$time</code> — время ЧЧ:ММ\n"
        "• <code>$full_time</code> — время ЧЧ:ММ:СС\n"
        "• <code>$username</code> — ник покупателя\n"
        "• <code>$order_id</code> — ID заказа\n"
        "• <code>$order_link</code> — ссылка на заказ\n"
        "• <code>$order_title</code> — название заказа\n"
        "• <code>$item</code> — товар (данные)\n"
        "• <code>$amount</code> — сумма заказа\n"
        "• <code>$my_name</code> — ваш ник\n"
        "• <code>$photo=[PHOTO ID]</code> — фото\n"
        "• <code>$sleep=[TIME]</code> — задержка (сек)"),
        reply_markup=SalesKeyboards.edit_template_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_delivery_template(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    template = message.text.strip()
    await SettingsService.update_setting(account_id, "auto_delivery_template", template)
    await state.clear()

    text = (
        f"📝 <b>Шаблон сообщения при выдаче</b>\n\n"
        f"Текущий шаблон:\n"
        f"<blockquote><code>{escape(template)}</code></blockquote>"
        f"{_delivery_template_note(template)}"
    )

    kb = SalesKeyboards.delivery_template(
        account_id,
        s=s,
        has_custom=_has_custom_standard_template(
            template,
            DEFAULT_DELIVERY_TEMPLATE,
        ),
    )
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb, parse_mode="HTML")
    else:
        await bot.send_message(user_id, text, reply_markup=kb, parse_mode="HTML", link_preview_options=LinkPreviewOptions(is_disabled=True))


async def _show_delivery_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)

    await callback.message.edit_text(
        settings_text("⏱️ <b>Задержка</b>"),
        reply_markup=SalesKeyboards.delivery_delay(
            account_id,
            settings.auto_delivery_delay,
            settings.auto_delivery_delay_max,
            s=s,
        ),
        parse_mode="HTML")
    await callback.answer()


async def _set_delivery_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    seconds = int(parts[3])

    await SettingsService.update_setting(account_id, "auto_delivery_delay", seconds)
    await SettingsService.update_setting(account_id, "auto_delivery_delay_max", 0)

    callback = callback.model_copy(
        update={'data': f"{SalesKeyboards.PREFIX_AD}:delay:{account_id}"}
    )
    await _show_delivery_delay(callback, bot, state)


async def _start_delivery_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])

    await state.set_state(DeliverySG.waiting_delivery_delay_random)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    await callback.message.edit_text(
        settings_text("⏱️ <b>Случайная задержка</b>\n\n"
        "Бот будет ждать случайное время\n"
        "в указанном диапазоне, в секундах.\n\n"
        "Пример: <code>10-60</code>"),
        reply_markup=SalesKeyboards.delay_input_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_delivery_delay_random(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    try:
        parts = message.text.strip().replace(" ", "").split("-")
        min_val = int(parts[0])
        max_val = int(parts[1])
        if min_val < 0 or max_val <= min_val or max_val > 300:
            raise ValueError
    except (ValueError, IndexError):
        if prompt_msg_id:
            await bot.edit_message_text(
                "❌ Введите диапазон от <code>0</code> до <code>300</code>, например: <code>3-10</code>.",
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.delay_input_cancel(account_id, s=s),
            )
        else:
            await bot.send_message(user_id, "❌ Введите диапазон от <code>0</code> до <code>300</code>, например: <code>3-10</code>.")
        return

    await SettingsService.update_setting(account_id, "auto_delivery_delay", min_val)
    await SettingsService.update_setting(account_id, "auto_delivery_delay_max", max_val)
    await state.clear()

    if prompt_msg_id:
        await bot.edit_message_text(
            settings_text("⏱️ <b>Задержка</b>"),
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=SalesKeyboards.delivery_delay(
                account_id,
                min_val,
                max_val,
                s=s,
            ),
            parse_mode="HTML",
        )
    else:
        await bot.send_message(
            user_id,
            settings_text("⏱️ <b>Задержка</b>"),
            reply_markup=SalesKeyboards.delivery_delay(
                account_id,
                min_val,
                max_val,
                s=s,
            ),
            parse_mode="HTML",
        )


async def _start_delivery_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])

    await state.set_state(DeliverySG.waiting_delivery_delay_custom)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    await callback.message.edit_text(
        settings_text("⏱️ <b>Своя задержка</b>\n\nВведите задержку в секундах, от <code>0</code> до <code>300</code>."),
        reply_markup=SalesKeyboards.delay_input_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_delivery_delay_custom(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    try:
        seconds = int(message.text.strip())
        if not 0 <= seconds <= 300:
            raise ValueError
    except ValueError:
        if prompt_msg_id:
            await bot.edit_message_text(
                "❌ Введите число от <code>0</code> до <code>300</code>",
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.delay_input_cancel(account_id, s=s),
            )
        else:
            await bot.send_message(user_id, "❌ Введите число от <code>0</code> до <code>300</code>")
        return

    await SettingsService.update_setting(account_id, "auto_delivery_delay", seconds)
    await SettingsService.update_setting(account_id, "auto_delivery_delay_max", 0)
    await state.clear()

    text = "⏱️ <b>Задержка</b>"
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id,
            reply_markup=SalesKeyboards.delivery_delay(
                account_id,
                seconds,
                None,
                s=s,
            ),
            parse_mode="HTML",
        )
    else:
        await bot.send_message(
            user_id,
            settings_text(text),
            reply_markup=SalesKeyboards.delivery_delay(
                account_id,
                seconds,
                None,
                s=s,
            ),
            parse_mode="HTML",
        )


async def _show_multi_delivery(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    lot_config = await SettingsService.get_lot_delivery_config(account_id, lot_id)
    enabled = lot_config.multi_delivery if lot_config else False
    status = "🟢 Включено" if enabled else "🔴 Выключено"

    await callback.message.edit_text(
        settings_text("🔁 Многоразовая выдача\n\n"
        "Если включено — один и тот же товар\n"
        "будет выдаваться повторно каждому\n"
        "покупателю. Товар не удаляется\n"
        "из списка после выдачи.\n\n"
        "Полезно для цифровых товаров без\n"
        "ограничений (гайды, инструкции и т.д.)\n\n"
        f"Текущий статус: <code>{status}</code>"),
        reply_markup=SalesKeyboards.toggle_setting_menu(
            account_id, "🔁 Многоразовая выдача", "",
            enabled,
            f"{SalesKeyboards.PREFIX_AD}:multi_toggle:{account_id}:{lot_id}",
            f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}",
            s=s,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _show_quantity_delivery(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    lot_config = await SettingsService.get_lot_delivery_config(account_id, lot_id)
    enabled = lot_config.quantity_delivery if lot_config else True
    status = "🟢 Включено" if enabled else "🔴 Выключено"

    await callback.message.edit_text(
        settings_text("📦 Выдача по количеству\n\n"
        "Если покупатель купит несколько\n"
        "единиц товара за раз — бот выдаст\n"
        "столько же единиц из списка.\n\n"
        "<code>Пример: покупатель купил 3 шт.\n"
        "→ бот выдаст 3 товара из списка.</code>\n\n"
        f"Текущий статус: <code>{status}</code>"),
        reply_markup=SalesKeyboards.toggle_setting_menu(
            account_id, "📦 Выдача по количеству", "",
            enabled,
            f"{SalesKeyboards.PREFIX_AD}:quantity_toggle:{account_id}:{lot_id}",
            f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}",
            s=s,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _show_deactivate_on_zero(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    lot_config = await SettingsService.get_lot_delivery_config(account_id, lot_id)
    enabled = lot_config.deactivate_on_zero if lot_config else True
    status = "🟢 Включено" if enabled else "🔴 Выключено"

    await callback.message.edit_text(
        settings_text("📴 Деактивация при отсутствии товара\n\n"
        "Когда товары для автовыдачи\n"
        "закончатся — бот автоматически\n"
        "скроет лот на FunPay.\n\n"
        "Когда вы добавите новые товары —\n"
        "лот будет восстановлен автоматически.\n\n"
        f"Текущий статус: <code>{status}</code>"),
        reply_markup=SalesKeyboards.toggle_setting_menu(
            account_id, "📴 Деактивация при 0", "",
            enabled,
            f"{SalesKeyboards.PREFIX_AD}:deactivate_toggle:{account_id}:{lot_id}",
            f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}",
            s=s,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _toggle_multi_delivery(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    await SettingsService.toggle_lot_setting(account_id, lot_id, "multi_delivery")
    callback = callback.model_copy(
        update={'data': f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}"}
    )
    await _show_lot_detail(callback, bot, state)


async def _toggle_quantity_delivery(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    callback = callback.model_copy(
        update={'data': f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}"}
    )
    await _show_lot_detail(callback, bot, state)


async def _toggle_deactivate_on_zero(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    await SettingsService.toggle_lot_setting(account_id, lot_id, "deactivate_on_zero")
    callback = callback.model_copy(
        update={'data': f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}"}
    )
    await _show_lot_detail(callback, bot, state)


_SALES_LOG_TITLES = {
    SalesKeyboards.PREFIX_AD: "📜 <b>Логи</b>",
    SalesKeyboards.PREFIX_RV: "📜 <b>Логи</b>",
    SalesKeyboards.PREFIX_AF: "📜 <b>Логи</b>",
    SalesKeyboards.PREFIX_RM: "📜 <b>Логи</b>",
}


async def _get_sales_log_filters(
    state: FSMContext,
    prefix: str,
    account_id: int,
) -> tuple[datetime | None, int | None]:
    data = await state.get_data()
    if (
        data.get("sales_log_filter_prefix") != prefix
        or data.get("sales_log_filter_account_id") != account_id
    ):
        return None, None
    date_value = data.get("sales_log_filter_date")
    date_filter = None
    if date_value:
        try:
            date_filter = datetime.strptime(date_value, "%Y-%m-%d")
        except (TypeError, ValueError):
            date_filter = None
    stars_filter = data.get("sales_log_filter_stars")
    if stars_filter not in {1, 2, 3, 4, 5}:
        stars_filter = None
    return date_filter, stars_filter


def _apply_log_date_filter(
    query,
    timestamp_column,
    date_filter: datetime | None,
    account_timezone=timezone.utc,
):
    if date_filter is None:
        return query
    start, end = local_day_bounds_utc(date_filter, account_timezone)
    return query.where(timestamp_column >= start, timestamp_column < end)


async def _start_sales_log_date_input(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    parts = callback.data.split(":")
    if len(parts) < 4 or parts[0] not in _SALES_LOG_TITLES:
        await callback.answer()
        return
    prefix = parts[0]
    account_id = int(parts[2])
    current_page = int(parts[3]) if len(parts) > 3 else 1
    await state.set_state(DeliverySG.waiting_log_date)
    await state.update_data(
        log_prefix=prefix,
        account_id=account_id,
        current_page=current_page,
        prompt_message_id=callback.message.message_id,
    )
    await callback.message.edit_text(
        settings_text(
            f"{_SALES_LOG_TITLES[prefix]}\n\n"
            "⬇️ Введите дату в формате <code>ДД.ММ.ГГГГ</code>:"
        ),
        reply_markup=SalesKeyboards.log_date_input_cancel(
            prefix,
            account_id,
            current_page,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_sales_log_date_input(
    message: Message,
    bot: Bot,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    prefix = data.get("log_prefix")
    account_id = data.get("account_id")
    current_page = int(data.get("current_page", 1))
    prompt_message_id = data.get("prompt_message_id")
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass
    if (
        prefix not in _SALES_LOG_TITLES
        or not account_id
        or not prompt_message_id
    ):
        await state.clear()
        return
    try:
        selected_date = datetime.strptime(
            (message.text or "").strip(),
            "%d.%m.%Y",
        )
    except ValueError:
        await bot.edit_message_text(
            settings_error(
                "Неверный формат даты",
                "Введите дату в формате <code>ДД.ММ.ГГГГ</code>.",
            ),
            chat_id=message.chat.id,
            message_id=prompt_message_id,
            reply_markup=SalesKeyboards.log_date_input_cancel(
                prefix,
                account_id,
                current_page,
            ),
            parse_mode="HTML",
        )
        return

    same_context = (
        data.get("sales_log_filter_prefix") == prefix
        and data.get("sales_log_filter_account_id") == account_id
    )
    await state.update_data(
        sales_log_filter_prefix=prefix,
        sales_log_filter_account_id=account_id,
        sales_log_filter_date=selected_date.strftime("%Y-%m-%d"),
        sales_log_filter_stars=(
            data.get("sales_log_filter_stars") if same_context else None
        ),
    )
    await state.set_state(None)
    renderers = {
        SalesKeyboards.PREFIX_AD: _show_delivery_log,
        SalesKeyboards.PREFIX_RV: _show_review_log,
        SalesKeyboards.PREFIX_AF: _show_auto_refund_log,
        SalesKeyboards.PREFIX_RM: _show_reminder_log,
    }
    synthetic_callback = _SyntheticSettingsCallback(
        bot=bot,
        message=message,
        message_id=prompt_message_id,
        data=f"{prefix}:log:{account_id}:1",
    )
    await renderers[prefix](synthetic_callback, bot, state)


async def _reset_sales_log_date(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    parts = callback.data.split(":")
    prefix = parts[0]
    account_id = int(parts[2])
    await state.update_data(
        sales_log_filter_prefix=prefix,
        sales_log_filter_account_id=account_id,
        sales_log_filter_date=None,
    )
    callback = callback.model_copy(
        update={"data": f"{prefix}:log:{account_id}:1"}
    )
    renderers = {
        SalesKeyboards.PREFIX_AD: _show_delivery_log,
        SalesKeyboards.PREFIX_RV: _show_review_log,
        SalesKeyboards.PREFIX_AF: _show_auto_refund_log,
        SalesKeyboards.PREFIX_RM: _show_reminder_log,
    }
    await renderers[prefix](callback, bot, state)


async def _cycle_review_log_stars(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    parts = callback.data.split(":")
    account_id = int(parts[2])
    data = await state.get_data()
    same_context = (
        data.get("sales_log_filter_prefix") == SalesKeyboards.PREFIX_RV
        and data.get("sales_log_filter_account_id") == account_id
    )
    _, current = await _get_sales_log_filters(
        state,
        SalesKeyboards.PREFIX_RV,
        account_id,
    )
    next_value = {None: 5, 5: 4, 4: 3, 3: 2, 2: 1, 1: None}[current]
    await state.update_data(
        sales_log_filter_prefix=SalesKeyboards.PREFIX_RV,
        sales_log_filter_account_id=account_id,
        sales_log_filter_date=(
            data.get("sales_log_filter_date") if same_context else None
        ),
        sales_log_filter_stars=next_value,
    )
    callback = callback.model_copy(
        update={"data": f"{SalesKeyboards.PREFIX_RV}:log:{account_id}:1"}
    )
    await _show_review_log(callback, bot, state)


async def _start_sales_log_page_input(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    parts = callback.data.split(":")
    if len(parts) < 5:
        await callback.answer()
        return
    prefix = parts[0]
    account_id = int(parts[2])
    total_pages = int(parts[3])
    current_page = int(parts[4])
    if prefix not in _SALES_LOG_TITLES:
        await callback.answer()
        return

    await state.set_state(DeliverySG.waiting_log_page)
    await state.update_data(
        log_prefix=prefix,
        account_id=account_id,
        total_pages=total_pages,
        current_page=current_page,
        prompt_message_id=callback.message.message_id,
    )
    await callback.message.edit_text(
        settings_text(
            f"{_SALES_LOG_TITLES[prefix]}\n\n"
            f"Всего страниц: <code>{total_pages}</code>\n\n"
            "⬇️ Введите номер страницы:"
        ),
        reply_markup=SalesKeyboards.log_page_input_cancel(
            prefix,
            account_id,
            current_page,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_sales_log_page_input(
    message: Message,
    bot: Bot,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    prefix = data.get("log_prefix")
    account_id = data.get("account_id")
    total_pages = int(data.get("total_pages", 1))
    current_page = int(data.get("current_page", 1))
    prompt_message_id = data.get("prompt_message_id")

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if (
        prefix not in _SALES_LOG_TITLES
        or not account_id
        or not prompt_message_id
    ):
        await state.clear()
        return

    try:
        page = int((message.text or "").strip())
        if page < 1 or page > total_pages:
            raise ValueError
    except ValueError:
        await bot.edit_message_text(
            settings_error(
                "Неверный номер страницы",
                f"Введите число от <code>1</code> до <code>{total_pages}</code>.",
            ),
            chat_id=message.chat.id,
            message_id=prompt_message_id,
            reply_markup=SalesKeyboards.log_page_input_cancel(
                prefix,
                account_id,
                current_page,
            ),
            parse_mode="HTML",
        )
        return

    renderers = {
        SalesKeyboards.PREFIX_AD: _show_delivery_log,
        SalesKeyboards.PREFIX_RV: _show_review_log,
        SalesKeyboards.PREFIX_AF: _show_auto_refund_log,
        SalesKeyboards.PREFIX_RM: _show_reminder_log,
    }
    await state.set_state(None)
    synthetic_callback = _SyntheticSettingsCallback(
        bot=bot,
        message=message,
        message_id=prompt_message_id,
        data=f"{prefix}:log:{account_id}:{page}",
    )
    await renderers[prefix](synthetic_callback, bot, state)


async def _buyer_chat_links(account_id: int, logs) -> dict[str, str]:
    # Номера профиля в логах нет, поэтому ник ведёт в чат с покупателем.
    from database.models import ChatLog

    buyers = {log.buyer for log in logs if log.buyer}
    if not buyers:
        return {}
    async with get_session() as session:
        rows = (await session.execute(
            select(ChatLog.chat_name, ChatLog.chat_id)
            .where(ChatLog.account_id == account_id, ChatLog.chat_name.in_(buyers))
            .order_by(ChatLog.id)
        )).all()
    return {
        name: f'<a href="https://funpay.com/chat/?node={escape(str(chat_id))}">{escape(name)}</a>'
        for name, chat_id in rows
    }


async def _show_delivery_log(callback: CallbackQuery, bot: Bot, state: FSMContext):
    from database.models import DeliveryLog

    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    page = int(parts[3]) if len(parts) > 3 else 1
    date_filter, _ = await _get_sales_log_filters(
        state,
        SalesKeyboards.PREFIX_AD,
        account_id,
    )
    account_timezone = timezone_for_settings(
        await SettingsService.get_or_create_settings(account_id)
    )
    per_page = 10
    async with get_session() as session:
        count_query = (
            select(func.count())
            .select_from(DeliveryLog)
            .where(DeliveryLog.account_id == account_id)
        )
        count_query = _apply_log_date_filter(
            count_query,
            DeliveryLog.created_at,
            date_filter,
            account_timezone,
        )
        total = min(
            50,
            int((await session.execute(count_query)).scalar_one()),
        )
        total_pages = max(1, ceil(total / per_page))
        page = max(1, min(page, total_pages))
        logs_query = (
            select(DeliveryLog)
            .where(DeliveryLog.account_id == account_id)
            .order_by(DeliveryLog.created_at.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        )
        logs_query = _apply_log_date_filter(
            logs_query,
            DeliveryLog.created_at,
            date_filter,
            account_timezone,
        )
        logs = (await session.execute(logs_query)).scalars().all()

    buyer_links = await _buyer_chat_links(account_id, logs)

    def _delivery_block(log, time_text: str) -> str:
        success = log.status == "success"
        lines = [
            (
                f"<code>{time_text}</code>  "
                f"{'✅ Автовыдача выполнена' if success else '❌ Автовыдача не выполнена'}"
            )
        ]
        if getattr(log, "order_id", None):
            order_id = escape(str(log.order_id))
            lines.append(
                f'· Заказ: <a href="https://funpay.com/orders/{order_id}/">'
                f"#{order_id}</a>"
            )
        else:
            lines.append("· Заказ: <code>не сохранён</code>")
        lot_name = escape(log.lot_name)
        lot_link = (
            f'<a href="https://funpay.com/lots/offer?id={log.lot_id}">'
            f"{lot_name}</a>"
            if log.lot_id
            else lot_name
        )
        buyer = escape(log.buyer)
        lines.extend([
            f"· Лот: {lot_link}",
            f"· Покупатель: {buyer_links.get(log.buyer, buyer)}",
        ])
        items_count = int(getattr(log, "items_count", 0) or 0)
        if items_count:
            lines.append(f"· Выдано: <code>{items_count} шт.</code>")
        items_preview = _delivery_items_preview(log)
        if items_preview:
            lines.append(f"· Данные: <code>{items_preview}</code>")
        if log.amount is not None:
            lines.append(f"· Сумма: <code>{log.amount:g} ₽</code>")
        if getattr(log, "error_message", None):
            lines.append(
                "· Причина: <code>Не удалось подтвердить результат "
                "автовыдачи.</code>"
            )
        return "\n".join(lines)

    text = _render_grouped_logs(
        "📜 <b>Логи</b>",
        logs,
        _delivery_block,
        account_timezone=account_timezone,
    )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=SalesKeyboards.delivery_log(
            account_id,
            page,
            total_pages,
            date_filter=(
                date_filter.strftime("%d.%m.%Y")
                if date_filter
                else None
            ),
            s=s,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True))
    await callback.answer()


async def _show_reviews_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)

    today_count = await SettingsService.get_today_review_count(account_id)

    text = _reviews_menu_text(settings, today_count)

    await bot.edit_message_text(settings_text(text), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.reviews_menu(
            account_id, settings.review_response_enabled,
            settings.review_response_delay,
            settings.review_response_delay,
            settings.review_response_delay_max,
            s=s,
            has_custom=_has_custom_standard_template(
                settings.review_response_template,
                DEFAULT_REVIEW_RESPONSE_TEMPLATE,
            ),
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _toggle_reviews(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await SettingsService.toggle_setting(account_id, "review_response_enabled")
    callback = callback.model_copy(update={'data': f"{SalesKeyboards.PREFIX_RV}:{account_id}"})
    await _show_reviews_menu(callback, bot, state)


async def _show_review_stars_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await callback.message.edit_text(
        settings_text("⭐ <b>Ответы по звёздам</b>"),
        reply_markup=SalesKeyboards.review_stars_menu(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _start_review_general_template(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    template = (
        settings.review_response_template
        or DEFAULT_REVIEW_RESPONSE_TEMPLATE
    )
    await state.set_state(ReviewSG.waiting_general_template)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text(
            "✏️ <b>Изменить шаблон</b>\n\n"
            "Текущий шаблон:\n"
            f"<blockquote><code>{escape(template)}</code></blockquote>\n\n"
            "<b>Переменные:</b>\n"
            "• <code>$date</code> — дата ДД.ММ.ГГГГ\n"
            "• <code>$date_text</code> — дата <i>1 января</i>\n"
            "• <code>$full_date_text</code> — дата <i>1 января 2001 года</i>\n"
            "• <code>$time</code> — время ЧЧ:ММ\n"
            "• <code>$full_time</code> — время ЧЧ:ММ:СС\n"
            "• <code>$username</code> — ник покупателя\n"
            "• <code>$order_id</code> — ID заказа\n"
            "• <code>$order_title</code> — название заказа\n"
            "• <code>$order_link</code> — ссылка на заказ\n"
            "• <code>$amount</code> — сумма заказа\n"
            "• <code>$stars</code> — оценка покупателя\n"
            "• <code>$my_name</code> — ваш ник"
        ),
        reply_markup=SalesKeyboards.review_general_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_review_general_template(
    message: Message,
    bot: Bot,
    state: FSMContext,
):
    user_id = message.from_user.id
    s = get_strings(user_id)
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    template = (message.text or "").strip()
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass
    if not account_id or not template:
        await state.clear()
        return

    await SettingsService.update_setting(
        account_id,
        "review_response_template",
        template,
    )
    await state.clear()
    settings = await SettingsService.get_or_create_settings(account_id)
    today_count = await SettingsService.get_today_review_count(account_id)
    text = settings_text(_reviews_menu_text(settings, today_count))
    markup = SalesKeyboards.reviews_menu(
        account_id,
        settings.review_response_enabled,
        settings.review_response_delay,
        settings.review_response_delay,
        settings.review_response_delay_max,
        s=s,
        has_custom=_has_custom_standard_template(
            settings.review_response_template,
            DEFAULT_REVIEW_RESPONSE_TEMPLATE,
        ),
    )
    if prompt_msg_id:
        await bot.edit_message_text(
            text,
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=markup,
            parse_mode="HTML",
        )
        return
    await bot.send_message(
        user_id,
        text,
        reply_markup=markup,
        parse_mode="HTML",
    )


async def _show_star_templates(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    star = int(parts[3])

    templates = await SettingsService.get_review_templates(account_id, star)
    text = _review_templates_text(star, templates)

    await bot.edit_message_text(settings_text(text), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.star_templates(
            account_id,
            star,
            has_templates=bool(templates),
            s=s,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _start_add_review_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    star = int(parts[3])

    await state.set_state(ReviewSG.waiting_template)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_STAR_RATING: star,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    await callback.message.edit_text(
        settings_text(f"➕ <b>Новый шаблон</b>\n\n"
        f"Переменные:\n"
        f"• <code>$date</code> — дата ДД.ММ.ГГГГ\n"
        f"• <code>$date_text</code> — дата <i>1 января</i>\n"
        f"• <code>$full_date_text</code> — дата <i>1 января 2001 года</i>\n"
        f"• <code>$time</code> — время ЧЧ:ММ\n"
        f"• <code>$full_time</code> — время ЧЧ:ММ:СС\n"
        f"• <code>$username</code> — ник покупателя\n"
        f"• <code>$order_id</code> — ID заказа\n"
        f"• <code>$order_title</code> — название заказа\n"
        f"• <code>$order_link</code> — ссылка на заказ\n"
        f"• <code>$amount</code> — сумма заказа\n"
        f"• <code>$stars</code> — оценка покупателя\n"
        f"• <code>$my_name</code> — ваш ник"),
        reply_markup=SalesKeyboards.add_template_cancel(account_id, star, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_review_template(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    star = state_data.get(StateData.SETTINGS_STAR_RATING)
    template_id = state_data.get(StateData.SETTINGS_TEMPLATE_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id or not star:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    text = message.text.strip()

    if template_id:
        await SettingsService.update_review_template(template_id, text)
    else:
        await SettingsService.add_review_template(account_id, star, text)
    await state.clear()

    templates = await SettingsService.get_review_templates(account_id, star)
    msg_text = _review_templates_text(star, templates)

    kb = SalesKeyboards.star_templates(
        account_id,
        star,
        has_templates=bool(templates),
        s=s,
    )
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(msg_text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb, parse_mode="HTML")
    else:
        await bot.send_message(user_id, msg_text, reply_markup=kb, parse_mode="HTML")


async def _show_edit_templates_list(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    star = int(parts[3])
    page = int(parts[4]) if len(parts) > 4 else 1

    templates = await SettingsService.get_review_templates(account_id, star)
    if not templates:
        await callback.answer("Нет шаблонов для редактирования", show_alert=True)
        return

    per_page = 10
    total_pages = max(1, ceil(len(templates) / per_page))
    page = max(1, min(page, total_pages))
    page_templates = templates[(page - 1) * per_page:page * per_page]
    title = (
        "✏️ <b>Редактирование шаблона</b>"
        if len(templates) == 1
        else "✏️ <b>Редактирование шаблонов</b>"
    )
    await callback.message.edit_text(
        settings_text(title),
        reply_markup=SalesKeyboards.edit_templates_list(
            account_id,
            star,
            page_templates,
            page=page,
            total_pages=total_pages,
            s=s,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _show_template_actions(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    template_id = int(parts[3])

    tpl = await SettingsService.get_review_template_by_id(template_id)
    if not tpl:
        await callback.answer("Шаблон не найден", show_alert=True)
        return

    templates = await SettingsService.get_review_templates(account_id, tpl.stars)
    template_number = next(
        (
            index
            for index, template in enumerate(templates, 1)
            if template.id == template_id
        ),
        1,
    )
    await callback.message.edit_text(
        settings_text(f"✏️ <b>Шаблон №{template_number}</b>\n\n"
        f"<blockquote><code>{escape(tpl.template_text)}</code></blockquote>"),
        reply_markup=SalesKeyboards.edit_template_actions(account_id, template_id, tpl.stars, tpl.is_active, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _start_change_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    template_id = int(parts[3])

    tpl = await SettingsService.get_review_template_by_id(template_id)
    if not tpl:
        await callback.answer("Шаблон не найден", show_alert=True)
        return

    await state.set_state(ReviewSG.waiting_template)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_STAR_RATING: tpl.stars,
        StateData.SETTINGS_TEMPLATE_ID: template_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    await callback.message.edit_text(
        settings_text(f"✏️ <b>Редактирование шаблона</b>\n\n"
        f"Текущий шаблон:\n"
        f"<blockquote><code>{escape(tpl.template_text)}</code></blockquote>\n\n"
        f"Переменные:\n"
        f"• <code>$date</code> — дата ДД.ММ.ГГГГ\n"
        f"• <code>$date_text</code> — дата <i>1 января</i>\n"
        f"• <code>$full_date_text</code> — дата <i>1 января 2001 года</i>\n"
        f"• <code>$time</code> — время ЧЧ:ММ\n"
        f"• <code>$full_time</code> — время ЧЧ:ММ:СС\n"
        f"• <code>$username</code> — ник покупателя\n"
        f"• <code>$order_id</code> — ID заказа\n"
        f"• <code>$order_title</code> — название заказа\n"
        f"• <code>$order_link</code> — ссылка на заказ\n"
        f"• <code>$amount</code> — сумма заказа\n"
        f"• <code>$stars</code> — оценка покупателя\n"
        f"• <code>$my_name</code> — ваш ник"),
        reply_markup=SalesKeyboards.change_template_cancel(
            account_id,
            template_id,
            s=s,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _toggle_review_template_active(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    template_id = int(parts[3])

    await SettingsService.toggle_review_template_active(template_id)
    callback = callback.model_copy(update={'data': f"{SalesKeyboards.PREFIX_RV}:edit_tpl:{account_id}:{template_id}"})
    await _show_template_actions(callback, bot, state)


async def _show_delete_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    template_id = int(parts[3])

    tpl = await SettingsService.get_review_template_by_id(template_id)
    if not tpl:
        await callback.answer("Шаблон не найден", show_alert=True)
        return

    await callback.message.edit_text(
        settings_text(
            "⚠️ <b>Удаление шаблона</b>\n\n"
            "Вы действительно хотите удалить этот шаблон?\n\n"
            "Это действие необратимо."
        ),
        reply_markup=SalesKeyboards.delete_template_confirm(
            account_id,
            template_id,
            s=s,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _delete_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    s = get_strings(callback.from_user.id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    template_id = int(parts[3])

    tpl = await SettingsService.get_review_template_by_id(template_id)
    star = tpl.stars if tpl else 5
    await SettingsService.delete_review_template(template_id)

    await callback.answer(s.rv_template_deleted)
    callback = callback.model_copy(update={'data': f"{SalesKeyboards.PREFIX_RV}:star:{account_id}:{star}"})
    await _show_star_templates(callback, bot, state)


async def _show_delete_all_templates(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    star = int(parts[3])

    await callback.message.edit_text(
        settings_text(
            "⚠️ <b>Удаление шаблонов</b>\n\n"
            "Вы действительно хотите удалить все шаблоны?\n\n"
            "Это действие необратимо."
        ),
        reply_markup=SalesKeyboards.delete_all_templates_confirm(account_id, star, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _delete_all_templates(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    star = int(parts[3])

    deleted = await SettingsService.delete_all_review_templates(account_id, star)
    await callback.answer(f"✅ Удалено {deleted} шаблонов")
    callback = callback.model_copy(update={'data': f"{SalesKeyboards.PREFIX_RV}:star:{account_id}:{star}"})
    await _show_star_templates(callback, bot, state)


async def _show_review_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    await callback.message.edit_text(
        settings_text("⏱️ <b>Задержка</b>"),
        reply_markup=SalesKeyboards.review_delay(
            account_id,
            settings.review_response_delay,
            settings.review_response_delay_max,
            s=s,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _set_review_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    seconds = int(parts[3])

    await SettingsService.update_setting(account_id, "review_response_delay", seconds)
    await SettingsService.update_setting(account_id, "review_response_delay_max", 0)

    callback = callback.model_copy(
        update={"data": f"{SalesKeyboards.PREFIX_RV}:delay:{account_id}"}
    )
    await _show_review_delay(callback, bot, state)


async def _start_review_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])

    await state.set_state(ReviewSG.waiting_delay_random)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    await callback.message.edit_text(
        settings_text(
            "⏱️ <b>Случайная задержка</b>\n\n"
            "Бот будет ждать случайное время\n"
            "в указанном диапазоне, в секундах.\n\n"
            "Пример: <code>10-60</code>"
        ),
        reply_markup=SalesKeyboards.review_delay_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_review_delay_random(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    try:
        parts = message.text.strip().replace(" ", "").split("-")
        min_val, max_val = int(parts[0]), int(parts[1])
        if min_val < 0 or max_val <= min_val or max_val > 300:
            raise ValueError
    except (ValueError, IndexError):
        if prompt_msg_id:
            await bot.edit_message_text(
                "❌ Введите диапазон от <code>0</code> до <code>300</code>, например: <code>3-10</code>.",
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.review_delay_cancel(account_id, s=s),
            )
        else:
            await bot.send_message(user_id, "❌ Введите диапазон от <code>0</code> до <code>300</code>, например: <code>3-10</code>.")
        return

    await SettingsService.update_setting(account_id, "review_response_delay", min_val)
    await SettingsService.update_setting(account_id, "review_response_delay_max", max_val)
    await state.clear()

    if prompt_msg_id:
        await bot.edit_message_text(
            settings_text("⏱️ <b>Задержка</b>"),
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=SalesKeyboards.review_delay(
                account_id,
                min_val,
                max_val,
                s=s,
            ),
            parse_mode="HTML",
        )
    else:
        await bot.send_message(
            user_id,
            settings_text("⏱️ <b>Задержка</b>"),
            reply_markup=SalesKeyboards.review_delay(
                account_id,
                min_val,
                max_val,
                s=s,
            ),
            parse_mode="HTML",
        )


async def _start_review_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])

    await state.set_state(ReviewSG.waiting_delay_custom)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    await callback.message.edit_text(
        settings_text(
            "⏱️ <b>Своя задержка</b>\n\n"
            "Введите задержку в секундах, от <code>0</code> до <code>300</code>."
        ),
        reply_markup=SalesKeyboards.review_delay_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_review_delay_custom(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    try:
        seconds = int(message.text.strip())
        if not 0 <= seconds <= 300:
            raise ValueError
    except ValueError:
        if prompt_msg_id:
            await bot.edit_message_text(
                "❌ Введите число от <code>0</code> до <code>300</code>",
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.review_delay_cancel(account_id, s=s),
            )
        else:
            await bot.send_message(user_id, "❌ Введите число от <code>0</code> до <code>300</code>")
        return

    await SettingsService.update_setting(account_id, "review_response_delay", seconds)
    await SettingsService.update_setting(account_id, "review_response_delay_max", 0)
    await state.clear()

    if prompt_msg_id:
        await bot.edit_message_text(
            settings_text("⏱️ <b>Задержка</b>"),
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=SalesKeyboards.review_delay(
                account_id,
                seconds,
                0,
                s=s,
            ),
            parse_mode="HTML",
        )
    else:
        await bot.send_message(
            user_id,
            settings_text("⏱️ <b>Задержка</b>"),
            reply_markup=SalesKeyboards.review_delay(
                account_id,
                seconds,
                0,
                s=s,
            ),
            parse_mode="HTML",
        )


async def _show_review_log(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    from database.models import ReviewLog

    parts = callback.data.split(":")
    account_id = int(parts[2])
    page = int(parts[3]) if len(parts) > 3 else 1
    date_filter, stars_filter = await _get_sales_log_filters(
        state,
        SalesKeyboards.PREFIX_RV,
        account_id,
    )
    account_timezone = timezone_for_settings(
        await SettingsService.get_or_create_settings(account_id)
    )
    per_page = 10
    async with get_session() as session:
        count_query = (
            select(func.count())
            .select_from(ReviewLog)
            .where(ReviewLog.account_id == account_id)
        )
        logs_query = select(ReviewLog).where(
            ReviewLog.account_id == account_id
        )
        count_query = _apply_log_date_filter(
            count_query,
            ReviewLog.created_at,
            date_filter,
            account_timezone,
        )
        logs_query = _apply_log_date_filter(
            logs_query,
            ReviewLog.created_at,
            date_filter,
            account_timezone,
        )
        if stars_filter:
            count_query = count_query.where(ReviewLog.stars == stars_filter)
            logs_query = logs_query.where(ReviewLog.stars == stars_filter)
        total = min(
            50,
            int((await session.execute(count_query)).scalar_one()),
        )
        total_pages = max(1, ceil(total / per_page))
        page = max(1, min(page, total_pages))
        logs = (
            (
                await session.execute(
                    logs_query.order_by(ReviewLog.created_at.desc())
                    .offset((page - 1) * per_page)
                    .limit(per_page)
                )
            )
            .scalars()
            .all()
        )

    buyer_links = await _buyer_chat_links(account_id, logs)

    def _review_block(log, time_text: str) -> str:
        order_id = escape(log.order_id)
        buyer = escape(log.buyer)
        order_link = (
            f'<a href="https://funpay.com/orders/{order_id}/">#{order_id}</a>'
        )
        buyer_link = buyer_links.get(log.buyer, buyer)
        success = log.status == "success"
        lines = [
            (
                f"<code>{time_text}</code>  "
                f"{'✅ Ответ на отзыв отправлен' if success else '❌ Ответ на отзыв не отправлен'}"
            ),
            f"· Заказ: {order_link}",
            f"· Покупатель: {buyer_link}",
            f"· Оценка: {'⭐' * max(1, min(5, log.stars))}",
        ]
        if getattr(log, "response_text", None):
            lines.append(
                "· Ответ:\n"
                "<blockquote><code>"
                f"{_short_log_multiline(log.response_text, 180)}"
                "</code></blockquote>"
            )
        if getattr(log, "error_message", None):
            lines.append(
                "· Причина: <code>Не удалось подтвердить отправку "
                "ответа.</code>"
            )
        return "\n".join(lines)

    text = _render_grouped_logs(
        "📜 <b>Логи</b>",
        logs,
        _review_block,
        account_timezone=account_timezone,
    )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=SalesKeyboards.feature_log(
            SalesKeyboards.PREFIX_RV,
            account_id,
            page,
            total_pages,
            f"{SalesKeyboards.PREFIX_RV}:{account_id}",
            date_filter=(
                date_filter.strftime("%d.%m.%Y")
                if date_filter
                else None
            ),
            stars_filter=stars_filter,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _show_reminder_log(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    from database.models import OrderReminderLog

    parts = callback.data.split(":")
    account_id = int(parts[2])
    page = int(parts[3]) if len(parts) > 3 else 1
    date_filter, _ = await _get_sales_log_filters(
        state,
        SalesKeyboards.PREFIX_RM,
        account_id,
    )
    account_timezone = timezone_for_settings(
        await SettingsService.get_or_create_settings(account_id)
    )
    per_page = 10
    async with get_session() as session:
        count_query = (
            select(func.count())
            .select_from(OrderReminderLog)
            .where(OrderReminderLog.account_id == account_id)
        )
        count_query = _apply_log_date_filter(
            count_query,
            OrderReminderLog.sent_at,
            date_filter,
            account_timezone,
        )
        total = min(
            50,
            int((await session.execute(count_query)).scalar_one()),
        )
        total_pages = max(1, ceil(total / per_page))
        page = max(1, min(page, total_pages))
        logs_query = select(OrderReminderLog).where(
            OrderReminderLog.account_id == account_id
        )
        logs_query = _apply_log_date_filter(
            logs_query,
            OrderReminderLog.sent_at,
            date_filter,
            account_timezone,
        )
        logs = (
            (
                await session.execute(
                    logs_query.order_by(OrderReminderLog.sent_at.desc())
                    .offset((page - 1) * per_page)
                    .limit(per_page)
                )
            )
            .scalars()
            .all()
        )

    buyer_links = await _buyer_chat_links(account_id, logs)

    def _reminder_block(log, time_text: str) -> str:
        order_id = escape(log.order_id)
        buyer = escape(log.buyer)
        order_link = (
            f'<a href="https://funpay.com/orders/{order_id}/">#{order_id}</a>'
        )
        buyer_link = buyer_links.get(log.buyer, buyer)
        kind = "автоматически" if log.reminder_type == "auto" else "вручную"
        success = getattr(log, "status", "success") == "success"
        lines = [
            (
                f"<code>{time_text}</code>  "
                f"{'✅ Напоминание отправлено' if success else '❌ Напоминание не отправлено'}"
            ),
            f"· Заказ: {order_link}",
            f"· Покупатель: {buyer_link}",
            f"· Способ: <code>{kind}</code>",
        ]
        if getattr(log, "message_text", None):
            lines.append(
                "· Сообщение:\n"
                "<blockquote><code>"
                f"{_short_log_multiline(log.message_text, 180)}"
                "</code></blockquote>"
            )
        if getattr(log, "error_message", None):
            lines.append(
                "· Причина: <code>Не удалось отправить напоминание.</code>"
            )
        return "\n".join(lines)

    text = _render_grouped_logs(
        "📜 <b>Логи</b>",
        logs,
        _reminder_block,
        timestamp_attr="sent_at",
        account_timezone=account_timezone,
    )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=SalesKeyboards.feature_log(
            SalesKeyboards.PREFIX_RM,
            account_id,
            page,
            total_pages,
            f"{SalesKeyboards.PREFIX_RM}:{account_id}",
            date_filter=(
                date_filter.strftime("%d.%m.%Y")
                if date_filter
                else None
            ),
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _show_auto_refund_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    today_count = await SettingsService.get_today_auto_refund_count(account_id)

    text_msg = (
        f"{s.af_title}\n\n"
        f"{s.af_today_count.format(count=today_count)}"
    )

    await bot.edit_message_text(settings_text(text_msg), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.auto_refund_menu(
            account_id, settings.auto_refund_enabled,
            settings.auto_refund_stars_threshold,
            settings.auto_refund_delay,
            settings.auto_refund_max_amount,
            settings.auto_refund_delete_review,
            settings.auto_refund_message_enabled,
            delay_max=settings.auto_refund_delay_max,
            s=s,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _toggle_auto_refund(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    new_val = not settings.auto_refund_enabled
    await SettingsService.update_setting(account_id, "auto_refund_enabled", new_val)
    await _show_auto_refund_menu(callback, bot, state)


async def _show_auto_refund_stars(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)

    await bot.edit_message_text(settings_text(s.af_stars_title), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.auto_refund_stars_select(
            account_id, settings.auto_refund_stars_threshold, s=s
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _set_auto_refund_stars(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    stars = int(parts[3])
    if stars < 1 or stars > 4:
        await callback.answer("❌", show_alert=True)
        return
    await SettingsService.update_setting(account_id, "auto_refund_stars_threshold", stars)
    callback = callback.model_copy(
        update={"data": f"{SalesKeyboards.PREFIX_AF}:stars:{account_id}"}
    )
    await _show_auto_refund_stars(callback, bot, state)


async def _show_auto_refund_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    await bot.edit_message_text(
        settings_text("⏱️ <b>Задержка</b>"),
        chat_id=callback.message.chat.id,
        message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.auto_refund_delay(
            account_id,
            settings.auto_refund_delay,
            settings.auto_refund_delay_max,
            s=s,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _set_auto_refund_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    delay = int(parts[3])
    await SettingsService.update_setting(account_id, "auto_refund_delay", delay)
    await SettingsService.update_setting(account_id, "auto_refund_delay_max", None)
    callback = callback.model_copy(
        update={"data": f"{SalesKeyboards.PREFIX_AF}:delay:{account_id}"}
    )
    await _show_auto_refund_delay(callback, bot, state)


async def _start_auto_refund_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await state.set_state(AutoRefundSG.waiting_delay_custom)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await bot.edit_message_text(
        settings_text(
            "⏱️ <b>Своя задержка</b>\n\n"
            "Введите задержку в секундах."
        ),
        chat_id=callback.message.chat.id,
        message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.auto_refund_delay_input(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_auto_refund_delay_custom(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        delay = int(message.text.strip())
        if delay < 0 or delay > 3600:
            raise ValueError
    except (ValueError, TypeError):
        if prompt_msg_id:
            await bot.edit_message_text(
                s.af_delay_invalid, chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.auto_refund_delay_input(account_id, s=s),
            )
        else:
            await bot.send_message(user_id, s.af_delay_invalid)
        return

    await SettingsService.update_setting(account_id, "auto_refund_delay", delay)
    await SettingsService.update_setting(account_id, "auto_refund_delay_max", None)
    await state.clear()

    if prompt_msg_id:
        await bot.edit_message_text(
            settings_text("⏱️ <b>Задержка</b>"),
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=SalesKeyboards.auto_refund_delay(
                account_id,
                delay,
                None,
                s=s,
            ),
            parse_mode="HTML",
        )
    else:
        await bot.send_message(
            message.chat.id,
            settings_text("⏱️ <b>Задержка</b>"),
            reply_markup=SalesKeyboards.auto_refund_delay(
                account_id,
                delay,
                None,
                s=s,
            ),
            parse_mode="HTML",
        )


async def _start_auto_refund_delay_random(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await state.set_state(AutoRefundSG.waiting_delay_random)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await bot.edit_message_text(
        settings_text(
            "🎲 <b>Случайная задержка</b>\n\n"
            "Бот выполнит автовозврат через случайное время "
            "в указанном диапазоне, в секундах.\n\n"
            "Пример: <code>10-60</code>"
        ),
        chat_id=callback.message.chat.id,
        message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.auto_refund_delay_input(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_auto_refund_delay_random(
    message: Message,
    bot: Bot,
    state: FSMContext,
):
    user_id = message.from_user.id
    s = get_strings(user_id)
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        parts = (message.text or "").strip().replace(" ", "").split("-")
        min_delay, max_delay = int(parts[0]), int(parts[1])
        if min_delay < 0 or max_delay <= min_delay or max_delay > 3600:
            raise ValueError
    except (ValueError, IndexError):
        if prompt_msg_id:
            await bot.edit_message_text(
                settings_error("Неверный формат ввода."),
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.auto_refund_delay_input(
                    account_id,
                    s=s,
                ),
            )
        else:
            await bot.send_message(user_id, s.err_invalid_input)
        return

    await SettingsService.update_setting(
        account_id,
        "auto_refund_delay",
        min_delay,
    )
    await SettingsService.update_setting(
        account_id,
        "auto_refund_delay_max",
        max_delay,
    )
    await state.clear()

    markup = SalesKeyboards.auto_refund_delay(
        account_id,
        min_delay,
        max_delay,
        s=s,
    )
    if prompt_msg_id:
        await bot.edit_message_text(
            settings_text("⏱️ <b>Задержка</b>"),
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=markup,
            parse_mode="HTML",
        )
    else:
        await bot.send_message(
            user_id,
            settings_text("⏱️ <b>Задержка</b>"),
            reply_markup=markup,
            parse_mode="HTML",
        )


async def _show_auto_refund_max_amount(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    await bot.edit_message_text(
        settings_text("💰 <b>Максимальная сумма</b>"),
        chat_id=callback.message.chat.id,
        message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.auto_refund_max_amount(
            account_id,
            settings.auto_refund_max_amount,
            s=s,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _set_auto_refund_max_amount(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    amount = float(parts[3])
    await SettingsService.update_setting(
        account_id,
        "auto_refund_max_amount",
        amount,
    )
    callback = callback.model_copy(
        update={"data": f"{SalesKeyboards.PREFIX_AF}:max_amount:{account_id}"}
    )
    await _show_auto_refund_max_amount(callback, bot, state)


async def _start_auto_refund_max_amount_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await state.set_state(AutoRefundSG.waiting_max_amount_custom)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await bot.edit_message_text(
        settings_text(
            "💰 <b>Своя сумма</b>\n\n"
            "Введите максимальную сумму в рублях."
        ),
        chat_id=callback.message.chat.id,
        message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.auto_refund_max_amount_input(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_auto_refund_max_amount_custom(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        amount = float(message.text.strip().replace(",", "."))
        if not math.isfinite(amount) or amount < 0:
            raise ValueError
    except (ValueError, TypeError):
        if prompt_msg_id:
            await bot.edit_message_text(
                s.af_max_amount_invalid, chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.auto_refund_max_amount_input(account_id, s=s),
            )
        else:
            await bot.send_message(user_id, s.af_max_amount_invalid)
        return

    await SettingsService.update_setting(account_id, "auto_refund_max_amount", amount)
    await state.clear()

    if prompt_msg_id:
        await bot.edit_message_text(
            settings_text("💰 <b>Максимальная сумма</b>"),
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=SalesKeyboards.auto_refund_max_amount(
                account_id,
                amount,
                s=s,
            ),
            parse_mode="HTML",
        )
    else:
        await bot.send_message(
            message.chat.id,
            settings_text("💰 <b>Максимальная сумма</b>"),
            reply_markup=SalesKeyboards.auto_refund_max_amount(
                account_id,
                amount,
                s=s,
            ),
            parse_mode="HTML",
        )


async def _toggle_auto_refund_delete_review(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    new_val = not settings.auto_refund_delete_review
    await SettingsService.update_setting(account_id, "auto_refund_delete_review", new_val)
    await _show_auto_refund_menu(callback, bot, state)


async def _send_auto_refund_menu(chat_id: int, account_id: int, user_id: int, bot: Bot):
    s = get_strings(user_id)
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        return

    settings = await SettingsService.get_or_create_settings(account_id)

    await bot.send_message(
        chat_id, settings_text(s.af_title),
        reply_markup=SalesKeyboards.auto_refund_menu(
            account_id, settings.auto_refund_enabled,
            settings.auto_refund_stars_threshold,
            settings.auto_refund_delay,
            settings.auto_refund_max_amount,
            settings.auto_refund_delete_review,
            settings.auto_refund_message_enabled,
            delay_max=settings.auto_refund_delay_max,
            s=s,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _edit_auto_refund_menu_msg(chat_id: int, prompt_msg_id: int, account_id: int, user_id: int, bot: Bot):
    s = get_strings(user_id)
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        return

    settings = await SettingsService.get_or_create_settings(account_id)

    await bot.edit_message_text(settings_text(s.af_title), chat_id=chat_id, message_id=prompt_msg_id,
        reply_markup=SalesKeyboards.auto_refund_menu(
            account_id, settings.auto_refund_enabled,
            settings.auto_refund_stars_threshold,
            settings.auto_refund_delay,
            settings.auto_refund_max_amount,
            settings.auto_refund_delete_review,
            settings.auto_refund_message_enabled,
            delay_max=settings.auto_refund_delay_max,
            s=s,
        ),
        parse_mode="HTML",
    )


async def _send_auto_refund_message_menu(chat_id: int, account_id: int, user_id: int, bot: Bot):
    s = get_strings(user_id)
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    has_template = True
    has_custom = _has_custom_standard_template(
        settings.auto_refund_message_template,
        DEFAULT_AUTO_REFUND_MESSAGE_TEMPLATE,
        settings.auto_refund_message_image_id,
        settings.auto_refund_message_telegram_file_id,
    )

    text = _auto_refund_message_text(settings, s)

    await bot.send_message(
        chat_id, settings_text(text),
        reply_markup=SalesKeyboards.auto_refund_message_menu(
            account_id, settings.auto_refund_message_enabled, has_template,
            s=s, has_custom=has_custom,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _edit_auto_refund_message_menu_msg(chat_id: int, prompt_msg_id: int, account_id: int, user_id: int, bot: Bot):
    s = get_strings(user_id)
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    has_template = True
    has_custom = _has_custom_standard_template(
        settings.auto_refund_message_template,
        DEFAULT_AUTO_REFUND_MESSAGE_TEMPLATE,
        settings.auto_refund_message_image_id,
        settings.auto_refund_message_telegram_file_id,
    )

    text = _auto_refund_message_text(settings, s)

    await bot.edit_message_text(settings_text(text), chat_id=chat_id, message_id=prompt_msg_id,
        reply_markup=SalesKeyboards.auto_refund_message_menu(
            account_id, settings.auto_refund_message_enabled, has_template,
            s=s, has_custom=has_custom,
        ),
        parse_mode="HTML",
    )


async def _show_auto_refund_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    has_template = True
    has_custom = _has_custom_standard_template(
        settings.auto_refund_message_template,
        DEFAULT_AUTO_REFUND_MESSAGE_TEMPLATE,
        settings.auto_refund_message_image_id,
        settings.auto_refund_message_telegram_file_id,
    )

    text = _auto_refund_message_text(settings, s)

    await bot.edit_message_text(settings_text(text), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.auto_refund_message_menu(
            account_id, settings.auto_refund_message_enabled, has_template,
            s=s, has_custom=has_custom,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _toggle_auto_refund_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    new_val = not settings.auto_refund_message_enabled
    await SettingsService.update_setting(account_id, "auto_refund_message_enabled", new_val)
    await _show_auto_refund_message(callback, bot, state)


async def _start_auto_refund_message_edit(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    current_block = ""
    current_template = (
        settings.auto_refund_message_template
        or DEFAULT_AUTO_REFUND_MESSAGE_TEMPLATE
    )
    current_block = (
        "Текущий шаблон:\n"
        "<blockquote><code>"
        f"{escape(current_template)}"
        "</code></blockquote>\n\n"
    )
    await state.set_state(AutoRefundSG.waiting_message_template)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await bot.edit_message_text(
        settings_text(
            "💬 <b>Шаблон сообщения</b>\n\n"
            f"{current_block}"
            f"{s.af_message_template_prompt.split(chr(10), 2)[-1]}"
        ),
        chat_id=callback.message.chat.id,
        message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.auto_refund_cancel_input(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_auto_refund_message_template(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    template = (message.caption or message.text or "").strip()

    image_id = None
    telegram_file_id = None
    if message.photo:
        try:
            image_id, telegram_file_id = await _upload_photo_to_funpay(message, bot, account_id, user_id)
        except Exception as e:
            if prompt_msg_id:
                await bot.edit_message_text(
                    settings_error("Не удалось загрузить фото", "Проверьте файл и попробуйте снова."), chat_id=message.chat.id, message_id=prompt_msg_id,
                    reply_markup=SalesKeyboards.auto_refund_cancel_input(account_id, s=s),
                )
            else:
                await bot.send_message(user_id, settings_error("Не удалось загрузить фото", "Проверьте файл и попробуйте снова."))
            await state.clear()
            return

    await SettingsService.update_setting(account_id, "auto_refund_message_template", template)
    await SettingsService.update_setting(account_id, "auto_refund_message_image_id", image_id)
    await SettingsService.update_setting(account_id, "auto_refund_message_telegram_file_id", telegram_file_id)
    await state.clear()

    if prompt_msg_id:
        await _edit_auto_refund_message_menu_msg(message.chat.id, prompt_msg_id, account_id, user_id, bot)
    else:
        await _send_auto_refund_message_menu(message.chat.id, account_id, user_id, bot)


async def _confirm_auto_refund_message_clear(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])

    await callback.message.edit_text(
        s.af_message_template_clear_confirm,
        reply_markup=SalesKeyboards.auto_refund_message_clear_confirm(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _clear_auto_refund_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await SettingsService.update_setting(
        account_id,
        "auto_refund_message_template",
        DEFAULT_AUTO_REFUND_MESSAGE_TEMPLATE,
    )
    await SettingsService.update_setting(account_id, "auto_refund_message_image_id", None)
    await SettingsService.update_setting(account_id, "auto_refund_message_telegram_file_id", None)
    await _show_auto_refund_message(callback, bot, state)


async def _show_auto_refund_log(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    page = int(parts[3]) if len(parts) > 3 else 1
    date_filter, _ = await _get_sales_log_filters(
        state,
        SalesKeyboards.PREFIX_AF,
        account_id,
    )
    account_timezone = timezone_for_settings(
        await SettingsService.get_or_create_settings(account_id)
    )
    per_page = 10

    from database.models import AutoRefundLog
    async with get_session() as session:
        count_query = (
            select(func.count())
            .select_from(AutoRefundLog)
            .where(AutoRefundLog.account_id == account_id)
        )
        count_query = _apply_log_date_filter(
            count_query,
            AutoRefundLog.created_at,
            date_filter,
            account_timezone,
        )
        count_result = await session.execute(count_query)
        total = min(50, int(count_result.scalar_one()))
        total_pages = max(1, ceil(total / per_page))
        page = max(1, min(page, total_pages))
        logs_query = (
            select(AutoRefundLog)
            .where(AutoRefundLog.account_id == account_id)
        )
        logs_query = _apply_log_date_filter(
            logs_query,
            AutoRefundLog.created_at,
            date_filter,
            account_timezone,
        )
        result = await session.execute(
            logs_query.order_by(AutoRefundLog.created_at.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        )
        logs = result.scalars().all()

    buyer_links = await _buyer_chat_links(account_id, logs)

    def _refund_block(log, time_text: str) -> str:
        success = log.refund_status == "success"
        order_id = escape(log.order_id)
        buyer = escape(log.buyer)
        amount_str = (
            f"{log.amount:.0f}"
            if log.amount == int(log.amount)
            else f"{log.amount:.2f}"
        )
        lot_name = _short_log_text(log.lot_name)
        lot_link = (
            f'<a href="https://funpay.com/lots/offer?id={log.lot_id}">'
            f"{lot_name}</a>"
            if getattr(log, "lot_id", None)
            else lot_name
        )
        lines = [
            (
                f"<code>{time_text}</code>  "
                f"{'✅ Автовозврат выполнен' if success else '❌ Автовозврат не выполнен'}"
            ),
            (
                f'· Заказ: <a href="https://funpay.com/orders/{order_id}/">'
                f"#{order_id}</a>"
            ),
            f"· Покупатель: {buyer_links.get(log.buyer, buyer)}",
            f"· Лот: {lot_link}",
            f"· Оценка: {'⭐' * max(1, min(5, log.stars))}",
            f"· Возвращено: <code>{amount_str} ₽</code>",
            (
                "· Отзыв удалён: "
                f"<code>{'да' if log.review_deleted else 'нет'}</code>"
            ),
            (
                "· Сообщение покупателю: "
                f"<code>{'отправлено' if log.message_sent else 'не отправлено'}</code>"
            ),
        ]
        if getattr(log, "error_message", None):
            lines.append(
                "· Причина: <code>Не удалось подтвердить результат "
                "автовозврата.</code>"
            )
        return "\n".join(lines)

    text = _render_grouped_logs(
        "📜 <b>Логи</b>",
        logs,
        _refund_block,
        account_timezone=account_timezone,
    )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=SalesKeyboards.auto_refund_log(
            account_id,
            page,
            total_pages,
            date_filter=(
                date_filter.strftime("%d.%m.%Y")
                if date_filter
                else None
            ),
            s=s,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True))
    await callback.answer()


async def _get_confirmation_orders(account_id: int, account) -> list[dict]:
    from services.statistics_service import StatisticsService

    result = await asyncio.to_thread(StatisticsService.get_active_orders, account)
    if not result.get("success"):
        return []
    orders = list(result.get("orders", []))
    async with get_session() as session:
        sent_result = await session.execute(
            select(OrderReminderLog.order_id).where(
                OrderReminderLog.account_id == account_id,
                OrderReminderLog.status.in_(("pending", "success", "unknown")),
            )
        )
        handled_order_ids = {str(row[0]) for row in sent_result.all()}
    return [
        order
        for order in orders
        if str(order.get("order_id") or "") not in handled_order_ids
    ]


def _filter_confirmation_orders_by_age(
    orders: list[dict],
    min_age_minutes: int,
) -> list[dict]:
    now_utc = datetime.utcnow()
    pending_orders = []
    for order in orders:
        order_date = order.get("parsed_date")
        if not order_date:
            continue
        if now_utc - order_date >= timedelta(minutes=min_age_minutes):
            pending_orders.append(order)
    return pending_orders


async def _show_reminder_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    has_template = _has_custom_standard_template(
        settings.reminder_template,
        DEFAULT_REMINDER_TEMPLATE,
    )

    pending_count = len(await _get_confirmation_orders(account_id, account))

    text = _reminder_menu_text(settings, pending_count)

    await bot.edit_message_text(settings_text(text), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.reminder_menu(
            account_id, settings.reminder_enabled,
            settings.reminder_delay, has_template, pending_count, s=s
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _toggle_reminder(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    user_id = callback.from_user.id

    settings = await SettingsService.get_or_create_settings(account_id)
    was_enabled = settings.reminder_enabled

    await SettingsService.toggle_setting(account_id, "reminder_enabled")

    if not was_enabled:
        import threading
        account = await AccountService.get_account_by_id(account_id, user_id)
        if account:
            thread = threading.Thread(
                target=_check_reminders_immediately,
                args=(account_id, account, bot),
                daemon=True
            )
            thread.start()

    callback = callback.model_copy(update={'data': f"{SalesKeyboards.PREFIX_RM}:{account_id}"})
    await _show_reminder_menu(callback, bot, state)


def _check_reminders_immediately(account_id: int, account, bot=None):
    try:
        from database.models import AccountSettings, OrderReminderLog
        from funpay_api.account import Account as FunPayAccount, parse_proxy
        from services.encryption_service import get_encryption_service
        from database.session import get_session_sync
        from datetime import datetime, timedelta
        import time

        with get_session_sync() as session:
            settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
            if not settings or not settings.reminder_enabled:
                return

            reminder_delay_minutes = settings.reminder_delay
            reminder_template = (
                settings.reminder_template or DEFAULT_REMINDER_TEMPLATE
            )
            timezone_offset = settings.timezone_offset

        encryption = get_encryption_service()
        golden_key = encryption.decrypt(account.golden_key_encrypted)

        proxy_dict = None
        if account.proxy_encrypted:
            proxy_str = encryption.decrypt(account.proxy_encrypted)
            proxy_dict = parse_proxy(proxy_str)

        fp_account = FunPayAccount(golden_key, proxy=proxy_dict)

        try:
            fp_account.get()
        except Exception as e:
            logger.error(f"[{account_id}] Ошибка подключения к FunPay: {e}")
            return

        try:
            orders = fp_account.get_sales(state="paid", max_count=50)
        except Exception as e:
            logger.error(f"[{account_id}] Ошибка получения заказов: {e}")
            return

        if not orders:
            return

        sent_reminders = []
        now_utc = datetime.utcnow()

        with get_session_sync() as session:
            for order in orders:
                order_id = order.get("order_id")
                buyer = order.get("buyer", "")
                message_text = None
                try:
                    existing = session.query(OrderReminderLog).filter_by(
                        account_id=account_id,
                        order_id=order_id,
                        status="success",
                    ).first()

                    if existing:
                        continue

                    order_date = order.get("parsed_date")
                    if not order_date:
                        continue

                    time_passed = now_utc - order_date
                    if time_passed < timedelta(minutes=reminder_delay_minutes):
                        continue

                    try:
                        order_details = fp_account.get_order_details(order_id)
                        chat_id = order_details.get("chat_id")
                        if not chat_id:
                            logger.warning(f"[{account_id}] Нет chat_id для заказа {order_id}")
                            session.add(OrderReminderLog(
                                account_id=account_id,
                                order_id=order_id,
                                buyer=buyer,
                                reminder_type="auto",
                                status="error",
                                error_message="У заказа не найден чат покупателя.",
                            ))
                            continue
                    except Exception as e:
                        logger.error(f"[{account_id}] Ошибка получения деталей заказа {order_id}: {e}")
                        session.add(OrderReminderLog(
                            account_id=account_id,
                            order_id=order_id,
                            buyer=buyer,
                            reminder_type="auto",
                            status="error",
                            error_message="Не удалось получить детали заказа.",
                        ))
                        continue

                    message_text = render_reminder_template(
                        reminder_template,
                        order,
                        order_details,
                        seller_name=fp_account.username or "",
                        timezone_offset=timezone_offset,
                    )
                    fp_account.send_message(chat_id, message_text, is_bot=True)

                    log = OrderReminderLog(
                        account_id=account_id,
                        order_id=order_id,
                        buyer=buyer,
                        reminder_type="auto",
                        message_text=message_text,
                        status="success",
                    )
                    session.add(log)
                    sent_reminders.append({
                        "order_id": order_id,
                        "buyer": buyer
                    })

                    logger.info(f"[{account_id}] Отправлено напоминание для заказа {order_id} (немедленная проверка)")

                    time.sleep(1)

                except Exception as e:
                    logger.error(f"[{account_id}] Ошибка отправки напоминания для заказа {order_id}: {e}")
                    session.add(OrderReminderLog(
                        account_id=account_id,
                        order_id=order_id,
                        buyer=buyer,
                        reminder_type="auto",
                        message_text=message_text,
                        status="error",
                        error_message="Не удалось отправить напоминание.",
                    ))
                    continue

            session.commit()

        if sent_reminders:
            try:
                from workers.notification_sender import get_user_id_for_account, send_notification
                from workers.notification_formatter import format_reminder_sent_notification

                telegram_user_id = get_user_id_for_account(account_id)
                if telegram_user_id:
                    text_detailed, text_brief, kb_detailed, kb_brief = format_reminder_sent_notification(
                        account_id=account_id,
                        account_name=fp_account.username,
                        reminders=sent_reminders
                    )
                    send_notification(
                        bot,
                        telegram_user_id,
                        account_id,
                        "reminder_sent",
                        text_detailed,
                        text_brief,
                        kb_detailed,
                        kb_brief
                    )
            except Exception as e:
                logger.error(f"[{account_id}] Ошибка отправки уведомления в Telegram: {e}")

    except Exception as e:
        logger.error(f"[{account_id}] Ошибка в немедленной проверке напоминаний: {e}")


async def _show_reminder_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    await callback.message.edit_text(
        settings_text("⏱️ <b>Перерыв</b>"),
        reply_markup=SalesKeyboards.reminder_delay_select(
            account_id,
            settings.reminder_delay,
            s=s,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _set_reminder_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    delay = int(parts[3])
    await SettingsService.update_setting(account_id, "reminder_delay", delay)
    callback = callback.model_copy(
        update={'data': f"{SalesKeyboards.PREFIX_RM}:delay:{account_id}"}
    )
    await _show_reminder_delay(callback, bot, state)


async def _start_reminder_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])

    await state.set_state(ReminderSG.waiting_delay_custom)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    await callback.message.edit_text(
        settings_text("⏱️ <b>Свой перерыв</b>"),
        reply_markup=SalesKeyboards.reminder_delay_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_reminder_delay_custom(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    try:
        minutes = int(message.text.strip())
        if not 0 <= minutes <= 43200:
            raise ValueError
    except ValueError:
        if prompt_msg_id:
            await bot.edit_message_text(
                settings_text("❌ Введите число от <code>0</code> до <code>43200</code>"),
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.reminder_delay_cancel(account_id, s=s),
            )
        else:
            await bot.send_message(user_id, "❌ Введите число от <code>0</code> до <code>43200</code>")
        return

    await SettingsService.update_setting(account_id, "reminder_delay", minutes)
    await state.clear()

    text = settings_text("⏱️ <b>Перерыв</b>")
    keyboard = SalesKeyboards.reminder_delay_select(account_id, minutes, s=s)
    if prompt_msg_id:
        await bot.edit_message_text(
            text,
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=keyboard,
            parse_mode="HTML",
        )
    else:
        await bot.send_message(
            user_id,
            text,
            reply_markup=keyboard,
            parse_mode="HTML",
        )


async def _show_reminder_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    has_template = _has_custom_standard_template(
        settings.reminder_template,
        DEFAULT_REMINDER_TEMPLATE,
    )
    current_template = settings.reminder_template or DEFAULT_REMINDER_TEMPLATE
    text = (
        f"📝 <b>Шаблон напоминания</b>\n\n"
        f"<blockquote><code>{escape(current_template)}</code></blockquote>"
    )

    await bot.edit_message_text(settings_text(text), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.reminder_template_menu(account_id, has_template, s=s),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _start_edit_reminder_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    current_template = settings.reminder_template or DEFAULT_REMINDER_TEMPLATE

    await state.set_state(ReminderSG.waiting_template)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    await callback.message.edit_text(
        settings_text(
            "📝 <b>Редактирование шаблона</b>\n\n"
            f"<blockquote><code>{escape(current_template)}</code></blockquote>\n\n"
            f"{REMINDER_TEMPLATE_VARIABLES_HTML}"
        ),
        reply_markup=SalesKeyboards.reminder_template_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_reminder_template(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    template = message.text.strip()
    if not template or len(template) > 1000:
        if prompt_msg_id:
            await bot.edit_message_text(
                settings_error(s.err_invalid_input),
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.reminder_template_cancel(
                    account_id,
                    s=s,
                ),
            )
        else:
            await bot.send_message(user_id, s.err_invalid_input)
        return

    await SettingsService.update_setting(account_id, "reminder_template", template)
    await state.clear()

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_account_not_found, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_account_not_found)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    has_template = bool(settings.reminder_template)

    text = (
        f"📝 <b>Шаблон напоминания</b>\n\n"
        f"<blockquote><code>{escape(settings.reminder_template)}</code></blockquote>"
    )

    kb = SalesKeyboards.reminder_template_menu(account_id, has_template, s=s)
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb, parse_mode="HTML")
    else:
        await bot.send_message(user_id, text, reply_markup=kb, parse_mode="HTML", link_preview_options=LinkPreviewOptions(is_disabled=True))


async def _clear_reminder_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await SettingsService.update_setting(
        account_id,
        "reminder_template",
        DEFAULT_REMINDER_TEMPLATE,
    )
    callback = callback.model_copy(update={'data': f"{SalesKeyboards.PREFIX_RM}:template:{account_id}"})
    await _show_reminder_template(callback, bot, state)


async def _show_reminder_manual_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    pending_count = len(_filter_confirmation_orders_by_age(
        await _get_confirmation_orders(account_id, account),
        settings.reminder_manual_min_age,
    ))

    text = (
        f"✉️ <b>Ручная отправка</b>\n\n"
        f"📦 Ожидают подтверждения: <code>{pending_count}</code>"
    )

    await bot.edit_message_text(settings_text(text), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.reminder_manual_menu(
            account_id, pending_count, settings.reminder_manual_min_age, s=s
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _confirm_send_all(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    pending_count = len(_filter_confirmation_orders_by_age(
        await _get_confirmation_orders(account_id, account),
        settings.reminder_manual_min_age,
    ))

    if pending_count == 0:
        await callback.message.edit_text(
            settings_text(
                "📤 Отправить напоминания\n\n"
                "Нет заказов для отправки."
            ),
            reply_markup=SalesKeyboards.reminder_manual_menu(
                account_id,
                0,
                settings.reminder_manual_min_age,
                s=s,
            ),
        )
        return

    template = settings.reminder_template or DEFAULT_REMINDER_TEMPLATE
    text = (
        f"📤 Отправить напоминания?\n\n"
        f"Будет отправлено: <code>{pending_count}</code>\n\n"
        f"Текст сообщения:\n"
        f"<code>{escape(template)}</code>"
    )

    await bot.edit_message_text(settings_text(text), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=SalesKeyboards.reminder_send_confirm(account_id, pending_count, False, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _send_all_reminders(callback: CallbackQuery, bot: Bot, state: FSMContext):
    s = get_strings(callback.from_user.id)
    user_id = callback.from_user.id
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    template = settings.reminder_template or DEFAULT_REMINDER_TEMPLATE

    from funpay_api.account import Account as FunPayAccount, parse_proxy
    from services.encryption_service import get_encryption_service

    orders = _filter_confirmation_orders_by_age(
        await _get_confirmation_orders(account_id, account),
        settings.reminder_manual_min_age,
    )
    sent_count = 0

    encryption = get_encryption_service()
    golden_key = encryption.decrypt(account.golden_key_encrypted)

    proxy_dict = None
    if account.proxy_encrypted:
        proxy_str = encryption.decrypt(account.proxy_encrypted)
        proxy_dict = parse_proxy(proxy_str)

    fp_account = FunPayAccount(golden_key, proxy=proxy_dict)

    try:
        await asyncio.to_thread(fp_account.get)
    except Exception as e:
        await callback.message.edit_text(
            settings_error("FunPay временно недоступен"),
        )
        return

    template = settings.reminder_template or DEFAULT_REMINDER_TEMPLATE

    async with get_session() as session:
        for order in orders:
            order_id = order.get("order_id")
            buyer = order.get("buyer", "")
            message_text = None
            reminder_log = None
            try:
                reminder_log = await reserve_reminder(
                    session,
                    account_id=account_id,
                    order_id=order_id,
                    buyer=buyer,
                    reminder_type="manual",
                )
                if reminder_log is None:
                    continue

                try:
                    order_details = await asyncio.to_thread(
                        fp_account.get_order_details,
                        order_id,
                    )
                    chat_id = order_details.get("chat_id")
                    if not chat_id:
                        logger.warning(f"Нет chat_id для заказа {order_id}")
                        await finish_reminder(
                            session,
                            reminder_log,
                            status="error",
                            error_message="У заказа не найден чат покупателя.",
                        )
                        continue
                except Exception as e:
                    logger.error(f"Ошибка получения деталей заказа {order_id}: {e}")
                    await finish_reminder(
                        session,
                        reminder_log,
                        status="error",
                        error_message="Не удалось получить детали заказа.",
                    )
                    continue

                message_text = render_reminder_template(
                    template,
                    order,
                    order_details,
                    seller_name=fp_account.username or "",
                    timezone_offset=settings.timezone_offset,
                )
                await asyncio.to_thread(
                    fp_account.send_message,
                    chat_id,
                    message_text,
                )
                await finish_reminder(
                    session,
                    reminder_log,
                    status="success",
                    message_text=message_text,
                )
                sent_count += 1
            except Exception as e:
                logger.error(f"Ошибка отправки напоминания для заказа {order_id}: {e}")
                if reminder_log is not None:
                    await finish_reminder(
                        session,
                        reminder_log,
                        status="unknown",
                        message_text=message_text,
                        error_message=(
                            "Не удалось подтвердить результат отправки."
                        ),
                    )
                continue

    await callback.message.edit_text(
        settings_text(f"✅ Отправлено напоминаний: {sent_count}"),
    )
    await callback.answer()


async def _start_send_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])

    await state.set_state(ReminderSG.waiting_custom_message)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    await callback.message.edit_text(
        settings_text("✏️ <b>Своё сообщение</b>"),
        reply_markup=SalesKeyboards.reminder_custom_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_reminder_custom_message(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    custom_text = (message.text or "").strip()
    if not custom_text or len(custom_text) > 1000:
        if prompt_msg_id:
            await bot.edit_message_text(
                settings_error(s.err_invalid_input),
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.reminder_custom_cancel(
                    account_id,
                    s=s,
                ),
            )
        else:
            await bot.send_message(user_id, s.err_invalid_input)
        return

    await state.update_data(custom_message=custom_text)

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_account_not_found, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_account_not_found)
        await state.clear()
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    pending_count = len(_filter_confirmation_orders_by_age(
        await _get_confirmation_orders(account_id, account),
        settings.reminder_manual_min_age,
    ))

    text = (
        f"📤 Отправить напоминания?\n\n"
        f"Будет отправлено: <code>{pending_count}</code>\n\n"
        f"Текст сообщения:\n"
        f"<code>{escape(custom_text)}</code>"
    )

    kb = SalesKeyboards.reminder_send_confirm(account_id, pending_count, True, s=s)
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb, parse_mode="HTML")
    else:
        await bot.send_message(user_id, text, reply_markup=kb, parse_mode="HTML")


async def _send_custom_reminders(callback: CallbackQuery, bot: Bot, state: FSMContext):
    s = get_strings(callback.from_user.id)
    user_id = callback.from_user.id
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    custom_text = state_data.get("custom_message")

    if not account_id or not custom_text:
        await callback.answer("❌ Ошибка: начните заново", show_alert=True)
        await state.clear()
        return

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        await state.clear()
        return

    from funpay_api.account import Account as FunPayAccount, parse_proxy
    from services.encryption_service import get_encryption_service

    settings = await SettingsService.get_or_create_settings(account_id)
    orders = _filter_confirmation_orders_by_age(
        await _get_confirmation_orders(account_id, account),
        settings.reminder_manual_min_age,
    )
    sent_count = 0

    encryption = get_encryption_service()
    golden_key = encryption.decrypt(account.golden_key_encrypted)

    proxy_dict = None
    if account.proxy_encrypted:
        proxy_str = encryption.decrypt(account.proxy_encrypted)
        proxy_dict = parse_proxy(proxy_str)

    fp_account = FunPayAccount(golden_key, proxy=proxy_dict)

    try:
        await asyncio.to_thread(fp_account.get)
    except Exception as e:
        await callback.message.edit_text(
            settings_error("FunPay временно недоступен"),
        )
        await state.clear()
        return

    async with get_session() as session:
        for order in orders:
            order_id = order.get("order_id")
            buyer = order.get("buyer", "")
            message_text = None
            reminder_log = None
            try:
                reminder_log = await reserve_reminder(
                    session,
                    account_id=account_id,
                    order_id=order_id,
                    buyer=buyer,
                    reminder_type="manual",
                )
                if reminder_log is None:
                    continue

                try:
                    order_details = await asyncio.to_thread(
                        fp_account.get_order_details,
                        order_id,
                    )
                    chat_id = order_details.get("chat_id")
                    if not chat_id:
                        logger.warning(f"Нет chat_id для заказа {order_id}")
                        await finish_reminder(
                            session,
                            reminder_log,
                            status="error",
                            error_message="У заказа не найден чат покупателя.",
                        )
                        continue
                except Exception as e:
                    logger.error(f"Ошибка получения деталей заказа {order_id}: {e}")
                    await finish_reminder(
                        session,
                        reminder_log,
                        status="error",
                        error_message="Не удалось получить детали заказа.",
                    )
                    continue

                message_text = render_reminder_template(
                    custom_text,
                    order,
                    order_details,
                    seller_name=fp_account.username or "",
                    timezone_offset=settings.timezone_offset,
                )
                await asyncio.to_thread(
                    fp_account.send_message,
                    chat_id,
                    message_text,
                )
                await finish_reminder(
                    session,
                    reminder_log,
                    status="success",
                    message_text=message_text,
                )
                sent_count += 1
            except Exception as e:
                logger.error(f"Ошибка отправки напоминания для заказа {order_id}: {e}")
                if reminder_log is not None:
                    await finish_reminder(
                        session,
                        reminder_log,
                        status="unknown",
                        message_text=message_text,
                        error_message=(
                            "Не удалось подтвердить результат отправки."
                        ),
                    )
                continue

    await state.clear()
    await callback.message.edit_text(
        settings_text(f"✅ Отправлено напоминаний: {sent_count}"),
    )
    await callback.answer()


async def _show_reminder_min_age(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    current_min_age = int(settings.reminder_manual_min_age or 0)
    await callback.message.edit_text(
        settings_text("⏱️ <b>Минимальный возраст заказа</b>"),
        reply_markup=SalesKeyboards.reminder_min_age_select(
            account_id,
            current_min_age,
            s=s,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _set_reminder_min_age(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    min_age = int(parts[3])
    await SettingsService.update_setting(account_id, "reminder_manual_min_age", min_age)
    callback = callback.model_copy(
        update={'data': f"{SalesKeyboards.PREFIX_RM}:min_age:{account_id}"}
    )
    await _show_reminder_min_age(callback, bot, state)


async def _start_reminder_min_age_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])

    await state.set_state(ReminderSG.waiting_min_age_custom)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })

    await callback.message.edit_text(
        settings_text("⏱️ <b>Минимальный возраст заказа</b>\n\n⬇️ Укажите время в минутах:"),
        reply_markup=SalesKeyboards.reminder_min_age_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_reminder_min_age_custom(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_something_wrong, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_something_wrong)
        await state.clear()
        return

    try:
        minutes = int(message.text.strip())
        if not 0 <= minutes <= 43200:
            raise ValueError
    except ValueError:
        if prompt_msg_id:
            await bot.edit_message_text(
                "❌ Введите число от <code>0</code> до <code>43200</code>", chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=SalesKeyboards.reminder_min_age_cancel(account_id, s=s),
            )
        else:
            await bot.send_message(user_id, "❌ Введите число от <code>0</code> до <code>43200</code>")
        return

    await SettingsService.update_setting(account_id, "reminder_manual_min_age", minutes)
    await state.clear()

    keyboard = SalesKeyboards.reminder_min_age_select(
        account_id,
        minutes,
        s=s,
    )
    text = settings_text("⏱️ <b>Минимальный возраст заказа</b>")
    if prompt_msg_id:
        await bot.edit_message_text(
            text,
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=keyboard,
            parse_mode="HTML",
        )
    else:
        await bot.send_message(
            user_id,
            text,
            reply_markup=keyboard,
            parse_mode="HTML",
        )
