from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class AccountLoop:
    name: str
    run: Callable[..., Any]
    # Две копии не должны работать над одним заказом.
    wait_on_stop: bool = False


@dataclass(frozen=True)
class PluginMigration:
    version: int
    name: str
    up: Callable[[Any], None]


@dataclass(frozen=True)
class Knowledge:
    key: str
    label: str
    build: Callable[[int], str | None]
    lot_column: Any = None
    buyer_orders: Callable[[Any, int, str, int], list[str]] | None = None
    check_message: Callable[[int, Any, str, str, int | None], str | None] | None = None


@dataclass(frozen=True)
class NewOrder:
    bot: Any
    account_id: int
    user_id: int
    fp_account: Any
    event: Any
    chat_id: Any
    seller_amount: float
    quantity: int
    lot_id: int | None
    lot_id_verified: bool
    session: Any


@dataclass(frozen=True)
class RefundedOrder:
    bot: Any
    account_id: int
    user_id: int
    fp_account: Any
    event: Any
    chat_id: Any
    date_str: str
    time_str: str
    session: Any
    quiet: bool  # первая синхронизация: возврат считаем, но не уведомляем

    @property
    def order_id(self) -> str:
        return str(self.event.order_id)


@dataclass(frozen=True)
class Review:
    bot: Any
    account_id: int
    user_id: int
    fp_account: Any
    event: Any
    stars: int | None
    chat_id: Any


@dataclass(frozen=True)
class AssistantChat:
    enabled: bool
    answers: bool
    quiet: bool


@dataclass(frozen=True)
class Assistant:
    chat: Callable[[Any, int], AssistantChat | None]
    answer: Callable[..., Any]
    staff_joined: Callable[..., Any]
    seller_wrote: Callable[[int, Any, str | None], Any]
    wants_review: Callable[[int, int, int | None], bool]
    review_reply: Callable[..., tuple[str, float | None] | None]
    review_delay: Callable[[int, int], float]
    review_sent: Callable[..., bool]
    review_failed: Callable[..., Any]


@dataclass(frozen=True)
class PluginSpec:
    icon: str
    menu_callback: str
    callback_prefix: str
    router: Callable[[], Any]
    order: int = 100
    settings_model: Any = None

    tables: tuple[str, ...] = ()
    migrations: tuple[PluginMigration, ...] = ()

    resolve_lot: Callable[[Any, int, str | None], int | None] | None = None
    runs_in_background: Callable[[Any, int, int], bool] | None = None
    on_new_order: Callable[[NewOrder], bool] | None = None
    after_new_order: Callable[..., Any] | None = None

    on_priority_message: Callable[..., bool] | None = None
    on_message: Callable[..., bool] | None = None
    assistant: Assistant | None = None

    on_refund: Callable[[RefundedOrder], bool | None] | None = None
    on_review: Callable[[Review], Any] | None = None

    account_loops: tuple[AccountLoop, ...] = ()
    runtimes: tuple[Callable[[Any], Any], ...] = ()
    notification_allowed: Callable[[Any, int, str], bool | None] | None = None

    instructions: Mapping[str, str] = field(default_factory=dict)
    funpay_text_states: Callable[[], tuple[Any, ...]] | None = None
    page_jump: bool = False
    catalogs: Mapping[str, str] = field(default_factory=dict)

    knowledge: tuple[Knowledge, ...] = ()
    blacklists: tuple[Any, ...] = ()

    lot_tables: Mapping[str, str] = field(default_factory=dict)
    lot_switch_tables: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    hidden_lots: Callable[[Any, int], set[int]] | None = None
    on_lots_switched: Callable[[Any, int, list[int], bool], None] | None = None

    delivery_evidence: tuple[tuple[str, str, str], ...] = ()
    unfinished_orders: Callable[[int, list[str], datetime | None], Awaitable[set[str]]] | None = None
