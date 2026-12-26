# Адаптировано из FunPayAPI (https://github.com/LIMBODS/FunPayAPI) и FunPayCardinal.

from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import string
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional, Any, IO
from urllib.parse import parse_qs, quote, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from requests_toolbelt import MultipartEncoder
from urllib3.util import Timeout
from urllib3.util.retry import Retry
from funpay_api import request_scheduler

from funpay_api.exceptions import (
    AuthenticationError,
    OfferSlotLimitError,
    RequestError,
    ProxyError,
)
from services.funpay_message_limits import (
    FUNPAY_MESSAGE_MAX_CHARS,
    funpay_text_problem,
    split_funpay_message,
    validate_funpay_message,
)

logger = logging.getLogger("FunPayAPI.account")

RUNNER_MAX_OBJECTS = 10
RUNNER_BASE_OBJECTS = 2
RUNNER_MAX_CHAT_NODES = RUNNER_MAX_OBJECTS - RUNNER_BASE_OBJECTS

_OFFER_IMAGE_URL_RE = re.compile(
    r"https?://sfunpay\.com/s/offer/[^\s\"')]+",
    re.IGNORECASE,
)

_OFFER_ID_HTML_RES = (
    re.compile(
        r"/(?:lots|chips)/offer/?\?[^\"'<>]*?\bid=(\d+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bdata-(?:lot|offer)-id\s*=\s*[\"'](\d+)[\"']",
        re.IGNORECASE,
    ),
    re.compile(
        r"[\"'](?:lot_id|offer_id)[\"']\s*:\s*[\"']?(\d+)",
        re.IGNORECASE,
    ),
)


def _is_stale_session_error(error: Exception) -> bool:
    text = str(error)
    return text.startswith("Ошибка 400") and "Обновите страницу" in text


def _order_page_without_chat(html: str) -> BeautifulSoup:
    page = BeautifulSoup(html, "lxml")
    for node in page.select(".chat-message-list, .chat-message-container, .chat-msg-item"):
        node.decompose()
    return page


def _offer_id_from_html(value) -> int | None:
    if value is None:
        return None
    raw_html = str(value)
    found: set[int] = set()
    for pattern in _OFFER_ID_HTML_RES:
        found.update(int(match.group(1)) for match in pattern.finditer(raw_html))
    if len(found) != 1:
        return None
    return found.pop()


def _offer_identity_words(value) -> tuple[str, ...]:
    normalized = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return tuple(re.findall(r"[\w]+", normalized, flags=re.UNICODE))


def _contains_words(haystack: tuple[str, ...], needle: tuple[str, ...]) -> bool:
    if not needle or len(needle) > len(haystack):
        return False
    width = len(needle)
    return any(haystack[index:index + width] == needle for index in range(len(haystack) - width + 1))


def strip_invisible_suffix(text: str) -> str:
    end = len(text)
    while end > 0 and (
        text[end - 1].isspace()
        or unicodedata.category(text[end - 1]) == "Cf"
    ):
        end -= 1
    return text[:end]


def _rank_order_lot_candidates(
    order_details: dict,
    seller_lots: list[dict],
) -> list[tuple[tuple[int, int], dict]]:
    order_node_id = order_details.get("node_id")
    try:
        order_node_id = int(order_node_id) if order_node_id is not None else None
    except (TypeError, ValueError):
        order_node_id = None
    order_words = _offer_identity_words(
        order_details.get("lot_name") or order_details.get("description")
    )
    if not order_words:
        return []

    ranked: list[tuple[tuple[int, int], dict]] = []
    for lot in seller_lots:
        try:
            lot_id = int(lot.get("lot_id"))
        except (TypeError, ValueError):
            continue
        lot_node_id = lot.get("node_id")
        try:
            lot_node_id = int(lot_node_id) if lot_node_id is not None else None
        except (TypeError, ValueError):
            lot_node_id = None
        if (
            order_node_id is not None
            and lot_node_id is not None
            and order_node_id != lot_node_id
        ):
            continue
        lot_words = _offer_identity_words(
            lot.get("description") or lot.get("title")
        )
        if not lot_words:
            continue
        if lot_words == order_words:
            match_level = 3
        elif _contains_words(lot_words, order_words) or _contains_words(order_words, lot_words):
            match_level = 2
        else:
            continue
        ranked.append(((match_level, min(len(order_words), len(lot_words))), {**lot, "lot_id": lot_id}))
    ranked.sort(key=lambda item: (item[0][0], item[0][1], len(_offer_identity_words(item[1].get("description")))), reverse=True)
    return ranked


def _match_order_lot_from_catalog(
    order_details: dict,
    seller_lots: list[dict],
) -> int | None:
    ranked = _rank_order_lot_candidates(order_details, seller_lots)
    if not ranked:
        return None
    best_score = ranked[0][0]
    best = [lot for score, lot in ranked if score == best_score]
    if len(best) == 1:
        return int(best[0]["lot_id"])

    order_description = _offer_identity_words(order_details.get("full_description"))
    if order_description:
        detailed = [
            lot for lot in best
            if _offer_identity_words(lot.get("full_description")) == order_description
        ]
        if len(detailed) == 1:
            return int(detailed[0]["lot_id"])
    return None


