import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import lot_publisher as lp
from telegram.keyboards.settings_lots_kb import LotsKeyboards


def _select(label, options, conditions=()):
    return {"label": label, "type": "select", "field_id": "", "required": False,
            "conditions": list(conditions), "options": [{"value": str(i + 1), "text": t} for i, t in enumerate(options)]}


def _ctrl(label, type_="text"):
    return {"label": label, "type": type_, "field_id": "", "required": False, "conditions": []}


KEYS_FORM = {
    "base_fields": {
        "csrf_token": "secret", "form_created_at": "1", "offer_id": "0", "node_id": "2562", "location": "",
        "deleted": "", "fields[summary][ru]": "", "fields[summary][en]": "", "fields[desc][ru]": "",
        "fields[desc][en]": "", "fields[payment_msg][ru]": "", "fields[payment_msg][en]": "",
        "fields[images]": "", "secrets": "", "price": "", "amount": "",
        "fields[platform]": "", "fields[type]": "", "fields[method]": "", "fields[region]": "", "fields[region2]": "",
    },
    "selects": {
        "fields[platform]": _select("Платформа", ["PC", "PS"]),
        "fields[type]": _select("Тип издания", ["Standard Edition", "Deluxe Edition"]),
        "fields[method]": _select("Способ получения", ["Цифровой ключ", "Подарком"]),
        "fields[region]": _select("Регион", ["Россия", "Турция"]),
        "fields[region2]": _select("Регион", ["Россия", "Global"]),
    },
    "controls": {
        "auto_delivery": {**_ctrl("Автоматическая выдача", "checkbox"), "options": [{"value": "on", "text": "x"}]},
        "secrets": _ctrl("Товары", "textarea"),
        "price": _ctrl("Цена за 1 шт."),
        "amount": _ctrl("Наличие"),
        "active": {**_ctrl("Активное", "checkbox"), "options": [{"value": "on", "text": "x"}]},
    },
    "field_defs": [
        {"id": "platform", "type": 5, "conditions": []},
        {"id": "type", "type": 4, "conditions": []},
        {"id": "method", "type": 5, "conditions": [{"id": "platform", "list": ["pc"]}]},
        {"id": "region", "type": 5, "conditions": [{"id": "method", "list": ["подарком"]}]},
        {"id": "region2", "type": 5, "conditions": [{"id": "method", "list": ["цифровой ключ"]}]},
        {"id": "summary", "type": 2, "conditions": []},
        {"id": "desc", "type": 3, "conditions": []},
        {"id": "payment_msg", "type": 3, "conditions": []},
        {"id": "images", "type": 6, "conditions": []},
    ],
    "has_amount": True,
}

ITEMS_FORM = {
    "base_fields": {"csrf_token": "x", "node_id": "1", "fields[name][ru]": "", "fields[name][en]": "",
                    "fields[grade]": "", "price": "", "amount": "", "fields[images]": "", "server_id": ""},
    "selects": {"fields[grade]": _select("Ранг", ["Без ранга", "D"]), "server_id": _select("Сервер", ["Aden", "Cadmus"])},
    "controls": {"fields[name][ru]": _ctrl("Название"), "fields[name][en]": _ctrl("Name"),
                 "price": _ctrl("Цена за 1 шт."), "amount": _ctrl("Наличие")},
    "field_defs": [{"id": "grade", "type": 5, "conditions": []}, {"id": "name", "type": 2, "conditions": []},
                   {"id": "images", "type": 6, "conditions": []}],
}

ACCOUNTS_FORM = {
    "base_fields": {"csrf_token": "x", "node_id": "1343", "fields[summary][ru]": "", "fields[summary][en]": "",
                    "fields[desc][ru]": "", "fields[desc][en]": "", "price": "", "deactivate_after_sale": "on"},
    "selects": {}, "controls": {"price": _ctrl("Цена")},
    "field_defs": [{"id": "summary", "type": 2, "conditions": []}, {"id": "desc", "type": 3, "conditions": []}],
}


def keys_spec():
    return lp.build_spec(2562, "Ключи игры", KEYS_FORM)


def pc_key(text):
    return {"v": "1" if text in {"PC", "Цифровой ключ"} else "2", "t": text}


