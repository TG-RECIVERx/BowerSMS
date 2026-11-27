import os
import asyncio
import logging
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
from aiogram.utils.keyboard import InlineKeyboardBuilder

load_dotenv()

# ==========================================
# 1. CONFIG
# ==========================================
BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
BASE_URL = "https://smsbower.page/stubs/handler_api.php"
COUNTRIES_FILE = "countries.txt"
DB_FILE = "bot_data.db"

logging.basicConfig(level=logging.INFO)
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
# 3. DATABASE (aiosqlite)
# ==========================================
async def init_db():
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, api_key TEXT)")
        await db.execute("CREATE TABLE IF NOT EXISTS allowed_countries (name TEXT PRIMARY KEY, country_id INTEGER)")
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
        async with db.execute("SELECT name, country_id FROM allowed_countries") as cur:
            rows = await cur.fetchall()
            return {r[0]: r[1] for r in rows}

async def add_country_db(name: str, cid: int):
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("INSERT OR REPLACE INTO allowed_countries VALUES (?, ?)", (name.lower(), cid))
        await db.commit()

async def remove_country_db(name: str):
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("DELETE FROM allowed_countries WHERE name=?", (name.lower(),))
        await db.commit()

# ==========================================
# 4. MASTER COUNTRIES (from txt file)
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
            if ":" in line:
                name, cid = line.split(":", 1)
                try:
                    countries[name.strip().lower()] = int(cid.strip())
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
        async with session.get(BASE_URL, params=params, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            return (await resp.text()).strip()
    except Exception as e:
        return f"ERROR: {e}"

# ==========================================
# 6. KEYBOARD BUILDERS (Colorful Buttons!)
# ==========================================
def main_menu_kb(is_admin: bool) -> InlineKeyboardBuilder:
    b = InlineKeyboardBuilder()
    b.button(text="🛒 Buy Number", callback_data="buy_start", style="primary")
    b.button(text="💰 Check Balance", callback_data="balance", style="primary")
    b.button(text="🔑 Change API Key", callback_data="change_key", style="primary")
    if is_admin:
        b.button(text="➕ Add Country", callback_data="admin_add_cnt", style="success")
        b.button(text="➖ Remove Country", callback_data="admin_rem_cnt", style="danger")
        b.button(text="📋 List Countries", callback_data="admin_list_cnt", style="secondary")
    b.adjust(1)
    return b.as_markup()

def qty_kb() -> InlineKeyboardBuilder:
    b = InlineKeyboardBuilder()
    for q in [1, 3, 5, 10, 15, 20]:
        b.button(text=str(q), callback_data=f"qty_{q}", style="primary")
    b.button(text="Custom", callback_data="qty_custom", style="secondary")
    b.adjust(3, 3, 1)
    return b.as_markup()

def number_action_menu(activation_id: str) -> InlineKeyboardBuilder:
    b = InlineKeyboardBuilder()
    b.button(text="✅ Complete (Code Used)", callback_data=f"act_6_{activation_id}", style="success")
    b.button(text="🔄 Request Another SMS", callback_data=f"act_3_{activation_id}", style="primary")
    b.button(text="❌ Cancel & Refund", callback_data=f"act_8_{activation_id}", style="danger")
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
        await message.answer("<b>Welcome to SMSBower Bot</b>\n\nSend your SMSBower API key to start.", parse_mode="HTML")
        await state.set_state(UserStates.waiting_api_key)
        return
    await message.answer("<b>Main Menu</b>", parse_mode="HTML", reply_markup=main_menu_kb(user_id == ADMIN_ID))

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
    else:
        await message.answer("<b>❌ Invalid API Key.</b>\n\nPlease check and try again.", parse_mode="HTML")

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
        cid = MASTER_COUNTRIES[text]
        await add_country_db(text, cid)
        await message.answer(f"<b>✅ Added:</b> {text.title()} (ID: {cid})", parse_mode="HTML")
    else:
        parts = text.split()
        if len(parts) == 2 and parts[1].isdigit():
            await add_country_db(parts[0], int(parts[1]))
            await message.answer(f"<b>✅ Added:</b> {parts[0].title()} (ID: {parts[1]})", parse_mode="HTML")
        else:
            await message.answer("Not in master list. Send as 'name id' (e.g., 'newcountry 999').", parse_mode="HTML")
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
        "<b>Main Menu</b>",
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

@router.callback_query(F.data == "buy_start")
async def cb_buy_start(callback: CallbackQuery, session: aiohttp.ClientSession):
    api_key = await get_user_api_key(callback.from_user.id)
    await callback.message.edit_text("Loading services...")
    res = await api_call(session, api_key, "getServicesList")
    try:
        import json
        services = json.loads(res).get("services", [])
        b = InlineKeyboardBuilder()
        for s in services[:30]:
            b.button(text=s['name'], callback_data=f"svc_{s['code']}", style="primary")
        b.button(text="Back", callback_data="menu", style="secondary")
        b.adjust(2)
        await callback.message.edit_text("<b>Select a Service:</b>", parse_mode="HTML", reply_markup=b.as_markup())
    except Exception as e:
        await callback.message.edit_text(f"Failed to load: {e}")
    await callback.answer()

@router.callback_query(F.data.startswith("svc_"))
async def cb_svc(callback: CallbackQuery, session: aiohttp.ClientSession):
    svc_code = callback.data.split("_")[1]
    await callback.data_set(state=None)  # reset
    callback.bot.data["service"] = svc_code  # not used, use FSM
    # Use FSM via state
    from aiogram.fsm.context import FSMContext
    # We need state - get from callback
    # Actually router doesn't inject state automatically in callback, need to add
    pass

# Note: To inject state in callback, add StateFilter or use bot data
# Better approach: store in user_data via middleware or pass state

# Let me restructure - use callback.bot.data for session storage
# Actually aiogram 3 callback handlers CAN receive state if we add it properly

@router.callback_query(F.data.startswith("svc_"))
async def cb_svc_selected(callback: CallbackQuery, state: FSMContext, session: aiohttp.ClientSession):
    svc_code = callback.data.split("_")[1]
    await state.update_data(service=svc_code)
    
    allowed = await get_allowed_countries()
    if not allowed:
        await callback.message.edit_text("No countries available. Ask admin to add.", parse_mode="HTML")
        await callback.answer()
        return
    
    b = InlineKeyboardBuilder()
    for name, cid in allowed.items():
        b.button(text=name.title(), callback_data=f"cnt_{cid}_{name}", style="primary")
    b.button(text="Back", callback_data="buy_start", style="secondary")
    b.adjust(2)
    await callback.message.edit_text("<b>Select a Country:</b>", parse_mode="HTML", reply_markup=b.as_markup())
    await callback.answer()

@router.callback_query(F.data.startswith("cnt_"))
async def cb_cnt_selected(callback: CallbackQuery, state: FSMContext, session: aiohttp.ClientSession):
    parts = callback.data.split("_")
    cnt_id, cnt_name = parts[1], "_".join(parts[2:])
    data = await state.get_data()
    svc = data.get("service")
    api_key = await get_user_api_key(callback.from_user.id)
    
    await callback.message.edit_text("Fetching live prices...")
    res = await api_call(session, api_key, "getPrices", service=svc, country=cnt_id)
    try:
        import json
        price_data = json.loads(res)
        cost, count = None, 0
        for c_key, s_dict in price_data.items():
            for s_key, val in s_dict.items():
                if s_key == svc:
                    cost, count = val.get("cost"), val.get("count")
                    break
            if cost is not None:
                break
        if cost is None:
            await callback.message.edit_text("Out of stock or invalid.", parse_mode="HTML")
            await callback.answer()
            return
        
        await state.update_data(country=cnt_id, country_name=cnt_name, price=cost)
        text = (
            f"<b>Service:</b> {svc.upper()}\n"
            f"<b>Country:</b> {cnt_name.title()}\n"
            f"<b>Price/num:</b> ${cost}\n"
            f"<b>Available:</b> {count}\n\n"
            f"<b>Select Quantity:</b>"
        )
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=qty_kb())
    except Exception as e:
        await callback.message.edit_text(f"Error: {e}")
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
    await show_confirm(callback.message, state)
    await callback.answer()

