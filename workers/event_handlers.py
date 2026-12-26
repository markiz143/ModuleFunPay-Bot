import html
import json
import logging
import random
import re
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from funpay_api.account import Account
from funpay_api.runner import NewMessageEvent, NewOrderEvent, OrderStatusChangedEvent, NewFeedbackEvent
from database.models import (
    AccountSettings, AutoDeliveryProduct, AutoDeliveryLotConfig,
    ReviewResponseTemplate, AutoResponderRule, ChatCommand, DeliveryLog, ReviewLog,
    OrderLog, MessageLog, ChatLog, ConfirmedOrder,
)
from database.session import get_session_sync
from plugin_platform import registry as plugin_events
from plugin_platform.spec import NewOrder, RefundedOrder, Review
from database.default_messages import (
    DEFAULT_DELIVERY_TEMPLATE,
    DEFAULT_REVIEW_RESPONSE_TEMPLATE,
    template_has_item,
)
from services.encryption_service import get_encryption_service
from services.buyer_commands import normalize_buyer_command
from services.review_details import amount_text, order_date
from services.status_service import (
    latest_status_change_at,
    resolve_status_text,
    status_command_for,
)
from services.timezone_defaults import timezone_for_offset, timezone_for_settings
from workers.notification_sender import send_notification
from workers.notification_formatter import (
    format_new_order_notification,
    format_new_message_notification,
    format_order_confirmed_notification,
    format_item_delivered_notification,
    format_review_notification,
    format_low_stock_warning_notification,
    format_out_of_stock_notification,
    format_refund_notification,
)

logger = logging.getLogger("workers.handlers")


def _order_plugin_workers() -> int:
    import os

    try:
        value = int(os.getenv("ORDER_PLUGIN_MAX_WORKERS", "8") or 8)
    except ValueError:
        value = 8
    return max(2, min(value, 64))


_ORDER_PLUGIN_EXECUTOR = ThreadPoolExecutor(
    max_workers=_order_plugin_workers(),
    thread_name_prefix="order-plugin",
)

MSK = timezone(timedelta(hours=3))


def _order_lot_id(order_details: dict | None) -> int | None:
    details = order_details or {}
    candidates = [details.get("lot_id"), details.get("offer_id")]
    for nested_key in ("lot", "offer"):
        nested = details.get(nested_key)
        if isinstance(nested, dict):
            candidates.extend((nested.get("id"), nested.get("lot_id")))
    for candidate in candidates:
        try:
            if candidate is not None:
                return int(candidate)
        except (TypeError, ValueError):
            continue

    for url_key in ("lot_url", "offer_url", "url"):
        raw_url = details.get(url_key) or ""
        if not raw_url:
            continue
        parsed = urlparse(str(raw_url))
        query = parse_qs(parsed.query)
        for key in ("id", "offer", "lot", "lot_id"):
            try:
                value = query.get(key, [None])[0]
                if value is not None:
                    return int(value)
            except (TypeError, ValueError):
                continue
        path_match = re.search(r"/(?:lots?|offer)/(\d+)(?:/|$)", parsed.path)
        if path_match:
            return int(path_match.group(1))
    return None


def _now_msk() -> datetime:
    return datetime.now(MSK)


def _now_tz(offset: float) -> datetime:
    return datetime.now(timezone_for_offset(offset))


def _now_for_settings(settings) -> datetime:
    return datetime.now(timezone_for_settings(settings))


def _format_time_diff(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} сек."
    elif seconds < 3600:
        minutes = seconds // 60
        return f"{minutes} мин."
    elif seconds < 86400:
        hours = seconds // 3600
        return f"{hours} ч."
    else:
        days = seconds // 86400
        return f"{days} дн."


def _seconds_since(value: datetime) -> float:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - value).total_seconds())


_greeted_chats: dict[int, set[int]] = {}
_greeted_buyers: dict[int, dict[str, float]] = {}
_greeted_chats_lock = threading.RLock()
_greeted_buyers_lock = threading.RLock()

_vacation_replied: dict[int, dict[int, datetime]] = {}
_vacation_replied_lock = threading.RLock()


def init_greeted_chats(account_id: int, chat_ids: list[int]) -> None:
    with _greeted_chats_lock:
        _greeted_chats[account_id] = set(chat_ids)


def get_greeted_chats(account_id: int) -> list[int]:
    with _greeted_chats_lock:
        return list(_greeted_chats.get(account_id, set()))


def _is_new_chat(account_id: int, chat_id: int) -> bool:
    with _greeted_chats_lock:
        if account_id not in _greeted_chats:
            _greeted_chats[account_id] = set()
        return chat_id not in _greeted_chats[account_id]


def _mark_chat_greeted(account_id: int, chat_id: int) -> None:
    with _greeted_chats_lock:
        if account_id not in _greeted_chats:
            _greeted_chats[account_id] = set()
        _greeted_chats[account_id].add(chat_id)


def _buyer_was_greeted(
    account_id: int,
    buyer_name: str,
    cooldown_hours: int = 0,
) -> bool:
    normalized = str(buyer_name or "").strip().casefold()
    with _greeted_buyers_lock:
        claimed_at = _greeted_buyers.get(account_id, {}).get(normalized)
        if claimed_at is None:
            return False
        if cooldown_hours <= 0:
            return True
        return time.monotonic() - claimed_at < cooldown_hours * 3600


def _claim_buyer_greeting(
    account_id: int,
    buyer_name: str,
    cooldown_hours: int = 0,
) -> bool:
    # Приветствие отправляет только один из воркеров: сообщений или заказов.
    normalized = str(buyer_name or "").strip().casefold()
    with _greeted_buyers_lock:
        greeted = _greeted_buyers.setdefault(account_id, {})
        claimed_at = greeted.get(normalized)
        if claimed_at is not None and (
            cooldown_hours <= 0
            or time.monotonic() - claimed_at < cooldown_hours * 3600
        ):
            return False
        greeted[normalized] = time.monotonic()
        return True


def _mark_buyer_greeted(account_id: int, buyer_name: str) -> None:
    normalized = str(buyer_name or "").strip().casefold()
    with _greeted_buyers_lock:
        _greeted_buyers.setdefault(account_id, {})[normalized] = time.monotonic()


def _check_cooldown(
    account_id: int,
    chat_id: int,
    message_type: str,
    cooldown_hours: int,
    session,
    buyer_name: str | None = None,
) -> bool:
    if cooldown_hours <= 0:
        return True
    last_message = session.query(MessageLog).filter_by(
        account_id=account_id,
        chat_id=str(chat_id),
        message_type=message_type,
        direction="sent",
    ).order_by(MessageLog.created_at.desc()).first()
    anchors = [last_message.created_at] if last_message else []
    normalized_buyer = str(buyer_name or "").strip().casefold()
    if normalized_buyer:
        last_purchase = (
            session.query(OrderLog)
            .filter(
                OrderLog.account_id == account_id,
                func.lower(OrderLog.buyer) == normalized_buyer,
            )
            .order_by(OrderLog.created_at.desc())
            .first()
        )
        if last_purchase:
            anchors.append(last_purchase.created_at)
    if not anchors:
        return True
    normalized_anchors = [
        created if created.tzinfo is not None else created.replace(tzinfo=timezone.utc)
        for created in anchors
    ]
    created = max(normalized_anchors)
    elapsed = (datetime.now(timezone.utc) - created).total_seconds()
    return elapsed >= cooldown_hours * 3600


def _apply_template_vars(template: str, variables: dict, fp_account: Account = None, tz_offset: float = 3.0) -> str:
    now = _now_tz(tz_offset)

    months_ru = [
        "", "января", "февраля", "марта", "апреля", "мая", "июня",
        "июля", "августа", "сентября", "октября", "ноября", "декабря",
    ]
    builtin = {
        "date": now.strftime("%d.%m.%Y"),
        "date_text": f"{now.day} {months_ru[now.month]}",
        "full_date_text": f"{now.day} {months_ru[now.month]} {now.year} года",
        "time": now.strftime("%H:%M"),
        "full_time": now.strftime("%H:%M:%S"),
    }

    if fp_account:
        builtin["my_name"] = fp_account.username or ""
        builtin["seller"] = fp_account.username or ""

    order_id = variables.get("order_id", "")
    if order_id:
        builtin["order_link"] = f"https://funpay.com/orders/{order_id}/"
    chat_id = variables.get("chat_id", "")
    if chat_id:
        builtin["chat_link"] = f"https://funpay.com/chat/?node={chat_id}"

    all_vars = {**builtin, **variables}
    if "username" in all_vars:
        all_vars.setdefault("chat_name", all_vars["username"])
    if "chat_name" in all_vars:
        all_vars.setdefault("username", all_vars["chat_name"])
    if "order_title" in all_vars:
        all_vars.setdefault("game", all_vars["order_title"])
    if "game" in all_vars:
        all_vars.setdefault("order_title", all_vars["game"])

    supported = {
        "date", "date_text", "full_date_text", "time", "full_time",
        "username", "message_text", "chat_id", "chat_name", "chat_link",
        "order_id", "order_link", "order_title", "game", "category",
        "category_fullname", "item", "amount", "my_name", "seller",
        "offline_start", "offline_end", "stars", "command",
    }
    referenced = set(re.findall(r"\$([A-Za-z_][A-Za-z0-9_]*)", template or ""))
    missing = sorted(
        name for name in referenced
        if name in supported and name not in all_vars
    )
    if missing:
        logger.warning(
            "Template rendered without values for: %s",
            ", ".join(missing),
        )
    safe_vars = {name: "" for name in supported}
    safe_vars.update(all_vars)

    amount = str(safe_vars["amount"])
    if re.fullmatch(r"\d+\.0+", amount):
        safe_vars["amount"] = amount.split(".")[0]

    def replace(match):
        name = match.group(1)
        if name in safe_vars:
            return str(safe_vars[name])
        return match.group(0)

    return re.sub(
        r"\$([A-Za-z_][A-Za-z0-9_]*)",
        replace,
        template or "",
    )


def _offline_template_vars(settings, event, message_text: str) -> dict[str, str]:
    return {
        "username": event.chat_name,
        "message_text": message_text,
        "chat_id": str(event.chat_id),
        "chat_name": event.chat_name,
        "offline_start": settings.offline_time_start,
        "offline_end": settings.offline_time_end,
    }


def _vacation_reply_cooldown_hours(settings) -> int:
    return _calculate_delay(
        getattr(settings, "vacation_reply_cooldown", 24),
        getattr(settings, "vacation_reply_cooldown_max", None),
    )


def _render_vacation_reply(settings, event, message_text: str, fp_account: Account) -> str:
    return _apply_template_vars(
        settings.vacation_reply_text,
        {
            "username": event.chat_name,
            "message_text": message_text,
            "chat_id": str(event.chat_id),
            "chat_name": event.chat_name,
        },
        fp_account,
        tz_offset=getattr(settings, "timezone_offset", 3.0),
    )


def _build_welcome_status_message(settings, session, account_id: int) -> str | None:
    current_status = resolve_status_text(settings)
    if not getattr(settings, "status_in_welcome", False) or not current_status:
        return None

    from database.models import WorkerState

    state = session.query(WorkerState).filter_by(account_id=account_id).first()
    status_lines = [
        "🚦 Статус продавца",
        f"📌 {current_status}",
    ]

    status_changed_at = latest_status_change_at(settings)
    if status_changed_at:
        time_diff = _seconds_since(status_changed_at)
        time_ago = _format_time_diff(time_diff)
        status_lines.append(f"├ Установлен: {time_ago} назад")

    if state and state.last_manual_action_at:
        action_diff = _seconds_since(state.last_manual_action_at)
        action_ago = _format_time_diff(action_diff)
        status_lines.append(f"└ Последнее действие: {action_ago} назад")
    else:
        status_lines.append("└ Последнее действие: нет данных")

    return "\n".join(status_lines)


