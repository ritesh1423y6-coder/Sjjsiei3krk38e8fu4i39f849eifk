import asyncio
import copy
import html
import json
import os
import random
import re
import threading
import time
import uuid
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
    UserIsBlocked,
    InputUserDeactivated,
    RPCError,
)

# Fix Pyrogram Peer ID limit
pyrogram.utils.MIN_CHANNEL_ID = -1009999999999
pyrogram.utils.MIN_CHAT_ID = -999999999999

# ==========================================
#              CONFIGURATION
# ==========================================
API_ID = 32598458
API_HASH = "80a50d56d73c6e2a6d3174c7d9edadc3"

BOT_TOKEN = "8941105801:AAE-ypc2knGl3fQ9CwtwsLiNUCRP1D1F_L4"  # Apna DM Bot token yahan daalein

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
    "messages": [],  # [{"id": "abcd1234", "text": "...", "photo": None}]
    "auto_reply": "Thank you for messaging! We will get back to you shortly.",
    "pending_job": {
        "order": [],       # Ordered list of unsent/partial usernames
        "targets": {},     # {username: [already_sent_msg_ids]}
        "last_errors": {}  # {username: "last error reason"}
    }
}


def load_data():
    doc = config_col.find_one({"_id": "dm_main_config"})
    if not doc:
        doc = copy.deepcopy(DEFAULT_DATA)
        config_col.insert_one(doc)

    changed = False
    for k, v in DEFAULT_DATA.items():
        if k not in doc:
            doc[k] = copy.deepcopy(v)
            changed = True

    if not isinstance(doc.get("pending_job"), dict):
        doc["pending_job"] = copy.deepcopy(DEFAULT_DATA["pending_job"])
        changed = True
    else:
        for pk, pv in DEFAULT_DATA["pending_job"].items():
            if pk not in doc["pending_job"]:
                doc["pending_job"][pk] = copy.deepcopy(pv)
                changed = True

    # Ensure every saved message has a unique ID (migrates older DB records cleanly)
    for m in doc["messages"]:
        if not m.get("id"):
            m["id"] = uuid.uuid4().hex[:8]
            changed = True

    for oid in OWNER_IDS:
        if oid not in doc["admins"]:
            doc["admins"].append(oid)
            changed = True

    if changed:
        try:
            config_col.update_one({"_id": "dm_main_config"}, {"$set": doc}, upsert=True)
        except Exception as e:
            print(f"DB Init Update Error: {e}")

    return doc


def _save_sync(payload: dict):
    try:
        config_col.update_one({"_id": "dm_main_config"}, {"$set": payload}, upsert=True)
    except Exception as e:
        print(f"DB Save Error: {e}")


data = load_data()
db_save_lock = asyncio.Lock()


async def flush_data_now():
    snapshot = copy.deepcopy(data)
    async with db_save_lock:
        await asyncio.to_thread(_save_sync, snapshot)


def save_data_bg():
    asyncio.create_task(flush_data_now())


user_states = {}
login_temp = {}
pending_new_targets = {}  # {admin_id: ["user1", "user2", ...]}
running_jobs = {}         # {admin_id: {"stop": False, "task": asyncio.Task}}
active_userbots = []

