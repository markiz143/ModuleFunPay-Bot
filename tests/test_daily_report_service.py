from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from database.models import (
    AutoDeliveryProduct,
    AutoDeliveryLotConfig,
    ChatLog,
    DeliveryLog,
    MessageLog,
    OrderLog,
    RaiseLog,
    ReviewLog,
    WithdrawalLog,
)
from services.daily_report_service import collect_daily_report_stats
from workers.notification_formatter import format_daily_report_notification


DAY_START = datetime(2026, 10, 8, tzinfo=timezone.utc)
DAY_END = DAY_START + timedelta(days=1)


def _order(order_id, status, *, lot_id=1, lot_name="Лот", created_at=DAY_START):
    values = {
        "account_id": 1,
        "order_id": order_id,
        "lot_id": lot_id,
        "lot_name": lot_name,
        "buyer": f"buyer-{order_id}",
        "amount": 10.0,
        "commission": 1.0,
        "status": status,
        "created_at": created_at,
    }
    if hasattr(OrderLog, "confirmed_at") and status == "confirmed":
        values["confirmed_at"] = created_at
    if hasattr(OrderLog, "refunded_at") and status == "refunded":
        values["refunded_at"] = created_at
    return OrderLog(**values)


def test_daily_report_aggregates_period_events_without_status_or_retention_caps(
    sync_session,
):
    with sync_session() as session:
        session.add_all([
            _order("new", "new", lot_id=1, lot_name="Первый"),
            _order("confirmed", "confirmed", lot_id=1, lot_name="Первый"),
            _order("refunded", "refunded", lot_id=2, lot_name="Второй"),
            _order("old", "confirmed", created_at=DAY_START - timedelta(seconds=1)),
            DeliveryLog(
                account_id=1,
                lot_id=1,
                order_id="new",
                lot_name="Первый",
                buyer="buyer",
                items_count=3,
                status="success",
                created_at=DAY_START,
            ),
            MessageLog(
                account_id=1,
                chat_id="one",
                chat_name="one",
                direction="sent",
                message_type="welcome",
                created_at=DAY_START,
            ),
            MessageLog(
                account_id=1,
                chat_id="one",
                chat_name="one",
                direction="received",
                message_type="manual",
                created_at=DAY_START,
            ),
            ChatLog(
                account_id=1,
                chat_id="one",
                chat_name="one",
                created_at=DAY_START,
            ),
            ReviewLog(
                account_id=1,
                order_id="confirmed",
                buyer="buyer",
                stars=5,
                status="success",
                created_at=DAY_START,
                replied_at=DAY_START,
            ),
            AutoDeliveryProduct(
                account_id=1,
                lot_id=1,
                lot_name="Первый",
                content_encrypted="delivered",
                is_delivered=True,
                created_at=DAY_START,
            ),
            AutoDeliveryLotConfig(
                account_id=1,
                lot_id=1,
                lot_name="Первый",
                enabled=True,
            ),
            WithdrawalLog(
                account_id=1,
                method="card",
                amount=39.04,
                commission=1.17,
                status="completed",
                completed_at=DAY_START,
                created_at=DAY_START,
            ),
        ])
        session.add_all([
            RaiseLog(
                account_id=1,
                category_name=f"category-{index}",
                lots_raised=25,
                created_at=DAY_START,
            )
            for index in range(125)
        ])
        session.commit()

        stats = collect_daily_report_stats(
            session,
            1,
            DAY_START,
            DAY_END,
            balance_available=127.00000001,
        )

    assert stats["orders_sales"] == 3
    assert stats["orders_confirmed"] == 1
    assert stats["orders_refunded"] == 1
    assert stats["raises"] == 125
    assert stats["auto_deliveries"] == 1
    assert stats["items_delivered"] == 3
    assert stats["auto_replies"] == 1
    assert stats["new_chats"] == 1
    assert stats["reviews_total"] == 1
    assert stats["review_replies"] == 1
    assert stats["configured_auto_delivery_lots"] == 1
    assert stats["lots_low_stock"] == 1
    assert stats["withdrawn_amount"] == Decimal("39.04")
    assert stats["withdrawal_commission"] == Decimal("1.17")
    assert [lot["sales"] for lot in stats["top_lots"]] == [2, 1]


def test_daily_report_formatter_matches_requested_sections_and_money_format():
    text, _ = format_daily_report_notification(
        "seller",
        "08.10.2026",
        {
            "orders_sales": 8,
            "orders_confirmed": 7,
            "orders_refunded": 0,
            "withdrawn_amount": 39.040000000000006,
            "withdrawal_commission": 1.2,
            "balance_available": 127.00000001,
            "items_delivered": 0,
            "items_remaining": 0,
            "configured_auto_delivery_lots": 0,
            "lots_low_stock": 0,
        },
        settings=SimpleNamespace(
            report_include_orders=True,
            report_include_finances=True,
            report_include_automation=False,
            report_include_communication=False,
            report_include_reviews=False,
            report_include_items=True,
            report_include_balance=True,
            report_include_top_lots=False,
        ),
    )

    assert "Продажи:  <code>8</code>" in text
    assert "Новых:" not in text
    assert "Выведено:  <code>39.04 ₽</code>" in text
    assert "Комиссия FunPay:  <code>1.2 ₽</code>" in text
    assert "Чистый доход" not in text
    assert "Возвраты:" not in text
    assert "Доступно к выводу:  <code>127 ₽</code>" in text
    assert "На начало дня" not in text
    assert "На конец дня" not in text
    assert "Заканчивается" not in text


def test_daily_report_uses_complete_funpay_history_for_manual_withdrawals(
    sync_session,
):
    class FinanceAccount:
        finance_transactions_complete = True

        def get_finance_transactions(self, **kwargs):
            assert kwargs == {
                "transaction_filter": "withdraw",
                "max_pages": 20,
                "since": DAY_START,
            }
            return [
                {
                    "id": "auto-1",
                    "type": "withdrawal",
                    "status": "complete",
                    "amount": -500,
                    "commission": None,
                    "currency": "₽",
                    "parsed_date": DAY_START,
                },
                {
                    "id": "manual-1",
                    "type": "withdrawal",
                    "status": "complete",
                    "amount": -200,
                    "commission": 6,
                    "currency": "₽",
                    "parsed_date": DAY_START + timedelta(hours=1),
                },
            ]

    with sync_session() as session:
        session.add(WithdrawalLog(
            account_id=1,
            method="card",
            amount=500,
            commission=15,
            status="completed",
            withdrawal_id="auto-1",
            completed_at=DAY_START,
            created_at=DAY_START,
        ))
        session.commit()

        stats = collect_daily_report_stats(
            session,
            1,
            DAY_START,
            DAY_END,
            balance_available=0,
            fp_account=FinanceAccount(),
        )

    assert stats["withdrawn_amount"] == Decimal("700")
    assert stats["withdrawal_commission"] == Decimal("21")
    assert stats["withdrawal_source"] == "funpay"


def test_daily_report_formatter_does_not_claim_unknown_commission_is_zero():
    text, _ = format_daily_report_notification(
        "seller",
        "08.10.2026",
        {"withdrawn_amount": 500, "withdrawal_commission": None},
        settings=SimpleNamespace(
            report_include_orders=False,
            report_include_finances=True,
            report_include_automation=False,
            report_include_communication=False,
            report_include_reviews=False,
            report_include_items=False,
            report_include_balance=False,
            report_include_top_lots=False,
        ),
    )

    assert "Комиссия FunPay:  <code>нет данных</code>" in text