MAX_TEMPLATE_PAUSE = 300  # $sleep=[…] holds the account's event queue


def _send_template_message(
    fp_account: Account,
    chat_id: int,
    text: str,
    base_delay: int = 0,
    *,
    reliable_account_id: int | None = None,
    delivery_key_prefix: str | None = None,
    session_factory=None,
):
    import re

    if base_delay > 0:
        time.sleep(base_delay)

    first_delivery_error = None
    text_segment = 0

    parts = re.split(r'\$sleep=\[(\d+)\]', text)

    for i, part in enumerate(parts):
        if i % 2 == 1:
            time.sleep(min(int(part), MAX_TEMPLATE_PAUSE))
            continue

        if not part.strip():
            continue

        photo_parts = re.split(r'\$photo=\[([^\]]+)\]', part)
        for j, sub in enumerate(photo_parts):
            if j % 2 == 1:
                try:
                    if hasattr(fp_account, 'send_image'):
                        try:
                            image_id = int(sub)
                        except ValueError:
                            image_id = sub
                        fp_account.send_image(chat_id, image_id)
                    else:
                        logger.warning(f"send_image не реализован, фото {sub} пропущено")
                except Exception as e:
                    logger.error(f"Ошибка отправки фото {sub}: {e}")
                continue

            sub = sub.strip()
            if sub:
                if reliable_account_id is None or not delivery_key_prefix:
                    fp_account.send_message(chat_id, sub, is_bot=True)
                    continue
                from workers.funpay_chat_outbox import send_chat_message_reliably
                try:
                    send_chat_message_reliably(
                        fp_account,
                        reliable_account_id,
                        chat_id,
                        f"{delivery_key_prefix}:text:{text_segment}",
                        sub,
                        session_factory=session_factory,
                    )
                except Exception as error:
                    if first_delivery_error is None:
                        first_delivery_error = error
                finally:
                    text_segment += 1

    if first_delivery_error is not None:
        raise first_delivery_error


def _event_counterparty(event) -> str | None:
    if isinstance(event, (NewOrderEvent, OrderStatusChangedEvent, NewFeedbackEvent)):
        return getattr(event, "buyer", None)
    if isinstance(event, NewMessageEvent):
        return getattr(event, "chat_name", None)
    return None


def handle_event(bot, account_id: int, user_id: int, fp_account: Account, event, skip_auto_responses: bool = False):
    from services.buyer_blacklist import is_blacklisted

    counterparty = _event_counterparty(event)
    if counterparty and is_blacklisted(account_id, counterparty):
        logger.info("[%s] Событие от покупателя из чёрного списка проигнорировано", account_id)
        return
    if isinstance(event, (NewOrderEvent, OrderStatusChangedEvent)):
        _traced_order_event(bot, account_id, user_id, fp_account, event, skip_auto_responses)
        return
    if isinstance(event, NewMessageEvent):
        handle_new_message(bot, account_id, user_id, fp_account, event, skip_auto_responses=skip_auto_responses)
    elif isinstance(event, NewFeedbackEvent):
        handle_new_feedback(
            bot,
            account_id,
            user_id,
            fp_account,
            event,
            skip_auto_responses=skip_auto_responses,
        )


def _traced_order_event(bot, account_id: int, user_id: int, fp_account: Account, event,
                        skip_auto_responses: bool) -> None:
    from services.observability import order_log

    started = time.monotonic()
    if isinstance(event, NewOrderEvent):
        order_log("received", event.order_id, account_id, user_id, lot=event.lot_id, price=event.price,
                  amount=event.amount, buyer=event.buyer, status=event.status)
    else:
        order_log("status_changed", event.order_id, account_id, user_id,
                  old=event.old_status, new=event.new_status, buyer=event.buyer)
    try:
        if isinstance(event, NewOrderEvent):
            handle_new_order(bot, account_id, user_id, fp_account, event, skip_auto_responses=skip_auto_responses)
        else:
            handle_order_status_changed(bot, account_id, user_id, fp_account, event,
                                        skip_auto_responses=skip_auto_responses)
    except Exception as error:
        order_log("failed", event.order_id, account_id, user_id, error=type(error).__name__,
                  ms=int((time.monotonic() - started) * 1000))
        raise
    order_log("handled", event.order_id, account_id, user_id, ms=int((time.monotonic() - started) * 1000))


