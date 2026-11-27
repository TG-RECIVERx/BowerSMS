import os
import asyncio
import logging
import json
import re
from pathlib import Path

import aiohttp
import aiosqlite
from aiohttp import web
from dotenv import load_dotenv

from aiogram import Bot, Dispatcher, Router, F
from aiogram.filters import Command, StateFilter
from aiogram.types import Message, CallbackQuery
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder

load_dotenv()

# ==========================================
# 1. CONFIG
# ==========================================
BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
BASE_URL = "https://smsbower.page/stubs/handler_api.php"
COUNTRIES_FILE = "countries.txt"
DB_FILE = "/data/bot_data.db" if os.path.exists("/data") else "bot_data.db"

TELEGRAM_SERVICE = "tg"

CHECKER_URL = "http://api.agbots.site:8080/check/"
CHECKER_USER = "user8354"
CHECKER_KEY = "SIGUzg7Xf7euGs8B"

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

router = Router()

# ==========================================
# 2. FSM STATES
# ==========================================
class UserStates(StatesGroup):
    waiting_api_key = State()
    waiting_custom_qty = State()
    admin_add_country = State()
    admin_remove_country = State()

# ==========================================
# 3. KEYBOARDS (Updated - Two Different States)
# ==========================================
def main_reply_menu():
    b = ReplyKeyboardBuilder()
    b.button(text="🛒 Buy Telegram Number")
    b.button(text="📋 Active Numbers")
    b.button(text="💰 Check Balance")
    b.button(text="⚙️ Profile")
    b.adjust(2, 2)
    return b.as_markup(resize_keyboard=True)

def admin_reply_menu():
    b = ReplyKeyboardBuilder()
    b.button(text="✅ Add Country")
    b.button(text="❌ Remove Country")
    b.button(text="📋 List Countries")
    b.button(text="⬅️ Back to User Menu")
    b.adjust(2, 2)
    return b.as_markup(resize_keyboard=True)

def profile_menu():
    b = InlineKeyboardBuilder()
    b.button(text="🔑 Change API Key", callback_data="change_key")
    b.button(text="⬅️ Back to Menu", callback_data="menu_main")
    b.adjust(1)
    return b.as_markup()

# কোড আসার আগে (Waiting State)
def waiting_keyboard(activation_id: str):
    b = InlineKeyboardBuilder()
    b.button(text="🔄 Refresh OTP", callback_data=f"refresh_{activation_id}")
    b.button(text="❌ Cancel Number", callback_data=f"cancel_{activation_id}")
    b.adjust(2)
    return b.as_markup()

# কোড আসার পর (OTP Received)
def otp_received_keyboard(activation_id: str):
    b = InlineKeyboardBuilder()
    b.button(text="🔄 Resend SMS (Wrong Code)", callback_data=f"resend_{activation_id}")
    b.button(text="❌ Cancel Number", callback_data=f"cancel_{activation_id}")
    b.adjust(2)
    return b.as_markup()

def active_numbers_menu(activations: list):
    b = InlineKeyboardBuilder()
    for act in activations:
        aid = str(act.get("activationId", ""))
        phone = str(act.get("phoneNumber", "Unknown"))
        if aid:
            b.button(text=f"❌ Cancel +{phone}", callback_data=f"cancel_{aid}")
    b.button(text="⬅️ Back to Menu", callback_data="menu_main")
    b.adjust(1)
    return b.as_markup()

# ==========================================
# 4. HELPERS
# ==========================================
def country_code_to_flag(code: str) -> str:
    if not code or len(code) != 2:
        return "🌍"
    code = code.upper()
    return chr(ord(code[0]) + 127397) + chr(ord(code[1]) + 127397)

