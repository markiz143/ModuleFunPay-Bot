import logging
import re
import time
from datetime import datetime, timedelta, timezone

from services.timezone_defaults import account_timezone, local_day_bounds_utc, timezone_for_settings

from sqlalchemy import select

from database.models import AccountSettings, FunPayAccount
from database.session import get_session, get_session_sync
from funpay_api.account import Account, parse_proxy
from funpay_api.exceptions import FunPayError
from services.encryption_service import get_encryption_service

logger = logging.getLogger("services.statistics")


class StatisticsService:
    @staticmethod
    async def get_user_accounts(telegram_id: int) -> list[FunPayAccount]:
        async with get_session() as session:
            result = await session.execute(
                select(FunPayAccount)
                .where(FunPayAccount.user_id == telegram_id)
                .order_by(FunPayAccount.created_at)
            )
            return list(result.scalars().all())

    @staticmethod
    def _create_api_account(db_account: FunPayAccount) -> Account:
        encryption = get_encryption_service()
        golden_key = encryption.decrypt(db_account.golden_key_encrypted)
        proxy_string = (
            encryption.decrypt(db_account.proxy_encrypted)
            if db_account.proxy_encrypted
            else None
        )
        proxy = parse_proxy(proxy_string) if proxy_string else None
        return Account(golden_key=golden_key, proxy=proxy)

    @staticmethod
    def get_account_stats(db_account: FunPayAccount) -> dict:
        try:
            with get_session_sync() as _s:
                _accsettings = _s.query(AccountSettings).filter_by(account_id=db_account.id).first()
                _zone = timezone_for_settings(_accsettings)

            api = StatisticsService._create_api_account(db_account)
            api.get()

            profile = api.get_user_profile()

            _now_local = datetime.now(_zone)
            day_ago = local_day_bounds_utc(_now_local.date(), _zone)[0].replace(tzinfo=None)
            week_ago  = day_ago - timedelta(days=6)
            month_ago = day_ago - timedelta(days=29)

            closed_sales    = StatisticsService._fetch_sales(api, "closed")
            paid_orders     = api.get_sales(state="paid",     max_count=50)
            refunded_orders = StatisticsService._fetch_sales(api, "refunded")

            sales_stats = StatisticsService._calc_period_stats(closed_sales, day_ago, week_ago, month_ago)
            refund_stats = StatisticsService._calc_period_stats(refunded_orders, day_ago, week_ago, month_ago)

            conversion = StatisticsService._calc_conversion(sales_stats, refund_stats)

            available_funds = StatisticsService._calc_available_funds(api)

            msk_now = datetime.now(_zone)

            return {
                "success": True,
                "user_id": api.id,
                "username": api.username,
                "balance": api.total_balance or 0,
                "currency": api.currency or "₽",
                "rating": profile.get("rating"),
                "reviews_count": profile.get("reviews_count", 0),
                "active_orders_count": len(paid_orders),
                "active_orders": paid_orders,
                "sales": closed_sales[:10],
                "refunds": refunded_orders[:10],
                "sales_stats": sales_stats,
                "refund_stats": refund_stats,
                "conversion": conversion,
                "available_funds": available_funds,
                "updated_at": msk_now,
            }
        except FunPayError as e:
            logger.error(f"Ошибка получения статистики {db_account.username}: {e}")
            return {"success": False, "error": str(e)}
        except Exception as e:
            logger.error(f"Неизвестная ошибка статистики {db_account.username}: {e}")
            return {"success": False, "error": str(e)}

    @staticmethod
    def get_active_orders(db_account: FunPayAccount) -> dict:
        try:
            api = StatisticsService._create_api_account(db_account)
            api.get()
            orders = api.get_sales(state="paid", max_count=50)
            return {
                "success": True,
                "orders": orders,
                "username": api.username,
                "user_id": api.id,
            }
        except FunPayError as e:
            return {"success": False, "error": str(e)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    @staticmethod
    def get_recent_sales(db_account: FunPayAccount) -> dict:
        try:
            api = StatisticsService._create_api_account(db_account)
            api.get()
            sales = StatisticsService._fetch_sales(api, "closed", max_items=100)
            return {
                "success": True,
                "sales": sales,
                "username": api.username,
                "user_id": api.id,
            }
        except FunPayError as e:
            return {"success": False, "error": str(e)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    @staticmethod
    def get_recent_refunds(db_account: FunPayAccount) -> dict:
        try:
            api = StatisticsService._create_api_account(db_account)
            api.get()
            refunds = StatisticsService._fetch_sales(api, "refunded", max_items=100)
            return {
                "success": True,
                "refunds": refunds,
                "username": api.username,
                "user_id": api.id,
            }
        except FunPayError as e:
            return {"success": False, "error": str(e)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    @staticmethod
    def get_order_detail(db_account: FunPayAccount, order_id: str) -> dict:
        try:
            api = StatisticsService._create_api_account(db_account)
            api.get()
            detail = api.get_order_details(order_id)
            if not detail.get("lot_url"):
                detail["lot_url"] = StatisticsService._find_lot_url(
                    api,
                    detail.get("lot_name") or detail.get("description"),
                )
            return {"success": True, "order": detail, "username": api.username, "user_id": api.id}
        except FunPayError as e:
            return {"success": False, "error": str(e)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    @staticmethod
    def get_lot_stats(db_account: FunPayAccount) -> dict:
        try:
            with get_session_sync() as _s:
                _accsettings = _s.query(AccountSettings).filter_by(account_id=db_account.id).first()
                _zone = timezone_for_settings(_accsettings)

            api = StatisticsService._create_api_account(db_account)
            api.get()

            try:
                seller_lots = api.get_lots()
            except Exception as exc:
                logger.debug("Не удалось загрузить ссылки лотов: %s", exc)
                seller_lots = []
            lot_urls = {
                StatisticsService._normalize_lot_title(lot.get("description")): lot.get("url", "")
                for lot in seller_lots
                if lot.get("description") and lot.get("url")
            }

            closed_sales = StatisticsService._fetch_sales(api, "closed")
            refunded_orders = StatisticsService._fetch_sales(api, "refunded")

            _now_local = datetime.now(_zone)
            day_ago = local_day_bounds_utc(_now_local.date(), _zone)[0].replace(tzinfo=None)
            week_ago  = day_ago - timedelta(days=6)
            month_ago = day_ago - timedelta(days=29)

            lot_map: dict[str, dict] = {}

            for sale in closed_sales:
                desc = sale["description"]
                if desc not in lot_map:
                    lot_map[desc] = {
                        "description": desc,
                        "sales_day": 0, "sales_week": 0, "sales_month": 0, "sales_all": 0,
                        "revenue_day": 0.0, "revenue_week": 0.0, "revenue_month": 0.0, "revenue_all": 0.0,
                        "refunds_day": 0, "refunds_week": 0, "refunds_month": 0, "refunds_all": 0,
                        "refunds_sum_day": 0.0, "refunds_sum_week": 0.0, "refunds_sum_month": 0.0, "refunds_sum_all": 0.0,
                    }
                lot = lot_map[desc]
                pd = sale.get("parsed_date")
                price = sale["price"]
                lot["sales_all"] += 1
                lot["revenue_all"] += price
                if pd:
                    if pd >= month_ago:
                        lot["sales_month"] += 1
                        lot["revenue_month"] += price
                    if pd >= week_ago:
                        lot["sales_week"] += 1
                        lot["revenue_week"] += price
                    if pd >= day_ago:
                        lot["sales_day"] += 1
                        lot["revenue_day"] += price

            for refund in refunded_orders:
                desc = refund["description"]
                if desc not in lot_map:
                    lot_map[desc] = {
                        "description": desc,
                        "sales_day": 0, "sales_week": 0, "sales_month": 0, "sales_all": 0,
                        "revenue_day": 0.0, "revenue_week": 0.0, "revenue_month": 0.0, "revenue_all": 0.0,
                        "refunds_day": 0, "refunds_week": 0, "refunds_month": 0, "refunds_all": 0,
                        "refunds_sum_day": 0.0, "refunds_sum_week": 0.0, "refunds_sum_month": 0.0, "refunds_sum_all": 0.0,
                    }
                lot = lot_map[desc]
                pd = refund.get("parsed_date")
                price = refund["price"]
                lot["refunds_all"] += 1
                lot["refunds_sum_all"] += price
                if pd:
                    if pd >= month_ago:
                        lot["refunds_month"] += 1
                        lot["refunds_sum_month"] += price
                    if pd >= week_ago:
                        lot["refunds_week"] += 1
                        lot["refunds_sum_week"] += price
                    if pd >= day_ago:
                        lot["refunds_day"] += 1
                        lot["refunds_sum_day"] += price

            lots_list = list(lot_map.values())
            for lot in lots_list:
                lot["url"] = lot_urls.get(
                    StatisticsService._normalize_lot_title(lot.get("description")),
                    "",
                )

            return {
                "success": True,
                "lots": lots_list,
                "username": api.username,
                "user_id": api.id,
            }
        except FunPayError as e:
            return {"success": False, "error": str(e)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    @staticmethod
    def get_combined_stats(accounts: list[FunPayAccount]) -> dict:
        combined = {
            "success": True,
            "accounts": [],
            "total_balance": 0,
            "currency": "₽",
            "total_active_orders": 0,
            "sales_stats": {"day": 0, "week": 0, "month": 0, "all": 0,
                            "day_sum": 0.0, "week_sum": 0.0, "month_sum": 0.0, "all_sum": 0.0},
            "refund_stats": {"day": 0, "week": 0, "month": 0, "all": 0,
                             "day_sum": 0.0, "week_sum": 0.0, "month_sum": 0.0, "all_sum": 0.0},
            "conversion": {"day": 0, "week": 0, "month": 0, "all": 0},
            "per_account": [],
            "updated_at": datetime.now(
                account_timezone(accounts[0].id) if accounts else timezone(timedelta(hours=3))
            ),
        }

        for db_acc in accounts:
            stats = StatisticsService.get_account_stats(db_acc)
            acc_info = {
                "username": db_acc.username,
                "user_id": db_acc.funpay_user_id,
                "status": db_acc.status,
                "success": stats.get("success", False),
            }

            if stats.get("success"):
                acc_info["sales_month"] = stats["sales_stats"]["month"]
                acc_info["revenue_month"] = stats["sales_stats"]["month_sum"]

                combined["total_balance"] += stats.get("balance", 0)
                combined["total_active_orders"] += stats.get("active_orders_count", 0)
                combined["currency"] = stats.get("currency", "₽")

                for period in ("day", "week", "month", "all"):
                    combined["sales_stats"][period] += stats["sales_stats"][period]
                    combined["sales_stats"][f"{period}_sum"] += stats["sales_stats"][f"{period}_sum"]
                    combined["refund_stats"][period] += stats["refund_stats"][period]
                    combined["refund_stats"][f"{period}_sum"] += stats["refund_stats"][f"{period}_sum"]

            combined["per_account"].append(acc_info)

        for period in ("day", "week", "month", "all"):
            s = combined["sales_stats"][period]
            r = combined["refund_stats"][period]
            total = s + r
            combined["conversion"][period] = round(s / total * 100) if total > 0 else 0

        return combined

    @staticmethod
    def _calc_period_stats(orders: list[dict], day_ago, week_ago, month_ago) -> dict:
        day_count = 0
        day_sum = 0.0
        week_count = 0
        week_sum = 0.0
        month_count = 0
        month_sum = 0.0
        all_count = len(orders)
        all_sum = sum(o["price"] for o in orders)

        for o in orders:
            pd = o.get("parsed_date")
            price = o["price"]
            if pd:
                if pd >= day_ago:
                    day_count += 1
                    day_sum += price
                if pd >= week_ago:
                    week_count += 1
                    week_sum += price
                if pd >= month_ago:
                    month_count += 1
                    month_sum += price

        return {
            "day": day_count,
            "day_sum": day_sum,
            "week": week_count,
            "week_sum": week_sum,
            "month": month_count,
            "month_sum": month_sum,
            "all": all_count,
            "all_sum": all_sum,
        }

    @staticmethod
    def _calc_conversion(sales_stats: dict, refund_stats: dict) -> dict:
        result = {}
        for period in ("day", "week", "month", "all"):
            s = sales_stats[period]
            r = refund_stats[period]
            total = s + r
            result[period] = round(s / total * 100) if total > 0 else 0
        return result

    @staticmethod
    def _calc_available_funds(api) -> dict:
        import re

        result = {"hour": 0.0, "day": 0.0, "2day": 0.0}
        try:
            transactions = api.get_finance_transactions(
                transaction_filter="withdraw",
                max_pages=10,
            )
        except Exception as e:
            logger.warning(f"Не удалось загрузить страницу финансов: {e}")
            return result

        for tx in transactions:
            if tx["type"] != "withdrawal":
                continue

            amount = abs(tx["amount"])
            status = (tx.get("status_text") or "").lower().strip()

            is_textually_pending = any(
                marker in status
                for marker in ("выполнится", "через", "процесс", "секунд", "минут", "час", "день", "дн")
            )
            if tx.get("status") != "waiting" and not is_textually_pending:
                continue

            if "процесс" in status or "секунд" in status or "минут" in status:
                result["hour"] += amount
                continue

            hour_match = re.search(r"(\d+)\s*час", status)
            if hour_match:
                hours = int(hour_match.group(1))
                if hours <= 1:
                    result["hour"] += amount
                elif hours <= 24:
                    result["day"] += amount
                else:
                    result["2day"] += amount
                continue

            day_match = re.search(r"(\d+)\s*(?:день|дня|дней|дн)", status)
            if day_match:
                days = int(day_match.group(1))
                if days <= 1:
                    result["day"] += amount
                else:
                    result["2day"] += amount
                continue

            result["2day"] += amount

        return result

    @staticmethod
    def _fetch_sales(
        api,
        state: str,
        max_pages: int = 50,
        max_items: int | None = None,
    ) -> list[dict]:
        all_orders: list[dict] = []
        cursor = None

        for _ in range(max_pages):
            if cursor:
                time.sleep(1)
            page = api.get_sales(state=state, start=cursor or 0, max_count=500)
            if not page:
                break
            all_orders.extend(page)
            if max_items is not None and len(all_orders) >= max_items:
                return all_orders[:max_items]

            if len(page) < 25:
                break

            cursor = page[-1].get("order_id")
            if not cursor:
                break

        return all_orders[:max_items] if max_items is not None else all_orders

    @staticmethod
    def _normalize_lot_title(value) -> str:
        return " ".join(re.findall(r"[^\W_]+", str(value or "").casefold()))

    @staticmethod
    def _find_lot_url(api, title) -> str:
        normalized = StatisticsService._normalize_lot_title(title)
        if not normalized:
            return ""
        try:
            partial_matches: list[str] = []
            for lot in api.get_lots():
                candidate = StatisticsService._normalize_lot_title(
                    lot.get("description") or lot.get("name")
                )
                lot_url = str(lot.get("url") or "")
                if candidate == normalized:
                    return lot_url
                if lot_url and candidate and (
                    candidate in normalized or normalized in candidate
                ):
                    partial_matches.append(lot_url)
            if len(set(partial_matches)) == 1:
                return partial_matches[0]
        except Exception as exc:
            logger.debug("Не удалось найти ссылку лота: %s", exc)
        return ""
