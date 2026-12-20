import asyncio
import copy
import hashlib
import html
import json
import os
import random
import re
import threading
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta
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
import pyrogram.errors as pg_errors
from pyrogram import Client, filters, enums, idle, raw
from pyrogram.types import Message, CallbackQuery
from pyrogram.errors import (
    FloodWait,
    UserAlreadyParticipant,
    SessionPasswordNeeded,
    PhoneCodeInvalid,
    PhoneCodeExpired,
    PasswordHashInvalid,
    PhoneNumberInvalid,
    ChannelInvalid,
    ChannelPrivate,
    ChatWriteForbidden,
    UserBannedInChannel,
    PeerIdInvalid,
)

# Fix Pyrogram Peer ID Invalid bug for new channels
pyrogram.utils.MIN_CHANNEL_ID = -1009999999999
pyrogram.utils.MIN_CHAT_ID = -999999999999


def _get_errors(*names):
    return tuple(getattr(pg_errors, n) for n in names if hasattr(pg_errors, n))


FATAL_ACCOUNT_ERRORS = _get_errors(
    "UserDeactivated",
    "UserDeactivatedBan",
    "AuthKeyUnregistered",
    "AuthKeyDuplicated",
    "AuthKeyInvalid",
    "SessionRevoked",
    "SessionExpired",
)
INVITE_PENDING_ERRORS = _get_errors("InviteRequestSent")
DM_PERM_ERRORS = _get_errors(
    "UserPrivacyRestricted",
    "UserIsBlocked",
    "InputUserDeactivated",
    "PeerIdInvalid",
)
PEER_FLOOD_ERRORS = _get_errors("PeerFlood")
USERNAME_ERRORS = _get_errors("UsernameNotOccupied", "UsernameInvalid")

# ==========================================
#              CONFIGURATION
# ==========================================
API_ID = 32598458
API_HASH = "80a50d56d73c6e2a6d3174c7d9edadc3"

MAIN_BOT_TOKEN = "9098043967:AAG-XZheeOkDI2jhWp7zdb35CuGtZH7tN50"
HELPER_BOT_TOKEN = "9193761409:AAGUSUYN8LLpiupHglsBnaYmUh02xEySDJw"

LOG_CHANNEL_ID = -1005908395982
OWNER_IDS = [8798465416, 8686340235]  # Primary Owners (Cannot be removed)

# RC English exclusion group link (Auto-joined by userbots to check common groups)
RC_GROUP_LINK = "https://t.me/+2PY5iAWv_lBhZGQ8"

MONGO_URI = os.getenv(
    "MONGO_URI",
    "mongodb+srv://Cricket_231:Rohit1616%40@zolmdho.mongodb.net/?appName=Cluster0"
)
# ==========================================

IST = timezone(timedelta(hours=5, minutes=30))
AD_PHOTO_PATH = "ad_photo.jpg"


# --- RENDER FAKE PORT / HEALTH CHECK SERVER ---
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Ads Bot is running smoothly.")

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


def today_ist() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


def session_key(session_string: str) -> str:
    return hashlib.sha256(session_string.encode("utf-8")).hexdigest()[:12]


# --- MONGODB SETUP ---
mongo_client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=10000)
db = mongo_client["ads_bot_db"]
config_col = db["bot_config"]
monitor_users_col = db["monitor_users"]


def new_daily_stats():
    return {
        "date": today_ist(),
        "sent": 0,
        "failed": 0,
        "floodwaits": 0,
        "joined": 0,
        "auto_replies": 0,
        "monitor_checked": 0,
        "monitor_dm_sent": 0,
        "monitor_dm_failed": 0,
        "monitor_skipped_rc": 0,
        "alts_removed": 0,
        "per_alt_dm": {}
    }


DEFAULT_DATA = {
    "_id": "main_config",
    "admins": list(OWNER_IDS),
    "sessions": [],
    "ad": {
        "text": None,
        "photo": None,
        "buttons": []
    },
    "interval": 300,
    "groups": [],
    "auto_reply": "Thank you for reaching out. We will respond shortly.",
    "is_running": False,
    "monitor_groups": [],
    "monitor_selected_keys": [],
    "monitor_running": False,
    "rc_group_id": None,
    "daily_stats": new_daily_stats()
}


def load_data():
    doc = config_col.find_one({"_id": "main_config"})
    if not doc:
        doc = copy.deepcopy(DEFAULT_DATA)
        config_col.insert_one(doc)
    for k, v in DEFAULT_DATA.items():
        if k not in doc:
            doc[k] = copy.deepcopy(v)
    if not isinstance(doc.get("daily_stats"), dict):
        doc["daily_stats"] = new_daily_stats()
    else:
        for sk, sv in new_daily_stats().items():
            if sk not in doc["daily_stats"]:
                doc["daily_stats"][sk] = copy.deepcopy(sv)
    for oid in OWNER_IDS:
        if oid not in doc["admins"]:
            doc["admins"].append(oid)
    return doc


def _save_sync(payload: dict):
    try:
        clean = {k: v for k, v in payload.items() if k != "_id"}
        config_col.update_one({"_id": "main_config"}, {"$set": clean}, upsert=True)
    except Exception as e:
        print(f"DB Save Error: {e}")


def save_data_bg():
    """Non-blocking background save so the bot never freezes."""
    snapshot = copy.deepcopy(data)
    asyncio.create_task(asyncio.to_thread(_save_sync, snapshot))


def check_daily_reset():
    today = today_ist()
    if data["daily_stats"].get("date") != today:
        data["daily_stats"] = new_daily_stats()
        save_data_bg()


def inc_stat(key: str, amount: int = 1):
    check_daily_reset()
    data["daily_stats"][key] = data["daily_stats"].get(key, 0) + amount
    save_data_bg()


def inc_alt_dm(alt_id: int, alt_name: str, field: str = "sent"):
    check_daily_reset()
    per_alt = data["daily_stats"].setdefault("per_alt_dm", {})
    key = str(alt_id)
    entry = per_alt.setdefault(key, {"name": alt_name or "Alt", "sent": 0, "failed": 0, "skipped_rc": 0})
    entry["name"] = alt_name or entry["name"]
    entry[field] = entry.get(field, 0) + 1
    save_data_bg()


def load_monitor_seen_cache():
    cache = set()
    try:
        for doc in monitor_users_col.find({}, {"_id": 1}):
            cache.add(int(doc["_id"]))
    except Exception as e:
        print(f"Monitor cache load error: {e}")
    return cache


def _mark_monitor_user_sync(user_id: int, status: str, reason: str, alt_id: int, group: str):
    try:
        monitor_users_col.update_one(
            {"_id": int(user_id)},
            {"$set": {
                "status": status,
                "reason": reason,
                "alt_id": alt_id,
                "group": group,
                "updated_at": datetime.now(IST).isoformat()
            }},
            upsert=True
        )
    except Exception as e:
        print(f"Monitor DB mark error: {e}")


data = load_data()
check_daily_reset()

user_states = {}
login_temp = {}
active_userbots = []
ad_task = None
log_queue = asyncio.Queue()

monitor_seen_cache = load_monitor_seen_cache()
in_progress_users = set()
monitor_claim_lock = asyncio.Lock()
dead_alt_lock = asyncio.Lock()
monitor_tasks = {}  # {sess_key: asyncio.Task}
monitor_no_ad_warned = False


def mark_monitor_user(user_id: int, status: str, reason: str = "", alt_id: int = 0, group: str = ""):
    monitor_seen_cache.add(int(user_id))
    asyncio.create_task(asyncio.to_thread(_mark_monitor_user_sync, user_id, status, reason, alt_id, group))


# --- MAIN BOT INITIALIZE ---
main_bot = Client("main_bot", api_id=API_ID, api_hash=API_HASH, bot_token=MAIN_BOT_TOKEN)