def format_tg_status(raw_status) -> tuple[str, bool]:
    if raw_status is None:
        return "Check Failed", False
    if isinstance(raw_status, bool):
        st = "occupied" if raw_status is True else "unoccupied"
    elif isinstance(raw_status, dict):
        st = str(raw_status.get("status") or raw_status.get("result") or raw_status.get("msg") or "").strip().lower()
    else:
        st = str(raw_status).strip().lower()

    if "api_error" in st or "check_failed" in st or not st:
        return "Check Failed", False

    fresh_signals = ["unoccupied", "not_registered", "unregistered", "free", "fresh", "available", "false", "0"]
    if any(w in st for w in fresh_signals):
        if "banned" in st and not any(neg in st for neg in ["not", "un", "no", "non", "false"]):
            return "Banned", False
        return "Fresh", True

    if any(w in st for w in ["flood", "locked", "lock", "wait", "restricted", "2fa"]):
        return "Locked", False
    if any(w in st for w in ["occupied", "registered", "taken", "used", "true", "1"]):
        return "Registered", False
    if "banned" in st or "ban" in st:
        return "Banned", False

    clean = re.sub(r"phone_number_", "", st, flags=re.IGNORECASE).replace("_", " ").strip().title()
    return clean, False

async def check_single_number(phone: str) -> tuple[str, bool]:
    clean = re.sub(r"[^\d]", "", str(phone))
    if not clean:
        return "Check Failed", False
    
    payload = {
        "auth": CHECKER_USER,
        "api_key": CHECKER_KEY,
        "phone_numbers": [f"+{clean}"]
    }
    
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(CHECKER_URL, json=payload, timeout=60.0) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    logger.info(f"Checker response for {phone}: {data}")
                    
                    if str(data.get("status")) == "200":
                        result_obj = data.get("result_obj", {})
                        if result_obj:
                            for key, status in result_obj.items():
                                logger.info(f"Checker result: {key} -> {status}")
                                return format_tg_status(status)
                    else:
                        logger.error(f"Checker API error: {data}")
    except asyncio.TimeoutError:
        logger.error(f"Checker timeout for {phone}")
    except Exception as e:
        logger.error(f"Checker error: {e}")
    
    return "Check Failed", False

# ==========================================
# 5. DATABASE
# ==========================================
async def init_db():
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, api_key TEXT)")
        await db.execute("CREATE TABLE IF NOT EXISTS allowed_countries (name TEXT PRIMARY KEY, country_id INTEGER, code TEXT)")
        await db.execute("CREATE TABLE IF NOT EXISTS active_activations (act_id TEXT PRIMARY KEY, user_id INTEGER, phone TEXT, service TEXT)")
        await db.commit()

async def get_user_api_key(user_id: int) -> str | None:
    async with aiosqlite.connect(DB_FILE) as db:
        async with db.execute("SELECT api_key FROM users WHERE user_id=?", (user_id,)) as cur:
            row = await cur.fetchone()
            return row[0] if row else None

async def set_user_api_key(user_id: int, api_key: str):
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("INSERT OR REPLACE INTO users VALUES (?, ?)", (user_id, api_key))
        await db.commit()

async def get_allowed_countries() -> dict:
    async with aiosqlite.connect(DB_FILE) as db:
        async with db.execute("SELECT name, country_id, code FROM allowed_countries") as cur:
            rows = await cur.fetchall()
            return {r[0]: {"id": r[1], "code": r[2]} for r in rows}

async def add_country_db(name: str, cid: int, code: str):
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("INSERT OR REPLACE INTO allowed_countries VALUES (?, ?, ?)", (name.lower(), cid, code.lower()))
        await db.commit()

async def remove_country_db(name: str):
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("DELETE FROM allowed_countries WHERE name=?", (name.lower(),))
        await db.commit()

async def add_active_activation(user_id: int, act_id: str, phone: str, service: str):
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("INSERT OR REPLACE INTO active_activations VALUES (?, ?, ?, ?)", (act_id, user_id, phone, service))
        await db.commit()

async def remove_active_activation(act_id: str):
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("DELETE FROM active_activations WHERE act_id=?", (act_id,))
        await db.commit()

async def get_user_activations(user_id: int) -> list:
    async with aiosqlite.connect(DB_FILE) as db:
        async with db.execute("SELECT act_id, phone FROM active_activations WHERE user_id=?", (user_id,)) as cur:
            rows = await cur.fetchall()
            return [{"activationId": r[0], "phoneNumber": r[1]} for r in rows]