@pytest.mark.parametrize("raw, expected", [
    ("https://funpay.com/lots/4187/", ("lots", 4187)),
    ("funpay.com/lots/4187", ("lots", 4187)),
    ("4187", ("lots", 4187)),
    ("https://funpay.com/chips/87/", ("chips", 87)),
    ("https://funpay.com/lots/offer?id=123", None),
    ("привет", None),
])
def test_category_link_parsing(raw, expected):
    assert lp.parse_category_link(raw) == expected


def test_spec_keeps_form_order_and_skips_own_fields():
    spec = keys_spec()
    assert [p["id"] for p in spec["params"]] == ["platform", "type", "method", "region", "region2"]
    assert "csrf_token" not in spec["base"]
    assert spec["title"] == "summary" and spec["has_desc"] and spec["has_secrets"] and spec["has_images"]
    assert spec["price_label"] == "Цена за 1 шт."


def test_dependent_fields_appear_only_after_the_right_choice():
    spec = keys_spec()
    answers: dict = {}
    assert lp.next_question(spec, answers) == "p:fields[platform]"
    answers["p:fields[platform]"] = {"v": "2", "t": "PS"}
    answers["p:fields[type]"] = {"v": "1", "t": "Standard Edition"}
    assert lp.next_question(spec, answers) == "title_ru"
    answers["p:fields[platform]"] = pc_key("PC")
    assert lp.next_question(spec, answers) == "p:fields[method]"
    answers["p:fields[method]"] = pc_key("Цифровой ключ")
    assert lp.next_question(spec, answers) == "p:fields[region2]"


def test_auto_delivery_replaces_amount_and_counts_items():
    spec = keys_spec()
    answers = {"p:fields[platform]": {"v": "2", "t": "PS"}, "p:fields[type]": "", "title_ru": "Ключ",
               "title_en": "", "desc_ru": "", "desc_en": "", "price": 250.0}
    assert lp.next_question(spec, answers) == "ad"
    answers["ad"] = True
    assert lp.next_question(spec, answers) == "secrets"
    answers["secrets"] = "AAA-1\nBBB-2\n\nCCC-3"
    assert lp.next_question(spec, answers) == "images"
    answers["images"] = []
    assert lp.next_question(spec, answers) is None

    fields = lp.build_fields(spec, answers, [11, 12], "tok")
    assert fields["auto_delivery"] == "on"
    assert fields["amount"] == "3"
    assert fields["fields[images]"] == "11,12"
    assert fields["fields[method]"] == "" and fields["fields[region2]"] == ""
    assert fields["fields[platform]"] == "2"
    assert fields["price"] == "250" and fields["active"] == "on" and fields["node_id"] == "2562"
    assert fields["offer_id"] == "0" and fields["csrf_token"] == "tok"


def test_without_auto_delivery_amount_is_asked_and_sent():
    spec = keys_spec()
    answers = {"p:fields[platform]": {"v": "2", "t": "PS"}, "p:fields[type]": "", "title_ru": "Ключ",
               "title_en": "Key", "desc_ru": "Описание", "desc_en": "", "price": 99.5, "ad": False}
    assert lp.next_question(spec, answers) == "amount"
    answers.update(amount=7, images=[])
    fields = lp.build_fields(spec, answers, [], "t")
    assert "auto_delivery" not in fields and fields["secrets"] == ""
    assert fields["amount"] == "7" and fields["price"] == "99.50"
    assert fields["fields[summary][en]"] == "Key" and fields["fields[desc][ru]"] == "Описание"


def test_items_category_uses_name_fields_and_accounts_have_no_amount():
    items = lp.build_spec(1, "Предметы", ITEMS_FORM)
    assert items["title"] == "name" and not items["has_desc"] and not items["has_secrets"]
    assert [p["name"] for p in items["params"]] == ["server_id", "fields[grade]"]
    fields = lp.build_fields(items, {"p:server_id": {"v": "2", "t": "Cadmus"}, "p:fields[grade]": {"v": "2", "t": "D"},
                                     "title_ru": "Меч", "title_en": "", "price": 10, "amount": 2, "images": []}, [], "t")
    assert fields["fields[name][ru]"] == "Меч" and fields["fields[grade]"] == "2" and fields["amount"] == "2"
    assert fields["server_id"] == "2"

    accounts = lp.build_spec(1343, "Аккаунты", ACCOUNTS_FORM)
    assert lp.question_keys(accounts, {}) == ["title_ru", "title_en", "desc_ru", "desc_en", "price"]
    fields = lp.build_fields(accounts, {"title_ru": "Акк", "price": 500.0}, [], "t")
    assert "amount" not in fields and "deactivate_after_sale" not in fields


