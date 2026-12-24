from contextlib import contextmanager
from datetime import datetime, timezone

from database.models import AccountSettings, FunPayAccount, User
from services import timezone_defaults as tz
from services.reminder_templates import render_reminder_template


def _sessions(sync_session):
    @contextmanager
    def factory():
        session = sync_session()
        try:
            yield session
        finally:
            session.close()

    return factory


def test_account_and_user_timezone_follow_bot_settings(sync_session, monkeypatch):
    with sync_session() as session:
        session.add(User(id=1, language="ru"))
        session.flush()
        session.add(FunPayAccount(id=7, user_id=1, username="seller", golden_key_encrypted="x"))
        session.add(AccountSettings(account_id=7, timezone_offset=-8.0, timezone_name="America/Los_Angeles"))
        session.commit()
    monkeypatch.setattr("database.session.get_session_sync", _sessions(sync_session))
    tz.forget_cached_timezones()

    stored = datetime(2026, 10, 30, 12, 0, tzinfo=timezone.utc)
    assert tz.account_local(stored, 7).strftime("%H:%M") == "05:00"
    assert tz.user_local(stored, 1).strftime("%H:%M") == "05:00"
    winter = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    assert tz.account_local(winter, 7).strftime("%H:%M") == "04:00"
    assert tz.account_local(None, 7) is None
    tz.forget_cached_timezones()


def test_buyer_reminder_time_respects_daylight_saving(monkeypatch):
    class _Now(datetime):
        @classmethod
        def now(cls, zone=None):
            return datetime(2026, 10, 30, 12, 0, tzinfo=timezone.utc).astimezone(zone)

    monkeypatch.setattr("services.reminder_templates.datetime", _Now)
    text = render_reminder_template("$time", {"order_id": "A1", "buyer": "b", "price": 1}, timezone_offset=-8.0)
    assert text == "05:00"
