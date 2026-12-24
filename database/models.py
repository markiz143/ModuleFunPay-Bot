from datetime import date, datetime
from enum import Enum as PyEnum
from typing import Optional

from sqlalchemy import (
    BigInteger, Boolean, Date, DateTime, Enum, Float, ForeignKey,
    Index, Integer, String, Text, UniqueConstraint, func, text as sql_text
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from database.default_messages import (
    DEFAULT_AUTO_REFUND_MESSAGE_TEMPLATE,
    DEFAULT_CONFIRMATION_CHAT_MESSAGE_TEMPLATE,
    DEFAULT_DELIVERY_TEMPLATE,
    DEFAULT_OFFLINE_MESSAGE_TEMPLATE,
    DEFAULT_REMINDER_TEMPLATE,
    DEFAULT_REVIEW_CHAT_MESSAGE_TEMPLATE,
    DEFAULT_REVIEW_RESPONSE_TEMPLATE,
    DEFAULT_VACATION_REPLY_TEXT,
    DEFAULT_WELCOME_MESSAGE_TEMPLATE,
)


class Base(DeclarativeBase):
    pass


class AccountStatus(PyEnum):
    ACTIVE = "active"
    WARNING = "warning"
    ERROR = "error"
    PAUSED = "paused"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    username: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    first_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    last_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    selected_account_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    commands_count: Mapped[int] = mapped_column(Integer, default=0)

    language: Mapped[str] = mapped_column(String(10), default="ru")
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/Moscow")
    last_activity_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    onboarding_started: Mapped[bool] = mapped_column(Boolean, default=False)
    onboarding_completed: Mapped[bool] = mapped_column(Boolean, default=False)
    show_instructions: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=sql_text("true"), nullable=False
    )
    onboarding_stage: Mapped[Optional[str]] = mapped_column(
        String(20),
        nullable=True,
        default="language",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now()
    )

    accounts: Mapped[list["FunPayAccount"]] = relationship(
        "FunPayAccount",
        back_populates="user",
        cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<User(id={self.id}, username={self.username})>"


class FunPayAccount(Base):
    __tablename__ = "funpay_accounts"
    __table_args__ = (Index("uq_funpay_accounts_funpay_user_id", "funpay_user_id", unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False
    )

    username: Mapped[str] = mapped_column(String(255), nullable=False)
    funpay_user_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, nullable=True, unique=True
    )

    golden_key_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    proxy_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    status: Mapped[AccountStatus] = mapped_column(
        Enum(AccountStatus, native_enum=False, length=20),
        default=AccountStatus.ACTIVE
    )
    status_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    last_checked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now()
    )

    user: Mapped["User"] = relationship("User", back_populates="accounts")
    settings: Mapped[Optional["AccountSettings"]] = relationship(
        "AccountSettings", back_populates="account", uselist=False, cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<FunPayAccount(id={self.id}, username={self.username}, status={self.status})>"

    @property
    def status_emoji(self) -> str:
        emoji_map = {
            AccountStatus.ACTIVE: "🟢",
            AccountStatus.WARNING: "🟡",
            AccountStatus.ERROR: "🔴",
            AccountStatus.PAUSED: "⚪",
        }
        return emoji_map.get(self.status, "❓")


class AccountSettings(Base):
    __tablename__ = "account_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE"), unique=True
    )

    auto_delivery_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    multi_delivery: Mapped[bool] = mapped_column(Boolean, default=False)
    quantity_delivery: Mapped[bool] = mapped_column(Boolean, default=True)
    deactivate_on_zero: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_delivery_template: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=DEFAULT_DELIVERY_TEMPLATE,
    )
    auto_delivery_template_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_delivery_delay: Mapped[int] = mapped_column(Integer, default=0)
    auto_delivery_delay_max: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    review_response_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    review_response_template: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=DEFAULT_REVIEW_RESPONSE_TEMPLATE,
    )
    review_response_delay: Mapped[int] = mapped_column(Integer, default=0)
    review_response_delay_max: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    welcome_message_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    welcome_message_template: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=DEFAULT_WELCOME_MESSAGE_TEMPLATE,
    )
    welcome_message_image_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    welcome_message_telegram_file_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    welcome_message_delay: Mapped[int] = mapped_column(Integer, default=0)
    welcome_message_delay_max: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    welcome_cooldown_hours: Mapped[int] = mapped_column(Integer, default=0)
    welcome_cooldown_hours_max: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    auto_responder_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_responder_delay: Mapped[int] = mapped_column(Integer, default=0)

    chat_commands_enabled: Mapped[bool] = mapped_column(Boolean, default=False)

    offline_message_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    offline_message_template: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=DEFAULT_OFFLINE_MESSAGE_TEMPLATE,
    )
    offline_message_image_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    offline_message_telegram_file_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    offline_time_start: Mapped[str] = mapped_column(String(5), default="23:00")
    offline_time_end: Mapped[str] = mapped_column(String(5), default="08:00")
    offline_delay: Mapped[int] = mapped_column(Integer, default=0)
    offline_delay_max: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    offline_exclusive_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    offline_cooldown_hours: Mapped[int] = mapped_column(Integer, default=0)
    offline_cooldown_hours_max: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    review_chat_message_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    review_chat_message_template: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=DEFAULT_REVIEW_CHAT_MESSAGE_TEMPLATE,
    )
    review_chat_message_image_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    review_chat_message_telegram_file_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    review_chat_message_delay: Mapped[int] = mapped_column(Integer, default=0)
    review_chat_message_delay_max: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    confirmation_chat_message_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    confirmation_chat_message_template: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=DEFAULT_CONFIRMATION_CHAT_MESSAGE_TEMPLATE,
    )
    confirmation_chat_message_image_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    confirmation_chat_message_telegram_file_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    confirmation_chat_message_delay: Mapped[int] = mapped_column(Integer, default=0)
    confirmation_chat_message_delay_max: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    auto_raise_enabled: Mapped[bool] = mapped_column(Boolean, default=False)

    auto_withdrawal_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    withdrawal_method: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    withdrawal_card_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    withdrawal_sbp_bank: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    withdrawal_sbp_phone_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    withdrawal_usdt_address_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    withdrawal_min_amount: Mapped[int] = mapped_column(Integer, default=500)
    withdrawal_schedule: Mapped[str] = mapped_column(String(20), default="on_amount")
    withdrawal_schedule_time: Mapped[Optional[str]] = mapped_column(String(5), nullable=True)
    withdrawal_schedule_day: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    withdrawal_reserve: Mapped[int] = mapped_column(Integer, default=100)

    balance_notification_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    balance_threshold: Mapped[int] = mapped_column(Integer, default=1000)

    notify_new_order: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_new_message: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_order_confirmed: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_item_delivered: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_review: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_refund: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_low_stock_warning: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_low_stock: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_account_down: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_account_restored: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_proxy_down: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_proxy_restored: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_lot_raised: Mapped[bool] = mapped_column(Boolean, default=False)
    notify_daily_report: Mapped[bool] = mapped_column(Boolean, default=False)
    notify_auto_withdrawal: Mapped[bool] = mapped_column(Boolean, default=True)

    dnd_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    dnd_start: Mapped[str] = mapped_column(String(5), default="23:00")
    dnd_end: Mapped[str] = mapped_column(String(5), default="08:00")
    timezone_offset: Mapped[float] = mapped_column(Float, default=3.0)
    timezone_name: Mapped[str] = mapped_column(
        String(64),
        default="Europe/Moscow",
    )
    notification_format: Mapped[str] = mapped_column(String(10), default="detailed")
    daily_report_time: Mapped[str] = mapped_column(String(5), default="23:00")

    report_include_orders: Mapped[bool] = mapped_column(Boolean, default=True)
    report_include_finances: Mapped[bool] = mapped_column(Boolean, default=True)
    report_include_automation: Mapped[bool] = mapped_column(Boolean, default=True)
    report_include_communication: Mapped[bool] = mapped_column(Boolean, default=True)
    report_include_reviews: Mapped[bool] = mapped_column(Boolean, default=True)
    report_include_items: Mapped[bool] = mapped_column(Boolean, default=True)
    report_include_balance: Mapped[bool] = mapped_column(Boolean, default=True)
    report_include_top_lots: Mapped[bool] = mapped_column(Boolean, default=True)

    status_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    status_text: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    status_set_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    status_quick_list: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status_in_welcome: Mapped[bool] = mapped_column(Boolean, default=False)
    status_command: Mapped[str] = mapped_column(String(64), default="!status")
    status_schedule_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    status_schedule_start: Mapped[str] = mapped_column(String(5), default="09:00")
    status_schedule_end: Mapped[str] = mapped_column(String(5), default="18:00")
    status_schedule_inside_text: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    status_schedule_outside_text: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)

    reminder_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    reminder_delay: Mapped[int] = mapped_column(Integer, default=0)
    reminder_template: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=DEFAULT_REMINDER_TEMPLATE,
    )
    reminder_manual_min_age: Mapped[int] = mapped_column(Integer, default=5)
    notify_reminder_sent: Mapped[bool] = mapped_column(Boolean, default=True)

    auto_refund_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_refund_stars_threshold: Mapped[int] = mapped_column(Integer, default=2)
    auto_refund_delay: Mapped[int] = mapped_column(Integer, default=0)
    auto_refund_delay_max: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    auto_refund_max_amount: Mapped[float] = mapped_column(Float, default=0.0)
    auto_refund_delete_review: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_refund_message_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_refund_message_template: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=DEFAULT_AUTO_REFUND_MESSAGE_TEMPLATE,
    )
    auto_refund_message_image_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    auto_refund_message_telegram_file_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    notify_auto_refund: Mapped[bool] = mapped_column(Boolean, default=True)

    vacation_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    vacation_deactivate_lots: Mapped[bool] = mapped_column(Boolean, default=True)
    vacation_reply_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    vacation_reply_text: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=DEFAULT_VACATION_REPLY_TEXT,
    )
    vacation_reply_cooldown: Mapped[int] = mapped_column(Integer, default=24)
    vacation_reply_cooldown_max: Mapped[Optional[int]] = mapped_column(
        Integer,
        nullable=True,
    )
    vacation_mute_notifications: Mapped[bool] = mapped_column(Boolean, default=True)
    vacation_pause_automations: Mapped[bool] = mapped_column(Boolean, default=True)
    vacation_saved_lots: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    vacation_saved_automations: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    vacation_started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    vacation_accumulate_messages: Mapped[bool] = mapped_column(Boolean, default=True)
    vacation_accumulated_messages: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    vacation_accumulated_overflow_count: Mapped[int] = mapped_column(Integer, default=0)

    enable_auto_delivery: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, default=False)
    enable_auto_responder: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, default=False)
    enable_chat_commands: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, default=False)
    enable_offline_messages: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, default=False)
    enable_review_responses: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, default=False)
    enable_welcome_message: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, default=False)
    status_auto_show: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, default=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    account: Mapped["FunPayAccount"] = relationship("FunPayAccount", back_populates="settings")

    def __repr__(self) -> str:
        return f"<AccountSettings(account_id={self.account_id})>"


