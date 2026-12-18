import asyncio
import json
import os
import re
import threading
import urllib.request
import urllib.error
from http.server import HTTPServer, BaseHTTPRequestHandler

# Android / Pydroid 3 DNS fix for MongoDB Atlas
try:
    import dns.resolver
    dns.resolver.default_resolver = dns.resolver.Resolver(configure=False)
    dns.resolver.default_resolver.nameservers = ["8.8.8.8", "8.8.4.4"]
except Exception:
    pass

# Pyrogram Event Loop Fix
loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

from pymongo import MongoClient
import pyrogram.utils
from pyrogram import Client, filters, enums, idle
from pyrogram.types import Message, CallbackQuery
from pyrogram.errors import (
    FloodWait,
    SessionPasswordNeeded,
    PhoneCodeInvalid,
    PhoneCodeExpired,
    PasswordHashInvalid,
    PhoneNumberInvalid,
    PeerFlood,
    UserPrivacyRestricted,
    UsernameNotOccupied,
    UsernameInvalid,
)

# Fix Pyrogram Peer ID limit
pyrogram.utils.MIN_CHANNEL_ID = -1009999999999
pyrogram.utils.MIN_CHAT_ID = -999999999999

# ==========================================
#              CONFIGURATION
# ==========================================
API_ID = 32598458
API_HASH = "80a50d56d73c6e2a6d3174c7d9edadc3"

BOT_TOKEN = "8941105801:AAE-ypc2knGl3fQ9CwtwsLiNUCRP1D1F_L4" # Apna naya DM Bot token yahan daalein

OWNER_IDS = [8798465416, 8686340235]  # Primary Owners

MONGO_URI = os.getenv(
    "MONGO_URI",
    "mongodb+srv://Cricket_231:Rohit1616%40@zolmdho.mongodb.net/?appName=Cluster0"
)
# ==========================================

MEDIA_DIR = "dm_media"
os.makedirs(MEDIA_DIR, exist_ok=True)


# --- RENDER FAKE PORT / HEALTH CHECK SERVER ---
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.end_headers()
        self.wfile.write(b"DM Bot is running smoothly.")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, format, *args):
        pass


def start_health_server():
    port = int(os.getenv("PORT", 8080))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    print(f"Health server bound to port {port}")
    server.serve_forever()


# --- MONGODB SETUP ---
mongo_client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=10000)
db = mongo_client["dm_bot_db"]
config_col = db["dm_config"]

DEFAULT_DATA = {
    "_id": "dm_main_config",
    "admins": list(OWNER_IDS),
    "sessions": [],
    "messages": [],  # List of dicts: [{"text": "...", "photo": None}]
    "auto_reply": "Thank you for messaging! We will get back to you shortly."
}


def load_data():
    doc = config_col.find_one({"_id": "dm_main_config"})
    if not doc:
        doc = DEFAULT_DATA.copy()
        config_col.insert_one(doc)
    for k, v in DEFAULT_DATA.items():
        if k not in doc:
            doc[k] = v
    for oid in OWNER_IDS:
        if oid not in doc["admins"]:
            doc["admins"].append(oid)
    return doc


def _save_sync(payload: dict):
    try:
        config_col.update_one({"_id": "dm_main_config"}, {"$set": payload}, upsert=True)
    except Exception as e:
        print(f"DB Save Error: {e}")


def save_data_bg():
    snapshot = json.loads(json.dumps(data))
    asyncio.create_task(asyncio.to_thread(_save_sync, snapshot))


data = load_data()

user_states = {}
login_temp = {}
pending_targets = {}  # {admin_id: ["user1", "user2", ...]}
active_userbots = []

# --- MAIN BOT INITIALIZE ---
dm_bot = Client("dm_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)


# --- DIRECT BOT API HELPER (For Colored Inline Buttons) ---
def _bot_api_sync(method: str, payload: dict):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"ok": False, "description": e.read().decode("utf-8", errors="ignore")}
    except Exception as e:
        return {"ok": False, "description": str(e)}


async def bot_api(method: str, payload: dict):
    return await asyncio.to_thread(_bot_api_sync, method, payload)


async def send_ui(chat_id: int, text: str, keyboard: list = None):
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return await bot_api("sendMessage", payload)


async def edit_ui(chat_id: int, message_id: int, text: str, keyboard: list = None):
    payload = {"chat_id": chat_id, "message_id": message_id, "text": text, "parse_mode": "HTML"}
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return await bot_api("editMessageText", payload)