@pytest.mark.parametrize("raw, expected", [
    ("Купить Days Gone - ключ Steam PC, PS / Биржа FunPay", "Days Gone - ключ Steam PC, PS"),
    ("Услуги Claude / FunPay", "Услуги Claude"),
    ("  Предметы Lineage 2 (RU) ", "Предметы Lineage 2 (RU)"),
])
def test_category_name_is_cleaned(raw, expected):
    assert lp.clean_category_name(raw) == expected


def test_unknown_category_is_refused():
    with pytest.raises(lp.PublishError):
        lp.build_spec(99999999, "", {"base_fields": {"query": ""}, "selects": {}, "controls": {}, "field_defs": []})


def test_text_validation():
    assert lp.validate_text("price", "3 000,50") == (3000.5, "")
    assert lp.validate_text("price", "0")[0] is None
    assert lp.validate_text("amount", "abc")[0] is None
    assert lp.validate_text("title_en", "Тест")[0] is None
    assert lp.validate_text("title_ru", "x" * (lp.SUMMARY_MAX + 1))[0] is None
    assert lp.validate_text("secrets", "\n  \n")[0] is None


def test_funpay_errors_become_readable():
    raw = '{"error": true, "errors": {"fields[method]": "Заполните поле «Способ получения»"}}'
    assert lp.friendly_error(raw) == "Заполните поле «Способ получения»"


def test_publish_uploads_pictures_and_saves(monkeypatch):
    saved = {}
    monkeypatch.setattr("services.funpay_lots.save_lot_fields",
                        lambda fp, fields: saved.update(fields) or (True, ""))
    fp = SimpleNamespace(csrf_token="tok", upload_image=lambda data, type_: {b"a": 5, b"b": 6}[data])
    spec = lp.build_spec(1, "Предметы", ITEMS_FORM)
    ok, error, key = lp.publish(fp, spec, {"p:server_id": "", "p:fields[grade]": "", "title_ru": "Меч", "title_en": "", "price": 10,
                                      "amount": 1, "images": ["f1", "f2"]}, [b"a", b"b"])
    assert ok and error == "" and key is None
    assert saved["fields[images]"] == "5,6" and saved["csrf_token"] == "tok"


def test_button_is_shown_to_everyone_by_default():
    callbacks = [b.callback_data for row in LotsKeyboards.lots_menu(7, False, 0).inline_keyboard for b in row]
    assert "set_pub:7" in callbacks


