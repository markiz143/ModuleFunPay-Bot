from __future__ import annotations

import asyncio
import io
import logging
from html import escape

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, LinkPreviewOptions, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services import lot_category_search as lcs
from services import lot_publisher as lp
from services.account_service import AccountService
from telegram.handlers.settings.ui import settings_error, settings_screen
from telegram.keyboards.ui import colored_button, finalize_settings_markup
from telegram.states import LotPublishSG

logger = logging.getLogger("telegram.settings.lot_publish")
router = Router()

PREFIX = "set_pub"
OPTIONS_PAGE = 20
PREVIEW_DESC = 700
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
CHIPS_TEXT = "Лоты с валютой и игровым золотом (funpay.com/chips/…) временно не поддерживаются."

QUESTION_TITLES = {
    "title_ru": "🏷 <b>Название (RU)</b>",
    "title_en": "🏷 <b>Название (EN)</b>",
    "desc_ru": "📄 <b>Подробное описание (RU)</b>",
    "desc_en": "📄 <b>Подробное описание (EN)</b>",
    "price": "💰 <b>Цена</b>",
    "ad": "🤖 <b>Автовыдача</b>",
    "secrets": "🤖 <b>Товары для автовыдачи</b>",
    "amount": "📦 <b>Наличие</b>",
    "images": "🖼 <b>Картинки</b>",
}
QUESTION_PROMPTS = {
    "title_ru": "Отправьте название лота на русском (до 100 символов).",
    "title_en": "Отправьте название на английском (до 100 символов, без русских букв).",
    "desc_ru": "Отправьте подробное описание на русском.",
    "desc_en": "Отправьте подробное описание на английском (без русских букв).",
    "secrets": "Отправьте товары — каждый с новой строки, или .txt файлом.\n"
               "Покупатель получит один товар за каждую купленную штуку.",
    "amount": "Отправьте, сколько штук в наличии, например 10.",
}
EDIT_LABELS = {
    "title_ru": "🏷 Название (RU)",
    "title_en": "🏷 Название (EN)",
    "desc_ru": "📄 Описание (RU)",
    "desc_en": "📄 Описание (EN)",
    "price": "💰 Цена",
    "ad": "🤖 Автовыдача",
    "secrets": "🤖 Товары автовыдачи",
    "amount": "📦 Наличие",
    "images": "🖼 Картинки",
}
SKIPPABLE: set[str] = set()