# --- DIRECT BOT API HELPER (Colored Buttons + Non-Blocking Logs) ---
def _bot_api_sync(token: str, method: str, payload: dict):
    url = f"https://api.telegram.org/bot{token}/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        return {"ok": False, "description": err_body}
    except Exception as e:
        return {"ok": False, "description": str(e)}


async def bot_api(token: str, method: str, payload: dict):
    return await asyncio.to_thread(_bot_api_sync, token, method, payload)


async def send_ui(chat_id: int, text: str, keyboard: list = None):
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return await bot_api(MAIN_BOT_TOKEN, "sendMessage", payload)


async def edit_ui(chat_id: int, message_id: int, text: str, keyboard: list = None):
    payload = {"chat_id": chat_id, "message_id": message_id, "text": text, "parse_mode": "HTML"}
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return await bot_api(MAIN_BOT_TOKEN, "editMessageText", payload)


async def send_log(text: str):
    """Pushes log to background queue — instant return, zero lag."""
    await log_queue.put(text)


async def log_worker():
    """Dedicated background worker for Helper Bot logs."""
    while True:
        text = await log_queue.get()
        try:
            res = await bot_api(HELPER_BOT_TOKEN, "sendMessage", {
                "chat_id": LOG_CHANNEL_ID,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True
            })
            if not res.get("ok"):
                print(f"Log Error: {res.get('description')}")
            await asyncio.sleep(0.4)
        except Exception as e:
            print(f"Log Worker Error: {e}")
        finally:
            log_queue.task_done()


# --- ADMIN FILTER ---
def is_admin(_, __, update):
    user_id = update.from_user.id if update.from_user else None
    return user_id in data["admins"] or user_id in OWNER_IDS


admin_only = filters.create(is_admin)


# --- COLORED INLINE KEYBOARDS (No Emojis) ---
def btn(text: str, callback_data: str = None, url: str = None, style: str = None):
    b = {"text": text}
    if callback_data:
        b["callback_data"] = callback_data
    if url:
        b["url"] = url
    if style:
        b["style"] = style  # "primary" (Blue), "success" (Green), "danger" (Red)
    return b


def get_valid_selected_keys() -> list:
    active_keys = {getattr(ub, "_sess_key", None) for ub in active_userbots}
    valid = [k for k in data["monitor_selected_keys"] if k in active_keys]
    if len(valid) != len(data["monitor_selected_keys"]):
        data["monitor_selected_keys"] = valid
        save_data_bg()
    return valid


def dashboard_text():
    check_daily_reset()
    s = data["daily_stats"]
    ad_status = "RUNNING" if data["is_running"] else "STOPPED"
    mon_status = "RUNNING" if data["monitor_running"] else "STOPPED"
    return (
        "<b>ADS BOT CONTROL PANEL</b>\n\n"
        f"<b>Active Accounts:</b> <code>{len(active_userbots)}</code>\n"
        f"<b>Broadcast Groups:</b> <code>{len(data['groups'])}</code>\n"
        f"<b>Monitor Groups:</b> <code>{len(data['monitor_groups'])}</code>\n"
        f"<b>Broadcast Delay:</b> <code>{data['interval']}s</code>\n"
        f"<b>Today Group Ads:</b> <code>{s['sent']}</code> | <b>Monitor DMs:</b> <code>{s['monitor_dm_sent']}</code>\n"
        f"<b>Ads Status:</b> <code>{ad_status}</code> | <b>Monitor:</b> <code>{mon_status}</code>"
    )


def main_menu_kb():
    run_btn = (
        btn("Stop Ads", callback_data="toggle_ads", style="danger")
        if data["is_running"]
        else btn("Run Ads", callback_data="toggle_ads", style="success")
    )
    mon_btn = (
        btn("Auto Message (ON)", callback_data="auto_msg_menu", style="danger")
        if data["monitor_running"]
        else btn("Auto Message", callback_data="auto_msg_menu", style="success")
    )
    return [
        [btn("Account Login", callback_data="login_menu", style="primary")],
        [
            btn("Set Ads", callback_data="set_ads"),
            btn(f"Delay ({data['interval']}s)", callback_data="set_delay")
        ],
        [run_btn],
        [
            btn("Join Groups", callback_data="join_groups"),
            btn("Auto Reply", callback_data="set_autoreply")
        ],
        [
            btn("Group Monitor", callback_data="mon_menu", style="primary"),
            mon_btn
        ]
    ]


def login_menu_kb():
    return [
        [
            btn("String Session", callback_data="login_session", style="primary"),
            btn("Phone Number", callback_data="login_phone", style="primary")
        ],
        [btn("Back", callback_data="back_main")]
    ]


def set_ads_kb():
    ad = data["ad"]
    text_btn = (
        btn("Remove Text", callback_data="rm_text", style="danger")
        if ad["text"]
        else btn("Add Message", callback_data="add_text", style="primary")
    )
    media_btn = (
        btn("Remove Media", callback_data="rm_media", style="danger")
        if ad["photo"]
        else btn("Add Photo", callback_data="add_media", style="primary")
    )
    btn_btn = (
        btn("Remove Buttons", callback_data="rm_btns", style="danger")
        if ad["buttons"]
        else btn("Add Buttons", callback_data="add_btns", style="primary")
    )
    return [
        [text_btn],
        [media_btn],
        [btn_btn],
        [
            btn("Preview", callback_data="preview_ad"),
            btn("Save Ad", callback_data="save_ad", style="success")
        ],
        [btn("Back", callback_data="back_main")]
    ]


def monitor_menu_text():
    groups = data["monitor_groups"]
    if groups:
        preview = "\n".join(f"• <code>@{html.escape(g)}</code>" for g in groups[:20])
        more = f"\n...and {len(groups) - 20} more" if len(groups) > 20 else ""
        g_block = f"{preview}{more}"
    else:
        g_block = "<i>No groups added yet.</i>"

    rc_status = f"<code>{data['rc_group_id']}</code>" if data.get("rc_group_id") else "<i>Auto-join on start</i>"
    return (
        "<b>GROUP MONITOR SETTINGS</b>\n\n"
        "<b>Mode:</b> Public groups (No-join profile scan)\n"
        f"<b>RC English Exclusion ID:</b> {rc_status}\n"
        f"<b>Monitored Groups ({len(groups)}):</b>\n{g_block}\n\n"
        "<i>Users already in RC English group, bots, and previously DM'd users are automatically skipped.</i>"
    )


def monitor_menu_kb():
    rows = [[btn("Add Groups", callback_data="mon_add", style="primary")]]
    if data["monitor_groups"]:
        rows.append([
            btn("Remove Last", callback_data="mon_rm_last", style="danger"),
            btn("Clear All", callback_data="mon_clear", style="danger")
        ])
    rows.append([btn("Back", callback_data="back_main")])
    return rows


def auto_msg_menu_text():
    selected = get_valid_selected_keys()
    status = "RUNNING" if data["monitor_running"] else "STOPPED"
    active_workers = sum(1 for t in monitor_tasks.values() if not t.done())
    return (
        "<b>AUTO MESSAGE (MONITOR & DM)</b>\n\n"
        f"<b>Status:</b> <code>{status}</code>\n"
        f"<b>Selected Alts:</b> <code>{len(selected)}/{len(active_userbots)}</code>\n"
        f"<b>Running Workers:</b> <code>{active_workers}</code>\n"
        f"<b>Monitor Groups:</b> <code>{len(data['monitor_groups'])}</code>\n"
        f"<b>DM Content:</b> Uses your saved <b>Set Ads</b> message\n\n"
        "Select 1 or more alt accounts below, then press <b>Start Monitoring</b>:"
    )