@pytest.mark.asyncio
async def test_wizard_link_parameters_preview_edit_and_publish(monkeypatch):
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    from telegram.handlers.settings import lot_publish as h
    from telegram.states import LotPublishSG

    state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=5, user_id=5))
    account = SimpleNamespace(id=10)
    monkeypatch.setattr(h, "_owned_account", AsyncMock(return_value=account))
    monkeypatch.setattr(h.lp, "recent_categories", lambda _a: [{"node": 1343, "name": "Аккаунты"}])
    remembered = []
    monkeypatch.setattr(h.lp, "remember_category", lambda a, n, name: remembered.append((a, n, name)))
    monkeypatch.setattr("telegram.handlers.settings.lots_products._get_fp_account", lambda _acc: object())
    monkeypatch.setattr(h.lp, "load_spec", lambda _fp, node: lp.build_spec(node, "Ключи игры", KEYS_FORM))
    published = {}

    def fake_publish(_fp, spec, answers, images):
        published.update(answers=answers, images=images)
        return True, "", None

    monkeypatch.setattr(h.lp, "publish", fake_publish)

    bot = AsyncMock()
    screens = []

    async def edit_message_text(text, **kwargs):
        screens.append((text, kwargs.get("reply_markup")))

    bot.edit_message_text.side_effect = edit_message_text

    def buttons():
        return [(b.text, b.callback_data) for row in screens[-1][1].inline_keyboard for b in row]

    def message(text="", **extra):
        fields = {"text": text, "caption": None, "document": None, "photo": None, "chat": SimpleNamespace(id=5),
                  "from_user": SimpleNamespace(id=5), "message_id": 99}
        return SimpleNamespace(**{**fields, **extra})

    monkeypatch.setattr(h, "Message", SimpleNamespace)
    msg = SimpleNamespace(edit_text=AsyncMock(), chat=SimpleNamespace(id=5), message_id=77)
    callback = SimpleNamespace(data="set_pub:10", from_user=SimpleNamespace(id=5), answer=AsyncMock(), message=msg)

    await h.start(callback, state)
    first = msg.edit_text.await_args
    assert "funpay.com/lots/4187/" in first.args[0]
    assert any(b.callback_data == "set_pub:rc:10:1343" for row in first.kwargs["reply_markup"].inline_keyboard
               for b in row)

    await h.on_link(message("https://funpay.com/chips/87/"), bot, state)
    assert "временно не поддерживаются" in screens[-1][0]

    await h.on_link(message("https://funpay.com/lots/2562/"), bot, state)
    assert remembered == [(10, 2562, "Ключи игры")]
    assert "Платформа" in screens[-1][0] and ("PC", "set_pub:o:10:0") in buttons()

    async def press(data):
        callback.data = data
        await h.on_button(callback, bot, state)

    assert not any(data == "set_pub:sk:10" for _text, data in buttons())
    await press("set_pub:sk:10")
    assert "Платформа" in screens[-1][0] and "p:fields[platform]" not in (await state.get_data())["pub_answers"]
    await press("set_pub:o:10:0")
    await press("set_pub:o:10:0")
    assert "Способ получения" in screens[-1][0]
    await press("set_pub:o:10:1")
    assert "Регион" in screens[-1][0]
    await press("set_pub:o:10:1")
    await h.on_input(message("Ключ игры"), bot, state)
    assert not any(data == "set_pub:sk:10" for _text, data in buttons())
    await press("set_pub:sk:10")
    assert "Название (EN)" in screens[-1][0]
    await h.on_input(message("Игровой ключ"), bot, state)
    assert "русских букв" in screens[-1][0]
    await h.on_input(message("Game key"), bot, state)
    await h.on_input(message("Описание"), bot, state)
    await h.on_input(message("Description"), bot, state)
    await h.on_input(message("abc"), bot, state)
    assert "Введите цену числом" in screens[-1][0]
    await h.on_input(message("350"), bot, state)
    await press("set_pub:ad:10:0")
    await h.on_input(message("4"), bot, state)
    assert await state.get_state() == LotPublishSG.images.state
    await h.on_image(message(photo=[SimpleNamespace(file_id="small"), SimpleNamespace(file_id="big")]), bot, state)
    assert ("✅ Готово", "set_pub:imgok:10") in buttons()
    await press("set_pub:imgok:10")

    preview = screens[-1][0]
    assert "Проверьте лот" in preview and "Турция" in preview and "350 ₽" in preview
    assert "Наличие: <code>4 шт.</code>" in preview and "Картинки: <code>1</code>" in preview

    await press("set_pub:ed:10")
    price_button = next(data for text, data in buttons() if text == "💰 Цена")
    await press(price_button)
    assert ("‹ К предпросмотру", "set_pub:pv:10") in buttons()
    await h.on_input(message("400"), bot, state)
    assert "400 ₽" in screens[-1][0] and "Турция" in screens[-1][0]

    bot.download = AsyncMock(side_effect=lambda file_id, destination: io.BytesIO(b"img-" + file_id.encode()))
    await press("set_pub:go:10")
    assert published["answers"]["price"] == 400.0
    assert published["answers"]["p:fields[region]"] == {"v": "2", "t": "Турция"}
    assert published["images"] == [b"img-big"]
    assert "Лот выставлен" in msg.edit_text.await_args.args[0]
    assert await state.get_state() is None