def _kb(rows: list[list[tuple[str, str, str | None]]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for row in rows:
        builder.row(*[colored_button(text, data, style) for text, data, style in row])
    return finalize_settings_markup(builder.as_markup())


def _category_line(spec: dict) -> str:
    return f"📂 Раздел: <a href=\"{lp.category_url(spec['node'])}\">{escape(spec['name'])}</a>"


def _price_text(value) -> str:
    value = float(value)
    return f"{int(value)}" if value.is_integer() else f"{value:.2f}"


def _answer_text(spec: dict, key: str, answers: dict) -> str:
    value = answers.get(key)
    if key.startswith("p:"):
        if isinstance(value, dict):
            return str(value.get("t") or value.get("v") or "")
        return str(value or "")
    return str(value or "")


def _is_checkbox(spec: dict, key: str) -> bool:
    param = lp.param_by_key(spec, key)
    return param is not None and param["kind"] == "check"


def _bottom_rows(account_id: int, data: dict) -> list[list[tuple[str, str, str | None]]]:
    if data.get("pub_backup") is not None:
        return [[("‹ К предпросмотру", f"{PREFIX}:pv:{account_id}", None)]]
    return [[("❌ Отмена", f"{PREFIX}:cx:{account_id}", None)]]


def link_screen(account_id: int, recent: list[dict], error: str = "") -> tuple[str, InlineKeyboardMarkup]:
    body = (
        "Напишите, что выставляете, например «Claude подписка» или «аренда аккаунта GTA 5» — "
        "бот сам подберёт раздел FunPay.\n"
        "Или пришлите ссылку на раздел: <code>funpay.com/lots/4187/</code>"
    )
    if recent:
        body += "\n\nИли выберите раздел, куда вы уже выставляли:"
    if error:
        body += f"\n\n❌ {error}"
    rows: list[list[tuple[str, str, str | None]]] = [[(f"📂 {item.get('name') or item['node']}"[:60], f"{PREFIX}:rc:{account_id}:{int(item['node'])}", None)]
            for item in recent]
    rows.append([("❌ Отмена", f"set_lp:{account_id}", None)])
    return settings_screen("➕ <b>Выставить лот</b>", body), _kb(rows)


def suggestion_screen(account_id: int, matches: list[dict]) -> tuple[str, InlineKeyboardMarkup]:
    best = matches[0]
    body = (
        f"Подходящий раздел: <a href=\"{lp.category_url(best['node'])}\"><b>{escape(best['game'])} → "
        f"{escape(best['section'])}</b></a>\n\nВыставляем сюда?"
    )
    rows: list[list[tuple[str, str, str | None]]] = [
        [("✅ Да, сюда", f"{PREFIX}:rc:{account_id}:{int(best['node'])}", "success")],
    ]
    if len(matches) > 1:
        rows.append([("🔀 Другие варианты", f"{PREFIX}:alt:{account_id}", "primary")])
    rows.append([("✏️ Написать по-другому", f"{PREFIX}:{account_id}", None)])
    rows.append([("❌ Отмена", f"set_lp:{account_id}", None)])
    return settings_screen("🔎 <b>Раздел для лота</b>", body), _kb(rows)


def alternatives_screen(account_id: int, matches: list[dict]) -> tuple[str, InlineKeyboardMarkup]:
    rows: list[list[tuple[str, str, str | None]]] = [
        [(f"{m['game']} → {m['section']}"[:60], f"{PREFIX}:rc:{account_id}:{int(m['node'])}", None)]
        for m in matches
    ]
    rows.append([("‹ Назад", f"{PREFIX}:sug:{account_id}", None)])
    return settings_screen("📂 <b>Выберите раздел</b>", "Похожие разделы FunPay:"), _kb(rows)


def question_screen(account_id: int, data: dict, error: str = "") -> tuple[str, InlineKeyboardMarkup]:
    spec, answers, key = data["pub_spec"], data.get("pub_answers") or {}, data["pub_q"]
    keys = lp.question_keys(spec, answers)
    step = f"Шаг {keys.index(key) + 1} из {len(keys)}" if key in keys else ""
    rows: list[list[tuple[str, str, str | None]]] = []
    param = lp.param_by_key(spec, key)
    if param is not None:
        title = f"⚙️ <b>{escape(param['label'])}</b>"
        if param["kind"] == "select":
            prompt = "Выберите вариант."
            page = int(data.get("pub_page") or 0)
            options = param["options"]
            chunk = options[page * OPTIONS_PAGE:(page + 1) * OPTIONS_PAGE]
            wide = any(len(o["t"]) > 18 for o in chunk)
            row: list[tuple[str, str, str | None]] = []
            for index, option in enumerate(chunk, start=page * OPTIONS_PAGE):
                row.append((option["t"][:60], f"{PREFIX}:o:{account_id}:{index}", None))
                if wide or len(row) == 2:
                    rows.append(row)
                    row = []
            if row:
                rows.append(row)
            pages = (len(options) - 1) // OPTIONS_PAGE + 1
            if pages > 1:
                nav: list[tuple[str, str, str | None]] = []
                if page > 0:
                    nav.append(("‹", f"{PREFIX}:pg:{account_id}:{page - 1}", None))
                nav.append((f"{page + 1} / {pages}", f"{PREFIX}:pg:{account_id}:{page}", None))
                if page + 1 < pages:
                    nav.append(("›", f"{PREFIX}:pg:{account_id}:{page + 1}", None))
                rows.append(nav)
        elif param["kind"] == "check":
            prompt = "Отметить этот пункт?"
            rows.append([("✅ Да", f"{PREFIX}:o:{account_id}:0", "success"),
                         ("Нет", f"{PREFIX}:sk:{account_id}", None)])
        else:
            prompt = "Отправьте значение сообщением."
    else:
        title = QUESTION_TITLES[key]
        if key == "price":
            prompt = "Отправьте цену в рублях."
            rows.append([("🔢 Красивая цена", f"{PREFIX}:nice:{account_id}",
                          "success" if data.get("pub_nice") else "danger")])
        elif key == "ad":
            prompt = "В этом разделе можно включить автовыдачу: FunPay сам отправит покупателю товар после оплаты."
            rows.append([("✅ Добавить автовыдачу", f"{PREFIX}:ad:{account_id}:1", "success")])
            rows.append([("🚫 Без автовыдачи", f"{PREFIX}:ad:{account_id}:0", "primary")])
        elif key == "images":
            count = len(data.get("pub_images") or [])
            prompt = (f"Отправьте картинки для лота (до {lp.MAX_IMAGES} шт.) — они будут на FunPay.\n"
                      f"Добавлено: <code>{count}</code> из {lp.MAX_IMAGES}.")
            if count:
                rows.append([("✅ Готово", f"{PREFIX}:imgok:{account_id}", "success")])
            else:
                rows.append([("⏭ Без картинок", f"{PREFIX}:imgok:{account_id}", None)])
        else:
            prompt = QUESTION_PROMPTS[key]
            if key in SKIPPABLE:
                rows.append([("⏭ Пропустить", f"{PREFIX}:sk:{account_id}", None)])
    body = f"{_category_line(spec)}\n{step}\n\n⬇️ {prompt}"
    if error:
        body += f"\n\n❌ {error}"
    rows += _bottom_rows(account_id, data)
    return settings_screen(title, body), _kb(rows)


def preview_text(spec: dict, answers: dict, images_count: int = 0) -> str:
    lines = [_category_line(spec)]
    params = [p for p in spec["params"] if lp.is_visible(p, spec, answers)]
    shown = [(p["label"], _answer_text(spec, f"p:{p['name']}", answers)) for p in params]
    shown = [(label, value) for label, value in shown if value]
    if shown:
        lines.append("")
        lines.append("⚙️ <b>Параметры</b>")
        lines += [f"• {escape(label)}: <code>{escape(value)}</code>" for label, value in shown]
    if spec.get("title"):
        lines.append("")
        lines.append("🏷 <b>Название</b>")
        lines.append(f"🇷🇺 <blockquote>{escape(answers.get('title_ru') or '—')}</blockquote>")
        if answers.get("title_en"):
            lines.append(f"🇺🇸 <blockquote>{escape(answers['title_en'])}</blockquote>")
    if spec.get("has_desc") and (answers.get("desc_ru") or answers.get("desc_en")):
        if spec.get("title"):
            lines.append("")
        lines.append("📄 <b>Подробное описание</b>")
        for flag, key in (("🇷🇺", "desc_ru"), ("🇺🇸", "desc_en")):
            text = answers.get(key) or ""
            if text:
                cut = text if len(text) <= PREVIEW_DESC else text[:PREVIEW_DESC] + "…"
                lines.append(f"{flag} <blockquote expandable>{escape(cut)}</blockquote>")
    lines.append("")
    price_line = f"💰 Цена: <code>{_price_text(answers['price'])} ₽</code>"
    if answers.get("price_buyer"):
        price_line += f" (<code>{_price_text(answers['price_buyer'])} ₽</code>)"
    lines.append(price_line)
    if spec.get("has_secrets") and answers.get("ad"):
        lines.append(f"🤖 Автовыдача: <code>{lp.secrets_count(answers.get('secrets') or '')} шт.</code>")
    elif spec.get("has_amount"):
        lines.append(f"📦 Наличие: <code>{int(answers.get('amount') or 1)} шт.</code>")
    if spec.get("has_images"):
        lines.append(f"🖼 Картинки: <code>{images_count or 'нет'}</code>")
    return settings_screen("➕ <b>Проверьте лот</b>", "\n".join(lines))


def preview_kb(account_id: int, fix: tuple[str, int] | None = None) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str, str | None]]] = []
    if fix is not None:
        rows.append([(f"✏️ Исправить: {fix[0]}"[:60], f"{PREFIX}:e:{account_id}:{fix[1]}", "primary")])
    rows += [
        [("✅ Выставить лот", f"{PREFIX}:go:{account_id}", "success")],
        [("✏️ Редактировать", f"{PREFIX}:ed:{account_id}", "primary")],
        [("❌ Отмена", f"{PREFIX}:cx:{account_id}", None)],
    ]
    return _kb(rows)


