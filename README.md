# Модуль FunPay

Telegram-бот для продавцов на [FunPay](https://funpay.com). Каждый ставит его себе: на компьютер или на свой сервер. Бот отвечает только владельцу.

## Что умеет

- несколько аккаунтов FunPay в одном боте, у каждого свой прокси;
- уведомления о заказах, сообщениях, отзывах и сбоях; ответ покупателю прямо из Telegram;
- автовыдача товаров, автоответчик, команды в чате, приветствие, офлайн-сообщение;
- напоминания о подтверждении заказа и ответы на отзывы;
- автоподнятие лотов, создание, изменение и массовое управление лотами;
- автовозврат при плохом отзыве и автовывод средств по вашим правилам;
- режим отпуска, статистика, отчёты, перенос настроек;
- интерфейс на русском, английском и украинском.

Дополнительные плагины продаются отдельно на [moduleproject.ru](https://moduleproject.ru). Их кода здесь нет, бот работает и без них.

## Установка

Готовая версия для Windows и Linux и инструкция: [moduleproject.ru](https://moduleproject.ru). Она обновляется сама.

## Запуск из исходников

Нужны Python 3.11 и PostgreSQL с пустой базой.

```
git clone https://github.com/markiz143/ModuleFunPay-Bot.git
cd ModuleFunPay-Bot
python -m venv .venv
.venv\Scripts\activate        # Linux: source .venv/bin/activate
pip install -r requirements.txt
```

Скопируйте `.env.example` в `.env` и заполните:

- `TELEGRAM_BOT_TOKEN`: токен от [@BotFather](https://t.me/BotFather);
- `DATABASE_URL`: адрес базы PostgreSQL;
- `ADMIN_IDS`: ваш Telegram ID;
- `ENCRYPTION_KEY`: команда для его создания есть в самом файле.

```
python -m bot.main
```

Ключи FunPay хранятся в зашифрованном виде. Не показывайте никому `.env` и папку `data`.

Тесты:

```
pip install -r requirements-test.txt
python -m pytest --no-cov
```

## Связь

- Поддержка: [@ModuleSupport_bot](https://t.me/ModuleSupport_bot)
- Канал: [@ModuleProject](https://t.me/ModuleProject)
- Чат: [@ModuleProject_chat](https://t.me/ModuleProject_chat)

## Благодарности

Работа с FunPay основана на [FunPayAPI](https://github.com/LIMBODS/FunPayAPI) и [FunPayCardinal](https://github.com/sidor0912/FunPayCardinal).
Шрифт окна запуска: Alumni Sans, лицензия [SIL OFL 1.1](https://openfontlicense.org).

Проект не связан с администрацией FunPay.
