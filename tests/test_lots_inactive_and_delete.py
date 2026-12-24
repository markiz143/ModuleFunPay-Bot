import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import lots_inventory as inv
from telegram.keyboards.settings_lots_kb import LotsKeyboards

TRADE_HTML = """
<div class="user-link-name">seller</div>
<a class="tc-item" data-offer="1" href="#"><div class="tc-desc-text">Active lot</div><div class="tc-price" data-s="10"></div></a>
<a class="tc-item warning" data-offer="2" href="#"><div class="tc-desc-text">Switched off</div>
<div class="tc-price" data-s="25.5"></div></a>
"""


class FakeRedis:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, ex=None):
        self.data[key] = value


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(inv, "_redis", lambda: fake)
    return fake


def test_trade_page_marks_inactive_lots():
    parsed = inv.parse_trade_page(TRADE_HTML)
    assert parsed["1"]["active"] is True
    assert parsed["2"] == {"active": False, "description": "Switched off", "price": 25.5}


def test_deactivated_lot_stays_and_deleted_lot_is_forgotten(redis):
    known = {
        "1": {"lot_id": 1, "node_id": 89, "description": "Active lot", "price": 10, "active": True},
        "2": {"lot_id": 2, "node_id": 89, "description": "Off", "price": 20, "active": True},
        "3": {"lot_id": 3, "node_id": 89, "description": "Deleted on FunPay", "price": 5, "active": True},
    }
    inv.save_known(7, known)
    profile = [{"lot_id": 1, "node_id": 89, "description": "Active lot", "price": 10, "active": True}]
    pages = []

    lots = inv.merge_profile_lots(7, profile, lambda node: pages.append(node) or TRADE_HTML, sleep=lambda _s: None)

    assert pages == [89]
    by_id = {str(lot["lot_id"]): lot for lot in lots}
    assert set(by_id) == {"1", "2"}
    assert by_id["2"]["active"] is False and by_id["2"]["price"] == 25.5
    assert set(json.loads(redis.data["lots:known:7"])) == {"1", "2"}


def test_without_redis_the_list_is_just_the_profile(monkeypatch):
    monkeypatch.setattr(inv, "_redis", lambda: None)
    profile = [{"lot_id": 1, "node_id": 89, "active": True}]
    assert inv.merge_profile_lots(7, profile, lambda node: TRADE_HTML) == profile


def test_a_failed_category_page_keeps_the_lot_for_next_time(redis):
    inv.save_known(7, {"2": {"lot_id": 2, "node_id": 89, "active": True}})

    def broken(_node):
        raise ConnectionError

    lots = inv.merge_profile_lots(7, [], broken, sleep=lambda _s: None)
    assert [(lot["lot_id"], lot["active"]) for lot in lots] == [(2, False)]


def test_bot_actions_update_the_memory(redis):
    inv.set_lot_active(7, {"lot_id": 5, "node_id": 89, "description": "x"}, False)
    assert inv.load_known(7)["5"]["active"] is False
    inv.forget_lot(7, 5)
    assert inv.load_known(7) == {}
    inv.set_lot_active(7, {"lot_id": 6}, False)
    assert inv.load_known(7) == {}


def test_inactive_lot_button_is_red_and_detail_has_delete_last():
    lots = [{"lot_id": 1, "description": "On", "price": 10, "active": True},
            {"lot_id": 2, "description": "Off", "price": 20, "active": False}]
    markup = LotsKeyboards.my_lots(7, lots, 1, 1)
    styles = {b.callback_data: getattr(b, "style", None) for row in markup.inline_keyboard for b in row}
    assert styles["set_lots:lot:7:2:1"] == "danger"
    assert styles["set_lots:lot:7:1:1"] != "danger"

    detail = [b for row in LotsKeyboards.lot_detail(7, 2, False, 1).inline_keyboard for b in row]
    assert detail[-2].callback_data == "set_lots:del:7:2:1" and "Удалить лот" in detail[-2].text
    assert detail[-1].callback_data == "set_lots:7:1"


