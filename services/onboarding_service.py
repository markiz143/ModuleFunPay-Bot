from sqlalchemy import select

from database.models import User
from database.session import get_session
from services.timezone_defaults import timezone_name_for_language


class OnboardingService:
    ENTRY_STAGES = {"language", "welcome"}
    SUPPORTED_LANGUAGES = {"ru", "en", "uk"}
    _stage_cache: dict[int, str] = {}

    @classmethod
    async def get_entry_stage(cls, user_id: int) -> str:
        cached = cls._stage_cache.get(user_id)
        if cached is not None:
            return cached

        async with get_session() as session:
            result = await session.execute(
                select(User.id, User.onboarding_stage).where(User.id == user_id)
            )
            row = result.one_or_none()

        if row is None:
            return "complete"
        stage = row.onboarding_stage

        if stage == "legal":
            stage = "welcome"
        normalized = stage if stage in cls.ENTRY_STAGES else "complete"
        cls._stage_cache[user_id] = normalized
        return normalized

    @classmethod
    async def select_language(cls, user_id: int, language: str) -> bool:
        if language not in cls.SUPPORTED_LANGUAGES:
            raise ValueError("Unsupported onboarding language")

        async with get_session() as session:
            user = await session.get(User, user_id)
            if not user or user.onboarding_stage != "language":
                return False
            user.language = language
            user.timezone = timezone_name_for_language(language)
            user.onboarding_stage = "welcome"
        cls._stage_cache[user_id] = "welcome"
        return True

    @staticmethod
    async def mark_started(user_id: int) -> None:
        async with get_session() as session:
            user = await session.get(User, user_id)
            if user:
                user.onboarding_started = True

    @classmethod
    async def mark_completed(cls, user_id: int) -> None:
        async with get_session() as session:
            user = await session.get(User, user_id)
            if user:
                user.onboarding_started = True
                user.onboarding_completed = True
                user.onboarding_stage = "complete"
        cls._stage_cache[user_id] = "complete"
