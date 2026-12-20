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
import uuid
import urllib.request
import urllib.error
from collections import deque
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
PRIVATE_CHAT_ERRORS = _get_errors("ChannelPrivate", "ChannelInvalid")
CHAT_ADMIN_REQUIRED_ERRORS = _get_errors("ChatAdminRequired")
USER_NOT_PARTICIPANT_ERRORS = _get_errors("UserNotParticipant")
PERMANENT_ERRORS = (
    UserPrivacyRestricted,
    UsernameNotOccupied,
    UsernameInvalid,
    UserIsBlocked,
    InputUserDeactivated,
) + _get_errors("PeerIdInvalid")

# ==========================================
#              CONFIGURATION
# ==========================================
API_ID = 32598458
API_HASH = "80a50d56d73c6e2a6d3174c7d9edadc3"

BOT_TOKEN = "8941105801:AAE-ypc2knGl3fQ9CwtwsLiNUCRP1D1F_L4"  # Apna DM Bot token yahan daalein

OWNER_IDS = [8798465416, 8686340235]  # Primary Owners

# Optional: Set a channel ID (e.g. -1001234567890) for alerts/logs; leave None to notify OWNER_IDS directly
LOG_CHANNEL_ID = None

# RC English exclusion group link (auto-joined by alts to check profile common groups)
RC_GROUP_LINK = "https://t.me/+2PY5iAWv_lBhZGQ8"

# Random wait between monitor DMs (1 to 2 minutes)
DM_MIN_DELAY = 100.0
DM_MAX_DELAY = 180.0

# Refresh cached admin/mod/owner lists every 20 minutes
ADMIN_CACHE_TTL = 1200

MONGO_URI = os.getenv(
    "MONGO_URI",
    "mongodb+srv://Cricket_231:Rohit1616%40@zolmdho.mongodb.net/?appName=Cluster0"
)
# ==========================================

IST = timezone(timedelta(hours=5, minutes=30))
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


def today_ist() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


def session_key(session_string: str) -> str:
    return hashlib.sha256(session_string.encode("utf-8")).hexdigest()[:12]


# --- MONGODB SETUP ---
mongo_client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=10000)
db = mongo_client["dm_bot_db"]
config_col = db["dm_config"]
monitor_users_col = db["monitor_users"]


def new_daily_stats():
    return {
        "date": today_ist(),
        "manual_dm_users": 0,
        "manual_dm_msgs_sent": 0,
        "manual_dm_failed": 0,
        "auto_replies": 0,
        "floodwaits": 0,
        "monitor_checked": 0,
        "monitor_dm_sent": 0,
        "monitor_dm_failed": 0,
        "monitor_skipped_rc": 0,
        "monitor_skipped_admin": 0,
        "alts_removed": 0,
        "per_alt_dm": {}
    }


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
    },
    "monitor_groups": [],
    "monitor_selected_keys": [],
    "monitor_running": False,
    "rc_group_id": None,
    "daily_stats": new_daily_stats()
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

    if not isinstance(doc.get("daily_stats"), dict):
        doc["daily_stats"] = new_daily_stats()
        changed = True
    else:
        for sk, sv in new_daily_stats().items():
            if sk not in doc["daily_stats"]:
                doc["daily_stats"][sk] = copy.deepcopy(sv)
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
            clean = {k: v for k, v in doc.items() if k != "_id"}
            config_col.update_one({"_id": "dm_main_config"}, {"$set": clean}, upsert=True)
        except Exception as e:
            print(f"DB Init Update Error: {e}")

    return doc


def _save_sync(payload: dict):
    try:
        clean = {k: v for k, v in payload.items() if k != "_id"}
        config_col.update_one({"_id": "dm_main_config"}, {"$set": clean}, upsert=True)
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
    entry = per_alt.setdefault(
        key,
        {"name": alt_name or "Alt", "sent": 0, "failed": 0, "skipped_rc": 0, "skipped_admin": 0}
    )
    entry["name"] = alt_name or entry["name"]
    entry[field] = entry.get(field, 0) + 1
    save_data_bg()


def load_monitor_seen_cache():
    cache = set()
    try:
        for doc in monitor_users_col.find(
            {"status": {"$in": ["dm_sent", "rc_skipped", "admin_skipped", "failed_perm", "failed_max"]}},
            {"_id": 1}
        ):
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


check_daily_reset()

user_states = {}
login_temp = {}
pending_new_targets = {}     # {admin_id: ["user1", "user2", ...]}
running_jobs = {}            # {admin_id: {"stop": False, "task": asyncio.Task}}
active_userbots = []

monitor_seen_cache = load_monitor_seen_cache()
monitor_temp_fails = {}      # {user_id: (count, next_retry_monotonic)}
group_admin_cache = {}       # {group_uname_lower: (set_of_admin_ids, fetched_at_monotonic)}
warned_admin_skip_groups = set()
in_progress_users = set()
monitor_claim_lock = asyncio.Lock()
dead_alt_lock = asyncio.Lock()
monitor_tasks = {}           # {sess_key: asyncio.Task}
monitor_no_msg_warned = False
recent_events = deque(maxlen=8)
alert_queue = asyncio.Queue()

