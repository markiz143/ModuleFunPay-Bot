# Адаптировано из FunPayAPI (https://github.com/LIMBODS/FunPayAPI) и FunPayCardinal.

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from bs4 import BeautifulSoup
from lxml import html as lxml_html
from funpay_api.account import RUNNER_MAX_CHAT_NODES, strip_invisible_suffix
from funpay_api.staff import kind_from_html, known_kind as known_staff_kind

if TYPE_CHECKING:
    from funpay_api.account import Account

logger = logging.getLogger("FunPayAPI.runner")


@dataclass
class ChatShortcut:
    id: int
    name: str
    last_message_text: str
    node_msg_id: int
    unread: bool


@dataclass
class NewMessageEvent:
    chat_id: int
    chat_name: str
    message_id: int
    author_id: int
    text: str
    image_link: str | None = None
    image_name: str | None = None
    by_bot: bool = False
    staff: str | None = None


@dataclass
class NewOrderEvent:
    order_id: str
    buyer: str
    lot_name: str
    price: float
    status: str
    amount: int = 1
    lot_id: int | None = None


@dataclass
class OrderStatusChangedEvent:
    order_id: str
    buyer: str
    lot_name: str
    price: float
    old_status: str
    new_status: str


@dataclass
class NewFeedbackEvent:
    chat_id: int
    order_id: str
    buyer: str


BOT_CHARACTER = "\u2064"

_FEEDBACK_PATTERN = re.compile(
    r"(?:Покупатель|The buyer) ([a-zA-Z0-9_]+) (?:написал отзыв к заказу|has given feedback to the order) #([A-Z0-9]+)\."
)