async def show_confirm(message_or_query, state: FSMContext):
    data = await state.get_data()
    svc = data.get("service")
    cnt_name = data.get("country_name")
    qty = data.get("quantity")
    price = data.get("price")
    total = price * qty
    
    text = (
        f"<b>Order Summary</b>\n\n"
        f"<b>Service:</b> {svc.upper()}\n"
        f"<b>Country:</b> {cnt_name.title()}\n"
        f"<b>Quantity:</b> {qty}\n"
        f"<b>Price/num:</b> ${price}\n"
        f"<b>Total:</b> ${total:.2f}\n\n<b>Confirm?</b>"
    )
    b = InlineKeyboardBuilder()
    b.button(text="✅ Confirm & Buy", callback_data="confirm_buy", style="success")
    b.button(text="❌ Cancel", callback_data="menu", style="danger")
    b.adjust(1)
    
    if isinstance(message_or_query, Message):
        await message_or_query.answer(text, parse_mode="HTML", reply_markup=b.as_markup())
    else:
        await message_or_query.edit_text(text, parse_mode="HTML", reply_markup=b.as_markup())

@router.callback_query(F.data == "confirm_buy")
async def cb_confirm_buy(callback: CallbackQuery, state: FSMContext, session: aiohttp.ClientSession):
    data = await state.get_data()
    api_key = await get_user_api_key(callback.from_user.id)
    svc = data.get("service")
    cnt_id = data.get("country")
    qty = data.get("quantity")
    
    await callback.message.edit_text(f"Buying {qty} number(s)...")
    bought = []
    for _ in range(qty):
        res = await api_call(session, api_key, "getNumber", service=svc, country=cnt_id)
        if res.startswith("ACCESS_NUMBER:"):
            parts = res.split(":")
            bought.append({"act_id": parts[1], "phone": parts[2]})
            if _ < qty - 1:
                await asyncio.sleep(1)
        else:
            break
    
    if not bought:
        await callback.message.edit_text("<b>❌ Failed to buy.</b> Out of stock.", parse_mode="HTML")
        await callback.answer()
        return
    
    text = f"<b>✅ Bought {len(bought)} Number(s)!</b>\n\n"
    for idx, num in enumerate(bought):
        text += f"<b>#{idx+1}</b>\nPhone: <code>{num['phone']}</code>\nID: <code>{num['act_id']}</code>\n\n"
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
    
    msg = {"6": "✅ Completed", "3": "🔄 Retry Requested", "8": "❌ Cancelled"}.get(status, res)
    await callback.message.edit_text(f"{msg}\n<code>{res}</code>", parse_mode="HTML")
    
    if status == "3":
        asyncio.create_task(poll_for_otp(callback.bot, callback.from_user.id, act_id, "N/A", api_key))
    await callback.answer()

