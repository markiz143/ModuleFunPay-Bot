import asyncio
import hashlib
import logging
from datetime import datetime
from typing import Optional

from sqlalchemy import select, delete, func, text, update

from database.models import (
    AccountSettings, AutoDeliveryProduct, AutoDeliveryLotConfig,
    ReviewResponseTemplate, AutoResponderRule, ChatCommand,
    AutoRaiseLotConfig, DeliveryLog, RaiseLog, WithdrawalLog, ReviewLog,
    FunPayAccount,
)
from database.session import get_session, get_session_sync
from services.funpay_message_limits import validate_funpay_message

logger = logging.getLogger("services.settings")

_FUNPAY_CHAT_SETTING_FIELDS = {
    "auto_delivery_template",
    "welcome_message_template",
    "offline_message_template",
    "review_chat_message_template",
    "confirmation_chat_message_template",
    "reminder_template",
    "auto_refund_message_template",
    "vacation_reply_text",
}


class SettingsService:
    @staticmethod
    async def get_or_create_settings(account_id: int) -> AccountSettings:
        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings).where(AccountSettings.account_id == account_id)
            )
            settings = result.scalar_one_or_none()
            if not settings:
                settings = AccountSettings(account_id=account_id)
                session.add(settings)
                await session.flush()
                await session.refresh(settings)
            return settings

    @staticmethod
    async def get_settings(account_id: int) -> Optional[AccountSettings]:
        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings).where(AccountSettings.account_id == account_id)
            )
            return result.scalar_one_or_none()

    @staticmethod
    async def update_setting(account_id: int, field: str, value) -> AccountSettings:
        if field not in AccountSettings.__table__.columns or field in {
            "id",
            "account_id",
            "created_at",
            "updated_at",
        }:
            raise ValueError(f"Unsupported settings field: {field}")
        if field in _FUNPAY_CHAT_SETTING_FIELDS and value is not None:
            validate_funpay_message(value, reserved_chars=1)
        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings)
                .where(AccountSettings.account_id == account_id)
                .with_for_update()
            )
            settings = result.scalar_one_or_none()
            if not settings:
                settings = AccountSettings(account_id=account_id)
                session.add(settings)
                await session.flush()
            setattr(settings, field, value)
            await session.flush()
            await session.refresh(settings)
            return settings

    @staticmethod
    async def update_settings(
        account_id: int,
        values: dict[str, object],
    ) -> AccountSettings:
        forbidden = {"id", "account_id", "created_at", "updated_at"}
        invalid = [
            field
            for field in values
            if field not in AccountSettings.__table__.columns or field in forbidden
        ]
        if invalid:
            raise ValueError(f"Unsupported settings field: {invalid[0]}")

        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings)
                .where(AccountSettings.account_id == account_id)
                .with_for_update()
            )
            settings = result.scalar_one_or_none()
            if settings is None:
                settings = AccountSettings(account_id=account_id)
                session.add(settings)
                await session.flush()
            for field, value in values.items():
                setattr(settings, field, value)
            await session.flush()
            await session.refresh(settings)
            return settings

    @staticmethod
    async def toggle_setting(account_id: int, field: str) -> bool:
        if field not in AccountSettings.__table__.columns:
            raise ValueError(f"Unsupported settings field: {field}")
        async with get_session() as session:
            result = await session.execute(
                select(AccountSettings)
                .where(AccountSettings.account_id == account_id)
                .with_for_update()
            )
            settings = result.scalar_one_or_none()
            if not settings:
                settings = AccountSettings(account_id=account_id)
                session.add(settings)
                await session.flush()
            new_value = not getattr(settings, field)
            setattr(settings, field, new_value)
            await session.flush()
            return new_value

    @staticmethod
    async def add_products(account_id: int, lot_id: int, lot_name: str, items: list[str]) -> int:
        from services.encryption_service import get_encryption_service
        encryption = get_encryption_service()

        async with get_session() as session:
            if session.bind and session.bind.dialect.name == "postgresql":
                lock_key = (int(account_id) << 32) | (int(lot_id) & 0xFFFFFFFF)
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(:lock_key)"),
                    {"lock_key": lock_key},
                )

            count_before = await session.execute(
                select(func.count(AutoDeliveryProduct.id)).where(
                    AutoDeliveryProduct.account_id == account_id,
                    AutoDeliveryProduct.lot_id == lot_id,
                    AutoDeliveryProduct.is_delivered == False,
                )
            )
            was_empty = (count_before.scalar() or 0) == 0

            config_result = await session.execute(
                select(AutoDeliveryLotConfig).where(
                    AutoDeliveryLotConfig.account_id == account_id,
                    AutoDeliveryLotConfig.lot_id == lot_id,
                ).with_for_update()
            )
            config = config_result.scalar_one_or_none()
            if not config:
                config = AutoDeliveryLotConfig(
                    account_id=account_id, lot_id=lot_id, lot_name=lot_name, enabled=True
                )
                session.add(config)
            elif lot_name and lot_name != f"Лот #{lot_id}":
                config.lot_name = lot_name

            result = await session.execute(
                select(AutoDeliveryProduct).where(
                    AutoDeliveryProduct.account_id == account_id,
                    AutoDeliveryProduct.lot_id == lot_id,
                    AutoDeliveryProduct.is_delivered == False,
                )
            )
            existing = result.scalars().all()
            existing_contents = set()
            existing_hashes: set[str] = set()
            for p in existing:
                try:
                    content = encryption.decrypt(p.content_encrypted)
                except Exception:
                    continue
                content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
                if content_hash in existing_hashes:
                    await session.delete(p)
                    continue
                existing_contents.add(content)
                existing_hashes.add(content_hash)
                if p.content_hash != content_hash:
                    p.content_hash = content_hash

            added = 0
            for item in items:
                item = item.strip()
                if not item:
                    continue
                content_hash = hashlib.sha256(item.encode("utf-8")).hexdigest()
                if item in existing_contents or content_hash in existing_hashes:
                    continue
                product = AutoDeliveryProduct(
                    account_id=account_id,
                    lot_id=lot_id,
                    lot_name=lot_name,
                    content_encrypted=encryption.encrypt(item),
                    content_hash=content_hash,
                )
                session.add(product)
                existing_contents.add(item)
                existing_hashes.add(content_hash)
                added += 1

            await session.flush()

            if was_empty and added > 0 and config.deactivate_on_zero:
                try:
                    from funpay_api.account import Account, parse_proxy

                    account_result = await session.execute(
                        select(FunPayAccount).where(FunPayAccount.id == account_id)
                    )
                    account = account_result.scalar_one_or_none()

                    if account:
                        golden_key = encryption.decrypt(account.golden_key_encrypted)
                        proxy = None
                        if account.proxy_encrypted:
                            proxy = parse_proxy(encryption.decrypt(account.proxy_encrypted))

                        def _reactivate_lot() -> None:
                            fp = Account(golden_key=golden_key, proxy=proxy)
                            fp.get()
                            result = fp.set_lot_active(lot_id, True)
                            if result is False:
                                raise RuntimeError(
                                    "FunPay не подтвердил включение лота"
                                )

                        await asyncio.to_thread(_reactivate_lot)
                        logger.info(f"[{account_id}] Лот {lot_id} автоматически реактивирован после пополнения")
                except Exception as e:
                    logger.error(f"[{account_id}] Ошибка реактивации лота {lot_id}: {e}")
                    raise RuntimeError(
                        "Не удалось включить лот после добавления товаров"
                    ) from e

            return added

    @staticmethod
    async def get_products_count(account_id: int, lot_id: int) -> int:
        async with get_session() as session:
            result = await session.execute(
                select(func.count(AutoDeliveryProduct.id)).where(
                    AutoDeliveryProduct.account_id == account_id,
                    AutoDeliveryProduct.lot_id == lot_id,
                    AutoDeliveryProduct.is_delivered == False,
                )
            )
            return result.scalar() or 0

    @staticmethod
    async def get_products_total_delivered(account_id: int, lot_id: int) -> int:
        async with get_session() as session:
            result = await session.execute(
                select(func.count(AutoDeliveryProduct.id)).where(
                    AutoDeliveryProduct.account_id == account_id,
                    AutoDeliveryProduct.lot_id == lot_id,
                    AutoDeliveryProduct.is_delivered == True,
                )
            )
            return result.scalar() or 0

    @staticmethod
    async def get_products_page(
        account_id: int, lot_id: int, page: int = 1, per_page: int = 6
    ) -> tuple[list[AutoDeliveryProduct], int]:
        async with get_session() as session:
            total = await session.execute(
                select(func.count(AutoDeliveryProduct.id)).where(
                    AutoDeliveryProduct.account_id == account_id,
                    AutoDeliveryProduct.lot_id == lot_id,
                    AutoDeliveryProduct.is_delivered == False,
                )
            )
            total_count = total.scalar() or 0
            total_pages = max(1, (total_count + per_page - 1) // per_page)

            result = await session.execute(
                select(AutoDeliveryProduct)
                .where(
                    AutoDeliveryProduct.account_id == account_id,
                    AutoDeliveryProduct.lot_id == lot_id,
                    AutoDeliveryProduct.is_delivered == False,
                )
                .order_by(AutoDeliveryProduct.id)
                .offset((page - 1) * per_page)
                .limit(per_page)
            )
            products = list(result.scalars().all())
            return products, total_pages

    @staticmethod
    async def clear_products(account_id: int, lot_id: int) -> int:
        async with get_session() as session:
            result = await session.execute(
                delete(AutoDeliveryProduct).where(
                    AutoDeliveryProduct.account_id == account_id,
                    AutoDeliveryProduct.lot_id == lot_id,
                    AutoDeliveryProduct.is_delivered == False,
                )
            )
            return result.rowcount

    @staticmethod
    async def delete_product(product_id: int):
        async with get_session() as session:
            result = await session.execute(
                select(AutoDeliveryProduct).where(
                    AutoDeliveryProduct.id == product_id,
                )
            )
            product = result.scalar_one_or_none()
            if product:
                await session.delete(product)
                await session.flush()

    @staticmethod
    async def get_lot_delivery_config(account_id: int, lot_id: int) -> Optional[AutoDeliveryLotConfig]:
        async with get_session() as session:
            result = await session.execute(
                select(AutoDeliveryLotConfig).where(
                    AutoDeliveryLotConfig.account_id == account_id,
                    AutoDeliveryLotConfig.lot_id == lot_id,
                )
            )
            return result.scalar_one_or_none()

    @staticmethod
    async def ensure_lot_delivery_config(account_id: int, lot_id: int, lot_name: str) -> bool:
        placeholder = f"Лот #{lot_id}"
        clean_name = (lot_name or "").strip()[:500] or placeholder
        async with get_session() as session:
            result = await session.execute(
                select(AutoDeliveryLotConfig).where(
                    AutoDeliveryLotConfig.account_id == account_id,
                    AutoDeliveryLotConfig.lot_id == lot_id,
                ).with_for_update()
            )
            config = result.scalar_one_or_none()
            if config:
                if clean_name != placeholder and config.lot_name in ("", placeholder):
                    config.lot_name = clean_name
                    await session.flush()
                return False
            session.add(
                AutoDeliveryLotConfig(
                    account_id=account_id, lot_id=lot_id, lot_name=clean_name, enabled=True
                )
            )
            await session.flush()
            return True

    @staticmethod
    async def toggle_lot_delivery(account_id: int, lot_id: int, lot_name: str) -> bool:
        async with get_session() as session:
            result = await session.execute(
                select(AutoDeliveryLotConfig).where(
                    AutoDeliveryLotConfig.account_id == account_id,
                    AutoDeliveryLotConfig.lot_id == lot_id,
                )
            )
            config = result.scalar_one_or_none()
            if not config:
                config = AutoDeliveryLotConfig(
                    account_id=account_id, lot_id=lot_id, lot_name=lot_name, enabled=False
                )
                session.add(config)
                await session.flush()
                return False
            config.enabled = not config.enabled
            await session.flush()
            return config.enabled

    @staticmethod
    async def update_lot_names(account_id: int, names: dict[int, str]):
        async with get_session() as session:
            result = await session.execute(
                select(AutoDeliveryLotConfig).where(
                    AutoDeliveryLotConfig.account_id == account_id,
                    AutoDeliveryLotConfig.lot_id.in_(names.keys()),
                )
            )
            for config in result.scalars().all():
                new_name = names.get(config.lot_id)
                if new_name and new_name != config.lot_name:
                    config.lot_name = new_name
            await session.flush()

    @staticmethod
    async def update_lot_template(account_id: int, lot_id: int, template: str | None):
        async with get_session() as session:
            result = await session.execute(
                select(AutoDeliveryLotConfig).where(
                    AutoDeliveryLotConfig.account_id == account_id,
                    AutoDeliveryLotConfig.lot_id == lot_id,
                )
            )
            config = result.scalar_one_or_none()
            if config:
                config.delivery_template = template
                await session.flush()

    @staticmethod
    async def update_lot_post_message(account_id: int, lot_id: int, message: str | None):
        async with get_session() as session:
            result = await session.execute(
                select(AutoDeliveryLotConfig).where(
                    AutoDeliveryLotConfig.account_id == account_id,
                    AutoDeliveryLotConfig.lot_id == lot_id,
                )
            )
            config = result.scalar_one_or_none()
            if config:
                config.post_delivery_message = message
                await session.flush()

    @staticmethod
    async def delete_lot_config(account_id: int, lot_id: int):
        async with get_session() as session:
            result = await session.execute(
                select(AutoDeliveryLotConfig).where(
                    AutoDeliveryLotConfig.account_id == account_id,
                    AutoDeliveryLotConfig.lot_id == lot_id,
                )
            )
            config = result.scalar_one_or_none()
            if config:
                await session.delete(config)
                await session.flush()

    @staticmethod
    async def toggle_lot_setting(account_id: int, lot_id: int, field: str) -> bool:
        _defaults = {
            "multi_delivery": False,
            "quantity_delivery": True,
            "deactivate_on_zero": True,
        }
        async with get_session() as session:
            result = await session.execute(
                select(AutoDeliveryLotConfig).where(
                    AutoDeliveryLotConfig.account_id == account_id,
                    AutoDeliveryLotConfig.lot_id == lot_id,
                )
            )
            config = result.scalar_one_or_none()
            if not config:
                config = AutoDeliveryLotConfig(
                    account_id=account_id, lot_id=lot_id, lot_name="",
                )
                default_val = _defaults.get(field, False)
                setattr(config, field, not default_val)
                session.add(config)
                await session.flush()
                return not default_val
            current = getattr(config, field, False)
            setattr(config, field, not current)
            await session.flush()
            return not current

    @staticmethod
    async def get_review_templates(account_id: int, stars: int) -> list[ReviewResponseTemplate]:
        async with get_session() as session:
            result = await session.execute(
                select(ReviewResponseTemplate)
                .where(
                    ReviewResponseTemplate.account_id == account_id,
                    ReviewResponseTemplate.stars == stars,
                )
                .order_by(ReviewResponseTemplate.id)
            )
            return list(result.scalars().all())

    @staticmethod
    async def add_review_template(account_id: int, stars: int, text: str) -> ReviewResponseTemplate:
        async with get_session() as session:
            template = ReviewResponseTemplate(
                account_id=account_id, stars=stars, template_text=text
            )
            session.add(template)
            await session.flush()
            await session.refresh(template)
            return template

    @staticmethod
    async def delete_review_template(template_id: int) -> bool:
        async with get_session() as session:
            result = await session.execute(
                delete(ReviewResponseTemplate).where(ReviewResponseTemplate.id == template_id)
            )
            return result.rowcount > 0

    @staticmethod
    async def delete_all_review_templates(account_id: int, stars: int) -> int:
        async with get_session() as session:
            result = await session.execute(
                delete(ReviewResponseTemplate).where(
                    ReviewResponseTemplate.account_id == account_id,
                    ReviewResponseTemplate.stars == stars,
                )
            )
            return result.rowcount

    @staticmethod
    async def get_review_template_by_id(template_id: int) -> Optional[ReviewResponseTemplate]:
        async with get_session() as session:
            result = await session.execute(
                select(ReviewResponseTemplate).where(ReviewResponseTemplate.id == template_id)
            )
            return result.scalar_one_or_none()

    @staticmethod
    async def update_review_template(template_id: int, text: str) -> bool:
        async with get_session() as session:
            result = await session.execute(
                update(ReviewResponseTemplate)
                .where(ReviewResponseTemplate.id == template_id)
                .values(template_text=text)
            )
            return result.rowcount > 0

    @staticmethod
    async def toggle_review_template_active(template_id: int) -> bool:
        async with get_session() as session:
            result = await session.execute(
                select(ReviewResponseTemplate).where(ReviewResponseTemplate.id == template_id)
            )
            tpl = result.scalar_one_or_none()
            if not tpl:
                return False
            tpl.is_active = not tpl.is_active
            return True

    @staticmethod
    async def get_responder_rules(account_id: int) -> list[AutoResponderRule]:
        async with get_session() as session:
            result = await session.execute(
                select(AutoResponderRule)
                .where(AutoResponderRule.account_id == account_id)
                .order_by(AutoResponderRule.id)
            )
            return list(result.scalars().all())

    @staticmethod
    async def get_responder_rule_by_id(rule_id: int) -> Optional[AutoResponderRule]:
        async with get_session() as session:
            result = await session.execute(
                select(AutoResponderRule).where(AutoResponderRule.id == rule_id)
            )
            return result.scalar_one_or_none()

    @staticmethod
    async def add_responder_rule(account_id: int, keywords: str, response: str, image_id: int | None = None, telegram_file_id: str | None = None) -> AutoResponderRule:
        validate_funpay_message(response, reserved_chars=1)
        async with get_session() as session:
            rule = AutoResponderRule(
                account_id=account_id, keywords=keywords, response_text=response, image_id=image_id, telegram_file_id=telegram_file_id
            )
            session.add(rule)
            await session.flush()
            await session.refresh(rule)
            return rule

    @staticmethod
    async def update_responder_rule_keywords(rule_id: int, keywords: str) -> bool:
        async with get_session() as session:
            result = await session.execute(
                update(AutoResponderRule)
                .where(AutoResponderRule.id == rule_id)
                .values(keywords=keywords)
            )
            return result.rowcount > 0

    @staticmethod
    async def update_responder_rule_response(rule_id: int, response: str, image_id: int | None = None, telegram_file_id: str | None = None) -> bool:
        validate_funpay_message(response, reserved_chars=1)
        async with get_session() as session:
            result = await session.execute(
                update(AutoResponderRule)
                .where(AutoResponderRule.id == rule_id)
                .values(response_text=response, image_id=image_id, telegram_file_id=telegram_file_id)
            )
            return result.rowcount > 0

    @staticmethod
    async def toggle_responder_rule(rule_id: int) -> bool:
        async with get_session() as session:
            result = await session.execute(
                select(AutoResponderRule).where(AutoResponderRule.id == rule_id)
            )
            rule = result.scalar_one_or_none()
            if not rule:
                return False
            rule.is_active = not rule.is_active
            await session.flush()
            return rule.is_active

    @staticmethod
    async def delete_responder_rule(rule_id: int) -> bool:
        async with get_session() as session:
            result = await session.execute(
                delete(AutoResponderRule).where(AutoResponderRule.id == rule_id)
            )
            return result.rowcount > 0

    @staticmethod
    async def get_chat_commands(account_id: int) -> list[ChatCommand]:
        async with get_session() as session:
            result = await session.execute(
                select(ChatCommand)
                .where(ChatCommand.account_id == account_id)
                .order_by(ChatCommand.id)
            )
            return list(result.scalars().all())

    @staticmethod
    async def get_chat_command_by_id(cmd_id: int) -> Optional[ChatCommand]:
        async with get_session() as session:
            result = await session.execute(
                select(ChatCommand).where(ChatCommand.id == cmd_id)
            )
            return result.scalar_one_or_none()

    @staticmethod
    async def add_chat_command(account_id: int, command: str, response: str, image_id: int | None = None, telegram_file_id: str | None = None) -> ChatCommand:
        validate_funpay_message(response, reserved_chars=1)
        async with get_session() as session:
            cmd = ChatCommand(
                account_id=account_id, command=command, response_text=response, image_id=image_id, telegram_file_id=telegram_file_id
            )
            session.add(cmd)
            await session.flush()
            await session.refresh(cmd)
            return cmd

    @staticmethod
    async def update_chat_command_name(cmd_id: int, command: str) -> bool:
        async with get_session() as session:
            result = await session.execute(
                update(ChatCommand).where(ChatCommand.id == cmd_id).values(command=command)
            )
            return result.rowcount > 0

    @staticmethod
    async def update_chat_command_response(cmd_id: int, response: str, image_id: int | None = None, telegram_file_id: str | None = None) -> bool:
        validate_funpay_message(response, reserved_chars=1)
        async with get_session() as session:
            result = await session.execute(
                update(ChatCommand).where(ChatCommand.id == cmd_id).values(response_text=response, image_id=image_id, telegram_file_id=telegram_file_id)
            )
            return result.rowcount > 0

    @staticmethod
    async def toggle_chat_command(cmd_id: int) -> bool:
        async with get_session() as session:
            result = await session.execute(
                select(ChatCommand).where(ChatCommand.id == cmd_id)
            )
            cmd = result.scalar_one_or_none()
            if not cmd:
                return False
            cmd.is_active = not cmd.is_active
            await session.flush()
            return cmd.is_active

    @staticmethod
    async def toggle_chat_command_notify(cmd_id: int) -> bool:
        async with get_session() as session:
            result = await session.execute(
                select(ChatCommand).where(ChatCommand.id == cmd_id)
            )
            cmd = result.scalar_one_or_none()
            if not cmd:
                return False
            cmd.notify_on_use = not cmd.notify_on_use
            await session.flush()
            return cmd.notify_on_use

    @staticmethod
    async def update_chat_command_delay(
        cmd_id: int,
        delay: int,
        delay_max: int | None = None,
    ) -> bool:
        async with get_session() as session:
            result = await session.execute(
                update(ChatCommand).where(ChatCommand.id == cmd_id).values(
                    response_delay=delay,
                    response_delay_max=delay_max,
                )
            )
            return result.rowcount > 0

    @staticmethod
    async def update_chat_command_notify_text(cmd_id: int, text: str | None) -> bool:
        async with get_session() as session:
            result = await session.execute(
                update(ChatCommand).where(ChatCommand.id == cmd_id).values(notify_text=text)
            )
            return result.rowcount > 0

    @staticmethod
    async def update_responder_rule_delay(
        rule_id: int,
        delay: int,
        delay_max: int | None = None,
    ) -> bool:
        async with get_session() as session:
            result = await session.execute(
                update(AutoResponderRule).where(AutoResponderRule.id == rule_id).values(
                    response_delay=delay,
                    response_delay_max=delay_max,
                )
            )
            return result.rowcount > 0

    @staticmethod
    async def delete_chat_command(cmd_id: int) -> bool:
        async with get_session() as session:
            result = await session.execute(
                delete(ChatCommand).where(ChatCommand.id == cmd_id)
            )
            return result.rowcount > 0

    @staticmethod
    async def get_lot_raise_config(account_id: int, lot_id: int) -> Optional[AutoRaiseLotConfig]:
        async with get_session() as session:
            result = await session.execute(
                select(AutoRaiseLotConfig).where(
                    AutoRaiseLotConfig.account_id == account_id,
                    AutoRaiseLotConfig.lot_id == lot_id,
                )
            )
            return result.scalar_one_or_none()

    @staticmethod
    async def toggle_lot_raise(account_id: int, lot_id: int, lot_name: str) -> bool:
        async with get_session() as session:
            result = await session.execute(
                select(AutoRaiseLotConfig).where(
                    AutoRaiseLotConfig.account_id == account_id,
                    AutoRaiseLotConfig.lot_id == lot_id,
                )
            )
            config = result.scalar_one_or_none()
            if not config:
                config = AutoRaiseLotConfig(
                    account_id=account_id, lot_id=lot_id, lot_name=lot_name, enabled=False
                )
                session.add(config)
                await session.flush()
                return False
            config.enabled = not config.enabled
            await session.flush()
            return config.enabled

    @staticmethod
    async def get_delivery_logs(
        account_id: int,
        limit: int = 10,
        offset: int = 0,
    ) -> list[DeliveryLog]:
        with get_session_sync() as session:
            result = session.query(DeliveryLog).filter(
                DeliveryLog.account_id == account_id
            ).order_by(DeliveryLog.created_at.desc()).offset(offset).limit(limit).all()
            return list(result)

    @staticmethod
    async def get_delivery_logs_count(account_id: int) -> int:
        with get_session_sync() as session:
            return session.query(DeliveryLog).filter(
                DeliveryLog.account_id == account_id
            ).count()

    @staticmethod
    async def get_raise_logs(account_id: int, limit: int = 10) -> list[RaiseLog]:
        with get_session_sync() as session:
            result = session.query(RaiseLog).filter(
                RaiseLog.account_id == account_id
            ).order_by(RaiseLog.created_at.desc()).limit(limit).all()
            return list(result)

    @staticmethod
    async def get_withdrawal_logs(
        account_id: int,
        limit: int = 10,
        *,
        offset: int = 0,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
    ) -> list[WithdrawalLog]:
        with get_session_sync() as session:
            query = session.query(WithdrawalLog).filter(
                WithdrawalLog.account_id == account_id
            )
            if date_from is not None:
                query = query.filter(WithdrawalLog.created_at >= date_from)
            if date_to is not None:
                query = query.filter(WithdrawalLog.created_at < date_to)
            result = (
                query.order_by(WithdrawalLog.created_at.desc())
                .offset(max(0, offset))
                .limit(limit)
                .all()
            )
            return list(result)

    @staticmethod
    async def count_withdrawal_logs(
        account_id: int,
        *,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
    ) -> int:
        with get_session_sync() as session:
            query = session.query(func.count(WithdrawalLog.id)).filter(
                WithdrawalLog.account_id == account_id
            )
            if date_from is not None:
                query = query.filter(WithdrawalLog.created_at >= date_from)
            if date_to is not None:
                query = query.filter(WithdrawalLog.created_at < date_to)
            return int(query.scalar() or 0)

    @staticmethod
    async def get_today_delivery_count(account_id: int) -> int:
        from services.timezone_defaults import account_timezone, calendar_period_start_naive_utc
        today_start = calendar_period_start_naive_utc("today", account_timezone(account_id))
        with get_session_sync() as session:
            result = session.query(func.count(DeliveryLog.id)).filter(
                DeliveryLog.account_id == account_id,
                DeliveryLog.created_at >= today_start,
            ).scalar()
            return result or 0

    @staticmethod
    async def get_message_templates(account_id: int) -> list:
        from database.models import MessageTemplate
        async with get_session() as session:
            result = await session.execute(
                select(MessageTemplate)
                .where(MessageTemplate.account_id == account_id)
                .order_by(MessageTemplate.id)
            )
            return list(result.scalars().all())

    @staticmethod
    async def get_message_template_by_id(template_id: int):
        from database.models import MessageTemplate
        async with get_session() as session:
            result = await session.execute(
                select(MessageTemplate).where(MessageTemplate.id == template_id)
            )
            return result.scalar_one_or_none()

    @staticmethod
    async def add_message_template(account_id: int, name: str, text: str):
        from database.models import MessageTemplate
        validate_funpay_message(text)
        async with get_session() as session:
            template = MessageTemplate(
                account_id=account_id,
                name=name,
                text=text,
            )
            session.add(template)
            await session.flush()
            await session.refresh(template)
            return template

    @staticmethod
    async def update_message_template_name(template_id: int, name: str) -> bool:
        from database.models import MessageTemplate
        async with get_session() as session:
            result = await session.execute(
                update(MessageTemplate)
                .where(MessageTemplate.id == template_id)
                .values(name=name)
            )
            return result.rowcount > 0

    @staticmethod
    async def update_message_template_text(template_id: int, text: str) -> bool:
        from database.models import MessageTemplate
        validate_funpay_message(text)
        async with get_session() as session:
            result = await session.execute(
                update(MessageTemplate)
                .where(MessageTemplate.id == template_id)
                .values(text=text)
            )
            return result.rowcount > 0

    @staticmethod
    async def toggle_message_template(template_id: int) -> bool:
        from database.models import MessageTemplate
        async with get_session() as session:
            result = await session.execute(
                select(MessageTemplate).where(MessageTemplate.id == template_id)
            )
            template = result.scalar_one_or_none()
            if not template:
                return False
            template.is_active = not template.is_active
            await session.flush()
            return template.is_active

    @staticmethod
    async def delete_message_template(template_id: int) -> bool:
        from database.models import MessageTemplate
        async with get_session() as session:
            result = await session.execute(
                delete(MessageTemplate).where(MessageTemplate.id == template_id)
            )
            return result.rowcount > 0

    @staticmethod
    async def get_today_review_count(account_id: int) -> int:
        from services.timezone_defaults import account_timezone, calendar_period_start_naive_utc
        today_start = calendar_period_start_naive_utc("today", account_timezone(account_id))
        with get_session_sync() as session:
            result = session.query(func.count(ReviewLog.id)).filter(
                ReviewLog.account_id == account_id,
                ReviewLog.created_at >= today_start,
                ReviewLog.status == "success",
            ).scalar()
            return result or 0

    @staticmethod
    async def get_today_auto_refund_count(account_id: int) -> int:
        from database.models import AutoRefundLog

        from services.timezone_defaults import account_timezone, calendar_period_start_naive_utc
        today_start = calendar_period_start_naive_utc("today", account_timezone(account_id))
        with get_session_sync() as session:
            result = session.query(func.count(AutoRefundLog.id)).filter(
                AutoRefundLog.account_id == account_id,
                AutoRefundLog.created_at >= today_start,
                AutoRefundLog.refund_status == "success",
            ).scalar()
            return result or 0

    @staticmethod
    async def get_today_raise_count(account_id: int) -> int:
        from services.timezone_defaults import account_timezone, calendar_period_start_naive_utc
        today_start = calendar_period_start_naive_utc("today", account_timezone(account_id))
        with get_session_sync() as session:
            result = session.query(func.coalesce(func.sum(RaiseLog.lots_raised), 0)).filter(
                RaiseLog.account_id == account_id,
                RaiseLog.created_at >= today_start,
                RaiseLog.lots_raised > 0,
            ).scalar()
            return result or 0

    @staticmethod
    async def get_lots_with_delivery_count(account_id: int) -> int:
        async with get_session() as session:
            result = await session.execute(
                select(func.count(func.distinct(AutoDeliveryProduct.lot_id))).where(
                    AutoDeliveryProduct.account_id == account_id,
                    AutoDeliveryProduct.is_delivered == False,
                )
            )
            return result.scalar() or 0

    @staticmethod
    async def get_lots_with_products(account_id: int) -> list[dict]:
        async with get_session() as session:
            result = await session.execute(
                select(
                    AutoDeliveryProduct.lot_id,
                    func.count(AutoDeliveryProduct.id).label("count"),
                ).where(
                    AutoDeliveryProduct.account_id == account_id,
                    AutoDeliveryProduct.is_delivered == False,
                ).group_by(AutoDeliveryProduct.lot_id)
            )
            lot_counts = {int(row[0]): int(row[1]) for row in result.all()}

            configs_result = await session.execute(
                select(AutoDeliveryLotConfig).where(
                    AutoDeliveryLotConfig.account_id == account_id,
                )
            )
            configs = {c.lot_id: c for c in configs_result.scalars().all()}

            all_lot_ids = set(lot_counts.keys()) | set(configs.keys())

            if not all_lot_ids:
                return []

            missing_lot_ids = all_lot_ids - set(configs.keys())
            product_names = {}
            if missing_lot_ids:
                for lot_id in missing_lot_ids:
                    name_result = await session.execute(
                        select(AutoDeliveryProduct.lot_name).where(
                            AutoDeliveryProduct.account_id == account_id,
                            AutoDeliveryProduct.lot_id == lot_id,
                        ).limit(1)
                    )
                    name = name_result.scalar()
                    if name:
                        product_names[lot_id] = name

            lots = []
            for lot_id in all_lot_ids:
                config = configs.get(lot_id)
                count = lot_counts.get(lot_id, 0)

                if config:
                    lot_name = config.lot_name
                    enabled = config.enabled
                else:
                    lot_name = product_names.get(lot_id, f"Лот #{lot_id}")
                    enabled = True
                lots.append({
                    "lot_id": lot_id,
                    "lot_name": lot_name,
                    "count": count,
                    "enabled": enabled,
                })
            return lots
