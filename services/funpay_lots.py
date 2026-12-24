from __future__ import annotations

import html
import json
import logging
import re
import threading
import time
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from database.models import FunPayAccount
from database.session import get_session_sync
from services.encryption_service import get_encryption_service

logger = logging.getLogger(__name__)

_PLATFORM_WORDS = {
    "pc", "пк", "ps", "ps3", "ps4", "ps5", "xbox", "switch", "steam",
    "origin", "epic", "windows", "win", "mac", "computer", "компьютер",
}
_PLATFORM_AVOID = (
    "android", "андроид", "ios", "айос", "mobile", "мобил", "телефон",
    "ps", "xbox", "switch", "nintendo", "playstation", "плейстейшн",
)
_EDITIONS = [
    ("ultimate", "ультимейт", "ультиматив"),
    ("collector", "коллекцион"),
    ("legendary", "легендар"),
    ("definitive", "дефинитив"),
    ("complete", "complet", "комплит", "полное", "полная"),
    ("premium", "премиум"),
    ("deluxe", "делюкс", "делюх"),
    ("gold", "голд", "золот"),
    ("standard", "standart", "стандарт", "обычн"),
]


def norm_title(text: str) -> str:
    text = (text or "").lower()
    text = re.sub(r"[^a-zа-яё0-9]+", " ", text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip()


def looks_like_platform(options: list[tuple[str, str]]) -> bool:
    if not options:
        return False
    hits = 0
    for _, label in options:
        low = (label or "").strip().lower()
        if any(word == low or word in low for word in _PLATFORM_WORDS):
            hits += 1
    return hits >= max(1, (len(options) + 1) // 2)


def get_fp_account(account_id: int):
    enc = get_encryption_service()
    with get_session_sync() as session:
        acc = session.query(FunPayAccount).filter_by(id=account_id).first()
        if not acc:
            return None
        from funpay_api.account import Account, parse_proxy
        golden_key = enc.decrypt(acc.golden_key_encrypted)
        proxy = None
        if acc.proxy_encrypted:
            proxy = parse_proxy(enc.decrypt(acc.proxy_encrypted))
        fp = Account(golden_key=golden_key, proxy=proxy)
        fp.get()
        return fp


def creation_progress_text(done: int, total: int, created: int, failed: int,
                            finished: bool = False, last_error: str = "", error_summary: str = "",
                            skipped: int = 0, existing: int = 0) -> str:
    total = max(1, int(total))
    done = min(max(0, int(done)), total)
    percent = int(done * 100 / total)
    filled = min(20, int(percent / 5))
    bar = "█" * filled + "░" * (20 - filled)
    title = "Создание завершено" if finished else "Создание лотов"
    text = (
        f"\U0001f3d7 <b>{title}</b>\n\n"
        f"<code>{bar}</code> <b>{percent}%</b>\n\n"
        f"Обработано: <code>{done}</code> / <code>{total}</code>\n"
        f"✅ Создано: <code>{created}</code>\n"
        f"❌ Ошибок: <code>{failed}</code>"
    )
    if skipped:
        text += f"\n⏭ Пропущено (мин. срок KOSell): <code>{skipped}</code>"
    if last_error:
        label = "Последняя ошибка"
        if str(last_error).startswith("status:"):
            label = "Статус"
            last_error = str(last_error)[7:].strip()
        text += f"\n\n{label}: <code>{html.escape(str(last_error)[:250])}</code>"
    if error_summary:
        text += f"\n\n<b>Причины ошибок:</b>\n{error_summary}"
    return text


class LotCreationStopped(Exception):
    pass


SLOT_LIMIT_TEXT = "На FunPay закончились места для активных лотов"


class SlotLimit(LotCreationStopped):
    pass


SITE_LIMIT_TEXT = "Много предложений на сайте — FunPay просит удалить ненужные лоты"


class SiteLimit(SlotLimit):
    def __init__(self) -> None:
        super().__init__(SITE_LIMIT_TEXT)


LOGGED_OUT_TEXT = "Аккаунт вышел из FunPay — обновите golden_key в настройках аккаунта"


class FunPayLoggedOut(LotCreationStopped):
    def __init__(self) -> None:
        super().__init__(LOGGED_OUT_TEXT)


def pick_option(name: str, options: list, game_name: str = "") -> str:
    pairs = []
    for option in options or []:
        if isinstance(option, dict):
            value = str(option.get("value") or "")
            label = str(option.get("text") or "")
        else:
            value = str(option[0] or "")
            label = str(option[1] or "")
        if value:
            pairs.append((value, label.strip()))
    if not pairs:
        return ""

    low = (name or "").lower()
    if "platform" in low or looks_like_platform(pairs):
        for value, label in pairs:
            if "steam" in label.lower():
                return value
        for value, label in pairs:
            label_low = label.lower()
            if ("windows" in label_low or "win" in label_low or "pc" in label_low or "пк" in label_low) and "epic" not in label_low:
                return value
        for value, label in pairs:
            label_low = label.lower()
            if "epic" not in label_low and "origin" not in label_low and not any(word in label_low for word in _PLATFORM_AVOID):
                return value
        return pairs[0][0]

    if "server" in low or low.endswith("[game]") or low == "game":
        game_tokens = set(norm_title(game_name).split())
        best_value = ""
        best_score = (0, 0.0, 0)
        for value, label in pairs:
            label_tokens = set(norm_title(label).split())
            if not label_tokens:
                continue
            intersect = len(game_tokens & label_tokens)
            score = intersect / len(label_tokens)
            label_low = label.lower()
            platform_score = 3 if "steam" in label_low else 2 if ("pc" in label_low or "пк" in label_low or "windows" in label_low) and "epic" not in label_low else 1
            if any(word in label_low for word in ("ps", "xbox", "switch", "epic", "playstation")):
                platform_score = -1
            key = (intersect, score, platform_score)
            if intersect and key > best_score:
                best_score = key
                best_value = value
        if best_value and best_score[1] >= 0.5:
            return best_value
        for word in ("steam", "pc", "пк"):
            for value, label in pairs:
                if word in label.lower():
                    return value
        return pairs[0][0]

    if "offer" in low or "type" in low:
        for value, label in pairs:
            label_low = label.lower()
            if "аренд" in label_low or "rent" in label_low:
                return value
        game_low = (game_name or "").lower()
        for variants in _EDITIONS:
            if any(key in game_low for key in variants):
                for value, label in pairs:
                    if any(key in label.lower() for key in variants):
                        return value
                break
        for word in ("стандарт", "standart", "standard", "обычн", "basic", "base"):
            for value, label in pairs:
                if word in label.lower():
                    return value
        return pairs[0][0]

    return pairs[0][0]


def readable_error(error: str) -> str:
    if not error:
        return "неизвестная ошибка"
    text = str(error)
    low = text.lower()
    if "много предложений" in low or "подождите" in low or "too many" in low:
        return "лимит создания лотов FunPay"
    try:
        match = re.search(r"\{.*\}", text, re.S)
        if match:
            data = json.loads(match.group(0))
            main = (data.get("error") or "").strip()
            parts = []
            for pair in data.get("errors") or []:
                if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                    parts.append(f"{pair[0]}: {pair[1]}")
            if parts:
                return (main + " — " if main and main != "Заполните все поля." else "") + "; ".join(parts)
            if main:
                return main
    except Exception as error:
        logger.debug("Optional operation failed: %s", type(error).__name__)
    return text[-180:]


def fill_missing_from_error(fields: dict, node_form: dict, error_text: str, game_name: str) -> bool:
    changed = False
    pairs = re.findall(r'\[\s*"([^"]+)"\s*,\s*"([^"]*)"\s*\]', error_text or "")
    selects = node_form.get("selects") or {}
    for field_name, _message in pairs:
        if fields.get(field_name):
            continue
        if field_name in selects:
            chosen = pick_option(field_name, selects[field_name].get("options") if isinstance(selects[field_name], dict) else selects[field_name], game_name)
            if chosen:
                fields[field_name] = chosen
                changed = True
        else:
            low = field_name.lower()
            if "level" in low or "уровен" in low:
                fields[field_name] = "1"
            elif "summary][en" in field_name:
                fields[field_name] = "RENTAL ACCOUNT INSTANT AUTO DELIVERY"
            elif "desc][en" in field_name:
                fields[field_name] = "Rent a licensed account with instant automatic delivery after payment."
            else:
                fields[field_name] = "1"
            changed = True
    return changed


def get_my_subcategory_lots(fp, subcategory_id: int) -> list[dict]:
    from funpay_api.exceptions import AuthenticationError

    path = f"lots/{int(subcategory_id)}/trade"
    try:
        response = fp.method("get", path, {"accept": "*/*"}, {}, raise_not_200=False)
    except AuthenticationError as error:
        if "golden_key" in str(error):
            raise FunPayLoggedOut() from error
        raise
    if response.status_code != 200:
        raise RuntimeError(f"FunPay не открыл список лотов: HTTP {response.status_code}")
    actual = urlsplit(response.url)
    origin = urlsplit(fp.BASE_URL)
    if (actual.scheme, actual.netloc, actual.path.rstrip("/")) != (
        origin.scheme, origin.netloc, f"/{path}",
    ):
        if "login" in actual.path.lower():
            raise FunPayLoggedOut()
        raise RuntimeError("FunPay не открыл ваши лоты в этом разделе (перенаправил на другую страницу)")
    parser = BeautifulSoup(response.content.decode(), "lxml")
    seller_list = parser.select_one(".content-lots-trade")
    if seller_list is None:
        raise RuntimeError("FunPay не показал список лотов продавца")
    csrf = parser.find("input", {"name": "csrf_token"})
    if csrf and csrf.get("value"):
        fp.csrf_token = csrf["value"]
    lots = []
    for offer in seller_list.find_all("a", class_="tc-item"):
        try:
            offer_id = offer.get("data-offer") or ""
            if not offer_id:
                href = offer.get("href", "")
                match = re.search(r"id=(\d+)", href)
                offer_id = match.group(1) if match else ""
            if not offer_id:
                continue
            lots.append({"id": int(offer_id)})
        except (TypeError, ValueError) as error:
            logger.debug(
                "skipped malformed FunPay lot while reading subcategory: %s",
                type(error).__name__,
            )
            continue
    return lots


def save_lot_fields(fp, fields: dict) -> tuple[bool, str]:
    headers = {
        "accept": "*/*",
        "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
        "x-requested-with": "XMLHttpRequest",
    }
    fields["csrf_token"] = getattr(fp, "csrf_token", "") or fields.get("csrf_token", "")
    fields["offer_id"] = str(fields.get("offer_id") or 0)
    fields.pop("offer", None)
    response = fp.method("post", "lots/offerSave", headers, fields, raise_not_200=False)
    if response.status_code != 200:
        return False, f"HTTP {response.status_code}: {response.text[:400]}"
    try:
        data = response.json()
    except Exception as error:
        logger.warning(
            "FunPay returned a non-JSON lot-save response: %s",
            type(error).__name__,
        )
        return False, response.text[:400]
    if "/premium/limit" in str(data.get("url") or ""):
        return False, SLOT_LIMIT_TEXT
    if data.get("error") or data.get("errors"):
        return False, json.dumps(data, ensure_ascii=False)
    return True, ""


def remove_new_lots(fp, subcategory_id: int, before_ids: set[int]) -> None:
    try:
        after = get_my_subcategory_lots(fp, subcategory_id)
    except Exception as error:
        logger.warning("could not list lots after a slot-limit refusal: %s", error)
        return
    for lot_id in {int(lot["id"]) for lot in after} - set(before_ids):
        try:
            fp.delete_lot(lot_id)
            logger.warning("removed lot #%s that FunPay kept hidden (slot limit)", lot_id)
        except Exception as error:
            logger.warning("could not remove hidden lot #%s: %s", lot_id, error)


def ensure_lot_on_sale(fp, lot_id: int, subcategory_id: int) -> None:
    from funpay_api.exceptions import OfferSlotLimitError

    try:
        info = fp.get_lot_info(int(lot_id), node_id=int(subcategory_id))
    except Exception as error:
        logger.warning("could not check new lot #%s: %s", lot_id, error)
        return
    if not info or info.get("active", True):
        return
    try:
        fp.set_lot_active(int(lot_id), True, node_id=int(subcategory_id))
        return
    except OfferSlotLimitError:
        fp.delete_lot(int(lot_id))
        raise SlotLimit(SLOT_LIMIT_TEXT)
    except Exception as error:
        fp.delete_lot(int(lot_id))
        raise RuntimeError(f"FunPay создал лот выключенным и не дал его включить: {error}") from error


PRICE_RETRY_DELAYS = (5, 15)
PRICE_RATE_LIMIT_DELAY = 30


def is_retryable_error(error: Exception) -> bool:
    text = str(error)
    low = text.lower()
    if "обновите страницу" in low or "ошибка запроса" in low:
        return True
    return bool(re.match(r"\s*Ошибка (429|5\d\d)\b", text))


def update_lot_price_with_retry(fp, lot_id: int, price: float, *, node_id, active, extra: dict,
                                     cancel_event: threading.Event | None = None, sleep=time.sleep,
                                     on_wait=None) -> None:
    attempts = len(PRICE_RETRY_DELAYS) + 1
    for attempt in range(attempts):
        try:
            fp.update_lot_price(lot_id, price, node_id=node_id, active=active, **extra)
            return
        except Exception as error:
            last_try = attempt + 1 >= attempts
            stopped = cancel_event is not None and cancel_event.is_set()
            if last_try or stopped or not is_retryable_error(error):
                raise
            delay = PRICE_RETRY_DELAYS[attempt]
            if re.match(r"\s*Ошибка 429\b", str(error)):
                delay = max(delay, PRICE_RATE_LIMIT_DELAY)
            logger.info("reprice: lot #%s refused (%s), retry in %ss", lot_id, str(error)[:60], delay)
            if on_wait is not None:
                on_wait(f"FunPay просит подождать: повтор лота #{lot_id} через {delay} с")
            sleep(delay)
