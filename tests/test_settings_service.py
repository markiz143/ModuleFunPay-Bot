import pytest
from contextlib import asynccontextmanager
from unittest.mock import patch, MagicMock

from sqlalchemy import func, select

from database.models import (
    AutoDeliveryProduct, AutoDeliveryLotConfig,
    FunPayAccount, User,
)
from services.settings_service import SettingsService


@asynccontextmanager
async def _patched_session(async_session):
    session = async_session()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


def _patch_encryption(encryption):
    return patch(
        "services.encryption_service.get_encryption_service",
        return_value=encryption,
    )


def _patch_get_session(async_session):
    return patch(
        "services.settings_service.get_session",
        lambda: _patched_session(async_session),
    )


class TestAccountSettingsCRUD:

    @pytest.mark.asyncio
    async def test_get_or_create_settings_creates_new(self, async_session):
        with _patch_get_session(async_session):
            settings = await SettingsService.get_or_create_settings(account_id=1)
            assert settings is not None
            assert settings.account_id == 1
            assert settings.auto_delivery_enabled is False
            assert settings.review_response_enabled is False

    @pytest.mark.asyncio
    async def test_get_or_create_settings_returns_existing(self, async_session):
        with _patch_get_session(async_session):
            s1 = await SettingsService.get_or_create_settings(account_id=2)
            s1_id = s1.id
        with _patch_get_session(async_session):
            s2 = await SettingsService.get_or_create_settings(account_id=2)
            assert s2.id == s1_id

    @pytest.mark.asyncio
    async def test_update_setting(self, async_session):
        with _patch_get_session(async_session):
            await SettingsService.get_or_create_settings(account_id=3)
        with _patch_get_session(async_session):
            updated = await SettingsService.update_setting(3, "auto_delivery_enabled", True)
            assert updated.auto_delivery_enabled is True

    @pytest.mark.asyncio
    async def test_update_setting_creates_if_missing(self, async_session):
        with _patch_get_session(async_session):
            updated = await SettingsService.update_setting(99, "review_response_enabled", True)
            assert updated.review_response_enabled is True

    @pytest.mark.asyncio
    async def test_toggle_setting(self, async_session):
        with _patch_get_session(async_session):
            await SettingsService.get_or_create_settings(account_id=4)
        with _patch_get_session(async_session):
            new_val = await SettingsService.toggle_setting(4, "auto_delivery_enabled")
            assert new_val is True
        with _patch_get_session(async_session):
            new_val = await SettingsService.toggle_setting(4, "auto_delivery_enabled")
            assert new_val is False

    @pytest.mark.asyncio
    async def test_toggle_setting_creates_if_missing(self, async_session):
        with _patch_get_session(async_session):
            new_val = await SettingsService.toggle_setting(100, "review_response_enabled")
            assert new_val is True


