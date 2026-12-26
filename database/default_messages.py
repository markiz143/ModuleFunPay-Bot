import re

DEFAULT_DELIVERY_TEMPLATE = (
    "Здравствуйте, $username!\n\n"
    "Спасибо за покупку «$order_title».\n\n"
    "📦 Ваш товар:\n"
    "$item\n\n"
    "Если возникнут вопросы по заказу $order_id, напишите мне в чат.\n"
    "Буду благодарен за отзыв после проверки товара!"
)

DEFAULT_REMINDER_TEMPLATE = (
    "Здравствуйте, $username!\n\n"
    "Заказ «$order_title» уже выполнен. Пожалуйста, проверьте результат и, "
    "если всё в порядке, зайдите в верхнее меню сайта в раздел «Покупки», "
    "выберите нужный заказ, откройте его страницу и нажмите кнопку "
    "«Подтвердить выполнение заказа».\n\n"
    "Ссылка на заказ: $order_link"
)

DEFAULT_AUTO_REFUND_MESSAGE_TEMPLATE = (
    "Здравствуйте, $username!\n\n"
    "По заказу «$order_title» выполнен возврат средств.\n\n"
    "Номер заказа: $order_id\n\n"
    "Если у вас остались вопросы, напишите мне в чат."
)

DEFAULT_WELCOME_MESSAGE_TEMPLATE = (
    "Здравствуйте, $username!\n\n"
    "Спасибо за обращение. Я на связи и постараюсь ответить как можно скорее."
)

PREVIOUS_DEFAULT_OFFLINE_MESSAGE_TEMPLATE = (
    "Здравствуйте, $username!\n\n"
    "Сейчас я не в сети. Офлайн-режим действует с $offline_start до $offline_end.\n\n"
    "Ваше сообщение получено. Отвечу, как только вернусь.\n\n"
    "Спасибо за ожидание!"
)

DEFAULT_OFFLINE_MESSAGE_TEMPLATE = (
    "Здравствуйте, $username!\n\n"
    "Сейчас я не в сети, с $offline_start до $offline_end.\n\n"
    "Ваше сообщение получено. Отвечу, как только вернусь.\n\n"
    "Спасибо за ожидание!"
)

DEFAULT_REVIEW_CHAT_MESSAGE_TEMPLATE = (
    "$username, спасибо за обратную связь по заказу «$order_title» "
    "и оценку $stars из 5!\n\n"
    "Если у вас остались вопросы или проблема не решена, напишите мне в чат - "
    "постараюсь помочь."
)

DEFAULT_REVIEW_RESPONSE_TEMPLATE = (
    "$username, спасибо за отзыв и оценку $stars из 5 по заказу "
    "«$order_title»!"
)

DEFAULT_CONFIRMATION_CHAT_MESSAGE_TEMPLATE = (
    "Здравствуйте, $username!\n\n"
    "Спасибо, что подтвердили заказ «$order_title».\n\n"
    "Буду благодарен, если вы поделитесь впечатлением и оставите отзыв!\n\n"
    "Оставить отзыв можно здесь: $order_link"
)

DEFAULT_VACATION_REPLY_TEXT = (
    "Здравствуйте, $username!\n\n"
    "Сейчас я временно отсутствую и не могу ответить сразу. "
    "Ваше сообщение получено, я свяжусь с вами после возвращения.\n\n"
    "Спасибо за ожидание!"
)

ACCOUNT_DEFAULT_MESSAGE_TEMPLATES = {
    "auto_delivery_template": DEFAULT_DELIVERY_TEMPLATE,
    "reminder_template": DEFAULT_REMINDER_TEMPLATE,
    "auto_refund_message_template": DEFAULT_AUTO_REFUND_MESSAGE_TEMPLATE,
    "welcome_message_template": DEFAULT_WELCOME_MESSAGE_TEMPLATE,
    "offline_message_template": DEFAULT_OFFLINE_MESSAGE_TEMPLATE,
    "review_chat_message_template": DEFAULT_REVIEW_CHAT_MESSAGE_TEMPLATE,
    "review_response_template": DEFAULT_REVIEW_RESPONSE_TEMPLATE,
    "confirmation_chat_message_template": DEFAULT_CONFIRMATION_CHAT_MESSAGE_TEMPLATE,
    "vacation_reply_text": DEFAULT_VACATION_REPLY_TEXT,
}


def template_has_item(template: str) -> bool:
    return re.search(r"\$item(?![A-Za-z0-9_])", template) is not None
