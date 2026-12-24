import asyncio
import threading

from telegram.keyboards.ui import section_separator

_thread_local = threading.local()

LOADING_EMOJI = "⏳"


def account_unavailable_text() -> str:
    title = "Аккаунт недоступен"
    return (
        f"🔴 <b>{title}</b>\n"
        f"{section_separator(title)}\n\n"
        "Проверьте <b>Golden Key</b> или <b>прокси</b> в разделе "
        "<b>«Мои аккаунты»</b>."
    )


def _get_thread_loop() -> asyncio.AbstractEventLoop:
    loop = getattr(_thread_local, "loop", None)
    if loop is None or loop.is_closed():
        loop = asyncio.new_event_loop()
        _thread_local.loop = loop
    return loop


def run_async(coro, timeout: float | None = 30):
    loop = _get_thread_loop()
    if timeout is None:
        return loop.run_until_complete(coro)
    return loop.run_until_complete(asyncio.wait_for(coro, timeout=timeout))
