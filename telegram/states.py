from aiogram.fsm.state import State, StatesGroup


class AccountSG(StatesGroup):
    waiting_golden_key = State()
    waiting_proxy = State()
    waiting_new_golden_key = State()
    waiting_new_proxy = State()


class PluginManagerSG(StatesGroup):
    waiting_file = State()


class DeliverySG(StatesGroup):
    waiting_lot_search = State()
    waiting_configured_lot_search = State()
    waiting_configured_lot_search_page = State()
    waiting_add_products = State()
    waiting_add_products_file = State()
    waiting_delivery_template = State()
    waiting_lot_delivery_template = State()
    waiting_lot_post_delivery_message = State()
    waiting_delivery_delay_custom = State()
    waiting_delivery_delay_random = State()
    waiting_products_page = State()
    waiting_orders_page = State()
    waiting_log_page = State()
    waiting_log_date = State()


class ReviewSG(StatesGroup):
    waiting_template = State()
    waiting_general_template = State()
    waiting_delay_custom = State()
    waiting_delay_random = State()


class ReminderSG(StatesGroup):
    waiting_template = State()
    waiting_delay_custom = State()
    waiting_min_age_custom = State()
    waiting_custom_message = State()


class AutoRefundSG(StatesGroup):
    waiting_delay_custom = State()
    waiting_delay_random = State()
    waiting_max_amount_custom = State()
    waiting_message_template = State()


class WelcomeSG(StatesGroup):
    waiting_template = State()
    waiting_delay_custom = State()
    waiting_delay_random = State()
    waiting_cooldown_custom = State()
    waiting_cooldown_random = State()


class AutoResponderSG(StatesGroup):
    waiting_rule_keywords = State()
    waiting_rule_response = State()
    waiting_edit_keywords = State()
    waiting_edit_response = State()
    waiting_rule_delay_custom = State()
    waiting_rule_delay_random = State()


class ChatCommandSG(StatesGroup):
    waiting_cmd_name = State()
    waiting_cmd_response = State()
    waiting_edit_cmd_name = State()
    waiting_edit_cmd_response = State()
    waiting_cmd_delay_custom = State()
    waiting_cmd_delay_random = State()
    waiting_cmd_notify_text = State()


class OfflineSG(StatesGroup):
    waiting_template = State()
    waiting_time_start = State()
    waiting_time_end = State()
    waiting_delay_custom = State()
    waiting_delay_random = State()
    waiting_cooldown_custom = State()
    waiting_cooldown_random = State()


class TemplateSG(StatesGroup):
    waiting_name = State()
    waiting_text = State()
    waiting_edit_name = State()
    waiting_edit_text = State()


class ReviewChatSG(StatesGroup):
    waiting_template = State()
    waiting_delay_custom = State()
    waiting_delay_random = State()
    waiting_star_template = State()


class ConfirmationChatSG(StatesGroup):
    waiting_template = State()
    waiting_delay_custom = State()
    waiting_delay_random = State()


class AutoRaiseSG(StatesGroup):
    waiting_lot_search = State()


class LotSG(StatesGroup):
    waiting_page = State()
    waiting_price = State()
    waiting_search = State()
    waiting_raise_log_page = State()
    waiting_raise_log_date = State()


class LotPublishSG(StatesGroup):
    link = State()
    input = State()
    images = State()
    confirm = State()


class FinancesSG(StatesGroup):
    waiting_card_number = State()
    waiting_sbp_phone = State()
    waiting_usdt_address = State()
    waiting_min_amount_custom = State()
    waiting_reserve_custom = State()
    waiting_balance_threshold_custom = State()
    waiting_withdrawal_history_date = State()
    waiting_withdrawal_history_page = State()


class NotificationsSG(StatesGroup):
    waiting_dnd_start = State()
    waiting_dnd_end = State()
    waiting_report_time = State()


class StatusSG(StatesGroup):
    waiting_status_text = State()
    waiting_quick_status = State()
    waiting_edit_quick_status = State()
    waiting_status_command = State()
    waiting_schedule_start = State()
    waiting_schedule_end = State()
    waiting_schedule_inside_text = State()
    waiting_schedule_outside_text = State()


class ImportExportSG(StatesGroup):
    waiting_import_lots_file = State()
    waiting_import_settings_file = State()


class StatisticsSG(StatesGroup):
    waiting_orders_page = State()


class OtherSG(StatesGroup):
    waiting_timezone_page = State()


class VacationSG(StatesGroup):
    waiting_reply_text = State()
    waiting_cooldown_custom = State()
    waiting_cooldown_random = State()


class StateData:
    ACCOUNT_ID = "account_id"
    GOLDEN_KEY = "golden_key"
    USERNAME = "username"
    FUNPAY_ID = "funpay_id"

    PAGE = "page"
    FILTER = "filter"

    SETTINGS_ACCOUNT_ID = "settings_account_id"
    SETTINGS_LOT_ID = "settings_lot_id"
    SETTINGS_LOT_NAME = "settings_lot_name"
    SETTINGS_STAR_RATING = "settings_star_rating"
    SETTINGS_RULE_ID = "settings_rule_id"
    SETTINGS_CMD_ID = "settings_cmd_id"
    SETTINGS_SBP_BANK = "settings_sbp_bank"
    SETTINGS_TEMPLATE_ID = "settings_template_id"
    SETTINGS_PROMPT_MESSAGE_ID = "settings_prompt_message_id"
    SETTINGS_EXPORT_INCLUDE_SECRETS = "settings_export_include_secrets"
    SETTINGS_EXPORT_LOTS_COUNT = "settings_export_lots_count"