class TestProductsCRUD:

    @pytest.mark.asyncio
    async def test_add_products(self, async_session, encryption):
        with _patch_get_session(async_session), \
             _patch_encryption(encryption):
            added = await SettingsService.add_products(1, 100, "Test Lot", [
                "login1:pass1",
                "login2:pass2",
                "login3:pass3",
            ])
            assert added == 3

    @pytest.mark.asyncio
    async def test_add_products_deduplication(self, async_session, encryption):
        with _patch_get_session(async_session), \
             _patch_encryption(encryption):
            await SettingsService.add_products(1, 200, "Lot A", ["item1", "item2"])
        with _patch_get_session(async_session), \
             _patch_encryption(encryption):
            added = await SettingsService.add_products(1, 200, "Lot A", ["item2", "item3"])
            assert added == 1

    @pytest.mark.asyncio
    async def test_reactivation_failure_rolls_back_product_import(
        self,
        async_session,
        encryption,
    ):
        async with async_session() as session:
            session.add(User(id=77))
            session.add(
                FunPayAccount(
                    id=7,
                    user_id=77,
                    username="seller",
                    golden_key_encrypted=encryption.encrypt("golden-key"),
                )
            )
            session.add(
                AutoDeliveryLotConfig(
                    account_id=7,
                    lot_id=700,
                    lot_name="Original name",
                    enabled=True,
                    deactivate_on_zero=True,
                )
            )
            await session.commit()

        fp = MagicMock()
        fp.set_lot_active.side_effect = RuntimeError("network secret")

        with (
            _patch_get_session(async_session),
            _patch_encryption(encryption),
            patch("funpay_api.account.Account", return_value=fp),
            pytest.raises(
                RuntimeError,
                match="Не удалось включить лот",
            ),
        ):
            await SettingsService.add_products(
                7,
                700,
                "Changed name",
                ["new product"],
            )

        async with async_session() as session:
            product_count = (
                await session.execute(
                    select(func.count(AutoDeliveryProduct.id)).where(
                        AutoDeliveryProduct.account_id == 7,
                        AutoDeliveryProduct.lot_id == 700,
                    )
                )
            ).scalar_one()
            config = (
                await session.execute(
                    select(AutoDeliveryLotConfig).where(
                        AutoDeliveryLotConfig.account_id == 7,
                        AutoDeliveryLotConfig.lot_id == 700,
                    )
                )
            ).scalar_one()

        assert product_count == 0
        assert config.lot_name == "Original name"

    @pytest.mark.asyncio
    async def test_add_products_skips_empty(self, async_session, encryption):
        with _patch_get_session(async_session), \
             _patch_encryption(encryption):
            added = await SettingsService.add_products(1, 300, "Lot B", ["", "  ", "real_item"])
            assert added == 1

    @pytest.mark.asyncio
    async def test_get_products_count(self, async_session, encryption):
        with _patch_get_session(async_session), \
             _patch_encryption(encryption):
            await SettingsService.add_products(1, 400, "Lot C", ["a", "b", "c"])
        with _patch_get_session(async_session):
            count = await SettingsService.get_products_count(1, 400)
            assert count == 3

    @pytest.mark.asyncio
    async def test_get_products_count_empty(self, async_session):
        with _patch_get_session(async_session):
            count = await SettingsService.get_products_count(999, 999)
            assert count == 0

    @pytest.mark.asyncio
    async def test_clear_products(self, async_session, encryption):
        with _patch_get_session(async_session), \
             _patch_encryption(encryption):
            await SettingsService.add_products(1, 500, "Lot D", ["x", "y", "z"])
        with _patch_get_session(async_session):
            deleted = await SettingsService.clear_products(1, 500)
            assert deleted == 3
        with _patch_get_session(async_session):
            count = await SettingsService.get_products_count(1, 500)
            assert count == 0

    @pytest.mark.asyncio
    async def test_delete_single_product(self, async_session, encryption):
        with _patch_get_session(async_session), \
             _patch_encryption(encryption):
            await SettingsService.add_products(1, 600, "Lot E", ["item_a", "item_b"])
        with _patch_get_session(async_session):
            products, _ = await SettingsService.get_products_page(1, 600)
            product_id = products[0].id
        with _patch_get_session(async_session):
            await SettingsService.delete_product(product_id)
        with _patch_get_session(async_session):
            count = await SettingsService.get_products_count(1, 600)
            assert count == 1

    @pytest.mark.asyncio
    async def test_get_products_page_pagination(self, async_session, encryption):
        items = [f"item_{i}" for i in range(15)]
        with _patch_get_session(async_session), \
             _patch_encryption(encryption):
            await SettingsService.add_products(1, 700, "Lot F", items)
        with _patch_get_session(async_session):
            page1, total_pages = await SettingsService.get_products_page(1, 700, page=1, per_page=6)
            assert len(page1) == 6
            assert total_pages == 3
        with _patch_get_session(async_session):
            page3, _ = await SettingsService.get_products_page(1, 700, page=3, per_page=6)
            assert len(page3) == 3

    @pytest.mark.asyncio
    async def test_get_products_total_delivered(self, async_session, encryption):
        with _patch_get_session(async_session), \
             _patch_encryption(encryption):
            await SettingsService.add_products(1, 800, "Lot G", ["d1", "d2"])
        async with async_session() as session:
            from sqlalchemy import update
            await session.execute(
                update(AutoDeliveryProduct)
                .where(AutoDeliveryProduct.lot_id == 800)
                .values(is_delivered=True)
                .execution_options(synchronize_session=False)
            )
            await session.commit()
        with _patch_get_session(async_session):
            delivered = await SettingsService.get_products_total_delivered(1, 800)
            assert delivered == 2


