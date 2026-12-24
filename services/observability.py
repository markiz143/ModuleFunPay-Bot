from __future__ import annotations

import logging
import os
import re
from typing import Any

order_logger = logging.getLogger("orders")

_SECRET_PATTERNS = [
    re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{30,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"(?i)(golden_key|phpsessid|password|passwd|secret|token|api[_-]?key|authorization)"
               r"(\s*[=:]\s*|\"\s*:\s*\")[^\s\"',;&]{6,}"),
    re.compile(r"\b[A-Za-z0-9_-]{43}=(?![A-Za-z0-9])"),
    re.compile(r"\b(?:\d[ -]?){13,19}\b"),
    re.compile(r"\b[a-f0-9]{32}\b"),
]
_SECRET_KEYS = re.compile(r"(?i)(golden|key|token|secret|password|passwd|cookie|session|authorization|card|proxy)")


def scrub(value: Any, depth: int = 0) -> Any:
    if depth > 8:
        return value
    if isinstance(value, str):
        for pattern in _SECRET_PATTERNS:
            value = pattern.sub(lambda m: (m.group(1) + m.group(2) + "[REDACTED]") if m.lastindex and m.lastindex >= 2
                                else "[REDACTED]", value)
        return value
    if isinstance(value, dict):
        return {k: ("[REDACTED]" if isinstance(k, str) and _SECRET_KEYS.search(k) and isinstance(v, (str, bytes))
                    else scrub(v, depth + 1)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(scrub(v, depth + 1) for v in value)
    return value


def _before_send(event: Any, _hint: Any) -> Any:
    return scrub(event)


def init_sentry() -> bool:
    dsn = (os.getenv("SENTRY_DSN") or "").strip()
    if not dsn:
        return False
    try:
        import sentry_sdk
        from sentry_sdk.integrations.logging import LoggingIntegration
    except ImportError:
        logging.getLogger("observability").warning("SENTRY_DSN задан, но sentry-sdk не установлен")
        return False
    try:
        traces = float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0") or 0)
    except ValueError:
        traces = 0.0
    sentry_sdk.init(
        dsn=dsn,
        environment=os.getenv("SENTRY_ENVIRONMENT", "production"),
        release=os.getenv("SENTRY_RELEASE") or None,
        send_default_pii=False,
        traces_sample_rate=max(0.0, min(traces, 1.0)),
        max_breadcrumbs=50,
        before_send=_before_send,
        before_breadcrumb=lambda crumb, _hint: scrub(crumb),
        integrations=[LoggingIntegration(level=logging.INFO, event_level=logging.ERROR)],
    )
    logging.getLogger("observability").info("Sentry включён (environment=%s)",
                                            os.getenv("SENTRY_ENVIRONMENT", "production"))
    return True


def order_log(step: str, order_id: Any = None, account_id: Any = None, user_id: Any = None, **fields: Any) -> None:
    try:
        parts = [f"order={order_id}" if order_id is not None else "order=-",
                 f"account={account_id}" if account_id is not None else "account=-"]
        if user_id is not None:
            parts.append(f"user={user_id}")
        parts.append(f"step={step}")
        for key, value in fields.items():
            if value is None:
                continue
            text = scrub(str(value)).replace("\n", " ")
            parts.append(f"{key}={text[:120]}")
        order_logger.info(" ".join(parts))
    except Exception:  # журнал не должен ломать обработку заказа
        pass


def configure_order_log_file(log_dir, suffix: str = "") -> None:
    from logging.handlers import RotatingFileHandler
    from pathlib import Path

    if any(getattr(h, "_module_funpay_orders", False) for h in order_logger.handlers):
        return
    path = Path(log_dir)
    path.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path / f"orders{suffix}.log", maxBytes=20 * 1024 * 1024, backupCount=10, encoding="utf-8")
    handler._module_funpay_orders = True  # type: ignore[attr-defined]
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s | %(message)s", datefmt="%d.%m.%Y %H:%M:%S"))
    order_logger.addHandler(handler)
    order_logger.setLevel(logging.INFO)