def handle_new_order(bot, account_id: int, user_id: int, fp_account: Account, event: NewOrderEvent, skip_auto_responses: bool = False):
    order_timing_started = time.monotonic()
    logger.info(f"[{account_id}] Новый заказ #{event.order_id} от {event.buyer}")

    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        if not settings:
            return
        # Отмечаем покупателя до медленной работы, иначе параллельное сообщение получит второе приветствие.
        if not skip_auto_responses:
            _mark_buyer_greeted(account_id, event.buyer)
        details_timing_started = time.monotonic()
        order_details = None
        chat_id = None
        try:
            order_details = fp_account.get_order_details(event.order_id)
            chat_id = order_details.get("chat_id")
        except Exception as e:
            logger.warning(f"[{account_id}] Не удалось получить детали заказа #{event.order_id}: {e}")

        if (
            _order_lot_id(order_details) is None
            and not (order_details or {}).get("lot_image_fingerprint")
        ):
            for retry in range(2):
                time.sleep(0.4 * (retry + 1))
                try:
                    refreshed_details = fp_account.get_order_details(event.order_id)
                except Exception as error:
                    logger.debug(
                        "[%s] order #%s detail retry %s failed: %s",
                        account_id,
                        event.order_id,
                        retry + 1,
                        error,
                    )
                    continue
                if refreshed_details:
                    order_details = refreshed_details
                    chat_id = order_details.get("chat_id") or chat_id
                if _order_lot_id(order_details) is not None:
                    break

        logger.info(
            "[%s] ORDER_TIMING order=%s stage=order_details duration_ms=%.1f "
            "lot_id_present=%s chat_id_present=%s",
            account_id,
            event.order_id,
            (time.monotonic() - details_timing_started) * 1000,
            _order_lot_id(order_details) is not None,
            chat_id is not None,
        )

        try:
            gross_amount = float(
                (order_details or {}).get("price") or event.price or 0
            )
        except (TypeError, ValueError):
            gross_amount = 0.0
        seller_amount = gross_amount
        commission = 0.0
        if order_details:
            try:
                seller_amount = float(
                    order_details.get("seller_amount") or gross_amount
                )
            except (TypeError, ValueError):
                seller_amount = gross_amount
            commission = max(0.0, gross_amount - seller_amount)
        if gross_amount > 0:
            event.price = gross_amount

        identity_timing_started = time.monotonic()
        order_quantity = order_details.get("quantity", 1) if order_details else 1
        resolved_lot_id = _order_lot_id(order_details)
        if resolved_lot_id is None:
            try:
                resolved_lot_id = int(event.lot_id) if event.lot_id is not None else None
            except (TypeError, ValueError):
                resolved_lot_id = None
        resolved_lot_id_verified = resolved_lot_id is not None
        event.lot_image_fingerprint = (
            order_details or {}
        ).get("lot_image_fingerprint")
        if resolved_lot_id is None:
            try:
                identity_details = dict(order_details or {})
                identity_details.setdefault("lot_name", event.lot_name)
                catalog_lot_id = fp_account.resolve_order_lot_id(identity_details)
                resolved_lot_id = (
                    catalog_lot_id
                    if isinstance(catalog_lot_id, int) and not isinstance(catalog_lot_id, bool)
                    else None
                )
                if resolved_lot_id is not None:
                    resolved_lot_id_verified = True
                    logger.info(
                        "[%s] Order #%s resolved to FunPay lot ID %s by seller "
                        "category and full text",
                        account_id,
                        event.order_id,
                        resolved_lot_id,
                    )
            except Exception as error:
                logger.warning(
                    "[%s] Could not resolve order #%s from the seller catalog: %s",
                    account_id,
                    event.order_id,
                    error,
                )

        if resolved_lot_id is None:
            resolved_lot_id = plugin_events.resolve_lot(
                session, account_id, (order_details or {}).get("lot_name") or event.lot_name)
            if resolved_lot_id is not None:
                resolved_lot_id_verified = True
                logger.info(
                    "[%s] Order #%s resolved to bound FunPay lot ID %s "
                    "by its exact full title",
                    account_id,
                    event.order_id,
                    resolved_lot_id,
                )

        logger.info(
            "[%s] ORDER_TIMING order=%s stage=lot_identity duration_ms=%.1f "
            "resolved=%s verified=%s",
            account_id,
            event.order_id,
            (time.monotonic() - identity_timing_started) * 1000,
            resolved_lot_id is not None,
            resolved_lot_id_verified,
        )
        order_log = session.query(OrderLog).filter_by(
            account_id=account_id,
            order_id=str(event.order_id),
            status="new",
        ).order_by(OrderLog.id.desc()).first()
        if order_log is None:
            order_log = OrderLog(
                account_id=account_id,
                order_id=event.order_id,
                lot_id=resolved_lot_id,
                lot_name=event.lot_name,
                buyer=event.buyer,
                amount=seller_amount,
                commission=commission,
                quantity=order_quantity,
                status="new",
                automation_eligible=not skip_auto_responses,
            )
            session.add(order_log)
        else:
            order_log.lot_id = resolved_lot_id or order_log.lot_id
            order_log.lot_name = event.lot_name or order_log.lot_name
            order_log.buyer = event.buyer or order_log.buyer
            order_log.amount = seller_amount
            order_log.commission = commission
            order_log.quantity = order_quantity
            # Заказ из первой синхронизации не должен стать новой продажей из-за повторного события.
            order_log.automation_eligible = bool(
                order_log.automation_eligible and not skip_auto_responses
            )
        # Сначала сохраняем сумму и количество: плагин работает в своей сессии базы.
        session.commit()

        plugin_future = None
        plugin_order_handled = False

        if not skip_auto_responses:
            plugin_dispatch_started = time.monotonic()

            order = NewOrder(
                bot=bot,
                account_id=account_id,
                user_id=user_id,
                fp_account=fp_account,
                event=event,
                chat_id=chat_id,
                seller_amount=seller_amount,
                quantity=order_quantity,
                lot_id=resolved_lot_id,
                lot_id_verified=resolved_lot_id_verified,
                session=session,
            )
            background = plugin_events.background_plugin(session, account_id, resolved_lot_id)
            if background is not None:
                plugin_future = _ORDER_PLUGIN_EXECUTOR.submit(
                    background.spec.on_new_order, replace(order, session=None))
                plugin_order_handled = True
            else:
                plugin_order_handled = plugin_events.new_order(order)

            logger.info(
                "[%s] ORDER_TIMING order=%s stage=plugin_dispatch "
                "duration_ms=%.1f handled=%s",
                account_id,
                event.order_id,
                (time.monotonic() - plugin_dispatch_started) * 1000,
                plugin_order_handled,
            )

            if not plugin_order_handled:
                now = _now_for_settings(settings)
                date_str = now.strftime('%d.%m.%Y')
                time_str = now.strftime('%H:%M')

                text_detailed, kb_detailed = format_new_order_notification(
                    account_name=fp_account.username,
                    order_id=event.order_id,
                    lot_name=event.lot_name,
                    lot_id=resolved_lot_id,
                    buyer=event.buyer,
                    price=event.price,
                    date_str=date_str,
                    time_str=time_str,
                    chat_id=chat_id,
                    is_brief=False,
                    user_id=user_id,
                )

                text_brief, kb_brief = format_new_order_notification(
                    account_name=fp_account.username,
                    order_id=event.order_id,
                    lot_name=event.lot_name,
                    lot_id=resolved_lot_id,
                    buyer=event.buyer,
                    price=event.price,
                    date_str=date_str,
                    time_str=time_str,
                    chat_id=chat_id,
                    is_brief=True,
                    user_id=user_id,
                )

                send_notification(
                    bot, user_id, account_id, "new_order",
                    text_detailed,
                    text_brief,
                    kb_detailed,
                    kb_brief,
                )

        else:
            logger.debug(f"[{account_id}] Пропуск уведомления о заказе #{event.order_id} (начальная синхронизация)")

        if not chat_id:
            chat_id = _find_chat_id_for_buyer(fp_account, event.buyer)

        if not chat_id:
            logger.warning(f"[{account_id}] Не найден чат с покупателем {event.buyer}")

        # Задача заказа закрывается только после фоновой выдачи плагина.
        if plugin_future is not None:
            try:
                plugin_future.result()
            except Exception:
                logger.exception("[%s] Background plugin failed on order #%s", account_id, event.order_id)

        if not skip_auto_responses and chat_id:
            plugin_events.after_new_order(
                bot, account_id, user_id, fp_account, event, chat_id, seller_amount=seller_amount,
            )

        if not settings.auto_delivery_enabled:
            return

        if not chat_id:
            return

        lot_configs = session.query(AutoDeliveryLotConfig).filter_by(
            account_id=account_id, enabled=True,
        ).all()

        matched_lot_config = None
        lot_description = (event.lot_name or "").strip()
        # Лот плагина выдаёт сам плагин, его номер здесь не ищем: иначе товар уйдёт дважды.
        if resolved_lot_id is not None and not plugin_order_handled:
            matched_lot_config = next(
                (lc for lc in lot_configs if int(lc.lot_id) == int(resolved_lot_id)), None,
            )
        if lot_configs and lot_description and not matched_lot_config:
            for lc in lot_configs:
                if lc.lot_name and lot_description == lc.lot_name:
                    matched_lot_config = lc
                    break
            if not matched_lot_config:
                for lc in lot_configs:
                    if lc.lot_name and lot_description.startswith(lc.lot_name):
                        matched_lot_config = lc
                        break
            if not matched_lot_config:
                for lc in lot_configs:
                    if lc.lot_name and lc.lot_name in lot_description:
                        matched_lot_config = lc
                        break

        if lot_configs and matched_lot_config is None:
            logger.debug(f"[{account_id}] Лот '{lot_description}' не найден в конфигах автовыдачи")
            return

        if not matched_lot_config:
            logger.debug(f"[{account_id}] Автовыдача не настроена для лота '{lot_description}'")
            return

        existing_delivery = session.query(DeliveryLog).filter_by(
            account_id=account_id,
            order_id=event.order_id,
        ).first()
        if existing_delivery and existing_delivery.status in {
            "pending",
            "success",
            "unknown",
        }:
            logger.info(
                "[%s] Автовыдача для заказа #%s уже начата или завершена",
                account_id,
                event.order_id,
            )
            return

        try:
            deliver_count = max(
                1,
                int(order_details.get("quantity", 1)) if order_details else 1,
            )
        except (TypeError, ValueError):
            deliver_count = 1

        # Блокировка не даёт двум событиям взять один товар.
        product_query = session.query(AutoDeliveryProduct).filter(
            AutoDeliveryProduct.account_id == account_id,
            AutoDeliveryProduct.is_delivered == False,
            AutoDeliveryProduct.lot_id == matched_lot_config.lot_id,
        )
        products = (
            product_query
            .order_by(AutoDeliveryProduct.id)
            .limit(deliver_count)
            .with_for_update(skip_locked=True)
            .all()
        )

        if not products:
            now = _now_for_settings(settings)
            date_str = now.strftime('%d.%m.%Y')
            time_str = now.strftime('%H:%M')

            text_detailed, kb_detailed = format_out_of_stock_notification(
                account_name=fp_account.username,
                lot_name=lot_description,
                lot_id=matched_lot_config.lot_id,
                date_str=date_str,
                time_str=time_str,
                is_brief=False,
            )

            text_brief, kb_brief = format_out_of_stock_notification(
                account_name=fp_account.username,
                lot_name=lot_description,
                lot_id=matched_lot_config.lot_id,
                date_str=date_str,
                time_str=time_str,
                is_brief=True,
            )

            send_notification(
                bot, user_id, account_id, "low_stock",
                text_detailed,
                text_brief,
                kb_detailed,
                kb_brief,
            )
            return

        encryption = get_encryption_service()

        if len(products) < deliver_count:
            now = _now_for_settings(settings)
            date_str = now.strftime('%d.%m.%Y')
            time_str = now.strftime('%H:%M')

            text_detailed = (
                f"⚠️ <b>Недостаточно товаров для автовыдачи</b>\n\n"
                f"📦 Аккаунт: <code>{fp_account.username}</code>\n"
                f"🛒 Лот: <code>{html.escape(lot_description)}</code>\n"
                f"👤 Покупатель: <code>{event.buyer}</code>\n"
                f"📋 Заказ: <code>#{event.order_id}</code>\n\n"
                f"Требуется: <b>{deliver_count} шт.</b>\n"
                f"Доступно: <b>{len(products)} шт.</b>\n\n"
                f"📅 {date_str} в {time_str}\n\n"
                f"Пополните товары или выдайте вручную."
            )

            text_brief = (
                f"⚠️ Недостаточно товаров\n"
                f"Заказ #{event.order_id}\n"
                f"Нужно: {deliver_count}, есть: {len(products)}"
            )

            send_notification(
                bot, user_id, account_id, "low_stock",
                text_detailed,
                text_brief,
                None,
                None,
            )
            return

        items_to_deliver = []
        for product in products[:deliver_count]:
            try:
                content = encryption.decrypt(product.content_encrypted)
                items_to_deliver.append((product, content))
            except Exception:
                logger.warning(f"[{account_id}] Не удалось расшифровать товар {product.id}")

        if not items_to_deliver:
            return

        item_texts = [content for _, content in items_to_deliver]
        item_text = "\n".join(item_texts)

        seller_amount = (
            order_details.get("seller_amount")
            if order_details
            else None
        )
        encrypted_items = encryption.encrypt(json.dumps(
            item_texts,
            ensure_ascii=False,
        ))

        if existing_delivery is None:
            delivery_log = DeliveryLog(
                account_id=account_id,
                lot_id=matched_lot_config.lot_id,
                order_id=event.order_id,
                lot_name=event.lot_name,
                buyer=event.buyer,
                amount=seller_amount if seller_amount else event.price,
                items_count=len(item_texts),
                items_encrypted=encrypted_items,
                status="pending",
            )
            session.add(delivery_log)
        else:
            delivery_log = existing_delivery
            delivery_log.lot_id = matched_lot_config.lot_id
            delivery_log.lot_name = event.lot_name
            delivery_log.buyer = event.buyer
            delivery_log.amount = seller_amount if seller_amount else event.price
            delivery_log.items_count = len(item_texts)
            delivery_log.items_encrypted = encrypted_items
            delivery_log.status = "pending"
            delivery_log.error_message = None

        lot_multi_delivery = matched_lot_config.multi_delivery
        if not lot_multi_delivery:
            for product, _ in items_to_deliver:
                product.is_delivered = True
                product.order_id = event.order_id
                product.delivered_to = event.buyer
                product.delivered_at = datetime.now(timezone.utc)
                session.add(product)

        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            logger.info(
                "[%s] Параллельная автовыдача заказа #%s остановлена",
                account_id,
                event.order_id,
            )
            return

        delay = _calculate_delay(
            settings.auto_delivery_delay,
            settings.auto_delivery_delay_max,
        )
        if delay > 0:
            time.sleep(delay)

        template = (
            matched_lot_config.delivery_template
            or settings.auto_delivery_template
            or DEFAULT_DELIVERY_TEMPLATE
        )
        if not template_has_item(template):
            template = f"{template}\n\n$item"
        message = _apply_template_vars(template, {
            "username": event.buyer,
            "order_id": event.order_id,
            "order_title": event.lot_name,
            "item": item_text,
            "amount": str(event.price),
        }, fp_account, tz_offset=getattr(settings, "timezone_offset", 3.0))

        try:
            _send_template_message(fp_account, chat_id, message)
            msg_log = MessageLog(
                account_id=account_id,
                chat_id=str(chat_id),
                chat_name=event.buyer,
                direction="sent",
                message_type="auto_delivery",
            )
            session.add(msg_log)
        except Exception as e:
            logger.error(f"[{account_id}] Ошибка автовыдачи для заказа #{event.order_id}: {e}")
            # Сообщение могло дойти до обрыва связи: товар не освобождаем, иначе выдадим его дважды.
            delivery_log.status = "unknown"
            delivery_log.error_message = (
                "Не удалось подтвердить результат автовыдачи."
            )
            session.add(delivery_log)
            session.commit()
            send_notification(
                bot, user_id, account_id, "delivery_error",
                f"⚠️ <b>Результат автовыдачи не подтверждён</b>\n\n"
                f"Заказ: <code>#{event.order_id}</code>\n"
                f"Покупатель: {event.buyer}\n"
                f"Товар сохранён в резерве, чтобы исключить повторную выдачу.\n\n"
                f"Проверьте чат заказа перед ручными действиями.",
                f"⚠️ Проверьте автовыдачу #{event.order_id}",
            )
            return

        logger.info(f"[{account_id}] Автовыдача для заказа #{event.order_id}: {len(items_to_deliver)} товар(ов)")

        if matched_lot_config.post_delivery_message_enabled and matched_lot_config.post_delivery_message:
            try:
                time.sleep(random.uniform(1.0, 2.5))

                post_message = _apply_template_vars(matched_lot_config.post_delivery_message, {
                    "username": event.buyer,
                    "order_id": event.order_id,
                    "order_title": event.lot_name,
                    "amount": str(event.price),
                }, fp_account, tz_offset=getattr(settings, "timezone_offset", 3.0))

                _send_template_message(fp_account, chat_id, post_message)

                post_msg_log = MessageLog(
                    account_id=account_id,
                    chat_id=str(chat_id),
                    chat_name=event.buyer,
                    direction="sent",
                    message_type="auto_delivery",
                )
                session.add(post_msg_log)

                logger.info(f"[{account_id}] Отправлено дополнительное сообщение после автовыдачи для заказа #{event.order_id}")
            except Exception as e:
                logger.warning(f"[{account_id}] Ошибка отправки дополнительного сообщения для заказа #{event.order_id}: {e}")

        delivery_log.status = "success"
        delivery_log.error_message = None
        session.add(delivery_log)
        session.commit()

        remaining = session.query(AutoDeliveryProduct).filter(
            AutoDeliveryProduct.account_id == account_id,
            AutoDeliveryProduct.is_delivered == False,
            AutoDeliveryProduct.lot_id == matched_lot_config.lot_id,
        ).count()

        now = _now_for_settings(settings)
        date_str = now.strftime('%d.%m.%Y')
        time_str = now.strftime('%H:%M')

        items_str = ", ".join([item for _, item in items_to_deliver[:3]])
        if len(items_to_deliver) > 3:
            items_str += "..."

        text_detailed, kb_detailed = format_item_delivered_notification(
            account_name=fp_account.username,
            order_id=event.order_id,
            lot_name=event.lot_name,
            lot_id=matched_lot_config.lot_id,
            buyer=event.buyer,
            price=event.price,
            item_data=items_str,
            remaining_stock=remaining,
            date_str=date_str,
            time_str=time_str,
            chat_id=chat_id,
            is_brief=False,
            user_id=user_id,
        )

        text_brief, kb_brief = format_item_delivered_notification(
            account_name=fp_account.username,
            order_id=event.order_id,
            lot_name=event.lot_name,
            lot_id=matched_lot_config.lot_id,
            buyer=event.buyer,
            price=event.price,
            item_data=items_str,
            remaining_stock=remaining,
            date_str=date_str,
            time_str=time_str,
            chat_id=chat_id,
            is_brief=True,
            user_id=user_id,
        )

        send_notification(
            bot, user_id, account_id, "item_delivered",
            text_detailed,
            text_brief,
            kb_detailed,
            kb_brief,
        )

        if remaining < 3 and not matched_lot_config.low_stock_warning_sent:
            logger.info(f"[{account_id}] Лот {matched_lot_config.lot_id}: осталось {remaining} шт., отправка предупреждения")

            send_notification(
                bot, user_id, account_id, "low_stock_warning",
                *format_low_stock_warning_notification(
                    account_name=fp_account.username,
                    lot_name=matched_lot_config.lot_name,
                    lot_id=matched_lot_config.lot_id,
                    remaining=remaining,
                    date_str=date_str,
                    time_str=time_str,
                    is_brief=False,
                ),
                *format_low_stock_warning_notification(
                    account_name=fp_account.username,
                    lot_name=matched_lot_config.lot_name,
                    lot_id=matched_lot_config.lot_id,
                    remaining=remaining,
                    date_str=date_str,
                    time_str=time_str,
                    is_brief=True,
                ),
            )

            matched_lot_config.low_stock_warning_sent = True
            session.commit()

        elif remaining >= 3 and matched_lot_config.low_stock_warning_sent:
            logger.info(f"[{account_id}] Лот {matched_lot_config.lot_id}: товар пополнен до {remaining} шт., сброс флага")
            matched_lot_config.low_stock_warning_sent = False
            session.commit()

        if remaining == 0:
            is_deactivated = False

            if matched_lot_config.deactivate_on_zero:
                logger.info(f"[{account_id}] Товары лота {matched_lot_config.lot_id} закончились, деактивация")
                try:
                    fp_account.set_lot_active(matched_lot_config.lot_id, False)
                    logger.info(f"[{account_id}] Лот {matched_lot_config.lot_id} деактивирован")
                    is_deactivated = True
                except Exception as e:
                    logger.error(f"[{account_id}] Ошибка деактивации лота {matched_lot_config.lot_id}: {e}")

            send_notification(
                bot, user_id, account_id, "low_stock",
                *format_out_of_stock_notification(
                    account_name=fp_account.username,
                    lot_name=matched_lot_config.lot_name,
                    lot_id=matched_lot_config.lot_id,
                    date_str=date_str,
                    time_str=time_str,
                    is_deactivated=is_deactivated,
                    is_brief=False,
                ),
                *format_out_of_stock_notification(
                    account_name=fp_account.username,
                    lot_name=matched_lot_config.lot_name,
                    lot_id=matched_lot_config.lot_id,
                    date_str=date_str,
                    time_str=time_str,
                    is_deactivated=is_deactivated,
                    is_brief=True,
                ),
            )

    logger.info(
        "[%s] ORDER_TIMING order=%s stage=handle_new_order_total "
        "duration_ms=%.1f",
        account_id,
        event.order_id,
        (time.monotonic() - order_timing_started) * 1000,
    )


