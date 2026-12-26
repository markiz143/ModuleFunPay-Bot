from __future__ import annotations

import json
import logging
import math
import re
import time
from typing import Any

logger = logging.getLogger("services.lot_publisher")

SUMMARY_MAX = 100
DESC_MAX = 5000
DESC_MAX_LINES = 30
MAX_IMAGES = 5
RECENT_LIMIT = 5
RECENT_TTL = 180 * 24 * 3600
CYRILLIC = re.compile(r"[Ѐ-ӿ]")

_LOTS_LINK = re.compile(r"(?:^|funpay\.com/(?:en/|uk/)?|^/)lots/([0-9]{1,9})(?![0-9])", re.I)
_CHIPS_LINK = re.compile(r"(?:^|funpay\.com/(?:en/|uk/)?|^/)chips/([0-9]{1,9})(?![0-9])", re.I)
_OFFER_LINK = re.compile(r"lots/offer(?:Edit)?\?", re.I)

_OWN_FIELDS = {"price", "amount", "active", "auto_delivery", "secrets", "deactivate_after_sale", "query"}
_TEXT_GROUPS = ("summary", "name", "desc", "payment_msg")


class PublishError(Exception):
    pass


def parse_category_link(text: str) -> tuple[str, int] | None:
    raw = (text or "").strip()
    if _OFFER_LINK.search(raw):
        return None
    match = _CHIPS_LINK.search(raw)
    if match:
        return "chips", int(match.group(1))
    match = _LOTS_LINK.search(raw)
    if match:
        return "lots", int(match.group(1))
    if re.fullmatch(r"[0-9]{1,9}", raw):
        return "lots", int(raw)
    return None


def category_url(node_id: int) -> str:
    return f"https://funpay.com/lots/{int(node_id)}/"


def _field_id(name: str) -> str:
    match = re.match(r"fields\[([^\]]+)\]", name)
    return match.group(1) if match else name


def build_spec(node_id: int, name: str, form: dict) -> dict:
    base = {k: v for k, v in (form.get("base_fields") or {}).items() if k != "csrf_token"}
    if form.get("access_denied"):
        raise PublishError(
            "У вас нет доступа к этому разделу, поэтому бот не может выставить лот.\n"
            "FunPay пускает сюда только продавцов, прошедших видео-собеседование. "
            "Чтобы пройти его, напишите в поддержку FunPay."
        )
    if "price" not in base:
        raise PublishError("Такого раздела нет или в нём нельзя выставить лот.")
    selects = form.get("selects") or {}
    controls = form.get("controls") or {}
    conditions_by_id = {str(d.get("id")): list(d.get("conditions") or []) for d in form.get("field_defs") or []}

    params: list[dict] = []
    seen: set[str] = set()
    every = list(dict.fromkeys(list(selects) + list(controls) + list(base)))
    ordered = [n for d in form.get("field_defs") or [] for n in every if _field_id(n) == str(d.get("id"))]
    ordered += [n for n in every if n not in ordered]
    ordered = [n for n in ordered if n in selects and not n.startswith("fields[")] +         [n for n in ordered if n.startswith("fields[")]
    for field in ordered:
        if field in seen or field in _OWN_FIELDS:
            continue
        fid = _field_id(field)
        if fid in _TEXT_GROUPS or fid == "images":
            continue
        seen.add(field)
        if field in selects:
            meta = selects[field]
            options = [{"v": o["value"], "t": o["text"]} for o in meta.get("options") or [] if o.get("value") != ""]
            if not options:
                continue
            params.append({"name": field, "id": fid, "label": meta.get("label") or fid, "kind": "select",
                           "options": options, "conditions": conditions_by_id.get(fid, meta.get("conditions") or [])})
            continue
        meta = controls.get(field)
        if not meta:
            continue
        kind = meta.get("type") or "text"
        if kind in {"radio"}:
            options = [{"v": o["value"], "t": o["text"]} for o in meta.get("options") or []]
            params.append({"name": field, "id": fid, "label": meta.get("label") or fid, "kind": "select",
                           "options": options, "conditions": conditions_by_id.get(fid, [])})
        elif kind == "checkbox":
            params.append({"name": field, "id": fid, "label": meta.get("label") or fid, "kind": "check",
                           "options": [{"v": (meta.get("options") or [{"v": "on"}])[0].get("value", "on"),
                                        "t": "Да"}],
                           "conditions": conditions_by_id.get(fid, [])})
        elif kind in {"text", "number", "textarea"}:
            params.append({"name": field, "id": fid, "label": meta.get("label") or fid, "kind": "text",
                           "options": [], "conditions": conditions_by_id.get(fid, [])})

    title_group = "summary" if "fields[summary][ru]" in base else ("name" if "fields[name][ru]" in base else "")
    price_label = (controls.get("price") or {}).get("label") or "Цена"
    return {
        "node": int(node_id),
        "name": name or f"Раздел {node_id}",
        "base": base,
        "params": params,
        "title": title_group,
        "has_desc": "fields[desc][ru]" in base,
        "has_amount": "amount" in base,
        "has_secrets": "secrets" in base or "secrets" in controls,
        "has_images": "fields[images]" in base,
        "price_label": price_label,
    }