class TestLotConfigCRUD:

    @pytest.mark.asyncio
    async def test_get_lot_config_none(self, async_session):
        with _patch_get_session(async_session):
            config = await SettingsService.get_lot_delivery_config(1, 999)
            assert config is None

    @pytest.mark.asyncio
    async def test_toggle_lot_delivery_creates_disabled(self, async_session):
        with _patch_get_session(async_session):
            result = await SettingsService.toggle_lot_delivery(1, 1000, "New Lot")
            assert result is False

    @pytest.mark.asyncio
    async def test_ensure_lot_config_binds_lot_without_products(self, async_session):
        with _patch_get_session(async_session):
            created = await SettingsService.ensure_lot_delivery_config(1, 2000, "Аккаунт Steam 10 игр")
            assert created is True
        with _patch_get_session(async_session):
            config = await SettingsService.get_lot_delivery_config(1, 2000)
            assert config.lot_name == "Аккаунт Steam 10 игр"
            assert config.enabled is True
            lots = await SettingsService.get_lots_with_products(1)
            assert [(lot["lot_id"], lot["count"]) for lot in lots] == [(2000, 0)]

    @pytest.mark.asyncio
    async def test_ensure_lot_config_keeps_existing_and_fixes_placeholder_name(self, async_session):
        with _patch_get_session(async_session):
            await SettingsService.ensure_lot_delivery_config(1, 2001, "")
        with _patch_get_session(async_session):
            config = await SettingsService.get_lot_delivery_config(1, 2001)
            assert config.lot_name == "Лот #2001"
            config_id = config.id
        with _patch_get_session(async_session):
            created = await SettingsService.ensure_lot_delivery_config(1, 2001, "Настоящее имя")
            assert created is False
        with _patch_get_session(async_session):
            await SettingsService.ensure_lot_delivery_config(1, 2001, "Другое имя")
            config = await SettingsService.get_lot_delivery_config(1, 2001)
            assert config.id == config_id
            assert config.lot_name == "Настоящее имя"

    @pytest.mark.asyncio
    async def test_toggle_lot_delivery_toggles(self, async_session):
        with _patch_get_session(async_session):
            await SettingsService.toggle_lot_delivery(1, 1001, "Lot X")
        with _patch_get_session(async_session):
            result = await SettingsService.toggle_lot_delivery(1, 1001, "Lot X")
            assert result is True

    @pytest.mark.asyncio
    async def test_toggle_lot_setting_multi_delivery(self, async_session, encryption):
        with _patch_get_session(async_session), \
             _patch_encryption(encryption):
            await SettingsService.add_products(1, 1100, "Lot Multi", ["item"])
        with _patch_get_session(async_session):
            new_val = await SettingsService.toggle_lot_setting(1, 1100, "multi_delivery")
            assert new_val is True
        with _patch_get_session(async_session):
            new_val = await SettingsService.toggle_lot_setting(1, 1100, "multi_delivery")
            assert new_val is False

    @pytest.mark.asyncio
    async def test_toggle_lot_setting_no_config(self, async_session):
        with _patch_get_session(async_session):
            result = await SettingsService.toggle_lot_setting(1, 9999, "multi_delivery")
            assert result is True

    @pytest.mark.asyncio
    async def test_update_lot_template(self, async_session, encryption):
        with _patch_get_session(async_session), \
             _patch_encryption(encryption):
            await SettingsService.add_products(1, 1200, "Lot Tpl", ["item"])
        with _patch_get_session(async_session):
            await SettingsService.update_lot_template(1, 1200, "Custom: $item")
        with _patch_get_session(async_session):
            config = await SettingsService.get_lot_delivery_config(1, 1200)
            assert config.delivery_template == "Custom: $item"

    @pytest.mark.asyncio
    async def test_update_lot_template_reset(self, async_session, encryption):
        with _patch_get_session(async_session), \
             _patch_encryption(encryption):
            await SettingsService.add_products(1, 1300, "Lot Reset", ["item"])
        with _patch_get_session(async_session):
            await SettingsService.update_lot_template(1, 1300, "Custom")
        with _patch_get_session(async_session):
            await SettingsService.update_lot_template(1, 1300, None)
        with _patch_get_session(async_session):
            config = await SettingsService.get_lot_delivery_config(1, 1300)
            assert config.delivery_template is None

    @pytest.mark.asyncio
    async def test_delete_lot_config(self, async_session, encryption):
        with _patch_get_session(async_session), \
             _patch_encryption(encryption):
            await SettingsService.add_products(1, 1400, "Lot Del", ["item"])
        with _patch_get_session(async_session):
            await SettingsService.delete_lot_config(1, 1400)
        with _patch_get_session(async_session):
            config = await SettingsService.get_lot_delivery_config(1, 1400)
            assert config is None

    @pytest.mark.asyncio
    async def test_update_lot_names(self, async_session, encryption):
        with _patch_get_session(async_session), \
             _patch_encryption(encryption):
            await SettingsService.add_products(1, 1500, "Old Name", ["item"])
        with _patch_get_session(async_session):
            await SettingsService.update_lot_names(1, {1500: "New Name"})
        with _patch_get_session(async_session):
            config = await SettingsService.get_lot_delivery_config(1, 1500)
            assert config.lot_name == "New Name"

    @pytest.mark.asyncio
    async def test_get_lots_with_products(self, async_session, encryption):
        with _patch_get_session(async_session), \
             _patch_encryption(encryption):
            await SettingsService.add_products(2, 2000, "Lot Alpha", ["a1", "a2"])
            await SettingsService.add_products(2, 2001, "Lot Beta", ["b1"])
        with _patch_get_session(async_session):
            lots = await SettingsService.get_lots_with_products(2)
            assert len(lots) >= 2
            lot_ids = {l["lot_id"] for l in lots}
            assert 2000 in lot_ids
            assert 2001 in lot_ids