def _trigger_balance_check(bot, account_id: int, user_id: int, fp_account: Account):
    def _check():
        try:
            fp_account.get()
            from workers.session_refresher import _check_balance_notification
            _check_balance_notification(bot, account_id, user_id, fp_account.total_balance, fp_account.username)
        except Exception as e:
            logger.debug(f"[{account_id}] Ошибка фоновой проверки баланса: {e}")

    t = threading.Thread(target=_check, daemon=True)
    t.start()


def handle_new_message(bot, account_id: int, user_id: int, fp_account: Account, event: NewMessageEvent, skip_auto_responses: bool = False):
    logger.debug(f"[{account_id}] Новое сообщение от {event.chat_name}: {event.text[:50]}")

    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        if not settings:
            return
        vacation_automations_paused = bool(
            getattr(settings, "vacation_enabled", False)
            and getattr(settings, "vacation_pause_automations", True)
        )

        msg_log = MessageLog(
            account_id=account_id,
            chat_id=str(event.chat_id),
            chat_name=event.chat_name,
            direction="received",
            message_type="manual",
        )
        session.add(msg_log)

        existing_chat = session.query(ChatLog.id).filter_by(
            account_id=account_id,
            chat_id=str(event.chat_id),
        ).first()
        is_new_chat = (
            existing_chat is None
            and _is_new_chat(account_id, event.chat_id)
        )
        if is_new_chat:
            chat_log = ChatLog(
                account_id=account_id,
                chat_id=str(event.chat_id),
                chat_name=event.chat_name,
            )
            try:
                with session.begin_nested():
                    session.add(chat_log)
                    session.flush()
                session.commit()
            except IntegrityError:
                session.rollback()
                is_new_chat = False
        if not is_new_chat:
            _mark_chat_greeted(account_id, event.chat_id)

        from funpay_api.staff import LABELS as _STAFF_LABELS, is_funpay_chat as _is_funpay_chat
        _funpay_chat = _is_funpay_chat(event.chat_name)
        staff_kind = getattr(event, "staff", None) or ("support" if _funpay_chat else None)
        if staff_kind:
            if not _funpay_chat and not skip_auto_responses:
                plugin_events.staff_joined(account_id, event.chat_id, staff_kind, buyer=event.chat_name)
            vacation_automations_paused = True
        plugins_silent = False
        if not skip_auto_responses and event.text:
            try:
                from services.refunded_orders import looks_like_command, names_refunded_order
                if names_refunded_order(session, account_id, event.text):
                    plugins_silent = True
                    if looks_like_command(event.text):
                        logger.info("[%s] Команда по возвращённому заказу — без ответа", account_id)
                        vacation_automations_paused = True
            except Exception as e:
                logger.error(f"[{account_id}] Refunded order check error: {e}")
        notify_message_text = event.text
        if staff_kind and not _funpay_chat:
            notify_message_text = f"[{_STAFF_LABELS.get(staff_kind, 'FunPay')}] {event.text or ''}".strip()

        plugins_paused = vacation_automations_paused or plugins_silent
        if not plugins_paused and not skip_auto_responses and event.text:
            if plugin_events.priority_message(bot, account_id, user_id, fp_account, event):
                return

        if not plugins_paused and not skip_auto_responses:
            if plugin_events.message(bot, account_id, user_id, fp_account, event):
                return

        if (not skip_auto_responses
                and getattr(settings, "vacation_enabled", False)
                and getattr(settings, "vacation_mute_notifications", True)
                and getattr(settings, "vacation_accumulate_messages", True)):
            now = _now_for_settings(settings)
            entry = {
                "chat_name": event.chat_name,
                "message_text": event.text or "",
                "chat_id": event.chat_id,
                "image_url": getattr(event, "image_link", None),
                "image_name": getattr(event, "image_name", None),
                "date_str": now.strftime("%d.%m.%Y"),
                "time_str": now.strftime("%H:%M"),
                "account_name": fp_account.username or "",
            }
            try:
                existing = json.loads(settings.vacation_accumulated_messages or "[]")
                if len(existing) < 500:
                    existing.append(entry)
                    settings.vacation_accumulated_messages = json.dumps(existing)
                else:
                    settings.vacation_accumulated_overflow_count = (
                        int(
                            settings.vacation_accumulated_overflow_count
                            or 0
                        )
                        + 1
                    )
            except Exception as e:
                logger.warning(f"[{account_id}] vacation accumulate error: {e}")

        notification_sent = False

        def _send_new_message_notification() -> None:
            nonlocal notification_sent
            if notification_sent or skip_auto_responses:
                return

            now = _now_for_settings(settings)
            date_str = now.strftime('%d.%m.%Y')
            time_str = now.strftime('%H:%M')

            text_detailed, kb_detailed = format_new_message_notification(
                account_name=fp_account.username,
                chat_name=event.chat_name,
                message_text=notify_message_text,
                date_str=date_str,
                time_str=time_str,
                chat_id=event.chat_id,
                image_name=event.image_name,
                image_url=event.image_link,
                is_brief=False,
                user_id=user_id,
                account_id=account_id,
            )

            text_brief, kb_brief = format_new_message_notification(
                account_name=fp_account.username,
                chat_name=event.chat_name,
                message_text=notify_message_text,
                date_str=date_str,
                time_str=time_str,
                chat_id=event.chat_id,
                image_name=event.image_name,
                image_url=event.image_link,
                is_brief=True,
                user_id=user_id,
                account_id=account_id,
            )

            send_notification(
                bot, user_id, account_id, "new_message",
                text_detailed,
                text_brief,
                kb_detailed,
                kb_brief,
                image_url=event.image_link,
            )
            notification_sent = True

        text = event.text.strip()
        if not text:
            _send_new_message_notification()
            return

        if skip_auto_responses:
            _mark_chat_greeted(account_id, event.chat_id)
            logger.debug(f"[{account_id}] Пропуск автоответов для {event.chat_name} (начальная синхронизация)")
            return

        if (getattr(settings, "vacation_enabled", False)
                and getattr(settings, "vacation_reply_enabled", True)
                and settings.vacation_reply_text
                and not staff_kind):
            cooldown_hours = _vacation_reply_cooldown_hours(settings)
            with _vacation_replied_lock:
                last = _vacation_replied.get(account_id, {}).get(event.chat_id)
                should_reply = (
                    last is None
                    or (_now_msk() - last).total_seconds() > cooldown_hours * 3600
                )
                if should_reply:
                    reply_text = _render_vacation_reply(
                        settings,
                        event,
                        text,
                        fp_account,
                    )
                    try:
                        _send_template_message(fp_account, event.chat_id, reply_text, 0)
                        logger.info(f"[{account_id}] vacation auto-reply → {event.chat_name}")
                        if account_id not in _vacation_replied:
                            _vacation_replied[account_id] = {}
                        _vacation_replied[account_id][
                            event.chat_id
                        ] = _now_msk()
                    except Exception as e:
                        logger.warning(f"[{account_id}] vacation reply error: {e}")
            _send_new_message_notification()
            return

        if vacation_automations_paused:
            _send_new_message_notification()
            return

        is_offline_period = settings.offline_message_enabled and (settings.offline_message_template or settings.offline_message_image_id) and _is_in_offline_period(settings)
        exclusive_offline = is_offline_period and getattr(settings, "offline_exclusive_mode", False)

        if exclusive_offline:
            _send_new_message_notification()
            _offline_cooldown = _calculate_delay(
                getattr(settings, "offline_cooldown_hours", 0) or 0,
                getattr(settings, "offline_cooldown_hours_max", None),
            )
            if _offline_cooldown > 0 and not _check_cooldown(account_id, event.chat_id, "offline", _offline_cooldown, session):
                return
            template = settings.offline_message_template
            message = _apply_template_vars(
                template,
                _offline_template_vars(settings, event, text),
                fp_account,
                tz_offset=getattr(settings, "timezone_offset", 3.0),
            )
            delay = _calculate_delay(
                getattr(settings, "offline_delay", 0) or 0,
                getattr(settings, "offline_delay_max", None),
            )
            try:
                _send_template_message(fp_account, event.chat_id, message, delay)
                logger.info(f"[{account_id}] Оффлайн-сообщение (эксклюзивный режим) для {event.chat_name}")
                msg_log = MessageLog(
                    account_id=account_id,
                    chat_id=str(event.chat_id),
                    chat_name=event.chat_name,
                    direction="sent",
                    message_type="offline",
                )
                session.add(msg_log)
            except Exception as e:
                logger.error(f"[{account_id}] Ошибка отправки оффлайн-сообщения {event.chat_name}: {e}")
            return

        normalized_text = " ".join(text.lower().split())
        normalized_command_text = normalize_buyer_command(text)
        status_command = normalize_buyer_command(status_command_for(settings))
        active_commands = (
            session.query(ChatCommand)
            .filter_by(account_id=account_id, is_active=True)
            .all()
            if settings.chat_commands_enabled
            else []
        )
        matched_command = next(
            (
                command
                for command in sorted(
                    active_commands,
                    key=lambda item: (
                        -len(
                            " ".join(
                                (item.command or "").lower().split()
                            )
                        ),
                        int(item.id or 0),
                    ),
                )
                if normalized_command_text
                == normalize_buyer_command(command.command)
                or normalized_command_text.startswith(
                    normalize_buyer_command(command.command) + " "
                )
            ),
            None,
        )
        if (
            matched_command is not None
            and normalize_buyer_command(matched_command.command)
            == status_command
        ):
            matched_command = None

        active_rules = (
            session.query(AutoResponderRule)
            .filter_by(account_id=account_id, is_active=True)
            .all()
            if settings.auto_responder_enabled
            else []
        )
        matching_rules = []
        for rule in active_rules:
            matching_lengths = [
                len(keyword)
                for keyword in (
                    item.strip().lower()
                    for item in rule.keywords.replace("\n", ",").split(",")
                )
                if keyword and keyword in normalized_text
            ]
            if matching_lengths:
                matching_rules.append(
                    (-max(matching_lengths), int(rule.id or 0), rule)
                )
        matching_rules.sort(key=lambda item: (item[0], item[1]))
        matched_rule = matching_rules[0][2] if matching_rules else None

        assistant = plugin_events.assistant_chat(session, account_id)
        has_priority_response = bool(
            matched_command
            or matched_rule
            or (
                settings.status_enabled
                and normalized_command_text == status_command
            )
            or (assistant and assistant.enabled)
        )

        command_will_handle = bool(
            matched_command is not None
            or (
                settings.status_enabled
                and normalized_command_text == status_command
            )
        )
        assistant_answers = bool(assistant and assistant.enabled and assistant.answers and text and text.strip())
        assistant_quiet = bool(assistant and assistant_answers and assistant.quiet)
        if not command_will_handle and not assistant_quiet:
            _send_new_message_notification()

        if (
            not has_priority_response
            and not is_offline_period
            and settings.welcome_message_enabled
            and (
                settings.welcome_message_template
                or settings.welcome_message_image_id
            )
        ):
            buyer_name = event.chat_name.strip()
            cooldown_hours = _calculate_delay(
                getattr(settings, "welcome_cooldown_hours", 0) or 0,
                getattr(settings, "welcome_cooldown_hours_max", None),
            )
            already_greeted_by_name = _buyer_was_greeted(
                account_id,
                buyer_name,
                cooldown_hours,
            )
            if already_greeted_by_name:
                _welcome_should_send = False
            elif cooldown_hours > 0:
                _welcome_should_send = _check_cooldown(
                    account_id,
                    event.chat_id,
                    "welcome",
                    cooldown_hours,
                    session,
                    buyer_name=buyer_name,
                )
            else:
                _welcome_should_send = is_new_chat
            if _welcome_should_send and not _claim_buyer_greeting(
                account_id,
                buyer_name,
                cooldown_hours,
            ):
                _welcome_should_send = False
            if _welcome_should_send:
                if cooldown_hours <= 0:
                    _mark_chat_greeted(account_id, event.chat_id)
                template = settings.welcome_message_template
                message = _apply_template_vars(template, {
                    "username": event.chat_name,
                    "message_text": text,
                    "chat_id": str(event.chat_id),
                    "chat_name": event.chat_name,
                }, fp_account, tz_offset=getattr(settings, "timezone_offset", 3.0))

                status_message = _build_welcome_status_message(
                    settings,
                    session,
                    account_id,
                )

                delay = _calculate_delay(
                    settings.welcome_message_delay,
                    getattr(settings, "welcome_message_delay_max", None),
                )
                try:
                    if message and message.strip():
                        _send_template_message(fp_account, event.chat_id, message, delay)
                    if settings.welcome_message_image_id:
                        if delay > 0 and not (message and message.strip()):
                            time.sleep(delay)
                        fp_account.send_image(event.chat_id, settings.welcome_message_image_id)
                    logger.info(f"[{account_id}] Приветствие для {event.chat_name}")
                    msg_log = MessageLog(
                        account_id=account_id,
                        chat_id=str(event.chat_id),
                        chat_name=event.chat_name,
                        direction="sent",
                        message_type="welcome",
                    )
                    session.add(msg_log)

                except Exception as e:
                    logger.error(f"[{account_id}] Ошибка отправки приветствия {event.chat_name}: {e}")
                else:
                    if status_message:
                        try:
                            fp_account.send_message(
                                event.chat_id,
                                status_message,
                                is_bot=True,
                            )
                            logger.info(
                                f"[{account_id}] Статус после приветствия для "
                                f"{event.chat_name}"
                            )
                        except Exception as e:
                            logger.error(
                                f"[{account_id}] Ошибка отправки статуса после приветствия "
                                f"{event.chat_name}: {e}"
                            )
        else:
            _mark_chat_greeted(account_id, event.chat_id)

        _offline_cooldown = _calculate_delay(
            getattr(settings, "offline_cooldown_hours", 0) or 0,
            getattr(settings, "offline_cooldown_hours_max", None),
        )
        if (
            is_offline_period
            and not has_priority_response
            and _check_cooldown(
                account_id,
                event.chat_id,
                "offline",
                _offline_cooldown,
                session,
            )
        ):
            template = settings.offline_message_template
            message = _apply_template_vars(
                template,
                _offline_template_vars(settings, event, text),
                fp_account,
                tz_offset=getattr(settings, "timezone_offset", 3.0),
            )
            delay = _calculate_delay(
                getattr(settings, "offline_delay", 0) or 0,
                getattr(settings, "offline_delay_max", None),
            )
            try:
                if message and message.strip():
                    _send_template_message(fp_account, event.chat_id, message, delay)
                if settings.offline_message_image_id:
                    if delay > 0 and not (message and message.strip()):
                        time.sleep(delay)
                    fp_account.send_image(event.chat_id, settings.offline_message_image_id)
                logger.info(f"[{account_id}] Оффлайн-сообщение для {event.chat_name}")
                msg_log = MessageLog(
                    account_id=account_id,
                    chat_id=str(event.chat_id),
                    chat_name=event.chat_name,
                    direction="sent",
                    message_type="offline",
                )
                session.add(msg_log)
            except Exception as e:
                logger.error(f"[{account_id}] Ошибка отправки оффлайн-сообщения {event.chat_name}: {e}")

        if is_offline_period and not has_priority_response:
            return

        if matched_command is not None:
            cmd_text = " ".join(
                (matched_command.command or "").lower().split()
            )
            for cmd in (matched_command,):
                if cmd is matched_command:
                    response = _apply_template_vars(cmd.response_text, {
                        "username": event.chat_name,
                        "message_text": text,
                        "chat_id": str(event.chat_id),
                        "chat_name": event.chat_name,
                    }, fp_account, tz_offset=getattr(settings, "timezone_offset", 3.0))
                    cmd_delay = _calculate_delay(
                        cmd.response_delay or 0,
                        getattr(cmd, "response_delay_max", None),
                    )
                    try:
                        if response and response.strip():
                            _send_template_message(fp_account, event.chat_id, response, cmd_delay)
                        if cmd.image_id:
                            if cmd_delay > 0 and not (response and response.strip()):
                                time.sleep(cmd_delay)
                            fp_account.send_image(event.chat_id, cmd.image_id)
                        logger.info(f"[{account_id}] Команда {cmd_text} для {event.chat_name}")
                        msg_log = MessageLog(
                            account_id=account_id,
                            chat_id=str(event.chat_id),
                            chat_name=event.chat_name,
                            direction="sent",
                            message_type="command",
                        )
                        session.add(msg_log)
                    except Exception as e:
                        logger.error(f"[{account_id}] Ошибка отправки команды {cmd_text}: {e}")

                    if cmd.notify_on_use:
                        if cmd.notify_text:
                            notify_msg = _apply_template_vars(
                                cmd.notify_text,
                                {
                                    "username": event.chat_name,
                                    "command": cmd_text,
                                    "message_text": text,
                                    "chat_id": str(event.chat_id),
                                    "chat_name": event.chat_name,
                                },
                                fp_account,
                                tz_offset=getattr(settings, "timezone_offset", 3.0),
                            )
                        else:
                            notify_msg = (
                                f"📝 <b>Команда использована</b>\n\n"
                                f"Команда: <code>{html.escape(cmd_text)}</code>\n"
                                f"Покупатель: {event.chat_name}"
                            )
                        send_notification(
                            bot, user_id, account_id, "command_used",
                            notify_msg,
                            f"📝 {cmd_text} от {event.chat_name}",
                        )

                    return

        if settings.status_enabled and normalized_command_text == status_command:
            from database.models import WorkerState

            state = session.query(WorkerState).filter_by(account_id=account_id).first()

            status_lines = []
            status_lines.append("🚦 Статус продавца\n")

            current_status = resolve_status_text(settings)
            if current_status:
                status_lines.append(f"📌 {current_status}")

                status_changed_at = latest_status_change_at(settings)
                if status_changed_at:
                    time_diff = _seconds_since(status_changed_at)
                    time_ago = _format_time_diff(time_diff)
                    status_lines.append(f"├ Установлен: {time_ago} назад")

                if state and state.last_manual_action_at:
                    action_diff = _seconds_since(state.last_manual_action_at)
                    action_ago = _format_time_diff(action_diff)
                    status_lines.append(f"└ Последнее действие: {action_ago} назад")
                else:
                    status_lines.append(f"└ Последнее действие: нет данных")
            else:
                status_lines.append("📌 Статус не установлен")

            status_message = "\n".join(status_lines)

            try:
                fp_account.send_message(event.chat_id, status_message, is_bot=True)
                logger.info(f"[{account_id}] Статус отправлен для {event.chat_name}")
                msg_log = MessageLog(
                    account_id=account_id,
                    chat_id=str(event.chat_id),
                    chat_name=event.chat_name,
                    direction="sent",
                    message_type="command",
                )
                session.add(msg_log)
            except Exception as e:
                logger.error(f"[{account_id}] Ошибка отправки статуса {event.chat_name}: {e}")

            return

        if assistant_answers:
            threading.Thread(
                target=plugin_events.assistant_answer,
                args=(account_id, user_id, fp_account,
                      event.chat_id, event.chat_name, text, event.author_id, bot),
                kwargs={"notify_buyer": _send_new_message_notification if assistant_quiet else None},
                daemon=True,
                name=f"gpt-{account_id}-{event.chat_id}",
            ).start()
            return

        if matched_rule is not None:
            text_lower = normalized_text

            for rule in (matched_rule,):
                keywords = [k.strip().lower() for k in rule.keywords.replace("\n", ",").split(",") if k.strip()]

                if any(kw in text_lower for kw in keywords):
                    response = _apply_template_vars(rule.response_text, {
                        "username": event.chat_name,
                        "message_text": text,
                        "chat_id": str(event.chat_id),
                        "chat_name": event.chat_name,
                    }, fp_account, tz_offset=getattr(settings, "timezone_offset", 3.0))
                    rule_delay = _calculate_delay(
                        rule.response_delay or 0,
                        getattr(rule, "response_delay_max", None),
                    )
                    try:
                        if response and response.strip():
                            _send_template_message(fp_account, event.chat_id, response, rule_delay)
                        if rule.image_id:
                            if rule_delay > 0 and not (response and response.strip()):
                                time.sleep(rule_delay)
                            fp_account.send_image(event.chat_id, rule.image_id)
                        logger.info(f"[{account_id}] Автоответ для {event.chat_name} (правило {rule.id})")
                        msg_log = MessageLog(
                            account_id=account_id,
                            chat_id=str(event.chat_id),
                            chat_name=event.chat_name,
                            direction="sent",
                            message_type="auto_reply",
                        )
                        session.add(msg_log)
                    except Exception as e:
                        logger.error(f"[{account_id}] Ошибка отправки автоответа {event.chat_name}: {e}")
                    return