def cancel_confirm_kb(account_id: int) -> InlineKeyboardMarkup:
    return _kb([
        [("❌ Да, отменить", f"set_lp:{account_id}", "danger")],
        [("‹ Продолжить", f"{PREFIX}:pv:{account_id}", "primary")],
    ])


def key_label(spec: dict, key: str) -> str:
    param = lp.param_by_key(spec, key)
    return param["label"] if param else EDIT_LABELS[key].split(" ", 1)[1]


EDIT_ROW = 5


def edit_kb(account_id: int, spec: dict, answers: dict) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str, str | None]]] = []
    row: list[tuple[str, str, str | None]] = []
    for index, key in enumerate(lp.question_keys(spec, answers)):
        param = lp.param_by_key(spec, key)
        label = f"⚙️ {param['label']}" if param else EDIT_LABELS[key]
        row.append((label[:60], f"{PREFIX}:e:{account_id}:{index}", "primary"))
        if len(row) == EDIT_ROW:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([("‹ К предпросмотру", f"{PREFIX}:pv:{account_id}", None)])
    return _kb(rows)


def done_kb(account_id: int) -> InlineKeyboardMarkup:
    return _kb([
        [("➕ Выставить ещё", f"{PREFIX}:{account_id}", "primary")],
        [("‹ Назад", f"set_lp:{account_id}", None)],
    ])