def auto_msg_menu_kb():
    selected = set(get_valid_selected_keys())
    rows = []
    for ub in active_userbots:
        sk = getattr(ub, "_sess_key", "")
        name = (ub.me.first_name or "Alt") if ub.me else "Alt"
        prem = " [P]" if getattr(ub.me, "is_premium", False) else ""
        if sk in selected:
            rows.append([btn(f"[SELECTED] {name}{prem}", callback_data=f"am_toggle:{sk}", style="success")])
        else:
            rows.append([btn(f"[OFF] {name}{prem}", callback_data=f"am_toggle:{sk}")])

    if active_userbots:
        rows.append([
            btn("Select All", callback_data="am_select_all", style="primary"),
            btn("Clear Selection", callback_data="am_clear_sel")
        ])

    if data["monitor_running"]:
        rows.append([btn("Stop Monitoring", callback_data="am_stop", style="danger")])
    else:
        rows.append([btn("Start Monitoring", callback_data="am_start", style="success")])

    rows.append([
        btn("Monitor Report", callback_data="am_report", style="primary"),
        btn("Back", callback_data="back_main")
    ])
    return rows


def build_report_text():
    check_daily_reset()
    s = data["daily_stats"]
    total_ad = s["sent"] + s["failed"]
    ad_rate = f"{(s['sent'] / total_ad * 100):.1f}%" if total_ad > 0 else "0%"

    total_dm = s["monitor_dm_sent"] + s["monitor_dm_failed"]
    dm_rate = f"{(s['monitor_dm_sent'] / total_dm * 100):.1f}%" if total_dm > 0 else "0%"

    per_alt = s.get("per_alt_dm") or {}
    if per_alt:
        alt_lines = "\n".join(
            f"• <b>{html.escape(v.get('name', 'Alt'))}</b> (<code>{k}</code>): "
            f"Sent <code>{v.get('sent', 0)}</code> | Fail <code>{v.get('failed', 0)}</code> | "
            f"RC Skip <code>{v.get('skipped_rc', 0)}</code>"
            for k, v in list(per_alt.items())[:15]
        )
        alt_block = f"\n\n<b>Per-Alt Monitor Breakdown:</b>\n{alt_lines}"
    else:
        alt_block = ""

    return (
        f"<b>DAILY FULL REPORT</b>\n"
        f"<b>Date (IST):</b> <code>{s['date']}</code>\n\n"
        f"<b>Group Broadcast:</b>\n"
        f"• Ads Sent Today: <code>{s['sent']}</code>\n"
        f"• Failed Sends: <code>{s['failed']}</code> ({ad_rate} success)\n"
        f"• Groups Joined Today: <code>{s['joined']}</code>\n"
        f"• Auto-Replies Sent: <code>{s['auto_replies']}</code>\n\n"
        f"<b>Group Monitor & Auto DM:</b>\n"
        f"• Profiles Checked: <code>{s['monitor_checked']}</code>\n"
        f"• DMs Sent Today: <code>{s['monitor_dm_sent']}</code>\n"
        f"• DM Failures: <code>{s['monitor_dm_failed']}</code> ({dm_rate} success)\n"
        f"• Skipped (In RC English): <code>{s['monitor_skipped_rc']}</code>\n"
        f"• FloodWaits Hit: <code>{s['floodwaits']}</code>\n"
        f"• Total Tracked Users (DB): <code>{len(monitor_seen_cache)}</code>\n\n"
        f"<b>Accounts & Status:</b>\n"
        f"• Active Alts: <code>{len(active_userbots)}</code>\n"
        f"• Dead/Banned Alts Removed: <code>{s['alts_removed']}</code>\n"
        f"• Ads Status: <code>{'RUNNING' if data['is_running'] else 'STOPPED'}</code>\n"
        f"• Monitor Status: <code>{'RUNNING' if data['monitor_running'] else 'STOPPED'}</code>"
        f"{alt_block}"
    )


def back_kb(target="back_main"):
    return [[btn("Back", callback_data=target)]]


def format_ad_text(ad: dict, is_premium: bool) -> str:
    text = ad.get("text") or ""
    if not is_premium and text:
        text = re.sub(r"<emoji[^>]*>(.*?)</emoji>", r"\1", text)

    buttons = ad.get("buttons") or []
    if buttons:
        links_block = "\n".join(f'<b><a href="{html.escape(b[1])}">{html.escape(b[0])}</a></b>' for b in buttons)
        text = f"{text}\n\n{links_block}" if text else links_block

    return text


async def ensure_ad_photo() -> str | None:
    file_id = data["ad"].get("photo")
    if not file_id:
        return None
    if os.path.exists(AD_PHOTO_PATH):
        return AD_PHOTO_PATH
    try:
        return await main_bot.download_media(file_id, file_name=AD_PHOTO_PATH)
    except Exception as e:
        print(f"Photo download error: {e}")
        return None


def parse_monitor_group_links(raw_text: str):
    tokens = re.split(r"[\s,;]+", raw_text or "")
    added = []
    skipped_private = []
    existing = {g.lower() for g in data["monitor_groups"]}

    for raw_item in tokens:
        item = raw_item.strip().rstrip("/")
        if not item:
            continue
        if "/+" in item or "joinchat/" in item or item.startswith("+"):
            skipped_private.append(item)
            continue
        if "t.me/" in item:
            item = item.split("t.me/")[-1].split("?")[0].strip("/")
        item = item.lstrip("@")
        if not item or "/" in item:
            continue
        if item.lower() not in existing:
            existing.add(item.lower())
            data["monitor_groups"].append(item)
            added.append(item)

    return added, skipped_private


async def cleanup_temp_login(uid: int):
    info = login_temp.pop(uid, None)
    if info and info.get("client"):
        try:
            await info["client"].disconnect()
        except Exception:
            pass


# --- DEAD / BANNED ALT AUTO-REMOVAL ---
async def handle_dead_alt(ub: Client, reason: str):
    async with dead_alt_lock:
        sess_str = getattr(ub, "_session_str", None)
        sess_key = getattr(ub, "_sess_key", None)
        me = getattr(ub, "me", None)
        alt_name = html.escape(me.first_name if me and me.first_name else "Unknown Alt")
        alt_id = me.id if me else "N/A"

        if ub not in active_userbots and (not sess_str or sess_str not in data["sessions"]):
            return

        if ub in active_userbots:
            active_userbots.remove(ub)
        if sess_str and sess_str in data["sessions"]:
            data["sessions"].remove(sess_str)
        if sess_key and sess_key in data["monitor_selected_keys"]:
            data["monitor_selected_keys"].remove(sess_key)

        t = monitor_tasks.pop(sess_key, None) if sess_key else None
        if t and t is not asyncio.current_task() and not t.done():
            t.cancel()

        try:
            await ub.stop()
        except Exception:
            pass

        inc_stat("alts_removed")
        save_data_bg()

        await send_log(
            f"<b>ALT AUTO-REMOVED (BANNED / DEAD)</b>\n"
            f"<b>Account:</b> {alt_name} (<code>{alt_id}</code>)\n"
            f"<b>Reason:</b> <code>{html.escape(reason)}</code>\n"
            f"<b>Remaining Active Alts:</b> <code>{len(active_userbots)}</code>"
        )