def _offer_image_fingerprint(parser) -> str | None:
    image_urls: set[str] = set()
    for tag in parser.find_all(True):
        for attribute in ("href", "src", "data-src", "style"):
            value = tag.get(attribute)
            if not value:
                continue
            raw_value = " ".join(value) if isinstance(value, list) else str(value)
            image_urls.update(
                match.group(0).rstrip(";,.")
                for match in _OFFER_IMAGE_URL_RE.finditer(raw_value)
            )
    if not image_urls:
        return None
    payload = "\n".join(sorted(image_urls)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _html_to_text(element) -> str:
    from bs4 import NavigableString, Tag

    lines = []
    for child in element.children:
        if isinstance(child, NavigableString):
            text = str(child)
            if text.strip():
                lines.append(text)
        elif isinstance(child, Tag):
            if child.name == "br":
                lines.append("\n")
            elif child.name in ("p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6"):
                inner = _html_to_text(child)
                if inner.strip():
                    lines.append("\n" + inner + "\n")
            else:
                lines.append(_html_to_text(child))

    result = "".join(lines)
    while "\n\n\n" in result:
        result = result.replace("\n\n\n", "\n\n")
    return result.strip()


class Account:
    BASE_URL = "https://funpay.com"

    def __init__(
        self,
        golden_key: str,
        user_agent: str | None = None,
        requests_timeout: int | float = 30,
        proxy: Optional[dict] = None,
    ):
        self.golden_key: str = golden_key
        self.user_agent: str | None = user_agent or self._default_user_agent()
        self.requests_timeout: int | float = requests_timeout
        self.proxy: Optional[dict] = proxy

        self.id: int | None = None
        self.username: str | None = None
        self.csrf_token: str | None = None
        self.phpsessid: str | None = None
        self.total_balance: int | None = None
        self.active_sales: int | None = None
        self.active_purchases: int | None = None
        self.currency: str | None = None
        self.last_update: int | None = None

        self._initiated: bool = False
        self._session = self._create_session()
        # Один запрос к runner за раз; этот же замок защищает смену PHPSESSID.
        self._runner_request_lock = threading.RLock()
        self._seller_lots_cache_lock = threading.RLock()
        self._seller_lots_cache: list[dict] = []
        self._seller_lots_cache_at = 0.0

        self._bot_character = "⁡"
        self._bot_message_callback = None

    @staticmethod
    def _default_user_agent() -> str:
        return (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/140.0.0.0 Safari/537.36"
        )

    def _create_session(self) -> requests.Session:
        # Скрытые повторы отключены: планировщик должен видеть каждый ответ.
        session = requests.Session()
        retry_strategy = Retry(
            total=0,
            connect=0,
            read=0,
            redirect=3,
            status=0,
            raise_on_status=False,
            respect_retry_after_header=False,
            allowed_methods={"GET"},
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def _build_cookies(self, exclude_phpsessid: bool = False) -> str:
        cookie_parts = {
            "golden_key": self.golden_key,
            "cookie_prefs": "1",
        }
        if self.phpsessid and not exclude_phpsessid:
            cookie_parts["PHPSESSID"] = self.phpsessid

        for cookie in self._session.cookies:
            if cookie.name in {"golden_key", "cookie_prefs", "PHPSESSID"}:
                continue
            if cookie.value:
                cookie_parts[cookie.name] = cookie.value

        return "; ".join(f"{name}={value}" for name, value in cookie_parts.items())

    def method(
        self,
        request_method: Literal["get", "post"],
        api_method: str,
        headers: dict | None = None,
        payload: Any = None,
        exclude_phpsessid: bool = False,
        raise_not_200: bool = False,
    ) -> requests.Response:
        if headers is None:
            headers = {}

        if api_method.startswith("https://"):
            url = api_method
        else:
            url = f"{self.BASE_URL}/{api_method}"

        headers["cookie"] = self._build_cookies(exclude_phpsessid)
        if self.user_agent:
            headers["user-agent"] = self.user_agent

        if not self.proxy:
            raise ProxyError("Прокси обязателен для всех запросов к FunPay")
        kwargs = {
            "method": request_method,
            "url": url,
            "headers": headers,
            "timeout": self.requests_timeout,
            "proxies": self.proxy or {},
        }

        if request_method == "post":
            kwargs["data"] = payload

        try:
            # Редирект не должен повторить POST: иначе возврат или сообщение уйдут дважды.
            with request_scheduler.scheduled_request(self.golden_key, self.proxy) as (keys, waited):
                started = time.monotonic()
                response = self._session.request(
                    **kwargs,
                    allow_redirects=(request_method == "get"),
                )
                request_scheduler.scheduler.observe(
                    keys, response.status_code, response.headers.get("Retry-After")
                )
                elapsed = time.monotonic() - started
                if waited >= 1 or elapsed >= 3 or response.status_code >= 400:
                    # Не писать в журнал адреса, cookies, данные и прокси.
                    logger.info(
                        "FunPay HTTP account=%s method=%s status=%s queue=%.3fs http=%.3fs",
                        self.id, request_method, response.status_code, waited, elapsed,
                    )
        except requests.exceptions.ProxyError as e:
            raise ProxyError(f"Ошибка прокси: {e}")
        except requests.exceptions.RequestException as e:
            raise RequestError(f"Ошибка запроса: {e}")

        if response.status_code == 403:
            raise AuthenticationError("Доступ запрещён (403)")

        if response.url.endswith("account/login"):
            raise AuthenticationError("Невалидный golden_key")

        if raise_not_200 and response.status_code != 200:
            details = (response.text or "").strip()[:500]
            if details.startswith("<"):  # nginx's own error page
                details = ""
            suffix = f": {details}" if details else ""
            raise RequestError(f"Ошибка {response.status_code}{suffix}")

        return response

    def get(self, update_phpsessid: bool = True) -> "Account":
        with self._runner_request_lock:
            response = self.method(
                "get",
                self.BASE_URL,
                {},
                {},
                exclude_phpsessid=update_phpsessid,
                raise_not_200=True,
            )
            cookies = response.cookies.get_dict()
            if update_phpsessid or not self.phpsessid:
                self.phpsessid = cookies.get("PHPSESSID", self.phpsessid)

        html_response = response.content.decode()
        parser = BeautifulSoup(html_response, "lxml")

        username_el = parser.find("div", {"class": "user-link-name"})
        if not username_el:
            raise AuthenticationError("Невалидный golden_key")

        self.username = username_el.text.strip()

        body = parser.find("body")
        if body and body.get("data-app-data"):
            app_data = json.loads(body.get("data-app-data"))
            self.id = app_data.get("userId")
            self.csrf_token = app_data.get("csrf-token")

        active_sales = parser.find("span", {"class": "badge badge-trade"})
        self.active_sales = int(active_sales.text) if active_sales else 0

        balance_el = parser.find("span", class_="badge badge-balance")
        if balance_el:
            balance_text = balance_el.text.rsplit(" ", maxsplit=1)
            if len(balance_text) == 2:
                self.total_balance = int(balance_text[0].replace(" ", ""))
                self.currency = balance_text[1]
        else:
            self.total_balance = 0

        active_purchases = parser.find("span", {"class": "badge badge-orders"})
        self.active_purchases = int(active_purchases.text) if active_purchases else 0

        self.last_update = int(time.time())
        self._initiated = True

        return self

    @property
    def is_initiated(self) -> bool:
        return self._initiated

    def check_connection(self) -> dict:
        result = {
            "success": False,
            "username": None,
            "funpay_id": None,
            "balance": None,
            "error": None,
            "ping_ms": None,
            "ip": None,
        }

        start_time = time.time()

        try:
            self.get()
            ping_ms = int((time.time() - start_time) * 1000)

            result["success"] = True
            result["username"] = self.username
            result["funpay_id"] = self.id
            result["balance"] = self.total_balance
            result["ping_ms"] = ping_ms
            result["ip"] = "Не проверяется"

        except AuthenticationError as e:
            result["error"] = str(e)
        except ProxyError as e:
            result["error"] = f"Ошибка прокси: {e}"
        except RequestError as e:
            result["error"] = f"Ошибка подключения: {e}"
        except Exception as e:
            result["error"] = f"Неизвестная ошибка: {e}"

        return result

    def get_user_profile(self) -> dict:
        if not self.id:
            raise RequestError("Аккаунт не инициализирован. Вызовите get() сначала.")

        response = self.method("get", f"users/{self.id}/", raise_not_200=True)
        html = response.content.decode()
        parser = BeautifulSoup(html, "lxml")

        result = {
            "rating": None,
            "reviews_count": 0,
        }

        rating_block = parser.find("div", {"class": "row row-20 row-inline"})
        if rating_block:
            rating_span = rating_block.find("span", {"class": "big"})
            if rating_span and rating_span.text.strip() not in ("?", ""):
                try:
                    result["rating"] = float(rating_span.text.strip())
                except ValueError:
                    pass

        if result["rating"] is None:
            rating_el = parser.find("div", class_="rating-mini-stars")
            if rating_el:
                rating_value = rating_el.find_next("span", class_="big")
                if rating_value and rating_value.text.strip() not in ("?", ""):
                    try:
                        result["rating"] = float(rating_value.text.strip())
                    except ValueError:
                        pass

        if result["rating"] is None:
            stars_block = parser.find("div", class_="rating-stars")
            if stars_block:
                stars = len(stars_block.find_all("i", class_="fas"))
                if stars > 0:
                    result["rating"] = float(stars)

        for el in parser.find_all("div", {"class": "text-mini text-light mb5"}):
            if "отзыв" in el.text.lower():
                match = re.search(r"\d+", el.text)
                if match:
                    result["reviews_count"] = int(match.group())
                break

        if result["reviews_count"] == 0:
            reviews_block = parser.find("div", class_="media-user-reviews")
            if reviews_block:
                match = re.search(r"\d+", reviews_block.text)
                if match:
                    result["reviews_count"] = int(match.group())

        return result

    def get_sales(self, state: str | None = None, start: int = 0, max_count: int = 10) -> list[dict]:
        params = {}
        if state:
            params["state"] = state

        url = f"{self.BASE_URL}/orders/trade"
        if params:
            url += "?" + "&".join(f"{k}={v}" for k, v in params.items())

        if start:
            response = self.method(
                "post", url,
                headers={
                    "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
                },
                payload={"continue": start},
                raise_not_200=True,
            )
        else:
            response = self.method("get", url, raise_not_200=True)

        html = response.content.decode()
        parser = BeautifulSoup(html, "lxml")

        if not start:
            username = parser.find("div", class_="user-link-name")
            header = parser.select_one("h1.page-header.page-header-no-hr")
            header_text = " ".join(header.stripped_strings).casefold() if header else ""
            header_text = re.sub(r"\s+", " ", header_text).strip()
            recognized_sales_headers = (
                "мои продажи",
                "мої продажі",
                "my sales",
            )
            if username is None or not any(
                header_text == expected
                or header_text.startswith(f"{expected} ")
                for expected in recognized_sales_headers
            ):
                raise AuthenticationError(
                    "FunPay вернул нераспознанную страницу вместо списка продаж."
                )

        orders = []
        items = parser.find_all("a", class_="tc-item")

        for item in items[:max_count]:
            order = self._parse_order_item(item)
            if order:
                orders.append(order)

        return orders

    def get_finance_transactions(
        self,
        *,
        transaction_filter: str = "",
        max_pages: int = 1,
        since: datetime | None = None,
    ) -> list[dict]:
        import re

        clean_filter = str(transaction_filter or "").strip().lower()
        if clean_filter not in {"", "payment", "withdraw", "order", "other"}:
            raise ValueError("Неизвестный фильтр финансовых операций")
        page_limit = max(1, min(int(max_pages), 20))

        if clean_filter:
            if not self.id:
                raise ValueError("FunPay ID аккаунта не получен")
            response = self.method(
                "post",
                "users/transactions",
                payload={
                    "user_id": self.id,
                    "continue": "",
                    "filter": clean_filter,
                },
                raise_not_200=True,
            )
        else:
            response = self.method("get", "account/balance", raise_not_200=True)

        transactions = []
        seen_transaction_ids: set[str] = set()
        self.finance_transactions_complete = False
        since_utc = (
            since.astimezone(timezone.utc).replace(tzinfo=None)
            if since is not None and since.tzinfo is not None else since
        )

        for page_index in range(page_limit):
            html = response.content.decode()
            parser = BeautifulSoup(html, "lxml")
            body = parser.find("div", class_="dyn-table-body")
            if not body:
                raise ValueError("FunPay не вернул таблицу финансовых операций")

            for item in body.find_all("div", class_="tc-item"):
                transaction_id = str(item.get("data-transaction") or "").strip()
                if transaction_id and transaction_id in seen_transaction_ids:
                    continue
                if transaction_id:
                    seen_transaction_ids.add(transaction_id)

                classes = item.get("class", [])
                if "transaction-status-waiting" in classes:
                    status = "waiting"
                elif "transaction-status-complete" in classes:
                    status = "complete"
                else:
                    status = "unknown"

                title_el = item.find("span", class_="tc-title")
                title = title_el.text.strip() if title_el else ""

                if title.startswith("Заказ"):
                    tx_type = "order"
                elif title.startswith("Вывод денег"):
                    tx_type = "withdrawal"
                else:
                    tx_type = "other"

                price_el = item.find("div", class_="tc-price")
                amount = 0.0
                currency = "₽"
                if price_el:
                    unit_el = price_el.find("span", class_="unit")
                    if unit_el:
                        currency = unit_el.text.strip()
                    price_text = price_el.get_text(strip=True)
                    price_text = price_text.replace(currency, "").strip()
                    negative = False
                    if price_text.startswith("−") or price_text.startswith("-"):
                        negative = True
                    price_text = re.sub(r"[+−\-\s]", "", price_text)
                    try:
                        amount = float(price_text.replace(",", "."))
                        if negative:
                            amount = -amount
                    except ValueError:
                        raise ValueError("Не удалось прочитать сумму финансовой операции") from None

                status_el = item.find("div", class_="tc-status")
                status_text = status_el.text.strip() if status_el else ""

                date_el = item.find("span", class_="tc-date-time")
                parsed_date = None
                if date_el:
                    parsed_date = self._parse_funpay_date(date_el.text.strip())

                transactions.append({
                    "id": transaction_id,
                    "type": tx_type,
                    "title": title,
                    "status": status,
                    "status_text": status_text,
                    "amount": amount,
                    "currency": currency,
                    "parsed_date": parsed_date,
                })

            if since_utc is not None and any(
                tx["parsed_date"] is not None and tx["parsed_date"] < since_utc
                for tx in transactions
            ):
                self.finance_transactions_complete = True
                break
            continue_el = parser.find("input", attrs={"name": "continue"})
            continue_token = (
                str(continue_el.get("value") or "").strip()
                if continue_el
                else ""
            )
            if not continue_token or continue_token == "0":
                self.finance_transactions_complete = True
                break
            if page_index + 1 >= page_limit:
                break
            if not self.id:
                break
            response = self.method(
                "post",
                "users/transactions",
                payload={
                    "user_id": self.id,
                    "continue": continue_token,
                    "filter": clean_filter,
                },
                raise_not_200=True,
            )

        return transactions

    @staticmethod
    def _parse_funpay_date(date_str: str) -> Optional[datetime]:
        if not date_str:
            return None

        months_ru = {
            "янв": 1, "фев": 2, "мар": 3, "апр": 4, "мая": 5, "май": 5, "июн": 6,
            "июл": 7, "авг": 8, "сен": 9, "окт": 10, "ноя": 11, "дек": 12,
            "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "июня": 6,
            "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
        }

        try:
            date_str = date_str.strip().lower()
            now_utc = datetime.utcnow()

            MSK_OFFSET = timedelta(hours=3)
            now_msk = now_utc + MSK_OFFSET

            if date_str.startswith("сегодня"):
                time_part = date_str.split(",", 1)[1].strip()
                h, m = map(int, time_part.split(":"))
                today_msk = datetime(now_msk.year, now_msk.month, now_msk.day, h, m, 0, 0)
                return today_msk - MSK_OFFSET

            if date_str.startswith("вчера"):
                time_part = date_str.split(",", 1)[1].strip()
                h, m = map(int, time_part.split(":"))
                yesterday_date = now_msk - timedelta(days=1)
                yesterday_msk = datetime(yesterday_date.year, yesterday_date.month, yesterday_date.day, h, m, 0, 0)
                return yesterday_msk - MSK_OFFSET

            match = re.match(r"(\d{1,2})\s+(\S+?)(?:\s+(\d{4}))?,\s*(\d{1,2}):(\d{2})", date_str)
            if match:
                day = int(match.group(1))
                month_str = match.group(2)
                year = int(match.group(3)) if match.group(3) else now_msk.year
                hour = int(match.group(4))
                minute = int(match.group(5))

                month = None
                for key, val in months_ru.items():
                    if month_str.startswith(key):
                        month = val
                        break
                if month:
                    msk_time = datetime(year, month, day, hour, minute)
                    return msk_time - MSK_OFFSET

            if "только что" in date_str or "несколько секунд" in date_str:
                return now_utc

            if "секунд" in date_str or "сек" in date_str:
                match = re.search(r"(\d+)", date_str)
                if match:
                    seconds = int(match.group(1))
                    return now_utc - timedelta(seconds=seconds)
                return now_utc

            if "минут" in date_str or "мин" in date_str or "хвилин" in date_str:
                match = re.search(r"(\d+)", date_str)
                if match:
                    minutes = int(match.group(1))
                    return now_utc - timedelta(minutes=minutes)
                return now_utc

            if "час" in date_str or "годин" in date_str:
                match = re.search(r"(\d+)", date_str)
                if match:
                    hours = int(match.group(1))
                    return now_utc - timedelta(hours=hours)
                return now_utc

            if "день" in date_str or "дня" in date_str or "дней" in date_str or "дні" in date_str or "днів" in date_str:
                match = re.search(r"(\d+)", date_str)
                if match:
                    days = int(match.group(1))
                    return now_utc - timedelta(days=days)
        except Exception:
            return None
        return None

    def _parse_order_item(self, item) -> dict | None:
        try:
            order_id_el = item.find("div", class_="tc-order")
            order_id = order_id_el.text.strip().lstrip("#") if order_id_el else None

            href = item.get("href", "")
            if not order_id and href:
                match = re.search(r"/orders/([^/]+)/", href)
                if match:
                    order_id = match.group(1)

            desc_el = item.find("div", class_="order-desc")
            description = ""
            amount = 1
            if desc_el:
                desc_div = desc_el.find("div")
                raw_desc = desc_div.text.strip() if desc_div else desc_el.text.strip()
                amt_match = re.search(r"[×x]\s*(\d+)\s*$", raw_desc, re.IGNORECASE)
                if not amt_match:
                    amt_match = re.search(r",\s*(\d+)\s*шт\.?\s*$", raw_desc, re.IGNORECASE)
                if amt_match:
                    amount = int(amt_match.group(1))
                    description = raw_desc[:amt_match.start()].strip().rstrip(",").strip()
                else:
                    description = raw_desc

            price_el = item.find("div", class_="tc-price")
            price = 0.0
            currency = "₽"
            if price_el:
                price_text = price_el.text.strip()
                try:
                    price_part, currency = price_text.rsplit(maxsplit=1)
                    price = float(price_part.replace(" ", "").replace(",", "."))
                except (ValueError, AttributeError):
                    match = re.match(r"([\d\s,.]+)\s*(.+)", price_text)
                    if match:
                        price_str = match.group(1).replace(" ", "").replace(",", ".")
                        try:
                            price = float(price_str)
                        except ValueError:
                            pass
                        currency = match.group(2).strip()

            buyer_el = item.find("div", class_="media-user-name")
            buyer_id = None
            if buyer_el:
                buyer_link = buyer_el.find("a", href=True)
                buyer_span = buyer_el.find("span")
                buyer_node = buyer_link or buyer_span
                buyer = buyer_node.text.strip() if buyer_node else buyer_el.text.strip()
                profile_href = ""
                if buyer_link:
                    profile_href = buyer_link.get("href", "")
                elif buyer_span:
                    profile_href = buyer_span.get("data-href", "")
                profile_match = re.search(r"/users/(\d+)/?", profile_href)
                if profile_match:
                    buyer_id = int(profile_match.group(1))
            else:
                buyer = "Неизвестно"

            date_el = item.find("div", class_="tc-date-time")
            date_str = date_el.text.strip() if date_el else ""

            parsed_date = self._parse_funpay_date(date_str)

            classname = " ".join(item.get("class", []))
            if "warning" in classname:
                status = "refunded"
            elif "info" in classname:
                status = "paid"
            else:
                status = "closed"

            href = item.get("href", "")

            return {
                "order_id": order_id,
                "lot_id": _offer_id_from_html(item),
                "description": description,
                "amount": amount,
                "price": price,
                "currency": currency,
                "buyer": buyer,
                "buyer_id": buyer_id,
                "date": date_str,
                "parsed_date": parsed_date,
                "status": status,
                "url": href,
            }
        except Exception as e:
            logger.warning(f"Ошибка парсинга заказа: {e}")
            return None

    def get_order_details(self, order_id: str) -> dict:
        response = self.method("get", f"orders/{order_id}/", raise_not_200=True)
        html = response.content.decode()
        parser = BeautifulSoup(html, "lxml")
        # ID лота, фото и категорию берём только из заказа, не из переписки.
        page = _order_page_without_chat(html)

        result = {
            "order_id": order_id,
            "lot_id": _offer_id_from_html(str(page)),
            "status": "paid",
            "description": "",
            "price": 0.0,
            "currency": "₽",
            "buyer": "",
            "date": "",
            "time": "",
            "lot_name": "",
            "full_description": "",
            "node_id": None,
            "order_parameters": {},
            "lot_url": "",
            "lot_image_fingerprint": _offer_image_fingerprint(page),
            "url": f"{self.BASE_URL}/orders/{order_id}/",
        }

        def split_date_time(value: str) -> tuple[str, str]:
            value = str(value or "").strip()
            match = re.search(r"(?:,\s*|\s+)(\d{1,2}:\d{2}(?::\d{2})?)$", value)
            if not match:
                return value, ""
            return value[:match.start()].rstrip(" ,"), match.group(1)

        status_span = parser.find("span", class_="text-warning")
        if status_span and status_span.text.strip() in ("Возврат", "Повернення", "Refund"):
            result["status"] = "refunded"
        else:
            status_closed = parser.find("span", class_="text-success")
            if status_closed:
                result["status"] = "closed"

        param_items = parser.find_all("div", class_="param-item")
        for param in param_items:
            h5 = param.find("h5")
            if not h5:
                continue
            label = h5.text.strip()
            label_lower = label.lower()
            val = param.find("div")
            parameter_value = val.get_text(" ", strip=True) if val else ""
            if parameter_value:
                result["order_parameters"].setdefault(label_lower, []).append(parameter_value)

            if label in ("Краткое описание", "Короткий опис", "Short description"):
                if val:
                    result["lot_name"] = val.text.strip()
                    lot_link = val.find("a", href=True)
                    if lot_link and "/lots/offer" in lot_link.get("href", ""):
                        result["lot_url"] = lot_link.get("href", "")
            elif label in (
                "Подробное описание",
                "Докладний опис",
                "Detailed description",
                "Full description",
            ):
                result["full_description"] = parameter_value
            elif label in ("Сумма", "Сума", "Total"):
                span = param.find("span")
                strong = param.find("strong")
                if span:
                    try:
                        result["price"] = float(span.text.strip().replace(" ", ""))
                    except ValueError:
                        pass
                if strong:
                    cur_text = strong.text.strip()
                    cur_map = {"RUB": "₽", "USD": "$", "EUR": "€"}
                    result["currency"] = cur_map.get(cur_text, cur_text)

        if not result["lot_url"]:
            lot_link = page.find("a", href=re.compile(r"/lots/offer\?id=\d+"))
            if lot_link:
                result["lot_url"] = lot_link.get("href", "")

        category_links = page.find_all("a", href=re.compile(r"/lots/\d+/?$"))
        category_ids = {
            int(match.group(1))
            for link in category_links
            if (match := re.search(r"/lots/(\d+)/?$", str(link.get("href") or "")))
        }
        if len(category_ids) == 1:
            result["node_id"] = category_ids.pop()

        result["buyer_id"] = None
        result["chat_id"] = None
        chat_header = parser.find("div", {"class": "chat-header"})
        if chat_header:
            buyer_link = chat_header.find("div", {"class": "media-user-name"})
            if buyer_link:
                a_tag = buyer_link.find("a")
                if a_tag:
                    result["buyer"] = a_tag.text.strip()
                    href = a_tag.get("href", "")
                    if "/users/" in href:
                        try:
                            result["buyer_id"] = int(href.rstrip("/").split("/users/")[1])
                        except (ValueError, IndexError):
                            pass
                else:
                    span = buyer_link.find("span")
                    if span:
                        result["buyer"] = span.text.strip()
                        data_href = span.get("data-href", "")
                        if "/users/" in data_href:
                            try:
                                result["buyer_id"] = int(data_href.rstrip("/").split("/users/")[1])
                            except (ValueError, IndexError):
                                pass
                    else:
                        result["buyer"] = buyer_link.text.strip()
        else:
            buyer_el = parser.find("div", class_="media-user-name")
            if buyer_el:
                a_tag = buyer_el.find("a")
                if a_tag:
                    result["buyer"] = a_tag.text.strip()
                    href = a_tag.get("href", "")
                    if "/users/" in href:
                        try:
                            result["buyer_id"] = int(href.rstrip("/").split("/users/")[1])
                        except (ValueError, IndexError):
                            pass
                else:
                    span = buyer_el.find("span")
                    result["buyer"] = span.text.strip() if span else buyer_el.text.strip()

        if result["buyer_id"] and self.id:
            id1, id2 = sorted([result["buyer_id"], self.id])
            result["chat_id"] = f"users-{id1}-{id2}"

        for param in param_items:
            h5 = param.find("h5")
            if not h5:
                continue
            label = h5.text.strip()
            if label in ("Дата", "Date"):
                val = param.find("div")
                if val:
                    full_date = val.text.strip()
                    result["date"], result["time"] = split_date_time(full_date)
                break

        if not result["date"]:
            date_el = parser.find("div", class_="tc-date-time")
            if date_el:
                full_date = date_el.text.strip()
                result["date"], result["time"] = split_date_time(full_date)

        if not result["date"]:
            for param in param_items:
                h5 = param.find("h5")
                if not h5:
                    continue
                label = h5.text.strip().lower()
                if "дата" in label or "date" in label:
                    val = param.find("div")
                    if val:
                        full_date = val.text.strip()
                        result["date"], result["time"] = split_date_time(full_date)

        result["review_stars"] = None
        result["review_text"] = None
        result["review_reply"] = None
        review_obj = parser.find("div", {"class": "order-review"})
        if review_obj:
            stars_obj = review_obj.find("div", {"class": "rating"})
            if stars_obj:
                inner_div = stars_obj.find("div")
                if inner_div and inner_div.get("class"):
                    for cls in inner_div["class"]:
                        if cls.startswith("rating") and cls != "rating":
                            try:
                                result["review_stars"] = int(cls.replace("rating", ""))
                            except ValueError:
                                pass
                            break
            text_obj = review_obj.find("div", {"class": "review-item-text"})
            if text_obj:
                result["review_text"] = text_obj.text.strip()
            reply_obj = review_obj.find("div", {"class": "review-item-answer review-compiled-reply"})
            if reply_obj:
                reply_div = reply_obj.find("div")
                if reply_div:
                    result["review_reply"] = reply_div.text.strip()

        result["quantity"] = 1
        for param in param_items:
            h5 = param.find("h5")
            if not h5:
                continue
            label = h5.text.strip()
            if label in ("Количество", "Кількість", "Quantity"):
                val = param.find("div")
                if val:
                    try:
                        digits = "".join(c for c in val.text if c.isdigit())
                        if digits:
                            result["quantity"] = int(digits)
                    except ValueError:
                        pass
                break

        result["seller_amount"] = None
        for param in param_items:
            h5 = param.find("h5")
            if not h5:
                continue
            label = h5.text.strip()
            if label in ("К получению", "До отримання", "You will receive", "To receive"):
                span = param.find("span")
                if span:
                    try:
                        result["seller_amount"] = float(span.text.strip().replace(" ", ""))
                    except ValueError:
                        pass
                break

        return result

    def get_lots(self) -> list[dict]:
        if not self.id:
            raise RequestError("Аккаунт не инициализирован. Вызовите get() сначала.")

        response = self.method("get", f"users/{self.id}/", raise_not_200=True)
        html = response.content.decode()
        lots = parse_profile_lots(html)

        with self._seller_lots_cache_lock:
            self._seller_lots_cache = [dict(lot) for lot in lots]
            self._seller_lots_cache_at = time.monotonic()
        return lots

    def get_lots_cached(self, max_age_seconds: float = 30.0) -> list[dict]:
        with self._seller_lots_cache_lock:
            if (
                self._seller_lots_cache
                and time.monotonic() - self._seller_lots_cache_at <= max(0.0, max_age_seconds)
            ):
                return [dict(lot) for lot in self._seller_lots_cache]
            return self.get_lots()

    def resolve_order_lot_id(self, order_details: dict, max_cache_age_seconds: float = 30.0) -> int | None:
        lots = self.get_lots_cached(max_cache_age_seconds)
        resolved = _match_order_lot_from_catalog(order_details, lots)
        if resolved is not None:
            return resolved

        ranked = _rank_order_lot_candidates(order_details, lots)
        if not ranked:
            return None
        best_score = ranked[0][0]
        best = [dict(lot) for score, lot in ranked if score == best_score]
        if len(best) < 2 or not order_details.get("full_description"):
            return None
        for lot in best:
            details = self.get_lot_fields(int(lot["lot_id"])) or {}
            fields = details.get("fields") or {}
            lot["full_description"] = (
                fields.get("fields[desc][ru]")
                or fields.get("fields[desc][en]")
                or ""
            )
        return _match_order_lot_from_catalog(order_details, best)

    def runner_request(self, payload: dict) -> requests.Response:
        headers = {
            "accept": "*/*",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
        }
        request_payload = dict(payload)
        request_payload["csrf_token"] = self.csrf_token
        request_payload["objects"] = json.dumps(payload.get("objects", []))
        request_payload["request"] = (
            False if not payload.get("request") else json.dumps(payload["request"])
        )
        try:
            with self._runner_request_lock:
                response = self.method(
                    "post",
                    "runner/",
                    headers,
                    request_payload,
                    raise_not_200=True,
                )
        except RequestError as error:
            # Сессия устарела, FunPay ничего не принял: обновляем её и повторяем один раз.
            if not _is_stale_session_error(error):
                raise
            logger.info("FunPay account=%s: сессия устарела, обновляю и повторяю запрос", self.id)
            self.get()
            request_payload["csrf_token"] = self.csrf_token
            with self._runner_request_lock:
                response = self.method(
                    "post",
                    "runner/",
                    headers,
                    request_payload,
                    raise_not_200=True,
                )
        return response

    def get_runner_updates(
        self,
        last_msg_event_tag: str,
        last_order_event_tag: str,
        chat_ids: list[int | str] | None = None,
    ) -> dict:
        if not self.is_initiated:
            raise RequestError("Аккаунт не инициализирован.")

        objects = [
            {
                "type": "chat_bookmarks",
                "id": self.id,
                "tag": last_msg_event_tag,
                "data": False,
            },
            {
                "type": "orders_counters",
                "id": self.id,
                "tag": last_order_event_tag,
                "data": False,
            },
        ]

        requested_chat_ids = list(chat_ids or [])
        if len(requested_chat_ids) > RUNNER_MAX_CHAT_NODES:
            raise ValueError(
                f"Runner supports at most {RUNNER_MAX_CHAT_NODES} chat nodes per request"
            )

        if requested_chat_ids:
            for chat_id in requested_chat_ids:
                objects.append({
                    "type": "chat_node",
                    "id": chat_id,
                    "tag": "00000000",
                    "data": {
                        "node": chat_id,
                        "last_message": -1,
                        "content": "",
                    },
                })

        payload = {"objects": objects, "request": False}
        try:
            response = self.runner_request(payload)
        except RequestError as error:
            raw_error = str(error).lower()
            if "ошибка 400" not in raw_error and "http 400" not in raw_error:
                raise

            logger.warning(
                "Runner returned 400; refreshing the FunPay session and retrying once"
            )
            with self._runner_request_lock:
                self.get(update_phpsessid=True)
                response = self.runner_request(payload)
        return response.json()

    def send_message(self, chat_id: int | str, text: str, is_bot: bool = False) -> dict:
        if not self.is_initiated:
            raise RequestError("Аккаунт не инициализирован.")

        reserved = 1 if is_bot else 0
        if text and funpay_text_problem(text, reserved_chars=reserved):
            chunks = split_funpay_message(text, max_chars=FUNPAY_MESSAGE_MAX_CHARS - reserved)
            if len(chunks) > 1:
                result: dict = {}
                for chunk in chunks:
                    result = self._send_single_message(chat_id, chunk, is_bot=is_bot)
                return {**result, "parts": len(chunks)}
        return self._send_single_message(chat_id, text, is_bot=is_bot)

    def _send_single_message(self, chat_id: int | str, text: str, is_bot: bool = False) -> dict:
        validate_funpay_message(text, reserved_chars=1 if is_bot else 0)

        if is_bot and text:
            text = f"{self._bot_character}{text}"

        request_data = {
            "action": "chat_message",
            "data": {
                "node": chat_id,
                "last_message": -1,
                "content": text,
            },
        }

        objects = [
            {
                "type": "chat_node",
                "id": chat_id,
                "tag": "00000000",
                "data": {
                    "node": chat_id,
                    "last_message": -1,
                    "content": "",
                },
            }
        ]

        payload = {"objects": objects, "request": request_data}
        response = self.runner_request(payload)
        json_response = response.json()

        resp = json_response.get("response")
        if resp and resp.get("error") is not None:
            error_text = resp.get("error")
            raise RequestError(f"Ошибка отправки сообщения: {error_text}")

        result = {"success": True, "message_id": None}
        for obj in json_response.get("objects", []):
            if obj.get("type") == "chat_node":
                messages = obj.get("data", {}).get("messages", [])
                if messages:
                    own_ids = []
                    for message in messages:
                        if str(message.get("author")) != str(self.id):
                            continue
                        node = BeautifulSoup(message.get("html", ""), "lxml").find(
                            "div", {"class": "chat-msg-text"}
                        )
                        if node is not None and node.get_text().strip() == text.strip():
                            try:
                                own_ids.append(int(message["id"]))
                            except (ValueError, TypeError, KeyError):
                                pass
                    result["message_id"] = messages[-1].get("id")
                    result["ordered_message_id"] = max(own_ids) if own_ids else None
                break

        if is_bot and self._bot_message_callback:
            message_id = result.get("ordered_message_id")
            if message_id is not None:
                try:
                    self._bot_message_callback(chat_id, message_id)
                except Exception as error:
                    logger.debug("Не удалось зарегистрировать ID сообщения бота: %s", error)

        return result

    def upload_image(self, image: str | IO[bytes], type_: Literal["chat", "offer"] = "chat") -> int:
        if not self.is_initiated:
            raise RequestError("Аккаунт не инициализирован.")

        if isinstance(image, str):
            with open(image, "rb") as f:
                img = f.read()
        else:
            img = image.read() if hasattr(image, 'read') else image

        fields = {
            'file': ("image.png", img, "image/png"),
            'file_id': "0"
        }
        boundary = '----WebKitFormBoundary' + ''.join(random.sample(string.ascii_letters + string.digits, 16))
        m = MultipartEncoder(fields=fields, boundary=boundary)

        headers = {
            "accept": "*/*",
            "x-requested-with": "XMLHttpRequest",
            "content-type": m.content_type,
        }

        response = self.method("post", f"file/add{type_.title()}Image", headers, m, raise_not_200=False)

        if response.status_code != 200:
            try:
                error_data = response.json()
                message = error_data.get("msg") or error_data.get("message") or error_data.get("error")
            except (ValueError, AttributeError):
                message = None
            detail = f": {message[:500]}" if isinstance(message, str) else ""
            raise RequestError(f"Ошибка загрузки изображения: {response.status_code}{detail}")

        json_response = response.json()
        file_id = json_response.get("fileId")
        if not file_id:
            raise RequestError("Не удалось получить ID изображения")

        return int(file_id)

    def send_image(self, chat_id: int | str, image: int | str | IO[bytes]) -> dict:
        if not self.is_initiated:
            raise RequestError("Аккаунт не инициализирован.")

        if not isinstance(image, int):
            image = self.upload_image(image, type_="chat")

        request_data = {
            "action": "chat_message",
            "data": {
                "node": chat_id,
                "last_message": -1,
                "content": "",
                "image_id": image,
            },
        }

        objects = [
            {
                "type": "chat_node",
                "id": chat_id,
                "tag": "00000000",
                "data": {
                    "node": chat_id,
                    "last_message": -1,
                    "content": "",
                },
            }
        ]

        payload = {"objects": objects, "request": request_data}
        response = self.runner_request(payload)
        json_response = response.json()

        resp = json_response.get("response")
        if resp and resp.get("error") is not None:
            error_text = resp.get("error")
            raise RequestError(f"Ошибка отправки изображения: {error_text}")

        result = {"success": True, "message_id": None}
        for obj in json_response.get("objects", []):
            if obj.get("type") == "chat_node":
                messages = obj.get("data", {}).get("messages", [])
                if messages:
                    result["message_id"] = messages[-1].get("id")
                    own_ids = []
                    for message in messages:
                        if str(message.get("author")) != str(self.id):
                            continue
                        try:
                            own_ids.append(int(message["id"]))
                        except (ValueError, TypeError, KeyError):
                            pass
                    result["ordered_message_id"] = max(own_ids) if own_ids else None
                break

        if self._bot_message_callback:
            message_id = result.get("ordered_message_id")
            if message_id is not None:
                try:
                    self._bot_message_callback(chat_id, message_id)
                except Exception as error:
                    logger.debug("Не удалось зарегистрировать ID изображения бота: %s", error)

        return result

    def get_chat_looking_lot(self, chat_id: int) -> dict | None:
        if not self.is_initiated:
            raise RequestError("Аккаунт не инициализирован.")

        response = self.method(
            "get", f"chat/?node={chat_id}",
            headers={"accept": "*/*"},
            raise_not_200=True,
        )
        html = response.content.decode()
        parser = BeautifulSoup(html, "lxml")

        chat_panel = parser.find("div", {"class": "param-item chat-panel"})
        if not chat_panel:
            return None

        a_tag = chat_panel.find("a")
        if not a_tag:
            return None

        link = a_tag.get("href", "")
        text = a_tag.text.strip()

        lot_id = None
        if "id=" in link:
            lot_id = link.split("id=")[-1].split("&")[0]

        return {"link": link, "text": text, "lot_id": lot_id}

    def get_chat_history(
        self, chat_id: int | str, last_message_id: int = 99999999999999
    ) -> dict:
        if not self.is_initiated:
            raise RequestError("Аккаунт не инициализирован.")

        headers = {
            "accept": "*/*",
            "x-requested-with": "XMLHttpRequest",
        }

        url = f"chat/history?node={chat_id}&last_message={last_message_id}"
        response = self.method("get", url, headers, raise_not_200=True)
        json_response = response.json()

        messages = []
        chat_data = json_response.get("chat", {})
        raw_messages = chat_data.get("messages", [])

        node_data = chat_data.get("node", {})
        chat_name = node_data.get("name", "")

        interlocutor_id = None
        interlocutor_username = None
        if chat_name and not node_data.get("silent"):
            parts = chat_name.split("-")
            if len(parts) >= 3:
                user_ids = [int(p) for p in parts[1:] if p.isdigit()]
                for uid in user_ids:
                    if uid != self.id:
                        interlocutor_id = uid
                        break

        known_author_names = {}
        for msg in raw_messages:
            parser = BeautifulSoup(msg.get("html", ""), "lxml")
            text_el = parser.find("div", {"class": "chat-msg-text"})
            if text_el is None and str(msg.get("author")) == "0":
                text_el = parser.find("div", role="alert")
            text = text_el.text.strip() if text_el else ""

            image_link = None
            image_name = None
            if image_tag := parser.find("a", {"class": "chat-img-link"}):
                image_link = image_tag.get("href")
                if image_link and image_link.startswith("//"):
                    image_link = "https:" + image_link
                if img_el := image_tag.find("img"):
                    image_name = img_el.get("alt")

            staff = None
            if msg.get("author") != self.id:
                from funpay_api.staff import kind_from_html
                staff = kind_from_html(parser, msg.get("author"))

            by_bot = False
            if text and text.startswith(self._bot_character) and msg.get("author") == self.id:
                text = text[1:]
                by_bot = True
            text = strip_invisible_suffix(text)

            time_str = None
            if time_el := parser.find("div", {"class": "chat-msg-date"}):
                time_str = time_el.text.strip()

            author_name = None
            author_id = msg.get("author")
            try:
                normalized_author_id = int(author_id)
            except (TypeError, ValueError):
                normalized_author_id = None

            if normalized_author_id != self.id:
                if author_div := parser.find("div", {"class": "media-user-name"}):
                    if author_link := author_div.find("a"):
                        author_name = author_link.text.strip()
                        if (
                            normalized_author_id is not None
                            and normalized_author_id > 0
                            and author_name
                        ):
                            known_author_names.setdefault(
                                normalized_author_id, author_name
                            )
                            if (
                                not interlocutor_username
                                and (
                                    interlocutor_id is None
                                    or normalized_author_id == interlocutor_id
                                )
                            ):
                                interlocutor_username = author_name

            messages.append({
                "id": msg.get("id"),
                "author_id": msg.get("author"),
                "author_name": author_name,
                "text": text,
                "html": msg.get("html", ""),
                "time": time_str,
                "by_bot": by_bot,
                "staff": staff,
                "image_link": image_link,
                "image_name": image_name,
            })

        for message in messages:
            if message["author_name"]:
                continue
            try:
                normalized_author_id = int(message["author_id"])
            except (TypeError, ValueError):
                continue
            if normalized_author_id <= 0 or normalized_author_id == self.id:
                continue
            message["author_name"] = known_author_names.get(normalized_author_id)

        return {
            "messages": messages,
            "interlocutor_id": interlocutor_id,
            "interlocutor_username": interlocutor_username,
        }

    def send_review(
        self, order_id: str, text: str, rating: int | None = None
    ) -> str:
        if not self.is_initiated:
            raise RequestError("Аккаунт не инициализирован.")

        headers = {
            "accept": "*/*",
            "x-requested-with": "XMLHttpRequest",
        }

        payload = {
            "authorId": self.id,
            "text": text.strip(),
            "rating": rating or "",
            "csrf_token": self.csrf_token,
            "orderId": order_id,
        }

        response = self.method("post", "orders/review", headers, payload)

        if response.status_code == 400:
            json_response = response.json()
            msg = json_response.get("msg", "Неизвестная ошибка")
            raise RequestError(f"Ошибка отправки отзыва: {msg}")
        elif response.status_code != 200:
            raise RequestError(f"Ошибка {response.status_code}")

        return response.json().get("content", "")

    def delete_review(self, order_id: str) -> str:
        if not self.is_initiated:
            raise RequestError("Аккаунт не инициализирован.")

        headers = {
            "accept": "*/*",
            "x-requested-with": "XMLHttpRequest",
        }

        payload = {
            "authorId": self.id,
            "csrf_token": self.csrf_token,
            "orderId": order_id,
        }

        response = self.method("post", "orders/reviewDelete", headers, payload)

        if response.status_code == 400:
            json_response = response.json()
            msg = json_response.get("msg", "Неизвестная ошибка")
            raise RequestError(f"Ошибка удаления отзыва: {msg}")
        elif response.status_code != 200:
            raise RequestError(f"Ошибка {response.status_code}")

        return response.json().get("content", "")

    def refund(self, order_id: str):
        if not self.csrf_token:
            raise RequestError("CSRF токен не найден. Аккаунт не инициализирован.")

        headers = {
            "accept": "*/*",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
        }

        payload = {
            "id": order_id,
            "csrf_token": self.csrf_token,
        }

        response = self.method("post", "orders/refund", headers, payload, raise_not_200=True)

        try:
            json_response = response.json()
            if json_response.get("error"):
                error_msg = json_response.get("msg", "Неизвестная ошибка")
                raise RequestError(f"Ошибка возврата: {error_msg}")
        except (ValueError, KeyError):
            if response.status_code != 200:
                raise RequestError(f"Ошибка возврата: HTTP {response.status_code}")

    def get_categories(self) -> list[dict]:
        if not self.id:
            raise RequestError("Аккаунт не инициализирован.")

        subcat_to_game = self._build_subcategory_map()

        response = self.method("get", f"users/{self.id}/", raise_not_200=True)
        html = response.content.decode()
        parser = BeautifulSoup(html, "lxml")

        categories = {}

        subcat_lots_count = {}
        subcategories_divs = parser.find_all("div", {"class": "offer-list-title-container"})
        for div in subcategories_divs:
            h3 = div.find("h3")
            if not h3:
                continue
            a = h3.find("a")
            if not a:
                continue

            href = a.get("href", "")
            title = a.get_text(strip=True)

            try:
                subcategory_id = int(href.split("/")[-2])
            except (ValueError, IndexError):
                continue

            if "chips" in href:
                continue

            lots_count = 0
            for sibling in div.next_siblings:
                if hasattr(sibling, 'get') and sibling.get("class"):
                    classes = " ".join(sibling.get("class", []))
                    if "offer-list-title-container" in classes:
                        break
                    lots_count += len(sibling.find_all("a", class_="tc-item"))

            subcat_lots_count[subcategory_id] = lots_count

            game_id = subcat_to_game.get(subcategory_id)
            if not game_id:
                logger.debug(f"Нет game_id для подкатегории {subcategory_id} ({title})")
                continue

            if game_id not in categories:
                categories[game_id] = {
                    "game_id": game_id,
                    "title": title,
                    "subcategory_ids": [],
                    "lots_count": 0,
                }
            if subcategory_id not in categories[game_id]["subcategory_ids"]:
                categories[game_id]["subcategory_ids"].append(subcategory_id)
                categories[game_id]["lots_count"] += max(lots_count, 1)

        return list(categories.values())

    def _build_subcategory_map(self) -> dict[int, int]:
        result = {}
        try:
            response = self.method("get", "", raise_not_200=True)
            html = response.content.decode()
            parser = BeautifulSoup(html, "lxml")

            games_tables = parser.find_all("div", {"class": "promo-game-list"})
            if not games_tables:
                return result

            games_table = games_tables[1] if len(games_tables) > 1 else games_tables[0]
            games_divs = games_table.find_all("div", {"class": "promo-game-item"})

            for game_div in games_divs:
                game_title_el = game_div.find("div", {"class": "game-title"})
                if not game_title_el or not game_title_el.get("data-id"):
                    continue
                default_game_id = int(game_title_el["data-id"])

                regional_ids = {default_game_id}
                regional_group = game_div.find("div", {"role": "group"})
                if regional_group:
                    for btn in regional_group.find_all("button"):
                        if btn.get("data-id"):
                            regional_ids.add(int(btn["data-id"]))

                subcategory_lists = game_div.find_all("ul", {"class": "list-inline"})
                for ul in subcategory_lists:
                    ul_game_id = int(ul["data-id"]) if ul.get("data-id") else default_game_id
                    for li in ul.find_all("li"):
                        link = li.find("a")
                        if not link:
                            continue
                        href = link.get("href", "")
                        if "chips" in href:
                            continue
                        try:
                            sid = int(href.split("/")[-2])
                            result[sid] = ul_game_id
                        except (ValueError, IndexError):
                            continue
        except Exception as e:
            logger.warning(f"Ошибка построения маппинга категорий: {e}")

        return result

    def raise_lots(
        self,
        game_id: int,
        subcategory_ids: list[int],
    ) -> dict:
        if not self.is_initiated:
            raise RequestError("Аккаунт не инициализирован.")

        if not subcategory_ids:
            return {"success": False, "wait_time": None, "error": "Нет подкатегорий"}

        headers = {
            "accept": "*/*",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
        }

        payload = {
            "game_id": game_id,
            "node_id": subcategory_ids[0],
            "node_ids[]": subcategory_ids,
        }

        response = self.method("post", "lots/raise", headers, payload, raise_not_200=True)
        json_response = response.json()
        raw_wait = request_scheduler.retry_after_seconds(json_response.get("wait"))
        server_wait = int(raw_wait + 0.999) if raw_wait is not None else None

        if not json_response.get("error") and not json_response.get("url"):
            return {"success": True, "wait_time": server_wait, "error": None}

        error_msg = json_response.get("msg", "")
        wait_time = server_wait
        if error_msg and wait_time is None:
            if error_msg in ("Подождите секунду.", "Wait a second."):
                wait_time = 2
            elif error_msg in ("Подождите минуту.", "Wait a minute."):
                wait_time = 60
            elif error_msg in ("Подождите час.", "Wait an hour."):
                wait_time = 3600
            else:
                wait_time = 0
                hours_match = re.search(r"(\d+)\s*час", error_msg)
                if not hours_match:
                    hours_match = re.search(r"(\d+)\s*hour", error_msg)
                minutes_match = re.search(r"(\d+)\s*мин", error_msg)
                if not minutes_match:
                    minutes_match = re.search(r"(\d+)\s*min", error_msg)
                seconds_match = re.search(r"(\d+)\s*сек", error_msg)
                if not seconds_match:
                    seconds_match = re.search(r"(\d+)\s*sec", error_msg)
                if hours_match:
                    wait_time += int(hours_match.group(1)) * 3600
                if minutes_match:
                    wait_time += int(minutes_match.group(1)) * 60
                if seconds_match:
                    wait_time += int(seconds_match.group(1))
                if wait_time == 0:
                    wait_time = 10

        return {
            "success": False,
            "wait_time": wait_time,
            "error": error_msg or json_response.get("url"),
        }

    def classify_bound_lot(
        self, lot_id: int, *, node_id: int | None = None,
    ) -> Literal["present", "missing", "unknown"]:
        if not self.is_initiated or lot_id <= 0:
            return "unknown"

        paths = [f"lots/offerEdit?offer={lot_id}"]
        if node_id:
            paths.insert(0, f"lots/offerEdit?node={int(node_id)}&offer={lot_id}")
        origin = urlsplit(self.BASE_URL)
        missing_pages = 0
        for path in paths:
            try:
                response = self.method("get", path, raise_not_200=False)
                url = urlsplit(response.url)
                if (
                    url.scheme != origin.scheme
                    or url.netloc != origin.netloc
                    or url.path.rstrip("/") != "/lots/offerEdit"
                    or parse_qs(url.query, keep_blank_values=True).get("offer") != [str(lot_id)]
                    or response.status_code not in {200, 404, 410}
                ):
                    continue
                parser = BeautifulSoup(response.content.decode(), "lxml")
            except (AuthenticationError, ProxyError, RequestError, UnicodeError, ValueError):
                continue

            editor = parser.find("form", class_="form-offer-editor")
            if editor is not None:
                editor_ids = {
                    str(field.get("value") or "")
                    for field in editor.find_all("input", attrs={"name": ["offer", "offer_id"]})
                }
                if response.status_code == 200 and editor_ids == {str(lot_id)}:
                    return "present"
                continue

            notice = parser.find("p", class_="lead")
            if notice is not None and " ".join(_offer_identity_words(notice.get_text(" ", strip=True))) in {
                "предложение не найдено",
                "лот не найден",
                "offer not found",
                "offer was not found",
                "пропозицію не знайдено",
                "лот не знайдено",
            }:
                missing_pages += 1

        return "missing" if missing_pages == len(paths) else "unknown"

    @request_scheduler.coalesce_price_updates
    def update_lot_price(
        self,
        lot_id: int,
        price: float,
        node_id: int | None = None,
        *,
        active: bool | None = None,
        amount: int | None = None,
        image_ids: list[int] | None = None,
        text_fields: dict[str, str] | None = None,
        field_overrides: dict[str, str] | None = None,
    ) -> bool:
        if not self.is_initiated:
            raise RequestError("Аккаунт не инициализирован.")

        edit_path = (
            f"lots/offerEdit?node={int(node_id)}&offer={lot_id}"
            if node_id is not None
            else f"lots/offerEdit?offer={lot_id}"
        )
        response = self.method("get", edit_path, raise_not_200=True)
        html = response.content.decode()
        parser = BeautifulSoup(html, "lxml")

        not_found = parser.find("p", class_="lead")
        if not_found:
            raise RequestError(f"Лот {lot_id} не найден")
        editor_form = parser.find("form", class_="form-offer-editor")
        if editor_form is None:
            raise RequestError(f"Форма редактирования лота {lot_id} не найдена")

        hidden_field_ids = set()
        lot_fields_div = parser.find("div", class_="lot-fields")
        if lot_fields_div and lot_fields_div.get("data-fields"):
            import json as _json
            try:
                field_defs = _json.loads(lot_fields_div["data-fields"])
                current_values = {}
                for fd in field_defs:
                    if not fd.get("conditions"):
                        fld_div = lot_fields_div.find("div", {"data-id": fd["id"]})
                        if fld_div:
                            sel = fld_div.find("select")
                            if sel:
                                opt = sel.find("option", selected=True)
                                if opt:
                                    current_values[fd["id"]] = (opt.get("value") or "").lower()
                for fd in field_defs:
                    for cond in fd.get("conditions", []):
                        src_val = current_values.get(cond["id"], "")
                        allowed = [v.lower() for v in cond.get("list", [])]
                        if src_val not in allowed:
                            hidden_field_ids.add(fd["id"])
            except Exception:
                pass

        fields = {}

        for inp in editor_form.find_all("input"):
            name = inp.get("name")
            if not name or name in ("active", "deactivate_after_sale"):
                continue
            if (inp.get("type") or "").lower() in ("checkbox", "radio"):
                continue
            if inp.get("disabled"):
                continue
            parent = inp.find_parent("div", class_="lot-field")
            if parent and parent.get("data-id") in hidden_field_ids:
                continue
            fields[name] = inp.get("value", "")

        for ta in editor_form.find_all("textarea"):
            name = ta.get("name")
            if not name or ta.get("disabled"):
                continue
            parent = ta.find_parent("div", class_="lot-field")
            if parent and parent.get("data-id") in hidden_field_ids:
                continue
            fields[name] = ta.text or ""

        for sel in editor_form.find_all("select"):
            if sel.get("disabled"):
                continue
            name = sel.get("name")
            if not name:
                continue
            parent = sel.find_parent("div", class_="lot-field")
            if parent and parent.get("data-id") in hidden_field_ids:
                continue
            selected = sel.find("option", selected=True)
            if selected:
                fields[name] = selected.get("value", "")

        for cb in editor_form.find_all("input", {"type": "checkbox"}, checked=True):
            name = cb.get("name")
            if name:
                fields[name] = "on"

        fields["deactivate_after_sale"] = ""

        if active is not None:
            if active:
                fields["active"] = "on"
            else:
                fields.pop("active", None)

        # Сверяем с формой на сайте, а не с кэшем.
        if active is None and amount is None and image_ids is None and not text_fields and not field_overrides:
            try:
                if abs(float(str(fields.get("price", "")).replace(",", ".")) - float(price)) < 0.005:
                    return True
            except (TypeError, ValueError):
                pass

        fields["offer_id"] = str(lot_id)
        if node_id is not None:
            fields["node_id"] = str(int(node_id))
        fields["price"] = str(price)
        if amount is not None:
            fields["amount"] = str(max(1, int(amount)))
        if image_ids is not None:
            fields["fields[images]"] = ",".join(str(int(value)) for value in image_ids)
        for name, value in (text_fields or {}).items():
            fields[name] = value
        # Заполняем только пустые поля, выбор продавца не меняем.
        _fill_empty_form_fields(editor_form, fields, field_overrides)

        headers = {
            "accept": "*/*",
            "accept-language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "origin": "https://funpay.com",
            "referer": f"https://funpay.com/{edit_path}",
            "sec-ch-ua": '"Chromium";v="140", "Google Chrome";v="140", "Not=A?Brand";v="24"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "x-requested-with": "XMLHttpRequest",
        }

        response = self.method("post", "lots/offerSave", headers, fields, raise_not_200=True)
        json_response = response.json()
        if json_response.get("error"):
            refusal = RequestError(f"Ошибка сохранения лота: {json_response.get('error')}")
            setattr(refusal, "field_errors", json_response.get("errors") or [])
            raise refusal
        if "/premium/limit" in str(json_response.get("url") or ""):
            raise RequestError(
                "FunPay отклонил сохранение лота как создание нового предложения"
            )
        return True

    def get_lot_info(self, lot_id: int, node_id: int | None = None) -> dict | None:
        if not self.is_initiated:
            raise RequestError("Аккаунт не инициализирован.")

        edit_paths = []
        if node_id:
            edit_paths.append(f"lots/offerEdit?node={node_id}&offer={lot_id}")
        edit_paths.append(f"lots/offerEdit?offer={lot_id}")

        parser = BeautifulSoup("", "lxml")
        edit_path = None
        for candidate_path in edit_paths:
            try:
                response = self.method("get", candidate_path, raise_not_200=False)
                if response.status_code != 200:
                    logger.debug(
                        "get_lot_info(%s): edit page %s returned HTTP %s",
                        lot_id,
                        candidate_path,
                        response.status_code,
                    )
                    continue
                parser = BeautifulSoup(response.content.decode(), "lxml")
                edit_path = candidate_path
                break
            except Exception as e:
                logger.debug(
                    "get_lot_info(%s): edit page %s failed: %s",
                    lot_id,
                    candidate_path,
                    e,
                )

        edit_form = parser.find("input", {"name": "fields[summary][ru]"}) or \
                    parser.find("input", {"name": "fields[summary][en]"}) or \
                    parser.find("input", {"name": "price"})

        if edit_form:
            title_input = parser.find("input", {"name": "fields[summary][ru]"})
            description = title_input.get("value", "") if title_input else ""
            if not description:
                title_input = parser.find("input", {"name": "fields[summary][en]"})
                description = title_input.get("value", "") if title_input else f"Лот #{lot_id}"

            price = 0.0
            price_input = parser.find("input", {"name": "price"})
            if price_input:
                try:
                    price = float(price_input.get("value", "0"))
                except ValueError:
                    pass

            active_cb = parser.find("input", {"name": "active"}, checked=True)
            is_active = active_cb is not None

            currency = "₽"
            currency_el = parser.find("select", {"name": "currency"})
            if currency_el:
                selected = currency_el.find("option", selected=True)
                if selected:
                    cur_map = {"rub": "₽", "usd": "$", "eur": "€"}
                    currency = cur_map.get(selected.get("value", "").lower(), selected.text.strip() or "₽")

            resolved_node_id = node_id
            node_input = parser.find("input", {"name": "node_id"})
            if node_input:
                try:
                    resolved_node_id = int(node_input.get("value") or 0) or node_id
                except (ValueError, TypeError):
                    pass

            return {
                "lot_id": lot_id,
                "description": description,
                "price": price,
                "currency": currency,
                "active": is_active,
                "node_id": resolved_node_id,
                "lot_image_fingerprint": _offer_image_fingerprint(parser),
                "url": f"{self.BASE_URL}/{edit_path}",
            }

        try:
            pub_response = self.method("get", f"lots/offer?id={lot_id}", raise_not_200=False)
            if pub_response.status_code != 200:
                raise RequestError(
                    f"Публичная страница лота вернула HTTP {pub_response.status_code}"
                )
            pub_html = pub_response.content.decode()
            pub_parser = BeautifulSoup(pub_html, "lxml")

            description = ""
            h1 = pub_parser.find("h1")
            if h1:
                description = h1.get_text(strip=True)
            if not description:
                title_tag = pub_parser.find("title")
                if title_tag:
                    raw = title_tag.get_text(strip=True)
                    description = raw.rsplit(" / FunPay", 1)[0].rsplit(" / ", 1)[0].strip()
            if not description:
                description = f"Лот #{lot_id}"

            price = 0.0
            price_el = pub_parser.find("div", class_="tc-price")
            if price_el:
                price_data = price_el.get("data-s")
                if price_data:
                    try:
                        price = float(price_data)
                    except ValueError:
                        pass
                if price == 0:
                    price_text = price_el.get_text(strip=True).replace(" ", "").replace("\xa0", "")
                    import re as _re
                    m = _re.search(r"[\d.,]+", price_text)
                    if m:
                        try:
                            price = float(m.group().replace(",", "."))
                        except ValueError:
                            pass

            currency = "₽"
            if price_el:
                price_text = price_el.get_text(strip=True)
                if "$" in price_text:
                    currency = "$"
                elif "€" in price_text:
                    currency = "€"

            logger.info(f"get_lot_info({lot_id}): got from public page: {description}")
            return {
                "lot_id": lot_id,
                "description": description,
                "price": price,
                "currency": currency,
                "active": True,
                "node_id": node_id,
                "lot_image_fingerprint": _offer_image_fingerprint(pub_parser),
                "url": f"{self.BASE_URL}/lots/offer?id={lot_id}",
            }
        except Exception as e:
            logger.debug(f"get_lot_info({lot_id}): public page fallback failed: {e}")

        try:
            for lot in self.get_lots():
                if lot.get("lot_id") == int(lot_id):
                    logger.info(
                        "get_lot_info(%s): got from seller profile",
                        lot_id,
                    )
                    return lot
        except Exception as e:
            logger.debug(f"get_lot_info({lot_id}): seller profile fallback failed: {e}")
        return None

    def set_lot_active(
        self,
        lot_id: int,
        active: bool,
        node_id: int | None = None,
        field_overrides: dict[str, str] | None = None,
    ) -> bool:
        if not self.is_initiated:
            raise RequestError("Аккаунт не инициализирован.")

        edit_path = (
            f"lots/offerEdit?node={int(node_id)}&offer={lot_id}"
            if node_id is not None
            else f"lots/offerEdit?offer={lot_id}"
        )
        response = self.method("get", edit_path, raise_not_200=True)
        html = response.content.decode()
        parser = BeautifulSoup(html, "lxml")

        not_found = parser.find("p", class_="lead")
        if not_found:
            raise RequestError(f"Лот {lot_id} не найден")
        editor_form = parser.find("form", class_="form-offer-editor")
        if editor_form is None:
            raise RequestError(f"Форма редактирования лота {lot_id} не найдена")

        fields = {}

        for inp in editor_form.find_all("input"):
            name = inp.get("name")
            if not name or name in ("active", "deactivate_after_sale"):
                continue
            if (inp.get("type") or "").lower() in ("checkbox", "radio"):
                continue
            fields[name] = inp.get("value", "")

        for ta in editor_form.find_all("textarea"):
            name = ta.get("name")
            if name:
                fields[name] = ta.text or ""

        for sel in editor_form.find_all("select"):
            name = sel.get("name")
            if name:
                selected = sel.find("option", selected=True)
                if selected:
                    fields[name] = selected.get("value", "")
                else:
                    # Значения формы берём как есть: догадка может включить лишние обязательные поля.
                    first_option = sel.find("option")
                    fields[name] = (
                        first_option.get("value", "") if first_option else ""
                    )

        for cb in editor_form.find_all("input", {"type": "checkbox"}, checked=True):
            name = cb.get("name")
            if name:
                fields[name] = "on"

        fields["deactivate_after_sale"] = ""

        _fill_empty_form_fields(editor_form, fields, field_overrides)

        fields["deactivate_after_sale"] = ""

        if active:
            fields["active"] = "on"
        else:
            fields.pop("active", None)

        fields["offer_id"] = str(lot_id)
        if node_id is not None:
            fields["node_id"] = str(int(node_id))
        headers = {
            "accept": "*/*",
            "accept-language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "origin": "https://funpay.com",
            "referer": f"https://funpay.com/{edit_path}",
            "sec-ch-ua": '"Chromium";v="140", "Google Chrome";v="140", "Not=A?Brand";v="24"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "x-requested-with": "XMLHttpRequest",
        }

        response = self.method("post", "lots/offerSave", headers, fields, raise_not_200=True)
        json_response = response.json()
        if "/premium/limit" in str(json_response.get("url") or ""):
            actual = self.get_lot_info(lot_id, node_id=node_id)
            if actual is not None and actual.get("active") is bool(active):
                return True
            if active:
                raise OfferSlotLimitError("FunPay offer slot limit")
            raise RequestError("FunPay оставил лот активным после сохранения")
        if json_response.get("error"):
            raise RequestError(f"Ошибка сохранения лота: {json_response.get('error')}")
        if json_response.get("errors") or json_response.get("done") is False:
            raise RequestError("FunPay did not confirm the visibility change")
        return True

    def delete_lot(self, lot_id: int) -> bool:
        if not self.is_initiated:
            raise RequestError("Аккаунт не инициализирован.")

        lot_data = None
        for attempt, pause in enumerate((10, 30, None)):
            try:
                lot_data = self.get_lot_fields(lot_id, raise_errors=True)
                break
            except RequestError as error:
                if pause is not None and "429" in str(error):
                    logger.info("Лот %s: FunPay ответил 429 при удалении, повтор через %s с", lot_id, pause)
                    time.sleep(pause)
                    continue
                raise
        if not lot_data:
            logger.info(f"Лот {lot_id} не найден при удалении, считаем его уже удалённым")
            return True

        fields = dict(lot_data.get("fields") or {})
        fields.update({
            "csrf_token": self.csrf_token or fields.get("csrf_token", ""),
            "offer_id": str(lot_data.get("offer_id") or lot_id),
            "offer": str(lot_data.get("offer_id") or lot_id),
            "game_id": str(lot_data.get("game_id") or fields.get("game_id") or ""),
            "node_id": str(lot_data.get("node_id") or fields.get("node_id") or ""),
            "deleted": "1",
            "location": "trade",
        })
        headers = {
            "accept": "*/*",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
        }

        response = self.method("post", "lots/offerSave", headers, fields, raise_not_200=True)
        json_response = response.json()
        if json_response.get("error") or json_response.get("errors"):
            raise RequestError(f"Ошибка удаления лота: {json_response}")
        return True

    def withdraw(self, method: str, amount: float, address: str, bank_id: str = None) -> dict:
        if not self.is_initiated:
            raise RequestError("Аккаунт не инициализирован. Вызовите get() сначала.")

        method_map = {
            "card": "card_rub",
            "sbp": "fps",
            "usdt": "usdt_trc"
        }

        if method not in method_map:
            raise RequestError(f"Неподдерживаемый метод вывода: {method}")

        ext_currency_id = method_map[method]

        amount_int = int(amount)

        payload = {
            "csrf_token": self.csrf_token,
            "preview": "",
            "currency_id": "rub",
            "ext_currency_id": ext_currency_id,
            "wallet": address,
            "amount_int": str(amount_int),
            "twofactor_code": ""
        }

        if method == "sbp" and bank_id:
            payload["wallet_extra"] = bank_id

        logger.info(f"Withdraw request - method: {method}, amount: {amount_int}, address: {address[:10]}...")
        logger.info(f"Withdraw payload: {payload}")

        headers = {
            "accept": "*/*",
            "x-requested-with": "XMLHttpRequest"
        }

        response = self.method(
            "post",
            "withdraw/withdraw",
            headers=headers,
            payload=payload,
            raise_not_200=False
        )

        logger.info(f"Withdraw response status: {response.status_code}")
        logger.info(f"Withdraw response text: {response.text[:500]}")

        try:
            json_response = response.json()
            logger.info(f"Withdraw response JSON: {json_response}")
        except Exception as e:
            logger.error(f"Failed to parse JSON response: {e}")
            raise RequestError(f"Некорректный JSON ответ: {response.text[:200]}")

        if json_response.get("error"):
            error_msg = json_response.get("msg", "Неизвестная ошибка")
            raise RequestError(f"FunPay отклонил вывод: {error_msg}")

        import re as _re

        redirect_url = json_response.get("url", "")
        withdrawal_id = next(
            (
                str(value)
                for value in (
                    json_response.get("withdrawal_id"),
                    json_response.get("operation_id"),
                    json_response.get("request_id"),
                    json_response.get("id"),
                )
                if value not in (None, "", "unknown")
            ),
            None,
        )
        if redirect_url:
            m = _re.search(
                r"[?&](?:id|withdrawal_id|operation_id|request_id)=([^&#]+)",
                redirect_url,
            )
            if m:
                withdrawal_id = m.group(1)
            logger.info(f"Withdraw redirect URL: {redirect_url}, withdrawal_id={withdrawal_id}")

        if redirect_url and "linkWallet" in redirect_url:
            logger.info(f"Следуем по linkWallet: {redirect_url}")
            link_resp = self.method("get", redirect_url, raise_not_200=False)
            logger.info(f"linkWallet response status: {link_resp.status_code}, text: {link_resp.text[:300]}")
            try:
                link_json = link_resp.json()
                if link_json.get("error"):
                    raise RequestError(f"FunPay отклонил привязку: {link_json.get('msg', 'Неизвестная ошибка')}")
                if link_json.get("amount_ext") is not None:
                    return {
                        "success": True,
                        "amount": float(link_json["amount_ext"]),
                        "withdrawal_id": withdrawal_id,
                    }
            except RequestError:
                raise
            except Exception:
                pass
            raise RequestError(
                "Карта/кошелёк не привязан к аккаунту FunPay. "
                "Перейдите на funpay.com и привяжите реквизиты вручную в разделе «Вывод средств», "
                f"затем повторите попытку. (linkWallet id={withdrawal_id})"
            )

        amount_ext = json_response.get("amount_ext")
        if amount_ext is not None:
            received = float(amount_ext)
        else:
            commission_rate = 0.06 if method == "usdt" else 0.03
            received = round(amount * (1 - commission_rate), 2)

        return {
            "success": True,
            "amount": received,
            "withdrawal_id": withdrawal_id,
        }

    def get_user_lots(self, user_id: int) -> list[dict]:
        response = self.method("get", f"users/{user_id}/", raise_not_200=True)
        html = response.content.decode()
        parser = BeautifulSoup(html, "lxml")

        lots = []

        offer_blocks = parser.find_all("div", class_="offer")
        logger.info(f"Found {len(offer_blocks)} offer blocks on profile page")

        for offer_block in offer_blocks:
            try:
                title_link = offer_block.find("h3")
                if not title_link:
                    continue

                link = title_link.find("a")
                if not link:
                    continue

                category_name = link.get_text(strip=True) or ""
                href = link.get("href", "")
                node_id = None

                match = re.search(r"/lots/(\d+)/", href)
                if match:
                    node_id = int(match.group(1))
                    logger.debug(f"Found node_id={node_id} from category link: {href}")

                if not node_id:
                    logger.warning(f"Could not extract node_id from: {href}")
                    continue

                logger.debug(f"Fetching category page for node_id={node_id}")
                cat_response = self.method("get", f"lots/{node_id}/", raise_not_200=False)

                game_id = None
                if cat_response.status_code == 200:
                    cat_html = cat_response.content.decode()
                    cat_parser = BeautifulSoup(cat_html, "lxml")

                    breadcrumbs = cat_parser.find("ol", class_="breadcrumb")
                    if breadcrumbs:
                        for crumb_link in breadcrumbs.find_all("a"):
                            crumb_href = crumb_link.get("href", "")
                            game_match = re.search(r"/\w+/(\d+)/?$", crumb_href)
                            if game_match:
                                try:
                                    game_id = int(game_match.group(1))
                                    logger.debug(f"Found game_id={game_id} from breadcrumb: {crumb_href}")
                                    break
                                except ValueError:
                                    pass

                if not game_id:
                    logger.warning(f"Could not find game_id for node_id={node_id}, will try to fetch from new lot form")
                    try:
                        new_lot_response = self.method("get", f"lots/offerEdit?node={node_id}", raise_not_200=False)
                        logger.debug(f"New lot form response status: {new_lot_response.status_code}")

                        if new_lot_response.status_code == 200:
                            new_lot_html = new_lot_response.content.decode()
                            new_lot_parser = BeautifulSoup(new_lot_html, "lxml")

                            form = new_lot_parser.find("form", id="offer")
                            if form:
                                logger.debug(f"Found form with id='offer' for node_id={node_id}")
                                game_input = form.find("input", {"name": "game_id"})
                                if game_input:
                                    try:
                                        game_id = int(game_input.get("value", 0))
                                        logger.info(f"Found game_id={game_id} for node_id={node_id} from new lot form")
                                    except (ValueError, TypeError):
                                        logger.warning(f"Could not parse game_id value: {game_input.get('value', '')}")
                                else:
                                    logger.warning(f"No game_id input found in form for node_id={node_id}")
                            else:
                                logger.warning(f"No form with id='offer' found for node_id={node_id}")
                                error_msg = new_lot_parser.find("p", class_="lead")
                                if error_msg:
                                    logger.warning(f"Error page detected: {error_msg.text.strip()[:100]}")
                        else:
                            logger.warning(f"Failed to fetch new lot form: HTTP {new_lot_response.status_code}")
                    except Exception as e:
                        logger.error(f"Error fetching game_id from new lot form: {e}", exc_info=True)

                    if not game_id:
                        logger.info(f"Trying to fetch game_id from first lot in category node_id={node_id}")
                        lot_items_preview = offer_block.find_all("a", class_="tc-item", limit=1)
                        logger.debug(f"Found {len(lot_items_preview)} lot items in offer block")

                        if lot_items_preview:
                            first_lot_href = lot_items_preview[0].get("href", "")
                            logger.debug(f"First lot href: {first_lot_href}")
                            first_lot_match = re.search(r"id=(\d+)", first_lot_href)

                            if first_lot_match:
                                first_lot_id = int(first_lot_match.group(1))
                                logger.info(f"Fetching game_id from lot {first_lot_id}")

                                try:
                                    lot_edit_response = self.method("get", f"lots/offerEdit?offer={first_lot_id}", raise_not_200=False)
                                    logger.debug(f"Lot edit response status: {lot_edit_response.status_code}")

                                    if lot_edit_response.status_code == 200:
                                        lot_edit_html = lot_edit_response.content.decode()
                                        lot_edit_parser = BeautifulSoup(lot_edit_html, "lxml")

                                        lot_form = lot_edit_parser.find("form", id="offer")
                                        if lot_form:
                                            logger.debug(f"Found form in lot {first_lot_id}")
                                            game_input = lot_form.find("input", {"name": "game_id"})
                                            if game_input:
                                                try:
                                                    game_id = int(game_input.get("value", 0))
                                                    logger.info(f"Found game_id={game_id} for node_id={node_id} from lot {first_lot_id}")
                                                except (ValueError, TypeError):
                                                    logger.warning(f"Could not parse game_id from lot {first_lot_id}")
                                            else:
                                                logger.warning(f"No game_id input in form for lot {first_lot_id}")
                                        else:
                                            logger.warning(f"No form found for lot {first_lot_id} (Access Denied - account not verified for this category)")
                                    else:
                                        logger.warning(f"Failed to fetch lot {first_lot_id}: HTTP {lot_edit_response.status_code}")
                                except Exception as e:
                                    logger.error(f"Exception fetching game_id from lot {first_lot_id}: {e}", exc_info=True)
                            else:
                                logger.warning(f"Could not extract lot_id from href: {first_lot_href}")
                        else:
                            logger.warning(f"No lot items found in offer block for node_id={node_id}")

                    if not game_id:
                        logger.warning(f"Could not find game_id for node_id={node_id}, using node_id as game_id (may fail during lot creation)")
                        game_id = node_id

                    if not game_id:
                        logger.warning(f"Still could not find game_id for node_id={node_id}, skipping category")
                        continue

                lot_items = offer_block.find_all("a", class_="tc-item")
                logger.info(f"Found {len(lot_items)} lots in category node_id={node_id}, game_id={game_id}")

                for item in lot_items:
                    try:
                        href = item.get("href", "")

                        lot_id = None
                        if "id=" in href:
                            match = re.search(r"id=(\d+)", href)
                            if match:
                                lot_id = int(match.group(1))

                        desc_el = item.find("div", class_="tc-desc-text")
                        description = desc_el.text.strip() if desc_el else ""

                        price_el = item.find("div", class_="tc-price")
                        price = 0.0
                        if price_el:
                            data_s = price_el.get("data-s")
                            if data_s:
                                try:
                                    price = float(data_s)
                                except ValueError:
                                    pass

                        if not description:
                            continue

                        full_description = description
                        if lot_id:
                            try:
                                logger.debug(f"Fetching full details for lot {lot_id}")
                                lot_page_response = self.method("get", f"lots/offer?id={lot_id}", raise_not_200=False)
                                if lot_page_response.status_code == 200:
                                    lot_page_html = lot_page_response.content.decode()
                                    lot_page_parser = BeautifulSoup(lot_page_html, "lxml")

                                    desc_block = lot_page_parser.find("div", class_="offer-description")
                                    if desc_block:
                                        full_description = desc_block.get_text(strip=True)
                                        logger.debug(f"Got full description for lot {lot_id}: {len(full_description)} chars")
                            except Exception as e:
                                logger.debug(f"Could not fetch full description for lot {lot_id}: {e}")

                        lot_data = {
                            "lot_id": lot_id,
                            "offer_id": lot_id,
                            "game_id": game_id,
                            "node_id": node_id,
                            "category_name": category_name,
                            "fields": {
                                "fields[summary][ru]": description,
                                "fields[desc][ru]": full_description,
                                "price": str(price),
                            },
                            "price": price,
                            "active": True,
                            "secrets": None,
                        }

                        lots.append(lot_data)
                        logger.info(f"Parsed lot {lot_id}: game_id={game_id}, node_id={node_id}")

                    except Exception as e:
                        logger.error(f"Error parsing lot: {e}", exc_info=True)

                time.sleep(0.5)

            except Exception as e:
                logger.error(f"Error parsing offer block: {e}", exc_info=True)

        logger.info(f"Successfully parsed {len(lots)} lots from {len(offer_blocks)} categories")
        return lots

    def get_username_by_id(self, user_id: int) -> str | None:
        response = self.method("get", f"users/{int(user_id)}/", raise_not_200=True)
        parser = BeautifulSoup(response.content.decode(), "lxml")
        header = parser.find("h1", class_="mb40") or parser.find("h1")
        name_node = header.find("span", class_="mr4") if header else None
        name = (name_node or header).get_text(strip=True) if header else ""
        return name or None

    def find_user_id_by_username(self, username: str) -> int | None:
        try:
            try:
                return int(username)
            except (ValueError, TypeError):
                pass

            if "funpay.com/users/" in username:
                match = re.search(r"/users/(\d+)", username)
                if match:
                    return int(match.group(1))

            logger.warning(f"Cannot extract user ID from: {username}")
            return None

        except Exception as e:
            logger.error(f"Error extracting user ID from {username}: {e}")
            return None

    def get_lot_fields(self, lot_id: int, *, raise_errors: bool = False) -> dict | None:
        if not self.is_initiated:
            raise RequestError("Аккаунт не инициализирован.")

        try:
            response = self.method("get", f"lots/offerEdit?offer={lot_id}", raise_not_200=True)
            html = response.content.decode()
            parser = BeautifulSoup(html, "lxml")

            not_found = parser.find("p", class_="lead")
            if not_found:
                return None

            offer_input = parser.find("input", {"name": "offer"})
            offer_id = int(offer_input.get("value", lot_id)) if offer_input else lot_id

            game_input = parser.find("input", {"name": "game_id"})
            game_id = int(game_input.get("value", 0)) if game_input else 0

            node_input = parser.find("input", {"name": "node_id"})
            node_id = int(node_input.get("value", 0)) if node_input else 0

            fields = {}

            for inp in parser.find_all("input"):
                name = inp.get("name")
                if name and name not in ("offer", "game_id", "node_id", "location"):
                    value = inp.get("value", "")
                    fields[name] = value

            for ta in parser.find_all("textarea"):
                name = ta.get("name")
                if name:
                    fields[name] = ta.text or ""

            for sel in parser.find_all("select"):
                name = sel.get("name")
                if name:
                    selected = sel.find("option", selected=True)
                    if selected:
                        fields[name] = selected.get("value", "")

            for cb in parser.find_all("input", {"type": "checkbox"}):
                name = cb.get("name")
                if name:
                    fields[name] = "on" if cb.has_attr("checked") else ""

            price = 0.0
            if "price" in fields:
                try:
                    price = float(fields["price"])
                except (ValueError, TypeError):
                    pass

            active = fields.get("active") == "on"

            secrets = fields.get("fields[secrets]")

            return {
                "lot_id": lot_id,
                "offer_id": offer_id,
                "game_id": game_id,
                "node_id": node_id,
                "fields": fields,
                "price": price,
                "active": active,
                "secrets": secrets,
            }

        except Exception as e:
            logger.error(f"Ошибка получения полей лота {lot_id}: {e}")
            if raise_errors:
                raise RequestError(f"Ошибка получения полей лота {lot_id}: {e}") from e
            return None

    def create_lot_raw(
        self,
        fields: dict,
        node_id: int = 0,
        *,
        snapshot_lots: bool = True,
        resolve_missing_id: bool = True,
    ) -> dict:
        if not self.is_initiated:
            return {"success": False, "lot_id": None, "error": "Аккаунт не инициализирован"}

        try:
            headers = {
                "accept": "*/*",
                "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
                "x-requested-with": "XMLHttpRequest",
            }

            fields = dict(fields)
            fields["deactivate_after_sale"] = ""

            title = fields.get("fields[summary][ru]", "").strip()

            def profile_lot_ids() -> set[int]:
                if not self.id:
                    return set()
                prof_resp = self.method(
                    "get", f"users/{self.id}/", raise_not_200=False
                )
                if prof_resp.status_code != 200:
                    return set()
                expected = " ".join(title.split()).casefold()
                parser = BeautifulSoup(prof_resp.content.decode(), "lxml")
                found: set[int] = set()
                for item in parser.find_all("a", class_="tc-item"):
                    offer_block = item.find_parent("div", class_="offer")
                    category_link = (
                        offer_block.select_one("h3 a[href]") if offer_block else None
                    )
                    category_href = category_link.get("href", "") if category_link else ""
                    category_match = re.search(r"/lots/(\d+)/", category_href)
                    if node_id and (
                        not category_match or int(category_match.group(1)) != int(node_id)
                    ):
                        continue
                    desc_el = item.find("div", class_="tc-desc-text")
                    actual = " ".join(
                        (desc_el.get_text(" ", strip=True) if desc_el else "").split()
                    ).casefold()
                    if (
                        expected
                        and actual != expected
                        and not actual.startswith(f"{expected},")
                    ):
                        continue
                    href = item.get("href", "")
                    match = re.search(r"(?:[?&](?:id|offer)=|/)(\d+)(?:[/?&#]|$)", href)
                    if match:
                        found.add(int(match.group(1)))
                return found

            lot_ids_before: set[int] = set()
            if snapshot_lots:
                try:
                    lot_ids_before = profile_lot_ids()
                except Exception as error:
                    logger.debug("Could not snapshot lots before creation: %s", error)

            response = self.method("post", "lots/offerSave", headers, fields, raise_not_200=False)

            if response.status_code != 200:
                try:
                    error_data = response.json()
                    message = error_data.get("msg") or error_data.get("message") or error_data.get("error")
                except (ValueError, AttributeError):
                    message = None
                detail = f": {message[:500]}" if isinstance(message, str) else ""
                return {"success": False, "lot_id": None, "error": f"HTTP {response.status_code}{detail}"}

            json_response = response.json()

            if json_response.get("error"):
                errors = json_response.get("errors") or []
                details = "; ".join(
                    (
                        f"{item[0]}: {item[1]}"
                        if isinstance(item, (list, tuple)) and len(item) > 1
                        else str(item)
                    )
                    for item in errors
                )
                error_text = str(json_response.get("error"))
                if details:
                    error_text = f"{error_text} {details}"
                return {"success": False, "lot_id": None, "error": error_text}

            if json_response.get("done") is False:
                errors = json_response.get("errors") or []
                error_text = "; ".join(
                    str(item[1] if isinstance(item, (list, tuple)) and len(item) > 1 else item)
                    for item in errors
                )
                return {
                    "success": False,
                    "lot_id": None,
                    "error": error_text or "FunPay отклонил сохранение лота",
                    "url": str(json_response.get("url") or ""),
                }

            lot_id = json_response.get("id") or json_response.get("offer_id")
            response_url = str(json_response.get("url") or "")
            if not lot_id and response_url:
                url_match = re.search(
                    r"(?:[?&](?:id|offer)=|/offers?/)(\d+)(?:[/?&#]|$)",
                    response_url,
                )
                if url_match:
                    lot_id = int(url_match.group(1))

            if not lot_id and self.id and resolve_missing_id:
                for attempt in range(6):
                    if attempt:
                        time.sleep(0.5)
                    try:
                        candidates = profile_lot_ids()
                    except Exception as error:
                        logger.debug("Could not find created lot on profile: %s", error)
                        continue
                    new_ids = candidates - lot_ids_before
                    if new_ids:
                        lot_id = max(new_ids)
                        break

            if not lot_id and "/premium/limit" in response_url:
                return {
                    "success": False,
                    "lot_id": None,
                    "error": "FunPay не вернул ID созданного лота",
                    "url": response_url,
                }

            return {
                "success": bool(json_response.get("done", True)),
                "lot_id": int(lot_id) if lot_id else None,
                "error": None,
                "url": response_url,
            }

        except Exception as e:
            logger.error(f"Ошибка создания лота: {e}")
            return {"success": False, "lot_id": None, "error": str(e)}

    def create_lot(self, lot_data: dict) -> dict:
        if not self.is_initiated:
            return {"success": False, "lot_id": None, "error": "Аккаунт не инициализирован"}

        try:
            fields = lot_data.get("fields", {}).copy()

            # The file describes the old lot: with its number FunPay looks for that lot instead of making a new one.
            fields["offer"] = fields["offer_id"] = "0"
            fields["form_created_at"] = str(int(time.time()))
            fields.pop("query", None)
            fields.pop("deleted", None)

            # Most FunPay forms no longer have game_id, the export writes 0 for them.
            fields.pop("game_id", None)
            if lot_data.get("game_id"):
                fields["game_id"] = str(lot_data["game_id"])
            fields["node_id"] = str(lot_data.get("node_id") or "")
            fields["location"] = "trade"

            if "price" not in fields and "price" in lot_data:
                fields["price"] = str(lot_data["price"])

            if lot_data.get("active", True):
                fields["active"] = "on"
            else:
                fields.pop("active", None)

            if not fields["node_id"]:
                return {"success": False, "lot_id": None, "error": "Отсутствует node_id"}

            has_title = any(
                fields.get(f"fields[summary][{lang}]")
                for lang in ["ru", "en"]
            )
            if not has_title:
                return {"success": False, "lot_id": None, "error": "Отсутствует название лота"}

            # The file keeps the token of the session it was exported in, FunPay answers 400 to it.
            fields["csrf_token"] = self.csrf_token

            logger.debug(f"Lot creation fields: {list(fields.keys())}")
            logger.debug(f"Field values: game_id={fields.get('game_id')}, node_id={fields.get('node_id')}, "
                        f"title={fields.get('fields[summary][ru]', '')[:30]}, price={fields.get('price')}")

            headers = {
                "accept": "*/*",
                "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
                "x-requested-with": "XMLHttpRequest",
            }

            logger.debug(f"Creating lot with game_id={fields.get('game_id')}, node_id={fields.get('node_id')}, title={fields.get('fields[summary][ru]', '')[:50]}")

            response = self.method("post", "lots/offerSave", headers, fields, raise_not_200=False)

            logger.debug(f"Lot creation response status: {response.status_code}")

            if response.status_code != 200:
                logger.error(f"HTTP {response.status_code} when creating lot. Response: {response.text[:500]}")
                return {
                    "success": False,
                    "lot_id": None,
                    "error": f"Ошибка {response.status_code}"
                }

            json_response = response.json()
            logger.debug(f"Lot creation JSON response: {json_response}")

            if json_response.get("error"):
                logger.error(f"FunPay returned error: {json_response.get('error')}")
                return {
                    "success": False,
                    "lot_id": None,
                    "error": json_response.get("error")
                }

            if json_response.get("done") is False:
                logger.error(f"FunPay rejected the lot: {json_response.get('errors')}")
                return {"success": False, "lot_id": None, "error": "FunPay отклонил сохранение лота"}

            lot_id = json_response.get("id") or json_response.get("offer_id")

            if not lot_id and self.id:
                try:
                    node_id = fields.get("node_id", "")
                    title = fields.get("fields[summary][ru]", "").strip()
                    prof_resp = self.method("get", f"users/{self.id}/", raise_not_200=False)
                    if prof_resp.status_code == 200:
                        prof_html = prof_resp.content.decode()
                        prof_parser = BeautifulSoup(prof_html, "lxml")
                        for item in prof_parser.find_all("a", class_="tc-item"):
                            offer_href = item.get("href", "")
                            m = re.search(r'id=(\d+)', offer_href)
                            if not m:
                                continue
                            desc_el = item.find("div", class_="tc-desc-text")
                            item_title = desc_el.get_text(strip=True) if desc_el else ""
                            if item_title == title:
                                lot_id = int(m.group(1))
                                break
                except Exception as e:
                    logger.warning(f"Could not find lot_id on profile: {e}")

            return {
                "success": True,
                "lot_id": lot_id,
                "error": None
            }

        except Exception as e:
            logger.error(f"Ошибка создания лота: {e}")
            return {
                "success": False,
                "lot_id": None,
                "error": str(e)
            }

    def get_category_lots(self, category_id: int) -> list[dict]:
        try:
            response = self.method("get", f"lots/{category_id}/", raise_not_200=True)
            html = response.content.decode()
            parser = BeautifulSoup(html, "lxml")
        except Exception as e:
            logger.error(f"Ошибка загрузки категории {category_id}: {e}")
            return []

        lots = []
        for item in parser.find_all("a", class_="tc-item"):
            try:
                lot_id = item.get("href", "").split("id=")[-1].split("&")[0]
                if not lot_id:
                    continue

                price_el = item.find("div", class_="tc-price")
                price = 0.0
                if price_el:
                    data_s = price_el.get("data-s")
                    if data_s:
                        try:
                            price = float(data_s)
                        except (ValueError, TypeError):
                            pass
                    if price == 0.0:
                        price_text = price_el.get_text(strip=True)
                        try:
                            price = float("".join(c for c in price_text if c.isdigit() or c == "."))
                        except (ValueError, TypeError):
                            pass

                tc_user = item.find("div", class_="tc-user")

                seller_name = ""
                if tc_user:
                    name_el = tc_user.find("div", class_="media-user-name")
                    if name_el:
                        span = name_el.find("span")
                        seller_name = span.get_text(strip=True) if span else name_el.get_text(strip=True)

                seller_id = ""
                if tc_user:
                    avatar = tc_user.find("div", class_="avatar-photo")
                    if avatar:
                        href = avatar.get("data-href", "")
                        if "/users/" in href:
                            seller_id = href.rstrip("/").split("/")[-1]

                rating = 0.0
                if tc_user:
                    reviews_block = tc_user.find("div", class_="media-user-reviews")
                    if reviews_block:
                        rating_div = reviews_block.find("div", class_="rating-stars")
                        if rating_div:
                            for cls in rating_div.get("class", []):
                                if cls.startswith("rating-") and cls != "rating-stars":
                                    try:
                                        rating = float(cls.replace("rating-", ""))
                                    except ValueError:
                                        pass

                reviews = 0
                if tc_user:
                    reviews_block = tc_user.find("div", class_="media-user-reviews")
                    if reviews_block:
                        count_span = reviews_block.find("span", class_="rating-mini-count")
                        if count_span:
                            m = re.search(r'(\d+)', count_span.get_text(strip=True))
                            if m:
                                try:
                                    reviews = int(m.group(1))
                                except ValueError:
                                    pass

                title_el = item.find("div", class_="tc-desc-text")
                title = title_el.get_text(strip=True) if title_el else ""

                lots.append({
                    "lot_id": lot_id,
                    "seller_id": seller_id,
                    "seller_name": seller_name,
                    "seller_rating": rating,
                    "seller_reviews": reviews,
                    "title": title,
                    "price": price,
                    "url": f"https://funpay.com/lots/offer?id={lot_id}",
                })
            except Exception as e:
                logger.debug(f"Ошибка парсинга лота: {e}")
                continue

        logger.info(f"Получено {len(lots)} лотов в категории {category_id}")
        return lots

    def get_lot_public_fields(self, lot_id: int) -> dict | None:
        try:
            response = self.method("get", f"lots/offer?id={lot_id}", raise_not_200=True)
            html = response.content.decode()
            parser = BeautifulSoup(html, "lxml")

            node_id = None
            breadcrumb = parser.find("ol", class_="breadcrumb")
            if breadcrumb:
                for a_tag in breadcrumb.find_all("a", href=True):
                    m = re.search(r"/lots/(\d+)/", a_tag["href"])
                    if m:
                        node_id = int(m.group(1))

            title = ""
            h1 = parser.find("h1")
            if h1:
                title = h1.get_text(strip=True)

            price = 0.0
            price_display = ""

            price_el = (
                parser.find("span", class_="lot-price-old")
                or parser.find("div", class_="lot-price")
                or parser.find("span", class_="lot-price")
            )
            if price_el:
                price_display = price_el.get_text(strip=True)
                data_s = price_el.get("data-s")
                if data_s:
                    try:
                        price = float(data_s)
                    except (ValueError, TypeError):
                        pass
                if price == 0.0:
                    try:
                        price = float("".join(c for c in price_display if c.isdigit() or c == "."))
                    except (ValueError, TypeError):
                        pass

            if price == 0.0:
                for el in parser.find_all(attrs={"data-s": True}):
                    classes = el.get("class", [])
                    if any("price" in c.lower() for c in classes):
                        try:
                            price = float(el["data-s"])
                            price_display = el.get_text(strip=True) or price_display
                            break
                        except (ValueError, TypeError):
                            pass

            if price == 0.0:
                pay_select = parser.find("select", {"name": "method"})
                if pay_select:
                    first_opt = pay_select.find("option", {"data-content": True})
                    if first_opt:
                        dc = first_opt.get("data-content", "")
                        pv_match = re.search(
                            r'payment-value["\'][^>]*>([^<]+)<', dc
                        )
                        if pv_match:
                            price_display = pv_match.group(1).strip()
                            if price_display.startswith("от "):
                                price_display = price_display[3:]
                            try:
                                price = float("".join(
                                    c for c in price_display if c.isdigit() or c == "."
                                ))
                            except (ValueError, TypeError):
                                pass

            params = {}
            description_brief = ""
            description_full = ""
            skip_labels = {"Краткое описание", "Подробное описание", "Наличие"}

            for param_item in parser.find_all("div", class_="param-item"):
                h5 = param_item.find("h5")
                if not h5:
                    continue
                label = h5.get_text(strip=True)

                if label == "Краткое описание":
                    desc_div = param_item.find("div")
                    if desc_div and desc_div != h5:
                        description_brief = desc_div.get_text(strip=True)
                    continue

                if label == "Подробное описание":
                    desc_div = param_item.find("div")
                    if desc_div and desc_div != h5:
                        inner = ''.join(str(c) for c in desc_div.children)
                        inner = inner.replace('<br/>\n', '\n').replace('<br>\n', '\n').replace('<br />\n', '\n')
                        inner = inner.replace('<br/>', '\n').replace('<br>', '\n').replace('<br />', '\n')
                        description_full = inner.strip()
                    continue

                if label in skip_labels:
                    continue

                value_div = param_item.find("div", class_="text-bold")
                if value_div:
                    params[label] = value_div.get_text(strip=True)

            seller_name = ""
            own_username = getattr(self, "username", None) or ""
            for a_tag in parser.find_all("a", href=re.compile(r"/users/\d+/")):
                name = a_tag.get_text(strip=True)
                if not name:
                    continue
                if "Профиль" in name or "Profile" in name:
                    continue
                if own_username and name == own_username:
                    continue
                seller_name = name
                break

            return {
                "lot_id": lot_id,
                "node_id": node_id,
                "title": title,
                "price": price,
                "price_display": price_display,
                "params": params,
                "description_brief": description_brief,
                "description_full": description_full,
                "seller_name": seller_name,
            }

        except Exception as e:
            logger.error(f"Ошибка получения публичных данных лота {lot_id}: {e}")
            return None

    def get_lot_public_texts_en(self, lot_id: int) -> dict | None:
        if not self.proxy:
            raise ProxyError("Прокси обязателен для всех запросов к FunPay")
        url = urljoin(self.BASE_URL.rstrip("/") + "/", f"en/lots/offer?id={int(lot_id)}")
        try:
            response = requests.get(
                url,
                headers={"user-agent": self.user_agent or self._default_user_agent(),
                         "accept-language": "en-US,en;q=0.9"},
                proxies=self.proxy,
                timeout=self.requests_timeout,
                allow_redirects=True,
            )
            if response.status_code != 200:
                logger.warning("EN offer page %s: HTTP %s", lot_id, response.status_code)
                return None
            return parse_offer_texts(response.content.decode(errors="replace"))
        except requests.exceptions.RequestException as error:
            logger.warning("EN offer page %s failed: %s", lot_id, type(error).__name__)
            return None

    def get_commission_coefficient(self, node_id: int) -> float | None:
        base = 1000.0
        try:
            response = self.method(
                "post", "lots/calc",
                {
                    "accept": "*/*",
                    "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
                    "x-requested-with": "XMLHttpRequest",
                },
                {"nodeId": int(node_id), "price": int(base)},
                raise_not_200=False,
            )
            if response.status_code != 200:
                logger.warning("lots/calc node %s: HTTP %s", node_id, response.status_code)
                return None
            data = response.json()
        except Exception as error:
            logger.warning("lots/calc node %s failed: %s", node_id, error)
            return None
        return commission_coefficient_from_calc(data, base)

    def get_node_form_options(self, node_id: int) -> dict | None:
        try:
            response = self.method("get", f"lots/offerEdit?node={node_id}", raise_not_200=False)
            if response.status_code != 200:
                logger.error(f"Ошибка загрузки формы node {node_id}: HTTP {response.status_code}")
                return None

            html = response.content.decode()
            parser = BeautifulSoup(html, "lxml")

            base_fields = {}
            form_el = parser.find("form", class_="form-offer-editor")
            if not form_el:
                form_el = parser.find("form", action=lambda x: x and "offerSave" in x)
            if not form_el:
                form_el = parser

            for inp in form_el.find_all("input"):
                name = inp.get("name")
                if not name:
                    continue
                inp_type = inp.get("type", "text").lower()
                if inp_type == "file":
                    continue
                if inp_type in {"checkbox", "radio"}:
                    if inp.has_attr("checked"):
                        base_fields[name] = inp.get("value") or "on"
                    continue
                base_fields[name] = inp.get("value", "")

            for ta in form_el.find_all("textarea"):
                name = ta.get("name")
                if name:
                    base_fields[name] = ta.text or ""

            for sel in form_el.find_all("select"):
                name = sel.get("name")
                if not name:
                    continue
                selected = sel.find("option", selected=True)
                if selected:
                    base_fields[name] = selected.get("value", "")
                else:
                    base_fields[name] = ""

            game_id = 0
            try:
                game_id = int(base_fields.get("game_id", 0))
            except (ValueError, TypeError):
                pass

            lot_fields_div = parser.find("div", class_="lot-fields")
            field_defs = {}
            if lot_fields_div and lot_fields_div.get("data-fields"):
                try:
                    for item in json.loads(lot_fields_div["data-fields"]):
                        if isinstance(item, dict) and item.get("id") is not None:
                            field_defs[str(item["id"])] = item
                except (TypeError, ValueError, json.JSONDecodeError):
                    logger.warning("Form node %s contains invalid data-fields JSON", node_id)

            def _control_meta(element, control_type: str) -> dict:
                parent = element.find_parent("div", class_="lot-field")
                field_id = str(parent.get("data-id") or "") if parent else ""
                definition = field_defs.get(field_id, {})
                required = bool(
                    element.has_attr("required")
                    or (parent and str(parent.get("data-required") or "").lower() in {"1", "true", "required"})
                    or definition.get("required")
                )
                return {
                    "label": self._find_field_label(parser, element),
                    "type": control_type,
                    "field_id": field_id,
                    "required": required,
                    "conditions": list(definition.get("conditions") or []),
                }

            selects = {}
            for sel in form_el.find_all("select"):
                name = sel.get("name")
                if not name:
                    continue
                options = []
                for opt in sel.find_all("option"):
                    val = opt.get("value", "")
                    if val == "":
                        continue
                    options.append({
                        "value": val,
                        "text": opt.get_text(strip=True),
                    })
                selects[name] = _control_meta(sel, "select")
                selects[name]["options"] = options

            controls = {}
            for element in form_el.find_all(["input", "textarea"]):
                name = element.get("name")
                if not name:
                    continue
                control_type = (
                    "textarea" if element.name == "textarea"
                    else str(element.get("type") or "text").lower()
                )
                if control_type in {"hidden", "submit", "button", "file"}:
                    continue
                meta = controls.setdefault(name, _control_meta(element, control_type))
                if control_type in {"radio", "checkbox"}:
                    meta["type"] = control_type
                    meta.setdefault("options", []).append({
                        "value": element.get("value") or "on",
                        "text": self._find_field_label(parser, element),
                    })

            has_amount = "amount" in base_fields
            # FunPay answers 200 with "В этом разделе могут торговать только продавцы, прошедшие…".
            access_denied = "price" not in base_fields and "могут торговать только" in " ".join(
                parser.get_text(" ").split()
            )

            logger.debug(f"Form node {node_id}: {len(base_fields)} fields, "
                         f"selects={list(selects.keys())}, has_amount={has_amount}")

            return {
                "game_id": game_id,
                "node_id": node_id,
                "base_fields": base_fields,
                "selects": selects,
                "controls": controls,
                "field_defs": list(field_defs.values()),
                "has_amount": has_amount,
                "access_denied": access_denied,
            }

        except Exception as e:
            logger.error(f"Ошибка получения формы категории {node_id}: {e}")
            return None

    @staticmethod
    def _find_field_label(parser, element) -> str:
        label_text = ""
        el_id = element.get("id")
        if el_id:
            label_el = parser.find("label", {"for": el_id})
            if label_el:
                label_text = label_el.get_text(strip=True)
        if not label_text:
            parent = element.find_parent("div", class_="form-group")
            if parent:
                lbl = parent.find("label")
                if lbl:
                    label_text = lbl.get_text(strip=True)
        if not label_text:
            prev = element.find_previous("label")
            if prev:
                label_text = prev.get_text(strip=True)
        return label_text

    def check_lot_available(self, lot_id: str) -> bool:
        try:
            response = self.method("get", f"lots/offer?id={lot_id}")
            if response.status_code == 404:
                return False
            html = response.content.decode()
            if "Лот не найден" in html or "lot-not-found" in html:
                return False
            return True
        except Exception as e:
            logger.debug(f"Ошибка проверки лота {lot_id}: {e}")
            return False

    def get_categories_list(self) -> list[dict]:
        try:
            response = self.method("get", self.BASE_URL, raise_not_200=True)
            html = response.content.decode()
            parser = BeautifulSoup(html, "lxml")
        except Exception as e:
            logger.error(f"Ошибка загрузки списка категорий: {e}")
            return []

        categories = []
        for link in parser.find_all("a", href=True):
            href = link.get("href", "")
            if "/lots/" in href and href.count("/") >= 4:
                try:
                    parts = href.rstrip("/").split("/")
                    cat_id = int(parts[-1])
                    name = link.get_text(strip=True)
                    if name and cat_id:
                        categories.append({
                            "category_id": cat_id,
                            "name": name,
                            "node_type": "lots",
                        })
                except (ValueError, IndexError):
                    continue

        seen = set()
        result = []
        for c in categories:
            if c["category_id"] not in seen:
                seen.add(c["category_id"])
                result.append(c)

        logger.info(f"Получено {len(result)} категорий")
        return result


def _parse_profile_lots_bs4(html: str) -> list[dict]:
    parser = BeautifulSoup(html, "lxml")

    lots = []
    offer_items = parser.find_all("a", class_="tc-item")
    for item in offer_items:
        try:
            href = item.get("href", "")
            lot_id = None
            if "id=" in href:
                match = re.search(r"id=(\d+)", href)
                if match:
                    lot_id = int(match.group(1))

            node_id = None
            offer_block = item.find_parent("div", class_="offer")
            if offer_block:
                category_link = offer_block.select_one("h3 a[href]")
                category_href = category_link.get("href", "") if category_link else ""
                node_match = re.search(r"/lots/(\d+)/", category_href)
                if node_match:
                    node_id = int(node_match.group(1))

            desc_el = item.find("div", class_="tc-desc-text")
            description = desc_el.text.strip() if desc_el else ""

            price_el = item.find("div", class_="tc-price")
            price = 0.0
            currency = "₽"
            if price_el:
                unit_el = price_el.find("span", class_="unit")
                if unit_el:
                    cur_map = {"₽": "₽", "$": "$", "€": "€", "RUB": "₽", "USD": "$", "EUR": "€"}
                    currency = cur_map.get(unit_el.text.strip(), unit_el.text.strip())

                data_s = price_el.get("data-s")
                if data_s:
                    try:
                        price = float(data_s)
                    except ValueError:
                        pass
                if not price:
                    try:
                        inner = price_el.find("div")
                        price_text = (inner or price_el).text.strip()
                        price_part, _ = price_text.rsplit(maxsplit=1)
                        price = float(price_part.replace(" ", "").replace(",", "."))
                    except (ValueError, AttributeError):
                        pass

            is_active = "tc-item-inactive" not in item.get("class", [])
            if is_active:
                overlay = item.find("div", class_="tc-overlay")
                if overlay:
                    is_active = False

            lots.append({
                "lot_id": lot_id,
                "description": description,
                "price": price,
                "currency": currency,
                "active": is_active,
                "node_id": node_id,
                "url": href,
            })
        except Exception as e:
            logger.warning(f"Ошибка парсинга лота: {e}")

    return lots


_PROFILE_CURRENCY_MAP = {"₽": "₽", "$": "$", "€": "€", "RUB": "₽", "USD": "$", "EUR": "€"}


def _has_class(element, name: str) -> bool:
    return name in (element.get("class") or "").split()


def _first_descendant(element, tag: str, class_name: str):
    for child in element.iter(tag):
        if child is not element and _has_class(child, class_name):
            return child
    return None


def _offer_block_node_id(offer_block) -> int | None:
    for heading in offer_block.iter("h3"):
        link = next((a for a in heading.iter("a") if a.get("href") is not None), None)
        if link is not None:
            node_match = re.search(r"/lots/(\d+)/", link.get("href", ""))
            return int(node_match.group(1)) if node_match else None
    return None


def _parse_profile_lots_lxml(html: str) -> list[dict]:
    from lxml import html as lxml_html

    document = lxml_html.document_fromstring(html)
    lots = []
    block_nodes: dict[int, int | None] = {}
    blocks_alive = []
    for item in document.iter("a"):
        if not _has_class(item, "tc-item"):
            continue
        try:
            href = item.get("href", "") or ""
            lot_id = None
            if "id=" in href:
                match = re.search(r"id=(\d+)", href)
                if match:
                    lot_id = int(match.group(1))

            node_id = None
            offer_block = None
            parent = item.getparent()
            while parent is not None:
                if parent.tag == "div" and _has_class(parent, "offer"):
                    offer_block = parent
                    break
                parent = parent.getparent()
            if offer_block is not None:
                blocks_alive.append(offer_block)
                block_key = id(offer_block)
                if block_key not in block_nodes:
                    block_nodes[block_key] = _offer_block_node_id(offer_block)
                node_id = block_nodes[block_key]

            desc_el = _first_descendant(item, "div", "tc-desc-text")
            description = desc_el.text_content().strip() if desc_el is not None else ""

            price_el = _first_descendant(item, "div", "tc-price")
            price = 0.0
            currency = "₽"
            if price_el is not None:
                unit_el = _first_descendant(price_el, "span", "unit")
                if unit_el is not None:
                    unit = unit_el.text_content().strip()
                    currency = _PROFILE_CURRENCY_MAP.get(unit, unit)
                data_s = price_el.get("data-s")
                if data_s:
                    try:
                        price = float(data_s)
                    except ValueError:
                        pass
                if not price:
                    try:
                        inner = next((d for d in price_el.iter("div") if d is not price_el), None)
                        price_text = (inner if inner is not None else price_el).text_content().strip()
                        price_part, _ = price_text.rsplit(maxsplit=1)
                        price = float(price_part.replace(" ", "").replace(",", "."))
                    except (ValueError, AttributeError):
                        pass

            is_active = not _has_class(item, "tc-item-inactive")
            if is_active and _first_descendant(item, "div", "tc-overlay") is not None:
                is_active = False

            lots.append({
                "lot_id": lot_id,
                "description": description,
                "price": price,
                "currency": currency,
                "active": is_active,
                "node_id": node_id,
                "url": href,
            })
        except Exception as e:
            logger.warning(f"Ошибка парсинга лота: {e}")
    return lots


def parse_profile_lots(html: str) -> list[dict]:
    try:
        return _parse_profile_lots_lxml(html)
    except Exception as error:
        logger.warning("Fast profile parser failed (%s); using bs4", type(error).__name__)
        return _parse_profile_lots_bs4(html)


_BRIEF_LABELS = {"short description", "краткое описание"}
_FULL_LABELS = {"detailed description", "подробное описание"}


def parse_offer_texts(html: str) -> dict:
    parser = BeautifulSoup(html, "lxml")
    brief = full = ""
    for item in parser.find_all("div", class_="param-item"):
        h5 = item.find("h5")
        body = item.find("div")
        if not h5 or not body:
            continue
        label = h5.get_text(strip=True).casefold()
        if label in _BRIEF_LABELS:
            brief = body.get_text(strip=True)
        elif label in _FULL_LABELS:
            inner = "".join(str(child) for child in body.children)
            for tag in ("<br/>\n", "<br>\n", "<br />\n"):
                inner = inner.replace(tag, "\n")
            for tag in ("<br/>", "<br>", "<br />"):
                inner = inner.replace(tag, "\n")
            full = BeautifulSoup(inner, "lxml").get_text().strip()
    return {"description_brief": brief, "description_full": full}


def parse_proxy(proxy_string: str, protocol: str = "http") -> dict | None:
    source = (proxy_string or "").strip()
    if not source:
        return None

    scheme, separator, address = source.partition("://")
    if not separator:
        scheme, address = protocol, source
    scheme = scheme.lower()
    if scheme == "socks5":
        scheme = "socks5h"
    if scheme not in {"http", "https", "socks5h"}:
        return None

    if not address.startswith("[") and (not separator or "@" not in address):
        parts = address.split(":", 3)
        if len(parts) == 4 and parts[1].isdigit():
            host, port, user, password = parts
            if not user or not password:
                return None
            address = f"{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"

    proxy_url = f"{scheme}://{address}"
    try:
        parsed = urlsplit(proxy_url)
        if (
            not parsed.hostname
            or any(char.isspace() for char in parsed.hostname)
            or parsed.port == 0
            or (parsed.port is None and not separator)
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            return None
    except ValueError:
        return None

    return {"http": proxy_url, "https": proxy_url}


def _proxy_protocol_candidates(proxy_string: str) -> list[str]:
    proxy_string = (proxy_string or "").strip().lower()
    if proxy_string.startswith("https://"):
        return ["https", "http", "socks5h"]
    if proxy_string.startswith(("socks5://", "socks5h://")):
        return ["socks5h", "http"]
    return ["http", "socks5h"]


def _proxy_for_protocol(proxy_string: str, protocol: str) -> dict | None:
    source = (proxy_string or "").strip()
    if "://" in source:
        source = f"{protocol}://{source.split('://', 1)[1]}"
    return parse_proxy(source, protocol=protocol)


_PROXY_CHECK_MESSAGES = {
    "proxy_format": "Неверный формат прокси",
    "proxy_auth": "Прокси не принял логин или пароль. Проверьте данные прокси.",
    "proxy_connect": "Прокси не смог подключиться к FunPay",
    "proxy_tls": "Не удалось установить защищённое соединение через прокси.",
    "proxy_timeout": "FunPay не ответил вовремя через подключённый прокси.",
    "funpay_blocked": "FunPay ограничил доступ через этот прокси.",
    "funpay_unavailable": "FunPay временно недоступен. Повторите проверку позже.",
    "funpay_auth": "Golden Key недействителен или устарел. Обновите ключ аккаунта.",
    "funpay_response": "FunPay открылся, но не удалось подтвердить профиль аккаунта.",
}


@dataclass(frozen=True)
class _ProxyCheckFailure:
    code: str
    transient: bool = False
    protocol: str | None = None
    working_proxy: str | None = None
    http_status: int | None = None
    proxy_status: int | None = None

    @property
    def priority(self) -> tuple[bool, bool, bool, bool, bool]:
        return (
            self.http_status is not None,
            self.code == "proxy_auth",
            self.proxy_status is not None,
            self.code == "proxy_timeout",
            self.code != "proxy_connect",
        )

    def result(self, original_proxy: str) -> dict:
        logger.info(
            "FunPay proxy check failed: code=%s status=%s proxy_status=%s",
            self.code, self.http_status, self.proxy_status,
        )
        return {
            "success": False,
            "error": _PROXY_CHECK_MESSAGES[self.code],
            "error_code": self.code,
            "transport_ok": self.http_status is not None,
            "working_proxy": self.working_proxy or original_proxy,
            "protocol": self.protocol,
            "username": None,
            "funpay_id": None,
            "balance": None,
            "ping_ms": None,
            "ip": None,
            "http_status": self.http_status,
            "proxy_status": self.proxy_status,
            "transient": self.transient,
        }


def _proxy_request_failure(error: requests.exceptions.RequestException) -> _ProxyCheckFailure:
    message = str(error).lower()
    tunnel_error = re.search(r"tunnel connection failed:\s*(\d{3})", message)
    if tunnel_error:
        status = int(tunnel_error[1])
        if status == 407:
            return _ProxyCheckFailure("proxy_auth", proxy_status=status)
        return _ProxyCheckFailure("proxy_connect", proxy_status=status, transient=status >= 500)
    if any(marker in message for marker in (
        "authentication failed", "authentication rejected", "authentication required",
        "username/password authentication", "no acceptable authentication methods",
        "authentication methods were rejected",
    )):
        return _ProxyCheckFailure("proxy_auth")
    if isinstance(error, requests.exceptions.SSLError):
        return _ProxyCheckFailure("proxy_tls")
    if isinstance(error, requests.exceptions.Timeout) or "read timed out" in message:
        return _ProxyCheckFailure("proxy_timeout", transient=True)
    if isinstance(error, (requests.exceptions.InvalidProxyURL, requests.exceptions.InvalidURL)):
        return _ProxyCheckFailure("proxy_format")
    return _ProxyCheckFailure("proxy_connect", transient=True)


def _is_funpay_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname in {"funpay.com", "www.funpay.com"}
            and parsed.port in {None, 443}
            and parsed.username is None
        )
    except ValueError:
        return False


def _resolve_funpay_url(base: str, target: str) -> str | None:
    try:
        url = urljoin(base, target)
    except ValueError:
        return None
    return url if _is_funpay_url(url) else None


def _request_timeout(deadline: float, limit: float) -> Timeout | None:
    budget = min(deadline - time.monotonic(), limit)
    if budget <= 0:
        return None
    return Timeout(total=budget, connect=min(budget, 5.0), read=budget)


def _funpay_profile(html: str) -> tuple[str | None, int | None, bool]:
    soup = BeautifulSoup(html, "html.parser")
    username = soup.select_one("div.user-link-name")
    name = username.get_text(strip=True) if username else None
    profile = soup.select_one("a.user-link-dropdown[href]")
    profile_id = None
    app_id = None
    if profile:
        profile_url = _resolve_funpay_url("https://funpay.com/", profile["href"])
        if profile_url:
            match = re.fullmatch(r"/(?:[a-z]{2}/)?users/([1-9]\d*)/?", urlsplit(profile_url).path)
            if match:
                profile_id = int(match[1])
    body = soup.select_one("body[data-app-data]")
    if body:
        try:
            app_data = json.loads(body["data-app-data"])
            raw_id = app_data.get("userId") if isinstance(app_data, dict) else None
            if re.fullmatch(r"[1-9]\d*", str(raw_id)):
                app_id = int(raw_id)
        except (ValueError, TypeError):
            pass
    if profile_id and app_id and profile_id != app_id:
        return None, None, False
    login_page = not name and bool(soup.select_one('a[href*="/account/login"], form[action*="/account/login"]'))
    return name, profile_id or app_id, login_page


def try_connect_with_proxy(
    golden_key: str,
    proxy_string: str,
    timeout: int = 20,
    *,
    attempts: int = 3,
    ip_timeout: int = 10,
) -> dict:
    proxy_string = (proxy_string or "").strip()
    if not proxy_string.isascii() or not parse_proxy(proxy_string):
        return _ProxyCheckFailure("proxy_format").result(proxy_string)
    # A request header cannot carry other letters, and a real key has none.
    if not re.fullmatch(r"[!-~]+", golden_key or ""):
        return _ProxyCheckFailure("funpay_auth").result(proxy_string)

    headers = {
        "cookie": f"golden_key={golden_key}",
        "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    deadline = time.monotonic() + max(0.0, float(timeout))
    candidates = _proxy_protocol_candidates(proxy_string)
    failures: list[_ProxyCheckFailure] = []

    for attempt in range(max(1, attempts)):
        retry_candidates = []
        for protocol in candidates:
            if time.monotonic() >= deadline:
                break
            proxy = _proxy_for_protocol(proxy_string, protocol)
            if proxy is None:
                continue

            url = "https://funpay.com/"
            candidate_deadline = min(deadline, time.monotonic() + 8.0)
            try:
                for redirect_count in range(4):
                    request_timeout = _request_timeout(candidate_deadline, 8.0)
                    if request_timeout is None:
                        failure = _ProxyCheckFailure("proxy_timeout", transient=True)
                        break
                    response = requests.get(
                        url, headers=headers, proxies=proxy, timeout=request_timeout,
                        allow_redirects=False,
                    )
                    if time.monotonic() >= candidate_deadline:
                        failure = _ProxyCheckFailure("proxy_timeout", transient=True)
                        break
                    status = response.status_code
                    if status == 407:
                        failure = _ProxyCheckFailure("proxy_auth", proxy_status=status)
                        break
                    reached = {
                        "protocol": protocol, "working_proxy": proxy["https"], "http_status": status,
                    }
                    if not _is_funpay_url(response.url):
                        failure = _ProxyCheckFailure("funpay_response", **reached)
                        break
                    if status in {301, 302, 303, 307, 308}:
                        redirect_url = _resolve_funpay_url(response.url, response.headers.get("Location", ""))
                        if redirect_count == 3 or not redirect_url or redirect_url == response.url:
                            failure = _ProxyCheckFailure("funpay_response", **reached)
                            break
                        url = redirect_url
                        if urlsplit(url).path.rstrip("/").endswith("/account/login"):
                            return _ProxyCheckFailure("funpay_auth", **reached).result(proxy_string)
                        continue
                    if status == 401 or urlsplit(response.url).path.rstrip("/").endswith("/account/login"):
                        return _ProxyCheckFailure("funpay_auth", **reached).result(proxy_string)
                    if status in {403, 429}:
                        failure = _ProxyCheckFailure("funpay_blocked", **reached)
                        break
                    if status != 200:
                        failure = _ProxyCheckFailure("funpay_unavailable", transient=status >= 500, **reached)
                        break

                    name, funpay_id, login_page = _funpay_profile(response.text)
                    if login_page:
                        return _ProxyCheckFailure("funpay_auth", **reached).result(proxy_string)
                    if not name or not funpay_id:
                        failure = _ProxyCheckFailure("funpay_response", **reached)
                        break

                    real_ip = None
                    request_timeout = _request_timeout(deadline, min(float(ip_timeout), 2.0))
                    if request_timeout is not None:
                        try:
                            ip_response = requests.get(
                                "https://api.ipify.org/", proxies=proxy, timeout=request_timeout,
                                allow_redirects=False,
                            )
                            if ip_response.status_code == 200:
                                real_ip = ip_response.text.strip()
                        except requests.exceptions.RequestException:
                            pass

                    logger.info("FunPay proxy check succeeded: protocol=%s", protocol)
                    return {
                        "success": True,
                        "transport_ok": True,
                        "working_proxy": proxy["https"],
                        "protocol": protocol,
                        "username": name,
                        "funpay_id": funpay_id,
                        "balance": None,
                        "ping_ms": int(response.elapsed.total_seconds() * 1000),
                        "ip": real_ip,
                        "http_status": status,
                        "error": None,
                        "error_code": None,
                        "transient": False,
                    }
            except requests.exceptions.RequestException as error:
                failure = _proxy_request_failure(error)

            failures.append(failure)
            if failure.transient:
                retry_candidates.append(protocol)

        if not retry_candidates or attempt + 1 >= attempts or time.monotonic() >= deadline:
            break
        time.sleep(min(attempt + 1, 2, max(0.0, deadline - time.monotonic())))
        candidates = retry_candidates

    result = max(
        failures, key=lambda failure: failure.priority,
        default=_ProxyCheckFailure("proxy_timeout", transient=True),
    )
    return result.result(proxy_string)


def commission_coefficient_from_calc(data: Any, base: float = 1000.0) -> float | None:
    if not isinstance(data, dict) or data.get("error"):
        return None
    prices: list[float] = []
    for method in data.get("methods") or []:
        if not isinstance(method, dict):
            continue
        unit = str(method.get("unit") or "").strip()
        if unit and unit not in {"₽", "руб", "RUB", "руб."}:
            continue
        raw = str(method.get("price") or "").replace("\u00a0", "").replace(" ", "").replace(",", ".")
        try:
            value = float(raw)
        except ValueError:
            continue
        if value > 0:
            prices.append(value)
    if not prices:
        return None
    coefficient = min(prices) / float(base)
    return coefficient if 1.0 <= coefficient < 3.0 else None


def _fill_empty_form_fields(editor_form, fields: dict, overrides: dict[str, str] | None) -> None:
    for name, value in (overrides or {}).items():
        element = editor_form.find(attrs={"name": name})
        if element is None or str(fields.get(name) or "").strip():
            continue
        if element.name == "select":
            wanted = str(value).strip().casefold()
            option = next(
                (
                    opt for opt in element.find_all("option")
                    if (opt.get("value") or "").strip().casefold() == wanted
                    or opt.get_text(strip=True).casefold() == wanted
                ),
                None,
            )
            if option is None:
                continue
            fields[name] = option.get("value") or option.get_text(strip=True)
        else:
            fields[name] = str(value)