def handle_order_status_changed(
    bot, account_id: int, user_id: int, fp_account: Account, event: OrderStatusChangedEvent, skip_auto_responses: bool = False
):
    logger.info(f"[{account_id}] Заказ #{event.order_id}: {event.old_status} → {event.new_status}")

    with get_session_sync() as session:
        _settings_tz = session.query(AccountSettings).filter_by(account_id=account_id).first()
        now = _now_for_settings(_settings_tz)
        date_str = now.strftime('%d.%m.%Y')
        time_str = now.strftime('%H:%M')

        chat_id = None
        try:
            order_details = fp_account.get_order_details(event.order_id)
            chat_id = order_details.get("chat_id")
        except Exception as e:
            logger.debug(f"[{account_id}] Не удалось получить chat_id для заказа #{event.order_id}: {e}")

        if event.new_status == "closed":
            order_log = session.query(OrderLog).filter_by(
                account_id=account_id,
                order_id=event.order_id
            ).first()
            if order_log:
                order_log.status = "confirmed"
                order_log.confirmed_at = now
            else:
                order_log = OrderLog(
                    account_id=account_id,
                    order_id=event.order_id,
                    lot_name=event.lot_name,
                    buyer=event.buyer,
                    amount=event.price,
                    commission=0.0,
                    status="confirmed",
                    confirmed_at=now,
                )
                session.add(order_log)

            first_confirmation = False
            try:
                existing = session.query(ConfirmedOrder).filter_by(order_id=event.order_id).first()
                if not existing:
                    confirmed_order = ConfirmedOrder(
                        account_id=account_id,
                        order_id=event.order_id,
                        confirmed_at=datetime.fromtimestamp(time.time()),
                        amount=event.price,
                        currency="₽",
                    )
                    session.add(confirmed_order)
                    logger.debug(f"[{account_id}] Заказ #{event.order_id} сохранён для расчёта доступных средств")
                    first_confirmation = True
                # Отметка сохраняется до ответа покупателю, чтобы повторное событие не отправило его снова.
                session.commit()
            except IntegrityError:
                session.rollback()
                first_confirmation = False
            except Exception as e:
                session.rollback()
                first_confirmation = False
                logger.error(f"[{account_id}] Ошибка сохранения подтверждённого заказа в БД: {e}")

            if not skip_auto_responses and chat_id and first_confirmation:
                settings_obj = session.query(AccountSettings).filter_by(account_id=account_id).first()
                if settings_obj and settings_obj.confirmation_chat_message_enabled and (settings_obj.confirmation_chat_message_template or settings_obj.confirmation_chat_message_image_id):
                    template = settings_obj.confirmation_chat_message_template
                    message = _apply_template_vars(template, {
                        "username": event.buyer,
                        "order_id": event.order_id,
                        "order_title": event.lot_name,
                        "amount": str(event.price),
                        "chat_id": str(chat_id),
                        "chat_name": event.buyer,
                    }, fp_account, tz_offset=getattr(settings_obj, "timezone_offset", 3.0))
                    delay = _calculate_delay(
                        settings_obj.confirmation_chat_message_delay,
                        settings_obj.confirmation_chat_message_delay_max
                    )
                    try:
                        if message and message.strip():
                            _send_template_message(
                                fp_account, chat_id, message, delay,
                                reliable_account_id=account_id,
                                delivery_key_prefix=f"order-confirmed:{event.order_id}",
                            )
                        if settings_obj.confirmation_chat_message_image_id:
                            if delay > 0 and not (message and message.strip()):
                                time.sleep(delay)
                            fp_account.send_image(chat_id, settings_obj.confirmation_chat_message_image_id)
                        logger.info(f"[{account_id}] Автоответ на подтверждение отправлен в чат {event.buyer}")
                        msg_log = MessageLog(
                            account_id=account_id,
                            chat_id=str(chat_id),
                            chat_name=event.buyer,
                            direction="sent",
                            message_type="auto_reply",
                        )
                        session.add(msg_log)
                    except Exception as e:
                        logger.error(f"[{account_id}] Ошибка отправки автоответа на подтверждение в чат {event.buyer}: {e}")

            if not skip_auto_responses and first_confirmation:
                text_detailed, kb_detailed = format_order_confirmed_notification(
                    account_name=fp_account.username,
                    order_id=event.order_id,
                    lot_name=event.lot_name,
                    lot_id=None,
                    buyer=event.buyer,
                    price=event.price,
                    date_str=date_str,
                    time_str=time_str,
                    chat_id=chat_id,
                    is_brief=False,
                    user_id=user_id,
                )

                text_brief, kb_brief = format_order_confirmed_notification(
                    account_name=fp_account.username,
                    order_id=event.order_id,
                    lot_name=event.lot_name,
                    lot_id=None,
                    buyer=event.buyer,
                    price=event.price,
                    date_str=date_str,
                    time_str=time_str,
                    chat_id=chat_id,
                    is_brief=True,
                    user_id=user_id,
                )

                send_notification(
                    bot, user_id, account_id, "order_confirmed",
                    text_detailed,
                    text_brief,
                    kb_detailed,
                    kb_brief,
                )
            elif skip_auto_responses:
                logger.debug(f"[{account_id}] Пропуск уведомления о подтверждении заказа #{event.order_id} (начальная синхронизация)")

        elif event.new_status == "refunded":
            try:
                session.query(ConfirmedOrder).filter_by(order_id=event.order_id).delete()
                logger.debug(f"[{account_id}] Заказ #{event.order_id} удалён из подтверждённых (возврат)")
            except Exception as e:
                logger.error(f"[{account_id}] Ошибка удаления подтверждённого заказа из БД при возврате: {e}")

            order_log = session.query(OrderLog).filter_by(
                account_id=account_id,
                order_id=event.order_id
            ).first()
            if order_log:
                order_log.status = "refunded"
                order_log.refunded_at = now
            else:
                order_log = OrderLog(
                    account_id=account_id,
                    order_id=event.order_id,
                    lot_name=event.lot_name,
                    buyer=event.buyer,
                    amount=event.price,
                    commission=0.0,
                    status="refunded",
                    refunded_at=now,
                )
                session.add(order_log)

            plugin_refund = plugin_events.refund(RefundedOrder(
                bot=bot,
                account_id=account_id,
                user_id=user_id,
                fp_account=fp_account,
                event=event,
                chat_id=chat_id,
                date_str=date_str,
                time_str=time_str,
                session=session,
                quiet=skip_auto_responses,
            ))

            auto_refunded = _is_auto_refund(session, account_id, event.order_id)
            if not skip_auto_responses and not plugin_refund and not auto_refunded:
                text_detailed, kb_detailed = format_refund_notification(
                    account_name=fp_account.username,
                    order_id=event.order_id,
                    lot_name=event.lot_name,
                    lot_id=None,
                    buyer=event.buyer,
                    price=event.price,
                    date_str=date_str,
                    time_str=time_str,
                    chat_id=chat_id,
                    is_brief=False,
                    user_id=user_id,
                )

                text_brief, kb_brief = format_refund_notification(
                    account_name=fp_account.username,
                    order_id=event.order_id,
                    lot_name=event.lot_name,
                    lot_id=None,
                    buyer=event.buyer,
                    price=event.price,
                    date_str=date_str,
                    time_str=time_str,
                    chat_id=chat_id,
                    is_brief=True,
                    user_id=user_id,
                )

                send_notification(
                    bot, user_id, account_id, "refund",
                    text_detailed,
                    text_brief,
                    kb_detailed,
                    kb_brief,
                )
            elif skip_auto_responses:
                logger.debug(f"[{account_id}] Пропуск уведомления о возврате заказа #{event.order_id} (начальная синхронизация)")
            else:
                logger.debug(
                    "[%s] Общее уведомление о возврате #%s не нужно: о нём сообщил плагин или автовозврат",
                    account_id,
                    event.order_id,
                )

    if event.new_status == "closed" and not skip_auto_responses:
        _trigger_balance_check(bot, account_id, user_id, fp_account)