CATALOG_HTML = """
<div class="promo-game-item"><div class="game-title" data-id="1"><a href="https://funpay.com/lots/3172/">Claude</a></div>
<ul class="list-inline" data-id="1"><li><a href="https://funpay.com/lots/3172/">Аккаунты</a></li>
<li><a href="https://funpay.com/lots/4234/">Токены</a></li><li><a href="https://funpay.com/lots/4187/">Услуги</a></li>
<li><a href="https://funpay.com/lots/3173/">Подписка</a></li></ul></div>
<div class="promo-game-item"><div class="game-title" data-id="2"><a href="https://funpay.com/chips/9/">GTA 5 Online</a></div>
<ul class="list-inline" data-id="2"><li><a href="https://funpay.com/chips/9/">Деньги</a></li>
<li><a href="https://funpay.com/lots/1001/">Аккаунты</a></li><li><a href="https://funpay.com/lots/1002/">Ключи</a></li></ul></div>
<div class="promo-game-item"><div class="game-title" data-id="3"><a href="https://funpay.com/lots/1101/">GTA 5 RP, SAMP</a></div>
<ul class="list-inline" data-id="3"><li><a href="https://funpay.com/lots/1101/">Аккаунты</a></li></ul></div>
<div class="promo-game-item"><div class="game-title" data-id="4"><a href="https://funpay.com/lots/2001/">Subnautica</a></div>
<ul class="list-inline" data-id="4"><li><a href="https://funpay.com/lots/2001/">Аккаунты</a></li>
<li><a href="https://funpay.com/lots/2002/">Ключи</a></li></ul></div>
<div class="promo-game-item"><div class="game-title" data-id="5"><a href="https://funpay.com/lots/3001/">Brawlhalla</a></div>
<ul class="list-inline" data-id="5"><li><a href="https://funpay.com/lots/3001/">Донат</a></li></ul></div>
<div class="promo-game-item"><div class="game-title" data-id="6"><a href="https://funpay.com/lots/3101/">Brawl Stars</a></div>
<ul class="list-inline" data-id="6"><li><a href="https://funpay.com/lots/3101/">Донат</a></li>
<li><a href="https://funpay.com/lots/3102/">Brawl Pass</a></li></ul></div>
<div class="promo-game-item"><div class="game-title" data-id="7"><a href="https://funpay.com/lots/4001/">Spotify</a></div>
<ul class="list-inline" data-id="7"><li><a href="https://funpay.com/lots/4001/">Аккаунты</a></li>
<li><a href="https://funpay.com/lots/4002/">Premium</a></li></ul></div>
"""


def test_catalog_keeps_lots_and_skips_currency():
    from services import lot_category_search as lcs

    catalog = lcs.parse_catalog(CATALOG_HTML)
    assert {"game": "Claude", "section": "Подписка", "node": 3173} in catalog
    assert all(item["node"] != 9 for item in catalog)


@pytest.mark.parametrize("query, expected", [
    ("Claude аккаунт", "Claude → Аккаунты"),
    ("Клод подписка Max x5", "Claude → Подписка"),
    ("аренда аккаунта GTA 5", "GTA 5 Online → Аккаунты"),
    ("аренда аккаунта Subnautica 2", "Subnautica → Аккаунты"),
    ("ключ гта5", "GTA 5 Online → Ключи"),
    ("донат бравл старс", "Brawl Stars → Донат"),
    ("спотифай премиум", "Spotify → Premium"),
])
def test_plain_words_find_the_category(query, expected):
    from services import lot_category_search as lcs

    matches = lcs.search(lcs.parse_catalog(CATALOG_HTML), query)
    assert matches and matches[0].label == expected


def test_nothing_found_for_unknown_words():
    from services import lot_category_search as lcs

    assert lcs.search(lcs.parse_catalog(CATALOG_HTML), "абвгд") == []
    assert lcs.search(lcs.parse_catalog(CATALOG_HTML), "аренда аккаунта") == []


