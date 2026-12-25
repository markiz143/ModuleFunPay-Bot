from __future__ import annotations

import json
import os
import re
import secrets
import sys
import threading
from collections import Counter
from pathlib import Path
from queue import SimpleQueue
from typing import Any

import requests

API = "https://api.telegram.org"
TOKEN = re.compile(r"\d{5,}:[\w-]{30,}")
PROXY = re.compile(r"(https?|socks5h?|socks4)://\S+")


class WrongToken(Exception):
    pass


class NoTelegram(Exception):
    pass


class Telegram:
    def __init__(self, token: str, proxy: str = "") -> None:
        self.token = token
        self.session = requests.Session()
        self.session.trust_env = not proxy
        self.session.proxies = {"https": proxy, "http": proxy} if proxy else {}

    def call(self, method: str, **params: Any) -> Any:
        try:
            answer = self.session.post(f"{API}/bot{self.token}/{method}", json=params, timeout=(10, 60))
            body = answer.json()
        except (requests.RequestException, ValueError):
            raise NoTelegram from None  # в тексте ошибки есть токен
        if answer.status_code in (401, 404):
            raise WrongToken
        if not body.get("ok"):
            raise NoTelegram
        return body["result"]


def save(path: Path, settings: dict[str, Any]) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(settings, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, path)


class Window:
    def __init__(self) -> None:
        self.answers: SimpleQueue[str] = SimpleQueue()
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        for line in sys.stdin:
            self.answers.put(line.strip())
        os._exit(1)

    @staticmethod
    def show(screen: str, **values: str) -> None:
        print(json.dumps({"screen": screen, **values}), flush=True)

    def ask(self, screen: str, text: str) -> str:
        while not self.answers.empty():
            self.answers.get()
        self.show(screen, text=text)
        return self.answers.get()


class Nobody(Window):
    def __init__(self) -> None:
        pass

    @staticmethod
    def show(screen: str, **values: str) -> None:
        raise SystemExit(2)

    def ask(self, screen: str, text: str) -> str:
        raise SystemExit(2)


class Terminal(Window):
    STEPS = ("Открой в Telegram официального бота @BotFather: https://t.me/BotFather",
             "Отправь ему команду /newbot",
             "Напиши название бота, любое, например: My Shop",
             "Напиши юзернейм английскими буквами, с _bot в конце, например: myshop_bot",
             "BotFather пришлёт токен. Скопируй его, вставь сюда правой кнопкой мыши и нажми Enter")

    def __init__(self) -> None:
        pass

    @staticmethod
    def show(screen: str, **values: str) -> None:
        if screen == "owner":
            print(f"\n\033[1mОстался один шаг.\033[0m Открой своего бота и нажми «Старт»:\n\n  \033[96m{values['link']}\033[0m\n\n"
                  f"Бот попросит код, отправь ему эти цифры:  \033[1m{values['code']}\033[0m\n", flush=True)

    def ask(self, screen: str, text: str) -> str:
        if text:
            print(f"\033[93m{text}\033[0m")
        elif screen == "token":
            print("\n\033[1mПодключи бота\033[0m\n")
            for number, step in enumerate(self.STEPS, 1):
                print(f"  \033[96m{number}\033[0m  {step}")
        else:
            print("\nTelegram не отвечает с этого сервера. Вставь прокси вида socks5://логин:пароль@адрес:порт\n"
                  "или нажми Enter, чтобы попробовать ещё раз.")
        return input("\n> ").strip()


def ask_token(window: Window, error: str) -> str:
    while True:
        found = TOKEN.search(window.ask("token", error))
        if found:
            return found.group()
        error = "Это не токен. Он выглядит так: 1234567890:AAE…"


def ask_proxy(window: Window) -> str:
    error = ""
    while True:
        text = window.ask("proxy", error)
        if not text or PROXY.fullmatch(text):
            return text
        error = "Прокси должен выглядеть так: socks5://логин:пароль@адрес:порт"


def find_owner(window: Window, telegram: Telegram, name: str) -> int:
    code = f"{secrets.randbelow(10 ** 6):06}"
    link = f"https://t.me/{name}?start={code}"
    telegram.call("deleteWebhook", drop_pending_updates=True)
    window.show("owner", name=name, link=link, code=code)
    offset, tries = 0, Counter[int]()
    while True:
        for update in telegram.call("getUpdates", offset=offset, timeout=25, allowed_updates=["message"]):
            offset = update["update_id"] + 1
            message = update.get("message", {})
            if message.get("chat", {}).get("type") != "private":
                continue
            person = message["from"]["id"]
            tries[person] += 1
            if tries[person] > 10:
                continue
            if re.sub(r"^/start|\s", "", message.get("text", "")) == code:
                telegram.call("getUpdates", offset=offset, timeout=0)
                telegram.call("sendMessage", chat_id=person,
                              text="✅ Бот подключён\n\nЗапускается, это займёт до минуты. Потом нажмите /start.")
                return person
            try:
                telegram.call("sendMessage", chat_id=person, text="Остался один шаг\n\nПришлите сюда код из окна, "
                                                                  "в котором вы ставили бота. Это 6 цифр.")
            except NoTelegram:
                pass


def main(path: Path, window: Window) -> int:
    settings = json.loads(path.read_text(encoding="utf-8"))
    error = ""
    while True:
        complete = bool(settings.get("token") and settings.get("owner"))
        try:
            if not settings.get("token"):
                settings["token"] = ask_token(window, error)
            telegram = Telegram(settings["token"], settings.get("proxy", ""))
            name = telegram.call("getMe")["username"]
            if not settings.get("owner"):
                settings["owner"] = find_owner(window, telegram, name)
            if settings.get("name") != name or not complete:
                settings["name"] = name
                save(path, settings)
            return 0
        except WrongToken:
            error, settings["token"] = "Telegram не принимает этот токен. Скопируй его в @BotFather ещё раз.", ""
        except NoTelegram:
            if complete:
                return 0
            settings["proxy"] = ask_proxy(window) or settings.get("proxy", "")


if __name__ == "__main__":
    try:
        raise SystemExit(main(Path(sys.argv[1]), {"--terminal": Terminal, "--background": Nobody}.get(sys.argv[-1], Window)()))
    except (KeyboardInterrupt, EOFError):
        raise SystemExit(1) from None
