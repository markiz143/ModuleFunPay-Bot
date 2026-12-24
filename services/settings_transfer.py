from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import (
    AccountSettings,
    AutoDeliveryLotConfig,
    AutoDeliveryProduct,
    AutoResponderRule,
    ChatCommand,
    FunPayAccount,
    MessageTemplate,
    ReviewChatMessageTemplate,
    ReviewResponseTemplate,
    SettingsImportBackup,
)
from database.session import get_session
from services.timezone_defaults import (
    OFFSET_TIMEZONE_NAMES,
    timezone_name_for_offset,
)


FORMAT_NAME = "module_funpay_settings"
FORMAT_VERSION = 2
MAX_IMPORT_BYTES = 2 * 1024 * 1024
MAX_COLLECTION_ITEMS = 500
MAX_TOTAL_COLLECTION_ITEMS = 1_000
MAX_UNBOUNDED_TEXT_LENGTH = 20_000
MAX_IMPORT_BACKUPS = 5

_TIME_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_TIME_FIELDS = {
    "offline_time_start",
    "offline_time_end",
    "withdrawal_schedule_time",
    "dnd_start",
    "dnd_end",
    "daily_report_time",
}
_ENUM_FIELDS: dict[str, set[Any]] = {
    "withdrawal_method": {None, "card", "sbp", "usdt"},
    "withdrawal_schedule": {"on_amount", "daily", "weekly", "monthly"},
    "notification_format": {"brief", "detailed"},
    "timezone_name": set(OFFSET_TIMEZONE_NAMES.values()),
}
_INTEGER_RANGES: dict[str, tuple[int, int]] = {
    "withdrawal_min_amount": (0, 1_000_000_000),
    "withdrawal_reserve": (0, 1_000_000_000),
    "balance_threshold": (0, 1_000_000_000),
    "withdrawal_schedule_day": (1, 31),
    "auto_refund_stars_threshold": (1, 5),
    "reminder_delay": (0, 43_200),
    "reminder_manual_min_age": (0, 43_200),
}
_FLOAT_RANGES: dict[str, tuple[float, float]] = {
    "timezone_offset": (-12.0, 14.0),
    "auto_refund_max_amount": (0.0, 1_000_000_000.0),
}
_RANGE_FIELD_PAIRS = (
    ("auto_delivery_delay", "auto_delivery_delay_max"),
    ("review_response_delay", "review_response_delay_max"),
    ("welcome_message_delay", "welcome_message_delay_max"),
    ("welcome_cooldown_hours", "welcome_cooldown_hours_max"),
    ("offline_delay", "offline_delay_max"),
    ("offline_cooldown_hours", "offline_cooldown_hours_max"),
    ("review_chat_message_delay", "review_chat_message_delay_max"),
    ("confirmation_chat_message_delay", "confirmation_chat_message_delay_max"),
    ("auto_refund_delay", "auto_refund_delay_max"),
    ("vacation_reply_cooldown", "vacation_reply_cooldown_max"),
)
_UNIQUE_COLLECTION_IDENTITIES = {
    "auto_responder_rules",
    "chat_commands",
    "message_templates",
}
_KNOWN_TOP_LEVEL_FIELDS = {
    "format",
    "version",
    "exported_at",
    "source",
    "settings",
    "collections",
    "credentials_included",
}
_LEGACY_SECRET_FIELDS = {
    "withdrawal_card_encrypted",
    "withdrawal_sbp_phone_encrypted",
    "withdrawal_usdt_address_encrypted",
    "vacation_saved_lots",
    "vacation_saved_automations",
    "vacation_started_at",
    "vacation_accumulated_messages",
}


class SettingsTransferError(ValueError):
    pass


@dataclass(frozen=True)
class SettingDescriptor:
    section: str
    label: str


@dataclass(frozen=True)
class CompositeDescriptor:
    section: str
    label: str
    fields: tuple[str, ...]
    value_type: str = "plain"


@dataclass(frozen=True)
class CollectionSpec:
    key: str
    section: str
    item_label: str
    model: type
    fields: tuple[str, ...]
    required_fields: tuple[str, ...]
    identity_fields: tuple[str, ...]
    field_labels: dict[str, str]


@dataclass(frozen=True)
class ImportChange:
    section: str
    label: str
    action: str
    old_value: Any = None
    new_value: Any = None
    value_type: str = "plain"
    changed_fields: tuple[str, ...] = ()
    collection_key: str | None = None