# --- ADMIN FILTER ---
def is_admin(_, __, update):
    user_id = update.from_user.id if update.from_user else None
    return user_id in data["admins"] or user_id in OWNER_IDS


admin_only = filters.create(is_admin)


# --- COLORED INLINE KEYBOARDS ---
def btn(text: str, callback_data: str = None, style: str = None):
    b = {"text": text}
    if callback_data:
        b["callback_data"] = callback_data
    if style:
        b["style"] = style  # "primary" (Blue), "success" (Green), "danger" (Red)
    return b


def dashboard_text():
    return (
        "<b>DM BOT CONTROL PANEL</b>\n\n"
        f"<b>Logged-in Accounts:</b> <code>{len(active_userbots)}</code>\n"
        f"<b>Saved Messages:</b> <code>{len(data['messages'])}</code>\n"
        f"<b>Auto-Reply:</b> <code>{'ON' if data['auto_reply'] else 'OFF'}</code>"
    )


def main_menu_kb():
    return [
        # Row 1: Login
        [btn("Login", callback_data="login_menu", style="primary")],
        # Row 2: Message & Set Message
        [
            btn("Message", callback_data="send_dm", style="success"),
            btn("Set Message", callback_data="set_msg_menu")
        ],
        # Row 3: Auto Reply
        [btn("Auto Reply", callback_data="set_autoreply")]
    ]


def login_menu_kb():
    return [
        [
            btn("String Session", callback_data="login_session", style="primary"),
            btn("Phone Number", callback_data="login_phone", style="primary")
        ],
        [btn("Back", callback_data="back_main")]
    ]


def set_msg_menu_kb():
    rows = [
        [btn("Add Message", callback_data="add_msg", style="primary")]
    ]
    if data["messages"]:
        rows.append([
            btn("Preview All", callback_data="preview_msgs"),
            btn("Remove Last", callback_data="rm_last_msg", style="danger")
        ])
        rows.append([btn("Clear All Messages", callback_data="clear_msgs", style="danger")])
    rows.append([btn("Back", callback_data="back_main")])
    return rows


def account_selector_kb():
    rows = []
    for idx, ub in enumerate(active_userbots):
        name = ub.me.first_name or f"Account {idx + 1}"
        tag = " [P]" if getattr(ub.me, "is_premium", False) else ""
        rows.append([btn(f"{name}{tag}", callback_data=f"send_via:{idx}", style="primary")])
    rows.append([btn("Back", callback_data="back_main")])
    return rows


def back_kb(target="back_main"):
    return [[btn("Back", callback_data=target)]]


# --- PREMIUM EMOJI & MEDIA HELPERS ---
def format_text(html_text: str, is_premium: bool) -> str:
    if not html_text:
        return ""
    if not is_premium:
        return re.sub(r"<emoji[^>]*>(.*?)</emoji>", r"\1", html_text)
    return html_text


async def ensure_photo(file_id: str, idx: int) -> str | None:
    if not file_id:
        return None
    path = os.path.join(MEDIA_DIR, f"msg_{idx}.jpg")
    if os.path.exists(path):
        return path
    try:
        return await dm_bot.download_media(file_id, file_name=path)
    except Exception as e:
        print(f"Photo download error: {e}")
        return None


async def cleanup_temp_login(uid: int):
    info = login_temp.pop(uid, None)
    if info and info.get("client"):
        try:
            await info["client"].disconnect()
        except Exception:
            pass


# --- COMMANDS ---
@dm_bot.on_message(filters.command("start") & admin_only)
async def start_cmd(client, message: Message):
    uid = message.from_user.id
    user_states.pop(uid, None)
    pending_targets.pop(uid, None)
    await cleanup_temp_login(uid)
    await send_ui(message.chat.id, dashboard_text(), main_menu_kb())


@dm_bot.on_message(filters.command("addadmin") & admin_only)
async def add_admin_cmd(client, message: Message):
    parts = message.text.split()
    if len(parts) < 2 or not parts[1].isdigit():
        return await send_ui(message.chat.id, "<b>Usage:</b> <code>/addadmin 123456789</code>")
    new_id = int(parts[1])
    if new_id not in data["admins"]:
        data["admins"].append(new_id)
        save_data_bg()
    await send_ui(message.chat.id, f"<b>Admin Added:</b> <code>{new_id}</code>")


