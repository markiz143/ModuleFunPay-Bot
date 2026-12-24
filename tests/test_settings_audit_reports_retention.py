from contextlib import contextmanager
from datetime import date, datetime, timezone
from types import SimpleNamespace


from database.models import AccountSettings, WorkerState
from workers import scheduled


def _sync_session_provider(factory):
    @contextmanager
    def provider():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    return provider


class _CompletedSubmission:
    def __init__(self, delivered: bool) -> None:
        self.delivered = delivered

    def result(self, timeout=None):
        return self.delivered


def _prepare_daily_report_settings(sync_session) -> None:
    with sync_session() as session:
        session.add(
            AccountSettings(
                account_id=1,
                notify_daily_report=True,
                daily_report_time="23:00",
                timezone_offset=3.0,
            )
        )
        session.commit()


def _patch_daily_report_dependencies(monkeypatch, sync_session, delivered):
    submissions = []

    def submit(payload):
        submissions.append(payload)
        return _CompletedSubmission(delivered)

    monkeypatch.setattr(
        scheduled,
        "get_session_sync",
        _sync_session_provider(sync_session),
    )
    monkeypatch.setattr(
        scheduled,
        "format_daily_report_notification",
        lambda **_kwargs: ("report", None),
    )
    monkeypatch.setattr(
        scheduled,
        "deliver_notification_confirmed",
        lambda *_args, **_kwargs: object(),
    )
    monkeypatch.setattr(
        scheduled,
        "runtime",
        SimpleNamespace(submit=submit),
    )
    return submissions


def test_daily_report_uses_supplied_time_and_sends_once_per_local_day(
    sync_session,
    monkeypatch,
):
    _prepare_daily_report_settings(sync_session)
    submissions = _patch_daily_report_dependencies(
        monkeypatch,
        sync_session,
        delivered=True,
    )
    now = datetime(2026, 7, 30, 20, 1, tzinfo=timezone.utc)
    fp_account = SimpleNamespace(total_balance=1500, username="seller")

    scheduled._check_daily_report(
        SimpleNamespace(),
        1,
        100,
        fp_account,
        "23:01",
        now,
    )
    scheduled._check_daily_report(
        SimpleNamespace(),
        1,
        100,
        fp_account,
        "23:01",
        now,
    )

    assert len(submissions) == 1
    with sync_session() as session:
        state = session.query(WorkerState).filter_by(account_id=1).one()
        assert state.daily_report_pending_date is None
        assert state.balance_start_date.isoformat() == "2026-07-30"
        assert state.last_daily_report is not None


def test_failed_daily_report_delivery_releases_claim_for_retry(
    sync_session,
    monkeypatch,
):
    _prepare_daily_report_settings(sync_session)
    submissions = _patch_daily_report_dependencies(
        monkeypatch,
        sync_session,
        delivered=False,
    )
    now = datetime(2026, 7, 30, 20, 1, tzinfo=timezone.utc)
    fp_account = SimpleNamespace(total_balance=1500, username="seller")

    scheduled._check_daily_report(
        SimpleNamespace(),
        1,
        100,
        fp_account,
        "23:01",
        now,
    )
    scheduled._check_daily_report(
        SimpleNamespace(),
        1,
        100,
        fp_account,
        "23:01",
        now,
    )

    assert len(submissions) == 2
    with sync_session() as session:
        state = session.query(WorkerState).filter_by(account_id=1).one()
        assert state.daily_report_pending_date is None
        assert state.last_daily_report is None


def test_daily_report_collection_failure_releases_claim(sync_session, monkeypatch):
    _prepare_daily_report_settings(sync_session)
    _patch_daily_report_dependencies(monkeypatch, sync_session, delivered=True)
    monkeypatch.setattr(
        scheduled,
        "collect_daily_report_stats",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
    )

    scheduled._check_daily_report(
        SimpleNamespace(),
        1,
        100,
        SimpleNamespace(total_balance=1500, username="seller"),
        "23:01",
        datetime(2026, 7, 30, 20, 1, tzinfo=timezone.utc),
    )

    with sync_session() as session:
        state = session.query(WorkerState).filter_by(account_id=1).one()
        assert state.daily_report_pending_date is None
        assert state.last_daily_report is None


def _required_row_values(table, index: int, account_id: int) -> dict:
    values = {"account_id": account_id}
    for column in table.columns:
        if column.name in values or column.primary_key:
            continue
        if column.nullable or column.default is not None:
            continue
        if column.server_default is not None:
            continue
        python_type = column.type.python_type
        if python_type is str:
            values[column.name] = f"value-{account_id}-{index}"
        elif python_type is bool:
            values[column.name] = False
        elif python_type is int:
            values[column.name] = index + 1
        elif python_type is float:
            values[column.name] = float(index + 1)
        elif python_type is datetime:
            values[column.name] = datetime.now(timezone.utc)
        elif python_type is date:
            values[column.name] = date.today()
        else:
            raise AssertionError(
                f"Unsupported required type {column.type} "
                f"for {table.name}.{column.name}"
            )
    return values