async def _show(bot: Bot, chat_id: int, state: FSMContext, text: str, markup: InlineKeyboardMarkup) -> None:
    data = await state.get_data()
    prompt_id = data.get("pub_prompt_id")
    try:
        await bot.edit_message_text(text, chat_id=chat_id, message_id=prompt_id, reply_markup=markup,
                                    link_preview_options=NO_PREVIEW)
    except Exception as error:
        if "not modified" in str(error).lower():
            return
        sent = await bot.send_message(chat_id, text, reply_markup=markup, link_preview_options=NO_PREVIEW)
        await state.update_data(pub_prompt_id=sent.message_id)


async def advance(bot: Bot, chat_id: int, state: FSMContext, account_id: int, error: str = "") -> None:
    data = await state.get_data()
    spec, answers = data["pub_spec"], data.get("pub_answers") or {}
    key = data.get("pub_q") if error else lp.next_question(spec, answers)
    if key is None:
        await state.set_state(LotPublishSG.confirm)
        await state.update_data(pub_q=None, pub_backup=None)
        await _show(bot, chat_id, state, preview_text(spec, answers, len(data.get("pub_images") or [])),
                    preview_kb(account_id))
        return
    if not error:
        await state.update_data(pub_q=key, pub_page=0)
    await state.set_state(LotPublishSG.images if key == "images" else LotPublishSG.input)
    text, markup = question_screen(account_id, await state.get_data(), error)
    await _show(bot, chat_id, state, text, markup)