# ==========================================
# 6. MASTER COUNTRIES
# ==========================================
def load_master_countries() -> dict:
    countries = {}
    path = Path(COUNTRIES_FILE)
    if not path.exists():
        return countries
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(":")
            if len(parts) >= 3:
                name, cid, code = parts[0].strip(), parts[1].strip(), parts[2].strip()
                try:
                    countries[name.lower()] = {"id": int(cid), "code": code.lower()}
                except ValueError:
                    continue
    return countries

MASTER_COUNTRIES = load_master_countries()

# ==========================================
# 7. SMSBOWER API
# ==========================================
async def api_call(session: aiohttp.ClientSession, api_key: str, action: str, **kwargs) -> str:
    params = {"api_key": api_key, "action": action, **kwargs}
    try:
        async with session.get(BASE_URL, params=params, timeout=aiohttp.ClientTimeout(total=20)) as resp:
            result = (await resp.text()).strip()
            logger.info(f"API {action}: {result[:150]}")
            return result
    except Exception as e:
        logger.error(f"API Error {action}: {e}")
        return f"ERROR: {e}"

# ==========================================
# 8. MESSAGE HANDLERS
# ==========================================
@router.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    user_id = message.from_user.id
    api_key = await get_user_api_key(user_id)
    
    reply_markup = main_reply_menu()
    
    if not api_key:
        await message.answer(
            "<b>Welcome to Telegram Number Bot</b>\n\nPlease send your SMSBower API key to start.",
            parse_mode="HTML",
            reply_markup=reply_markup
        )
        await state.set_state(UserStates.waiting_api_key)
        return
    
    await message.answer(
        "<b>Main Menu</b>\n\nSelect an option from the keyboard below.",
        parse_mode="HTML",
        reply_markup=reply_markup
    )

