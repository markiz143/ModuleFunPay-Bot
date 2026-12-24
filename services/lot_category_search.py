from __future__ import annotations

import difflib
import json
import logging
import re
import time
from dataclasses import asdict, dataclass

logger = logging.getLogger("services.lot_category_search")

CATALOG_TTL = 24 * 3600
_REDIS_KEY = "lotpub:catalog:v1"
_memory: dict = {"at": 0.0, "items": []}

SECTION_WORDS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("аренд", "rent"), ("Аккаунты", "Оффлайн активации", "Аккаунты с играми")),
    (("оффлайн", "офлайн", "offline"), ("Оффлайн активации", "Аккаунты")),
    (("онлайн актив",), ("Онлайн активации",)),
    (("подписк", "subscr", "premium", "премиум"), ("Подписка", "Аккаунты", "Услуги")),
    (("ключ", "key", "steam key"), ("Ключи",)),
    (("токен", "token", "api"), ("Токены",)),
    (("донат", "donat", "пополнен", "top up", "topup"), ("Донат", "Пополнение баланса")),
    (("предмет", "item", "скин", "skin", "вещ"), ("Предметы", "Скины")),
    (("буст", "boost"), ("Буст", "Услуги")),
    (("прокач", "кач", "level"), ("Прокачка", "Услуги")),
    (("услуг", "service", "помощ", "обучен"), ("Услуги", "Обучение")),
    (("золот", "gold"), ("Золото",)),
    (("валют", "монет", "coin"), ("Валюта", "Монеты")),
    (("алмаз", "гем", "кристал", "diamond", "gem"), ("Алмазы", "Гемы", "Кристаллы")),
    (("пропуск", "battle pass", "pass"), ("Боевой пропуск",)),
    (("аккаунт", "акк", "account", "acc"), ("Аккаунты",)),
)
STOP_WORDS = {
    "аренда", "аренду", "аренды", "аккаунт", "аккаунта", "аккаунты", "акк", "account", "accounts",
    "продажа", "продам", "продаю", "купить", "выставить", "выставляю", "лот", "лоты", "для", "на", "в", "и",
    "с", "по", "без", "игра", "игры", "game", "rent", "the", "of", "я",
}
ALIASES = {
    "клод": "claude", "клауд": "claude", "гпт": "gpt", "чатгпт": "chatgpt", "чат": "chat",
    "гта": "gta", "кс": "counter strike", "cs": "counter strike", "ксго": "counter strike go",
    "csgo": "counter strike go", "дота": "dota", "майнкрафт": "minecraft",
    "майн": "minecraft", "фортнайт": "fortnite", "роблокс": "roblox", "валорант": "valorant", "раст": "rust",
    "пубг": "pubg", "апекс": "apex", "варфейс": "warface", "стандофф": "standoff", "бравл": "brawl",
    "бравлстарс": "brawl stars", "геншин": "genshin", "телеграм": "telegram", "тг": "telegram",
    "стим": "steam", "спотифай": "spotify", "ютуб": "youtube", "нетфликс": "netflix", "дискорд": "discord",
    "сабнатика": "subnautica", "субнатика": "subnautica", "киберпанк": "cyberpunk", "ведьмак": "witcher",
    "плейстейшен": "playstation", "пс": "ps", "иксбокс": "xbox", "хбокс": "xbox", "варзон": "warzone",
    "колда": "call of duty", "калда": "call of duty", "мидджорни": "midjourney", "миджорни": "midjourney",
}
ROMAN = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"}


@dataclass
class CategoryMatch:
    node: int
    game: str
    section: str

    @property
    def label(self) -> str:
        return f"{self.game} → {self.section}"


def parse_catalog(html: str) -> list[dict]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "lxml")
    items: list[dict] = []
    seen: set[int] = set()
    for block in soup.select(".promo-game-item"):
        titles = {t.get("data-id"): t.get_text(" ", strip=True) for t in block.select(".game-title")}
        default = next(iter(titles.values()), "")
        for ul in block.select("ul.list-inline"):
            game = titles.get(ul.get("data-id")) or default
            for link in ul.select("a[href]"):
                match = re.search(r"/lots/(\d+)/", link.get("href") or "")
                if not match or not game:
                    continue
                node = int(match.group(1))
                if node in seen:
                    continue
                seen.add(node)
                items.append({"game": game, "section": link.get_text(" ", strip=True), "node": node})
    return items


def _redis():
    try:
        from services.redis_client import get_redis

        return get_redis()
    except Exception:
        return None


def get_catalog(fp) -> list[dict]:
    now = time.time()
    if _memory["items"] and now - _memory["at"] < CATALOG_TTL:
        return _memory["items"]
    client = _redis()
    if client is not None:
        try:
            raw = client.get(_REDIS_KEY)
            if raw:
                items = json.loads(raw.decode() if isinstance(raw, bytes) else str(raw))
                if items:
                    _memory.update(at=now, items=items)
                    return items
        except Exception as error:
            logger.info("catalog cache read failed: %s", type(error).__name__)
    response = fp.method("get", "", raise_not_200=False)
    items = parse_catalog(response.content.decode(errors="ignore")) if response.status_code == 200 else []
    if items:
        _memory.update(at=now, items=items)
        if client is not None:
            try:
                client.set(_REDIS_KEY, json.dumps(items, ensure_ascii=False), ex=CATALOG_TTL)
            except Exception as error:
                logger.info("catalog cache write failed: %s", type(error).__name__)
    return items