class SettingsImportBackup(Base):
    __tablename__ = "settings_import_backups"
    __table_args__ = (
        Index(
            "ix_settings_import_backups_account_created",
            "account_id",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("funpay_accounts.id", ondelete="CASCADE"),
        nullable=False,
    )
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        default="Перед импортом настроек",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class AutoDeliveryProduct(Base):
    __tablename__ = "auto_delivery_products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    lot_id: Mapped[int] = mapped_column(Integer, nullable=False)
    lot_name: Mapped[str] = mapped_column(String(500), nullable=False)
    content_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    is_delivered: Mapped[bool] = mapped_column(Boolean, default=False)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_to: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    order_id: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index(
            "uq_auto_delivery_product_available_content",
            "account_id",
            "lot_id",
            "content_hash",
            unique=True,
            postgresql_where=sql_text(
                "content_hash IS NOT NULL AND is_delivered = false"
            ),
            sqlite_where=sql_text(
                "content_hash IS NOT NULL AND is_delivered = 0"
            ),
        ),
    )

    def __repr__(self) -> str:
        return f"<AutoDeliveryProduct(id={self.id}, lot_id={self.lot_id})>"


class AutoDeliveryLotConfig(Base):
    __tablename__ = "auto_delivery_lot_configs"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "lot_id",
            name="uq_auto_delivery_lot_account_lot",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    lot_id: Mapped[int] = mapped_column(Integer, nullable=False)
    lot_name: Mapped[str] = mapped_column(String(500), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    multi_delivery: Mapped[bool] = mapped_column(Boolean, default=False)
    quantity_delivery: Mapped[bool] = mapped_column(Boolean, default=True)
    deactivate_on_zero: Mapped[bool] = mapped_column(Boolean, default=True)
    delivery_template: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    delivery_template_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    post_delivery_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    post_delivery_message_enabled: Mapped[bool] = mapped_column(Boolean, default=False)

    low_stock_warning_sent: Mapped[bool] = mapped_column(Boolean, default=False)

    def __repr__(self) -> str:
        return f"<AutoDeliveryLotConfig(lot_id={self.lot_id}, enabled={self.enabled})>"


class ReviewResponseTemplate(Base):
    __tablename__ = "review_response_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    stars: Mapped[int] = mapped_column(Integer, nullable=False)
    template_text: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return f"<ReviewResponseTemplate(stars={self.stars})>"


class ReviewChatMessageTemplate(Base):
    __tablename__ = "review_chat_message_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    stars: Mapped[int] = mapped_column(Integer, nullable=False)
    template_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    image_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    telegram_file_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return f"<ReviewChatMessageTemplate(stars={self.stars})>"


class AutoResponderRule(Base):
    __tablename__ = "auto_responder_rules"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "keywords",
            name="uq_auto_responder_account_keywords",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    keywords: Mapped[str] = mapped_column(Text, nullable=False)
    response_text: Mapped[str] = mapped_column(Text, nullable=False)
    image_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    telegram_file_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    response_delay: Mapped[int] = mapped_column(Integer, default=0)
    response_delay_max: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return f"<AutoResponderRule(id={self.id}, keywords={self.keywords[:30]})>"


class ChatCommand(Base):
    __tablename__ = "chat_commands"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "command",
            name="uq_chat_command_account_command",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    command: Mapped[str] = mapped_column(String(100), nullable=False)
    response_text: Mapped[str] = mapped_column(Text, nullable=False)
    image_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    telegram_file_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_on_use: Mapped[bool] = mapped_column(Boolean, default=False)
    notify_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    response_delay: Mapped[int] = mapped_column(Integer, default=0)
    response_delay_max: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return f"<ChatCommand(command={self.command})>"


class MessageTemplate(Base):
    __tablename__ = "message_templates"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "name",
            name="uq_message_template_account_name",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return f"<MessageTemplate(name={self.name})>"


class AutoRaiseLotConfig(Base):
    __tablename__ = "auto_raise_lot_configs"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "lot_id",
            name="uq_auto_raise_lot_account_lot",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    lot_id: Mapped[int] = mapped_column(Integer, nullable=False)
    lot_name: Mapped[str] = mapped_column(String(500), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)

    def __repr__(self) -> str:
        return f"<AutoRaiseLotConfig(lot_id={self.lot_id}, enabled={self.enabled})>"


class AutoRaiseCategoryState(Base):
    __tablename__ = "auto_raise_category_states"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "category_key",
            name="uq_auto_raise_category_account_key",
        ),
        Index(
            "ix_auto_raise_category_account_due",
            "account_id",
            "next_attempt_at",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE"), nullable=False
    )
    category_key: Mapped[str] = mapped_column(String(64), nullable=False)
    game_id: Mapped[int] = mapped_column(Integer, nullable=False)
    subcategory_ids: Mapped[str] = mapped_column(Text, nullable=False)
    category_name: Mapped[str] = mapped_column(String(500), nullable=False)
    lots_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_attempt_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_raise_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_result: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    last_wait_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    def __repr__(self) -> str:
        return (
            f"<AutoRaiseCategoryState(account_id={self.account_id}, "
            f"category={self.category_name})>"
        )