@dm_bot.on_message(filters.command("removeadmin") & admin_only)
async def remove_admin_cmd(client, message: Message):
    parts = message.text.split()
    if len(parts) < 2 or not parts[1].isdigit():
        return await send_ui(message.chat.id, "<b>Usage:</b> <code>/removeadmin 123456789</code>")
    rem_id = int(parts[1])
    if rem_id in OWNER_IDS:
        return await send_ui(message.chat.id, "<b>Cannot remove a Primary Owner.</b>")
    if rem_id in data["admins"]:
        data["admins"].remove(rem_id)
        save_data_bg()
    await send_ui(message.chat.id, f"<b>Admin Removed:</b> <code>{rem_id}</code>")


# --- CALLBACK HANDLER ---
@dm_bot.on_callback_query(admin_only)
async def cb_handler(client, cb: CallbackQuery):
    uid = cb.from_user.id
    chat_id = cb.message.chat.id
    msg_id = cb.message.id
    action = cb.data

    try:
        await cb.answer()
    except Exception:
        pass

    if action == "back_main":
        user_states.pop(uid, None)
        pending_targets.pop(uid, None)
        await cleanup_temp_login(uid)
        await edit_ui(chat_id, msg_id, dashboard_text(), main_menu_kb())

    elif action == "login_menu":
        user_states.pop(uid, None)
        await cleanup_temp_login(uid)
        await edit_ui(
            chat_id, msg_id,
            "<b>ACCOUNT LOGIN</b>\n\nChoose your login method:",
            login_menu_kb()
        )

    elif action == "login_session":
        user_states[uid] = "WAITING_SESSION"
        await edit_ui(
            chat_id, msg_id,
            "<b>STRING SESSION LOGIN</b>\n\nSend your Pyrogram <b>String Session</b>:",
            back_kb("login_menu")
        )

    elif action == "login_phone":
        user_states[uid] = "WAITING_PHONE"
        await edit_ui(
            chat_id, msg_id,
            "<b>PHONE NUMBER LOGIN</b>\n\nSend phone number with country code (e.g., <code>+919876543210</code>):",
            back_kb("login_menu")
        )

    elif action == "set_msg_menu":
        user_states.pop(uid, None)
        await edit_ui(
            chat_id, msg_id,
            f"<b>SET MESSAGES</b>\n\n<b>Saved Messages:</b> <code>{len(data['messages'])}</code>\n"
            "You can add 1, 2, 3, or more messages. All saved messages will be sent in order.",
            set_msg_menu_kb()
        )

    elif action == "add_msg":
        user_states[uid] = "WAITING_NEW_MSG"
        await edit_ui(
            chat_id, msg_id,
            f"<b>ADD MESSAGE #{len(data['messages']) + 1}</b>\n\n"
            "Send your message (Text or Photo with caption). Premium Emojis are supported:",
            back_kb("set_msg_menu")
        )

    elif action == "rm_last_msg":
        if data["messages"]:
            data["messages"].pop()
            save_data_bg()
        await edit_ui(
            chat_id, msg_id,
            f"<b>SET MESSAGES</b>\n\n<b>Saved Messages:</b> <code>{len(data['messages'])}</code>",
            set_msg_menu_kb()
        )

    elif action == "clear_msgs":
        data["messages"] = []
        save_data_bg()
        await edit_ui(
            chat_id, msg_id,
            "<b>SET MESSAGES</b>\n\nAll messages cleared.",
            set_msg_menu_kb()
        )

    elif action == "preview_msgs":
        if not data["messages"]:
            return await send_ui(chat_id, "<b>No messages saved yet.</b>", set_msg_menu_kb())
        for idx, m in enumerate(data["messages"], 1):
            if m.get("photo"):
                await client.send_photo(
                    chat_id, m["photo"], caption=m.get("text") or "",
                    parse_mode=enums.ParseMode.HTML
                )
            elif m.get("text"):
                await client.send_message(
                    chat_id, m["text"],
                    parse_mode=enums.ParseMode.HTML,
                    disable_web_page_preview=True
                )

    elif action == "set_autoreply":
        user_states[uid] = "WAITING_AUTOREPLY"
        await edit_ui(
            chat_id, msg_id,
            f"<b>AUTO REPLY</b>\n\n<b>Current:</b>\n<code>{data['auto_reply'] or 'OFF'}</code>\n\n"
            "Send the new auto-reply text (or send <code>off</code> to disable):",
            back_kb("back_main")
        )

    elif action == "send_dm":
        if not active_userbots:
            return await edit_ui(chat_id, msg_id, "<b>No accounts logged in.</b>\nPlease login first.", main_menu_kb())
        if not data["messages"]:
            return await edit_ui(chat_id, msg_id, "<b>No messages set.</b>\nPlease add at least one message in Set Message.", main_menu_kb())

        user_states[uid] = "WAITING_USERNAMES"
        await edit_ui(
            chat_id, msg_id,
            "<b>SEND MESSAGE</b>\n\nSend target username(s) (unlimited supported, separated by space or new line):\n"
            "<i>Example:</i> <code>@user1 @user2 user3</code>",
            back_kb("back_main")
        )

    elif action.startswith("send_via:"):
        idx = int(action.split(":")[1])
        targets = pending_targets.pop(uid, None)
        if not targets:
            return await edit_ui(chat_id, msg_id, "<b>No target usernames found.</b> Please try again.", main_menu_kb())
        if idx >= len(active_userbots):
            return await edit_ui(chat_id, msg_id, "<b>Selected account is not available.</b>", main_menu_kb())

        ub = active_userbots[idx]
        await edit_ui(
            chat_id, msg_id,
            f"<b>SENDING DMs...</b>\n\n"
            f"<b>Account:</b> {ub.me.first_name}\n"
            f"<b>Targets:</b> <code>{len(targets)}</code>\n"
            f"<b>Messages per target:</b> <code>{len(data['messages'])}</code>\n\n"
            "Please wait for confirmation..."
        )
        asyncio.create_task(execute_dm_task(chat_id, msg_id, ub, targets))