@pytest.mark.asyncio
async def test_wizard_suggests_a_category_from_words(monkeypatch):
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    from services import lot_category_search as lcs
    from telegram.handlers.settings import lot_publish as h
    from telegram.states import LotPublishSG

    state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=5, user_id=5))
    await state.set_state(LotPublishSG.link)
    await state.update_data(pub_account_id=10, pub_prompt_id=77)
    monkeypatch.setattr(h, "Message", SimpleNamespace)
    monkeypatch.setattr(h, "_owned_account", AsyncMock(return_value=SimpleNamespace(id=10)))
    monkeypatch.setattr(h.lp, "recent_categories", lambda _a: [])
    monkeypatch.setattr("telegram.handlers.settings.lots_products._get_fp_account", lambda _acc: object())
    monkeypatch.setattr(h.lcs, "get_catalog", lambda _fp: lcs.parse_catalog(CATALOG_HTML))
    loaded = []
    monkeypatch.setattr(h, "_load_category", AsyncMock(side_effect=lambda *a: loaded.append(a[-1])))
    bot = AsyncMock()
    screens = []
    bot.edit_message_text.side_effect = lambda text, **kw: screens.append((text, kw.get("reply_markup")))
    message = SimpleNamespace(text="Клод подписка Max x5", chat=SimpleNamespace(id=5), from_user=SimpleNamespace(id=5),
                              message_id=99)

    await h.on_link(message, bot, state)
    text, markup = screens[-1]
    assert "Claude → Подписка" in text and "Выставляем сюда?" in text
    buttons = [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]
    assert ("✅ Да, сюда", "set_pub:rc:10:3173") in buttons and ("🔀 Другие варианты", "set_pub:alt:10") in buttons

    callback = SimpleNamespace(data="set_pub:alt:10", from_user=SimpleNamespace(id=5), answer=AsyncMock(),
                               message=SimpleNamespace(chat=SimpleNamespace(id=5), message_id=77))
    await h.on_button(callback, bot, state)
    alternatives = [b.callback_data for row in screens[-1][1].inline_keyboard for b in row]
    assert "set_pub:rc:10:3172" in alternatives

    callback.data = "set_pub:rc:10:3173"
    await h.on_button(callback, bot, state)
    assert loaded == [3173]


def test_description_over_30_lines_is_refused_before_funpay():
    ok = "\n".join(f"строка {i}" for i in range(lp.DESC_MAX_LINES))
    assert lp.validate_text("desc_ru", ok) == (ok, "")
    value, error = lp.validate_text("desc_en", "\n\n".join(f"line {i}" for i in range(16)))
    assert value is None and error == "Слишком много строк: 31"


def test_funpay_field_error_points_to_the_question():
    spec = keys_spec()
    raw = '{"done": false, "error": "Заполните все поля.", "errors": [["fields[desc][ru]", "Слишком много строк."]]}'
    assert lp.error_key(spec, raw) == "desc_ru"
    assert lp.error_key(spec, '{"errors": [["fields[platform]", "x"]]}') == "p:fields[platform]"
    assert lp.error_key(spec, '{"errors": [["price", "Укажите цену."]]}') == "price"
    assert lp.error_key(spec, "not json") is None


def test_edit_screen_has_no_cancel_and_cancel_elsewhere_asks_first():
    from telegram.handlers.settings import lot_publish as h

    data = {"pub_spec": keys_spec(), "pub_answers": {}, "pub_q": "p:fields[platform]", "pub_backup": None}
    plain = [b.callback_data for row in h.question_screen(10, data)[1].inline_keyboard for b in row]
    assert "set_pub:cx:10" in plain and "set_lp:10" not in plain
    editing = [b.callback_data for row in h.question_screen(10, dict(data, pub_backup={"answers": {}, "images": []}))[1]
               .inline_keyboard for b in row]
    assert "set_pub:pv:10" in editing and "set_pub:cx:10" not in editing and "set_lp:10" not in editing
    confirm = [b.callback_data for row in h.cancel_confirm_kb(10).inline_keyboard for b in row]
    assert confirm == ["set_lp:10", "set_pub:pv:10"]


@pytest.mark.asyncio
async def test_failed_publish_offers_to_fix_exactly_the_bad_field(monkeypatch):
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    from telegram.handlers.settings import lot_publish as h

    spec = lp.build_spec(1343, "Аккаунты", ACCOUNTS_FORM)
    answers = {"title_ru": "Акк", "title_en": "Acc", "desc_ru": "Описание", "desc_en": "Desc", "price": 500.0}
    state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=5, user_id=5))
    monkeypatch.setattr("telegram.handlers.settings.lots_products._get_fp_account", lambda _acc: object())
    monkeypatch.setattr(h.lp, "publish", lambda *_a: (False, "Слишком много строк.", "desc_ru"))
    msg = SimpleNamespace(edit_text=AsyncMock(), chat=SimpleNamespace(id=5))

    await h._publish(AsyncMock(), msg, state, SimpleNamespace(id=10), spec, answers, [])

    text = msg.edit_text.await_args.args[0]
    assert "Поле: <b>Описание (RU)</b>" in text and "Слишком много строк." in text
    first = msg.edit_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
    assert first.text == "✏️ Исправить: Описание (RU)"
    assert first.callback_data == f"set_pub:e:10:{lp.question_keys(spec, answers).index('desc_ru')}"