async def _save_answer(state: FSMContext, key: str, value) -> None:
    data = await state.get_data()
    answers = dict(data.get("pub_answers") or {})
    answers[key] = value
    await state.update_data(pub_answers=answers)


async def _owned_account(user_id: int, account_id: int):
    return await AccountService.get_account_by_id(account_id, user_id)


async def _load_category(bot: Bot, chat_id: int, state: FSMContext, account, node_id: int) -> None:
    from telegram.handlers.settings.lots_products import _get_fp_account

    await _show(bot, chat_id, state, settings_screen("⏳ <b>Открываю раздел FunPay…</b>"), _kb([]))
    try:
        fp = await asyncio.to_thread(_get_fp_account, account)
        spec = await asyncio.to_thread(lp.load_spec, fp, node_id)
    except lp.PublishError as error:
        recent = await asyncio.to_thread(lp.recent_categories, account.id)
        await state.set_state(LotPublishSG.link)
        await _show(bot, chat_id, state, *link_screen(account.id, recent, str(error)))
        return
    except Exception as error:
        logger.warning("lot publish: category %s failed: %s", node_id, type(error).__name__)
        recent = await asyncio.to_thread(lp.recent_categories, account.id)
        await state.set_state(LotPublishSG.link)
        await _show(bot, chat_id, state, *link_screen(account.id, recent, "Не удалось открыть раздел на FunPay. "
                                                                         "Попробуйте ещё раз."))
        return
    await asyncio.to_thread(lp.remember_category, account.id, node_id, spec["name"])
    await state.update_data(pub_spec=spec, pub_answers={}, pub_images=[], pub_backup=None, pub_q=None)
    await advance(bot, chat_id, state, account.id)


@router.callback_query(F.data.regexp(rf"^{PREFIX}:\d+$"))
async def start(callback: CallbackQuery, state: FSMContext):
    account_id = int((callback.data or "").split(":")[1])
    account = await _owned_account(callback.from_user.id, account_id)
    msg = callback.message
    if not account or not isinstance(msg, Message):
        await callback.answer("Аккаунт не найден", show_alert=True)
        return
    await state.clear()
    await state.set_state(LotPublishSG.link)
    await state.update_data(pub_account_id=account_id, pub_prompt_id=msg.message_id)
    recent = await asyncio.to_thread(lp.recent_categories, account_id)
    text, markup = link_screen(account_id, recent)
    await msg.edit_text(text, reply_markup=markup, link_preview_options=NO_PREVIEW)
    await callback.answer()