# --- RC ENGLISH GROUP AUTO-JOIN & CHECK ---
async def resolve_rc_group_id(ub: Client) -> int | None:
    saved_rc_id = data.get("rc_group_id")
    if saved_rc_id:
        try:
            member = await asyncio.wait_for(ub.get_chat_member(saved_rc_id, ub.me.id), timeout=15)
            if member and member.status not in (enums.ChatMemberStatus.LEFT, enums.ChatMemberStatus.BANNED):
                return saved_rc_id
        except FATAL_ACCOUNT_ERRORS as e:
            await handle_dead_alt(ub, type(e).__name__)
            return None
        except Exception:
            pass

    link = RC_GROUP_LINK.strip()
    invite_hash = None
    if "/+" in link:
        invite_hash = link.split("/+")[-1].split("?")[0].strip("/")
    elif "joinchat/" in link:
        invite_hash = link.split("joinchat/")[-1].split("?")[0].strip("/")

    try:
        chat = await asyncio.wait_for(ub.join_chat(link), timeout=20)
        if chat and getattr(chat, "id", None):
            data["rc_group_id"] = chat.id
            save_data_bg()
            await send_log(
                f"<b>RC English Auto-Joined:</b> {html.escape(ub.me.first_name or 'Alt')} "
                f"(<code>{chat.id}</code>)"
            )
            return chat.id
    except UserAlreadyParticipant:
        pass
    except INVITE_PENDING_ERRORS:
        await send_log(
            f"<b>RC English Join Pending Approval:</b> {html.escape(ub.me.first_name or 'Alt')}"
        )
        return None
    except FATAL_ACCOUNT_ERRORS as e:
        await handle_dead_alt(ub, type(e).__name__)
        return None
    except FloodWait as e:
        inc_stat("floodwaits")
        await send_log(
            f"<b>FloodWait ({e.value}s)</b> joining RC English on "
            f"{html.escape(ub.me.first_name or 'Alt')}"
        )
        return None
    except Exception as e:
        await send_log(
            f"<b>RC English Join Error:</b> {html.escape(ub.me.first_name or 'Alt')} — "
            f"<code>{html.escape(str(e))}</code>"
        )

    if invite_hash:
        try:
            res = await asyncio.wait_for(
                ub.invoke(raw.functions.messages.CheckChatInvite(hash=invite_hash)),
                timeout=15
            )
            if isinstance(res, raw.types.ChatInviteAlready) and hasattr(res, "chat"):
                rc_obj = res.chat
                if isinstance(rc_obj, (raw.types.Channel, raw.types.ChannelForbidden)):
                    rc_id = int(f"-100{rc_obj.id}")
                else:
                    rc_id = -int(rc_obj.id)
                data["rc_group_id"] = rc_id
                save_data_bg()
                return rc_id
        except FATAL_ACCOUNT_ERRORS as e:
            await handle_dead_alt(ub, type(e).__name__)
            return None
        except Exception as e:
            print(f"CheckChatInvite error: {e}")

    try:
        chat = await asyncio.wait_for(ub.get_chat(link), timeout=15)
        if chat and getattr(chat, "id", None):
            data["rc_group_id"] = chat.id
            save_data_bg()
            return chat.id
    except FATAL_ACCOUNT_ERRORS as e:
        await handle_dead_alt(ub, type(e).__name__)
        return None
    except Exception:
        pass

    return data.get("rc_group_id")


async def user_is_in_rc_group(ub: Client, target_user_id: int, rc_group_id: int) -> bool:
    """Checks user's profile common groups for RC English group."""
    common = await asyncio.wait_for(ub.get_common_chats(target_user_id), timeout=15)
    if any(c.id == rc_group_id for c in common):
        return True
    # Safety fallback only if common_chats hit Telegram's ~100 cap
    if len(common) >= 95:
        try:
            member = await asyncio.wait_for(ub.get_chat_member(rc_group_id, target_user_id), timeout=15)
            if member and member.status not in (enums.ChatMemberStatus.LEFT, enums.ChatMemberStatus.BANNED):
                return True
        except Exception:
            pass
    return False


# --- COMMANDS: /start, /addadmin, /removeadmin, /report ---
@main_bot.on_message(filters.command("start") & admin_only)
async def start_cmd(client, message: Message):
    uid = message.from_user.id
    user_states.pop(uid, None)
    await cleanup_temp_login(uid)
    await send_ui(message.chat.id, dashboard_text(), main_menu_kb())


@main_bot.on_message(filters.command("addadmin") & admin_only)
async def add_admin_cmd(client, message: Message):
    parts = message.text.split()
    if len(parts) < 2 or not parts[1].isdigit():
        return await send_ui(
            message.chat.id,
            "<b>Usage:</b> <code>/addadmin 123456789</code>"
        )
    new_id = int(parts[1])
    if new_id in data["admins"]:
        return await send_ui(message.chat.id, f"<b>User <code>{new_id}</code> is already an admin.</b>")

    data["admins"].append(new_id)
    save_data_bg()
    await send_ui(message.chat.id, f"<b>Admin Added:</b> <code>{new_id}</code>")
    await send_log(f"<b>Admin Added:</b> <code>{new_id}</code> by <code>{message.from_user.id}</code>")


@main_bot.on_message(filters.command("removeadmin") & admin_only)
async def remove_admin_cmd(client, message: Message):
    parts = message.text.split()
    if len(parts) < 2 or not parts[1].isdigit():
        return await send_ui(
            message.chat.id,
            "<b>Usage:</b> <code>/removeadmin 123456789</code>"
        )
    rem_id = int(parts[1])
    if rem_id in OWNER_IDS:
        return await send_ui(message.chat.id, "<b>Cannot remove a Primary Owner.</b>")
    if rem_id not in data["admins"]:
        return await send_ui(message.chat.id, f"<b>User <code>{rem_id}</code> is not an admin.</b>")

    data["admins"].remove(rem_id)
    save_data_bg()
    await send_ui(message.chat.id, f"<b>Admin Removed:</b> <code>{rem_id}</code>")
    await send_log(f"<b>Admin Removed:</b> <code>{rem_id}</code> by <code>{message.from_user.id}</code>")


@main_bot.on_message(filters.command("report") & admin_only)
async def report_cmd(client, message: Message):
    await send_ui(message.chat.id, build_report_text(), back_kb("back_main"))


