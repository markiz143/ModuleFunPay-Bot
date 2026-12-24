from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace


from services.finance_report import withdrawal_totals
from funpay_api.account import Account


def test_manual_and_automatic_withdrawals_are_not_double_counted():
    start = datetime(2026, 10, 14, tzinfo=timezone.utc)
    fp = SimpleNamespace(finance_transactions_complete=True)
    fp.get_finance_transactions = lambda **kwargs: [
        dict(id="a", type="withdrawal", status="complete", parsed_date=start, currency="₽", amount=-100),
        dict(id="a", type="withdrawal", status="complete", parsed_date=start, currency="₽", amount=-100),
        dict(id="b", type="withdrawal", status="complete", parsed_date=start, currency="₽", amount=-200),
        dict(id="c", type="withdrawal", status="waiting", parsed_date=start, currency="₽", amount=-500),
    ]
    log = SimpleNamespace(status="completed", withdrawal_id="a", amount=100, commission=3,
                          completed_at=start, created_at=start)
    result = withdrawal_totals(fp, start, start + timedelta(days=1), [log])
    assert result["withdrawal_amount"] == Decimal("800")
    assert result["withdrawal_commission"] is None
    assert result["withdrawal_source"] == "funpay"


def test_bot_withdrawals_still_processing_count_with_their_fee():
    start = datetime(2026, 10, 28, 21, 0, tzinfo=timezone.utc)
    fp = SimpleNamespace(finance_transactions_complete=True)
    fp.get_finance_transactions = lambda **kwargs: [
        dict(type="withdrawal", status="waiting", parsed_date=datetime(2026, 10, 29, 19, 50),
             currency="₽", amount=-211.0, commission=None),
        dict(type="withdrawal", status="waiting", parsed_date=datetime(2026, 10, 29, 15, 9),
             currency="₽", amount=-200.0, commission=None),
    ]
    logs = [
        SimpleNamespace(status="completed", withdrawal_id=None, amount=200.0, commission=30.0,
                        completed_at=datetime(2026, 10, 29, 15, 9, 17, tzinfo=timezone.utc), created_at=None),
        SimpleNamespace(status="completed", withdrawal_id=None, amount=211.0, commission=30.0,
                        completed_at=datetime(2026, 10, 29, 19, 50, 34, tzinfo=timezone.utc), created_at=None),
    ]
    result = withdrawal_totals(fp, start, start + timedelta(days=1), logs)
    assert result["withdrawal_amount"] == Decimal("411")
    assert result["withdrawal_commission"] == Decimal("60")


def test_unavailable_funpay_history_has_explicit_module_only_scope():
    start = datetime(2026, 10, 14, tzinfo=timezone.utc)
    fp = SimpleNamespace(get_finance_transactions=lambda **kwargs: [], finance_transactions_complete=False)
    logs = [SimpleNamespace(status="completed", withdrawal_id="a", amount=39.04, commission=1.1712)]
    result = withdrawal_totals(fp, start, start + timedelta(days=1), logs)
    assert result["withdrawal_source"] == "module_only"
    assert result["withdrawal_amount"] == Decimal("39.04")


def test_finance_parser_preserves_id_decimal_and_checks_period_boundary():
    account = Account.__new__(Account)
    account.id = 1
    account._parse_funpay_date = lambda value: datetime(2026, 10, 13, 21, 0)
    markup = '''<div class="dyn-table-body">
      <div class="tc-item transaction-status-complete" data-transaction="withdrawal-1">
        <span class="tc-title">Вывод денег</span>
        <div class="tc-price">−1 234,56 <span class="unit">₽</span></div>
        <span class="tc-date-time">вчера, 00:00</span>
      </div></div><input name="continue" value="more">'''
    account.method = lambda *args, **kwargs: SimpleNamespace(content=markup.encode())
    result = account.get_finance_transactions(
        transaction_filter="withdraw", max_pages=1,
        since=datetime(2026, 10, 14, tzinfo=timezone.utc),
    )
    assert result[0]["id"] == "withdrawal-1"
    assert result[0]["amount"] == -1234.56
    assert account.finance_transactions_complete is True