SETTING_DESCRIPTORS: dict[str, SettingDescriptor] = {
    "auto_delivery_enabled": SettingDescriptor("Автовыдача", "Состояние"),
    "multi_delivery": SettingDescriptor("Автовыдача", "Многоразовая выдача"),
    "quantity_delivery": SettingDescriptor("Автовыдача", "Выдача по количеству"),
    "deactivate_on_zero": SettingDescriptor("Автовыдача", "Деактивация без товара"),
    "auto_delivery_template": SettingDescriptor("Автовыдача", "Общий шаблон"),
    "auto_delivery_template_enabled": SettingDescriptor("Автовыдача", "Использование общего шаблона"),
    "auto_delivery_delay": SettingDescriptor("Автовыдача", "Задержка"),
    "auto_delivery_delay_max": SettingDescriptor("Автовыдача", "Максимальная задержка"),
    "review_response_enabled": SettingDescriptor("Ответы на отзывы", "Состояние"),
    "review_response_template": SettingDescriptor("Ответы на отзывы", "Общий шаблон"),
    "review_response_delay": SettingDescriptor("Ответы на отзывы", "Задержка"),
    "review_response_delay_max": SettingDescriptor("Ответы на отзывы", "Максимальная задержка"),
    "welcome_message_enabled": SettingDescriptor("Приветствие", "Состояние"),
    "welcome_message_template": SettingDescriptor("Приветствие", "Шаблон"),
    "welcome_message_image_id": SettingDescriptor("Приветствие", "Изображение"),
    "welcome_message_telegram_file_id": SettingDescriptor("Приветствие", "Изображение Telegram"),
    "welcome_message_delay": SettingDescriptor("Приветствие", "Задержка"),
    "welcome_message_delay_max": SettingDescriptor("Приветствие", "Максимальная задержка"),
    "welcome_cooldown_hours": SettingDescriptor("Приветствие", "Cooldown"),
    "welcome_cooldown_hours_max": SettingDescriptor("Приветствие", "Максимальный cooldown"),
    "auto_responder_enabled": SettingDescriptor("Автоответчик", "Состояние"),
    "auto_responder_delay": SettingDescriptor("Автоответчик", "Общая задержка"),
    "chat_commands_enabled": SettingDescriptor("Команды в чате", "Состояние"),
    "offline_message_enabled": SettingDescriptor("Офлайн-сообщение", "Состояние"),
    "offline_message_template": SettingDescriptor("Офлайн-сообщение", "Шаблон"),
    "offline_message_image_id": SettingDescriptor("Офлайн-сообщение", "Изображение"),
    "offline_message_telegram_file_id": SettingDescriptor("Офлайн-сообщение", "Изображение Telegram"),
    "offline_time_start": SettingDescriptor("Офлайн-сообщение", "Начало периода"),
    "offline_time_end": SettingDescriptor("Офлайн-сообщение", "Конец периода"),
    "offline_delay": SettingDescriptor("Офлайн-сообщение", "Задержка"),
    "offline_delay_max": SettingDescriptor("Офлайн-сообщение", "Максимальная задержка"),
    "offline_exclusive_mode": SettingDescriptor("Офлайн-сообщение", "Особый режим"),
    "offline_cooldown_hours": SettingDescriptor("Офлайн-сообщение", "Cooldown"),
    "offline_cooldown_hours_max": SettingDescriptor("Офлайн-сообщение", "Максимальный cooldown"),
    "review_chat_message_enabled": SettingDescriptor("Сообщение после отзыва", "Состояние"),
    "review_chat_message_template": SettingDescriptor("Сообщение после отзыва", "Общий шаблон"),
    "review_chat_message_image_id": SettingDescriptor("Сообщение после отзыва", "Изображение"),
    "review_chat_message_telegram_file_id": SettingDescriptor("Сообщение после отзыва", "Изображение Telegram"),
    "review_chat_message_delay": SettingDescriptor("Сообщение после отзыва", "Задержка"),
    "review_chat_message_delay_max": SettingDescriptor("Сообщение после отзыва", "Максимальная задержка"),
    "confirmation_chat_message_enabled": SettingDescriptor("Сообщение после подтверждения", "Состояние"),
    "confirmation_chat_message_template": SettingDescriptor("Сообщение после подтверждения", "Шаблон"),
    "confirmation_chat_message_image_id": SettingDescriptor("Сообщение после подтверждения", "Изображение"),
    "confirmation_chat_message_telegram_file_id": SettingDescriptor(
        "Сообщение после подтверждения", "Изображение Telegram"
    ),
    "confirmation_chat_message_delay": SettingDescriptor("Сообщение после подтверждения", "Задержка"),
    "confirmation_chat_message_delay_max": SettingDescriptor(
        "Сообщение после подтверждения", "Максимальная задержка"
    ),
    "auto_raise_enabled": SettingDescriptor("Автоподнятие", "Состояние"),
    "auto_withdrawal_enabled": SettingDescriptor("Автовывод", "Состояние"),
    "withdrawal_method": SettingDescriptor("Автовывод", "Способ вывода"),
    "withdrawal_sbp_bank": SettingDescriptor("Автовывод", "Банк СБП"),
    "withdrawal_min_amount": SettingDescriptor("Автовывод", "Минимальная сумма"),
    "withdrawal_schedule": SettingDescriptor("Автовывод", "Расписание"),
    "withdrawal_schedule_time": SettingDescriptor("Автовывод", "Время вывода"),
    "withdrawal_schedule_day": SettingDescriptor("Автовывод", "День вывода"),
    "withdrawal_reserve": SettingDescriptor("Автовывод", "Остаток на балансе"),
    "balance_notification_enabled": SettingDescriptor("Баланс", "Уведомление о балансе"),
    "balance_threshold": SettingDescriptor("Баланс", "Сумма для уведомления"),
    "notify_new_order": SettingDescriptor("Уведомления", "Новый заказ"),
    "notify_new_message": SettingDescriptor("Уведомления", "Новое сообщение"),
    "notify_order_confirmed": SettingDescriptor("Уведомления", "Заказ подтверждён"),
    "notify_item_delivered": SettingDescriptor("Уведомления", "Товар выдан"),
    "notify_review": SettingDescriptor("Уведомления", "Новый отзыв"),
    "notify_refund": SettingDescriptor("Уведомления", "Возврат"),
    "notify_low_stock_warning": SettingDescriptor("Уведомления", "Товар заканчивается"),
    "notify_low_stock": SettingDescriptor("Уведомления", "Товар закончился"),
    "notify_account_down": SettingDescriptor("Уведомления", "Аккаунт недоступен"),
    "notify_account_restored": SettingDescriptor("Уведомления", "Аккаунт восстановлен"),
    "notify_proxy_down": SettingDescriptor("Уведомления", "Прокси недоступен"),
    "notify_proxy_restored": SettingDescriptor("Уведомления", "Прокси восстановлен"),
    "notify_lot_raised": SettingDescriptor("Уведомления", "Лоты подняты"),
    "notify_daily_report": SettingDescriptor("Уведомления", "Дневной отчёт"),
    "notify_auto_withdrawal": SettingDescriptor("Уведомления", "Автовывод"),
    "dnd_enabled": SettingDescriptor("Уведомления", "Не беспокоить"),
    "dnd_start": SettingDescriptor("Уведомления", "Начало «Не беспокоить»"),
    "dnd_end": SettingDescriptor("Уведомления", "Конец «Не беспокоить»"),
    "timezone_offset": SettingDescriptor("Уведомления", "Часовой пояс"),
    "timezone_name": SettingDescriptor("Уведомления", "Регион часового пояса"),
    "notification_format": SettingDescriptor("Уведомления", "Формат"),
    "daily_report_time": SettingDescriptor("Дневной отчёт", "Время отправки"),
    "report_include_orders": SettingDescriptor("Дневной отчёт", "Заказы"),
    "report_include_finances": SettingDescriptor("Дневной отчёт", "Финансы"),
    "report_include_automation": SettingDescriptor("Дневной отчёт", "Автоматизация"),
    "report_include_communication": SettingDescriptor("Дневной отчёт", "Общение"),
    "report_include_reviews": SettingDescriptor("Дневной отчёт", "Отзывы"),
    "report_include_items": SettingDescriptor("Дневной отчёт", "Товары"),
    "report_include_balance": SettingDescriptor("Дневной отчёт", "Баланс"),
    "report_include_top_lots": SettingDescriptor("Дневной отчёт", "Лучшие лоты"),
    "status_enabled": SettingDescriptor("Статус продавца", "Состояние"),
    "status_text": SettingDescriptor("Статус продавца", "Текст"),
    "status_set_at": SettingDescriptor("Статус продавца", "Время установки"),
    "status_quick_list": SettingDescriptor("Статус продавца", "Быстрые статусы"),
    "status_in_welcome": SettingDescriptor("Статус продавца", "Добавлять в приветствие"),
    "status_command": SettingDescriptor("Статус продавца", "Команда"),
    "status_schedule_enabled": SettingDescriptor("Статус продавца", "Расписание"),
    "status_schedule_start": SettingDescriptor("Статус продавца", "Начало расписания"),
    "status_schedule_end": SettingDescriptor("Статус продавца", "Конец расписания"),
    "status_schedule_inside_text": SettingDescriptor("Статус продавца", "Статус в интервале"),
    "status_schedule_outside_text": SettingDescriptor("Статус продавца", "Статус вне интервала"),
    "reminder_enabled": SettingDescriptor("Напоминания", "Состояние"),
    "reminder_delay": SettingDescriptor("Напоминания", "Задержка"),
    "reminder_template": SettingDescriptor("Напоминания", "Шаблон"),
    "reminder_manual_min_age": SettingDescriptor("Напоминания", "Возраст заказа для ручной отправки"),
    "notify_reminder_sent": SettingDescriptor("Напоминания", "Уведомление об отправке"),
    "auto_refund_enabled": SettingDescriptor("Автовозврат", "Состояние"),
    "auto_refund_stars_threshold": SettingDescriptor("Автовозврат", "Количество звёзд"),
    "auto_refund_delay": SettingDescriptor("Автовозврат", "Задержка"),
    "auto_refund_delay_max": SettingDescriptor("Автовозврат", "Максимальная задержка"),
    "auto_refund_max_amount": SettingDescriptor("Автовозврат", "Максимальная сумма"),
    "auto_refund_delete_review": SettingDescriptor("Автовозврат", "Удалять отзыв"),
    "auto_refund_message_enabled": SettingDescriptor("Автовозврат", "Сообщение покупателю"),
    "auto_refund_message_template": SettingDescriptor("Автовозврат", "Шаблон сообщения"),
    "auto_refund_message_image_id": SettingDescriptor("Автовозврат", "Изображение"),
    "auto_refund_message_telegram_file_id": SettingDescriptor("Автовозврат", "Изображение Telegram"),
    "notify_auto_refund": SettingDescriptor("Автовозврат", "Уведомление"),
    "vacation_enabled": SettingDescriptor("Отпуск", "Состояние"),
    "vacation_deactivate_lots": SettingDescriptor("Отпуск", "Деактивировать лоты"),
    "vacation_reply_enabled": SettingDescriptor("Отпуск", "Автоответ"),
    "vacation_reply_text": SettingDescriptor("Отпуск", "Текст автоответа"),
    "vacation_reply_cooldown": SettingDescriptor("Отпуск", "Cooldown автоответа"),
    "vacation_reply_cooldown_max": SettingDescriptor("Отпуск", "Максимальный cooldown"),
    "vacation_mute_notifications": SettingDescriptor("Отпуск", "Отключить уведомления"),
    "vacation_pause_automations": SettingDescriptor("Отпуск", "Приостановить автоматизацию"),
    "vacation_accumulate_messages": SettingDescriptor("Отпуск", "Накапливать сообщения"),
}