# --- INPUT HANDLER ---
@dm_bot.on_message(filters.private & admin_only & ~filters.command(["start", "addadmin", "removeadmin"]))
async def input_handler(client, message: Message):
    uid = message.from_user.id
    chat_id = message.chat.id
    state = user_states.get(uid)
    if not state:
        return

    # 1. STRING SESSION LOGIN
    if state == "WAITING_SESSION":
        session_str = message.text.strip()
        try:
            ub = await start_userbot(session_str)
            if session_str not in data["sessions"]:
                data["sessions"].append(session_str)
                save_data_bg()
            prem = "Premium" if getattr(ub.me, "is_premium", False) else "Normal"
            await send_ui(
                chat_id,
                f"<b>Login Successful</b>\nAccount <b>{ub.me.first_name}</b> ({prem}) is now active.",
                main_menu_kb()
            )
        except Exception as e:
            await send_ui(chat_id, f"<b>Login Failed:</b> <code>{e}</code>", main_menu_kb())
        user_states.pop(uid, None)

    # 2. PHONE NUMBER LOGIN - STEP 1
    elif state == "WAITING_PHONE":
        phone = message.text.strip().replace(" ", "")
        temp_client = Client(f"dm_temp_{uid}", api_id=API_ID, api_hash=API_HASH, in_memory=True)
        try:
            await temp_client.connect()
            sent_code = await temp_client.send_code(phone)
            login_temp[uid] = {"client": temp_client, "phone": phone, "hash": sent_code.phone_code_hash}
            user_states[uid] = "WAITING_OTP"
            await send_ui(
                chat_id,
                "<b>OTP SENT</b>\n\nEnter the login code.\n"
                "<i>Tip: Add spaces between digits (e.g., <code>1 2 3 4 5</code>).</i>",
                back_kb("login_menu")
            )
        except PhoneNumberInvalid:
            await temp_client.disconnect()
            await send_ui(chat_id, "<b>Invalid Phone Number.</b> Try again with country code.", back_kb("login_menu"))
        except Exception as e:
            await temp_client.disconnect()
            user_states.pop(uid, None)
            await send_ui(chat_id, f"<b>Error:</b> <code>{e}</code>", main_menu_kb())

    # 2. PHONE NUMBER LOGIN - STEP 2 (OTP)
    elif state == "WAITING_OTP":
        info = login_temp.get(uid)
        if not info:
            user_states.pop(uid, None)
            return
        otp = message.text.strip().replace(" ", "").replace("-", "")
        temp_client = info["client"]
        try:
            await temp_client.sign_in(info["phone"], info["hash"], otp)
            session_str = await temp_client.export_session_string()
            await cleanup_temp_login(uid)
            user_states.pop(uid, None)

            ub = await start_userbot(session_str)
            if session_str not in data["sessions"]:
                data["sessions"].append(session_str)
                save_data_bg()

            prem = "Premium" if getattr(ub.me, "is_premium", False) else "Normal"
            await send_ui(
                chat_id,
                f"<b>Login Successful</b>\nAccount <b>{ub.me.first_name}</b> ({prem}) is now active.",
                main_menu_kb()
            )
        except SessionPasswordNeeded:
            user_states[uid] = "WAITING_2FA"
            await send_ui(chat_id, "<b>2FA PASSWORD REQUIRED</b>\n\nSend your password:", back_kb("login_menu"))
        except (PhoneCodeInvalid, PhoneCodeExpired):
            await send_ui(chat_id, "<b>Invalid or Expired OTP.</b> Enter again:", back_kb("login_menu"))
        except Exception as e:
            await cleanup_temp_login(uid)
            user_states.pop(uid, None)
            await send_ui(chat_id, f"<b>Login Failed:</b> <code>{e}</code>", main_menu_kb())

    # 2. PHONE NUMBER LOGIN - STEP 3 (2FA)
    elif state == "WAITING_2FA":
        info = login_temp.get(uid)
        if not info:
            user_states.pop(uid, None)
            return
        password = message.text.strip()
        temp_client = info["client"]
        try:
            await temp_client.check_password(password)
            session_str = await temp_client.export_session_string()
            await cleanup_temp_login(uid)
            user_states.pop(uid, None)

            ub = await start_userbot(session_str)
            if session_str not in data["sessions"]:
                data["sessions"].append(session_str)
                save_data_bg()

            prem = "Premium" if getattr(ub.me, "is_premium", False) else "Normal"
            await send_ui(
                chat_id,
                f"<b>Login Successful</b>\nAccount <b>{ub.me.first_name}</b> ({prem}) is now active.",
                main_menu_kb()
            )
        except PasswordHashInvalid:
            await send_ui(chat_id, "<b>Incorrect Password.</b> Try again:", back_kb("login_menu"))
        except Exception as e:
            await cleanup_temp_login(uid)
            user_states.pop(uid, None)
            await send_ui(chat_id, f"<b>Login Failed:</b> <code>{e}</code>", main_menu_kb())

    # 3. ADD MESSAGE (Supports multiple messages + photo + premium emojis)
    elif state == "WAITING_NEW_MSG":
        msg_obj = {"text": None, "photo": None}
        idx = len(data["messages"])

        if message.photo:
            msg_obj["photo"] = message.photo.file_id
            msg_obj["text"] = message.caption.html if message.caption else ""
            try:
                await message.download(file_name=os.path.join(MEDIA_DIR, f"msg_{idx}.jpg"))
            except Exception as e:
                print(f"Download error: {e}")
        elif message.text:
            msg_obj["text"] = message.text.html
        else:
            return await send_ui(chat_id, "<b>Unsupported format.</b> Send text or photo.", back_kb("set_msg_menu"))

        data["messages"].append(msg_obj)
        save_data_bg()
        user_states.pop(uid, None)
        await send_ui(
            chat_id,
            f"<b>Message #{len(data['messages'])} Saved</b>\n\nAdd more messages or go back to send.",
            set_msg_menu_kb()
        )

    # 4. AUTO REPLY
    elif state == "WAITING_AUTOREPLY":
        if message.text and message.text.strip().lower() == "off":
            data["auto_reply"] = None
            status_msg = "<b>Auto-Reply Disabled</b>"
        else:
            data["auto_reply"] = message.text.html if message.text else ""
            status_msg = "<b>Auto-Reply Updated</b>"
        save_data_bg()
        user_states.pop(uid, None)
        await send_ui(chat_id, status_msg, main_menu_kb())

    # 5. TARGET USERNAMES -> SHOW ACCOUNT SELECTOR
    elif state == "WAITING_USERNAMES":
        raw_items = [x.strip().rstrip(",") for x in message.text.split() if x.strip()]
        targets = []
        for item in raw_items:
            if "t.me/" in item:
                item = item.split("t.me/")[-1].split("?")[0].strip("/")
            item = item.lstrip("@")
            if item and item not in targets:
                targets.append(item)

        if not targets:
            return await send_ui(chat_id, "<b>No valid usernames found.</b> Try again:", back_kb("back_main"))

        pending_targets[uid] = targets
        user_states.pop(uid, None)
        await send_ui(
            chat_id,
            f"<b>SELECT ACCOUNT</b>\n\n"
            f"<b>Targets Loaded:</b> <code>{len(targets)}</code>\n"
            f"<b>Messages to Send:</b> <code>{len(data['messages'])}</code>\n\n"
            "Choose which account should send the DM(s):",
            account_selector_kb()
        )


