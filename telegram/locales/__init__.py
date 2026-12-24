import logging

from telegram.locales import ru, en, uk
from database.session import get_session_sync
from database.models import User
from services.redis_client import get_redis
from services.timezone_defaults import timezone_name_for_language

logger = logging.getLogger("telegram.locales")

_MODULES = {"ru": ru, "en": en, "uk": uk}
_VALID_LANGS = frozenset(_MODULES.keys())

_lang_cache: dict[int, str] = {}

_REDIS_KEY = "user:{uid}:lang"
_REDIS_TTL = 86400


def _redis_get_lang(user_id: int) -> str | None:
    r = get_redis()
    if r is None:
        return None
    try:
        val = r.get(_REDIS_KEY.format(uid=user_id))
        if val in _VALID_LANGS:
            return val
    except Exception as e:
        logger.debug(f"redis_get_lang failed for {user_id}: {e}")
    return None


def _redis_set_lang(user_id: int, lang: str) -> None:
    r = get_redis()
    if r is None:
        return
    try:
        r.set(_REDIS_KEY.format(uid=user_id), lang, ex=_REDIS_TTL)
    except Exception as e:
        logger.debug(f"redis_set_lang failed for {user_id}: {e}")


def get_strings(user_id: int):
    return _MODULES.get(get_lang(user_id), ru)


def get_lang(user_id: int) -> str:
    cached = _lang_cache.get(user_id)
    if cached is not None:
        return cached

    lang = _redis_get_lang(user_id)
    if lang is not None:
        _lang_cache[user_id] = lang
        return lang

    try:
        with get_session_sync() as session:
            user = session.query(User).filter_by(id=user_id).first()
            lang = user.language if user and user.language in _VALID_LANGS else "ru"
    except Exception:
        lang = "ru"

    _lang_cache[user_id] = lang
    _redis_set_lang(user_id, lang)
    return lang


def set_lang(user_id: int, lang: str) -> None:
    if lang not in _VALID_LANGS:
        return
    try:
        with get_session_sync() as session:
            user = session.query(User).filter_by(id=user_id).first()
            if user:
                user.language = lang
                user.timezone = timezone_name_for_language(lang)
                session.commit()
    except Exception as e:
        logger.warning(f"set_lang DB write failed for {user_id}: {e}")
        return
    _redis_set_lang(user_id, lang)
    _lang_cache[user_id] = lang


def all_texts(key: str) -> tuple:
    result = []
    for mod in _MODULES.values():
        val = getattr(mod, key, None)
        if val is not None:
            result.append(val)
            if isinstance(val, str):
                head, _, rest = val.partition(" ")
                if rest and head and not any(ch.isalnum() and ord(ch) < 0x2000 for ch in head):
                    result.append(rest)
    return tuple(result)