class TestReviewTemplateCRUD:

    @pytest.mark.asyncio
    async def test_add_and_get_templates(self, async_session):
        with _patch_get_session(async_session):
            await SettingsService.add_review_template(1, 5, "Спасибо за 5 звёзд!")
            await SettingsService.add_review_template(1, 5, "Благодарю за отзыв!")
        with _patch_get_session(async_session):
            templates = await SettingsService.get_review_templates(1, 5)
            assert len(templates) == 2
            texts = {t.template_text for t in templates}
            assert "Спасибо за 5 звёзд!" in texts
            assert "Благодарю за отзыв!" in texts

    @pytest.mark.asyncio
    async def test_templates_filtered_by_stars(self, async_session):
        with _patch_get_session(async_session):
            await SettingsService.add_review_template(2, 5, "Five stars!")
            await SettingsService.add_review_template(2, 1, "One star :(")
        with _patch_get_session(async_session):
            five = await SettingsService.get_review_templates(2, 5)
            assert len(five) == 1
            assert five[0].template_text == "Five stars!"
        with _patch_get_session(async_session):
            one = await SettingsService.get_review_templates(2, 1)
            assert len(one) == 1
            assert one[0].template_text == "One star :("

    @pytest.mark.asyncio
    async def test_update_review_template(self, async_session):
        with _patch_get_session(async_session):
            tpl = await SettingsService.add_review_template(3, 4, "Old text")
            tpl_id = tpl.id
        with _patch_get_session(async_session):
            result = await SettingsService.update_review_template(tpl_id, "New text")
            assert result is True
        with _patch_get_session(async_session):
            updated = await SettingsService.get_review_template_by_id(tpl_id)
            assert updated.template_text == "New text"

    @pytest.mark.asyncio
    async def test_delete_review_template(self, async_session):
        with _patch_get_session(async_session):
            tpl = await SettingsService.add_review_template(4, 3, "To delete")
            tpl_id = tpl.id
        with _patch_get_session(async_session):
            result = await SettingsService.delete_review_template(tpl_id)
            assert result is True
        with _patch_get_session(async_session):
            gone = await SettingsService.get_review_template_by_id(tpl_id)
            assert gone is None

    @pytest.mark.asyncio
    async def test_delete_all_review_templates(self, async_session):
        with _patch_get_session(async_session):
            await SettingsService.add_review_template(5, 2, "A")
            await SettingsService.add_review_template(5, 2, "B")
            await SettingsService.add_review_template(5, 2, "C")
        with _patch_get_session(async_session):
            deleted = await SettingsService.delete_all_review_templates(5, 2)
            assert deleted == 3
        with _patch_get_session(async_session):
            remaining = await SettingsService.get_review_templates(5, 2)
            assert len(remaining) == 0

    @pytest.mark.asyncio
    async def test_toggle_review_template_active(self, async_session):
        with _patch_get_session(async_session):
            tpl = await SettingsService.add_review_template(6, 5, "Toggle me")
            tpl_id = tpl.id
            assert tpl.is_active is True
        with _patch_get_session(async_session):
            result = await SettingsService.toggle_review_template_active(tpl_id)
            assert result is True
        with _patch_get_session(async_session):
            tpl = await SettingsService.get_review_template_by_id(tpl_id)
            assert tpl.is_active is False
        with _patch_get_session(async_session):
            await SettingsService.toggle_review_template_active(tpl_id)
        with _patch_get_session(async_session):
            tpl = await SettingsService.get_review_template_by_id(tpl_id)
            assert tpl.is_active is True

    @pytest.mark.asyncio
    async def test_toggle_nonexistent_template(self, async_session):
        with _patch_get_session(async_session):
            result = await SettingsService.toggle_review_template_active(99999)
            assert result is False

    @pytest.mark.asyncio
    async def test_template_is_active_default(self, async_session):
        with _patch_get_session(async_session):
            tpl = await SettingsService.add_review_template(7, 3, "Default active")
            assert tpl.is_active is True
