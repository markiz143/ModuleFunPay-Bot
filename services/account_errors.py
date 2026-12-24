from __future__ import annotations

from collections.abc import Mapping

from funpay_api.exceptions import AuthenticationError, ProxyError


_TECHNICAL_MARKERS = (
    "connectionpool",
    "connectionerror",
    "proxyerror",
    "max retries",
    "newconnectionerror",
    "sockshttp",
    "socks5",
    "host=",
    "port=",
    "url=",
    "errno",
    "0x",
)


def _already_human_readable(raw: str) -> bool:
    lowered = raw.lower()
    return (
        any("а" <= char <= "я" or char in "ёЁ" for char in raw)
        and not any(marker in lowered for marker in _TECHNICAL_MARKERS)
        and "traceback" not in lowered
        and "http://" not in lowered
        and "https://" not in lowered
        and len(raw) <= 220
    )


def describe_account_error(error: Exception | str | None) -> tuple[str, str]:
    raw = str(error or "").strip()
    lowered = raw.lower()

    if "404" in lowered:
        return "account_down", "Аккаунт недоступен."

    if (
        isinstance(error, AuthenticationError)
        or "golden_key" in lowered
        or "golden key" in lowered
        or "невалид" in lowered
        or "403" in lowered
    ):
        return "account_down", "Golden Key недействителен или устарел. Обновите ключ аккаунта."

    if "429" in lowered or "rate limit" in lowered or "too many requests" in lowered:
        return "account_down", "FunPay временно ограничил частоту запросов. Бот повторит проверку позже."

    if "cookie" in lowered and any(word in lowered for word in ("устар", "отсутств", "required")):
        return "account_down", "Сессия FunPay устарела. Бот автоматически подключится заново."

    if "прокси обязател" in lowered or "proxy required" in lowered:
        return "proxy_down", "Для аккаунта не настроен обязательный прокси."

    if "407" in lowered or "proxy authentication" in lowered:
        return "proxy_down", "Прокси не принял логин или пароль. Проверьте данные прокси."

    if any(marker in lowered for marker in ("timeout", "timed out", "таймаут")):
        return "proxy_down", "FunPay не ответил вовремя через подключённый прокси."

    if isinstance(error, ProxyError) or any(
        marker in lowered
        for marker in (
            "proxy",
            "прокси",
            "socks",
            "connection refused",
            "connection reset",
            "connection closed",
            "remote disconnected",
            "max retries exceeded",
            "ошибка соединения",
        )
    ):
        return "proxy_down", "Прокси не смог установить соединение с FunPay."

    if any(code in lowered for code in ("500", "502", "503", "504")):
        return "account_down", "FunPay временно недоступен. Бот повторит проверку позже."

    if raw and _already_human_readable(raw):
        return "account_down", raw

    return "account_down", "Не удалось подключиться к FunPay через прокси."


def humanize_account_error(error: Exception | str | None) -> str:
    return describe_account_error(error)[1]


_VALIDATION_ERRORS = {
    "proxy_format": ("proxy_down", "Неверный формат прокси. Введите один адрес и один порт."),
    "proxy_auth": ("proxy_down", "Прокси не принял логин или пароль. Проверьте данные прокси."),
    "proxy_connect": ("proxy_down", "Прокси не смог открыть соединение с FunPay."),
    "proxy_tls": ("proxy_down", "Защищённое соединение с FunPay через прокси не установилось."),
    "proxy_timeout": ("proxy_down", "FunPay не ответил вовремя через прокси. Повторите проверку."),
    "validation_timeout": ("account_down", "Проверка подключения заняла слишком много времени. Повторите попытку."),
    "funpay_blocked": ("account_down", "FunPay отклонил запрос с этого прокси. Попробуйте другой прокси."),
    "funpay_unavailable": ("account_down", "FunPay временно недоступен через этот прокси. Попробуйте позже."),
    "funpay_auth": ("account_down", "FunPay открылся, но вход не подтверждён. Проверьте Golden Key."),
    "funpay_response": ("account_down", "FunPay ответил, но бот не смог подтвердить профиль. Повторите проверку."),
}


def describe_validation_error(result: Mapping[str, object]) -> tuple[str, str]:
    code = result.get("error_code")
    if code == "proxy_connect" and result.get("proxy_status") == 502:
        return "proxy_down", "Прокси вернул ошибку 502 при соединении с FunPay. Проверьте прокси у поставщика."
    if code == "funpay_blocked" and result.get("http_status") == 429:
        return "account_down", "FunPay временно ограничил частоту запросов. Повторите проверку позже."
    if isinstance(code, str) and code in _VALIDATION_ERRORS:
        return _VALIDATION_ERRORS[code]
    error = result.get("error")
    return describe_account_error(error if isinstance(error, str) else None)


def humanize_validation_error(result: Mapping[str, object]) -> str:
    return describe_validation_error(result)[1]