# Admin callbacks
@router.callback_query(F.data == "admin_add_cnt")
async def cb_admin_add(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Admin only", show_alert=True)
        return
    await callback.message.edit_text("Send country name (e.g., 'bd').", parse_mode="HTML")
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
        text = "<b>Allowed Countries:</b>\n\n" + "\n".join([f"• {n.title()} (ID: {i})" for n, i in allowed.items()])
    await callback.message.edit_text(text, parse_mode="HTML")
    await callback.answer()

# ==========================================
# 9. OTP POLLING (2 sec - instant!)
# ==========================================
async def poll_for_otp(bot: Bot, user_id: int, act_id: str, phone: str, api_key: str):
    async with aiohttp.ClientSession() as session:
        for _ in range(90):  # 3 min timeout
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
        await bot.send_message(user_id, f"<b>⏳ Timeout</b>\nPhone: <code>{phone}</code>", parse_mode="HTML")

# ==========================================
# 10. RENDER KEEP-ALIVE (aiohttp server)
# ==========================================
async def health_check(request):
    return web.Response(text="✅ Bot Running")

async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info(f"Web server on port {port}")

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
    
    # Shared aiohttp session for API calls
    async with aiohttp.ClientSession() as session:
        dp["session"] = session
        
        # Start web server in background
        asyncio.create_task(start_web_server())
        
        logger.info("🚀 Bot starting...")
        await dp.start_polling(bot)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped")