# --- MAIN BOT INITIALIZE ---
dm_bot = Client("dm_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)


# --- DIRECT BOT API HELPER (Colored Inline Buttons) ---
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


def pending_count() -> int:
    return len(data["pending_job"].get("targets", {}))


def dashboard_text():
    return (
        "<b>DM BOT CONTROL PANEL</b>\n\n"
        f"<b>Logged-in Accounts:</b> <code>{len(active_userbots)}</code>\n"
        f"<b>Saved Messages:</b> <code>{len(data['messages'])}</code>\n"
        f"<b>Pending / Unsent Users:</b> <code>{pending_count()}</code>\n"
        f"<b>Auto-Reply:</b> <code>{'ON' if data['auto_reply'] else 'OFF'}</code>"
    )


def main_menu_kb():
    rows = [
        [btn("Login", callback_data="login_menu", style="primary")],
        [
            btn("Message", callback_data="send_dm", style="success"),
            btn("Set Message", callback_data="set_msg_menu")
        ]
    ]
    p_cnt = pending_count()
    if p_cnt > 0:
        rows.append([
            btn(f"Retry Unsent ({p_cnt})", callback_data="retry_pending", style="danger"),
            btn("Clear Pending", callback_data="clear_pending")
        ])
    rows.append([btn("Auto Reply", callback_data="set_autoreply")])
    return rows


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


def account_selector_kb(mode: str = "new"):
    """Single-account selector only (mode: 'new' or 'retry')."""
    prefix = "retry_via" if mode == "retry" else "send_via"
    rows = []
    for idx, ub in enumerate(active_userbots):
        name = ub.me.first_name or f"Account {idx + 1}"
        tag = " [P]" if getattr(ub.me, "is_premium", False) else ""
        rows.append([btn(f"{name}{tag}", callback_data=f"{prefix}:{idx}", style="primary")])
    rows.append([btn("Back", callback_data="back_main")])
    return rows


def stop_job_kb(uid: int):
    return [[btn("Stop Sending", callback_data=f"stop_dm:{uid}", style="danger")]]


def back_kb(target="back_main"):
    return [[btn("Back", callback_data=target)]]


# --- PREMIUM EMOJI, MEDIA & TARGET HELPERS ---
def format_text(html_text: str, is_premium: bool) -> str:
    if not html_text:
        return ""
    if not is_premium:
        return re.sub(r"<emoji[^>]*>(.*?)</emoji>", r"\1", html_text)
    return html_text


def photo_path_for(msg_id: str) -> str:
    return os.path.abspath(os.path.join(MEDIA_DIR, f"msg_{msg_id}.jpg"))


def remove_photo_file(msg_id: str):
    path = photo_path_for(msg_id)
    if os.path.exists(path):
        try:
            os.remove(path)
        except Exception:
            pass


async def ensure_photo(msg_obj: dict) -> str | None:
    file_id = msg_obj.get("photo")
    if not file_id:
        return None
    path = photo_path_for(msg_obj["id"])
    if os.path.exists(path):
        return path
    try:
        return await dm_bot.download_media(file_id, file_name=path)
    except Exception as e:
        print(f"Photo download error: {e}")
        return None


def parse_usernames(raw_text: str) -> list:
    items = re.split(r"[\s,;]+", raw_text or "")
    seen = set()
    targets = []
    for item in items:
        item = item.strip()
        if not item:
            continue
        if "t.me/" in item:
            item = item.split("t.me/")[-1].split("?")[0].strip("/")
        item = item.lstrip("@")
        # Ignore URLs/invite hashes/empty tokens
        if not item or item.startswith("+") or "/" in item:
            continue
        key = item.lower()
        if key not in seen:
            seen.add(key)
            targets.append(item)
    return targets


def get_ordered_pending() -> list:
    p_targets = data["pending_job"]["targets"]
    ordered = [u for u in data["pending_job"]["order"] if u in p_targets]
    # Include any key present in targets but missing from order
    ordered_set = set(ordered)
    for u in p_targets:
        if u not in ordered_set:
            ordered.append(u)
    data["pending_job"]["order"] = ordered
    return ordered


def remove_from_pending(username: str):
    data["pending_job"]["targets"].pop(username, None)
    data["pending_job"]["last_errors"].pop(username, None)
    if username in data["pending_job"]["order"]:
        data["pending_job"]["order"].remove(username)


async def sleep_with_stop(seconds: float, job_state: dict):
    end_at = time.monotonic() + max(0.0, seconds)
    while not job_state["stop"]:
        rem = end_at - time.monotonic()
        if rem <= 0:
            break
        await asyncio.sleep(min(0.5, rem))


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
    pending_new_targets.pop(uid, None)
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
        pending_new_targets.pop(uid, None)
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
            "You can add 1, 2, 3, or more messages. All saved messages will be sent in order.\n"
            "If a message fails, retry sends only the unsent messages.",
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
            removed = data["messages"].pop()
            if removed.get("photo"):
                remove_photo_file(removed["id"])
            save_data_bg()
        await edit_ui(
            chat_id, msg_id,
            f"<b>SET MESSAGES</b>\n\n<b>Saved Messages:</b> <code>{len(data['messages'])}</code>",
            set_msg_menu_kb()
        )

    elif action == "clear_msgs":
        for m in data["messages"]:
            if m.get("photo"):
                remove_photo_file(m["id"])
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
        for m in data["messages"]:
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
        curr_ar = html.escape(data["auto_reply"]) if data["auto_reply"] else "OFF"
        await edit_ui(
            chat_id, msg_id,
            f"<b>AUTO REPLY</b>\n\n<b>Current:</b>\n<code>{curr_ar}</code>\n\n"
            "Send the new auto-reply text (or send <code>off</code> to disable):",
            back_kb("back_main")
        )

    elif action == "clear_pending":
        data["pending_job"] = {"order": [], "targets": {}, "last_errors": {}}
        save_data_bg()
        await edit_ui(chat_id, msg_id, dashboard_text(), main_menu_kb())

    elif action == "send_dm":
        if uid in running_jobs:
            return await edit_ui(
                chat_id, msg_id,
                "<b>A DM task is already running.</b> Stop it before starting a new batch.",
                stop_job_kb(uid)
            )
        if not active_userbots:
            return await edit_ui(chat_id, msg_id, "<b>No accounts logged in.</b>\nPlease login first.", main_menu_kb())
        if not data["messages"]:
            return await edit_ui(chat_id, msg_id, "<b>No messages set.</b>\nPlease add at least one message in Set Message.", main_menu_kb())

        p_cnt = pending_count()
        note = (
            f"\n\n<i>Note: {p_cnt} unsent user(s) are saved. Use Retry Unsent from menu to resume them, "
            "or send new usernames to start a fresh batch.</i>"
            if p_cnt > 0 else ""
        )
        user_states[uid] = "WAITING_USERNAMES"
        await edit_ui(
            chat_id, msg_id,
            "<b>SEND MESSAGE</b>\n\nSend target username(s) separated by space, comma, or new line.\n"
            "For 500–1000+ usernames, you can upload a <b>.txt file</b>.\n"
            "<i>Example:</i> <code>@user1 @user2 user3</code>"
            f"{note}",
            back_kb("back_main")
        )

    elif action == "retry_pending":
        if uid in running_jobs:
            return await edit_ui(
                chat_id, msg_id,
                "<b>A DM task is already running.</b> Stop it first.",
                stop_job_kb(uid)
            )
        if not active_userbots:
            return await edit_ui(chat_id, msg_id, "<b>No accounts logged in.</b>\nPlease login first.", main_menu_kb())
        if not data["messages"]:
            return await edit_ui(chat_id, msg_id, "<b>No messages set.</b>\nPlease add at least one message.", main_menu_kb())

        targets = get_ordered_pending()
        if not targets:
            return await edit_ui(chat_id, msg_id, "<b>No unsent users pending.</b>", main_menu_kb())

        await edit_ui(
            chat_id, msg_id,
            f"<b>RETRY UNSENT — SELECT ACCOUNT</b>\n\n"
            f"<b>Pending Users:</b> <code>{len(targets)}</code>\n"
            f"<i>Only unsent messages will be sent (already delivered messages are skipped).</i>\n\n"
            "Choose the single account to continue:",
            account_selector_kb(mode="retry")
        )

    elif action.startswith("stop_dm:"):
        target_uid = int(action.split(":")[1])
        job = running_jobs.get(target_uid)
        if job:
            job["stop"] = True
            await edit_ui(chat_id, msg_id, "<b>Stopping DM task...</b> Saving unsent progress to database.")

    elif action.startswith("send_via:") or action.startswith("retry_via:"):
        if uid in running_jobs:
            return await edit_ui(
                chat_id, msg_id,
                "<b>A DM task is already running.</b> Stop it first.",
                stop_job_kb(uid)
            )

        is_retry = action.startswith("retry_via:")
        idx = int(action.split(":")[1])
        if idx >= len(active_userbots):
            return await edit_ui(chat_id, msg_id, "<b>Selected account is not available.</b>", main_menu_kb())
        if not data["messages"]:
            return await edit_ui(chat_id, msg_id, "<b>No messages set.</b>", main_menu_kb())

        if is_retry:
            targets = get_ordered_pending()
            if not targets:
                return await edit_ui(chat_id, msg_id, "<b>No unsent users left.</b>", main_menu_kb())
        else:
            targets = pending_new_targets.pop(uid, None)
            if not targets:
                return await edit_ui(chat_id, msg_id, "<b>No target usernames found.</b> Please try again.", main_menu_kb())
            # Initialize fresh checkpoint for this batch
            data["pending_job"] = {
                "order": list(targets),
                "targets": {u: [] for u in targets},
                "last_errors": {}
            }
            await flush_data_now()

        ub = active_userbots[idx]
        acc_label = html.escape(ub.me.first_name or f"Account {idx + 1}")
        job_state = {"stop": False}
        running_jobs[uid] = job_state

        mode_label = "RETRYING UNSENT DMs" if is_retry else "SENDING DMs"
        await edit_ui(
            chat_id, msg_id,
            f"<b>{mode_label}...</b>\n\n"
            f"<b>Account:</b> {acc_label}\n"
            f"<b>Targets in Queue:</b> <code>{len(targets)}</code>\n"
            f"<b>Completed:</b> <code>0</code> | <b>Partial/Retry:</b> <code>0</code> | <b>Dead:</b> <code>0</code>\n"
            f"<b>Remaining:</b> <code>{len(targets)}</code>",
            stop_job_kb(uid)
        )
        task = asyncio.create_task(
            execute_single_account_dm(uid, chat_id, msg_id, ub, acc_label, targets, job_state, is_retry)
        )
        job_state["task"] = task


# --- INPUT HANDLER ---
@dm_bot.on_message(filters.private & admin_only & ~filters.command(["start", "addadmin", "removeadmin"]))
async def input_handler(client, message: Message):
    uid = message.from_user.id
    chat_id = message.chat.id
    state = user_states.get(uid)
    if not state:
        return

    if state == "WAITING_SESSION":
        if not message.text:
            return await send_ui(chat_id, "<b>Please send the String Session as text.</b>", back_kb("login_menu"))
        session_str = message.text.strip()
        try:
            ub = await start_userbot(session_str)
            if session_str not in data["sessions"]:
                data["sessions"].append(session_str)
                save_data_bg()
            prem = "Premium" if getattr(ub.me, "is_premium", False) else "Normal"
            name = html.escape(ub.me.first_name or "Account")
            await send_ui(
                chat_id,
                f"<b>Login Successful</b>\nAccount <b>{name}</b> ({prem}) is now active.",
                main_menu_kb()
            )
        except Exception as e:
            await send_ui(chat_id, f"<b>Login Failed:</b> <code>{html.escape(str(e))}</code>", main_menu_kb())
        user_states.pop(uid, None)

    elif state == "WAITING_PHONE":
        if not message.text:
            return await send_ui(chat_id, "<b>Please send the phone number as text.</b>", back_kb("login_menu"))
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
            await send_ui(chat_id, f"<b>Error:</b> <code>{html.escape(str(e))}</code>", main_menu_kb())

    elif state == "WAITING_OTP":
        info = login_temp.get(uid)
        if not info:
            user_states.pop(uid, None)
            return
        if not message.text:
            return await send_ui(chat_id, "<b>Please send the OTP as text.</b>", back_kb("login_menu"))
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
            name = html.escape(ub.me.first_name or "Account")
            await send_ui(
                chat_id,
                f"<b>Login Successful</b>\nAccount <b>{name}</b> ({prem}) is now active.",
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
            await send_ui(chat_id, f"<b>Login Failed:</b> <code>{html.escape(str(e))}</code>", main_menu_kb())

    elif state == "WAITING_2FA":
        info = login_temp.get(uid)
        if not info:
            user_states.pop(uid, None)
            return
        if not message.text:
            return await send_ui(chat_id, "<b>Please send your 2FA password as text.</b>", back_kb("login_menu"))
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
            name = html.escape(ub.me.first_name or "Account")
            await send_ui(
                chat_id,
                f"<b>Login Successful</b>\nAccount <b>{name}</b> ({prem}) is now active.",
                main_menu_kb()
            )
        except PasswordHashInvalid:
            await send_ui(chat_id, "<b>Incorrect Password.</b> Try again:", back_kb("login_menu"))
        except Exception as e:
            await cleanup_temp_login(uid)
            user_states.pop(uid, None)
            await send_ui(chat_id, f"<b>Login Failed:</b> <code>{html.escape(str(e))}</code>", main_menu_kb())

    elif state == "WAITING_NEW_MSG":
        msg_id = uuid.uuid4().hex[:8]
        msg_obj = {"id": msg_id, "text": None, "photo": None}

        if message.photo:
            msg_obj["photo"] = message.photo.file_id
            msg_obj["text"] = message.caption.html if message.caption else ""
            try:
                await message.download(file_name=photo_path_for(msg_id))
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

    elif state == "WAITING_AUTOREPLY":
        if not message.text:
            return await send_ui(chat_id, "<b>Please send the auto-reply text.</b>", back_kb("back_main"))
        if message.text.strip().lower() == "off":
            data["auto_reply"] = None
            status_msg = "<b>Auto-Reply Disabled</b>"
        else:
            data["auto_reply"] = message.text.html
            status_msg = "<b>Auto-Reply Updated</b>"
        save_data_bg()
        user_states.pop(uid, None)
        await send_ui(chat_id, status_msg, main_menu_kb())

    elif state == "WAITING_USERNAMES":
        raw_text = ""
        if message.document and (message.document.file_name or "").lower().endswith(".txt"):
            tmp_path = os.path.abspath(os.path.join(MEDIA_DIR, f"targets_{uid}_{int(time.time())}.txt"))
            try:
                await message.download(file_name=tmp_path)
                with open(tmp_path, "r", encoding="utf-8", errors="ignore") as f:
                    raw_text = f.read()
            finally:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except Exception:
                        pass
        elif message.text:
            raw_text = message.text
        else:
            return await send_ui(
                chat_id,
                "<b>Unsupported input.</b> Send usernames as text or upload a <b>.txt</b> file:",
                back_kb("back_main")
            )

        targets = parse_usernames(raw_text)
        if not targets:
            return await send_ui(chat_id, "<b>No valid usernames found.</b> Try again:", back_kb("back_main"))

        pending_new_targets[uid] = targets
        user_states.pop(uid, None)
        await send_ui(
            chat_id,
            f"<b>SELECT ACCOUNT</b>\n\n"
            f"<b>Targets Loaded:</b> <code>{len(targets)}</code>\n"
            f"<b>Messages per Target:</b> <code>{len(data['messages'])}</code>\n\n"
            "Choose the single account that should send the DM(s):",
            account_selector_kb(mode="new")
        )


# --- SINGLE-ACCOUNT PER-MESSAGE RETRY DM ENGINE ---
async def send_single_msg(ub: Client, username: str, text: str, photo_path: str | None):
    if photo_path and os.path.exists(photo_path):
        await asyncio.wait_for(
            ub.send_photo(username, photo_path, caption=text, parse_mode=enums.ParseMode.HTML),
            timeout=30
        )
    elif text:
        await asyncio.wait_for(
            ub.send_message(
                username, text,
                parse_mode=enums.ParseMode.HTML,
                disable_web_page_preview=True
            ),
            timeout=25
        )


PERMANENT_ERRORS = (
    UserPrivacyRestricted,
    UsernameNotOccupied,
    UsernameInvalid,
    UserIsBlocked,
    InputUserDeactivated,
)


async def execute_single_account_dm(
    uid: int,
    chat_id: int,
    msg_id: int,
    ub: Client,
    acc_label: str,
    targets: list,
    job_state: dict,
    is_retry: bool
):
    is_prem = bool(getattr(ub.me, "is_premium", False))
    total = len(targets)

    # Snapshot saved messages and ensure photos exist once before sending
    msg_snapshot = copy.deepcopy(data["messages"])
    prepared = []
    for m in msg_snapshot:
        p_path = await ensure_photo(m) if m.get("photo") else None
        prepared.append({
            "id": m["id"],
            "text": format_text(m.get("text") or "", is_prem),
            "photo_path": p_path
        })

    completed = 0
    partial_or_retry = 0
    dead_failed = 0
    msgs_sent_total = 0
    msgs_skipped_total = 0
    limited_reason = None
    dead_sample = []
    retry_sample = []

    last_ui_time = time.monotonic()
    last_ui_done = 0
    dirty_since_save = 0

    async def update_progress(force: bool = False, extra_line: str = ""):
        nonlocal last_ui_time, last_ui_done
        done = completed + partial_or_retry + dead_failed
        now = time.monotonic()
        if not force and (done - last_ui_done < 5 or now - last_ui_time < 2.5):
            return
        last_ui_time = now
        last_ui_done = done
        rem = max(total - done, 0)
        extra = f"\n\n<i>{html.escape(extra_line)}</i>" if extra_line else ""
        await edit_ui(
            chat_id, msg_id,
            f"<b>{'RETRYING UNSENT DMs' if is_retry else 'SENDING DMs'}...</b>\n\n"
            f"<b>Account:</b> {acc_label}\n"
            f"<b>Progress:</b> <code>{done}/{total}</code>\n"
            f"<b>Completed:</b> <code>{completed}</code> | <b>Partial/Retry:</b> <code>{partial_or_retry}</code> | <b>Dead:</b> <code>{dead_failed}</code>\n"
            f"<b>Messages Sent:</b> <code>{msgs_sent_total}</code> | <b>Skipped (Already Sent):</b> <code>{msgs_skipped_total}</code>\n"
            f"<b>Remaining:</b> <code>{rem}</code>"
            f"{extra}",
            stop_job_kb(uid)
        )

    try:
        for username in targets:
            if job_state["stop"]:
                break

            sent_ids = data["pending_job"]["targets"].setdefault(username, [])
            user_failed_temp = False
            user_dead = False
            stop_all = False

            for msg_idx, pm in enumerate(prepared, start=1):
                if job_state["stop"]:
                    stop_all = True
                    break

                # Skip messages already delivered to this user in a previous run
                if pm["id"] in sent_ids:
                    msgs_skipped_total += 1
                    continue

                if not pm["text"] and not (pm["photo_path"] and os.path.exists(pm["photo_path"])):
                    sent_ids.append(pm["id"])
                    continue

                delivered = False
                for attempt in range(1, 4):
                    if job_state["stop"]:
                        stop_all = True
                        break
                    try:
                        await send_single_msg(ub, username, pm["text"], pm["photo_path"])
                        sent_ids.append(pm["id"])
                        msgs_sent_total += 1
                        delivered = True
                        dirty_since_save += 1
                        break

                    except FloodWait as e:
                        wait_sec = e.value
                        if wait_sec <= 120 and attempt < 3:
                            await update_progress(force=True, extra_line=f"FloodWait {wait_sec}s on @{username}, waiting & retrying Msg #{msg_idx}...")
                            await sleep_with_stop(wait_sec + 1, job_state)
                            continue
                        # Heavy FloodWait: preserve exact unsent message & pause safely
                        reason = f"FloodWait {wait_sec}s at Msg #{msg_idx}"
                        data["pending_job"]["last_errors"][username] = reason
                        limited_reason = f"FloodWait ({wait_sec}s)"
                        retry_sample.append(f"@{username} ({reason})")
                        stop_all = True
                        break

                    except PeerFlood:
                        reason = f"PeerFlood at Msg #{msg_idx}"
                        data["pending_job"]["last_errors"][username] = reason
                        limited_reason = "PeerFlood (Account temporarily limited by Telegram)"
                        retry_sample.append(f"@{username} ({reason})")
                        stop_all = True
                        break

                    except PERMANENT_ERRORS as e:
                        err_name = type(e).__name__
                        dead_failed += 1
                        dead_sample.append(f"@{username} ({err_name})")
                        remove_from_pending(username)
                        dirty_since_save += 1
                        user_dead = True
                        break

                    except (asyncio.TimeoutError, OSError, ConnectionError, RPCError) as e:
                        err_name = type(e).__name__
                        if attempt < 3:
                            await sleep_with_stop(attempt * 2, job_state)
                            continue
                        reason = f"{err_name} at Msg #{msg_idx}"
                        data["pending_job"]["last_errors"][username] = reason
                        retry_sample.append(f"@{username} ({reason})")
                        user_failed_temp = True
                        break

                    except Exception as e:
                        err_name = type(e).__name__
                        reason = f"{err_name} at Msg #{msg_idx}"
                        data["pending_job"]["last_errors"][username] = reason
                        retry_sample.append(f"@{username} ({reason})")
                        user_failed_temp = True
                        break

                if stop_all or user_dead or user_failed_temp:
                    break

                # Short gap between multiple messages for the same user
                if msg_idx < len(prepared):
                    await sleep_with_stop(random.uniform(0.7, 1.1), job_state)

            if stop_all:
                break

            if user_dead:
                pass
            elif user_failed_temp:
                partial_or_retry += 1
                dirty_since_save += 1
            else:
                # Every message delivered for this user -> remove from pending queue
                completed += 1
                remove_from_pending(username)
                dirty_since_save += 1

            if dirty_since_save >= 5:
                dirty_since_save = 0
                await flush_data_now()

            await update_progress()
            await sleep_with_stop(random.uniform(1.3, 2.0), job_state)

    finally:
        await flush_data_now()
        running_jobs.pop(uid, None)

    remaining_pending = pending_count()
    if job_state["stop"]:
        title = "DM TASK STOPPED (PROGRESS SAVED)"
    elif limited_reason:
        title = "DM PAUSED — ACCOUNT LIMIT (PROGRESS SAVED)"
    else:
        title = "DM CONFIRMATION REPORT"

    limit_block = f"\n<b>Stopped Reason:</b> <code>{html.escape(limited_reason)}</code>" if limited_reason else ""

    details = ""
    if retry_sample:
        shown = "\n".join(html.escape(x) for x in retry_sample[:8])
        more = f"\n...and {len(retry_sample) - 8} more" if len(retry_sample) > 8 else ""
        details += f"\n\n<b>Retryable (Saved in Pending):</b>\n<code>{shown}{more}</code>"

    if dead_sample:
        shown = "\n".join(html.escape(x) for x in dead_sample[:8])
        more = f"\n...and {len(dead_sample) - 8} more" if len(dead_sample) > 8 else ""
        details += f"\n\n<b>Permanent Failed (Skipped):</b>\n<code>{shown}{more}</code>"

    summary = (
        f"<b>{title}</b>\n\n"
        f"<b>Account Used:</b> {acc_label}\n"
        f"<b>Batch Targets:</b> <code>{total}</code>\n"
        f"<b>Fully Completed:</b> <code>{completed}</code>\n"
        f"<b>Partial / Retryable Failed:</b> <code>{partial_or_retry}</code>\n"
        f"<b>Permanent Failed:</b> <code>{dead_failed}</code>\n"
        f"<b>Messages Sent:</b> <code>{msgs_sent_total}</code>\n"
        f"<b>Already-Sent Skipped:</b> <code>{msgs_skipped_total}</code>\n"
        f"<b>Total Pending Unsent:</b> <code>{remaining_pending}</code>"
        f"{limit_block}"
        f"{details}"
    )
    await edit_ui(chat_id, msg_id, summary, main_menu_kb())


# --- USERBOT ENGINE & AUTO-REPLY ---
async def start_userbot(session_string: str):
    ub = Client(
        name=f"dm_ub_{len(active_userbots)}_{uuid.uuid4().hex[:4]}",
        api_id=API_ID,
        api_hash=API_HASH,
        session_string=session_string,
        in_memory=True
    )

    @ub.on_message(filters.incoming & filters.private)
    async def auto_reply_handler(c, msg: Message):
        if (
            not msg.from_user
            or msg.from_user.is_bot
            or msg.from_user.is_self
            or msg.from_user.id == 777000
        ):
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