_REVIEW_DETAILS_PENDING = "details_pending"
_REVIEW_DETAILS_RETRY_MAX_AGE = timedelta(days=1)
_REVIEW_RESPONSE_RETRY = "retry"
_REVIEW_RESPONSE_RETRYING = "retrying"
_REVIEW_RESPONSE_RETRY_STATUSES = {
    "unknown",
    _REVIEW_RESPONSE_RETRY,
    _REVIEW_RESPONSE_RETRYING,
}


def _queue_feedback_details_retry(session, account_id: int, event: NewFeedbackEvent, error: Exception) -> bool:
    review_log = session.query(ReviewLog).filter_by(
        account_id=account_id,
        order_id=event.order_id,
    ).first()
    if review_log and review_log.status in {
        "pending",
        "success",
        "unknown",
        _REVIEW_RESPONSE_RETRY,
        _REVIEW_RESPONSE_RETRYING,
    }:
        return False

    if review_log is None:
        review_log = ReviewLog(
            account_id=account_id,
            order_id=event.order_id,
            buyer=event.buyer,
            stars=0,
        )
    else:
        review_log.buyer = event.buyer

    review_log.status = _REVIEW_DETAILS_PENDING
    review_log.response_text = None
    review_log.error_message = str(error)[:2000]
    session.add(review_log)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return False
    return True


def _retry_pending_review_responses(
    account_id: int,
    fp_account: Account,
    limit: int,
) -> int:
    cutoff = datetime.now(timezone.utc) - _REVIEW_DETAILS_RETRY_MAX_AGE
    with get_session_sync() as session:
        rows = (
            session.query(ReviewLog.id)
            .filter(
                ReviewLog.account_id == account_id,
                ReviewLog.status.in_(_REVIEW_RESPONSE_RETRY_STATUSES),
                ReviewLog.response_text.isnot(None),
                ReviewLog.created_at >= cutoff,
            )
            .order_by(ReviewLog.created_at.asc(), ReviewLog.id.asc())
            .limit(max(1, int(limit)))
            .all()
        )
        row_ids = [row[0] for row in rows]

    processed = 0
    for row_id in row_ids:
        with get_session_sync() as session:
            row = session.get(ReviewLog, row_id)
            if (
                row is None
                or row.status not in _REVIEW_RESPONSE_RETRY_STATUSES
                or not row.response_text
            ):
                continue
            row.status = _REVIEW_RESPONSE_RETRYING
            row.error_message = None
            order_id = row.order_id
            response_text = row.response_text
            session.commit()

        try:
            order_details = fp_account.get_order_details(order_id)
            if order_details.get("review_reply"):
                final_status = "success"
                final_error = None
                logger.info(
                    "[%s] Ответ на отзыв заказа #%s уже есть на FunPay",
                    account_id,
                    order_id,
                )
            else:
                fp_account.send_review(order_id, response_text)
                final_status = "success"
                final_error = None
                logger.info(
                    "[%s] Повторный ответ на отзыв заказа #%s отправлен",
                    account_id,
                    order_id,
                )
        except Exception as error:
            final_status = _REVIEW_RESPONSE_RETRY
            final_error = str(error)[:2000]
            logger.warning(
                "[%s] Повтор ответа на отзыв #%s пока не выполнен: %s",
                account_id,
                order_id,
                error,
            )

        with get_session_sync() as session:
            row = session.get(ReviewLog, row_id)
            if row is not None:
                row.status = final_status
                row.error_message = final_error
                if final_status == "success" and row.replied_at is None:
                    row.replied_at = datetime.now(timezone.utc)
                session.add(row)
                session.commit()
        processed += 1
    return processed


