import asyncio
import json
import re
import logging
from html import escape
from datetime import datetime
from math import ceil
from typing import Any

from aiogram import Router, F, Bot
from aiogram.types import BufferedInputFile, Message, CallbackQuery, LinkPreviewOptions
from aiogram.fsm.context import FSMContext

from services.account_service import AccountService
from services.redis_locks import redis_lock_async
from services.settings_transfer import (
    COLLECTION_SPEC_BY_KEY,
    ImportChange,
    MAX_IMPORT_BYTES,
    SettingsTransferError,
    apply_import,
    build_export_payload,
    normalize_payload,
    parse_import_bytes,
    preview_import,
)
from telegram.keyboards.settings_import_export_kb import ImportExportKeyboards
from telegram.handlers.settings.ui import (
    settings_error,
    settings_screen,
    settings_text,
    show_settings_loading,
    show_settings_message_loading,
)
from telegram.locales import get_strings
from telegram.states import ImportExportSG, StateData
from telegram.file_message import file_delete_markup

logger = logging.getLogger("handlers.settings.import_export")

router = Router()
IMPORT_DIFF_PAGE_SIZE = 4
MAX_LOTS_PER_IMPORT = 100


def _funpay_account_link(account: Any) -> str:
    username = escape(str(account.username or "Аккаунт"))
    funpay_user_id = getattr(account, "funpay_user_id", None)
    if not funpay_user_id:
        return username
    safe_user_id = escape(str(funpay_user_id), quote=True)
    return (
        f'<a href="https://funpay.com/users/{safe_user_id}/">'
        f"{username}</a>"
    )


def _import_lots_prompt_text() -> str:
    return settings_text(
        "📥 Импорт лотов\n\n"
        "Загрузите JSON файл с лотами.\n"
        "Бот автоматически выставит их\n"
        "на вашем аккаунте FunPay."
    )


def _import_settings_prompt_text() -> str:
    return settings_text(
        "📥 Импорт настроек\n\n"
        "Отправьте файл настроек <code>.json</code>."
    )


def _export_lots_menu_text(active_count: int | None = None) -> str:
    body = f"📦 Активных лотов: <code>{active_count}</code>" if active_count else None
    return settings_screen("📤 Экспорт лотов", body)


def _export_settings_menu_text() -> str:
    return settings_screen("📤 Экспорт настроек")


def _export_lots_progress_text(total: int, processed: int) -> str:
    percent = int((processed / total) * 100) if total else 0
    return settings_text(
        "⏳ Экспорт лотов...\n\n"
        f"📦 Всего лотов: <code>{total}</code>\n"
        f"🔄 Обработано: "
        f"<code>{processed}/{total} ({percent}%)</code>"
    )


def _import_lots_progress_text(
    total: int,
    processed: int,
    created: int,
    skipped: int,
    errors: int,
) -> str:
    percent = int((processed / total) * 100) if total else 0
    return settings_text(
        "⏳ Импорт лотов...\n\n"
        f"📦 Всего лотов: <code>{total}</code>\n"
        f"🔄 Обработано: "
        f"<code>{processed}/{total} ({percent}%)</code>\n"
        f"✅ Создано: <code>{created}</code>\n"
        f"⏭️ Пропущено: <code>{skipped}</code>\n"
        f"❌ Ошибок: <code>{errors}</code>"
    )


def _import_lots_result_text(
    total: int,
    created: int,
    skipped: int,
    errors: int,
) -> str:
    status_emoji = "✅" if errors == 0 else "⚠️"
    return settings_text(
        f"{status_emoji} Импорт лотов завершён!\n\n"
        f"📦 Всего лотов: <code>{total}</code>\n"
        f"✅ Создано: <code>{created}</code>\n"
        f"⏭️ Пропущено: <code>{skipped}</code>\n"
        f"❌ Ошибок: <code>{errors}</code>"
    )


_FILE_HINT = "Отправьте файл, который бот сделал через экспорт."


def _export_lots_caption(
    account: Any,
    lots_count: int,
    include_secrets: bool,
) -> str:
    products = "с товарами" if include_secrets else "без товаров"
    return (
        f"📤 Экспорт лотов с аккаунта {_funpay_account_link(account)}\n"
        f"📦 Лотов: <code>{lots_count} ({products})</code>"
    )


