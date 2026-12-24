import json
import logging
from datetime import datetime, time, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from database.models import AccountSettings, WorkerState
from database.session import get_session, get_session_sync
from services.timezone_defaults import timezone_for_settings


STATUS_CHAT_COMMAND = "!status"
logger = logging.getLogger("services.status")


def status_command_for(settings: AccountSettings) -> str:
    value = getattr(settings, "status_command", None) or STATUS_CHAT_COMMAND
    return " ".join(value.strip().lower().split()) or STATUS_CHAT_COMMAND


def _parse_clock(value: str | None, fallback: time) -> time:
    try:
        return datetime.strptime(value or "", "%H:%M").time()
    except (TypeError, ValueError):
        return fallback


def resolve_status_text(
    settings: AccountSettings,
    *,
    now: datetime | None = None,
) -> Optional[str]:
    if not settings.status_enabled:
        return None
    if not getattr(settings, "status_schedule_enabled", False):
        return settings.status_text

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    local_time = current.astimezone(timezone_for_settings(settings)).time()
    start = _parse_clock(
        getattr(settings, "status_schedule_start", None),
        time(hour=9),
    )
    end = _parse_clock(
        getattr(settings, "status_schedule_end", None),
        time(hour=18),
    )
    inside_interval = (
        start <= local_time < end
        if start < end
        else local_time >= start or local_time < end
    )
    scheduled_text = (
        getattr(settings, "status_schedule_inside_text", None)
        if inside_interval
        else getattr(settings, "status_schedule_outside_text", None)
    )
    return scheduled_text or settings.status_text


def scheduled_status_transition_at(
    settings: AccountSettings,
    *,
    now: datetime | None = None,
) -> datetime | None:
    if (
        not settings.status_enabled
        or not getattr(settings, "status_schedule_enabled", False)
    ):
        return None

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    account_timezone = timezone_for_settings(settings)
    local_now = current.astimezone(account_timezone)
    start = _parse_clock(
        getattr(settings, "status_schedule_start", None),
        time(hour=9),
    )
    end = _parse_clock(
        getattr(settings, "status_schedule_end", None),
        time(hour=18),
    )

    candidates: list[datetime] = []
    for days_ago in range(3):
        local_date = local_now.date() - timedelta(days=days_ago)
        for boundary_time in (start, end):
            boundary = datetime.combine(
                local_date,
                boundary_time,
                tzinfo=account_timezone,
            )
            if boundary <= local_now:
                candidates.append(boundary)

    for boundary in sorted(candidates, reverse=True):
        boundary_utc = boundary.astimezone(timezone.utc)
        before = resolve_status_text(
            settings,
            now=boundary_utc - timedelta(seconds=1),
        )
        after = resolve_status_text(
            settings,
            now=boundary_utc + timedelta(seconds=1),
        )
        if before != after:
            return boundary_utc
    return None


def latest_status_change_at(
    settings: AccountSettings,
    *,
    now: datetime | None = None,
) -> datetime | None:
    manual = getattr(settings, "status_set_at", None)
    if manual is not None and manual.tzinfo is None:
        manual = manual.replace(tzinfo=timezone.utc)

    scheduled = scheduled_status_transition_at(settings, now=now)
    if scheduled is not None and (manual is None or scheduled > manual):
        return scheduled
    return manual


def sync_scheduled_status_timestamp(
    account_id: int,
    *,
    now: datetime | None = None,
) -> bool:
    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(
            account_id=account_id,
        ).first()
        if settings is None:
            return False

        transition = scheduled_status_transition_at(settings, now=now)
        if transition is None:
            return False

        stored = settings.status_set_at
        if stored is not None and stored.tzinfo is None:
            stored = stored.replace(tzinfo=timezone.utc)
        if stored is not None and stored >= transition:
            return False

        settings.status_set_at = transition
        session.commit()
        logger.info(
            "[%s] Зафиксирована автоматическая смена статуса: %s",
            account_id,
            transition.isoformat(),
        )
        return True