class Runner:
    def __init__(self, account: Account, poll_delay: float = 6.0):
        self.account = account
        self.poll_delay = poll_delay

        self._last_msg_tag: str = self._random_tag()
        self._last_order_tag: str = self._random_tag()
        self._first_request: bool = True

        self._manual_action_callback = None

        self._chat_last_msg: dict[int, int] = {}
        self._saved_orders: dict[str, str] | None = None
        self._bot_message_ids: dict[int, list[int]] = {}
        self.answered_messages: set[int] = set()
        self._cleanup_counter: int = 0
        self._CLEANUP_THRESHOLD: int = 1000
        self.account._bot_message_callback = self.mark_as_bot_message

    def set_manual_action_callback(self, callback):
        self._manual_action_callback = callback

    @staticmethod
    def _random_tag() -> str:
        import random
        import string
        return "".join(random.choices(string.ascii_lowercase + string.digits, k=10))

    def restore_state(self, last_msg_tag: str | None, last_order_tag: str | None,
                      known_order_ids: list[str] | None, chat_last_msg: dict[int, int] | None = None):
        if last_msg_tag:
            self._last_msg_tag = last_msg_tag
        if last_order_tag:
            self._last_order_tag = last_order_tag
        if known_order_ids:
            if isinstance(known_order_ids, dict):
                self._saved_orders = known_order_ids
            else:
                self._saved_orders = {oid: "unknown" for oid in known_order_ids}
        if chat_last_msg:
            self._chat_last_msg = chat_last_msg
            self._first_request = False

    def get_state(self) -> dict:
        return {
            "last_msg_tag": self._last_msg_tag,
            "last_order_tag": self._last_order_tag,
            "known_order_ids": self._saved_orders if self._saved_orders else {},
            "chat_last_msg": self._chat_last_msg,
        }

    def mark_as_bot_message(self, chat_id: int, message_id: int):
        try:
            chat_id = int(chat_id)
            message_id = int(message_id)
        except (TypeError, ValueError):
            return
        if chat_id not in self._bot_message_ids:
            self._bot_message_ids[chat_id] = []
        if message_id not in self._bot_message_ids[chat_id]:
            self._bot_message_ids[chat_id].append(message_id)

    def poll(self) -> list:
        try:
            data = self.account.get_runner_updates(
                last_msg_event_tag=self._last_msg_tag,
                last_order_event_tag=self._last_order_tag,
            )
        except Exception as e:
            logger.error(f"Ошибка опроса runner: {e}")
            raise

        events = []
        self.answered_messages = set()
        objects = data.get("objects", [])

        for obj in sorted(objects, key=lambda x: x.get("type") == "orders_counters", reverse=True):
            obj_type = obj.get("type")
            if obj_type == "orders_counters":
                events.extend(self._parse_order_updates(obj))
            elif obj_type == "chat_bookmarks":
                events.extend(self._parse_chat_updates(obj))

        if self._first_request:
            self._first_request = False
            return []

        return events

    def _parse_chat_updates(self, obj: dict) -> list[NewMessageEvent]:
        events = []
        self._last_msg_tag = obj.get("tag", self._last_msg_tag)

        data = obj.get("data")
        if not data or not data.get("html"):
            return events

        if not data["html"].strip():
            return events
        parser = lxml_html.fragment_fromstring(data["html"], create_parent="div")
        chats = (
            node for node in parser.iter("a")
            if "contact-item" in (node.get("class") or "").split()
        )

        changed_chat_ids = []

        for chat in chats:
            try:
                chat_id = int(chat.get("data-id"))
                node_msg_id = int(chat.get("data-node-msg", 0))

                prev_msg_id = self._chat_last_msg.get(chat_id, -1)

                if node_msg_id <= prev_msg_id:
                    continue

                saved_prev = prev_msg_id
                self._chat_last_msg[chat_id] = node_msg_id

                if self._first_request:
                    continue

                name_el = next((
                    node for node in chat.iter("div")
                    if "media-user-name" in (node.get("class") or "").split()
                ), None)
                chat_name = "".join(name_el.itertext()).strip() if name_el is not None else ""
                changed_chat_ids.append((chat_id, chat_name, saved_prev))

            except Exception as e:
                logger.debug(f"Ошибка парсинга чата: {e}")

        BATCH_SIZE = RUNNER_MAX_CHAT_NODES

        for batch_start in range(0, len(changed_chat_ids), BATCH_SIZE):
            batch = changed_chat_ids[batch_start:batch_start + BATCH_SIZE]
            batch_chat_ids = [chat_id for chat_id, _, _ in batch]

            try:
                runner_response = self.account.get_runner_updates(
                    last_msg_event_tag=self._last_msg_tag,
                    last_order_event_tag=self._last_order_tag,
                    chat_ids=batch_chat_ids,
                )

                chat_histories = {}
                for obj in runner_response.get("objects", []):
                    if obj.get("type") == "chat_node":
                        node_data = obj.get("data", {})
                        node_info = node_data.get("node", {})
                        node_id = node_info.get("id")
                        if node_id:
                            chat_histories[int(node_id)] = node_data.get("messages", [])

                for chat_id, chat_name, saved_prev in batch:
                    messages = chat_histories.get(chat_id, [])
                    if not messages:
                        continue

                    # В новом чате берём только последнее сообщение.
                    is_new_chat = saved_prev < 0
                    if is_new_chat:
                        messages = [messages[-1]] if messages else []

                    for msg in messages:
                        msg_id = msg.get("id", 0)
                        if not is_new_chat and msg_id <= saved_prev:
                            continue

                        author_id = msg.get("author", 0)

                        msg_html = msg.get("html", "")
                        text = ""
                        image_link = None
                        image_name = None
                        marked_as_bot = False
                        staff_kind = None

                        if msg_html:
                            msg_parser = BeautifulSoup(msg_html, "lxml")

                            image_tag = msg_parser.find("a", {"class": "chat-img-link"})
                            if image_tag:
                                image_link = image_tag.get("href")
                                if image_link and image_link.startswith("//"):
                                    image_link = "https:" + image_link
                                elif image_link and image_link.startswith("/"):
                                    image_link = "https://funpay.com" + image_link
                                img_el = image_tag.find("img")
                                if img_el:
                                    image_name = img_el.get("alt")

                            staff_kind = kind_from_html(msg_parser, author_id)

                            text_el = msg_parser.find("div", {"class": "chat-msg-text"})
                            text = text_el.text.strip() if text_el else ""
                            bot_marker = getattr(self.account, "_bot_character", BOT_CHARACTER)
                            marked_as_bot = bool(text and text.startswith(bot_marker))
                            if marked_as_bot:
                                text = text[len(bot_marker):]
                            text = strip_invisible_suffix(text)

                        if author_id == self.account.id:
                            is_bot_message = marked_as_bot or (
                                chat_id in self._bot_message_ids
                                and msg_id in self._bot_message_ids[chat_id]
                            )
                            if not is_bot_message:
                                self.answered_messages.update(
                                    earlier.message_id for earlier in events
                                    if isinstance(earlier, NewMessageEvent) and earlier.chat_id == chat_id
                                )
                            if not is_bot_message and self._manual_action_callback:
                                try:
                                    self._manual_action_callback(chat_id=chat_id, chat_name=chat_name)
                                except TypeError:
                                    try:
                                        self._manual_action_callback()
                                    except Exception:
                                        pass
                                except Exception as e:
                                    logger.debug(f"Ошибка в manual_action_callback: {e}")
                            continue

                        if chat_id in self._bot_message_ids and msg_id in self._bot_message_ids[chat_id]:
                            continue

                        if author_id == 0:
                            feedback_match = _FEEDBACK_PATTERN.search(text)
                            if feedback_match:
                                events.append(NewFeedbackEvent(
                                    chat_id=chat_id,
                                    order_id=feedback_match.group(2),
                                    buyer=feedback_match.group(1),
                                ))
                            continue

                        events.append(NewMessageEvent(
                            chat_id=chat_id,
                            chat_name=chat_name,
                            message_id=msg_id,
                            author_id=author_id,
                            text=text,
                            image_link=image_link,
                            image_name=image_name,
                            staff=staff_kind or known_staff_kind(author_id),
                        ))

                    if messages:
                        last_id = max(m.get("id", 0) for m in messages)
                        if last_id > self._chat_last_msg.get(chat_id, 0):
                            self._chat_last_msg[chat_id] = last_id

            except Exception as e:
                logger.error(f"Ошибка получения истории пакета чатов {batch_chat_ids}: {e}")

        for cid in list(self._bot_message_ids.keys()):
            cutoff = self._chat_last_msg.get(cid, 0)
            self._bot_message_ids[cid] = [
                mid for mid in self._bot_message_ids[cid] if mid > cutoff
            ]

        self._cleanup_counter += 1
        if len(self._bot_message_ids) > self._CLEANUP_THRESHOLD and self._cleanup_counter % 100 == 0:
            active_chats = set(self._chat_last_msg.keys())
            inactive_chats = [cid for cid in self._bot_message_ids.keys() if cid not in active_chats]
            for cid in inactive_chats:
                del self._bot_message_ids[cid]
            if inactive_chats:
                logger.debug(f"Очищено {len(inactive_chats)} неактивных чатов из памяти")

        return events

    def _parse_order_updates(self, obj: dict) -> list[NewOrderEvent | OrderStatusChangedEvent]:
        events = []
        order_tag = obj.get("tag", self._last_order_tag)

        def fetch_order_snapshot(*, protect_saved: bool) -> list[dict] | None:
            attempts = 3
            for attempt in range(attempts):
                try:
                    snapshot = self.account.get_sales(max_count=50)
                except Exception as exc:
                    logger.error(
                        "Ошибка получения заказов (попытка %s/%s): %s",
                        attempt + 1,
                        attempts,
                        exc,
                    )
                else:
                    saved_count = len(self._saved_orders or {})
                    expected_minimum = min(saved_count, 50)
                    suspicious = (
                        len(snapshot) > 50
                        or (
                            protect_saved
                            and expected_minimum > 0
                            and len(snapshot) < expected_minimum
                        )
                    )
                    if not suspicious:
                        return snapshot
                    logger.warning(
                        "FunPay вернул подозрительно неполный список заказов: "
                        "%s вместо как минимум %s (попытка %s/%s).",
                        len(snapshot),
                        expected_minimum,
                        attempt + 1,
                        attempts,
                    )

                if attempt + 1 < attempts:
                    time.sleep(0.25 * (2 ** attempt))

            logger.error(
                "Список заказов не обновлён после %s попыток; "
                "предыдущее состояние сохранено.",
                attempts,
            )
            return None

        if self._first_request:
            orders = fetch_order_snapshot(protect_saved=False)
            if orders is not None:
                self._saved_orders = {}
                for order in orders:
                    self._saved_orders[order["order_id"]] = order["status"]
                # Курсор сдвигаем только вместе с полученными данными, иначе событие потеряется.
                self._last_order_tag = order_tag
            return events

        orders = fetch_order_snapshot(protect_saved=True)
        if orders is None:
            logger.warning(
                "Order event cursor retained after failed sales snapshot; "
                "the counters update will be retried on the next poll."
            )
            return events

        if self._saved_orders is None:
            self._saved_orders = {}

        now_orders = {}
        for order in orders:
            oid = order["order_id"]
            status = order["status"]
            now_orders[oid] = status

            if oid not in self._saved_orders:
                events.append(NewOrderEvent(
                    order_id=oid,
                    buyer=order.get("buyer", ""),
                    lot_name=order.get("description", ""),
                    price=order.get("price", 0.0),
                    status=status,
                    amount=order.get("amount", 1),
                    lot_id=order.get("lot_id"),
                ))
                if status == "closed":
                    events.append(OrderStatusChangedEvent(
                        order_id=oid,
                        buyer=order.get("buyer", ""),
                        lot_name=order.get("description", ""),
                        price=order.get("price", 0.0),
                        old_status="paid",
                        new_status="closed",
                    ))
            elif self._saved_orders[oid] != status and self._saved_orders[oid] != "unknown":
                events.append(OrderStatusChangedEvent(
                    order_id=oid,
                    buyer=order.get("buyer", ""),
                    lot_name=order.get("description", ""),
                    price=order.get("price", 0.0),
                    old_status=self._saved_orders[oid],
                    new_status=status,
                ))

        self._saved_orders = now_orders
        # Курсор и список продаж меняются вместе.
        self._last_order_tag = order_tag
        return events