def _export_settings_caption(account: Any, settings_count: int) -> str:
    return (
        f"📤 Экспорт настроек с аккаунта {_funpay_account_link(account)}\n"
        f"Настроек: <code>{settings_count}</code>"
    )


@router.callback_query(F.data.startswith(f"{ImportExportKeyboards.PREFIX_IE}:"))
async def handle_ie(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _route(callback, bot, state)


@router.message(ImportExportSG.waiting_import_lots_file)
@router.message(ImportExportSG.waiting_import_settings_file)
async def handle_file(message: Message, bot: Bot, state: FSMContext):
    await _handle_file(message, bot, state)


async def _route(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")

    long_operations = ["do_export_lots", "do_export_settings"]
    if len(parts) > 1 and parts[1] in long_operations:
        try:
            await callback.answer()
        except Exception:
            pass

    if len(parts) == 2:
        await _show_ie_menu(callback, bot, state)
    elif parts[1] == "import_lots":
        await _start_import_lots(callback, bot, state)
    elif parts[1] == "export_lots":
        await _show_export_lots(callback, bot, state)
    elif parts[1] == "toggle_secrets":
        await _toggle_export_secrets(callback, bot, state)
    elif parts[1] == "do_export_lots":
        await _do_export_lots(callback, bot, state)
    elif parts[1] == "import_settings":
        await _start_import_settings(callback, bot, state)
    elif parts[1] == "import_confirm":
        await _show_import_confirm(callback, bot, state)
    elif parts[1] == "import_diff":
        page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 1
        await _show_import_diff(callback, bot, state, page)
    elif parts[1] == "import_apply":
        await _apply_import_settings(callback, bot, state)
    elif parts[1] == "export_settings":
        await _show_export_settings(callback, bot)
    elif parts[1] == "do_export_settings":
        await _do_export_settings(callback, bot)
    if len(parts) > 1 and parts[1] not in long_operations:
        try:
            await callback.answer()
        except Exception:
            pass


async def _show_ie_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[1])
    user_id = callback.from_user.id
    s = get_strings(user_id)

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    await state.clear()
    await callback.message.edit_text(
        settings_screen(s.ie_menu_title),
        reply_markup=ImportExportKeyboards.ie_menu(account_id, s=s),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _start_import_lots(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[2])
    user_id = callback.from_user.id
    s = get_strings(user_id)
    await state.set_state(ImportExportSG.waiting_import_lots_file)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        _import_lots_prompt_text(),
        reply_markup=ImportExportKeyboards.import_lots_cancel(account_id, s=s),
    )


async def _toggle_export_secrets(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id

    data = await state.get_data()
    current = data.get(StateData.SETTINGS_EXPORT_INCLUDE_SECRETS, False)

    new_value = not current
    await state.update_data({StateData.SETTINGS_EXPORT_INCLUDE_SECRETS: new_value})

    await _show_export_lots(
        callback,
        bot,
        state,
        lots_count=data.get(StateData.SETTINGS_EXPORT_LOTS_COUNT),
        show_loader=False,
    )


async def _show_export_lots(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    *,
    lots_count: int | None = None,
    show_loader: bool = True,
):
    account_id = int(callback.data.split(":")[2])
    user_id = callback.from_user.id
    s = get_strings(user_id)

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        return

    if lots_count is None:
        if show_loader:
            await show_settings_loading(callback)
        lots = await _get_account_lots(account)
        lots_count = len(lots) if lots else 0
        await state.update_data({
            StateData.SETTINGS_EXPORT_LOTS_COUNT: lots_count,
        })

    data = await state.get_data()
    include_secrets = data.get(StateData.SETTINGS_EXPORT_INCLUDE_SECRETS, False)

    await callback.message.edit_text(
        _export_lots_menu_text(lots_count),
        reply_markup=ImportExportKeyboards.export_lots(account_id, lots_count, include_secrets, s=s),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _do_export_lots(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[2])
    user_id = callback.from_user.id

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        return

    data = await state.get_data()
    include_secrets = data.get(StateData.SETTINGS_EXPORT_INCLUDE_SECRETS, False)
    cached_count = int(data.get(StateData.SETTINGS_EXPORT_LOTS_COUNT) or 0)
    menu_message = callback.message

    async def show(text: str) -> None:
        try:
            await menu_message.edit_text(text, reply_markup=None)
        except Exception as error:
            if "message is not modified" not in str(error).lower():
                logger.info("Export progress not shown: %s", type(error).__name__)

    async def fail(reason: str) -> None:
        await bot.send_message(menu_message.chat.id, settings_error(reason))
        await _show_export_lots(callback, bot, state, lots_count=cached_count, show_loader=False)

    await show(_export_lots_progress_text(0, 0))

    try:
        from services.encryption_service import get_encryption_service
        from funpay_api.account import Account, parse_proxy

        encryption = get_encryption_service()
        golden_key = encryption.decrypt(account.golden_key_encrypted)
        proxy = None
        if account.proxy_encrypted:
            proxy = parse_proxy(encryption.decrypt(account.proxy_encrypted))
        fp_account = Account(golden_key=golden_key, proxy=proxy)

        def load_active_lot_ids() -> list[int]:
            fp_account.get()
            return [
                int(lot["lot_id"])
                for lot in fp_account.get_lots()
                if lot.get("lot_id") and lot.get("active", True)
            ]

        lot_ids = await asyncio.to_thread(load_active_lot_ids)
    except Exception:
        logger.exception("Lot export: could not list lots of account %s", account_id)
        await fail("Не удалось получить список лотов")
        return

    if not lot_ids:
        await fail("Лоты не найдены")
        return

    exported_lots: list[dict] = []
    total = len(lot_ids)
    errors = 0
    last_shown = -1
    for processed, lot_id in enumerate(lot_ids, start=1):
        try:
            lot_fields = await asyncio.to_thread(fp_account.get_lot_fields, lot_id)
        except Exception as error:
            errors += 1
            logger.warning("Lot export: lot %s skipped: %s", lot_id, type(error).__name__)
            lot_fields = None
        if lot_fields:
            if not include_secrets and "secrets" in lot_fields:
                lot_fields["secrets"] = None
                if "fields" in lot_fields and "fields[secrets]" in lot_fields["fields"]:
                    lot_fields["fields"]["fields[secrets]"] = ""
            exported_lots.append(lot_fields)
        percent = processed * 100 // total
        if percent != last_shown and (percent % 2 == 0 or processed == total):
            last_shown = percent
            await show(_export_lots_progress_text(total, processed))

    if not exported_lots:
        await fail("Не удалось экспортировать лоты")
        return

    date_str = datetime.utcnow().strftime("%Y-%m-%d")
    filename = f"{account.username}_lots_{date_str}.json"
    payload = json.dumps(exported_lots, ensure_ascii=False, indent=2).encode("utf-8")
    try:
        await bot.send_document(
            menu_message.chat.id,
            BufferedInputFile(payload, filename=filename),
            caption=_export_lots_caption(account, len(exported_lots), include_secrets),
            parse_mode="HTML",
            reply_markup=file_delete_markup(),
        )
    except Exception:
        logger.exception("Lot export: file for account %s not sent", account_id)
        await fail("Не удалось отправить файл")
        return
    logger.info(
        "Lot export done: account=%s lots=%s errors=%s",
        account_id, len(exported_lots), errors,
    )
    await _show_export_lots(callback, bot, state, lots_count=cached_count, show_loader=False)


def _display_transfer_value(value: Any, value_type: str = "plain") -> str:
    if value_type == "image":
        values = value.values() if isinstance(value, dict) else (value,)
        return "Установлено" if any(values) else "Не установлено"

    if value_type in {"seconds_range", "hours_range"}:
        values = list(value.values()) if isinstance(value, dict) else [value]
        values = [item for item in values if item is not None]
        if not values:
            return "Не задано"
        unit = "сек." if value_type == "seconds_range" else "ч."
        minimum = values[0]
        maximum = max(minimum, values[-1])  # 0 as the upper bound means «no random delay»
        if minimum == 0 and maximum == 0:
            return "Нет"
        if minimum == maximum:
            return f"{minimum} {unit}"
        return f"{minimum}–{maximum} {unit}"

    if isinstance(value, bool):
        return "Включено" if value else "Выключено"
    if value is None or value == "":
        return "Не задано"
    if isinstance(value, str) and value.startswith("["):
        try:
            value = json.loads(value)
        except ValueError:
            pass
    if isinstance(value, str) and re.match(r"\d{4}-\d\d-\d\dT\d\d:", value):
        year, month, day = value[:10].split("-")
        value = f"{day}.{month}.{year}"
    if isinstance(value, (list, tuple)):
        text = ", ".join(str(item) for item in value) or "Не задано"
    else:
        text = str(value)
    text = " ".join(text.split())
    return text if len(text) <= 140 else f"{text[:137]}…"


def _collection_groups(
    change: ImportChange,
    item: dict[str, Any],
) -> list[tuple[str, Any, str]]:
    spec = COLLECTION_SPEC_BY_KEY[change.collection_key]
    selected = set(change.changed_fields or spec.fields)
    groups: list[tuple[str, Any, str]] = []
    consumed: set[str] = set()

    group_definitions = (
        (("image_id", "telegram_file_id"), "Изображение", "image"),
        (
            ("response_delay", "response_delay_max"),
            "Задержка",
            "seconds_range",
        ),
    )
    for fields, label, value_type in group_definitions:
        present = tuple(field for field in fields if field in spec.fields)
        if not present or not selected.intersection(present):
            continue
        groups.append(
            (
                label,
                {field: item.get(field) for field in present},
                value_type,
            )
        )
        consumed.update(present)

    for field in spec.fields:
        if field in consumed or field not in selected:
            continue
        groups.append(
            (
                spec.field_labels.get(field, field),
                item.get(field),
                "plain",
            )
        )
    return groups


def _render_import_change(index: int, change: ImportChange) -> str:
    title = (
        f"{index}. <b>{escape(change.section)}</b>\n"
        f"{escape(change.label)}"
    )
    if change.action == "remove":
        return f"{title}\n<code>Будет удалено</code>"

    if change.collection_key:
        new_item = change.new_value or {}
        new_groups = _collection_groups(change, new_item)
        if change.action == "add":
            details = [
                f"• {escape(label)}: "
                f"<code>{escape(_display_transfer_value(value, value_type))}</code>"
                for label, value, value_type in new_groups
            ]
            return "\n".join([title, "<code>Будет добавлено</code>", *details])

        old_groups = {
            label: (value, value_type)
            for label, value, value_type in _collection_groups(
                change,
                change.old_value or {},
            )
        }
        details = []
        for label, new_value, value_type in new_groups:
            old_value, old_type = old_groups.get(label, (None, value_type))
            old_text = escape(_display_transfer_value(old_value, old_type))
            new_text = escape(_display_transfer_value(new_value, value_type))
            details.append(
                f"• {escape(label)}: <code>{old_text}</code> → "
                f"<code>{new_text}</code>"
            )
        return "\n".join([title, *details])

    old_text = escape(
        _display_transfer_value(change.old_value, change.value_type)
    )
    new_text = escape(
        _display_transfer_value(change.new_value, change.value_type)
    )
    return f"{title}\n<code>{old_text}</code> → <code>{new_text}</code>"


def _import_confirmation_text(filename: str, changes_count: int) -> str:
    safe_filename = escape(filename)
    if changes_count == 0:
        return settings_text(
            "✅ Изменения не требуются\n\n"
            f"Файл: <code>{safe_filename}</code>\n\n"
            "Настройки в файле уже совпадают с текущими."
        )
    return settings_text(
        "⚠️ Подтверждение импорта\n\n"
        f"Файл: <code>{safe_filename}</code>\n\n"
        f"Будет применено изменений: <code>{changes_count}</code>."
    )


async def _start_import_settings(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[2])
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    await state.set_state(ImportExportSG.waiting_import_settings_file)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        _import_settings_prompt_text(),
        reply_markup=ImportExportKeyboards.import_settings_cancel(account_id, s=s),
    )


async def _show_import_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[2])
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    data = await state.get_data()
    import_data = data.get("import_settings_data")

    if not import_data:
        await callback.answer(s.err_not_found, show_alert=True)
        return

    try:
        changes = await preview_import(account_id, import_data)
    except SettingsTransferError as exc:
        await callback.message.edit_text(
            settings_error(str(exc)),
            reply_markup=ImportExportKeyboards.import_settings_cancel(
                account_id,
                s=s,
            ),
        )
        return

    filename = data.get("import_settings_filename", "settings.json")
    await callback.message.edit_text(
        _import_confirmation_text(filename, len(changes)),
        reply_markup=ImportExportKeyboards.import_settings_confirm(
            account_id,
            has_changes=bool(changes),
            s=s,
        ),
    )


async def _show_import_diff(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    page: int = 1,
):
    account_id = int(callback.data.split(":")[2])
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    data = await state.get_data()
    import_data = data.get("import_settings_data")

    if not import_data:
        await callback.answer(s.err_not_found, show_alert=True)
        return

    try:
        changes = await preview_import(account_id, import_data)
    except SettingsTransferError as exc:
        await callback.message.edit_text(
            settings_error(str(exc)),
            reply_markup=ImportExportKeyboards.import_settings_cancel(
                account_id,
                s=s,
            ),
        )
        return

    if not changes:
        await callback.message.edit_text(
            _import_confirmation_text(
                data.get("import_settings_filename", "settings.json"),
                0,
            ),
            reply_markup=ImportExportKeyboards.import_settings_confirm(
                account_id,
                has_changes=False,
                s=s,
            ),
        )
        return

    total_pages = max(1, ceil(len(changes) / IMPORT_DIFF_PAGE_SIZE))
    page = min(max(1, page), total_pages)
    start = (page - 1) * IMPORT_DIFF_PAGE_SIZE
    page_changes = changes[start:start + IMPORT_DIFF_PAGE_SIZE]
    rendered_changes = [
        _render_import_change(start + index, change)
        for index, change in enumerate(page_changes, 1)
    ]
    text = settings_text(
        "📋 Изменения перед импортом\n\n"
        f"Всего изменений: <code>{len(changes)}</code>\n"
        f"Страница: <code>{page}/{total_pages}</code>\n\n"
        + "\n\n".join(rendered_changes)
    )

    await callback.message.edit_text(
        text,
        reply_markup=ImportExportKeyboards.import_diff_back(
            account_id,
            page=page,
            total_pages=total_pages,
            s=s,
        ),
    )


async def _apply_import_settings(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[2])
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    data = await state.get_data()
    import_data = data.get("import_settings_data")

    if not import_data:
        await callback.answer(s.err_not_found, show_alert=True)
        return

    await show_settings_loading(callback)
    try:
        changes = await apply_import(account_id, import_data)
    except SettingsTransferError as exc:
        await callback.message.edit_text(
            settings_error(str(exc)),
            reply_markup=ImportExportKeyboards.import_settings_cancel(
                account_id,
                s=s,
            ),
        )
        return
    except Exception:
        logger.exception("Failed to import settings for account %s", account_id)
        await callback.message.edit_text(
            settings_error("Не удалось применить настройки"),
            reply_markup=ImportExportKeyboards.import_settings_cancel(
                account_id,
                s=s,
            ),
        )
        return

    await state.clear()
    if not changes:
        result_text = (
            "✅ Изменения не требуются\n\n"
            "Настройки в файле уже совпадают с текущими."
        )
    else:
        result_text = (
            "✅ Настройки импортированы\n\n"
            f"Применено изменений: <code>{len(changes)}</code>."
        )
    await callback.message.edit_text(
        settings_text(result_text),
        reply_markup=ImportExportKeyboards.import_settings_result(account_id, s=s),
    )


async def _show_export_settings(callback: CallbackQuery, bot: Bot):
    account_id = int(callback.data.split(":")[2])
    user_id = callback.from_user.id
    s = get_strings(user_id)

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    await callback.message.edit_text(
        _export_settings_menu_text(),
        reply_markup=ImportExportKeyboards.export_settings(account_id, s=s),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _do_export_settings(callback: CallbackQuery, bot: Bot):
    account_id = int(callback.data.split(":")[2])
    user_id = callback.from_user.id
    s = get_strings(user_id)

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.message.edit_text(settings_error("Аккаунт не найден"))
        return

    await show_settings_loading(callback)
    try:
        export_data = await build_export_payload(account_id)
    except Exception:
        logger.exception("Failed to export settings for account %s", account_id)
        await callback.message.edit_text(
            settings_error("Не удалось подготовить файл настроек"),
            reply_markup=ImportExportKeyboards.export_settings(account_id, s=s),
        )
        return

    date_str = datetime.utcnow().strftime("%Y-%m-%d")
    filename = f"{account.username}_settings_{date_str}.json"

    file_data = json.dumps(export_data, ensure_ascii=False, indent=2)
    file_obj = BufferedInputFile(file_data.encode("utf-8"), filename=filename)

    await bot.send_document(
        callback.message.chat.id,
        file_obj,
        caption=_export_settings_caption(
            account,
            len(export_data["settings"]),
        ),
        parse_mode="HTML",
        reply_markup=file_delete_markup(),
    )
    await _show_export_settings(callback, bot)


async def _handle_file(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    current_state = await state.get_state()
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    is_settings_import = (
        current_state == ImportExportSG.waiting_import_settings_file.state
    )

    if not account_id:
        await state.clear()
        return

    cancel_kb = (
        ImportExportKeyboards.import_settings_cancel(account_id, s=s)
        if is_settings_import
        else ImportExportKeyboards.import_lots_cancel(account_id, s=s)
    )

    if not message.document:
        err_text = settings_error("Нужен файл .json", _FILE_HINT)
        if prompt_msg_id:
            await bot.edit_message_text(
                err_text,
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=cancel_kb,
            )
        else:
            await message.answer(err_text, reply_markup=cancel_kb)
        return
    if (
        message.document.file_size is not None
        and message.document.file_size > MAX_IMPORT_BYTES
    ):
        err_text = settings_error("Файл больше 2 МБ", _FILE_HINT)
        if prompt_msg_id:
            await bot.edit_message_text(
                err_text,
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=cancel_kb,
            )
        else:
            await message.answer(err_text, reply_markup=cancel_kb)
        return

    _, loading_message_id = await show_settings_message_loading(
        message,
        bot=bot,
        prompt_message_id=prompt_msg_id,
    )
    prompt_msg_id = loading_message_id

    try:
        file_info = await bot.get_file(message.document.file_id)
        downloaded = await bot.download_file(file_info.file_path)
        if hasattr(downloaded, "seek"):
            downloaded.seek(0)
        raw_content = (
            downloaded.read()
            if hasattr(downloaded, "read")
            else downloaded
        )
        if not isinstance(raw_content, (bytes, bytearray)):
            raise TypeError("Unsupported Telegram file payload")
        raw_content = bytes(raw_content)
        if len(raw_content) > MAX_IMPORT_BYTES:
            raise SettingsTransferError("Файл больше 2 МБ")
        if is_settings_import:
            content = parse_import_bytes(raw_content)
        else:
            content = json.loads(raw_content.decode("utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        err_text = settings_error("Файл не подходит или повреждён", _FILE_HINT)
        if prompt_msg_id:
            await bot.edit_message_text(err_text, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=cancel_kb)
        else:
            await message.answer(err_text, reply_markup=cancel_kb)
        return
    except SettingsTransferError as exc:
        err_text = settings_error(str(exc), _FILE_HINT)
        if prompt_msg_id:
            await bot.edit_message_text(
                err_text,
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=cancel_kb,
            )
        else:
            await message.answer(err_text, reply_markup=cancel_kb)
        return
    except Exception as e:
        logger.error("File download error: %s", e)
        err_text = settings_error("Не удалось загрузить файл")
        if prompt_msg_id:
            await bot.edit_message_text(err_text, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=cancel_kb)
        else:
            await message.answer(err_text, reply_markup=cancel_kb)
        return

    processed = False
    if current_state == ImportExportSG.waiting_import_lots_file.state:
        async with redis_lock_async(
            f"settings:lots-import:{account_id}",
            ttl=900,
            wait=0,
        ) as acquired:
            if not acquired:
                await bot.edit_message_text(
                    settings_error(
                        "Импорт лотов уже выполняется",
                        "Дождитесь его завершения и попробуйте снова.",
                    ),
                    chat_id=message.chat.id,
                    message_id=prompt_msg_id,
                    reply_markup=cancel_kb,
                )
                return
            processed = await _process_import_lots(
                message,
                bot,
                state,
                account_id,
                content,
                prompt_msg_id,
            )
    elif current_state == ImportExportSG.waiting_import_settings_file.state:
        processed = await _process_import_settings(
            message,
            bot,
            state,
            account_id,
            content,
            prompt_msg_id,
        )
    if processed:
        try:
            await bot.delete_message(message.chat.id, message.message_id)
        except Exception:
            pass


async def _process_import_lots(
    message: Message,
    bot: Bot,
    state: FSMContext,
    account_id: int,
    content,
    prompt_msg_id: int = None,
) -> bool:
    user_id = message.from_user.id
    s = get_strings(user_id)

    if not isinstance(content, list):
        err_text = settings_error("В файле нет лотов", _FILE_HINT)
        err_kb = ImportExportKeyboards.import_lots_cancel(account_id, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(err_text, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=err_kb)
        else:
            await message.answer(err_text, reply_markup=err_kb)
        return False

    total = len(content)
    if total == 0:
        err_text = settings_error("В файле нет лотов", _FILE_HINT)
        err_kb = ImportExportKeyboards.import_lots_cancel(account_id, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(err_text, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=err_kb)
        else:
            await message.answer(err_text, reply_markup=err_kb)
        return False
    if total > MAX_LOTS_PER_IMPORT:
        err_text = settings_error(
            f"В одном файле можно импортировать не больше "
            f"{MAX_LOTS_PER_IMPORT} лотов"
        )
        err_kb = ImportExportKeyboards.import_lots_cancel(account_id, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(
                err_text,
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=err_kb,
            )
        else:
            await message.answer(err_text, reply_markup=err_kb)
        return False

    fingerprints: set[str] = set()
    for index, lot_data in enumerate(content, 1):
        if not isinstance(lot_data, dict):
            err_text = settings_error(
                f"Запись лота №{index} повреждена", _FILE_HINT
            )
            err_kb = ImportExportKeyboards.import_lots_cancel(account_id, s=s)
            if prompt_msg_id:
                await bot.edit_message_text(
                    err_text,
                    chat_id=message.chat.id,
                    message_id=prompt_msg_id,
                    reply_markup=err_kb,
                )
            else:
                await message.answer(err_text, reply_markup=err_kb)
            return False
        if not lot_data.get("node_id"):
            err_text = settings_error(
                f"В записи лота №{index} не заполнена категория", _FILE_HINT
            )
            err_kb = ImportExportKeyboards.import_lots_cancel(account_id, s=s)
            if prompt_msg_id:
                await bot.edit_message_text(
                    err_text,
                    chat_id=message.chat.id,
                    message_id=prompt_msg_id,
                    reply_markup=err_kb,
                )
            else:
                await message.answer(err_text, reply_markup=err_kb)
            return False
        serialized_lot = json.dumps(
            lot_data,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        if len(serialized_lot.encode("utf-8")) > 100_000:
            err_text = settings_error(
                f"Запись лота №{index} слишком большая", _FILE_HINT
            )
            err_kb = ImportExportKeyboards.import_lots_cancel(account_id, s=s)
            if prompt_msg_id:
                await bot.edit_message_text(
                    err_text,
                    chat_id=message.chat.id,
                    message_id=prompt_msg_id,
                    reply_markup=err_kb,
                )
            else:
                await message.answer(err_text, reply_markup=err_kb)
            return False
        if serialized_lot in fingerprints:
            err_text = settings_error(
                f"Запись лота №{index} повторяется в файле", _FILE_HINT
            )
            err_kb = ImportExportKeyboards.import_lots_cancel(account_id, s=s)
            if prompt_msg_id:
                await bot.edit_message_text(
                    err_text,
                    chat_id=message.chat.id,
                    message_id=prompt_msg_id,
                    reply_markup=err_kb,
                )
            else:
                await message.answer(err_text, reply_markup=err_kb)
            return False
        fingerprints.add(serialized_lot)

    await state.clear()

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        if prompt_msg_id:
            await bot.edit_message_text(s.err_account_not_found, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await message.answer(s.err_account_not_found)
        return False

    progress_text = _import_lots_progress_text(
        total,
        processed=0,
        created=0,
        skipped=0,
        errors=0,
    )
    if prompt_msg_id:
        await bot.edit_message_text(progress_text, chat_id=message.chat.id, message_id=prompt_msg_id)
        progress_chat_id = message.chat.id
        progress_message_id = prompt_msg_id
    else:
        progress_msg = await message.answer(progress_text)
        progress_chat_id = progress_msg.chat.id
        progress_message_id = progress_msg.message_id

    try:
        from services.encryption_service import get_encryption_service
        from funpay_api.account import Account, parse_proxy
        encryption = get_encryption_service()
        golden_key = encryption.decrypt(account.golden_key_encrypted)
        proxy = None
        if account.proxy_encrypted:
            proxy = parse_proxy(encryption.decrypt(account.proxy_encrypted))

        fp_account = Account(golden_key=golden_key, proxy=proxy)
        await asyncio.to_thread(fp_account.get)

        created = 0
        skipped = 0
        errors = 0
        processed = 0

        for lot_data in content:
            processed += 1

            result = await asyncio.to_thread(
                fp_account.create_lot,
                lot_data,
            )

            if result.get("success"):
                created += 1
            else:
                error_msg = result.get("error", "Unknown error")
                logger.warning(f"Failed to create lot: {error_msg}")
                errors += 1

            if processed % 3 == 0 or processed == total:
                try:
                    await bot.edit_message_text(
                        _import_lots_progress_text(
                            total,
                            processed,
                            created,
                            skipped,
                            errors,
                        ),
                        chat_id=progress_chat_id,
                        message_id=progress_message_id,
                    )
                except Exception:
                    pass

            if processed < total:
                await asyncio.sleep(1)

    except Exception as e:
        logger.error(f"Import lots error: {e}")
        await bot.edit_message_text(
            settings_error("Не удалось импортировать лоты"),
            chat_id=progress_chat_id,
            message_id=progress_message_id,
            reply_markup=ImportExportKeyboards.import_lots_result(
                account_id,
                s=s,
            ),
        )
        return False

    await bot.edit_message_text(
        _import_lots_result_text(total, created, skipped, errors),
        chat_id=progress_chat_id,
        message_id=progress_message_id,
        reply_markup=ImportExportKeyboards.import_lots_result(account_id, s=s),
    )
    return errors == 0 and skipped == 0


async def _process_import_settings(
    message: Message,
    bot: Bot,
    state: FSMContext,
    account_id: int,
    content,
    prompt_msg_id: int = None,
) -> bool:
    user_id = message.from_user.id
    s = get_strings(user_id)

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        err_text = settings_error("Аккаунт не найден")
        err_kb = ImportExportKeyboards.import_settings_cancel(account_id, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(err_text, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=err_kb)
        else:
            await message.answer(err_text, reply_markup=err_kb)
        return False

    try:
        clean_data = normalize_payload(content)
        changes = await preview_import(account_id, clean_data)
    except SettingsTransferError as exc:
        err_text = settings_error(str(exc), _FILE_HINT)
        err_kb = ImportExportKeyboards.import_settings_cancel(account_id, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(
                err_text,
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=err_kb,
            )
        else:
            await message.answer(err_text, reply_markup=err_kb)
        return False
    except Exception:
        logger.exception("Failed to preview settings import for account %s", account_id)
        err_text = settings_error("Не удалось проверить файл настроек")
        err_kb = ImportExportKeyboards.import_settings_cancel(account_id, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(
                err_text,
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=err_kb,
            )
        else:
            await message.answer(err_text, reply_markup=err_kb)
        return False

    filename = (
        message.document.file_name
        if message.document and message.document.file_name
        else "settings.json"
    )
    await state.update_data(
        import_settings_data=clean_data,
        import_settings_filename=filename,
    )
    text = _import_confirmation_text(filename, len(changes))
    kb = ImportExportKeyboards.import_settings_confirm(
        account_id,
        has_changes=bool(changes),
        s=s,
    )
    if prompt_msg_id:
        await bot.edit_message_text(
            text,
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=kb,
        )
    else:
        await message.answer(text, reply_markup=kb)
    return True


async def _get_account_lots(account) -> list:
    try:
        from services.encryption_service import get_encryption_service
        from funpay_api.account import Account, parse_proxy

        encryption = get_encryption_service()
        golden_key = encryption.decrypt(account.golden_key_encrypted)
        proxy = None
        if account.proxy_encrypted:
            proxy = parse_proxy(encryption.decrypt(account.proxy_encrypted))

        fp_account = Account(golden_key=golden_key, proxy=proxy)

        def _load_lots():
            fp_account.get()
            return fp_account.get_lots()

        lots = await asyncio.to_thread(_load_lots)
        return lots if lots else []
    except Exception as e:
        logger.error(f"Failed to get lots for account {account.id}: {e}")
        return []
