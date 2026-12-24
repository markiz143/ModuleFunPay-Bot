from bot.config import config


def is_bot_owner(user_id: int) -> bool:
    return int(user_id) in set(config.ADMIN_IDS)
