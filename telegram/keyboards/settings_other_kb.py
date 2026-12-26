from telegram.keyboards.ui import finalize_settings_markup
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from telegram.locales import ru as _ru
from telegram.instructions import with_instruction


TIMEZONES = [
    (-8.0,  "UTC−8",    "Лос-Анджелес, Ванкувер"),
    (-7.0,  "UTC−7",    "Денвер, Феникс"),
    (-6.0,  "UTC−6",    "Чикаго, Мехико"),
    (-5.0,  "UTC−5",    "Нью-Йорк, Торонто"),
    (-4.0,  "UTC−4",    "Галифакс, Сантьяго"),
    (-3.0,  "UTC−3",    "Буэнос-Айрес, Бразилиа"),
    ( 0.0,  "UTC+0",    "Лондон, Дублин"),
    ( 1.0,  "UTC+1",    "Берлин, Париж, Варшава"),
    ( 2.0,  "UTC+2",    "Калининград, Киев, Хельсинки"),
    ( 3.0,  "UTC+3",    "Москва, Минск"),
    ( 4.0,  "UTC+4",    "Самара, Баку, Дубай"),
    ( 5.0,  "UTC+5",    "Екатеринбург, Ташкент"),
    ( 5.5,  "UTC+5:30", "Дели, Мумбаи"),
    ( 6.0,  "UTC+6",    "Омск, Алматы, Астана"),
    ( 7.0,  "UTC+7",    "Новосибирск, Красноярск, Бангкок"),
    ( 8.0,  "UTC+8",    "Иркутск, Пекин, Сингапур"),
    ( 9.0,  "UTC+9",    "Якутск, Токио, Сеул"),
    (10.0,  "UTC+10",   "Владивосток, Хабаровск, Сидней"),
    (11.0,  "UTC+11",   "Магадан, Сахалин"),
    (12.0,  "UTC+12",   "Камчатка, Окленд"),
]


def tz_label(offset: float) -> str:
    for off, label, cities in TIMEZONES:
        if off == offset:
            return f"{label} ({cities})"
    sign = "+" if offset >= 0 else ""
    return f"UTC{sign}{offset}"