@router.callback_query(F.data.startswith(f"{PREFIX}:"))
async def on_button(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = (callback.data or "").split(":")
    if len(parts) < 3 or not parts[2].isdigit():
        await callback.answer()
        return
    action, account_id = parts[1], int(parts[2])
    arg = parts[3] if len(parts) > 3 else ""
    account = await _owned_account(callback.from_user.id, account_id)
    msg = callback.message
    data = await state.get_data()
    if not account or not isinstance(msg, Message) or data.get("pub_account_id") != account_id:
        await callback.answer("Данные устарели, начните заново", show_alert=True)
        return
    chat_id = msg.chat.id
    await state.update_data(pub_prompt_id=msg.message_id)
    if action == "rc" and arg.isdigit():
        await callback.answer()
        await _load_category(bot, chat_id, state, account, int(arg))
        return
    if action in {"sug", "alt"} and data.get("pub_matches"):
        await callback.answer()
        screen = suggestion_screen if action == "sug" else alternatives_screen
        await _show(bot, chat_id, state, *screen(account_id, data["pub_matches"]))
        return
    spec = data.get("pub_spec")
    if not spec:
        await callback.answer("Данные устарели, начните заново", show_alert=True)
        return
    key = data.get("pub_q")
    answers = data.get("pub_answers") or {}

    if action == "o" and arg.isdigit() and key:
        param = lp.param_by_key(spec, key)
        if param is None or int(arg) >= len(param["options"]):
            await callback.answer()
            return
        option = param["options"][int(arg)]
        await _save_answer(state, key, {"v": option["v"], "t": option["t"]})
        await callback.answer()
        await advance(bot, chat_id, state, account_id)
    elif action == "pg" and arg.isdigit() and key:
        await state.update_data(pub_page=int(arg))
        await callback.answer()
        text, markup = question_screen(account_id, await state.get_data())
        await _show(bot, chat_id, state, text, markup)
    elif action == "sk" and key and (_is_checkbox(spec, key) or key in SKIPPABLE):
        await _save_answer(state, key, "")
        await callback.answer()
        await advance(bot, chat_id, state, account_id)
    elif action == "nice" and key == "price":
        await state.update_data(pub_nice=not bool(data.get("pub_nice")))
        await callback.answer()
        text, markup = question_screen(account_id, await state.get_data())
        await _show(bot, chat_id, state, text, markup)
    elif action == "ad" and key == "ad" and arg in {"0", "1"}:
        await _save_answer(state, "ad", arg == "1")
        await callback.answer()
        await advance(bot, chat_id, state, account_id)
    elif action == "imgok" and key == "images":
        await _save_answer(state, "images", list(data.get("pub_images") or []))
        await callback.answer()
        await advance(bot, chat_id, state, account_id)
    elif action == "ed":
        await state.set_state(LotPublishSG.confirm)
        await callback.answer()
        await _show(bot, chat_id, state, settings_screen("✏️ <b>Что изменить?</b>", _category_line(spec)),
                    edit_kb(account_id, spec, answers))
    elif action == "e" and arg.isdigit():
        keys = lp.question_keys(spec, answers)
        if int(arg) >= len(keys):
            await callback.answer()
            return
        edit_key = keys[int(arg)]
        backup = {"answers": dict(answers), "images": list(data.get("pub_images") or [])}
        new_answers = {k: v for k, v in answers.items() if k != edit_key}
        update: dict = {"pub_answers": new_answers, "pub_backup": backup}
        if edit_key == "images":
            update["pub_images"] = []
        await state.update_data(**update)
        await callback.answer()
        await advance(bot, chat_id, state, account_id)
    elif action == "cx":
        await callback.answer()
        await _show(bot, chat_id, state, settings_screen(
            "❌ <b>Отменить выставление?</b>", "Всё, что вы ввели для этого лота, пропадёт."),
            cancel_confirm_kb(account_id))
    elif action == "pv":
        backup = data.get("pub_backup")
        if backup:
            await state.update_data(pub_answers=backup["answers"], pub_images=backup["images"], pub_backup=None)
        await callback.answer()
        await advance(bot, chat_id, state, account_id)
    elif action == "go" and await state.get_state() == LotPublishSG.confirm.state:
        await callback.answer()
        await _publish(bot, msg, state, account, spec, answers, list(data.get("pub_images") or []))
    else:
        await callback.answer()


async def _publish(bot: Bot, msg: Message, state: FSMContext, account, spec: dict, answers: dict,
                   image_file_ids: list[str]) -> None:
    from telegram.handlers.settings.lots_products import _get_fp_account

    if lp.next_question(spec, answers) is not None:
        await advance(bot, msg.chat.id, state, account.id)
        return
    await msg.edit_text(settings_screen("⏳ <b>Выставляю лот…</b>"))
    try:
        images: list[bytes] = []
        for file_id in image_file_ids:
            buffer = await bot.download(file_id, destination=io.BytesIO())
            if buffer is not None:
                images.append(buffer.read())
        fp = await asyncio.to_thread(_get_fp_account, account)
        saved, error, bad_key = await asyncio.to_thread(lp.publish, fp, spec, answers, images)
    except Exception as exc:
        logger.warning("lot publish failed: %s", type(exc).__name__)
        saved, error, bad_key = False, f"Не удалось связаться с FunPay ({type(exc).__name__}).", None
    if saved:
        await state.clear()
        _drop_lots_cache(account.id)
        await msg.edit_text(
            settings_screen("✅ <b>Лот выставлен</b>",
                            f"Он появился в разделе <a href=\"{lp.category_url(spec['node'])}\">"
                            f"{escape(spec['name'])}</a>."),
            reply_markup=done_kb(account.id), link_preview_options=NO_PREVIEW,
        )
        return
    keys = lp.question_keys(spec, answers)
    fix = (key_label(spec, bad_key), keys.index(bad_key)) if bad_key in keys else None
    where = f"Поле: <b>{escape(fix[0])}</b>\n" if fix else ""
    hint = ("Нажмите «✏️ Исправить» — остальное сохранится." if fix
            else "Нажмите «✏️ Редактировать», исправьте и выставьте снова.")
    await msg.edit_text(
        settings_error("Лот не выставлен",
                       f"{where}FunPay ответил: <code>{escape(error or 'неизвестная ошибка')}</code>\n\n{hint}"),
        reply_markup=preview_kb(account.id, fix), link_preview_options=NO_PREVIEW,
    )


def _drop_lots_cache(account_id: int) -> None:
    try:
        from telegram.handlers.settings import lots_products

        lots_products._lots_cache.pop(account_id, None)
    except Exception:
        pass


async def _common(message: Message, bot: Bot, state: FSMContext):
    data = await state.get_data()
    account_id = data.get("pub_account_id")
    if account_id is None or message.from_user is None or not await _owned_account(message.from_user.id,
                                                                                   int(account_id)):
        await state.clear()
        return None, None
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass
    return int(account_id), data


@router.message(LotPublishSG.link)
async def on_link(message: Message, bot: Bot, state: FSMContext):
    account_id, data = await _common(message, bot, state)
    if account_id is None:
        return
    text = (message.text or "").strip()
    parsed = lp.parse_category_link(text)
    recent = await asyncio.to_thread(lp.recent_categories, account_id)
    if parsed is not None and parsed[0] == "chips":
        await _show(bot, message.chat.id, state, *link_screen(account_id, recent, CHIPS_TEXT))
        return
    account = await _owned_account(message.from_user.id, account_id) if message.from_user else None
    if account is None:
        return
    if parsed is not None:
        await _load_category(bot, message.chat.id, state, account, parsed[1])
        return
    if not text or len(text) > 120:
        await _show(bot, message.chat.id, state, *link_screen(
            account_id, recent, "Напишите коротко, что выставляете, например «Claude подписка»."))
        return
    await _suggest(bot, message.chat.id, state, account, text, recent)


async def _suggest(bot: Bot, chat_id: int, state: FSMContext, account, query: str, recent: list[dict]) -> None:
    from telegram.handlers.settings.lots_products import _get_fp_account

    await _show(bot, chat_id, state, settings_screen("🔎 <b>Подбираю раздел…</b>"), _kb([]))
    try:
        fp = await asyncio.to_thread(_get_fp_account, account)
        catalog = await asyncio.to_thread(lcs.get_catalog, fp)
    except Exception as error:
        logger.warning("lot publish: catalog failed: %s", type(error).__name__)
        catalog = []
    if not catalog:
        await _show(bot, chat_id, state, *link_screen(
            account.id, recent, "Не удалось загрузить список разделов FunPay. Пришлите ссылку на раздел."))
        return
    matches = lcs.matches_to_json(lcs.search(catalog, query))
    if not matches:
        await _show(bot, chat_id, state, *link_screen(
            account.id, recent, "Не нашёл подходящий раздел. Напишите название игры или сервиса иначе "
                                "или пришлите ссылку на раздел."))
        return
    await state.update_data(pub_matches=matches)
    await _show(bot, chat_id, state, *suggestion_screen(account.id, matches))


async def _read_text_file(bot: Bot, message: Message) -> str | None:
    document = message.document
    if document is None:
        return None
    name = (document.file_name or "").lower()
    if not (name.endswith(".txt") or (document.mime_type or "").startswith("text/")):
        return None
    if (document.file_size or 0) > 1_000_000:
        return None
    buffer = await bot.download(document.file_id, destination=io.BytesIO())
    return buffer.read().decode("utf-8-sig", errors="replace") if buffer is not None else None


@router.message(LotPublishSG.input)
async def on_input(message: Message, bot: Bot, state: FSMContext):
    account_id, data = await _common(message, bot, state)
    if account_id is None:
        return
    key, spec = data.get("pub_q"), data.get("pub_spec")
    if not key or not spec:
        await state.clear()
        return
    raw = message.text or message.caption or ""
    if key == "secrets" and message.document is not None:
        raw = await _read_text_file(bot, message) or ""
    param = lp.param_by_key(spec, key)
    if param is not None:
        if param["kind"] != "text":
            await advance(bot, message.chat.id, state, account_id, "Выберите вариант кнопкой ниже.")
            return
        value = raw.strip()
        error = "" if value else "Отправьте значение текстом."
        if len(value) > 200:
            error = "Слишком длинно, можно до 200 символов."
    elif key in {"ad", "images"}:
        await advance(bot, message.chat.id, state, account_id, "Нажмите кнопку ниже.")
        return
    else:
        value, error = lp.validate_text(key, raw)
    if error:
        await advance(bot, message.chat.id, state, account_id, error)
        return
    if key == "price":
        value, buyer, error = await _price_answer(message, account_id, spec, value, bool(data.get("pub_nice")))
        if error:
            await advance(bot, message.chat.id, state, account_id, error)
            return
        await _save_answer(state, "price_buyer", buyer)
    await _save_answer(state, key, value)
    await advance(bot, message.chat.id, state, account_id)


async def _price_answer(message: Message, account_id: int, spec: dict, value, nice: bool):
    if not nice:
        return value, None, ""
    from services import lot_pricing
    from telegram.handlers.settings.lots_products import _get_fp_account

    account = await _owned_account(message.from_user.id, account_id) if message.from_user else None
    coefficient = None
    if account is not None:
        try:
            fp = await asyncio.to_thread(_get_fp_account, account)
            coefficient = await asyncio.to_thread(lot_pricing.commission_coefficient, fp, int(spec["node"]))
        except Exception as error:
            logger.warning("lot publish: commission failed: %s", type(error).__name__)
    if not coefficient:
        return value, None, "Не удалось узнать комиссию FunPay. Отправьте цену ещё раз или выключите «Красивая цена»."
    buyer = lot_pricing.nice_buyer_price(lot_pricing.buyer_price(float(value), coefficient))
    return lot_pricing.seller_price(buyer, coefficient), buyer, ""


@router.message(LotPublishSG.images)
async def on_image(message: Message, bot: Bot, state: FSMContext):
    account_id, data = await _common(message, bot, state)
    if account_id is None:
        return
    file_id = None
    if message.photo:
        file_id = message.photo[-1].file_id
    elif message.document and (message.document.mime_type or "").startswith("image/"):
        file_id = message.document.file_id
    if file_id is None:
        await advance(bot, message.chat.id, state, account_id, "Отправьте картинку (фото) или нажмите кнопку ниже.")
        return
    data = await state.get_data()
    images = list(data.get("pub_images") or [])
    if len(images) >= lp.MAX_IMAGES:
        await advance(bot, message.chat.id, state, account_id, f"Можно не больше {lp.MAX_IMAGES} картинок.")
        return
    images.append(file_id)
    await state.update_data(pub_images=images)
    text, markup = question_screen(account_id, await state.get_data())
    await _show(bot, message.chat.id, state, text, markup)
