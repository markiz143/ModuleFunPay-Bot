from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

LANGUAGE_TIMEZONE_DEFAULTS: dict[str, tuple[str, float]] = {
    "ru": ("Europe/Moscow", 3.0),
    "en": ("America/New_York", -5.0),
    "uk": ("Europe/Kyiv", 2.0),
}

OFFSET_TIMEZONE_NAMES: dict[float, str] = {
    -8.0: "America/Los_Angeles",
    -7.0: "America/Denver",
    -6.0: "America/Chicago",
    -5.0: "America/New_York",
    -4.0: "America/Halifax",
    -3.0: "America/Argentina/Buenos_Aires",
    0.0: "Europe/London",
    1.0: "Europe/Berlin",
    2.0: "Europe/Kyiv",
    3.0: "Europe/Moscow",
    4.0: "Asia/Dubai",
    5.0: "Asia/Yekaterinburg",
    5.5: "Asia/Kolkata",
    6.0: "Asia/Omsk",
    7.0: "Asia/Novosibirsk",
    8.0: "Asia/Irkutsk",
    9.0: "Asia/Tokyo",
    10.0: "Asia/Vladivostok",
    11.0: "Asia/Magadan",
    12.0: "Asia/Kamchatka",
}


def timezone_name_for_language(language: str) -> str:
    return LANGUAGE_TIMEZONE_DEFAULTS.get(
        language,
        LANGUAGE_TIMEZONE_DEFAULTS["ru"],
    )[0]


def timezone_offset_for_language(language: str) -> float:
    return LANGUAGE_TIMEZONE_DEFAULTS.get(
        language,
        LANGUAGE_TIMEZONE_DEFAULTS["ru"],
    )[1]


def timezone_name_for_offset(offset: float | int | None) -> str | None:
    try:
        normalized = float(offset)
    except (TypeError, ValueError):
        return None
    return OFFSET_TIMEZONE_NAMES.get(normalized)


def timezone_for_offset(offset: float | int | None) -> tzinfo:
    name = timezone_name_for_offset(offset)
    if name:
        try:
            return ZoneInfo(name)
        except ZoneInfoNotFoundError:
            pass
    try:
        normalized = float(offset)
    except (TypeError, ValueError):
        normalized = 3.0
    return timezone(timedelta(hours=normalized))


def timezone_for_settings(settings: object | None) -> tzinfo:
    name = getattr(settings, "timezone_name", None) if settings else None
    if isinstance(name, str) and name.strip():
        try:
            return ZoneInfo(name.strip())
        except (ZoneInfoNotFoundError, ValueError, OSError):
            pass
    offset = getattr(settings, "timezone_offset", 3.0) if settings else 3.0
    return timezone_for_offset(offset)


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def to_account_time(value: datetime, account_timezone: tzinfo) -> datetime:
    return as_utc(value).astimezone(account_timezone)


def local_day_bounds_utc(
    selected_day: date | datetime,
    account_timezone: tzinfo,
) -> tuple[datetime, datetime]:
    day = selected_day.date() if isinstance(selected_day, datetime) else selected_day
    start_local = datetime.combine(day, time.min, tzinfo=account_timezone)
    end_local = datetime.combine(
        day + timedelta(days=1),
        time.min,
        tzinfo=account_timezone,
    )
    return (
        start_local.astimezone(timezone.utc),
        end_local.astimezone(timezone.utc),
    )


_ZONE_CACHE_TTL = 60.0
_account_zone_cache: dict[int, tuple[float, tzinfo]] = {}
_user_zone_cache: dict[int, tuple[float, tzinfo]] = {}


def account_timezone(account_id: int | None) -> tzinfo:
    import time as _time

    if not account_id:
        return timezone_for_offset(3.0)
    now = _time.monotonic()
    cached = _account_zone_cache.get(int(account_id))
    if cached and now - cached[0] < _ZONE_CACHE_TTL:
        return cached[1]
    try:
        from database.models import AccountSettings
        from database.session import get_session_sync

        with get_session_sync() as session:
            settings = session.query(AccountSettings).filter_by(account_id=int(account_id)).first()
            zone = timezone_for_settings(settings)
    except Exception:
        zone = timezone_for_offset(3.0)
    _account_zone_cache[int(account_id)] = (now, zone)
    return zone


def user_timezone(user_id: int | None) -> tzinfo:
    import time as _time

    if not user_id:
        return timezone_for_offset(3.0)
    now = _time.monotonic()
    cached = _user_zone_cache.get(int(user_id))
    if cached and now - cached[0] < _ZONE_CACHE_TTL:
        return cached[1]
    zone = None
    try:
        from database.models import AccountSettings, FunPayAccount, User
        from database.session import get_session_sync

        with get_session_sync() as session:
            account_id = session.query(FunPayAccount.id).filter_by(
                user_id=int(user_id)
            ).order_by(FunPayAccount.id.asc()).limit(1).scalar()
            if account_id is not None:
                settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
                zone = timezone_for_settings(settings)
            else:
                user = session.get(User, int(user_id))
                language = getattr(user, "language", None) or "ru"
                zone = ZoneInfo(timezone_name_for_language(language))
    except Exception:
        zone = None
    zone = zone or timezone_for_offset(3.0)
    _user_zone_cache[int(user_id)] = (now, zone)
    return zone


def forget_cached_timezones() -> None:
    _account_zone_cache.clear()
    _user_zone_cache.clear()


def account_now(account_id: int | None) -> datetime:
    return datetime.now(account_timezone(account_id))


def account_local(value: datetime | None, account_id: int | None) -> datetime | None:
    return to_account_time(value, account_timezone(account_id)) if value else None


def user_local(value: datetime | None, user_id: int | None) -> datetime | None:
    return to_account_time(value, user_timezone(user_id)) if value else None


_PERIOD_ALIASES = {
    "today": "day", "day": "day", "1d": "day",
    "week": "week", "7d": "week",
    "month": "month", "30d": "month",
}


def calendar_period_start_utc(
    period: str | None,
    local_timezone: tzinfo,
    *,
    now: datetime | None = None,
) -> datetime | None:
    kind = _PERIOD_ALIASES.get(str(period or "").lower())
    if kind is None:
        return None
    current = as_utc(now) if now is not None else datetime.now(timezone.utc)
    local_now = current.astimezone(local_timezone)
    day_start = datetime.combine(local_now.date(), time.min, tzinfo=local_timezone)
    if kind == "week":
        day_start -= timedelta(days=local_now.weekday())
    elif kind == "month":
        day_start = day_start.replace(day=1)
    return day_start.astimezone(timezone.utc)


def calendar_period_start_naive_utc(
    period: str | None,
    local_timezone: tzinfo,
    *,
    now: datetime | None = None,
) -> datetime | None:
    start = calendar_period_start_utc(period, local_timezone, now=now)
    return start.replace(tzinfo=None) if start is not None else None
