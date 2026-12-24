from __future__ import annotations

import html
from datetime import datetime

LOT_URL = "https://funpay.com/lots/offer?id={}"
CAPTION_ITEMS = 5


def add_error(errors: list[dict] | None, name: str, lot_id, reason) -> None:
    if errors is None:
        return
    text = " ".join(str(reason or "").split()) or "неизвестная ошибка"
    errors.append({"name": str(name or "Без названия"), "lot_id": lot_id, "reason": text[:400]})


def build_file(total: int, errors: list[dict]) -> bytes:
    lines = [
        "ОШИБКИ ОБНОВЛЕНИЯ ЛОТОВ",
        f"Сформирован: {datetime.now().astimezone():%d.%m.%Y %H:%M}",
        f"Не обновлено: {len(errors)} из {total}",
        "=" * 50,
    ]
    for number, item in enumerate(errors, start=1):
        lines.extend([
            "",
            f"{number}. {item['name']}",
            f"   Лот: {LOT_URL.format(item['lot_id'])}",
            f"   Причина: {item['reason']}",
        ])
    return ("\ufeff" + "\n".join(lines) + "\n").encode("utf-8")


def caption(total: int, errors: list[dict]) -> str:
    lines = [f"📄 <b>Ошибки обновления: {len(errors)} из {total}</b>", ""]
    for item in errors[:CAPTION_ITEMS]:
        lines.append(f'• <a href="{LOT_URL.format(item["lot_id"])}">{html.escape(item["name"][:40])}</a> — '
                     f"{html.escape(item['reason'][:90])}")
    if len(errors) > CAPTION_ITEMS:
        lines.append(f"…и ещё {len(errors) - CAPTION_ITEMS} — в файле")
    return "\n".join(lines)


async def send(message, total: int, errors: list[dict]) -> None:
    if not errors:
        return
    from aiogram.types import BufferedInputFile

    from telegram.file_message import file_delete_markup

    name = f"lot_update_errors_{datetime.now():%Y-%m-%d_%H-%M-%S}.txt"
    await message.answer_document(
        BufferedInputFile(build_file(total, errors), filename=name),
        caption=caption(total, errors), parse_mode="HTML", reply_markup=file_delete_markup(),
    )