class OtherKeyboards:
    PREFIX = "set_ot"
    PREFIX_VACATION = "set_vc"

    @staticmethod
    def lang_menu(account_id: int, current_lang: str = "ru", s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        langs = [
            ("ru", "🇷🇺"),
            ("en", "🇺🇸"),
            ("uk", "🇺🇦"),
        ]
        row = []
        for code, label in langs:
            row.append(InlineKeyboardButton(
                text=label,
                callback_data=f"{OtherKeyboards.PREFIX}:set_lang:{account_id}:{code}",
                style="success" if code == current_lang else None,
            ))
        builder.row(*row)
        builder.row(InlineKeyboardButton(
            text=s.btn_back,
            callback_data=f"{OtherKeyboards.PREFIX}:back:{account_id}",
        ))
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def other_menu(
        account_id: int,
        timezone_offset: float = 3.0,
        s=None,
        vacation_enabled: bool = False,
        instructions_enabled: bool = True,
    ) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.other_lang,
            callback_data=f"{OtherKeyboards.PREFIX}:lang:{account_id}",
        )
        builder.button(
            text=s.other_vacation,
            callback_data=f"{OtherKeyboards.PREFIX}:vacation:{account_id}",
            style="success" if vacation_enabled else "danger",
        )
        for off, label, _ in TIMEZONES:
            if off == timezone_offset:
                tz_btn_label = s.other_timezone_btn.format(label=label)
                break
        else:
            sign = "+" if timezone_offset >= 0 else ""
            tz_btn_label = s.other_timezone_btn.format(label=f"UTC{sign}{timezone_offset}")
        builder.button(
            text=tz_btn_label,
            callback_data=f"{OtherKeyboards.PREFIX}:timezone:{account_id}",
        )
        builder.button(
            text=s.other_instruction,
            callback_data=f"{OtherKeyboards.PREFIX}:instruction:{account_id}",
            style="success" if instructions_enabled else "danger",
        )
        builder.button(
            text=s.btn_back,
            callback_data=f"set:back:{account_id}",
        )
        builder.adjust(2, 2, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def timezone_picker(account_id: int, current_offset: float, page: int = 1, per_page: int = 6) -> InlineKeyboardMarkup:
        builder = InlineKeyboardBuilder()
        total = len(TIMEZONES)
        total_pages = (total + per_page - 1) // per_page
        page = max(1, min(page, total_pages))
        start = (page - 1) * per_page
        end = min(start + per_page, total)

        for i in range(start, end):
            off, label, cities = TIMEZONES[i]
            builder.row(InlineKeyboardButton(
                text=f"{label} — {cities}",
                callback_data=f"{OtherKeyboards.PREFIX}:tz_pick:{account_id}:{i}",
                style="success" if off == current_offset else None,
            ))

        if total_pages > 1:
            prev_page = max(1, page - 1)
            next_page = min(total_pages, page + 1)
            nav = [
                InlineKeyboardButton(
                    text="◀️",
                    callback_data=f"{OtherKeyboards.PREFIX}:tz_page:{account_id}:{prev_page}",
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(
                    text=f"{page} / {total_pages}",
                    callback_data=(
                        f"{OtherKeyboards.PREFIX}:tz_page_input:"
                        f"{account_id}:{total_pages}:{page}"
                    ),
                ),
                InlineKeyboardButton(
                    text="▶️",
                    callback_data=f"{OtherKeyboards.PREFIX}:tz_page:{account_id}:{next_page}",
                    style="primary" if page < total_pages else None,
                ),
            ]
            builder.row(*nav)

        builder.row(InlineKeyboardButton(
            text="‹ Назад",
            callback_data=f"{OtherKeyboards.PREFIX}:back:{account_id}",
        ))
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def timezone_page_input_cancel(
        account_id: int,
        current_page: int,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=(
                f"{OtherKeyboards.PREFIX}:tz_page:"
                f"{account_id}:{current_page}"
            ),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    @with_instruction("vacation")
    def vacation_menu(
        account_id: int,
        enabled: bool,
        deactivate_lots: bool,
        reply_enabled: bool,
        reply_text_set: bool,
        mute_notifications: bool,
        accumulate_messages: bool,
        pause_automations: bool,
    ) -> InlineKeyboardMarkup:
        builder = InlineKeyboardBuilder()

        toggle = "⏸ Завершить отпуск" if enabled else "▶️ Начать отпуск"
        builder.button(
            text=toggle,
            callback_data=f"{OtherKeyboards.PREFIX_VACATION}:toggle:{account_id}",
            style="danger" if enabled else "success",
        )

        lots_s  = "Включено" if deactivate_lots else "Выключено"
        reply_s = "Включено" if reply_enabled else "Выключено"
        accum_s = "Включено" if accumulate_messages else "Выключено"
        auto_s  = "Включено" if pause_automations else "Выключено"

        builder.button(
            text=f"🙈 Деактивировать лоты        {lots_s}",
            callback_data=f"{OtherKeyboards.PREFIX_VACATION}:lots:{account_id}",
        )
        builder.button(
            text=f"💬 Автоответ на сообщения  {reply_s}",
            callback_data=f"{OtherKeyboards.PREFIX_VACATION}:reply:{account_id}",
        )

        builder.button(
            text="✉️ Текст автоответа",
            callback_data=f"{OtherKeyboards.PREFIX_VACATION}:reply_menu:{account_id}",
        )

        builder.button(
            text=(
                "▶️ Запустить уведомления"
                if mute_notifications
                else "⏸ Отключить уведомления"
            ),
            callback_data=f"{OtherKeyboards.PREFIX_VACATION}:notif:{account_id}",
            style="success" if mute_notifications else "danger",
        )

        builder.button(
            text=f"📬 Накопительное сообщение  {accum_s}",
            callback_data=f"{OtherKeyboards.PREFIX_VACATION}:accumulate:{account_id}",
        )

        builder.button(
            text=f"🤖 Пауза автоматизации       {auto_s}",
            callback_data=f"{OtherKeyboards.PREFIX_VACATION}:auto:{account_id}",
        )
        builder.button(
            text="‹ Назад",
            callback_data=f"{OtherKeyboards.PREFIX}:back:{account_id}",
        )
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def vacation_reply_text_menu(
        account_id: int,
        cooldown: int,
        cooldown_max: int | None = None,
        *,
        has_text: bool = False,
        has_custom: bool = False,
    ) -> InlineKeyboardMarkup:
        builder = InlineKeyboardBuilder()
        builder.button(
            text="✏️ Изменить текст" if has_text else "➕ Добавить текст",
            callback_data=f"{OtherKeyboards.PREFIX_VACATION}:reply_text:{account_id}",
        )
        if has_custom:
            builder.button(
                text="↩️ Сбросить",
                callback_data=f"{OtherKeyboards.PREFIX_VACATION}:reply_reset:{account_id}",
                style="danger",
            )
        cooldown_label = (
            f"{cooldown}–{cooldown_max} ч"
            if cooldown_max and cooldown_max > cooldown
            else f"{cooldown} ч"
        )
        builder.button(
            text=f"⏱ Перерыв: {cooldown_label}",
            callback_data=f"{OtherKeyboards.PREFIX_VACATION}:cooldown:{account_id}",
        )
        builder.button(
            text="‹ Назад",
            callback_data=f"{OtherKeyboards.PREFIX_VACATION}:menu:{account_id}",
        )
        builder.adjust(2 if has_custom else 1, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def vacation_reply_cancel(account_id: int) -> InlineKeyboardMarkup:
        builder = InlineKeyboardBuilder()
        builder.button(
            text="‹ Отмена",
            callback_data=f"{OtherKeyboards.PREFIX_VACATION}:reply_menu:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def vacation_cooldown_picker(
        account_id: int,
        current: int,
        current_max: int | None = None,
    ) -> InlineKeyboardMarkup:
        builder = InlineKeyboardBuilder()
        presets = [1, 4, 8, 12, 24]
        is_random = bool(current_max and current_max > current)
        row = []
        for h in presets:
            row.append(InlineKeyboardButton(
                text=f"{h} ч",
                callback_data=f"{OtherKeyboards.PREFIX_VACATION}:cooldown_set:{account_id}:{h}",
                style="success" if not is_random and h == current else None,
            ))
            if len(row) == 3:
                builder.row(*row)
                row = []
        if row:
            builder.row(*row)
        is_custom = not is_random and current not in presets
        builder.row(
            InlineKeyboardButton(
                text=(
                    f"🎲 Случайно: {current}–{current_max} ч"
                    if is_random
                    else "🎲 Случайно"
                ),
                callback_data=f"{OtherKeyboards.PREFIX_VACATION}:cooldown_random:{account_id}",
                style="success" if is_random else None,
            ),
            InlineKeyboardButton(
                text=(
                    f"✏️ Указать своё: {current} ч"
                    if is_custom
                    else "✏️ Указать своё"
                ),
                callback_data=f"{OtherKeyboards.PREFIX_VACATION}:cooldown_custom:{account_id}",
                style="success" if is_custom else None,
            ),
        )
        builder.row(InlineKeyboardButton(
            text="‹ Назад",
            callback_data=f"{OtherKeyboards.PREFIX_VACATION}:reply_menu:{account_id}",
        ))
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def vacation_cooldown_cancel(account_id: int) -> InlineKeyboardMarkup:
        builder = InlineKeyboardBuilder()
        builder.button(
            text="‹ Отмена",
            callback_data=f"{OtherKeyboards.PREFIX_VACATION}:cooldown:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())
