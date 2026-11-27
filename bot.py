import os
import asyncio
import logging
import json
from pathlib import Path

import aiohttp
import aiosqlite
from aiohttp import web
from dotenv import load_dotenv

from aiogram import Bot, Dispatcher, Router, F
from aiogram.filters import Command, StateFilter
from aiogram.types import Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder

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

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

router = Router()

def country_code_to_flag(code: str) -> str:
    if not code or len(code) != 2:
        return "🌍"
    code = code.upper()
    return chr(ord(code[0]) + 127397) + chr(ord(code[1]) + 127397)

# ==========================================
# 2. FSM STATES
# ==========================================
class UserStates(StatesGroup):
    waiting_api_key = State()
    waiting_custom_qty = State()
    admin_add_country = State()
    admin_remove_country = State()

# ==========================================
# 3. DATABASE
# ==========================================
async def init_db():
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, api_key TEXT)")
        await db.execute("CREATE TABLE IF NOT EXISTS allowed_countries (name TEXT PRIMARY KEY, country_id INTEGER, code TEXT)")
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

# ==========================================
# 4. MASTER COUNTRIES
# ==========================================
def load_master_countries() -> dict:
    countries = {}
    path = Path(COUNTRIES_FILE)
    if not path.exists():
        logger.warning(f"{COUNTRIES_FILE} not found!")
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
            elif len(parts) == 2:
                name, cid = parts[0].strip(), parts[1].strip()
                try:
                    countries[name.lower()] = {"id": int(cid), "code": name[:2]}
                except ValueError:
                    continue
    logger.info(f"Loaded {len(countries)} master countries")
    return countries

MASTER_COUNTRIES = load_master_countries()

# ==========================================
# 5. SMSBOWER API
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
# 6. KEYBOARD BUILDERS
# ==========================================
def permanent_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="🛒 Buy Telegram Number")]],
        resize_keyboard=True
    )

def main_menu_kb(is_admin: bool) -> InlineKeyboardBuilder:
    b = InlineKeyboardBuilder()
    b.button(text="💰 Check Balance", callback_data="balance")
    b.button(text="🔑 Change API Key", callback_data="change_key")
    if is_admin:
        b.button(text="✅ Add Country", callback_data="admin_add_cnt")
        b.button(text="❌ Remove Country", callback_data="admin_rem_cnt")
        b.button(text="📋 List Countries", callback_data="admin_list_cnt")
    b.adjust(1)
    return b.as_markup()

def qty_kb() -> InlineKeyboardBuilder:
    b = InlineKeyboardBuilder()
    for q in [1, 3, 5, 10, 15, 20]:
        b.button(text=str(q), callback_data=f"qty_{q}")
    b.button(text="⚙️ Custom", callback_data="qty_custom")
    b.adjust(3, 3, 1)
    return b.as_markup()

def number_action_menu(activation_id: str) -> InlineKeyboardBuilder:
    b = InlineKeyboardBuilder()
    b.button(text="✅ Complete (Code Used)", callback_data=f"act_6_{activation_id}")
    b.button(text="🔄 Resend SMS (Wrong Code)", callback_data=f"act_3_{activation_id}")
    b.button(text="❌ Cancel & Refund", callback_data=f"act_8_{activation_id}")
    b.adjust(1)
    return b.as_markup()

# ==========================================
# 7. HANDLERS
# ==========================================
@router.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    user_id = message.from_user.id
    api_key = await get_user_api_key(user_id)
    if not api_key:
        await message.answer(
            "<b>Welcome to Telegram Number Bot</b>\n\nSend your SMSBower API key to start.",
            parse_mode="HTML"
        )
        await state.set_state(UserStates.waiting_api_key)
        return
    
    await message.answer(
        "<b>Main Menu</b>\n\nClick the button below to buy a number:",
        parse_mode="HTML",
        reply_markup=main_menu_kb(user_id == ADMIN_ID)
    )
    await message.answer(
        "🛒 Use the button below to buy numbers anytime:",
        reply_markup=permanent_keyboard()
    )