def retry_pending_feedback_details(
    bot,
    account_id: int,
    user_id: int,
    fp_account: Account,
    limit: int = 5,
) -> int:
    response_retries = _retry_pending_review_responses(
        account_id,
        fp_account,
        limit,
    )
    cutoff = datetime.now(timezone.utc) - _REVIEW_DETAILS_RETRY_MAX_AGE
    pending_events: list[NewFeedbackEvent] = []

    with get_session_sync() as session:
        rows = (
            session.query(ReviewLog)
            .filter(
                ReviewLog.account_id == account_id,
                ReviewLog.status == _REVIEW_DETAILS_PENDING,
                ReviewLog.created_at >= cutoff,
            )
            .order_by(ReviewLog.created_at.asc(), ReviewLog.id.asc())
            .limit(max(1, int(limit)))
            .all()
        )
        for row in rows:
            chat = (
                session.query(ChatLog.chat_id)
                .filter_by(account_id=account_id, chat_name=row.buyer)
                .order_by(ChatLog.id.desc())
                .first()
            )
            raw_chat_id = chat[0] if chat else 0
            chat_id = int(raw_chat_id) if str(raw_chat_id).isdigit() else raw_chat_id
            pending_events.append(NewFeedbackEvent(
                chat_id=chat_id,
                order_id=row.order_id,
                buyer=row.buyer,
            ))

    for pending_event in pending_events:
        handle_new_feedback(
            bot,
            account_id,
            user_id,
            fp_account,
            pending_event,
            skip_auto_responses=False,
        )
    return response_retries + len(pending_events)


def handle_new_feedback(
    bot, account_id: int, user_id: int, fp_account: Account, event: NewFeedbackEvent, skip_auto_responses: bool = False
):
    logger.info(f"[{account_id}] Новый отзыв от {event.buyer} к заказу #{event.order_id}")

    if event.buyer and event.buyer == fp_account.username:
        logger.info(f"[{account_id}] Отзыв к заказу #{event.order_id} оставил сам аккаунт, пропускаем")
        return

    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        if not settings:
            return

        try:
            order_details = fp_account.get_order_details(event.order_id)
            logger.info(f"[{account_id}] Детали заказа #{event.order_id}: review_stars={order_details.get('review_stars')}")
        except Exception as e:
            logger.warning(f"[{account_id}] Не удалось получить детали заказа #{event.order_id}: {e}")
            if not skip_auto_responses:
                _queue_feedback_details_retry(session, account_id, event, e)
            return

        stars = order_details.get("review_stars")
        review_text = order_details.get("review_text", "")
        lot_name = order_details.get("lot_name", "")
        chat_id = order_details.get("chat_id") or getattr(event, "chat_id", None)
        price = order_details.get("price")
        if price is None:
            price = order_details.get("seller_amount", 0)

        logger.info(f"[{account_id}] Заказ #{event.order_id}: lot_name={repr(lot_name)}")

        auto_response_text = None
        existing_review_response = session.query(ReviewLog).filter_by(
            account_id=account_id,
            order_id=event.order_id,
        ).first()
        response_states = {
            "pending",
            "success",
            "unknown",
            "deleted",
            _REVIEW_RESPONSE_RETRY,
            _REVIEW_RESPONSE_RETRYING,
        }
        ai_wanted = not skip_auto_responses and plugin_events.assistant_wants_review(account_id, user_id, stars)
        ai_notified = False
        if existing_review_response is None:
            existing_review_response = ReviewLog(
                account_id=account_id,
                order_id=event.order_id,
                buyer=event.buyer,
                stars=int(stars or 0),
                status="received",
            )
            session.add(existing_review_response)
        else:
            existing_review_response.buyer = event.buyer
            existing_review_response.stars = int(stars or 0)
            if existing_review_response.status not in response_states:
                existing_review_response.status = "received"
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            existing_review_response = session.query(ReviewLog).filter_by(
                account_id=account_id,
                order_id=event.order_id,
            ).first()
        if (
            existing_review_response
            and existing_review_response.status
            in response_states
        ):
            logger.info(
                "[%s] Ответ на отзыв для заказа #%s уже был отправлен",
                account_id,
                event.order_id,
            )
        elif not skip_auto_responses and (settings.review_response_enabled or ai_wanted):
            if not stars:
                logger.info(f"[{account_id}] Заказ #{event.order_id}: рейтинг отзыва не найден, пропускаем автоответ")
            elif order_details.get("review_reply"):
                logger.info(f"[{account_id}] Заказ #{event.order_id}: ответ на отзыв уже есть, пропускаем")
            else:
                response_text = None
                ai_cost = None
                review_log = None
                template_id = "general"
                if ai_wanted:
                    ai_reply = plugin_events.assistant_review_reply(
                        account_id, user_id, fp_account, order_details, int(stars), bot=bot)
                    if ai_reply:
                        response_text, ai_cost = ai_reply
                        template_id = "autogpt"
                if response_text is None and settings.review_response_enabled:
                    templates = session.query(ReviewResponseTemplate).filter_by(
                        account_id=account_id, stars=stars, is_active=True
                    ).all()

                    if (
                        templates
                        or settings.review_response_template
                        or DEFAULT_REVIEW_RESPONSE_TEMPLATE
                    ):
                        template = random.choice(templates) if templates else None
                        template_id = template.id if template else "general"
                        template_text = (
                            template.template_text
                            if template
                            else (
                                settings.review_response_template
                                or DEFAULT_REVIEW_RESPONSE_TEMPLATE
                            )
                        )

                        logger.debug(
                            "[%s] Шаблон отзыва (template_id=%s): %r",
                            account_id,
                            template_id,
                            template_text,
                        )

                        response_text = _apply_template_vars(template_text, {
                            "username": event.buyer,
                            "order_id": event.order_id,
                            "order_title": lot_name,
                            "amount": str(price),
                            "stars": str(stars),
                            "message_text": review_text,
                            "chat_id": str(chat_id or ""),
                            "chat_name": event.buyer,
                        }, fp_account, tz_offset=getattr(settings, "timezone_offset", 3.0))

                        logger.debug(f"[{account_id}] После подстановки переменных: {repr(response_text)}")

                        if len(response_text) > 999:
                            response_text = response_text[:999]
                            for char in (".", "!", "\n"):
                                idx = response_text.rfind(char)
                                if idx > 0:
                                    response_text = response_text[:idx + 1]
                                    break

                if response_text is not None:
                    response_text = response_text.strip()
                    if existing_review_response is not None:
                        try:
                            session.refresh(existing_review_response)
                        except Exception:
                            logger.debug("[%s] review log refresh failed", account_id, exc_info=True)
                    if not response_text:
                        logger.warning(
                            "[%s] Шаблон ответа на отзыв пустой "
                            "(template_id=%s), пропускаем",
                            account_id,
                            template_id,
                        )
                    elif existing_review_response is not None and existing_review_response.status in response_states:
                        logger.info("[%s] Ответ на отзыв #%s уже отправлен другим воркером", account_id, event.order_id)
                        response_text = None
                    else:
                        review_log = existing_review_response or ReviewLog(
                            account_id=account_id,
                            order_id=event.order_id,
                            buyer=event.buyer,
                            stars=stars,
                        )
                        review_log.buyer = event.buyer
                        review_log.stars = int(stars)
                        review_log.status = "pending"
                        review_log.response_text = response_text
                        review_log.error_message = None
                        review_log.by_ai = ai_cost is not None
                        review_log.ai_cost_usd = ai_cost
                        review_log.review_text = (review_text or None) and str(review_text)[:4000]
                        review_log.lot_name = (lot_name or None) and str(lot_name)[:500]
                        review_log.amount_text = amount_text(order_details)
                        review_log.order_date = order_date(order_details)
                        session.add(review_log)
                        try:
                            # Отметка должна быть видна до запроса к FunPay.
                            session.commit()
                        except IntegrityError:
                            session.rollback()
                            logger.info(
                                "[%s] Ответ на отзыв для заказа #%s "
                                "уже обрабатывается другим воркером",
                                account_id,
                                event.order_id,
                            )
                            review_log = None

                    if response_text and review_log is not None:
                        if ai_cost is not None:
                            delay = plugin_events.assistant_review_delay(account_id, user_id)
                        else:
                            delay = _calculate_delay(settings.review_response_delay, settings.review_response_delay_max)
                        if delay > 0:
                            time.sleep(delay)

                        try:
                            fp_account.send_review(event.order_id, response_text)
                            logger.info(f"[{account_id}] Ответ на отзыв заказа #{event.order_id} ({stars}★)")
                            auto_response_text = response_text

                            review_log.status = "success"
                            review_log.replied_at = datetime.now(timezone.utc)
                            review_log.error_message = None
                            session.add(review_log)
                            session.commit()
                            if ai_cost is not None:
                                ai_notified = plugin_events.assistant_review_sent(
                                    bot, user_id, account_id, str(event.order_id),
                                    getattr(fp_account, "username", None),
                                )
                        except Exception as e:
                            logger.error(f"[{account_id}] Ошибка ответа на отзыв #{event.order_id}: {e}")

                            review_log.status = _REVIEW_RESPONSE_RETRY
                            review_log.error_message = str(e)[:2000]
                            session.add(review_log)
                            session.commit()
                            if ai_cost is not None:
                                plugin_events.assistant_review_failed(
                                    bot, user_id, account_id, buyer=event.buyer, order_id=str(event.order_id))

        if not skip_auto_responses and settings.review_chat_message_enabled and chat_id:
            _rcm_template = None
            _rcm_image_id = None
            if stars:
                from database.models import ReviewChatMessageTemplate
                _star_tpl = session.query(ReviewChatMessageTemplate).filter_by(
                    account_id=account_id, stars=stars, is_active=True
                ).first()
                if _star_tpl:
                    _rcm_template = _star_tpl.template_text
                    _rcm_image_id = _star_tpl.image_id

            if not _rcm_template and not _rcm_image_id:
                _rcm_template = settings.review_chat_message_template
                _rcm_image_id = settings.review_chat_message_image_id

            if _rcm_template or _rcm_image_id:
                message = _apply_template_vars(_rcm_template, {
                    "username": event.buyer,
                    "order_id": event.order_id,
                    "order_title": lot_name,
                    "amount": str(price),
                    "stars": str(stars or 0),
                    "message_text": review_text,
                    "chat_id": str(chat_id),
                    "chat_name": event.buyer,
                }, fp_account, tz_offset=getattr(settings, "timezone_offset", 3.0)) if _rcm_template else None
                delay = _calculate_delay(
                    settings.review_chat_message_delay,
                    settings.review_chat_message_delay_max
                )
                try:
                    if message and message.strip():
                        _send_template_message(
                            fp_account,
                            chat_id,
                            message,
                            delay,
                            reliable_account_id=account_id,
                            delivery_key_prefix=f"review_chat:{event.order_id}",
                            session_factory=get_session_sync,
                        )
                    if _rcm_image_id:
                        if delay > 0 and not (message and message.strip()):
                            time.sleep(delay)
                        fp_account.send_image(chat_id, _rcm_image_id)
                    logger.info(f"[{account_id}] Автоответ на отзыв ({stars}★) отправлен в чат {event.buyer}")
                    msg_log = MessageLog(
                        account_id=account_id,
                        chat_id=str(chat_id),
                        chat_name=event.buyer,
                        direction="sent",
                        message_type="auto_reply",
                    )
                    session.add(msg_log)
                except Exception as e:
                    logger.error(f"[{account_id}] Ошибка отправки автоответа на отзыв в чат {event.buyer}: {e}")

        if not skip_auto_responses and stars and settings.auto_refund_enabled:
            _handle_auto_refund(
                bot, account_id, user_id, fp_account, settings,
                event, stars, order_details, chat_id, session,
            )

        if not skip_auto_responses:
            plugin_events.review(Review(
                bot=bot, account_id=account_id, user_id=user_id, fp_account=fp_account, event=event,
                stars=stars, chat_id=chat_id,
            ))

        if not skip_auto_responses and not ai_notified:
            now = _now_for_settings(settings)
            date_str = now.strftime('%d.%m.%Y')
            time_str = now.strftime('%H:%M')

            text_detailed, kb_detailed = format_review_notification(
                account_name=fp_account.username,
                order_id=event.order_id,
                lot_name=lot_name,
                lot_id=None,
                buyer=event.buyer,
                stars=stars or 0,
                review_text=review_text,
                auto_response=auto_response_text,
                date_str=date_str,
                time_str=time_str,
                chat_id=chat_id,
                is_brief=False,
                user_id=user_id,
            )

            text_brief, kb_brief = format_review_notification(
                account_name=fp_account.username,
                order_id=event.order_id,
                lot_name=lot_name,
                lot_id=None,
                buyer=event.buyer,
                stars=stars or 0,
                review_text=review_text,
                auto_response=auto_response_text,
                date_str=date_str,
                time_str=time_str,
                chat_id=chat_id,
                is_brief=True,
                user_id=user_id,
            )

            send_notification(
                bot, user_id, account_id, "review",
                text_detailed,
                text_brief,
                kb_detailed,
                kb_brief,
            )
        else:
            logger.debug(f"[{account_id}] Пропуск уведомления о отзыве к заказу #{event.order_id} (начальная синхронизация)")

        if (
            existing_review_response
            and existing_review_response.status == _REVIEW_DETAILS_PENDING
        ):
            existing_review_response.stars = int(stars or 0)
            existing_review_response.status = "observed"
            existing_review_response.error_message = None
            session.add(existing_review_response)
            session.commit()


