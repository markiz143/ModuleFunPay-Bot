import logging
import time
import threading
import requests

logger = logging.getLogger("services.currency")

_rates_cache: dict[str, float] = {}
_cache_time: float = 0
_cache_lock = threading.Lock()
_rates_are_fallback = False
_CACHE_TTL = 3600


def _fetch_rates() -> dict[str, float]:
    global _rates_are_fallback
    try:
        resp = requests.get(
            "https://www.cbr-xml-daily.ru/daily_json.js",
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        valutes = data.get("Valute", {})

        rates = {"₽": 1.0, "RUB": 1.0}
        for code, symbol in [("USD", "$"), ("EUR", "€")]:
            v = valutes.get(code)
            if v:
                rate = v["Value"] / v["Nominal"]
                rates[symbol] = rate
                rates[code] = rate

        _rates_are_fallback = False
        logger.info(f"Currency rates updated: USD={rates.get('$', '?')}, EUR={rates.get('€', '?')}")
        return rates
    except Exception as e:
        logger.warning(f"Failed to fetch currency rates: {e}")
        _rates_are_fallback = True
        return {"₽": 1.0, "RUB": 1.0, "$": 85.0, "USD": 85.0, "€": 93.0, "EUR": 93.0}


def get_rates() -> dict[str, float]:
    global _rates_cache, _cache_time

    with _cache_lock:
        if not _rates_cache or (time.time() - _cache_time > _CACHE_TTL):
            _rates_cache = _fetch_rates()
            _cache_time = time.time()
        return _rates_cache


def to_rub(amount: float, currency: str) -> float:
    if not amount:
        return 0.0
    currency = (currency or "₽").strip()
    if currency in ("₽", "RUB"):
        return amount
    rates = get_rates()
    rate = rates.get(currency, 1.0)
    return round(amount * rate, 2)


def to_rub_exact(amount: float, currency: str | None) -> float | None:
    # Для решений о деньгах: без точного курса возвращаем None.
    code = (currency or "").strip().upper()
    if code in ("₽", "RUB", "RUR"):
        return float(amount)
    if code not in ("$", "USD", "€", "EUR"):
        return None
    rate = get_rates().get(code)
    if not rate or _rates_are_fallback:
        return None
    return float(amount) * rate


def format_rub(amount: float, currency: str) -> str:
    rub = to_rub(amount, currency)
    return f"{rub:,.2f} ₽"