# --- MAIN BOT INITIALIZE ---
dm_bot = Client("dm_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)


# --- DIRECT BOT API HELPER (Colored Inline Buttons + Owner Alerts) ---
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
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return await bot_api("sendMessage", payload)


async def edit_ui(chat_id: int, message_id: int, text: str, keyboard: list = None):
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return await bot_api("editMessageText", payload)


def record_event(line: str):
    ts = datetime.now(IST).strftime("%H:%M")
    recent_events.append(f"[{ts}] {line}")


async def send_alert(text: str):
    """Queues important alerts for LOG_CHANNEL_ID (if set) or OWNER_IDS."""
    await alert_queue.put(text)


async def alert_worker():
    while True:
        text = await alert_queue.get()
        try:
            targets = [LOG_CHANNEL_ID] if LOG_CHANNEL_ID else list(OWNER_IDS)
            for chat_id in targets:
                res = await bot_api("sendMessage", {
                    "chat_id": chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True
                })
                if not res.get("ok"):
                    print(f"Alert Error ({chat_id}): {res.get('description')}")
                await asyncio.sleep(0.35)
        except Exception as e:
            print(f"Alert Worker Error: {e}")
        finally:
            alert_queue.task_done()


def mark_monitor_user(user_id: int, status: str, reason: str = "", alt_id: int = 0, group: str = ""):
    if status in ("dm_sent", "rc_skipped", "admin_skipped", "failed_perm", "failed_max"):
        monitor_seen_cache.add(int(user_id))
        monitor_temp_fails.pop(int(user_id), None)
    asyncio.create_task(asyncio.to_thread(_mark_monitor_user_sync, user_id, status, reason, alt_id, group))


# --- ADMIN FILTER ---
def is_admin(_, __, update):
    user_id = update.from_user.id if update.from_user else None
    return user_id in data["admins"] or user_id in OWNER_IDS


admin_only = filters.create(is_admin)


# --- COLORED INLINE KEYBOARDS (No Emojis) ---
def btn(text: str, callback_data: str = None, style: str = None):
    b = {"text": text}
    if callback_data:
        b["callback_data"] = callback_data
    if style:
        b["style"] = style  # "primary" (Blue), "success" (Green), "danger" (Red)
    return b


def pending_count() -> int:
    return len(data["pending_job"].get("targets", {}))


def find_userbot_by_key(sk: str):
    for ub in active_userbots:
        if getattr(ub, "_sess_key", "") == sk:
            return ub
    return None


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
    mon_status = "RUNNING" if data["monitor_running"] else "STOPPED"
    return (
        "<b>DM BOT CONTROL PANEL</b>\n\n"
        f"<b>Logged-in Accounts:</b> <code>{len(active_userbots)}</code>\n"
        f"<b>Saved Messages:</b> <code>{len(data['messages'])}</code>\n"
        f"<b>Pending / Unsent Users:</b> <code>{pending_count()}</code>\n"
        f"<b>Monitor Groups:</b> <code>{len(data['monitor_groups'])}</code>\n"
        f"<b>Today Monitor DMs:</b> <code>{s['monitor_dm_sent']}</code> | "
        f"<b>RC Skip:</b> <code>{s['monitor_skipped_rc']}</code> | "
        f"<b>Admin Skip:</b> <code>{s.get('monitor_skipped_admin', 0)}</code>\n"
        f"<b>Monitor Status:</b> <code>{mon_status}</code> | <b>Auto-Reply:</b> <code>{'ON' if data['auto_reply'] else 'OFF'}</code>"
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
    mon_btn = (
        btn("Auto Message (ON)", callback_data="auto_msg_menu", style="danger")
        if data["monitor_running"]
        else btn("Auto Message", callback_data="auto_msg_menu", style="success")
    )
    rows.append([
        btn("Group Monitor", callback_data="mon_menu", style="primary"),
        mon_btn
    ])
    rows.append([
        btn("Auto Reply", callback_data="set_autoreply"),
        btn("Report", callback_data="open_report")
    ])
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


def monitor_menu_text():
    groups = data["monitor_groups"]
    if groups:
        preview = "\n".join(f"• <code>@{html.escape(g)}</code>" for g in groups[:25])
        more = f"\n...and {len(groups) - 25} more" if len(groups) > 25 else ""
        g_block = f"{preview}{more}"
    else:
        g_block = "<i>No groups added yet.</i>"

    rc_status = f"<code>{data['rc_group_id']}</code>" if data.get("rc_group_id") else "<i>Auto-join on start</i>"
    return (
        "<b>GROUP MONITOR SETTINGS</b>\n\n"
        "<b>Mode:</b> Public groups only (No-join message scan)\n"
        f"<b>RC English Exclusion ID:</b> {rc_status}\n"
        f"<b>DM Cooldown:</b> <code>{int(DM_MIN_DELAY)}-{int(DM_MAX_DELAY)}s</code> (1-2 min)\n"
        f"<b>Monitored Groups ({len(groups)}):</b>\n{g_block}\n\n"
        "<i>Group owners, admins, mods, RC English members, bots, deleted accounts, and already DM'd users are skipped automatically.</i>"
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
        "<b>AUTO MESSAGE (GROUP MONITOR & DM)</b>\n\n"
        f"<b>Status:</b> <code>{status}</code>\n"
        f"<b>Selected Alts:</b> <code>{len(selected)}/{len(active_userbots)}</code>\n"
        f"<b>Running Workers:</b> <code>{active_workers}</code>\n"
        f"<b>Monitor Groups:</b> <code>{len(data['monitor_groups'])}</code>\n"
        f"<b>DM Messages:</b> <code>{len(data['messages'])}</code> (from Set Message)\n"
        f"<b>DM Delay:</b> <code>{int(DM_MIN_DELAY)}-{int(DM_MAX_DELAY)}s</code> (1-2 min)\n\n"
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


def account_selector_kb(mode: str = "new"):
    """Single-account selector keyed by session hash (safe if an alt is auto-removed)."""
    prefix = "retry_via" if mode == "retry" else "send_via"
    rows = []
    for ub in active_userbots:
        sk = getattr(ub, "_sess_key", "")
        name = ub.me.first_name or "Account"
        tag = " [P]" if getattr(ub.me, "is_premium", False) else ""
        rows.append([btn(f"{name}{tag}", callback_data=f"{prefix}:{sk}", style="primary")])
    rows.append([btn("Back", callback_data="back_main")])
    return rows


def build_report_text():
    check_daily_reset()
    s = data["daily_stats"]
    total_dm = s["monitor_dm_sent"] + s["monitor_dm_failed"]
    dm_rate = f"{(s['monitor_dm_sent'] / total_dm * 100):.1f}%" if total_dm > 0 else "0%"

    per_alt = s.get("per_alt_dm") or {}
    if per_alt:
        alt_lines = "\n".join(
            f"• <b>{html.escape(v.get('name', 'Alt'))}</b> (<code>{k}</code>): "
            f"Sent <code>{v.get('sent', 0)}</code> | Fail <code>{v.get('failed', 0)}</code> | "
            f"RC Skip <code>{v.get('skipped_rc', 0)}</code> | Admin Skip <code>{v.get('skipped_admin', 0)}</code>"
            for k, v in list(per_alt.items())[:12]
        )
        alt_block = f"\n\n<b>Per-Alt Monitor Breakdown:</b>\n{alt_lines}"
    else:
        alt_block = ""

    if recent_events:
        ev_block = "\n\n<b>Recent Events:</b>\n<code>" + "\n".join(html.escape(e) for e in recent_events) + "</code>"
    else:
        ev_block = ""

    return (
        f"<b>DAILY FULL REPORT</b>\n"
        f"<b>Date (IST):</b> <code>{s['date']}</code>\n\n"
        f"<b>Group Monitor & Auto DM:</b>\n"
        f"• Profiles Checked: <code>{s['monitor_checked']}</code>\n"
        f"• DMs Sent Today: <code>{s['monitor_dm_sent']}</code>\n"
        f"• DM Failures: <code>{s['monitor_dm_failed']}</code> ({dm_rate} success)\n"
        f"• Skipped (In RC English): <code>{s['monitor_skipped_rc']}</code>\n"
        f"• Skipped (Admin/Mod/Owner): <code>{s.get('monitor_skipped_admin', 0)}</code>\n"
        f"• Total Tracked Users (DB): <code>{len(monitor_seen_cache)}</code>\n\n"
        f"<b>Manual DM & Auto-Reply:</b>\n"
        f"• Users Completed: <code>{s['manual_dm_users']}</code>\n"
        f"• Individual Msgs Sent: <code>{s['manual_dm_msgs_sent']}</code>\n"
        f"• Permanent Failures: <code>{s['manual_dm_failed']}</code>\n"
        f"• Pending Unsent Users: <code>{pending_count()}</code>\n"
        f"• Auto-Replies Sent: <code>{s['auto_replies']}</code>\n\n"
        f"<b>Accounts & Safety:</b>\n"
        f"• Active Alts: <code>{len(active_userbots)}</code>\n"
        f"• Dead/Banned Alts Removed: <code>{s['alts_removed']}</code>\n"
        f"• FloodWaits Hit: <code>{s['floodwaits']}</code>\n"
        f"• Monitor Status: <code>{'RUNNING' if data['monitor_running'] else 'STOPPED'}</code>"
        f"{alt_block}"
        f"{ev_block}"
    )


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
        if not item or item.startswith("+") or "/" in item:
            continue
        key = item.lower()
        if key not in seen:
            seen.add(key)
            targets.append(item)
    return targets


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


def get_ordered_pending() -> list:
    p_targets = data["pending_job"]["targets"]
    ordered = [u for u in data["pending_job"]["order"] if u in p_targets]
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


async def sleep_monitor(seconds: float):
    end_at = time.monotonic() + max(0.0, seconds)
    while data["monitor_running"]:
        rem = end_at - time.monotonic()
        if rem <= 0:
            break
        await asyncio.sleep(min(1.0, rem))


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
        alt_name = me.first_name if me and me.first_name else "Unknown Alt"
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
        record_event(f"REMOVED ALT {alt_name} ({reason})")

        await send_alert(
            f"<b>ALT AUTO-REMOVED (BANNED / DEAD)</b>\n"
            f"<b>Account:</b> {html.escape(alt_name)} (<code>{alt_id}</code>)\n"
            f"<b>Reason:</b> <code>{html.escape(reason)}</code>\n"
            f"<b>Remaining Active Alts:</b> <code>{len(active_userbots)}</code>"
        )


# --- RC ENGLISH GROUP AUTO-JOIN & COMMON-GROUP CHECK ---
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
            record_event(f"{ub.me.first_name or 'Alt'} joined RC English")
            await send_alert(
                f"<b>RC English Auto-Joined:</b> {html.escape(ub.me.first_name or 'Alt')} "
                f"(<code>{chat.id}</code>)"
            )
            return chat.id
    except UserAlreadyParticipant:
        pass
    except INVITE_PENDING_ERRORS:
        await send_alert(
            f"<b>RC English Join Pending Approval:</b> {html.escape(ub.me.first_name or 'Alt')}"
        )
        return None
    except FATAL_ACCOUNT_ERRORS as e:
        await handle_dead_alt(ub, type(e).__name__)
        return None
    except FloodWait as e:
        inc_stat("floodwaits")
        await send_alert(
            f"<b>FloodWait ({e.value}s)</b> joining RC English on "
            f"{html.escape(ub.me.first_name or 'Alt')}"
        )
        return None
    except Exception as e:
        await send_alert(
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
    """Checks common groups on the target user's profile for RC English."""
    common = await asyncio.wait_for(ub.get_common_chats(target_user_id), timeout=15)
    if any(c.id == rc_group_id for c in common):
        return True
    if len(common) >= 95:
        try:
            member = await asyncio.wait_for(ub.get_chat_member(rc_group_id, target_user_id), timeout=15)
            if member and member.status not in (enums.ChatMemberStatus.LEFT, enums.ChatMemberStatus.BANNED):
                return True
        except Exception:
            pass
    return False


# --- GROUP OWNER / ADMIN / MOD CHECK ---
async def _collect_group_admins(ub: Client, group_uname: str) -> set:
    ids = set()
    async for member in ub.get_chat_members(
        group_uname, filter=enums.ChatMembersFilter.ADMINISTRATORS
    ):
        if member.user and member.user.id:
            ids.add(member.user.id)
    return ids


async def fetch_group_admins(ub: Client, group_uname: str) -> set:
    """Fetches & caches owner/admins/mods of a public group for ADMIN_CACHE_TTL seconds."""
    gkey = group_uname.lower()
    cached = group_admin_cache.get(gkey)
    now_mono = time.monotonic()
    if cached and (now_mono - cached[1] < ADMIN_CACHE_TTL):
        return cached[0]

    admin_ids = await asyncio.wait_for(_collect_group_admins(ub, group_uname), timeout=25)
    group_admin_cache[gkey] = (admin_ids, now_mono)
    return admin_ids


async def is_user_admin_live(ub: Client, group_uname: str, target_id: int) -> bool:
    """Live per-user check to catch newly promoted admins/mods/owner."""
    try:
        member = await asyncio.wait_for(ub.get_chat_member(group_uname, target_id), timeout=15)
        if member and member.status in (
            enums.ChatMemberStatus.OWNER,
            enums.ChatMemberStatus.ADMINISTRATOR,
        ):
            return True
        if member and getattr(member, "custom_title", None):
            return True
        return False
    except USER_NOT_PARTICIPANT_ERRORS:
        return False


# --- COMMANDS ---
@dm_bot.on_message(filters.command("start") & admin_only)
async def start_cmd(client, message: Message):
    uid = message.from_user.id
    user_states.pop(uid, None)
    pending_new_targets.pop(uid, None)
    await cleanup_temp_login(uid)
    await send_ui(message.chat.id, dashboard_text(), main_menu_kb())


@dm_bot.on_message(filters.command("report") & admin_only)
async def report_cmd(client, message: Message):
    await send_ui(message.chat.id, build_report_text(), back_kb("back_main"))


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

    elif action == "open_report":
        await edit_ui(chat_id, msg_id, build_report_text(), back_kb("back_main"))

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
            "You can add 1, 2, 3, or more messages. All saved messages will be sent in order "
            "for both manual DMs and Auto Message monitoring.",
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
            "<i>Groups will NOT be joined. Private (+hash) invite links cannot be read without joining.</i>",
            back_kb("mon_menu")
        )

    elif action == "mon_rm_last":
        if data["monitor_groups"]:
            removed_g = data["monitor_groups"].pop()
            group_admin_cache.pop(removed_g.lower(), None)
            warned_admin_skip_groups.discard(removed_g.lower())
            save_data_bg()
        await edit_ui(chat_id, msg_id, monitor_menu_text(), monitor_menu_kb())

    elif action == "mon_clear":
        data["monitor_groups"] = []
        group_admin_cache.clear()
        warned_admin_skip_groups.clear()
        save_data_bg()
        await edit_ui(chat_id, msg_id, monitor_menu_text(), monitor_menu_kb())

    # --- AUTO MESSAGE (MULTI-SELECT ALT MONITORING) ---
    elif action == "auto_msg_menu":
        user_states.pop(uid, None)
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action.startswith("am_toggle:"):
        sk = action.split(":", 1)[1]
        ub = find_userbot_by_key(sk)
        if not ub:
            return await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

        if sk in data["monitor_selected_keys"]:
            data["monitor_selected_keys"].remove(sk)
            t = monitor_tasks.pop(sk, None)
            if t and not t.done():
                t.cancel()
        else:
            data["monitor_selected_keys"].append(sk)
            if data["monitor_running"]:
                existing = monitor_tasks.get(sk)
                if not existing or existing.done():
                    monitor_tasks[sk] = asyncio.create_task(monitor_alt_worker(ub))
        save_data_bg()
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_select_all":
        data["monitor_selected_keys"] = [
            getattr(ub, "_sess_key", "") for ub in active_userbots if getattr(ub, "_sess_key", "")
        ]
        save_data_bg()
        if data["monitor_running"]:
            await start_monitor_workers(silent=True)
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_clear_sel":
        data["monitor_selected_keys"] = []
        save_data_bg()
        for sk in list(monitor_tasks.keys()):
            t = monitor_tasks.pop(sk, None)
            if t and not t.done():
                t.cancel()
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_start":
        selected = get_valid_selected_keys()
        if not active_userbots:
            return await edit_ui(chat_id, msg_id, "<b>No accounts logged in.</b>\nPlease login first.", main_menu_kb())
        if not selected:
            return await edit_ui(
                chat_id, msg_id,
                "<b>Select at least 1 alt account first.</b>\n\n" + auto_msg_menu_text(),
                auto_msg_menu_kb()
            )
        if not data["monitor_groups"]:
            return await edit_ui(
                chat_id, msg_id,
                "<b>No groups added in Group Monitor.</b> Add public groups first.",
                monitor_menu_kb()
            )
        if not data["messages"]:
            return await edit_ui(
                chat_id, msg_id,
                "<b>No messages set.</b> Please add at least one message in Set Message first.",
                set_msg_menu_kb()
            )

        global monitor_no_msg_warned
        monitor_no_msg_warned = False
        data["monitor_running"] = True
        save_data_bg()
        await start_monitor_workers()
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_stop":
        await stop_monitor_workers()
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_report":
        await edit_ui(chat_id, msg_id, build_report_text(), back_kb("auto_msg_menu"))

    # --- MANUAL DM FLOW ---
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
            "For 500-1000+ usernames, you can upload a <b>.txt file</b>.\n"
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
        sk = action.split(":", 1)[1]
        ub = find_userbot_by_key(sk)
        if not ub:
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
            data["pending_job"] = {
                "order": list(targets),
                "targets": {u: [] for u in targets},
                "last_errors": {}
            }
            await flush_data_now()

        acc_label = html.escape(ub.me.first_name or "Account")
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
@dm_bot.on_message(filters.private & admin_only & ~filters.command(["start", "addadmin", "removeadmin", "report"]))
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
                "Monitor mode scans public groups without joining.</i>"
            )
        await send_ui(chat_id, f"{note}\n\n{monitor_menu_text()}", monitor_menu_kb())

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


# --- SHARED DIRECT DM SENDER ---
async def send_single_msg(ub: Client, target, text: str, photo_path: str | None):
    if photo_path and os.path.exists(photo_path):
        await asyncio.wait_for(
            ub.send_photo(target, photo_path, caption=text, parse_mode=enums.ParseMode.HTML),
            timeout=30
        )
    elif text:
        await asyncio.wait_for(
            ub.send_message(
                target, text,
                parse_mode=enums.ParseMode.HTML,
                disable_web_page_preview=True
            ),
            timeout=25
        )


# --- GROUP MONITOR & HUMAN-LIKE AUTO DM ENGINE ---
async def fetch_recent_group_messages(ub: Client, group_uname: str, limit: int = 25):
    msgs = []
    async for m in ub.get_chat_history(group_uname, limit=limit):
        msgs.append(m)
    return msgs


async def monitor_alt_worker(ub: Client):
    global monitor_no_msg_warned
    sk = getattr(ub, "_sess_key", "")
    alt_name = ub.me.first_name if ub.me and ub.me.first_name else "Alt"
    alt_id = ub.me.id if ub.me else 0
    is_prem = bool(getattr(ub.me, "is_premium", False))

    alt_last_msg_id = {}  # {group_uname_lower: int}
    peer_flood_until = 0.0

    # Ensure alt is joined in RC English so common-group checks work
    rc_group_id = await resolve_rc_group_id(ub)
    if ub not in active_userbots:
        return
    if not rc_group_id:
        await send_alert(
            f"<b>Monitor Warning:</b> <b>{html.escape(alt_name)}</b> could not verify/join RC English yet. "
            "It will retry before checking profiles."
        )

    while data["monitor_running"] and ub in active_userbots:
        try:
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

            msg_snapshot = copy.deepcopy(data["messages"])
            prepared = []
            for m in msg_snapshot:
                p_path = await ensure_photo(m) if m.get("photo") else None
                txt = format_text(m.get("text") or "", is_prem)
                if txt or (p_path and os.path.exists(p_path)):
                    prepared.append({"text": txt, "photo_path": p_path})

            if not prepared:
                if not monitor_no_msg_warned:
                    monitor_no_msg_warned = True
                    await send_alert("<b>Monitor Paused:</b> No text/photo saved in Set Message.")
                await sleep_monitor(20)
                continue

            own_ids = set(OWNER_IDS) | set(data["admins"])
            for other in list(active_userbots):
                if other.me and other.me.id:
                    own_ids.add(other.me.id)

            hit_peer_flood = False

            for group_uname in groups:
                if not data["monitor_running"] or ub not in active_userbots:
                    break

                gkey = group_uname.lower()

                # 1. Load & cache group owner/admins/mods (never DM them)
                try:
                    admin_ids = await fetch_group_admins(ub, group_uname)
                except FATAL_ACCOUNT_ERRORS as e:
                    await handle_dead_alt(ub, type(e).__name__)
                    return
                except FloodWait as e:
                    inc_stat("floodwaits")
                    record_event(f"FloodWait {e.value}s reading admins @{group_uname}")
                    await sleep_monitor(min(e.value + 2, 180))
                    continue
                except PRIVATE_CHAT_ERRORS + (UsernameNotOccupied, UsernameInvalid) + CHAT_ADMIN_REQUIRED_ERRORS as e:
                    if gkey not in warned_admin_skip_groups:
                        warned_admin_skip_groups.add(gkey)
                        record_event(f"Admin list skip @{group_uname} ({type(e).__name__})")
                        await send_alert(
                            f"<b>Monitor Group Skipped</b> <code>@{html.escape(group_uname)}</code>: "
                            f"Cannot verify group admins/owner (<code>{type(e).__name__}</code>). "
                            "Skipped to avoid messaging admins."
                        )
                    continue
                except Exception as e:
                    record_event(f"Admin read err @{group_uname}: {type(e).__name__}")
                    await sleep_monitor(3)
                    continue

                # 2. Open public group history WITHOUT joining
                try:
                    msgs = await asyncio.wait_for(
                        fetch_recent_group_messages(ub, group_uname, limit=25),
                        timeout=25
                    )
                except FATAL_ACCOUNT_ERRORS as e:
                    await handle_dead_alt(ub, type(e).__name__)
                    return
                except FloodWait as e:
                    inc_stat("floodwaits")
                    record_event(f"FloodWait {e.value}s reading @{group_uname}")
                    await sleep_monitor(min(e.value + 2, 180))
                    continue
                except PRIVATE_CHAT_ERRORS + (UsernameNotOccupied, UsernameInvalid) as e:
                    record_event(f"Skip @{group_uname} ({type(e).__name__})")
                    await send_alert(
                        f"<b>Monitor Skip Group</b> <code>@{html.escape(group_uname)}</code>: "
                        f"Cannot read without joining (<code>{type(e).__name__}</code>)."
                    )
                    continue
                except Exception as e:
                    record_event(f"Read err @{group_uname}: {type(e).__name__}")
                    await sleep_monitor(3)
                    continue

                if not msgs:
                    await sleep_monitor(random.uniform(2.5, 4.5))
                    continue

                last_seen = alt_last_msg_id.get(gkey, 0)
                max_id = max(m.id for m in msgs)
                alt_last_msg_id[gkey] = max_id

                candidates = []
                batch_seen = set()
                now_mono = time.monotonic()
                for m in msgs:
                    if last_seen > 0 and m.id <= last_seen:
                        continue
                    sender = m.from_user  # Anonymous admins (sender_chat) automatically have from_user=None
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
                    tf = monitor_temp_fails.get(sender.id)
                    if tf and now_mono < tf[1]:
                        continue
                    batch_seen.add(sender.id)
                    candidates.append((sender.id, sender.first_name or "User"))

                for target_id, target_name in candidates:
                    if not data["monitor_running"] or ub not in active_userbots:
                        break

                    async with monitor_claim_lock:
                        if target_id in monitor_seen_cache or target_id in in_progress_users:
                            continue
                        in_progress_users.add(target_id)

                    try:
                        # 3. Skip cached group owner/admins/mods immediately
                        if target_id in admin_ids:
                            mark_monitor_user(target_id, "admin_skipped", "group_admin_mod_owner", alt_id, group_uname)
                            inc_stat("monitor_skipped_admin")
                            inc_alt_dm(alt_id, alt_name, "skipped_admin")
                            record_event(f"Admin Skip {target_name} (@{group_uname})")
                            continue

                        # 4. Human-like pause + live admin/mod/owner verification (catches recent promotions)
                        await sleep_monitor(random.uniform(1.5, 3.0))
                        if not data["monitor_running"] or ub not in active_userbots:
                            break

                        try:
                            is_adm = await is_user_admin_live(ub, group_uname, target_id)
                        except FATAL_ACCOUNT_ERRORS as e:
                            await handle_dead_alt(ub, type(e).__name__)
                            return
                        except FloodWait as e:
                            inc_stat("floodwaits")
                            record_event(f"FloodWait {e.value}s admin check")
                            await sleep_monitor(min(e.value + 2, 180))
                            continue
                        except CHAT_ADMIN_REQUIRED_ERRORS:
                            # Cached admin_ids from step 1 already succeeded, so use that safely
                            is_adm = False
                        except Exception as e:
                            record_event(f"Admin verify err {target_id}: {type(e).__name__}")
                            continue

                        if is_adm:
                            admin_ids.add(target_id)
                            mark_monitor_user(target_id, "admin_skipped", "group_admin_mod_owner", alt_id, group_uname)
                            inc_stat("monitor_skipped_admin")
                            inc_alt_dm(alt_id, alt_name, "skipped_admin")
                            record_event(f"Admin Skip {target_name} (@{group_uname})")
                            continue

                        # 5. Human-like pause before opening profile
                        await sleep_monitor(random.uniform(2.5, 5.0))
                        if not data["monitor_running"] or ub not in active_userbots:
                            break

                        # 6. Check RC English common group on user's profile
                        try:
                            is_in_rc = await user_is_in_rc_group(ub, target_id, rc_group_id)
                        except FATAL_ACCOUNT_ERRORS as e:
                            await handle_dead_alt(ub, type(e).__name__)
                            return
                        except FloodWait as e:
                            inc_stat("floodwaits")
                            record_event(f"FloodWait {e.value}s profile check")
                            await sleep_monitor(min(e.value + 2, 180))
                            continue
                        except Exception as e:
                            # Never DM blindly if RC English check failed
                            record_event(f"RC check err {target_id}: {type(e).__name__}")
                            continue

                        inc_stat("monitor_checked")

                        if is_in_rc:
                            mark_monitor_user(target_id, "rc_skipped", "in_rc_english", alt_id, group_uname)
                            inc_stat("monitor_skipped_rc")
                            inc_alt_dm(alt_id, alt_name, "skipped_rc")
                            record_event(f"RC Skip {target_name} (@{group_uname})")
                            await sleep_monitor(random.uniform(1.5, 3.0))
                            continue

                        # 7. Human-like pause & typing indicator before sending DM
                        await sleep_monitor(random.uniform(3.0, 6.0))
                        if not data["monitor_running"] or ub not in active_userbots:
                            break

                        try:
                            await ub.send_chat_action(target_id, enums.ChatAction.TYPING)
                            await sleep_monitor(random.uniform(2.5, 4.5))
                        except FATAL_ACCOUNT_ERRORS as e:
                            raise e
                        except (PeerFlood, FloodWait) + PERMANENT_ERRORS as e:
                            raise e
                        except Exception:
                            pass

                        # 8. Send ALL configured messages from Set Message in order
                        sent_count_for_user = 0
                        for m_idx, pm in enumerate(prepared, start=1):
                            if not data["monitor_running"] or ub not in active_userbots:
                                break
                            delivered = False
                            for attempt in range(1, 3):
                                try:
                                    await send_single_msg(ub, target_id, pm["text"], pm["photo_path"])
                                    sent_count_for_user += 1
                                    delivered = True
                                    break
                                except FATAL_ACCOUNT_ERRORS + (PeerFlood, FloodWait) + PERMANENT_ERRORS:
                                    raise
                                except (asyncio.TimeoutError, OSError, ConnectionError, RPCError):
                                    if attempt < 2:
                                        await sleep_monitor(2.5)
                                        continue
                                    raise
                            if delivered and m_idx < len(prepared):
                                await sleep_monitor(random.uniform(0.8, 1.4))

                        if sent_count_for_user == len(prepared):
                            mark_monitor_user(target_id, "dm_sent", "ok", alt_id, group_uname)
                            inc_stat("monitor_dm_sent")
                            inc_alt_dm(alt_id, alt_name, "sent")
                            record_event(f"DM Sent {target_name} via {alt_name} (@{group_uname})")
                            # 1 to 2 minute human-like cooldown between DMs
                            await sleep_monitor(random.uniform(DM_MIN_DELAY, DM_MAX_DELAY))

                    except FATAL_ACCOUNT_ERRORS as e:
                        await handle_dead_alt(ub, type(e).__name__)
                        return

                    except PeerFlood:
                        inc_stat("monitor_dm_failed")
                        inc_alt_dm(alt_id, alt_name, "failed")
                        peer_flood_until = time.monotonic() + 1800  # 30-min cooldown
                        hit_peer_flood = True
                        record_event(f"PeerFlood 30m cooldown on {alt_name}")
                        await send_alert(
                            f"<b>PeerFlood Cooldown (30m):</b> <b>{html.escape(alt_name)}</b> "
                            "hit Telegram DM limit. Temporarily paused (not deleted)."
                        )
                        break

                    except FloodWait as e:
                        inc_stat("floodwaits")
                        wait_sec = e.value
                        record_event(f"Monitor FloodWait {wait_sec}s on {alt_name}")
                        if wait_sec > 300:
                            peer_flood_until = time.monotonic() + min(wait_sec + 5, 3600)
                            hit_peer_flood = True
                            await send_alert(
                                f"<b>Long FloodWait ({wait_sec}s):</b> <b>{html.escape(alt_name)}</b> paused."
                            )
                            break
                        await sleep_monitor(wait_sec + 2)

                    except PERMANENT_ERRORS as e:
                        err_name = type(e).__name__
                        mark_monitor_user(target_id, "failed_perm", err_name, alt_id, group_uname)
                        inc_stat("monitor_dm_failed")
                        inc_alt_dm(alt_id, alt_name, "failed")
                        record_event(f"DM PermFail {target_name}: {err_name}")

                    except Exception as e:
                        err_name = type(e).__name__
                        prev_cnt = monitor_temp_fails.get(target_id, (0, 0))[0] + 1
                        if prev_cnt >= 3:
                            mark_monitor_user(target_id, "failed_max", err_name, alt_id, group_uname)
                        else:
                            monitor_temp_fails[target_id] = (prev_cnt, time.monotonic() + 300)
                        inc_stat("monitor_dm_failed")
                        inc_alt_dm(alt_id, alt_name, "failed")
                        record_event(f"DM TempErr {target_name}: {err_name}")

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


async def start_monitor_workers(silent: bool = False):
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

    if started_names and not silent:
        record_event(f"Monitor started ({len(started_names)} alt(s))")
        await send_alert(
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
    record_event("Monitor stopped by Admin")
    await send_alert("<b>GROUP MONITOR STOPPED</b> by Admin.")


# --- SINGLE-ACCOUNT PER-MESSAGE RETRY DM ENGINE ---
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

                if pm["id"] in sent_ids:
                    msgs_skipped_total += 1
                    continue

                if not pm["text"] and not (pm["photo_path"] and os.path.exists(pm["photo_path"])):
                    sent_ids.append(pm["id"])
                    continue

                for attempt in range(1, 4):
                    if job_state["stop"]:
                        stop_all = True
                        break
                    try:
                        await send_single_msg(ub, username, pm["text"], pm["photo_path"])
                        sent_ids.append(pm["id"])
                        msgs_sent_total += 1
                        inc_stat("manual_dm_msgs_sent")
                        dirty_since_save += 1
                        break

                    except FATAL_ACCOUNT_ERRORS as e:
                        err_name = type(e).__name__
                        reason = f"{err_name} (Alt Removed) at Msg #{msg_idx}"
                        data["pending_job"]["last_errors"][username] = reason
                        limited_reason = f"Alt banned/dead ({err_name}) — auto-removed"
                        retry_sample.append(f"@{username} ({reason})")
                        await handle_dead_alt(ub, err_name)
                        stop_all = True
                        break

                    except FloodWait as e:
                        wait_sec = e.value
                        inc_stat("floodwaits")
                        if wait_sec <= 120 and attempt < 3:
                            await update_progress(force=True, extra_line=f"FloodWait {wait_sec}s on @{username}, waiting & retrying Msg #{msg_idx}...")
                            await sleep_with_stop(wait_sec + 1, job_state)
                            continue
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
                        inc_stat("manual_dm_failed")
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
                completed += 1
                inc_stat("manual_dm_users")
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
    sk = session_key(session_string)
    existing = find_userbot_by_key(sk)
    if existing:
        return existing

    ub = Client(
        name=f"dm_ub_{sk}",
        api_id=API_ID,
        api_hash=API_HASH,
        session_string=session_string,
        in_memory=True
    )
    ub._session_str = session_string
    ub._sess_key = sk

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


# --- MAIN RUNNER ---
async def main():
    print("Starting DM Bot...")
    asyncio.create_task(alert_worker())
    await dm_bot.start()

    me = await dm_bot.get_me()
    print(f"DM Bot Started: @{me.username}")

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
            record_event(f"Startup removed dead alt ({type(e).__name__})")
            await send_alert(
                f"<b>ALT AUTO-REMOVED ON STARTUP</b>\n"
                f"<b>Reason:</b> <code>{type(e).__name__}</code>"
            )
        except Exception as e:
            print(f"Session start error: {e}")

    if data.get("monitor_running") and active_userbots and data.get("monitor_groups"):
        await start_monitor_workers()

    print("DM Bot is running smoothly...")
    await idle()
    await dm_bot.stop()


if __name__ == "__main__":
    threading.Thread(target=start_health_server, daemon=True).start()
    loop.run_until_complete(main())