# --- CALLBACK HANDLER ---
@main_bot.on_callback_query(admin_only)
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
        await cleanup_temp_login(uid)
        await edit_ui(chat_id, msg_id, dashboard_text(), main_menu_kb())

    elif action == "login_menu":
        user_states.pop(uid, None)
        await cleanup_temp_login(uid)
        await edit_ui(
            chat_id, msg_id,
            "<b>ACCOUNT LOGIN</b>\n\nSelect your preferred login method below:",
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
            "<b>PHONE NUMBER LOGIN</b>\n\nSend the phone number with country code (e.g., <code>+919876543210</code>):",
            back_kb("login_menu")
        )

    elif action == "set_ads":
        user_states.pop(uid, None)
        await edit_ui(
            chat_id, msg_id,
            "<b>AD BUILDER</b>\n\nConfigure your advertisement content below:",
            set_ads_kb()
        )

    elif action == "add_text":
        user_states[uid] = "WAITING_AD_TEXT"
        await edit_ui(
            chat_id, msg_id,
            "<b>ADD MESSAGE</b>\n\nSend the ad text (Premium Emojis and formatting are supported):",
            back_kb("set_ads")
        )

    elif action == "rm_text":
        data["ad"]["text"] = None
        save_data_bg()
        await edit_ui(chat_id, msg_id, "<b>AD BUILDER</b>\n\nConfigure your advertisement content below:", set_ads_kb())

    elif action == "add_media":
        user_states[uid] = "WAITING_AD_MEDIA"
        await edit_ui(
            chat_id, msg_id,
            "<b>ADD PHOTO</b>\n\nSend the photo you want to attach to the ad:",
            back_kb("set_ads")
        )

    elif action == "rm_media":
        data["ad"]["photo"] = None
        if os.path.exists(AD_PHOTO_PATH):
            try:
                os.remove(AD_PHOTO_PATH)
            except Exception:
                pass
        save_data_bg()
        await edit_ui(chat_id, msg_id, "<b>AD BUILDER</b>\n\nConfigure your advertisement content below:", set_ads_kb())

    elif action == "add_btns":
        user_states[uid] = "WAITING_AD_BTNS"
        await edit_ui(
            chat_id, msg_id,
            "<b>ADD BUTTONS</b>\n\nSend links in the following format (one per line):\n<code>Button Name - https://example.com</code>",
            back_kb("set_ads")
        )

    elif action == "rm_btns":
        data["ad"]["buttons"] = []
        save_data_bg()
        await edit_ui(chat_id, msg_id, "<b>AD BUILDER</b>\n\nConfigure your advertisement content below:", set_ads_kb())

    elif action == "preview_ad":
        ad = data["ad"]
        if not ad["text"] and not ad["photo"]:
            return await send_ui(chat_id, "<b>Please add a message or photo first.</b>", set_ads_kb())
        preview_text = format_ad_text(ad, is_premium=True)
        if ad["photo"]:
            await client.send_photo(
                chat_id, ad["photo"], caption=preview_text,
                parse_mode=enums.ParseMode.HTML
            )
        else:
            await client.send_message(
                chat_id, preview_text,
                parse_mode=enums.ParseMode.HTML,
                disable_web_page_preview=True
            )

    elif action == "save_ad":
        ad = data["ad"]
        if not ad["text"] and not ad["photo"]:
            return await send_ui(chat_id, "<b>Please add a message or photo first.</b>", set_ads_kb())
        save_data_bg()
        await edit_ui(chat_id, msg_id, dashboard_text(), main_menu_kb())

    elif action == "set_delay":
        user_states[uid] = "WAITING_DELAY"
        await edit_ui(
            chat_id, msg_id,
            "<b>SET BROADCAST DELAY</b>\n\nSend the interval in seconds (e.g., <code>300</code> for 5 minutes):",
            back_kb("back_main")
        )

    elif action == "join_groups":
        user_states[uid] = "WAITING_GROUPS"
        await edit_ui(
            chat_id, msg_id,
            "<b>JOIN GROUPS</b>\n\nSend group invite links or usernames (space or newline separated):",
            back_kb("back_main")
        )

    elif action == "set_autoreply":
        user_states[uid] = "WAITING_AUTOREPLY"
        curr_ar = html.escape(data["auto_reply"] or "")
        await edit_ui(
            chat_id, msg_id,
            f"<b>AUTO REPLY</b>\n\n<b>Current Message:</b>\n<code>{curr_ar}</code>\n\nSend the new auto-reply message:",
            back_kb("back_main")
        )

    elif action == "toggle_ads":
        global ad_task
        if data["is_running"]:
            data["is_running"] = False
            if ad_task and not ad_task.done():
                ad_task.cancel()
            save_data_bg()
            await send_log("<b>BROADCAST STOPPED</b> by Admin.")
        else:
            if not active_userbots:
                return await send_ui(chat_id, "<b>Please login at least one account first.</b>", main_menu_kb())
            data["is_running"] = True
            save_data_bg()
            ad_task = asyncio.create_task(run_ads_loop())
            await send_log("<b>BROADCAST STARTED</b> by Admin.")
        await edit_ui(chat_id, msg_id, dashboard_text(), main_menu_kb())

    # --- GROUP MONITOR MENU ---
    elif action == "mon_menu":
        user_states.pop(uid, None)
        await edit_ui(chat_id, msg_id, monitor_menu_text(), monitor_menu_kb())

    elif action == "mon_add":
        user_states[uid] = "WAITING_MONITOR_GROUPS"
        await edit_ui(
            chat_id, msg_id,
            "<b>ADD MONITOR GROUPS</b>\n\nSend public group links or usernames (space, comma, or newline separated).\n"
            "<i>Example:</i> <code>@group1 https://t.me/group2</code>\n\n"
            "<i>Note: Groups will NOT be joined. Private invite links (+hash) cannot be scanned without joining.</i>",
            back_kb("mon_menu")
        )

    elif action == "mon_rm_last":
        if data["monitor_groups"]:
            data["monitor_groups"].pop()
            save_data_bg()
        await edit_ui(chat_id, msg_id, monitor_menu_text(), monitor_menu_kb())

    elif action == "mon_clear":
        data["monitor_groups"] = []
        save_data_bg()
        await edit_ui(chat_id, msg_id, monitor_menu_text(), monitor_menu_kb())

    # --- AUTO MESSAGE (MULTI-SELECT ALT MONITORING) ---
    elif action == "auto_msg_menu":
        user_states.pop(uid, None)
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action.startswith("am_toggle:"):
        sk = action.split(":", 1)[1]
        if sk in data["monitor_selected_keys"]:
            data["monitor_selected_keys"].remove(sk)
        else:
            data["monitor_selected_keys"].append(sk)
        save_data_bg()
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_select_all":
        data["monitor_selected_keys"] = [getattr(ub, "_sess_key", "") for ub in active_userbots if getattr(ub, "_sess_key", "")]
        save_data_bg()
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_clear_sel":
        data["monitor_selected_keys"] = []
        save_data_bg()
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_start":
        selected = get_valid_selected_keys()
        if not active_userbots:
            return await send_ui(chat_id, "<b>Please login at least one account first.</b>", main_menu_kb())
        if not selected:
            return await send_ui(chat_id, "<b>Please select at least 1 alt account first.</b>", auto_msg_menu_kb())
        if not data["monitor_groups"]:
            return await send_ui(chat_id, "<b>No groups added in Group Monitor.</b> Add public groups first.", monitor_menu_kb())
        if not data["ad"].get("text") and not data["ad"].get("photo"):
            return await send_ui(chat_id, "<b>No DM ad configured.</b> Please add text or photo in Set Ads first.", set_ads_kb())

        global monitor_no_ad_warned
        monitor_no_ad_warned = False
        data["monitor_running"] = True
        save_data_bg()
        await start_monitor_workers()
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_stop":
        await stop_monitor_workers()
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_report":
        await edit_ui(chat_id, msg_id, build_report_text(), back_kb("auto_msg_menu"))


