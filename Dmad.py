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

# Default Log Channel ID (Bot se bhi change kar sakte ho)
LOG_CHANNEL_ID = -1005905159782

# RC English exclusion group link (auto-joined by Monitor Alt)
RC_GROUP_LINK = "https://t.me/+2PY5iAWv_lBhZGQ8"

# Default random wait per alt between auto DMs (3 to 6 minutes — bot se change ho jayega)
DEFAULT_DM_MIN_DELAY = 180.0
DEFAULT_DM_MAX_DELAY = 360.0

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
dm_recipients_col = db["dm_recipients"]
dm_funnel_col = db["dm_funnel"]


def new_daily_stats():
    return {
        "date": today_ist(),
        "manual_dm_users": 0,
        "manual_dm_msgs_sent": 0,
        "manual_dm_failed": 0,
        "auto_replies": 0,
        "floodwaits": 0,
        "monitor_checked": 0,
        "monitor_queued": 0,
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
    "alert_message": None,  # {"id": "alert_...", "text": "...", "photo": None}
    "auto_reply": "Thank you for messaging! We will get back to you shortly.",
    "pending_job": {
        "order": [],
        "targets": {},
        "last_errors": {}
    },
    "monitor_groups": [],
    "monitor_watcher_key": None,     # Special Alt ONLY for monitoring
    "monitor_selected_keys": [],     # Sender Alts for 1-by-1 Auto DM
    "paused_limited_keys": [],       # Alts auto-stopped due to PeerFlood limit
    "monitor_running": False,
    "dm_min_delay": DEFAULT_DM_MIN_DELAY,
    "dm_max_delay": DEFAULT_DM_MAX_DELAY,
    "log_channel_id": LOG_CHANNEL_ID,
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

    for m in doc["messages"]:
        if not m.get("id"):
            m["id"] = uuid.uuid4().hex[:8]
            changed = True

    if isinstance(doc.get("alert_message"), dict) and not doc["alert_message"].get("id"):
        doc["alert_message"]["id"] = "alert_" + uuid.uuid4().hex[:6]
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
    try:
        asyncio.get_running_loop()
        asyncio.create_task(flush_data_now())
    except RuntimeError:
        _save_sync(copy.deepcopy(data))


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


def _record_dm_recipient_sync(alt_id: int, alt_name: str, user_id: int = None, username: str = "", source: str = "auto"):
    try:
        clean_uname = (username or "").lstrip("@").strip().lower()
        if user_id:
            doc_filter = {"alt_id": int(alt_id), "user_id": int(user_id)}
        elif clean_uname:
            doc_filter = {"alt_id": int(alt_id), "username": clean_uname}
        else:
            return

        payload = {
            "alt_id": int(alt_id),
            "alt_name": alt_name or "Alt",
            "source": source,
            "updated_at": datetime.now(IST).isoformat()
        }
        if user_id:
            payload["user_id"] = int(user_id)
        if clean_uname:
            payload["username"] = clean_uname

        dm_recipients_col.update_one(doc_filter, {"$set": payload}, upsert=True)
    except Exception as e:
        print(f"DM recipient record error: {e}")


def record_dm_recipient(alt_id: int, alt_name: str, user_id: int = None, username: str = "", source: str = "auto"):
    asyncio.create_task(
        asyncio.to_thread(_record_dm_recipient_sync, alt_id, alt_name, user_id, username, source)
    )


def get_dm_recipient_count_for_alts(alt_ids: list) -> int:
    if not alt_ids:
        return 0
    try:
        docs = list(dm_recipients_col.find({"alt_id": {"$in": [int(x) for x in alt_ids]}}, {"user_id": 1, "username": 1}))
        unique_targets = set()
        for d in docs:
            t = d.get("user_id") or d.get("username")
            if t:
                unique_targets.add(str(t).lower())
        return len(unique_targets)
    except Exception:
        return 0


def load_monitor_seen_cache():
    cache = set()
    try:
        for doc in monitor_users_col.find(
            {"status": {"$in": ["queued", "dm_sent", "rc_skipped", "admin_skipped", "failed_perm", "failed_max"]}},
            {"_id": 1}
        ):
            cache.add(int(doc["_id"]))
    except Exception as e:
        print(f"Monitor cache load error: {e}")
    return cache


def get_queued_count() -> int:
    try:
        return monitor_users_col.count_documents({"status": "queued"})
    except Exception:
        return 0


def _mark_monitor_user_sync(
    user_id: int,
    status: str,
    reason: str,
    alt_id: int,
    group: str,
    username: str = "",
    first_name: str = "",
    sent_msg_ids: list = None,
    requeue_delay: float = 0.0
):
    try:
        update_fields = {
            "status": status,
            "reason": reason,
            "alt_id": alt_id,
            "group": group,
            "updated_at": datetime.now(IST).isoformat()
        }
        if username:
            update_fields["username"] = username
        if first_name:
            update_fields["first_name"] = first_name
        if sent_msg_ids is not None:
            update_fields["sent_msg_ids"] = list(sent_msg_ids)
        if status == "queued":
            update_fields["queued_at"] = time.time() + max(0.0, requeue_delay)

        monitor_users_col.update_one(
            {"_id": int(user_id)},
            {"$set": update_fields},
            upsert=True
        )
    except Exception as e:
        print(f"Monitor DB mark error: {e}")


def _fetch_next_queued_user_sync():
    try:
        now_ts = time.time()
        return monitor_users_col.find_one(
            {"status": "queued", "queued_at": {"$lte": now_ts}},
            sort=[("queued_at", 1)]
        )
    except Exception as e:
        print(f"Queue fetch error: {e}")
        return None


check_daily_reset()

user_states = {}
login_temp = {}
pending_new_targets = {}     # {admin_id: ["user1", "user2", ...]}
running_jobs = {}            # {admin_id: {"stop": False, "task": asyncio.Task}}
alert_running_jobs = {}      # {admin_id: {"stop": False, "task": asyncio.Task}}
alert_selected_keys = {}     # {admin_id: set(sess_key)}
last_otp_cache = {}          # {alt_id: {"name": str, "phone": str, "text": str, "time": str}}
active_userbots = []

monitor_seen_cache = load_monitor_seen_cache()
monitor_temp_fails = {}      # {user_id: (count, next_retry_monotonic)}
alt_cooldowns = {}           # {sess_key: cooldown_until_monotonic}
group_admin_cache = {}       # {group_uname_lower: (set_of_admin_ids, fetched_at_monotonic)}
warned_admin_skip_groups = set()
dead_alt_lock = asyncio.Lock()

watcher_task = None
sender_task = None
monitor_no_msg_warned = False
recent_events = deque(maxlen=10)
alert_queue = asyncio.Queue()

# --- MAIN BOT INITIALIZE ---
dm_bot = Client("dm_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)


# --- DIRECT BOT API HELPER (Colored Inline Buttons + Log Channel) ---
def _bot_api_sync(method: str, payload: dict):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"ok": False, "description": e.read().decode("utf-8", errors="ignore")}
    except Exception as e:
        return {"ok": False, "description": f"{type(e).__name__}: {e}"}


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


async def notify_owners(text: str, keyboard: list = None):
    """Sends a direct message (with optional buttons) to all OWNER_IDS."""
    for oid in OWNER_IDS:
        try:
            await send_ui(oid, text, keyboard)
            await asyncio.sleep(0.2)
        except Exception as e:
            print(f"Owner notify error ({oid}): {e}")


def record_event(line: str, push_log: bool = True):
    """Records recent action and forwards it to Log Channel if configured."""
    ts = datetime.now(IST).strftime("%H:%M:%S")
    formatted = f"[{ts}] {line}"
    recent_events.append(formatted)
    if push_log and data.get("log_channel_id"):
        try:
            alert_queue.put_nowait(f"<b>LOG</b> <code>{html.escape(formatted)}</code>")
        except Exception:
            pass


async def send_alert(text: str):
    """Queues important alerts for Log Channel (if set) or OWNER_IDS."""
    await alert_queue.put(text)


async def alert_worker():
    while True:
        text = await alert_queue.get()
        try:
            log_cid = data.get("log_channel_id")
            targets = [log_cid] if log_cid else list(OWNER_IDS)
            for chat_id in targets:
                res = await bot_api("sendMessage", {
                    "chat_id": chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True
                })
                if not res.get("ok"):
                    print(f"Alert/Log Error ({chat_id}): {res.get('description')}")
                await asyncio.sleep(0.35)
        except Exception as e:
            print(f"Alert Worker Error: {e}")
        finally:
            alert_queue.task_done()


async def funnel_followup_worker():
    """
    1) Jin users ne 'hy' ka reply diya -> 5-10 min baad sabhi Set Messages bhejega.
    2) Jin users ne 24 hrs+ tak reply nahi diya -> '??' bhejega aur Admin ko update karega.
    """
    while True:
        try:
            now_ts = time.time()

            # --- A. SEND SET MESSAGES (5-10 MIN AFTER REPLY) ---
            due_replies = await asyncio.to_thread(
                lambda: list(dm_funnel_col.find({
                    "stage": "reply_received",
                    "send_main_at": {"$lte": now_ts}
                }).limit(15))
            )

            for doc in due_replies:
                ub = find_userbot_by_key(doc.get("alt_key"))
                if not ub or ub not in active_userbots:
                    continue
                if not data["messages"]:
                    continue

                target = doc.get("username") or doc["user_id"]
                alt_id = ub.me.id if ub.me else doc["alt_id"]
                alt_name = (ub.me.first_name or "Alt") if ub.me else doc.get("alt_name", "Alt")
                is_prem = bool(getattr(ub.me, "is_premium", False))

                msg_snapshot = copy.deepcopy(data["messages"])
                prepared = []
                for m in msg_snapshot:
                    p_path = await ensure_photo(m) if m.get("photo") else None
                    txt = format_text(m.get("text") or "", is_prem)
                    if txt or (p_path and os.path.exists(p_path)):
                        prepared.append({"text": txt, "photo_path": p_path})

                if not prepared:
                    continue

                try:
                    try:
                        await ub.send_chat_action(target, enums.ChatAction.TYPING)
                        await asyncio.sleep(random.uniform(1.5, 2.5))
                    except Exception:
                        pass

                    for idx, pm in enumerate(prepared, start=1):
                        await send_single_msg(ub, target, pm["text"], pm["photo_path"])
                        if idx < len(prepared):
                            await asyncio.sleep(random.uniform(1.0, 2.0))

                    await asyncio.to_thread(
                        lambda d_id=doc["_id"]: dm_funnel_col.update_one(
                            {"_id": d_id},
                            {"$set": {"stage": "main_sent", "main_sent_at": time.time()}}
                        )
                    )
                    record_dm_recipient(
                        alt_id, alt_name,
                        user_id=doc["user_id"],
                        username=doc.get("username", ""),
                        source="auto"
                    )
                    record_event(f"Main msgs ({len(prepared)}) sent to @{target} via {alt_name}")

                except UserIsBlocked:
                    await delete_chat_both_sides(ub, target)
                    await asyncio.to_thread(
                        lambda d_id=doc["_id"]: dm_funnel_col.update_one(
                            {"_id": d_id}, {"$set": {"stage": "blocked"}}
                        )
                    )
                except FATAL_ACCOUNT_ERRORS as e:
                    await handle_dead_alt(ub, type(e).__name__)
                except FloodWait as e:
                    inc_stat("floodwaits")
                    await asyncio.sleep(min(e.value + 2, 120))
                except Exception as e:
                    record_event(f"Main msg err @{target}: {type(e).__name__}")

                await asyncio.sleep(random.uniform(2.0, 4.0))

            # --- B. 24 HOURS+ NO REPLY -> SEND "??" & NOTIFY ADMIN ---
            cutoff_24h = now_ts - 86400  # 24 hours in seconds
            no_reply_docs = await asyncio.to_thread(
                lambda: list(dm_funnel_col.find({
                    "stage": "hy_sent",
                    "hy_sent_at": {"$lte": cutoff_24h}
                }).limit(25))
            )

            nudged_list = []
            for doc in no_reply_docs:
                ub = find_userbot_by_key(doc.get("alt_key"))
                if not ub or ub not in active_userbots:
                    continue

                target = doc.get("username") or doc["user_id"]
                alt_name = (ub.me.first_name or "Alt") if ub.me else doc.get("alt_name", "Alt")

                try:
                    await send_single_msg(ub, target, "??", None)
                    await asyncio.to_thread(
                        lambda d_id=doc["_id"]: dm_funnel_col.update_one(
                            {"_id": d_id},
                            {"$set": {"stage": "nudge_sent", "nudge_sent_at": time.time()}}
                        )
                    )
                    nudged_list.append(f"@{target} ({alt_name})")
                    record_event(f"24h No-Reply -> Sent '??' to @{target} via {alt_name}")

                except UserIsBlocked:
                    await delete_chat_both_sides(ub, target)
                    await asyncio.to_thread(
                        lambda d_id=doc["_id"]: dm_funnel_col.update_one(
                            {"_id": d_id}, {"$set": {"stage": "blocked"}}
                        )
                    )
                except FATAL_ACCOUNT_ERRORS as e:
                    await handle_dead_alt(ub, type(e).__name__)
                except FloodWait as e:
                    inc_stat("floodwaits")
                    await asyncio.sleep(min(e.value + 2, 120))
                    break
                except Exception as e:
                    record_event(f"Nudge err @{target}: {type(e).__name__}")

                await asyncio.sleep(random.uniform(2.5, 5.0))

            # Admin / Owners ko update bhejo
            if nudged_list:
                preview = "\n".join(f"• {html.escape(x)}" for x in nudged_list[:15])
                more = f"\n...and {len(nudged_list) - 15} more" if len(nudged_list) > 15 else ""
                await notify_owners(
                    f"<b>24H NO-REPLY AUTO FOLLOW-UP ('??')</b>\n\n"
                    f"<b>Total Users Nudged:</b> <code>{len(nudged_list)}</code>\n"
                    f"{preview}{more}"
                )

        except Exception as e:
            print(f"Funnel Worker Error: {type(e).__name__}: {e}")

        await asyncio.sleep(30)


def mark_monitor_user(
    user_id: int,
    status: str,
    reason: str = "",
    alt_id: int = 0,
    group: str = "",
    username: str = "",
    first_name: str = "",
    sent_msg_ids: list = None,
    requeue_delay: float = 0.0
):
    if status in ("queued", "dm_sent", "rc_skipped", "admin_skipped", "failed_perm", "failed_max"):
        monitor_seen_cache.add(int(user_id))
        if status != "queued":
            monitor_temp_fails.pop(int(user_id), None)
    asyncio.create_task(
        asyncio.to_thread(
            _mark_monitor_user_sync,
            user_id, status, reason, alt_id, group, username, first_name, sent_msg_ids, requeue_delay
        )
    )


# --- DELETE CHAT BOTH SIDES (BLOCKED / LONG_AGO) ---
async def delete_chat_both_sides(ub: Client, target):
    try:
        peer = await ub.resolve_peer(target)
        await ub.invoke(
            raw.functions.messages.DeleteHistory(
                peer=peer,
                max_id=0,
                just_clear=False,
                revoke=True
            )
        )
        return True
    except Exception as e:
        print(f"DeleteHistory error ({target}): {type(e).__name__}: {e}")
        return False


async def is_target_long_ago(ub: Client, target) -> bool:
    try:
        u = await asyncio.wait_for(ub.get_users(target), timeout=30)
        if u and getattr(u, "status", None) == enums.UserStatus.LONG_AGO:
            return True
    except Exception:
        pass
    return False


# --- @SPAMBOT AUTO REMOVE LIMIT ---
async def run_spambot_remove_limit(ub: Client) -> str:
    try:
        await ub.send_message("SpamBot", "/start")
        await asyncio.sleep(3.0)

        last_msg = None
        async for m in ub.get_chat_history("SpamBot", limit=5):
            if m.from_user and (m.from_user.username or "").lower() == "spambot":
                last_msg = m
                break

        if not last_msg:
            return "SpamBot ne reply nahi diya. Thodi der baad try karo."

        # Check reply keyboard and click/send the LAST button
        last_btn_text = None
        rm = getattr(last_msg, "reply_markup", None)
        if rm and getattr(rm, "keyboard", None):
            flat_buttons = []
            for row in rm.keyboard:
                for b in row:
                    txt = b.text if hasattr(b, "text") else str(b)
                    if txt:
                        flat_buttons.append(txt)
            if flat_buttons:
                last_btn_text = flat_buttons[-1]

        if not last_btn_text:
            return f"SpamBot Reply (No keyboard button):\n{(last_msg.text or '')[:300]}"

        await ub.send_message("SpamBot", last_btn_text)
        await asyncio.sleep(3.0)

        reply_after = None
        async for m in ub.get_chat_history("SpamBot", limit=5):
            if m.from_user and (m.from_user.username or "").lower() == "spambot":
                reply_after = m
                break

        reply_txt = (reply_after.text if reply_after and reply_after.text else "Done.")[:400]
        return f"Clicked: {last_btn_text}\n\nSpamBot Reply:\n{reply_txt}"
    except Exception as e:
        return f"SpamBot Error: {type(e).__name__}: {e}"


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


def find_userbot_by_key(sk: str):
    if not sk:
        return None
    for ub in active_userbots:
        if getattr(ub, "_sess_key", "") == sk:
            return ub
    return None


def get_valid_watcher_key() -> str | None:
    wk = data.get("monitor_watcher_key")
    if wk and find_userbot_by_key(wk):
        return wk
    if wk is not None:
        data["monitor_watcher_key"] = None
        save_data_bg()
    return None


def get_valid_selected_keys() -> list:
    active_map = {getattr(ub, "_sess_key", None): ub for ub in active_userbots if getattr(ub, "_sess_key", None)}
    wk = get_valid_watcher_key()
    paused = set(data.get("paused_limited_keys") or [])
    seen = set()
    valid = []
    for k in data.get("monitor_selected_keys", []):
        if k in active_map and k != wk and k not in paused and k not in seen:
            seen.add(k)
            valid.append(k)
    return valid


def delay_label() -> str:
    mn = round(float(data.get("dm_min_delay", DEFAULT_DM_MIN_DELAY)) / 60, 1)
    mx = round(float(data.get("dm_max_delay", DEFAULT_DM_MAX_DELAY)) / 60, 1)
    return f"{mn}-{mx} min/alt"


def dashboard_text():
    check_daily_reset()
    s = data["daily_stats"]
    mon_status = "RUNNING" if data["monitor_running"] else "STOPPED"
    log_cid = data.get("log_channel_id")
    log_str = f"<code>{log_cid}</code>" if log_cid else "<code>OFF (Owner DM)</code>"
    paused_cnt = len(data.get("paused_limited_keys") or [])
    return (
        "<b>DM BOT CONTROL PANEL</b>\n\n"
        f"<b>Logged-in Accounts:</b> <code>{len(active_userbots)}</code> | <b>Limited/Paused:</b> <code>{paused_cnt}</code>\n"
        f"<b>Saved Messages:</b> <code>{len(data['messages'])}</code>\n"
        f"<b>Pending Manual Users:</b> <code>{pending_count()}</code>\n"
        f"<b>Monitor Groups:</b> <code>{len(data['monitor_groups'])}</code> | "
        f"<b>Queued in DB:</b> <code>{get_queued_count()}</code>\n"
        f"<b>Today Auto DMs:</b> <code>{s['monitor_dm_sent']}</code> | "
        f"<b>RC Skip:</b> <code>{s['monitor_skipped_rc']}</code> | "
        f"<b>Admin Skip:</b> <code>{s.get('monitor_skipped_admin', 0)}</code>\n"
        f"<b>DM Delay:</b> <code>{delay_label()}</code> | <b>Log Channel:</b> {log_str}\n"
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
        btn("Alert", callback_data="alert_menu", style="danger"),
        btn("Auto Reply", callback_data="set_autoreply")
    ])
    rows.append([
        btn("Log Channel", callback_data="set_log_channel", style="primary"),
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


# --- ALERT BROADCAST MENU & KEYBOARDS ---
def alert_menu_text(uid: int):
    selected = alert_selected_keys.setdefault(uid, set())
    valid_keys = {getattr(ub, "_sess_key", "") for ub in active_userbots}
    selected.intersection_update(valid_keys)

    selected_alt_ids = []
    for sk in selected:
        ub = find_userbot_by_key(sk)
        if ub and ub.me and ub.me.id:
            selected_alt_ids.append(int(ub.me.id))

    matched_users = get_dm_recipient_count_for_alts(selected_alt_ids)
    has_alert_msg = "SET" if data.get("alert_message") else "NOT SET"

    return (
        "<b>ALERT BROADCAST (JOIN MESSAGE)</b>\n\n"
        f"<b>Selected Alts:</b> <code>{len(selected_alt_ids)}</code>\n"
        f"<b>DM'd Users Found (Selected Alts):</b> <code>{matched_users}</code>\n"
        f"<b>Alert Join Message:</b> <code>{has_alert_msg}</code>\n\n"
        "1) Neeche se wo Alt accounts select karo jinke DM kiye hue users ko alert bhejna hai.\n"
        "2) <b>Set Alert Msg</b> se join message set karo.\n"
        "3) <b>Send Alert</b> dabao — unhi selected alts se DM'd users ko join alert jayega:"
    )


def alert_menu_kb(uid: int):
    selected = alert_selected_keys.setdefault(uid, set())
    rows = []
    for ub in active_userbots:
        sk = getattr(ub, "_sess_key", "")
        name = (ub.me.first_name or "Alt") if ub.me else "Alt"
        prem = " [P]" if getattr(ub.me, "is_premium", False) else ""
        if sk in selected:
            rows.append([btn(f"[SELECTED] {name}{prem}", callback_data=f"al_toggle:{sk}", style="success")])
        else:
            rows.append([btn(f"[OFF] {name}{prem}", callback_data=f"al_toggle:{sk}")])

    if active_userbots:
        rows.append([
            btn("Select All", callback_data="al_select_all", style="primary"),
            btn("Clear Selection", callback_data="al_clear")
        ])

    rows.append([
        btn("Set Alert Msg", callback_data="al_set_msg", style="primary"),
        btn("Preview Alert", callback_data="al_preview")
    ])
    rows.append([btn("Send Alert", callback_data="al_send", style="success")])
    rows.append([btn("Back", callback_data="back_main")])
    return rows


def stop_alert_kb(uid: int):
    return [[btn("Stop Alert", callback_data=f"stop_alert:{uid}", style="danger")]]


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
        "<b>Mode:</b> Public groups only (No-join scan by Special Monitor Alt)\n"
        f"<b>RC English Exclusion ID:</b> {rc_status}\n"
        f"<b>DM Cooldown:</b> <code>{delay_label()}</code>\n"
        f"<b>Monitored Groups ({len(groups)}):</b>\n{g_block}\n\n"
        "<i>Monitor Alt kisi ko DM nahi bhejega — sirf check karke valid users ko DB me queue karega.</i>"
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
    wk = get_valid_watcher_key()
    w_ub = find_userbot_by_key(wk) if wk else None
    w_name = html.escape(w_ub.me.first_name or "Alt") if (w_ub and w_ub.me) else "<i>Not Set</i>"

    selected = get_valid_selected_keys()
    paused_cnt = len(data.get("paused_limited_keys") or [])
    status = "RUNNING" if data["monitor_running"] else "STOPPED"
    w_alive = "ON" if (watcher_task and not watcher_task.done()) else "OFF"
    s_alive = "ON" if (sender_task and not sender_task.done()) else "OFF"

    return (
        "<b>AUTO MESSAGE (MONITOR + PER-ALT TIMER)</b>\n\n"
        f"<b>Status:</b> <code>{status}</code> (Watcher: <code>{w_alive}</code> | Sender: <code>{s_alive}</code>)\n"
        f"<b>Monitor Alt (No DM):</b> <b>{w_name}</b>\n"
        f"<b>Active Sender Alts:</b> <code>{len(selected)}</code> | <b>Limited/Paused:</b> <code>{paused_cnt}</code>\n"
        f"<b>Queued Users in DB:</b> <code>{get_queued_count()}</code>\n"
        f"<b>Monitor Groups:</b> <code>{len(data['monitor_groups'])}</code> | <b>Messages:</b> <code>{len(data['messages'])}</code>\n"
        f"<b>Per-Alt Wait Time:</b> <code>{delay_label()}</code>\n\n"
        "1) Pehle <b>Set Monitor Alt</b> se 1 special monitoring alt choose karo.\n"
        "2) Neeche se <b>Sender Alts</b> select karo:"
    )


def auto_msg_menu_kb():
    wk = get_valid_watcher_key()
    selected = set(data.get("monitor_selected_keys") or [])
    paused = set(data.get("paused_limited_keys") or [])
    rows = [
        [
            btn("Set Monitor Alt", callback_data="am_pick_watcher", style="primary"),
            btn(f"DM Delay ({delay_label()})", callback_data="am_set_delay", style="primary")
        ]
    ]

    for ub in active_userbots:
        sk = getattr(ub, "_sess_key", "")
        name = (ub.me.first_name or "Alt") if ub.me else "Alt"
        prem = " [P]" if getattr(ub.me, "is_premium", False) else ""
        if sk == wk:
            rows.append([btn(f"[MONITOR ONLY] {name}{prem}", callback_data="am_noop")])
        elif sk in paused:
            rows.append([btn(f"[LIMITED/PAUSED] {name}{prem}", callback_data=f"re_enable_alt:{sk}", style="danger")])
        elif sk in selected:
            rows.append([btn(f"[SENDER ON] {name}{prem}", callback_data=f"am_toggle:{sk}", style="success")])
        else:
            rows.append([btn(f"[OFF] {name}{prem}", callback_data=f"am_toggle:{sk}")])

    if active_userbots:
        rows.append([
            btn("Select All Senders", callback_data="am_select_all", style="primary"),
            btn("Clear Senders", callback_data="am_clear_sel")
        ])

    if data["monitor_running"]:
        rows.append([btn("Stop Auto Message", callback_data="am_stop", style="danger")])
    else:
        rows.append([btn("Start Auto Message", callback_data="am_start", style="success")])

    rows.append([
        btn("Monitor Report", callback_data="am_report", style="primary"),
        btn("Back", callback_data="back_main")
    ])
    return rows


def watcher_selector_kb():
    wk = get_valid_watcher_key()
    rows = []
    for ub in active_userbots:
        sk = getattr(ub, "_sess_key", "")
        name = (ub.me.first_name or "Alt") if ub.me else "Alt"
        prem = " [P]" if getattr(ub.me, "is_premium", False) else ""
        if sk == wk:
            rows.append([btn(f"[CURRENT MONITOR] {name}{prem}", callback_data=f"am_set_watcher:{sk}", style="success")])
        else:
            rows.append([btn(f"{name}{prem}", callback_data=f"am_set_watcher:{sk}", style="primary")])
    rows.append([btn("Back", callback_data="auto_msg_menu")])
    return rows


def account_selector_kb(mode: str = "new"):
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
        alt_block = f"\n\n<b>Per-Alt Breakdown:</b>\n{alt_lines}"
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
        f"• Queued Today: <code>{s.get('monitor_queued', 0)}</code> | Currently in Queue: <code>{get_queued_count()}</code>\n"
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
        f"• Active Alts: <code>{len(active_userbots)}</code> | DM Delay: <code>{delay_label()}</code>\n"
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
        if sess_key and sess_key in data.get("paused_limited_keys", []):
            data["paused_limited_keys"].remove(sess_key)
        if sess_key and data.get("monitor_watcher_key") == sess_key:
            data["monitor_watcher_key"] = None

        try:
            await ub.stop()
        except Exception:
            pass

        inc_stat("alts_removed")
        save_data_bg()
        record_event(f"REMOVED ALT {alt_name} ({reason})", push_log=False)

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
            member = await asyncio.wait_for(ub.get_chat_member(saved_rc_id, ub.me.id), timeout=60)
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
        chat = await asyncio.wait_for(ub.join_chat(link), timeout=60)
        if chat and getattr(chat, "id", None):
            data["rc_group_id"] = chat.id
            save_data_bg()
            record_event(f"{ub.me.first_name or 'Alt'} joined RC English", push_log=False)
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
        err_detail = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
        await send_alert(
            f"<b>RC English Join Error:</b> {html.escape(ub.me.first_name or 'Alt')} — "
            f"<code>{html.escape(err_detail)}</code>"
        )

    if invite_hash:
        try:
            res = await asyncio.wait_for(
                ub.invoke(raw.functions.messages.CheckChatInvite(hash=invite_hash)),
                timeout=60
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
            print(f"CheckChatInvite error: {type(e).__name__}: {e}")

    try:
        chat = await asyncio.wait_for(ub.get_chat(link), timeout=60)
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
    common = await asyncio.wait_for(ub.get_common_chats(target_user_id), timeout=60)
    if any(c.id == rc_group_id for c in common):
        return True
    if len(common) >= 95:
        try:
            member = await asyncio.wait_for(ub.get_chat_member(rc_group_id, target_user_id), timeout=60)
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
    gkey = group_uname.lower()
    cached = group_admin_cache.get(gkey)
    now_mono = time.monotonic()
    if cached and (now_mono - cached[1] < ADMIN_CACHE_TTL):
        return cached[0]

    admin_ids = await asyncio.wait_for(_collect_group_admins(ub, group_uname), timeout=60)
    group_admin_cache[gkey] = (admin_ids, now_mono)
    return admin_ids


async def is_user_admin_live(ub: Client, group_uname: str, target_id: int) -> bool:
    try:
        member = await asyncio.wait_for(ub.get_chat_member(group_uname, target_id), timeout=60)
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


@dm_bot.on_message(filters.command("otp") & admin_only)
async def otp_cmd(client, message: Message):
    if not last_otp_cache:
        return await send_ui(
            message.chat.id,
            "<b>No OTP received yet.</b>\nJab bhi aap kisi alt ke number par login OTP mangoge, bot automatically yahan bhej dega.",
            back_kb("back_main")
        )
    lines = []
    for alt_id, info in last_otp_cache.items():
        lines.append(
            f"• <b>{html.escape(info['name'])}</b> (<code>{html.escape(info['phone'] or str(alt_id))}</code>) "
            f"[{info['time']}]:\n<code>{html.escape(info['text'][:200])}</code>"
        )
    await send_ui(message.chat.id, "<b>LAST RECEIVED OTPs</b>\n\n" + "\n\n".join(lines), back_kb("back_main"))


@dm_bot.on_message(filters.command("alts") & admin_only)
async def alts_cmd(client, message: Message):
    now_mono = time.monotonic()
    wk = get_valid_watcher_key() or data.get("monitor_watcher_key")
    selected_raw = list(data.get("monitor_selected_keys") or [])
    selected_set = set(selected_raw)
    paused_set = set(data.get("paused_limited_keys") or [])

    active_keys = set()
    active_lines = []
    for ub in active_userbots:
        sk = getattr(ub, "_sess_key", "") or "missing_key"
        active_keys.add(sk)
        me = getattr(ub, "me", None)
        name = html.escape((me.first_name if me else None) or "Alt")
        uid_alt = me.id if me else 0
        prem = " [P]" if getattr(me, "is_premium", False) else ""

        if sk == wk:
            role = "WATCHER"
        elif sk in paused_set:
            role = "LIMITED/PAUSED"
        elif sk in selected_set:
            role = "SENDER"
        else:
            role = "IDLE"

        ready_at = alt_cooldowns.get(sk, 0.0)
        rem = ready_at - now_mono
        cd_str = f"cd {rem:.1f}s" if rem > 0 else "ready"

        active_lines.append(
            f"• <b>{name}</b>{prem} (<code>{uid_alt}</code>)\n"
            f"  key: <code>{html.escape(sk)}</code> | role: <code>{role}</code> | {cd_str}"
        )

    text = (
        "<b>ACTIVE USERBOTS & KEYS</b>\n\n"
        f"<b>Watcher Key:</b> <code>{html.escape(wk or 'NONE')}</code>\n"
        f"<b>Active Instances ({len(active_lines)}):</b>\n"
        + ("\n".join(active_lines) if active_lines else "<i>No active userbots</i>")
    )
    await send_ui(message.chat.id, text, back_kb("back_main"))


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

    if action == "am_noop":
        return

    # --- REMOVE LIMIT VIA @SPAMBOT ---
    if action.startswith("rm_limit:"):
        sk = action.split(":", 1)[1]
        ub = find_userbot_by_key(sk)
        if not ub:
            return await edit_ui(chat_id, msg_id, "<b>Account active nahi hai (already removed/offline).</b>")

        alt_name = html.escape(ub.me.first_name or "Alt") if ub.me else "Alt"
        await edit_ui(
            chat_id, msg_id,
            f"<b>REMOVING LIMIT...</b>\n\n<b>Account:</b> {alt_name}\n"
            "Sending <code>/start</code> to <b>@SpamBot</b> and clicking last release button..."
        )
        result_txt = await run_spambot_remove_limit(ub)
        kb = [
            [btn("Start Alt Again", callback_data=f"re_enable_alt:{sk}", style="success")],
            [btn("Keep Paused", callback_data="back_main")]
        ]
        await edit_ui(
            chat_id, msg_id,
            f"<b>SPAMBOT ACTION DONE</b>\n\n"
            f"<b>Account:</b> {alt_name}\n"
            f"<code>{html.escape(result_txt)}</code>\n\n"
            "Ab aap chaho to <b>Start Alt Again</b> daba kar is alt ko wapas chalu kar sakte ho:",
            kb
        )
        return

    if action.startswith("re_enable_alt:"):
        sk = action.split(":", 1)[1]
        paused = data.setdefault("paused_limited_keys", [])
        if sk in paused:
            paused.remove(sk)
        alt_cooldowns.pop(sk, None)
        if sk not in data["monitor_selected_keys"] and sk != get_valid_watcher_key():
            data["monitor_selected_keys"].append(sk)
        save_data_bg()
        ub = find_userbot_by_key(sk)
        alt_name = html.escape(ub.me.first_name or "Alt") if (ub and ub.me) else sk
        record_event(f"Owner re-enabled alt {alt_name}", push_log=True)
        await edit_ui(
            chat_id, msg_id,
            f"<b>ALT RE-ENABLED!</b>\n\n<b>{alt_name}</b> ab wapas Auto DM bhejne ke liye active hai.",
            back_kb("auto_msg_menu")
        )
        return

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
            "for both manual DMs and Auto Message.",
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

    # --- ALERT BROADCAST HANDLERS ---
    elif action == "alert_menu":
        user_states.pop(uid, None)
        if uid in alert_running_jobs:
            return await edit_ui(
                chat_id, msg_id,
                "<b>An Alert broadcast is already running.</b>",
                stop_alert_kb(uid)
            )
        await edit_ui(chat_id, msg_id, alert_menu_text(uid), alert_menu_kb(uid))

    elif action.startswith("al_toggle:"):
        sk = action.split(":", 1)[1]
        sel = alert_selected_keys.setdefault(uid, set())
        if sk in sel:
            sel.remove(sk)
        elif find_userbot_by_key(sk):
            sel.add(sk)
        await edit_ui(chat_id, msg_id, alert_menu_text(uid), alert_menu_kb(uid))

    elif action == "al_select_all":
        alert_selected_keys[uid] = {
            getattr(ub, "_sess_key", "") for ub in active_userbots if getattr(ub, "_sess_key", "")
        }
        await edit_ui(chat_id, msg_id, alert_menu_text(uid), alert_menu_kb(uid))

    elif action == "al_clear":
        alert_selected_keys[uid] = set()
        await edit_ui(chat_id, msg_id, alert_menu_text(uid), alert_menu_kb(uid))

    elif action == "al_set_msg":
        user_states[uid] = "WAITING_ALERT_MSG"
        await edit_ui(
            chat_id, msg_id,
            "<b>SET ALERT JOIN MESSAGE</b>\n\n"
            "Send the Join / Alert message (Text or Photo with caption). "
            "Yeh message select kiye gaye alts ke sabhi DM'd users ko jayega:",
            back_kb("alert_menu")
        )

    elif action == "al_preview":
        am = data.get("alert_message")
        if not am:
            return await send_ui(chat_id, "<b>No Alert Message set yet.</b>", alert_menu_kb(uid))
        if am.get("photo"):
            await client.send_photo(
                chat_id, am["photo"], caption=am.get("text") or "",
                parse_mode=enums.ParseMode.HTML
            )
        elif am.get("text"):
            await client.send_message(
                chat_id, am["text"],
                parse_mode=enums.ParseMode.HTML,
                disable_web_page_preview=True
            )

    elif action.startswith("stop_alert:"):
        target_uid = int(action.split(":")[1])
        job = alert_running_jobs.get(target_uid)
        if job:
            job["stop"] = True
            await edit_ui(chat_id, msg_id, "<b>Stopping Alert broadcast...</b>")

    elif action == "al_send":
        if uid in alert_running_jobs:
            return await edit_ui(
                chat_id, msg_id,
                "<b>An Alert broadcast is already running.</b>",
                stop_alert_kb(uid)
            )
        selected = list(alert_selected_keys.get(uid, set()))
        if not selected:
            return await edit_ui(
                chat_id, msg_id,
                "<b>Kam se kam 1 Alt account select karo!</b>\n\n" + alert_menu_text(uid),
                alert_menu_kb(uid)
            )
        if not data.get("alert_message"):
            return await edit_ui(
                chat_id, msg_id,
                "<b>Pehle Set Alert Msg se join message set karo!</b>\n\n" + alert_menu_text(uid),
                alert_menu_kb(uid)
            )

        selected_alts = {}
        selected_alt_names = []
        for sk in selected:
            ub = find_userbot_by_key(sk)
            if ub and ub.me and ub.me.id:
                selected_alts[int(ub.me.id)] = ub
                selected_alt_names.append(ub.me.first_name or "Alt")

        if not selected_alts:
            return await edit_ui(chat_id, msg_id, "<b>Selected alts are not active.</b>", alert_menu_kb(uid))

        job_state = {"stop": False}
        alert_running_jobs[uid] = job_state
        await edit_ui(
            chat_id, msg_id,
            "<b>PREPARING ALERT BROADCAST...</b>\n\n"
            f"<b>Selected Alts:</b> {html.escape(', '.join(selected_alt_names))}\n"
            "Checking DM'd users in database...",
            stop_alert_kb(uid)
        )
        task = asyncio.create_task(
            execute_alert_broadcast(uid, chat_id, msg_id, selected_alts, selected_alt_names, job_state)
        )
        job_state["task"] = task

    elif action == "set_autoreply":
        user_states[uid] = "WAITING_AUTOREPLY"
        curr_ar = html.escape(data["auto_reply"]) if data["auto_reply"] else "OFF"
        await edit_ui(
            chat_id, msg_id,
            f"<b>AUTO REPLY</b>\n\n<b>Current:</b>\n<code>{curr_ar}</code>\n\n"
            "Send the new auto-reply text (or send <code>off</code> to disable):",
            back_kb("back_main")
        )

    elif action == "set_log_channel":
        user_states[uid] = "WAITING_LOG_CHANNEL"
        curr = f"<code>{data['log_channel_id']}</code>" if data.get("log_channel_id") else "<code>OFF</code>"
        await edit_ui(
            chat_id, msg_id,
            f"<b>LOG CHANNEL SETTINGS</b>\n\n<b>Current Log Channel:</b> {curr}\n\n"
            "Send the Log Channel ID (e.g. <code>-1001234567890</code>) or send <code>off</code> to disable.\n"
            "<i>Make sure this bot is an Admin in that channel.</i>",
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

    # --- AUTO MESSAGE (WATCHER + PER-ALT TIMER SENDER) ---
    elif action == "auto_msg_menu":
        user_states.pop(uid, None)
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_pick_watcher":
        if not active_userbots:
            return await edit_ui(chat_id, msg_id, "<b>No accounts logged in.</b>", main_menu_kb())
        await edit_ui(
            chat_id, msg_id,
            "<b>SELECT MONITOR ALT (NO DM)</b>\n\n"
            "Choose 1 special alt account. Yeh alt sirf groups monitor karega aur valid users ko DB me daalega (kisi ko msg nahi bhejega):",
            watcher_selector_kb()
        )

    elif action.startswith("am_set_watcher:"):
        sk = action.split(":", 1)[1]
        if find_userbot_by_key(sk):
            data["monitor_watcher_key"] = sk
            if sk in data["monitor_selected_keys"]:
                data["monitor_selected_keys"].remove(sk)
            save_data_bg()
            if data["monitor_running"]:
                await restart_watcher_only()
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_set_delay":
        user_states[uid] = "WAITING_DM_DELAY"
        await edit_ui(
            chat_id, msg_id,
            f"<b>SET PER-ALT DM WAIT TIME</b>\n\n<b>Current Delay:</b> <code>{delay_label()}</code>\n\n"
            "Send min and max wait time in <b>minutes</b> (e.g. <code>3 6</code> or <code>2 5</code>):",
            back_kb("auto_msg_menu")
        )

    elif action.startswith("am_toggle:"):
        sk = action.split(":", 1)[1]
        if sk == get_valid_watcher_key() or not find_userbot_by_key(sk):
            return await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

        if sk in data["monitor_selected_keys"]:
            data["monitor_selected_keys"].remove(sk)
        else:
            data["monitor_selected_keys"].append(sk)
        save_data_bg()
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_select_all":
        wk = get_valid_watcher_key()
        data["monitor_selected_keys"] = [
            getattr(ub, "_sess_key", "")
            for ub in active_userbots
            if getattr(ub, "_sess_key", "") and getattr(ub, "_sess_key", "") != wk
        ]
        save_data_bg()
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_clear_sel":
        data["monitor_selected_keys"] = []
        save_data_bg()
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_start":
        wk = get_valid_watcher_key()
        selected = get_valid_selected_keys()
        if not active_userbots:
            return await edit_ui(chat_id, msg_id, "<b>No accounts logged in.</b>\nPlease login first.", main_menu_kb())
        if not wk:
            return await edit_ui(
                chat_id, msg_id,
                "<b>Pehle 1 Monitor Alt select karo (Set Monitor Alt).</b>\n\n" + auto_msg_menu_text(),
                auto_msg_menu_kb()
            )
        if not selected:
            return await edit_ui(
                chat_id, msg_id,
                "<b>Kam se kam 1 Active Sender Alt select karo jo DM bhejega.</b>\n\n" + auto_msg_menu_text(),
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
        await start_monitor_system()
        await edit_ui(chat_id, msg_id, auto_msg_menu_text(), auto_msg_menu_kb())

    elif action == "am_stop":
        await stop_monitor_system()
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
@dm_bot.on_message(filters.private & admin_only & ~filters.command(["start", "addadmin", "removeadmin", "report", "alts", "otp"]))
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

    elif state == "WAITING_ALERT_MSG":
        old_alert = data.get("alert_message")
        if isinstance(old_alert, dict) and old_alert.get("photo"):
            remove_photo_file(old_alert["id"])

        msg_id = "alert_" + uuid.uuid4().hex[:6]
        msg_obj = {"id": msg_id, "text": None, "photo": None}

        if message.photo:
            msg_obj["photo"] = message.photo.file_id
            msg_obj["text"] = message.caption.html if message.caption else ""
            try:
                await message.download(file_name=photo_path_for(msg_id))
            except Exception as e:
                print(f"Alert photo download error: {e}")
        elif message.text:
            msg_obj["text"] = message.text.html
        else:
            return await send_ui(chat_id, "<b>Unsupported format.</b> Send text or photo.", back_kb("alert_menu"))

        data["alert_message"] = msg_obj
        save_data_bg()
        user_states.pop(uid, None)
        await send_ui(
            chat_id,
            f"<b>Alert Join Message Saved!</b>\n\n{alert_menu_text(uid)}",
            alert_menu_kb(uid)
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

    elif state == "WAITING_LOG_CHANNEL":
        if not message.text:
            return await send_ui(chat_id, "<b>Please send a Channel ID or 'off'.</b>", back_kb("back_main"))
        txt = message.text.strip().lower()
        if txt == "off":
            data["log_channel_id"] = None
            save_data_bg()
            user_states.pop(uid, None)
            return await send_ui(chat_id, "<b>Log Channel Disabled.</b> Alerts will go to Owners.", main_menu_kb())

        try:
            cid = int(message.text.strip())
        except ValueError:
            return await send_ui(
                chat_id,
                "<b>Invalid ID.</b> Send a numeric channel ID like <code>-1001234567890</code> or <code>off</code>:",
                back_kb("back_main")
            )

        test_res = await bot_api("sendMessage", {
            "chat_id": cid,
            "text": "<b>Log Channel Connected!</b> All bot actions will now be logged here.",
            "parse_mode": "HTML"
        })
        if not test_res.get("ok"):
            return await send_ui(
                chat_id,
                f"<b>Failed to send test message:</b> <code>{html.escape(str(test_res.get('description')))}</code>\n"
                "Make sure bot is Admin in that channel and try again:",
                back_kb("back_main")
            )

        data["log_channel_id"] = cid
        save_data_bg()
        user_states.pop(uid, None)
        await send_ui(chat_id, f"<b>Log Channel Set:</b> <code>{cid}</code>", main_menu_kb())

    elif state == "WAITING_DM_DELAY":
        if not message.text:
            return await send_ui(chat_id, "<b>Send two numbers in minutes (e.g. 3 6).</b>", back_kb("auto_msg_menu"))
        nums = re.findall(r"\d+(?:\.\d+)?", message.text)
        if len(nums) < 2:
            return await send_ui(
                chat_id,
                "<b>Invalid format.</b> Send min and max minutes like <code>2 5</code> or <code>3 6</code>:",
                back_kb("auto_msg_menu")
            )
        mn_min = float(nums[0])
        mx_min = float(nums[1])
        if mn_min <= 0 or mx_min < mn_min or mx_min > 120:
            return await send_ui(
                chat_id,
                "<b>Invalid range.</b> Min must be > 0 and Max >= Min (max 120 min). Try again:",
                back_kb("auto_msg_menu")
            )
        data["dm_min_delay"] = mn_min * 60.0
        data["dm_max_delay"] = mx_min * 60.0
        save_data_bg()
        user_states.pop(uid, None)
        record_event(f"Per-Alt DM Delay updated to {delay_label()}")
        await send_ui(chat_id, f"<b>DM Delay Updated:</b> <code>{delay_label()}</code>\n\n{auto_msg_menu_text()}", auto_msg_menu_kb())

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
            timeout=60
        )
    elif text:
        await asyncio.wait_for(
            ub.send_message(
                target, text,
                parse_mode=enums.ParseMode.HTML,
                disable_web_page_preview=True
            ),
            timeout=60
        )


# --- ALERT BROADCAST ENGINE (SENT VIA SELECTED ALTS TO THEIR DM'D USERS) ---
async def execute_alert_broadcast(
    uid: int,
    chat_id: int,
    msg_id: int,
    selected_alts: dict,  # {alt_id: ub}
    selected_alt_names: list,
    job_state: dict
):
    try:
        alt_ids = list(selected_alts.keys())
        docs = await asyncio.to_thread(
            lambda: list(dm_recipients_col.find({"alt_id": {"$in": alt_ids}}))
        )

        # Pair each unique target with the selected alt that DM'd them
        pairs = []
        seen = set()
        for d in docs:
            t = d.get("user_id") or d.get("username")
            aid = d.get("alt_id")
            if t and aid in selected_alts:
                key = str(t).lower()
                if key not in seen:
                    seen.add(key)
                    pairs.append((selected_alts[aid], t))

        if not pairs:
            return await edit_ui(
                chat_id, msg_id,
                "<b>ALERT BROADCAST</b>\n\n"
                f"<b>Selected Alts:</b> {html.escape(', '.join(selected_alt_names))}\n"
                "<b>Result:</b> Selected alts se abhi tak kisi ko DM nahi bheja gaya hai (0 recipients found).",
                main_menu_kb()
            )

        alert_msg = copy.deepcopy(data.get("alert_message") or {})
        photo_path = await ensure_photo(alert_msg) if alert_msg.get("photo") else None
        raw_text = alert_msg.get("text") or ""

        total = len(pairs)
        sent = 0
        failed = 0
        deleted_blocked = 0
        last_ui = time.monotonic()

        for idx, (ub, target) in enumerate(pairs, start=1):
            if job_state["stop"]:
                break
            if ub not in active_userbots:
                failed += 1
                continue

            is_prem = bool(getattr(ub.me, "is_premium", False))
            msg_text = format_text(raw_text, is_prem)

            # Check if user is LONG_AGO (blocked/deleted) -> delete both sides
            if await is_target_long_ago(ub, target):
                await delete_chat_both_sides(ub, target)
                deleted_blocked += 1
                failed += 1
                continue

            try:
                await send_single_msg(ub, target, msg_text, photo_path)
                sent += 1
            except UserIsBlocked:
                await delete_chat_both_sides(ub, target)
                deleted_blocked += 1
                failed += 1
            except FloodWait as e:
                inc_stat("floodwaits")
                await sleep_with_stop(min(e.value + 1, 60), job_state)
                failed += 1
            except PeerFlood:
                sk = getattr(ub, "_sess_key", "")
                alt_name = ub.me.first_name if ub.me else "Alt"
                if sk and sk not in data.setdefault("paused_limited_keys", []):
                    data["paused_limited_keys"].append(sk)
                    save_data_bg()
                await notify_owners(
                    f"<b>LIMIT REACHED (Alert Broadcast)</b>\n"
                    f"<b>Account:</b> {html.escape(alt_name)} (<code>{ub.me.id if ub.me else 0}</code>)\n"
                    f"<b>User:</b> <code>{html.escape(str(target))}</code>\n"
                    "Alt auto-paused.",
                    [[btn("Remove Limit", callback_data=f"rm_limit:{sk}", style="danger")]]
                )
                failed += 1
            except Exception:
                failed += 1

            now = time.monotonic()
            if now - last_ui >= 2.5 or idx == total:
                last_ui = now
                await edit_ui(
                    chat_id, msg_id,
                    "<b>SENDING ALERT BROADCAST...</b>\n\n"
                    f"<b>Selected Alts:</b> {html.escape(', '.join(selected_alt_names))}\n"
                    f"<b>Progress:</b> <code>{idx}/{total}</code>\n"
                    f"<b>Sent:</b> <code>{sent}</code> | <b>Failed:</b> <code>{failed}</code> | <b>Blocked/Deleted:</b> <code>{deleted_blocked}</code>",
                    stop_alert_kb(uid)
                )

            await sleep_with_stop(random.uniform(1.2, 2.2), job_state)

        status_title = "ALERT BROADCAST STOPPED" if job_state["stop"] else "ALERT BROADCAST COMPLETED"
        record_event(f"Alert sent to {sent}/{total} DM'd users (Deleted blocked: {deleted_blocked})")
        await edit_ui(
            chat_id, msg_id,
            f"<b>{status_title}</b>\n\n"
            f"<b>Selected Alts:</b> {html.escape(', '.join(selected_alt_names))}\n"
            f"<b>Total DM'd Users Checked:</b> <code>{total}</code>\n"
            f"<b>Alert Delivered:</b> <code>{sent}</code>\n"
            f"<b>Failed:</b> <code>{failed}</code>\n"
            f"<b>Blocked/Long-Ago Chats Deleted:</b> <code>{deleted_blocked}</code>",
            main_menu_kb()
        )
    finally:
        alert_running_jobs.pop(uid, None)


# --- 1. SPECIAL MONITOR ALT WORKER (NO DMs — ONLY CHECKS & QUEUES TO DB) ---
async def fetch_recent_group_messages(ub: Client, group_uname: str, limit: int = 25):
    msgs = []
    async for m in ub.get_chat_history(group_uname, limit=limit):
        msgs.append(m)
    return msgs


async def monitor_watcher_worker():
    last_msg_id = {}  # {group_uname_lower: int}

    while data["monitor_running"]:
        wk = get_valid_watcher_key()
        ub = find_userbot_by_key(wk) if wk else None
        if not ub:
            await send_alert("<b>Monitor Watcher Paused:</b> Monitor Alt is missing or removed. Please select a new Monitor Alt.")
            await sleep_monitor(30)
            continue

        alt_name = ub.me.first_name if ub.me and ub.me.first_name else "MonitorAlt"
        alt_id = ub.me.id if ub.me else 0

        try:
            rc_group_id = await resolve_rc_group_id(ub)
            if ub not in active_userbots:
                continue
            if not rc_group_id:
                await sleep_monitor(45)
                continue

            groups = list(data["monitor_groups"])
            if not groups:
                await sleep_monitor(15)
                continue

            own_ids = set(OWNER_IDS) | set(data["admins"])
            for other in list(active_userbots):
                if other.me and other.me.id:
                    own_ids.add(other.me.id)

            for group_uname in groups:
                if not data["monitor_running"] or ub not in active_userbots or get_valid_watcher_key() != wk:
                    break

                gkey = group_uname.lower()

                try:
                    admin_ids = await fetch_group_admins(ub, group_uname)
                except FATAL_ACCOUNT_ERRORS as e:
                    await handle_dead_alt(ub, type(e).__name__)
                    break
                except FloodWait as e:
                    inc_stat("floodwaits")
                    record_event(f"Watcher FloodWait {e.value}s admins @{group_uname}")
                    await sleep_monitor(min(e.value + 2, 180))
                    continue
                except PRIVATE_CHAT_ERRORS + (UsernameNotOccupied, UsernameInvalid) + CHAT_ADMIN_REQUIRED_ERRORS as e:
                    if gkey not in warned_admin_skip_groups:
                        warned_admin_skip_groups.add(gkey)
                        record_event(f"Admin list skip @{group_uname} ({type(e).__name__})")
                    continue
                except Exception as e:
                    record_event(f"Admin read err @{group_uname}: {type(e).__name__}")
                    await sleep_monitor(3)
                    continue

                try:
                    msgs = await asyncio.wait_for(
                        fetch_recent_group_messages(ub, group_uname, limit=25),
                        timeout=60
                    )
                except FATAL_ACCOUNT_ERRORS as e:
                    await handle_dead_alt(ub, type(e).__name__)
                    break
                except FloodWait as e:
                    inc_stat("floodwaits")
                    record_event(f"Watcher FloodWait {e.value}s reading @{group_uname}")
                    await sleep_monitor(min(e.value + 2, 180))
                    continue
                except PRIVATE_CHAT_ERRORS + (UsernameNotOccupied, UsernameInvalid) as e:
                    record_event(f"Skip @{group_uname} ({type(e).__name__})")
                    continue
                except Exception as e:
                    record_event(f"Read err @{group_uname}: {type(e).__name__}")
                    await sleep_monitor(3)
                    continue

                if not msgs:
                    await sleep_monitor(random.uniform(2.5, 4.5))
                    continue

                last_seen = last_msg_id.get(gkey, 0)
                max_id = max(m.id for m in msgs)
                last_msg_id[gkey] = max_id

                batch_seen = set()
                for m in msgs:
                    if not data["monitor_running"] or ub not in active_userbots:
                        break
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

                    if not sender.username:
                        continue

                    batch_seen.add(sender.id)
                    target_id = sender.id
                    target_uname = sender.username
                    target_name = sender.first_name or "User"

                    if target_id in admin_ids:
                        mark_monitor_user(target_id, "admin_skipped", "group_admin", alt_id, group_uname, target_uname, target_name)
                        inc_stat("monitor_skipped_admin")
                        inc_alt_dm(alt_id, alt_name, "skipped_admin")
                        record_event(f"Admin Skip @{target_uname} (@{group_uname})")
                        continue

                    await sleep_monitor(random.uniform(1.0, 2.5))
                    try:
                        is_adm = await is_user_admin_live(ub, group_uname, target_id)
                    except FATAL_ACCOUNT_ERRORS as e:
                        await handle_dead_alt(ub, type(e).__name__)
                        break
                    except FloodWait as e:
                        inc_stat("floodwaits")
                        record_event(f"Watcher FloodWait {e.value}s admin verify")
                        await sleep_monitor(min(e.value + 2, 180))
                        continue
                    except CHAT_ADMIN_REQUIRED_ERRORS:
                        is_adm = False
                    except Exception:
                        continue

                    if is_adm:
                        admin_ids.add(target_id)
                        mark_monitor_user(target_id, "admin_skipped", "group_admin", alt_id, group_uname, target_uname, target_name)
                        inc_stat("monitor_skipped_admin")
                        inc_alt_dm(alt_id, alt_name, "skipped_admin")
                        record_event(f"Admin Skip @{target_uname} (@{group_uname})")
                        continue

                    await sleep_monitor(random.uniform(1.5, 3.0))
                    try:
                        is_in_rc = await user_is_in_rc_group(ub, target_id, rc_group_id)
                    except FATAL_ACCOUNT_ERRORS as e:
                        await handle_dead_alt(ub, type(e).__name__)
                        break
                    except FloodWait as e:
                        inc_stat("floodwaits")
                        record_event(f"Watcher FloodWait {e.value}s RC check")
                        await sleep_monitor(min(e.value + 2, 180))
                        continue
                    except Exception:
                        continue

                    inc_stat("monitor_checked")

                    if is_in_rc:
                        mark_monitor_user(target_id, "rc_skipped", "in_rc_english", alt_id, group_uname, target_uname, target_name)
                        inc_stat("monitor_skipped_rc")
                        inc_alt_dm(alt_id, alt_name, "skipped_rc")
                        record_event(f"RC Skip @{target_uname} (@{group_uname})")
                        continue

                    mark_monitor_user(
                        target_id, "queued", "ready_for_dm", alt_id, group_uname,
                        target_uname, target_name, sent_msg_ids=[]
                    )
                    inc_stat("monitor_queued")
                    record_event(f"Queued @{target_uname} from @{group_uname}")

                await sleep_monitor(random.uniform(3.0, 5.0))

            await sleep_monitor(random.uniform(15.0, 25.0))

        except asyncio.CancelledError:
            break
        except FATAL_ACCOUNT_ERRORS as e:
            await handle_dead_alt(ub, type(e).__name__)
        except Exception as e:
            print(f"Watcher Error: {type(e).__name__}: {e}")
            await sleep_monitor(10)


# --- 2. PER-ALT TIMER SENDER WORKER ---
async def auto_dm_sender_worker():
    global monitor_no_msg_warned
    rr_index = 0

    while data["monitor_running"]:
        try:
            sender_keys = get_valid_selected_keys()
            if not sender_keys:
                await sleep_monitor(15)
                continue

            if not data["messages"]:
                if not monitor_no_msg_warned:
                    monitor_no_msg_warned = True
                    await send_alert("<b>Auto Sender Paused:</b> No text/photo saved in Set Message.")
                await sleep_monitor(20)
                continue

            now_mono = time.monotonic()
            chosen_ub = None
            chosen_sk = None
            earliest_ready = None

            for offset in range(len(sender_keys)):
                idx = (rr_index + offset) % len(sender_keys)
                sk = sender_keys[idx]
                ready_at = alt_cooldowns.get(sk, 0.0)
                ub = find_userbot_by_key(sk)
                if not ub or ub not in active_userbots:
                    continue
                if now_mono >= ready_at:
                    chosen_ub = ub
                    chosen_sk = sk
                    rr_index = (idx + 1) % len(sender_keys)
                    break
                if earliest_ready is None or ready_at < earliest_ready:
                    earliest_ready = ready_at

            if not chosen_ub:
                wait_rem = max(2.0, min((earliest_ready - now_mono) if earliest_ready else 10.0, 15.0))
                await sleep_monitor(wait_rem)
                continue

            doc = await asyncio.to_thread(_fetch_next_queued_user_sync)
            if not doc:
                await sleep_monitor(6)
                continue

            target_id = int(doc["_id"])
            target_uname = doc.get("username") or ""
            target_name = doc.get("first_name") or target_uname or str(target_id)
            group_uname = doc.get("group") or ""
            sent_msg_ids = list(doc.get("sent_msg_ids") or [])
            dm_target = target_uname if target_uname else target_id

            alt_name = chosen_ub.me.first_name if chosen_ub.me and chosen_ub.me.first_name else "SenderAlt"
            alt_id = chosen_ub.me.id if chosen_ub.me else 0
            is_prem = bool(getattr(chosen_ub.me, "is_premium", False))

            # If user is LONG_AGO (blocked/deleted), delete both sides and skip
            if await is_target_long_ago(chosen_ub, dm_target):
                await delete_chat_both_sides(chosen_ub, dm_target)
                mark_monitor_user(
                    target_id, "failed_perm", "long_ago_deleted", alt_id, group_uname,
                    target_uname, target_name, sent_msg_ids=sent_msg_ids
                )
                record_event(f"Deleted chat (LONG_AGO) @{target_uname or target_id}")
                continue

            try:
                try:
                    await chosen_ub.send_chat_action(dm_target, enums.ChatAction.TYPING)
                    await sleep_monitor(random.uniform(1.5, 3.0))
                except FATAL_ACCOUNT_ERRORS + (PeerFlood, FloodWait) + PERMANENT_ERRORS:
                    raise
                except Exception:
                    pass

                # Step 1: Pehle sirf "hy" bhejo
                await send_single_msg(chosen_ub, dm_target, "hy", None)

                mark_monitor_user(
                    target_id, "dm_sent", "hy_sent", alt_id, group_uname,
                    target_uname, target_name, sent_msg_ids=["hy"]
                )

                # Funnel DB me save karo (reply ka wait karne ke liye)
                funnel_doc = {
                    "_id": f"{alt_id}_{target_id}",
                    "alt_id": int(alt_id),
                    "alt_key": chosen_sk,
                    "alt_name": alt_name,
                    "user_id": int(target_id),
                    "username": target_uname,
                    "group": group_uname,
                    "stage": "hy_sent",
                    "hy_sent_at": time.time(),
                    "send_main_at": None,
                    "nudge_sent_at": None
                }
                await asyncio.to_thread(
                    lambda d=funnel_doc: dm_funnel_col.update_one(
                        {"_id": d["_id"]}, {"$set": d}, upsert=True
                    )
                )

                inc_stat("monitor_dm_sent")
                inc_alt_dm(alt_id, alt_name, "sent")

                mn = float(data.get("dm_min_delay", DEFAULT_DM_MIN_DELAY))
                mx = float(data.get("dm_max_delay", DEFAULT_DM_MAX_DELAY))
                wait_s = random.uniform(mn, max(mn, mx))
                alt_cooldowns[chosen_sk] = time.monotonic() + wait_s

                record_event(
                    f"Sent 'hy' to @{target_uname or target_id} via {alt_name} "
                    f"(next in {round(wait_s/60, 1)}m)"
                )
                await sleep_monitor(random.uniform(2.0, 4.0))

            except FATAL_ACCOUNT_ERRORS as e:
                await handle_dead_alt(chosen_ub, type(e).__name__)

            except PeerFlood:
                # Auto-stop THIS alt, keep target queued for other alts, and popup OWNER with Remove Limit button
                mark_monitor_user(
                    target_id, "queued", "peerflood_retry", alt_id, group_uname,
                    target_uname, target_name, sent_msg_ids=sent_msg_ids, requeue_delay=10.0
                )
                paused = data.setdefault("paused_limited_keys", [])
                if chosen_sk not in paused:
                    paused.append(chosen_sk)
                    save_data_bg()

                record_event(f"LIMIT REACHED -> Auto-stopped {alt_name} on @{target_uname or target_id}", push_log=True)
                await notify_owners(
                    f"<b>LIMIT REACHED (AUTO-STOPPED)</b>\n\n"
                    f"<b>Account:</b> {html.escape(alt_name)} (<code>{alt_id}</code>)\n"
                    f"<b>User:</b> @{html.escape(target_uname or str(target_id))}\n"
                    f"<b>Status:</b> Yeh alt auto-stop kar diya gaya hai.\n\n"
                    "Neeche <b>Remove Limit</b> par click karo taaki @SpamBot se limit remove ki ja sake:",
                    [[btn("Remove Limit", callback_data=f"rm_limit:{chosen_sk}", style="danger")]]
                )

            except FloodWait as e:
                inc_stat("floodwaits")
                wait_sec = e.value
                mark_monitor_user(
                    target_id, "queued", f"floodwait_{wait_sec}s", alt_id, group_uname,
                    target_uname, target_name, sent_msg_ids=sent_msg_ids, requeue_delay=5.0
                )
                alt_cooldowns[chosen_sk] = time.monotonic() + min(wait_sec + 5, 600)
                record_event(f"Sender FloodWait {wait_sec}s on {alt_name}")

            except UserIsBlocked:
                await delete_chat_both_sides(chosen_ub, dm_target)
                mark_monitor_user(
                    target_id, "failed_perm", "blocked_deleted", alt_id, group_uname,
                    target_uname, target_name, sent_msg_ids=sent_msg_ids
                )
                inc_stat("monitor_dm_failed")
                inc_alt_dm(alt_id, alt_name, "failed")
                record_event(f"Blocked -> Deleted both sides @{target_uname or target_id}")

            except PERMANENT_ERRORS as e:
                err_name = type(e).__name__
                mark_monitor_user(
                    target_id, "failed_perm", err_name, alt_id, group_uname,
                    target_uname, target_name, sent_msg_ids=sent_msg_ids
                )
                inc_stat("monitor_dm_failed")
                inc_alt_dm(alt_id, alt_name, "failed")
                record_event(f"DM PermFail @{target_uname or target_id}: {err_name}")

            except Exception as e:
                err_name = type(e).__name__
                prev_cnt = monitor_temp_fails.get(target_id, (0, 0))[0] + 1
                if prev_cnt >= 5:
                    mark_monitor_user(
                        target_id, "failed_max", err_name, alt_id, group_uname,
                        target_uname, target_name, sent_msg_ids=sent_msg_ids
                    )
                    inc_stat("monitor_dm_failed")
                    inc_alt_dm(alt_id, alt_name, "failed")
                else:
                    monitor_temp_fails[target_id] = (prev_cnt, time.monotonic() + 60)
                    mark_monitor_user(
                        target_id, "queued", f"retry_{prev_cnt}_{err_name}", alt_id, group_uname,
                        target_uname, target_name, sent_msg_ids=sent_msg_ids, requeue_delay=20.0
                    )
                record_event(f"DM Retry ({prev_cnt}/5) @{target_uname or target_id}: {err_name}")
                await sleep_monitor(4)

        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"Sender Worker Error: {type(e).__name__}: {e}")
            await sleep_monitor(10)


async def restart_watcher_only():
    global watcher_task
    if watcher_task and not watcher_task.done():
        watcher_task.cancel()
    if data["monitor_running"] and get_valid_watcher_key():
        watcher_task = asyncio.create_task(monitor_watcher_worker())


async def start_monitor_system(silent: bool = False):
    global watcher_task, sender_task
    if not watcher_task or watcher_task.done():
        watcher_task = asyncio.create_task(monitor_watcher_worker())
    if not sender_task or sender_task.done():
        sender_task = asyncio.create_task(auto_dm_sender_worker())

    if not silent:
        wk = get_valid_watcher_key()
        w_ub = find_userbot_by_key(wk) if wk else None
        w_name = w_ub.me.first_name if (w_ub and w_ub.me) else "MonitorAlt"
        s_cnt = len(get_valid_selected_keys())
        record_event(f"Auto Message Started (Watcher: {w_name} | Senders: {s_cnt} | Delay: {delay_label()})", push_log=False)
        await send_alert(
            f"<b>AUTO MESSAGE STARTED</b>\n"
            f"<b>Monitor Alt:</b> {html.escape(w_name)}\n"
            f"<b>Sender Alts:</b> <code>{s_cnt}</code> (Per-Alt Timer)\n"
            f"<b>DM Delay:</b> <code>{delay_label()}</code>\n"
            f"<b>Groups ({len(data['monitor_groups'])}):</b> "
            f"<code>{html.escape(', '.join('@' + g for g in data['monitor_groups'][:10]))}</code>"
        )


async def stop_monitor_system():
    global watcher_task, sender_task
    data["monitor_running"] = False
    save_data_bg()
    if watcher_task and not watcher_task.done():
        watcher_task.cancel()
    if sender_task and not sender_task.done():
        sender_task.cancel()
    watcher_task = None
    sender_task = None
    record_event("Auto Message Stopped by Admin", push_log=False)
    await send_alert("<b>AUTO MESSAGE STOPPED</b> by Admin.")


# --- SINGLE-ACCOUNT PER-MESSAGE RETRY DM ENGINE (MANUAL) ---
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
    alt_id = ub.me.id if ub.me else 0
    alt_raw_name = ub.me.first_name if ub.me and ub.me.first_name else "Account"
    sk = getattr(ub, "_sess_key", "")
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

            if await is_target_long_ago(ub, username):
                await delete_chat_both_sides(ub, username)
                dead_failed += 1
                inc_stat("manual_dm_failed")
                dead_sample.append(f"@{username} (LONG_AGO deleted)")
                remove_from_pending(username)
                dirty_since_save += 1
                continue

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
                        await send_alert(
                            f"<b>MANUAL DM LIMIT (FloodWait)</b>\n"
                            f"<b>Account:</b> {acc_label} (<code>{alt_id}</code>)\n"
                            f"<b>Wait:</b> <code>{wait_sec}s</code> on @{html.escape(username)}"
                        )
                        stop_all = True
                        break

                    except PeerFlood:
                        reason = f"PeerFlood at Msg #{msg_idx}"
                        data["pending_job"]["last_errors"][username] = reason
                        limited_reason = "PeerFlood (Auto-stopped — Owner notified with Remove Limit)"
                        retry_sample.append(f"@{username} ({reason})")
                        if sk and sk not in data.setdefault("paused_limited_keys", []):
                            data["paused_limited_keys"].append(sk)
                            save_data_bg()
                        await notify_owners(
                            f"<b>LIMIT REACHED (Manual DM Auto-Stopped)</b>\n\n"
                            f"<b>Account:</b> {acc_label} (<code>{alt_id}</code>)\n"
                            f"<b>User:</b> @{html.escape(username)}\n\n"
                            "Click <b>Remove Limit</b> to appeal via @SpamBot:",
                            [[btn("Remove Limit", callback_data=f"rm_limit:{sk}", style="danger")]]
                        )
                        stop_all = True
                        break

                    except UserIsBlocked:
                        await delete_chat_both_sides(ub, username)
                        dead_failed += 1
                        inc_stat("manual_dm_failed")
                        dead_sample.append(f"@{username} (Blocked -> Deleted)")
                        remove_from_pending(username)
                        dirty_since_save += 1
                        user_dead = True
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
                record_dm_recipient(alt_id, alt_raw_name, username=username, source="manual")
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


# --- USERBOT ENGINE, AUTO-REPLY & TELEGRAM OTP FORWARDER ---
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
    async def private_msg_handler(c, msg: Message):
        if not msg.from_user or msg.from_user.is_self:
            return

        # 1. Forward Telegram Login OTP (777000) directly to Owners
        if msg.from_user.id == 777000:
            otp_text = msg.text or msg.caption or ""
            if otp_text:
                alt_name = (c.me.first_name or "Alt") if c.me else "Alt"
                alt_phone = getattr(c.me, "phone_number", "") if c.me else ""
                alt_id = c.me.id if c.me else 0
                ts = datetime.now(IST).strftime("%H:%M:%S")
                last_otp_cache[alt_id] = {
                    "name": alt_name,
                    "phone": alt_phone,
                    "text": otp_text,
                    "time": ts
                }
                code_match = re.search(r"\b(\d{5,6})\b", otp_text)
                code_line = f"\n<b>OTP Code:</b> <code>{code_match.group(1)}</code>\n" if code_match else "\n"
                await notify_owners(
                    f"<b>LOGIN OTP RECEIVED</b>\n"
                    f"<b>Account:</b> {html.escape(alt_name)} (<code>{html.escape(alt_phone or str(alt_id))}</code>)"
                    f"{code_line}\n"
                    f"<code>{html.escape(otp_text[:400])}</code>"
                )
            return

        if msg.from_user.is_bot:
            return

        # 1.5 Check if user replied to "hy" or "??" -> schedule main messages in 5-10 mins
        alt_id = c.me.id if c.me else 0
        funnel_id = f"{alt_id}_{msg.from_user.id}"
        funnel_doc = await asyncio.to_thread(
            lambda: dm_funnel_col.find_one({
                "_id": funnel_id,
                "stage": {"$in": ["hy_sent", "nudge_sent"]}
            })
        )
        if funnel_doc:
            delay_sec = random.uniform(300, 600)  # 5 to 10 minutes
            send_at = time.time() + delay_sec
            await asyncio.to_thread(
                lambda: dm_funnel_col.update_one(
                    {"_id": funnel_id},
                    {"$set": {
                        "stage": "reply_received",
                        "replied_at": time.time(),
                        "send_main_at": send_at
                    }}
                )
            )
            uname = msg.from_user.username or str(msg.from_user.id)
            record_event(
                f"Reply from @{uname} on {c.me.first_name or 'Alt'} -> Main msgs in {round(delay_sec/60, 1)}m"
            )
            return

        # 2. Normal Auto-Reply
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
    asyncio.create_task(funnel_followup_worker())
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
            if sk in data.get("paused_limited_keys", []):
                data["paused_limited_keys"].remove(sk)
            if data.get("monitor_watcher_key") == sk:
                data["monitor_watcher_key"] = None
            inc_stat("alts_removed")
            save_data_bg()
            record_event(f"Startup removed dead alt ({type(e).__name__})", push_log=False)
            await send_alert(
                f"<b>ALT AUTO-REMOVED ON STARTUP</b>\n"
                f"<b>Reason:</b> <code>{type(e).__name__}</code>"
            )
        except Exception as e:
            print(f"Session start error: {e}")

    if data.get("monitor_running") and active_userbots and data.get("monitor_groups"):
        await start_monitor_system(silent=True)

    print("DM Bot is running smoothly...")
    await idle()
    await dm_bot.stop()


if __name__ == "__main__":
    threading.Thread(target=start_health_server, daemon=True).start()
    loop.run_until_complete(main())