class StatusService:
    @staticmethod
    async def get_status_text(account_id: int) -> Optional[str]:
        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings).where(AccountSettings.account_id == account_id)
            )
            settings = result.scalar_one_or_none()
            if not settings or not settings.status_enabled:
                return None
            return resolve_status_text(settings)

    @staticmethod
    async def set_status(account_id: int, status_text: Optional[str]) -> None:
        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings).where(AccountSettings.account_id == account_id)
            )
            settings = result.scalar_one_or_none()
            if settings:
                settings.status_text = status_text
                settings.status_set_at = datetime.now(timezone.utc)
                await session.commit()

    @staticmethod
    async def toggle_status(account_id: int) -> bool:
        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings).where(AccountSettings.account_id == account_id)
            )
            settings = result.scalar_one_or_none()
            if settings:
                settings.status_enabled = not settings.status_enabled
                settings.status_set_at = datetime.now(timezone.utc)
                await session.commit()

    @staticmethod
    async def touch_status_timestamp(
        account_id: int,
        *,
        changed_at: datetime | None = None,
    ) -> None:
        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings).where(AccountSettings.account_id == account_id)
            )
            settings = result.scalar_one_or_none()
            if settings:
                settings.status_set_at = changed_at or datetime.now(timezone.utc)
                await session.commit()
                return settings.status_enabled
            return False

    @staticmethod
    async def get_quick_statuses(account_id: int) -> list[str]:
        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings).where(AccountSettings.account_id == account_id)
            )
            settings = result.scalar_one_or_none()
            if not settings or not settings.status_quick_list:
                return []
            try:
                return json.loads(settings.status_quick_list)
            except:
                return []

    @staticmethod
    async def add_quick_status(account_id: int, status_text: str) -> None:
        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings)
                .where(AccountSettings.account_id == account_id)
                .with_for_update()
            )
            settings = result.scalar_one_or_none()
            if settings:
                quick_list = []
                if settings.status_quick_list:
                    try:
                        quick_list = json.loads(settings.status_quick_list)
                    except:
                        pass
                if status_text not in quick_list:
                    quick_list.append(status_text)
                    settings.status_quick_list = json.dumps(
                        quick_list,
                        ensure_ascii=False,
                    )
                    await session.commit()

    @staticmethod
    async def remove_quick_status_value(
        account_id: int,
        expected_text: str,
    ) -> bool:
        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings)
                .where(AccountSettings.account_id == account_id)
                .with_for_update()
            )
            settings = result.scalar_one_or_none()
            if not settings or not settings.status_quick_list:
                return False
            try:
                quick_list = json.loads(settings.status_quick_list)
            except (TypeError, ValueError):
                return False
            if expected_text not in quick_list:
                return False
            quick_list.remove(expected_text)
            settings.status_quick_list = json.dumps(
                quick_list,
                ensure_ascii=False,
            )
            await session.commit()
            return True

    @staticmethod
    async def edit_quick_status_value(
        account_id: int,
        expected_text: str,
        new_text: str,
    ) -> bool:
        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings)
                .where(AccountSettings.account_id == account_id)
                .with_for_update()
            )
            settings = result.scalar_one_or_none()
            if not settings or not settings.status_quick_list:
                return False
            try:
                quick_list = json.loads(settings.status_quick_list)
            except (TypeError, ValueError):
                return False
            if expected_text not in quick_list:
                return False
            if new_text != expected_text and new_text in quick_list:
                return False
            index = quick_list.index(expected_text)
            quick_list[index] = new_text
            settings.status_quick_list = json.dumps(
                quick_list,
                ensure_ascii=False,
            )
            await session.commit()
            return True

    @staticmethod
    async def remove_quick_status(account_id: int, index: int) -> None:
        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings).where(AccountSettings.account_id == account_id)
            )
            settings = result.scalar_one_or_none()
            if settings and settings.status_quick_list:
                try:
                    quick_list = json.loads(settings.status_quick_list)
                    if 0 <= index < len(quick_list):
                        quick_list.pop(index)
                        settings.status_quick_list = json.dumps(quick_list, ensure_ascii=False)
                        await session.commit()
                except:
                    pass

    @staticmethod
    async def edit_quick_status(account_id: int, index: int, new_text: str) -> None:
        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings).where(AccountSettings.account_id == account_id)
            )
            settings = result.scalar_one_or_none()
            if settings and settings.status_quick_list:
                try:
                    quick_list = json.loads(settings.status_quick_list)
                    if 0 <= index < len(quick_list):
                        quick_list[index] = new_text
                        settings.status_quick_list = json.dumps(quick_list, ensure_ascii=False)
                        await session.commit()
                except:
                    pass

    @staticmethod
    async def toggle_in_welcome(account_id: int) -> bool:
        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings).where(AccountSettings.account_id == account_id)
            )
            settings = result.scalar_one_or_none()
            if settings:
                settings.status_in_welcome = not settings.status_in_welcome
                await session.commit()
                return settings.status_in_welcome
            return False

    @staticmethod
    async def update_last_manual_action(account_id: int) -> None:
        async with get_session() as session:
            result = await session.execute(
                select(WorkerState).where(WorkerState.account_id == account_id)
            )
            state = result.scalar_one_or_none()
            if not state:
                state = WorkerState(account_id=account_id)
                session.add(state)
            state.last_manual_action_at = datetime.now(timezone.utc)
            await session.commit()

    @staticmethod
    async def get_last_manual_action(account_id: int) -> Optional[datetime]:
        async with get_session() as session:
            result = await session.execute(
                select(WorkerState).where(WorkerState.account_id == account_id)
            )
            state = result.scalar_one_or_none()
            if state:
                return state.last_manual_action_at
            return None