COMPOSITE_SETTINGS: tuple[CompositeDescriptor, ...] = (
    CompositeDescriptor(
        "Автовыдача",
        "Задержка",
        ("auto_delivery_delay", "auto_delivery_delay_max"),
        "seconds_range",
    ),
    CompositeDescriptor(
        "Ответы на отзывы",
        "Задержка",
        ("review_response_delay", "review_response_delay_max"),
        "seconds_range",
    ),
    CompositeDescriptor(
        "Приветствие",
        "Изображение",
        ("welcome_message_image_id", "welcome_message_telegram_file_id"),
        "image",
    ),
    CompositeDescriptor(
        "Приветствие",
        "Задержка",
        ("welcome_message_delay", "welcome_message_delay_max"),
        "seconds_range",
    ),
    CompositeDescriptor(
        "Приветствие",
        "Cooldown",
        ("welcome_cooldown_hours", "welcome_cooldown_hours_max"),
        "hours_range",
    ),
    CompositeDescriptor(
        "Офлайн-сообщение",
        "Изображение",
        ("offline_message_image_id", "offline_message_telegram_file_id"),
        "image",
    ),
    CompositeDescriptor(
        "Офлайн-сообщение",
        "Задержка",
        ("offline_delay", "offline_delay_max"),
        "seconds_range",
    ),
    CompositeDescriptor(
        "Офлайн-сообщение",
        "Cooldown",
        ("offline_cooldown_hours", "offline_cooldown_hours_max"),
        "hours_range",
    ),
    CompositeDescriptor(
        "Сообщение после отзыва",
        "Изображение",
        ("review_chat_message_image_id", "review_chat_message_telegram_file_id"),
        "image",
    ),
    CompositeDescriptor(
        "Сообщение после отзыва",
        "Задержка",
        ("review_chat_message_delay", "review_chat_message_delay_max"),
        "seconds_range",
    ),
    CompositeDescriptor(
        "Сообщение после подтверждения",
        "Изображение",
        (
            "confirmation_chat_message_image_id",
            "confirmation_chat_message_telegram_file_id",
        ),
        "image",
    ),
    CompositeDescriptor(
        "Сообщение после подтверждения",
        "Задержка",
        ("confirmation_chat_message_delay", "confirmation_chat_message_delay_max"),
        "seconds_range",
    ),
    CompositeDescriptor(
        "Автовозврат",
        "Задержка",
        ("auto_refund_delay", "auto_refund_delay_max"),
        "seconds_range",
    ),
    CompositeDescriptor(
        "Автовозврат",
        "Изображение",
        ("auto_refund_message_image_id", "auto_refund_message_telegram_file_id"),
        "image",
    ),
    CompositeDescriptor(
        "Отпуск",
        "Cooldown автоответа",
        ("vacation_reply_cooldown", "vacation_reply_cooldown_max"),
        "hours_range",
    ),
)