def param_index(spec: dict) -> dict[str, dict]:
    return {p["id"]: p for p in spec["params"]}


def is_visible(param: dict, spec: dict, answers: dict) -> bool:
    by_id = param_index(spec)
    for cond in param.get("conditions") or []:
        parent = by_id.get(str(cond.get("id")))
        if parent is None:
            continue
        if not is_visible(parent, spec, answers):
            return False
        chosen = answers.get(f"p:{parent['name']}")
        if not isinstance(chosen, dict):
            return False
        allowed = {str(x).strip().lower() for x in cond.get("list") or []}
        if str(chosen.get("t", "")).strip().lower() not in allowed and str(chosen.get("v", "")).lower() not in allowed:
            return False
    return True


def question_keys(spec: dict, answers: dict) -> list[str]:
    keys = [f"p:{p['name']}" for p in spec["params"] if is_visible(p, spec, answers)]
    if spec.get("title"):
        keys += ["title_ru", "title_en"]
    if spec.get("has_desc"):
        keys += ["desc_ru", "desc_en"]
    keys.append("price")
    if spec.get("has_secrets"):
        keys.append("ad")
        if answers.get("ad"):
            keys.append("secrets")
    if spec.get("has_amount") and not (spec.get("has_secrets") and answers.get("ad")):
        keys.append("amount")
    if spec.get("has_images"):
        keys.append("images")
    return keys


def next_question(spec: dict, answers: dict) -> str | None:
    for key in question_keys(spec, answers):
        if key not in answers:
            return key
    return None


def param_by_key(spec: dict, key: str) -> dict | None:
    if not key.startswith("p:"):
        return None
    name = key[2:]
    return next((p for p in spec["params"] if p["name"] == name), None)


def validate_text(key: str, raw: str) -> tuple[Any, str]:
    text = (raw or "").strip()
    if key in {"price"}:
        try:
            value = round(float(text.replace(" ", "").replace(",", ".").rstrip("₽")), 2)
        except ValueError:
            return None, "Введите цену числом, например 300."
        if not math.isfinite(value):
            return None, "Введите цену числом, например 300."
        if value <= 0:
            return None, "Цена должна быть больше нуля."
        return value, ""
    if key == "amount":
        try:
            value = int(text.replace(" ", ""))
        except ValueError:
            return None, "Введите количество целым числом, например 10."
        if value < 1:
            return None, "Количество должно быть не меньше 1."
        return value, ""
    if key == "secrets":
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not lines:
            return None, "Отправьте хотя бы один товар — каждый с новой строки."
        return "\n".join(lines), ""
    if not text:
        return None, "Текст не может быть пустым."
    limit = SUMMARY_MAX if key.startswith("title") else DESC_MAX if key.startswith("desc") else 500
    if len(text) > limit:
        return None, f"Слишком длинно: {len(text)} символов, можно до {limit}."
    if key.endswith("_en") and CYRILLIC.search(text):
        return None, "В английском тексте не должно быть русских букв."
    lines = len(text.splitlines())
    if key.startswith("desc") and lines > DESC_MAX_LINES:
        return None, f"Слишком много строк: {lines}"
    return text, ""


def secrets_count(secrets: str) -> int:
    return len([line for line in (secrets or "").splitlines() if line.strip()])


def build_fields(spec: dict, answers: dict, image_ids: list[int], csrf_token: str) -> dict:
    fields = dict(spec["base"])
    for key in ("location", "deleted", "fields[payment_msg][ru]", "fields[payment_msg][en]"):
        fields.setdefault(key, "")
    for param in spec["params"]:
        answer = answers.get(f"p:{param['name']}")
        visible = is_visible(param, spec, answers)
        if param["kind"] == "check":
            fields.pop(param["name"], None)
            if visible and isinstance(answer, dict):
                fields[param["name"]] = answer.get("v") or "on"
            continue
        if not visible or answer in (None, ""):
            fields[param["name"]] = ""
        elif isinstance(answer, dict):
            fields[param["name"]] = answer.get("v", "")
        else:
            fields[param["name"]] = str(answer)
    group = spec.get("title")
    if group:
        fields[f"fields[{group}][ru]"] = answers.get("title_ru") or ""
        fields[f"fields[{group}][en]"] = answers.get("title_en") or ""
    if spec.get("has_desc"):
        fields["fields[desc][ru]"] = answers.get("desc_ru") or ""
        fields["fields[desc][en]"] = answers.get("desc_en") or ""
    price = float(answers["price"])
    fields["price"] = f"{int(price)}" if price.is_integer() else f"{price:.2f}"
    if spec.get("has_secrets"):
        fields.pop("auto_delivery", None)
        fields["secrets"] = ""
        if answers.get("ad"):
            fields["auto_delivery"] = "on"
            fields["secrets"] = answers.get("secrets") or ""
    if spec.get("has_amount"):
        if spec.get("has_secrets") and answers.get("ad"):
            fields["amount"] = str(secrets_count(answers.get("secrets") or ""))
        else:
            fields["amount"] = str(int(answers.get("amount") or 1))
    if spec.get("has_images"):
        fields["fields[images]"] = ",".join(str(i) for i in image_ids)
    fields.update({
        "offer_id": "0",
        "node_id": str(spec["node"]),
        "active": "on",
        "csrf_token": csrf_token or "",
        "form_created_at": str(int(time.time())),
    })
    fields.pop("deactivate_after_sale", None)
    fields.pop("query", None)
    return fields


