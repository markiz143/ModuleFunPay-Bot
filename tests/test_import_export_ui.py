from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from telegram.handlers.settings import import_export
from telegram.handlers.settings.ui import settings_error
from telegram.keyboards.settings_import_export_kb import ImportExportKeyboards
from telegram.states import StateData


def _account():
    return SimpleNamespace(
        username="<seller>",
        funpay_user_id=123456,
    )


def test_import_export_prompts_are_compact():
    lots_text = import_export._import_lots_prompt_text()
    settings_text = import_export._import_settings_prompt_text()
    lots_menu = import_export._export_lots_menu_text()
    settings_menu = import_export._export_settings_menu_text()

    assert "Уже существующие лоты" not in lots_text
    assert "Новые лоты будут созданы" not in lots_text
    assert "Отправьте JSON файл" not in lots_text
    assert set(lots_text.splitlines()[1]) == {"━"}

    assert "Бот сначала сравнит" not in settings_text
    assert "Пароли, платёжные реквизиты" not in settings_text
    assert "Отправьте файл настроек <code>.json</code>." in settings_text

    assert lots_menu == "📤 Экспорт лотов"
    assert "📦 Активных лотов: <code>1658</code>" in import_export._export_lots_menu_text(1658)
    assert settings_menu == "📤 Экспорт настроек"
    assert "Выгрузить ваши лоты" not in lots_menu
    assert "В файл попадут" not in settings_menu


def test_import_export_progress_values_are_monospace():
    export_text = import_export._export_lots_progress_text(24, 12)
    import_text = import_export._import_lots_progress_text(
        10,
        processed=4,
        created=2,
        skipped=1,
        errors=1,
    )
    result_text = import_export._import_lots_result_text(
        10,
        created=8,
        skipped=1,
        errors=1,
    )

    assert "📦 Всего лотов: <code>24</code>" in export_text
    assert "🔄 Обработано: <code>12/24 (50%)</code>" in export_text
    assert set(export_text.splitlines()[1]) == {"━"}

    expected_values = (
        "📦 Всего лотов: <code>10</code>",
        "🔄 Обработано: <code>4/10 (40%)</code>",
        "✅ Создано: <code>2</code>",
        "⏭️ Пропущено: <code>1</code>",
        "❌ Ошибок: <code>1</code>",
    )
    assert all(value in import_text for value in expected_values)
    assert "📦 Всего лотов: <code>10</code>" in result_text
    assert "✅ Создано: <code>8</code>" in result_text
    assert "⏭️ Пропущено: <code>1</code>" in result_text
    assert "❌ Ошибок: <code>1</code>" in result_text


def test_export_captions_link_account_and_keep_values_monospace():
    lots_caption = import_export._export_lots_caption(
        _account(),
        lots_count=24,
        include_secrets=True,
    )
    settings_caption = import_export._export_settings_caption(
        _account(),
        settings_count=123,
    )
    account_link = (
        '<a href="https://funpay.com/users/123456/">&lt;seller&gt;</a>'
    )

    assert lots_caption.startswith(
        f"📤 Экспорт лотов с аккаунта {account_link}"
    )
    assert "📦 Лотов: <code>24 (с товарами)</code>" in lots_caption
    assert "Экспорт лотов —" not in lots_caption

    assert settings_caption.startswith(
        f"📤 Экспорт настроек с аккаунта {account_link}"
    )
    assert "Настроек: <code>123</code>" in settings_caption
    assert "Списки правил" not in settings_caption
    assert "Секретные данные" not in settings_caption


def test_import_confirmation_omits_redundant_explanation():
    text = import_export._import_confirmation_text("settings.json", 42)

    assert "Будет применено изменений: <code>42</code>." in text
    assert "В это число входят" not in text
    assert "До нажатия кнопки" not in text


def test_long_settings_error_separator_is_mobile_safe():
    text = settings_error("Файл повреждён или содержит неверный JSON")
    divider = text.splitlines()[1]

    assert set(divider) == {"━"}
    assert len(divider) == 27


def test_import_lots_failure_back_button_is_gray():
    markup = ImportExportKeyboards.import_lots_result(7)
    button = markup.inline_keyboard[0][0]

    assert button.text == "‹ Назад"
    assert button.style is None


@pytest.mark.asyncio
async def test_copy_products_toggle_reuses_count_without_loader(monkeypatch):
    data = {
        StateData.SETTINGS_EXPORT_INCLUDE_SECRETS: False,
        StateData.SETTINGS_EXPORT_LOTS_COUNT: 24,
    }

    async def get_data():
        return data.copy()

    async def update_data(values):
        data.update(values)

    state = SimpleNamespace(
        get_data=AsyncMock(side_effect=get_data),
        update_data=AsyncMock(side_effect=update_data),
    )
    callback = SimpleNamespace(
        data="set_ie:toggle_secrets:7",
        from_user=SimpleNamespace(id=100),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    loader = AsyncMock()
    get_lots = AsyncMock()

    monkeypatch.setattr(
        import_export.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=_account()),
    )
    monkeypatch.setattr(import_export, "show_settings_loading", loader)
    monkeypatch.setattr(import_export, "_get_account_lots", get_lots)

    await import_export._toggle_export_secrets(
        callback,
        SimpleNamespace(),
        state,
    )

    assert data[StateData.SETTINGS_EXPORT_INCLUDE_SECRETS] is True
    loader.assert_not_awaited()
    get_lots.assert_not_awaited()
    markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[0][0].text == "🔒 Копировать товары"
    assert markup.inline_keyboard[0][0].style == "success"