@router.message(Command("debug"))
async def cmd_debug(message: Message, state: FSMContext, session: aiohttp.ClientSession):
    user_id = message.from_user.id
    api_key = await get_user_api_key(user_id)
    
    if not api_key:
        await message.answer("❌ API key not set. Use /start first.")
        return
    
    debug_text = "<b>🔍 Debug Info</b>\n\n"
    
    # 1. Balance
    res = await api_call(session, api_key, "getBalance")
    debug_text += f"<b>1. Balance:</b> {res}\n\n"
    
    # 2. Services (find Telegram)
    res = await api_call(session, api_key, "getServicesList")
    try:
        services = json.loads(res)
        telegram_services = [s for s in services.get("services", []) if "telegram" in s.get("name", "").lower() or s.get("code", "").lower() == "tg"]
        debug_text += f"<b>2. Telegram Services:</b>\n"
        for s in telegram_services[:5]:
            debug_text += f"  • Code: <code>{s['code']}</code> | Name: {s['name']}\n"
        if not telegram_services:
            debug_text += "  ❌ No Telegram service found!\n"
    except Exception as e:
        debug_text += f"<b>2. Services Error:</b> {e}\n"
    debug_text += "\n"
    
    # 3. Countries from API
    res = await api_call(session, api_key, "getCountries")
    try:
        countries = json.loads(res)
        debug_text += f"<b>3. Countries from API:</b> {len(countries)} total\n"
        for c in countries[:5]:
            debug_text += f"  • ID: {c.get('id')} | {c.get('eng', 'N/A')}\n"
    except Exception as e:
        debug_text += f"<b>3. Countries Error:</b> {e}\n"
    debug_text += "\n"
    
    # 4. Test buy
    allowed = await get_allowed_countries()
    if allowed:
        first_country = list(allowed.items())[0]
        country_name, country_data = first_country
        country_id = country_data["id"]
        
        debug_text += f"<b>4. Test Buy:</b>\n"
        debug_text += f"  Service: <code>{TELEGRAM_SERVICE}</code>\n"
        debug_text += f"  Country: {country_name} (ID: {country_id})\n"
        
        res = await api_call(session, api_key, "getNumber", service=TELEGRAM_SERVICE, country=country_id)
        debug_text += f"  Response: <code>{res}</code>\n"
        
        if res.startswith("ACCESS_NUMBER:"):
            parts = res.split(":")
            act_id = parts[1]
            await api_call(session, api_key, "setStatus", id=act_id, status=8)
            debug_text += "  ✅ Buy successful (cancelled)\n"
        else:
            debug_text += f"  ❌ Buy failed: {res}\n"
    else:
        debug_text += "<b>4.</b> No countries added\n"
    
    await message.answer(debug_text, parse_mode="HTML")

@router.message(F.text == "🛒 Buy Telegram Number")
async def handle_buy_button(message: Message, state: FSMContext):
    api_key = await get_user_api_key(message.from_user.id)
    if not api_key:
        await message.answer("Please set your API key first. Use /start")
        return
    
    await state.update_data(service=TELEGRAM_SERVICE)
    
    allowed = await get_allowed_countries()
    if not allowed:
        await message.answer("❌ No countries available. Ask admin to add.", parse_mode="HTML")
        return
    
    b = InlineKeyboardBuilder()
    for name, data in allowed.items():
        flag = country_code_to_flag(data["code"])
        b.button(text=f"{flag} {name.title()}", callback_data=f"cnt_{data['id']}_{name}_{data['code']}")
    b.button(text="🔙 Back to Menu", callback_data="menu")
    b.adjust(2)
    await message.answer("<b>📱 Telegram Number</b>\n\nSelect a Country:", parse_mode="HTML", reply_markup=b.as_markup())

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
            reply_markup=main_menu_kb(message.from_user.id == ADMIN_ID)
        )
        await message.answer("🛒 Use the button below to buy numbers:", reply_markup=permanent_keyboard())
    else:
        await message.answer(f"<b>❌ Invalid API Key.</b>\n\nResponse: {res}", parse_mode="HTML")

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
        await message.answer(f"<b>✅ Added:</b> {flag} {text.title()} (ID: {data['id']})", parse_mode="HTML")
    else:
        parts = text.split()
        if len(parts) == 3 and parts[1].isdigit():
            await add_country_db(parts[0], int(parts[1]), parts[2])
            flag = country_code_to_flag(parts[2])
            await message.answer(f"<b>✅ Added:</b> {flag} {parts[0].title()} (ID: {parts[1]})", parse_mode="HTML")
        else:
            await message.answer("Not in master list. Send as 'name id code' (e.g., 'newcountry 999 nc').", parse_mode="HTML")
    await state.clear()

