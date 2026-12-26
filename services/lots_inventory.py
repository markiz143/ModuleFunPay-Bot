from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable, Iterable

from services.redis_client import read_lasting, write_lasting

logger = logging.getLogger("services.lots_inventory")

KNOWN_TTL = 120 * 24 * 3600
MAX_NODES_PER_REFRESH = 25
MAX_NODES_FIRST_TIME = 15
NODE_PAUSE = 0.4
RECHECK_AFTER = 6 * 3600


def _key(account_id: int) -> str:
    return f"lots:known:{int(account_id)}"


def _redis():
    try:
        from services.redis_client import get_redis

        return get_redis()
    except Exception:
        return None


def _saved(client: Any, account_id: int) -> Any:
    return client.get(_key(account_id)) or read_lasting(_key(account_id))


def load_known(account_id: int) -> dict[str, dict]:
    client = _redis()
    if client is None:
        return {}
    try:
        raw: Any = _saved(client, account_id)
        if not raw:
            return {}
        data = json.loads(raw.decode() if isinstance(raw, bytes) else str(raw))
        return {str(k): v for k, v in data.items() if isinstance(v, dict)}
    except Exception as error:
        logger.info("known lots unavailable: %s", type(error).__name__)
        return {}


def save_known(account_id: int, known: dict[str, dict]) -> None:
    client = _redis()
    if client is None:
        return
    try:
        value = json.dumps(known, ensure_ascii=False)
        client.set(_key(account_id), value, ex=KNOWN_TTL)
        write_lasting(_key(account_id), value)
    except Exception as error:
        logger.info("known lots not saved: %s", type(error).__name__)


def parse_trade_page(html: str) -> dict[str, dict]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "lxml")
    if soup.select_one("div.user-link-name") is None and not soup.select("a.tc-item"):
        raise ValueError("not a trade page")
    result: dict[str, dict] = {}
    for item in soup.select("a.tc-item[data-offer]"):
        desc = item.select_one(".tc-desc-text")
        price_el = item.select_one(".tc-price")
        try:
            price = float(price_el.get("data-s")) if price_el is not None and price_el.get("data-s") else None
        except (TypeError, ValueError):
            price = None
        result[str(item.get("data-offer"))] = {
            "active": "warning" not in (item.get("class") or []),
            "description": desc.get_text(" ", strip=True) if desc else "",
            "price": price,
        }
    return result


def merge_profile_lots(account_id: int, profile_lots: list[dict], fetch_trade: Callable[[int], str],
                       sleep: Callable[[float], None] = time.sleep, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    known = load_known(account_id)
    profile_ids = {str(lot.get("lot_id")) for lot in profile_lots}
    missing: dict[int, list[dict]] = {}
    kept: list[dict] = []
    for lot_id, lot in known.items():
        if lot_id in profile_ids:
            continue
        if lot.get("active") is False and now - float(lot.get("checked_at") or 0) < RECHECK_AFTER:
            kept.append(lot)
            continue
        missing.setdefault(int(lot.get("node_id") or 0), []).append(lot)

    for index, (node, lots) in enumerate(sorted(missing.items())):
        if not node or index >= MAX_NODES_PER_REFRESH:
            kept += [dict(lot, active=False) for lot in lots]
            continue
        try:
            if index:
                sleep(NODE_PAUSE)
            trade = parse_trade_page(fetch_trade(node))
        except Exception as error:
            logger.info("trade page %s failed: %s", node, type(error).__name__)
            kept += [dict(lot, active=False) for lot in lots]
            continue
        for lot in lots:
            found = trade.get(str(lot.get("lot_id")))
            if found is None:
                continue
            updated = dict(lot, active=found["active"], checked_at=now)
            if found.get("price") is not None:
                updated["price"] = found["price"]
            if found.get("description"):
                updated["description"] = found["description"]
            kept.append(updated)

    result = [dict(lot, active=lot.get("active", True)) for lot in profile_lots] + kept
    save_known(account_id, {str(lot.get("lot_id")): lot for lot in result if lot.get("lot_id")})
    return result


def find_forgotten_lots(account_id: int, profile_lots: list[dict], nodes: Iterable[int],
                        fetch_trade: Callable[[int], str], sleep: Callable[[float], None] = time.sleep) -> None:
    """FunPay's profile has no switched-off lots: when nothing is remembered yet, look at the seller's own sections."""
    client = _redis()
    try:
        if client is None or _saved(client, account_id):
            return
    except Exception as error:
        logger.info("known lots unavailable: %s", type(error).__name__)
        return
    own = [int(lot.get("node_id") or 0) for lot in profile_lots]
    sections = [node for node in dict.fromkeys([*own, *nodes]) if node][:MAX_NODES_FIRST_TIME]
    currency = next((str(lot["currency"]) for lot in profile_lots if lot.get("currency")), "₽")
    known: dict[str, dict] = {}
    for index, node in enumerate(sections):
        if index:
            sleep(NODE_PAUSE)
        try:
            trade = parse_trade_page(fetch_trade(node))
        except Exception as error:
            logger.info("trade page %s failed: %s", node, type(error).__name__)
            continue
        for lot_id, info in trade.items():
            if not info["active"]:
                known[lot_id] = _switched_off(lot_id, node, info, currency)
    if known:
        save_known(account_id, known)


def _switched_off(lot_id: str, node: int, info: dict, currency: str) -> dict:
    return {
        "lot_id": int(lot_id), "node_id": int(node), "description": info["description"],
        "price": info["price"] or 0, "currency": currency, "active": False,
        "url": f"https://funpay.com/lots/offer?id={lot_id}", "checked_at": time.time(),
    }


def forget_lot(account_id: int, lot_id: int) -> None:
    known = load_known(account_id)
    if known.pop(str(lot_id), None) is not None:
        save_known(account_id, known)


def set_lot_active(account_id: int, lot: dict, active: bool) -> None:
    if not lot or not lot.get("lot_id"):
        return
    known = load_known(account_id)
    base = known.get(str(lot["lot_id"])) or lot
    if not base.get("node_id"):
        return
    known[str(lot["lot_id"])] = dict(base, active=active, checked_at=time.time())
    save_known(account_id, known)


def seed_inactive_lots(account_id: int, profile_lots: list[dict], nodes: list[int],
                       fetch_trade: Callable[[int], str], sleep: Callable[[float], None] = time.sleep,
                       pause: float = 1.0, on_progress: Callable[[int, int, int], None] | None = None) -> int:
    known = load_known(account_id)
    for lot in profile_lots:
        if lot.get("lot_id"):
            known.setdefault(str(lot["lot_id"]), dict(lot, active=True))
    currency = next((str(lot["currency"]) for lot in profile_lots if lot.get("currency")), "₽")
    added = 0
    for index, node in enumerate(nodes, start=1):
        html = None
        for wait in (0.0, 15.0, 45.0):
            if wait:
                sleep(wait)
            try:
                html = fetch_trade(int(node))
                if "429" not in html[:200]:
                    break
            except Exception as error:
                logger.info("seed: trade page %s failed: %s", node, type(error).__name__)
                html = None
        if html:
            try:
                for lot_id, info in parse_trade_page(html).items():
                    if info["active"] or lot_id in known:
                        continue
                    known[lot_id] = _switched_off(lot_id, node, info, currency)
                    added += 1
            except ValueError:
                pass
        if index % 25 == 0:
            save_known(account_id, known)
        if on_progress:
            on_progress(index, len(nodes), added)
        sleep(pause)
    save_known(account_id, known)
    return added
