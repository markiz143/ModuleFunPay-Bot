from datetime import datetime, timezone
from decimal import Decimal


def withdrawal_totals(fp_account, start: datetime, end: datetime, logs) -> dict:
    # Не складывать историю FunPay с журналом: вывод посчитается дважды.
    completed = [log for log in logs if log.status == "completed"]
    by_id = {str(log.withdrawal_id): log for log in completed if log.withdrawal_id}
    unmatched_logs = list(completed)

    def _log_for(tx_id: str, amount: Decimal, stamp: datetime):
        log = by_id.get(tx_id) if tx_id else None
        if log is None:
            for candidate in unmatched_logs:
                done = candidate.completed_at or candidate.created_at
                if done is None:
                    continue
                done = done.replace(tzinfo=timezone.utc) if done.tzinfo is None else done.astimezone(timezone.utc)
                if (
                    abs(Decimal(str(candidate.amount)) - amount) < Decimal("0.01")
                    and abs((done - stamp).total_seconds()) <= 600
                ):
                    log = candidate
                    break
        if log is not None and log in unmatched_logs:
            unmatched_logs.remove(log)
        return log
    try:
        transactions = fp_account.get_finance_transactions(
            transaction_filter="withdraw", max_pages=20, since=start,
        )
        if not getattr(fp_account, "finance_transactions_complete", False):
            raise ValueError("Withdrawal history is incomplete")
        amount = Decimal("0")
        commission = Decimal("0")
        commission_known = True
        seen = set()
        for tx in transactions:
            if tx.get("type") != "withdrawal" or tx.get("status") not in ("complete", "waiting"):
                continue
            stamp = tx.get("parsed_date")
            if stamp is None:
                raise ValueError("Withdrawal date is unavailable")
            stamp = stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)
            if not start <= stamp < end:
                continue
            if tx.get("currency") not in ("₽", "RUB", "руб."):
                raise ValueError("Withdrawal currency cannot be summed as rubles")
            tx_id = str(tx.get("id") or "")
            if tx_id and tx_id in seen:
                continue
            if tx_id:
                seen.add(tx_id)
            tx_amount = abs(Decimal(str(tx.get("amount", 0))))
            amount += tx_amount
            fee = tx.get("commission")
            if fee is None:
                own = _log_for(tx_id, tx_amount, stamp)
                if own is not None:
                    fee = own.commission or 0
            if fee is None:
                commission_known = False
            else:
                commission += Decimal(str(fee))
        return {
            "withdrawal_amount": amount,
            "withdrawal_commission": commission if commission_known else None,
            "withdrawal_source": "funpay",
        }
    except Exception:
        return {
            "withdrawal_amount": sum((Decimal(str(log.amount)) for log in completed), Decimal("0")),
            "withdrawal_commission": sum((Decimal(str(log.commission or 0)) for log in completed), Decimal("0")),
            "withdrawal_source": "module_only",
        }