# --- INPUT HANDLER ---
@main_bot.on_message(filters.private & admin_only & ~filters.command(["start", "addadmin", "removeadmin", "report"]))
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
            prem_tag = "Premium" if getattr(ub.me, "is_premium", False) else "Normal"
            safe_name = html.escape(ub.me.first_name or "Account")
            await send_ui(
                chat_id,
                f"<b>Login Successful</b>\nAccount <b>{safe_name}</b> ({prem_tag}) is now active.",
                main_menu_kb()
            )
            await send_log(f"<b>Account Logged In:</b> {safe_name} ({prem_tag} | <code>{ub.me.id}</code>)")
        except Exception as e:
            await send_ui(chat_id, f"<b>Login Failed:</b> <code>{html.escape(str(e))}</code>", main_menu_kb())
        user_states.pop(uid, None)

    elif state == "WAITING_PHONE":
        if not message.text:
            return await send_ui(chat_id, "<b>Please send the phone number as text.</b>", back_kb("login_menu"))
        phone = message.text.strip().replace(" ", "")
        temp_client = Client(f"temp_{uid}", api_id=API_ID, api_hash=API_HASH, in_memory=True)
        try:
            await temp_client.connect()
            sent_code = await temp_client.send_code(phone)
            login_temp[uid] = {
                "client": temp_client,
                "phone": phone,
                "hash": sent_code.phone_code_hash
            }
            user_states[uid] = "WAITING_OTP"
            await send_ui(
                chat_id,
                "<b>OTP SENT</b>\n\nEnter the login code received on Telegram.\n"
                "<i>Tip: Add spaces between digits (e.g., <code>1 2 3 4 5</code>) so Telegram does not expire the code.</i>",
                back_kb("login_menu")
            )
        except PhoneNumberInvalid:
            await temp_client.disconnect()
            await send_ui(chat_id, "<b>Invalid Phone Number.</b> Please try again with country code.", back_kb("login_menu"))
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

            prem_tag = "Premium" if getattr(ub.me, "is_premium", False) else "Normal"
            safe_name = html.escape(ub.me.first_name or "Account")
            await send_ui(
                chat_id,
                f"<b>Login Successful</b>\nAccount <b>{safe_name}</b> ({prem_tag}) is now active and saved.",
                main_menu_kb()
            )
            await send_log(f"<b>Account Logged In (Phone):</b> {safe_name} ({prem_tag} | <code>{ub.me.id}</code>)")

        except SessionPasswordNeeded:
            user_states[uid] = "WAITING_2FA"
            await send_ui(
                chat_id,
                "<b>2FA PASSWORD REQUIRED</b>\n\nSend your Two-Step Verification password:",
                back_kb("login_menu")
            )
        except (PhoneCodeInvalid, PhoneCodeExpired):
            await send_ui(chat_id, "<b>Invalid or Expired OTP.</b> Please enter the code again.", back_kb("login_menu"))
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

            prem_tag = "Premium" if getattr(ub.me, "is_premium", False) else "Normal"
            safe_name = html.escape(ub.me.first_name or "Account")
            await send_ui(
                chat_id,
                f"<b>Login Successful</b>\nAccount <b>{safe_name}</b> ({prem_tag}) is now active and saved.",
                main_menu_kb()
            )
            await send_log(f"<b>Account Logged In (Phone + 2FA):</b> {safe_name} ({prem_tag} | <code>{ub.me.id}</code>)")

        except PasswordHashInvalid:
            await send_ui(chat_id, "<b>Incorrect Password.</b> Please try again.", back_kb("login_menu"))
        except Exception as e:
            await cleanup_temp_login(uid)
            user_states.pop(uid, None)
            await send_ui(chat_id, f"<b>Login Failed:</b> <code>{html.escape(str(e))}</code>", main_menu_kb())

    elif state == "WAITING_AD_TEXT":
        data["ad"]["text"] = message.text.html if message.text else ""
        save_data_bg()
        user_states.pop(uid, None)
        await send_ui(chat_id, "<b>Ad Message Updated</b>", set_ads_kb())

    elif state == "WAITING_AD_MEDIA":
        if message.photo:
            data["ad"]["photo"] = message.photo.file_id
            try:
                await message.download(file_name=AD_PHOTO_PATH)
            except Exception as e:
                print(f"Download error: {e}")
            save_data_bg()
            user_states.pop(uid, None)
            await send_ui(chat_id, "<b>Ad Photo Updated</b>", set_ads_kb())
        else:
            await send_ui(chat_id, "<b>Invalid Media.</b> Please send a photo.", back_kb("set_ads"))

    elif state == "WAITING_AD_BTNS":
        if not message.text:
            return await send_ui(chat_id, "<b>Please send button lines as text.</b>", back_kb("set_ads"))
        btns = []
        for line in message.text.splitlines():
            if "-" in line:
                name, url = line.split("-", 1)
                btns.append([name.strip(), url.strip()])
        data["ad"]["buttons"] = btns
        save_data_bg()
        user_states.pop(uid, None)
        await send_ui(chat_id, f"<b>{len(btns)} Link(s) Added</b>", set_ads_kb())

    elif state == "WAITING_DELAY":
        if message.text and message.text.isdigit():
            data["interval"] = int(message.text)
            save_data_bg()
            user_states.pop(uid, None)
            await send_ui(chat_id, f"<b>Delay Updated:</b> <code>{data['interval']}s</code>", main_menu_kb())
        else:
            await send_ui(chat_id, "<b>Invalid Input.</b> Please send a number in seconds.", back_kb("back_main"))

    elif state == "WAITING_AUTOREPLY":
        if not message.text:
            return await send_ui(chat_id, "<b>Please send auto-reply text.</b>", back_kb("back_main"))
        data["auto_reply"] = message.text
        save_data_bg()
        user_states.pop(uid, None)
        await send_ui(chat_id, "<b>Auto-Reply Updated</b>", main_menu_kb())

    elif state == "WAITING_GROUPS":
        if not message.text:
            return await send_ui(chat_id, "<b>Please send group links as text.</b>", back_kb("back_main"))
        links = [link.strip().rstrip(",") for link in message.text.split() if link.strip()]
        user_states.pop(uid, None)
        await send_ui(
            chat_id,
            f"<b>Joining {len(links)} group(s)...</b>\nProgress will be logged in the log channel.",
            main_menu_kb()
        )
        asyncio.create_task(auto_join_groups(links))

    elif state == "WAITING_MONITOR_GROUPS":
        if not message.text:
            return await send_ui(chat_id, "<b>Please send public group links or usernames.</b>", back_kb("mon_menu"))
        added, skipped_private = parse_monitor_group_links(message.text)
        save_data_bg()
        user_states.pop(uid, None)

        note = f"<b>Added {len(added)} group(s) to Monitor.</b>"
        if skipped_private:
            note += (
                f"\n\n<b>Skipped {len(skipped_private)} private link(s):</b>\n"
                "<i>Telegram requires joining private groups to read messages. "
                "Monitor mode only uses public groups without joining.</i>"
            )
        await send_ui(chat_id, f"{note}\n\n{monitor_menu_text()}", monitor_menu_kb())


# --- USERBOT ENGINE & AUTO-REPLY ---
async def start_userbot(session_string: str):
    sk = session_key(session_string)
    ub = Client(
        name=f"ub_{sk}",
        api_id=API_ID,
        api_hash=API_HASH,
        session_string=session_string,
        in_memory=True
    )
    ub._session_str = session_string
    ub._sess_key = sk

    @ub.on_message(filters.incoming & (filters.private | filters.reply))
    async def auto_reply_handler(c, msg: Message):
        if (
            not msg.from_user
            or msg.from_user.is_bot
            or msg.from_user.is_self
            or msg.from_user.id == 777000
        ):
            return
        if msg.chat.type.name != "PRIVATE":
            if not (msg.reply_to_message and msg.reply_to_message.from_user and msg.reply_to_message.from_user.id == c.me.id):
                return
        if data["auto_reply"]:
            try:
                await msg.reply_text(data["auto_reply"])
                inc_stat("auto_replies")
            except FATAL_ACCOUNT_ERRORS as e:
                await handle_dead_alt(c, type(e).__name__)
            except Exception:
                pass

    await ub.start()
    try:
        async for _ in ub.get_dialogs():
            pass
    except FATAL_ACCOUNT_ERRORS as e:
        try:
            await ub.stop()
        except Exception:
            pass
        raise e
    except Exception:
        pass
    active_userbots.append(ub)
    return ub


async def auto_join_groups(links: list):
    for raw_link in links:
        link = raw_link.strip().rstrip("/")
        if "t.me/" in link and "/+" not in link and "joinchat/" not in link:
            link = link.split("t.me/")[-1].split("?")[0].strip("/")

        for ub in list(active_userbots):
            try:
                chat = await asyncio.wait_for(ub.join_chat(link), timeout=20)
                if chat.id not in data["groups"]:
                    data["groups"].append(chat.id)
                    save_data_bg()
                inc_stat("joined")
                await send_log(
                    f"<b>Joined Group:</b> {html.escape(chat.title or link)} "
                    f"(<code>{chat.id}</code>) via <b>{html.escape(ub.me.first_name or 'Alt')}</b>"
                )
                await asyncio.sleep(5)
            except UserAlreadyParticipant:
                try:
                    chat = await asyncio.wait_for(ub.get_chat(link), timeout=15)
                    if chat.id not in data["groups"]:
                        data["groups"].append(chat.id)
                        save_data_bg()
                except Exception:
                    pass
            except FATAL_ACCOUNT_ERRORS as e:
                await handle_dead_alt(ub, type(e).__name__)
            except FloodWait as e:
                inc_stat("floodwaits")
                await asyncio.sleep(min(e.value, 60))
            except Exception as e:
                await send_log(f"<b>Join Failed</b> (<code>{html.escape(raw_link)}</code>): <code>{html.escape(str(e))}</code>")


# --- GROUP MONITOR & HUMAN-LIKE AUTO DM ENGINE ---
async def sleep_monitor(seconds: float):
    end_at = time.monotonic() + max(0.0, seconds)
    while data["monitor_running"]:
        rem = end_at - time.monotonic()
        if rem <= 0:
            break
        await asyncio.sleep(min(1.0, rem))


async def fetch_recent_group_messages(ub: Client, group_uname: str, limit: int = 20):
    msgs = []
    async for m in ub.get_chat_history(group_uname, limit=limit):
        msgs.append(m)
    return msgs