def category_name(fp, node_id: int) -> str:
    try:
        response = fp.method("get", f"lots/{int(node_id)}/", raise_not_200=False)
        if response.status_code != 200:
            return ""
        html = response.content.decode(errors="ignore")
        return clean_category_name(_tag_text(html, "h1") or _tag_text(html, "title"))
    except Exception as error:
        logger.info("category name for %s failed: %s", node_id, type(error).__name__)
        return ""


def _tag_text(html: str, tag: str) -> str:
    match = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", html, re.S | re.I)
    return re.sub(r"<[^>]+>", " ", match.group(1)) if match else ""


def clean_category_name(raw: str) -> str:
    name = re.sub(r"\s+", " ", raw or "").strip()
    name = re.sub(r"\s*/\s*(?:Биржа\s+)?FunPay\s*$", "", name, flags=re.I)
    name = re.sub(r"^Купить\s+", "", name, flags=re.I)
    return name[:1].upper() + name[1:] if name else ""


def load_spec(fp, node_id: int) -> dict:
    form = fp.get_node_form_options(int(node_id))
    if not form:
        raise PublishError("FunPay не отдал форму раздела. Попробуйте позже.")
    return build_spec(int(node_id), category_name(fp, node_id), form)


def friendly_error(raw: str) -> str:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return str(raw or "")[:600]
    parts: list[str] = []
    errors = data.get("errors") if isinstance(data, dict) else None
    if isinstance(errors, dict):
        parts += [str(v) for v in errors.values() if v]
    elif isinstance(errors, list):
        parts += [str(v[1] if isinstance(v, list) and len(v) > 1 else v) for v in errors if v]
    if isinstance(data, dict) and isinstance(data.get("msg"), str):
        parts.append(data["msg"])
    if isinstance(data, dict) and isinstance(data.get("error"), str):
        parts.append(data["error"])
    return "; ".join(dict.fromkeys(p.strip() for p in parts if p.strip()))[:600] or str(raw)[:600]


def error_key(spec: dict, raw: str) -> str | None:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    errors = data.get("errors") if isinstance(data, dict) else None
    fields = list(errors) if isinstance(errors, dict) else [e[0] for e in errors or [] if isinstance(e, list) and e]
    group = spec.get("title")
    for field in fields:
        field = str(field)
        if field == "price":
            return "price"
        if field in {"amount", "secrets"}:
            return field
        if field == "fields[images]":
            return "images"
        for lang in ("ru", "en"):
            if group and field == f"fields[{group}][{lang}]":
                return f"title_{lang}"
            if field == f"fields[desc][{lang}]":
                return f"desc_{lang}"
        if any(p["name"] == field for p in spec["params"]):
            return f"p:{field}"
    return None


def publish(fp, spec: dict, answers: dict, images: list[bytes]) -> tuple[bool, str, str | None]:
    from services.funpay_lots import save_lot_fields

    image_ids = [fp.upload_image(image, type_="offer") for image in images] if spec.get("has_images") else []
    fields = build_fields(spec, answers, image_ids, getattr(fp, "csrf_token", ""))
    saved, error = save_lot_fields(fp, fields)
    if saved:
        return True, "", None
    logger.info("lot publish refused by FunPay (node %s): %s", spec.get("node"), friendly_error(error)[:200])
    return False, friendly_error(error), error_key(spec, error)


def _recent_key(account_id: int) -> str:
    return f"lotpub:recent:{int(account_id)}"


def recent_categories(account_id: int) -> list[dict]:
    try:
        from services.redis_client import get_redis, read_lasting

        client = get_redis()
        if client is None:
            return []
        raw: Any = client.get(_recent_key(account_id)) or read_lasting(_recent_key(account_id))
        if isinstance(raw, bytes):
            raw = raw.decode()
        items = json.loads(str(raw)) if raw else []
        return [i for i in items if isinstance(i, dict) and i.get("node")][:RECENT_LIMIT]
    except Exception as error:
        logger.info("recent categories unavailable: %s", type(error).__name__)
        return []


def remember_category(account_id: int, node_id: int, name: str) -> None:
    try:
        from services.redis_client import get_redis, write_lasting

        client = get_redis()
        if client is None:
            return
        items = [i for i in recent_categories(account_id) if int(i["node"]) != int(node_id)]
        items.insert(0, {"node": int(node_id), "name": (name or "")[:60]})
        value = json.dumps(items[:RECENT_LIMIT], ensure_ascii=False)
        client.set(_recent_key(account_id), value, ex=RECENT_TTL)
        write_lasting(_recent_key(account_id), value)
    except Exception as error:
        logger.info("remember category failed: %s", type(error).__name__)