def _calculate_delay(base_delay: int, max_delay: int | None) -> int:
    base = base_delay if isinstance(base_delay, int) else 0
    maximum = max_delay if isinstance(max_delay, int) else None
    if maximum is not None and maximum > base:
        return random.randint(base, maximum)
    return base


def _is_in_offline_period(settings) -> bool:
    start_str = getattr(settings, "offline_time_start", "23:00") or "23:00"
    end_str = getattr(settings, "offline_time_end", "08:00") or "08:00"

    now = _now_for_settings(settings)
    current = now.hour * 60 + now.minute

    try:
        sh, sm = map(int, start_str.split(":"))
        eh, em = map(int, end_str.split(":"))
    except (ValueError, AttributeError):
        return False

    start = sh * 60 + sm
    end = eh * 60 + em

    if start <= end:
        return start <= current < end
    else:
        return current >= start or current < end


def _find_chat_id_for_buyer(fp_account: Account, buyer_name: str) -> int | None:
    try:
        data = fp_account.get_runner_updates(
            last_msg_event_tag="0",
            last_order_event_tag="0",
        )
        from bs4 import BeautifulSoup
        for obj in data.get("objects", []):
            if obj.get("type") == "chat_bookmarks":
                html = obj.get("data", {}).get("html", "")
                parser = BeautifulSoup(html, "lxml")
                chats = parser.find_all("a", {"class": "contact-item"})
                for chat in chats:
                    name_el = chat.find("div", {"class": "media-user-name"})
                    if name_el and name_el.text.strip() == buyer_name:
                        return int(chat["data-id"])
    except Exception as e:
        logger.debug(f"Ошибка поиска чата для {buyer_name}: {e}")
    return None


def _escape_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _is_auto_refund(session, account_id: int, order_id: str) -> bool:
    from database.models import AutoRefundLog, PendingAutoRefund

    if session.query(AutoRefundLog.id).filter_by(
        account_id=account_id, order_id=order_id, refund_status="success",
    ).first():
        return True
    # Воркер сохраняет итог после запроса к FunPay, событие может прийти раньше.
    return session.query(PendingAutoRefund.id).filter(
        PendingAutoRefund.account_id == account_id,
        PendingAutoRefund.order_id == order_id,
        PendingAutoRefund.status == "pending",
        PendingAutoRefund.scheduled_at <= datetime.now(timezone.utc),
    ).first() is not None


def _handle_auto_refund(bot, account_id, user_id, fp_account, settings, event, stars, order_details, chat_id, session):
    from database.models import PendingAutoRefund, AutoRefundLog
    from workers.notification_formatter import format_auto_refund_notification
    from workers.notification_sender import send_notification

    if stars > settings.auto_refund_stars_threshold:
        logger.debug(f"[{account_id}] Auto-refund skip: {stars}★ > threshold {settings.auto_refund_stars_threshold}★")
        return

    price = order_details.get("price", 0)
    if settings.auto_refund_max_amount > 0 and price > settings.auto_refund_max_amount:
        logger.info(f"[{account_id}] Auto-refund skip: amount {price} > max {settings.auto_refund_max_amount}")
        return

    order_status = order_details.get("status", "")
    if order_status == "refunded":
        logger.info(f"[{account_id}] Auto-refund skip: order #{event.order_id} already refunded")
        return

    existing = session.query(PendingAutoRefund).filter_by(
        account_id=account_id,
        order_id=event.order_id,
    ).filter(
        PendingAutoRefund.status.in_(["pending", "completed", "unknown"])
    ).first()
    if existing:
        logger.info(f"[{account_id}] Auto-refund skip: already queued/done for #{event.order_id}")
        return

    existing_log = session.query(AutoRefundLog).filter_by(
        account_id=account_id,
        order_id=event.order_id,
        refund_status="success",
    ).first()
    if existing_log:
        logger.info(f"[{account_id}] Auto-refund skip: already refunded #{event.order_id}")
        return

    lot_name = order_details.get("lot_name", "")
    lot_id = (
        getattr(event, "lot_id", None)
        or order_details.get("lot_id")
        or order_details.get("offer_id")
    )

    delay_seconds = _calculate_delay(
        settings.auto_refund_delay,
        settings.auto_refund_delay_max,
    )

    # Сначала запись в очередь, потом запрос к FunPay: результат не потеряется.
    if delay_seconds >= 0:
        from datetime import datetime, timezone, timedelta
        scheduled_at = datetime.now(timezone.utc) + timedelta(
            seconds=delay_seconds
        )

        pending = PendingAutoRefund(
            account_id=account_id,
            user_id=user_id,
            order_id=event.order_id,
            buyer=event.buyer,
            stars=stars,
            amount=price,
            lot_id=str(lot_id) if lot_id else None,
            lot_name=lot_name,
            chat_id=str(chat_id) if chat_id else None,
            scheduled_at=scheduled_at,
            status="pending",
        )
        try:
            with session.begin_nested():
                session.add(pending)
                session.flush()
        except IntegrityError:
            logger.info(
                f"[{account_id}] Auto-refund skip: concurrent queue entry "
                f"already exists for #{event.order_id}"
            )
            return
        logger.info(
            f"[{account_id}] Auto-refund queued: #{event.order_id} "
            f"({stars}★, {price}₽) in {delay_seconds}s"
        )

        if bot and settings.notify_auto_refund:
            try:
                from telegram.locales import get_strings as _get_loc_strings
                s = _get_loc_strings(user_id)
                notice_text = (
                    s.af_pending_notice.format(delay=f"{delay_seconds} сек")
                    if delay_seconds
                    else s.af_pending_now
                )
                stars_display = "⭐" * stars
                text = (
                    f"🔄 {notice_text}\n\n"
                    f"📦 <code>#{event.order_id}</code> • {event.buyer} • {stars_display} • {price} ₽"
                )
                from aiogram.utils.keyboard import InlineKeyboardBuilder
                _kb_builder = InlineKeyboardBuilder()
                _kb_builder.button(text=s.notif_btn_order, url=f"https://funpay.com/orders/{event.order_id}/")
                kb = _kb_builder.as_markup()
                send_notification(
                    bot,
                    user_id,
                    account_id,
                    "auto_refund",
                    text,
                    text,
                    kb,
                    kb,
                )
            except Exception as e:
                logger.error(f"[{account_id}] Auto-refund pending notification error: {e}")

        return

    refund_ok = False
    review_deleted = False
    message_sent = False
    operation_errors: list[str] = []

    try:
        fp_account.refund(event.order_id)
        refund_ok = True
        logger.info(f"[{account_id}] Auto-refund immediate: #{event.order_id} ({stars}★, {price}₽)")
    except Exception as e:
        logger.error(f"[{account_id}] Auto-refund failed #{event.order_id}: {e}")
        operation_errors.append("Результат возврата требует ручной проверки.")

    if refund_ok and settings.auto_refund_delete_review:
        try:
            fp_account.delete_review(event.order_id)
            review_deleted = True
            logger.info(f"[{account_id}] Review deleted: #{event.order_id}")
        except Exception as e:
            logger.warning(f"[{account_id}] Review delete failed #{event.order_id}: {e}")
            operation_errors.append("Не удалось удалить отзыв.")

    if refund_ok and settings.auto_refund_message_enabled and (settings.auto_refund_message_template or getattr(settings, "auto_refund_message_image_id", None)) and chat_id:
        try:
            if settings.auto_refund_message_template:
                msg_text = _apply_template_vars(settings.auto_refund_message_template, {
                    "username": event.buyer,
                    "order_id": event.order_id,
                    "order_title": lot_name,
                    "amount": str(price),
                    "stars": str(stars),
                }, fp_account, tz_offset=getattr(settings, "timezone_offset", 3.0))
                _send_template_message(fp_account, chat_id, msg_text)
            if getattr(settings, "auto_refund_message_image_id", None):
                fp_account.send_image(chat_id, settings.auto_refund_message_image_id)
            message_sent = True
        except Exception as e:
            logger.warning(f"[{account_id}] Auto-refund message failed #{event.order_id}: {e}")
            operation_errors.append("Не удалось отправить сообщение покупателю.")

    log = AutoRefundLog(
        account_id=account_id,
        order_id=event.order_id,
        buyer=event.buyer,
        stars=stars,
        amount=price,
        lot_id=str(lot_id) if lot_id else None,
        lot_name=lot_name,
        refund_status="success" if refund_ok else "error",
        review_deleted=review_deleted,
        message_sent=message_sent,
        error_message="; ".join(operation_errors) or None,
    )
    session.add(log)

    if bot and settings.notify_auto_refund:
        try:
            text_d, kb_d = format_auto_refund_notification(
                account_name=fp_account.username,
                order_id=event.order_id,
                lot_name=lot_name,
                buyer=event.buyer,
                stars=stars,
                amount=price,
                refund_ok=refund_ok,
                review_deleted=review_deleted,
                message_sent=message_sent,
                is_brief=False,
                user_id=user_id,
            )
            text_b, kb_b = format_auto_refund_notification(
                account_name=fp_account.username,
                order_id=event.order_id,
                lot_name=lot_name,
                buyer=event.buyer,
                stars=stars,
                amount=price,
                refund_ok=refund_ok,
                review_deleted=review_deleted,
                message_sent=message_sent,
                is_brief=True,
                user_id=user_id,
            )
            send_notification(
                bot, user_id, account_id,
                "auto_refund", text_d, text_b, kb_d, kb_b,
            )
        except Exception as e:
            logger.error(f"[{account_id}] Auto-refund notification error: {e}")