async def monitor_alt_worker(ub: Client):
    global monitor_no_ad_warned
    sk = getattr(ub, "_sess_key", "")
    alt_name = ub.me.first_name if ub.me and ub.me.first_name else "Alt"
    alt_id = ub.me.id if ub.me else 0
    is_prem = bool(getattr(ub.me, "is_premium", False))

    alt_last_msg_id = {}  # {group_uname: int}
    peer_flood_until = 0.0

    # Ensure RC English group is joined for common-group check
    rc_group_id = await resolve_rc_group_id(ub)
    if ub not in active_userbots:
        return
    if not rc_group_id:
        await send_log(
            f"<b>Monitor Warning:</b> <b>{html.escape(alt_name)}</b> could not verify/join RC English group yet. "
            "It will retry before checking profiles."
        )

    while data["monitor_running"] and ub in active_userbots:
        try:
            # Periodic PeerFlood cooldown wait (keeps account safe without deleting it)
            if time.monotonic() < peer_flood_until:
                await sleep_monitor(20)
                continue

            if not rc_group_id:
                rc_group_id = await resolve_rc_group_id(ub)
                if ub not in active_userbots:
                    return
                if not rc_group_id:
                    await sleep_monitor(45)
                    continue

            groups = list(data["monitor_groups"])
            if not groups:
                await sleep_monitor(15)
                continue

            ad = data["ad"]
            photo_path = await ensure_ad_photo() if ad.get("photo") else None
            ad_text = format_ad_text(ad, is_premium=is_prem)
            if not ad_text and not (photo_path and os.path.exists(photo_path)):
                if not monitor_no_ad_warned:
                    monitor_no_ad_warned = True
                    await send_log("<b>Monitor Paused:</b> No ad text/photo configured in Set Ads.")
                await sleep_monitor(20)
                continue

            # All own/admin IDs to never DM
            own_ids = set(OWNER_IDS) | set(data["admins"])
            for other in list(active_userbots):
                if other.me and other.me.id:
                    own_ids.add(other.me.id)

            hit_peer_flood = False

            for group_uname in groups:
                if not data["monitor_running"] or ub not in active_userbots:
                    break

                # Open public group history WITHOUT joining
                try:
                    msgs = await asyncio.wait_for(
                        fetch_recent_group_messages(ub, group_uname, limit=20),
                        timeout=25
                    )
                except FATAL_ACCOUNT_ERRORS as e:
                    await handle_dead_alt(ub, type(e).__name__)
                    return
                except FloodWait as e:
                    inc_stat("floodwaits")
                    await send_log(
                        f"<b>FloodWait ({e.value}s)</b> reading <code>@{html.escape(group_uname)}</code> "
                        f"on <b>{html.escape(alt_name)}</b>"
                    )
                    await sleep_monitor(min(e.value + 2, 180))
                    continue
                except (ChannelPrivate,) + USERNAME_ERRORS as e:
                    await send_log(
                        f"<b>Monitor Skip Group</b> <code>@{html.escape(group_uname)}</code>: "
                        f"Cannot read without joining (<code>{type(e).__name__}</code>)."
                    )
                    continue
                except Exception as e:
                    await send_log(
                        f"<b>Monitor Read Error</b> <code>@{html.escape(group_uname)}</code>: "
                        f"<code>{html.escape(str(e))}</code>"
                    )
                    await sleep_monitor(3)
                    continue

                if not msgs:
                    await sleep_monitor(random.uniform(2.5, 4.5))
                    continue

                last_seen = alt_last_msg_id.get(group_uname, 0)
                max_id = max(m.id for m in msgs)
                alt_last_msg_id[group_uname] = max_id

                # Collect unique human senders (first poll grabs recent batch; later polls grab only new messages)
                candidates = []
                batch_seen = set()
                for m in msgs:
                    if last_seen > 0 and m.id <= last_seen:
                        continue
                    sender = m.from_user
                    if not sender:
                        continue
                    if (
                        sender.is_bot
                        or sender.is_deleted
                        or sender.is_self
                        or sender.id == 777000
                        or sender.id in own_ids
                        or sender.id in monitor_seen_cache
                        or sender.id in batch_seen
                    ):
                        continue
                    batch_seen.add(sender.id)
                    candidates.append((sender.id, sender.first_name or "User"))

                for target_id, target_name in candidates:
                    if not data["monitor_running"] or ub not in active_userbots:
                        break

                    # Claim user atomically so multiple alts never DM the same person
                    async with monitor_claim_lock:
                        if target_id in monitor_seen_cache or target_id in in_progress_users:
                            continue
                        in_progress_users.add(target_id)

                    try:
                        # 1. Human-like pause before opening profile
                        await sleep_monitor(random.uniform(2.5, 5.0))
                        if not data["monitor_running"] or ub not in active_userbots:
                            break

                        # 2. Check RC English common group on user's profile
                        try:
                            is_in_rc = await user_is_in_rc_group(ub, target_id, rc_group_id)
                        except FATAL_ACCOUNT_ERRORS as e:
                            await handle_dead_alt(ub, type(e).__name__)
                            return
                        except FloodWait as e:
                            inc_stat("floodwaits")
                            await send_log(
                                f"<b>FloodWait ({e.value}s)</b> checking profile on <b>{html.escape(alt_name)}</b>"
                            )
                            await sleep_monitor(min(e.value + 2, 180))
                            continue
                        except Exception as e:
                            # Do not DM blindly if RC English check failed
                            await send_log(
                                f"<b>Profile Check Skipped</b> (<code>{target_id}</code>): "
                                f"<code>{html.escape(type(e).__name__)}</code>"
                            )
                            continue

                        inc_stat("monitor_checked")

                        if is_in_rc:
                            mark_monitor_user(target_id, "rc_skipped", "in_rc_english", alt_id, group_uname)
                            inc_stat("monitor_skipped_rc")
                            inc_alt_dm(alt_id, alt_name, "skipped_rc")
                            await send_log(
                                f"<b>Skipped (In RC English):</b> {html.escape(target_name)} "
                                f"(<code>{target_id}</code>) | Group: <code>@{html.escape(group_uname)}</code> "
                                f"| Alt: <b>{html.escape(alt_name)}</b>"
                            )
                            await sleep_monitor(random.uniform(1.5, 3.0))
                            continue

                        # 3. Human-like delay & typing indicator before sending DM
                        await sleep_monitor(random.uniform(3.0, 6.0))
                        if not data["monitor_running"] or ub not in active_userbots:
                            break

                        try:
                            await ub.send_chat_action(target_id, enums.ChatAction.TYPING)
                            await sleep_monitor(random.uniform(2.5, 4.5))
                        except Exception:
                            pass

                        # 4. Direct DM send (with Premium Emoji support / fallback)
                        if photo_path and os.path.exists(photo_path):
                            await asyncio.wait_for(
                                ub.send_photo(
                                    chat_id=target_id,
                                    photo=photo_path,
                                    caption=ad_text,
                                    parse_mode=enums.ParseMode.HTML
                                ),
                                timeout=25
                            )
                        else:
                            await asyncio.wait_for(
                                ub.send_message(
                                    chat_id=target_id,
                                    text=ad_text,
                                    parse_mode=enums.ParseMode.HTML,
                                    disable_web_page_preview=True
                                ),
                                timeout=20
                            )

                        mark_monitor_user(target_id, "dm_sent", "ok", alt_id, group_uname)
                        inc_stat("monitor_dm_sent")
                        inc_alt_dm(alt_id, alt_name, "sent")
                        await send_log(
                            f"<b>Monitor DM Sent:</b> {html.escape(target_name)} (<code>{target_id}</code>)\n"
                            f"<b>Group:</b> <code>@{html.escape(group_uname)}</code> | "
                            f"<b>Alt:</b> <b>{html.escape(alt_name)}</b>"
                        )

                        # 5. Realistic cooldown between DMs to avoid spam/FloodWait
                        await sleep_monitor(random.uniform(30.0, 55.0))

                    except FATAL_ACCOUNT_ERRORS as e:
                        await handle_dead_alt(ub, type(e).__name__)
                        return

                    except PEER_FLOOD_ERRORS:
                        inc_stat("monitor_dm_failed")
                        inc_alt_dm(alt_id, alt_name, "failed")
                        peer_flood_until = time.monotonic() + 1800  # 30-min cooldown
                        hit_peer_flood = True
                        await send_log(
                            f"<b>PeerFlood Cooldown (30m):</b> <b>{html.escape(alt_name)}</b> "
                            "hit Telegram DM limit. Temporarily paused."
                        )
                        break

                    except FloodWait as e:
                        inc_stat("floodwaits")
                        wait_sec = e.value
                        await send_log(
                            f"<b>Monitor FloodWait ({wait_sec}s):</b> <b>{html.escape(alt_name)}</b>"
                        )
                        if wait_sec > 300:
                            peer_flood_until = time.monotonic() + min(wait_sec + 5, 3600)
                            hit_peer_flood = True
                            break
                        await sleep_monitor(wait_sec + 2)

                    except DM_PERM_ERRORS as e:
                        err_name = type(e).__name__
                        mark_monitor_user(target_id, "failed_perm", err_name, alt_id, group_uname)
                        inc_stat("monitor_dm_failed")
                        inc_alt_dm(alt_id, alt_name, "failed")
                        await send_log(
                            f"<b>Monitor DM Failed (Permanent):</b> {html.escape(target_name)} "
                            f"(<code>{target_id}</code>) — <code>{err_name}</code>"
                        )

                    except Exception as e:
                        err_name = type(e).__name__
                        mark_monitor_user(target_id, "failed_temp", err_name, alt_id, group_uname)
                        inc_stat("monitor_dm_failed")
                        inc_alt_dm(alt_id, alt_name, "failed")
                        await send_log(
                            f"<b>Monitor DM Error:</b> {html.escape(target_name)} "
                            f"(<code>{target_id}</code>) — <code>{html.escape(err_name)}</code>"
                        )

                    finally:
                        async with monitor_claim_lock:
                            in_progress_users.discard(target_id)

                if hit_peer_flood:
                    break

                await sleep_monitor(random.uniform(3.0, 6.0))

            # Pause between full poll cycles across monitored groups
            await sleep_monitor(random.uniform(20.0, 35.0))

        except asyncio.CancelledError:
            break
        except FATAL_ACCOUNT_ERRORS as e:
            await handle_dead_alt(ub, type(e).__name__)
            return
        except Exception as e:
            print(f"Monitor Worker Error ({alt_name}): {e}")
            await sleep_monitor(10)

    if monitor_tasks.get(sk) is asyncio.current_task():
        monitor_tasks.pop(sk, None)


