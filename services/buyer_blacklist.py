from __future__ import annotations

import logging
import re
import threading
import time

from database.session import get_session_sync
from plugin_platform import registry

logger = logging.getLogger("services.buyer_blacklist")

_CACHE_TTL = 60.0
_cache: dict[int, tuple[float, frozenset[str]]] = {}
_lock = threading.Lock()
_PROFILE_RE = re.compile(r"funpay\.com/(?:[a-z]{2}/)?users/(\d+)", re.IGNORECASE)


def _blacklist_models() -> list:
    return [model for plugin in registry.plugins() for model in plugin.spec.blacklists]


def normalize(name: str | None) -> str:
    return str(name or "").strip().casefold()


def blacklisted_names(account_id: int) -> frozenset[str]:
    account_id = int(account_id)
    now = time.monotonic()
    with _lock:
        cached = _cache.get(account_id)
        if cached and now - cached[0] < _CACHE_TTL:
            return cached[1]
    names: set[str] = set()
    with get_session_sync() as session:
        for model in _blacklist_models():
            for (buyer_name,) in session.query(model.buyer_name).filter(
                model.account_id == account_id
            ).all():
                if buyer_name:
                    names.add(normalize(buyer_name))
    result = frozenset(names)
    with _lock:
        _cache[account_id] = (now, result)
    return result


def is_blacklisted(account_id: int, buyer_name: str | None) -> bool:
    name = normalize(buyer_name)
    if not name:
        return False
    try:
        return name in blacklisted_names(account_id)
    except Exception as error:  # сбой проверки не должен остановить продажи
        logger.warning("blacklist check failed for account %s: %s", account_id, type(error).__name__)
        return False


def invalidate(account_id: int | None = None) -> None:
    with _lock:
        if account_id is None:
            _cache.clear()
        else:
            _cache.pop(int(account_id), None)


def parse_user_id(raw: str | None) -> int | None:
    text = str(raw or "").strip()
    if text.isdigit():
        value = int(text)
        return value if value > 0 else None
    match = _PROFILE_RE.search(text)
    return int(match.group(1)) if match else None


class BlacklistInputError(ValueError):
    pass


def resolve_nickname(fp_account, raw: str | None) -> tuple[int, str]:
    user_id = parse_user_id(raw)
    if user_id is None:
        raise BlacklistInputError(
            "Отправьте ID покупателя (только цифры) или ссылку на его профиль FunPay."
        )
    if fp_account is None:
        raise BlacklistInputError("Аккаунт FunPay сейчас недоступен. Попробуйте позже.")
    try:
        nickname = fp_account.get_username_by_id(user_id)
    except Exception as error:
        logger.info("FunPay profile %s not read: %s", user_id, type(error).__name__)
        nickname = None
    if not nickname:
        raise BlacklistInputError(f"Профиль FunPay с ID {user_id} не найден.")
    return user_id, nickname


BLACKLIST_ADD_PROMPT = (
    "🚫 <b>Добавить в чёрный список</b>\n"
    "━━━━━━━━━━━━━\n"
    "Отправьте <b>ID</b> покупателя на FunPay или ссылку на его профиль.\n"
    "Например: <code>1234567</code> или <code>https://funpay.com/users/1234567/</code>"
)


async def resolve_input(account_id: int, raw: str | None, *, worker_manager=None, fallback_loader=None) -> str:
    import asyncio

    def _work() -> str:
        fp_account = None
        if worker_manager is not None:
            try:
                fp_account = worker_manager.get_account(account_id)
            except Exception as error:
                logger.debug("running account unavailable: %s", type(error).__name__)
        if fp_account is None and fallback_loader is not None and parse_user_id(raw) is not None:
            fp_account = fallback_loader(account_id)
        return resolve_nickname(fp_account, raw)[1]

    return await asyncio.to_thread(_work)


def load_funpay_account(account_id: int):
    from database.models import FunPayAccount
    from funpay_api.account import Account, parse_proxy
    from services.encryption_service import get_encryption_service

    enc = get_encryption_service()
    with get_session_sync() as session:
        account = session.query(FunPayAccount).filter_by(id=int(account_id)).first()
        if account is None:
            return None
        golden_key = enc.decrypt(account.golden_key_encrypted)
        proxy = parse_proxy(enc.decrypt(account.proxy_encrypted)) if account.proxy_encrypted else None
    fp_account = Account(golden_key=golden_key, proxy=proxy)
    fp_account.get()
    return fp_account