@router.message(StateFilter(UserStates.admin_remove_country))
async def admin_remove_country_handler(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await remove_country_db(message.text.strip().lower())
    await message.answer(f"<b>✅ Removed:</b> {message.text.strip().title()}", parse_mode="HTML")
    await state.clear()

# ==========================================
# 8. CALLBACK HANDLERS
# ==========================================
@router.callback_query(F.data == "menu")
async def cb_menu(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text(
        "<b>Main Menu</b>\n\nClick the button below to buy a number:",
        parse_mode="HTML",
        reply_markup=main_menu_kb(callback.from_user.id == ADMIN_ID)
    )
    await callback.answer()

@router.callback_query(F.data == "balance")
async def cb_balance(callback: CallbackQuery, session: aiohttp.ClientSession):
    api_key = await get_user_api_key(callback.from_user.id)
    res = await api_call(session, api_key, "getBalance")
    if res.startswith("ACCESS_BALANCE:"):
        await callback.message.edit_text(f"<b>💰 Balance:</b> ${res.split(':')[1]}", parse_mode="HTML")
    else:
        await callback.message.edit_text(f"<b>❌ Error:</b> {res}", parse_mode="HTML")
    await callback.answer()

@router.callback_query(F.data == "change_key")
async def cb_change_key(callback: CallbackQuery, state: FSMContext):
    await callback.message.edit_text("Send your new SMSBower API key.", parse_mode="HTML")
    await state.set_state(UserStates.waiting_api_key)
    await callback.answer()

@router.callback_query(F.data.startswith("cnt_"))
async def cb_cnt_selected(callback: CallbackQuery, state: FSMContext, session: aiohttp.ClientSession):
    parts = callback.data.split("_", 3)
    cnt_id, cnt_name, cnt_code = parts[1], parts[2], parts[3]
    flag = country_code_to_flag(cnt_code)
    api_key = await get_user_api_key(callback.from_user.id)
    
    await callback.message.edit_text("Fetching price...")
    
    # Get exact price
    res = await api_call(session, api_key, "getPrices", service=TELEGRAM_SERVICE, country=cnt_id)
    try:
        price_data = json.loads(res)
        cost = None
        for c_key, s_dict in price_data.items():
            for s_key, val in s_dict.items():
                if s_key == TELEGRAM_SERVICE:
                    cost = val.get("cost")
                    break
            if cost is not None:
                break
        
        if cost is None:
            await callback.message.edit_text("❌ Could not fetch price. Out of stock.", parse_mode="HTML")
            await callback.answer()
            return
        
        await state.update_data(country=cnt_id, country_name=cnt_name, country_code=cnt_code, price=cost)
        
        text = (
            f"<b>📱 Service:</b> Telegram\n"
            f"{flag} <b>Country:</b> {cnt_name.title()}\n"
            f"<b>💰 Price:</b> ${cost} per number\n\n"
            f"<b>How many numbers?</b>"
        )
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=qty_kb())
    except Exception as e:
        await callback.message.edit_text(f"❌ Error: {e}")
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
    price = data.get("price", 0)
    total = price * qty
    flag = country_code_to_flag(cnt_code)
    
    text = (
        f"<b>📋 Order Summary</b>\n\n"
        f"<b>Service:</b> Telegram\n"
        f"{flag} <b>Country:</b> {cnt_name.title()}\n"
        f"<b>Quantity:</b> {qty}\n"
        f"<b>Price/num:</b> ${price}\n"
        f"<b>Total:</b> ${total:.2f}\n\n"
        f"<b>Confirm purchase?</b>"
    )
    b = InlineKeyboardBuilder()
    b.button(text="✅ Confirm & Buy", callback_data="confirm_buy")
    b.button(text="❌ Cancel", callback_data="menu")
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
    
    await callback.message.edit_text(f"⏳ Buying {qty} Telegram number(s)...")
    bought = []
    
    for i in range(qty):
        res = await api_call(session, api_key, "getNumberV2", service=TELEGRAM_SERVICE, country=cnt_id)
        logger.info(f"Buy attempt {i+1}/{qty}: {res}")
        
        try:
            json_data = json.loads(res)
            if "activationId" in json_data and "phoneNumber" in json_data:
                bought.append({
                    "act_id": str(json_data["activationId"]),
                    "phone": str(json_data["phoneNumber"])
                })
                if i < qty - 1:
                    await asyncio.sleep(1)
                continue
        except json.JSONDecodeError:
            pass
        
        if res.startswith("ACCESS_NUMBER:"):
            parts = res.split(":")
            if len(parts) >= 3:
                bought.append({"act_id": parts[1], "phone": parts[2]})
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
    
    text = f"<b>✅ Bought {len(bought)} Number(s)!</b>\n\n"
    for idx, num in enumerate(bought):
        text += f"<b>#{idx+1}</b>\nPhone: <code>{num['phone']}</code>\n\n"
    text += "⏳ Waiting for OTPs..."
    await callback.message.edit_text(text, parse_mode="HTML")
    await callback.answer()
    
    for num in bought:
        asyncio.create_task(poll_for_otp(callback.bot, callback.from_user.id, num['act_id'], num['phone'], api_key))

@router.callback_query(F.data.startswith("act_"))
async def cb_act(callback: CallbackQuery, session: aiohttp.ClientSession):
    parts = callback.data.split("_")
    status, act_id = parts[1], parts[2]
    api_key = await get_user_api_key(callback.from_user.id)
    res = await api_call(session, api_key, "setStatus", id=act_id, status=status)
    
    msg = {"6": "✅ Completed", "3": "🔄 Resend requested", "8": "❌ Cancelled"}.get(status, res)
    await callback.message.edit_text(f"{msg}\n<code>{res}</code>", parse_mode="HTML")
    
    # If resend (status 3), continue polling for new code
    if status == "3":
        asyncio.create_task(poll_for_otp(callback.bot, callback.from_user.id, act_id, "N/A", api_key, is_resend=True))
    await callback.answer()

@router.callback_query(F.data == "admin_add_cnt")
async def cb_admin_add(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Admin only", show_alert=True)
        return
    await callback.message.edit_text("Send country as 'name id code' (e.g., 'bangladesh 60 bd').", parse_mode="HTML")
    await state.set_state(UserStates.admin_add_country)
    await callback.answer()

@router.callback_query(F.data == "admin_rem_cnt")
async def cb_admin_rem(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Admin only", show_alert=True)
        return
    await callback.message.edit_text("Send country name to remove.", parse_mode="HTML")
    await state.set_state(UserStates.admin_remove_country)
    await callback.answer()

@router.callback_query(F.data == "admin_list_cnt")
async def cb_admin_list(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Admin only", show_alert=True)
        return
    allowed = await get_allowed_countries()
    if not allowed:
        text = "No countries added yet."
    else:
        text = "<b>Allowed Countries:</b>\n\n"
        for name, data in allowed.items():
            flag = country_code_to_flag(data["code"])
            text += f"{flag} {name.title()} (ID: {data['id']})\n"
    await callback.message.edit_text(text, parse_mode="HTML")
    await callback.answer()

# ==========================================
# 9. OTP POLLING (Smart - handles resend)
# ==========================================
async def poll_for_otp(bot: Bot, user_id: int, act_id: str, phone: str, api_key: str, is_resend: bool = False):
    async with aiohttp.ClientSession() as session:
        timeout = 180 if is_resend else 90  # 3 min for resend, 1.5 min for first
        for attempt in range(timeout // 2):
            await asyncio.sleep(2)
            res = await api_call(session, api_key, "getStatus", id=act_id)
            
            if res.startswith("STATUS_OK:"):
                code = res.split(":", 1)[1]
                text = f"<b>🎉 OTP Received!</b>\n\nPhone: <code>{phone}</code>\nCode: <code>{code}</code>"
                await bot.send_message(
                    user_id,
                    text,
                    parse_mode="HTML",
                    reply_markup=number_action_menu(act_id)
                )
                return
            elif res == "STATUS_CANCEL":
                await bot.send_message(user_id, f"<b>❌ Cancelled</b>\nPhone: <code>{phone}</code>", parse_mode="HTML")
                return
            elif res.startswith("STATUS_WAIT_RETRY:"):
                # Waiting for new SMS after resend
                continue
        
        await bot.send_message(user_id, f"<b>⏳ Timeout</b>\nPhone: <code>{phone}</code>", parse_mode="HTML")

# ==========================================
# 10. RENDER KEEP-ALIVE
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
# 11. MAIN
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
