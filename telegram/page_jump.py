from __future__ import annotations

import logging
import re
import time
import uuid
from typing import Any

from aiogram import Bot, F, Router
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.methods import AnswerCallbackQuery
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    Update,
)

from plugin_platform import registry

logger = logging.getLogger("telegram.page_jump")

JUMP_PREFIX = "pgj:"
FAKE_QUERY_PREFIX = "pgjump-"
_MAX_CALLBACK_BYTES = 64
_COUNTER_RE = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*$")
_DEAD_CALLBACK_RE = re.compile(r"(?:^|:)(?:noop|ignore|none|nop|pass)$")
_PLUGIN_PREFIXES = tuple(plugin.spec.callback_prefix for plugin in registry.plugins() if plugin.spec.page_jump)

router = Router(name="page_jump")


class PageJumpSG(StatesGroup):
    waiting_page = State()


def _template_from(page: int, callbacks: list[str]) -> str | None:
    candidates: list[tuple[str, int]] = []
    for callback in callbacks:
        tokens = callback.split(":")
        for delta in (-1, 1):
            target = str(page + delta)
            if target == "0":
                continue
            for index in range(len(tokens) - 1, -1, -1):
                if tokens[index] == target:
                    template = ":".join(tokens[:index] + ["#"] + tokens[index + 1:])
                    candidates.append((template, delta))
                    break
    if not candidates:
        return None
    templates = {template for template, _ in candidates}
    if len(templates) == 1:
        return templates.pop()
    previous = {t for t, d in candidates if d == -1}
    following = {t for t, d in candidates if d == 1}
    common = previous & following
    return common.pop() if len(common) == 1 else None


def add_page_jump(markup: InlineKeyboardMarkup) -> InlineKeyboardMarkup:
    changed = False
    rows: list[list[InlineKeyboardButton]] = []
    for row in markup.inline_keyboard:
        new_row = list(row)
        for position, button in enumerate(row):
            match = _COUNTER_RE.match(button.text or "")
            data = button.callback_data
            if not match or not data or not _DEAD_CALLBACK_RE.search(data):
                continue
            page, total = int(match.group(1)), int(match.group(2))
            if total <= 1 or not 1 <= page <= total:
                continue
            neighbours = [
                other.callback_data for other in row
                if other is not button and other.callback_data
                and not _DEAD_CALLBACK_RE.search(other.callback_data)
            ]
            template = _template_from(page, neighbours)
            if not template or not template.startswith(_PLUGIN_PREFIXES):
                continue
            jump = f"{JUMP_PREFIX}{page}:{total}:{template}"
            if len(jump.encode("utf-8")) > _MAX_CALLBACK_BYTES:
                continue
            new_row[position] = button.model_copy(update={"callback_data": jump})
            changed = True
        rows.append(new_row)
    if not changed:
        return markup
    return markup.model_copy(update={"inline_keyboard": rows})


class PageJumpRequestMiddleware(BaseRequestMiddleware):
    async def __call__(self, make_request, bot, method):  # type: ignore[override]
        if isinstance(method, AnswerCallbackQuery) and str(
            method.callback_query_id
        ).startswith(FAKE_QUERY_PREFIX):
            return True
        markup = getattr(method, "reply_markup", None)
        if isinstance(markup, InlineKeyboardMarkup):
            try:
                updated = add_page_jump(markup)
                if updated is not markup:
                    setattr(method, "reply_markup", updated)
            except Exception as error:
                logger.debug("page jump rewrite skipped: %s", type(error).__name__)
        return await make_request(bot, method)


def install(bot: Bot) -> None:
    session = getattr(bot, "session", None)
    if session is not None:
        session.middleware(PageJumpRequestMiddleware())


def _parse_jump(data: str) -> tuple[int, int, str] | None:
    try:
        page, total, template = data[len(JUMP_PREFIX):].split(":", 2)
        return int(page), int(total), template
    except ValueError:
        return None


def _prompt_text(page: int, total: int, error: str = "") -> str:
    text = (
        "🔢 <b>Переход на страницу</b>\n"
        "━━━━━━━━━━━━━\n"
        f"● Сейчас: <code>{page} из {total}</code>\n\n"
        f"Отправьте номер страницы от <code>1</code> до <code>{total}</code>."
    )
    if error:
        text += f"\n\n❌ {error}"
    return text


def _cancel_markup(template: str, page: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="❌ Отмена",
            callback_data=template.replace("#", str(page)),
            style="danger",
        ),
    ]])


@router.callback_query(F.data.startswith(JUMP_PREFIX))
async def ask_page(callback: CallbackQuery, state: FSMContext) -> None:
    parsed = _parse_jump(callback.data or "")
    if parsed is None or not isinstance(callback.message, Message):
        await callback.answer()
        return
    page, total, template = parsed
    await state.set_state(PageJumpSG.waiting_page)
    await state.update_data(
        page_jump={
            "page": page,
            "total": total,
            "template": template,
            "chat_id": callback.message.chat.id,
            "message_id": callback.message.message_id,
            "at": time.time(),
        }
    )
    await callback.answer()
    await callback.message.edit_text(
        _prompt_text(page, total),
        reply_markup=_cancel_markup(template, page),
    )


async def _replay_press(bot: Bot, dispatcher: Any, message: Message, data: dict, page: int) -> None:
    if message.from_user is None:
        return
    list_message = Message.model_validate(
        {
            "message_id": data["message_id"],
            "date": int(time.time()),
            "chat": {"id": data["chat_id"], "type": "private"},
        },
        context={"bot": bot},
    )
    press = CallbackQuery(
        id=f"{FAKE_QUERY_PREFIX}{uuid.uuid4().hex}",
        from_user=message.from_user,
        chat_instance="page-jump",
        message=list_message,
        data=data["template"].replace("#", str(page)),
    )
    await dispatcher.feed_update(bot, Update(update_id=0, callback_query=press))


@router.message(PageJumpSG.waiting_page)
async def receive_page(message: Message, state: FSMContext, bot: Bot, **kwargs: Any) -> None:
    stored = (await state.get_data()).get("page_jump") or {}
    try:
        await message.delete()
    except Exception as error:
        logger.debug("page jump: input not deleted: %s", type(error).__name__)
    if not stored:
        await state.clear()
        return
    total = int(stored["total"])
    text = (message.text or "").strip()
    if not text.isdigit() or not 1 <= int(text) <= total:
        try:
            await bot.edit_message_text(
                _prompt_text(int(stored["page"]), total, f"Нужно число от 1 до {total}."),
                chat_id=stored["chat_id"],
                message_id=stored["message_id"],
                reply_markup=_cancel_markup(stored["template"], int(stored["page"])),
            )
        except Exception as error:
            logger.debug("page jump: prompt not updated: %s", type(error).__name__)
        return
    await state.clear()
    dispatcher = kwargs.get("dispatcher")
    if dispatcher is None:
        logger.warning("page jump: dispatcher unavailable")
        return
    await _replay_press(bot, dispatcher, message, stored, int(text))
