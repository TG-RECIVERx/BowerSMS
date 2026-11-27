from aiogram.types import InlineKeyboardMarkup, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder


def main_reply_menu() -> ReplyKeyboardMarkup:
    b = ReplyKeyboardBuilder()
    b.button(text="🛒 Buy Telegram Number", style="success")
    b.button(text="📋 Active Numbers", style="primary")
    b.button(text="💰 Check Balance", style="primary")
    b.button(text="⚙️ Profile", style="primary")
    b.adjust(2, 2)
    return b.as_markup(resize_keyboard=True)


def admin_reply_menu() -> ReplyKeyboardMarkup:
    b = ReplyKeyboardBuilder()
    b.button(text="✅ Add Country", style="success")
    b.button(text="❌ Remove Country", style="danger")
    b.button(text="📋 List Countries", style="primary")
    b.button(text="⬅️ Back to User Menu", style="primary")
    b.adjust(2, 2)
    return b.as_markup(resize_keyboard=True)


def profile_menu() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🔑 Change API Key", callback_data="change_key")
    b.button(text="⬅️ Back to Menu", callback_data="menu_main")
    b.adjust(1)
    return b.as_markup()


def number_action_menu(activation_id: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="✅ Complete (Code Used)", callback_data=f"act_6_{activation_id}")
    b.button(text="🔄 Resend SMS (Wrong Code)", callback_data=f"act_3_{activation_id}")
    b.button(text="❌ Cancel & Refund", callback_data=f"act_8_{activation_id}")
    b.adjust(1)
    return b.as_markup()


def active_numbers_menu(activations: list) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for act in activations:
        # SMSBower API response অনুযায়ী সঠিক keys
        aid = str(act.get("activationId", ""))
        phone = str(act.get("phoneNumber", "Unknown"))
        if aid:
            b.button(text=f"❌ Cancel +{phone}", callback_data=f"act_8_{aid}")
    b.button(text="⬅️ Back to Menu", callback_data="menu_main")
    b.adjust(1)
    return b.as_markup()
