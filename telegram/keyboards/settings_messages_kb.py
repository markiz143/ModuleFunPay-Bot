from telegram.keyboards.ui import finalize_settings_markup

from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from telegram.locales import ru as _ru
from telegram.instructions import with_instruction


def _seconds_delay_label(value: int) -> str:
    return "Нет" if value == 0 else f"{value} сек"


def _seconds_delay_value(value: int, value_max: int | None = None) -> str:
    if value_max and value_max > value:
        return f"{value}–{value_max} сек"
    return _seconds_delay_label(value)


class MessagesKeyboards:
    PREFIX_MC = "set_mc"
    PREFIX_WM = "set_wm"
    PREFIX_AR = "set_ar"
    PREFIX_CC = "set_cc"
    PREFIX_OM = "set_om"
    PREFIX_MT = "set_mt"
    PREFIX_RCM = "set_rcm"
    PREFIX_CCM = "set_ccm"

    @staticmethod
    def messages_menu(account_id: int, wm_enabled: bool, ar_enabled: bool,
                      cc_enabled: bool, om_enabled: bool, rcm_enabled: bool = False,
                      ccm_enabled: bool = False, status_enabled: bool = False, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        wm_s = s.btn_enabled_status if wm_enabled else s.btn_disabled_status
        ar_s = s.btn_enabled_status if ar_enabled else s.btn_disabled_status
        cc_s = s.btn_enabled_status if cc_enabled else s.btn_disabled_status
        om_s = s.btn_enabled_status if om_enabled else s.btn_disabled_status
        rcm_s = s.btn_enabled_status if rcm_enabled else s.btn_disabled_status
        ccm_s = s.btn_enabled_status if ccm_enabled else s.btn_disabled_status
        status_s = s.btn_enabled_status if status_enabled else s.btn_disabled_status
        builder.button(text=s.msg_welcome.format(status=wm_s),
                       callback_data=f"{MessagesKeyboards.PREFIX_WM}:{account_id}")
        builder.button(text=s.msg_commands.format(status=cc_s),
                       callback_data=f"{MessagesKeyboards.PREFIX_CC}:{account_id}")
        builder.button(text=s.msg_autoresponder.format(status=ar_s),
                       callback_data=f"{MessagesKeyboards.PREFIX_AR}:{account_id}")
        builder.button(text=s.msg_offline.format(status=om_s),
                       callback_data=f"{MessagesKeyboards.PREFIX_OM}:{account_id}")
        builder.button(text=s.msg_review_auto.format(status=rcm_s),
                       callback_data=f"{MessagesKeyboards.PREFIX_RCM}:{account_id}")
        builder.button(text=s.msg_confirm_auto.format(status=ccm_s),
                       callback_data=f"{MessagesKeyboards.PREFIX_CCM}:{account_id}")
        builder.button(text=s.msg_status.format(status=status_s),
                       callback_data=f"set_status:{account_id}")
        builder.button(text=s.msg_templates,
                       callback_data=f"{MessagesKeyboards.PREFIX_MT}:{account_id}")
        builder.button(text=s.btn_back, callback_data=f"set:menu:{account_id}")
        builder.adjust(1, 2, 2, 1, 2, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    @with_instruction("welcome")
    def welcome_menu(
        account_id: int,
        enabled: bool,
        delay: int,
        cooldown: int = 0,
        delay_max: int | None = None,
        cooldown_max: int | None = None,
        has_custom: bool = False,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        delay_text = _seconds_delay_value(delay, delay_max)
        cooldown_text = (
            f"{cooldown}–{cooldown_max} ч"
            if cooldown_max and cooldown_max > cooldown
            else (f"{cooldown} ч" if cooldown > 0 else "выкл")
        )
        builder.button(
            text="⏸ Отключить" if enabled else "▶️ Включить",
            callback_data=f"{MessagesKeyboards.PREFIX_WM}:toggle:{account_id}",
            style="danger" if enabled else "success",
        )
        builder.button(
            text=s.welcome_edit_btn,
            callback_data=f"{MessagesKeyboards.PREFIX_WM}:edit:{account_id}",
        )
        if has_custom:
            builder.button(
                text="↩️ Сбросить",
                callback_data=f"{MessagesKeyboards.PREFIX_WM}:reset:{account_id}",
                style="danger",
            )
        builder.button(
            text=s.welcome_delay_btn.format(delay=delay_text),
            callback_data=f"{MessagesKeyboards.PREFIX_WM}:delay:{account_id}",
        )
        builder.button(
            text=f"⏱️ Cooldown: {cooldown_text}",
            callback_data=f"{MessagesKeyboards.PREFIX_WM}:cooldown:{account_id}",
        )
        builder.button(
            text=s.btn_back,
            callback_data=f"{MessagesKeyboards.PREFIX_MC}:{account_id}",
        )
        builder.adjust(1, 2 if has_custom else 1, 2, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def welcome_cooldown(
        account_id: int,
        current: int = 0,
        current_max: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [0, 1, 3, 6, 12, 24]
        is_random = bool(current_max and current_max > current)
        buttons = []
        for val in presets:
            if val == 0:
                label = s.welcome_cooldown_off_label
            else:
                label = f"{val} ч"
            buttons.append(InlineKeyboardButton(
                text=label,
                callback_data=f"{MessagesKeyboards.PREFIX_WM}:cooldown_set:{account_id}:{val}",
                style="success" if not is_random and current == val else None,
            ))
        for i in range(0, len(buttons), 3):
            builder.row(*buttons[i:i+3])
        is_custom = not is_random and current not in presets
        builder.row(
            InlineKeyboardButton(
                text=(f"✏️ Указать своё: {current} ч" if is_custom else "✏️ Указать своё"),
                callback_data=f"{MessagesKeyboards.PREFIX_WM}:cooldown_custom:{account_id}",
                style="success" if is_custom else None,
            ),
        )
        builder.row(
            InlineKeyboardButton(text=s.btn_back,
                                 callback_data=f"{MessagesKeyboards.PREFIX_WM}:{account_id}"),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def welcome_edit_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{MessagesKeyboards.PREFIX_WM}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def welcome_delay(
        account_id: int,
        current: int = 0,
        current_max: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [0, 3, 5, 10, 15, 30]
        is_random = bool(current_max and current_max > current)
        for i in range(0, len(presets), 3):
            row = []
            for val in presets[i:i+3]:
                row.append(InlineKeyboardButton(
                    text=_seconds_delay_label(val),
                    callback_data=f"{MessagesKeyboards.PREFIX_WM}:delay_set:{account_id}:{val}",
                    style="success" if not is_random and current == val else None,
                ))
            builder.row(*row)
        is_custom = not is_random and current not in presets
        builder.row(
            InlineKeyboardButton(
                text=(f"🎲 Случайно: {current}–{current_max} сек" if is_random else "🎲 Случайно"),
                callback_data=f"{MessagesKeyboards.PREFIX_WM}:delay_random:{account_id}",
                style="success" if is_random else None,
            ),
            InlineKeyboardButton(
                text=(f"✏️ Указать своё: {current} сек" if is_custom else "✏️ Указать своё"),
                callback_data=f"{MessagesKeyboards.PREFIX_WM}:delay_custom:{account_id}",
                style="success" if is_custom else None,
            ),
        )
        builder.row(
            InlineKeyboardButton(text=s.btn_back,
                                 callback_data=f"{MessagesKeyboards.PREFIX_WM}:{account_id}"),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def welcome_delay_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{MessagesKeyboards.PREFIX_WM}:delay:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    @with_instruction("autoresponder")
    def responder_menu(account_id: int, enabled: bool, rules_count: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="⏸ Отключить" if enabled else "▶️ Включить",
            callback_data=f"{MessagesKeyboards.PREFIX_AR}:toggle:{account_id}",
            style="danger" if enabled else "success",
        )
        rules_text = s.ar_rules_btn.format(count=rules_count) if rules_count else "📝 Мои правила"
        builder.button(text=rules_text,
                       callback_data=f"{MessagesKeyboards.PREFIX_AR}:rules:{account_id}")
        builder.button(text=s.ar_create_btn,
                       callback_data=f"{MessagesKeyboards.PREFIX_AR}:create:{account_id}")
        builder.button(text=s.btn_back, callback_data=f"{MessagesKeyboards.PREFIX_MC}:{account_id}")
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def rules_list(account_id: int, rules: list, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        for rule in rules:
            kw_short = rule.keywords[:25] + "..." if len(rule.keywords) > 25 else rule.keywords
            builder.button(
                text=f"📝 «{kw_short}»",
                callback_data=f"{MessagesKeyboards.PREFIX_AR}:rule:{account_id}:{rule.id}",
                style="success" if rule.is_active else "danger",
            )
        builder.button(text=s.btn_back,
                       callback_data=f"{MessagesKeyboards.PREFIX_AR}:{account_id}")
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def cmd_delay(
        account_id: int,
        cmd_id: int,
        current: int = 0,
        current_max: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [0, 1, 3, 5, 10, 15]
        is_random = bool(current_max and current_max > current)
        for i in range(0, len(presets), 3):
            row = []
            for val in presets[i:i+3]:
                row.append(InlineKeyboardButton(
                    text=_seconds_delay_label(val),
                    callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd_delay_set:{account_id}:{cmd_id}:{val}",
                    style="success" if not is_random and current == val else None,
                ))
            builder.row(*row)
        is_custom = not is_random and current not in presets
        builder.row(
            InlineKeyboardButton(
                text=(f"🎲 Случайно: {current}–{current_max} сек" if is_random else "🎲 Случайно"),
                callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd_delay_random:{account_id}:{cmd_id}",
                style="success" if is_random else None,
            ),
            InlineKeyboardButton(
                text=(f"✏️ Указать своё: {current} сек" if is_custom else "✏️ Указать своё"),
                callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd_delay_custom:{account_id}:{cmd_id}",
                style="success" if is_custom else None,
            ),
        )
        builder.row(
            InlineKeyboardButton(text=s.btn_back,
                                 callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd:{account_id}:{cmd_id}"),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def rule_detail(
        account_id: int,
        rule_id: int,
        is_active: bool,
        delay: int = 0,
        delay_max: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="⏸ Отключить" if is_active else "▶️ Включить",
            callback_data=f"{MessagesKeyboards.PREFIX_AR}:rule_toggle:{account_id}:{rule_id}",
            style="danger" if is_active else "success",
        )
        builder.button(text=s.ar_edit_kw_btn,
                       callback_data=f"{MessagesKeyboards.PREFIX_AR}:edit_kw:{account_id}:{rule_id}")
        builder.button(text=s.ar_edit_resp_btn,
                       callback_data=f"{MessagesKeyboards.PREFIX_AR}:edit_resp:{account_id}:{rule_id}")
        delay_text = _seconds_delay_value(delay, delay_max)
        builder.button(text=s.ar_delay_btn.format(delay=delay_text),
                       callback_data=f"{MessagesKeyboards.PREFIX_AR}:rule_delay:{account_id}:{rule_id}")
        builder.button(text=s.ar_rule_del_btn,
                       callback_data=f"{MessagesKeyboards.PREFIX_AR}:rule_del_confirm:{account_id}:{rule_id}")
        builder.button(text=s.btn_back,
                       callback_data=f"{MessagesKeyboards.PREFIX_AR}:rules:{account_id}")
        builder.adjust(1, 2, 1, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def rule_delay(
        account_id: int,
        rule_id: int,
        current: int = 0,
        current_max: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [0, 1, 3, 5, 10, 15]
        is_random = bool(current_max and current_max > current)
        for i in range(0, len(presets), 3):
            row = []
            for val in presets[i:i+3]:
                row.append(InlineKeyboardButton(
                    text=_seconds_delay_label(val),
                    callback_data=f"{MessagesKeyboards.PREFIX_AR}:rule_delay_set:{account_id}:{rule_id}:{val}",
                    style="success" if not is_random and current == val else None,
                ))
            builder.row(*row)
        is_custom = not is_random and current not in presets
        builder.row(
            InlineKeyboardButton(
                text=(f"🎲 Случайно: {current}–{current_max} сек" if is_random else "🎲 Случайно"),
                callback_data=f"{MessagesKeyboards.PREFIX_AR}:rule_delay_random:{account_id}:{rule_id}",
                style="success" if is_random else None,
            ),
            InlineKeyboardButton(
                text=(f"✏️ Указать своё: {current} сек" if is_custom else "✏️ Указать своё"),
                callback_data=f"{MessagesKeyboards.PREFIX_AR}:rule_delay_custom:{account_id}:{rule_id}",
                style="success" if is_custom else None,
            ),
        )
        builder.row(
            InlineKeyboardButton(text=s.btn_back,
                                 callback_data=f"{MessagesKeyboards.PREFIX_AR}:rule:{account_id}:{rule_id}"),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def rule_delete_confirm(account_id: int, rule_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.ar_rule_del_confirm,
                       callback_data=f"{MessagesKeyboards.PREFIX_AR}:rule_del:{account_id}:{rule_id}")
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{MessagesKeyboards.PREFIX_AR}:rule:{account_id}:{rule_id}",
            style=None,
        )
        builder.adjust(2)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def rule_input_cancel(account_id: int, rule_id: int = None, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        if rule_id:
            builder.button(text=s.btn_cancel,
                           callback_data=f"{MessagesKeyboards.PREFIX_AR}:rule:{account_id}:{rule_id}")
        else:
            builder.button(text=s.btn_cancel,
                           callback_data=f"{MessagesKeyboards.PREFIX_AR}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def rule_step2_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_back,
                       callback_data=f"{MessagesKeyboards.PREFIX_AR}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def responder_delay(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [0, 3, 5, 10, 15, 30]
        for i in range(0, len(presets), 3):
            row = []
            for val in presets[i:i+3]:
                row.append(InlineKeyboardButton(
                    text=_seconds_delay_label(val),
                    callback_data=f"{MessagesKeyboards.PREFIX_AR}:delay_set:{account_id}:{val}",
                ))
            builder.row(*row)
        builder.row(
            InlineKeyboardButton(text=s.btn_back,
                                 callback_data=f"{MessagesKeyboards.PREFIX_AR}:{account_id}"),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    @with_instruction("chat_commands")
    def commands_menu(account_id: int, enabled: bool, count: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="⏸ Отключить" if enabled else "▶️ Включить",
            callback_data=f"{MessagesKeyboards.PREFIX_CC}:toggle:{account_id}",
            style="danger" if enabled else "success",
        )
        commands_text = s.cc_commands_btn.format(count=count) if count else "⌨️ Мои команды"
        builder.button(text=commands_text,
                       callback_data=f"{MessagesKeyboards.PREFIX_CC}:list:{account_id}")
        builder.button(text=s.cc_create_btn,
                       callback_data=f"{MessagesKeyboards.PREFIX_CC}:create:{account_id}")
        builder.button(text=s.btn_back, callback_data=f"{MessagesKeyboards.PREFIX_MC}:{account_id}")
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def commands_list(account_id: int, commands: list, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        for cmd in commands:
            builder.button(
                text=f"📝 {cmd.command}",
                callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd:{account_id}:{cmd.id}",
                style="success" if cmd.is_active else "danger",
            )
        builder.button(text=s.btn_back,
                       callback_data=f"{MessagesKeyboards.PREFIX_CC}:{account_id}")
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def command_detail(
        account_id: int,
        cmd_id: int,
        is_active: bool,
        notify_on_use: bool = False,
        delay: int = 0,
        delay_max: int | None = None,
        has_notify_text: bool = False,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="⏸ Отключить" if is_active else "▶️ Включить",
            callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd_toggle:{account_id}:{cmd_id}",
            style="danger" if is_active else "success",
        )
        builder.button(text=s.cc_edit_name_btn,
                       callback_data=f"{MessagesKeyboards.PREFIX_CC}:edit_name:{account_id}:{cmd_id}")
        builder.button(text=s.cc_edit_resp_btn,
                       callback_data=f"{MessagesKeyboards.PREFIX_CC}:edit_resp:{account_id}:{cmd_id}")
        delay_text = _seconds_delay_value(delay, delay_max)
        notify_toggle = "🔔 Уведомление" if notify_on_use else "🔕 Уведомление"
        builder.button(text=s.cc_delay_btn.format(delay=delay_text),
                       callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd_delay:{account_id}:{cmd_id}")
        builder.button(
            text=notify_toggle,
            callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd_notify:{account_id}:{cmd_id}",
            style="success" if notify_on_use else "danger",
        )
        builder.button(
            text=s.cc_notify_text_btn,
            callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd_notify_text:{account_id}:{cmd_id}",
        )
        if has_notify_text:
            builder.button(
                text="🗑 Удалить текст уведомления",
                callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd_notify_text_del_confirm:{account_id}:{cmd_id}",
            )
        builder.button(text=s.cc_del_btn,
                       callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd_del_confirm:{account_id}:{cmd_id}")
        builder.button(text=s.btn_back,
                       callback_data=f"{MessagesKeyboards.PREFIX_CC}:list:{account_id}")
        builder.adjust(1, 2, 2, 1, 1, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def command_notify_text_delete_confirm(
        account_id: int,
        cmd_id: int,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="🗑 Удалить",
            callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd_notify_text_del:{account_id}:{cmd_id}",
            style="danger",
        )
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd:{account_id}:{cmd_id}",
            style=None,
        )
        builder.adjust(2)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def command_delete_confirm(account_id: int, cmd_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.cc_del_confirm,
                       callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd_del:{account_id}:{cmd_id}")
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd:{account_id}:{cmd_id}",
            style=None,
        )
        builder.adjust(2)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def command_input_cancel(account_id: int, cmd_id: int = None, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        if cmd_id:
            builder.button(text=s.btn_cancel,
                           callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd:{account_id}:{cmd_id}")
        else:
            builder.button(text=s.btn_cancel,
                           callback_data=f"{MessagesKeyboards.PREFIX_CC}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def command_step2_cancel(account_id: int, cmd_id: int = None, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        if cmd_id:
            builder.button(text=s.btn_back,
                           callback_data=f"{MessagesKeyboards.PREFIX_CC}:cmd:{account_id}:{cmd_id}")
        else:
            builder.button(text=s.btn_back,
                           callback_data=f"{MessagesKeyboards.PREFIX_CC}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    @with_instruction("offline")
    def offline_menu(
        account_id: int,
        enabled: bool,
        time_start: str = "23:00",
        time_end: str = "08:00",
        delay: int = 0,
        exclusive: bool = False,
        cooldown: int = 0,
        delay_max: int | None = None,
        cooldown_max: int | None = None,
        has_custom: bool = False,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        delay_text = _seconds_delay_value(delay, delay_max)
        exclusive_text = s.offline_exclusive_on if exclusive else s.offline_exclusive_off
        cooldown_text = (
            f"{cooldown}–{cooldown_max} ч"
            if cooldown_max and cooldown_max > cooldown
            else (f"{cooldown} ч" if cooldown > 0 else "выкл")
        )
        builder.button(
            text="⏸ Отключить" if enabled else "▶️ Включить",
            callback_data=f"{MessagesKeyboards.PREFIX_OM}:toggle:{account_id}",
            style="danger" if enabled else "success",
        )
        builder.button(text=s.offline_edit_btn,
                       callback_data=f"{MessagesKeyboards.PREFIX_OM}:edit:{account_id}")
        if has_custom:
            builder.button(
                text="↩️ Сбросить",
                callback_data=f"{MessagesKeyboards.PREFIX_OM}:reset:{account_id}",
                style="danger",
            )
        builder.button(text=s.offline_time_start_btn.format(time=time_start),
                       callback_data=f"{MessagesKeyboards.PREFIX_OM}:time_start:{account_id}")
        builder.button(text=s.offline_time_end_btn.format(time=time_end),
                       callback_data=f"{MessagesKeyboards.PREFIX_OM}:time_end:{account_id}")
        builder.button(text=s.offline_delay_btn.format(delay=delay_text),
                       callback_data=f"{MessagesKeyboards.PREFIX_OM}:delay:{account_id}")
        builder.button(text=f"⏱️ Cooldown: {cooldown_text}",
                       callback_data=f"{MessagesKeyboards.PREFIX_OM}:cooldown:{account_id}")
        builder.button(text=exclusive_text,
                       callback_data=f"{MessagesKeyboards.PREFIX_OM}:toggle_exclusive:{account_id}")
        builder.button(text=s.btn_back, callback_data=f"{MessagesKeyboards.PREFIX_MC}:{account_id}")
        builder.adjust(1, 2 if has_custom else 1, 2, 2, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def offline_cooldown(
        account_id: int,
        current: int = 0,
        current_max: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [0, 1, 3, 6, 12, 24]
        is_random = bool(current_max and current_max > current)
        buttons = []
        for val in presets:
            if val == 0:
                label = s.offline_cooldown_off_label
            else:
                label = f"{val} ч"
            buttons.append(InlineKeyboardButton(
                text=label,
                callback_data=f"{MessagesKeyboards.PREFIX_OM}:cooldown_set:{account_id}:{val}",
                style="success" if not is_random and current == val else None,
            ))
        for i in range(0, len(buttons), 3):
            builder.row(*buttons[i:i+3])
        is_custom = not is_random and current not in presets
        builder.row(
            InlineKeyboardButton(
                text=(f"✏️ Указать своё: {current} ч" if is_custom else "✏️ Указать своё"),
                callback_data=f"{MessagesKeyboards.PREFIX_OM}:cooldown_custom:{account_id}",
                style="success" if is_custom else None,
            ),
        )
        builder.row(
            InlineKeyboardButton(text=s.btn_back,
                                 callback_data=f"{MessagesKeyboards.PREFIX_OM}:{account_id}"),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def offline_delay_menu(
        account_id: int,
        current: int = 0,
        current_max: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        options = [0, 1, 3, 5, 10, 15]
        is_random = bool(current_max and current_max > current)
        buttons = []
        for val in options:
            label = _seconds_delay_label(val)
            buttons.append(InlineKeyboardButton(
                text=label,
                callback_data=f"{MessagesKeyboards.PREFIX_OM}:set_delay:{account_id}:{val}",
                style="success" if not is_random and current == val else None,
            ))
        for index in range(0, len(buttons), 3):
            builder.row(*buttons[index:index + 3])
        is_custom = not is_random and current not in options
        builder.row(
            InlineKeyboardButton(
                text=(f"🎲 Случайно: {current}–{current_max} сек" if is_random else "🎲 Случайно"),
                callback_data=f"{MessagesKeyboards.PREFIX_OM}:delay_random:{account_id}",
                style="success" if is_random else None,
            ),
            InlineKeyboardButton(
                text=(f"✏️ Указать своё: {current} сек" if is_custom else "✏️ Указать своё"),
                callback_data=f"{MessagesKeyboards.PREFIX_OM}:delay_custom:{account_id}",
                style="success" if is_custom else None,
            ),
        )
        builder.row(
            InlineKeyboardButton(text=s.btn_back,
                                 callback_data=f"{MessagesKeyboards.PREFIX_OM}:{account_id}"),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def offline_time_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{MessagesKeyboards.PREFIX_OM}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def templates_menu(account_id: int, templates: list, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        for tmpl in templates:
            builder.button(
                text=tmpl.name,
                callback_data=f"{MessagesKeyboards.PREFIX_MT}:tmpl:{account_id}:{tmpl.id}",
                style="success" if tmpl.is_active else "danger",
            )
        builder.button(text=s.tmpl_create_btn,
                       callback_data=f"{MessagesKeyboards.PREFIX_MT}:create:{account_id}")
        builder.button(text=s.btn_back, callback_data=f"{MessagesKeyboards.PREFIX_MC}:{account_id}")
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def template_detail(account_id: int, tmpl_id: int, is_active: bool, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="⏸ Отключить" if is_active else "▶️ Включить",
            callback_data=f"{MessagesKeyboards.PREFIX_MT}:toggle:{account_id}:{tmpl_id}",
            style="danger" if is_active else "success",
        )
        builder.button(text=s.tmpl_edit_name_btn,
                       callback_data=f"{MessagesKeyboards.PREFIX_MT}:edit_name:{account_id}:{tmpl_id}")
        builder.button(text=s.tmpl_edit_text_btn,
                       callback_data=f"{MessagesKeyboards.PREFIX_MT}:edit_text:{account_id}:{tmpl_id}")
        builder.button(text=s.tmpl_del_btn,
                       callback_data=f"{MessagesKeyboards.PREFIX_MT}:del_confirm:{account_id}:{tmpl_id}")
        builder.button(text=s.btn_back,
                       callback_data=f"{MessagesKeyboards.PREFIX_MT}:{account_id}")
        builder.adjust(1, 2, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def template_delete_confirm(account_id: int, tmpl_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.tmpl_del_confirm,
                       callback_data=f"{MessagesKeyboards.PREFIX_MT}:del:{account_id}:{tmpl_id}")
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{MessagesKeyboards.PREFIX_MT}:tmpl:{account_id}:{tmpl_id}",
            style=None,
        )
        builder.adjust(2)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def template_input_cancel(account_id: int, tmpl_id: int = None, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        if tmpl_id:
            builder.button(text=s.btn_cancel,
                           callback_data=f"{MessagesKeyboards.PREFIX_MT}:tmpl:{account_id}:{tmpl_id}")
        else:
            builder.button(text=s.btn_cancel,
                           callback_data=f"{MessagesKeyboards.PREFIX_MT}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def template_step2_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_back,
                       callback_data=f"{MessagesKeyboards.PREFIX_MT}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    @with_instruction("review_chat")
    def review_chat_message_menu(
        account_id: int,
        enabled: bool,
        delay: int,
        delay_max: int = None,
        s=None,
        has_custom: bool = False,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        delay_text = _seconds_delay_value(delay, delay_max)
        builder.button(
            text="⏸ Отключить" if enabled else "▶️ Включить",
            callback_data=f"{MessagesKeyboards.PREFIX_RCM}:toggle:{account_id}",
            style="danger" if enabled else "success",
        )
        builder.button(text=s.rcm_edit_btn,
                       callback_data=f"{MessagesKeyboards.PREFIX_RCM}:edit:{account_id}")
        if has_custom:
            builder.button(
                text="↩️ Сбросить",
                callback_data=f"{MessagesKeyboards.PREFIX_RCM}:reset:{account_id}",
                style="danger",
            )
        builder.button(text="⭐ Ответы по звёздам",
                       callback_data=f"{MessagesKeyboards.PREFIX_RCM}:stars:{account_id}")
        builder.button(text=s.rcm_delay_btn.format(delay=delay_text),
                       callback_data=f"{MessagesKeyboards.PREFIX_RCM}:delay:{account_id}")
        builder.button(text=s.btn_back, callback_data=f"{MessagesKeyboards.PREFIX_MC}:{account_id}")
        builder.adjust(1, 2 if has_custom else 1, 2, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def review_chat_message_edit_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{MessagesKeyboards.PREFIX_RCM}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def review_chat_message_delay(
        account_id: int,
        current: int = 0,
        current_max: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [0, 3, 5, 10, 15, 30]
        is_random = bool(current_max and current_max > current)
        for i in range(0, len(presets), 3):
            row = []
            for val in presets[i:i+3]:
                row.append(InlineKeyboardButton(
                    text=_seconds_delay_label(val),
                    callback_data=f"{MessagesKeyboards.PREFIX_RCM}:delay_set:{account_id}:{val}",
                    style="success" if not is_random and current == val else None,
                ))
            builder.row(*row)
        builder.row(
            InlineKeyboardButton(
                text=(f"🎲 Случайно: {current}–{current_max} сек" if is_random else "🎲 Случайно"),
                callback_data=f"{MessagesKeyboards.PREFIX_RCM}:delay_random:{account_id}",
                style="success" if is_random else None,
            ),
            InlineKeyboardButton(
                text=(f"✏️ Указать своё: {current} сек" if not is_random and current not in presets else "✏️ Указать своё"),
                callback_data=f"{MessagesKeyboards.PREFIX_RCM}:delay_custom:{account_id}",
                style="success" if not is_random and current not in presets else None,
            ),
        )
        builder.row(
            InlineKeyboardButton(text=s.btn_back,
                                 callback_data=f"{MessagesKeyboards.PREFIX_RCM}:{account_id}"),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def review_chat_message_delay_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{MessagesKeyboards.PREFIX_RCM}:delay:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def rcm_stars_menu(account_id: int, star_has_template: dict = None, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        if star_has_template is None: star_has_template = {}
        builder = InlineKeyboardBuilder()
        stars_labels = {n: f"⭐ {n}" for n in range(1, 6)}
        for star in [5, 4, 3, 2, 1]:
            builder.button(
                text=f"{stars_labels[star]}",
                callback_data=f"{MessagesKeyboards.PREFIX_RCM}:star:{account_id}:{star}",
            )
        builder.button(text=s.btn_back, callback_data=f"{MessagesKeyboards.PREFIX_RCM}:{account_id}")
        builder.adjust(2, 2, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def rcm_star_detail(account_id: int, star: int, has_template: bool = False, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="✏️ Изменить",
            callback_data=f"{MessagesKeyboards.PREFIX_RCM}:star_edit:{account_id}:{star}",
        )
        if has_template:
            builder.button(
                text="🔄 Сбросить",
                callback_data=f"{MessagesKeyboards.PREFIX_RCM}:star_del:{account_id}:{star}",
            )
        builder.button(
            text=s.btn_back,
            callback_data=f"{MessagesKeyboards.PREFIX_RCM}:stars:{account_id}",
        )
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def rcm_star_edit_cancel(account_id: int, star: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{MessagesKeyboards.PREFIX_RCM}:star:{account_id}:{star}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    @with_instruction("confirmation_chat")
    def confirmation_chat_message_menu(
        account_id: int,
        enabled: bool,
        delay: int,
        delay_max: int = None,
        s=None,
        has_custom: bool = False,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        delay_text = _seconds_delay_value(delay, delay_max)
        builder.button(
            text="⏸ Отключить" if enabled else "▶️ Включить",
            callback_data=f"{MessagesKeyboards.PREFIX_CCM}:toggle:{account_id}",
            style="danger" if enabled else "success",
        )
        builder.button(text=s.ccm_edit_btn,
                       callback_data=f"{MessagesKeyboards.PREFIX_CCM}:edit:{account_id}")
        if has_custom:
            builder.button(
                text="↩️ Сбросить",
                callback_data=f"{MessagesKeyboards.PREFIX_CCM}:reset:{account_id}",
                style="danger",
            )
        builder.button(text=s.ccm_delay_btn.format(delay=delay_text),
                       callback_data=f"{MessagesKeyboards.PREFIX_CCM}:delay:{account_id}")
        builder.button(text=s.btn_back, callback_data=f"{MessagesKeyboards.PREFIX_MC}:{account_id}")
        if has_custom:
            builder.adjust(1, 2, 1, 1)
        else:
            builder.adjust(1, 2, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def confirmation_chat_message_edit_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{MessagesKeyboards.PREFIX_CCM}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def confirmation_chat_message_delay(
        account_id: int,
        current: int = 0,
        current_max: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [0, 3, 5, 10, 15, 30]
        is_random = bool(current_max and current_max > current)
        for i in range(0, len(presets), 3):
            row = []
            for val in presets[i:i+3]:
                row.append(InlineKeyboardButton(
                    text=_seconds_delay_label(val),
                    callback_data=f"{MessagesKeyboards.PREFIX_CCM}:delay_set:{account_id}:{val}",
                    style="success" if not is_random and current == val else None,
                ))
            builder.row(*row)
        builder.row(
            InlineKeyboardButton(
                text=(f"🎲 Случайно: {current}–{current_max} сек" if is_random else "🎲 Случайно"),
                callback_data=f"{MessagesKeyboards.PREFIX_CCM}:delay_random:{account_id}",
                style="success" if is_random else None,
            ),
            InlineKeyboardButton(
                text=(f"✏️ Указать своё: {current} сек" if not is_random and current not in presets else "✏️ Указать своё"),
                callback_data=f"{MessagesKeyboards.PREFIX_CCM}:delay_custom:{account_id}",
                style="success" if not is_random and current not in presets else None,
            ),
        )
        builder.row(
            InlineKeyboardButton(text=s.btn_back,
                                 callback_data=f"{MessagesKeyboards.PREFIX_CCM}:{account_id}"),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def confirmation_chat_message_delay_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{MessagesKeyboards.PREFIX_CCM}:delay:{account_id}")
        return finalize_settings_markup(builder.as_markup())