# --- DM SENDING ENGINE ---
async def execute_dm_task(chat_id: int, msg_id: int, ub: Client, targets: list):
    is_prem = bool(getattr(ub.me, "is_premium", False))
    sent_users = 0
    failed_users = 0
    failed_list = []

    # Pre-download any photos needed
    prepared_msgs = []
    for idx, m in enumerate(data["messages"]):
        photo_path = await ensure_photo(m.get("photo"), idx) if m.get("photo") else None
        text = format_text(m.get("text") or "", is_prem)
        prepared_msgs.append((text, photo_path))

    for username in targets:
        try:
            for text, photo_path in prepared_msgs:
                if photo_path and os.path.exists(photo_path):
                    await asyncio.wait_for(
                        ub.send_photo(username, photo_path, caption=text, parse_mode=enums.ParseMode.HTML),
                        timeout=25
                    )
                elif text:
                    await asyncio.wait_for(
                        ub.send_message(
                            username, text,
                            parse_mode=enums.ParseMode.HTML,
                            disable_web_page_preview=True
                        ),
                        timeout=20
                    )
                await asyncio.sleep(1.0)  # Smooth gap between multiple messages

            sent_users += 1
            await asyncio.sleep(2.0)  # Anti-flood gap between users

        except FloodWait as e:
            await asyncio.sleep(min(e.value, 60))
            failed_users += 1
            failed_list.append(f"@{username} (FloodWait)")
        except PeerFlood:
            failed_users += 1
            failed_list.append(f"@{username} (PeerFlood - Account Limited)")
            break  # Stop immediately if Telegram limits account
        except (UserPrivacyRestricted, UsernameNotOccupied, UsernameInvalid) as e:
            failed_users += 1
            failed_list.append(f"@{username} ({type(e).__name__})")
        except Exception as e:
            failed_users += 1
            failed_list.append(f"@{username} ({e})")

    fail_preview = ""
    if failed_list:
        shown = "\n".join(failed_list[:10])
        more = f"\n...and {len(failed_list) - 10} more" if len(failed_list) > 10 else ""
        fail_preview = f"\n\n<b>Failed Details:</b>\n<code>{shown}{more}</code>"

    summary = (
        "<b>DM CONFIRMATION REPORT</b>\n\n"
        f"<b>Account Used:</b> {ub.me.first_name}\n"
        f"<b>Total Targets:</b> <code>{len(targets)}</code>\n"
        f"<b>Successfully Sent:</b> <code>{sent_users}</code>\n"
        f"<b>Failed:</b> <code>{failed_users}</code>"
        f"{fail_preview}"
    )
    await edit_ui(chat_id, msg_id, summary, main_menu_kb())