@router.message(Command("admin"))
async def cmd_admin(message: Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer("❌ Access denied. Admin only.", reply_markup=main_reply_menu())
        return
    await message.answer(
        "<b>🔐 Admin Panel</b>\n\nSelect an option:",
        parse_mode="HTML",
        reply_markup=admin_reply_menu()
    )

@router.message(StateFilter(UserStates.waiting_api_key))
async def handle_api_key(message: Message, state: FSMContext, session: aiohttp.ClientSession):
    text = message.text.strip()
    res = await api_call(session, text, "getBalance")
    if res.startswith("ACCESS_BALANCE:"):
        await set_user_api_key(message.from_user.id, text)
        await state.clear()
        await message.answer(
            f"<b>✅ API Key Saved!</b>\nBalance: ${res.split(':')[1]}",
            parse_mode="HTML",
            reply_markup=main_reply_menu()
        )
    else:
        await message.answer(f"<b>❌ Invalid API Key.</b>\nResponse: {res}", parse_mode="HTML")

@router.message(F.text == "🛒 Buy Telegram Number")
async def handle_buy_button(message: Message, state: FSMContext):
    api_key = await get_user_api_key(message.from_user.id)
    if not api_key:
        await message.answer("❌ Please set your API key first. Use /start", reply_markup=main_reply_menu())
        return
    
    await state.update_data(service=TELEGRAM_SERVICE)
    allowed = await get_allowed_countries()
    
    if not allowed:
        await message.answer("❌ No countries available. Ask admin to add.", parse_mode="HTML", reply_markup=main_reply_menu())
        return
    
    b = InlineKeyboardBuilder()
    for name, data in allowed.items():
        flag = country_code_to_flag(data["code"])
        b.button(text=f"{flag} {name.title()}", callback_data=f"cnt_{data['id']}_{name}_{data['code']}")
    b.button(text="⬅️ Back to Menu", callback_data="menu_main")
    b.adjust(2)
    
    await message.answer("<b>📱 Telegram Number</b>\n\nSelect a Country:", parse_mode="HTML", reply_markup=b.as_markup())

@router.message(F.text == "📋 Active Numbers")
async def handle_active_numbers(message: Message):
    user_id = message.from_user.id
    activations = await get_user_activations(user_id)
    
    if not activations:
        await message.answer("✅ No active numbers at the moment.", reply_markup=main_reply_menu())
        return
    
    await message.answer(
        "<b>📋 Your Active Numbers</b>\n\nSelect a number to cancel:",
        parse_mode="HTML",
        reply_markup=active_numbers_menu(activations)
    )

@router.message(F.text == "💰 Check Balance")
async def handle_balance(message: Message, session: aiohttp.ClientSession):
    api_key = await get_user_api_key(message.from_user.id)
    if not api_key:
        await message.answer("❌ API key not set.", reply_markup=main_reply_menu())
        return
    res = await api_call(session, api_key, "getBalance")
    if res.startswith("ACCESS_BALANCE:"):
        await message.answer(f"<b>💰 Current Balance:</b> ${res.split(':')[1]}", parse_mode="HTML", reply_markup=main_reply_menu())
    else:
        await message.answer(f"<b>❌ Error:</b> {res}", parse_mode="HTML", reply_markup=main_reply_menu())

@router.message(F.text == "⚙️ Profile")
async def handle_profile(message: Message):
    await message.answer("<b>⚙️ Profile Settings</b>", parse_mode="HTML", reply_markup=profile_menu())

@router.message(F.text == "✅ Add Country")
async def admin_add_country_btn(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer("Send country as 'name id code' (e.g., 'bangladesh 60 bd').", parse_mode="HTML")
    await state.set_state(UserStates.admin_add_country)

@router.message(F.text == "❌ Remove Country")
async def admin_rem_country_btn(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer("Send country name to remove.", parse_mode="HTML")
    await state.set_state(UserStates.admin_remove_country)

@router.message(F.text == "📋 List Countries")
async def admin_list_countries_btn(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    allowed = await get_allowed_countries()
    if not allowed:
        text = "No countries added yet."
    else:
        text = "<b>Allowed Countries:</b>\n\n"
        for name, data in allowed.items():
            flag = country_code_to_flag(data["code"])
            text += f"{flag} {name.title()} (ID: {data['id']})\n"
    await message.answer(text, parse_mode="HTML", reply_markup=admin_reply_menu())

@router.message(F.text == "⬅️ Back to User Menu")
async def admin_back_btn(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("<b>Main Menu</b>", parse_mode="HTML", reply_markup=main_reply_menu())

@router.message(StateFilter(UserStates.waiting_custom_qty))
async def handle_custom_qty(message: Message, state: FSMContext):
    try:
        qty = int(message.text.strip())
        if 0 < qty <= 100:
            await state.update_data(quantity=qty)
            await state.clear()
            await show_confirm(message, state)
        else:
            raise ValueError
    except ValueError:
        await message.answer("Send a number between 1-100.")

@router.message(StateFilter(UserStates.admin_add_country))
async def admin_add_country_handler(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.strip().lower()
    if text in MASTER_COUNTRIES:
        data = MASTER_COUNTRIES[text]
        await add_country_db(text, data["id"], data["code"])
        flag = country_code_to_flag(data["code"])
        await message.answer(
            f"<b>✅ Added:</b> {flag} {text.title()} (ID: {data['id']})",
            parse_mode="HTML",
            reply_markup=admin_reply_menu()
        )
    else:
        parts = text.split()
        if len(parts) == 3 and parts[1].isdigit():
            await add_country_db(parts[0], int(parts[1]), parts[2])
            flag = country_code_to_flag(parts[2])
            await message.answer(
                f"<b>✅ Added:</b> {flag} {parts[0].title()} (ID: {parts[1]})",
                parse_mode="HTML",
                reply_markup=admin_reply_menu()
            )
        else:
            await message.answer(
                "Format: 'name id code' (e.g., 'bangladesh 60 bd')",
                parse_mode="HTML",
                reply_markup=admin_reply_menu()
            )
    await state.clear()

@router.message(StateFilter(UserStates.admin_remove_country))
async def admin_remove_country_handler(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await remove_country_db(message.text.strip().lower())
    await message.answer(
        f"<b>✅ Removed:</b> {message.text.strip().title()}",
        parse_mode="HTML",
        reply_markup=admin_reply_menu()
    )
    await state.clear()

# ==========================================
# 9. CALLBACK HANDLERS
# ==========================================
@router.callback_query(F.data == "menu_main")
async def cb_menu(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    reply_markup = admin_reply_menu() if callback.from_user.id == ADMIN_ID else main_reply_menu()
    try:
        await callback.message.edit_text(
            "<b>Main Menu</b>\n\nSelect an option from the keyboard below.",
            parse_mode="HTML",
            reply_markup=reply_markup
        )
    except Exception:
        await callback.message.answer(
            "<b>Main Menu</b>\n\nSelect an option from the keyboard below.",
            parse_mode="HTML",
            reply_markup=reply_markup
        )
    await callback.answer()

@router.callback_query(F.data == "change_key")
async def cb_change_key(callback: CallbackQuery, state: FSMContext):
    await callback.message.edit_text("Send your new SMSBower API key.", parse_mode="HTML")
    await state.set_state(UserStates.waiting_api_key)
    await callback.answer()

@router.callback_query(F.data.startswith("cnt_"))
async def cb_cnt_selected(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split("_", 3)
    cnt_id, cnt_name, cnt_code = parts[1], parts[2], parts[3]
    flag = country_code_to_flag(cnt_code)
    
    await state.update_data(country=cnt_id, country_name=cnt_name, country_code=cnt_code)
    
    b = InlineKeyboardBuilder()
    for q in [1, 3, 5, 10]:
        b.button(text=str(q), callback_data=f"qty_{q}")
    b.button(text="⚙️ Custom", callback_data="qty_custom")
    b.button(text="⬅️ Back", callback_data="menu_main")
    b.adjust(3, 2)
    
    text = (
        f"<b>📱 Service:</b> Telegram\n"
        f"{flag} <b>Country:</b> {cnt_name.title()}\n\n"
        f"<b>How many numbers?</b>"
    )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=b.as_markup())
    await callback.answer()

@router.callback_query(F.data.startswith("qty_"))
async def cb_qty(callback: CallbackQuery, state: FSMContext):
    q = callback.data.split("_")[1]
    if q == "custom":
        await callback.message.edit_text("Send custom quantity (1-100):", parse_mode="HTML")
        await state.set_state(UserStates.waiting_custom_qty)
        await callback.answer()
        return
    await state.update_data(quantity=int(q))
    await show_confirm(callback, state)
    await callback.answer()

async def show_confirm(update_obj, state: FSMContext):
    data = await state.get_data()
    cnt_name = data.get("country_name")
    cnt_code = data.get("country_code", "")
    qty = data.get("quantity")
    flag = country_code_to_flag(cnt_code)
    
    text = (
        f"<b>📋 Order Summary</b>\n\n"
        f"<b>Service:</b> Telegram\n"
        f"{flag} <b>Country:</b> {cnt_name.title()}\n"
        f"<b>Quantity:</b> {qty}\n\n"
        f"<b>Confirm purchase?</b>"
    )
    b = InlineKeyboardBuilder()
    b.button(text="✅ Confirm & Buy", callback_data="confirm_buy")
    b.button(text="❌ Cancel", callback_data="menu_main")
    b.adjust(1)
    
    if isinstance(update_obj, CallbackQuery):
        await update_obj.message.edit_text(text, parse_mode="HTML", reply_markup=b.as_markup())
    else:
        await update_obj.answer(text, parse_mode="HTML", reply_markup=b.as_markup())

@router.callback_query(F.data == "confirm_buy")
async def cb_confirm_buy(callback: CallbackQuery, state: FSMContext, session: aiohttp.ClientSession):
    data = await state.get_data()
    api_key = await get_user_api_key(callback.from_user.id)
    cnt_id = data.get("country")
    qty = data.get("quantity")
    user_id = callback.from_user.id
    
    await callback.message.edit_text(f"⏳ Buying {qty} Telegram number(s)...")
    bought = []
    
    for i in range(qty):
        res = await api_call(session, api_key, "getNumberV2", service=TELEGRAM_SERVICE, country=cnt_id)
        logger.info(f"Buy attempt {i+1}/{qty}: {res}")
        
        try:
            json_data = json.loads(res)
            if "activationId" in json_data and "phoneNumber" in json_data:
                bought.append({
                    "activationId": str(json_data["activationId"]),
                    "phoneNumber": str(json_data["phoneNumber"]),
                    "activationCost": float(json_data.get("activationCost", 0))
                })
                if i < qty - 1:
                    await asyncio.sleep(1)
                continue
        except json.JSONDecodeError:
            pass
        
        if res.startswith("ACCESS_NUMBER:"):
            parts = res.split(":")
            if len(parts) >= 3:
                bought.append({"activationId": parts[1], "phoneNumber": parts[2], "activationCost": 0.0})
                if i < qty - 1:
                    await asyncio.sleep(1)
                continue
        
        logger.error(f"Failed to buy number {i+1}: {res}")
        break
    
    if not bought:
        await callback.message.edit_text(
            f"<b>❌ Failed to buy numbers.</b>\n\n"
            f"Possible reasons:\n"
            f"• Out of stock\n"
            f"• Insufficient balance\n"
            f"• Service unavailable\n\n"
            f"Try again later.",
            parse_mode="HTML"
        )
        await callback.answer()
        return
    
    text = f"<b>✅ Successfully Bought {len(bought)} Number(s)!</b>\n\n"
    for idx, num in enumerate(bought):
        status_label, is_fresh = await check_single_number(num["phoneNumber"])
        status_emoji = {"Fresh": "🟢", "Registered": "🔵", "Locked": "🟡", "Banned": "🔴", "Check Failed": "⚪"}.get(status_label, "⚪")
        
        text += f"<b>#{idx+1}</b>\n"
        text += f"📞 Phone: <code>{num['phoneNumber']}</code>\n"
        text += f"💰 Exact Cost: <b>${num['activationCost']:.3f}</b>\n"
        text += f"📊 TG Status: {status_emoji} <b>{status_label}</b>\n\n"
        
        await add_active_activation(user_id, num["activationId"], num["phoneNumber"], TELEGRAM_SERVICE)
    
    text += "⏳ <i>Waiting for OTPs...</i>"
    await callback.message.edit_text(text, parse_mode="HTML")
    await callback.answer()
    
    for num in bought:
        asyncio.create_task(poll_for_otp(callback.bot, user_id, num['activationId'], num['phoneNumber'], api_key))

# Refresh Button (কোড আসার আগে)
@router.callback_query(F.data.startswith("refresh_"))
async def cb_refresh(callback: CallbackQuery, session: aiohttp.ClientSession):
    act_id = callback.data.replace("refresh_", "")
    api_key = await get_user_api_key(callback.from_user.id)
    
    # Check current status
    res = await api_call(session, api_key, "getStatus", id=act_id)
    
    if res.startswith("STATUS_OK:"):
        code = res.split(":", 1)[1]
        await callback.message.edit_text(
            f"<b>🎉 OTP Already Received!</b>\n\n🔑 Code: <code>{code}</code>",
            parse_mode="HTML",
            reply_markup=otp_received_keyboard(act_id)
        )
    elif res == "STATUS_CANCEL":
        await callback.message.edit_text("<b>❌ Number Cancelled</b>", parse_mode="HTML")
        await remove_active_activation(act_id)
    else:
        await callback.message.edit_text(
            f"<b>⏳ Still Waiting for OTP...</b>\n\nStatus: <code>{res}</code>",
            parse_mode="HTML",
            reply_markup=waiting_keyboard(act_id)
        )
    
    await callback.answer()

# Cancel Button (যেকোনো সময়)
@router.callback_query(F.data.startswith("cancel_"))
async def cb_cancel(callback: CallbackQuery, session: aiohttp.ClientSession):
    act_id = callback.data.replace("cancel_", "")
    api_key = await get_user_api_key(callback.from_user.id)
    
    res = await api_call(session, api_key, "setStatus", id=act_id, status="8")
    
    if "ACCESS_CANCEL" in res:
        await callback.message.edit_text("<b>❌ Number Cancelled Successfully</b>", parse_mode="HTML")
        await remove_active_activation(act_id)
    elif "EARLY_CANCEL_DENIED" in res:
        await callback.message.edit_text(
            "<b>⚠️ Cannot cancel yet!</b>\n\nPlease wait 2 minutes after purchase, then try again.",
            parse_mode="HTML",
            reply_markup=waiting_keyboard(act_id)
        )
    else:
        await callback.message.edit_text(f"<b>❌ Cancel Failed:</b>\n<code>{res}</code>", parse_mode="HTML")
    
    await callback.answer()

# Resend Button (কোড আসার পর, ভুল কোড হলে)
@router.callback_query(F.data.startswith("resend_"))
async def cb_resend(callback: CallbackQuery, session: aiohttp.ClientSession):
    act_id = callback.data.replace("resend_", "")
    api_key = await get_user_api_key(callback.from_user.id)
    
    res = await api_call(session, api_key, "setStatus", id=act_id, status="3")
    
    if "ACCESS_RETRY_GET" in res:
        await callback.message.edit_text(
            "<b>🔄 Resend Requested!</b>\n\nWaiting for new SMS...",
            parse_mode="HTML",
            reply_markup=waiting_keyboard(act_id)
        )
        # Start polling again for new code
        asyncio.create_task(poll_for_otp(callback.bot, callback.from_user.id, act_id, "N/A", api_key, is_resend=True))
    else:
        await callback.message.edit_text(f"<b>❌ Resend Failed:</b>\n<code>{res}</code>", parse_mode="HTML")
    
    await callback.answer()

# ==========================================
# 10. OTP POLLING (Updated - Shows Waiting Keyboard)
# ==========================================
async def poll_for_otp(bot: Bot, user_id: int, act_id: str, phone: str, api_key: str, is_resend: bool = False):
    async with aiohttp.ClientSession() as session:
        timeout = 180 if is_resend else 90
        for attempt in range(timeout // 2):
            await asyncio.sleep(2)
            res = await api_call(session, api_key, "getStatus", id=act_id)
            
            if res.startswith("STATUS_OK:"):
                code = res.split(":", 1)[1]
                text = f"<b>🎉 OTP Received!</b>\n\n📞 Phone: <code>{phone}</code>\n🔑 Code: <code>{code}</code>"
                await bot.send_message(
                    user_id,
                    text,
                    parse_mode="HTML",
                    reply_markup=otp_received_keyboard(act_id)  # Resend + Cancel
                )
                return
            elif res == "STATUS_CANCEL":
                await bot.send_message(user_id, f"<b>❌ Cancelled</b>\n📞 Phone: <code>{phone}</code>", parse_mode="HTML")
                await remove_active_activation(act_id)
                return
        
        # Timeout - Send message with waiting keyboard
        await bot.send_message(
            user_id,
            f"<b>⏳ Timeout - No OTP Received</b>\n\n📞 Phone: <code>{phone}</code>\n\nYou can refresh or cancel.",
            parse_mode="HTML",
            reply_markup=waiting_keyboard(act_id)  # Refresh + Cancel
        )

# ==========================================
# 11. RENDER KEEP-ALIVE
# ==========================================
async def health_check(request):
    return web.Response(text="✅ Bot Running 24/7")

async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info(f"🌐 Web server running on port {port}")
    while True:
        await asyncio.sleep(3600)

# ==========================================
# 12. MAIN
# ==========================================
async def main():
    if not BOT_TOKEN:
        logger.error("BOT_TOKEN missing!")
        return
    
    await init_db()
    
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)
    
    async with aiohttp.ClientSession() as session:
        dp["session"] = session
        asyncio.create_task(start_web_server())
        
        logger.info("🚀 Bot starting...")
        await dp.start_polling(bot)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped")