COLLECTION_SPECS: tuple[CollectionSpec, ...] = (
    CollectionSpec(
        key="auto_responder_rules",
        section="Правила автоответчика",
        item_label="Правило",
        model=AutoResponderRule,
        fields=(
            "keywords",
            "response_text",
            "image_id",
            "telegram_file_id",
            "is_active",
            "response_delay",
            "response_delay_max",
        ),
        required_fields=("keywords", "response_text", "is_active", "response_delay"),
        identity_fields=("keywords",),
        field_labels={
            "keywords": "Ключевые слова",
            "response_text": "Текст ответа",
            "image_id": "Изображение",
            "telegram_file_id": "Изображение Telegram",
            "is_active": "Состояние",
            "response_delay": "Задержка",
            "response_delay_max": "Максимальная задержка",
        },
    ),
    CollectionSpec(
        key="chat_commands",
        section="Команды в чате",
        item_label="Команда",
        model=ChatCommand,
        fields=(
            "command",
            "response_text",
            "image_id",
            "telegram_file_id",
            "is_active",
            "notify_on_use",
            "notify_text",
            "response_delay",
            "response_delay_max",
        ),
        required_fields=("command", "response_text", "is_active", "notify_on_use", "response_delay"),
        identity_fields=("command",),
        field_labels={
            "command": "Команда",
            "response_text": "Текст ответа",
            "image_id": "Изображение",
            "telegram_file_id": "Изображение Telegram",
            "is_active": "Состояние",
            "notify_on_use": "Уведомление",
            "notify_text": "Текст уведомления",
            "response_delay": "Задержка",
            "response_delay_max": "Максимальная задержка",
        },
    ),
    CollectionSpec(
        key="message_templates",
        section="Заготовки сообщений",
        item_label="Заготовка",
        model=MessageTemplate,
        fields=("name", "text", "is_active"),
        required_fields=("name", "text", "is_active"),
        identity_fields=("name",),
        field_labels={
            "name": "Название",
            "text": "Текст",
            "is_active": "Состояние",
        },
    ),
    CollectionSpec(
        key="review_response_templates",
        section="Шаблоны ответов на отзывы",
        item_label="Шаблон",
        model=ReviewResponseTemplate,
        fields=("stars", "template_text", "is_active"),
        required_fields=("stars", "template_text", "is_active"),
        identity_fields=("stars",),
        field_labels={
            "stars": "Количество звёзд",
            "template_text": "Текст",
            "is_active": "Состояние",
        },
    ),
    CollectionSpec(
        key="review_chat_message_templates",
        section="Шаблоны сообщений после отзыва",
        item_label="Шаблон",
        model=ReviewChatMessageTemplate,
        fields=(
            "stars",
            "template_text",
            "image_id",
            "telegram_file_id",
            "is_active",
        ),
        required_fields=("stars", "is_active"),
        identity_fields=("stars",),
        field_labels={
            "stars": "Количество звёзд",
            "template_text": "Текст",
            "image_id": "Изображение",
            "telegram_file_id": "Изображение Telegram",
            "is_active": "Состояние",
        },
    ),
)


SAFE_SETTING_FIELDS = tuple(SETTING_DESCRIPTORS)
COMPOSITE_FIELD_NAMES = {
    field
    for descriptor in COMPOSITE_SETTINGS
    for field in descriptor.fields
}
COLLECTION_SPEC_BY_KEY = {spec.key: spec for spec in COLLECTION_SPECS}