# --- USERBOT ENGINE & AUTO-REPLY ---
async def start_userbot(session_string: str):
    ub = Client(
        name=f"dm_ub_{len(active_userbots)}",
        api_id=API_ID,
        api_hash=API_HASH,
        session_string=session_string,
        in_memory=True
    )

    @ub.on_message(filters.incoming & filters.private)
    async def auto_reply_handler(c, msg: Message):
        if msg.from_user and msg.from_user.is_bot:
            return
        if data.get("auto_reply"):
            try:
                is_prem = bool(getattr(c.me, "is_premium", False))
                reply_txt = format_text(data["auto_reply"], is_prem)
                await msg.reply_text(reply_txt, parse_mode=enums.ParseMode.HTML)
            except Exception:
                pass

    await ub.start()
    active_userbots.append(ub)
    return ub


# --- MAIN RUNNER ---
async def main():
    print("Starting DM Bot...")
    await dm_bot.start()

    me = await dm_bot.get_me()
    print(f"DM Bot Started: @{me.username}")

    for sess in list(data["sessions"]):
        try:
            await start_userbot(sess)
        except Exception as e:
            print(f"Session start error: {e}")

    print("DM Bot is running smoothly...")
    await idle()
    await dm_bot.stop()


if __name__ == "__main__":
    threading.Thread(target=start_health_server, daemon=True).start()
    loop.run_until_complete(main())