@pytest.mark.asyncio
async def test_delete_asks_first_then_deletes_on_funpay(monkeypatch, redis):
    from telegram.handlers.settings import lots_products as lp

    monkeypatch.setattr(lp, "Message", SimpleNamespace)
    monkeypatch.setattr(lp.AccountService, "get_account_by_id", AsyncMock(return_value=SimpleNamespace(id=7)))
    monkeypatch.setattr(lp, "show_settings_loading", AsyncMock())
    deleted = []
    monkeypatch.setattr(lp, "_get_fp_account", lambda _acc: SimpleNamespace(delete_lot=lambda lot_id: deleted.append(lot_id) or True))
    lp._store_lots_cache(7, [{"lot_id": 2, "description": "Off"}, {"lot_id": 3, "description": "Other"}])
    inv.save_known(7, {"2": {"lot_id": 2, "node_id": 89}})
    state = SimpleNamespace(set_state=AsyncMock())
    message = SimpleNamespace(edit_text=AsyncMock())
    callback = SimpleNamespace(data="set_lots:del:7:2:1", from_user=SimpleNamespace(id=5), message=message,
                               answer=AsyncMock())

    await lp.handle_lot_delete_ask(callback, AsyncMock(), state)
    assert deleted == []
    confirm = message.edit_text.await_args
    assert "Вы действительно хотите удалить лот? Это действие необратимо." in confirm.args[0]
    assert confirm.kwargs["reply_markup"].inline_keyboard[0][0].callback_data == "set_lots:delok:7:2:1"

    callback.data = "set_lots:delok:7:2:1"
    await lp.handle_lot_delete(callback, AsyncMock(), state)
    assert deleted == [2]
    assert "Лот удалён" in message.edit_text.await_args.args[0]
    assert [lot["lot_id"] for lot in lp._get_cached_lots(7, include_expired=True)] == [3]
    assert inv.load_known(7) == {}


def test_publish_preview_wording():
    from services import lot_publisher as lpub
    from telegram.handlers.settings.lot_publish import preview_text

    spec = lpub.build_spec(1343, "Аккаунты", {
        "base_fields": {"fields[summary][ru]": "", "fields[summary][en]": "", "fields[desc][ru]": "",
                        "fields[desc][en]": "", "price": "", "amount": "", "fields[images]": ""},
        "selects": {}, "controls": {}, "field_defs": [],
    })
    text = preview_text(spec, {"title_ru": "Т", "title_en": "T", "desc_ru": "О", "desc_en": "D",
                               "price": 5000.0, "amount": 3, "images": []}, 0)
    assert "💰 Цена: <code>5000 ₽</code>" in text and "вы получите" not in text
    assert "посчитает сам" not in text
    assert "🖼 Картинки: <code>нет</code>" in text
    assert "🇺🇸" in text and "🇬🇧" not in text
    assert "T</blockquote>\n\n📄 <b>Подробное описание</b>" in text
    assert "Картинки: <code>2</code>" in preview_text(spec, {"title_ru": "Т", "title_en": "T", "desc_ru": "О",
                                                              "desc_en": "D", "price": 1, "amount": 1}, 2)


def test_one_off_seed_remembers_already_deactivated_lots(redis):
    profile = [{"lot_id": 1, "node_id": 89, "description": "Active lot", "price": 10, "currency": "₽", "active": True}]
    calls = []

    def fetch(node):
        calls.append(node)
        if node == 90 and calls.count(90) == 1:
            return "429"
        return TRADE_HTML if node in (89, 90) else "<html>no lots</html>"

    added = inv.seed_inactive_lots(7, profile, [89, 90, 91], fetch, sleep=lambda _s: None)
    known = inv.load_known(7)
    assert added == 1 and calls.count(90) == 2
    assert known["2"]["active"] is False and known["2"]["node_id"] == 89 and known["2"]["price"] == 25.5
    assert known["1"]["active"] is True


def test_seed_checks_own_categories_and_other_sections_of_the_same_games():
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("seed", Path("scripts/seed_inactive_lots.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    catalog = [{"game": "Steam", "section": "Аккаунты", "node": 89}, {"game": "Steam", "section": "Ключи", "node": 90},
               {"game": "Other", "section": "Аккаунты", "node": 500}]
    assert module.nodes_to_check([{"lot_id": 1, "node_id": 89}], catalog) == [89, 90]


def test_recently_checked_inactive_lot_needs_no_page_request(redis):
    import time as _time

    inv.save_known(7, {"2": {"lot_id": 2, "node_id": 89, "active": False, "checked_at": _time.time()}})
    lots = inv.merge_profile_lots(7, [], lambda node: pytest.fail("no page request expected"))
    assert [(lot["lot_id"], lot["active"]) for lot in lots] == [(2, False)]
    old = _time.time() - inv.RECHECK_AFTER - 1
    inv.save_known(7, {"2": {"lot_id": 2, "node_id": 89, "active": False, "checked_at": old}})
    assert inv.merge_profile_lots(7, [], lambda node: "<div class=\"user-link-name\"></div>", sleep=lambda _s: None) == []
