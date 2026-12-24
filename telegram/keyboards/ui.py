import re

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


MENU_SEPARATOR = "━" * 27


def section_separator(title: str) -> str:
    return "━" * min(27, max(5, round(len(title) * 0.75) + 2))


def colored_button(
    text: str,
    callback_data: str,
    style: str | None = None,
) -> InlineKeyboardButton:
    kwargs = {"text": text, "callback_data": callback_data}
    if style:
        kwargs["style"] = style
    return InlineKeyboardButton(**kwargs)


def styled_button(
    text: str,
    callback_data: str,
    style: str | None = None,
) -> InlineKeyboardButton:
    return colored_button(text, callback_data, style)


_ENABLED_STATE_RE = re.compile(
    r"\b(?:включено|включён|включен|enabled|увімкнено)\b",
    re.IGNORECASE,
)
_DISABLED_STATE_RE = re.compile(
    r"\b(?:выключено|выключен|выключён|disabled|вимкнено)\b",
    re.IGNORECASE,
)
_TOGGLE_LABELS = (
    ("set_ad:lot_tpl_toggle:", "📝 Шаблон выдачи"),
    ("set_ad:lot_post_toggle:", "💬 Сообщение после выдачи"),
    ("set_ad:lot_toggle:", "🤖 Автовыдача"),
    ("set_ad:tpl_toggle:", "📝 Шаблон выдачи"),
    ("set_ad:toggle:", "🤖 Автовыдача"),
    ("set_rv:tpl_toggle:", "📝 Шаблон ответа"),
    ("set_rv:toggle:", "⭐ Ответы на отзывы"),
    ("set_rm:toggle:", "🔔 Напоминания"),
    ("set_af:message_toggle:", "💬 Сообщение об автовозврате"),
    ("set_af:toggle:", "↩️ Автовозврат"),
    ("set_raise:lot_toggle:", "🚀 Автоподнятие"),
    ("set_raise:toggle:", "🚀 Автоподнятие"),
    ("set_wm:toggle:", "👋 Приветственное сообщение"),
    ("set_ar:rule_toggle:", "🤖 Правило автоответчика"),
    ("set_ar:toggle:", "🤖 Автоответчик"),
    ("set_cc:cmd_toggle:", "⌨️ Команда"),
    ("set_cc:toggle:", "⌨️ Команды в чате"),
    ("set_om:toggle:", "🌙 Офлайн-сообщение"),
    ("set_mt:toggle:", "📝 Шаблон сообщения"),
    ("set_rcm:toggle:", "⭐ Сообщение после отзыва"),
    ("set_ccm:toggle:", "✅ Сообщение после подтверждения"),
    ("set_status:toggle:", "🚦 Статус продавца"),
    ("set_wd:toggle:", "💸 Автовывод"),
    ("set_bn:toggle:", "💰 Уведомление о балансе"),
    ("set_ntf:dnd_toggle:", "🌙 Не беспокоить"),
)


def _settings_toggle_state(text: str) -> bool | None:
    action = " ".join(
        text.replace("🟢", "").replace("🔴", "").lower().split()
    )
    if action in {"выключить", "disable", "вимкнути"}:
        return True
    if action in {"включить", "enable", "увімкнути"}:
        return False
    if _DISABLED_STATE_RE.search(text):
        return False
    if _ENABLED_STATE_RE.search(text):
        return True
    return None


def _settings_toggle_text(text: str, callback_data: str | None) -> str:
    cleaned = _DISABLED_STATE_RE.sub("", text)
    cleaned = _ENABLED_STATE_RE.sub("", cleaned)
    cleaned = cleaned.replace("🟢", "").replace("🔴", "")
    if " ".join(cleaned.lower().split()) in {
        "включить",
        "выключить",
        "enable",
        "disable",
        "увімкнути",
        "вимкнути",
    }:
        cleaned = ""
    cleaned_lines = []
    for line in cleaned.splitlines():
        line = " ".join(line.split()).rstrip(" :-")
        if line:
            cleaned_lines.append(line)
    cleaned = "\n".join(cleaned_lines).strip()
    if cleaned:
        return cleaned

    callback = str(callback_data or "")
    for marker, label in _TOGGLE_LABELS:
        if marker in callback:
            return label
    return "Настройка"


def settings_button_style(text: str, callback_data: str | None = None) -> str | None:
    normalized = " ".join(str(text).lower().split())
    callback = str(callback_data or "").lower()

    if ("отмена" in normalized or "cancel" in normalized) and any(
        marker in callback
        for marker in (
            "set_ar:rule:",
            "set_mt:tmpl:",
            "set_cc:cmd:",
        )
    ):
        return None

    if (
        "назад" in normalized
        or "back" in normalized
        or "назад" in callback
        or callback.endswith(":back")
        or normalized in {
            "◀️", "▶️", "◀️", "▶️", "≪", "≫",
            "⬅️", "➡️", "⏪", "⏩", "·", "────────────",
        }
        or "/" in normalized
        and normalized.replace("/", "").replace(" ", "").isdigit()
    ):
        return None
    if any(
        marker in normalized
        for marker in (
            "отмена",
            "cancel",
            "удалить",
            "очистить",
            "отключ",
            "выключ",
            "disabled",
            "вимк",
            "сбросить",
            "безвозвратно",
        )
    ) or normalized.startswith(("❌", "🔴", "🗑")):
        return "danger"
    if any(
        marker in normalized
        for marker in (
            "сохранить",
            "применить",
            "подтвердить",
            "создать",
            "добавить",
            "включить",
            "включен",
            "enabled",
            "увімк",
            "возобновить",
            "отправить",
        )
    ) or normalized.startswith(("✅", "🟢")):
        return "success"
    return "primary"


def finalize_settings_markup(markup: InlineKeyboardMarkup) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for row in markup.inline_keyboard:
        styled_row: list[InlineKeyboardButton] = []
        for button in row:
            state = _settings_toggle_state(button.text)
            preserve_action_text = (
                getattr(button, "style", None) is not None
                and button.text in {"Включить", "Выключить"}
            )
            text = (
                _settings_toggle_text(button.text, button.callback_data)
                if state is not None and not preserve_action_text
                else button.text
            )
            if getattr(button, "style", None):
                styled_row.append(
                    button
                    if text == button.text
                    else button.model_copy(update={"text": text})
                )
                continue
            style = (
                "success"
                if state is True
                else "danger"
                if state is False
                else settings_button_style(text, button.callback_data)
            )
            updates = {"text": text}
            if style is not None:
                updates["style"] = style
            styled_row.append(
                button
                if not updates or updates == {"text": button.text}
                else button.model_copy(update=updates)
            )
        rows.append(styled_row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def account_unavailable_keyboard(
    account_id: int,
    retry_callback: str,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        styled_button(
            text="🔄 Повторить",
            callback_data=retry_callback,
            style="primary",
        ),
        styled_button(
            text="👤 К аккаунту",
            callback_data=f"account:{account_id}",
            style="primary",
        ),
    ]])