class DeliveryLog(Base):
    __tablename__ = "delivery_logs"
    __table_args__ = (
        Index(
            "uq_delivery_logs_account_order",
            "account_id",
            "order_id",
            unique=True,
            postgresql_where=sql_text("order_id IS NOT NULL"),
            sqlite_where=sql_text("order_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    lot_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    order_id: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    lot_name: Mapped[str] = mapped_column(String(500), nullable=False)
    buyer: Mapped[str] = mapped_column(String(255), nullable=False)
    amount: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    items_count: Mapped[int] = mapped_column(Integer, default=0)
    items_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="success")
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return f"<DeliveryLog(lot={self.lot_name}, buyer={self.buyer})>"


class RaiseLog(Base):
    __tablename__ = "raise_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    category_name: Mapped[str] = mapped_column(String(500), nullable=True)
    lots_raised: Mapped[int] = mapped_column(Integer, default=0)
    lots_skipped: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return f"<RaiseLog(category={self.category_name}, raised={self.lots_raised})>"


class WithdrawalLog(Base):
    __tablename__ = "withdrawal_logs"
    __table_args__ = (
        Index(
            "uq_withdrawal_logs_operation_key",
            "operation_key",
            unique=True,
            postgresql_where=sql_text("operation_key IS NOT NULL"),
            sqlite_where=sql_text("operation_key IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    method: Mapped[str] = mapped_column(String(20), nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    commission: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(20), default="completed")
    operation_key: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    withdrawal_id: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return f"<WithdrawalLog(method={self.method}, amount={self.amount})>"


class ReviewLog(Base):
    __tablename__ = "review_logs"
    __table_args__ = (
        Index(
            "uq_review_logs_account_order",
            "account_id",
            "order_id",
            unique=True,
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    order_id: Mapped[str] = mapped_column(String(50), nullable=False)
    buyer: Mapped[str] = mapped_column(String(255), nullable=False)
    stars: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="success")
    response_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    replied_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    by_ai: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    ai_cost_usd: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    review_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    lot_name: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    amount_text: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    order_date: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)

    def __repr__(self) -> str:
        return f"<ReviewLog(order={self.order_id}, buyer={self.buyer}, stars={self.stars})>"


class AutoRefundLog(Base):
    __tablename__ = "auto_refund_logs"
    __table_args__ = (
        Index(
            "uq_auto_refund_logs_success_account_order",
            "account_id",
            "order_id",
            unique=True,
            postgresql_where=sql_text("refund_status = 'success'"),
            sqlite_where=sql_text("refund_status = 'success'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    order_id: Mapped[str] = mapped_column(String(50), nullable=False)
    buyer: Mapped[str] = mapped_column(String(255), nullable=False)
    stars: Mapped[int] = mapped_column(Integer, nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    lot_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    lot_name: Mapped[str] = mapped_column(String(500), nullable=False)
    refund_status: Mapped[str] = mapped_column(String(20), nullable=False)
    review_deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    message_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return f"<AutoRefundLog(order={self.order_id}, buyer={self.buyer}, stars={self.stars})>"


class PendingAutoRefund(Base):
    __tablename__ = "pending_auto_refunds"
    __table_args__ = (
        Index(
            "uq_pending_auto_refunds_active_account_order",
            "account_id",
            "order_id",
            unique=True,
            postgresql_where=sql_text("status = 'pending'"),
            sqlite_where=sql_text("status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    order_id: Mapped[str] = mapped_column(String(50), nullable=False)
    buyer: Mapped[str] = mapped_column(String(255), nullable=False)
    stars: Mapped[int] = mapped_column(Integer, nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    lot_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    lot_name: Mapped[str] = mapped_column(String(500), nullable=False)
    chat_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return f"<PendingAutoRefund(order={self.order_id}, status={self.status})>"


class OrderLog(Base):
    __tablename__ = "order_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    order_id: Mapped[str] = mapped_column(String(50), nullable=False)
    lot_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    lot_name: Mapped[str] = mapped_column(String(500), nullable=False)
    buyer: Mapped[str] = mapped_column(String(255), nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    commission: Mapped[float] = mapped_column(Float, default=0.0)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    automation_eligible: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    refunded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:
        return f"<OrderLog(order_id={self.order_id}, status={self.status}, amount={self.amount})>"


class ConfirmedOrder(Base):
    __tablename__ = "confirmed_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    order_id: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="₽")

    def __repr__(self) -> str:
        return f"<ConfirmedOrder(order_id={self.order_id}, amount={self.amount})>"


class MessageLog(Base):
    __tablename__ = "message_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    chat_id: Mapped[str] = mapped_column(String(100), nullable=False)
    chat_name: Mapped[str] = mapped_column(String(255), nullable=False)
    direction: Mapped[str] = mapped_column(String(10), nullable=False)
    message_type: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return f"<MessageLog(chat={self.chat_name}, direction={self.direction}, type={self.message_type})>"


class ChatLog(Base):
    __tablename__ = "chat_logs"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "chat_id",
            name="uq_chat_log_account_chat",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    chat_id: Mapped[str] = mapped_column(String(100), nullable=False)
    chat_name: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return f"<ChatLog(chat_id={self.chat_id}, chat_name={self.chat_name})>"


class OrderReminderLog(Base):
    __tablename__ = "order_reminder_logs"
    __table_args__ = (
        Index(
            "uq_order_reminder_logs_account_order",
            "account_id",
            "order_id",
            unique=True,
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE")
    )
    order_id: Mapped[str] = mapped_column(String(50), nullable=False)
    buyer: Mapped[str] = mapped_column(String(255), nullable=False)
    reminder_type: Mapped[str] = mapped_column(String(10), nullable=False)
    message_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="success")
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return f"<OrderReminderLog(order_id={self.order_id}, type={self.reminder_type})>"


class WorkerState(Base):
    __tablename__ = "worker_states"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("funpay_accounts.id", ondelete="CASCADE"), unique=True
    )
    last_chat_tag: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    last_order_tag: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    last_raise_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    next_raise_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_raise_categories_synced_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    auto_raise_rate_limit_until: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    auto_raise_rate_limit_streak: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False
    )
    last_balance_notification: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_daily_report: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    daily_report_pending_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    daily_report_pending_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_proxy_check: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    proxy_was_down: Mapped[bool] = mapped_column(Boolean, default=False)
    proxy_down_since: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    balance_start_of_day: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    balance_start_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    last_manual_action_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    known_order_ids: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    greeted_chat_ids: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    chat_last_msg: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    polled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    is_running: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    def __repr__(self) -> str:
        return f"<WorkerState(account_id={self.account_id}, running={self.is_running})>"


class CoreEventTask(Base):
    __tablename__ = "core_event_tasks"
    __table_args__ = (
        UniqueConstraint("account_id", "event_key", name="uq_core_event_account_key"),
        Index(
            "ix_core_event_claim",
            "account_id",
            "status",
            "priority",
            "next_attempt_at",
            "created_at",
        ),
        Index("ix_core_event_stream", "account_id", "stream_key", "status"),
        Index("ix_core_event_lease", "status", "lease_until"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("funpay_accounts.id", ondelete="CASCADE"),
        nullable=False,
    )
    event_key: Mapped[str] = mapped_column(String(255), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    stream_key: Mapped[str] = mapped_column(String(255), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="queued", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=8, nullable=False)
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    lease_owner: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    lease_until: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class CoreWorkerHeartbeat(Base):
    __tablename__ = "core_worker_heartbeats"
    __table_args__ = (
        UniqueConstraint("account_id", "worker_name", name="uq_core_worker_heartbeat"),
        Index("ix_core_worker_heartbeat_seen", "last_seen_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("funpay_accounts.id", ondelete="CASCADE"),
        nullable=False,
    )
    worker_name: Mapped[str] = mapped_column(String(100), nullable=False)
    worker_id: Mapped[str] = mapped_column(String(160), nullable=False)
    state: Mapped[str] = mapped_column(String(24), default="starting", nullable=False)
    current_task_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    queue_depth: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    oldest_task_age_seconds: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    processed_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class UserFSMState(Base):
    __tablename__ = "user_fsm_states"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False, index=True)
    state: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    data: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    def __repr__(self) -> str:
        return f"<UserFSMState(user_id={self.user_id}, state={self.state})>"


class FunPayChatOutbox(Base):
    __tablename__ = "funpay_chat_outbox"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "delivery_key",
            name="uq_funpay_chat_outbox_delivery",
        ),
        Index(
            "ix_funpay_chat_outbox_due",
            "account_id",
            "status",
            "next_attempt_at",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("funpay_accounts.id", ondelete="CASCADE"),
        nullable=False,
    )
    chat_id: Mapped[str] = mapped_column(String(255), nullable=False)
    delivery_key: Mapped[str] = mapped_column(String(255), nullable=False)
    message_text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    baseline_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    sent_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sent_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