def parse_import_bytes(content: bytes) -> dict[str, Any]:
    if len(content) > MAX_IMPORT_BYTES:
        raise SettingsTransferError("Файл настроек больше 2 МБ")
    try:
        payload = json.loads(content.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise SettingsTransferError("Файл настроек должен быть сохранён в UTF-8") from exc
    except json.JSONDecodeError as exc:
        raise SettingsTransferError("Файл повреждён или содержит неверный JSON") from exc
    return normalize_payload(payload)


def _validate_semantic_value(
    model: type,
    field: str,
    value: Any,
    *,
    context: str,
) -> None:
    if value is None:
        return

    column = _column_for(model, field)
    try:
        python_type = column.type.python_type
    except NotImplementedError:
        python_type = None

    if python_type is int:
        low, high = _INTEGER_RANGES.get(field, (0, 2_147_483_647))
        if not low <= value <= high:
            raise SettingsTransferError(
                f"В поле «{context}» допустимо значение от {low} до {high}"
            )
    elif python_type is float:
        low, high = _FLOAT_RANGES.get(field, (0.0, 1_000_000_000.0))
        if not low <= value <= high:
            raise SettingsTransferError(
                f"В поле «{context}» допустимо значение от {low:g} до {high:g}"
            )
    elif python_type is str:
        max_length = getattr(column.type, "length", None)
        if max_length is None and len(value) > MAX_UNBOUNDED_TEXT_LENGTH:
            raise SettingsTransferError(
                f"Текст в поле «{context}» длиннее "
                f"{MAX_UNBOUNDED_TEXT_LENGTH} символов"
            )

    if field in _TIME_FIELDS and not _TIME_PATTERN.fullmatch(value):
        raise SettingsTransferError(
            f"В поле «{context}» время должно быть в формате ЧЧ:ММ"
        )
    if field in _ENUM_FIELDS and value not in _ENUM_FIELDS[field]:
        raise SettingsTransferError(
            f"В поле «{context}» указано неподдерживаемое значение"
        )
    if field == "status_quick_list" and value:
        try:
            quick_statuses = json.loads(value)
        except (TypeError, json.JSONDecodeError) as exc:
            raise SettingsTransferError(
                f"В поле «{context}» повреждён список быстрых статусов"
            ) from exc
        if (
            not isinstance(quick_statuses, list)
            or len(quick_statuses) > 20
            or any(
                not isinstance(item, str) or len(item) > 200
                for item in quick_statuses
            )
        ):
            raise SettingsTransferError(
                f"В поле «{context}» повреждён список быстрых статусов"
            )


def _validate_range_pairs(settings: dict[str, Any]) -> None:
    for minimum_field, maximum_field in _RANGE_FIELD_PAIRS:
        minimum = settings.get(minimum_field)
        maximum = settings.get(maximum_field)
        if minimum is None or maximum is None:
            continue
        if maximum < minimum:
            descriptor = SETTING_DESCRIPTORS[maximum_field]
            raise SettingsTransferError(
                f"В разделе «{descriptor.section}» верхняя граница "
                "не может быть меньше нижней"
            )

    if (
        settings.get("dnd_enabled") is True
        and settings.get("dnd_start") is not None
        and settings.get("dnd_start") == settings.get("dnd_end")
    ):
        raise SettingsTransferError(
            "Начало и конец режима «Не беспокоить» не могут совпадать"
        )


def _identity_key(spec: CollectionSpec, item: dict[str, Any]) -> tuple[Any, ...]:
    values: list[Any] = []
    for field in spec.identity_fields:
        value = item.get(field)
        if isinstance(value, str):
            value = " ".join(value.split()).casefold()
        values.append(value)
    return tuple(values)


def _json_value(value: Any) -> Any:
    if isinstance(value, datetime):
        normalized = (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )
        return normalized.isoformat()
    return value


def _column_for(model: type, field: str):
    return model.__table__.columns[field]


def _normalize_value(model: type, field: str, value: Any, *, context: str) -> Any:
    column = _column_for(model, field)
    nullable = bool(column.nullable)
    if value is None:
        if not nullable:
            raise SettingsTransferError(f"В файле не заполнено поле «{context}»")
        return None

    try:
        python_type = column.type.python_type
    except NotImplementedError:
        python_type = str

    if python_type is bool:
        if type(value) is not bool:
            raise SettingsTransferError(f"В поле «{context}» должно быть включено или выключено")
        normalized = value
        _validate_semantic_value(model, field, normalized, context=context)
        return normalized
    if python_type is int:
        if type(value) is not int:
            raise SettingsTransferError(f"В поле «{context}» должно быть целое число")
        normalized = value
        _validate_semantic_value(model, field, normalized, context=context)
        return normalized
    if python_type is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise SettingsTransferError(f"В поле «{context}» должно быть число")
        normalized = float(value)
        _validate_semantic_value(model, field, normalized, context=context)
        return normalized
    if python_type is datetime:
        if not isinstance(value, str):
            raise SettingsTransferError(f"В поле «{context}» указана неправильная дата")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise SettingsTransferError(
                f"В поле «{context}» указана неправильная дата"
            ) from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat()
    if python_type is str:
        if not isinstance(value, str):
            raise SettingsTransferError(f"В поле «{context}» должен быть текст")
        max_length = getattr(column.type, "length", None)
        if max_length and len(value) > max_length:
            raise SettingsTransferError(
                f"Текст в поле «{context}» длиннее {max_length} символов"
            )
        normalized = value
        _validate_semantic_value(model, field, normalized, context=context)
        return normalized
    _validate_semantic_value(model, field, value, context=context)
    return value


def _to_database_value(model: type, field: str, value: Any) -> Any:
    if value is None:
        return None
    column = _column_for(model, field)
    try:
        python_type = column.type.python_type
    except NotImplementedError:
        python_type = None
    if python_type is datetime and isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
    return value


def _normalize_collection(spec: CollectionSpec, raw_items: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        raise SettingsTransferError(f"Раздел «{spec.section}» должен содержать список")
    if len(raw_items) > MAX_COLLECTION_ITEMS:
        raise SettingsTransferError(
            f"В разделе «{spec.section}» больше {MAX_COLLECTION_ITEMS} записей"
        )

    normalized: list[dict[str, Any]] = []
    identities: set[tuple[Any, ...]] = set()
    for index, raw_item in enumerate(raw_items, 1):
        if not isinstance(raw_item, dict):
            raise SettingsTransferError(
                f"В разделе «{spec.section}» повреждена запись №{index}"
            )
        unknown_fields = set(raw_item) - set(spec.fields)
        if unknown_fields:
            raise SettingsTransferError(
                f"В разделе «{spec.section}» найдено неизвестное поле "
                f"«{sorted(unknown_fields)[0]}»"
            )
        missing = [field for field in spec.required_fields if field not in raw_item]
        if missing:
            missing_label = spec.field_labels.get(missing[0], missing[0])
            raise SettingsTransferError(
                f"В разделе «{spec.section}» не заполнено поле «{missing_label}»"
            )

        item: dict[str, Any] = {}
        for field in spec.fields:
            label = spec.field_labels.get(field, field)
            value = raw_item.get(field)
            item[field] = _normalize_value(
                spec.model,
                field,
                value,
                context=f"{spec.section}: {label}",
            )

        for field in spec.identity_fields:
            identity_value = item.get(field)
            if identity_value in (None, ""):
                label = spec.field_labels.get(field, field)
                raise SettingsTransferError(
                    f"В разделе «{spec.section}» не заполнено поле «{label}»"
                )
        if "stars" in item and not 1 <= item["stars"] <= 5:
            raise SettingsTransferError(
                f"В разделе «{spec.section}» количество звёзд должно быть от 1 до 5"
            )
        for minimum_field, maximum_field in (
            ("response_delay", "response_delay_max"),
        ):
            minimum = item.get(minimum_field)
            maximum = item.get(maximum_field)
            if minimum is not None and maximum is not None and maximum < minimum:
                raise SettingsTransferError(
                    f"В разделе «{spec.section}» верхняя граница задержки "
                    "не может быть меньше нижней"
                )
        if spec.key in _UNIQUE_COLLECTION_IDENTITIES:
            identity = _identity_key(spec, item)
            if identity in identities:
                raise SettingsTransferError(
                    f"В разделе «{spec.section}» повторяется запись "
                    f"«{_identity_text(spec, item)}»"
                )
            identities.add(identity)
        normalized.append(item)
    return normalized


def normalize_payload(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise SettingsTransferError("Файл должен содержать настройки")

    is_current_format = data.get("format") == FORMAT_NAME
    if is_current_format:
        unknown_top_level = set(data) - _KNOWN_TOP_LEVEL_FIELDS
        if unknown_top_level:
            raise SettingsTransferError(
                f"В файле найден неизвестный раздел "
                f"«{sorted(unknown_top_level)[0]}»"
            )
        version = data.get("version")
        if version != FORMAT_VERSION:
            raise SettingsTransferError("Версия файла настроек не поддерживается")
        raw_settings = data.get("settings")
        raw_collections = data.get("collections", {})
        raw_source = data.get("source", {})
        if not isinstance(raw_settings, dict):
            raise SettingsTransferError("В файле отсутствует раздел с настройками")
        if not isinstance(raw_collections, dict):
            raise SettingsTransferError("В файле повреждён раздел со списками")
        unknown_collections = set(raw_collections) - set(COLLECTION_SPEC_BY_KEY)
        if unknown_collections:
            raise SettingsTransferError(
                f"В файле найден неизвестный список "
                f"«{sorted(unknown_collections)[0]}»"
            )
        if data.get("credentials_included") not in (None, False):
            raise SettingsTransferError(
                "Файл не должен содержать ключи, прокси или платёжные реквизиты"
            )
        source = raw_source if isinstance(raw_source, dict) else {}
    else:
        raw_settings = {
            key: value
            for key, value in data.items()
            if key not in _LEGACY_SECRET_FIELDS
        }
        raw_collections = {}
        source = {}

    raw_settings = {
        key: value for key, value in raw_settings.items()
        if key != "notify_ticket_sent" and not str(key).startswith("ticket_")
    }
    unknown_settings = set(raw_settings) - set(SAFE_SETTING_FIELDS)
    if unknown_settings:
        raise SettingsTransferError(
            f"В файле найдено неизвестное поле "
            f"«{sorted(unknown_settings)[0]}»"
        )

    settings: dict[str, Any] = {}
    for field in SAFE_SETTING_FIELDS:
        if field not in raw_settings:
            continue
        descriptor = SETTING_DESCRIPTORS[field]
        settings[field] = _normalize_value(
            AccountSettings,
            field,
            raw_settings[field],
            context=f"{descriptor.section}: {descriptor.label}",
        )

    timezone_offset = settings.get("timezone_offset")
    timezone_name = settings.get("timezone_name")
    reverse_timezones = {
        name: offset
        for offset, name in OFFSET_TIMEZONE_NAMES.items()
    }
    if timezone_offset is not None:
        expected_name = timezone_name_for_offset(timezone_offset)
        if expected_name is None:
            raise SettingsTransferError(
                "В файле указан неподдерживаемый часовой пояс"
            )
        if timezone_name is not None and timezone_name != expected_name:
            raise SettingsTransferError(
                "Регион часового пояса не соответствует его смещению"
            )
        settings["timezone_name"] = expected_name
    elif timezone_name is not None:
        settings["timezone_offset"] = reverse_timezones[timezone_name]
    _validate_range_pairs(settings)

    collections: dict[str, list[dict[str, Any]]] = {}
    total_collection_items = 0
    for key, raw_items in raw_collections.items():
        spec = COLLECTION_SPEC_BY_KEY.get(key)
        normalized_items = _normalize_collection(spec, raw_items)
        total_collection_items += len(normalized_items)
        if total_collection_items > MAX_TOTAL_COLLECTION_ITEMS:
            raise SettingsTransferError(
                f"В файле больше {MAX_TOTAL_COLLECTION_ITEMS} записей в списках"
            )
        collections[key] = normalized_items

    if not settings and not collections:
        raise SettingsTransferError("В файле нет поддерживаемых настроек")

    source_account_id = source.get("account_id")
    if type(source_account_id) is not int:
        source_account_id = None

    return {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "exported_at": data.get("exported_at") if isinstance(data, dict) else None,
        "source": {"account_id": source_account_id},
        "settings": settings,
        "collections": collections,
    }


async def _get_or_create_settings(
    session: AsyncSession,
    account_id: int,
) -> AccountSettings:
    result = await session.execute(
        select(AccountSettings).where(AccountSettings.account_id == account_id)
    )
    settings = result.scalar_one_or_none()
    if settings is None:
        settings = AccountSettings(account_id=account_id)
        session.add(settings)
        await session.flush()
        await session.refresh(settings)
    return settings


async def _build_export_payload_in_session(
    session: AsyncSession,
    account_id: int,
) -> dict[str, Any]:
    settings = await _get_or_create_settings(session, account_id)
    settings_data = {
        field: _json_value(getattr(settings, field))
        for field in SAFE_SETTING_FIELDS
    }

    collections: dict[str, list[dict[str, Any]]] = {}
    for spec in COLLECTION_SPECS:
        result = await session.execute(
            select(spec.model)
            .where(spec.model.account_id == account_id)
            .order_by(spec.model.id.asc())
        )
        rows = result.scalars().all()
        collections[spec.key] = [
            {
                field: _json_value(getattr(row, field))
                for field in spec.fields
            }
            for row in rows
        ]

    return {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "source": {"account_id": account_id},
        "settings": settings_data,
        "collections": collections,
        "credentials_included": False,
    }


async def build_export_payload(account_id: int) -> dict[str, Any]:
    async with get_session() as session:
        return await _build_export_payload_in_session(session, account_id)


async def _create_import_backup(
    session: AsyncSession,
    account_id: int,
    *,
    reason: str = "Перед импортом настроек",
) -> SettingsImportBackup:
    payload = await _build_export_payload_in_session(session, account_id)
    backup = SettingsImportBackup(
        account_id=account_id,
        payload_json=json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
        reason=reason[:100],
    )
    session.add(backup)
    await session.flush()

    stale_result = await session.execute(
        select(SettingsImportBackup.id)
        .where(SettingsImportBackup.account_id == account_id)
        .order_by(
            SettingsImportBackup.created_at.desc(),
            SettingsImportBackup.id.desc(),
        )
        .offset(MAX_IMPORT_BACKUPS)
    )
    stale_ids = list(stale_result.scalars())
    if stale_ids:
        await session.execute(
            delete(SettingsImportBackup).where(
                SettingsImportBackup.id.in_(stale_ids)
            )
        )
    return backup


def _identity_text(spec: CollectionSpec, item: dict[str, Any]) -> str:
    if "stars" in spec.identity_fields:
        return f"{item.get('stars')} ★"
    parts = [str(item.get(field) or "").strip() for field in spec.identity_fields]
    text = " · ".join(part for part in parts if part)
    return text or spec.item_label


def _indexed_collection(
    spec: CollectionSpec,
    items: list[dict[str, Any]],
) -> tuple[dict[tuple[Any, ...], dict[str, Any]], list[tuple[Any, ...]]]:
    indexed: dict[tuple[Any, ...], dict[str, Any]] = {}
    order: list[tuple[Any, ...]] = []
    occurrences: dict[tuple[Any, ...], int] = {}
    for item in items:
        base = tuple(item.get(field) for field in spec.identity_fields)
        occurrence = occurrences.get(base, 0)
        occurrences[base] = occurrence + 1
        key = (*base, occurrence)
        indexed[key] = item
        order.append(key)
    return indexed, order


def _collection_changes(
    spec: CollectionSpec,
    current: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
) -> list[ImportChange]:
    old_map, old_order = _indexed_collection(spec, current)
    new_map, new_order = _indexed_collection(spec, incoming)
    keys = old_order + [key for key in new_order if key not in old_map]
    changes: list[ImportChange] = []

    for key in keys:
        old_item = old_map.get(key)
        new_item = new_map.get(key)
        sample = new_item or old_item or {}
        identity = _identity_text(spec, sample)
        label = f"{spec.item_label} «{identity}»"
        if old_item is None:
            changes.append(
                ImportChange(
                    section=spec.section,
                    label=label,
                    action="add",
                    new_value=new_item,
                    collection_key=spec.key,
                )
            )
            continue
        if new_item is None:
            changes.append(
                ImportChange(
                    section=spec.section,
                    label=label,
                    action="remove",
                    old_value=old_item,
                    collection_key=spec.key,
                )
            )
            continue
        changed_fields = tuple(
            field
            for field in spec.fields
            if old_item.get(field) != new_item.get(field)
        )
        if changed_fields:
            changes.append(
                ImportChange(
                    section=spec.section,
                    label=label,
                    action="update",
                    old_value=old_item,
                    new_value=new_item,
                    changed_fields=changed_fields,
                    collection_key=spec.key,
                )
            )
    return changes


async def _current_collection(
    session: AsyncSession,
    account_id: int,
    spec: CollectionSpec,
) -> list[dict[str, Any]]:
    result = await session.execute(
        select(spec.model)
        .where(spec.model.account_id == account_id)
        .order_by(spec.model.id.asc())
    )
    return [
        {
            field: _json_value(getattr(row, field))
            for field in spec.fields
        }
        for row in result.scalars().all()
    ]


async def _build_changes_in_session(
    session: AsyncSession,
    account_id: int,
    clean: dict[str, Any],
) -> list[ImportChange]:
    current_settings = await _get_or_create_settings(session, account_id)
    incoming_settings = clean["settings"]
    changes: list[ImportChange] = []

    for composite in COMPOSITE_SETTINGS:
        provided = tuple(field for field in composite.fields if field in incoming_settings)
        if not provided:
            continue
        old_value = {
            field: _json_value(getattr(current_settings, field))
            for field in provided
        }
        new_value = {field: incoming_settings[field] for field in provided}
        if old_value != new_value:
            changes.append(
                ImportChange(
                    section=composite.section,
                    label=composite.label,
                    action="update",
                    old_value=old_value,
                    new_value=new_value,
                    value_type=composite.value_type,
                )
            )

    for field, new_value in incoming_settings.items():
        if field in COMPOSITE_FIELD_NAMES:
            continue
        old_value = _json_value(getattr(current_settings, field))
        if old_value == new_value:
            continue
        descriptor = SETTING_DESCRIPTORS[field]
        changes.append(
            ImportChange(
                section=descriptor.section,
                label=descriptor.label,
                action="update",
                old_value=old_value,
                new_value=new_value,
            )
        )

    for key, incoming_items in clean["collections"].items():
        spec = COLLECTION_SPEC_BY_KEY[key]
        current_items = await _current_collection(session, account_id, spec)
        changes.extend(_collection_changes(spec, current_items, incoming_items))
    return changes


async def _future_collection(
    session: AsyncSession,
    account_id: int,
    clean: dict[str, Any],
    key: str,
) -> list[dict[str, Any]]:
    if key in clean["collections"]:
        return clean["collections"][key]
    return await _current_collection(
        session,
        account_id,
        COLLECTION_SPEC_BY_KEY[key],
    )


async def _validate_prerequisites_in_session(
    session: AsyncSession,
    account_id: int,
    clean: dict[str, Any],
) -> None:
    account_result = await session.execute(
        select(FunPayAccount).where(FunPayAccount.id == account_id)
    )
    account = account_result.scalar_one_or_none()
    if account is None:
        raise SettingsTransferError("Аккаунт FunPay не найден")

    current = await _get_or_create_settings(session, account_id)

    def future(field: str) -> Any:
        return clean["settings"].get(field, getattr(current, field))

    def changed(*fields: str) -> bool:
        return any(
            field in clean["settings"]
            and clean["settings"][field] != _json_value(getattr(current, field))
            for field in fields
        )

    async def collection_changed(key: str) -> bool:
        if key not in clean["collections"]:
            return False
        spec = COLLECTION_SPEC_BY_KEY[key]
        current_items = await _current_collection(session, account_id, spec)
        return bool(
            _collection_changes(
                spec,
                current_items,
                clean["collections"][key],
            )
        )

    if future("auto_withdrawal_enabled") and changed(
        "auto_withdrawal_enabled",
        "withdrawal_method",
        "withdrawal_sbp_bank",
    ):
        method = future("withdrawal_method")
        has_requisites = {
            "card": bool(current.withdrawal_card_encrypted),
            "sbp": bool(
                current.withdrawal_sbp_phone_encrypted
                and future("withdrawal_sbp_bank")
            ),
            "usdt": bool(current.withdrawal_usdt_address_encrypted),
        }.get(method, False)
        if not has_requisites:
            raise SettingsTransferError(
                "Нельзя включить автовывод: сначала настройте способ "
                "вывода и реквизиты"
            )

    if (
        future("auto_delivery_enabled")
        and changed("auto_delivery_enabled")
    ):
        available_result = await session.execute(
            select(AutoDeliveryProduct.id)
            .join(
                AutoDeliveryLotConfig,
                (AutoDeliveryLotConfig.account_id == AutoDeliveryProduct.account_id)
                & (AutoDeliveryLotConfig.lot_id == AutoDeliveryProduct.lot_id),
            )
            .where(
                AutoDeliveryProduct.account_id == account_id,
                AutoDeliveryProduct.is_delivered.is_(False),
                AutoDeliveryLotConfig.enabled.is_(True),
            )
            .limit(1)
        )
        if available_result.scalar_one_or_none() is None:
            raise SettingsTransferError(
                "Нельзя включить автовыдачу: добавьте товар в активный лот"
            )

    review_templates_changed = await collection_changed(
        "review_response_templates"
    )
    if future("review_response_enabled") and (
        changed("review_response_enabled") or review_templates_changed
    ):
        templates = await _future_collection(
            session,
            account_id,
            clean,
            "review_response_templates",
        )
        if not any(item.get("is_active") for item in templates):
            raise SettingsTransferError(
                "Нельзя включить ответы на отзывы без активного шаблона"
            )

    responder_rules_changed = await collection_changed(
        "auto_responder_rules"
    )
    if future("auto_responder_enabled") and (
        changed("auto_responder_enabled") or responder_rules_changed
    ):
        rules = await _future_collection(
            session,
            account_id,
            clean,
            "auto_responder_rules",
        )
        if not any(item.get("is_active") for item in rules):
            raise SettingsTransferError(
                "Нельзя включить автоответчик без активного правила"
            )

    chat_commands_changed = await collection_changed("chat_commands")
    if future("chat_commands_enabled") and (
        changed("chat_commands_enabled") or chat_commands_changed
    ):
        commands = await _future_collection(
            session,
            account_id,
            clean,
            "chat_commands",
        )
        if not any(item.get("is_active") for item in commands):
            raise SettingsTransferError(
                "Нельзя включить команды в чате без активной команды"
            )

    message_requirements = (
        (
            "welcome_message_enabled",
            "welcome_message_template",
            "welcome_message_image_id",
            "приветственное сообщение",
        ),
        (
            "offline_message_enabled",
            "offline_message_template",
            "offline_message_image_id",
            "офлайн-сообщение",
        ),
        (
            "confirmation_chat_message_enabled",
            "confirmation_chat_message_template",
            "confirmation_chat_message_image_id",
            "сообщение после подтверждения",
        ),
        (
            "auto_refund_message_enabled",
            "auto_refund_message_template",
            "auto_refund_message_image_id",
            "сообщение после автовозврата",
        ),
    )
    for enabled_field, text_field, image_field, label in message_requirements:
        if (
            future(enabled_field)
            and changed(enabled_field, text_field, image_field)
            and not (
                str(future(text_field) or "").strip()
                or future(image_field)
            )
        ):
            raise SettingsTransferError(
                f"Нельзя включить {label}: сначала добавьте текст или изображение"
            )


async def preview_import(account_id: int, payload: Any) -> list[ImportChange]:
    clean = normalize_payload(payload)
    async with get_session() as session:
        await _validate_prerequisites_in_session(session, account_id, clean)
        return await _build_changes_in_session(session, account_id, clean)


async def _apply_clean_payload_in_session(
    session: AsyncSession,
    account_id: int,
    clean: dict[str, Any],
) -> None:
    settings = await _get_or_create_settings(session, account_id)
    changed_collection_keys: set[str] = set()
    for key, incoming_items in clean["collections"].items():
        spec = COLLECTION_SPEC_BY_KEY[key]
        current_items = await _current_collection(session, account_id, spec)
        if _collection_changes(spec, current_items, incoming_items):
            changed_collection_keys.add(key)

    for field, value in clean["settings"].items():
        setattr(
            settings,
            field,
            _to_database_value(AccountSettings, field, value),
        )

    for key, incoming_items in clean["collections"].items():
        spec = COLLECTION_SPEC_BY_KEY[key]
        if key not in changed_collection_keys:
            continue
        await session.execute(
            delete(spec.model).where(spec.model.account_id == account_id)
        )
        for item in incoming_items:
            values = {
                field: _to_database_value(spec.model, field, value)
                for field, value in item.items()
            }
            session.add(spec.model(account_id=account_id, **values))
    await session.flush()


async def apply_import(account_id: int, payload: Any) -> list[ImportChange]:
    clean = normalize_payload(payload)
    async with get_session() as session:
        await _validate_prerequisites_in_session(session, account_id, clean)
        changes = await _build_changes_in_session(session, account_id, clean)
        if not changes:
            return []

        await _create_import_backup(session, account_id)
        await _apply_clean_payload_in_session(session, account_id, clean)
        return changes


async def list_import_backups(
    account_id: int,
) -> list[SettingsImportBackup]:
    async with get_session() as session:
        result = await session.execute(
            select(SettingsImportBackup)
            .where(SettingsImportBackup.account_id == account_id)
            .order_by(
                SettingsImportBackup.created_at.desc(),
                SettingsImportBackup.id.desc(),
            )
            .limit(MAX_IMPORT_BACKUPS)
        )
        return list(result.scalars())


async def restore_import_backup(
    account_id: int,
    backup_id: int,
) -> list[ImportChange]:
    async with get_session() as session:
        result = await session.execute(
            select(SettingsImportBackup).where(
                SettingsImportBackup.id == backup_id,
                SettingsImportBackup.account_id == account_id,
            )
        )
        backup = result.scalar_one_or_none()
        if backup is None:
            raise SettingsTransferError("Резервная копия настроек не найдена")
        try:
            clean = normalize_payload(json.loads(backup.payload_json))
        except (json.JSONDecodeError, SettingsTransferError) as exc:
            raise SettingsTransferError("Резервная копия настроек повреждена") from exc

        await _validate_prerequisites_in_session(session, account_id, clean)
        changes = await _build_changes_in_session(session, account_id, clean)
        if not changes:
            return []
        await _create_import_backup(
            session,
            account_id,
            reason="Перед восстановлением настроек",
        )
        await _apply_clean_payload_in_session(session, account_id, clean)
        return changes