def normalize(text: str) -> list[str]:
    text = (text or "").lower().replace("ё", "е")
    text = re.sub(r"[^\w+]+", " ", text)
    text = re.sub(r"(?<=[a-zа-я])(?=\d)|(?<=\d)(?=[a-zа-я])", " ", text)
    tokens: list[str] = []
    for token in text.split():
        token = ALIASES.get(token, token)
        for part in token.split():
            tokens.append(ROMAN.get(part, part))
    return tokens


def _intent_sections(query: str) -> tuple[str, ...]:
    low = (query or "").lower().replace("ё", "е")
    for words, sections in SECTION_WORDS:
        if any(word in low for word in words):
            return sections
    return ()


_TRANSLIT = dict(zip("абвгдезийклмнопрстуфхцыэ", "abvgdeziyklmnoprstufhcye"))
_TRANSLIT.update({"ж": "zh", "ч": "ch", "ш": "sh", "щ": "sch", "ю": "yu", "я": "ya", "ь": "", "ъ": ""})


def translit(token: str) -> str:
    return "".join(_TRANSLIT.get(ch, ch) for ch in token)


def _token_hit(token: str, title_tokens: list[str]) -> float:
    hit = _token_hit_raw(token, title_tokens)
    latin = translit(token)
    if latin != token:
        hit = max(hit, 0.9 * _token_hit_raw(latin, title_tokens))
    return hit


def _token_hit_raw(token: str, title_tokens: list[str]) -> float:
    if token in title_tokens:
        return 1.0
    if len(token) >= 4 and any(t.startswith(token) or token.startswith(t) and len(t) >= 4 for t in title_tokens):
        return 0.8
    if len(token) >= 5 and difflib.get_close_matches(token, title_tokens, n=1, cutoff=0.82):
        return 0.7
    return 0.0


def _game_score(query_tokens: list[str], game: str) -> float:
    title = normalize(game)
    if not title:
        return 0.0
    words = [t for t in query_tokens if not t.isdigit()]
    hits = [_token_hit(t, title) for t in query_tokens]
    word_hits = [_token_hit(t, title) for t in words]
    if not any(h for h in word_hits):
        return 0.0
    matched_title = sum(1 for t in title if any(_token_hit(q, [t]) for q in query_tokens))
    score = sum(hits) * 2 + matched_title / len(title)
    score -= 0.15 * (len(title) - matched_title)
    if " ".join(title) == " ".join(t for t in query_tokens if t in title):
        score += 0.5
    return score


def search(catalog: list[dict], query: str, limit: int = 6) -> list[CategoryMatch]:
    intents = _intent_sections(query)
    tokens = [t for t in normalize(query) if t not in STOP_WORDS and not _is_section_word(t)]
    if not tokens:
        return []
    games: dict[str, list[dict]] = {}
    for item in catalog:
        games.setdefault(item["game"], []).append(item)
    ranked = sorted(((score, game) for game in games if (score := _game_score(tokens, game)) > 0),
                    key=lambda pair: -pair[0])
    if not ranked:
        return []
    best_score = ranked[0][0]
    close = [game for score, game in ranked if score >= best_score * 0.6][:4]
    results: list[CategoryMatch] = []
    for game in close:
        sections = games[game]
        by_name = {s["section"]: s for s in sections}
        title_tokens = normalize(game)
        raw_tokens = [t for t in normalize(query)
                      if (t not in STOP_WORDS or _is_section_word(t)) and not _token_hit(t, title_tokens)]
        named = sorted(((max((_token_hit(q, normalize(s["section"])) for q in raw_tokens), default=0.0), s)
                        for s in sections), key=lambda pair: -pair[0])
        preferred = [s for hit, s in named if hit >= 0.8][:1]
        preferred += [by_name[name] for name in intents if name in by_name]
        if not preferred and not intents:
            preferred = [by_name[n] for n in ("Аккаунты",) if n in by_name]
        if not preferred:
            preferred = [by_name.get("Аккаунты") or by_name.get("Прочее") or sections[0]]
        for item in preferred[:1]:
            results.append(CategoryMatch(item["node"], game, item["section"]))
    top_game = close[0]
    for item in games[top_game]:
        if all(r.node != item["node"] for r in results):
            results.append(CategoryMatch(item["node"], top_game, item["section"]))
    return results[:limit]


def _is_section_word(token: str) -> bool:
    return any(token.startswith(word) for words, _ in SECTION_WORDS for word in words if " " not in word)


def matches_to_json(matches: list[CategoryMatch]) -> list[dict]:
    return [asdict(m) for m in matches]