async def start_monitor_workers():
    selected = set(get_valid_selected_keys())
    started_names = []
    for ub in list(active_userbots):
        sk = getattr(ub, "_sess_key", "")
        if sk not in selected:
            continue
        existing = monitor_tasks.get(sk)
        if existing and not existing.done():
            continue
        monitor_tasks[sk] = asyncio.create_task(monitor_alt_worker(ub))
        started_names.append(ub.me.first_name or "Alt")

    if started_names:
        await send_log(
            f"<b>GROUP MONITOR STARTED</b>\n"
            f"<b>Alts ({len(started_names)}):</b> {html.escape(', '.join(started_names))}\n"
            f"<b>Groups ({len(data['monitor_groups'])}):</b> "
            f"<code>{html.escape(', '.join('@' + g for g in data['monitor_groups'][:10]))}</code>"
        )


async def stop_monitor_workers():
    data["monitor_running"] = False
    save_data_bg()
    tasks = list(monitor_tasks.values())
    monitor_tasks.clear()
    for t in tasks:
        if not t.done():
            t.cancel()
    await send_log("<b>GROUP MONITOR STOPPED</b> by Admin.")


# --- DIRECT COPY-PASTE ADS BROADCAST LOOP ---
async def send_ad_via_account(ub: Client, group_id: int, ad: dict, photo_path: str | None):
    is_prem = bool(getattr(ub.me, "is_premium", False))
    ad_text = format_ad_text(ad, is_premium=is_prem)
    alt_name = html.escape(ub.me.first_name or "Alt")

    try:
        if photo_path and os.path.exists(photo_path):
            await asyncio.wait_for(
                ub.send_photo(
                    chat_id=group_id,
                    photo=photo_path,
                    caption=ad_text,
                    parse_mode=enums.ParseMode.HTML
                ),
                timeout=25
            )
        elif ad_text:
            await asyncio.wait_for(
                ub.send_message(
                    chat_id=group_id,
                    text=ad_text,
                    parse_mode=enums.ParseMode.HTML,
                    disable_web_page_preview=True
                ),
                timeout=20
            )
        else:
            return

        inc_stat("sent")
        await send_log(f"<b>Ad Sent:</b> <code>{group_id}</code> via <b>{alt_name}</b>")
    except FATAL_ACCOUNT_ERRORS as e:
        await handle_dead_alt(ub, type(e).__name__)
    except FloodWait as e:
        inc_stat("floodwaits")
        await send_log(f"<b>FloodWait:</b> <code>{e.value}s</code> on <b>{alt_name}</b>")
        await asyncio.sleep(min(e.value, 60))
    except (ChannelPrivate, ChatWriteForbidden, UserBannedInChannel, PeerIdInvalid, ChannelInvalid) as e:
        inc_stat("failed")
        if group_id in data["groups"]:
            data["groups"].remove(group_id)
            save_data_bg()
        await send_log(f"<b>Removed Dead Group:</b> <code>{group_id}</code> (<code>{html.escape(str(e))}</code>)")
    except Exception as e:
        inc_stat("failed")
        await send_log(f"<b>Broadcast Error</b> (<code>{group_id}</code>): <code>{html.escape(str(e))}</code>")


async def run_ads_loop():
    while data["is_running"]:
        try:
            ad = data["ad"]
            photo_path = await ensure_ad_photo()
            for group_id in list(data["groups"]):
                if not data["is_running"]:
                    break
                for ub in list(active_userbots):
                    if not data["is_running"]:
                        break
                    await send_ad_via_account(ub, group_id, ad, photo_path)
                    await asyncio.sleep(2.5)
            await asyncio.sleep(max(data["interval"], 10))
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"Loop Error: {e}")
            await asyncio.sleep(5)


# --- MAIN RUNNER ---
async def main():
    print("Starting Main Bot...")
    asyncio.create_task(log_worker())
    await main_bot.start()

    me = await main_bot.get_me()
    print(f"Main Bot Started: @{me.username}")

    await ensure_ad_photo()

    for sess in list(data["sessions"]):
        try:
            await start_userbot(sess)
        except FATAL_ACCOUNT_ERRORS as e:
            sk = session_key(sess)
            if sess in data["sessions"]:
                data["sessions"].remove(sess)
            if sk in data["monitor_selected_keys"]:
                data["monitor_selected_keys"].remove(sk)
            inc_stat("alts_removed")
            save_data_bg()
            await send_log(
                f"<b>ALT AUTO-REMOVED ON STARTUP</b>\n"
                f"<b>Reason:</b> <code>{type(e).__name__}</code>"
            )
        except Exception as e:
            print(f"Session start error: {e}")

    if data.get("is_running") and active_userbots:
        global ad_task
        ad_task = asyncio.create_task(run_ads_loop())

    if data.get("monitor_running") and active_userbots and data.get("monitor_groups"):
        await start_monitor_workers()

    await send_log("<b>Ads Bot Started Successfully.</b>")
    print("Ads Bot is running smoothly...")
    await idle()

    await main_bot.stop()


if __name__ == "__main__":
    threading.Thread(target=start_health_server, daemon=True).start()
    loop.run_until_complete(main())
