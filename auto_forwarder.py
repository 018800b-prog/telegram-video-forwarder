"""
Telegram Master Multi-Forwarder (Multi-Account, Channel-Aware, Ultra-Fast Edition)
=================================================================================
Fixes & Features:
1. Multi-Account & In-Bot Login:
   - Connect ANY Telegram account directly inside @autforwbdbot via 1-tap Phone + Inline Numpad OTP
   - Safe inline OTP keypad avoids Telegram's plain-text OTP invalidation
   - Pre-loads default owner account from SESSION_STRING automatically
2. Channel & Group Command Support:
   - Commands (/start, /menu, /scan, /setsource, /settarget, /id) work inside Channels, Groups & DM
   - Auto-discovers any channel/group where @autforwbdbot is added or commanded
   - Automatically matches the commanding channel/user to the corresponding connected account
3. Instant & Reliable Group Scanner:
   - Scans BOTH main chat list and Archived folder (archived=False & archived=True)
   - Merges Userbot dialogs + Bot-discovered chats, filtering out deactivated/left/forbidden chats
   - Guarantees fresh visual update + toast feedback on every "নতুন গ্রুপ স্ক্যান" click
4. High-Speed Forwarding Engine:
   - Downloads protected media ONCE and cloud-forwards to remaining targets (up to 20x faster)
   - Preserves video attributes (resolution, duration, streaming) & thumbnails
   - Handles direct Bot uploads & cross-client fallbacks seamlessly
   - Marks anti-duplicate fingerprints ONLY after successful upload
   - Safe HTML formatting (eliminates Markdown crashes on special chars in group names)
"""

import os
import re
import io
import sys
import html
import json
import math
import time
import zlib
import base64
import random
import hashlib
import struct
import shutil
import asyncio
import logging
from pathlib import Path
from datetime import datetime, timezone, timedelta
from urllib.parse import unquote

try:
    import qrcode
except ImportError:
    qrcode = None

from telethon import TelegramClient, events, Button, utils, functions, types, helpers, errors as tl_errors
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from telethon.errors.rpcerrorlist import (
    MessageNotModifiedError,
    ChatForwardsRestrictedError,
    ChannelPrivateError,
    ChatWriteForbiddenError,
    PeerIdInvalidError,
    SessionPasswordNeededError,
    PhoneCodeInvalidError,
    PhoneCodeExpiredError,
    UserAlreadyParticipantError,
)

from config import (
    API_ID,
    API_HASH,
    BOT_TOKEN,
    BOT_USERNAME,
    OWNER_ID,
    BASE_DIR,
    LOG_FORMAT,
    validate_config,
)
from utils import format_size, is_video_message, is_sticker_message, clean_chat_input, parse_telegram_link

logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
logger = logging.getLogger("MultiForwarder")

TEMP_DIR = BASE_DIR / "temp_media"
TEMP_DIR.mkdir(exist_ok=True)
SETTINGS_FILE = BASE_DIR / "settings.json"
STATE_FILE = BASE_DIR / "bot_state.json"

DEFAULT_OWNER_ID = OWNER_ID or 8721309931
BST_TZ = timezone(timedelta(hours=6))

# ==================== CLEANUP & HELPERS ====================

def cleanup_temp_dir():
    """Remove leftover temporary files on startup"""
    try:
        for p in TEMP_DIR.iterdir():
            if p.is_file():
                p.unlink(missing_ok=True)
            elif p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
    except Exception as e:
        logger.warning(f"Temp cleanup warning: {e}")

def h(text) -> str:
    """Escape text safely for Telegram HTML parse mode"""
    return html.escape(str(text or ""))

def now_bst_str() -> str:
    return datetime.now(BST_TZ).strftime("%I:%M:%S %p")

def to_canonical_id(chat_id) -> int:
    """Normalize any chat ID format (-100xxxx, -xxxx, xxxx) to plain positive int"""
    if not chat_id:
        return 0
    s = str(chat_id).strip()
    if s.startswith("-100"):
        return int(s[4:])
    if s.startswith("-"):
        return int(s[1:])
    return int(s)

def normalize_peer_id(entity, fallback_id: int = 0) -> int:
    """Get exact Telethon peer ID (-100xxx for channels, -xxx for groups)"""
    if entity is not None:
        try:
            return utils.get_peer_id(entity)
        except Exception:
            eid = getattr(entity, "id", 0)
            if isinstance(entity, (types.Channel, types.ChannelForbidden)):
                return utils.get_peer_id(types.PeerChannel(to_canonical_id(eid)))
            if isinstance(entity, (types.Chat, types.ChatForbidden)):
                return utils.get_peer_id(types.PeerChat(to_canonical_id(eid)))
            return int(eid or fallback_id)
    return int(fallback_id)

def sanitize_chat_id_value(cid: int) -> int:
    """Replace known migrated legacy group ID with its supergroup ID"""
    if int(cid) == -5522665152:
        return -1004402901248
    return int(cid)

def _safe_int(val, default: int | None = None) -> int | None:
    try:
        return int(str(val).strip())
    except (TypeError, ValueError):
        return default

BATCH_GROUP_COUNT = 20
BATCH_GROUP_DELAY_SEC = 1.5

# ==================== STATE MANAGEMENT ====================

def make_default_profile(owner_chat_id: int, account_id: int | None = None, seed_defaults: bool = False) -> dict:
    if seed_defaults:
        return {
            "active_account_id": account_id,
            "target_ids": [-1004402901248],
            "target_titles": {"-1004402901248": "🫦🫦🫦"},
            "source_ids": [-1004495534028],
            "source_titles": {"-1004495534028": "🍑🍑🍑🍑"},
            "caption_mode": "original",
            "media_filter": "video_only",
            "auto_forward_enabled": True,
            "auto_join_links": True,
            "auto_remove_banned": True,
            "auto_mute_joined": True,
            "allow_download_reupload": True,
            "max_video_mb": 0,
            "min_video_mb": 0,
            "min_duration_sec": 0,
            "max_duration_sec": 0,
            "min_video_quality": 0,
            "skip_link_videos": False,
            "blocked_keywords": [],
            "duplicate_protection": True,
            "notify_on_forward": True,
            "seen_fingerprints": [],
            "auto_joined_groups": [],
            "removed_banned_logs": [],
            "reupload_bytes": 0,
            "forwarded_count": 13,
            "notify_chat_id": owner_chat_id,
        }
    return {
        "active_account_id": account_id,
        "target_ids": [],
        "target_titles": {},
        "source_ids": [],
        "source_titles": {},
        "caption_mode": "original",
        "media_filter": "video_only",
        "auto_forward_enabled": True,
        "auto_join_links": True,
        "auto_remove_banned": True,
        "auto_mute_joined": True,
        "allow_download_reupload": True,
        "bandwidth_limit_mb": 3500,
        "bandwidth_guard_notified": False,
        "caption_watermark": "",
        "sync_speed_mode": "balanced",
        "max_video_mb": 0,
        "min_video_mb": 0,
        "min_duration_sec": 0,
        "max_duration_sec": 0,
        "min_video_quality": 0,
        "skip_link_videos": False,
        "blocked_keywords": [],
        "require_keywords_enabled": False,
        "required_keywords": [],
        "duplicate_protection": True,
        "notify_on_forward": True,
        "seen_fingerprints": [],
        "auto_joined_groups": [],
        "removed_banned_logs": [],
        "batch_group_seq": 0,
        "batch_group_prefix": "Group",
        "account_configs": {},
        "reupload_bytes": 0,
        "forwarded_count": 0,
        "notify_chat_id": owner_chat_id,
    }

def _sanitize_profile_dict(pk: str, prof: dict) -> dict:
    prof.setdefault("active_account_id", None)
    prof.setdefault("target_ids", [])
    prof.setdefault("target_titles", {})
    prof.setdefault("source_ids", [])
    prof.setdefault("source_titles", {})
    prof.setdefault("caption_mode", "original")
    prof.setdefault("media_filter", "video_only")
    prof.setdefault("auto_forward_enabled", True)
    prof.setdefault("auto_join_links", True)
    prof.setdefault("auto_remove_banned", True)
    prof.setdefault("auto_mute_joined", True)
    prof.setdefault("allow_download_reupload", True)
    prof.setdefault("bandwidth_limit_mb", 3500)
    prof.setdefault("bandwidth_guard_notified", False)
    prof.setdefault("caption_watermark", "")
    if prof.get("sync_speed_mode") not in ("safe", "balanced", "turbo"):
        prof["sync_speed_mode"] = "balanced"
    prof.setdefault("max_video_mb", 0)
    prof.setdefault("min_video_mb", 0)
    prof.setdefault("min_duration_sec", 0)
    prof.setdefault("max_duration_sec", 0)
    prof.setdefault("min_video_quality", 0)
    prof.setdefault("skip_link_videos", False)
    prof.setdefault("blocked_keywords", [])
    if not isinstance(prof["blocked_keywords"], list):
        prof["blocked_keywords"] = []
    prof.setdefault("require_keywords_enabled", False)
    prof.setdefault("required_keywords", [])
    if not isinstance(prof["required_keywords"], list):
        prof["required_keywords"] = []
    prof.setdefault("duplicate_protection", True)
    prof.setdefault("notify_on_forward", True)
    prof.setdefault("seen_fingerprints", [])
    prof.setdefault("auto_joined_groups", [])
    if not isinstance(prof["auto_joined_groups"], list):
        prof["auto_joined_groups"] = []
    prof.setdefault("removed_banned_logs", [])
    if not isinstance(prof["removed_banned_logs"], list):
        prof["removed_banned_logs"] = []
    prof["batch_group_seq"] = max(0, _safe_int(prof.get("batch_group_seq", 0), 0) or 0)
    _bgp = str(prof.get("batch_group_prefix", "Group") or "Group").strip()[:40]
    prof["batch_group_prefix"] = _bgp or "Group"
    prof.setdefault("account_configs", {})
    if not isinstance(prof["account_configs"], dict):
        prof["account_configs"] = {}
    else:
        clean_acfs = {}
        for ak, av in prof["account_configs"].items():
            if isinstance(av, dict):
                clean_acfs[str(ak)] = {
                    "source_ids": list(av.get("source_ids", [])),
                    "source_titles": dict(av.get("source_titles", {})),
                    "target_ids": [sanitize_chat_id_value(x) for x in av.get("target_ids", [])],
                    "target_titles": dict(av.get("target_titles", {})),
                    "auto_joined_groups": list(av.get("auto_joined_groups", [])) if isinstance(av.get("auto_joined_groups"), list) else [],
                }
        prof["account_configs"] = clean_acfs
    prof.setdefault("reupload_bytes", 0)
    prof.setdefault("forwarded_count", 0)
    prof.setdefault("notify_chat_id", int(pk) if pk.lstrip("-").isdigit() else DEFAULT_OWNER_ID)

    clean_tgts = []
    for tid in prof["target_ids"]:
        stid = sanitize_chat_id_value(tid)
        if stid not in clean_tgts:
            clean_tgts.append(stid)
    prof["target_ids"] = clean_tgts
    if prof.get("active_account_id") and str(prof["active_account_id"]) not in prof["account_configs"]:
        sync_active_to_account_config(prof)
    return prof

def sync_active_to_account_config(profile: dict):
    """Persists active_account_id's current source/target routing snapshot inside profile['account_configs']."""
    acc_id = profile.get("active_account_id")
    if not acc_id:
        return
    acfs = profile.setdefault("account_configs", {})
    if not isinstance(acfs, dict):
        acfs = {}
        profile["account_configs"] = acfs
    acfs[str(acc_id)] = {
        "source_ids": list(profile.get("source_ids", [])),
        "source_titles": dict(profile.get("source_titles", {})),
        "target_ids": list(profile.get("target_ids", [])),
        "target_titles": dict(profile.get("target_titles", {})),
        "auto_joined_groups": list(profile.get("auto_joined_groups", [])),
    }

def switch_profile_account(profile: dict, new_acc_id: int):
    """Switches active_account_id cleanly while preserving per-account sources & targets."""
    new_acc_id = int(new_acc_id)
    old_acc = profile.get("active_account_id")
    if old_acc is not None and int(old_acc) == new_acc_id:
        sync_active_to_account_config(profile)
        return
    if old_acc is not None:
        sync_active_to_account_config(profile)
    acfs = profile.setdefault("account_configs", {})
    saved = acfs.get(str(new_acc_id)) if isinstance(acfs, dict) else None
    profile["active_account_id"] = new_acc_id
    if isinstance(saved, dict):
        profile["source_ids"] = list(saved.get("source_ids", []))
        profile["source_titles"] = dict(saved.get("source_titles", {}))
        profile["target_ids"] = list(saved.get("target_ids", []))
        profile["target_titles"] = dict(saved.get("target_titles", {}))
        profile["auto_joined_groups"] = list(saved.get("auto_joined_groups", []))
    elif old_acc is not None:
        profile["source_ids"] = []
        profile["source_titles"] = {}
        profile["target_ids"] = []
        profile["target_titles"] = {}
        profile["auto_joined_groups"] = []
    sync_active_to_account_config(profile)

def get_profile_account_routing(profile: dict, account_uid: int | None) -> dict | None:
    """Returns per-account source/target routing dict whether currently selected in UI or running in background."""
    if account_uid is not None and profile.get("active_account_id") == account_uid:
        return {
            "source_ids": list(profile.get("source_ids", [])),
            "source_titles": dict(profile.get("source_titles", {})),
            "target_ids": list(profile.get("target_ids", [])),
            "target_titles": dict(profile.get("target_titles", {})),
        }
    if account_uid is not None:
        acfs = profile.get("account_configs")
        if isinstance(acfs, dict):
            cfg = acfs.get(str(account_uid))
            if isinstance(cfg, dict):
                return {
                    "source_ids": list(cfg.get("source_ids", [])),
                    "source_titles": dict(cfg.get("source_titles", {})),
                    "target_ids": list(cfg.get("target_ids", [])),
                    "target_titles": dict(cfg.get("target_titles", {})),
                }
    return None

def decode_backup_payload(raw_data: bytes | str) -> dict | None:
    """Decodes either raw UTF-8 JSON backup bytes/str or a TFB1:<base64-zlib> portable token."""
    if raw_data is None:
        return None
    if isinstance(raw_data, (bytes, bytearray)):
        try:
            text = bytes(raw_data).decode("utf-8", errors="ignore").strip()
        except Exception:
            return None
    else:
        text = str(raw_data).strip()
    if not text:
        return None
    if text.startswith("TFB1:"):
        token_body = text[5:].strip()
        try:
            pad = "=" * (-len(token_body) % 4)
            raw_json = zlib.decompress(base64.urlsafe_b64decode(token_body + pad)).decode("utf-8")
            obj = json.loads(raw_json)
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None

def load_state() -> dict:
    state = {"accounts": {}, "profiles": {}, "bot_known_chats": {}}

    if STATE_FILE.exists():
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    state["accounts"] = loaded.get("accounts", {})
                    state["profiles"] = loaded.get("profiles", {})
                    state["bot_known_chats"] = loaded.get("bot_known_chats", {})
        except Exception as e:
            logger.error(f"Error loading bot_state.json: {e}")
    else:
        # Optional zero-touch restore from BACKUP_STATE env var after ephemeral container restarts
        env_bkp = os.getenv("BACKUP_STATE", "").strip()
        if env_bkp:
            loaded_env = decode_backup_payload(env_bkp)
            if isinstance(loaded_env, dict):
                if isinstance(loaded_env.get("accounts"), dict):
                    state["accounts"] = loaded_env["accounts"]
                if isinstance(loaded_env.get("profiles"), dict):
                    state["profiles"] = loaded_env["profiles"]
                if isinstance(loaded_env.get("bot_known_chats"), dict):
                    state["bot_known_chats"] = loaded_env["bot_known_chats"]
                logger.info("✅ Restored bot state from BACKUP_STATE environment variable.")

    # One-time migration from legacy settings.json if owner profile not present (no stale hardcoded IDs on fresh boot)
    owner_key = str(DEFAULT_OWNER_ID)
    if owner_key not in state["profiles"]:
        prof = make_default_profile(DEFAULT_OWNER_ID, account_id=DEFAULT_OWNER_ID, seed_defaults=False)
        if SETTINGS_FILE.exists():
            try:
                with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                    old = json.load(f)
                    for k in ("caption_mode", "media_filter", "auto_forward_enabled", "duplicate_protection", "seen_fingerprints", "forwarded_count"):
                        if k in old:
                            prof[k] = old[k]
                    if old.get("target_ids"):
                        prof["target_ids"] = [sanitize_chat_id_value(x) for x in old["target_ids"]]
                        prof["target_titles"] = old.get("target_titles", prof["target_titles"])
                    if old.get("source_ids"):
                        prof["source_ids"] = [sanitize_chat_id_value(x) for x in old["source_ids"]]
                        prof["source_titles"] = old.get("source_titles", prof["source_titles"])
            except Exception as e:
                logger.warning(f"Legacy settings migration warning: {e}")
        state["profiles"][owner_key] = prof

    # Sanitize all loaded profiles
    for pk, prof in state["profiles"].items():
        _sanitize_profile_dict(pk, prof)

    return state

def save_state():
    """Atomic state persistence prevents corruption on crash"""
    try:
        for _p in app_state.get("profiles", {}).values():
            if isinstance(_p, dict):
                sync_active_to_account_config(_p)
        tmp_path = STATE_FILE.with_suffix(".json.tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(app_state, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, STATE_FILE)
    except Exception as e:
        logger.error(f"Error saving state: {e}")

app_state = load_state()

def get_profile(prof_key: str) -> dict:
    prof_key = str(prof_key)
    if prof_key not in app_state["profiles"]:
        chat_num = int(prof_key) if prof_key.lstrip("-").isdigit() else DEFAULT_OWNER_ID
        acc_id = chat_num if str(chat_num) in app_state["accounts"] else None
        app_state["profiles"][prof_key] = make_default_profile(chat_num, account_id=acc_id, seed_defaults=False)
        save_state()
    return app_state["profiles"][prof_key]

def record_bot_known_chat(chat, chat_id: int | None = None) -> bool:
    """Persist any group/channel where @autforwbdbot was added or commanded. Returns True if changed."""
    if chat is None and not chat_id:
        return False
    if isinstance(chat, types.User):
        return False
    peer_id = normalize_peer_id(chat, chat_id or 0)
    if not peer_id or peer_id > 0:
        return False
    if getattr(chat, "deactivated", False) or getattr(chat, "left", False):
        return False
    if type(chat).__name__.endswith("Forbidden"):
        return False

    title = (getattr(chat, "title", None) or getattr(chat, "username", None) or str(peer_id)).strip()[:64]
    username = getattr(chat, "username", None)
    ctype = "channel" if isinstance(chat, types.Channel) and not getattr(chat, "megagroup", False) else "group"
    existing = app_state["bot_known_chats"].get(str(peer_id))
    if existing and existing.get("title") == title and existing.get("type") == ctype:
        return False

    app_state["bot_known_chats"][str(peer_id)] = {
        "id": peer_id,
        "title": title,
        "username": username,
        "type": ctype,
        "updated_at": now_bst_str(),
    }
    return True

# ==================== CLIENTS INITIALIZATION ====================

SESSION_STRING = os.getenv("SESSION_STRING", "").strip()
if not SESSION_STRING:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
    SESSION_STRING = os.getenv("SESSION_STRING", "").strip()

BOT_SESSION_STRING = os.getenv("BOT_SESSION_STRING", "").strip()
runtime_bot_username = (BOT_USERNAME or "autforwbdbot").strip().lstrip("@")

def get_bot_username() -> str:
    return (runtime_bot_username or BOT_USERNAME or "autforwbdbot").strip().lstrip("@")

def get_bot_login_url() -> str:
    return f"https://t.me/{get_bot_username()}?start=login"

_recent_callback_query_ids: dict[int, float] = {}
_recent_action_hits: dict[tuple, float] = {}
_recent_cmd_msg_ids: dict[tuple, float] = {}
_DEBOUNCE_HEAVY_ACTIONS = {
    "login", "qr_login", "scan_src", "scan_tgt", "src_all", "src_clr",
    "clean_ban", "clean_lt", "leave_zero", "mute_all", "xg_go", "sync",
    "hunt", "rl_chk", "chk_restr", "drop_restr", "mkgrp_go",
}

def _is_duplicate_callback(event, raw_data: str) -> bool:
    """Blocks duplicate MTProto delivery of identical query_id and accidental <1.5s heavy button double-taps."""
    now = time.monotonic()
    q_obj = getattr(event, "query", None)
    qid = getattr(q_obj, "query_id", None) if q_obj is not None else None
    if qid is not None:
        if len(_recent_callback_query_ids) > 500:
            cutoff = now - 30.0
            for k in [k for k, ts in _recent_callback_query_ids.items() if ts < cutoff]:
                _recent_callback_query_ids.pop(k, None)
        if qid in _recent_callback_query_ids and (now - _recent_callback_query_ids[qid] < 30.0):
            return True
        _recent_callback_query_ids[qid] = now

    cmd = raw_data.split(":", 1)[0]
    if cmd in _DEBOUNCE_HEAVY_ACTIONS:
        uid = getattr(event, "sender_id", None) or getattr(event, "chat_id", 0)
        mid = getattr(event, "message_id", 0)
        akey = (uid, mid, raw_data)
        if len(_recent_action_hits) > 300:
            cutoff = now - 10.0
            for k in [k for k, ts in _recent_action_hits.items() if ts < cutoff]:
                _recent_action_hits.pop(k, None)
        prev_ts = _recent_action_hits.get(akey, 0.0)
        if now - prev_ts < 1.5:
            return True
        _recent_action_hits[akey] = now
    return False

bot_client = TelegramClient(
    StringSession(BOT_SESSION_STRING) if BOT_SESSION_STRING else StringSession(),
    API_ID,
    API_HASH,
)
bot_client.parse_mode = "html"

# Active connected Userbot clients: account_uid (int) -> TelegramClient
user_clients: dict[int, TelegramClient] = {}
# Per-account caches: account_uid (int) -> {"list": [...], "last_fetched": float, "last_scan": str, "lock": asyncio.Lock}
dialog_caches: dict[int, dict] = {}
# Per-account entity cache: (client_key, peer_or_canonical_id) -> entity
entity_caches: dict[tuple, object] = {}
# Bot-only chat cache timestamp
bot_scan_meta = {"last_scan": now_bst_str()}
# Pending in-bot login states: sender_id (int) -> dict
pending_logins: dict[int, dict] = {}
# Pending & active Link Hunter scans
pending_link_hunts: dict[int, dict] = {}
active_link_hunts: dict[str, dict] = {}
# Pending & active Member Username/Phone Exports ("👤 ইউজার নাম আনুন")
pending_user_exports: dict[int, dict] = {}
active_user_exports: dict[str, dict] = {}
# Pending custom filter text input (e.g. custom min/max video duration / keywords) & account group cloning tasks
pending_filter_inputs: dict[int, dict] = {}
pending_backups: dict[int, dict] = {}
active_group_clones: dict[str, dict] = {}
active_group_creators: dict[str, dict] = {}

def _clear_pending_prompts(uid: int, keep: str | None = None):
    """Clears abandoned interactive chat input prompts when switching menus."""
    if not uid:
        return
    if keep != "login":
        st = pending_logins.pop(uid, None)
        if st and st.get("client"):
            try:
                asyncio.create_task(st["client"].disconnect())
            except Exception:
                pass
    if keep != "hunt":
        pending_link_hunts.pop(uid, None)
    if keep != "export":
        pending_user_exports.pop(uid, None)
    if keep != "filter":
        pending_filter_inputs.pop(uid, None)
    if keep != "backup":
        pending_backups.pop(uid, None)
# Deferred leave retries for <51 video chats & active mute/cleanup tasks
pending_leave_chats: list[tuple[int | None, object, str]] = []
active_bulk_tools: dict[str, dict] = {}
active_kw_searches: dict[str, dict] = {}
last_kw_matched_groups: dict[str, list[dict]] = {}
# Per-profile active bulk sync tracking
active_syncs: dict[str, dict] = {}
# Deduplicate dual delivery when both Userbot & Bot see the same source post
recent_dispatched: dict[tuple[str, int, int], float] = {}
# Cache canonical IDs of source chats that forbid direct cloud forwarding (avoids wasted RPC per video)
restricted_source_chats: set[int] = set()
# Cooldown map for unwritable/banned (client_key, canonical_target_id) -> unlock timestamp
unwritable_target_until: dict[tuple[str, int], float] = {}

def is_target_write_cooled_down(client_key: str, tgt_id: int) -> bool:
    key = (str(client_key), to_canonical_id(tgt_id))
    until = unwritable_target_until.get(key, 0.0)
    if until > time.time():
        return True
    unwritable_target_until.pop(key, None)
    return False

def mark_target_write_cooldown(client_key: str, tgt_id: int, seconds: int = 600):
    now = time.time()
    if len(unwritable_target_until) > 500:
        for k in [k for k, t in unwritable_target_until.items() if t <= now]:
            unwritable_target_until.pop(k, None)
    unwritable_target_until[(str(client_key), to_canonical_id(tgt_id))] = now + max(30, int(seconds))

def check_and_enforce_bandwidth_limit(profile: dict, prof_key: str) -> bool:
    """Auto-pauses Download-Reupload if monthly Render bandwidth guard limit is reached."""
    if not profile.get("allow_download_reupload", True):
        return False
    limit_mb = int(profile.get("bandwidth_limit_mb", 3500) or 0)
    if limit_mb <= 0:
        return True
    used_bytes = int(profile.get("reupload_bytes", 0) or 0)
    limit_bytes = limit_mb * 1024 * 1024
    if used_bytes < limit_bytes:
        return True

    profile["allow_download_reupload"] = False
    already_notified = bool(profile.get("bandwidth_guard_notified", False))
    profile["bandwidth_guard_notified"] = True
    save_state()
    logger.warning(
        f"🛡️ [{prof_key}] Render bandwidth guard triggered ({format_size(used_bytes)} >= {limit_mb} MB) -> paused Download-Reupload"
    )
    if not already_notified and profile.get("notify_chat_id") and bot_client.is_connected():
        notify_id = profile["notify_chat_id"]
        async def _notify_guard():
            try:
                await bot_client.send_message(
                    notify_id,
                    f"🛡️ <b>Render ৫ GB ফ্রি ব্যান্ডউইথ সুরক্ষা চালু হয়েছে!</b>\n\n"
                    f"ডাউনলোড-আপলোড ডেটা খরচ <code>{h(format_size(used_bytes))}</code> (লিমিট: <code>{limit_mb} MB</code>) পূর্ণ হওয়ায় Render অ্যাকাউন্ট সাসপেন্ড হওয়া থেকে বাঁচাতে <b>ডাউনলোড-আপলোড স্বয়ংক্রিয়ভাবে বন্ধ</b> করা হয়েছে।\n\n"
                    f"⚡ <b>ভালো খবর:</b> ডিরেক্ট অটো-ফরোয়ার্ড কোনো ডাটা ছাড়াই চলতে থাকবে!",
                    buttons=[
                        [Button.inline("📉 ব্যান্ডউইথ মিটার রিসেট", f"rst_bw:{prof_key}".encode())],
                        [Button.inline("⚙️ সেটিংস", f"cfg:{prof_key}".encode()), Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode())],
                    ],
                )
            except Exception:
                pass
        try:
            asyncio.create_task(_notify_guard())
        except RuntimeError:
            pass
    return False
# Per-account FloodWait unlock epoch timestamp & adaptive batch spacing delay
account_flood_until: dict[int, float] = {}
account_pace_delay: dict[int, float] = {}
# Per-account structured rate limit history & active timers:
# acc_id -> {bucket: {"bucket": str, "label": str, "reason": str, "detail": str, "total_seconds": int, "started_ts": float, "until_ts": float, "sticky": bool}}
account_rate_limits: dict[int, dict[str, dict]] = {}
# Per-account health/restriction diagnostics & cached live probe snapshots
# acc_id -> {issue_key: {"key", "severity", "label", "reason", "detail", "ts"}}
account_health_issues: dict[int, dict[str, dict]] = {}
account_health_cache: dict[int, dict] = {}

_TELETHON_FLOOD_BUCKETS = {
    functions.messages.CheckChatInviteRequest.CONSTRUCTOR_ID: (
        "check_invite",
        "প্রাইভেট ইনভাইট চেক",
        "লিংক হান্টারে একটানা অনেকগুলো প্রাইভেট ইনভাইট (+...) চেক করায় টেলিগ্রাম ইনভাইট-চেক রেট-লিমিট দিয়েছে",
    ),
    functions.messages.ImportChatInviteRequest.CONSTRUCTOR_ID: (
        "import_invite",
        "প্রাইভেট গ্রুপে জয়েন",
        "একটানা অনেকগুলো প্রাইভেট গ্রুপ/চ্যানেলে জয়েন করায় টেলিগ্রাম জয়েন রেট-লিমিট দিয়েছে",
    ),
    functions.channels.JoinChannelRequest.CONSTRUCTOR_ID: (
        "join_channel",
        "পাবলিক গ্রুপে জয়েন",
        "একটানা অনেকগুলো পাবলিক গ্রুপ/চ্যানেলে জয়েন করায় টেলিগ্রাম জয়েন রেট-লিমিট দিয়েছে",
    ),
    functions.channels.GetParticipantsRequest.CONSTRUCTOR_ID: (
        "participants",
        "মেম্বার লিস্ট সংগ্রহ",
        "গ্রুপের মেম্বার লিস্ট লোড করায় টেলিগ্রাম সাময়িক বিরতি দিয়েছে",
    ),
    functions.contacts.ResolveUsernameRequest.CONSTRUCTOR_ID: (
        "resolve_user",
        "পাবলিক ইউজারনেম/লিংক খোঁজা",
        "দ্রুত অনেক পাবলিক @username বা t.me লিংক যাচাই করায় টেলিগ্রাম ইউজারনেম-রিজলভ লিমিট দিয়েছে",
    ),
    functions.messages.ForwardMessagesRequest.CONSTRUCTOR_ID: (
        "forward",
        "ভিডিও ফরোয়ার্ড",
        "একটানা দ্রুত অনেক ভিডিও ফরোয়ার্ড করায় টেলিগ্রাম স্প্যাম-গার্ড সাময়িক বিরতি দিয়েছে",
    ),
    functions.messages.SendMediaRequest.CONSTRUCTOR_ID: (
        "upload",
        "ভিডিও আপলোড",
        "একটানা দ্রুত ভিডিও ফাইল আপলোড করায় টেলিগ্রাম মিডিয়া আপলোড লিমিট দিয়েছে",
    ),
    functions.messages.SearchRequest.CONSTRUCTOR_ID: (
        "video_count",
        "ভিডিও গণনা / সার্চ",
        "দ্রুত অনেক গ্রুপের ভিডিও সংখ্যা সার্চ করায় টেলিগ্রাম সার্চ লিমিট দিয়েছে",
    ),
    functions.messages.GetHistoryRequest.CONSTRUCTOR_ID: (
        "history_scan",
        "মেসেজ হিস্টোরি স্ক্যান",
        "দ্রুত অনেক মেসেজ হিস্টোরি স্ক্যান করায় টেলিগ্রাম হিস্টোরি লিমিট দিয়েছে",
    ),
}

def _resolve_client_uid(client) -> int | None:
    if client is None:
        return None
    for uid, uc in user_clients.items():
        if uc is client:
            return uid
    return None

def format_duration_bn(seconds: int) -> str:
    secs = max(0, int(seconds))
    hrs, rem = divmod(secs, 3600)
    mins, s = divmod(rem, 60)
    parts = []
    if hrs:
        parts.append(f"{hrs} ঘণ্টা")
    if mins:
        parts.append(f"{mins} মিনিট")
    if s or not parts:
        parts.append(f"{s} সেকেন্ড")
    return " ".join(parts)

def record_account_rate_limit(
    acc_id: int | None,
    bucket: str,
    seconds: int,
    label: str,
    reason: str,
    detail: str = "",
    sticky: bool = False,
):
    key = acc_id if acc_id is not None else 0
    now_ts = time.time()
    dur = max(0, int(seconds))
    entry = {
        "bucket": bucket,
        "label": label,
        "reason": reason,
        "detail": str(detail or "")[:80],
        "total_seconds": dur,
        "started_ts": now_ts,
        "until_ts": (now_ts + dur) if (dur > 0 and not sticky) else (now_ts + 21600 if sticky else now_ts),
        "sticky": sticky,
    }
    account_rate_limits.setdefault(key, {})[bucket] = entry

def get_account_rate_limit_entries(acc_id: int | None) -> tuple[list[dict], list[dict]]:
    """Returns (active_limits, recent_expired_limits) merging tracker history and live Telethon flood state."""
    key = acc_id if acc_id is not None else 0
    now_ts = time.time()
    merged: dict[str, dict] = {k: dict(v) for k, v in account_rate_limits.get(key, {}).items()}

    # Inspect Telethon client's live internal _flood_waited_requests cache too
    uc = user_clients.get(acc_id) if acc_id else None
    internal_floods = getattr(uc, "_flood_waited_requests", None) if uc else None
    if isinstance(internal_floods, dict):
        for cid, due_ts in list(internal_floods.items()):
            rem = int(due_ts - now_ts)
            if rem > 0 and cid in _TELETHON_FLOOD_BUCKETS:
                b_key, b_label, b_reason = _TELETHON_FLOOD_BUCKETS[cid]
                existing = merged.get(b_key)
                if not existing or existing.get("until_ts", 0) < due_ts:
                    merged[b_key] = {
                        "bucket": b_key,
                        "label": b_label,
                        "reason": b_reason,
                        "detail": existing.get("detail", "") if existing else "",
                        "total_seconds": max(rem, existing.get("total_seconds", 0) if existing else rem),
                        "started_ts": existing.get("started_ts", now_ts) if existing else now_ts,
                        "until_ts": due_ts,
                        "sticky": False,
                    }

    # Include legacy global forward lock if still active
    fwd_until = account_flood_until.get(key, 0.0)
    if fwd_until > now_ts and "forward" not in merged:
        rem = int(fwd_until - now_ts)
        merged["forward"] = {
            "bucket": "forward",
            "label": "ভিডিও ব্যাচ ফরোয়ার্ড",
            "reason": "একটানা দ্রুত ফরোয়ার্ড করায় টেলিগ্রাম সাময়িক বিরতি দিয়েছে",
            "detail": "",
            "total_seconds": rem,
            "started_ts": now_ts,
            "until_ts": fwd_until,
            "sticky": False,
        }

    active: list[dict] = []
    expired: list[dict] = []
    for item in merged.values():
        until_ts = item.get("until_ts", 0.0)
        rem = int(until_ts - now_ts)
        if rem > 0:
            item["remaining_seconds"] = rem
            active.append(item)
        elif now_ts - until_ts <= 43200:
            item["remaining_seconds"] = 0
            expired.append(item)

    active.sort(key=lambda x: x["remaining_seconds"], reverse=True)
    expired.sort(key=lambda x: x["started_ts"], reverse=True)
    return active, expired[:5]

_HEALTH_ERROR_RULES = [
    (
        ("ChannelsAdminPublicTooMuchError",),
        ("CHANNELS_ADMIN_PUBLIC_TOO_MUCH",),
        "public_admin_limit",
        "warning",
        "পাবলিক গ্রুপ/চ্যানেল খোলায় রেস্ট্রিকশন (সীমা পূর্ণ)",
        "এই অ্যাকাউন্টে সর্বোচ্চ সংখ্যক পাবলিক @username গ্রুপ/চ্যানেল হয়ে গেছে; পুরনো পাবলিক ইউজারনেম না সরালে নতুন পাবলিক গ্রুপ খোলা যাবে না।",
    ),
    (
        ("ChannelsTooMuchError", "UserChannelsTooMuchError"),
        ("CHANNELS_TOO_MUCH", "USER_CHANNELS_TOO_MUCH"),
        "channels_limit",
        "critical",
        "গ্রুপ/চ্যানেল জয়েন ও খোলার সীমা (৫০০/১০০০)",
        "একটি অ্যাকাউন্ট থেকে সর্বোচ্চ সংখ্যক গ্রুপ/চ্যানেলে যুক্ত হয়ে গেছেন — পুরনো গ্রুপ লিভ না করলে নতুন গ্রুপে জয়েন বা খোলা যাবে না।",
    ),
    (
        ("PeerFloodError",),
        ("PEER_FLOOD",),
        "peer_flood",
        "critical",
        "স্প্যাম / PeerFlood রেস্ট্রিকশন",
        "দ্রুত বেশি মেসেজ, ফরোয়ার্ড বা গ্রুপ অ্যাকশনের কারণে টেলিগ্রাম সাময়িক স্প্যাম-সীমা দিয়েছে (নিচে @SpamBot চেক করুন)।",
    ),
    (
        ("UserRestrictedError", "ChatRestrictedError"),
        ("USER_RESTRICTED", "CHAT_RESTRICTED"),
        "user_restricted",
        "critical",
        "টেলিগ্রাম অ্যাকাউন্ট রেস্ট্রিক্টেড",
        "অ্যাকাউন্টটিতে টেলিগ্রাম থেকে রেস্ট্রিকশন দেওয়া হয়েছে — নতুন গ্রুপ খোলা বা ফরোয়ার্ডে সমস্যা হতে পারে।",
    ),
    (
        ("UserDeactivatedBanError", "UserDeactivatedError"),
        ("USER_DEACTIVATED", "USER_DEACTIVATED_BAN"),
        "account_banned",
        "critical",
        "অ্যাকাউন্ট ব্যান বা নিষ্ক্রিয়",
        "টেলিগ্রাম অ্যাকাউন্টটি ডিঅ্যাক্টিভেট বা ব্যানড অবস্থায় আছে।",
    ),
    (
        ("AuthKeyDuplicatedError", "AuthKeyUnregisteredError"),
        ("AUTH_KEY_DUPLICATED", "AUTH_KEY_UNREGISTERED"),
        "session_invalid",
        "critical",
        "সেশন বিচ্ছিন্ন / ডুপ্লিকেট",
        "অ্যাকাউন্টের সেশন বিচ্ছিন্ন হয়েছে — আবার QR কোড দিয়ে কানেক্ট করুন।",
    ),
    (
        ("UserBannedInChannelError",),
        ("USER_BANNED_IN_CHANNEL",),
        "channel_banned",
        "warning",
        "নির্দিষ্ট গ্রুপ/চ্যানেলে ব্যান",
        "এক বা একাধিক গ্রুপ/চ্যানেলে এই অ্যাকাউন্টটি ব্যান করা হয়েছে।",
    ),
]

def record_account_health_issue(
    acc_id: int | None,
    issue_key: str,
    label: str,
    reason: str,
    severity: str = "warning",
    detail: str = "",
):
    key = acc_id if acc_id is not None else 0
    account_health_issues.setdefault(key, {})[issue_key] = {
        "key": issue_key,
        "severity": severity,
        "label": label,
        "reason": reason,
        "detail": str(detail or "")[:80],
        "ts": time.time(),
    }

def clear_account_health_issue(acc_id: int | None, issue_key: str):
    key = acc_id if acc_id is not None else 0
    if key in account_health_issues:
        account_health_issues[key].pop(issue_key, None)

def get_account_health_issues(acc_id: int | None, max_age_s: int = 86400) -> list[dict]:
    key = acc_id if acc_id is not None else 0
    now_ts = time.time()
    items = [
        dict(v)
        for v in account_health_issues.get(key, {}).values()
        if (now_ts - v.get("ts", 0)) <= max_age_s
    ]
    items.sort(key=lambda x: (0 if x.get("severity") == "critical" else 1, -x.get("ts", 0)))
    return items

def classify_and_record_account_error(acc_id: int | None, exc: Exception, detail: str = "") -> str | None:
    err_name = type(exc).__name__
    err_upper = str(exc).upper()
    for err_names, tokens, issue_key, severity, label, reason in _HEALTH_ERROR_RULES:
        matched = any(isinstance(exc, getattr(tl_errors, en, ())) for en in err_names)
        if not matched and (err_name in err_names or any(tok in err_upper for tok in tokens)):
            matched = True
        if matched:
            record_account_health_issue(acc_id, issue_key, label, reason, severity=severity, detail=detail)
            return issue_key
    return None

def summarize_spambot_reply(reply_text: str) -> tuple[str, str]:
    raw = re.sub(r"\s+", " ", (reply_text or "").strip())
    low = raw.lower()
    if not raw:
        return "unknown", "⚪ @SpamBot থেকে কোনো উত্তর পাওয়া যায়নি।"
    if any(ok_tok in low for ok_tok in ("good news", "no limits", "free as a bird", "not limited")):
        return "ok", "🟢 @SpamBot: সম্পূর্ণ সুস্থ ও ফ্রি! কোনো স্প্যাম বা গ্রুপ খোলায় রেস্ট্রিকশন নেই।"
    if any(bad_tok in low for bad_tok in ("limited", "harsh response", "spam", "sorry", "ban", "restrict", "block")):
        until_m = re.search(r"until\s+([A-Za-z0-9,:+\-\s]{4,40})", raw, flags=re.I)
        until_hint = f"\n• <b>সীমা থাকবে:</b> <code>{h(until_m.group(1).strip(' .,'))}</code>" if until_m else ""
        snippet = h(raw[:260] + ("..." if len(raw) > 260 else ""))
        return "limited", f"🔴 @SpamBot রেস্ট্রিকশন সনাক্ত হয়েছে!{until_hint}\n• <b>বার্তা:</b> <i>{snippet}</i>"
    snippet = h(raw[:260] + ("..." if len(raw) > 260 else ""))
    return "info", f"ℹ️ @SpamBot: <i>{snippet}</i>"

async def inspect_account_health(acc_id: int | None, force_refresh: bool = False) -> dict:
    """Safely inspects Telegram account health, public group-opening limits, join capacity & recent errors."""
    cached = dict(account_health_cache.get(acc_id, {})) if acc_id else {}
    now_ts = time.time()
    joined_list = dialog_caches.get(acc_id, {}).get("list") if acc_id else None
    joined_cnt = len(joined_list) if isinstance(joined_list, list) else None

    if not acc_id:
        return {"status": "no_account", "connected": False, "joined_count": None, "max_channels": 500, "issues": []}

    uc = user_clients.get(acc_id)
    if uc is None:
        return {
            **cached,
            "status": "offline",
            "connected": False,
            "joined_count": joined_cnt,
            "max_channels": 1000 if cached.get("me_premium") else 500,
            "issues": get_account_health_issues(acc_id),
        }

    if not force_refresh and cached and (now_ts - cached.get("checked_ts", 0)) < 20:
        cached["joined_count"] = joined_cnt if joined_cnt is not None else cached.get("joined_count")
        cached["issues"] = get_account_health_issues(acc_id)
        return cached

    info = {
        "status": "ok",
        "checked_ts": now_ts,
        "connected": False,
        "me_restricted": False,
        "me_deleted": False,
        "me_scam": False,
        "me_fake": False,
        "me_premium": bool(cached.get("me_premium", False)),
        "restriction_reasons": [],
        "public_channels_count": cached.get("public_channels_count"),
        "public_limit_reached": False,
        "public_limit_error": "",
        "joined_count": joined_cnt,
        "max_channels": 500,
        "spambot_summary": cached.get("spambot_summary", ""),
        "spambot_status": cached.get("spambot_status", ""),
        "spambot_checked_ts": cached.get("spambot_checked_ts", 0.0),
    }

    try:
        info["connected"] = bool(uc.is_connected()) if hasattr(uc, "is_connected") else True
    except Exception:
        info["connected"] = True

    if not info["connected"]:
        info["status"] = "offline"
        info["issues"] = get_account_health_issues(acc_id)
        account_health_cache[acc_id] = dict(info)
        return info

    # 1. Inspect official Telegram User flags (restricted / scam / fake / deleted / premium)
    try:
        me = await uc.get_me()
        if me:
            info["me_restricted"] = bool(getattr(me, "restricted", False))
            info["me_deleted"] = bool(getattr(me, "deleted", False))
            info["me_scam"] = bool(getattr(me, "scam", False))
            info["me_fake"] = bool(getattr(me, "fake", False))
            info["me_premium"] = bool(getattr(me, "premium", False))
            info["max_channels"] = 1000 if info["me_premium"] else 500
            reasons = []
            for rr in (getattr(me, "restriction_reason", None) or []):
                plat = getattr(rr, "platform", "") or ""
                rsn = getattr(rr, "reason", "") or ""
                txt_r = getattr(rr, "text", "") or ""
                reasons.append(f"{plat}/{rsn}: {txt_r}".strip(" /: "))
            info["restriction_reasons"] = reasons
            if info["me_restricted"]:
                record_account_health_issue(
                    acc_id, "user_restricted", "টেলিগ্রাম অ্যাকাউন্ট রেস্ট্রিক্টেড (Profile Flag)",
                    "; ".join(reasons) if reasons else "টেলিগ্রাম প্রোফাইলে restricted ফ্ল্যাগ চালু আছে।",
                    severity="critical",
                )
            else:
                clear_account_health_issue(acc_id, "user_restricted")
    except Exception as me_err:
        classify_and_record_account_error(acc_id, me_err, detail="get_me")

    # 2. Live check for total joined dialogs & opening public groups/channels (@username creation capacity)
    if info["joined_count"] is None:
        try:
            d_probe = await uc.get_dialogs(limit=1)
            tot_d = getattr(d_probe, "total", None)
            if tot_d is not None:
                info["joined_count"] = int(tot_d)
        except Exception:
            pass

    try:
        pub_res = await uc(functions.channels.GetAdminedPublicChannelsRequest(check_limit=True))
        pub_chats = getattr(pub_res, "chats", None) or []
        info["public_channels_count"] = len(pub_chats)
        info["public_limit_reached"] = False
        clear_account_health_issue(acc_id, "public_admin_limit")
    except FloodWaitError as fl:
        record_account_rate_limit(
            acc_id, "public_check", fl.seconds, "পাবলিক গ্রুপ-লিমিট চেক",
            "ঘনঘন অ্যাকাউন্ট চেক করায় সাময়িক বিরতি দিয়েছে",
        )
    except Exception as pub_err:
        ikey = classify_and_record_account_error(acc_id, pub_err, detail="পাবলিক গ্রুপ খোলা চেক")
        if ikey == "public_admin_limit":
            info["public_limit_reached"] = True
            info["public_limit_error"] = "পাবলিক গ্রুপ/চ্যানেল তৈরির সীমা পূর্ণ"
        elif ikey:
            info["public_limit_reached"] = True
            info["public_limit_error"] = str(pub_err)[:100]
        else:
            info["public_limit_error"] = str(pub_err)[:100]

    # Compute overall status badge
    issues = get_account_health_issues(acc_id)
    info["issues"] = issues
    max_ch = info["max_channels"]
    if info["me_deleted"] or info["me_restricted"] or any(i["severity"] == "critical" for i in issues):
        info["status"] = "critical"
    elif (
        info["public_limit_reached"]
        or info["me_scam"]
        or info["me_fake"]
        or issues
        or (joined_cnt is not None and joined_cnt >= int(max_ch * 0.9))
    ):
        info["status"] = "warning"
    else:
        info["status"] = "ok"

    account_health_cache[acc_id] = dict(info)
    return info

async def check_spambot_live(acc_id: int | None) -> tuple[str, str]:
    """Queries Telegram's official @SpamBot ONLY when the user explicitly clicks the live check button."""
    if not acc_id:
        return "offline", "🔌 আগে একটি অ্যাকাউন্ট কানেক্ট করুন।"
    uc = user_clients.get(acc_id)
    if uc is None:
        return "offline", "🔌 অ্যাকাউন্ট সংযুক্ত নয় বা অফলাইন।"

    now_ts = time.time()
    cached = account_health_cache.get(acc_id, {})
    if cached.get("spambot_summary") and (now_ts - cached.get("spambot_checked_ts", 0)) < 20:
        return cached.get("spambot_status", "info"), cached["spambot_summary"]

    try:
        sb_ent = await uc.get_entity("SpamBot")
        sent = await uc.send_message(sb_ent, "/start")
        sent_id = getattr(sent, "id", 0) or 0
        reply_text = ""
        for _ in range(9):
            await asyncio.sleep(0.5)
            msgs = await uc.get_messages(sb_ent, limit=3)
            for m in msgs:
                if getattr(m, "id", 0) > sent_id and not getattr(m, "out", False) and (getattr(m, "text", None) or getattr(m, "raw_text", None)):
                    reply_text = getattr(m, "raw_text", None) or getattr(m, "text", "")
                    break
            if reply_text:
                break

        status_code, summary = summarize_spambot_reply(reply_text)
        if status_code == "ok":
            clear_account_health_issue(acc_id, "spambot_limit")
            clear_account_health_issue(acc_id, "peer_flood")
        elif status_code == "limited":
            record_account_health_issue(
                acc_id, "spambot_limit", "@SpamBot স্প্যাম/গ্রুপ রেস্ট্রিকশন",
                re.sub(r"\s+", " ", reply_text)[:180], severity="critical",
            )
        account_health_cache.setdefault(acc_id, {})["spambot_status"] = status_code
        account_health_cache[acc_id]["spambot_summary"] = summary
        account_health_cache[acc_id]["spambot_checked_ts"] = time.time()
        return status_code, summary
    except FloodWaitError as fl:
        record_account_rate_limit(
            acc_id, "spambot", fl.seconds, "@SpamBot চেক",
            "ঘনঘন @SpamBot চেক করায় সাময়িক বিরতি দিয়েছে",
        )
        return "warning", f"⏳ @SpamBot চেক রেট-লিমিটে আছে ({format_duration_bn(fl.seconds)} পর আবার চেষ্টা করুন)।"
    except Exception as sb_err:
        classify_and_record_account_error(acc_id, sb_err, detail="@SpamBot")
        return "warning", f"⚠️ @SpamBot চেক করা যায়নি: <code>{h(sb_err)}</code>"

async def probe_group_creation_status(acc_id: int | None) -> tuple[dict, str, str]:
    """
    Diagnoses WHY a Telegram account cannot open/create groups or pages/channels:
    1. Inspects account health flags, joined capacity (500/1000) & public channel cap (~10/20)
    2. Safely probes CreateChannelRequest (and immediately deletes the temp chat if created)
       to capture exact FloodWait / ChannelsTooMuchError / UserRestrictedError / PeerFloodError
    3. Queries @SpamBot live verdict
    Returns (health_info, spambot_note, probe_verdict_html).
    """
    health_info = await inspect_account_health(acc_id, force_refresh=True)
    if not acc_id:
        return health_info, "", "🔌 আগে একটি টেলিগ্রাম অ্যাকাউন্ট কানেক্ট করুন।"
    uc = user_clients.get(acc_id)
    if uc is None or not health_info.get("connected"):
        return health_info, "", "🔴 অ্যাকাউন্টটি অফলাইন বা সেশন বিচ্ছিন্ন আছে — পুনরায় লগইন করুন।"

    _, sb_note = await check_spambot_live(acc_id)
    health_info = await inspect_account_health(acc_id, force_refresh=False)

    verdict = ""
    try:
        created = await uc(functions.channels.CreateChannelRequest(
            title="Temp Diag Check",
            about="Temporary creation diagnostic",
            megagroup=True,
        ))
        created_chats = getattr(created, "chats", None) or []
        if created_chats:
            try:
                await uc(functions.channels.DeleteChannelRequest(created_chats[0]))
            except Exception:
                pass
        clear_account_health_issue(acc_id, "group_create_flood")
        if health_info.get("public_limit_reached"):
            verdict = (
                "🟡 <b>প্রাইভেট গ্রুপ খোলা যাচ্ছে, কিন্তু পাবলিক গ্রুপ/পেজ সীমা পূর্ণ!</b>\n"
                "• আপনার অ্যাকাউন্টে সর্বোচ্চ সংখ্যক পাবলিক @username গ্রুপ/চ্যানেল (~১০টি) হয়ে গেছে।\n"
                "• সমাধান: প্রাইভেট গ্রুপ খুলুন অথবা পুরোনো কোনো পাবলিক গ্রুপের @username রিমুভ করুন।"
            )
        else:
            verdict = (
                "🟢 <b>লাইভ টেস্ট সফল: নতুন গ্রুপ ও পেজ/চ্যানেল খোলা যাচ্ছে!</b>\n"
                "<i>(টেস্টের জন্য তৈরি টেম্পোরারি গ্রুপটি সাথে সাথেই ডিলিট করা হয়েছে।)</i>"
            )
    except FloodWaitError as fl:
        record_account_rate_limit(
            acc_id, "group_create", fl.seconds, "নতুন গ্রুপ/পেজ খোলা (CreateChannel)",
            "দ্রুত বা বেশি গ্রুপ/চ্যানেল খোলার চেষ্টা করায় টেলিগ্রাম সাময়িক বিরতি দিয়েছে",
        )
        record_account_health_issue(
            acc_id, "group_create_flood", "গ্রুপ/পেজ খোলায় টেলিগ্রাম কুলডাউন",
            f"{format_duration_bn(fl.seconds)} অপেক্ষার পর আবার গ্রুপ/পেজ খোলা যাবে।",
            severity="critical",
        )
        unlock_bst = datetime.fromtimestamp(time.time() + fl.seconds, tz=BST_TZ).strftime("%I:%M %p, %d %b")
        verdict = (
            f"🔴 <b>গ্রুপ/পেজ খোলায় টেলিগ্রাম সাময়িক ব্লক (FloodWait) দিয়েছে!</b>\n"
            f"• <b>অপেক্ষা করতে হবে:</b> <code>{format_duration_bn(fl.seconds)}</code> (খুলবে: <b>{unlock_bst}</b>)\n"
            f"• <b>সমাধান:</b> এই সময় শেষ হওয়া পর্যন্ত নতুন গ্রুপ তৈরি বন্ধ রাখুন অথবা অন্য অ্যাকাউন্ট ব্যবহার করুন।"
        )
    except tl_errors.ChannelsTooMuchError as ctm:
        classify_and_record_account_error(acc_id, ctm, detail="গ্রুপ/পেজ খোলা টেস্ট")
        m_ch = health_info.get("max_channels", 500)
        verdict = (
            f"🔴 <b>অ্যাকাউন্টের সর্বোচ্চ গ্রুপ/চ্যানেল সীমা ({m_ch}টি) পূর্ণ!</b>\n"
            f"• একসাথে অনেক গ্রুপে জয়েন থাকায় টেলিগ্রাম নতুন গ্রুপ/পেজ খুলতে দিচ্ছে না।\n"
            f"• সমাধান: টুলস মেনু থেকে <b>০-ভিডিও</b> বা <b>&lt;৫০ ভিডিও</b> অপ্রয়োজনীয় গ্রুপ লিভ করুন।"
        )
    except tl_errors.ChannelsAdminPublicTooMuchError as cpm:
        classify_and_record_account_error(acc_id, cpm, detail="পাবলিক গ্রুপ/পেজ খোলা টেস্ট")
        verdict = (
            "🔴 <b>পাবলিক গ্রুপ/পেজ (@username) খোলার সীমা পূর্ণ!</b>\n"
            "• আপনার অ্যাকাউন্টে সর্বোচ্চ পাবলিক চ্যানেল/গ্রুপ সংখ্যা পূর্ণ হয়েছে।\n"
            "• সমাধান: পুরোনো কোনো পাবলিক গ্রুপ থেকে @username সরিয়ে প্রাইভেট করুন বা অন্য অ্যাকাউন্ট দিয়ে খুলুন।"
        )
    except Exception as cr_err:
        classify_and_record_account_error(acc_id, cr_err, detail="গ্রুপ/পেজ খোলা টেস্ট")
        err_name = type(cr_err).__name__
        err_low = str(cr_err).lower()
        if "restricted" in err_low or "peer_flood" in err_low or "frozen" in err_low or "too_many" in err_low:
            verdict = (
                f"🔴 <b>টেলিগ্রাম এই অ্যাকাউন্টে গ্রুপ/পেজ খোলা সীমিত করেছে!</b>\n"
                f"• <b>কারণ:</b> <code>{h(err_name)}: {h(str(cr_err)[:140])}</code>\n"
                f"• <b>সমাধান:</b> নিচের @SpamBot রিপোর্ট দেখুন — নতুন/স্প্যাম-ফ্ল্যাগড অ্যাকাউন্টে কিছুদিন স্বাভাবিক চ্যাট করার পর অথবা @SpamBot-এ আপিল করে এটি ঠিক হয়।"
            )
        else:
            verdict = (
                f"⚠️ <b>গ্রুপ/পেজ খোলা যাচ্ছে না:</b> <code>{h(err_name)}</code>\n"
                f"• বিস্তারিত: <code>{h(str(cr_err)[:160])}</code>"
            )

    health_info = await inspect_account_health(acc_id, force_refresh=False)
    return health_info, sb_note, verdict

def build_rate_limit_text_and_buttons(
    prof_key: str,
    health_info: dict | None = None,
    spambot_note: str = "",
    group_probe_note: str = "",
) -> tuple[str, list]:
    profile = get_profile(prof_key)
    acc_id = profile.get("active_account_id")
    active, expired = get_account_rate_limit_entries(acc_id)
    now_str = now_bst_str()

    if health_info is None:
        cached_h = dict(account_health_cache.get(acc_id, {})) if acc_id else {}
        joined_list = dialog_caches.get(acc_id, {}).get("list") if acc_id else None
        issues = get_account_health_issues(acc_id)
        max_ch = 1000 if cached_h.get("me_premium") else 500
        status = "no_account" if not acc_id else ("offline" if acc_id not in user_clients else cached_h.get("status", "ok"))
        if issues and status == "ok":
            status = "critical" if any(i["severity"] == "critical" for i in issues) else "warning"
        health_info = {
            **cached_h,
            "status": status,
            "connected": bool(acc_id and acc_id in user_clients),
            "joined_count": len(joined_list) if isinstance(joined_list, list) else cached_h.get("joined_count"),
            "max_channels": max_ch,
            "issues": issues,
        }

    lines = [
        f"⏳ <b>রেট-লিমিট ও অ্যাকাউন্ট হেলথ স্ট্যাটাস</b>\n",
        f"👤 <b>অ্যাকাউন্ট:</b> {get_account_badge(profile)}",
        f"🕒 <b>বর্তমান সময়:</b> <code>{now_str}</code>\n",
    ]

    if active:
        lines.append(f"🔴 <b>বর্তমানে <code>{len(active)}</code> টি সক্রিয় রেট-লিমিট চলছে:</b>\n")
        for idx, item in enumerate(active, 1):
            start_bst = datetime.fromtimestamp(item["started_ts"], tz=BST_TZ).strftime("%I:%M:%S %p")
            if item.get("sticky"):
                lines.append(
                    f"{idx}. 🚫 <b>{h(item['label'])}</b>\n"
                    f"• <b>সময়সীমা:</b> চ্যানেল সংখ্যা কমানো পর্যন্ত\n"
                    f"• <b>কী জন্য দিছে:</b> {h(item['reason'])}\n"
                    f"• <b>সনাক্তের সময়:</b> <code>{start_bst}</code>"
                )
            else:
                unlock_bst = datetime.fromtimestamp(item["until_ts"], tz=BST_TZ).strftime("%I:%M:%S %p")
                total_txt = format_duration_bn(item.get("total_seconds", item["remaining_seconds"]))
                rem_txt = format_duration_bn(item["remaining_seconds"])
                det = f"\n• <b>লিংক/গ্রুপ:</b> <code>{h(item['detail'])}</code>" if item.get("detail") else ""
                lines.append(
                    f"{idx}. ⏳ <b>{h(item['label'])}</b>\n"
                    f"• <b>কতোক্ষন দিছে (মোট):</b> <code>{total_txt}</code>\n"
                    f"• <b>থাকবে কতোক্ষন (বাকি):</b> <code>{rem_txt}</code> (খুলবে: <b>{unlock_bst}</b>)\n"
                    f"• <b>শুরু হয়েছিল:</b> <code>{start_bst}</code>\n"
                    f"• <b>কী জন্য দিছে:</b> {h(item['reason'])}{det}"
                )
    else:
        lines.append(
            "🟢 <b>বর্তমানে এই অ্যাকাউন্টে কোনো সক্রিয় রেট-লিমিট নেই!</b>\n"
            "আপনি এখন স্বাভাবিকভাবে ফরোয়ার্ড, গ্রুপ স্ক্যান এবং লিংক খুজা চালাতে পারবেন।"
        )

    if acc_id and acc_id in account_pace_delay:
        lines.append(f"\n⚡ <b>বর্তমান নিরাপদ ব্যাচ বিরতি:</b> <code>{account_pace_delay[acc_id]:.1f}s</code>")

    # ---- Account Health & Group-Opening / Restriction Diagnostics ----
    lines.append("\n🩺 <b>অ্যাকাউন্ট হেলথ ও রেস্ট্রিকশন চেক:</b>")
    st_code = health_info.get("status", "ok")
    if st_code == "no_account":
        lines.append("• 🔌 কোনো অ্যাকাউন্ট কানেক্ট করা নেই। অ্যাকাউন্ট কানেক্ট করলে গ্রুপ খোলা ও রেস্ট্রিকশন স্ট্যাটাস দেখা যাবে।")
    elif st_code == "offline":
        lines.append("• 🔴 <b>অবস্থা:</b> সংযোগ বিচ্ছিন্ন বা সেশন অফলাইন (পুনরায় /login দিয়ে কানেক্ট করুন)")
    else:
        st_badge = (
            "🔴 <b>সমস্যা / রেস্ট্রিকশন সনাক্ত হয়েছে</b>" if st_code == "critical"
            else "🟡 <b>সতর্কতা আছে</b>" if st_code == "warning"
            else "🟢 <b>সুস্থ ও স্বাভাবিক</b>"
        )
        tier_txt = "Premium" if health_info.get("me_premium") else "Standard (Free)"
        lines.append(f"• <b>সামগ্রিক অবস্থা:</b> {st_badge} [<code>{tier_txt}</code>]")

        # Public group/channel opening status
        if health_info.get("public_limit_reached"):
            pub_err = health_info.get("public_limit_error") or "সীমা পূর্ণ বা রেস্ট্রিক্টেড"
            lines.append(f"• <b>পাবলিক গ্রুপ/চ্যানেল খোলা:</b> 🔴 {h(pub_err)}")
        elif health_info.get("public_channels_count") is not None:
            p_max = 20 if health_info.get("me_premium") else 10
            p_cnt = health_info["public_channels_count"]
            lines.append(f"• <b>পাবলিক গ্রুপ/চ্যানেল খোলা:</b> 🟢 খোলা যাবে (চালু পাবলিক: <code>{p_cnt}/~{p_max}</code>টি)")
        else:
            lines.append("• <b>পাবলিক গ্রুপ/চ্যানেল খোলা:</b> ℹ️ রিফ্রেশ চাপলে লাইভ যাচাই হবে")

        # Joined groups/channels capacity (500 / 1000 cap)
        j_cnt = health_info.get("joined_count")
        m_ch = health_info.get("max_channels", 500)
        if j_cnt is not None:
            j_icon = "🔴 পূর্ণ" if j_cnt >= m_ch else ("🟡 প্রায় পূর্ণ" if j_cnt >= int(m_ch * 0.9) else "🟢 স্বাভাবিক")
            lines.append(f"• <b>গ্রুপে জয়েন/খোলার ধারণক্ষমতা:</b> {j_icon} (<code>{j_cnt} / {m_ch}</code>টি গ্রুপ-চ্যানেল)")

        # Account restriction/scam/deleted flags
        flags = []
        if health_info.get("me_deleted"):
            flags.append("⛔ Deleted/Ban")
        if health_info.get("me_restricted"):
            r_list = health_info.get("restriction_reasons") or []
            r_desc = ", ".join(r_list) if r_list else "Restricted"
            flags.append(f"🚫 {h(r_desc)}")
        if health_info.get("me_scam"):
            flags.append("⚠️ Scam মার্ক")
        if health_info.get("me_fake"):
            flags.append("⚠️ Fake মার্ক")
        lines.append(f"• <b>অফিশিয়াল অ্যাকাউন্ট ফ্ল্যাগ:</b> {' | '.join(flags) if flags else '🟢 পরিষ্কার (কোনো ব্যান/স্ক্যাম ফ্ল্যাগ নেই)'}")

    issues = health_info.get("issues") or []
    if issues:
        lines.append("\n🚨 <b>সনাক্তকৃত ঝামেলা / রেস্ট্রিকশন তালিকা:</b>")
        for idx_i, iss in enumerate(issues[:5], 1):
            ic = "🔴" if iss.get("severity") == "critical" else "🟡"
            det_i = f" (<code>{h(iss['detail'])}</code>)" if iss.get("detail") else ""
            t_str = datetime.fromtimestamp(iss["ts"], tz=BST_TZ).strftime("%I:%M %p")
            lines.append(f"{idx_i}. {ic} <b>{h(iss['label'])}</b>{det_i} [{t_str}]\n   ↳ {h(iss['reason'])}")

    if group_probe_note:
        lines.append(f"\n🧪 <b>গ্রুপ/পেজ খোলা লাইভ ডায়াগনস্টিক:</b>\n{group_probe_note}")

    sb_display = spambot_note or health_info.get("spambot_summary") or ""
    if sb_display:
        lines.append(f"\n🛡️ <b>@SpamBot যাচাই:</b>\n{sb_display}")
    elif st_code not in ("no_account", "offline"):
        lines.append("\n💡 <i>গ্রুপ/পেজ কেন খোলা যাচ্ছে না বা স্প্যাম-রেস্ট্রিকশন আছে কিনা তা সরাসরি যাচাই করতে নিচের <b>🧪 গ্রুপ/পেজ খোলা টেস্ট</b> বা <b>🛡️ @SpamBot চেক</b> চাপুন।</i>")

    if expired:
        lines.append("\n📜 <b>সাম্প্রতিক শেষ হওয়া রেট-লিমিটসমূহ:</b>")
        for item in expired[:3]:
            st_bst = datetime.fromtimestamp(item["started_ts"], tz=BST_TZ).strftime("%I:%M %p")
            tot_txt = format_duration_bn(item.get("total_seconds", 0))
            lines.append(
                f"• ✅ <b>{h(item['label'])}</b> (<code>{tot_txt}</code>, {st_bst}) — {h(item['reason'])}"
            )

    btns = [
        [Button.inline("🧪 গ্রুপ/পেজ কেন খোলা যাচ্ছে না (লাইভ চেক)", f"rl_grp:{prof_key}".encode())],
        [
            Button.inline("🔄 সময় ও হেলথ রিফ্রেশ", f"rl:{prof_key}".encode()),
            Button.inline("🛡️ @SpamBot লাইভ চেক", f"rl_sb:{prof_key}".encode()),
        ],
        [Button.inline("👤 অন্য অ্যাকাউন্ট নির্বাচন / সুইচ", f"acc:{prof_key}".encode())],
        [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
    ]
    return "\n".join(lines), btns

async def wait_out_flood(
    acc_id: int | None,
    seconds: int,
    *,
    reply_chat_id: int | None = None,
    status_msg_id: int | None = None,
    prof_key: str = "",
    copied: int = 0,
    should_stop_fn=None,
    bucket: str = "forward",
    label: str = "ভিডিও ব্যাচ ফরোয়ার্ড",
    reason: str = "একটানা দ্রুত অনেক ভিডিও ফরোয়ার্ড করায় টেলিগ্রাম স্প্যাম-গার্ড সাময়িক বিরতি দিয়েছে",
    detail: str = "",
):
    """
    Waits out Telegram FloodWait safely in cancelable 2s steps, bumps adaptive pacing,
    records exact rate-limit duration/expiry/reason, and updates UI live.
    """
    now_ts = time.time()
    target_ts = now_ts + max(1, seconds) + 2
    record_account_rate_limit(acc_id, bucket, seconds, label, reason, detail=detail)
    if acc_id:
        account_flood_until[acc_id] = max(account_flood_until.get(acc_id, 0.0), target_ts)
        cur_pace = account_pace_delay.get(acc_id, 1.5)
        account_pace_delay[acc_id] = min(max(cur_pace * 1.5, 2.8), 6.0)

    last_ui = 0.0
    while True:
        if should_stop_fn and should_stop_fn():
            return
        rem = int(target_ts - time.time())
        if rem <= 0:
            break

        now_m = time.monotonic()
        if reply_chat_id and status_msg_id and (now_m - last_ui >= (45.0 if rem > 90 else 15.0)):
            last_ui = now_m
            unlock_dt = datetime.fromtimestamp(target_ts, tz=BST_TZ).strftime("%I:%M %p")
            mins, secs = divmod(rem, 60)
            dur_txt = f"{mins} মিনিট {secs} সেকেন্ড" if mins else f"{secs} সেকেন্ড"
            stop_cb = f"stop:{prof_key}:{acc_id}".encode("utf-8") if (prof_key and acc_id is not None) else f"stop:{prof_key}".encode("utf-8")
            if len(stop_cb) > 64:
                stop_cb = f"stop:{prof_key}".encode("utf-8")
            btns = [[Button.inline("🛑 সিঙ্ক বন্ধ করুন (Stop)", stop_cb)]]
            if prof_key:
                btns.append([Button.inline("👤 অন্য অ্যাকাউন্ট দিয়ে চালাতে চাপুন", f"acc:{prof_key}".encode())])
            try:
                await safe_edit_by_id(
                    reply_chat_id,
                    status_msg_id,
                    f"⏳ <b>টেলিগ্রাম স্প্যাম-গার্ড বিরতি (অটো চলবে)</b>\n\n"
                    f"📥 একটানা দ্রুত ফরোয়ার্ডের কারণে টেলিগ্রাম সার্ভার এই অ্যাকাউন্টটিকে সাময়িক বিরতি দিয়েছে।\n"
                    f"🕒 <b>বাকি সময়:</b> <code>{dur_txt}</code> (অটো চালু হবে: <b>{unlock_dt}</b>)\n"
                    f"✅ এখন পর্যন্ত ফরোয়ার্ড হয়েছে: <code>{copied}</code> টি ভিডিও\n\n"
                    f"💡 <i>বট বন্ধ হয়নি—সময় শেষ হলেই ঠিক এখান থেকেই আবার শুরু হবে! চাইলে নিচ থেকে অন্য অ্যাকাউন্ট ব্যবহার করতে পারেন।</i>",
                    buttons=btns,
                )
            except MessageNotModifiedError:
                pass
            except Exception:
                pass

        await asyncio.sleep(min(2.0, max(0.2, target_ts - time.time())))

def make_sync_key(prof_key: str, acc_id: int | None = None) -> str:
    prof_key = str(prof_key)
    return f"{prof_key}:{acc_id}" if acc_id is not None else prof_key

def get_active_sync(prof_key: str, acc_id: int | None = None) -> dict:
    sync_key = make_sync_key(prof_key, acc_id)
    if sync_key not in active_syncs:
        active_syncs[sync_key] = {
            "running": False,
            "should_stop": False,
            "copied": 0,
            "scanned": 0,
            "task": None,
            "chat_id": None,
            "msg_id": None,
            "prof_key": str(prof_key),
            "acc_id": acc_id,
        }
    return active_syncs[sync_key]

def list_running_syncs_for_profile(prof_key: str) -> list[tuple[str, dict]]:
    pk_str = str(prof_key)
    prefix = f"{pk_str}:"
    return [
        (k, st)
        for k, st in list(active_syncs.items())
        if st.get("running") and (k == pk_str or k.startswith(prefix))
    ]

def trigger_sync_stop(prof_key: str, sender_id: int | None = None, chat_id: int | None = None, target_acc_id: int | None = None) -> tuple[bool, str]:
    """Immediately signals and cancels an active bulk sync task for prof_key (and optional target_acc_id)."""
    candidates: list[str] = []
    if target_acc_id is not None:
        candidates.append(make_sync_key(prof_key, target_acc_id))
    for k, _ in list_running_syncs_for_profile(prof_key):
        if k not in candidates:
            candidates.append(k)
    if str(prof_key) not in candidates:
        candidates.append(str(prof_key))
    if sender_id is not None and str(sender_id) not in candidates:
        candidates.append(str(sender_id))
    if chat_id is not None and str(chat_id) not in candidates:
        candidates.append(str(chat_id))
    for k, st in list(active_syncs.items()):
        if st.get("running") and k not in candidates:
            candidates.append(k)

    stopped_any = False
    matched_prof = str(prof_key)
    for k in candidates:
        st = active_syncs.get(k)
        if not st or not st.get("running"):
            continue
        st_pk = str(st.get("prof_key") or k.split(":", 1)[0])
        if k != str(prof_key) and not k.startswith(f"{prof_key}:") and sender_id is not None:
            prof = app_state.get("profiles", {}).get(st_pk, {})
            if str(prof.get("active_account_id")) != str(sender_id) and str(st.get("chat_id")) != str(chat_id):
                continue
        st["should_stop"] = True
        task = st.get("task")
        if task and not task.done():
            task.cancel()
        logger.info(f"🛑 Stop triggered immediately for profile [{k}] (by {sender_id})")
        matched_prof = st_pk
        stopped_any = True
        if target_acc_id is not None or k == str(prof_key):
            return True, matched_prof
    return stopped_any, matched_prof

# ==================== MEDIA FILTER & FINGERPRINT ====================

_BN_DIGITS_TRANS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_EN_TO_BN_TRANS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")

def format_filter_duration_label(secs: int) -> str:
    secs = max(0, int(secs or 0))
    if secs == 0:
        return "বন্ধ (সব)"
    if secs < 60:
        return f"{secs} সেকেন্ড".translate(_EN_TO_BN_TRANS)
    hrs, rem = divmod(secs, 3600)
    mins, s = divmod(rem, 60)
    parts = []
    if hrs:
        parts.append(f"{hrs} ঘ.")
    if mins:
        parts.append(f"{mins} মি.")
    if s:
        parts.append(f"{s} সে.")
    if len(parts) == 1 and mins and not hrs and not s:
        return f"{mins} মিনিট".translate(_EN_TO_BN_TRANS)
    return " ".join(parts).translate(_EN_TO_BN_TRANS)

def parse_duration_input(raw_text: str) -> int | None:
    """Parses user duration input like '45', '45s', '2m', '1:30', '১ মিনিট', '0' into integer seconds."""
    if not raw_text:
        return None
    s = raw_text.strip().translate(_BN_DIGITS_TRANS).lower()
    if s in ("0", "off", "none", "বন্ধ", "না", "সব"):
        return 0
    if re.fullmatch(r"\d{1,3}:\d{1,2}(:\d{1,2})?", s):
        segs = [int(x) for x in s.split(":")]
        if len(segs) == 2:
            total = segs[0] * 60 + segs[1]
        else:
            total = segs[0] * 3600 + segs[1] * 60 + segs[2]
        return min(total, 86400) if total >= 0 else None

    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(s|sec|secs|second|seconds|সে|সেকেন্ড|m|min|mins|minute|minutes|মি|মিনিট|h|hr|hrs|hour|hours|ঘ|ঘণ্টা|ঘন্টা)?", s)
    if not m:
        return None
    val = float(m.group(1))
    unit = (m.group(2) or "s").lower()
    if unit.startswith(("h", "ঘ")):
        secs = int(round(val * 3600))
    elif unit.startswith(("m", "মি")):
        secs = int(round(val * 60))
    else:
        secs = int(round(val))
    if secs < 0 or secs > 86400:
        return None
    return secs

def get_video_duration_seconds(message) -> float:
    """Extracts video duration in seconds from Telethon message document/video attributes."""
    if not message:
        return 0.0
    for doc_src in (getattr(message, "document", None), getattr(getattr(message, "media", None), "document", None)):
        attrs = getattr(doc_src, "attributes", None) if doc_src else None
        if attrs:
            # Prioritize explicit Video attribute over generic/audio attributes
            for ordered in (
                [a for a in attrs if isinstance(a, types.DocumentAttributeVideo)],
                [a for a in attrs if not isinstance(a, types.DocumentAttributeVideo)],
            ):
                for a in ordered:
                    dur = getattr(a, "duration", None)
                    if dur is not None:
                        try:
                            return max(0.0, float(dur))
                        except (TypeError, ValueError):
                            pass
    vid = getattr(message, "video", None)
    if vid is not None:
        for a in getattr(vid, "attributes", None) or []:
            dur = getattr(a, "duration", None)
            if dur is not None:
                try:
                    return max(0.0, float(dur))
                except (TypeError, ValueError):
                    pass
    f_dur = getattr(getattr(message, "file", None), "duration", None)
    if f_dur is not None:
        try:
            return max(0.0, float(f_dur))
        except (TypeError, ValueError):
            pass
    return 0.0

def parse_keyword_list_input(raw_text: str) -> list[str]:
    """Parses comma/newline separated blocked keywords ('0' or 'clear' -> empty list)."""
    if not raw_text:
        return []
    cleaned = raw_text.strip()
    if cleaned.lower() in ("0", "clear", "off", "none", "রিসেট", "বন্ধ"):
        return []
    parts = [p.strip().lower() for p in re.split(r"[,;\n|]+", cleaned)]
    seen: list[str] = []
    for p in parts:
        if p and p not in seen:
            seen.append(p[:48])
    return seen[:30]

def message_matches_any_keyword(message, keywords: list[str], extra_text: str = "") -> str | None:
    """Returns matched keyword if caption, document filename, or extra_text contains any keyword."""
    if not keywords:
        return None
    haystacks = []
    if extra_text:
        haystacks.append(str(extra_text))
    if message is not None:
        haystacks.extend([
            getattr(message, "raw_text", None) or getattr(message, "text", None) or "",
            getattr(getattr(message, "file", None), "name", None) or "",
        ])
        doc = getattr(message, "document", None) or getattr(getattr(message, "media", None), "document", None)
        if doc:
            for a in getattr(doc, "attributes", None) or []:
                if isinstance(a, types.DocumentAttributeFilename) and getattr(a, "file_name", None):
                    haystacks.append(a.file_name)
    combined = " ".join(haystacks).lower()
    if not combined.strip():
        return None
    for kw in keywords:
        k = str(kw or "").strip().lower()
        if k and k in combined:
            return k
    return None

def message_matches_blocked_keyword(message, blocked_keywords: list[str]) -> str | None:
    """Returns matched blocked keyword if caption or document filename contains it (case-insensitive)."""
    return message_matches_any_keyword(message, blocked_keywords) if message else None

def format_chat_address(ent, chat_id: int, profile: dict | None = None) -> str:
    """Returns a shareable group/channel address (t.me/username, saved invite link, or t.me/c/... ID link)."""
    uname = getattr(ent, "username", None) if ent is not None else None
    if not uname and ent is not None:
        for uobj in getattr(ent, "usernames", None) or []:
            if getattr(uobj, "active", True) and getattr(uobj, "username", None):
                uname = uobj.username
                break
    if uname:
        return f"https://t.me/{uname} (@{uname})"

    pid = normalize_peer_id(ent, fallback_id=chat_id) if ent is not None else int(chat_id or 0)
    canon = to_canonical_id(pid)
    if profile:
        for aj in profile.get("auto_joined_groups", []) or []:
            if to_canonical_id(aj.get("id", 0)) == canon and aj.get("link"):
                return str(aj["link"])
    if str(pid).startswith("-100") and canon:
        return f"https://t.me/c/{canon} (ID: {pid})"
    return f"ID: {pid}"

def get_video_resolution_tuple(message) -> tuple[int, int]:
    """Extracts (width, height) from video attributes without downloading."""
    if not message:
        return 0, 0
    for doc_src in (getattr(message, "document", None), getattr(getattr(message, "media", None), "document", None)):
        if doc_src and getattr(doc_src, "attributes", None):
            for a in doc_src.attributes:
                if hasattr(a, "w") and hasattr(a, "h"):
                    return int(getattr(a, "w", 0) or 0), int(getattr(a, "h", 0) or 0)
    return 0, 0

def message_has_external_link(message) -> bool:
    """Returns True if message caption contains promotional URLs, t.me links, or @mentions."""
    txt = getattr(message, "raw_text", None) or getattr(message, "text", None) or ""
    if txt and re.search(r"(?:https?://|t\.me/|telegram\.me/|@\w{3,})", txt, re.IGNORECASE):
        return True
    for ent in getattr(message, "entities", None) or []:
        if isinstance(ent, (types.MessageEntityUrl, types.MessageEntityTextUrl, types.MessageEntityMention)):
            return True
    return False

_NON_FILE_MEDIA_TYPES = tuple(
    t for t in (
        getattr(types, "MessageMediaEmpty", None),
        getattr(types, "MessageMediaWebPage", None),
        getattr(types, "MessageMediaPoll", None),
        getattr(types, "MessageMediaGeo", None),
        getattr(types, "MessageMediaGeoLive", None),
        getattr(types, "MessageMediaVenue", None),
        getattr(types, "MessageMediaContact", None),
        getattr(types, "MessageMediaDice", None),
        getattr(types, "MessageMediaGame", None),
        getattr(types, "MessageMediaInvoice", None),
        getattr(types, "MessageMediaUnsupported", None),
        getattr(types, "MessageMediaStory", None),
        getattr(types, "MessageMediaGiveaway", None),
        getattr(types, "MessageMediaGiveawayResults", None),
    ) if t is not None
)

def is_eligible_media(message, profile: dict) -> bool:
    media_obj = getattr(message, "media", None) if message else None
    if not message or not media_obj:
        return False
    if _NON_FILE_MEDIA_TYPES and isinstance(media_obj, _NON_FILE_MEDIA_TYPES):
        return False
    # Always skip Telegram stickers (.webm / .tgs / .webp / custom emoji) in ALL modes
    if is_sticker_message(message):
        return False

    fsize = getattr(getattr(message, "file", None), "size", 0) or 0
    max_mb = int(profile.get("max_video_mb", 0) or 0)
    if max_mb > 0 and fsize > max_mb * 1024 * 1024:
        return False

    if profile.get("skip_link_videos", False) and message_has_external_link(message):
        return False

    blocked_kws = profile.get("blocked_keywords") or []
    if blocked_kws and message_matches_blocked_keyword(message, blocked_kws):
        return False

    if profile.get("require_keywords_enabled", False):
        req_kws = profile.get("required_keywords") or []
        if req_kws:
            cid = getattr(message, "chat_id", None) or 0
            canon_cid = to_canonical_id(cid) if cid else 0
            src_titles = profile.get("source_titles", {}) or {}
            src_title_hint = (
                src_titles.get(str(cid), "")
                or src_titles.get(str(canon_cid), "")
                or src_titles.get(f"-100{canon_cid}", "")
            )
            if not src_title_hint:
                for _cfg in (profile.get("account_configs") or {}).values():
                    if isinstance(_cfg, dict):
                        _ct = _cfg.get("source_titles") or {}
                        src_title_hint = _ct.get(str(cid), "") or _ct.get(str(canon_cid), "") or _ct.get(f"-100{canon_cid}", "")
                        if src_title_hint:
                            break
            if not message_matches_any_keyword(message, req_kws, extra_text=src_title_hint):
                return False

    is_vid = is_video_message(message)
    m_filter = profile.get("media_filter", "video_only")
    if m_filter != "all_media":
        if not is_vid:
            return False
    elif not is_vid:
        has_sendable = bool(
            getattr(message, "photo", None)
            or getattr(message, "document", None)
            or getattr(message, "video", None)
            or getattr(message, "video_note", None)
            or getattr(message, "audio", None)
            or getattr(message, "voice", None)
            or getattr(message, "gif", None)
            or isinstance(media_obj, (types.MessageMediaPhoto, types.MessageMediaDocument))
        )
        if not has_sendable:
            return False

    if is_vid:
        min_mb = int(profile.get("min_video_mb", 0) or 0)
        if min_mb > 0 and fsize > 0 and fsize < min_mb * 1024 * 1024:
            return False

        min_dur = int(profile.get("min_duration_sec", 0) or 0)
        max_dur = int(profile.get("max_duration_sec", 0) or 0)
        if min_dur > 0 or max_dur > 0:
            dur = get_video_duration_seconds(message)
            if min_dur > 0 and dur < min_dur:
                return False
            if max_dur > 0 and dur > max_dur:
                return False

        min_q = int(profile.get("min_video_quality", 0) or 0)
        if min_q > 0:
            w, h_px = get_video_resolution_tuple(message)
            if w > 16 and h_px > 16 and min(w, h_px) < min_q:
                return False

    return True

def get_media_fingerprint(message) -> str:
    if not message or not message.media:
        return ""
    if getattr(message, "document", None):
        doc = message.document
        for attr in getattr(doc, "attributes", []):
            if hasattr(attr, "duration") and hasattr(attr, "w"):
                return f"vid_{doc.size}_{attr.duration}_{attr.w}_{attr.h}"
        return f"doc_{doc.id}_{doc.size}"
    if getattr(message, "video", None):
        v = message.video
        return f"v_{v.id}_{v.size}"
    if getattr(message, "photo", None):
        p = message.photo
        return f"ph_{p.id}"
    if getattr(message, "file", None):
        return f"f_{message.file.size}_{getattr(message.file, 'name', '')}"
    return ""

def safe_caption_and_entities(message, caption_mode: str, watermark: str = ""):
    """Extract caption within Telegram's 1024-char limit supporting original, append-watermark, or clean modes."""
    if caption_mode == "none":
        return None, None
    raw = (getattr(message, "message", None) or "").strip()
    wm = str(watermark or "").strip()
    entities = getattr(message, "entities", None)

    if caption_mode == "append" and wm:
        if not raw:
            return wm[:1020], None
        suffix = f"\n\n{wm}"
        max_orig = max(0, 1020 - len(suffix))
        if len(raw) <= max_orig:
            return raw + suffix, entities
        trimmed = raw[:max(0, max_orig - 3)] + "..." if max_orig > 3 else raw[:max_orig]
        valid_entities = [e for e in entities if (e.offset + e.length) <= len(trimmed)] if entities else None
        return trimmed + suffix, valid_entities or None

    if caption_mode != "original":
        return None, None
    if not raw:
        return None, None
    if len(raw) <= 1020:
        return raw, entities
    truncated = raw[:1017] + "..."
    valid_entities = None
    if entities:
        valid_entities = [e for e in entities if (e.offset + e.length) <= 1017]
    return truncated, valid_entities or None

def extract_mp4_metadata(filepath: Path) -> tuple[int, int, float]:
    """Zero-RAM seek-based MP4 mvhd/tkhd parser returning exact (width, height, duration) including rotation."""
    try:
        file_size = filepath.stat().st_size
        duration = 0.0
        tracks = []

        def walk(f, start: int, end: int):
            nonlocal duration
            pos = start
            while pos + 8 <= end:
                f.seek(pos)
                hdr_bytes = f.read(8)
                if len(hdr_bytes) < 8:
                    break
                size, btype = struct.unpack(">I4s", hdr_bytes)
                hdr = 8
                if size == 1:
                    ext = f.read(8)
                    if len(ext) < 8:
                        break
                    size = struct.unpack(">Q", ext)[0]
                    hdr = 16
                elif size == 0:
                    size = end - pos
                if size < hdr or pos + size > end:
                    break
                body_start, body_end = pos + hdr, pos + size
                if btype in (b"moov", b"trak"):
                    walk(f, body_start, body_end)
                elif btype == b"mvhd" and body_end - body_start >= 20:
                    f.seek(body_start)
                    buf = f.read(min(36, body_end - body_start))
                    ver = buf[0]
                    if ver == 0 and len(buf) >= 20:
                        ts, dur = struct.unpack(">II", buf[12:20])
                        if ts:
                            duration = max(duration, dur / ts)
                    elif ver == 1 and len(buf) >= 32:
                        ts, dur = struct.unpack(">IQ", buf[20:32])
                        if ts:
                            duration = max(duration, dur / ts)
                elif btype == b"tkhd" and body_end - body_start >= 84:
                    f.seek(body_start)
                    buf = f.read(min(100, body_end - body_start))
                    ver = buf[0]
                    off = 88 if ver == 1 else 76
                    mat_off = 44 if ver == 1 else 32
                    if len(buf) >= off + 8:
                        a, b, _, c, d = struct.unpack(">iiiii", buf[mat_off:mat_off + 20])
                        w_raw, h_raw = struct.unpack(">II", buf[off:off + 8])
                        w = int(round(w_raw / 65536.0))
                        h = int(round(h_raw / 65536.0))
                        if w > 1 and h > 1:
                            angle = abs(round(math.degrees(math.atan2(b / 65536.0, a / 65536.0))))
                            if angle in (90, 270):
                                w, h = h, w
                            tracks.append((w, h))
                pos += size

        with open(filepath, "rb") as f:
            walk(f, 0, file_size)
        if tracks:
            return tracks[0][0], tracks[0][1], duration
    except Exception as e:
        logger.debug(f"MP4 box parse fallback: {e}")

    # Optional hachoir fallback for MKV / WebM / AVI
    try:
        from hachoir.parser import createParser
        from hachoir.metadata import extractMetadata
        parser = createParser(str(filepath))
        if parser:
            with parser:
                meta = extractMetadata(parser)
                if meta:
                    w = meta.get("width") if meta.has("width") else 0
                    h = meta.get("height") if meta.has("height") else 0
                    dur = meta.get("duration").total_seconds() if meta.has("duration") else 0.0
                    if w > 1 and h > 1:
                        return int(w), int(h), float(dur)
    except Exception:
        pass
    return 0, 0, 0.0

def build_video_attributes(message, downloaded_path: Path | None = None):
    """
    Constructs exact non-zoomed video attributes preserving original aspect ratio and duration.
    Prevents Telethon's 1x1 square zoom bug completely.
    """
    orig_w, orig_h, orig_dur = 0, 0, 0.0
    round_msg = False
    nosound = False
    orig_name = None

    if getattr(message, "document", None) and getattr(message.document, "attributes", None):
        for a in message.document.attributes:
            if isinstance(a, types.DocumentAttributeVideo):
                orig_w = getattr(a, "w", 0) or 0
                orig_h = getattr(a, "h", 0) or 0
                orig_dur = float(getattr(a, "duration", 0) or 0)
                round_msg = bool(getattr(a, "round_message", False))
                nosound = bool(getattr(a, "nosound", False))
            elif isinstance(a, types.DocumentAttributeFilename):
                orig_name = getattr(a, "file_name", None)

    final_w, final_h, final_dur = orig_w, orig_h, orig_dur
    # If source metadata was invalid (e.g. 1x1 or missing) and we have the file, measure real native dimensions!
    if (final_w <= 16 or final_h <= 16 or final_dur <= 0) and downloaded_path and downloaded_path.exists():
        rw, rh, rdur = extract_mp4_metadata(downloaded_path)
        if rw > 16 and rh > 16 and (final_w <= 16 or final_h <= 16):
            final_w, final_h = rw, rh
        if rdur > 0 and final_dur <= 0:
            final_dur = rdur

    attrs = []
    if final_w > 16 and final_h > 16:
        attrs.append(types.DocumentAttributeVideo(
            duration=final_dur,
            w=final_w,
            h=final_h,
            round_message=round_msg,
            supports_streaming=True,
            nosound=nosound,
        ))
    if orig_name:
        attrs.append(types.DocumentAttributeFilename(file_name=orig_name))
    elif downloaded_path:
        attrs.append(types.DocumentAttributeFilename(file_name=downloaded_path.name))
    return attrs or None, (final_w, final_h)

# ==================== LEAVE RETRY, BANNED AUTO-CLEANER & BULK MUTE ====================

async def mute_single_chat(uc: TelegramClient, ent, mute: bool = True) -> bool:
    """Applies mute/unmute notification settings cleanly to a single Telegram chat/channel."""
    if uc is None or ent is None:
        return False
    mute_dt = datetime(2038, 1, 1, tzinfo=timezone.utc) if mute else datetime.fromtimestamp(0, tz=timezone.utc)
    settings = types.InputPeerNotifySettings(silent=bool(mute), mute_until=mute_dt)
    try:
        peer = await uc.get_input_entity(ent) if not isinstance(ent, (types.InputNotifyPeer, types.InputPeerChannel, types.InputPeerChat)) else ent
        await uc(functions.account.UpdateNotifySettingsRequest(
            peer=types.InputNotifyPeer(peer=peer),
            settings=settings,
        ))
        return True
    except FloodWaitError:
        raise
    except Exception as e:
        logger.debug(f"mute_single_chat warning ({mute}): {e}")
        return False

async def leave_chat_verified(
    uc: TelegramClient,
    ent,
    acc_id: int | None = None,
    label: str = "",
    defer_on_fail: bool = True,
) -> bool:
    """
    Leaves a Telegram group/channel reliably with retries, InputEntity fallback,
    FloodWait handling, dialog cache cleanup, and deferred retry queue if transient failures occur.
    """
    if uc is None or ent is None:
        return False

    pid = normalize_peer_id(ent)
    target = ent
    left_ok = False
    for attempt in range(3):
        try:
            if isinstance(target, types.Chat) and not getattr(target, "migrated_to", None):
                await uc(functions.messages.DeleteChatUserRequest(target.id, types.InputUserSelf(), revoke_history=True))
            else:
                if getattr(target, "min", False) or attempt > 0:
                    try:
                        target = await uc.get_input_entity(pid or target)
                    except Exception:
                        pass
                await uc(functions.channels.LeaveChannelRequest(target))
            left_ok = True
            break
        except tl_errors.UserNotParticipantError:
            left_ok = True
            break
        except (tl_errors.ChannelPrivateError, tl_errors.ChannelInvalidError, tl_errors.ChatIdInvalidError, tl_errors.ChatForbiddenError if hasattr(tl_errors, "ChatForbiddenError") else tl_errors.ChannelPrivateError):
            left_ok = True
            break
        except FloodWaitError as fl:
            if fl.seconds <= 45:
                await asyncio.sleep(fl.seconds + 1)
                continue
            record_account_rate_limit(
                acc_id, "leave_chat", fl.seconds, "গ্রুপ থেকে লিভ নেওয়া",
                "অনেকগুলো অপ্রয়োজনীয় গ্রুপ ছাড়ায় টেলিগ্রাম সাময়িক বিরতি দিয়েছে", detail=label,
            )
            break
        except Exception as e:
            err_s = str(e).upper()
            if "USER_NOT_PARTICIPANT" in err_s or "CHANNEL_PRIVATE" in err_s or "CHAT_ID_INVALID" in err_s:
                left_ok = True
                break
            if attempt < 2:
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            logger.warning(f"🚪 Leave failed after 3 tries for {label or pid}: {e}")

    if pid and acc_id and acc_id in dialog_caches and isinstance(dialog_caches[acc_id].get("list"), list):
        pcanon = to_canonical_id(pid)
        dialog_caches[acc_id]["list"] = [
            d for d in dialog_caches[acc_id]["list"]
            if to_canonical_id(d.get("id", 0)) != pcanon
        ]
        entity_caches.pop((f"u_{acc_id}", pid), None)
        entity_caches.pop((f"u_{acc_id}", pcanon), None)

    if not left_ok and defer_on_fail and pid:
        already_queued = any(to_canonical_id(normalize_peer_id(x[1])) == to_canonical_id(pid) for x in pending_leave_chats)
        if not already_queued and len(pending_leave_chats) < 200:
            pending_leave_chats.append((acc_id, pid, label or str(pid)))
    return left_ok

_BANNED_ERROR_TOKENS = (
    "CHANNEL_PRIVATE",
    "CHANNEL_INVALID",
    "CHAT_RESTRICTED",
    "USER_BANNED_IN_CHANNEL",
    "CHAT_ID_INVALID",
    "CHANNEL_BANNED",
)

def is_banned_or_dead_error(exc: Exception, *, for_target: bool = False) -> str | None:
    """Returns a Bengali reason string if exc indicates the group/channel itself is banned, dead, or kicked."""
    ename = type(exc).__name__
    sup = str(exc).upper()
    if ename == "ChannelPrivateError" or "CHANNEL_PRIVATE" in sup:
        return "গ্রুপ/চ্যানেল ব্যানড অথবা প্রাইভেট অ্যাক্সেস বাতিল"
    if ename == "ChannelInvalidError" or "CHANNEL_INVALID" in sup:
        return "গ্রুপ/চ্যানেল অকার্যকর বা ডিলিটেড"
    if ename == "ChatRestrictedError" or "CHAT_RESTRICTED" in sup:
        return "টেলিগ্রাম কর্তৃক গ্রুপটি ব্যান/রেস্ট্রিক্টেড হয়েছে"
    if ename == "UserBannedInChannelError" or "USER_BANNED_IN_CHANNEL" in sup:
        return "এই গ্রুপে অ্যাকাউন্টটিকে ব্যান করা হয়েছে"
    if ename == "ChatIdInvalidError" or "CHAT_ID_INVALID" in sup:
        return "গ্রুপ আইডি অবৈধ বা বিলুপ্ত"
    if for_target and (ename == "ChatWriteForbiddenError" or "CHAT_WRITE_FORBIDDEN" in sup):
        return None  # Don't auto-delete just because non-admin can't post
    if any(tok in sup for tok in _BANNED_ERROR_TOKENS):
        return f"গ্রুপ অকার্যকর ({ename})"
    return None

def is_banned_entity(ent) -> str | None:
    if ent is None:
        return None
    if getattr(ent, "deactivated", False):
        return "গ্রুপ ডিঅ্যাক্টিভেটেড বা ব্যানড"
    tname = type(ent).__name__
    if tname.endswith("Forbidden"):
        return f"গ্রুপ নিষিদ্ধ/ব্যানড ({tname})"
    if getattr(ent, "left", False):
        return "অ্যাকাউন্ট গ্রুপ থেকে কিক/বের হয়েছে"
    return None

async def purge_banned_chat_from_state(
    chat_id: int,
    reason: str,
    acc_id: int | None = None,
    client=None,
    prof_key: str | None = None,
    try_leave: bool = True,
    notify: bool = True,
) -> list[str]:
    """Removes a confirmed banned/dead chat from source, target, auto-joined & cache lists automatically."""
    if not chat_id:
        return []
    canon = to_canonical_id(chat_id)
    changed_profiles: list[str] = []
    removed_titles: list[str] = []

    target_keys = [str(prof_key)] if prof_key else list(app_state.get("profiles", {}).keys())
    for pk in target_keys:
        prof = app_state["profiles"].get(pk)
        if not prof or not prof.get("auto_remove_banned", True):
            continue
        is_bg_acc = bool(acc_id and prof.get("active_account_id") and prof.get("active_account_id") != acc_id)
        if is_bg_acc:
            bg_cfg = (prof.get("account_configs") or {}).get(str(acc_id))
            if not isinstance(bg_cfg, dict):
                continue
            target_scope = bg_cfg
        else:
            target_scope = prof

        hit_title = None
        new_srcs = []
        for sid in target_scope.get("source_ids", []):
            if to_canonical_id(sid) == canon:
                hit_title = hit_title or target_scope.get("source_titles", {}).pop(str(sid), None)
            else:
                new_srcs.append(sid)

        new_tgts = []
        for tid in target_scope.get("target_ids", []):
            if to_canonical_id(tid) == canon:
                hit_title = hit_title or target_scope.get("target_titles", {}).pop(str(tid), None)
            else:
                new_tgts.append(tid)

        old_aj = target_scope.get("auto_joined_groups", []) or []
        new_aj = []
        for aj in old_aj:
            if to_canonical_id(aj.get("id", 0)) == canon:
                hit_title = hit_title or aj.get("title")
            else:
                new_aj.append(aj)

        removed_any = (
            len(new_srcs) != len(target_scope.get("source_ids", []))
            or len(new_tgts) != len(target_scope.get("target_ids", []))
            or len(new_aj) != len(old_aj)
        )
        if removed_any:
            target_scope["source_ids"] = new_srcs
            target_scope["target_ids"] = new_tgts
            target_scope["auto_joined_groups"] = new_aj
            disp_t = hit_title or str(chat_id)
            removed_titles.append(disp_t)
            logs = prof.setdefault("removed_banned_logs", [])
            logs.insert(0, {
                "id": int(chat_id),
                "title": str(disp_t)[:64],
                "reason": str(reason)[:100],
                "removed_at": now_bst_str(),
            })
            prof["removed_banned_logs"] = logs[:50]
            changed_profiles.append(pk)

    for b_k in list(app_state.get("bot_known_chats", {}).keys()):
        b_v = app_state["bot_known_chats"].get(b_k, {})
        if to_canonical_id(b_v.get("id", 0)) == canon:
            app_state["bot_known_chats"].pop(b_k, None)

    if acc_id:
        for ck_k in list(entity_caches.keys()):
            if ck_k[0] == f"u_{acc_id}" and to_canonical_id(ck_k[1] if isinstance(ck_k[1], int) else 0) == canon:
                entity_caches.pop(ck_k, None)
        if acc_id in dialog_caches and isinstance(dialog_caches[acc_id].get("list"), list):
            dialog_caches[acc_id]["list"] = [
                d for d in dialog_caches[acc_id]["list"]
                if to_canonical_id(d.get("id", 0)) != canon
            ]

    if changed_profiles:
        save_state()
        logger.info(f"🗑️ [AutoRemoveBanned] Removed chat {chat_id} ({reason}) from profiles {changed_profiles}")

        if notify and bot_client.is_connected():
            title_show = removed_titles[0] if removed_titles else str(chat_id)
            for pk in changed_profiles:
                pr = app_state["profiles"].get(pk, {})
                ncid = pr.get("notify_chat_id")
                if ncid and pr.get("notify_on_forward", True):
                    try:
                        await bot_client.send_message(
                            ncid,
                            f"🗑️ <b>ব্যান/নষ্ট হওয়া গ্রুপ অটো ডিলিট হয়েছে!</b>\n\n"
                            f"📂 <b>গ্রুপ:</b> {h(title_show)} (<code>{chat_id}</code>)\n"
                            f"⚠️ <b>কারণ:</b> {h(reason)}",
                        )
                    except Exception:
                        pass

    if try_leave and client is not None and changed_profiles:
        await leave_chat_verified(client, chat_id, acc_id=acc_id, label=str(chat_id), defer_on_fail=False)
    return changed_profiles

async def probe_and_cleanup_if_banned(
    client, chat_id: int, acc_id: int | None = None, prof_key: str | None = None, reason_hint: str = ""
) -> bool:
    """Verifies directly with Telegram whether chat_id is genuinely banned/dead before auto-deleting."""
    if client is None or not chat_id:
        return False
    try:
        ent = await client.get_entity(chat_id)
        if getattr(ent, "migrated_to", None):
            ent = await client.get_entity(ent.migrated_to)
        ban_r = is_banned_entity(ent)
        if ban_r:
            await purge_banned_chat_from_state(chat_id, ban_r, acc_id=acc_id, client=client, prof_key=prof_key)
            return True
        return False
    except FloodWaitError:
        return False
    except Exception as e:
        ban_r = is_banned_or_dead_error(e)
        if ban_r:
            await purge_banned_chat_from_state(chat_id, ban_r, acc_id=acc_id, client=client, prof_key=prof_key)
            return True
        return False

async def scan_and_remove_banned_chats_for_profile(prof_key: str) -> dict:
    """Scans all configured source, target & auto-joined chats in profile and removes banned/dead ones."""
    prof = get_profile(prof_key)
    acc_id = prof.get("active_account_id")
    uc = user_clients.get(acc_id) if (acc_id and acc_id in user_clients) else None
    client = uc or (bot_client if bot_client.is_connected() else None)
    if client is None:
        return {"checked": 0, "removed": []}

    candidates: list[tuple[int, str]] = []
    seen_c: set[int] = set()
    for cid in list(prof.get("source_ids", [])) + list(prof.get("target_ids", [])):
        c = to_canonical_id(cid)
        if c not in seen_c:
            seen_c.add(c)
            t = prof.get("source_titles", {}).get(str(cid)) or prof.get("target_titles", {}).get(str(cid)) or str(cid)
            candidates.append((cid, t))
    for aj in list(prof.get("auto_joined_groups", [])):
        cid = aj.get("id")
        if cid:
            c = to_canonical_id(cid)
            if c not in seen_c:
                seen_c.add(c)
                candidates.append((cid, aj.get("title", str(cid))))

    removed: list[dict] = []
    for cid, title in candidates:
        try:
            ent = await client.get_entity(cid)
            ban_r = is_banned_entity(ent)
            if ban_r:
                await purge_banned_chat_from_state(cid, ban_r, acc_id=acc_id if client is uc else None, client=client, prof_key=prof_key, notify=False)
                removed.append({"id": cid, "title": title, "reason": ban_r})
        except FloodWaitError:
            break
        except Exception as e:
            ban_r = is_banned_or_dead_error(e)
            if ban_r:
                await purge_banned_chat_from_state(cid, ban_r, acc_id=acc_id if client is uc else None, client=client, prof_key=prof_key, notify=False)
                removed.append({"id": cid, "title": title, "reason": ban_r})
        await asyncio.sleep(0.12)

    return {"checked": len(candidates), "removed": removed}

async def apply_mute_all_groups(uc: TelegramClient, acc_id: int | None, mute: bool, progress_cb=None) -> dict:
    """Mutes or unmutes ALL joined Telegram groups & channels using global + per-dialog overrides."""
    if uc is None:
        return {"ok": False, "error": "অ্যাকাউন্ট কানেক্ট করা নেই", "updated": 0, "scanned": 0}

    mute_dt = datetime(2038, 1, 1, tzinfo=timezone.utc) if mute else datetime.fromtimestamp(0, tz=timezone.utc)
    settings = types.InputPeerNotifySettings(silent=bool(mute), mute_until=mute_dt)

    # Step 1: Apply global Telegram notification setting for all groups & channels
    for peer_scope in (types.InputNotifyChats(), types.InputNotifyBroadcasts()):
        for _ in range(2):
            try:
                await uc(functions.account.UpdateNotifySettingsRequest(peer=peer_scope, settings=settings))
                break
            except FloodWaitError as fl:
                record_account_rate_limit(
                    acc_id, "mute_all", fl.seconds, "গ্রুপ মিউট/আনমিউট",
                    "গ্রুপ নোটিফিকেশন সেটিংস পরিবর্তনের সময় টেলিগ্রাম সাময়িক বিরতি দিয়েছে",
                )
                if fl.seconds <= 45:
                    await asyncio.sleep(fl.seconds + 1)
                else:
                    return {"ok": False, "error": f"রেট-লিমিট ({fl.seconds}s)", "updated": 0, "scanned": 0}
            except Exception as ge:
                logger.debug(f"Global notify update warning ({type(peer_scope).__name__}): {ge}")
                break

    # Step 2: Override any per-chat exceptions across joined groups & channels
    updated = 0
    scanned = 0
    errors = 0
    now_ts = time.time()

    dialogs_source = []
    if hasattr(uc, "iter_dialogs"):
        try:
            async for d in uc.iter_dialogs(limit=None):
                dialogs_source.append(d)
        except Exception as de:
            logger.debug(f"iter_dialogs fallback during mute_all: {de}")

    if dialogs_source:
        for d in dialogs_source:
            ent = getattr(d, "entity", None)
            if ent is None or not (getattr(d, "is_group", False) or getattr(d, "is_channel", False)):
                continue
            if is_banned_entity(ent):
                continue
            scanned += 1
            ns = getattr(getattr(d, "dialog", None), "notify_settings", None)
            mu = getattr(ns, "mute_until", None)
            cur_muted = bool(getattr(ns, "silent", False)) or (
                (mu.timestamp() > now_ts) if isinstance(mu, datetime) else (isinstance(mu, (int, float)) and mu > now_ts)
            )
            if mute == cur_muted and ns is not None:
                continue
            try:
                if await mute_single_chat(uc, ent, mute=mute):
                    updated += 1
            except FloodWaitError as fl:
                record_account_rate_limit(
                    acc_id, "mute_all", fl.seconds, "গ্রুপ মিউট/আনমিউট",
                    "একসাথে অনেক গ্রুপের নোটিফিকেশন পরিবর্তন করায় সাময়িক বিরতি দিয়েছে",
                )
                if fl.seconds <= 60:
                    await asyncio.sleep(fl.seconds + 1)
                    try:
                        if await mute_single_chat(uc, ent, mute=mute):
                            updated += 1
                    except Exception:
                        errors += 1
                else:
                    errors += 1
                    break
            if progress_cb and scanned % 25 == 0:
                await progress_cb(scanned, updated)
            await asyncio.sleep(0.08)
    elif acc_id and dialog_caches.get(acc_id, {}).get("list"):
        for item in dialog_caches[acc_id]["list"]:
            scanned += 1
            try:
                ent = await get_entity_safe(uc, item["id"], f"u_{acc_id}")
                if ent and await mute_single_chat(uc, ent, mute=mute):
                    updated += 1
            except FloodWaitError:
                errors += 1
                break

    return {"ok": True, "updated": updated, "scanned": scanned, "errors": errors, "mode": "mute" if mute else "unmute"}

async def cleanup_low_video_groups_for_profile(
    prof_key: str, acc_id: int | None, uc: TelegramClient, min_videos: int = 1, progress_cb=None
) -> dict:
    """Finds joined groups/channels with fewer than min_videos videos (excluding Targets) and leaves/deletes them cleanly."""
    prof = get_profile(prof_key)
    min_videos = max(1, int(min_videos or 1))
    tgt_canons = {to_canonical_id(x) for x in prof.get("target_ids", [])}
    src_canons = {to_canonical_id(x) for x in prof.get("source_ids", [])}
    aj_canons = {to_canonical_id(x.get("id", 0)) for x in prof.get("auto_joined_groups", []) if x.get("id")}
    items, _ = await scan_account_dialogs(acc_id, force_refresh=False)

    candidates = list(items)
    seen_c = {to_canonical_id(it.get("id")) for it in candidates if it.get("id")}
    for sid in list(prof.get("source_ids", [])):
        if sid and to_canonical_id(sid) not in seen_c:
            seen_c.add(to_canonical_id(sid))
            candidates.append({"id": sid, "title": prof.get("source_titles", {}).get(str(sid), str(sid)), "source": "source"})

    checked = 0
    left_list: list[dict] = []
    for item in candidates:
        cid = item.get("id")
        if not cid:
            continue
        canon = to_canonical_id(cid)
        if canon in tgt_canons:
            continue
        if item.get("source") == "bot" and canon not in src_canons and canon not in aj_canons:
            continue
        ent = await get_entity_safe(uc, cid, f"u_{acc_id}")
        if ent is None or isinstance(ent, types.User):
            continue
        checked += 1
        title = getattr(ent, "title", None) or item.get("title", str(cid))
        try:
            vid_tot = await count_real_videos_in_chat(uc, ent, min_videos=min_videos)
        except FloodWaitError as fl:
            record_account_rate_limit(
                acc_id, "video_count", fl.seconds, "ভিডিও সংখ্যা ফিল্টার চেক",
                f"<{min_videos} ভিডিও গ্রুপ ফিল্টার করার সময় টেলিগ্রাম লিমিট দিয়েছে", detail=title,
            )
            break
        if vid_tot < min_videos:
            ok = await leave_chat_verified(uc, ent, acc_id=acc_id, label=title)
            if ok:
                prof["source_ids"] = [s for s in prof.get("source_ids", []) if to_canonical_id(s) != canon]
                prof["source_titles"].pop(str(cid), None)
                prof["auto_joined_groups"] = [aj for aj in prof.get("auto_joined_groups", []) if to_canonical_id(aj.get("id", 0)) != canon]
                if acc_id and acc_id in dialog_caches:
                    dialog_caches[acc_id]["list"] = [
                        d for d in dialog_caches[acc_id].get("list", []) if to_canonical_id(d.get("id")) != canon
                    ]
                left_list.append({"id": cid, "title": title, "videos": vid_tot})
        if progress_cb and (checked % 5 == 0 or len(left_list) > 0):
            try:
                await progress_cb(checked, len(left_list))
            except Exception:
                pass
        await asyncio.sleep(0.25)

    if left_list:
        save_state()
    return {"checked": checked, "left": left_list, "min_videos": min_videos}

async def leave_zero_video_groups_for_profile(prof_key: str, acc_id: int | None, uc: TelegramClient) -> dict:
    """Finds joined groups/channels with 0 real videos (excluding configured Targets) and leaves them cleanly."""
    return await cleanup_low_video_groups_for_profile(prof_key, acc_id, uc, min_videos=1)

async def maintenance_cleanup_worker():
    """Retries deferred zero-video chat leaves and periodically sweeps banned groups safely."""
    last_ban_sweep = 0.0
    while True:
        await asyncio.sleep(30)
        # 1. Process any deferred <51/0-video leaves
        if pending_leave_chats:
            batch = list(pending_leave_chats)
            pending_leave_chats.clear()
            for acc_id, target, lbl in batch:
                uc = user_clients.get(acc_id) if acc_id else None
                if uc and uc.is_connected():
                    await leave_chat_verified(uc, target, acc_id=acc_id, label=lbl, defer_on_fail=False)

        # 2. Periodic 30-min banned group sweep across active profiles with auto_remove_banned=True
        now_m = time.monotonic()
        if now_m - last_ban_sweep >= 1800:
            last_ban_sweep = now_m
            for pk in list(app_state.get("profiles", {}).keys()):
                prof = app_state["profiles"].get(pk, {})
                if prof.get("auto_remove_banned", True):
                    try:
                        await scan_and_remove_banned_chats_for_profile(pk)
                    except Exception as e:
                        logger.debug(f"Periodic banned cleanup warning ({pk}): {e}")

# ==================== ENTITY & DIALOG RESOLUTION ====================

async def get_entity_safe(client: TelegramClient, chat_id: int, client_key: str = "default"):
    if not chat_id or client is None:
        return None
    ck = (client_key, chat_id)
    if ck in entity_caches:
        return entity_caches[ck]

    try:
        entity = await client.get_entity(chat_id)
        if getattr(entity, "migrated_to", None):
            entity = await client.get_entity(entity.migrated_to)
        if getattr(entity, "deactivated", False) or type(entity).__name__.endswith("Forbidden"):
            return None
        pid = normalize_peer_id(entity, chat_id)
        entity_caches[(client_key, chat_id)] = entity
        entity_caches[(client_key, pid)] = entity
        entity_caches[(client_key, to_canonical_id(pid))] = entity
        return entity
    except Exception as e:
        logger.debug(f"Entity resolution failed on {client_key} for {chat_id}: {e}")
        return None

async def scan_account_dialogs(account_id: int | None, force_refresh: bool = False) -> tuple[list[dict], str]:
    """
    Scans ALL dialogs (Main + Archived) of account_id AND merges bot_known_chats.
    Returns (items_list, scan_time_str). Each item: {"id": int, "title": str, "source": "userbot"|"bot", "type": str}.
    """
    merged: dict[int, dict] = {}
    scan_time = now_bst_str()

    if account_id and account_id in user_clients:
        cache = dialog_caches.setdefault(
            account_id,
            {"list": [], "last_fetched": 0.0, "last_scan": scan_time, "lock": asyncio.Lock()},
        )
        now = time.monotonic()

        if force_refresh or not cache["list"] or (now - cache["last_fetched"] >= 900):
            async with cache["lock"]:
                now2 = time.monotonic()
                # Coalesce rapid double-taps (< 3s apart) without redundant MTProto RPCs
                if (cache["list"] and (now2 - cache["last_fetched"] < 3.0)) or (
                    not force_refresh and cache["list"] and (now2 - cache["last_fetched"] < 900)
                ):
                    pass
                else:
                    client = user_clients[account_id]
                    logger.info(f"🔄 Scanning dialogs (main + archived) for account {account_id}...")
                    scanned_items = []
                    seen_canon = set()

                    banned_or_left_ids: list[tuple[int, str]] = []
                    had_scan_error = False
                    for is_arch in (False, True):
                        try:
                            async for d in client.iter_dialogs(limit=None, archived=is_arch):
                                ent = d.entity
                                if getattr(ent, "deactivated", False) or type(ent).__name__.endswith("Forbidden") or getattr(ent, "left", False):
                                    bad_pid = normalize_peer_id(ent, d.id)
                                    bad_reason = is_banned_entity(ent) or "গ্রুপ ব্যানড বা বের হয়ে যাওয়া হয়েছে"
                                    if bad_pid:
                                        banned_or_left_ids.append((bad_pid, bad_reason))
                                    continue
                                if d.is_channel or d.is_group:
                                    pid = normalize_peer_id(ent, d.id)
                                    canon = to_canonical_id(pid)
                                    if canon in seen_canon:
                                        continue
                                    seen_canon.add(canon)
                                    title = (d.name or getattr(ent, "title", None) or str(pid)).strip()
                                    ctype = "channel" if d.is_channel and not d.is_group else "group"
                                    scanned_items.append({
                                        "id": pid,
                                        "title": title,
                                        "source": "arch" if is_arch else "userbot",
                                        "type": ctype,
                                    })
                                    ck = f"u_{account_id}"
                                    entity_caches[(ck, pid)] = ent
                                    entity_caches[(ck, canon)] = ent
                        except Exception as e:
                            had_scan_error = True
                            logger.warning(f"Dialog scan warning (archived={is_arch}) for {account_id}: {e}")

                    if scanned_items or not cache["list"] or not had_scan_error:
                        cache["list"] = scanned_items
                        cache["last_fetched"] = time.monotonic()
                        cache["last_scan"] = now_bst_str()
                        logger.info(f"⚡ Cached {len(scanned_items)} dialogs for account {account_id}.")
                    else:
                        logger.warning(f"⚠️ Transient dialog scan error on {account_id}; keeping {len(cache['list'])} previously cached dialogs.")
                    for bad_pid, bad_reason in banned_or_left_ids:
                        if to_canonical_id(bad_pid) not in seen_canon:
                            await purge_banned_chat_from_state(
                                bad_pid, bad_reason, acc_id=account_id, client=client, try_leave=False, notify=False
                            )

        for item in cache["list"]:
            merged[to_canonical_id(item["id"])] = item
        scan_time = cache["last_scan"]
    else:
        if force_refresh:
            bot_scan_meta["last_scan"] = now_bst_str()
        scan_time = bot_scan_meta["last_scan"]

    # Always merge bot-discovered chats so channels/groups where bot was added or commanded appear immediately
    for pid_str, binfo in app_state.get("bot_known_chats", {}).items():
        try:
            pid = int(binfo["id"])
            canon = to_canonical_id(pid)
            if canon not in merged:
                merged[canon] = {
                    "id": pid,
                    "title": binfo.get("title", str(pid)),
                    "source": "bot",
                    "type": binfo.get("type", "group"),
                }
        except Exception:
            pass

    return list(merged.values()), scan_time

async def find_account_for_chat(chat_id: int, sender_id: int | None = None) -> int | None:
    """Resolve which connected Userbot account matches the sender or the channel/group (preferring creator/admin)."""
    if sender_id and sender_id in user_clients:
        return sender_id
    canon = to_canonical_id(chat_id)
    fallback_member_uid = None
    for uid, uc in user_clients.items():
        try:
            ent = await uc.get_entity(chat_id)
            if ent and not getattr(ent, "left", False) and not getattr(ent, "deactivated", False):
                if getattr(ent, "creator", False) or getattr(ent, "admin_rights", None) is not None:
                    return uid
                if fallback_member_uid is None:
                    fallback_member_uid = uid
                continue
        except Exception:
            pass
        cache = dialog_caches.get(uid)
        if fallback_member_uid is None and cache and any(to_canonical_id(item["id"]) == canon for item in cache.get("list", [])):
            fallback_member_uid = uid
    return fallback_member_uid

async def resolve_profile_key_from_chat(event) -> tuple[str, int | None]:
    """
    Determines the profile key and matching account ID for an incoming command in DM, Group, or Channel.
    """
    sender_id = getattr(event, "sender_id", None)
    chat_id = event.chat_id

    if event.is_private:
        uid = sender_id or chat_id
        pk = str(uid)
        prof = get_profile(pk)
        # Ensure connected userbot links automatically
        if uid in user_clients and not prof.get("active_account_id"):
            prof["active_account_id"] = uid
            save_state()
        return pk, prof.get("active_account_id")

    # Inside Group or Channel: register the chat into bot_known_chats
    try:
        chat = await event.get_chat()
        record_bot_known_chat(chat, chat_id)
    except Exception:
        pass

    matched_uid = await find_account_for_chat(chat_id, sender_id if (sender_id and sender_id > 0) else None)
    if matched_uid:
        pk = str(matched_uid)
        prof = get_profile(pk)
        if not prof.get("active_account_id"):
            prof["active_account_id"] = matched_uid
            save_state()
        return pk, prof.get("active_account_id")

    # Channel/Group standalone bot profile if no Userbot is connected for it yet
    pk = str(chat_id)
    prof = get_profile(pk)
    save_state()
    return pk, prof.get("active_account_id")

# ==================== SMART HYBRID VIDEO FORWARDING ENGINE ====================

FAST_CHUNK_SIZE = 512 * 1024  # 512 KB (maximum Telegram MTProto chunk size)
TRANSFER_CONCURRENCY = 4      # Balanced 4x512KB=2MB pipeline per file (prevents DC4 timeouts)
BULK_BATCH_SIZE = 15          # Safe batch size per ForwardMessagesRequest to prevent 1h flood bans

def _record_fingerprint_and_count(profile: dict, fp: str, count: int = 1, defer_save: bool = False):
    """Records seen fingerprint and bumps forwarded count safely after confirmed send."""
    if profile.get("duplicate_protection", True) and fp:
        seen_list = profile.get("seen_fingerprints", [])
        if fp not in seen_list:
            seen_list.append(fp)
            if len(seen_list) > 25000:
                seen_list = seen_list[-20000:]
            profile["seen_fingerprints"] = seen_list
    profile["forwarded_count"] = profile.get("forwarded_count", 0) + count
    if not defer_save:
        save_state()

def _cleanup_payload(payload: dict | None):
    if not payload:
        return
    for key in ("downloaded_path", "thumb_path"):
        p = payload.get(key)
        try:
            if p and os.path.exists(p):
                os.remove(p)
        except Exception:
            pass

async def _refresh_message_if_expired(client: TelegramClient, peer, message):
    """Re-fetches message by ID to obtain a fresh file_reference if available."""
    if not client or not peer or not message or not getattr(message, "id", None):
        return None
    try:
        fresh = await client.get_messages(peer, ids=message.id)
        if isinstance(fresh, list):
            fresh = fresh[0] if fresh else None
        return fresh
    except Exception:
        return None

async def fast_download_video(
    client: TelegramClient,
    message,
    dest_path: Path,
    concurrency: int = TRANSFER_CONCURRENCY,
    source_peer=None,
) -> Path | None:
    """
    Pipelined 512 KB chunk downloader directly streaming to disk (<4 MB RAM).
    Automatically handles cross-DC borrowing, file_reference refresh & resilient retries.
    """
    doc = getattr(message, "document", None)
    file_size = getattr(doc, "size", 0) if doc else 0
    ref_target = source_peer or getattr(message, "chat_id", None) or getattr(message, "peer_id", None)
    if not doc or file_size < FAST_CHUNK_SIZE:
        cur_small = message
        for small_try in range(2):
            try:
                dl = await client.download_media(cur_small, file=str(dest_path))
                return Path(dl) if dl and os.path.exists(dl) else None
            except (tl_errors.FileReferenceExpiredError, tl_errors.FilerefUpgradeNeededError):
                if small_try == 0:
                    fresh = await _refresh_message_if_expired(client, ref_target, cur_small)
                    if fresh:
                        cur_small = fresh
                        continue
                logger.warning(f"Skipping expired/self-destruct small media msg={getattr(message, 'id', '?')}")
                return None
            except Exception as sm_e:
                if "file reference" in str(sm_e).lower() and small_try == 0:
                    fresh = await _refresh_message_if_expired(client, ref_target, cur_small)
                    if fresh:
                        cur_small = fresh
                        continue
                logger.warning(f"Small media download error msg={getattr(message, 'id', '?')}: {sm_e}")
                return None
        return None

    loc = types.InputDocumentFileLocation(doc.id, doc.access_hash, doc.file_reference, "")
    state = {"dc_id": doc.dc_id, "sender": None, "exported": False}
    state_lock = asyncio.Lock()
    sem = asyncio.Semaphore(concurrency)
    offsets = list(range(0, file_size, FAST_CHUNK_SIZE))
    fh = None

    async def ensure_sender(force_reborrow: bool = False):
        async with state_lock:
            if force_reborrow and state["exported"] and state["sender"]:
                try:
                    await client._return_exported_sender(state["sender"])
                except Exception:
                    pass
                state["sender"] = None
                state["exported"] = False
            if state["dc_id"] and state["dc_id"] != client.session.dc_id:
                if state["sender"] is None or (hasattr(state["sender"], "is_connected") and not state["sender"].is_connected()):
                    try:
                        state["sender"] = await client._borrow_exported_sender(state["dc_id"])
                        state["exported"] = True
                    except tl_errors.DcIdInvalidError:
                        state["sender"] = client._sender
                        state["exported"] = False
            else:
                state["sender"] = client._sender
                state["exported"] = False

    try:
        await ensure_sender()
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(dest_path, "wb+")
        fh.truncate(file_size)

        async def fetch_chunk(off: int):
            async with sem:
                for attempt in range(4):
                    try:
                        if state["sender"] is None or (hasattr(state["sender"], "is_connected") and not state["sender"].is_connected()):
                            await ensure_sender(force_reborrow=True)
                        req = functions.upload.GetFileRequest(loc, offset=off, limit=FAST_CHUNK_SIZE)
                        res = await client._call(state["sender"], req)
                        if isinstance(res, types.upload.FileCdnRedirect):
                            raise RuntimeError("CDN redirect")
                        data = res.bytes
                        fh.seek(off)
                        fh.write(data)
                        return
                    except (tl_errors.FileReferenceExpiredError, tl_errors.FilerefUpgradeNeededError):
                        if not ref_target:
                            raise
                        async with state_lock:
                            fresh = await client.get_messages(ref_target, ids=message.id)
                            if fresh and getattr(fresh, "document", None):
                                loc.file_reference = fresh.document.file_reference
                            else:
                                raise
                    except tl_errors.FileMigrateError as fm:
                        async with state_lock:
                            if state["dc_id"] != fm.new_dc:
                                if state["exported"] and state["sender"]:
                                    try:
                                        await client._return_exported_sender(state["sender"])
                                    except Exception:
                                        pass
                                state["dc_id"] = fm.new_dc
                                state["sender"] = await client._borrow_exported_sender(fm.new_dc)
                                state["exported"] = True
                    except FloodWaitError as fl:
                        wait_s = min(fl.seconds + 1, 60)
                        logger.warning(f"Download FloodWait ({fl.seconds}s) -> sleeping {wait_s}s")
                        await asyncio.sleep(wait_s)
                    except (asyncio.TimeoutError, tl_errors.TimedOutError, ConnectionError, OSError, ValueError) as net_err:
                        if attempt == 3:
                            raise
                        await asyncio.sleep(1.0 + attempt)
                        if state["exported"]:
                            await ensure_sender(force_reborrow=True)

        await asyncio.gather(*(fetch_chunk(off) for off in offsets))
        fh.flush()
        fh.close()
        fh = None
        if dest_path.exists() and dest_path.stat().st_size == file_size:
            return dest_path
        raise RuntimeError(f"Incomplete size {dest_path.stat().st_size if dest_path.exists() else 0} != {file_size}")
    except Exception as e:
        logger.warning(f"fast_download_video fallback (msg={message.id}, dc={getattr(doc, 'dc_id', None)}): {e}")
        try:
            if fh is not None:
                fh.close()
                fh = None
            dest_path.unlink(missing_ok=True)
        except Exception:
            pass
        cur_msg = message
        for dl_try in range(2):
            try:
                dl = await client.download_media(cur_msg, file=str(dest_path))
                if dl and os.path.exists(dl):
                    return Path(dl)
            except (tl_errors.FileReferenceExpiredError, tl_errors.FilerefUpgradeNeededError):
                if ref_target:
                    fresh = await client.get_messages(ref_target, ids=message.id)
                    if fresh:
                        cur_msg = fresh
                        continue
            except Exception as fb_err:
                logger.warning(f"Fallback download retry {dl_try + 1} failed for msg {message.id}: {fb_err}")
                if dl_try == 0:
                    await asyncio.sleep(3)
                    if ref_target:
                        try:
                            cur_msg = await client.get_messages(ref_target, ids=message.id) or cur_msg
                        except Exception:
                            pass
        return None
    finally:
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass
        if state["exported"] and state["sender"]:
            try:
                await client._return_exported_sender(state["sender"])
            except Exception:
                pass

async def fast_upload_file(client: TelegramClient, filepath: Path, file_name: str | None = None, concurrency: int = TRANSFER_CONCURRENCY):
    """
    Pipelined 512 KB chunk uploader (~6x-9x faster than client.upload_file, <5 MB RAM).
    Returns InputFile / InputFileBig directly usable with send_file.
    """
    file_size = filepath.stat().st_size
    fname = file_name or filepath.name
    if file_size < FAST_CHUNK_SIZE:
        return str(filepath)

    part_count = (file_size + FAST_CHUNK_SIZE - 1) // FAST_CHUNK_SIZE
    is_big = file_size > 10 * 1024 * 1024
    file_id = helpers.generate_random_long()

    md5_hex = ""
    if not is_big:
        md5_h = hashlib.md5()
        with open(filepath, "rb") as mf:
            while True:
                blk = mf.read(FAST_CHUNK_SIZE)
                if not blk:
                    break
                md5_h.update(blk)
        md5_hex = md5_h.hexdigest()

    sem = asyncio.Semaphore(concurrency)
    fh = open(filepath, "rb")
    try:
        async def upload_part(idx: int):
            async with sem:
                fh.seek(idx * FAST_CHUNK_SIZE)
                chunk = fh.read(FAST_CHUNK_SIZE)
                req = (
                    functions.upload.SaveBigFilePartRequest(file_id, idx, part_count, chunk)
                    if is_big
                    else functions.upload.SaveFilePartRequest(file_id, idx, chunk)
                )
                for attempt in range(4):
                    try:
                        ok = await client(req)
                        if ok:
                            return
                        raise RuntimeError(f"Telegram rejected part {idx}/{part_count}")
                    except FloodWaitError as fl:
                        wait_s = fl.seconds + 1
                        logger.warning(f"Upload FloodWait ({fl.seconds}s) -> waiting {wait_s}s cleanly...")
                        await wait_out_flood(None, wait_s)
                    except (asyncio.TimeoutError, tl_errors.TimedOutError, ConnectionError):
                        if attempt == 3:
                            raise
                        await asyncio.sleep(0.5)

        await asyncio.gather(*(upload_part(i) for i in range(part_count)))
    finally:
        fh.close()

    if is_big:
        return types.InputFileBig(file_id, part_count, fname)
    return types.InputFile(file_id, part_count, fname, md5_hex)

async def upload_file_with_retry(
    upload_client: TelegramClient,
    target_entity,
    file_obj,
    caption,
    entities,
    attributes=None,
    thumb=None,
    mime_type=None,
    flood_cb=None,
):
    """Send file with pipelined 512KB upload for local files & full FloodWait retry loop."""
    send_file_obj = file_obj
    if isinstance(file_obj, (str, Path)):
        fp = Path(file_obj)
        if fp.exists() and fp.stat().st_size >= FAST_CHUNK_SIZE and (attributes or not utils.is_image(str(fp))):
            send_file_obj = await fast_upload_file(upload_client, fp, fp.name)

    for attempt in range(4):
        try:
            kwargs = {
                "entity": target_entity,
                "file": send_file_obj,
                "caption": caption,
                "formatting_entities": entities,
                "supports_streaming": True,
            }
            if attributes:
                kwargs["attributes"] = attributes
            if thumb and os.path.exists(thumb):
                kwargs["thumb"] = thumb
            if mime_type:
                kwargs["mime_type"] = mime_type
            return await upload_client.send_file(**kwargs)
        except FloodWaitError as flood:
            logger.warning(f"SendMedia FloodWait ({flood.seconds}s): pausing before retry...")
            record_account_rate_limit(
                _resolve_client_uid(upload_client),
                "upload",
                flood.seconds,
                "ভিডিও আপলোড",
                "দ্রুত একটানা ভিডিও ফাইল আপলোড করায় টেলিগ্রাম মিডিয়া আপলোড লিমিট দিয়েছে",
            )
            if flood_cb:
                await flood_cb(flood.seconds)
            else:
                await wait_out_flood(_resolve_client_uid(upload_client), flood.seconds, bucket="upload", label="ভিডিও আপলোড", reason="দ্রুত একটানা ভিডিও ফাইল আপলোড করায় টেলিগ্রাম মিডিয়া আপলোড লিমিট দিয়েছে")
            if attempt == 3:
                raise
    return None

async def prepare_video_payload(source_client: TelegramClient, message, src_canon: int, source_peer=None) -> dict | None:
    """Downloads video (512KB pipelined) + optional thumb concurrently and extracts native frame attributes."""
    ext = (getattr(message.file, "ext", None) or ".mp4") if message.file else ".mp4"
    uid_tag = helpers.generate_random_long() & 0xFFFF
    temp_video_path = TEMP_DIR / f"fwd_{src_canon}_{message.id}_{uid_tag}{ext}"
    temp_thumb_path = TEMP_DIR / f"thumb_{src_canon}_{message.id}_{uid_tag}.jpg"

    _, (src_w, src_h) = build_video_attributes(message, None)
    is_vid = is_video_message(message)
    source_has_broken_frame = bool(is_vid and getattr(message, "document", None) and (src_w <= 16 or src_h <= 16))
    has_thumb = bool(not source_has_broken_frame and getattr(message, "document", None) and getattr(message.document, "thumbs", None))

    async def dl_thumb():
        if not has_thumb:
            return None
        try:
            th = await source_client.download_media(message, file=str(temp_thumb_path), thumb=-1)
            return th if th and os.path.exists(th) else None
        except Exception:
            return None

    dl_res, thumb_res = await asyncio.gather(
        fast_download_video(source_client, message, temp_video_path, source_peer=source_peer),
        dl_thumb(),
    )
    if not dl_res or not Path(dl_res).exists():
        try:
            if thumb_res and os.path.exists(thumb_res):
                os.remove(thumb_res)
        except Exception:
            pass
        return None

    video_attrs, (real_w, real_h) = build_video_attributes(message, Path(dl_res))
    if is_vid:
        logger.info(f"📐 Verified original video frame: {real_w}x{real_h}")
    doc = getattr(message, "document", None)
    mime_type = getattr(doc, "mime_type", None) or (getattr(message.file, "mime_type", None) if message.file else None)
    return {
        "downloaded_path": str(dl_res),
        "thumb_path": thumb_res,
        "video_attrs": video_attrs,
        "mime_type": mime_type,
    }

async def distribute_video(
    source_client: TelegramClient,
    message,
    source_chat_id: int,
    source_title: str,
    prof_key: str,
    send_notification: bool = True,
    preloaded: dict | None = None,
    target_ids_override: list[int] | None = None,
    defer_save: bool = False,
    flood_cb=None,
    record_count: bool = True,
) -> list[str]:
    """
    Ultra-fast hybrid distributor:
    - Caches restricted source chats to eliminate repeated failed cloud probes
    - Uses preloaded payload from background prefetcher when available
    - Uploads once to Target #1 (512KB pipelined) and fans out cloud media concurrently to all remaining targets
    """
    profile = get_profile(prof_key)
    if not message or not is_eligible_media(message, profile):
        _cleanup_payload(preloaded)
        return []

    fp = get_media_fingerprint(message)
    if profile.get("duplicate_protection", True) and fp and target_ids_override is None:
        if fp in set(profile.get("seen_fingerprints", [])):
            logger.info(f"🛡️ [{prof_key}] Duplicate detected ({fp}). Skipping!")
            _cleanup_payload(preloaded)
            return []

    src_canon = to_canonical_id(source_chat_id)
    src_uid = _resolve_client_uid(source_client)
    eff_acc_id = src_uid if src_uid is not None else profile.get("active_account_id")
    acc_routing = get_profile_account_routing(profile, eff_acc_id)
    tgt_title_map = acc_routing["target_titles"] if acc_routing else (profile.get("target_titles", {}) or {})
    if target_ids_override is not None:
        raw_targets = target_ids_override
    elif acc_routing is not None:
        raw_targets = acc_routing.get("target_ids", [])
    else:
        raw_targets = profile.get("target_ids", [])
    target_ids = [tid for tid in raw_targets if to_canonical_id(tid) != src_canon]

    if not target_ids:
        logger.warning(f"[{prof_key}] (acc={eff_acc_id}) No valid target groups configured (or all match source)!")
        _cleanup_payload(preloaded)
        return []

    caption_text, caption_entities = safe_caption_and_entities(
        message,
        profile.get("caption_mode", "original"),
        watermark=profile.get("caption_watermark", ""),
    )

    acc_id = eff_acc_id
    primary_client = (
        source_client
        if (source_client is not None and source_client is not bot_client)
        else (user_clients.get(acc_id) if (acc_id and acc_id in user_clients) else source_client)
    )
    file_size = getattr(message.file, "size", 0) if message.file else 0

    _, (src_w, src_h) = build_video_attributes(message, None)
    is_vid = is_video_message(message)
    source_has_broken_frame = bool(is_vid and getattr(message, "document", None) and (src_w <= 16 or src_h <= 16))

    payload = preloaded
    dl_lock = asyncio.Lock()
    reusable_cloud_media = None
    reusable_cloud_client = None
    successful_targets: list[str] = []

    def get_candidates(tgt_id: int) -> list[tuple[TelegramClient, str]]:
        cands: list[tuple[TelegramClient, str]] = []
        if primary_client is not None:
            cands.append((primary_client, f"u_{acc_id or 'prim'}"))
        if bot_client not in [c for c, _ in cands] and (file_size <= 50_000_000 or not file_size):
            cands.append((bot_client, "bot"))
        return cands

    async def ensure_payload():
        nonlocal payload
        async with dl_lock:
            if payload is None:
                logger.info(f"📥 Fast downloading ({format_size(file_size)})...")
                payload = await prepare_video_payload(source_client, message, src_canon, source_peer=source_chat_id)
        return payload

    async def handle_flood(secs: int, client_used):
        cid = acc_id if (client_used is primary_client) else None
        if flood_cb:
            await flood_cb(secs)
        else:
            await wait_out_flood(cid, secs)

    async def send_to_single_target(tgt_id: int, allow_cloud_probe: bool = True) -> str | None:
        nonlocal reusable_cloud_media, reusable_cloud_client
        target_title = tgt_title_map.get(str(tgt_id), str(tgt_id))

        for u_client, u_key in get_candidates(tgt_id):
            if is_target_write_cooled_down(u_key, tgt_id):
                continue
            tgt_ent = await get_entity_safe(u_client, tgt_id, u_key)
            if not tgt_ent:
                continue
            target_title = getattr(tgt_ent, "title", None) or target_title

            # Fast path A: Reuse already-uploaded media from Target #1
            if reusable_cloud_media is not None and reusable_cloud_client is u_client:
                try:
                    sent_msg = await upload_file_with_retry(
                        u_client, tgt_ent, reusable_cloud_media,
                        caption_text, caption_entities, flood_cb=flood_cb
                    )
                    if sent_msg:
                        return target_title
                except Exception as e:
                    logger.debug(f"Cloud media reuse failed on {target_title}: {e}")

            # Fast path B: Direct cloud forward / copy ONLY if source isn't restricted & video dims intact (or re-upload disabled)
            if (
                allow_cloud_probe
                and payload is None
                and u_client is source_client
                and (not source_has_broken_frame or not profile.get("allow_download_reupload", True))
                and src_canon not in restricted_source_chats
            ):
                # B1: Native ForwardMessagesRequest(drop_author=True) — fastest instant server copy
                b1_perm_skip = False
                for _ in range(3):
                    try:
                        src_ent = await get_entity_safe(u_client, source_chat_id, u_key)
                        if src_ent is None:
                            break
                        drop_caps = profile.get("caption_mode", "original") != "original"
                        res_upd = await u_client(functions.messages.ForwardMessagesRequest(
                            from_peer=src_ent,
                            id=[message.id],
                            to_peer=tgt_ent,
                            random_id=[helpers.generate_random_long()],
                            drop_author=True,
                            drop_media_captions=drop_caps,
                        ))
                        if res_upd:
                            for upd in getattr(res_upd, "updates", []):
                                m_obj = getattr(upd, "message", None)
                                if m_obj and getattr(m_obj, "media", None):
                                    reusable_cloud_media = m_obj.media
                                    reusable_cloud_client = u_client
                                    break
                            return target_title
                        break
                    except ChatForwardsRestrictedError as e:
                        restricted_source_chats.add(src_canon)
                        logger.info(f"Source restricted ({type(e).__name__}) -> switching to turbo transfer")
                        break
                    except (ChatWriteForbiddenError, ChannelPrivateError, PeerIdInvalidError):
                        b1_perm_skip = True
                        break
                    except FloodWaitError as fl:
                        await handle_flood(fl.seconds, u_client)
                        continue
                    except Exception as fwd_e:
                        classify_and_record_account_error(_resolve_client_uid(u_client), fwd_e, detail=target_title)
                        err_s = str(fwd_e).lower()
                        if "protected chat" in err_s or "forwards" in err_s or "chat_forwards_restricted" in err_s:
                            restricted_source_chats.add(src_canon)
                            logger.info("Protected chat cached -> turbo transfer")
                        break
                if b1_perm_skip:
                    continue

                # B2: Direct SendMedia cloud copy if B1 didn't handle & source still unrestricted
                if src_canon not in restricted_source_chats:
                    cur_b2_media = message.media
                    for _b2_try in range(2):
                        try:
                            sent_msg = await upload_file_with_retry(
                                u_client, tgt_ent, cur_b2_media,
                                caption_text, caption_entities, flood_cb=flood_cb
                            )
                            if sent_msg:
                                reusable_cloud_media = sent_msg.media
                                reusable_cloud_client = u_client
                                return target_title
                            break
                        except ChatForwardsRestrictedError as e:
                            restricted_source_chats.add(src_canon)
                            logger.info(f"Source restricted ({type(e).__name__}) -> switching to turbo transfer")
                            break
                        except (ChatWriteForbiddenError, ChannelPrivateError, PeerIdInvalidError, tl_errors.UserBannedInChannelError):
                            mark_target_write_cooldown(u_key, tgt_id, 600)
                            b1_perm_skip = True
                            break
                        except Exception as e:
                            classify_and_record_account_error(_resolve_client_uid(u_client), e, detail=target_title)
                            err_s = str(e).lower()
                            if "protected chat" in err_s or "forwards" in err_s or "chat_forwards_restricted" in err_s:
                                restricted_source_chats.add(src_canon)
                                logger.info("Protected chat cached -> turbo transfer")
                                break
                            elif "file reference" in err_s and _b2_try == 0:
                                fresh_b2 = await _refresh_message_if_expired(source_client, source_chat_id, message)
                                if fresh_b2 and getattr(fresh_b2, "media", None):
                                    cur_b2_media = fresh_b2.media
                                    continue
                                break
                            elif "peer" in err_s or "write" in err_s or "admin" in err_s or "banned from sending" in err_s:
                                mark_target_write_cooldown(u_key, tgt_id, 600)
                                b1_perm_skip = True
                                break
                            else:
                                logger.warning(f"Direct forward error on {u_key}: {e}")
                                break
                    if b1_perm_skip:
                        continue

            # Fallback path C: Turbo 512KB download/upload preserving native video frame (guarded by Render 5GB budget)
            if payload is None and not check_and_enforce_bandwidth_limit(profile, prof_key):
                logger.info(f"⚡ [Download-Reupload OFF] Skipping protected download-upload for [{target_title}]")
                return None

            p = await ensure_payload()
            if not p or not p.get("downloaded_path") or not os.path.exists(p["downloaded_path"]):
                return None

            try:
                sent_msg = await upload_file_with_retry(
                    u_client,
                    tgt_ent,
                    p["downloaded_path"],
                    caption_text,
                    caption_entities,
                    attributes=p.get("video_attrs"),
                    thumb=p.get("thumb_path"),
                    mime_type=p.get("mime_type"),
                    flood_cb=flood_cb,
                )
                if sent_msg:
                    up_sz = getattr(getattr(message, "file", None), "size", 0) or (
                        os.path.getsize(p["downloaded_path"]) if os.path.exists(p["downloaded_path"]) else 0
                    )
                    if up_sz:
                        profile["reupload_bytes"] = int(profile.get("reupload_bytes", 0) or 0) + int(up_sz)
                    if reusable_cloud_media is None:
                        reusable_cloud_media = sent_msg.media
                        reusable_cloud_client = u_client
                    return target_title
            except (ChatWriteForbiddenError, ChannelPrivateError, PeerIdInvalidError, tl_errors.UserBannedInChannelError) as perm_err:
                mark_target_write_cooldown(u_key, tgt_id, 600)
                logger.warning(f"{u_key} cannot write to {target_title} ({type(perm_err).__name__}), cooling down target...")
                if profile.get("auto_remove_banned", True) and u_client is primary_client and acc_id and is_banned_or_dead_error(perm_err, for_target=True):
                    await probe_and_cleanup_if_banned(u_client, tgt_id, acc_id=acc_id, prof_key=prof_key)
                continue
            except Exception as up_err:
                if "banned from sending" in str(up_err).lower() or "write" in str(up_err).lower():
                    mark_target_write_cooldown(u_key, tgt_id, 600)
                classify_and_record_account_error(_resolve_client_uid(u_client), up_err, detail=target_title)
                if profile.get("auto_remove_banned", True) and u_client is primary_client and acc_id and is_banned_or_dead_error(up_err, for_target=True):
                    await probe_and_cleanup_if_banned(u_client, tgt_id, acc_id=acc_id, prof_key=prof_key)
                logger.error(f"Fallback upload error to {target_title} on {u_key}: {up_err}")
        return None

    try:
        # Step 1: Send to first target to prime reusable_cloud_media cleanly
        first_res = await send_to_single_target(target_ids[0], allow_cloud_probe=True)
        if first_res:
            successful_targets.append(first_res)

        # Step 2: Fan out to remaining targets concurrently!
        if len(target_ids) > 1:
            tgt_sem = asyncio.Semaphore(5)

            async def _fan(tid):
                async with tgt_sem:
                    return await send_to_single_target(tid, allow_cloud_probe=(reusable_cloud_media is None))

            rem_results = await asyncio.gather(*(_fan(tid) for tid in target_ids[1:]))
            for r in rem_results:
                if r:
                    successful_targets.append(r)
    finally:
        _cleanup_payload(payload)

    if successful_targets:
        if record_count:
            _record_fingerprint_and_count(profile, fp, count=1, defer_save=defer_save)

        if send_notification and profile.get("notify_on_forward", True):
            notify_id = profile.get("notify_chat_id")
            if notify_id:
                tgt_str = ", ".join(h(t) for t in successful_targets)
                src_addr = ""
                try:
                    cached_ent = entity_caches.get((f"u_{acc_id}", source_chat_id)) or entity_caches.get((f"u_{acc_id}", src_canon))
                    if cached_ent is not None:
                        src_addr = format_chat_address(cached_ent, source_chat_id, profile=profile)
                    else:
                        uname_fallback = ""
                        if acc_id:
                            for d_it in dialog_caches.get(acc_id, {}).get("list", []):
                                if to_canonical_id(d_it.get("id", 0)) == src_canon and d_it.get("username"):
                                    uname_fallback = str(d_it["username"])
                                    break
                        src_addr = (
                            f"https://t.me/{uname_fallback} (@{uname_fallback})"
                            if uname_fallback
                            else format_chat_address(None, source_chat_id, profile=profile)
                        )
                except Exception:
                    src_addr = ""
                addr_line = f"🔗 <b>অ্যাড্রেস:</b> <code>{h(src_addr)}</code>\n" if src_addr else ""
                try:
                    await bot_client.send_message(
                        notify_id,
                        f"🎬 <b>নতুন ভিডিও সফলভাবে ফরোয়ার্ড হয়েছে!</b>\n\n"
                        f"📥 <b>সোর্স:</b> {h(source_title)}\n"
                        f"{addr_line}"
                        f"📤 <b>টার্গেটসমূহ ({len(successful_targets)}টি):</b> {tgt_str}\n"
                        f"📁 <b>সাইজ:</b> {h(format_size(file_size))}\n"
                        f"📊 <b>সর্বমোট ফরোয়ার্ড:</b> <code>{profile.get('forwarded_count', 0)}</code> টি"
                    )
                except Exception as e:
                    logger.warning(f"Notification skipped: {e}")

    return successful_targets

# ==================== ASYNC VIDEO QUEUE WORKER ====================

video_queue: asyncio.Queue = asyncio.Queue()
account_video_queues: dict[int, asyncio.Queue] = {}
account_video_workers: dict[int, asyncio.Task] = {}

async def _run_account_video_worker(acc_uid: int, aq: asyncio.Queue):
    logger.info(f"🎬 Video forward worker online for account {acc_uid}.")
    while True:
        try:
            item = await aq.get()
            try:
                if item is None:
                    break
                src_client, msg, chat_id, s_title, prof_key = item
                try:
                    await distribute_video(src_client, msg, chat_id, s_title, prof_key, send_notification=True)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error(f"Worker error in video forwarding (acc={acc_uid}): {e}")
            finally:
                aq.task_done()
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Video worker loop error (acc={acc_uid}): {e}")
            await asyncio.sleep(1)

def _dispatch_video_item(item):
    src_client = item[0]
    acc_uid = _resolve_client_uid(src_client) or 0
    aq = account_video_queues.get(acc_uid)
    if aq is None:
        aq = asyncio.Queue()
        account_video_queues[acc_uid] = aq
    worker = account_video_workers.get(acc_uid)
    if worker is None or worker.done():
        account_video_workers[acc_uid] = asyncio.create_task(_run_account_video_worker(acc_uid, aq))
    aq.put_nowait(item)

async def video_forward_worker():
    logger.info("🎬 Video forward queue dispatcher online (multi-account parallel mode).")
    while True:
        try:
            item = await video_queue.get()
            try:
                if item is None:
                    for aq in list(account_video_queues.values()):
                        aq.put_nowait(None)
                    break
                _dispatch_video_item(item)
            finally:
                video_queue.task_done()
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Worker error in video dispatcher: {e}")
            await asyncio.sleep(1)

def enqueue_incoming_video(src_client: TelegramClient, message, chat_id: int, source_title: str, prof_key: str):
    canon = to_canonical_id(chat_id)
    acc_uid = _resolve_client_uid(src_client) or 0
    dedup_key = (prof_key, acc_uid, canon, message.id)
    bot_shared_key = (prof_key, canon, message.id)
    now = time.monotonic()

    if len(recent_dispatched) > 1000:
        cutoff = now - 120
        for k in [k for k, t in recent_dispatched.items() if t < cutoff]:
            recent_dispatched.pop(k, None)

    if acc_uid == 0 and bot_shared_key in recent_dispatched and (now - recent_dispatched[bot_shared_key] < 60):
        return
    if dedup_key in recent_dispatched and (now - recent_dispatched[dedup_key] < 60):
        return
    recent_dispatched[dedup_key] = now
    recent_dispatched[bot_shared_key] = now
    video_queue.put_nowait((src_client, message, chat_id, source_title, prof_key))

# ==================== SOURCE AUTO LINK-JOINER (>50 VIDEOS) ====================

auto_join_queue: asyncio.Queue = asyncio.Queue()
auto_join_seen_links: dict[tuple[int, str], float] = {}
auto_join_cooldown_until: dict[tuple[int, str], float] = {}

def is_account_already_member(acc_id: int | None, ent, canon_key: str, prof: dict) -> bool:
    if ent is not None and isinstance(ent, types.Channel):
        if getattr(ent, "left", True) is False:
            return True
    pid = normalize_peer_id(ent) if ent is not None else 0
    pcanon = to_canonical_id(pid) if pid else 0
    if pcanon:
        for d in dialog_caches.get(acc_id, {}).get("list", []) if acc_id else []:
            if to_canonical_id(d.get("id", 0)) == pcanon:
                return True
        for s in prof.get("source_ids", []):
            if to_canonical_id(s) == pcanon:
                return True
        for aj in prof.get("auto_joined_groups", []):
            if to_canonical_id(aj.get("id", 0)) == pcanon:
                return True
    if canon_key:
        for aj in prof.get("auto_joined_groups", []):
            if aj.get("canon_key") == canon_key:
                return True
    return False

def record_auto_joined_group(
    prof_key: str,
    peer_id: int,
    title: str,
    link_url: str,
    canon_key: str,
    videos: int,
    source_title: str,
    acc_id: int | None = None,
    ent=None,
) -> dict:
    prof = get_profile(prof_key)
    uname = getattr(ent, "username", None) if ent is not None else None
    final_link = link_url or (f"https://t.me/{uname}" if uname else f"ID: {peer_id}")
    if uname and (not final_link or final_link.startswith("tg://")):
        final_link = f"https://t.me/{uname}"
    clean_title = (str(title or peer_id)).strip()[:64] or str(peer_id)
    entry = {
        "id": int(peer_id),
        "title": clean_title,
        "link": final_link,
        "canon_key": canon_key,
        "videos": int(videos),
        "source_title": str(source_title or "Source Group")[:48],
        "joined_at": now_bst_str(),
        "joined_ts": time.time(),
    }
    canon_pid = to_canonical_id(peer_id)
    is_bg_acc = bool(acc_id is not None and prof.get("active_account_id") and int(prof["active_account_id"]) != int(acc_id))
    if is_bg_acc:
        acfs = prof.setdefault("account_configs", {})
        cfg = acfs.setdefault(str(acc_id), {"source_ids": [], "source_titles": {}, "target_ids": [], "target_titles": {}, "auto_joined_groups": []})
        existing_c = cfg.setdefault("auto_joined_groups", [])
        cfg["auto_joined_groups"] = [
            entry,
            *[x for x in existing_c if to_canonical_id(x.get("id", 0)) != canon_pid],
        ][:200]
    else:
        existing = prof.setdefault("auto_joined_groups", [])
        prof["auto_joined_groups"] = [
            entry,
            *[x for x in existing if to_canonical_id(x.get("id", 0)) != canon_pid],
        ][:200]
    save_state()

    if acc_id and acc_id in dialog_caches and isinstance(dialog_caches[acc_id].get("list"), list):
        dlist = dialog_caches[acc_id]["list"]
        if not any(to_canonical_id(d.get("id", 0)) == canon_pid for d in dlist):
            is_ch = isinstance(ent, types.Channel) and not getattr(ent, "megagroup", False)
            dlist.insert(0, {
                "id": int(peer_id),
                "title": clean_title,
                "type": "channel" if is_ch else "group",
                "username": uname,
                "source": "user",
            })
    return entry

def enqueue_source_auto_join_links(
    src_client: TelegramClient,
    acc_id: int,
    message,
    chat_id: int,
    source_title: str,
    prof_key: str,
) -> int:
    links = extract_telegram_links_from_message(message)
    if not links:
        return 0
    prof = get_profile(prof_key)
    if not prof.get("auto_join_links", True):
        return 0

    now = time.monotonic()
    if len(auto_join_seen_links) > 2000:
        cutoff = now - 21600
        for k in [k for k, t in auto_join_seen_links.items() if t < cutoff]:
            auto_join_seen_links.pop(k, None)

    src_canon_str = str(to_canonical_id(chat_id))
    joined_keys = {aj.get("canon_key") for aj in prof.get("auto_joined_groups", []) if aj.get("canon_key")}
    queued = 0
    for ck, disp_url in links:
        if ck in (f"cid:{src_canon_str}", f"peer:{chat_id}") or ck in joined_keys:
            continue
        seen_k = (acc_id or 0, ck)
        prev_ts = auto_join_seen_links.get(seen_k)
        if prev_ts is not None and (now - prev_ts < 21600):
            continue
        auto_join_seen_links[seen_k] = now
        auto_join_queue.put_nowait((src_client, acc_id, prof_key, ck, disp_url, source_title, chat_id))
        queued += 1
    return queued

async def process_auto_join_candidate(
    uc: TelegramClient,
    acc_id: int,
    prof_key: str,
    canon_key: str,
    disp_url: str,
    source_title: str,
    src_chat_id: int = 0,
) -> dict:
    prof = get_profile(prof_key)
    if not prof.get("auto_join_links", True):
        return {"status": "disabled"}

    is_invite = canon_key.startswith("inv:")
    cd_scope = "invite" if is_invite else "public"
    cd_until = auto_join_cooldown_until.get((acc_id, cd_scope), 0.0)
    if cd_until > time.time():
        return {"status": "cooldown", "wait": int(cd_until - time.time())}

    ent = None
    freshly_joined = False
    kept_joined = False
    status_note = "error"
    try:
        for _ in range(2):
            try:
                ent, freshly_joined, status_note = await resolve_chat_link_for_hunt(
                    uc, canon_key, allow_join=is_invite, acc_id=acc_id
                )
                break
            except FloodWaitError as fl:
                if is_invite and getattr(fl, "_from_check_invite", False):
                    bkt, lbl, rsn = "check_invite", "প্রাইভেট ইনভাইট চেক", "সোর্স অটো-লিংক চেক করার সময় টেলিগ্রাম ইনভাইট-চেক রেট-লিমিট দিয়েছে"
                elif is_invite:
                    bkt, lbl, rsn = "import_invite", "প্রাইভেট গ্রুপে জয়েন", "সোর্স অটো-লিংকে জয়েন করার সময় টেলিগ্রাম জয়েন রেট-লিমিট দিয়েছে"
                elif canon_key.startswith("user:"):
                    bkt, lbl, rsn = "resolve_user", "পাবলিক ইউজারনেম/লিংক খোঁজা", "সোর্স অটো-লিংক যাচাইয়ের সময় টেলিগ্রাম রিজলভ লিমিট দিয়েছে"
                else:
                    bkt, lbl, rsn = "resolve_chat", "গ্রুপ লিংক যাচাই", "সোর্স অটো-লিংক যাচাইয়ের সময় টেলিগ্রাম রেট-লিমিট দিয়েছে"
                record_account_rate_limit(acc_id, bkt, fl.seconds, lbl, rsn, detail=disp_url)
                if fl.seconds > 120:
                    auto_join_cooldown_until[(acc_id, cd_scope)] = time.time() + fl.seconds
                    return {"status": "flood", "seconds": fl.seconds}
                await asyncio.sleep(fl.seconds + 2)

        if status_note == "too_many_channels":
            record_account_rate_limit(
                acc_id, "too_many_channels", 0, "সর্বোচ্চ চ্যানেল জয়েন সীমা (~৫০০)",
                "অ্যাকাউন্টের সর্বোচ্চ চ্যানেল সীমা পূর্ণ হওয়ায় অটো-জয়েন সাময়িক থেমেছে",
                detail=disp_url, sticky=True,
            )
            return {"status": "too_many_channels"}
        if not ent:
            return {"status": status_note}

        pid = normalize_peer_id(ent)
        pcanon = to_canonical_id(pid)
        if src_chat_id and pcanon == to_canonical_id(src_chat_id):
            return {"status": "same_chat"}

        if is_invite and not freshly_joined:
            return {"status": "already_member"}
        if not freshly_joined and is_account_already_member(acc_id, ent, canon_key, prof):
            return {"status": "already_member"}

        vid_total = 0
        for _ in range(2):
            try:
                vid_total = await count_real_videos_in_chat(uc, ent, min_videos=AUTO_JOIN_MIN_VIDEOS)
                break
            except FloodWaitError as fl:
                record_account_rate_limit(
                    acc_id, "video_count", fl.seconds, "ভিডিও গণনা / সার্চ",
                    "অটো-জয়েন ভিডিও সংখ্যা গণনার সময় টেলিগ্রাম সার্চ লিমিট দিয়েছে", detail=disp_url,
                )
                if fl.seconds > 120:
                    return {"status": "flood", "seconds": fl.seconds}
                await asyncio.sleep(fl.seconds + 2)

        if vid_total <= 0 or vid_total < AUTO_JOIN_MIN_VIDEOS:
            logger.info(f"🚪 [AutoJoin:{acc_id}] Skipping/leaving <{AUTO_JOIN_MIN_VIDEOS} video chat {disp_url} (videos={vid_total})")
            return {"status": "under_min", "videos": vid_total}

        if not freshly_joined:
            for _ in range(2):
                try:
                    if isinstance(ent, types.Channel):
                        await uc(functions.channels.JoinChannelRequest(ent))
                        freshly_joined = True
                    break
                except UserAlreadyParticipantError:
                    return {"status": "already_member"}
                except FloodWaitError as fl:
                    record_account_rate_limit(
                        acc_id, "join_channel", fl.seconds, "পাবলিক গ্রুপে জয়েন",
                        "অটো পাবলিক গ্রুপে জয়েন করার সময় টেলিগ্রাম রেট-লিমিট দিয়েছে", detail=disp_url,
                    )
                    if fl.seconds > 120:
                        auto_join_cooldown_until[(acc_id, "public")] = time.time() + fl.seconds
                        return {"status": "flood", "seconds": fl.seconds}
                    await asyncio.sleep(fl.seconds + 2)
                except tl_errors.InviteRequestSentError:
                    return {"status": "approval_required"}
                except tl_errors.ChannelsTooMuchError as ctm:
                    classify_and_record_account_error(acc_id, ctm, detail=disp_url)
                    record_account_rate_limit(
                        acc_id, "too_many_channels", 0, "সর্বোচ্চ চ্যানেল জয়েন সীমা (~৫০০)",
                        "অ্যাকাউন্টের সর্বোচ্চ চ্যানেল সীমা পূর্ণ হওয়ায় জয়েন হয়নি",
                        detail=disp_url, sticky=True,
                    )
                    return {"status": "too_many_channels"}
                except Exception as j_err:
                    classify_and_record_account_error(acc_id, j_err, detail=disp_url)
                    logger.warning(f"🤖 [AutoJoin:{acc_id}] Join error for {disp_url}: {j_err}")
                    return {"status": "error"}

        if not freshly_joined:
            return {"status": "not_joined"}

        kept_joined = True
        if prof.get("auto_mute_joined", True):
            try:
                await mute_single_chat(uc, ent, mute=True)
            except Exception:
                pass

        title = getattr(ent, "title", None) or getattr(ent, "username", None) or disp_url
        entry = record_auto_joined_group(
            prof_key, pid, title, disp_url, canon_key, vid_total, source_title, acc_id=acc_id, ent=ent
        )
        logger.info(f"🆕 [AutoJoin:{prof_key}] Joined {entry['title']!r} ({vid_total} videos) from [{source_title}]")

        if prof.get("notify_on_forward", True) and prof.get("notify_chat_id") and bot_client.is_connected():
            try:
                await bot_client.send_message(
                    prof["notify_chat_id"],
                    f"🆕 <b>সোর্স লিংক থেকে নতুন গ্রুপে অটো জয়েন!</b>\n\n"
                    f"📂 <b>গ্রুপ:</b> {h(entry['title'])}\n"
                    f"🎥 <b>মোট ভিডিও:</b> <code>{entry['videos']}</code> টি\n"
                    f"🔗 <b>লিংক:</b> {h(entry['link'])}\n"
                    f"📌 <b>সোর্স গ্রুপ:</b> {h(entry['source_title'])}",
                    buttons=[[Button.inline(f"🆕 নতুন জয়েন করা গ্রুপ ({len(prof['auto_joined_groups'])}টি)", f"aj_pg:{prof_key}:0".encode())]],
                    link_preview=False,
                )
            except Exception:
                pass
        return {"status": "joined", "entry": entry}
    finally:
        if freshly_joined and ent is not None and not kept_joined:
            await leave_chat_verified(uc, ent, acc_id=acc_id, label=disp_url)

account_auto_join_queues: dict[int, asyncio.Queue] = {}
account_auto_join_workers: dict[int, asyncio.Task] = {}

async def _run_account_auto_join_worker(acc_uid: int, aq: asyncio.Queue):
    logger.info(f"🔗 Auto source link-joiner worker online for account {acc_uid}.")
    while True:
        try:
            item = await aq.get()
            try:
                if item is None:
                    break
                src_client, acc_id, prof_key, canon_key, disp_url, source_title, src_chat_id = item
                try:
                    await process_auto_join_candidate(
                        src_client, acc_id, prof_key, canon_key, disp_url, source_title, src_chat_id=src_chat_id
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.warning(f"AutoJoin candidate error (acc={acc_uid}, {disp_url}): {e}")
            finally:
                aq.task_done()
            await asyncio.sleep(2.2)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Worker error in auto_join_worker (acc={acc_uid}): {e}")
            await asyncio.sleep(2)

async def auto_join_worker():
    logger.info("🔗 Auto source link-joiner dispatcher online (multi-account parallel mode).")
    while True:
        try:
            item = await auto_join_queue.get()
            try:
                if item is None:
                    for aq in list(account_auto_join_queues.values()):
                        aq.put_nowait(None)
                    break
                acc_uid = int(item[1] or 0)
                aq = account_auto_join_queues.get(acc_uid)
                if aq is None:
                    aq = asyncio.Queue()
                    account_auto_join_queues[acc_uid] = aq
                w = account_auto_join_workers.get(acc_uid)
                if w is None or w.done():
                    account_auto_join_workers[acc_uid] = asyncio.create_task(_run_account_auto_join_worker(acc_uid, aq))
                aq.put_nowait(item)
            finally:
                auto_join_queue.task_done()
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Worker error in auto_join dispatcher: {e}")
            await asyncio.sleep(2)

# ==================== USERBOT EVENT REGISTRATION ====================

def attach_userbot_listeners(client: TelegramClient, account_uid: int):
    @client.on(events.NewMessage)
    async def on_account_new_message(event):
        if not event.chat_id:
            return
        canon_chat_id = to_canonical_id(event.chat_id)

        for prof_key, profile in list(app_state["profiles"].items()):
            routing = get_profile_account_routing(profile, account_uid)
            if not routing:
                continue

            active_canons = {to_canonical_id(sid) for sid in routing.get("source_ids", [])}
            if canon_chat_id not in active_canons:
                continue

            s_titles = routing.get("source_titles", {})
            source_title = s_titles.get(str(event.chat_id), s_titles.get(str(canon_chat_id), "Source Group"))

            if profile.get("auto_forward_enabled", True) and is_eligible_media(event.message, profile):
                file_size = getattr(event.message.file, "size", 0) if event.message.file else 0
                logger.info(f"🚨 [Acc:{account_uid}] New media in [{source_title}] ({format_size(file_size)}) -> Queue")
                enqueue_incoming_video(client, event.message, event.chat_id, source_title, prof_key)

            if profile.get("auto_join_links", True):
                q_n = enqueue_source_auto_join_links(client, account_uid, event.message, event.chat_id, source_title, prof_key)
                if q_n:
                    logger.info(f"🔗 [Acc:{account_uid}] Queued {q_n} link(s) from [{source_title}] for >50 video auto-join")

async def _recover_bot_session(client: TelegramClient, reason: str, delay_s: int = 0) -> bool:
    """Regenerates a fresh Telethon bot session cleanly so the bot never exits on AuthKeyDuplicatedError."""
    logger.warning(f"🔄 {reason}; regenerating fresh bot session...")
    if delay_s > 0:
        await asyncio.sleep(delay_s)
    try:
        await client.disconnect()
    except Exception:
        pass
    client.session = StringSession()
    try:
        await client.start(bot_token=BOT_TOKEN)
        return True
    except Exception as re_e:
        logger.error(f"Bot session regeneration error: {re_e}")
        return False

async def run_client_forever(client: TelegramClient, label: str):
    """Keeps Telethon client running 24/7 with automatic reconnect backoff"""
    backoff = 5
    while True:
        try:
            if not client.is_connected():
                await client.connect()
            await client.run_until_disconnected()
            logger.warning(f"⚠️ {label} disconnected cleanly. Reconnecting in {backoff}s...")
        except asyncio.CancelledError:
            break
        except (tl_errors.AuthKeyDuplicatedError, tl_errors.AuthKeyUnregisteredError) as fatal_auth:
            if client is bot_client:
                if await _recover_bot_session(client, f"Bot session invalidated ({type(fatal_auth).__name__})"):
                    backoff = 5
                    continue
            else:
                logger.error(f"❌ {label} session invalidated ({type(fatal_auth).__name__}). Reconnect via /login QR.")
                for k, v in list(user_clients.items()):
                    if v is client:
                        classify_and_record_account_error(k, fatal_auth, detail=label)
                        user_clients.pop(k, None)
                break
        except Exception as e:
            if "authkeyduplicated" in str(e).lower():
                if client is bot_client:
                    if await _recover_bot_session(client, "Bot session duplicated"):
                        backoff = 5
                        continue
                else:
                    logger.error(f"❌ {label} session duplicated/invalidated. Reconnect via /login QR.")
                    for k, v in list(user_clients.items()):
                        if v is client:
                            record_account_health_issue(
                                k, "session_invalid", "সেশন বিচ্ছিন্ন / ডুপ্লিকেট",
                                "একই সেশন অন্য জায়গায় ব্যবহার হওয়ায় সংযোগ বিচ্ছিন্ন হয়েছে — আবার QR দিয়ে কানেক্ট করুন।",
                                severity="critical", detail=label,
                            )
                            user_clients.pop(k, None)
                    break
            logger.error(f"⚠️ {label} connection error ({e}). Reconnecting in {backoff}s...")
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 60)

async def start_user_account(session_str: str, phone: str = "") -> tuple[int, TelegramClient]:
    """Boots a Userbot TelegramClient from StringSession and registers it live"""
    client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
    try:
        await client.start()
        me = await client.get_me()
    except Exception:
        try:
            await client.disconnect()
        except Exception:
            pass
        raise
    uid = me.id
    full_name = f"{me.first_name or ''} {me.last_name or ''}".strip() or str(uid)

    app_state["accounts"][str(uid)] = {
        "uid": uid,
        "session_string": client.session.save(),
        "name": full_name,
        "username": getattr(me, "username", None),
        "phone": getattr(me, "phone", None) or phone,
    }
    save_state()

    user_clients[uid] = client
    attach_userbot_listeners(client, uid)

    asyncio.create_task(scan_account_dialogs(uid, force_refresh=True))
    logger.info(f"✅ Userbot Online: {full_name} (ID: {uid})")
    return uid, client

# ==================== TURBO BULK SYNC WORKER ====================

async def resilient_iter_messages(
    client: TelegramClient,
    entity,
    *,
    filter_obj=None,
    server_total: int = 0,
    should_stop_fn=None,
    label: str = "",
):
    """
    Iterates ALL matching messages safely across 10,000-100,000+ message channels:
    - Retries transient FloodWait / Timeout / Connection / Server errors resuming from exact offset_id
    - Recovers via reverse=False if Telegram reverse=True stops early on cleared-history holes
    """
    seen_msg_ids: set[int] = set()
    last_id = 0
    retries = 0

    while retries < 8:
        if should_stop_fn and should_stop_fn():
            return
        try:
            it = client.iter_messages(
                entity,
                limit=None,
                offset_id=last_id,
                filter=filter_obj,
                reverse=True,
                wait_time=0.25,
            )
            async for msg in it:
                if should_stop_fn and should_stop_fn():
                    return
                if not msg or msg.id in seen_msg_ids:
                    continue
                seen_msg_ids.add(msg.id)
                if msg.id > last_id:
                    last_id = msg.id
                yield msg
            break
        except FloodWaitError as fl:
            wait_s = min(fl.seconds + 2, 120)
            record_account_rate_limit(
                _resolve_client_uid(client),
                "history_scan",
                fl.seconds,
                "মেসেজ হিস্টোরি স্ক্যান",
                "বড় গ্রুপের মেসেজ হিস্টোরি দ্রুত স্ক্যান করায় টেলিগ্রাম হিস্টোরি লিমিট দিয়েছে",
                detail=label,
            )
            logger.warning(f"History scan FloodWait ({fl.seconds}s) on {label} at id={last_id}: sleeping {wait_s}s...")
            await asyncio.sleep(wait_s)
            retries += 1
        except (
            asyncio.TimeoutError,
            tl_errors.TimedOutError,
            tl_errors.ServerError,
            tl_errors.RpcCallFailError,
            ConnectionError,
            OSError,
            ValueError,
        ) as net_e:
            retries += 1
            wait_s = min(4 * retries, 30)
            logger.warning(f"History scan interrupted on {label} at id={last_id} ({net_e}); retry {retries}/8 in {wait_s}s...")
            await asyncio.sleep(wait_s)

    if (not should_stop_fn or not should_stop_fn()) and server_total >= 40 and len(seen_msg_ids) < int(server_total * 0.85):
        logger.info(f"🔄 [{label}] Reverse scan reached {len(seen_msg_ids)}/{server_total}; recovering rest via descending pass")
        desc_offset = 0
        retries = 0
        while retries < 8:
            if should_stop_fn and should_stop_fn():
                return
            try:
                it_desc = client.iter_messages(
                    entity,
                    limit=None,
                    offset_id=desc_offset,
                    filter=filter_obj,
                    reverse=False,
                    wait_time=0.25,
                )
                async for msg in it_desc:
                    if should_stop_fn and should_stop_fn():
                        return
                    if not msg:
                        continue
                    if desc_offset == 0 or msg.id < desc_offset:
                        desc_offset = msg.id
                    if msg.id in seen_msg_ids:
                        continue
                    seen_msg_ids.add(msg.id)
                    yield msg
                break
            except FloodWaitError as fl:
                wait_s = min(fl.seconds + 2, 120)
                await asyncio.sleep(wait_s)
                retries += 1
            except (
                asyncio.TimeoutError,
                tl_errors.TimedOutError,
                tl_errors.ServerError,
                tl_errors.RpcCallFailError,
                ConnectionError,
                OSError,
                ValueError,
            ):
                retries += 1
                await asyncio.sleep(min(4 * retries, 30))

async def _batch_forward_unrestricted(
    src_client: TelegramClient,
    s_entity,
    source_id: int,
    src_canon: int,
    s_title: str,
    batch: list,
    profile: dict,
    prof_key: str,
    target_ids: list[int],
    flood_cb=None,
    should_stop_fn=None,
) -> tuple[int, list]:
    """
    Forwards up to 15 unrestricted videos per RPC via ForwardMessagesRequest(drop_author=True).
    - Respects account_flood_until & adaptive pacing to prevent hourly 3300s lockouts
    - Waits out FloodWait cleanly once & retries the batch (NEVER splits FloodWait into 15-20x loops!)
    - Only splits non-flood item errors per-message before falling back to download+upload
    """
    valid_targets = [tid for tid in target_ids if to_canonical_id(tid) != src_canon]
    if not valid_targets or not batch:
        return 0, []

    acc_id = profile.get("active_account_id")
    drop_caps = profile.get("caption_mode", "original") != "original"
    msg_ids = [m.id for m in batch]

    user_ok_targets = 0
    bot_only_targets: list[int] = []
    fallback_msgs_by_id: dict[int, object] = {}

    async def handle_wait(secs: int):
        if flood_cb:
            await flood_cb(secs)
        else:
            await wait_out_flood(acc_id, secs, should_stop_fn=should_stop_fn)

    async def send_forward_ids(tgt_ent, tid: int, id_list: list[int]) -> tuple[bool, bool, bool]:
        """Returns (success, was_restricted, was_flood_aborted)."""
        for attempt in range(4):
            if should_stop_fn and should_stop_fn():
                return False, False, True
            rem_lock = int(account_flood_until.get(acc_id, 0.0) - time.time()) if acc_id else 0
            if rem_lock > 2:
                await handle_wait(rem_lock)
                if should_stop_fn and should_stop_fn():
                    return False, False, True

            t0 = time.monotonic()
            try:
                await src_client(functions.messages.ForwardMessagesRequest(
                    from_peer=s_entity,
                    id=id_list,
                    to_peer=tgt_ent,
                    random_id=[helpers.generate_random_long() for _ in id_list],
                    drop_author=True,
                    drop_media_captions=drop_caps,
                ))
                elapsed = time.monotonic() - t0
                # Detect hidden Telethon internal flood sleep (>8s) and slow pacing proactively!
                if acc_id and elapsed > 8.0:
                    cur_p = account_pace_delay.get(acc_id, 1.5)
                    new_p = min(max(cur_p * 1.4, 2.8), 6.0)
                    account_pace_delay[acc_id] = new_p
                    record_account_rate_limit(
                        acc_id,
                        "forward",
                        int(elapsed),
                        "ভিডিও ফরোয়ার্ড (অটো-পজ)",
                        "একটানা দ্রুত ফরোয়ার্ড করায় টেলিগ্রাম অটো সাময়িক পজ দিয়েছিল",
                        detail=s_title,
                    )
                    logger.info(f"⚠️ Internal Telegram flood pause detected ({elapsed:.1f}s); raising batch pace to {new_p:.1f}s")
                    await asyncio.sleep(2.5)
                return True, False, False
            except ChatForwardsRestrictedError:
                restricted_source_chats.add(src_canon)
                logger.info(f"Batch forward restricted on {s_title} -> switching to Turbo transfer")
                return False, True, False
            except FloodWaitError as fl:
                logger.warning(f"Batch Forward FloodWait ({fl.seconds}s) on [{acc_id}] -> handling cleanly")
                record_account_rate_limit(
                    acc_id,
                    "forward",
                    fl.seconds,
                    "ভিডিও ব্যাচ ফরোয়ার্ড",
                    "একটানা দ্রুত অনেক ভিডিও ফরোয়ার্ড করায় টেলিগ্রাম স্প্যাম-গার্ড বিরতি দিয়েছে",
                    detail=s_title,
                )
                await handle_wait(fl.seconds)
                if should_stop_fn and should_stop_fn():
                    return False, False, True
                continue
            except (ChatWriteForbiddenError, ChannelPrivateError, PeerIdInvalidError):
                bot_only_targets.append(tid)
                return False, False, False
            except Exception as e:
                classify_and_record_account_error(acc_id, e, detail=s_title)
                err_s = str(e).lower()
                if "protected" in err_s or "chat_forwards_restricted" in err_s or ("forward" in err_s and "restrict" in err_s):
                    restricted_source_chats.add(src_canon)
                    return False, True, False
                logger.warning(f"Batch RPC error on {tid} (count={len(id_list)}): {e}")
                return False, False, False
        return False, False, True

    for tid in valid_targets:
        tgt_ent = await get_entity_safe(src_client, tid, f"u_{acc_id}")
        if not tgt_ent:
            bot_only_targets.append(tid)
            continue

        ok, is_restr, hit_flood = await send_forward_ids(tgt_ent, tid, msg_ids)
        if is_restr:
            return 0, batch
        if hit_flood:
            return 0, []
        if ok:
            user_ok_targets += 1
            continue

        # Only split into individual calls for non-flood item errors (never FloodWaitError)
        if tid not in bot_only_targets and len(batch) > 1:
            indiv_ok = 0
            for m in batch:
                m_ok, m_restr, m_flood = await send_forward_ids(tgt_ent, tid, [m.id])
                if m_restr:
                    return 0, batch
                if m_flood:
                    break
                if m_ok:
                    indiv_ok += 1
                else:
                    fallback_msgs_by_id[m.id] = m
            if indiv_ok > 0:
                user_ok_targets += 1
        elif tid not in bot_only_targets:
            fallback_msgs_by_id[batch[0].id] = batch[0]

    # Adaptive spacing prevents triggering Telegram's 1-hour 3300s ban after 2,000 videos
    if user_ok_targets > 0:
        spd_mode = profile.get("sync_speed_mode", "balanced")
        spd_default = {"safe": 2.4, "balanced": 1.4, "turbo": 0.8}.get(spd_mode, 1.4)
        pace_delay = max(account_pace_delay.get(acc_id, spd_default), spd_default if spd_mode == "safe" else 0.6) if acc_id else spd_default
        await asyncio.sleep(pace_delay)

    succeeded_msgs = [m for m in batch if m.id not in fallback_msgs_by_id]
    rej_msgs = list(fallback_msgs_by_id.values())

    if user_ok_targets > 0:
        for m in succeeded_msgs:
            _record_fingerprint_and_count(profile, get_media_fingerprint(m), count=1, defer_save=True)

    bot_delivered = 0
    if bot_only_targets:
        for m in succeeded_msgs:
            res = await distribute_video(
                src_client, m, source_id, s_title, prof_key,
                send_notification=False, target_ids_override=bot_only_targets, defer_save=True, flood_cb=flood_cb,
                record_count=(user_ok_targets == 0),
            )
            if res:
                bot_delivered += 1

    if user_ok_targets > 0:
        return len(succeeded_msgs), rej_msgs
    if bot_delivered > 0:
        return bot_delivered, rej_msgs
    return 0, batch

async def run_multi_bulk_sync(
    prof_key: str,
    limit_count: int | None,
    reply_chat_id: int,
    status_msg_id: int,
    acc_id: int | None = None,
):
    profile = get_profile(prof_key)
    acc_id = acc_id if acc_id is not None else profile.get("active_account_id")
    sync_state = get_active_sync(prof_key, acc_id)
    sync_state["running"] = True
    sync_state["should_stop"] = False
    sync_state["copied"] = 0
    sync_state["scanned"] = 0
    sync_state["chat_id"] = reply_chat_id
    sync_state["msg_id"] = status_msg_id
    sync_state["task"] = asyncio.current_task()

    routing = get_profile_account_routing(profile, acc_id)
    source_ids = list(routing["source_ids"]) if routing else list(profile.get("source_ids", []))
    target_ids = list(routing["target_ids"]) if routing else list(profile.get("target_ids", []))
    source_titles_map = dict(routing["source_titles"]) if routing else dict(profile.get("source_titles", {}))
    acc_name = app_state.get("accounts", {}).get(str(acc_id), {}).get("name", str(acc_id)) if acc_id else "Account"
    src_client = user_clients.get(acc_id) if (acc_id and acc_id in user_clients) else None

    if not src_client:
        await safe_edit_by_id(
            reply_chat_id, status_msg_id,
            "⚠️ পুরোনো হিস্টোরি সিঙ্ক করতে হলে আপনার অ্যাকাউন্টটি কানেক্ট থাকতে হবে!\n"
            "নিচের বাটন থেকে অ্যাকাউন্ট কানেক্ট করুন:",
            buttons=[[Button.inline("📲 অ্যাকাউন্ট কানেক্ট করুন", f"login:{prof_key}".encode())], [Button.inline("🔙 মূল মেন্যু", f"home:{prof_key}".encode())]]
        )
        sync_state["running"] = False
        sync_state["task"] = None
        return

    if not source_ids or not target_ids:
        await safe_edit_by_id(
            reply_chat_id, status_msg_id,
            "⚠️ সোর্স এবং টার্গেট উভয় গ্রুপ সিলেক্ট থাকতে হবে!",
            buttons=[[Button.inline("🔙 মূল মেন্যু", f"home:{prof_key}".encode())]]
        )
        sync_state["running"] = False
        sync_state["task"] = None
        return

    copied = 0
    scanned = 0
    skipped_dup = 0
    skipped_sticker = 0
    skipped_filter = 0
    skipped_protected = 0
    skipped_other = 0
    failed = 0
    cur_expected = 0
    last_edit = 0.0
    unsaved_ops = 0
    last_cooldown_at = 0
    state_lock = asyncio.Lock()

    def _classify_ineligible(msg) -> None:
        nonlocal skipped_sticker, skipped_filter, skipped_other
        if not msg or not getattr(msg, "media", None):
            skipped_other += 1
        elif is_sticker_message(msg) or (getattr(msg, "gif", None) and not is_video_message(msg)):
            skipped_sticker += 1
        elif is_video_message(msg):
            skipped_filter += 1
        else:
            skipped_other += 1

    def _skip_summary_line() -> str:
        parts_s = [f"♻️ ডুপ্লিকেট বাদ: <code>{skipped_dup}</code>"]
        if skipped_sticker:
            parts_s.append(f"🎭 স্টিকার/GIF: <code>{skipped_sticker}</code>")
        if skipped_filter:
            parts_s.append(f"🎛️ ফিল্টার বাদ: <code>{skipped_filter}</code>")
        if skipped_protected:
            parts_s.append(f"🔒 প্রোটেক্টেড বাদ: <code>{skipped_protected}</code>")
        if skipped_other or (not skipped_sticker and not skipped_filter and not skipped_protected):
            parts_s.append(f"⏭️ অন্যান্য বাদ: <code>{skipped_other}</code>")
        parts_s.append(f"⚠️ ব্যর্থ: <code>{failed}</code>")
        return " | ".join(parts_s)

    async def sync_flood_cb(secs: int):
        await wait_out_flood(
            acc_id,
            secs,
            reply_chat_id=reply_chat_id,
            status_msg_id=status_msg_id,
            prof_key=prof_key,
            copied=copied,
            should_stop_fn=lambda: bool(sync_state["should_stop"]),
        )

    async def maybe_update_progress(current_title: str, mode_label: str, force: bool = False):
        nonlocal last_edit
        if sync_state["should_stop"]:
            return
        now = time.monotonic()
        if not force and (now - last_edit < 4.0):
            return
        last_edit = now
        exp_txt = f" (মোট: ~<code>{cur_expected}</code>)" if cur_expected > 0 else ""
        stop_cb = f"stop:{prof_key}:{acc_id}".encode("utf-8") if acc_id is not None else f"stop:{prof_key}".encode("utf-8")
        if len(stop_cb) > 64:
            stop_cb = f"stop:{prof_key}".encode("utf-8")
        try:
            await safe_edit_by_id(
                reply_chat_id,
                status_msg_id,
                f"⚡ <b>মাল্টি-সিঙ্ক চলছে ({mode_label})...</b>\n"
                f"👤 <b>অ্যাকাউন্ট:</b> {h(acc_name)}\n\n"
                f"📥 সোর্স: <code>{len(source_ids)}</code> টি | 📤 টার্গেট: <code>{len(target_ids)}</code> টি\n"
                f"🎬 বর্তমান চ্যাট: <b>{h(current_title)}</b>{exp_txt}\n"
                f"🔎 স্ক্যান: <code>{scanned}</code> | ✅ ফরোয়ার্ড: <code>{copied}</code> টি\n"
                f"{_skip_summary_line()}\n\n"
                f"🚀 <i>টার্বো পাইপলাইন সক্রিয়...</i>",
                buttons=[[Button.inline("🛑 সিঙ্ক থামান (Stop)", stop_cb)]]
            )
        except MessageNotModifiedError:
            pass
        except Exception:
            pass

    async def maybe_cooldown_pause(current_title: str):
        nonlocal last_cooldown_at
        spd_mode = profile.get("sync_speed_mode", "balanced")
        cooldown_every = {"safe": 250, "balanced": 400, "turbo": 600}.get(spd_mode, 400)
        if copied - last_cooldown_at >= cooldown_every and not sync_state["should_stop"]:
            last_cooldown_at = copied
            await maybe_update_progress(current_title, "রেট-সেফ বিরতি (১০ সে.)", force=True)
            for _ in range(5):
                if sync_state["should_stop"]:
                    return
                await asyncio.sleep(2.0)

    was_cancelled = False
    try:
        # Immediately surface remaining FloodWait cooldown if account is already rate-limited!
        if acc_id:
            pre_rem = int(account_flood_until.get(acc_id, 0.0) - time.time())
            if pre_rem > 3:
                await sync_flood_cb(pre_rem)

        for sid in source_ids:
            if sync_state["should_stop"] or (limit_count and copied >= limit_count):
                break

            try:
                s_entity = await get_entity_safe(src_client, sid, f"u_{acc_id}")
                if not s_entity:
                    if profile.get("auto_remove_banned", True):
                        await probe_and_cleanup_if_banned(src_client, sid, acc_id=acc_id, prof_key=prof_key)
                    continue

                src_canon = to_canonical_id(sid)
                s_title = source_titles_map.get(str(sid), profile.get("source_titles", {}).get(str(sid), getattr(s_entity, "title", str(sid))))
                if getattr(s_entity, "noforwards", False):
                    restricted_source_chats.add(src_canon)

                # Probe Video gallery, Document files, AND Gif/Animation index (Telegram indexes muted MP4s under InputMessagesFilterGif!)
                scan_passes: list[tuple[object | None, int, str]] = []
                if profile.get("media_filter", "video_only") == "video_only":
                    vid_tot = 0
                    doc_tot = 0
                    gif_tot = 0
                    try:
                        vid_probe = await src_client.get_messages(s_entity, limit=1, filter=types.InputMessagesFilterVideo)
                        vid_tot = getattr(vid_probe, "total", 0) or len(vid_probe)
                    except Exception:
                        pass
                    try:
                        doc_probe = await src_client.get_messages(s_entity, limit=1, filter=types.InputMessagesFilterDocument)
                        doc_tot = getattr(doc_probe, "total", 0) or len(doc_probe)
                    except Exception:
                        pass
                    try:
                        gif_probe = await src_client.get_messages(s_entity, limit=1, filter=types.InputMessagesFilterGif)
                        gif_tot = getattr(gif_probe, "total", 0) or len(gif_probe)
                    except Exception:
                        pass
                    if vid_tot > 0:
                        scan_passes.append((types.InputMessagesFilterVideo, vid_tot, "VideoIndex"))
                    if doc_tot > 0:
                        scan_passes.append((types.InputMessagesFilterDocument, doc_tot, "DocIndex"))
                    if gif_tot > 0:
                        scan_passes.append((types.InputMessagesFilterGif, gif_tot, "GifIndex"))
                    if not scan_passes:
                        scan_passes.append((None, 0, "FullHistory"))
                else:
                    scan_passes.append((None, 0, "AllMedia"))

                dup_on = profile.get("duplicate_protection", True)
                seen_set = set(profile.get("seen_fingerprints", [])) if dup_on else set()
                seen_source_msg_ids: set[int] = set()

                for pass_filter, pass_total, pass_name in scan_passes:
                    if sync_state["should_stop"] or (limit_count and copied >= limit_count):
                        break

                    cur_expected = pass_total
                    logger.info(f"📂 [{prof_key}] Scanning '{s_title}' ({sid}) | pass={pass_name} | expected={pass_total or 'all'}")

                    fallback_seed_msgs = []
                    raw_iter = resilient_iter_messages(
                        src_client,
                        s_entity,
                        filter_obj=pass_filter,
                        server_total=pass_total,
                        should_stop_fn=lambda: bool(sync_state["should_stop"] or (limit_count and copied >= limit_count)),
                        label=f"{s_title}:{pass_name}",
                    )

                    async def dedup_msg_iter():
                        async for m in raw_iter:
                            if m.id in seen_source_msg_ids:
                                continue
                            seen_source_msg_ids.add(m.id)
                            yield m

                    msg_iter = dedup_msg_iter()

                    # Stage A (Unrestricted sources): Safe Paced Batch Direct Forward via ForwardMessagesRequest
                    if src_canon not in restricted_source_chats:
                        batch = []
                        async for msg in msg_iter:
                            if sync_state["should_stop"] or (limit_count and copied >= limit_count):
                                break
                            scanned += 1
                            sync_state["scanned"] = scanned

                            if not is_eligible_media(msg, profile):
                                _classify_ineligible(msg)
                                if scanned % 80 == 0:
                                    await maybe_update_progress(s_title, "ব্যাচ স্ক্যান")
                                continue

                            fp = get_media_fingerprint(msg)
                            if dup_on and fp:
                                if fp in seen_set:
                                    skipped_dup += 1
                                    if skipped_dup % 100 == 0:
                                        await maybe_update_progress(s_title, "ব্যাচ স্ক্যান")
                                    continue
                                seen_set.add(fp)

                            _, (sw, sh) = build_video_attributes(msg, None)
                            is_broken = is_video_message(msg) and getattr(msg, "document", None) and (sw <= 16 or sh <= 16)
                            if is_broken and profile.get("allow_download_reupload", True):
                                res = await distribute_video(
                                    src_client, msg, sid, s_title, prof_key,
                                    send_notification=False, defer_save=True, flood_cb=sync_flood_cb
                                )
                                if res:
                                    copied += 1
                                    unsaved_ops += 1
                                    sync_state["copied"] = copied
                                else:
                                    failed += 1
                            else:
                                batch.append(msg)

                            spd_batch_sz = {"safe": 10, "balanced": BULK_BATCH_SIZE, "turbo": 20}.get(profile.get("sync_speed_mode", "balanced"), BULK_BATCH_SIZE)
                            max_batch = min(spd_batch_sz, limit_count - copied) if limit_count else spd_batch_sz
                            if len(batch) >= max(1, max_batch):
                                ok_n, rej = await _batch_forward_unrestricted(
                                    src_client, s_entity, sid, src_canon, s_title, batch, profile, prof_key, target_ids,
                                    flood_cb=sync_flood_cb, should_stop_fn=lambda: bool(sync_state["should_stop"])
                                )
                                batch = []
                                if ok_n:
                                    copied += ok_n
                                    unsaved_ops += ok_n
                                    sync_state["copied"] = copied
                                if rej:
                                    fallback_seed_msgs.extend(rej)
                                if unsaved_ops >= 15:
                                    save_state()
                                    unsaved_ops = 0
                                await maybe_update_progress(s_title, "ডিরেক্ট ফরোয়ার্ড")
                                await maybe_cooldown_pause(s_title)
                                if src_canon in restricted_source_chats:
                                    break

                            if limit_count and copied >= limit_count:
                                break

                        if batch and not sync_state["should_stop"] and (not limit_count or copied < limit_count):
                            ok_n, rej = await _batch_forward_unrestricted(
                                src_client, s_entity, sid, src_canon, s_title, batch, profile, prof_key, target_ids,
                                flood_cb=sync_flood_cb, should_stop_fn=lambda: bool(sync_state["should_stop"])
                            )
                            if ok_n:
                                copied += ok_n
                                unsaved_ops += ok_n
                                sync_state["copied"] = copied
                            if rej:
                                fallback_seed_msgs.extend(rej)

                    drain_remaining_iter = (src_canon in restricted_source_chats)
                    if not drain_remaining_iter and not fallback_seed_msgs:
                        continue

                    # Stage B (Restricted/Protected or fallback items): 2x Prefetch + 2x Upload Workers
                    if not check_and_enforce_bandwidth_limit(profile, prof_key):
                        logger.info(f"⚡ [{prof_key}] Protected Download-Reupload OFF/Guarded -> skipping Stage B on [{s_title}] (0 Render bandwidth used)")
                        skipped_protected += len(fallback_seed_msgs)
                        continue
                    if sync_state["should_stop"] or (limit_count and copied >= limit_count):
                        continue

                    logger.info(f"🚀 [{prof_key}] Running Turbo Prefetch Pipeline on: {s_title} ({pass_name}, seeds={len(fallback_seed_msgs)}, stream={drain_remaining_iter})")
                    prefetch_q: asyncio.Queue = asyncio.Queue(maxsize=4)
                    dl_sem = asyncio.Semaphore(2)
                    active_tasks: set[asyncio.Task] = set()
                    num_upload_workers = 2

                    async def _prefetch_job(m):
                        async with dl_sem:
                            if sync_state["should_stop"]:
                                return None
                            return await prepare_video_payload(src_client, m, src_canon, source_peer=sid)

                    def _spawn_prefetch(m):
                        t = asyncio.create_task(_prefetch_job(m))
                        active_tasks.add(t)
                        t.add_done_callback(active_tasks.discard)
                        return t

                    async def _producer():
                        nonlocal scanned, skipped_dup, skipped_other
                        enqueued = 0
                        try:
                            for seed_m in fallback_seed_msgs:
                                if sync_state["should_stop"] or (limit_count and (copied + enqueued) >= limit_count):
                                    break
                                t = _spawn_prefetch(seed_m)
                                await prefetch_q.put((seed_m, t))
                                enqueued += 1

                            if drain_remaining_iter:
                                async for msg in msg_iter:
                                    if sync_state["should_stop"] or (limit_count and (copied + enqueued) >= limit_count):
                                        break
                                    if not check_and_enforce_bandwidth_limit(profile, prof_key):
                                        break
                                    scanned += 1
                                    sync_state["scanned"] = scanned

                                    if not is_eligible_media(msg, profile):
                                        _classify_ineligible(msg)
                                        continue
                                    fp = get_media_fingerprint(msg)
                                    if dup_on and fp:
                                        if fp in seen_set:
                                            skipped_dup += 1
                                            if skipped_dup % 100 == 0:
                                                await maybe_update_progress(s_title, "টার্বো ৫১২কেবি")
                                            continue
                                        seen_set.add(fp)

                                    t = _spawn_prefetch(msg)
                                    await prefetch_q.put((msg, t))
                                    enqueued += 1
                        except asyncio.CancelledError:
                            raise
                        except Exception as pe:
                            logger.error(f"Prefetch producer error on {s_title}: {pe}")
                        finally:
                            for _ in range(num_upload_workers):
                                await prefetch_q.put(None)

                    async def _upload_worker():
                        nonlocal copied, failed, unsaved_ops
                        while True:
                            item = await prefetch_q.get()
                            if item is None:
                                prefetch_q.task_done()
                                break
                            m, dl_task = item
                            payload = None
                            try:
                                if sync_state["should_stop"] or (limit_count and copied >= limit_count):
                                    dl_task.cancel()
                                    continue
                                try:
                                    payload = await dl_task
                                except asyncio.CancelledError:
                                    raise
                                except Exception as dl_ex:
                                    logger.warning(f"Prefetch failed for msg {m.id}: {dl_ex}")
                                    payload = None

                                if sync_state["should_stop"] or (limit_count and copied >= limit_count):
                                    _cleanup_payload(payload)
                                    continue

                                res = await distribute_video(
                                    src_client, m, sid, s_title, prof_key,
                                    send_notification=False, preloaded=payload, defer_save=True, flood_cb=sync_flood_cb
                                )
                                payload = None
                                async with state_lock:
                                    if res:
                                        copied += 1
                                        unsaved_ops += 1
                                        sync_state["copied"] = copied
                                        if unsaved_ops >= 10:
                                            save_state()
                                            unsaved_ops = 0
                                    else:
                                        failed += 1
                                    await maybe_update_progress(s_title, "টার্বো ৫১২কেবি")
                            finally:
                                _cleanup_payload(payload)
                                prefetch_q.task_done()

                    prod_task = asyncio.create_task(_producer())
                    workers = [asyncio.create_task(_upload_worker()) for _ in range(num_upload_workers)]
                    try:
                        await asyncio.gather(*workers)
                    finally:
                        prod_task.cancel()
                        for w in workers:
                            if not w.done():
                                w.cancel()
                        await asyncio.gather(prod_task, *workers, return_exceptions=True)
                        for t in list(active_tasks):
                            if not t.done():
                                t.cancel()
                        while not prefetch_q.empty():
                            left = prefetch_q.get_nowait()
                            if left and isinstance(left, tuple):
                                _, lt = left
                                if not lt.done():
                                    lt.cancel()
                                elif not lt.cancelled():
                                    try:
                                        _cleanup_payload(lt.result())
                                    except Exception:
                                        pass
            except asyncio.CancelledError:
                raise
            except Exception as src_err:
                logger.error(f"Source sync error on {sid} ({prof_key}): {src_err}")
                if profile.get("auto_remove_banned", True):
                    ban_r = is_banned_or_dead_error(src_err)
                    if ban_r:
                        await purge_banned_chat_from_state(sid, ban_r, acc_id=acc_id, client=src_client, prof_key=prof_key)
                failed += 1
                continue
    except asyncio.CancelledError:
        was_cancelled = True
        sync_state["should_stop"] = True
        logger.info(f"🛑 Multi-sync task cancelled immediately for [{prof_key}] (copied={copied})")
    except Exception as e:
        logger.error(f"Bulk sync error [{prof_key}]: {e}")
        try:
            await safe_edit_by_id(
                reply_chat_id,
                status_msg_id,
                f"❌ সিঙ্ক সমস্যা: <code>{h(e)}</code>\n(কপি হয়েছিল: {copied} টি)",
                buttons=[[Button.inline("🔙 মূল মেন্যু", f"home:{prof_key}".encode())]]
            )
        except Exception:
            pass
    else:
        status_hdr = "🛑 <b>সিঙ্ক বন্ধ করা হয়েছে!</b>" if sync_state["should_stop"] else "🎉 <b>মাল্টি-সিঙ্ক সফলভাবে সম্পন্ন হয়েছে!</b>"
        hint_note = ""
        if copied == 0 and skipped_filter > 0:
            hint_note = "\n\n💡 <i>অ্যাক্টিভ ভিডিও ফিল্টারের কারণে ভিডিও বাদ পড়েছে — চাইলে 🎛️ ফিল্টার থেকে 'সব ভিডিও (০)' বা রিসেট চাপুন।</i>"
        elif copied == 0 and skipped_protected > 0:
            hint_note = "\n\n💡 <i>সোর্স গ্রুপ প্রোটেক্টেড হওয়ায় ও 'ডাউনলোড-আপলোড' বন্ধ থাকায় স্কিপ হয়েছে — ⚙️ সেটিংস থেকে চালু করতে পারেন।</i>"
        try:
            await safe_edit_by_id(
                reply_chat_id,
                status_msg_id,
                f"{status_hdr}\n\n"
                f"🔎 মোট স্ক্যান: <code>{scanned}</code> টি | ✅ ফরোয়ার্ড: <code>{copied}</code> টি\n"
                f"{_skip_summary_line()}\n"
                f"📊 সর্বমোট ফরোয়ার্ড: <code>{profile.get('forwarded_count', 0)}</code> টি{hint_note}",
                buttons=[[Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())]]
            )
        except Exception:
            pass
    finally:
        if was_cancelled:
            try:
                await safe_edit_by_id(
                    reply_chat_id,
                    status_msg_id,
                    f"🛑 <b>সিঙ্ক তাৎক্ষণিকভাবে বন্ধ করা হয়েছে!</b>\n\n"
                    f"🔎 মোট স্ক্যান: <code>{scanned}</code> টি | ✅ ফরোয়ার্ড: <code>{copied}</code> টি\n"
                    f"{_skip_summary_line()}\n"
                    f"📊 সর্বমোট ফরোয়ার্ড: <code>{profile.get('forwarded_count', 0)}</code> টি",
                    buttons=[[Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())]]
                )
            except Exception:
                pass
        save_state()
        sync_state["running"] = False
        sync_state["task"] = None

# ==================== LINK HUNTER (100+ VIDEO GROUP FINDER) ====================

HUNT_MIN_VIDEOS = 50  # Minimum videos required (>= 50 videos)
AUTO_JOIN_MIN_VIDEOS = 51  # Auto source link joiner: more than 50 videos (> 50)
_RESERVED_TME_PATHS = {
    "addstickers", "addemoji", "addtheme", "share", "proxy", "socks", "iv",
    "setlanguage", "bg", "boost", "joinchat", "c", "s", "nft", "giftcode",
    "invoice", "login", "confirm", "contact", "botfather", "spambot", "telegram",
}
_TME_LINK_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t|telegram)\.(?:me|dog)/(?:s/)?"
    r"(\+[A-Za-z0-9_-]+|joinchat/[A-Za-z0-9_-]+|c/\d+(?:/\d+)?|[A-Za-z][A-Za-z0-9_]{3,31}(?:/\d+)?)",
    re.IGNORECASE,
)
_TG_DEEP_INV_RE = re.compile(r"tg://join\?invite=([A-Za-z0-9_-]+)", re.IGNORECASE)
_TG_DEEP_USER_RE = re.compile(r"tg://resolve\?domain=([A-Za-z][A-Za-z0-9_]{3,31})", re.IGNORECASE)
_AT_USER_RE = re.compile(r"(?<![A-Za-z0-9_.])@([A-Za-z][A-Za-z0-9_]{3,31})")
_ZW_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")

def _normalize_telegram_candidate(raw_token: str, is_at_username: bool = False) -> tuple[str, str] | None:
    tok = raw_token.strip().rstrip(".,;:!?)\"'<>")
    if not tok:
        return None
    if is_at_username:
        uname = tok.lstrip("@")
        low = uname.lower()
        if low in _RESERVED_TME_PATHS or low.endswith("bot"):
            return None
        return f"user:{low}", f"https://t.me/{uname}"

    if tok.startswith("+"):
        h_code = tok[1:]
        if len(h_code) < 5:
            return None
        return f"inv:{h_code}", f"https://t.me/+{h_code}"

    if tok.lower().startswith("joinchat/"):
        h_code = tok.split("/", 1)[1]
        if len(h_code) < 5:
            return None
        return f"inv:{h_code}", f"https://t.me/+{h_code}"

    if tok.lower().startswith("c/"):
        parts = tok.split("/")
        if len(parts) >= 2 and parts[1].isdigit():
            c_id = parts[1]
            post_part = f"/{parts[2]}" if len(parts) >= 3 and parts[2].isdigit() else ""
            return f"cid:{c_id}", f"https://t.me/c/{c_id}{post_part}"
        return None

    uname = tok.split("/", 1)[0]
    low = uname.lower()
    if low in _RESERVED_TME_PATHS or low.endswith("bot"):
        return None
    return f"user:{low}", f"https://t.me/{uname}"

def _scan_links_in_blobs(texts: list[str]) -> tuple[list[tuple[str, str]], int]:
    """Extracts unique (canon_key, display_url) pairs and counts total raw Telegram group/channel link occurrences."""
    seen: dict[str, str] = {}
    raw_hits = 0
    patterns = (
        (_TME_LINK_RE, False, ""),
        (_TG_DEEP_INV_RE, False, "+"),
        (_TG_DEEP_USER_RE, True, ""),
        (_AT_USER_RE, True, ""),
    )
    for raw_blob in texts:
        blob = _ZW_RE.sub("", raw_blob or "")
        if not blob:
            continue
        variants = [blob] if "%" not in blob else [blob, unquote(blob)]
        msg_seen_in_blob: set[str] = set()
        for v_idx, txt in enumerate(variants):
            for pat, is_at, prefix in patterns:
                for m in pat.finditer(txt):
                    norm = _normalize_telegram_candidate(prefix + m.group(1), is_at_username=is_at)
                    if not norm:
                        continue
                    if v_idx == 0 or norm[0] not in msg_seen_in_blob:
                        raw_hits += 1
                        msg_seen_in_blob.add(norm[0])
                    if norm[0] not in seen:
                        seen[norm[0]] = norm[1]
    return list(seen.items()), raw_hits

def _extract_links_from_blobs(texts: list[str]) -> list[tuple[str, str]]:
    items, _ = _scan_links_in_blobs(texts)
    return items

def _message_text_blobs(message) -> list[str]:
    if not message:
        return []
    texts: list[str] = []
    txt = getattr(message, "raw_text", None) or getattr(message, "message", None) or ""
    if txt:
        texts.append(txt)

    for ent in getattr(message, "entities", None) or []:
        u = getattr(ent, "url", None)
        if u:
            texts.append(u)

    rm = getattr(message, "reply_markup", None)
    if rm and getattr(rm, "rows", None):
        for row in rm.rows:
            for btn in getattr(row, "buttons", None) or []:
                u = getattr(btn, "url", None) or getattr(getattr(btn, "type", None), "url", None)
                if u:
                    texts.append(u)

    wp = getattr(getattr(message, "media", None), "webpage", None)
    if wp:
        for field in ("url", "title", "description"):
            val = getattr(wp, field, None)
            if val:
                texts.append(val)
    return texts

def extract_telegram_links_from_message(message) -> list[tuple[str, str]]:
    """Extracts deduplicated Telegram group/channel (canon_key, display_url) pairs from text, entities, buttons & previews."""
    return _extract_links_from_blobs(_message_text_blobs(message))

def get_active_hunt(prof_key: str) -> dict:
    prof_key = str(prof_key)
    if prof_key not in active_link_hunts:
        active_link_hunts[prof_key] = {"running": False, "should_stop": False, "task": None}
    return active_link_hunts[prof_key]

def trigger_hunt_stop(prof_key: str, sender_id: int | None = None) -> tuple[bool, str]:
    candidates = [str(prof_key)]
    if sender_id is not None:
        candidates.append(str(sender_id))
    for k in list(active_link_hunts.keys()):
        if k not in candidates:
            candidates.append(k)
    for k in candidates:
        st = active_link_hunts.get(k)
        if st and st.get("running"):
            st["should_stop"] = True
            t = st.get("task")
            if t and not t.done():
                t.cancel()
            return True, k
    return False, str(prof_key)

async def leave_chat_silently(uc: TelegramClient, ent, acc_id: int | None = None, label: str = "") -> bool:
    return await leave_chat_verified(uc, ent, acc_id=acc_id or _resolve_client_uid(uc), label=label)

async def resolve_chat_link_for_hunt(
    uc: TelegramClient, raw_or_key: str, allow_join: bool = True, acc_id: int | None = None
) -> tuple[object | None, bool, str]:
    """
    Resolves a Telegram link, @username, peer ID, or normalized key ('inv:', 'cid:', 'user:').
    Returns (entity, freshly_joined, status_note). Re-raises FloodWaitError for caller backoff.
    """
    s = str(raw_or_key or "").strip()
    if not s:
        return None, False, "empty"

    canon_key = ""
    if s.startswith(("inv:", "cid:", "user:")):
        canon_key = s
    elif (s.startswith("-") and s[1:].isdigit()) or s.isdigit():
        canon_key = f"peer:{int(s)}"
    else:
        extracted = _extract_links_from_blobs([s])
        if extracted:
            canon_key = extracted[0][0]
        else:
            cleaned = clean_chat_input(s)
            if isinstance(cleaned, int):
                canon_key = f"peer:{cleaned}"
            else:
                canon_key = f"user:{str(cleaned).lstrip('@').lower()}"

    ent = None
    freshly_joined = False
    try:
        if canon_key.startswith("inv:"):
            invite_hash = canon_key.split(":", 1)[1]
            try:
                chk = await uc(functions.messages.CheckChatInviteRequest(invite_hash))
            except FloodWaitError as fl:
                setattr(fl, "_from_check_invite", True)
                raise
            if isinstance(chk, (types.ChatInviteAlready, types.ChatInvitePeek)):
                ent = getattr(chk, "chat", None)
            elif isinstance(chk, types.ChatInvite):
                if getattr(chk, "request_needed", False):
                    return None, False, "approval_required"
                if not allow_join:
                    return None, False, "join_skipped"
                updates = await uc(functions.messages.ImportChatInviteRequest(invite_hash))
                chats_list = getattr(updates, "chats", None) or []
                if chats_list:
                    chk_title = (getattr(chk, "title", None) or "").strip()
                    ent = next(
                        (c for c in chats_list if chk_title and getattr(c, "title", None) == chk_title and not type(c).__name__.endswith("Forbidden")),
                        next((c for c in chats_list if not type(c).__name__.endswith("Forbidden")), chats_list[0]),
                    )
                    freshly_joined = True
        elif canon_key.startswith("cid:"):
            peer_id = int(f"-100{canon_key.split(':', 1)[1]}")
            ent = await get_entity_safe(uc, peer_id, f"u_{acc_id}" if acc_id else "default")
            if ent is None:
                ent = await uc.get_entity(peer_id)
        elif canon_key.startswith("peer:"):
            peer_id = int(canon_key.split(":", 1)[1])
            ent = await get_entity_safe(uc, peer_id, f"u_{acc_id}" if acc_id else "default")
            if ent is None:
                ent = await uc.get_entity(peer_id)
        elif canon_key.startswith("user:"):
            uname = canon_key.split(":", 1)[1]
            # Fast cached lookup before making ResolveUsernameRequest RPC
            if acc_id:
                for (ck_k, _), c_ent in list(entity_caches.items()):
                    if ck_k == f"u_{acc_id}":
                        cu = (getattr(c_ent, "username", None) or "").lower()
                        if cu == uname:
                            ent = c_ent
                            break
            if ent is None:
                ent = await uc.get_entity(uname)
    except FloodWaitError:
        raise
    except tl_errors.UserAlreadyParticipantError:
        if canon_key.startswith("inv:"):
            try:
                chk = await uc(functions.messages.CheckChatInviteRequest(canon_key.split(":", 1)[1]))
                ent = getattr(chk, "chat", None)
            except FloodWaitError:
                raise
            except Exception:
                return None, False, "private"
    except (tl_errors.InviteHashExpiredError, tl_errors.InviteHashInvalidError, tl_errors.UsernameInvalidError, tl_errors.UsernameNotOccupiedError):
        return None, False, "invalid"
    except tl_errors.InviteRequestSentError:
        return None, False, "approval_required"
    except tl_errors.ChannelsTooMuchError as ctm:
        classify_and_record_account_error(acc_id, ctm, detail=canon_key)
        return None, False, "too_many_channels"
    except (tl_errors.ChannelPrivateError, ValueError, PeerIdInvalidError):
        return None, False, "private"
    except Exception as e:
        classify_and_record_account_error(acc_id, e, detail=canon_key)
        logger.debug(f"Hunt resolve error ({canon_key}): {e}")
        return None, False, "error"

    if ent is None or isinstance(ent, types.User):
        return None, freshly_joined, "not_chat"
    if getattr(ent, "deactivated", False) or type(ent).__name__.endswith("Forbidden"):
        return None, freshly_joined, "private"
    return ent, freshly_joined, "ok"

async def count_real_videos_in_chat(uc: TelegramClient, ent, min_videos: int = HUNT_MIN_VIDEOS) -> int:
    """Counts videos in a group/channel via VideoIndex, Document-videos, and Muted-MP4 (GifIndex)."""
    vid_count = 0
    try:
        vid_probe = await uc.get_messages(ent, limit=1, filter=types.InputMessagesFilterVideo)
        vid_count = getattr(vid_probe, "total", 0) or len(vid_probe)
    except FloodWaitError:
        raise
    except Exception:
        return 0

    if vid_count >= min_videos:
        return vid_count

    doc_tot = 0
    try:
        doc_probe = await uc.get_messages(ent, limit=1, filter=types.InputMessagesFilterDocument)
        doc_tot = getattr(doc_probe, "total", 0) or len(doc_probe)
    except FloodWaitError:
        raise
    except Exception:
        doc_tot = 0

    gif_tot = 0
    try:
        gif_probe = await uc.get_messages(ent, limit=1, filter=types.InputMessagesFilterGif)
        gif_tot = getattr(gif_probe, "total", 0) or len(gif_probe)
    except FloodWaitError:
        raise
    except Exception:
        gif_tot = 0

    if vid_count + doc_tot + gif_tot < min_videos:
        return vid_count

    extra_vids = 0
    seen_prev_passes: set[int] = set()
    scan_cap = max(400, min_videos + 50)
    for flt, tot in ((types.InputMessagesFilterDocument, doc_tot), (types.InputMessagesFilterGif, gif_tot)):
        if tot <= 0:
            continue
        cur_pass_ids: set[int] = set()
        try:
            async for em in uc.iter_messages(ent, limit=min(tot, scan_cap), filter=flt):
                mid = getattr(em, "id", None)
                if mid is not None:
                    if mid in seen_prev_passes:
                        continue
                    cur_pass_ids.add(mid)
                if is_video_message(em):
                    extra_vids += 1
        except FloodWaitError:
            raise
        except Exception:
            pass
        seen_prev_passes.update(cur_pass_ids)
    return vid_count + extra_vids

async def send_link_hunt_report(
    reply_chat_id: int,
    status_msg_id: int,
    prof_key: str,
    start_title: str,
    total_links: int,
    checked_count: int,
    matches: list[dict],
    skipped_under: int,
    skipped_err: int,
    stop_reason: str = "",
    raw_links: int = 0,
):
    matches_sorted = sorted(matches, key=lambda x: x["videos"], reverse=True)
    header_tag = "✅ <b>লিংক খুঁজা রিপোর্ট সম্পন্ন!</b>" if not stop_reason else f"⚠️ <b>লিংক খুঁজা ({stop_reason})</b>"
    raw_info = f" (মোট পোস্টে: <code>{raw_links}</code> টি)" if raw_links > total_links else ""
    summary = (
        f"{header_tag}\n\n"
        f"📂 <b>মূল গ্রুপ:</b> {h(start_title)}\n"
        f"🔗 <b>ইউনিক গ্রুপ/চ্যানেল লিংক:</b> <code>{total_links}</code> টি{raw_info}\n"
        f"🔎 <b>চেক করা হয়েছে:</b> <code>{checked_count}</code> টি\n"
        f"🎬 <b>{HUNT_MIN_VIDEOS}+ ভিডিওযুক্ত লিংক:</b> <code>{len(matches_sorted)}</code> টি\n"
        f"📉 <b>{HUNT_MIN_VIDEOS}-এর কম ভিডিও:</b> <code>{skipped_under}</code> টি | 🚫 <b>অকার্যকর/লিমিট/ডুপ্লিকেট:</b> <code>{skipped_err}</code> টি"
    )

    nav_buttons = [
        [Button.inline("🔍 আরেকটি গ্রুপে খুঁজুন", f"hunt:{prof_key}".encode())],
        [Button.inline("⏳ রেট-লিমিট স্ট্যাটাস ও কারণ দেখুন", f"rl:{prof_key}".encode())],
        [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
    ]

    if not matches_sorted:
        try:
            await safe_edit_by_id(
                reply_chat_id,
                status_msg_id,
                summary + f"\n\n😔 এই গ্রুপে {HUNT_MIN_VIDEOS}টি বা তার বেশি ভিডিও আছে এমন কোনো কার্যকর লিংক পাওয়া যায়নি।",
                buttons=nav_buttons,
            )
        except Exception:
            await bot_client.send_message(
                reply_chat_id,
                summary + f"\n\n😔 এই গ্রুপে {HUNT_MIN_VIDEOS}টি বা তার বেশি ভিডিও আছে এমন কোনো কার্যকর লিংক পাওয়া যায়নি।",
                buttons=nav_buttons,
                link_preview=False,
            )
        return

    try:
        await safe_edit_by_id(
            reply_chat_id,
            status_msg_id,
            summary + f"\n\n👇 <b>নিচে {HUNT_MIN_VIDEOS}+ ভিডিওযুক্ত সব লিংকের তালিকা দেওয়া হলো:</b>",
        )
    except Exception:
        pass

    # Chunk report safely under Telegram's 4096-character limit per message
    chunks: list[str] = []
    cur_lines: list[str] = []
    cur_len = 0
    for idx, item in enumerate(matches_sorted, 1):
        entry = (
            f"{idx}. <b>{h(item['title'][:50])}</b> — 🎬 <code>{item['videos']}</code> টি ভিডিও\n"
            f"🔗 {h(item['link'])}"
        )
        if cur_len + len(entry) + 2 > 3500 and cur_lines:
            chunks.append("\n\n".join(cur_lines))
            cur_lines = [entry]
            cur_len = len(entry)
        else:
            cur_lines.append(entry)
            cur_len += len(entry) + 2
    if cur_lines:
        chunks.append("\n\n".join(cur_lines))

    for ci, chunk in enumerate(chunks):
        is_last = (ci == len(chunks) - 1)
        await bot_client.send_message(
            reply_chat_id,
            chunk,
            buttons=nav_buttons if is_last else None,
            link_preview=False,
        )

async def _iter_hunt_messages_desc(
    uc: TelegramClient,
    ent,
    max_unfiltered: int = 15000,
    should_stop_fn=None,
    label: str = "",
):
    """
    Reliably scans messages newest -> oldest (reverse=False) so cleared-history holes
    never abort scanning after 1-2 messages:
    - Pass 1: Unfiltered scan up to max_unfiltered messages (catches ALL text, @username,
      inline buttons, hidden text-URLs, webpage cards, and tg:// links)
    - Pass 2: If chat exceeds max_unfiltered, continues older messages with InputMessagesFilterUrl
    """
    seen_ids: set[int] = set()
    desc_offset = 0

    for phase, (phase_limit, phase_filter) in enumerate(((max_unfiltered, None), (None, types.InputMessagesFilterUrl))):
        if phase == 1 and len(seen_ids) < max_unfiltered:
            break
        phase_count = 0
        retries = 0
        while retries < 8:
            if should_stop_fn and should_stop_fn():
                return
            rem_limit = (phase_limit - phase_count) if phase_limit is not None else None
            if rem_limit is not None and rem_limit <= 0:
                break
            try:
                async for m in uc.iter_messages(
                    ent,
                    limit=rem_limit,
                    offset_id=desc_offset,
                    filter=phase_filter,
                    reverse=False,
                    wait_time=0.15,
                ):
                    if should_stop_fn and should_stop_fn():
                        return
                    if not m:
                        continue
                    if desc_offset == 0 or m.id < desc_offset:
                        desc_offset = m.id
                    if m.id in seen_ids:
                        continue
                    seen_ids.add(m.id)
                    phase_count += 1
                    yield m
                break
            except FloodWaitError as fl:
                wait_s = min(fl.seconds + 2, 120)
                record_account_rate_limit(
                    _resolve_client_uid(uc),
                    "history_scan",
                    fl.seconds,
                    "মেসেজ হিস্টোরি স্ক্যান",
                    "গ্রুপের অনেক মেসেজ দ্রুত স্ক্যান করায় টেলিগ্রাম হিস্টোরি রেট-লিমিট দিয়েছে",
                    detail=label,
                )
                logger.warning(f"Hunt history FloodWait ({fl.seconds}s) on {label} (phase={phase}): sleeping {wait_s}s...")
                await asyncio.sleep(wait_s)
                retries += 1
            except (
                asyncio.TimeoutError,
                tl_errors.TimedOutError,
                tl_errors.ServerError,
                tl_errors.RpcCallFailError,
                ConnectionError,
                OSError,
                ValueError,
            ) as net_e:
                retries += 1
                wait_s = min(4 * retries, 30)
                logger.warning(f"Hunt history retry {retries}/8 on {label} at offset={desc_offset} ({net_e})")
                await asyncio.sleep(wait_s)


async def run_link_hunter(prof_key: str, acc_id: int | None, target_input: str, reply_chat_id: int, status_msg_id: int):
    hunt_state = get_active_hunt(prof_key)
    hunt_state["running"] = True
    hunt_state["should_stop"] = False
    hunt_state["task"] = asyncio.current_task()

    uc = user_clients.get(acc_id) if (acc_id and acc_id in user_clients) else None
    if not uc:
        await safe_edit_by_id(
            reply_chat_id,
            status_msg_id,
            "⚠️ গ্রুপ লিংক চেক করতে হলে আপনার টেলিগ্রাম অ্যাকাউন্ট কানেক্ট থাকতে হবে!",
            buttons=[[Button.inline("📲 অ্যাকাউন্ট কানেক্ট করুন", f"login:{prof_key}".encode())], [Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
        )
        hunt_state["running"] = False
        hunt_state["task"] = None
        return

    matches: list[dict] = []
    discovered: dict[str, str] = {}
    checked_count = 0
    skipped_under = 0
    skipped_err = 0
    start_title = str(target_input)
    stop_reason = ""
    partial_note = ""

    try:
        logger.info(f"🔎 [LinkHunter:{prof_key}] Starting on input={target_input!r} (acc={acc_id})")
        # Step 1: Resolve starting group
        try:
            start_ent, start_joined, note = await resolve_chat_link_for_hunt(uc, target_input, allow_join=True, acc_id=acc_id)
        except FloodWaitError as fl:
            record_account_rate_limit(
                acc_id,
                "check_invite" if getattr(fl, "_from_check_invite", False) else "resolve_user",
                fl.seconds,
                "মূল গ্রুপ লিংক যাচাই",
                "একটানা অনেক লিংক/গ্রুপ যাচাই করায় টেলিগ্রাম মূল গ্রুপ খুলতে সাময়িক রেট-লিমিট দিয়েছে",
                detail=str(target_input),
            )
            await safe_edit_by_id(
                reply_chat_id,
                status_msg_id,
                f"⏳ টেলিগ্রাম রেট-লিমিটের কারণে এখন এই লিংকটি খোলা যাচ্ছে না (<b>{h(format_duration_bn(fl.seconds))}</b> বিরতি)।",
                buttons=[
                    [Button.inline("⏳ রেট-লিমিট স্ট্যাটাস ও কারণ দেখুন", f"rl:{prof_key}".encode())],
                    [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
                ],
            )
            return

        if not start_ent:
            reason_bn = {
                "invalid": "লিংকটি ভুল বা মেয়াদ শেষ হয়েছে",
                "approval_required": "গ্রুপটিতে অ্যাডমিন অ্যাপ্রুভাল লাগে",
                "private": "গ্রুপটি প্রাইভেট বা অ্যাক্সেস নেই",
                "too_many_channels": "আপনার অ্যাকাউন্টে সর্বোচ্চ চ্যানেল জয়েন লিমিট পূর্ণ হয়েছে",
            }.get(note, "গ্রুপটি পাওয়া যায়নি")
            logger.warning(f"🔎 [LinkHunter:{prof_key}] Cannot open start chat ({target_input!r}): note={note}")
            await safe_edit_by_id(
                reply_chat_id,
                status_msg_id,
                f"❌ মূল গ্রুপটি খোলা যায়নি: <b>{reason_bn}</b>\n🔗 <code>{h(target_input)}</code>",
                buttons=[[Button.inline("🔍 আবার চেষ্টা করুন", f"hunt:{prof_key}".encode())], [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
            )
            return

        start_pid = normalize_peer_id(start_ent)
        start_canon = to_canonical_id(start_pid)
        start_title = getattr(start_ent, "title", None) or getattr(start_ent, "username", str(start_pid))

        await safe_edit_by_id(
            reply_chat_id,
            status_msg_id,
            f"🔍 <b>গ্রুপ থেকে সব লিংক সংগ্রহ করা হচ্ছে...</b>\n\n"
            f"📂 <b>গ্রুপ:</b> {h(start_title)}\n"
            f"⏳ অনুগ্রহ করে অপেক্ষা করুন...",
            buttons=[[Button.inline("🛑 থামান", f"hs:{prof_key}".encode())]],
        )

        # Step 2: Scan messages newest -> oldest cleanly so ALL links across history are collected
        scanned_msgs = 0
        raw_links_total = 0
        last_edit = 0.0
        async for m in _iter_hunt_messages_desc(
            uc,
            start_ent,
            max_unfiltered=15000,
            should_stop_fn=lambda: bool(hunt_state["should_stop"]),
            label=f"hunt:{start_title}",
        ):
            if hunt_state["should_stop"]:
                stop_reason = "ব্যবহারকারী থামিয়েছেন"
                break
            scanned_msgs += 1
            msg_items, msg_raw_hits = _scan_links_in_blobs(_message_text_blobs(m))
            raw_links_total += msg_raw_hits
            for ck, disp in msg_items:
                if ck not in discovered:
                    discovered[ck] = disp

            now_m = time.monotonic()
            if now_m - last_edit >= 3.5:
                last_edit = now_m
                try:
                    await safe_edit_by_id(
                        reply_chat_id,
                        status_msg_id,
                        f"🔍 <b>গ্রুপ থেকে সব লিংক খোঁজা হচ্ছে...</b>\n\n"
                        f"📂 <b>গ্রুপ:</b> {h(start_title)}\n"
                        f"🔎 স্ক্যান করা মেসেজ: <code>{scanned_msgs}</code> টি\n"
                        f"🔗 মোট লিংক: <code>{raw_links_total}</code> টি | ইউনিক: <code>{len(discovered)}</code> টি",
                        buttons=[[Button.inline("🛑 থামান", f"hs:{prof_key}".encode())]],
                    )
                except Exception:
                    pass

        # Prioritize public/peer links BEFORE private invite joins so private-join rate limits never block public links
        all_found = list(discovered.items())
        public_items = [(ck, disp) for ck, disp in all_found if not ck.startswith("inv:")]
        invite_items = [(ck, disp) for ck, disp in all_found if ck.startswith("inv:")]
        link_items = public_items + invite_items
        logger.info(
            f"🔎 [LinkHunter:{prof_key}] Start={start_title!r}: scanned={scanned_msgs} msgs, "
            f"raw_links={raw_links_total}, unique_links={len(link_items)} (public/cid={len(public_items)}, invite={len(invite_items)})"
        )

        if not link_items:
            await send_link_hunt_report(reply_chat_id, status_msg_id, prof_key, start_title, 0, 0, [], 0, 0, stop_reason, raw_links=raw_links_total)
            return

        try:
            await safe_edit_by_id(
                reply_chat_id,
                status_msg_id,
                f"🔎 <b>স্ক্যান সম্পন্ন: <code>{scanned_msgs}</code> টি মেসেজে <code>{raw_links_total}</code> টি লিংক (ইউনিক: <code>{len(link_items)}</code> টি)!</b>\n\n"
                f"📂 <b>মূল গ্রুপ:</b> {h(start_title)}\n"
                f"🌐 পাবলিক: <code>{len(public_items)}</code> টি | 🔒 প্রাইভেট ইনভাইট: <code>{len(invite_items)}</code> টি\n"
                f"🎬 এখন প্রতিটি চেক করে {HUNT_MIN_VIDEOS}+ ভিডিওযুক্ত গ্রুপ আলাদা করা হচ্ছে...",
                buttons=[[Button.inline("🛑 থামান ও এখনকার রিপোর্ট দেখুন", f"hs:{prof_key}".encode())]],
            )
        except Exception:
            pass

        # Step 3: Verify every single link 1-by-1 cleanly, checking >= 50 videos
        seen_peer_canons: set[int] = {start_canon}
        private_join_blocked = False
        invite_check_blocked = False
        last_edit = time.monotonic()

        for idx, (ck, disp_url) in enumerate(link_items, 1):
            if hunt_state["should_stop"]:
                stop_reason = "ব্যবহারকারী থামিয়েছেন"
                break

            ent = None
            freshly_joined = False
            is_dup_chat = False
            vid_total = 0
            status_note = "error"
            is_invite = ck.startswith("inv:")

            # If Telegram already placed a long cooldown on CheckChatInviteRequest, skip remaining inv: without log storm
            if is_invite and invite_check_blocked:
                checked_count += 1
                skipped_err += 1
                continue

            try:
                for attempt in range(2):
                    try:
                        ent, freshly_joined, status_note = await resolve_chat_link_for_hunt(
                            uc, ck, allow_join=(not private_join_blocked), acc_id=acc_id
                        )
                        break
                    except FloodWaitError as fl:
                        if is_invite and getattr(fl, "_from_check_invite", False):
                            rl_b, rl_lbl, rl_rsn = (
                                "check_invite",
                                "প্রাইভেট ইনভাইট চেক",
                                "অনেকগুলো প্রাইভেট ইনভাইট (+...) একসাথে যাচাই করায় টেলিগ্রাম ইনভাইট-চেক লিমিট দিয়েছে",
                            )
                        elif is_invite:
                            rl_b, rl_lbl, rl_rsn = (
                                "import_invite",
                                "প্রাইভেট গ্রুপে জয়েন",
                                "একটানা অনেকগুলো প্রাইভেট গ্রুপ/চ্যানেলে জয়েন করায় টেলিগ্রাম জয়েন রেট-লিমিট দিয়েছে",
                            )
                        elif ck.startswith("user:"):
                            rl_b, rl_lbl, rl_rsn = (
                                "resolve_user",
                                "পাবলিক ইউজারনেম/লিংক খোঁজা",
                                "দ্রুত অনেক পাবলিক @username বা t.me লিংক যাচাই করায় টেলিগ্রাম রিজলভ লিমিট দিয়েছে",
                            )
                        else:
                            rl_b, rl_lbl, rl_rsn = (
                                "resolve_chat",
                                "গ্রুপ লিংক যাচাই",
                                "দ্রুত অনেক গ্রুপ লিংক যাচাই করায় টেলিগ্রাম রেট-লিমিট দিয়েছে",
                            )
                        record_account_rate_limit(acc_id, rl_b, fl.seconds, rl_lbl, rl_rsn, detail=disp_url)

                        if fl.seconds > 240:
                            if is_invite:
                                private_join_blocked = True
                                if getattr(fl, "_from_check_invite", False):
                                    invite_check_blocked = True
                                mins_w = max(1, fl.seconds // 60)
                                partial_note = f"টেলিগ্রাম প্রাইভেট লিংক লিমিট (~{mins_w} মিনিট) থাকায় অজয়েন করা প্রাইভেট ইনভাইট বাদ পড়েছে"
                                logger.warning(f"🔎 [LinkHunter:{prof_key}] Invite FloodWait ({fl.seconds}s, check_blocked={invite_check_blocked}) -> skipping remaining unjoined invites")
                                status_note = "invite_flood"
                                ent = None
                                break
                            stop_reason = f"টেলিগ্রাম লিমিটের ({fl.seconds}s) কারণে বিরতি"
                            raise StopAsyncIteration
                        await safe_edit_by_id(
                            reply_chat_id,
                            status_msg_id,
                            f"⏳ <b>টেলিগ্রাম রেট-লিমিটের কারণে {fl.seconds} সেকেন্ড অপেক্ষা করে বাকিগুলো চেক করবে...</b>\n"
                            f"📊 যাচাই: <code>{idx - 1}/{len(link_items)}</code> | ✅ {HUNT_MIN_VIDEOS}+ ভিডিও: <code>{len(matches)}</code> টি",
                            buttons=[[Button.inline("🛑 থামান ও রিপোর্ট দেখুন", f"hs:{prof_key}".encode())]],
                        )
                        for _ in range((fl.seconds + 2) // 2 + 1):
                            if hunt_state["should_stop"]:
                                break
                            await asyncio.sleep(2.0)

                if hunt_state["should_stop"]:
                    stop_reason = "ব্যবহারকারী থামিয়েছেন"
                    break

                checked_count += 1
                if status_note == "too_many_channels":
                    private_join_blocked = True
                    partial_note = "চ্যানেল জয়েন লিমিট পূর্ণ হওয়ায় নতুন প্রাইভেট লিংক জয়েন বাদ পড়েছে"
                    record_account_rate_limit(
                        acc_id,
                        "too_many_channels",
                        0,
                        "সর্বোচ্চ চ্যানেল জয়েন সীমা (~৫০০)",
                        "আপনার অ্যাকাউন্টে সর্বোচ্চ সংখ্যক চ্যানেল/গ্রুপ জয়েন পূর্ণ হয়ে গেছে; পুরনো অপ্রয়োজনীয় গ্রুপ লিভ করলে নতুন প্রাইভেট গ্রুপে জয়েন হবে",
                        detail=disp_url,
                        sticky=True,
                    )
                    skipped_err += 1
                    continue
                if not ent:
                    skipped_err += 1
                    continue

                pid = normalize_peer_id(ent)
                pcanon = to_canonical_id(pid)
                if pcanon in seen_peer_canons:
                    is_dup_chat = True
                    skipped_err += 1
                    continue
                seen_peer_canons.add(pcanon)

                try:
                    vid_total = await count_real_videos_in_chat(uc, ent)
                except FloodWaitError as fl:
                    record_account_rate_limit(
                        acc_id,
                        "video_count",
                        fl.seconds,
                        "ভিডিও সংখ্যা গণনা",
                        "অনেক গ্রুপের ভিডিও সংখ্যা দ্রুত সার্চ করায় টেলিগ্রাম সার্চ রেট-লিমিট দিয়েছে",
                        detail=disp_url,
                    )
                    if fl.seconds > 240:
                        stop_reason = f"টেলিগ্রাম লিমিটের ({fl.seconds}s) কারণে বিরতি"
                        break
                    await safe_edit_by_id(
                        reply_chat_id,
                        status_msg_id,
                        f"⏳ <b>ভিডিও গণনায় {fl.seconds} সেকেন্ড বিরতি (অটো চলবে)...</b>\n"
                        f"📊 যাচাই: <code>{idx}/{len(link_items)}</code> | ✅ {HUNT_MIN_VIDEOS}+ ভিডিও: <code>{len(matches)}</code> টি",
                        buttons=[[Button.inline("🛑 থামান ও রিপোর্ট দেখুন", f"hs:{prof_key}".encode())]],
                    )
                    for _ in range((fl.seconds + 2) // 2 + 1):
                        if hunt_state["should_stop"]:
                            break
                        await asyncio.sleep(2.0)
                    if not hunt_state["should_stop"]:
                        vid_total = await count_real_videos_in_chat(uc, ent)

                if vid_total >= HUNT_MIN_VIDEOS:
                    ctitle = getattr(ent, "title", None) or getattr(ent, "username", None) or disp_url
                    matches.append({"title": ctitle, "videos": vid_total, "link": disp_url, "id": pid})
                else:
                    skipped_under += 1
            except StopAsyncIteration:
                break
            finally:
                # Auto-leave temporary freshly joined junk/duplicate chats so account doesn't hit 500-channel cap
                if freshly_joined and ent and (is_dup_chat or vid_total < HUNT_MIN_VIDEOS):
                    await leave_chat_silently(uc, ent)

            # Polite pacing to reduce ResolveUsername / ImportChatInvite flood-waits
            await asyncio.sleep(2.2 if freshly_joined else (1.1 if ck.startswith("user:") else 0.35))

            now_m = time.monotonic()
            if now_m - last_edit >= 3.0 or idx == len(link_items):
                last_edit = now_m
                try:
                    await safe_edit_by_id(
                        reply_chat_id,
                        status_msg_id,
                        f"🔎 <b>লিংক যাচাই চলছে...</b>\n\n"
                        f"📂 <b>মূল গ্রুপ:</b> {h(start_title)}\n"
                        f"🔗 <b>ইউনিক লিংক:</b> <code>{len(link_items)}</code> টি (মোট: <code>{raw_links_total}</code>)\n"
                        f"📊 <b>চেক সম্পন্ন:</b> <code>{idx}/{len(link_items)}</code> টি\n"
                        f"✅ <b>{HUNT_MIN_VIDEOS}+ ভিডিও মিলেছে:</b> <code>{len(matches)}</code> টি\n"
                        f"♻️ <b>বাদ পড়েছে:</b> <code>{skipped_under + skipped_err}</code> টি",
                        buttons=[[Button.inline("🛑 থামান ও এখনকার রিপোর্ট দেখুন", f"hs:{prof_key}".encode())]],
                    )
                except Exception:
                    pass

        final_note = stop_reason or partial_note
        logger.info(
            f"✅ [LinkHunter:{prof_key}] Finished {start_title!r}: checked={checked_count}/{len(link_items)}, "
            f"matches={len(matches)}, under={skipped_under}, err={skipped_err}, note={final_note!r}"
        )
        await send_link_hunt_report(
            reply_chat_id, status_msg_id, prof_key, start_title,
            len(link_items), checked_count, matches, skipped_under, skipped_err, final_note, raw_links=raw_links_total
        )
    except asyncio.CancelledError:
        hunt_state["should_stop"] = True
        await send_link_hunt_report(
            reply_chat_id, status_msg_id, prof_key, start_title,
            len(discovered), checked_count, matches, skipped_under, skipped_err, "ব্যবহারকারী থামিয়েছেন"
        )
    except Exception as e:
        logger.error(f"Link hunter error [{prof_key}]: {e}")
        await send_link_hunt_report(
            reply_chat_id, status_msg_id, prof_key, start_title,
            len(discovered), checked_count, matches, skipped_under, skipped_err, f"সমস্যা: {h(e)}"
        )
    finally:
        hunt_state["running"] = False
        hunt_state["task"] = None

async def prompt_link_hunt(send_or_edit_fn, sender_id: int, prof_key: str, page: int = 0, force_refresh: bool = False):
    profile = get_profile(prof_key)
    acc_id = profile.get("active_account_id")
    if (not acc_id or acc_id not in user_clients) and user_clients:
        if sender_id in user_clients:
            acc_id = sender_id
        elif sender_id == DEFAULT_OWNER_ID and len(user_clients) == 1:
            acc_id = next(iter(user_clients))
        if acc_id and acc_id in user_clients:
            profile["active_account_id"] = acc_id
            save_state()

    if not acc_id or acc_id not in user_clients:
        await send_or_edit_fn(
            "⚠️ গ্রুপের ভেতরের সব লিংক খুঁজতে আপনার টেলিগ্রাম অ্যাকাউন্ট কানেক্ট থাকতে হবে। নিচের বাটনে চাপুন:",
            buttons=[
                [Button.inline("📲 অ্যাকাউন্ট কানেক্ট করুন", f"login:{prof_key}".encode())],
                [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
            ],
        )
        return

    hunt_state = get_active_hunt(prof_key)
    if hunt_state.get("running"):
        await send_or_edit_fn(
            "⚠️ ইতিমধ্যেই একটি লিংক খোঁজার কাজ চলছে!",
            buttons=[[Button.inline("🛑 চলমান স্ক্যান থামান", f"hs:{prof_key}".encode())], [Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
        )
        return

    _clear_pending_prompts(sender_id, keep="hunt")
    pending_link_hunts[sender_id] = {"prof_key": prof_key, "created_at": time.monotonic()}

    # Load ALL joined groups & channels (main + archived) so user can pick ANY joined group, not just own/top 4
    all_items, scan_time = await scan_account_dialogs(acc_id, force_refresh=force_refresh)
    if not all_items and profile.get("source_ids"):
        s_titles = profile.get("source_titles", {})
        all_items = [
            {"id": sid, "title": s_titles.get(str(sid), str(sid)), "type": "group", "source": "saved"}
            for sid in profile.get("source_ids", [])
        ]

    per_page = 10
    total_pages = max(1, (len(all_items) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    current_slice = all_items[page * per_page : (page + 1) * per_page]

    btns = []
    for it in current_slice:
        cid = it["id"]
        cb = f"hp:{prof_key}:{cid}".encode()
        if len(cb) <= 64:
            icon = "📢" if it.get("type") == "channel" else "👥"
            title = str(it.get("title", cid))[:26]
            btns.append([Button.inline(f"{icon} {title}", cb)])

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(Button.inline("⬅️ পূর্ববর্তী", f"hl:{prof_key}:{page - 1}".encode()))
        nav.append(Button.inline(f"📄 {page + 1}/{total_pages}", b"noop"))
        if page < total_pages - 1:
            nav.append(Button.inline("পরবর্তী ➡️", f"hl:{prof_key}:{page + 1}".encode()))
        if nav:
            btns.append(nav)

    btns.append([
        Button.inline("🔄 সব জয়েন করা গ্রুপ রিফ্রেশ", f"h_scan:{prof_key}".encode()),
        Button.inline("❌ বাতিল করুন", f"hc:{prof_key}".encode()),
    ])

    await send_or_edit_fn(
        f"🔍 <b>লিংক খুজা ({HUNT_MIN_VIDEOS}+ ভিডিও ফাইন্ডার)</b>\n\n"
        "যেকোনো একটি গ্রুপ বা চ্যানেলের লিংক এখানে পাঠান (যেমন: <code>https://t.me/+...</code> বা <code>https://t.me/channel</code> বা <code>@username</code>)\n\n"
        f"💡 <i>বট ওই গ্রুপের ভেতরের সব লিংক একটি একটি করে চেক করে, যেসব গ্রুপ/চ্যানেলে <b>{HUNT_MIN_VIDEOS}টি বা তার বেশি ভিডিও</b> আছে সবগুলোর লিংকসহ একসাথে রিপোর্ট দিবে!</i>\n\n"
        f"📊 <b>আপনার জয়েন করা মোট গ্রুপ/চ্যানেল:</b> <code>{len(all_items)}</code> টি | 🕒 <code>{scan_time}</code>\n"
        "নিচ থেকে আপনার নিজের বা জয়েন থাকা যেকোনো গ্রুপে চাপুন (পরবর্তী পেজ দেখতে ➡️ চাপুন):",
        buttons=btns,
    )

# ==================== MEMBER USERNAME / PHONE EXPORTER ====================

def get_active_user_export(prof_key: str) -> dict:
    prof_key = str(prof_key)
    if prof_key not in active_user_exports:
        active_user_exports[prof_key] = {"running": False, "should_stop": False, "task": None}
    return active_user_exports[prof_key]

def trigger_user_export_stop(prof_key: str, sender_id: int | None = None) -> tuple[bool, str]:
    candidates = [str(prof_key)]
    if sender_id is not None:
        candidates.append(str(sender_id))
    for k in list(active_user_exports.keys()):
        if k not in candidates:
            candidates.append(k)
    for k in candidates:
        st = active_user_exports.get(k)
        if st and st.get("running"):
            st["should_stop"] = True
            t = st.get("task")
            if t and not t.done():
                t.cancel()
            return True, k
    return False, str(prof_key)

def _extract_member_record(user) -> tuple[dict | None, str]:
    """Extracts @username and visible phone from a Telegram User object. Returns (record, category)."""
    if getattr(user, "deleted", False):
        return None, "deleted"
    if getattr(user, "bot", False):
        return None, "bot"

    uname = (getattr(user, "username", None) or "").strip()
    if not uname:
        for u_obj in (getattr(user, "usernames", None) or []):
            if getattr(u_obj, "active", True) and getattr(u_obj, "username", None):
                uname = str(u_obj.username).strip()
                break

    raw_phone = (getattr(user, "phone", None) or "").strip()
    phone = f"+{raw_phone}" if raw_phone and not raw_phone.startswith("+") else raw_phone
    full_name = f"{getattr(user, 'first_name', '') or ''} {getattr(user, 'last_name', '') or ''}".strip()

    if not uname and not phone:
        return None, "no_handle"

    return {
        "id": int(getattr(user, "id", 0) or 0),
        "username": f"@{uname}" if uname else "",
        "phone": phone,
        "name": full_name[:36],
    }, "collected"

def format_user_export_chunks(
    src_title: str,
    records: list[dict],
    stats: dict,
    stop_reason: str = "",
    max_chars: int = 3800,
) -> list[str]:
    """Formats extracted usernames & visible phones into Telegram-safe <=4096 HTML chunks."""
    header_badge = "👤 <b>গ্রুপ মেম্বার ইউজারনেম ও নম্বর তালিকা</b>" if not stop_reason else f"⚠️ <b>আংশিক ইউজার তালিকা ({h(stop_reason)})</b>"
    hdr = (
        f"{header_badge}\n\n"
        f"📂 <b>উৎস গ্রুপ:</b> {h(src_title)}\n"
        f"👥 <b>মোট স্ক্যান করা সদস্য:</b> <code>{stats.get('total_scanned', 0)}</code> জন\n"
        f"🔹 <b>@username পাওয়া গেছে:</b> <code>{stats.get('with_username', 0)}</code> জন\n"
        f"📱 <b>ফোন নম্বর পাওয়া গেছে:</b> <code>{stats.get('with_phone', 0)}</code> জন\n"
        f"🙈 <b>ইউজারনেম ও নম্বর প্রাইভেট/নেই:</b> <code>{stats.get('no_handle', 0)}</code> জন\n"
        f"📋 <b>মোট তালিকাভুক্ত:</b> <code>{len(records)}</code> জন\n"
        f"🕒 <b>সময়:</b> <code>{now_bst_str()}</code>"
    )
    if not records:
        return [hdr + "\n\nℹ️ এই গ্রুপে প্রদর্শনযোগ্য কোনো @username বা পাবলিক ফোন নম্বর পাওয়া যায়নি।"]

    formatted_lines = []
    for idx, rec in enumerate(records, 1):
        parts = []
        if rec.get("username"):
            parts.append(f"<code>{h(rec['username'])}</code>")
        if rec.get("phone"):
            parts.append(f"<code>{h(rec['phone'])}</code>")
        if rec.get("name"):
            parts.append(f"({h(rec['name'])})")
        formatted_lines.append(f"{idx}. {' | '.join(parts)}")

    chunks: list[str] = []
    cur = hdr + "\n\n"
    for line in formatted_lines:
        if len(cur) + len(line) + 2 > max_chars:
            chunks.append(cur.rstrip())
            cur = f"👤 <b>{h(src_title)} (চলমান তালিকা)</b>\n\n{line}\n"
        else:
            cur += line + "\n"
    if cur.strip():
        chunks.append(cur.rstrip())
    return chunks

async def collect_group_members(
    uc: TelegramClient,
    src_ent,
    acc_id: int | None,
    src_title: str,
    should_stop_fn=None,
    progress_cb=None,
) -> tuple[list[dict], dict, str]:
    stats = {
        "total_scanned": 0,
        "with_username": 0,
        "with_phone": 0,
        "no_handle": 0,
        "bots_skipped": 0,
        "deleted_skipped": 0,
    }
    records: list[dict] = []
    seen_uids: set[int] = set()
    stop_reason = ""

    try:
        async for member in uc.iter_participants(src_ent, aggressive=False):
            if should_stop_fn and should_stop_fn():
                stop_reason = "ব্যবহারকারী থামিয়েছেন"
                break
            stats["total_scanned"] += 1
            rec, cat = _extract_member_record(member)
            if cat == "deleted":
                stats["deleted_skipped"] += 1
            elif cat == "bot":
                stats["bots_skipped"] += 1
            elif cat == "no_handle":
                stats["no_handle"] += 1
            elif rec:
                uid = rec["id"]
                if uid and uid in seen_uids:
                    continue
                if uid:
                    seen_uids.add(uid)
                if rec["username"]:
                    stats["with_username"] += 1
                if rec["phone"]:
                    stats["with_phone"] += 1
                records.append(rec)

            if progress_cb and stats["total_scanned"] % 50 == 0:
                await progress_cb(stats, len(records))
    except FloodWaitError as fl:
        record_account_rate_limit(
            acc_id,
            "participants",
            fl.seconds,
            "মেম্বার লিস্ট সংগ্রহ",
            "একসাথে অনেক মেম্বার লোড করায় টেলিগ্রাম সাময়িক বিরতি দিয়েছে",
            detail=src_title,
        )
        stop_reason = f"টেলিগ্রাম রেট-লিমিট ({fl.seconds}s) — আংশিক তালিকা"
    except asyncio.CancelledError:
        stop_reason = "ব্যবহারকারী থামিয়েছেন"
    except Exception as e:
        err_name = type(e).__name__
        if "ChatAdminRequired" in err_name or "CHAT_ADMIN_REQUIRED" in str(e).upper():
            stop_reason = "অ্যাডমিন পারমিশন প্রয়োজন (মেম্বার লিস্ট লুকানো আছে)"
        else:
            classify_and_record_account_error(acc_id, e, detail=src_title)
            stop_reason = f"ত্রুটি: {err_name}"

    return records, stats, stop_reason

async def deliver_user_export_to_target(
    uc: TelegramClient | None,
    acc_id: int | None,
    tgt_input,
    src_title: str,
    records: list[dict],
    stats: dict,
    stop_reason: str = "",
) -> tuple[bool, str, str]:
    """Resolves target chat and sends collected member usernames/phones cleanly (chunks or .txt file when >250)."""
    sender_client = None
    tgt_ent = None
    tgt_title = str(tgt_input)

    if bot_client.is_connected():
        tgt_ent = await get_entity_safe(bot_client, tgt_input, "bot")
        if tgt_ent is not None:
            sender_client = bot_client
    if tgt_ent is None and uc is not None:
        tgt_ent = await get_entity_safe(uc, tgt_input, f"u_{acc_id}" if acc_id else "default")
        if tgt_ent is None:
            try:
                tgt_ent, _, _ = await resolve_chat_link_for_hunt(uc, str(tgt_input), allow_join=False, acc_id=acc_id)
            except Exception:
                tgt_ent = None
        if tgt_ent is not None:
            sender_client = uc

    if sender_client is None or tgt_ent is None:
        return False, tgt_title, "টার্গেট গ্রুপ/চ্যাট খুঁজে পাওয়া যায়নি বা অ্যাক্সেস নেই।"

    tgt_title = (
        getattr(tgt_ent, "title", None)
        or f"{getattr(tgt_ent, 'first_name', '') or ''} {getattr(tgt_ent, 'last_name', '') or ''}".strip()
        or str(tgt_input)
    )

    chunks = format_user_export_chunks(src_title, records, stats, stop_reason=stop_reason)

    async def _do_send_once(cl: TelegramClient, ent_target, msg_text: str, file_path: Path | None):
        if file_path is not None:
            await cl.send_file(ent_target, str(file_path), caption=msg_text)
        else:
            await cl.send_message(ent_target, msg_text, link_preview=False)

    async def _send_with_fallback(msg_text: str, file_path: Path | None = None):
        nonlocal sender_client, tgt_ent
        try:
            await _do_send_once(sender_client, tgt_ent, msg_text, file_path)
            return True, ""
        except FloodWaitError as fl:
            record_account_rate_limit(
                acc_id if sender_client is uc else None,
                "send_export",
                fl.seconds,
                "ইউজার তালিকা প্রেরণ",
                "দ্রুত একাধিক মেসেজ পাঠানোর কারণে সাময়িক বিরতি দিয়েছে",
                detail=tgt_title,
            )
            if fl.seconds <= 60:
                await asyncio.sleep(fl.seconds + 1)
                try:
                    await _do_send_once(sender_client, tgt_ent, msg_text, file_path)
                    return True, ""
                except Exception as fl_retry_err:
                    return False, str(fl_retry_err)[:120]
            return False, f"রেট-লিমিট ({fl.seconds}s)"
        except (ChatWriteForbiddenError, ChannelPrivateError, PeerIdInvalidError) as perm_err:
            if sender_client is bot_client and uc is not None:
                alt_ent = await get_entity_safe(uc, tgt_input, f"u_{acc_id}" if acc_id else "default")
                if alt_ent is not None:
                    sender_client = uc
                    tgt_ent = alt_ent
                    try:
                        await _do_send_once(sender_client, tgt_ent, msg_text, file_path)
                        return True, ""
                    except Exception as alt_err:
                        classify_and_record_account_error(acc_id, alt_err, detail=tgt_title)
                        return False, str(alt_err)[:120]
            classify_and_record_account_error(acc_id if sender_client is uc else None, perm_err, detail=tgt_title)
            return False, f"টার্গেট গ্রুপে মেসেজ পাঠানোর অনুমতি নেই ({type(perm_err).__name__})"
        except Exception as err:
            return False, str(err)[:120]

    # When large (>250 users), send concise summary + complete UTF-8 .txt file to avoid message flood
    if len(records) > 250:
        tmp_txt = TEMP_DIR / f"members_{int(time.time())}.txt"
        try:
            lines_out = [
                f"Source: {src_title}",
                f"Total Scanned: {stats.get('total_scanned', 0)} | Listed: {len(records)}",
                f"Usernames: {stats.get('with_username', 0)} | Phones: {stats.get('with_phone', 0)} | Private/None: {stats.get('no_handle', 0)}",
                "=" * 50,
            ]
            for idx, rec in enumerate(records, 1):
                row_items = [x for x in (rec.get("username"), rec.get("phone"), rec.get("name")) if x]
                lines_out.append(f"{idx}. {' | '.join(row_items)}")
            tmp_txt.write_text("\n".join(lines_out) + "\n", encoding="utf-8")
            cap = format_user_export_chunks(src_title, [], stats, stop_reason=stop_reason)[0].split("\n\nℹ️", 1)[0]
            ok, err_s = await _send_with_fallback(cap[:1000], file_path=tmp_txt)
            return ok, tgt_title, err_s
        finally:
            try:
                tmp_txt.unlink(missing_ok=True)
            except Exception:
                pass

    for idx_c, ch in enumerate(chunks):
        ok, err_s = await _send_with_fallback(ch)
        if not ok:
            return False, tgt_title, err_s
        if idx_c < len(chunks) - 1:
            await asyncio.sleep(1.2)
    return True, tgt_title, ""

async def run_user_export(
    prof_key: str,
    acc_id: int | None,
    src_input,
    src_title: str,
    tgt_input,
    tgt_title: str,
    reply_chat_id: int,
    status_msg_id: int,
):
    export_state = get_active_user_export(prof_key)
    export_state["running"] = True
    export_state["should_stop"] = False

    uc = user_clients.get(acc_id) if acc_id else None
    if uc is None:
        export_state["running"] = False
        export_state["task"] = None
        await safe_edit_by_id(
            reply_chat_id,
            status_msg_id,
            "⚠️ অ্যাকাউন্ট সংযুক্ত নেই। আগে <b>📲 এই অ্যাকাউন্ট কানেক্ট করুন</b> চাপুন।",
            buttons=[[Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
        )
        return

    try:
        src_ent = await get_entity_safe(uc, src_input, f"u_{acc_id}")
        if src_ent is None:
            try:
                src_ent, _, _ = await resolve_chat_link_for_hunt(uc, str(src_input), allow_join=False, acc_id=acc_id)
            except Exception:
                src_ent = None
        if src_ent is None:
            await safe_edit_by_id(
                reply_chat_id,
                status_msg_id,
                "❌ নির্বাচিত সোর্স গ্রুপ খুঁজে পাওয়া যায়নি বা অ্যাকাউন্টটি সেই গ্রুপে জয়েন নেই।",
                buttons=[[Button.inline("👤 আবার চেষ্টা করুন", f"ue_src:{prof_key}:0".encode())], [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
            )
            return

        real_src_title = getattr(src_ent, "title", None) or src_title or str(src_input)
        last_edit = time.monotonic()

        async def _on_prog(st_dict, listed_cnt):
            nonlocal last_edit
            now_m = time.monotonic()
            if now_m - last_edit < 3.5:
                return
            last_edit = now_m
            try:
                await safe_edit_by_id(
                    reply_chat_id,
                    status_msg_id,
                    f"👤 <b>ইউজারনেম ও নম্বর সংগ্রহ চলছে...</b>\n\n"
                    f"📂 <b>সোর্স গ্রুপ:</b> {h(real_src_title)}\n"
                    f"🔎 <b>স্ক্যান করা সদস্য:</b> <code>{st_dict['total_scanned']}</code> জন\n"
                    f"🔹 <b>@username:</b> <code>{st_dict['with_username']}</code> | 📱 <b>ফোন:</b> <code>{st_dict['with_phone']}</code>",
                    buttons=[[Button.inline("🛑 থামান", f"ue_stp:{prof_key}".encode())]],
                )
            except Exception:
                pass

        records, stats, stop_reason = await collect_group_members(
            uc,
            src_ent,
            acc_id,
            real_src_title,
            should_stop_fn=lambda: bool(export_state["should_stop"]),
            progress_cb=_on_prog,
        )

        nav_btns = [
            [Button.inline("👤 আরেকটি গ্রুপ থেকে আনুন", f"ue_src:{prof_key}:0".encode())],
            [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
        ]

        if stop_reason.startswith("অ্যাডমিন পারমিশন") and not records:
            await safe_edit_by_id(
                reply_chat_id,
                status_msg_id,
                f"🔒 <b>মেম্বার লিস্ট পাওয়া যায়নি!</b>\n\n"
                f"📂 <b>সোর্স:</b> {h(real_src_title)}\n"
                f"ℹ️ কারণ: এই গ্রুপের অ্যাডমিনরা মেম্বার তালিকা লুকিয়ে (Hide Members) রেখেছেন অথবা চ্যানেলের সদস্য দেখতে অ্যাডমিন অধিকার প্রয়োজন।",
                buttons=nav_btns,
            )
            return

        ok, final_tgt_title, err_msg = await deliver_user_export_to_target(
            uc, acc_id, tgt_input, real_src_title, records, stats, stop_reason=stop_reason
        )

        if ok:
            note_stop = f"\n⚠️ <b>স্ট্যাটাস:</b> {h(stop_reason)}" if stop_reason else ""
            await safe_edit_by_id(
                reply_chat_id,
                status_msg_id,
                f"✅ <b>ইউজার তালিকা টার্গেট গ্রুপে পাঠানো হয়েছে!</b>\n\n"
                f"📂 <b>সোর্স:</b> {h(real_src_title)}\n"
                f"🎯 <b>টার্গেট:</b> {h(final_tgt_title)}\n"
                f"👥 <b>মোট স্ক্যান:</b> <code>{stats['total_scanned']}</code> জন\n"
                f"🔹 <b>@username:</b> <code>{stats['with_username']}</code> জন | 📱 <b>ফোন:</b> <code>{stats['with_phone']}</code> জন\n"
                f"🙈 <b>ইউজারনেম/নম্বর প্রাইভেট:</b> <code>{stats['no_handle']}</code> জন{note_stop}",
                buttons=nav_btns,
            )
        else:
            await safe_edit_by_id(
                reply_chat_id,
                status_msg_id,
                f"❌ <b>টার্গেট গ্রুপে পাঠানো যায়নি!</b>\n\n"
                f"🎯 <b>টার্গেট:</b> {h(final_tgt_title)}\n"
                f"⚠️ <b>কারণ:</b> <code>{h(err_msg)}</code>\n"
                f"📊 সংগৃহীত হয়েছিল: <code>{len(records)}</code> জন।",
                buttons=nav_btns,
            )
    finally:
        export_state["running"] = False
        export_state["task"] = None

async def _load_user_picker_items(acc_id: int | None, prof: dict, force_refresh: bool = False) -> tuple[list[dict], str]:
    items, scan_time = await scan_account_dialogs(acc_id, force_refresh=force_refresh)
    if not items and prof.get("source_ids"):
        s_titles = prof.get("source_titles", {})
        items = [
            {"id": sid, "title": s_titles.get(str(sid), str(sid)), "type": "group", "source": "saved"}
            for sid in prof.get("source_ids", [])
        ]
    return items, scan_time

async def prompt_user_export_source(send_or_edit_fn, sender_id: int, prof_key: str, page: int = 0, force_refresh: bool = False):
    profile = get_profile(prof_key)
    acc_id = profile.get("active_account_id")
    if (not acc_id or acc_id not in user_clients) and user_clients:
        if sender_id in user_clients:
            acc_id = sender_id
        elif sender_id == DEFAULT_OWNER_ID and len(user_clients) == 1:
            acc_id = next(iter(user_clients))
        if acc_id and acc_id in user_clients:
            profile["active_account_id"] = acc_id
            save_state()

    if not acc_id or acc_id not in user_clients:
        await send_or_edit_fn(
            "⚠️ গ্রুপের মেম্বার লিস্ট আনতে আপনার টেলিগ্রাম অ্যাকাউন্ট কানেক্ট থাকতে হবে।",
            buttons=[
                [Button.inline("📲 অ্যাকাউন্ট কানেক্ট করুন", f"login:{prof_key}".encode())],
                [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
            ],
        )
        return

    exp_state = get_active_user_export(prof_key)
    if exp_state.get("running"):
        await send_or_edit_fn(
            "⚠️ ইতিমধ্যেই একটি ইউজার লিস্ট সংগ্রহের কাজ চলছে!",
            buttons=[[Button.inline("🛑 চলমান কাজ থামান", f"ue_stp:{prof_key}".encode())], [Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
        )
        return

    _clear_pending_prompts(sender_id, keep="export")
    pending_user_exports[sender_id] = {"prof_key": prof_key, "step": "WAIT_SOURCE", "created_at": time.monotonic()}

    all_items, scan_time = await _load_user_picker_items(acc_id, profile, force_refresh=force_refresh)
    per_page = 10
    total_pages = max(1, (len(all_items) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    current_slice = all_items[page * per_page : (page + 1) * per_page]

    btns = []
    for it in current_slice:
        cid = it["id"]
        cb = f"ue_ss:{prof_key}:{cid}".encode()
        if len(cb) <= 64:
            icon = "📢" if it.get("type") == "channel" else "👥"
            title = str(it.get("title", cid))[:26]
            btns.append([Button.inline(f"{icon} {title}", cb)])

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(Button.inline("⬅️ পূর্ববর্তী", f"ue_src:{prof_key}:{page - 1}".encode()))
        nav.append(Button.inline(f"📄 {page + 1}/{total_pages}", b"noop"))
        if page < total_pages - 1:
            nav.append(Button.inline("পরবর্তী ➡️", f"ue_src:{prof_key}:{page + 1}".encode()))
        if nav:
            btns.append(nav)

    btns.append([
        Button.inline("🔄 গ্রুপ তালিকা রিফ্রেশ", f"ue_rfs:{prof_key}".encode()),
        Button.inline("❌ বাতিল করুন", f"ue_can:{prof_key}".encode()),
    ])

    await send_or_edit_fn(
        "👤 <b>ইউজার নাম ও নম্বর আনুন — ধাপ ১/২ (সোর্স গ্রুপ)</b>\n\n"
        "নিচ থেকে যে গ্রুপের সব সদস্যের <b>@username / ফোন নম্বর</b> আনতে চান সেটি সিলেক্ট করুন (অথবা সরাসরি চ্যাটে ওই গ্রুপের লিংক বা @username পাঠান):\n\n"
        f"📊 <b>মোট গ্রুপ:</b> <code>{len(all_items)}</code> টি | 🕒 <code>{scan_time}</code>",
        buttons=btns,
    )

async def prompt_user_export_target(send_or_edit_fn, sender_id: int, prof_key: str, page: int = 0):
    profile = get_profile(prof_key)
    st = pending_user_exports.get(sender_id)
    if not st or not st.get("source"):
        await prompt_user_export_source(send_or_edit_fn, sender_id, prof_key, page=0)
        return

    acc_id = profile.get("active_account_id")
    all_items, scan_time = await scan_account_dialogs(acc_id, force_refresh=False)

    # Prioritize configured target_ids at top cleanly, then remaining chats
    tgt_ids = profile.get("target_ids", [])
    tgt_canons = {to_canonical_id(x) for x in tgt_ids}
    prioritized: list[dict] = []
    seen_canons: set[int] = set()
    for tid in tgt_ids:
        tcanon = to_canonical_id(tid)
        if tcanon not in seen_canons:
            seen_canons.add(tcanon)
            prioritized.append({
                "id": tid,
                "title": profile.get("target_titles", {}).get(str(tid), str(tid)),
                "is_saved_tgt": True,
            })
    for it in all_items:
        icanon = to_canonical_id(it["id"])
        if icanon not in seen_canons:
            seen_canons.add(icanon)
            prioritized.append({
                "id": it["id"],
                "title": it.get("title", str(it["id"])),
                "is_saved_tgt": icanon in tgt_canons,
            })

    per_page = 10
    total_pages = max(1, (len(prioritized) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    current_slice = prioritized[page * per_page : (page + 1) * per_page]

    btns = []
    for it in current_slice:
        tid = it["id"]
        cb = f"ue_st:{prof_key}:{tid}".encode()
        if len(cb) <= 64:
            icon = "🎯" if it.get("is_saved_tgt") else "📤"
            btns.append([Button.inline(f"{icon} {str(it['title'])[:26]}", cb)])

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(Button.inline("⬅️ পূর্ববর্তী", f"ue_tgt:{prof_key}:{page - 1}".encode()))
        nav.append(Button.inline(f"📄 {page + 1}/{total_pages}", b"noop"))
        if page < total_pages - 1:
            nav.append(Button.inline("পরবর্তী ➡️", f"ue_tgt:{prof_key}:{page + 1}".encode()))
        if nav:
            btns.append(nav)

    btns.append([
        Button.inline("🔙 সোর্স বদলান", f"ue_src:{prof_key}:0".encode()),
        Button.inline("❌ বাতিল করুন", f"ue_can:{prof_key}".encode()),
    ])

    await send_or_edit_fn(
        "🎯 <b>ইউজার নাম ও নম্বর আনুন — ধাপ ২/২ (টার্গেট গ্রুপ)</b>\n\n"
        f"📌 <b>নির্বাচিত সোর্স:</b> {h(st.get('source_title', st['source']))}\n\n"
        "এবার নিচ থেকে কোন <b>টার্গেট গ্রুপে</b> সব ইউজারনেম/ফোন নম্বর লিস্ট পাঠাবেন সেটি সিলেক্ট করুন (অথবা চ্যাটে টার্গেট গ্রুপের লিংক বা আইডি পাঠান):\n"
        f"🕒 <code>{scan_time}</code>",
        buttons=btns,
    )

# ==================== UI TEXT & BUTTON BUILDERS ====================

def get_account_badge(profile: dict) -> str:
    acc_id = profile.get("active_account_id")
    if acc_id and acc_id in user_clients:
        info = app_state["accounts"].get(str(acc_id), {})
        name = info.get("name", str(acc_id))
        phone = info.get("phone", "")
        p_str = f" (+{phone})" if phone and not str(phone).startswith("+") else f" ({phone})" if phone else ""
        return f"🟢 <b>{h(name)}</b>{h(p_str)}"
    return "🟠 সংযুক্ত নয় (শুধুমাত্র বট-অ্যাডমিন চ্যাট)"

def get_filter_summary_badge(profile: dict, short: bool = False) -> str:
    tags = []
    min_d = int(profile.get("min_duration_sec", 0) or 0)
    max_d = int(profile.get("max_duration_sec", 0) or 0)
    min_mb = int(profile.get("min_video_mb", 0) or 0)
    max_mb = int(profile.get("max_video_mb", 0) or 0)
    min_q = int(profile.get("min_video_quality", 0) or 0)
    blk_kw = profile.get("blocked_keywords") or []
    if min_d > 0:
        tags.append(f"⏱️ ≥{format_filter_duration_label(min_d)}")
    if max_d > 0:
        tags.append(f"⏳ ≤{format_filter_duration_label(max_d)}")
    if min_mb > 0:
        tags.append(f"📏 ≥{min_mb}MB")
    if max_mb > 0:
        tags.append(f"📦 ≤{max_mb}MB")
    if min_q > 0:
        tags.append(f"📺 {min_q}p+")
    if profile.get("skip_link_videos", False):
        tags.append("🔗 লিংক-ব্লক")
    if blk_kw:
        tags.append(f"🚫 {len(blk_kw)} ব্লক")
    req_kw = profile.get("required_keywords") or []
    if profile.get("require_keywords_enabled", False) and req_kw:
        tags.append(f"🎯 {len(req_kw)} খুঁজুন")
    if not tags:
        return "" if short else "সব ভিডিও (কোনো বাধা নেই)"
    return tags[0] if short else " | ".join(tags)

def get_main_menu_text(prof_key: str) -> str:
    profile = get_profile(prof_key)
    s_ids = profile.get("source_ids", [])
    s_titles = profile.get("source_titles", {})
    t_ids = profile.get("target_ids", [])
    t_titles = profile.get("target_titles", {})

    s_disp = ", ".join(h(s_titles.get(str(i), str(i))) for i in s_ids[:3]) or "কোনোটি নির্বাচিত নেই"
    if len(s_ids) > 3:
        s_disp += f" (+{len(s_ids)-3}টি)"

    t_disp = ", ".join(h(t_titles.get(str(i), str(i))) for i in t_ids[:3]) or "কোনোটি নির্বাচিত নেই"
    if len(t_ids) > 3:
        t_disp += f" (+{len(t_ids)-3}টি)"

    _cm_val = profile.get("caption_mode", "original")
    c_mode = "আসল ক্যাপশন" if _cm_val == "original" else ("আসল ক্যাপশন + ট্যাগ" if _cm_val == "append" else "ক্লিন (মুছে ফেলা)")
    auto_st = "🟢 চালু" if profile.get("auto_forward_enabled", True) else "🔴 বন্ধ"
    dup_st = "🟢 সক্রিয়" if profile.get("duplicate_protection", True) else "🔴 নিষ্ক্রিয়"
    dlr_st = "🟢 চালু" if profile.get("allow_download_reupload", True) else "🔴 বন্ধ (শুধু ডিরেক্ট)"
    max_mb = int(profile.get("max_video_mb", 0) or 0)
    sz_txt = f"{max_mb} MB" if max_mb > 0 else "সীমাহীন"
    flt_txt = get_filter_summary_badge(profile, short=False)
    f_count = profile.get("forwarded_count", 0)

    warn = ""
    if not profile.get("active_account_id") or profile.get("active_account_id") not in user_clients:
        warn = (
            "\n⚠️ <i>নোট: আপনার এই অ্যাকাউন্টের সব প্রাইভেট/পাবলিক গ্রুপ স্ক্যান করতে "
            "নিচের '📲 অ্যাকাউন্ট কানেক্ট করুন' বাটনে চাপ দিন।</i>\n"
        )

    running_syncs = list_running_syncs_for_profile(prof_key)
    sync_line = ""
    if running_syncs:
        sync_badges = []
        for _sk, _sst in running_syncs[:4]:
            _sa = _sst.get("acc_id")
            _an = app_state.get("accounts", {}).get(str(_sa), {}).get("name", str(_sa)) if _sa else "সিঙ্ক"
            sync_badges.append(f"{h(_an[:14])} ({_sst.get('copied', 0)}টি)")
        sync_line = f"\n⚡ <b>সক্রিয় সিঙ্ক ({len(running_syncs)}টি):</b> " + ", ".join(sync_badges)

    return (
        f"🤖 <b>মাল্টি-ফরোয়ার্ডার কন্ট্রোল প্যানেল</b> 🚀\n\n"
        f"👤 <b>অ্যাকাউন্ট:</b> {get_account_badge(profile)}\n"
        f"📥 <b>সোর্স ({len(s_ids)}টি):</b> {s_disp}\n"
        f"📤 <b>টার্গেট ({len(t_ids)}টি):</b> {t_disp}\n"
        f"🛡️ <b>ডুপ্লিকেট ফিল্টার:</b> {dup_st} | ⚡ <b>লাইভ:</b> {auto_st}\n"
        f"📥 <b>ডাউনলোড-আপলোড:</b> {dlr_st} | 📏 <b>সাইজ:</b> {sz_txt}\n"
        f"🎛️ <b>ভিডিও ফিল্টার:</b> {h(flt_txt)}\n"
        f"📝 <b>ক্যাপশন:</b> {c_mode} | 📊 <b>মোট ফরোয়ার্ড:</b> <code>{f_count}</code> টি"
        f"{sync_line}"
        f"{warn}\n"
        f"👇 <b>শুধুমাত্র নিচের বাটনে চাপুন:</b>"
    )

def get_main_menu_buttons(prof_key: str, is_private: bool = True):
    profile = get_profile(prof_key)
    rows = []

    running_syncs = list_running_syncs_for_profile(prof_key)
    for _sk, _sst in running_syncs:
        _sa = _sst.get("acc_id")
        _an = app_state.get("accounts", {}).get(str(_sa), {}).get("name", str(_sa)) if _sa else "সিঙ্ক"
        _stop_cb = f"stop:{prof_key}:{_sa}".encode("utf-8") if _sa is not None else f"stop:{prof_key}".encode("utf-8")
        if len(_stop_cb) > 64:
            _stop_cb = f"stop:{prof_key}".encode("utf-8")
        rows.append([Button.inline(f"🛑 [{_an[:12]}] সিঙ্ক চলছে ({_sst.get('copied', 0)}টি) — থামান", _stop_cb)])
    acc_id = profile.get("active_account_id")
    if not acc_id or acc_id not in user_clients:
        if is_private:
            rows.append([Button.inline("📲 এই অ্যাকাউন্ট কানেক্ট করুন (সব গ্রুপ আনুন)", f"login:{prof_key}".encode())])
        else:
            rows.append([Button.url("📲 ইনবক্সে অ্যাকাউন্ট কানেক্ট করুন", get_bot_login_url())])

    flt_short = get_filter_summary_badge(profile, short=True)
    flt_btn_lbl = f"🎛️ ফিল্টার ({flt_short})" if flt_short else "🎛️ ফিল্টার ও <৫০ গ্রুপ ক্লিন"

    _seq_num = max(0, _safe_int(profile.get("batch_group_seq", 0), 0) or 0)
    _nxt_start, _nxt_end = _seq_num + 1, _seq_num + BATCH_GROUP_COUNT

    rows.extend([
        [Button.inline(f"📥 সোর্স গ্রুপ ম্যানেজার ({len(profile.get('source_ids', []))}টি)", f"src_pg:{prof_key}:0".encode())],
        [Button.inline(f"📤 টার্গেট গ্রুপ ম্যানেজার ({len(profile.get('target_ids', []))}টি)", f"tgt_pg:{prof_key}:0".encode())],
        [Button.inline("🔄 নতুন গ্রুপ স্ক্যান (সব গ্রুপ লিস্ট আনুন)", f"scan_src:{prof_key}".encode())],
        [Button.inline("🚀 সব সোর্স থেকে সব ভিডিও ফরোয়ার্ড করুন", f"sync:{prof_key}:0".encode())],
        [
            Button.inline("🔄 ৫০টি সিঙ্ক", f"sync:{prof_key}:50".encode()),
            Button.inline("🔄 ২০০টি সিঙ্ক", f"sync:{prof_key}:200".encode()),
            Button.inline("🔄 ৫০০টি সিঙ্ক", f"sync:{prof_key}:500".encode()),
        ],
        [
            Button.inline(flt_btn_lbl, f"flt:{prof_key}".encode()),
            Button.inline("🔄 গ্রুপ ক্লোন (অ্যাকাউন্ট→অ্যাকাউন্ট)", f"xg_menu:{prof_key}".encode()),
        ],
        [
            Button.inline("🔍 লিংক খুজা", f"hunt:{prof_key}".encode()),
            Button.inline(
                f"🆕 নতুন জয়েন করা গ্রুপ ({len(profile.get('auto_joined_groups', []))}টি)"
                if profile.get("auto_joined_groups")
                else "🆕 নতুন জয়েন করা গ্রুপ",
                f"aj_pg:{prof_key}:0".encode(),
            ),
        ],
        [
            Button.inline(f"🏗️ +২০টি গ্রুপ তৈরি ({_nxt_start}–{_nxt_end})", f"mkgrp_go:{prof_key}".encode()),
            Button.inline("⚙️ গ্রুপ সেটআপ", f"mkgrp_menu:{prof_key}".encode()),
        ],
        [Button.inline("👤 ইউজার নাম আনুন", f"ue_src:{prof_key}:0".encode())],
        [Button.inline("📊 টুলস, ক্লিনআপ ও পরিসংখ্যান", f"tools:{prof_key}".encode())],
        [
            Button.inline("👤 অ্যাকাউন্ট ম্যানেজার", f"acc:{prof_key}".encode()),
            Button.inline("⚙️ সেটিংস ও অপশন", f"cfg:{prof_key}".encode()),
        ],
        [Button.inline("🔄 ড্যাশবোর্ড রিফ্রেশ", f"home:{prof_key}".encode())],
    ])
    return rows

def build_filter_menu_text_and_buttons(prof_key: str) -> tuple[str, list]:
    p = get_profile(prof_key)
    min_d = int(p.get("min_duration_sec", 0) or 0)
    max_d = int(p.get("max_duration_sec", 0) or 0)
    min_mb = int(p.get("min_video_mb", 0) or 0)
    max_mb = int(p.get("max_video_mb", 0) or 0)
    min_q = int(p.get("min_video_quality", 0) or 0)
    skip_lnk = bool(p.get("skip_link_videos", False))
    blk_kw = p.get("blocked_keywords") or []
    req_on = bool(p.get("require_keywords_enabled", False))
    req_kw = p.get("required_keywords") or []
    m_flt = "শুধুমাত্র ভিডিও" if p.get("media_filter", "video_only") == "video_only" else "সব মিডিয়া (ভিডিও + ফটো)"

    min_d_st = f"🟢 {format_filter_duration_label(min_d)} বা বেশি" if min_d > 0 else "⚪ বন্ধ (সব ডিউরেশন)"
    max_d_st = f"🟢 {format_filter_duration_label(max_d)} পর্যন্ত" if max_d > 0 else "⚪ সীমাহীন"
    min_sz_st = f"🟢 {min_mb} MB+" if min_mb > 0 else "⚪ বন্ধ"
    max_sz_st = f"🟢 {max_mb} MB পর্যন্ত" if max_mb > 0 else "⚪ সীমাহীন"
    q_st = f"🟢 {min_q}p+ HD" if min_q > 0 else "⚪ সব কোয়ালিটি"
    lnk_st = "🟢 চালু (লিংক থাকলে স্কিপ)" if skip_lnk else "🔴 বন্ধ"
    kw_disp = ", ".join(str(k) for k in blk_kw[:4]) + (f" (+{len(blk_kw)-4})" if len(blk_kw) > 4 else "")
    kw_st = f"🟢 {len(blk_kw)}টি শব্দ ({kw_disp})" if blk_kw else "⚪ বন্ধ"
    req_disp = ", ".join(str(k) for k in req_kw[:4]) + (f" (+{len(req_kw)-4})" if len(req_kw) > 4 else "")
    req_st = (
        f"🟢 অ্যাক্টিভ ({req_disp})"
        if (req_on and req_kw)
        else ("🟢 অ্যাক্টিভ (কীওয়ার্ড দিন)" if req_on else (f"⚪ বন্ধ (সেট: {req_disp})" if req_kw else "⚪ বন্ধ"))
    )

    text = (
        f"🎛️ <b>স্মার্ট ভিডিও ফিল্টার ও গ্রুপ ক্লিনআপ</b>\n\n"
        f"👤 <b>অ্যাকাউন্ট:</b> {get_account_badge(p)}\n\n"
        f"⏱️ <b>মিনিমাম ডিউরেশন:</b> {min_d_st}\n"
        f"<i>   ↳ সেট করা সময়ের নিচের কোনো ভিডিও ফরোয়ার্ড হবে না।</i>\n"
        f"⏳ <b>ম্যাক্সিমাম ডিউরেশন:</b> {max_d_st}\n"
        f"📏 <b>ভিডিও সাইজ রেঞ্জ:</b> মিনিমাম {min_sz_st} | সর্বোচ্চ {max_sz_st}\n"
        f"📺 <b>ভিডিও কোয়ালিটি:</b> {q_st}\n"
        f"🔗 <b>লিংক-ক্যাপশন স্কিপ:</b> {lnk_st}\n"
        f"🎯 <b>অ্যাক্টিভ কীওয়ার্ড সার্চ ও ফিল্টার:</b> {h(req_st)}\n"
        f"🚫 <b>ব্লকড কীওয়ার্ড:</b> {h(kw_st)}\n"
        f"🎥 <b>মিডিয়া মোড:</b> {m_flt}\n\n"
        f"👇 <b>প্রিসেট বেছে নিন অথবা গ্রুপ ক্লিনআপ / কীওয়ার্ড সার্চ চালু করুন:</b>"
    )

    def _d_btn(label: str, sec: int):
        mark = "✅ " if min_d == sec else ""
        return Button.inline(f"{mark}{label}", f"f_dur:{prof_key}:{sec}".encode())

    max_d_lbl = format_filter_duration_label(max_d) if max_d > 0 else "সীমাহীন"
    min_mb_lbl = f"{min_mb} MB" if min_mb > 0 else "বন্ধ"
    max_mb_lbl = f"{max_mb} MB" if max_mb > 0 else "সীমাহীন"
    q_lbl = f"{min_q}p+" if min_q > 0 else "সব"

    btns = [
        [
            _d_btn("সব ভিডিও (০)", 0),
            _d_btn("৩০ সে.", 30),
            _d_btn("১ মি.", 60),
        ],
        [
            _d_btn("২ মি.", 120),
            _d_btn("৫ মি.", 300),
            _d_btn("১০ মি.", 600),
        ],
        [
            Button.inline("✍️ কাস্টম মিনিমাম সময়", f"f_c_dur:{prof_key}:min".encode()),
            Button.inline("✍️ কাস্টম সর্বোচ্চ সময়", f"f_c_dur:{prof_key}:max".encode()),
        ],
        [
            Button.inline(f"⏳ সর্বোচ্চ সময়: {max_d_lbl}", f"f_mdur:{prof_key}".encode()),
            Button.inline(f"📺 কোয়ালিটি: {q_lbl}", f"f_qual:{prof_key}".encode()),
        ],
        [
            Button.inline(f"📏 মিনিমাম সাইজ: {min_mb_lbl}", f"f_mns:{prof_key}".encode()),
            Button.inline(f"📦 সর্বোচ্চ সাইজ: {max_mb_lbl}", f"f_mxs:{prof_key}".encode()),
        ],
        [
            Button.inline("🔗 লিংক-ক্যাপশন স্কিপ: চালু" if skip_lnk else "🔗 লিংক-ক্যাপশন স্কিপ: বন্ধ", f"f_slnk:{prof_key}".encode()),
            Button.inline("🎥 শুধু ভিডিও" if p.get("media_filter") != "video_only" else "📁 সব মিডিয়া", f"f_flt:{prof_key}".encode()),
        ],
        [
            Button.inline(f"🎯 অ্যাক্টিভ কীওয়ার্ড ({'🟢' if req_on else '⚪'})", f"kw_menu:{prof_key}".encode()),
            Button.inline(f"🚫 কীওয়ার্ড ব্লক ({len(blk_kw)}টি)" if blk_kw else "🚫 কীওয়ার্ড ব্লক", f"f_c_kw:{prof_key}".encode()),
        ],
        [
            Button.inline("🗑️ <৫০ ভিডিও", f"clean_lt:{prof_key}:50".encode()),
            Button.inline("🗑️ <১০০ ভিডিও", f"clean_lt:{prof_key}:100".encode()),
            Button.inline("🗑️ <১৫০ ভিডিও", f"clean_lt:{prof_key}:150".encode()),
        ],
        [
            Button.inline("🗑️ <২০০ ভিডিও", f"clean_lt:{prof_key}:200".encode()),
            Button.inline("🗑️ <২৫০ ভিডিও", f"clean_lt:{prof_key}:250".encode()),
            Button.inline("🗑️ <৩৫০ ভিডিও", f"clean_lt:{prof_key}:350".encode()),
        ],
        [
            Button.inline("🗑️ <১০ ভিডিও গ্রুপ", f"clean_lt:{prof_key}:10".encode()),
            Button.inline("🗑️ ০-ভিডিও গ্রুপ ছাড়ুন", f"leave_zero:{prof_key}".encode()),
        ],
        [
            Button.inline("♻️ সব ফিল্টার রিসেট", f"rst_flt:{prof_key}".encode()),
            Button.inline("⚙️ সেটিংস", f"cfg:{prof_key}".encode()),
        ],
        [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
    ]
    return text, btns

def get_settings_text(prof_key: str) -> str:
    p = get_profile(prof_key)
    cm = p.get("caption_mode", "original")
    wm = str(p.get("caption_watermark", "") or "").strip()
    if cm == "original":
        c_mode = "আসল ক্যাপশন"
    elif cm == "append":
        c_mode = f"আসল ক্যাপশন + ট্যাগ ({wm or 'সেট করা নেই'})"
    else:
        c_mode = "ক্লিন (মুছে ফেলা)"
    m_flt = "শুধুমাত্র ভিডিও" if p.get("media_filter") == "video_only" else "সব মিডিয়া (ভিডিও + ফটো)"
    auto_st = "🟢 চালু" if p.get("auto_forward_enabled", True) else "🔴 বন্ধ"
    dlr_on = p.get("allow_download_reupload", True)
    dlr_st = "🟢 চালু (প্রোটেক্টেড/রিপেয়ারসহ)" if dlr_on else "🔴 বন্ধ (শুধু ডিরেক্ট অটো-ফরোয়ার্ড)"
    max_mb = int(p.get("max_video_mb", 0) or 0)
    mxs_st = f"{max_mb} MB" if max_mb > 0 else "সীমাহীন"
    bw_used = format_size(int(p.get("reupload_bytes", 0) or 0))
    bw_cap_mb = int(p.get("bandwidth_limit_mb", 3500) or 0)
    bw_cap_st = f"{bw_cap_mb} MB (~{bw_cap_mb/1024:.1f} GB)" if bw_cap_mb > 0 else "সীমাহীন (সতর্কতা বন্ধ)"
    spd_mode = p.get("sync_speed_mode", "balanced")
    spd_st = {"safe": "🐢 অতি নিরাপদ", "balanced": "⚡ ব্যালান্সড", "turbo": "🚀 টার্বো ফাস্ট"}.get(spd_mode, "⚡ ব্যালান্সড")
    aj_st = "🟢 চালু" if p.get("auto_join_links", True) else "🔴 বন্ধ"
    arb_st = "🟢 চালু" if p.get("auto_remove_banned", True) else "🔴 বন্ধ"
    amj_st = "🟢 চালু" if p.get("auto_mute_joined", True) else "🔴 বন্ধ"
    dup_st = "🟢 সক্রিয়" if p.get("duplicate_protection", True) else "🔴 নিষ্ক্রিয়"
    ntf_st = "🟢 চালু" if p.get("notify_on_forward", True) else "🔴 বন্ধ"

    return (
        f"⚙️ <b>ফরোয়ার্ডার সেটিংস</b>\n\n"
        f"🛡️ <b>ডুপ্লিকেট ফিল্টার:</b> {dup_st}\n"
        f"⚡ <b>লাইভ অটো-ফরোয়ার্ড:</b> {auto_st}\n"
        f"📥 <b>ডাউনলোড-আপলোড (প্রোটেক্টেড ভিডিও):</b> {dlr_st}\n"
        f"🔋 <b>Render ব্যান্ডউইথ গার্ড:</b> <code>{bw_used}</code> / <code>{h(bw_cap_st)}</code>\n"
        f"⏱️ <b>সিঙ্ক স্পিড প্রোফাইল:</b> {spd_st}\n"
        f"📏 <b>সর্বোচ্চ ভিডিও সাইজ লিমিট:</b> {mxs_st}\n"
        f"🔗 <b>সোর্স লিংক অটো-জয়েন (>৫০ ভিডিও):</b> {aj_st}\n"
        f"🚫 <b>ব্যানড গ্রুপ অটো-ডিলিট:</b> {arb_st}\n"
        f"🔕 <b>নতুন জয়েন অটো-মিউট:</b> {amj_st}\n"
        f"📝 <b>ক্যাপশন মোড:</b> {h(c_mode)}\n"
        f"🎥 <b>মিডিয়া ফিল্টার:</b> {m_flt}\n"
        f"🔔 <b>লাইভ নোটিফিকেশন:</b> {ntf_st}\n\n"
        f"💡 <i>Render ফ্রি অ্যাকাউন্টের ৫ GB লিমিট বাঁচাতে ব্যান্ডউইথ গার্ড লিমিটে পৌঁছালেই ডাউনলোড-আপলোড অটো বন্ধ হয়ে যাবে (ডিরেক্ট ফরোয়ার্ড ০ ডাটায় চালু থাকবে)।</i>"
    )

def get_settings_buttons(prof_key: str):
    p = get_profile(prof_key)
    dlr_on = p.get("allow_download_reupload", True)
    max_mb = int(p.get("max_video_mb", 0) or 0)
    sz_lbl = f"{max_mb} MB" if max_mb > 0 else "সীমাহীন"
    bw_cap_mb = int(p.get("bandwidth_limit_mb", 3500) or 0)
    bwl_lbl = f"{bw_cap_mb} MB" if bw_cap_mb > 0 else "সীমাহীন"
    spd_mode = p.get("sync_speed_mode", "balanced")
    spd_lbl = {"safe": "🐢 নিরাপদ", "balanced": "⚡ ব্যালান্সড", "turbo": "🚀 টার্বো"}.get(spd_mode, "⚡ ব্যালান্সড")
    cm = p.get("caption_mode", "original")
    cap_btn_lbl = (
        "🧹 ক্লিন মোড (ক্যাপশন মুছুন)"
        if cm == "original"
        else ("🏷️ ক্যাপশন+ট্যাগ → ক্লিন" if cm == "append" else "📄 আসল ক্যাপশন রাখুন")
    )
    return [
        [Button.inline("🔴 ডুপ্লিকেট ফিল্টার বন্ধ করুন" if p.get("duplicate_protection", True) else "🟢 ডুপ্লিকেট ফিল্টার চালু করুন", f"tog:{prof_key}:dup".encode())],
        [Button.inline("🔴 অটো-ফরোয়ার্ড বন্ধ করুন" if p.get("auto_forward_enabled", True) else "🟢 অটো-ফরোয়ার্ড চালু করুন", f"tog:{prof_key}:auto".encode())],
        [Button.inline("🔴 ডাউনলোড-আপলোড বন্ধ করুন" if dlr_on else "🟢 ডাউনলোড-আপলোড চালু করুন", f"tog:{prof_key}:dlr".encode())],
        [
            Button.inline(f"🛡️ ব্যান্ডউইথ গার্ড: {bwl_lbl}", f"tog:{prof_key}:bwl".encode()),
            Button.inline(f"⏱️ স্পিড: {spd_lbl}", f"tog:{prof_key}:spd".encode()),
        ],
        [Button.inline(f"📏 সর্বোচ্চ ভিডিও সাইজ: {sz_lbl}", f"tog:{prof_key}:mxs".encode())],
        [Button.inline("🔴 সোর্স অটো-জয়েন বন্ধ করুন" if p.get("auto_join_links", True) else "🟢 সোর্স অটো-জয়েন চালু করুন", f"tog:{prof_key}:ajl".encode())],
        [Button.inline("🔴 ব্যানড অটো-ডিলিট বন্ধ" if p.get("auto_remove_banned", True) else "🟢 ব্যানড অটো-ডিলিট চালু", f"tog:{prof_key}:arb".encode())],
        [Button.inline("🔴 জয়েন অটো-মিউট বন্ধ" if p.get("auto_mute_joined", True) else "🟢 জয়েন অটো-মিউট চালু", f"tog:{prof_key}:amj".encode())],
        [
            Button.inline(cap_btn_lbl, f"tog:{prof_key}:cap".encode()),
            Button.inline("🏷️ কাস্টম ট্যাগ", f"s_wm:{prof_key}".encode()),
        ],
        [Button.inline("📁 সব মিডিয়া (ভিডিও+ফটো)" if p.get("media_filter") == "video_only" else "🎥 শুধুমাত্র ভিডিও", f"tog:{prof_key}:flt".encode())],
        [Button.inline("🔕 নোটিফিকেশন বন্ধ করুন" if p.get("notify_on_forward", True) else "🔔 নোটিফিকেশন চালু করুন", f"tog:{prof_key}:ntf".encode())],
        [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
    ]

def build_tools_and_stats_text_and_buttons(prof_key: str) -> tuple[str, list]:
    p = get_profile(prof_key)
    acc_id = p.get("active_account_id")
    src_n = len(p.get("source_ids", []))
    tgt_n = len(p.get("target_ids", []))
    aj_n = len(p.get("auto_joined_groups", []))
    dup_n = len(p.get("seen_fingerprints", []))
    fwd_n = p.get("forwarded_count", 0)
    ban_logs = p.get("removed_banned_logs", []) or []
    arb_st = "🟢 চালু" if p.get("auto_remove_banned", True) else "🔴 বন্ধ"
    dlr_st = "🟢 চালু" if p.get("allow_download_reupload", True) else "🔴 বন্ধ"
    max_mb = int(p.get("max_video_mb", 0) or 0)
    sz_txt = f"{max_mb} MB" if max_mb > 0 else "সীমাহীন"
    bw_used = format_size(int(p.get("reupload_bytes", 0) or 0))
    flt_txt = get_filter_summary_badge(p, short=False)
    cached_n = len(dialog_caches.get(acc_id, {}).get("list", [])) if acc_id else 0

    lines = [
        "📊 <b>বট পরিসংখ্যান, ক্লিনআপ ও কুইক টুলস</b>\n",
        f"👤 <b>অ্যাকাউন্ট:</b> {get_account_badge(p)}",
        f"📥 <b>সোর্স:</b> <code>{src_n}</code> টি | 📤 <b>টার্গেট:</b> <code>{tgt_n}</code> টি",
        f"🆕 <b>নতুন অটো-জয়েন:</b> <code>{aj_n}</code> টি | 💬 <b>ক্যাশড গ্রুপ:</b> <code>{cached_n}</code> টি",
        f"🎬 <b>মোট ফরোয়ার্ড:</b> <code>{fwd_n}</code> টি | ♻️ <b>ডুপ্লিকেট ক্যাশ:</b> <code>{dup_n}</code> টি",
        f"🎛️ <b>ভিডিও ফিল্টার:</b> {h(flt_txt)}",
        f"📥 <b>ডাউনলোড-আপলোড:</b> {dlr_st} | 📏 <b>সর্বোচ্চ সাইজ:</b> {sz_txt}",
        f"📶 <b>ডাউনলোড-আপলোড ডেটা খরচ:</b> <code>{bw_used}</code>",
        f"🚫 <b>ব্যানড গ্রুপ অটো-ডিলিট:</b> {arb_st} (মোট ডিলিট রেকর্ড: <code>{len(ban_logs)}</code> টি)",
    ]

    if ban_logs:
        lines.append("\n🗑️ <b>সম্প্রতি অটো-ডিলিট হওয়া ব্যান/নষ্ট গ্রুপ:</b>")
        for idx, b in enumerate(ban_logs[:5], 1):
            lines.append(
                f"{idx}. <b>{h(b.get('title', b.get('id')))}</b> [<code>{h(b.get('removed_at', ''))}</code>]\n"
                f"   ↳ {h(b.get('reason', ''))}"
            )

    btns = [
        [
            Button.inline("🔇 সব গ্রুপ মিউট", f"mute_all:{prof_key}:1".encode()),
            Button.inline("🔊 সব গ্রুপ আনমিউট", f"mute_all:{prof_key}:0".encode()),
        ],
        [
            Button.inline(
                f"⏳ রেট-লিমিট ({len(get_account_rate_limit_entries(acc_id)[0])}টি সক্রিয় 🔴)"
                if get_account_rate_limit_entries(acc_id)[0]
                else (
                    f"🚨 অ্যাকাউন্ট সতর্কতা ({len(get_account_health_issues(acc_id))}টি সমস্যা)"
                    if get_account_health_issues(acc_id)
                    else "⏳ রেট-লিমিট স্ট্যাটাস"
                ),
                f"rl:{prof_key}".encode(),
            ),
            Button.inline("🩺 গ্রুপ খোলার সমস্যা চেক", f"rl_grp:{prof_key}".encode()),
        ],
        [Button.inline("🗑️ <৫০ ভিডিও গ্রুপ ডিলিট (১ ক্লিক)", f"clean_lt:{prof_key}:50".encode())],
        [
            Button.inline("🔍 সোর্স ভিডিও অডিট", f"aud_src:{prof_key}".encode()),
            Button.inline("🔒 প্রোটেক্টেড সোর্স চেক", f"chk_restr:{prof_key}".encode()),
        ],
        [
            Button.inline("🚫 প্রোটেক্টেড সোর্স বাদ দিন", f"drop_restr:{prof_key}".encode()),
            Button.inline("🧹 ব্যানড গ্রুপ চেক ও ডিলিট", f"clean_ban:{prof_key}".encode()),
        ],
        [
            Button.inline(
                f"🏗️ +২০টি গ্রুপ তৈরি ({max(0, _safe_int(p.get('batch_group_seq', 0), 0) or 0) + 1}–{max(0, _safe_int(p.get('batch_group_seq', 0), 0) or 0) + BATCH_GROUP_COUNT})",
                f"mkgrp_menu:{prof_key}".encode(),
            ),
            Button.inline("🗑️ ০-ভিডিও গ্রুপ ছাড়ুন (ক্লিনআপ)", f"leave_zero:{prof_key}".encode()),
        ],
        [
            Button.inline("💾 ব্যাকআপ নিন", f"bkp_exp:{prof_key}".encode()),
            Button.inline("📥 ব্যাকআপ রিস্টোর", f"bkp_imp:{prof_key}".encode()),
        ],
        [
            Button.inline("📉 ব্যান্ডউইথ মিটার রিসেট", f"rst_bw:{prof_key}".encode()),
            Button.inline("♻️ ডুপ্লিকেট ক্যাশ রিসেট করুন", f"clr_dup:{prof_key}".encode()),
        ],
        [
            Button.inline("🎛️ ফিল্টার", f"flt:{prof_key}".encode()),
            Button.inline("⚙️ সেটিংস", f"cfg:{prof_key}".encode()),
            Button.inline("🔄 রিফ্রেশ", f"tools:{prof_key}".encode()),
        ],
        [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
    ]
    return "\n".join(lines), btns

async def run_bulk_mute_all_task(prof_key: str, acc_id: int | None, mute: bool, reply_chat_id: int, status_msg_id: int):
    uc = user_clients.get(acc_id) if acc_id else None
    action_bn = "মিউট" if mute else "আনমিউট"
    try:
        if uc is None:
            await safe_edit_by_id(
                reply_chat_id, status_msg_id,
                "⚠️ সব গ্রুপ মিউট/আনমিউট করতে আপনার টেলিগ্রাম অ্যাকাউন্ট কানেক্ট থাকতে হবে।",
                buttons=[[Button.inline("📲 অ্যাকাউন্ট কানেক্ট করুন", f"login:{prof_key}".encode())], [Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
            )
            return

        last_upd = 0.0
        async def _prog(sc, upd):
            nonlocal last_upd
            if time.monotonic() - last_upd < 3.0:
                return
            last_upd = time.monotonic()
            try:
                await safe_edit_by_id(
                    reply_chat_id, status_msg_id,
                    f"{'🔇' if mute else '🔊'} <b>সব গ্রুপ {action_bn} করা হচ্ছে...</b>\n"
                    f"📊 চেক: <code>{sc}</code> টি | আপডেট: <code>{upd}</code> টি",
                )
            except Exception:
                pass

        res = await apply_mute_all_groups(uc, acc_id, mute=mute, progress_cb=_prog)
        if res.get("ok"):
            icon = "🔇" if mute else "🔊"
            await safe_edit_by_id(
                reply_chat_id, status_msg_id,
                f"{icon} <b>সব গ্রুপ সফলভাবে {action_bn} করা হয়েছে!</b>\n\n"
                f"• গ্লোবাল গ্রুপ ও চ্যানেল সেটিংস: ✅ আপডেটেড\n"
                f"• মোট গ্রুপ/চ্যানেল যাচাই: <code>{res['scanned']}</code> টি\n"
                f"• কাস্টম {action_bn} আপডেট: <code>{res['updated']}</code> টি",
                buttons=[[Button.inline("📊 টুলস মেনু", f"tools:{prof_key}".encode()), Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
            )
        else:
            await safe_edit_by_id(
                reply_chat_id, status_msg_id,
                f"⚠️ সব গ্রুপ {action_bn} সম্পূর্ণ হয়নি: <code>{h(res.get('error', 'unknown'))}</code>",
                buttons=[[Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
            )
    finally:
        active_bulk_tools.pop(prof_key, None)

async def run_banned_cleanup_task(prof_key: str, reply_chat_id: int, status_msg_id: int):
    try:
        res = await scan_and_remove_banned_chats_for_profile(prof_key)
        rem = res.get("removed", [])
        chk = res.get("checked", 0)
        if rem:
            items_txt = "\n".join(f"• 🗑️ <b>{h(r['title'])}</b> — {h(r['reason'])}" for r in rem[:12])
            body = (
                f"✅ <b>ব্যানড/নষ্ট গ্রুপ পরিষ্কার সম্পন্ন!</b>\n\n"
                f"🔎 মোট যাচাই: <code>{chk}</code> টি | 🗑️ ডিলিট হয়েছে: <code>{len(rem)}</code> টি\n\n"
                f"{items_txt}"
            )
        else:
            body = f"🟢 <b>সবগুলো গ্রুপ সুস্থ আছে!</b>\n\n🔎 মোট <code>{chk}</code> টি সোর্স/টার্গেট/অটো-জয়েন গ্রুপ যাচাই করে কোনো ব্যানড বা নষ্ট গ্রুপ পাওয়া যায়নি।"
        await safe_edit_by_id(
            reply_chat_id, status_msg_id, body,
            buttons=[[Button.inline("📊 টুলস মেনু", f"tools:{prof_key}".encode()), Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
        )
    finally:
        active_bulk_tools.pop(prof_key, None)

async def run_low_video_cleanup_task(
    prof_key: str, acc_id: int | None, min_videos: int, reply_chat_id: int, status_msg_id: int
):
    uc = user_clients.get(acc_id) if acc_id else None
    min_videos = max(1, int(min_videos or 1))
    lbl = "০-ভিডিও" if min_videos == 1 else f"<{min_videos} ভিডিও"
    try:
        if uc is None:
            await safe_edit_by_id(
                reply_chat_id, status_msg_id,
                f"⚠️ {lbl} গ্রুপ যাচাই করতে অ্যাকাউন্ট কানেক্ট থাকতে হবে।",
                buttons=[[Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
            )
            return

        last_upd = 0.0
        async def _prog(chk, del_n):
            nonlocal last_upd
            if time.monotonic() - last_upd < 3.0:
                return
            last_upd = time.monotonic()
            try:
                await safe_edit_by_id(
                    reply_chat_id, status_msg_id,
                    f"🗑️ <b>{lbl} গ্রুপ ফিল্টার ও ডিলিট চলছে...</b>\n\n"
                    f"🔎 যাচাই হয়েছে: <code>{chk}</code> টি | 🚪 ডিলিট/লিভ: <code>{del_n}</code> টি\n"
                    f"🛡️ <i>আপনার সেট করা টার্গেট গ্রুপগুলো নিরাপদ রাখা হয়েছে।</i>",
                )
            except Exception:
                pass

        res = await cleanup_low_video_groups_for_profile(prof_key, acc_id, uc, min_videos=min_videos, progress_cb=_prog)
        left_list = res.get("left", [])
        if left_list:
            names = "\n".join(
                f"• 🚪 <b>{h(x['title'])}</b> ({x.get('videos', 0)}টি ভিডিও)"
                for x in left_list[:15]
            )
            more = f"\n<i>... এবং আরও {len(left_list) - 15}টি</i>" if len(left_list) > 15 else ""
            body = (
                f"✅ <b>{lbl} গ্রুপ ক্লিনআপ সম্পন্ন!</b>\n\n"
                f"🔎 মোট যাচাই: <code>{res['checked']}</code> টি | 🚪 ডিলিট/লিভ করা হয়েছে: <code>{len(left_list)}</code> টি\n\n"
                f"{names}{more}"
            )
        else:
            body = (
                f"🟢 <b>কোনো {lbl} গ্রুপ পাওয়া যায়নি!</b>\n\n"
                f"🔎 মোট <code>{res['checked']}</code> টি গ্রুপ যাচাই করা হয়েছে "
                f"(আপনার টার্গেট গ্রুপগুলো নিরাপদ রাখা হয়েছে)।"
            )
        await safe_edit_by_id(
            reply_chat_id, status_msg_id, body,
            buttons=[
                [Button.inline("🎛️ ফিল্টার মেনু", f"flt:{prof_key}".encode()), Button.inline("📊 টুলস মেনু", f"tools:{prof_key}".encode())],
                [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
            ],
        )
    finally:
        active_bulk_tools.pop(prof_key, None)

async def run_zero_video_cleanup_task(prof_key: str, acc_id: int | None, reply_chat_id: int, status_msg_id: int):
    await run_low_video_cleanup_task(prof_key, acc_id, 1, reply_chat_id, status_msg_id)

async def check_profile_restricted_sources(prof_key: str, acc_id: int | None, uc, drop_restricted: bool = False) -> dict:
    """Identifies (and optionally drops) content-protected sources that require downloading to Render before upload."""
    prof = get_profile(prof_key)
    checked = 0
    restricted_list = []
    direct_count = 0

    for sid in list(prof.get("source_ids", [])):
        canon = to_canonical_id(sid)
        title = prof.get("source_titles", {}).get(str(sid), str(sid))
        ent = await get_entity_safe(uc, sid, f"u_{acc_id}") if uc is not None else None
        if ent is not None:
            title = getattr(ent, "title", None) or title
            if getattr(ent, "noforwards", False):
                restricted_source_chats.add(canon)
        checked += 1
        if (ent is not None and getattr(ent, "noforwards", False)) or (canon in restricted_source_chats):
            restricted_list.append({"id": sid, "canon": canon, "title": title})
        else:
            direct_count += 1

    removed = 0
    if drop_restricted and restricted_list:
        drop_canons = {x["canon"] for x in restricted_list}
        before = len(prof.get("source_ids", []))
        prof["source_ids"] = [s for s in prof.get("source_ids", []) if to_canonical_id(s) not in drop_canons]
        for x in restricted_list:
            prof.get("source_titles", {}).pop(str(x["id"]), None)
        removed = before - len(prof["source_ids"])
        if removed:
            save_state()

    return {
        "checked": checked,
        "restricted": restricted_list,
        "direct_count": direct_count,
        "removed": removed,
    }

async def run_restricted_source_check_task(
    prof_key: str, acc_id: int | None, drop_restricted: bool, reply_chat_id: int, status_msg_id: int
):
    uc = user_clients.get(acc_id) if acc_id else None
    try:
        if uc is None:
            await safe_edit_by_id(
                reply_chat_id, status_msg_id,
                "⚠️ প্রোটেক্টেড সোর্স চেক করতে আপনার টেলিগ্রাম অ্যাকাউন্ট কানেক্ট থাকতে হবে।",
                buttons=[[Button.inline("📲 অ্যাকাউন্ট কানেক্ট করুন", f"login:{prof_key}".encode())], [Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
            )
            return
        res = await check_profile_restricted_sources(prof_key, acc_id, uc, drop_restricted=drop_restricted)
        restr = res["restricted"]
        if drop_restricted:
            if res["removed"]:
                names = "\n".join(f"• 🚫 <b>{h(x['title'])}</b>" for x in restr[:15])
                body = (
                    f"✅ <b>প্রোটেক্টেড সোর্স বাদ দেওয়া সম্পন্ন!</b>\n\n"
                    f"🔎 মোট সোর্স যাচাই: <code>{res['checked']}</code> টি\n"
                    f"🚫 বাদ দেওয়া হয়েছে: <code>{res['removed']}</code> টি (ডাউনলোড-আপলোড লাগত)\n"
                    f"⚡ সরাসরি অটো-ফরোয়ার্ড সোর্স বাকি: <code>{res['direct_count']}</code> টি\n\n"
                    f"{names}"
                )
            else:
                body = f"🟢 <b>কোনো প্রোটেক্টেড সোর্স পাওয়া যায়নি!</b>\n\n🔎 মোট <code>{res['checked']}</code> টি সোর্সই সরাসরি ফরোয়ার্ড সাপোর্ট করে।"
        else:
            if restr:
                names = "\n".join(f"• 🔒 <b>{h(x['title'])}</b>" for x in restr[:15])
                body = (
                    f"🔍 <b>সোর্স প্রোটেকশন রিপোর্ট</b>\n\n"
                    f"⚡ <b>ডিরেক্ট অটো-ফরোয়ার্ড (০ ডাটা):</b> <code>{res['direct_count']}</code> টি\n"
                    f"🔒 <b>প্রোটেক্টেড (ডাউনলোড-আপলোড লাগে):</b> <code>{len(restr)}</code> টি\n\n"
                    f"{names}\n\n"
                    f"💡 <i>ব্যান্ডউইথ বাঁচাতে সেটিংস থেকে 'ডাউনলোড-আপলোড' বন্ধ রাখতে পারেন অথবা নিচে থেকে প্রোটেক্টেড সোর্স বাদ দিতে পারেন।</i>"
                )
            else:
                body = (
                    f"🟢 <b>দারুণ খবর! কোনো প্রোটেক্টেড সোর্স নেই</b>\n\n"
                    f"🔎 আপনার <code>{res['checked']}</code> টি সোর্স গ্রুপের সবগুলোই সরাসরি অটো-ফরোয়ার্ড হয় (রেন্ডারের কোনো ডাটা খরচ ছাড়াই)।"
                )
        btns = []
        if restr and not drop_restricted:
            btns.append([Button.inline("🚫 এই প্রোটেক্টেড সোর্সগুলো বাদ দিন", f"drop_restr:{prof_key}".encode())])
        btns.append([Button.inline("⚙️ সেটিংস", f"cfg:{prof_key}".encode()), Button.inline("📊 টুলস মেনু", f"tools:{prof_key}".encode())])
        btns.append([Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())])
        await safe_edit_by_id(reply_chat_id, status_msg_id, body, buttons=btns)
    finally:
        active_bulk_tools.pop(prof_key, None)

# ==================== STATE BACKUP / RESTORE & SOURCE VIDEO AUDIT ====================

def export_state_backup_payload(compact: bool = False) -> dict:
    """Exports accounts, profiles, and bot-known chats into a portable JSON-serializable backup."""
    profiles_out = {}
    for pk, prof in app_state.get("profiles", {}).items():
        p_copy = dict(prof)
        if compact:
            # Keep backup token compact enough for Render Env Var / single message copy
            p_copy["seen_fingerprints"] = list(prof.get("seen_fingerprints", [])[-200:])
            p_copy["auto_joined_groups"] = list(prof.get("auto_joined_groups", [])[:50])
            p_copy["removed_banned_logs"] = list(prof.get("removed_banned_logs", [])[:20])
        profiles_out[pk] = p_copy
    return {
        "version": 1,
        "exported_at": now_bst_str(),
        "accounts": dict(app_state.get("accounts", {})),
        "profiles": profiles_out,
        "bot_known_chats": {} if compact else dict(app_state.get("bot_known_chats", {})),
    }

def encode_backup_token(payload: dict) -> str:
    """Compresses backup payload into a compact portable TFB1:... string."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    comp = zlib.compress(raw, level=9)
    return "TFB1:" + base64.urlsafe_b64encode(comp).decode("ascii")

async def restore_state_from_backup(payload: dict, reconnect_accounts: bool = True) -> dict:
    """Validates and restores accounts/profiles from backup payload and connects user sessions."""
    if not isinstance(payload, dict) or (
        not isinstance(payload.get("accounts"), dict) and not isinstance(payload.get("profiles"), dict)
    ):
        return {"ok": False, "error": "ব্যাকআপ ফরম্যাট সঠিক নয় (accounts/profiles পাওয়া যায়নি)।"}

    acc_in = payload.get("accounts") or {}
    prof_in = payload.get("profiles") or {}
    known_in = payload.get("bot_known_chats") or {}

    if isinstance(acc_in, dict):
        for k, v in acc_in.items():
            if isinstance(v, dict):
                app_state["accounts"][str(k)] = dict(v)
    if isinstance(prof_in, dict):
        for k, v in prof_in.items():
            if isinstance(v, dict):
                app_state["profiles"][str(k)] = _sanitize_profile_dict(str(k), dict(v))
    if isinstance(known_in, dict):
        for k, v in known_in.items():
            if isinstance(v, dict):
                app_state["bot_known_chats"][str(k)] = dict(v)

    save_state()

    connected_now = 0
    if reconnect_accounts:
        for uid_str, acc in list(app_state.get("accounts", {}).items()):
            try:
                uid_int = int(uid_str)
            except (TypeError, ValueError):
                continue
            if uid_int not in user_clients and acc.get("session_string"):
                try:
                    uid, client = await start_user_account(acc["session_string"], acc.get("phone", ""))
                    asyncio.create_task(run_client_forever(client, f"User:{uid}"))
                    connected_now += 1
                except Exception as conn_e:
                    logger.warning(f"Restored account {uid_str} connect warning: {conn_e}")

    total_src = sum(len(p.get("source_ids", [])) for p in app_state.get("profiles", {}).values())
    total_tgt = sum(len(p.get("target_ids", [])) for p in app_state.get("profiles", {}).values())
    return {
        "ok": True,
        "accounts_total": len(app_state.get("accounts", {})),
        "accounts_connected_now": connected_now,
        "profiles": len(app_state.get("profiles", {})),
        "sources": total_src,
        "targets": total_tgt,
    }

async def send_state_backup_to_chat(reply_chat_id: int, prof_key: str):
    """Sends downloadable JSON backup + optional BACKUP_STATE env token hint to chat."""
    full_payload = export_state_backup_payload(compact=False)
    compact_payload = export_state_backup_payload(compact=True)
    token = encode_backup_token(compact_payload)

    bkp_path = TEMP_DIR / f"telegram_forwarder_backup_{int(time.time())}.json"
    try:
        with open(bkp_path, "w", encoding="utf-8") as f:
            json.dump(full_payload, f, ensure_ascii=False, indent=2)

        acc_n = len(full_payload.get("accounts", {}))
        prof_n = len(full_payload.get("profiles", {}))
        p = get_profile(prof_key)
        caption = (
            f"💾 <b>বটের সম্পূর্ণ ব্যাকআপ ফাইল প্রস্তুত!</b>\n\n"
            f"👤 <b>অ্যাকাউন্ট:</b> <code>{acc_n}</code> টি | 👥 <b>প্রোফাইল:</b> <code>{prof_n}</code> টি\n"
            f"📥 <b>সোর্স:</b> <code>{len(p.get('source_ids', []))}</code> টি | 📤 <b>টার্গেট:</b> <code>{len(p.get('target_ids', []))}</code> টি\n\n"
            f"♻️ <b>কীভাবে রিস্টোর করবেন?</b>\n"
            f"• বট রিস্টার্ট হলে <code>📊 টুলস → 📥 ব্যাকআপ রিস্টোর</code> চেপে (বা <code>/restore</code> লিখে) এই <code>.json</code> ফাইলটি পাঠিয়ে দিলেই সব ফিরে আসবে!\n"
            f"⚠️ <i>গুরুত্বপূর্ণ: এই ফাইলে আপনার অ্যাকাউন্ট সেশন আছে — নিরাপদ জায়গায় রাখুন ও কারো সাথে শেয়ার করবেন না।</i>"
        )
        await bot_client.send_file(
            reply_chat_id,
            str(bkp_path),
            caption=caption,
            buttons=[
                [Button.inline("📥 এখনই রিস্টোর করুন", f"bkp_imp:{prof_key}".encode())],
                [Button.inline("📊 টুলস মেনু", f"tools:{prof_key}".encode()), Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode())],
            ],
        )
        if len(token) <= 3400:
            await bot_client.send_message(
                reply_chat_id,
                f"🔑 <b>রেন্ডার (Render) অটো-রিস্টোর টোকেন (ঐচ্ছিক):</b>\n"
                f"রেন্ডারের Environment Variables-এ <code>BACKUP_STATE</code> নামে নিচের টোকেনটি সেভ করলে বট রিস্টার্ট হলেও অটোমেটিক অ্যাকাউন্ট ও সেটিংস লগইন হয়ে থাকবে:\n\n"
                f"<code>{h(token)}</code>",
            )
    finally:
        try:
            bkp_path.unlink(missing_ok=True)
        except Exception:
            pass

async def audit_source_videos(prof_key: str, acc_id: int | None, uc: TelegramClient) -> dict:
    """Inspects each configured source chat for VideoIndex, Doc-videos, Muted MP4 (GifIndex), and filter eligibility."""
    profile = get_profile(prof_key)
    source_ids = list(profile.get("source_ids", []))
    source_titles = profile.get("source_titles", {})
    items = []
    tot_vid = 0
    tot_doc_vid = 0
    tot_muted = 0
    tot_restr = 0

    for sid in source_ids:
        title = source_titles.get(str(sid), str(sid))
        ent = await get_entity_safe(uc, sid, f"u_{acc_id}" if acc_id else "default")
        if ent is None:
            items.append({"id": sid, "title": title, "ok": False, "reason": "অ্যাক্সেস নেই"})
            continue
        title = getattr(ent, "title", None) or title
        restr = bool(getattr(ent, "noforwards", False))
        if restr:
            tot_restr += 1

        vid_n = 0
        doc_vid_n = 0
        muted_n = 0
        eligible_sample = 0
        total_sample = 0
        try:
            vp = await uc.get_messages(ent, limit=1, filter=types.InputMessagesFilterVideo)
            vid_n = getattr(vp, "total", 0) or len(vp)
        except Exception:
            pass
        try:
            dp = await uc.get_messages(ent, limit=1, filter=types.InputMessagesFilterDocument)
            doc_tot = getattr(dp, "total", 0) or len(dp)
            if doc_tot > 0:
                async for dm in uc.iter_messages(ent, limit=min(doc_tot, 60), filter=types.InputMessagesFilterDocument):
                    if is_video_message(dm):
                        doc_vid_n += 1
                if doc_tot > 60 and doc_vid_n > 0:
                    doc_vid_n = max(doc_vid_n, int(round(doc_tot * (doc_vid_n / 60))))
        except Exception:
            pass
        try:
            gp = await uc.get_messages(ent, limit=1, filter=types.InputMessagesFilterGif)
            gif_tot = getattr(gp, "total", 0) or len(gp)
            if gif_tot > 0:
                async for gm in uc.iter_messages(ent, limit=min(gif_tot, 60), filter=types.InputMessagesFilterGif):
                    if is_video_message(gm):
                        muted_n += 1
                if gif_tot > 60 and muted_n > 0:
                    muted_n = max(muted_n, int(round(gif_tot * (muted_n / 60))))
        except Exception:
            pass
        try:
            async for sm in uc.iter_messages(ent, limit=25):
                if is_video_message(sm):
                    total_sample += 1
                    if is_eligible_media(sm, profile):
                        eligible_sample += 1
        except Exception:
            pass

        tot_vid += vid_n
        tot_doc_vid += doc_vid_n
        tot_muted += muted_n
        items.append({
            "id": sid,
            "title": title,
            "ok": True,
            "restricted": restr,
            "vid_n": vid_n,
            "doc_vid_n": doc_vid_n,
            "muted_n": muted_n,
            "eligible_sample": eligible_sample,
            "total_sample": total_sample,
        })

    return {
        "checked": len(source_ids),
        "total_vid": tot_vid,
        "total_doc_vid": tot_doc_vid,
        "total_muted": tot_muted,
        "restricted_count": tot_restr,
        "items": items,
    }

async def run_source_video_audit_task(prof_key: str, acc_id: int | None, reply_chat_id: int, status_msg_id: int):
    uc = user_clients.get(acc_id) if acc_id else None
    try:
        if uc is None:
            await safe_edit_by_id(
                reply_chat_id, status_msg_id,
                "⚠️ সোর্স অডিট চালাতে আপনার টেলিগ্রাম অ্যাকাউন্ট কানেক্ট থাকতে হবে।",
                buttons=[[Button.inline("📲 অ্যাকাউন্ট কানেক্ট করুন", f"login:{prof_key}".encode())], [Button.inline("📊 টুলস মেনু", f"tools:{prof_key}".encode())]],
            )
            return
        profile = get_profile(prof_key)
        if not profile.get("source_ids"):
            await safe_edit_by_id(
                reply_chat_id, status_msg_id,
                "ℹ️ কোনো সোর্স গ্রুপ সিলেক্ট করা নেই।",
                buttons=[[Button.inline("📥 সোর্স ম্যানেজার", f"src_pg:{prof_key}:0".encode())], [Button.inline("📊 টুলস মেনু", f"tools:{prof_key}".encode())]],
            )
            return

        res = await audit_source_videos(prof_key, acc_id, uc)
        lines = [
            f"🔍 <b>সোর্স ভিডিও অডিট রিপোর্ট ({res['checked']}টি সোর্স)</b>\n",
            f"🎬 <b>গ্যালারি ভিডিও:</b> <code>{res['total_vid']}</code> | 📁 <b>ডকুমেন্ট ভিডিও:</b> ~<code>{res['total_doc_vid']}</code> | 🎞️ <b>মিউটেড MP4:</b> ~<code>{res['total_muted']}</code>",
            f"🔒 <b>প্রোটেক্টেড সোর্স:</b> <code>{res['restricted_count']}</code> টি\n",
        ]
        for idx, it in enumerate(res["items"][:12], 1):
            if not it["ok"]:
                lines.append(f"{idx}. ⚠️ <b>{h(it['title'])}</b> — {h(it['reason'])}")
                continue
            mode_tag = "🔒 প্রোটেক্টেড" if it["restricted"] else "⚡ ডিরেক্ট"
            flt_note = f" | স্যাম্পল পাস: {it['eligible_sample']}/{it['total_sample']}" if it["total_sample"] else ""
            lines.append(
                f"{idx}. <b>{h(it['title'])}</b> [{mode_tag}]\n"
                f"   ↳ 🎬 {it['vid_n']} | 📁 ~{it['doc_vid_n']} | 🎞️ ~{it['muted_n']}{h(flt_note)}"
            )
        if len(res["items"]) > 12:
            lines.append(f"\n<i>...এবং আরও {len(res['items']) - 12}টি সোর্স রয়েছে।</i>")

        await safe_edit_by_id(
            reply_chat_id,
            status_msg_id,
            "\n".join(lines),
            buttons=[
                [Button.inline("🚀 এখনই সব সিঙ্ক করুন", f"sync:{prof_key}:0".encode())],
                [Button.inline("🎛️ ফিল্টার", f"flt:{prof_key}".encode()), Button.inline("📊 টুলস মেনু", f"tools:{prof_key}".encode())],
                [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
            ],
        )
    finally:
        active_bulk_tools.pop(prof_key, None)

# ==================== ACTIVE KEYWORD SEARCH & FORWARDER ====================

def get_active_kw_search(prof_key: str) -> dict:
    prof_key = str(prof_key)
    if prof_key not in active_kw_searches:
        active_kw_searches[prof_key] = {"running": False, "should_stop": False, "task": None}
    return active_kw_searches[prof_key]

def trigger_kw_search_stop(prof_key: str) -> bool:
    st = get_active_kw_search(prof_key)
    if not st.get("running"):
        return False
    st["should_stop"] = True
    t = st.get("task")
    if t and not t.done():
        t.cancel()
    return True

def build_kw_menu_text_and_buttons(prof_key: str) -> tuple[str, list]:
    p = get_profile(prof_key)
    req_on = bool(p.get("require_keywords_enabled", False))
    kws = p.get("required_keywords") or []
    st_badge = "🟢 সক্রিয় (অ্যাক্টিভ)" if req_on else "⚪ বন্ধ (নিষ্ক্রিয়)"
    kw_list_txt = ", ".join(str(k) for k in kws) if kws else "কোনো কীওয়ার্ড সেট করা নেই"

    text = (
        f"🎯 <b>অ্যাক্টিভ কীওয়ার্ড সার্চ ও অটো-ফরোয়ার্ড</b>\n\n"
        f"👤 <b>অ্যাকাউন্ট:</b> {get_account_badge(p)}\n"
        f"🔘 <b>স্ট্যাটাস:</b> {st_badge}\n"
        f"🔑 <b>সেট করা কীওয়ার্ড:</b> <code>{h(kw_list_txt)}</code>\n\n"
        f"💡 <b>কীভাবে কাজ করে:</b>\n"
        f"১. প্রথমে <b>অ্যাক্টিভ করুন</b> বাটনে চাপ দিয়ে চালু করুন।\n"
        f"২. তারপর আপনার পছন্দের <b>কীওয়ার্ড</b> লিখে পাঠান (একাধিক চাইলে কমা দিন)।\n"
        f"৩. বট অটোমেটিক আপনার সব গ্রুপে খুঁজবে ওই কীওয়ার্ডটি <b>কোন কোন গ্রুপে</b> আছে, সেখানকার ভিডিওগুলো <b>টার্গেট গ্রুপে ফরোয়ার্ড</b> করবে এবং প্রতিটি গ্রুপের <b>নাম ও অ্যাড্রেস</b> লিস্ট আকারে দেবে!"
    )

    btns = [
        [Button.inline("🔴 কীওয়ার্ড ফিল্টার বন্ধ করুন" if req_on else "🟢 প্রথমে অ্যাক্টিভ করুন (চালু)", f"kw_tog:{prof_key}".encode())],
        [Button.inline("✍️ কীওয়ার্ড লিখুন / বদলান", f"kw_set:{prof_key}".encode())],
    ]
    if kws:
        btns.append([Button.inline("🚀 এখনই সব গ্রুপে খুঁজুন ও ফরোয়ার্ড করুন", f"kw_scan:{prof_key}".encode())])
        btns.append([Button.inline("🗑️ কীওয়ার্ড মুছে ফেলুন", f"kw_clr:{prof_key}".encode())])
    btns.append([
        Button.inline("🎛️ ফিল্টার মেনু", f"flt:{prof_key}".encode()),
        Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode()),
    ])
    return text, btns

async def search_and_forward_by_keywords(
    prof_key: str,
    acc_id: int | None,
    uc: TelegramClient,
    keywords: list[str],
    progress_cb=None,
    should_stop_fn=None,
) -> dict:
    """Scans all joined non-target chats for keywords, forwards matching videos, and records each group's name & address."""
    profile = get_profile(prof_key)
    kws = [str(k).strip() for k in keywords if str(k).strip()]
    if not kws:
        return {"scanned": 0, "matched_groups": [], "total_found": 0, "total_forwarded": 0, "no_targets": False}

    tgt_ids = list(profile.get("target_ids", []))
    tgt_canons = {to_canonical_id(t) for t in tgt_ids}
    no_targets = (len(tgt_ids) == 0)

    items, _ = await scan_account_dialogs(acc_id, force_refresh=False)
    candidates = list(items)
    seen_c = {to_canonical_id(it.get("id")) for it in candidates if it.get("id")}
    for sid in list(profile.get("source_ids", [])):
        if sid and to_canonical_id(sid) not in seen_c:
            seen_c.add(to_canonical_id(sid))
            candidates.append({"id": sid, "title": profile.get("source_titles", {}).get(str(sid), str(sid)), "source": "source"})

    # Keep temporary filter dict without gating by require_keywords_enabled during explicit per-chat query
    eval_profile = dict(profile)
    eval_profile["require_keywords_enabled"] = False
    dup_on = profile.get("duplicate_protection", True)
    seen_set = set(profile.get("seen_fingerprints", [])) if dup_on else set()

    scanned = 0
    total_found = 0
    total_forwarded = 0
    matched_groups: list[dict] = []

    for item in candidates:
        if should_stop_fn and should_stop_fn():
            break
        cid = item.get("id")
        if not cid:
            continue
        canon = to_canonical_id(cid)
        if canon in tgt_canons:
            continue

        ent = await get_entity_safe(uc, cid, f"u_{acc_id}")
        if ent is None or isinstance(ent, types.User) or is_banned_entity(ent):
            continue

        scanned += 1
        pid = normalize_peer_id(ent, fallback_id=cid)
        title = getattr(ent, "title", None) or item.get("title") or str(pid)
        addr = format_chat_address(ent, pid, profile=profile)
        is_restricted = bool(getattr(ent, "noforwards", False)) or (canon in restricted_source_chats)

        msg_by_id: dict[int, object] = {}
        matched_kws_here: list[str] = []

        # 1. Check if group title itself matches any keyword -> inspect recent videos
        title_hit = message_matches_any_keyword(None, kws, extra_text=title)
        if title_hit:
            matched_kws_here.append(title_hit)
            try:
                async for gm in uc.iter_messages(ent, limit=40):
                    if should_stop_fn and should_stop_fn():
                        break
                    if gm and is_eligible_media(gm, eval_profile):
                        msg_by_id[gm.id] = gm
            except FloodWaitError as fl:
                record_account_rate_limit(acc_id, "kw_search", fl.seconds, "কীওয়ার্ড সার্চ", "সার্চ রেট লিমিট", detail=title)
                break
            except Exception:
                pass

        # 2. Search messages server-side for each keyword
        for kw in kws:
            if should_stop_fn and should_stop_fn():
                break
            try:
                async for km in uc.iter_messages(ent, search=kw, limit=60):
                    if should_stop_fn and should_stop_fn():
                        break
                    if not km:
                        continue
                    if is_eligible_media(km, eval_profile):
                        msg_by_id[km.id] = km
                        if kw not in matched_kws_here:
                            matched_kws_here.append(kw)
                    elif title_hit and is_video_message(km):
                        # Fallback if caption-only search returned nearby post
                        pass
            except FloodWaitError as fl:
                record_account_rate_limit(acc_id, "kw_search", fl.seconds, "কীওয়ার্ড সার্চ", "সার্চ রেট লিমিট", detail=title)
                break
            except Exception:
                pass

        found_msgs = sorted(msg_by_id.values(), key=lambda x: getattr(x, "id", 0))
        if not found_msgs and not title_hit:
            if progress_cb and scanned % 5 == 0:
                await progress_cb(scanned, len(matched_groups), total_forwarded)
            continue

        total_found += len(found_msgs)
        fwd_here = 0

        if found_msgs and not no_targets:
            # Deduplicate against seen_fingerprints
            to_send = []
            for m in found_msgs:
                fp = get_media_fingerprint(m)
                if dup_on and fp:
                    if fp in seen_set:
                        continue
                    seen_set.add(fp)
                to_send.append(m)

            if to_send:
                if not is_restricted:
                    for idx_b in range(0, len(to_send), BULK_BATCH_SIZE):
                        if should_stop_fn and should_stop_fn():
                            break
                        chunk = to_send[idx_b : idx_b + BULK_BATCH_SIZE]
                        ok_n, rej = await _batch_forward_unrestricted(
                            uc, ent, pid, canon, title, chunk, profile, prof_key, tgt_ids,
                            should_stop_fn=should_stop_fn,
                        )
                        fwd_here += ok_n
                        for rm in rej:
                            if should_stop_fn and should_stop_fn():
                                break
                            res_r = await distribute_video(uc, rm, pid, title, prof_key, send_notification=False, defer_save=True)
                            if res_r:
                                fwd_here += 1
                else:
                    for rm in to_send:
                        if should_stop_fn and should_stop_fn():
                            break
                        res_r = await distribute_video(uc, rm, pid, title, prof_key, send_notification=False, defer_save=True)
                        if res_r:
                            fwd_here += 1

        total_forwarded += fwd_here
        matched_groups.append({
            "id": pid,
            "canon": canon,
            "title": title,
            "address": addr,
            "matched_videos": len(found_msgs),
            "forwarded": fwd_here,
            "matched_kws": matched_kws_here or [kws[0]],
        })
        if progress_cb:
            await progress_cb(scanned, len(matched_groups), total_forwarded)
        await asyncio.sleep(0.15)

    if total_forwarded > 0:
        save_state()
    last_kw_matched_groups[prof_key] = matched_groups
    return {
        "scanned": scanned,
        "matched_groups": matched_groups,
        "total_found": total_found,
        "total_forwarded": total_forwarded,
        "no_targets": no_targets,
    }

async def run_keyword_search_and_forward_task(
    prof_key: str, acc_id: int | None, keywords: list[str], reply_chat_id: int, status_msg_id: int
):
    kw_st = get_active_kw_search(prof_key)
    kw_st["running"] = True
    kw_st["should_stop"] = False
    kw_st["task"] = asyncio.current_task()
    uc = user_clients.get(acc_id) if acc_id else None
    kw_disp = ", ".join(keywords)
    try:
        if uc is None:
            await safe_edit_by_id(
                reply_chat_id, status_msg_id,
                "⚠️ সব গ্রুপে কীওয়ার্ড খুঁজে ফরোয়ার্ড করতে আপনার টেলিগ্রাম অ্যাকাউন্ট কানেক্ট থাকতে হবে।",
                buttons=[[Button.inline("📲 অ্যাকাউন্ট কানেক্ট করুন", f"login:{prof_key}".encode())], [Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
            )
            return

        last_upd = 0.0
        async def _prog(sc, grp_n, fwd_n):
            nonlocal last_upd
            if time.monotonic() - last_upd < 3.0:
                return
            last_upd = time.monotonic()
            try:
                await safe_edit_by_id(
                    reply_chat_id, status_msg_id,
                    f"🎯 <b>কীওয়ার্ড সার্চ ও ফরোয়ার্ড চলছে...</b>\n\n"
                    f"🔑 <b>কীওয়ার্ড:</b> <code>{h(kw_disp)}</code>\n"
                    f"🔎 <b>গ্রুপ স্ক্যান:</b> <code>{sc}</code> টি | 📂 <b>ম্যাচ গ্রুপ:</b> <code>{grp_n}</code> টি\n"
                    f"🎬 <b>ফরোয়ার্ড হয়েছে:</b> <code>{fwd_n}</code> টি",
                    buttons=[[Button.inline("🛑 থামান", f"kw_stp:{prof_key}".encode())]],
                )
            except Exception:
                pass

        res = await search_and_forward_by_keywords(
            prof_key, acc_id, uc, keywords, progress_cb=_prog, should_stop_fn=lambda: bool(kw_st["should_stop"])
        )
        m_groups = res["matched_groups"]
        hdr = (
            f"🛑 <b>কীওয়ার্ড সার্চ বন্ধ করা হয়েছে (আংশিক রিপোর্ট)</b>\n\n"
            if kw_st["should_stop"]
            else f"✅ <b>কীওয়ার্ড সার্চ ও ফরোয়ার্ড সম্পন্ন!</b>\n\n"
        )
        summary = (
            f"{hdr}"
            f"🔑 <b>কীওয়ার্ড:</b> <code>{h(kw_disp)}</code>\n"
            f"🔎 <b>মোট গ্রুপ চেক:</b> <code>{res['scanned']}</code> টি\n"
            f"📂 <b>কীওয়ার্ড পাওয়া গ্রুপ:</b> <code>{len(m_groups)}</code> টি\n"
            f"🎥 <b>ম্যাচিং ভিডিও:</b> <code>{res['total_found']}</code> টি | 🚀 <b>ফরোয়ার্ড:</b> <code>{res['total_forwarded']}</code> টি"
        )
        if res["no_targets"] and m_groups:
            summary += "\n⚠️ <i>টার্গেট গ্রুপ সিলেক্ট না থাকায় ফরোয়ার্ড হয়নি — নিচে ম্যাচ হওয়া গ্রুপের নাম ও অ্যাড্রেস দেওয়া হলো।</i>"

        nav_btns = []
        if m_groups:
            nav_btns.append([Button.inline(f"📥 ম্যাচ হওয়া {len(m_groups)}টি গ্রুপ সোর্সে যুক্ত করুন", f"kw_add_src:{prof_key}".encode())])
        nav_btns.append([
            Button.inline("🚀 আবার খুঁজুন", f"kw_scan:{prof_key}".encode()),
            Button.inline("🎯 কীওয়ার্ড মেনু", f"kw_menu:{prof_key}".encode()),
        ])
        nav_btns.append([Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())])

        await safe_edit_by_id(reply_chat_id, status_msg_id, summary, buttons=nav_btns)

        if not m_groups:
            return

        entry_blocks = []
        for idx, g in enumerate(m_groups, 1):
            kw_tag = ", ".join(g.get("matched_kws", []))
            entry_blocks.append(
                f"{idx}. 📂 <b>{h(g['title'])}</b>\n"
                f"   🔗 <b>অ্যাড্রেস:</b> <code>{h(g['address'])}</code>\n"
                f"   🎬 ভিডিও: <code>{g['matched_videos']}</code> টি | ✅ ফরোয়ার্ড: <code>{g['forwarded']}</code> টি | 🔑 <i>{h(kw_tag)}</i>"
            )

        cur_chunk = "📋 <b>ম্যাচ হওয়া গ্রুপগুলোর নাম ও অ্যাড্রেস তালিকা:</b>\n\n"
        chunks = []
        for blk in entry_blocks:
            if len(cur_chunk) + len(blk) + 2 > 3750:
                chunks.append(cur_chunk)
                cur_chunk = ""
            cur_chunk += blk + "\n\n"
        if cur_chunk.strip():
            chunks.append(cur_chunk)

        for ci, ch in enumerate(chunks):
            ch_btns = nav_btns if ci == len(chunks) - 1 else None
            await bot_client.send_message(reply_chat_id, ch, buttons=ch_btns, link_preview=False)
    except asyncio.CancelledError:
        pass
    finally:
        kw_st["running"] = False
        kw_st["task"] = None

def get_active_group_creator(prof_key: str) -> dict:
    prof_key = str(prof_key)
    if prof_key not in active_group_creators:
        active_group_creators[prof_key] = {
            "running": False,
            "should_stop": False,
            "task": None,
            "created": 0,
            "start_num": 0,
            "end_num": 0,
        }
    return active_group_creators[prof_key]

def build_batch_group_creator_menu(prof_key: str) -> tuple[str, list]:
    prof = get_profile(prof_key)
    seq = max(0, _safe_int(prof.get("batch_group_seq", 0), 0) or 0)
    prefix = str(prof.get("batch_group_prefix", "Group") or "Group").strip()[:40] or "Group"
    next_start = seq + 1
    next_end = seq + BATCH_GROUP_COUNT

    text = (
        "🏗️ <b>১ ক্লিকে ২০টি করে অটো গ্রুপ তৈরি</b>\n\n"
        f"👤 <b>অ্যাকাউন্ট:</b> {get_account_badge(prof)}\n"
        f"🔢 <b>এখন পর্যন্ত তৈরি নম্বর:</b> <code>{seq}</code> টি\n"
        f"⏭️ <b>পরবর্তী ক্লিকে তৈরি হবে:</b> <code>{next_start}</code> থেকে <code>{next_end}</code> ({BATCH_GROUP_COUNT}টি)\n"
        f"🏷️ <b>গ্রুপের নাম প্রিফিক্স:</b> <code>{h(prefix)}</code> "
        f"(যেমন: <code>{h(prefix)} {next_start}</code> … <code>{h(prefix)} {next_end}</code>)\n\n"
        "💡 <i>প্রতি ক্লিকে ২০টি করে নতুন টেলিগ্রাম সুপারগ্রুপ তৈরি হবে "
        "(১ম ক্লিক: ১–২০, ২য় ক্লিক: ২১–৪০, ৩য় ক্লিক: ৪১–৬০…)।</i>"
    )
    btns = [
        [Button.inline(f"➕ ১ ক্লিকে ২০টি তৈরি করুন ({next_start}–{next_end})", f"mkgrp_go:{prof_key}".encode())],
        [
            Button.inline(f"🏷️ নাম প্রিফিক্স ({prefix[:12]})", f"mkgrp_pre:{prof_key}".encode()),
            Button.inline("♻️ ১ থেকে রিসেট করুন", f"mkgrp_rst:{prof_key}".encode()),
        ],
        [
            Button.inline("🩺 গ্রুপ খোলার সমস্যা চেক", f"rl_grp:{prof_key}".encode()),
            Button.inline("📊 টুলস মেনু", f"tools:{prof_key}".encode()),
        ],
        [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
    ]
    return text, btns

async def create_batch_groups_for_profile(
    prof_key: str,
    acc_id: int | None,
    uc,
    count: int = BATCH_GROUP_COUNT,
    delay_sec: float | None = None,
    progress_cb=None,
    should_stop_fn=None,
) -> dict:
    """Creates `count` Telegram supergroups sequentially, persisting sequence progress cleanly."""
    if delay_sec is None:
        delay_sec = BATCH_GROUP_DELAY_SEC
    prof = get_profile(prof_key)
    count = max(1, int(count or BATCH_GROUP_COUNT))
    start_seq = max(0, _safe_int(prof.get("batch_group_seq", 0), 0) or 0)
    prefix = str(prof.get("batch_group_prefix", "Group") or "Group").strip()[:40] or "Group"
    start_num = start_seq + 1
    intended_end = start_seq + count

    if uc is None:
        return {
            "ok": False,
            "error": "গ্রুপ তৈরি করতে আপনার টেলিগ্রাম অ্যাকাউন্ট কানেক্ট থাকতে হবে।",
            "start_num": start_num,
            "intended_end": intended_end,
            "actual_end": start_seq,
            "created_count": 0,
            "created": [],
            "stopped_reason": "",
            "flood_seconds": 0,
            "next_start": start_num,
            "next_end": start_seq + count,
        }

    created_items: list[dict] = []
    stopped_reason = ""
    flood_seconds = 0

    for offset in range(count):
        if should_stop_fn and should_stop_fn():
            stopped_reason = "ইউজারের নির্দেশে থামানো হয়েছে"
            break

        seq_num = start_num + offset
        title = f"{prefix} {seq_num}"[:128]
        done_this = False

        for attempt in range(2):
            try:
                res = await uc(functions.channels.CreateChannelRequest(
                    title=title,
                    about="",
                    megagroup=True,
                ))
                chats = getattr(res, "chats", None) or []
                pid = normalize_peer_id(chats[0]) if chats else 0
                prof["batch_group_seq"] = seq_num
                save_state()
                created_items.append({"seq": seq_num, "id": pid, "title": title})
                if acc_id is not None:
                    clear_account_health_issue(acc_id, "group_create_flood")
                    cache_entry = dialog_caches.get(acc_id)
                    if pid and isinstance(cache_entry, dict) and isinstance(cache_entry.get("list"), list):
                        dlist = cache_entry["list"]
                        canon_pid = to_canonical_id(pid)
                        if not any(isinstance(d, dict) and to_canonical_id(d.get("id", 0)) == canon_pid for d in dlist):
                            dlist.insert(0, {
                                "id": int(pid),
                                "title": title,
                                "type": "group",
                                "source": "userbot",
                            })
                done_this = True
                break
            except FloodWaitError as fl:
                wait_s = max(1, int(getattr(fl, "seconds", 30) or 30))
                if acc_id is not None:
                    record_account_rate_limit(
                        acc_id,
                        "group_create",
                        wait_s,
                        "১-ক্লিকে অটো গ্রুপ তৈরি (CreateChannel)",
                        "একটানা একাধিক গ্রুপ তৈরি করায় টেলিগ্রাম সাময়িক বিরতি দিয়েছে",
                        detail=title,
                    )
                    record_account_health_issue(
                        acc_id,
                        "group_create_flood",
                        "গ্রুপ খোলায় টেলিগ্রাম কুলডাউন",
                        f"{format_duration_bn(wait_s)} অপেক্ষার পর আবার গ্রুপ তৈরি করা যাবে।",
                        severity="warning" if wait_s <= 45 else "critical",
                    )
                if attempt == 0 and wait_s <= 45 and not (should_stop_fn and should_stop_fn()):
                    if progress_cb:
                        await progress_cb(len(created_items), count, start_num, intended_end, title, wait_s)
                    rem = float(wait_s + 1)
                    while rem > 0:
                        if should_stop_fn and should_stop_fn():
                            break
                        step = min(1.0, rem)
                        await asyncio.sleep(step)
                        rem -= step
                    if should_stop_fn and should_stop_fn():
                        stopped_reason = "ইউজারের নির্দেশে থামানো হয়েছে"
                        break
                    continue
                flood_seconds = wait_s
                stopped_reason = f"টেলিগ্রাম রেট-লিমিট ({format_duration_bn(wait_s)} বিরতি)"
                break
            except tl_errors.ChannelsTooMuchError as ctm:
                if acc_id is not None:
                    classify_and_record_account_error(acc_id, ctm, detail=title)
                stopped_reason = "অ্যাকাউন্টের সর্বোচ্চ গ্রুপ/চ্যানেল সীমা পূর্ণ হয়েছে"
                break
            except Exception as err:
                if acc_id is not None:
                    classify_and_record_account_error(acc_id, err, detail=title)
                stopped_reason = f"{type(err).__name__}: {str(err)[:120]}"
                break

        if progress_cb and (done_this or stopped_reason):
            await progress_cb(len(created_items), count, start_num, intended_end, title, 0)

        if stopped_reason or not done_this:
            break

        if offset + 1 < count and delay_sec > 0:
            rem_d = float(delay_sec)
            while rem_d > 0:
                if should_stop_fn and should_stop_fn():
                    stopped_reason = "ইউজারের নির্দেশে থামানো হয়েছে"
                    break
                step = min(0.5, rem_d)
                await asyncio.sleep(step)
                rem_d -= step
            if stopped_reason:
                break

    actual_end = max(start_seq, _safe_int(prof.get("batch_group_seq", start_seq), start_seq) or start_seq)
    return {
        "ok": True,
        "start_num": start_num,
        "intended_end": intended_end,
        "actual_end": actual_end,
        "created_count": len(created_items),
        "created": created_items,
        "stopped_reason": stopped_reason,
        "flood_seconds": flood_seconds,
        "next_start": actual_end + 1,
        "next_end": actual_end + count,
    }

async def run_batch_group_create_task(prof_key: str, acc_id: int | None, reply_chat_id: int, status_msg_id: int):
    st = get_active_group_creator(prof_key)
    st["running"] = True
    st["should_stop"] = False
    st["created"] = 0
    st["task"] = asyncio.current_task()

    uc = user_clients.get(acc_id) if acc_id else None
    last_edit = 0.0

    async def _prog(done_cnt, total_cnt, s_num, e_num, cur_title, wait_sec):
        nonlocal last_edit
        st["created"] = done_cnt
        now_m = time.monotonic()
        if not wait_sec and done_cnt < total_cnt and (now_m - last_edit < 2.2) and (done_cnt % 4 != 0):
            return
        last_edit = now_m
        wait_line = (
            f"\n⏳ <i>টেলিগ্রাম সাময়িক বিরতি ({wait_sec} সে.) চলছে — শেষ হলেই বাকিগুলো তৈরি হবে...</i>"
            if wait_sec
            else ""
        )
        await safe_edit_by_id(
            reply_chat_id,
            status_msg_id,
            f"🏗️ <b>অটো গ্রুপ তৈরি চলছে ({s_num}–{e_num})...</b>\n\n"
            f"✅ <b>তৈরি হয়েছে:</b> <code>{done_cnt}/{total_cnt}</code> টি\n"
            f"📌 <b>সর্বশেষ:</b> <code>{h(cur_title)}</code>"
            f"{wait_line}",
            buttons=[[Button.inline("🛑 থামান (Stop)", f"mkgrp_stp:{prof_key}".encode())]],
        )

    try:
        if uc is None:
            await safe_edit_by_id(
                reply_chat_id,
                status_msg_id,
                "⚠️ গ্রুপ তৈরি করতে হলে আপনার টেলিগ্রাম অ্যাকাউন্ট কানেক্ট থাকতে হবে।",
                buttons=[
                    [Button.inline("📲 অ্যাকাউন্ট কানেক্ট করুন", f"login:{prof_key}".encode())],
                    [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
                ],
                fallback_send=True,
            )
            return

        prof = get_profile(prof_key)
        cur_seq = max(0, _safe_int(prof.get("batch_group_seq", 0), 0) or 0)
        st["start_num"] = cur_seq + 1
        st["end_num"] = cur_seq + BATCH_GROUP_COUNT

        res = await create_batch_groups_for_profile(
            prof_key,
            acc_id,
            uc,
            count=BATCH_GROUP_COUNT,
            progress_cb=_prog,
            should_stop_fn=lambda: bool(st.get("should_stop")),
        )
        nxt_s, nxt_e = res["next_start"], res["next_end"]
        c_list = res.get("created") or []
        preview = "\n".join(f"• ✅ <b>{h(item['title'])}</b>" for item in c_list[:20])

        if res.get("stopped_reason"):
            hdr = "⚠️ <b>গ্রুপ তৈরি আংশিক সম্পন্ন হয়েছে</b>" if c_list else "❌ <b>গ্রুপ তৈরি করা যায়নি</b>"
            range_txt = f"<code>{res['start_num']}</code> থেকে <code>{res['actual_end']}</code> পর্যন্ত ({len(c_list)}টি)" if c_list else "০টি"
            body = (
                f"{hdr}\n\n"
                f"✅ <b>তৈরি:</b> {range_txt}\n"
                f"📌 <b>কারণ:</b> <code>{h(res['stopped_reason'])}</code>\n"
                f"⏭️ <b>পরবর্তী ধাপ:</b> <code>{nxt_s}</code> থেকে <code>{nxt_e}</code>"
                + (f"\n\n{preview}" if preview else "")
            )
        else:
            body = (
                f"✅ <b>সফলভাবে {len(c_list)}টি গ্রুপ তৈরি সম্পন্ন!</b>\n\n"
                f"🔢 <b>তৈরিকৃত ধাপ:</b> <code>{res['start_num']}</code> থেকে <code>{res['actual_end']}</code>\n"
                f"📊 <b>মোট তৈরি নম্বর:</b> <code>{res['actual_end']}</code> টি\n"
                f"⏭️ <b>পরবর্তী ক্লিকে হবে:</b> <code>{nxt_s}</code> থেকে <code>{nxt_e}</code>\n\n"
                f"{preview}"
            )

        btns = [
            [Button.inline(f"➕ পরবর্তী ২০টি তৈরি করুন ({nxt_s}–{nxt_e})", f"mkgrp_go:{prof_key}".encode())],
        ]
        if res.get("stopped_reason"):
            btns.append([
                Button.inline("⏳ রেট-লিমিট ও কারণ দেখুন", f"rl:{prof_key}".encode()),
                Button.inline("🩺 গ্রুপ খোলার সমস্যা চেক", f"rl_grp:{prof_key}".encode()),
            ])
        btns.append([
            Button.inline("📥 সোর্স তালিকায় দেখুন", f"src_pg:{prof_key}:0".encode()),
            Button.inline("⚙️ নাম/রিসেট সেটআপ", f"mkgrp_menu:{prof_key}".encode()),
        ])
        btns.append([Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())])
        await safe_edit_by_id(reply_chat_id, status_msg_id, body, buttons=btns, fallback_send=True)
    except asyncio.CancelledError:
        prof = get_profile(prof_key)
        cur_seq = max(0, _safe_int(prof.get("batch_group_seq", 0), 0) or 0)
        nxt_s, nxt_e = cur_seq + 1, cur_seq + BATCH_GROUP_COUNT
        await safe_edit_by_id(
            reply_chat_id,
            status_msg_id,
            f"🛑 <b>গ্রুপ তৈরি থামানো হয়েছে।</b>\n\n"
            f"🔢 বর্তমান সংরক্ষিত নম্বর: <code>{cur_seq}</code>\n"
            f"⏭️ পরবর্তী ক্লিকে তৈরি হবে: <code>{nxt_s}</code> থেকে <code>{nxt_e}</code>",
            buttons=[
                [Button.inline(f"➕ পরবর্তী ২০টি তৈরি করুন ({nxt_s}–{nxt_e})", f"mkgrp_go:{prof_key}".encode())],
                [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
            ],
            fallback_send=True,
        )
    finally:
        st["running"] = False
        st["task"] = None

def get_active_group_clone(prof_key: str) -> dict:
    prof_key = str(prof_key)
    if prof_key not in active_group_clones:
        active_group_clones[prof_key] = {
            "running": False,
            "should_stop": False,
            "task": None,
            "joined": 0,
            "checked": 0,
        }
    return active_group_clones[prof_key]

def _extract_invite_hash_from_url(lnk: str) -> str | None:
    if not lnk:
        return None
    links, _ = _scan_links_in_blobs([lnk])
    for ck, _ in links:
        if ck.startswith("inv:"):
            return ck.split(":", 1)[1]
    return None

async def _resolve_join_link_or_username(src_client: TelegramClient, ent) -> tuple[str | None, str | None]:
    """Extracts a joinable public @username or invite hash from an entity on the source account."""
    if ent is None or isinstance(ent, types.User):
        return None, None
    uname = getattr(ent, "username", None)
    if not uname:
        for uobj in getattr(ent, "usernames", None) or []:
            if getattr(uobj, "active", True) and getattr(uobj, "username", None):
                uname = uobj.username
                break
    if uname:
        return "username", str(uname).lstrip("@")

    # Try full chat exported invite (for admins/owners or chats exposing invite link)
    try:
        full_obj = None
        if isinstance(ent, types.Channel):
            full_obj = await src_client(functions.channels.GetFullChannelRequest(ent))
        elif isinstance(ent, types.Chat):
            full_obj = await src_client(functions.messages.GetFullChatRequest(ent.id))
        exp = getattr(getattr(full_obj, "full_chat", None), "exported_invite", None)
        h_code = _extract_invite_hash_from_url(getattr(exp, "link", None) or "")
        if h_code:
            return "invite", h_code
    except Exception:
        pass

    # If user is creator or has invite_users admin permission, try exporting invite link
    is_admin_inv = bool(getattr(ent, "creator", False))
    ar = getattr(ent, "admin_rights", None)
    if ar and getattr(ar, "invite_users", False):
        is_admin_inv = True
    if is_admin_inv:
        try:
            exp_new = await src_client(functions.messages.ExportChatInviteRequest(ent))
            h_code = _extract_invite_hash_from_url(getattr(exp_new, "link", None) or "")
            if h_code:
                return "invite", h_code
        except Exception:
            pass

    return None, None

async def _join_single_target_chat(
    tgt_client: TelegramClient,
    tgt_acc_id: int,
    kind: str,
    val: str,
    label: str,
    auto_mute: bool = True,
) -> tuple[str, object]:
    for attempt in range(2):
        try:
            if kind == "username":
                res = await tgt_client(functions.channels.JoinChannelRequest(val))
            else:
                res = await tgt_client(functions.messages.ImportChatInviteRequest(val))
            joined_ent = None
            chats_l = getattr(res, "chats", None) or []
            if chats_l:
                joined_ent = chats_l[0]
            if auto_mute and joined_ent is not None:
                await mute_single_chat(tgt_client, joined_ent, mute=True)
            return "joined", joined_ent
        except UserAlreadyParticipantError:
            return "already", label
        except tl_errors.InviteRequestSentError:
            return "pending_approval", label
        except tl_errors.ChannelsTooMuchError as ctm:
            record_account_rate_limit(
                tgt_acc_id, "too_many_channels", 0, "সর্বোচ্চ চ্যানেল জয়েন সীমা",
                "টার্গেট অ্যাকাউন্টের সর্বোচ্চ চ্যানেল জয়েন সীমা পূর্ণ হয়ে গেছে", detail=label, sticky=True,
            )
            classify_and_record_account_error(tgt_acc_id, ctm, detail=label)
            return "too_many_channels", label
        except FloodWaitError as fl:
            bkt = "join_channel" if kind == "username" else "import_invite"
            record_account_rate_limit(
                tgt_acc_id, bkt, fl.seconds, "গ্রুপ ক্লোন জয়েন",
                "অন্য অ্যাকাউন্ট থেকে একসাথে বেশি গ্রুপ জয়েন করায় টেলিগ্রাম সাময়িক বিরতি দিয়েছে", detail=label,
            )
            if fl.seconds <= 60 and attempt == 0:
                await asyncio.sleep(fl.seconds + 2)
                continue
            return "flood", fl.seconds
        except (
            ChannelPrivateError,
            tl_errors.InviteHashExpiredError,
            tl_errors.InviteHashInvalidError,
            tl_errors.UsernameInvalidError,
            tl_errors.UsernameNotOccupiedError,
            tl_errors.UserBannedInChannelError,
            ValueError,
        ) as exc:
            return "failed", type(exc).__name__
        except Exception as exc:
            classify_and_record_account_error(tgt_acc_id, exc, detail=label)
            return "failed", type(exc).__name__
    return "failed", "retry_exhausted"

async def clone_account_groups_to_target(
    prof_key: str,
    src_acc_id: int,
    tgt_acc_id: int,
    progress_cb=None,
    should_stop_fn=None,
) -> dict:
    """Clones/auto-joins all accessible joined groups/channels from src_acc_id onto tgt_acc_id."""
    prof = get_profile(prof_key)
    src_client = user_clients.get(src_acc_id)
    tgt_client = user_clients.get(tgt_acc_id)
    if src_client is None or tgt_client is None:
        return {"ok": False, "error": "সোর্স ও টার্গেট দুটি অ্যাকাউন্টই কানেক্ট থাকতে হবে।"}
    if src_acc_id == tgt_acc_id:
        return {"ok": False, "error": "সোর্স ও টার্গেট একই অ্যাকাউন্ট হতে পারবে না।"}

    src_items, _ = await scan_account_dialogs(src_acc_id, force_refresh=True)
    tgt_items, _ = await scan_account_dialogs(tgt_acc_id, force_refresh=True)

    src_chats = [it for it in src_items if it.get("source") != "bot"] or list(src_items)
    tgt_canons = {to_canonical_id(it["id"]) for it in tgt_items if it.get("id") and it.get("source") != "bot"}

    auto_mute = prof.get("auto_mute_joined", True)
    joined_titles: list[str] = []
    private_titles: list[str] = []
    pending_titles: list[str] = []
    already_count = 0
    failed_count = 0
    checked_count = 0
    stopped_reason = ""
    actual_joins_since_rest = 0

    for idx, item in enumerate(src_chats, 1):
        if should_stop_fn and should_stop_fn():
            stopped_reason = "ইউজারের নির্দেশে থামানো হয়েছে"
            break
        cid = item.get("id")
        if not cid:
            continue
        title = item.get("title", str(cid))
        checked_count = idx

        if to_canonical_id(cid) in tgt_canons:
            already_count += 1
            if progress_cb and idx % 10 == 0:
                await progress_cb(checked_count, len(src_chats), len(joined_titles), already_count)
            continue

        ent = await get_entity_safe(src_client, cid, f"u_{src_acc_id}")
        kind, val = await _resolve_join_link_or_username(src_client, ent)
        if not kind or not val:
            private_titles.append(title)
            if progress_cb and idx % 5 == 0:
                await progress_cb(checked_count, len(src_chats), len(joined_titles), already_count)
            continue

        status, extra = await _join_single_target_chat(
            tgt_client, tgt_acc_id, kind, val, title, auto_mute=auto_mute
        )
        if status == "joined":
            joined_titles.append(title)
            tgt_canons.add(to_canonical_id(cid))
            actual_joins_since_rest += 1
        elif status == "already":
            already_count += 1
            tgt_canons.add(to_canonical_id(cid))
        elif status == "pending_approval":
            pending_titles.append(title)
        elif status == "too_many_channels":
            stopped_reason = "টার্গেট অ্যাকাউন্টে সর্বোচ্চ চ্যানেল জয়েন সীমা পূর্ণ"
            break
        elif status == "flood":
            stopped_reason = f"টেলিগ্রাম জয়েন রেট-লিমিট ({format_duration_bn(int(extra or 0))})"
            break
        else:
            failed_count += 1

        if progress_cb:
            await progress_cb(checked_count, len(src_chats), len(joined_titles), already_count)

        if status == "joined":
            if actual_joins_since_rest >= 15:
                actual_joins_since_rest = 0
                await asyncio.sleep(6.0)
            else:
                await asyncio.sleep(2.2)

    if joined_titles:
        try:
            await scan_account_dialogs(tgt_acc_id, force_refresh=True)
        except Exception:
            pass

    return {
        "ok": True,
        "total": len(src_chats),
        "checked": checked_count,
        "joined": len(joined_titles),
        "joined_titles": joined_titles,
        "already": already_count,
        "skipped_private": len(private_titles),
        "private_titles": private_titles,
        "pending_approval": len(pending_titles),
        "failed": failed_count,
        "stopped_reason": stopped_reason,
    }

def build_group_clone_menu_text_and_buttons(
    prof_key: str, sender_id: int | None = None, selected_src_acc_id: int | None = None
) -> tuple[str, list]:
    prof = get_profile(prof_key)
    clone_st = get_active_group_clone(prof_key)
    if clone_st["running"]:
        return (
            f"🔄 <b>অ্যাকাউন্ট → অ্যাকাউন্ট গ্রুপ জয়েন চলছে...</b>\n\n"
            f"📊 অগ্রগতি: <code>{clone_st['checked']}</code> টি যাচাই | ✅ নতুন জয়েন: <code>{clone_st['joined']}</code> টি\n\n"
            f"🛑 থামাতে চাইলে নিচের বাটনে চাপুন:",
            [
                [Button.inline("🛑 গ্রুপ ক্লোন থামান", f"xg_stop:{prof_key}".encode())],
                [Button.inline("🔄 রিফ্রেশ", f"xg_menu:{prof_key}".encode()), Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
            ],
        )

    connected_accs = []
    for uid_str, acc in app_state.get("accounts", {}).items():
        uid_int = int(uid_str)
        if uid_int not in user_clients:
            continue
        if sender_id and sender_id != DEFAULT_OWNER_ID and str(uid_int) != str(sender_id) and str(uid_int) != str(prof.get("active_account_id")):
            continue
        connected_accs.append((uid_int, acc.get("name", uid_str), acc.get("phone", "")))

    if len(connected_accs) < 2:
        cur_txt = connected_accs[0][1] if connected_accs else "কোনো অ্যাকাউন্ট কানেক্ট নেই"
        return (
            "🔄 <b>এক অ্যাকাউন্টের সব গ্রুপ অন্য অ্যাকাউন্টে অটো-জয়েন</b>\n\n"
            f"📌 <b>বর্তমান কানেক্টেড অ্যাকাউন্ট ({len(connected_accs)}টি):</b> {h(cur_txt)}\n\n"
            "⚠️ <i>অন্য অ্যাকাউন্টে সব গ্রুপ অটো-জয়েন করাতে কমপক্ষে <b>২টি টেলিগ্রাম অ্যাকাউন্ট</b> বটে কানেক্ট থাকতে হবে।</i>\n\n"
            "নিচে থেকে দ্বিতীয় অ্যাকাউন্টটি কানেক্ট করুন, তারপর ১ ক্লিকেই সব গ্রুপ কপি-জয়েন হয়ে যাবে:",
            [
                [Button.inline("➕ আরেকটি অ্যাকাউন্ট কানেক্ট করুন", f"login:{prof_key}".encode())],
                [Button.inline("👤 অ্যাকাউন্ট ম্যানেজার", f"acc:{prof_key}".encode()), Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
            ],
        )

    src_id = selected_src_acc_id if any(u == selected_src_acc_id for u, _, _ in connected_accs) else (
        prof.get("active_account_id") if any(u == prof.get("active_account_id") for u, _, _ in connected_accs) else connected_accs[0][0]
    )
    src_name = next((n for u, n, _ in connected_accs if u == src_id), str(src_id))
    src_cnt = len([it for it in dialog_caches.get(src_id, {}).get("list", []) if it.get("source") != "bot"])

    btns = []
    if len(connected_accs) > 2:
        src_row = []
        for u, n, _ in connected_accs:
            mark = "✅ " if u == src_id else ""
            src_row.append(Button.inline(f"📤 সোর্স: {mark}{n[:12]}", f"xg_src:{prof_key}:{u}".encode()))
            if len(src_row) == 2:
                btns.append(src_row)
                src_row = []
        if src_row:
            btns.append(src_row)
    else:
        other_u = next(u for u, _, _ in connected_accs if u != src_id)
        btns.append([Button.inline("🔁 সোর্স ↔️ টার্গেট অদলবদল করুন", f"xg_src:{prof_key}:{other_u}".encode())])

    for u, n, _ in connected_accs:
        if u == src_id:
            continue
        cb_go = f"xg_go:{prof_key}:{src_id}:{u}".encode("utf-8")
        if len(cb_go) <= 64:
            btns.append([Button.inline(f"🚀 টার্গেট: {n[:18]} (১ ক্লিকে অটো জয়েন শুরু)", cb_go)])

    btns.append([Button.inline("➕ আরও অ্যাকাউন্ট কানেক্ট", f"login:{prof_key}".encode()), Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())])
    src_cnt_txt = f" (~<code>{src_cnt}</code>টি গ্রুপ ক্যাশড)" if src_cnt else ""
    text = (
        "🔄 <b>এক অ্যাকাউন্টের সব গ্রুপ অন্য অ্যাকাউন্টে অটো-জয়েন</b>\n\n"
        f"📤 <b>সোর্স অ্যাকাউন্ট (যার গ্রুপ নেওয়া হবে):</b> 🟢 <b>{h(src_name)}</b>{src_cnt_txt}\n\n"
        "👇 <b>নিচে থেকে টার্গেট অ্যাকাউন্টে ১ ক্লিক করলেই অটোমেটিক সব পাবলিক ও ইনভাইট-লিঙ্ক গ্রুপে জয়েন শুরু হয়ে যাবে:</b>\n"
        "<i>(যেসব প্রাইভেট গ্রুপে নিজের ইনভাইট লিংক নেই সেগুলো নিরাপদে স্কিপ করে রিপোর্টে দেখাবে।)</i>"
    )
    return text, btns

async def run_account_group_clone_task(
    prof_key: str, src_acc_id: int, tgt_acc_id: int, reply_chat_id: int, status_msg_id: int
):
    st = get_active_group_clone(prof_key)
    st["running"] = True
    st["should_stop"] = False
    st["checked"] = 0
    st["joined"] = 0
    st["task"] = asyncio.current_task()
    src_name = app_state.get("accounts", {}).get(str(src_acc_id), {}).get("name", str(src_acc_id))
    tgt_name = app_state.get("accounts", {}).get(str(tgt_acc_id), {}).get("name", str(tgt_acc_id))

    last_upd = 0.0
    async def _prog(chk, tot, jn, alr):
        nonlocal last_upd
        st["checked"] = chk
        st["joined"] = jn
        if time.monotonic() - last_upd < 3.0:
            return
        last_upd = time.monotonic()
        try:
            await safe_edit_by_id(
                reply_chat_id, status_msg_id,
                f"🔄 <b>অ্যাকাউন্ট গ্রুপ ক্লোন জয়েন চলছে...</b>\n\n"
                f"📤 সোর্স: <b>{h(src_name)}</b> ➡️ 🎯 টার্গেট: <b>{h(tgt_name)}</b>\n"
                f"📊 চেক: <code>{chk}/{tot}</code> | ✅ নতুন জয়েন: <code>{jn}</code> | ⏭️ আগেই ছিল: <code>{alr}</code>",
                buttons=[[Button.inline("🛑 থামান", f"xg_stop:{prof_key}".encode())]],
            )
        except Exception:
            pass

    try:
        res = await clone_account_groups_to_target(
            prof_key, src_acc_id, tgt_acc_id,
            progress_cb=_prog,
            should_stop_fn=lambda: bool(st.get("should_stop")),
        )
        if not res.get("ok"):
            await safe_edit_by_id(
                reply_chat_id, status_msg_id,
                f"⚠️ <b>গ্রুপ ক্লোন শুরু করা যায়নি:</b> {h(res.get('error', 'unknown'))}",
                buttons=[[Button.inline("🔄 আবার চেষ্টা", f"xg_menu:{prof_key}".encode()), Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
            )
            return

        stop_line = f"\n⚠️ <b>নোট:</b> {h(res['stopped_reason'])}" if res.get("stopped_reason") else ""
        joined_preview = ""
        if res.get("joined_titles"):
            joined_preview = "\n\n🆕 <b>সদ্য জয়েন করা গ্রুপ (নমুনা):</b>\n" + "\n".join(
                f"• ✅ {h(t)}" for t in res["joined_titles"][:12]
            )
            if len(res["joined_titles"]) > 12:
                joined_preview += f"\n<i>... এবং আরও {len(res['joined_titles']) - 12}টি</i>"

        body = (
            f"✅ <b>অ্যাকাউন্ট গ্রুপ ক্লোন রিপোর্ট সম্পন্ন!</b>\n\n"
            f"📤 <b>সোর্স:</b> {h(src_name)} ➡️ 🎯 <b>টার্গেট:</b> {h(tgt_name)}\n"
            f"🔎 মোট গ্রুপ স্ক্যান: <code>{res['checked']}/{res['total']}</code> টি\n"
            f"✅ নতুন জয়েন হয়েছে: <code>{res['joined']}</code> টি\n"
            f"⏭️ আগেই জয়েন ছিল: <code>{res['already']}</code> টি\n"
            f"🔒 ইনভাইট লিংক নেই (প্রাইভেট স্কিপ): <code>{res['skipped_private']}</code> টি\n"
            f"⏳ অ্যাপ্রুভাল বাকি: <code>{res['pending_approval']}</code> টি | ❌ ব্যর্থ: <code>{res['failed']}</code> টি"
            f"{stop_line}{joined_preview}"
        )
        end_btns = []
        cb_sw = f"sw_acc:{prof_key}:{tgt_acc_id}".encode("utf-8")
        if len(cb_sw) <= 64:
            end_btns.append([Button.inline(f"🔄 {tgt_name[:12]} অ্যাকাউন্ট অ্যাক্টিভ করুন", cb_sw)])
        end_btns.append([Button.inline("🔄 গ্রুপ ক্লোন মেনু", f"xg_menu:{prof_key}".encode()), Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())])
        await safe_edit_by_id(
            reply_chat_id, status_msg_id, body,
            buttons=end_btns,
            fallback_send=True,
        )
    except asyncio.CancelledError:
        await safe_edit_by_id(
            reply_chat_id, status_msg_id,
            "🛑 <b>অ্যাকাউন্ট গ্রুপ ক্লোন থামানো হয়েছে।</b>",
            buttons=[[Button.inline("🔄 গ্রুপ ক্লোন মেনু", f"xg_menu:{prof_key}".encode()), Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
        )
    finally:
        st["running"] = False
        st["task"] = None

def build_auto_joined_page_text_and_buttons(prof_key: str, page: int = 0) -> tuple[str, list]:
    prof = get_profile(prof_key)
    items = prof.get("auto_joined_groups", []) or []
    aj_enabled = prof.get("auto_join_links", True)
    aj_badge = "🟢 চালু" if aj_enabled else "🔴 বন্ধ"
    acc_id = prof.get("active_account_id")
    src_canons = {to_canonical_id(x) for x in prof.get("source_ids", [])}

    per_page = 6
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    start = page * per_page
    slice_items = items[start : start + per_page]

    lines = [
        "🆕 <b>নতুন জয়েন করা গ্রুপসমূহ (>৫০ ভিডিও)</b>\n",
        f"👤 <b>অ্যাকাউন্ট:</b> {get_account_badge(prof)}",
        f"🔗 <b>অটো-লিংক জয়েন স্ট্যাটাস:</b> {aj_badge}",
        f"📥 <b>নজরদারিতে থাকা সোর্স গ্রুপ:</b> <code>{len(prof.get('source_ids', []))}</code> টি",
        f"✅ <b>মোট অটো-জয়েন করা গ্রুপ:</b> <code>{len(items)}</code> টি\n",
    ]

    if not acc_id or acc_id not in user_clients:
        lines.append("⚠️ <i>অটো-জয়েন কাজ করার জন্য আপনার টেলিগ্রাম অ্যাকাউন্ট কানেক্ট করা থাকতে হবে।</i>\n")

    btns = []
    if not items:
        lines.append(
            "😔 এখনও বট কোনো নতুন গ্রুপে অটো জয়েন করেনি।\n\n"
            "💡 আপনার সোর্স গ্রুপগুলোতে নতুন কোনো গ্রুপ/চ্যানেল লিংক আপলোড হলে "
            "বট অটোমেটিক স্ক্যান করে ৫০টির বেশি ভিডিও থাকলে জয়েন হয়ে এখানে দেখাবে।"
        )
    else:
        lines.append(f"📄 <b>পৃষ্ঠা {page + 1}/{total_pages}:</b>")
        for idx_offset, it in enumerate(slice_items, start=start + 1):
            gid = it.get("id", 0)
            title = str(it.get("title") or gid)
            vids = it.get("videos", 0)
            link_url = it.get("link") or f"ID: {gid}"
            src_t = it.get("source_title") or "Source Group"
            j_at = it.get("joined_at") or ""
            lines.append(
                f"\n<b>{idx_offset}. {h(title)}</b> (🎥 <code>{vids}</code> টি ভিডিও)\n"
                f"🔗 {h(link_url)}\n"
                f"📌 সোর্স: <i>{h(src_t)}</i>" + (f" | 🕒 <code>{h(j_at)}</code>" if j_at else "")
            )
            in_src = bool(gid and to_canonical_id(gid) in src_canons)
            if gid:
                cb_aj = f"aj_src:{prof_key}:{gid}:{page}".encode("utf-8")
                if len(cb_aj) <= 64:
                    act_lbl = f"✅ সোর্স হিসেবে আছে: {title[:18]}" if in_src else f"➕ সোর্সে যোগ করুন: {title[:18]}"
                    btns.append([Button.inline(act_lbl, cb_aj)])

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(Button.inline("⬅️ পূর্ববর্তী", f"aj_pg:{prof_key}:{page - 1}".encode()))
        nav.append(Button.inline(f"📄 {page + 1}/{total_pages}", b"noop"))
        if page < total_pages - 1:
            nav.append(Button.inline("পরবর্তী ➡️", f"aj_pg:{prof_key}:{page + 1}".encode()))
        btns.append(nav)

    ctrl_row = [
        Button.inline(
            "🔴 অটো-জয়েন বন্ধ করুন" if aj_enabled else "🟢 অটো-জয়েন চালু করুন",
            f"aj_tog:{prof_key}:{page}".encode(),
        ),
        Button.inline("🔄 রিফ্রেশ", f"aj_pg:{prof_key}:{page}".encode()),
    ]
    btns.append(ctrl_row)
    if items:
        btns.append([Button.inline("🗑️ তালিকা পরিষ্কার করুন", f"aj_clr:{prof_key}".encode())])
    btns.append([Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())])
    return "\n".join(lines), btns

async def render_auto_joined_page(event, prof_key: str, page: int = 0, toast: str | None = None):
    try:
        await event.answer(toast or "", alert=False)
    except Exception:
        pass
    txt, btns = build_auto_joined_page_text_and_buttons(prof_key, page=page)
    await safe_edit_message(event, txt, buttons=btns)

# ==================== FAST PAGE RENDERERS ====================

def _truncate_html_message(text: str, limit: int = 4050) -> str:
    s = str(text or "")
    if len(s) <= limit:
        return s
    suffix = "\n\n<i>... (তালিকা সংক্ষিপ্ত করা হয়েছে)</i>"
    cut = max(0, limit - len(suffix))
    nl = s.rfind("\n", max(0, cut - 400), cut)
    if nl > cut // 2:
        cut = nl
    head = s[:cut]
    head = re.sub(r"<[^>]*$", "", head)
    head = re.sub(r"&[A-Za-z0-9#]{1,12}$", "", head)
    for tag in ("code", "pre", "b", "i", "s", "u"):
        opens = len(re.findall(rf"<{tag}(?:\s[^>]*)?>", head))
        closes = len(re.findall(rf"</{tag}>", head))
        if opens > closes:
            head += f"</{tag}>" * (opens - closes)
    return head + suffix

async def safe_edit_by_id(chat_id: int, msg_id: int, text: str, buttons=None, fallback_send: bool = False):
    clean_text = _truncate_html_message(text, limit=4050)
    try:
        return await bot_client.edit_message(chat_id, msg_id, clean_text, buttons=buttons)
    except MessageNotModifiedError:
        return None
    except Exception as e:
        err_l = str(e).lower()
        logger.debug(f"safe_edit_by_id skipped ({type(e).__name__}): {e}")
        if fallback_send and ("message_id_invalid" in err_l or "not found" in err_l or "to edit" in err_l):
            try:
                return await bot_client.send_message(chat_id, clean_text, buttons=buttons)
            except Exception:
                return None
        return None

async def safe_edit_message(event, text: str, buttons=None):
    clean_text = _truncate_html_message(text, limit=4050)
    try:
        return await event.edit(clean_text, buttons=buttons)
    except MessageNotModifiedError:
        return None
    except Exception as e:
        logger.debug(f"Edit fallback to respond: {e}")
        try:
            return await event.respond(clean_text, buttons=buttons)
        except Exception:
            return None

def select_all_source_groups(profile: dict, items: list[dict]) -> tuple[int, int, int]:
    """Selects all non-target groups from items into profile['source_ids']. Returns (added, total_sources, skipped_targets)."""
    src_ids = list(profile.get("source_ids", []))
    src_titles = dict(profile.get("source_titles", {}))
    src_canons = {to_canonical_id(x) for x in src_ids}
    tgt_canons = {to_canonical_id(x) for x in profile.get("target_ids", [])}

    added = 0
    skipped_tgt = 0
    for item in items:
        cid = item.get("id")
        if not cid:
            continue
        canon = to_canonical_id(cid)
        if canon in tgt_canons:
            skipped_tgt += 1
            continue
        title = str(item.get("title") or cid)
        if canon not in src_canons:
            src_ids.append(cid)
            src_titles[str(cid)] = title
            src_canons.add(canon)
            added += 1
        elif str(cid) in src_titles or str(cid) in [str(x) for x in src_ids]:
            src_titles[str(cid)] = title

    profile["source_ids"] = src_ids
    profile["source_titles"] = src_titles
    save_state()
    return added, len(src_ids), skipped_tgt

def deselect_all_source_groups(profile: dict) -> int:
    """Clears all selected source groups from profile. Returns number cleared."""
    old_cnt = len(profile.get("source_ids", []))
    profile["source_ids"] = []
    profile["source_titles"] = {}
    save_state()
    return old_cnt

def build_sources_page_text_and_buttons(
    prof_key: str,
    all_items: list[dict],
    scan_time: str,
    page: int = 0,
    is_private: bool = True,
) -> tuple[str, list]:
    profile = get_profile(prof_key)
    acc_id = profile.get("active_account_id")
    active_src_canons = {to_canonical_id(x) for x in profile.get("source_ids", [])}
    active_tgt_canons = {to_canonical_id(x) for x in profile.get("target_ids", [])}

    per_page = 12
    total_pages = max(1, (len(all_items) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    current_slice = all_items[page * per_page : (page + 1) * per_page]

    buttons = []
    for item in current_slice:
        cid = item["id"]
        canon = to_canonical_id(cid)
        title = item["title"][:22]
        if canon in active_src_canons:
            icon = "✅ [সোর্স]"
        elif canon in active_tgt_canons:
            icon = "📤 [টার্গেট]"
        else:
            icon = "➕"
        tag = " 🤖" if item.get("source") == "bot" else ""
        buttons.append([Button.inline(f"{icon} {title}{tag}", f"t_src:{prof_key}:{cid}:{page}".encode())])

    nav = []
    if page > 0:
        nav.append(Button.inline("⬅️ পূর্ববর্তী", f"src_pg:{prof_key}:{page - 1}".encode()))
    nav.append(Button.inline(f"📄 পেজ {page + 1}/{total_pages}", b"noop"))
    if page < total_pages - 1:
        nav.append(Button.inline("পরবর্তী ➡️", f"src_pg:{prof_key}:{page + 1}".encode()))
    if nav:
        buttons.append(nav)

    buttons.append([
        Button.inline("✅ সব সিলেক্ট করুন", f"src_all:{prof_key}:{page}".encode()),
        Button.inline("❌ সব ডিসিলেক্ট করুন", f"src_clr:{prof_key}:{page}".encode()),
    ])

    buttons.append([
        Button.inline("🔄 নতুন গ্রুপ স্ক্যান", f"scan_src:{prof_key}".encode()),
        Button.inline("🚀 সব ভিডিও সিঙ্ক", f"sync:{prof_key}:0".encode()),
    ])

    if not acc_id or acc_id not in user_clients:
        if is_private:
            buttons.append([Button.inline("📲 অ্যাকাউন্ট কানেক্ট করুন (সব গ্রুপ পান)", f"login:{prof_key}".encode())])
        else:
            buttons.append([Button.url("📲 ইনবক্সে অ্যাকাউন্ট কানেক্ট করুন", get_bot_login_url())])

    buttons.append([Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())])

    acc_hint = ""
    if not acc_id or acc_id not in user_clients:
        acc_hint = (
            "\n⚠️ <i>আপনার অ্যাকাউন্ট কানেক্ট না থাকায় কেবল বট যে চ্যানেল/গ্রুপে আছে সেগুলো দেখাচ্ছে। "
            "সব ব্যক্তিগত গ্রুপ আনতে নিচের '📲 অ্যাকাউন্ট কানেক্ট করুন' বাটনে চাপুন!</i>\n"
        )

    text = (
        f"📥 <b>সোর্স গ্রুপ ম্যানেজার ({len(active_src_canons)}টি নির্বাচিত)</b>\n"
        f"📊 <b>মোট গ্রুপ/চ্যানেল:</b> <code>{len(all_items)}</code> টি | 🕒 <b>স্ক্যান:</b> <code>{scan_time}</code>\n"
        f"{acc_hint}\n"
        f"যেসব গ্রুপ থেকে ভিডিও আনতে চান, সেগুলোর নামের ওপর চাপ দিয়ে ✅ (অন) করুন বা নিচ থেকে এক ক্লিকে সব সিলেক্ট/ডিসিলেক্ট করুন:"
    )
    return text, buttons

async def render_sources_page(event, prof_key: str, page: int, force_refresh: bool = False, toast: str | None = None):
    profile = get_profile(prof_key)
    acc_id = profile.get("active_account_id")

    # Answer callback ONCE cleanly
    if toast is not None:
        try:
            await event.answer(toast, alert=False)
        except Exception:
            pass
    elif force_refresh:
        try:
            await event.answer("🔄 সব গ্রুপ ও চ্যানেল স্ক্যান হচ্ছে...", alert=False)
        except Exception:
            pass
    else:
        try:
            await event.answer()
        except Exception:
            pass

    all_items, scan_time = await scan_account_dialogs(acc_id, force_refresh=force_refresh)
    text, buttons = build_sources_page_text_and_buttons(
        prof_key, all_items, scan_time, page=page, is_private=getattr(event, "is_private", True)
    )
    await safe_edit_message(event, text, buttons)

async def render_targets_page(event, prof_key: str, page: int, force_refresh: bool = False, toast: str | None = None):
    profile = get_profile(prof_key)
    acc_id = profile.get("active_account_id")

    if toast is not None:
        try:
            await event.answer(toast, alert=False)
        except Exception:
            pass
    elif force_refresh:
        try:
            await event.answer("🔄 সব গ্রুপ ও চ্যানেল স্ক্যান হচ্ছে...", alert=False)
        except Exception:
            pass
    else:
        try:
            await event.answer()
        except Exception:
            pass

    all_items, scan_time = await scan_account_dialogs(acc_id, force_refresh=force_refresh)
    active_tgt_canons = {to_canonical_id(x) for x in profile.get("target_ids", [])}

    per_page = 12
    total_pages = max(1, (len(all_items) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    current_slice = all_items[page * per_page : (page + 1) * per_page]

    buttons = []
    for item in current_slice:
        cid = item["id"]
        canon = to_canonical_id(cid)
        title = item["title"][:22]
        icon = "🎯 ✅ [টার্গেট]" if canon in active_tgt_canons else "🎯 ➕"
        tag = " 🤖" if item.get("source") == "bot" else ""
        buttons.append([Button.inline(f"{icon} {title}{tag}", f"t_tgt:{prof_key}:{cid}:{page}".encode())])

    nav = []
    if page > 0:
        nav.append(Button.inline("⬅️ পূর্ববর্তী", f"tgt_pg:{prof_key}:{page - 1}".encode()))
    nav.append(Button.inline(f"📄 পেজ {page + 1}/{total_pages}", b"noop"))
    if page < total_pages - 1:
        nav.append(Button.inline("পরবর্তী ➡️", f"tgt_pg:{prof_key}:{page + 1}".encode()))
    if nav:
        buttons.append(nav)

    buttons.append([
        Button.inline("🔄 নতুন গ্রুপ স্ক্যান", f"scan_tgt:{prof_key}".encode()),
        Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode()),
    ])

    text = (
        f"📤 <b>টার্গেট গ্রুপ ম্যানেজার ({len(active_tgt_canons)}টি নির্বাচিত)</b>\n"
        f"📊 <b>মোট গ্রুপ/চ্যানেল:</b> <code>{len(all_items)}</code> টি | 🕒 <b>স্ক্যান:</b> <code>{scan_time}</code>\n\n"
        f"যেসব গ্রুপে ভিডিও পাঠাতে চান, সেগুলোর নামের ওপর চাপ দিন:"
    )
    await safe_edit_message(event, text, buttons)

# ==================== ACCOUNT MANAGER, QR LOGIN & IN-BOT NUMPAD ====================

def make_login_client() -> TelegramClient:
    return TelegramClient(
        StringSession(),
        API_ID,
        API_HASH,
        device_model="Samsung Galaxy S24",
        system_version="Android 14",
        app_version="11.5.0",
        lang_code="en",
        system_lang_code="en",
    )

def get_sent_code_length(sent) -> int:
    """Extracts expected OTP code length from Telegram SentCode object (supports 5, 6, or up to 8 digits)."""
    raw_len = getattr(getattr(sent, "type", None), "length", None)
    try:
        n = int(raw_len or 5)
    except (TypeError, ValueError):
        n = 5
    return max(5, min(8, n))

def describe_sent_code(sent) -> str:
    t_name = type(getattr(sent, "type", None)).__name__
    nt_name = type(getattr(sent, "next_type", None)).__name__
    code_len = get_sent_code_length(sent)
    logger.info(f"SentCode delivery: type={t_name}, len={code_len}, next_type={nt_name}")
    if "App" in t_name:
        return (
            f"📲 {code_len} ডিজিটের কোডটি <b>SMS-এ নয়</b>, আপনার ওই অ্যাকাউন্টের <b>টেলিগ্রাম অ্যাপের 'Telegram' অফিশিয়াল চ্যাটে</b> পাঠানো হয়েছে!\n"
            "<i>(যদি টেলিগ্রাম অ্যাপে না পান তবে নিচের '🔄 SMS/কল-এ পাঠান' বাটনে চাপুন অথবা '📷 QR কোড' ব্যবহার করুন)</i>"
        )
    if "Sms" in t_name:
        return f"📩 আপনার নম্বরে <b>SMS</b>-এ {code_len} ডিজিটের কোড পাঠানো হয়েছে। না পেলে নিচের '🔄 SMS/কল-এ পাঠান' অথবা '📷 QR কোড' ব্যবহার করুন।"
    if "Call" in t_name or "MissedCall" in t_name:
        return f"📞 আপনার নম্বরে টেলিগ্রাম থেকে একটি <b>ভয়েস কল / মিসড কল</b> যাবে (শেষের {code_len} ডিজিট হলো কোড)।"
    if "Email" in t_name:
        return "📧 টেলিগ্রাম এই নম্বরের জন্য ইমেইল ভেরিফিকেশন চাইছে! ইমেইল না থাকলে নিচের '📷 QR কোড' ব্যবহার করুন।"
    return f"📨 ডেলিভারি মাধ্যম: <code>{h(t_name)}</code> ({code_len} ডিজিট)"

def build_numpad_text(code_digits: str, phone: str, delivery_note: str = "", code_len: int | None = None) -> str:
    target_len = max(5, min(8, int(code_len))) if code_len else 6
    slot_len = max(target_len, len(code_digits))
    padded = (code_digits + ("_" * slot_len))[:slot_len]
    spaced = " ".join(list(padded))
    note_block = f"\n{delivery_note}\n" if delivery_note else f"\nআপনার টেলিগ্রাম অ্যাপের 'Telegram' চ্যাটে বা SMS-এ {slot_len} ডিজিটের কোড পাঠানো হয়েছে।\n"
    return (
        f"🔐 <b>টেলিগ্রাম ভেরিফিকেশন কোড দিন</b>\n\n"
        f"📱 নম্বর: <code>{h(phone)}</code>"
        f"{note_block}\n"
        f"⚠️ <i>নিরাপত্তার জন্য কোডটি সরাসরি চ্যাটে না লিখে নিচের বাটনে চাপ দিয়ে বসান (৫ বা ৬ ডিজিট সাপোর্টেড):</i>\n\n"
        f"📝 কোড: <code>[ {spaced} ]</code>"
    )

def build_numpad_buttons(code_digits: str, prof_key: str = ""):
    rows = [
        [Button.inline("1️⃣", b"num:1"), Button.inline("2️⃣", b"num:2"), Button.inline("3️⃣", b"num:3")],
        [Button.inline("4️⃣", b"num:4"), Button.inline("5️⃣", b"num:5"), Button.inline("6️⃣", b"num:6")],
        [Button.inline("7️⃣", b"num:7"), Button.inline("8️⃣", b"num:8"), Button.inline("9️⃣", b"num:9")],
        [Button.inline("⌫ মুছুন", b"num:del"), Button.inline("0️⃣", b"num:0"), Button.inline("✅ কনফার্ম", b"num:ok")],
        [Button.inline("🔄 SMS / কল-এ আবার কোড পাঠান", b"num:resend")],
    ]
    if prof_key:
        rows.append([Button.inline("📷 কোড ছাড়াই QR দিয়ে কানেক্ট করুন", f"qr_login:{prof_key}".encode())])
    rows.append([Button.inline("❌ বাতিল করুন", b"num:cancel")])
    return rows

async def run_qr_login_flow(uid: int, chat_id: int, prof_key: str):
    """Generates a Telegram QR login image so users connect in 3s without needing SMS/OTP codes"""
    old = pending_logins.get(uid)
    if old and old.get("step") == "WAIT_QR" and (time.monotonic() - old.get("created_at", 0) < 2.5):
        return
    if old and old.get("client"):
        try:
            await old["client"].disconnect()
        except Exception:
            pass

    tmp_client = make_login_client()
    st = {
        "step": "WAIT_QR",
        "prof_key": prof_key,
        "created_at": time.monotonic(),
        "client": tmp_client,
        "digits": "",
    }
    pending_logins[uid] = st
    qr_msg = None
    try:
        await tmp_client.connect()
        qr_obj = await tmp_client.qr_login()
        logger.info(f"📷 QR Login started for user {uid}")

        for attempt in range(3):
            if pending_logins.get(uid) is not st or st.get("step") != "WAIT_QR":
                return
            if qrcode is None:
                raise RuntimeError("qrcode package not installed yet")

            img = qrcode.make(qr_obj.url)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            buf.name = "telegram_qr.png"
            buf.seek(0)

            cap = (
                "📷 <b>QR কোড দিয়ে লগইন (কোনো কোড বা SMS লাগবে না!)</b>\n\n"
                "১. যে অ্যাকাউন্টটি কানেক্ট করবেন সেই টেলিগ্রাম অ্যাপ খুলুন।\n"
                "২. যান: <b>Settings ➡️ Devices ➡️ Link Desktop Device</b>\n"
                "৩. এই QR কোডটি স্ক্যান করুন (অথবা স্ক্রিনশট অন্য ডিভাইস থেকে স্ক্যান করুন)।\n\n"
                "⏳ <i>প্রতি ৩০ সেকেন্ডে অটো আপডেট হবে...</i>"
            )
            if qr_msg:
                try:
                    await qr_msg.delete()
                except Exception:
                    pass
            qr_msg = await bot_client.send_file(
                chat_id,
                file=buf,
                caption=cap,
                buttons=[[Button.inline("❌ বাতিল করুন", b"num:cancel")]],
            )
            try:
                await qr_obj.wait(timeout=30)
                if pending_logins.get(uid) is not st or st.get("step") != "WAIT_QR":
                    return
                if qr_msg:
                    try:
                        await qr_msg.delete()
                    except Exception:
                        pass
                await complete_inbot_login(uid, st, chat_id)
                return
            except asyncio.TimeoutError:
                if attempt < 2 and pending_logins.get(uid) is st and st.get("step") == "WAIT_QR":
                    await qr_obj.recreate()
                continue
            except SessionPasswordNeededError:
                if pending_logins.get(uid) is not st or st.get("step") != "WAIT_QR":
                    return
                if qr_msg:
                    try:
                        await qr_msg.delete()
                    except Exception:
                        pass
                st["step"] = "WAIT_2FA"
                await bot_client.send_message(
                    chat_id,
                    "🔒 <b>QR স্ক্যান সম্পন্ন! এখন আপনার 2FA পাসওয়ার্ড লিখুন:</b>\n"
                    "<i>(নিরাপত্তার জন্য মেসেজটি সাথে সাথেই মুছে ফেলা হবে)</i>",
                    buttons=[[Button.inline("❌ বাতিল", b"num:cancel")]],
                )
                return

        if pending_logins.get(uid) is st and st.get("step") == "WAIT_QR":
            if qr_msg:
                try:
                    await qr_msg.delete()
                except Exception:
                    pass
            pending_logins.pop(uid, None)
            await bot_client.send_message(
                chat_id,
                "⏰ QR কোডের সময় শেষ হয়েছে। আবার চেষ্টা করতে বাটনে চাপুন:",
                buttons=[
                    [Button.inline("📷 আবার QR কোড নিন", f"qr_login:{prof_key}".encode())],
                    [Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode())],
                ],
            )
    except Exception as e:
        logger.warning(f"QR login error for {uid}: {e}")
        if pending_logins.get(uid) is st and st.get("step") == "WAIT_QR":
            pending_logins.pop(uid, None)
            await bot_client.send_message(
                chat_id,
                f"❌ QR লগইন সমস্যা: <code>{h(e)}</code>",
                buttons=[[Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
            )
    finally:
        cur = pending_logins.get(uid)
        if cur is not st and tmp_client not in user_clients.values():
            try:
                await tmp_client.disconnect()
            except Exception:
                pass

async def start_inbot_login_prompt(reply_fn, sender_id: int, prof_key: str):
    _clear_pending_prompts(sender_id, keep="login")
    old = pending_logins.get(sender_id)
    if old and old.get("step") == "WAIT_PHONE" and (time.monotonic() - old.get("created_at", 0) < 2.5):
        return
    if old and old.get("client"):
        try:
            await old["client"].disconnect()
        except Exception:
            pass
    pending_logins[sender_id] = {
        "step": "WAIT_PHONE",
        "prof_key": prof_key,
        "created_at": time.monotonic(),
        "digits": "",
    }
    await reply_fn(
        "📲 <b>আপনার টেলিগ্রাম অ্যাকাউন্ট কানেক্ট করুন</b>\n\n"
        "এই অ্যাকাউন্টের সকল প্রাইভেট ও পাবলিক গ্রুপ স্ক্যান করতে যেকোনো ১টি সহজ পদ্ধতি বেছে নিন:\n\n"
        "🥇 <b>সবচেয়ে সহজ (কোড ছাড়াই):</b> নিচের <b>📷 QR কোড দিয়ে কানেক্ট</b> বাটনে চাপুন।\n"
        "🥈 <b>ফোন নম্বর দিয়ে:</b> দেশ কোডসহ আপনার নম্বরটি চ্যাটে লিখে পাঠান (<code>+88017xxxxxxxx</code>)।\n"
        "🥉 <b>সেশন স্ট্রিং:</b> পিসি (<code>login.bat</code>) থেকে তৈরি Session String সরাসরি এখানে পেস্ট করতে পারেন।",
        buttons=[
            [Button.inline("📷 QR কোড দিয়ে কানেক্ট (সবচেয়ে সহজ, কোড লাগবে না)", f"qr_login:{prof_key}".encode())],
            [Button.inline("❌ বাতিল", b"num:cancel")],
        ],
    )

async def complete_inbot_login(uid: int, state_data: dict, reply_target):
    tmp_client: TelegramClient = state_data["client"]
    me = await tmp_client.get_me()
    sess_str = tmp_client.session.save()
    new_uid = me.id
    full_name = f"{me.first_name or ''} {me.last_name or ''}".strip() or str(new_uid)

    app_state["accounts"][str(new_uid)] = {
        "uid": new_uid,
        "session_string": sess_str,
        "name": full_name,
        "username": getattr(me, "username", None),
        "phone": getattr(me, "phone", None) or state_data.get("phone", ""),
    }

    prof_key = state_data.get("prof_key", str(uid))
    profile = get_profile(prof_key)
    switch_profile_account(profile, new_uid)
    save_state()

    # Replace stale/dead client or keep fresh authenticated client live in user_clients pool
    old_client = user_clients.get(new_uid)
    if old_client is not tmp_client:
        if old_client is not None:
            try:
                await old_client.disconnect()
            except Exception:
                pass
        user_clients[new_uid] = tmp_client
        attach_userbot_listeners(tmp_client, new_uid)
        asyncio.create_task(run_client_forever(tmp_client, f"User:{new_uid}"))

    pending_logins.pop(uid, None)
    items, scan_time = await scan_account_dialogs(new_uid, force_refresh=True)

    # Clear any legacy sticky bottom ReplyKeyboard (phone/cancel bar) permanently on login completion
    try:
        await bot_client.send_message(
            reply_target,
            f"🎉 <b>অভিনন্দন! আপনার অ্যাকাউন্ট কানেক্ট হয়েছে!</b>\n"
            f"👤 <b>নাম:</b> {h(full_name)} (<code>{new_uid}</code>)",
            buttons=Button.clear(),
        )
    except Exception:
        pass

    await bot_client.send_message(
        reply_target,
        f"📊 <b>মোট গ্রুপ/চ্যানেল পাওয়া গেছে:</b> <code>{len(items)}</code> টি\n\n"
        f"এখন নিচের বাটনে চাপ দিয়ে আপনার সোর্স ও টার্গেট গ্রুপ নির্বাচন করুন:",
        buttons=[
            [Button.inline(f"📥 সোর্স গ্রুপ দেখুন ({len(items)}টি)", f"src_pg:{prof_key}:0".encode())],
            [Button.inline(f"📤 টার্গেট গ্রুপ দেখুন ({len(items)}টি)", f"tgt_pg:{prof_key}:0".encode())],
            [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
        ]
    )

async def render_account_manager(event, prof_key: str):
    try:
        await event.answer()
    except Exception:
        pass
    profile = get_profile(prof_key)
    sender_id = event.sender_id
    active_acc = profile.get("active_account_id")

    buttons = []
    # Only show accounts owned by this user (or all accounts if OWNER_ID)
    for uid_str, acc in app_state.get("accounts", {}).items():
        uid_int = int(uid_str)
        if sender_id != DEFAULT_OWNER_ID and str(uid_int) != str(sender_id) and str(uid_int) != str(active_acc):
            continue
        mark = "✅ " if uid_int == active_acc else "🔄 "
        status_dot = "🟢" if uid_int in user_clients else "🔴"
        buttons.append([Button.inline(f"{mark}{status_dot} {acc.get('name', uid_str)[:20]}", f"sw_acc:{prof_key}:{uid_int}".encode())])

    if getattr(event, "is_private", True):
        buttons.append([Button.inline("➕ নতুন অ্যাকাউন্ট কানেক্ট করুন", f"login:{prof_key}".encode())])
    else:
        buttons.append([Button.url("📲 ইনবক্সে নতুন অ্যাকাউন্ট কানেক্ট করুন", get_bot_login_url())])

    buttons.append([Button.inline("🔄 এক অ্যাকাউন্ট থেকে অন্য অ্যাকাউন্টে সব গ্রুপ জয়েন", f"xg_menu:{prof_key}".encode())])
    buttons.append([Button.inline("⏳ রেট-লিমিট স্ট্যাটাস", f"rl:{prof_key}".encode())])
    buttons.append([Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())])

    await safe_edit_message(
        event,
        f"👤 <b>অ্যাকাউন্ট ম্যানেজার</b>\n\n"
        f"বর্তমান সক্রিয় অ্যাকাউন্ট: {get_account_badge(profile)}\n\n"
        f"আপনি চাইলে একাধিক টেলিগ্রাম অ্যাকাউন্ট কানেক্ট করে এক ক্লিকে সুইচ করতে পারেন:",
        buttons
    )

# ==================== BOT COMMAND & CHANNEL HANDLERS ====================

def _is_command_target_and_fresh(event) -> bool:
    """Rejects commands addressed to another @bot and prevents duplicate MTProto message delivery."""
    raw = (getattr(event, "raw_text", None) or "").strip()
    m = re.match(r"^/[A-Za-z0-9_]+@([A-Za-z0-9_]+)", raw)
    if m and m.group(1).lower() != get_bot_username().lower():
        return False
    mid = getattr(event, "id", None) or getattr(getattr(event, "message", None), "id", None)
    if mid is not None:
        now = time.monotonic()
        ckey = (getattr(event, "chat_id", 0), mid)
        if len(_recent_cmd_msg_ids) > 500:
            cutoff = now - 30.0
            for k in [k for k, ts in _recent_cmd_msg_ids.items() if ts < cutoff]:
                _recent_cmd_msg_ids.pop(k, None)
        if ckey in _recent_cmd_msg_ids and (now - _recent_cmd_msg_ids[ckey] < 30.0):
            return False
        _recent_cmd_msg_ids[ckey] = now
    return True

async def is_operator_authorized(event) -> bool:
    if not hasattr(event, "data") and not _is_command_target_and_fresh(event):
        return False
    if event.is_private:
        return True
    uid = getattr(event, "sender_id", None)
    if not uid:
        # Anonymous channel post (Broadcast channel admin posted command)
        return bool(event.is_channel and not event.is_group)
    if uid == DEFAULT_OWNER_ID or uid in user_clients:
        return True
    try:
        perms = await bot_client.get_permissions(event.chat_id, uid)
        if perms and (perms.is_admin or perms.is_creator):
            return True
    except Exception:
        pass
    return False

@bot_client.on(events.ChatAction)
async def bot_chat_action_handler(event):
    """Auto-discovers any group/channel when @autforwbdbot is added or updated"""
    try:
        chat = await event.get_chat()
        record_bot_known_chat(chat, event.chat_id)
        save_state()
    except Exception:
        pass

@bot_client.on(events.NewMessage(pattern=r"^/(start|menu)(?:@[A-Za-z0-9_]+)?(?:\s+(.+))?$"))
async def bot_start_handler(event):
    if event.out:
        return
    if not await is_operator_authorized(event):
        return

    arg = (event.pattern_match.group(2) or "").strip().lower()
    prof_key, acc_id = await resolve_profile_key_from_chat(event)

    if arg == "login" and event.is_private:
        await start_inbot_login_prompt(event.reply, event.sender_id, prof_key)
        return

    if not event.is_private:
        chat = await event.get_chat()
        pid = normalize_peer_id(chat, event.chat_id)
        title = getattr(chat, "title", None) or str(pid)
        profile = get_profile(prof_key)
        is_src = to_canonical_id(pid) in {to_canonical_id(x) for x in profile.get("source_ids", [])}
        is_tgt = to_canonical_id(pid) in {to_canonical_id(x) for x in profile.get("target_ids", [])}

        quick_rows = [
            [
                Button.inline("❌ সোর্স থেকে সরান" if is_src else "📥 এই চ্যানেল/গ্রুপ সোর্স করুন", f"q_src:{prof_key}:{pid}".encode()),
                Button.inline("❌ টার্গেট থেকে সরান" if is_tgt else "📤 এই চ্যানেল/গ্রুপ টার্গেট করুন", f"q_tgt:{prof_key}:{pid}".encode()),
            ]
        ]
        all_rows = quick_rows + get_main_menu_buttons(prof_key, is_private=False)
        await event.reply(
            f"🏷️ <b>চ্যানেল/গ্রুপ যুক্ত হয়েছে:</b> {h(title)} (<code>{pid}</code>)\n\n" + get_main_menu_text(prof_key),
            buttons=all_rows,
        )
        return

    if event.is_private:
        try:
            clr_msg = await event.respond("🔄 ড্যাশবোর্ড প্রস্তুত হচ্ছে...", buttons=Button.clear())
            await asyncio.sleep(0.25)
            await clr_msg.delete()
        except Exception:
            pass
    await event.reply(get_main_menu_text(prof_key), buttons=get_main_menu_buttons(prof_key, is_private=True))

@bot_client.on(events.NewMessage(pattern=r"^/scan(?:@[A-Za-z0-9_]+)?$"))
async def bot_scan_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    prof_key, acc_id = await resolve_profile_key_from_chat(event)
    status = await event.reply("🔄 টেলিগ্রাম অ্যাকাউন্টের সব গ্রুপ ও চ্যানেল স্ক্যান হচ্ছে...")
    all_items, scan_time = await scan_account_dialogs(acc_id, force_refresh=True)
    await safe_edit_by_id(
        event.chat_id,
        status.id,
        f"✅ <b>স্ক্যান সম্পন্ন!</b> (<code>{scan_time}</code>)\n"
        f"📊 <b>মোট গ্রুপ/চ্যানেল পাওয়া গেছে:</b> <code>{len(all_items)}</code> টি\n\n"
        f"নিচের বাটন থেকে সোর্স বা টার্গেট তালিকা দেখুন:",
        buttons=[
            [Button.inline(f"📥 সোর্স গ্রুপ দেখুন ({len(all_items)}টি)", f"src_pg:{prof_key}:0".encode())],
            [Button.inline(f"📤 টার্গেট গ্রুপ দেখুন ({len(all_items)}টি)", f"tgt_pg:{prof_key}:0".encode())],
            [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
        ],
    )

@bot_client.on(events.NewMessage(pattern=r"^/(setgroup|settarget|setsource)(?:@[A-Za-z0-9_]+)?$"))
async def bot_quick_set_handler(event):
    if event.out or event.is_private or not await is_operator_authorized(event):
        return
    cmd = event.pattern_match.group(1).lower()
    chat = await event.get_chat()
    pid = normalize_peer_id(chat, event.chat_id)
    title = getattr(chat, "title", None) or str(pid)
    prof_key, _ = await resolve_profile_key_from_chat(event)
    profile = get_profile(prof_key)

    if cmd == "setsource":
        src_canons = {to_canonical_id(x) for x in profile["source_ids"]}
        if to_canonical_id(pid) not in src_canons:
            profile["source_ids"].append(pid)
            profile["source_titles"][str(pid)] = title
            save_state()
        await event.reply(f"✅ <b>{h(title)}</b> সোর্স হিসেবে সেট হয়েছে!", buttons=[[Button.inline("🎛️ ড্যাশবোর্ড", f"home:{prof_key}".encode())]])
    else:
        tgt_canons = {to_canonical_id(x) for x in profile["target_ids"]}
        if to_canonical_id(pid) not in tgt_canons:
            profile["target_ids"].append(pid)
            profile["target_titles"][str(pid)] = title
            save_state()
        await event.reply(f"🎯 <b>{h(title)}</b> টার্গেট হিসেবে সেট হয়েছে!", buttons=[[Button.inline("🎛️ ড্যাশবোর্ড", f"home:{prof_key}".encode())]])

@bot_client.on(events.NewMessage(pattern=r"^/login(?:@[A-Za-z0-9_]+)?$"))
async def bot_login_cmd_handler(event):
    if event.out or not _is_command_target_and_fresh(event):
        return
    if not event.is_private:
        await event.reply(
            "🔐 নিরাপত্তার স্বার্থে অ্যাকাউন্ট লগইন কেবল বটের ইনবক্সে করতে হয়।",
            buttons=[[Button.url("📲 ইনবক্সে কানেক্ট করুন", get_bot_login_url())]],
        )
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    await start_inbot_login_prompt(event.reply, event.sender_id, prof_key)

@bot_client.on(events.NewMessage(pattern=r"^/id(?:@[A-Za-z0-9_]+)?$"))
async def bot_id_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    chat = await event.get_chat()
    pid = normalize_peer_id(chat, event.chat_id)
    title = getattr(chat, "title", None) or getattr(chat, "first_name", "") or str(pid)
    await event.reply(
        f"🆔 <b>চ্যাট তথ্য:</b>\n"
        f"• নাম: <b>{h(title)}</b>\n"
        f"• Chat Peer ID: <code>{pid}</code>\n"
        f"• Sender ID: <code>{event.sender_id}</code>"
    )

@bot_client.on(events.NewMessage(pattern=r"^/stop(?:@[A-Za-z0-9_]+)?$"))
async def bot_stop_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    stopped, matched_key = trigger_sync_stop(prof_key, getattr(event, "sender_id", None), event.chat_id)
    if stopped:
        await event.reply("🛑 <b>সিঙ্ক তাৎক্ষণিকভাবে বন্ধ করা হচ্ছে...</b>")
    else:
        await event.reply(
            "ℹ️ এই মুহূর্তে কোনো সিঙ্ক চলছে না।",
            buttons=[[Button.inline("🎛️ মূল ড্যাশবোর্ড", f"home:{matched_key}".encode())]],
        )

@bot_client.on(events.NewMessage(pattern=r"^/(findlinks|linkhunt|hunt)(?:@[A-Za-z0-9_]+)?$"))
async def bot_findlinks_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    sender_id = getattr(event, "sender_id", None) or event.chat_id
    await prompt_link_hunt(event.reply, sender_id, prof_key)

@bot_client.on(events.NewMessage(pattern=r"^/(limit|ratelimit|flood|health)(?:@[A-Za-z0-9_]+)?$"))
async def bot_ratelimit_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    acc_id = get_profile(prof_key).get("active_account_id")
    health_info = await inspect_account_health(acc_id, force_refresh=True)
    txt, btns = build_rate_limit_text_and_buttons(prof_key, health_info=health_info)
    await event.reply(txt, buttons=btns)

@bot_client.on(events.NewMessage(pattern=r"^/(joined|newgroups|autojoined)(?:@[A-Za-z0-9_]+)?$"))
async def bot_joined_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    txt, btns = build_auto_joined_page_text_and_buttons(prof_key, page=0)
    await event.reply(txt, buttons=btns)

@bot_client.on(events.NewMessage(pattern=r"^/(users|usernames|members)(?:@[A-Za-z0-9_]+)?$"))
async def bot_users_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    sender_id = getattr(event, "sender_id", None) or event.chat_id
    await prompt_user_export_source(event.reply, sender_id, prof_key, page=0)

@bot_client.on(events.NewMessage(pattern=r"^/(muteall|unmuteall)(?:@[A-Za-z0-9_]+)?$"))
async def bot_muteall_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    mute = event.pattern_match.group(1).lower() == "muteall"
    prof_key, _ = await resolve_profile_key_from_chat(event)
    acc_id = get_profile(prof_key).get("active_account_id")
    if prof_key in active_bulk_tools:
        await event.reply("⚠️ একটি টুল কাজ ইতিমধ্যেই চলছে, অনুগ্রহ করে একটু অপেক্ষা করুন।")
        return
    icon = "🔇" if mute else "🔊"
    status_msg = await event.reply(f"{icon} <b>সব গ্রুপ ও চ্যানেল {'মিউট' if mute else 'আনমিউট'} করা হচ্ছে...</b>")
    active_bulk_tools[prof_key] = asyncio.create_task(
        run_bulk_mute_all_task(prof_key, acc_id, mute, event.chat_id, status_msg.id)
    )

@bot_client.on(events.NewMessage(pattern=r"^/(cleanbanned|banned)(?:@[A-Za-z0-9_]+)?$"))
async def bot_cleanbanned_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    if prof_key in active_bulk_tools:
        await event.reply("⚠️ একটি টুল কাজ ইতিমধ্যেই চলছে, অনুগ্রহ করে একটু অপেক্ষা করুন।")
        return
    status_msg = await event.reply("🧹 <b>ব্যানড ও নষ্ট গ্রুপ চেক করে ডিলিট করা হচ্ছে...</b>")
    active_bulk_tools[prof_key] = asyncio.create_task(
        run_banned_cleanup_task(prof_key, event.chat_id, status_msg.id)
    )

@bot_client.on(events.NewMessage(pattern=r"^/(leaveempty|leavezero)(?:@[A-Za-z0-9_]+)?$"))
async def bot_leavezero_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    acc_id = get_profile(prof_key).get("active_account_id")
    if prof_key in active_bulk_tools:
        await event.reply("⚠️ একটি টুল কাজ ইতিমধ্যেই চলছে, অনুগ্রহ করে একটু অপেক্ষা করুন।")
        return
    status_msg = await event.reply("🗑️ <b>০-ভিডিও গ্রুপগুলো খুঁজে লিভ করা হচ্ছে...</b>")
    active_bulk_tools[prof_key] = asyncio.create_task(
        run_zero_video_cleanup_task(prof_key, acc_id, event.chat_id, status_msg.id)
    )

@bot_client.on(events.NewMessage(pattern=r"^/(stats|tools)(?:@[A-Za-z0-9_]+)?$"))
async def bot_stats_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    txt, btns = build_tools_and_stats_text_and_buttons(prof_key)
    await event.reply(txt, buttons=btns)

@bot_client.on(events.NewMessage(pattern=r"^/dlmode(?:@[A-Za-z0-9_]+)?$"))
async def bot_dlmode_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    await event.reply(get_settings_text(prof_key), buttons=get_settings_buttons(prof_key))

@bot_client.on(events.NewMessage(pattern=r"^/(filter|filters)(?:@[A-Za-z0-9_]+)?$"))
async def bot_filter_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    txt, btns = build_filter_menu_text_and_buttons(prof_key)
    await event.reply(txt, buttons=btns)

@bot_client.on(events.NewMessage(pattern=r"^/(cleanlt50|leavelt50|clean50)(?:@[A-Za-z0-9_]+)?$"))
async def bot_cleanlt50_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    acc_id = get_profile(prof_key).get("active_account_id")
    if prof_key in active_bulk_tools:
        await event.reply("⚠️ একটি টুল কাজ ইতিমধ্যেই চলছে, অনুগ্রহ করে একটু অপেক্ষা করুন।")
        return
    status_msg = await event.reply("🗑️ <b>৫০-টার কম ভিডিও থাকা গ্রুপগুলো খুঁজে ডিলিট করা হচ্ছে...</b>")
    active_bulk_tools[prof_key] = asyncio.create_task(
        run_low_video_cleanup_task(prof_key, acc_id, 50, event.chat_id, status_msg.id)
    )

@bot_client.on(events.NewMessage(pattern=r"^/(clonegroups|transfergroups|joincopy)(?:@[A-Za-z0-9_]+)?$"))
async def bot_clonegroups_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    sender_id = getattr(event, "sender_id", None) or event.chat_id
    txt, btns = build_group_clone_menu_text_and_buttons(prof_key, sender_id=sender_id)
    await event.reply(txt, buttons=btns)

@bot_client.on(events.NewMessage(pattern=r"^/backup(?:@[A-Za-z0-9_]+)?$"))
async def bot_backup_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    if not event.is_private:
        await event.reply("⚠️ নিরাপত্তার জন্য ব্যাকআপ কমান্ডটি বটের প্রাইভেট ইনবক্সে ব্যবহার করুন।")
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    sender_id = getattr(event, "sender_id", None) or event.chat_id
    _clear_pending_prompts(sender_id)
    await send_state_backup_to_chat(event.chat_id, prof_key)

@bot_client.on(events.NewMessage(pattern=r"^/restore(?:@[A-Za-z0-9_]+)?$"))
async def bot_restore_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    if not event.is_private:
        await event.reply("⚠️ নিরাপত্তার জন্য রিস্টোর কমান্ডটি বটের প্রাইভেট ইনবক্সে ব্যবহার করুন।")
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    sender_id = getattr(event, "sender_id", None) or event.chat_id
    _clear_pending_prompts(sender_id, keep="backup")
    pending_backups[sender_id] = {"prof_key": prof_key, "created_at": time.monotonic()}
    await event.reply(
        "📥 <b>বট ব্যাকআপ রিস্টোর</b>\n\n"
        "আগে নেওয়া আপনার <code>telegram_forwarder_backup_*.json</code> ফাইলটি এখানে পাঠান (অথবা <code>TFB1:...</code> রিস্টোর টোকেন পেস্ট করুন):\n"
        "<i>ফাইলটি প্রসেস হওয়ার সাথে সাথেই সব অ্যাকাউন্ট ও সেটিংস চালু হয়ে যাবে।</i>",
        buttons=[[Button.inline("❌ বাতিল করুন", f"bkp_can:{prof_key}".encode())]],
    )

@bot_client.on(events.NewMessage(pattern=r"^/(keyword|kw)(?:@[A-Za-z0-9_]+)?$"))
async def bot_keyword_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    txt, btns = build_kw_menu_text_and_buttons(prof_key)
    await event.reply(txt, buttons=btns)

@bot_client.on(events.NewMessage(pattern=r"^/audit(?:@[A-Za-z0-9_]+)?$"))
async def bot_audit_cmd_handler(event):
    if event.out or not await is_operator_authorized(event):
        return
    prof_key, _ = await resolve_profile_key_from_chat(event)
    acc_id = get_profile(prof_key).get("active_account_id")
    if prof_key in active_bulk_tools:
        await event.reply("⚠️ একটি টুল কাজ ইতিমধ্যেই চলছে, অনুগ্রহ করে একটু অপেক্ষা করুন।")
        return
    status_msg = await event.reply("🔍 <b>সব সোর্স গ্রুপের ভিডিও ধরন ও ফিল্টার অডিট করা হচ্ছে...</b>")
    active_bulk_tools[prof_key] = asyncio.create_task(
        run_source_video_audit_task(prof_key, acc_id, event.chat_id, status_msg.id)
    )

# ==================== OTP SIGN-IN HELPER & BOT CALLBACK HANDLER ====================

async def _submit_otp_sign_in(uid: int, st: dict, code: str, chat_id: int, cb_event=None):
    """Shared OTP verification flow for both inline numpad and typed OTP codes."""
    if st.get("verifying"):
        if cb_event is not None:
            await cb_event.answer("⏳ কোড যাচাই চলছে, একটু অপেক্ষা করুন...", alert=False)
        return
    st["verifying"] = True
    if cb_event is not None:
        await cb_event.answer("⏳ যাচাই করা হচ্ছে...", alert=False)

    tmp = st.get("client")
    prof_key = st.get("prof_key", str(chat_id))

    async def _reply_or_edit(msg: str, buttons=None):
        if cb_event is not None:
            await safe_edit_message(cb_event, msg, buttons=buttons)
        else:
            await bot_client.send_message(chat_id, msg, buttons=buttons)

    if tmp is None:
        pending_logins.pop(uid, None)
        await _reply_or_edit(
            "⏰ লগইন সেশন পাওয়া যায়নি বা মেয়াদ শেষ হয়েছে। আবার চেষ্টা করুন।",
            buttons=[[Button.inline("📲 আবার চেষ্টা করুন", f"login:{prof_key}".encode())]],
        )
        st["verifying"] = False
        return

    try:
        await tmp.sign_in(phone=st["phone"], code=code, phone_code_hash=st["hash"])
        if cb_event is not None:
            await safe_edit_message(cb_event, "✅ ভেরিফিকেশন সফল! গ্রুপসমূহ লোড হচ্ছে...")
        await complete_inbot_login(uid, st, chat_id)
    except SessionPasswordNeededError:
        st["step"] = "WAIT_2FA"
        await _reply_or_edit(
            "🔒 <b>আপনার অ্যাকাউন্টে 2-Step Verification পাসওয়ার্ড চালু আছে!</b>\n\n"
            "এখন চ্যাটে আপনার 2FA পাসওয়ার্ডটি লিখে পাঠান (পড়ার সাথে সাথে নিরাপত্তার জন্য মেসেজটি মুছে ফেলা হবে):",
            buttons=[[Button.inline("❌ বাতিল", b"num:cancel")]],
        )
    except PhoneCodeInvalidError:
        st["digits"] = ""
        await _reply_or_edit(
            "❌ <b>কোডটি ভুল ছিল!</b> আবার সঠিক কোড চাপুন:\n\n"
            + build_numpad_text("", st["phone"], st.get("delivery_note", ""), code_len=st.get("code_len")),
            buttons=build_numpad_buttons("", prof_key),
        )
    except PhoneCodeExpiredError:
        try:
            await tmp.disconnect()
        except Exception:
            pass
        pending_logins.pop(uid, None)
        await _reply_or_edit(
            "⏰ কোডের মেয়াদ শেষ হয়েছে। আবার '📲 অ্যাকাউন্ট কানেক্ট করুন' চাপুন।",
            buttons=[[Button.inline("📲 আবার চেষ্টা করুন", f"login:{prof_key}".encode())]],
        )
    except FloodWaitError as fl:
        wait_txt = format_duration_bn(fl.seconds)
        if fl.seconds > 60:
            try:
                await tmp.disconnect()
            except Exception:
                pass
            pending_logins.pop(uid, None)
        await _reply_or_edit(
            f"⏳ <b>টেলিগ্রাম লগইন রেট-লিমিট!</b>\n\n"
            f"বারবার কোড দেওয়ার কারণে টেলিগ্রাম <code>{h(wait_txt)}</code> অপেক্ষা করতে বলেছে।\n\n"
            f"💡 চাইলে অপেক্ষা করে আবার চেষ্টা করুন অথবা নিচের <b>📷 QR কোড</b> দিয়ে সাথে সাথে লগইন করুন।",
            buttons=[
                [Button.inline("📷 QR কোড দিয়ে কানেক্ট করুন", f"qr_login:{prof_key}".encode())],
                [Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode())],
            ],
        )
    except Exception as e:
        await _reply_or_edit(
            f"❌ লগইন সমস্যা: <code>{h(e)}</code>",
            buttons=[[Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_key}".encode())]],
        )
    finally:
        st["verifying"] = False

@bot_client.on(events.CallbackQuery)
async def bot_callback_handler(event):
    raw_data = event.data.decode("utf-8", errors="ignore")
    if _is_duplicate_callback(event, raw_data):
        try:
            await event.answer()
        except Exception:
            pass
        return
    if not await is_operator_authorized(event):
        await event.answer("⚠️ শুধুমাত্র অ্যাডমিন বা অনুমোদিত ব্যবহারকারী এটি নিয়ন্ত্রণ করতে পারবেন!", alert=True)
        return

    # 1. Handle Inline Login Numpad & Cancel across any step
    if raw_data.startswith("num:"):
        uid = event.sender_id
        st = pending_logins.get(uid)
        action = raw_data.split(":", 1)[1]

        if action == "cancel":
            if st and st.get("client"):
                try:
                    await st["client"].disconnect()
                except Exception:
                    pass
            prof_k = st.get("prof_key", str(event.chat_id)) if st else str(event.chat_id)
            pending_logins.pop(uid, None)
            await event.answer("❌ বাতিল করা হয়েছে", alert=False)
            try:
                clr_msg = await bot_client.send_message(event.chat_id, "❌ বাতিল করা হয়েছে।", buttons=Button.clear())
                await asyncio.sleep(0.2)
                await clr_msg.delete()
            except Exception:
                pass
            await safe_edit_message(event, "❌ অ্যাকাউন্ট লগইন বাতিল করা হয়েছে।", buttons=[[Button.inline("🔙 ড্যাশবোর্ড", f"home:{prof_k}".encode())]])
            return

        if not st or st.get("step") != "WAIT_OTP":
            await event.answer("⚠️ লগইন সেশন শেষ হয়ে গেছে। আবার /login দিন।", alert=True)
            return

        if action == "resend":
            await event.answer("🔄 SMS/কল-এ পুনরায় কোড পাঠানো হচ্ছে...", alert=False)
            try:
                resent = await st["client"](functions.auth.ResendCodeRequest(st["phone"], st["hash"]))
                st["hash"] = resent.phone_code_hash
                st["delivery_note"] = describe_sent_code(resent)
                st["code_len"] = get_sent_code_length(resent)
                st["digits"] = ""
                await safe_edit_message(
                    event,
                    build_numpad_text("", st["phone"], st["delivery_note"], code_len=st["code_len"]),
                    buttons=build_numpad_buttons("", st["prof_key"]),
                )
            except Exception as re_err:
                logger.warning(f"ResendCode failed for {st.get('phone')}: {re_err}")
                await safe_edit_message(
                    event,
                    f"⚠️ পুনরায় কোড পাঠানো যায়নি: <code>{h(re_err)}</code>\n\n"
                    f"💡 <b>সমাধান:</b> কোনো SMS ছাড়াই নিচের <b>📷 QR কোড দিয়ে কানেক্ট</b> বাটনে চাপ দিয়ে ৩ সেকেন্ডে কানেক্ট করুন!",
                    buttons=[
                        [Button.inline("📷 QR কোড দিয়ে কানেক্ট (সবচেয়ে সহজ)", f"qr_login:{st['prof_key']}".encode())],
                        [Button.inline("❌ বাতিল", b"num:cancel")],
                    ],
                )
            return

        if action == "del":
            st["digits"] = st["digits"][:-1]
            await event.answer()
            await safe_edit_message(event, build_numpad_text(st["digits"], st["phone"], st.get("delivery_note", ""), code_len=st.get("code_len")), buttons=build_numpad_buttons(st["digits"], st.get("prof_key", "")))
            return

        if action.isdigit():
            max_digits = max(6, int(st.get("code_len", 6) or 6))
            if len(st["digits"]) < max_digits:
                st["digits"] += action
                await event.answer()
                await safe_edit_message(event, build_numpad_text(st["digits"], st["phone"], st.get("delivery_note", ""), code_len=st.get("code_len")), buttons=build_numpad_buttons(st["digits"], st.get("prof_key", "")))
            else:
                await event.answer(f"{max_digits} ডিজিট পূর্ণ হয়েছে! ✅ কনফার্ম চাপুন।", alert=False)
            return

        if action == "ok":
            code = st["digits"]
            if len(code) < 5:
                await event.answer("⚠️ আগে ৫ বা ৬ ডিজিটের কোডটি চাপুন!", alert=True)
                return
            await _submit_otp_sign_in(uid, st, code, event.chat_id, cb_event=event)
            return

    if raw_data.startswith("qr_login:"):
        if not event.is_private:
            await event.answer("ইনবক্সে গিয়ে QR লগইন করুন!", alert=True)
            return
        prof_k = raw_data.split(":", 1)[1]
        await event.answer("📷 QR কোড তৈরি হচ্ছে...", alert=False)
        asyncio.create_task(run_qr_login_flow(event.sender_id, event.chat_id, prof_k))
        return

    if raw_data == "noop":
        await event.answer()
        return

    parts = raw_data.split(":")
    cmd = parts[0]
    prof_key = parts[1] if len(parts) > 1 else str(event.chat_id)
    cb_uid = getattr(event, "sender_id", None) or event.chat_id
    profile = get_profile(prof_key)

    if cmd == "home":
        _clear_pending_prompts(cb_uid)
        await event.answer()
        await safe_edit_message(event, get_main_menu_text(prof_key), buttons=get_main_menu_buttons(prof_key, is_private=event.is_private))
        return

    if cmd in ("ue_src", "ue_rfs"):
        force_ref = (cmd == "ue_rfs")
        pg = int(parts[2]) if (cmd == "ue_src" and len(parts) > 2 and parts[2].isdigit()) else 0
        acc_id = profile.get("active_account_id")
        if force_ref:
            await event.answer("🔄 সব গ্রুপ ও চ্যানেল রিফ্রেশ হচ্ছে...", alert=False)
        elif not acc_id or not dialog_caches.get(acc_id, {}).get("list"):
            await event.answer("👤 গ্রুপ তালিকা লোড হচ্ছে...", alert=False)
        else:
            await event.answer()
        async def _ue_edit(txt, buttons=None):
            return await safe_edit_message(event, txt, buttons=buttons)
        await prompt_user_export_source(_ue_edit, cb_uid, prof_key, page=pg, force_refresh=force_ref)
        return

    if cmd == "ue_ss":
        cid_str = parts[2] if len(parts) > 2 else ""
        src_val = int(cid_str) if cid_str.lstrip("-").isdigit() else cid_str
        acc_id = profile.get("active_account_id")
        s_title = profile.get("source_titles", {}).get(cid_str, "")
        if not s_title and acc_id:
            for d in dialog_caches.get(acc_id, {}).get("list", []):
                if str(d.get("id")) == cid_str or (cid_str.lstrip("-").isdigit() and to_canonical_id(d.get("id", 0)) == to_canonical_id(int(cid_str))):
                    s_title = d.get("title", "")
                    break
        s_title = s_title or cid_str
        pending_logins.pop(cb_uid, None)
        pending_link_hunts.pop(cb_uid, None)
        pending_user_exports[cb_uid] = {
            "prof_key": prof_key,
            "step": "WAIT_TARGET",
            "source": src_val,
            "source_title": s_title,
            "created_at": time.monotonic(),
        }
        await event.answer(f"📌 সোর্স নির্বাচিত: {s_title[:20]}", alert=False)
        async def _ue_edit_tgt(txt, buttons=None):
            return await safe_edit_message(event, txt, buttons=buttons)
        await prompt_user_export_target(_ue_edit_tgt, cb_uid, prof_key, page=0)
        return

    if cmd == "ue_tgt":
        pg = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        await event.answer()
        async def _ue_edit_tgt2(txt, buttons=None):
            return await safe_edit_message(event, txt, buttons=buttons)
        await prompt_user_export_target(_ue_edit_tgt2, cb_uid, prof_key, page=pg)
        return

    if cmd == "ue_st":
        tid_str = parts[2] if len(parts) > 2 else ""
        st_ue = pending_user_exports.pop(cb_uid, None)
        if not st_ue or not st_ue.get("source"):
            await event.answer("⚠️ সেশন মেয়াদোত্তীর্ণ — আবার সোর্স গ্রুপ সিলেক্ট করুন।", alert=True)
            async def _ue_edit_re(txt, buttons=None):
                return await safe_edit_message(event, txt, buttons=buttons)
            await prompt_user_export_source(_ue_edit_re, cb_uid, prof_key, page=0)
            return
        exp_state = get_active_user_export(prof_key)
        if exp_state.get("running"):
            await event.answer("⚠️ ইতিমধ্যেই একটি ইউজার সংগ্রহ চলছে!", alert=True)
            return
        tgt_val = int(tid_str) if tid_str.lstrip("-").isdigit() else tid_str
        tgt_title = profile.get("target_titles", {}).get(tid_str, "")
        acc_id = profile.get("active_account_id")
        if not tgt_title and acc_id:
            for d in dialog_caches.get(acc_id, {}).get("list", []):
                if str(d.get("id")) == tid_str:
                    tgt_title = d.get("title", "")
                    break
        tgt_title = tgt_title or tid_str
        await event.answer("👤 ইউজারনেম সংগ্রহ শুরু হচ্ছে...")
        status_msg = await safe_edit_message(
            event,
            f"👤 <b>ইউজারনেম ও নম্বর সংগ্রহ শুরু হচ্ছে...</b>\n"
            f"📂 <b>সোর্স:</b> {h(st_ue.get('source_title', ''))}\n"
            f"🎯 <b>টার্গেট:</b> {h(tgt_title)}",
            buttons=[[Button.inline("🛑 থামান", f"ue_stp:{prof_key}".encode())]],
        )
        msg_id = status_msg.id if status_msg else event.message_id
        exp_state["task"] = asyncio.create_task(
            run_user_export(
                prof_key, acc_id, st_ue["source"], st_ue.get("source_title", ""),
                tgt_val, tgt_title, event.chat_id, msg_id,
            )
        )
        return

    if cmd == "ue_stp":
        stopped, _ = trigger_user_export_stop(prof_key, cb_uid)
        if stopped:
            await event.answer("🛑 থামানো হচ্ছে ও সংগৃহীত লিস্ট পাঠানো হচ্ছে...", alert=False)
        else:
            await event.answer("এই মুহূর্তে কোনো ইউজার সংগ্রহ চলছে না।", alert=True)
        return

    if cmd == "ue_can":
        pending_user_exports.pop(cb_uid, None)
        await event.answer("❌ বাতিল করা হয়েছে")
        await safe_edit_message(event, get_main_menu_text(prof_key), buttons=get_main_menu_buttons(prof_key, is_private=event.is_private))
        return

    if cmd == "rl":
        _clear_pending_prompts(cb_uid)
        acc_id = profile.get("active_account_id")
        await event.answer("🔄 রেট-লিমিট ও অ্যাকাউন্ট হেলথ চেক হচ্ছে...", alert=False)
        health_info = await inspect_account_health(acc_id, force_refresh=True)
        txt, btns = build_rate_limit_text_and_buttons(prof_key, health_info=health_info)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "rl_sb":
        acc_id = profile.get("active_account_id")
        await event.answer("🛡️ @SpamBot এর সাথে লাইভ যাচাই করা হচ্ছে...", alert=False)
        _, sb_note = await check_spambot_live(acc_id)
        health_info = await inspect_account_health(acc_id, force_refresh=False)
        txt, btns = build_rate_limit_text_and_buttons(prof_key, health_info=health_info, spambot_note=sb_note)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "rl_grp":
        _clear_pending_prompts(cb_uid)
        acc_id = profile.get("active_account_id")
        await event.answer("🧪 গ্রুপ/পেজ খোলার সমস্যা লাইভ যাচাই করা হচ্ছে...", alert=False)
        health_info, sb_note, grp_note = await probe_group_creation_status(acc_id)
        txt, btns = build_rate_limit_text_and_buttons(
            prof_key, health_info=health_info, spambot_note=sb_note, group_probe_note=grp_note
        )
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "aj_pg":
        _clear_pending_prompts(cb_uid)
        pg = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        await render_auto_joined_page(event, prof_key, page=pg)
        return

    if cmd == "aj_tog":
        pg = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        new_val = not profile.get("auto_join_links", True)
        profile["auto_join_links"] = new_val
        save_state()
        toast = "🟢 সোর্স অটো-জয়েন চালু হয়েছে!" if new_val else "🔴 সোর্স অটো-জয়েন বন্ধ করা হয়েছে!"
        await render_auto_joined_page(event, prof_key, page=pg, toast=toast)
        return

    if cmd == "aj_clr":
        profile["auto_joined_groups"] = []
        save_state()
        await render_auto_joined_page(event, prof_key, page=0, toast="🗑️ নতুন জয়েন করা গ্রুপ তালিকা খালি করা হয়েছে!")
        return

    if cmd == "aj_src":
        cid = _safe_int(parts[2] if len(parts) > 2 else None)
        if cid is None:
            await event.answer("⚠️ অবৈধ গ্রুপ ডাটা!", alert=True)
            return
        pg = max(0, _safe_int(parts[3] if len(parts) > 3 else None, 0) or 0)
        canon = to_canonical_id(cid)
        src_ids = profile.get("source_ids", [])
        src_titles = profile.get("source_titles", {})
        existing = [x for x in src_ids if to_canonical_id(x) == canon]
        if existing:
            for ex in existing:
                src_ids.remove(ex)
                src_titles.pop(str(ex), None)
            toast = "➖ সোর্স গ্রুপ থেকে বাদ দেওয়া হয়েছে!"
        else:
            title = str(cid)
            for aj in profile.get("auto_joined_groups", []):
                if to_canonical_id(aj.get("id", 0)) == canon and aj.get("title"):
                    title = aj["title"]
                    break
            src_ids.append(cid)
            src_titles[str(cid)] = title
            toast = f"✅ {title[:18]} সোর্স হিসেবে যুক্ত!"
        profile["source_ids"] = src_ids
        profile["source_titles"] = src_titles
        save_state()
        await render_auto_joined_page(event, prof_key, page=pg, toast=toast)
        return

    if cmd in ("hunt", "hl", "h_scan"):
        force_ref = (cmd == "h_scan")
        pg = int(parts[2]) if (cmd == "hl" and len(parts) > 2 and parts[2].isdigit()) else 0
        acc_id = profile.get("active_account_id")
        if force_ref:
            await event.answer("🔄 আপনার জয়েন করা সব গ্রুপ ও চ্যানেল রিফ্রেশ হচ্ছে...", alert=False)
        elif not acc_id or not dialog_caches.get(acc_id, {}).get("list"):
            await event.answer("🔍 সব গ্রুপ ও চ্যানেল তালিকা লোড হচ্ছে...", alert=False)
        else:
            await event.answer()
        async def _edit_or_send(txt, buttons=None):
            return await safe_edit_message(event, txt, buttons=buttons)
        await prompt_link_hunt(_edit_or_send, cb_uid, prof_key, page=pg, force_refresh=force_ref)
        return

    if cmd == "hc":
        pending_link_hunts.pop(cb_uid, None)
        await event.answer("❌ বাতিল করা হয়েছে")
        await safe_edit_message(event, get_main_menu_text(prof_key), buttons=get_main_menu_buttons(prof_key, is_private=event.is_private))
        return

    if cmd == "hs":
        stopped, _ = trigger_hunt_stop(prof_key, cb_uid)
        if stopped:
            await event.answer("🛑 থামানো হচ্ছে ও রিপোর্ট তৈরি হচ্ছে...", alert=False)
        else:
            await event.answer("কোনো লিংক খোঁজার কাজ চলছে না।", alert=True)
        return

    if cmd == "hp":
        pending_link_hunts.pop(cb_uid, None)
        hunt_state = get_active_hunt(prof_key)
        if hunt_state.get("running"):
            await event.answer("⚠️ ইতিমধ্যেই একটি লিংক খোঁজার কাজ চলছে!", alert=True)
            return
        cid = parts[2] if len(parts) > 2 else ""
        acc_id = profile.get("active_account_id")
        await event.answer("🔍 লিংক খোঁজা শুরু হচ্ছে...")
        status_msg = await safe_edit_message(
            event,
            "🔍 <b>লিংক খোঁজা শুরু হচ্ছে...</b>",
            buttons=[[Button.inline("🛑 থামান", f"hs:{prof_key}".encode())]],
        )
        msg_id = status_msg.id if status_msg else event.message_id
        hunt_state["task"] = asyncio.create_task(run_link_hunter(prof_key, acc_id, cid, event.chat_id, msg_id))
        return

    if cmd == "tools":
        _clear_pending_prompts(cb_uid)
        await event.answer()
        txt, btns = build_tools_and_stats_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "mkgrp_menu":
        _clear_pending_prompts(cb_uid)
        await event.answer()
        txt, btns = build_batch_group_creator_menu(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "mkgrp_pre":
        _clear_pending_prompts(cb_uid, keep="filter")
        pending_filter_inputs[cb_uid] = {"prof_key": prof_key, "mode": "grp_prefix", "created_at": time.monotonic()}
        cur_pre = str(profile.get("batch_group_prefix", "Group") or "Group")
        await event.answer()
        await safe_edit_message(
            event,
            "🏷️ <b>অটো গ্রুপের নাম প্রিফিক্স সেট করুন</b>\n\n"
            f"বর্তমান প্রিফিক্স: <code>{h(cur_pre)}</code>\n"
            "এখন চ্যাটে নতুন নাম লিখে পাঠান (যেমন: <code>Video Hub</code> বা <code>Group</code>)।\n"
            "বট প্রতিটির শেষে ক্রমিক নম্বর যোগ করবে (যেমন: <code>Video Hub 1</code> … <code>Video Hub 20</code>):",
            buttons=[[Button.inline("❌ বাতিল করুন", f"mkgrp_menu:{prof_key}".encode())]],
        )
        return

    if cmd == "mkgrp_rst":
        st_mc = get_active_group_creator(prof_key)
        if st_mc.get("running"):
            await event.answer("⚠️ এখন গ্রুপ তৈরি চলছে! শেষ হলে রিসেট করুন।", alert=True)
            return
        profile["batch_group_seq"] = 0
        save_state()
        await event.answer("♻️ নম্বর ১ থেকে শুরু করার জন্য রিসেট করা হয়েছে!", alert=False)
        txt, btns = build_batch_group_creator_menu(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "mkgrp_stp":
        st_mc = get_active_group_creator(prof_key)
        st_mc["should_stop"] = True
        t_mc = st_mc.get("task")
        if t_mc and not t_mc.done():
            t_mc.cancel()
        await event.answer("🛑 গ্রুপ তৈরি থামানো হচ্ছে...", alert=False)
        return

    if cmd == "mkgrp_go":
        _clear_pending_prompts(cb_uid)
        st_mc = get_active_group_creator(prof_key)
        if st_mc.get("running") and st_mc.get("task") and not st_mc["task"].done():
            await event.answer("⚠️ ইতিমধ্যেই ২০টি গ্রুপ তৈরি চলছে, অনুগ্রহ করে অপেক্ষা করুন!", alert=True)
            return
        acc_id = profile.get("active_account_id")
        if not acc_id or acc_id not in user_clients:
            await event.answer("⚠️ গ্রুপ তৈরি করতে আগে টেলিগ্রাম অ্যাকাউন্ট কানেক্ট করুন!", alert=True)
            return
        cur_seq = max(0, _safe_int(profile.get("batch_group_seq", 0), 0) or 0)
        s_num, e_num = cur_seq + 1, cur_seq + BATCH_GROUP_COUNT
        await event.answer(f"🏗️ {s_num} থেকে {e_num} পর্যন্ত ২০টি গ্রুপ তৈরি শুরু হচ্ছে...", alert=False)
        status_msg = await safe_edit_message(
            event,
            f"🏗️ <b>অটো গ্রুপ তৈরি শুরু হচ্ছে ({s_num}–{e_num})...</b>\n\n⏳ অনুগ্রহ করে অপেক্ষা করুন (রেট-লিমিট এড়াতে প্রতি গ্রুপে ছোট বিরতি থাকবে)...",
            buttons=[[Button.inline("🛑 থামান (Stop)", f"mkgrp_stp:{prof_key}".encode())]],
        )
        msg_id = status_msg.id if status_msg else event.message_id
        st_mc["task"] = asyncio.create_task(
            run_batch_group_create_task(prof_key, acc_id, event.chat_id, msg_id)
        )
        return

    if cmd == "aud_src":
        _clear_pending_prompts(cb_uid)
        if prof_key in active_bulk_tools:
            await event.answer("⚠️ একটি কাজ ইতিমধ্যেই চলছে, একটু অপেক্ষা করুন!", alert=True)
            return
        acc_id = profile.get("active_account_id")
        await event.answer("🔍 সোর্স ভিডিও অডিট শুরু হচ্ছে...", alert=False)
        status_msg = await safe_edit_message(
            event,
            "🔍 <b>সব সোর্স গ্রুপের ভিডিও ধরন ও ফিল্টার অডিট করা হচ্ছে...</b>",
        )
        msg_id = status_msg.id if status_msg else event.message_id
        active_bulk_tools[prof_key] = asyncio.create_task(
            run_source_video_audit_task(prof_key, acc_id, event.chat_id, msg_id)
        )
        return

    if cmd == "bkp_exp":
        _clear_pending_prompts(cb_uid)
        if not getattr(event, "is_private", True):
            await event.answer("⚠️ নিরাপত্তার জন্য বটের প্রাইভেট ইনবক্স থেকে ব্যাকআপ নিন!", alert=True)
            return
        await event.answer("💾 ব্যাকআপ ফাইল তৈরি হচ্ছে...", alert=False)
        await send_state_backup_to_chat(event.chat_id, prof_key)
        return

    if cmd == "bkp_imp":
        if not getattr(event, "is_private", True):
            await event.answer("⚠️ নিরাপত্তার জন্য বটের প্রাইভেট ইনবক্সে গিয়ে রিস্টোর করুন!", alert=True)
            return
        _clear_pending_prompts(cb_uid, keep="backup")
        pending_backups[cb_uid] = {"prof_key": prof_key, "created_at": time.monotonic()}
        await event.answer()
        await safe_edit_message(
            event,
            "📥 <b>বট ব্যাকআপ রিস্টোর</b>\n\n"
            "এখন চ্যাটে আপনার আগে সেভ করা <code>telegram_forwarder_backup_*.json</code> ফাইলটি পাঠান (অথবা <code>TFB1:...</code> টোকেন পেস্ট করুন):",
            buttons=[[Button.inline("❌ বাতিল করুন", f"bkp_can:{prof_key}".encode())]],
        )
        return

    if cmd == "bkp_can":
        pending_backups.pop(cb_uid, None)
        await event.answer("❌ রিস্টোর বাতিল হয়েছে")
        txt, btns = build_tools_and_stats_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "mute_all":
        mute = (len(parts) > 2 and parts[2] == "1")
        if prof_key in active_bulk_tools:
            await event.answer("⚠️ একটি কাজ ইতিমধ্যেই চলছে, একটু অপেক্ষা করুন!", alert=True)
            return
        acc_id = profile.get("active_account_id")
        icon = "🔇" if mute else "🔊"
        action_bn = "মিউট" if mute else "আনমিউট"
        await event.answer(f"{icon} সব গ্রুপ {action_bn} করা শুরু হচ্ছে...", alert=False)
        status_msg = await safe_edit_message(
            event,
            f"{icon} <b>সব গ্রুপ ও চ্যানেল {action_bn} করা হচ্ছে...</b>\nঅপেক্ষা করুন...",
        )
        msg_id = status_msg.id if status_msg else event.message_id
        active_bulk_tools[prof_key] = asyncio.create_task(
            run_bulk_mute_all_task(prof_key, acc_id, mute, event.chat_id, msg_id)
        )
        return

    if cmd == "clean_ban":
        if prof_key in active_bulk_tools:
            await event.answer("⚠️ একটি কাজ ইতিমধ্যেই চলছে, একটু অপেক্ষা করুন!", alert=True)
            return
        await event.answer("🧹 ব্যানড গ্রুপ চেক করা হচ্ছে...", alert=False)
        status_msg = await safe_edit_message(event, "🧹 <b>ব্যানড ও অকার্যকর গ্রুপ চেক করে ডিলিট করা হচ্ছে...</b>")
        msg_id = status_msg.id if status_msg else event.message_id
        active_bulk_tools[prof_key] = asyncio.create_task(
            run_banned_cleanup_task(prof_key, event.chat_id, msg_id)
        )
        return

    if cmd == "leave_zero":
        if prof_key in active_bulk_tools:
            await event.answer("⚠️ একটি কাজ ইতিমধ্যেই চলছে, একটু অপেক্ষা করুন!", alert=True)
            return
        acc_id = profile.get("active_account_id")
        await event.answer("🗑️ ০-ভিডিও গ্রুপ স্ক্যান শুরু হচ্ছে...", alert=False)
        status_msg = await safe_edit_message(event, "🗑️ <b>ভিডিও নেই এমন গ্রুপগুলো খুঁজে লিভ করা হচ্ছে...</b>")
        msg_id = status_msg.id if status_msg else event.message_id
        active_bulk_tools[prof_key] = asyncio.create_task(
            run_zero_video_cleanup_task(prof_key, acc_id, event.chat_id, msg_id)
        )
        return

    if cmd == "clean_lt":
        if prof_key in active_bulk_tools:
            await event.answer("⚠️ একটি কাজ ইতিমধ্যেই চলছে, একটু অপেক্ষা করুন!", alert=True)
            return
        min_v = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 50
        acc_id = profile.get("active_account_id")
        await event.answer(f"🗑️ <{min_v} ভিডিও গ্রুপ স্ক্যান শুরু হচ্ছে...", alert=False)
        status_msg = await safe_edit_message(
            event,
            f"🗑️ <b>{min_v}-টার কম ভিডিও আছে এমন গ্রুপগুলো খুঁজে ডিলিট/লিভ করা হচ্ছে...</b>\n"
            f"🛡️ <i>আপনার টার্গেট গ্রুপগুলো নিরাপদ থাকবে।</i>",
        )
        msg_id = status_msg.id if status_msg else event.message_id
        active_bulk_tools[prof_key] = asyncio.create_task(
            run_low_video_cleanup_task(prof_key, acc_id, min_v, event.chat_id, msg_id)
        )
        return

    if cmd == "flt":
        _clear_pending_prompts(cb_uid)
        await event.answer()
        txt, btns = build_filter_menu_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "f_can":
        pending_filter_inputs.pop(cb_uid, None)
        await event.answer("❌ কাস্টম ইনপুট বাতিল হয়েছে")
        txt, btns = build_filter_menu_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "f_dur":
        sec = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        profile["min_duration_sec"] = sec
        save_state()
        lbl = format_filter_duration_label(sec)
        await event.answer(f"⏱️ মিনিমাম ডিউরেশন: {lbl}")
        txt, btns = build_filter_menu_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "f_c_dur":
        _clear_pending_prompts(cb_uid, keep="filter")
        field = parts[2] if len(parts) > 2 else "min"
        pending_filter_inputs[cb_uid] = {
            "prof_key": prof_key,
            "mode": "dur",
            "field": field,
            "created_at": time.monotonic(),
        }
        await event.answer()
        kind_bn = "মিনিমাম (সর্বনিম্ন)" if field == "min" else "ম্যাক্সিমাম (সর্বোচ্চ)"
        await safe_edit_message(
            event,
            f"✍️ <b>নিজের মতো {kind_bn} ভিডিও সময় সেট করুন</b>\n\n"
            f"এখন চ্যাটে সময় লিখে পাঠান। যেকোনো ফরম্যাটে লিখতে পারবেন:\n"
            f"• <code>45</code> বা <code>45s</code> → ৪৫ সেকেন্ড\n"
            f"• <code>1m</code> বা <code>2 মিনিট</code> → ১ বা ২ মিনিট\n"
            f"• <code>1:30</code> → ১ মিনিট ৩০ সেকেন্ড\n"
            f"• <code>0</code> → ফিল্টার বন্ধ (সব ভিডিও)",
            buttons=[[Button.inline("❌ বাতিল করুন", f"f_can:{prof_key}".encode())]],
        )
        return

    if cmd == "f_c_kw":
        _clear_pending_prompts(cb_uid, keep="filter")
        pending_filter_inputs[cb_uid] = {
            "prof_key": prof_key,
            "mode": "kw",
            "field": "blocked_keywords",
            "created_at": time.monotonic(),
        }
        cur_kw = ", ".join(profile.get("blocked_keywords") or []) or "কোনোটি সেট নেই"
        await event.answer()
        await safe_edit_message(
            event,
            f"🚫 <b>কীওয়ার্ড ব্লক ফিল্টার সেট করুন</b>\n\n"
            f"যেকোনো ভিডিওর ক্যাপশন বা ফাইলের নামে নিচের শব্দগুলোর কোনোটি থাকলে সেই ভিডিও স্বয়ংক্রিয়ভাবে বাদ (স্কিপ) যাবে।\n\n"
            f"📌 <b>বর্তমান ব্লক লিস্ট:</b> <code>{h(cur_kw)}</code>\n\n"
            f"✍️ এখন কমা (<code>,</code>) দিয়ে শব্দগুলো লিখে পাঠান (যেমন: <code>promo, 1xbet, vip, paid</code>) অথবা বন্ধ করতে <code>0</code> পাঠান:",
            buttons=[[Button.inline("❌ বাতিল করুন", f"f_can:{prof_key}".encode())]],
        )
        return

    if cmd == "kw_menu":
        _clear_pending_prompts(cb_uid)
        await event.answer()
        txt, btns = build_kw_menu_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "kw_tog":
        new_on = not profile.get("require_keywords_enabled", False)
        profile["require_keywords_enabled"] = new_on
        save_state()
        kws = profile.get("required_keywords") or []
        if new_on and not kws:
            _clear_pending_prompts(cb_uid, keep="filter")
            pending_filter_inputs[cb_uid] = {
                "prof_key": prof_key,
                "mode": "req_kw",
                "field": "required_keywords",
                "created_at": time.monotonic(),
            }
            await event.answer("🟢 কীওয়ার্ড অ্যাক্টিভ হয়েছে! এখন কীওয়ার্ড পাঠান।")
            await safe_edit_message(
                event,
                "🎯 <b>কীওয়ার্ড অ্যাক্টিভ হয়েছে! এখন কীওয়ার্ড লিখে পাঠান:</b>\n\n"
                "✍️ কমা (<code>,</code>) দিয়ে এক বা একাধিক কীওয়ার্ড লিখে পাঠান (যেমন: <code>bangla, comedy, viral</code>)।\n"
                "পাঠানোর সাথে সাথেই বট অটোমেটিক সব গ্রুপে খুঁজে ভিডিও ফরোয়ার্ড করবে এবং গ্রুপের নাম ও অ্যাড্রেস দিবে!",
                buttons=[[Button.inline("❌ বাতিল করুন", f"kw_menu:{prof_key}".encode())]],
            )
            return
        await event.answer("🟢 কীওয়ার্ড সার্চ/ফিল্টার অ্যাক্টিভ হয়েছে!" if new_on else "🔴 কীওয়ার্ড ফিল্টার বন্ধ হয়েছে!")
        txt, btns = build_kw_menu_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "kw_set":
        _clear_pending_prompts(cb_uid, keep="filter")
        pending_filter_inputs[cb_uid] = {
            "prof_key": prof_key,
            "mode": "req_kw",
            "field": "required_keywords",
            "created_at": time.monotonic(),
        }
        cur_req = ", ".join(profile.get("required_keywords") or []) or "কোনোটি সেট নেই"
        st_note = "🟢 <b>অ্যাক্টিভ</b> (লিখলেই অটো-সার্চ ও ফরোয়ার্ড শুরু হবে)" if profile.get("require_keywords_enabled", False) else "⚪ <b>অ্যাক্টিভ নয়</b>"
        await event.answer()
        await safe_edit_message(
            event,
            f"✍️ <b>খোঁজার জন্য কীওয়ার্ড লিখে পাঠান</b>\n\n"
            f"• <b>মোড:</b> {st_note}\n"
            f"• <b>বর্তমান কীওয়ার্ড:</b> <code>{h(cur_req)}</code>\n\n"
            f"এখন চ্যাটে কীওয়ার্ড লিখে পাঠান (একাধিক চাইলে কমা দিন, যেমন: <code>natok, funny</code>; মুছতে <code>0</code> পাঠান):",
            buttons=[[Button.inline("❌ বাতিল করুন", f"kw_menu:{prof_key}".encode())]],
        )
        return

    if cmd == "kw_clr":
        profile["required_keywords"] = []
        profile["require_keywords_enabled"] = False
        save_state()
        await event.answer("🗑️ কীওয়ার্ড মুছে ফেলা হয়েছে!")
        txt, btns = build_kw_menu_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "kw_scan":
        kw_st = get_active_kw_search(prof_key)
        if kw_st.get("running"):
            await event.answer("⚠️ ইতিমধ্যেই একটি কীওয়ার্ড সার্চ চলছে!", alert=True)
            return
        kws = profile.get("required_keywords") or []
        if not kws:
            await event.answer("⚠️ আগে অন্তত একটি কীওয়ার্ড সেট করুন!", alert=True)
            return
        acc_id = profile.get("active_account_id")
        await event.answer("🎯 সব গ্রুপে কীওয়ার্ড খোঁজা শুরু হচ্ছে...")
        status_msg = await safe_edit_message(
            event,
            f"🎯 <b>কীওয়ার্ড সার্চ ও ফরোয়ার্ড শুরু হচ্ছে...</b>\n🔑 কীওয়ার্ড: <code>{h(', '.join(kws))}</code>",
            buttons=[[Button.inline("🛑 থামান", f"kw_stp:{prof_key}".encode())]],
        )
        msg_id = status_msg.id if status_msg else event.message_id
        kw_st["task"] = asyncio.create_task(run_keyword_search_and_forward_task(prof_key, acc_id, kws, event.chat_id, msg_id))
        return

    if cmd == "kw_stp":
        if trigger_kw_search_stop(prof_key):
            await event.answer("🛑 কীওয়ার্ড সার্চ থামানো হচ্ছে...", alert=False)
        else:
            await event.answer("কোনো কীওয়ার্ড সার্চ চলছে না।", alert=True)
        return

    if cmd == "kw_add_src":
        m_list = last_kw_matched_groups.get(prof_key) or []
        if not m_list:
            await event.answer("ℹ️ যুক্ত করার মতো সাম্প্রতিক কোনো ম্যাচ গ্রুপ নেই।", alert=True)
            return
        src_ids = profile.get("source_ids", [])
        src_titles = profile.get("source_titles", {})
        tgt_canons = {to_canonical_id(t) for t in profile.get("target_ids", [])}
        existing_canons = {to_canonical_id(s) for s in src_ids}
        added = 0
        for g in m_list:
            gc = to_canonical_id(g["id"])
            if gc not in existing_canons and gc not in tgt_canons:
                src_ids.append(g["id"])
                src_titles[str(g["id"])] = g["title"]
                existing_canons.add(gc)
                added += 1
        profile["source_ids"] = src_ids
        profile["source_titles"] = src_titles
        save_state()
        await event.answer(f"✅ নতুন {added}টি গ্রুপ সোর্স হিসেবে যুক্ত হয়েছে!" if added else "ℹ️ সব ম্যাচ গ্রুপ ইতিমধ্যেই সোর্সে আছে।", alert=True)
        return

    if cmd == "f_mdur":
        choices = [0, 300, 900, 1800, 3600]
        cur = int(profile.get("max_duration_sec", 0) or 0)
        nxt = choices[(choices.index(cur) + 1) % len(choices)] if cur in choices else 0
        profile["max_duration_sec"] = nxt
        save_state()
        await event.answer(f"⏳ সর্বোচ্চ সময়: {format_filter_duration_label(nxt)}" if nxt else "⏳ সর্বোচ্চ সময়: সীমাহীন")
        txt, btns = build_filter_menu_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "f_qual":
        choices = [0, 480, 720, 1080]
        cur = int(profile.get("min_video_quality", 0) or 0)
        nxt = choices[(choices.index(cur) + 1) % len(choices)] if cur in choices else 0
        profile["min_video_quality"] = nxt
        save_state()
        await event.answer(f"📺 কোয়ালিটি ফিল্টার: {nxt}p+" if nxt else "📺 কোয়ালিটি ফিল্টার: সব কোয়ালিটি")
        txt, btns = build_filter_menu_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "f_mns":
        choices = [0, 1, 2, 5, 10]
        cur = int(profile.get("min_video_mb", 0) or 0)
        nxt = choices[(choices.index(cur) + 1) % len(choices)] if cur in choices else 0
        profile["min_video_mb"] = nxt
        save_state()
        await event.answer(f"📏 মিনিমাম সাইজ: {nxt} MB" if nxt else "📏 মিনিমাম সাইজ: বন্ধ")
        txt, btns = build_filter_menu_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "f_mxs":
        choices = [0, 50, 100, 200, 500]
        cur = int(profile.get("max_video_mb", 0) or 0)
        nxt = choices[(choices.index(cur) + 1) % len(choices)] if cur in choices else 0
        profile["max_video_mb"] = nxt
        save_state()
        await event.answer(f"📦 সর্বোচ্চ সাইজ: {nxt} MB" if nxt else "📦 সর্বোচ্চ সাইজ: সীমাহীন")
        txt, btns = build_filter_menu_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "f_slnk":
        new_v = not profile.get("skip_link_videos", False)
        profile["skip_link_videos"] = new_v
        save_state()
        await event.answer("🔗 লিংক-ক্যাপশন স্কিপ চালু!" if new_v else "🔗 লিংক-ক্যাপশন স্কিপ বন্ধ!")
        txt, btns = build_filter_menu_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "f_flt":
        profile["media_filter"] = "all_media" if profile.get("media_filter", "video_only") == "video_only" else "video_only"
        save_state()
        await event.answer("🎥 মিডিয়া ফিল্টার পরিবর্তন হয়েছে!")
        txt, btns = build_filter_menu_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "rst_flt":
        profile["min_duration_sec"] = 0
        profile["max_duration_sec"] = 0
        profile["min_video_mb"] = 0
        profile["max_video_mb"] = 0
        profile["min_video_quality"] = 0
        profile["skip_link_videos"] = False
        profile["blocked_keywords"] = []
        profile["require_keywords_enabled"] = False
        profile["required_keywords"] = []
        profile["media_filter"] = "video_only"
        save_state()
        await event.answer("♻️ সব ভিডিও ফিল্টার রিসেট করা হয়েছে!")
        txt, btns = build_filter_menu_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "xg_menu":
        _clear_pending_prompts(cb_uid)
        await event.answer()
        txt, btns = build_group_clone_menu_text_and_buttons(prof_key, sender_id=cb_uid)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "xg_src":
        sel_src = int(parts[2]) if len(parts) > 2 and parts[2].lstrip("-").isdigit() else None
        await event.answer("📤 সোর্স অ্যাকাউন্ট নির্বাচিত হয়েছে!")
        txt, btns = build_group_clone_menu_text_and_buttons(prof_key, sender_id=cb_uid, selected_src_acc_id=sel_src)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "xg_stop":
        cst = get_active_group_clone(prof_key)
        cst["should_stop"] = True
        t = cst.get("task")
        if t and not t.done():
            t.cancel()
        await event.answer("🛑 গ্রুপ ক্লোন বন্ধ করা হচ্ছে...", alert=False)
        return

    if cmd == "xg_go":
        cst = get_active_group_clone(prof_key)
        if cst.get("running"):
            await event.answer("⚠️ ইতিমধ্যেই গ্রুপ ক্লোন চলছে!", alert=True)
            return
        src_uid = _safe_int(parts[2] if len(parts) > 2 else None)
        tgt_uid = _safe_int(parts[3] if len(parts) > 3 else None)
        if src_uid is None or tgt_uid is None or src_uid not in user_clients or tgt_uid not in user_clients:
            await event.answer("⚠️ সোর্স ও টার্গেট দুটি অ্যাকাউন্টই কানেক্ট থাকতে হবে!", alert=True)
            return
        await event.answer("🚀 অটো গ্রুপ জয়েন শুরু হচ্ছে...")
        src_n = app_state.get("accounts", {}).get(str(src_uid), {}).get("name", str(src_uid))
        tgt_n = app_state.get("accounts", {}).get(str(tgt_uid), {}).get("name", str(tgt_uid))
        status_msg = await safe_edit_message(
            event,
            f"🔄 <b>গ্রুপ ক্লোন অটো-জয়েন শুরু হচ্ছে...</b>\n\n"
            f"📤 <b>সোর্স:</b> {h(src_n)} ➡️ 🎯 <b>টার্গেট:</b> {h(tgt_n)}\n"
            f"⏳ সব গ্রুপ ও চ্যানেল স্ক্যান করা হচ্ছে...",
            buttons=[[Button.inline("🛑 থামান", f"xg_stop:{prof_key}".encode())]],
        )
        msg_id = status_msg.id if status_msg else event.message_id
        cst["task"] = asyncio.create_task(
            run_account_group_clone_task(prof_key, src_uid, tgt_uid, event.chat_id, msg_id)
        )
        return

    if cmd == "clr_dup":
        old_n = len(profile.get("seen_fingerprints", []))
        profile["seen_fingerprints"] = []
        save_state()
        await event.answer(f"♻️ {old_n}টি ডুপ্লিকেট ক্যাশ মুছে ফেলা হয়েছে!", alert=False)
        txt, btns = build_tools_and_stats_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd in ("chk_restr", "drop_restr"):
        if prof_key in active_bulk_tools:
            await event.answer("⚠️ একটি কাজ ইতিমধ্যেই চলছে, একটু অপেক্ষা করুন!", alert=True)
            return
        drop_flag = (cmd == "drop_restr")
        acc_id = profile.get("active_account_id")
        await event.answer("🔒 প্রোটেক্টেড সোর্স যাচাই হচ্ছে...", alert=False)
        status_msg = await safe_edit_message(
            event,
            "🚫 <b>প্রোটেক্টেড সোর্সগুলো খুঁজে বাদ দেওয়া হচ্ছে...</b>" if drop_flag else "🔒 <b>কোন সোর্সে ডাউনলোড-আপলোড লাগে তা যাচাই করা হচ্ছে...</b>",
        )
        msg_id = status_msg.id if status_msg else event.message_id
        active_bulk_tools[prof_key] = asyncio.create_task(
            run_restricted_source_check_task(prof_key, acc_id, drop_flag, event.chat_id, msg_id)
        )
        return

    if cmd == "rst_bw":
        profile["reupload_bytes"] = 0
        profile["bandwidth_guard_notified"] = False
        save_state()
        await event.answer("📉 ব্যান্ডউইথ মিটার রিসেট করা হয়েছে!", alert=False)
        txt, btns = build_tools_and_stats_text_and_buttons(prof_key)
        await safe_edit_message(event, txt, buttons=btns)
        return

    if cmd == "s_wm":
        _clear_pending_prompts(cb_uid, keep="filter")
        pending_filter_inputs[cb_uid] = {
            "prof_key": prof_key,
            "mode": "wm",
            "field": "caption_watermark",
            "created_at": time.monotonic(),
        }
        cur_wm = profile.get("caption_watermark") or "কোনোটি সেট নেই"
        await event.answer()
        await safe_edit_message(
            event,
            f"🏷️ <b>কাস্টম ক্যাপশন ট্যাগ / ওয়াটারমার্ক সেট করুন</b>\n\n"
            f"📌 <b>বর্তমান ট্যাগ:</b> <code>{h(cur_wm)}</code>\n\n"
            f"✍️ এখন আপনার চ্যানেলের নাম বা লিংক পাঠান (যেমন: <code>@MyChannel</code>)।\n"
            f"• এটি সেট করলে প্রতিটি ভিডিওর ক্যাপশনের নিচে স্বয়ংক্রিয়ভাবে যুক্ত হবে।\n"
            f"• বন্ধ বা মুছতে <code>0</code> পাঠান।",
            buttons=[[Button.inline("❌ বাতিল করুন", f"cfg:{prof_key}".encode())]],
        )
        return

    if cmd == "cfg":
        _clear_pending_prompts(cb_uid)
        await event.answer()
        await safe_edit_message(event, get_settings_text(prof_key), buttons=get_settings_buttons(prof_key))
        return

    if cmd == "tog":
        key = parts[2]
        if key == "dup":
            profile["duplicate_protection"] = not profile.get("duplicate_protection", True)
            await event.answer("🛡️ ডুপ্লিকেট ফিল্টার আপডেট হয়েছে!")
        elif key == "auto":
            profile["auto_forward_enabled"] = not profile.get("auto_forward_enabled", True)
            await event.answer("⚡ অটো-ফরোয়ার্ড আপডেট হয়েছে!")
        elif key == "dlr":
            new_dlr = not profile.get("allow_download_reupload", True)
            profile["allow_download_reupload"] = new_dlr
            if new_dlr:
                profile["bandwidth_guard_notified"] = False
            await event.answer("🟢 ডাউনলোড-আপলোড চালু হয়েছে!" if new_dlr else "🔴 ডাউনলোড-আপলোড বন্ধ হয়েছে (শুধু ডিরেক্ট অটো-ফরোয়ার্ড চলবে)!")
        elif key == "bwl":
            bwl_choices = [3500, 1000, 2000, 4500, 0]
            cur_bwl = int(profile.get("bandwidth_limit_mb", 3500) or 0)
            nxt_bwl = bwl_choices[(bwl_choices.index(cur_bwl) + 1) % len(bwl_choices)] if cur_bwl in bwl_choices else 3500
            profile["bandwidth_limit_mb"] = nxt_bwl
            profile["bandwidth_guard_notified"] = False
            await event.answer(f"🛡️ ব্যান্ডউইথ গার্ড লিমিট: {nxt_bwl} MB" if nxt_bwl else "🛡️ ব্যান্ডউইথ গার্ড: সীমাহীন")
        elif key == "spd":
            spd_choices = ["safe", "balanced", "turbo"]
            cur_spd = profile.get("sync_speed_mode", "balanced")
            nxt_spd = spd_choices[(spd_choices.index(cur_spd) + 1) % len(spd_choices)] if cur_spd in spd_choices else "balanced"
            profile["sync_speed_mode"] = nxt_spd
            spd_msg = {"safe": "🐢 অতি নিরাপদ মোড", "balanced": "⚡ ব্যালান্সড মোড", "turbo": "🚀 টার্বো ফাস্ট মোড"}[nxt_spd]
            await event.answer(f"⏱️ সিঙ্ক স্পিড: {spd_msg}")
        elif key == "mxs":
            choices = [0, 50, 100, 200, 500]
            cur_mb = int(profile.get("max_video_mb", 0) or 0)
            nxt_mb = choices[(choices.index(cur_mb) + 1) % len(choices)] if cur_mb in choices else 0
            profile["max_video_mb"] = nxt_mb
            await event.answer(f"📏 সর্বোচ্চ ভিডিও সাইজ: {nxt_mb} MB" if nxt_mb else "📏 সর্বোচ্চ ভিডিও সাইজ: সীমাহীন")
        elif key == "cap":
            has_wm = bool(str(profile.get("caption_watermark", "") or "").strip())
            cur_cm = profile.get("caption_mode", "original")
            if has_wm:
                order = ["original", "append", "none"]
                profile["caption_mode"] = order[(order.index(cur_cm) + 1) % len(order)] if cur_cm in order else "original"
            else:
                profile["caption_mode"] = "none" if cur_cm == "original" else "original"
            await event.answer("📝 ক্যাপশন মোড পরিবর্তন হয়েছে!")
        elif key == "flt":
            profile["media_filter"] = "all_media" if profile.get("media_filter", "video_only") == "video_only" else "video_only"
            await event.answer("🎥 মিডিয়া ফিল্টার পরিবর্তন হয়েছে!")
        elif key == "ajl":
            profile["auto_join_links"] = not profile.get("auto_join_links", True)
            await event.answer("🔗 সোর্স অটো-জয়েন পরিবর্তন হয়েছে!")
        elif key == "arb":
            profile["auto_remove_banned"] = not profile.get("auto_remove_banned", True)
            await event.answer("🚫 ব্যানড গ্রুপ অটো-ডিলিট পরিবর্তন হয়েছে!")
        elif key == "amj":
            profile["auto_mute_joined"] = not profile.get("auto_mute_joined", True)
            await event.answer("🔕 নতুন জয়েন অটো-মিউট পরিবর্তন হয়েছে!")
        elif key == "ntf":
            profile["notify_on_forward"] = not profile.get("notify_on_forward", True)
            await event.answer("🔔 নোটিফিকেশন সেটিংস পরিবর্তন হয়েছে!")
        save_state()
        await safe_edit_message(event, get_settings_text(prof_key), buttons=get_settings_buttons(prof_key))
        return

    if cmd == "acc":
        _clear_pending_prompts(cb_uid)
        await render_account_manager(event, prof_key)
        return

    if cmd == "sw_acc":
        _clear_pending_prompts(cb_uid)
        new_acc_id = _safe_int(parts[2] if len(parts) > 2 else None)
        if new_acc_id is not None and (new_acc_id in user_clients or str(new_acc_id) in app_state["accounts"]):
            switch_profile_account(profile, new_acc_id)
            save_state()
            await event.answer("✅ অ্যাকাউন্ট পরিবর্তন করা হয়েছে!")
            need_scan = not bool(dialog_caches.get(new_acc_id, {}).get("list"))
            await scan_account_dialogs(new_acc_id, force_refresh=need_scan)
            await safe_edit_message(event, get_main_menu_text(prof_key), buttons=get_main_menu_buttons(prof_key, is_private=event.is_private))
        else:
            await event.answer("❌ অ্যাকাউন্টটি খুঁজে পাওয়া যায়নি!", alert=True)
        return

    if cmd == "login":
        if not event.is_private:
            await event.answer("ইনবক্সে গিয়ে লগইন করুন!", alert=True)
            return
        _clear_pending_prompts(cb_uid, keep="login")
        await event.answer()
        await start_inbot_login_prompt(event.respond, event.sender_id, prof_key)
        return

    if cmd == "src_pg":
        _clear_pending_prompts(cb_uid)
        await render_sources_page(event, prof_key, max(0, _safe_int(parts[2] if len(parts) > 2 else None, 0) or 0))
        return

    if cmd == "tgt_pg":
        _clear_pending_prompts(cb_uid)
        await render_targets_page(event, prof_key, max(0, _safe_int(parts[2] if len(parts) > 2 else None, 0) or 0))
        return

    if cmd == "scan_src":
        _clear_pending_prompts(cb_uid)
        await render_sources_page(event, prof_key, 0, force_refresh=True)
        return

    if cmd == "src_all":
        pg = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        acc_id = profile.get("active_account_id")
        all_items, _ = await scan_account_dialogs(acc_id, force_refresh=False)
        _, total_src, skipped_tgt = select_all_source_groups(profile, all_items)
        if total_src > 0:
            skip_note = f" (টার্গেট {skipped_tgt}টি বাদে)" if skipped_tgt else ""
            toast = f"✅ মোট {total_src}টি সোর্স গ্রুপ সিলেক্ট হয়েছে{skip_note}!"
        else:
            toast = "⚠️ সিলেক্ট করার মতো কোনো সোর্স গ্রুপ পাওয়া যায়নি!"
        await render_sources_page(event, prof_key, pg, toast=toast)
        return

    if cmd == "src_clr":
        pg = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        removed = deselect_all_source_groups(profile)
        toast = f"❌ সব ({removed}টি) সোর্স ডিসিলেক্ট করা হয়েছে!" if removed else "ℹ️ কোনো সোর্স গ্রুপ সিলেক্ট করা নেই।"
        await render_sources_page(event, prof_key, pg, toast=toast)
        return

    if cmd == "scan_tgt":
        await render_targets_page(event, prof_key, 0, force_refresh=True)
        return

    if cmd in ("t_src", "q_src"):
        cid = _safe_int(parts[2] if len(parts) > 2 else None)
        if cid is None:
            await event.answer("⚠️ অবৈধ গ্রুপ আইডি!", alert=True)
            return
        page = max(0, _safe_int(parts[3] if len(parts) > 3 else None, 0) or 0)
        canon = to_canonical_id(cid)
        src_ids = profile.get("source_ids", [])
        src_titles = profile.get("source_titles", {})

        existing = [x for x in src_ids if to_canonical_id(x) == canon]
        if existing:
            for ex in existing:
                src_ids.remove(ex)
                src_titles.pop(str(ex), None)
            toast = "➖ সোর্স থেকে বাদ দেওয়া হয়েছে!"
        else:
            title = str(cid)
            acc_id = profile.get("active_account_id")
            if acc_id and acc_id in user_clients:
                ent = await get_entity_safe(user_clients[acc_id], cid, f"u_{acc_id}")
                if ent:
                    title = getattr(ent, "title", title)
            elif str(cid) in app_state.get("bot_known_chats", {}):
                title = app_state["bot_known_chats"][str(cid)].get("title", title)
            src_ids.append(cid)
            src_titles[str(cid)] = title
            toast = f"✅ {title[:18]} সোর্স হিসেবে যুক্ত!"

        profile["source_ids"] = src_ids
        profile["source_titles"] = src_titles
        save_state()

        if cmd == "t_src":
            await render_sources_page(event, prof_key, page, toast=toast)
        else:
            await event.answer(toast, alert=False)
            await safe_edit_message(event, get_main_menu_text(prof_key), buttons=get_main_menu_buttons(prof_key, is_private=event.is_private))
        return

    if cmd in ("t_tgt", "q_tgt"):
        cid = _safe_int(parts[2] if len(parts) > 2 else None)
        if cid is None:
            await event.answer("⚠️ অবৈধ গ্রুপ আইডি!", alert=True)
            return
        page = max(0, _safe_int(parts[3] if len(parts) > 3 else None, 0) or 0)
        canon = to_canonical_id(cid)
        tgt_ids = profile.get("target_ids", [])
        tgt_titles = profile.get("target_titles", {})

        existing = [x for x in tgt_ids if to_canonical_id(x) == canon]
        if existing:
            for ex in existing:
                tgt_ids.remove(ex)
                tgt_titles.pop(str(ex), None)
            toast = "➖ টার্গেট থেকে বাদ দেওয়া হয়েছে!"
        else:
            title = str(cid)
            acc_id = profile.get("active_account_id")
            if acc_id and acc_id in user_clients:
                ent = await get_entity_safe(user_clients[acc_id], cid, f"u_{acc_id}")
                if ent:
                    title = getattr(ent, "title", title)
            elif str(cid) in app_state.get("bot_known_chats", {}):
                title = app_state["bot_known_chats"][str(cid)].get("title", title)
            tgt_ids.append(cid)
            tgt_titles[str(cid)] = title
            toast = f"🎯 {title[:18]} টার্গেট হিসেবে যুক্ত!"

        profile["target_ids"] = tgt_ids
        profile["target_titles"] = tgt_titles
        save_state()

        if cmd == "t_tgt":
            await render_targets_page(event, prof_key, page, toast=toast)
        else:
            await event.answer(toast, alert=False)
            await safe_edit_message(event, get_main_menu_text(prof_key), buttons=get_main_menu_buttons(prof_key, is_private=event.is_private))
        return

    if cmd == "stop":
        target_acc_id = _safe_int(parts[2] if len(parts) > 2 else None)
        stopped, matched_key = trigger_sync_stop(prof_key, event.sender_id, event.chat_id, target_acc_id=target_acc_id)
        if stopped:
            await event.answer("🛑 সিঙ্ক সাথে সাথে বন্ধ করা হচ্ছে...", alert=False)
            await safe_edit_message(
                event,
                "🛑 <b>সিঙ্ক তাৎক্ষণিকভাবে বন্ধ করা হচ্ছে...</b>",
                buttons=[[Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{matched_key}".encode())]],
            )
        else:
            await event.answer("এই মুহূর্তে কোনো সিঙ্ক চলছে না।", alert=True)
            await safe_edit_message(event, get_main_menu_text(prof_key), buttons=get_main_menu_buttons(prof_key, is_private=event.is_private))
        return

    if cmd == "sync":
        acc_id = profile.get("active_account_id")
        sync_state = get_active_sync(prof_key, acc_id)
        existing_task = sync_state.get("task")
        if sync_state["running"] and existing_task and not existing_task.done():
            await event.answer("⚠️ এই অ্যাকাউন্টে ইতিমধ্যেই একটি সিঙ্ক চলছে!", alert=True)
            return
        try:
            limit_val = int(parts[2]) if len(parts) > 2 else 0
        except ValueError:
            limit_val = 0
        limit_count = None if limit_val == 0 else limit_val

        if not profile.get("source_ids"):
            await event.answer("⚠️ আগে সোর্স গ্রুপ সিলেক্ট করুন!", alert=True)
            return
        if not profile.get("target_ids"):
            await event.answer("⚠️ আগে টার্গেট গ্রুপ সিলেক্ট করুন!", alert=True)
            return

        await event.answer("🚀 সিঙ্ক শুরু হচ্ছে...")
        limit_desc = "সবগুলো (All)" if limit_count is None else f"{limit_count}টি"
        acc_name = app_state.get("accounts", {}).get(str(acc_id), {}).get("name", str(acc_id)) if acc_id else "Account"
        stop_cb = f"stop:{prof_key}:{acc_id}".encode("utf-8") if acc_id is not None else f"stop:{prof_key}".encode("utf-8")
        if len(stop_cb) > 64:
            stop_cb = f"stop:{prof_key}".encode("utf-8")
        status_msg = await safe_edit_message(
            event,
            f"🚀 <b>মাল্টি-সিঙ্ক শুরু হচ্ছে...</b>\n"
            f"👤 <b>অ্যাকাউন্ট:</b> {h(acc_name)}\n"
            f"📥 সোর্স: <code>{len(profile['source_ids'])}</code> টি | 📤 টার্গেট: <code>{len(profile['target_ids'])}</code> টি\n"
            f"📊 লিমিট: <code>{limit_desc}</code> ভিডিও",
            buttons=[[Button.inline("🛑 সিঙ্ক থামান (Stop)", stop_cb)]]
        )
        msg_id = status_msg.id if status_msg else event.message_id
        sync_state["task"] = asyncio.create_task(run_multi_bulk_sync(prof_key, limit_count, event.chat_id, msg_id, acc_id=acc_id))
        return

# ==================== BOT MESSAGE HANDLER (LOGIN, LINKS, MEDIA) ====================

@bot_client.on(events.NewMessage)
async def bot_message_handler(event):
    if event.out:
        return

    # Always auto-discover Group/Channel chats where @autforwbdbot receives messages
    if not event.is_private:
        try:
            chat = await event.get_chat()
            if record_bot_known_chat(chat, event.chat_id):
                save_state()
        except Exception:
            pass

    raw_text = (event.raw_text or "").strip()
    if raw_text.startswith("/"):
        return

    # 1. Handle active In-Bot Login steps in Private DM
    if event.is_private and event.sender_id in pending_logins:
        st = pending_logins[event.sender_id]
        if raw_text == "❌ বাতিল করুন":
            try:
                if "client" in st:
                    await st["client"].disconnect()
            except Exception:
                pass
            pending_logins.pop(event.sender_id, None)
            await event.reply("❌ লগইন বাতিল করা হয়েছে।", buttons=Button.clear())
            await event.reply(get_main_menu_text(st["prof_key"]), buttons=get_main_menu_buttons(st["prof_key"], True))
            return

        if st["step"] == "WAIT_PHONE":
            # Support direct Session String paste during login!
            if raw_text and len(raw_text) > 120 and " " not in raw_text and raw_text.startswith("1"):
                try:
                    await event.delete()
                except Exception:
                    pass
                wait_msg = await event.respond("⏳ Session String যাচাই করা হচ্ছে...", buttons=Button.clear())
                tmp_client = TelegramClient(StringSession(raw_text.strip()), API_ID, API_HASH)
                try:
                    await tmp_client.connect()
                    if not await tmp_client.is_user_authorized():
                        raise RuntimeError("সেশন স্ট্রিংটি বৈধ নয় বা মেয়াদ শেষ।")
                    st["client"] = tmp_client
                    await complete_inbot_login(event.sender_id, st, event.chat_id)
                    try:
                        await wait_msg.delete()
                    except Exception:
                        pass
                except Exception as sess_err:
                    await tmp_client.disconnect()
                    await safe_edit_by_id(event.chat_id, wait_msg.id, f"❌ সেশন যুক্ত করা যায়নি: <code>{h(sess_err)}</code>")
                return

            phone = ""
            if getattr(event.message, "contact", None):
                phone = event.message.contact.phone_number or ""
            else:
                phone = raw_text

            phone = re.sub(r"[\s\-()]", "", phone)
            if len(phone) == 11 and phone.startswith("01"):
                phone = "+88" + phone
            elif phone and not phone.startswith("+") and phone.isdigit():
                phone = "+" + phone

            if not phone or not re.match(r"^\+\d{8,15}$", phone):
                await event.reply("⚠️ সঠিক ফোন নম্বর দিন (যেমন: <code>+88017xxxxxxxx</code> বা <code>017xxxxxxxx</code>):")
                return

            await event.reply("✅ নম্বর গ্রহণ করা হয়েছে! কোড পাঠানো হচ্ছে...", buttons=Button.clear())
            wait_msg = await bot_client.send_message(event.chat_id, "⏳ টেলিগ্রাম সার্ভারে রিকোয়েস্ট পাঠানো হচ্ছে...")
            tmp_client = make_login_client()
            try:
                await tmp_client.connect()
                sent = await tmp_client.send_code_request(phone)
                delivery_note = describe_sent_code(sent)
                code_len = get_sent_code_length(sent)
                st["step"] = "WAIT_OTP"
                st["phone"] = phone
                st["client"] = tmp_client
                st["hash"] = sent.phone_code_hash
                st["delivery_note"] = delivery_note
                st["code_len"] = code_len
                st["digits"] = ""
                await safe_edit_by_id(
                    event.chat_id,
                    wait_msg.id,
                    build_numpad_text("", phone, delivery_note, code_len=code_len),
                    buttons=build_numpad_buttons("", st["prof_key"])
                )
            except Exception as e:
                logger.error(f"send_code_request failed for {phone}: {e}")
                await tmp_client.disconnect()
                pending_logins.pop(event.sender_id, None)
                await safe_edit_by_id(
                    event.chat_id,
                    wait_msg.id,
                    f"❌ কোড পাঠানো যায়নি: <code>{h(e)}</code>\n\n"
                    f"💡 <b>বিকল্প সমাধান:</b> কোনো কোড ছাড়াই নিচের <b>📷 QR কোড</b> দিয়ে সহজেই কানেক্ট করুন!",
                    buttons=[
                        [Button.inline("📷 QR কোড দিয়ে কানেক্ট করুন", f"qr_login:{st['prof_key']}".encode())],
                        [Button.inline("🔙 ড্যাশবোর্ড", f"home:{st['prof_key']}".encode())],
                    ],
                )
            return

        if st["step"] == "WAIT_OTP":
            # Allow typed code with separators/spaces like "1 2 3 4 5" or "123-456" as backup to numpad
            digits = re.sub(r"\D", "", raw_text)
            max_typed_len = max(6, int(st.get("code_len", 6) or 6))
            if 5 <= len(digits) <= max_typed_len and pending_logins.get(event.sender_id) is st:
                try:
                    await event.delete()
                except Exception:
                    pass
                await _submit_otp_sign_in(event.sender_id, st, digits, event.chat_id, cb_event=None)
            return

        if st["step"] == "WAIT_2FA":
            if st.get("verifying"):
                return
            st["verifying"] = True
            pw = raw_text
            try:
                await event.delete()
            except Exception:
                pass
            tmp = st.get("client")
            prof_k_2fa = st.get("prof_key", str(event.chat_id))
            try:
                if tmp is None:
                    pending_logins.pop(event.sender_id, None)
                    await bot_client.send_message(
                        event.chat_id,
                        "⏰ লগইন সেশন পাওয়া যায়নি বা মেয়াদ শেষ হয়েছে। আবার চেষ্টা করুন।",
                        buttons=[[Button.inline("📲 আবার চেষ্টা করুন", f"login:{prof_k_2fa}".encode())]],
                    )
                    return
                await tmp.sign_in(password=pw)
                await complete_inbot_login(event.sender_id, st, event.chat_id)
            except Exception as e:
                await bot_client.send_message(
                    event.chat_id,
                    f"❌ পাসওয়ার্ড ভুল হয়েছে: <code>{h(e)}</code>\nআবার সঠিক পাসওয়ার্ড দিন:",
                    buttons=[[Button.inline("❌ বাতিল", b"num:cancel")]],
                )
            finally:
                st["verifying"] = False
            return

    # 1a. Handle active custom filter prompt (duration or blocked keywords)
    hunt_sender_key = getattr(event, "sender_id", None) or event.chat_id
    if hunt_sender_key in pending_filter_inputs and raw_text:
        fi = pending_filter_inputs[hunt_sender_key]
        f_pk = fi["prof_key"]
        if raw_text == "❌ বাতিল করুন":
            pending_filter_inputs.pop(hunt_sender_key, None)
            if fi.get("mode") == "grp_prefix":
                txt, btns = build_batch_group_creator_menu(f_pk)
                await event.reply("❌ নাম পরিবর্তন বাতিল হয়েছে।\n\n" + txt, buttons=btns)
                return
            txt, btns = build_filter_menu_text_and_buttons(f_pk)
            await event.reply("❌ কাস্টম ইনপুট বাতিল হয়েছে।\n\n" + txt, buttons=btns)
            return
        if fi.get("mode") == "grp_prefix":
            pending_filter_inputs.pop(hunt_sender_key, None)
            new_pre = re.sub(r"[\r\n\t]+", " ", raw_text).strip()[:40]
            if not new_pre:
                new_pre = "Group"
            g_prof = get_profile(f_pk)
            g_prof["batch_group_prefix"] = new_pre
            save_state()
            txt, btns = build_batch_group_creator_menu(f_pk)
            await event.reply(f"✅ <b>গ্রুপ নাম প্রিফিক্স সেট হয়েছে:</b> <code>{h(new_pre)}</code>\n\n{txt}", buttons=btns)
            return
        if fi.get("mode") == "wm":
            pending_filter_inputs.pop(hunt_sender_key, None)
            s_prof = get_profile(f_pk)
            cleaned_wm = "" if raw_text.strip().lower() in ("0", "clear", "off", "none") else raw_text.strip()[:120]
            s_prof["caption_watermark"] = cleaned_wm
            if cleaned_wm:
                s_prof["caption_mode"] = "append"
            elif s_prof.get("caption_mode") == "append":
                s_prof["caption_mode"] = "original"
            save_state()
            msg_wm = f"✅ <b>কাস্টম ট্যাগ সেট হয়েছে:</b> <code>{h(cleaned_wm)}</code> (অটো-অ্যাপেন্ড চালু)" if cleaned_wm else "♻️ কাস্টম ট্যাগ মুছে ফেলা হয়েছে।"
            await event.reply(f"{msg_wm}\n\n{get_settings_text(f_pk)}", buttons=get_settings_buttons(f_pk))
            return
        if fi.get("mode") == "kw":
            kws = parse_keyword_list_input(raw_text)
            pending_filter_inputs.pop(hunt_sender_key, None)
            f_prof = get_profile(f_pk)
            f_prof["blocked_keywords"] = kws
            save_state()
            kw_summary = ", ".join(kws) if kws else "বন্ধ (কোনো শব্দ ব্লক নয়)"
            txt, btns = build_filter_menu_text_and_buttons(f_pk)
            await event.reply(
                f"✅ <b>ব্লকড কীওয়ার্ড আপডেট হয়েছে:</b> <code>{h(kw_summary)}</code>\n\n{txt}",
                buttons=btns,
            )
            return
        if fi.get("mode") == "req_kw":
            kws = parse_keyword_list_input(raw_text)
            pending_filter_inputs.pop(hunt_sender_key, None)
            f_prof = get_profile(f_pk)
            f_prof["required_keywords"] = kws
            if not kws:
                f_prof["require_keywords_enabled"] = False
                save_state()
                txt, btns = build_kw_menu_text_and_buttons(f_pk)
                await event.reply("♻️ কীওয়ার্ড মুছে ফেলা হয়েছে ও কীওয়ার্ড ফিল্টার বন্ধ হয়েছে।\n\n" + txt, buttons=btns)
                return
            save_state()
            if f_prof.get("require_keywords_enabled", False):
                kw_st = get_active_kw_search(f_pk)
                if kw_st.get("running"):
                    txt, btns = build_kw_menu_text_and_buttons(f_pk)
                    await event.reply(f"✅ <b>কীওয়ার্ড সেট হয়েছে:</b> <code>{h(', '.join(kws))}</code>\n(আগের সার্চ চলছে, একটু পর আবার খুঁজুন চাপুন)\n\n{txt}", buttons=btns)
                    return
                status_msg = await event.reply(
                    f"🎯 <b>কীওয়ার্ড সেট হয়েছে! সব গ্রুপে অটো-সার্চ ও ফরোয়ার্ড শুরু হচ্ছে...</b>\n🔑 কীওয়ার্ড: <code>{h(', '.join(kws))}</code>",
                    buttons=[[Button.inline("🛑 থামান", f"kw_stp:{f_pk}".encode())]],
                )
                kw_st["task"] = asyncio.create_task(
                    run_keyword_search_and_forward_task(f_pk, f_prof.get("active_account_id"), kws, event.chat_id, status_msg.id)
                )
                return
            txt, btns = build_kw_menu_text_and_buttons(f_pk)
            await event.reply(
                f"✅ <b>কীওয়ার্ড সংরক্ষিত হয়েছে:</b> <code>{h(', '.join(kws))}</code>\n"
                f"<i>এখন '🟢 প্রথমে অ্যাক্টিভ করুন' অথবা '🚀 এখনই সব গ্রুপে খুঁজুন' চাপুন।</i>\n\n{txt}",
                buttons=btns,
            )
            return
        secs = parse_duration_input(raw_text)
        if secs is None:
            await event.reply(
                "⚠️ সঠিক সময় লিখুন (যেমন: <code>45</code>, <code>1m</code>, <code>1:30</code>, অথবা <code>0</code>):",
                buttons=[[Button.inline("❌ বাতিল করুন", f"f_can:{f_pk}".encode())]],
            )
            return
        pending_filter_inputs.pop(hunt_sender_key, None)
        f_prof = get_profile(f_pk)
        if fi.get("field") == "max":
            f_prof["max_duration_sec"] = secs
            kind_lbl = "ম্যাক্সিমাম (সর্বোচ্চ)"
        else:
            f_prof["min_duration_sec"] = secs
            kind_lbl = "মিনিমাম (সর্বনিম্ন)"
        save_state()
        lbl_str = format_filter_duration_label(secs)
        txt, btns = build_filter_menu_text_and_buttons(f_pk)
        await event.reply(
            f"✅ <b>{kind_lbl} ভিডিও সময় সেট হয়েছে:</b> <code>{h(lbl_str)}</code>\n\n{txt}",
            buttons=btns,
        )
        return

    # 1a-bkp. Handle active state backup restore (.json file or TFB1:... token) in Private DM
    if event.is_private and hunt_sender_key in pending_backups:
        b_st = pending_backups[hunt_sender_key]
        b_pk = b_st["prof_key"]
        if raw_text == "❌ বাতিল করুন":
            pending_backups.pop(hunt_sender_key, None)
            txt, btns = build_tools_and_stats_text_and_buttons(b_pk)
            await event.reply("❌ রিস্টোর বাতিল হয়েছে।\n\n" + txt, buttons=btns)
            return
        raw_payload = None
        doc = getattr(event.message, "document", None)
        if doc is not None:
            fname = (getattr(getattr(event.message, "file", None), "name", None) or "").lower()
            if not fname or fname.endswith(".json"):
                try:
                    raw_bytes = await bot_client.download_media(event.message, file=bytes)
                    raw_payload = decode_backup_payload(raw_bytes)
                except Exception:
                    raw_payload = None
        elif raw_text:
            raw_payload = decode_backup_payload(raw_text)

        if not raw_payload:
            await event.reply(
                "⚠️ সঠিক ব্যাকআপ <code>.json</code> ফাইল বা <code>TFB1:...</code> টোকেন পাওয়া যায়নি। আবার চেষ্টা করুন:",
                buttons=[[Button.inline("❌ বাতিল করুন", f"bkp_can:{b_pk}".encode())]],
            )
            return

        pending_backups.pop(hunt_sender_key, None)
        wait_bkp = await event.reply("⏳ ব্যাকআপ রিস্টোর করা হচ্ছে ও অ্যাকাউন্ট কানেক্ট হচ্ছে...")
        r_res = await restore_state_from_backup(raw_payload, reconnect_accounts=True)
        if not r_res.get("ok"):
            await safe_edit_by_id(event.chat_id, wait_bkp.id, f"❌ রিস্টোর ব্যর্থ: <code>{h(r_res.get('error', 'unknown'))}</code>")
            return
        await safe_edit_by_id(
            event.chat_id,
            wait_bkp.id,
            f"✅ <b>ব্যাকআপ সফলভাবে রিস্টোর সম্পন্ন!</b>\n\n"
            f"👤 <b>মোট অ্যাকাউন্ট:</b> <code>{r_res['accounts_total']}</code> টি (নতুন কানেক্ট: <code>{r_res['accounts_connected_now']}</code>)\n"
            f"📥 <b>সোর্স:</b> <code>{r_res['sources']}</code> টি | 📤 <b>টার্গেট:</b> <code>{r_res['targets']}</code> টি",
            buttons=[
                [Button.inline("🔄 সব গ্রুপ স্ক্যান", f"scan_src:{b_pk}".encode())],
                [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{b_pk}".encode())],
            ],
        )
        return

    # 1b. Handle active Member Username/Phone Export prompt ("👤 ইউজার নাম আনুন")
    if hunt_sender_key in pending_user_exports:
        msg_links = extract_telegram_links_from_message(event.message)
        has_link_or_text = bool(raw_text or msg_links)
        if event.is_private or has_link_or_text:
            ue = pending_user_exports[hunt_sender_key]
            u_prof_key = ue["prof_key"]
            if raw_text == "❌ বাতিল করুন":
                pending_user_exports.pop(hunt_sender_key, None)
                await event.reply("❌ ইউজার লিস্ট সংগ্রহ বাতিল করা হয়েছে।", buttons=Button.clear())
                await event.reply(get_main_menu_text(u_prof_key), buttons=get_main_menu_buttons(u_prof_key, event.is_private))
                return

            target_input = (
                msg_links[0][1]
                if msg_links
                else (raw_text if re.fullmatch(r"-?\d{5,20}", raw_text) else None)
            )
            if not target_input:
                await event.reply(
                    "⚠️ অনুগ্রহ করে একটি বৈধ টেলিগ্রাম গ্রুপের লিংক, @username বা আইডি পাঠান (অথবা তালিকা থেকে চাপুন):",
                    buttons=[[Button.inline("❌ বাতিল করুন", f"ue_can:{u_prof_key}".encode())]],
                )
                return

            u_prof = get_profile(u_prof_key)
            u_acc_id = u_prof.get("active_account_id")
            if ue.get("step") == "WAIT_SOURCE":
                resolved_val = int(target_input) if re.fullmatch(r"-?\d{5,20}", target_input) else target_input
                s_title = str(resolved_val)
                if u_acc_id and u_acc_id in user_clients:
                    try:
                        ent_s, _, _ = await resolve_chat_link_for_hunt(user_clients[u_acc_id], str(resolved_val), allow_join=False, acc_id=u_acc_id)
                        if ent_s:
                            resolved_val = normalize_peer_id(ent_s)
                            s_title = getattr(ent_s, "title", None) or getattr(ent_s, "username", None) or str(resolved_val)
                    except Exception:
                        pass
                ue["source"] = resolved_val
                ue["source_title"] = s_title
                ue["step"] = "WAIT_TARGET"
                ue["created_at"] = time.monotonic()
                await prompt_user_export_target(event.reply, hunt_sender_key, u_prof_key, page=0)
                return

            pending_user_exports.pop(hunt_sender_key, None)
            exp_state = get_active_user_export(u_prof_key)
            if exp_state.get("running"):
                await event.reply("⚠️ ইতিমধ্যেই একটি ইউজার সংগ্রহ চলছে!", buttons=[[Button.inline("🛑 থামান", f"ue_stp:{u_prof_key}".encode())]])
                return
            tgt_val = int(target_input) if re.fullmatch(r"-?\d{5,20}", target_input) else target_input
            status_msg = await event.reply(
                f"👤 <b>ইউজারনেম ও নম্বর সংগ্রহ শুরু হচ্ছে...</b>\n"
                f"📂 <b>সোর্স:</b> {h(ue.get('source_title', ''))}\n"
                f"🎯 <b>টার্গেট:</b> {h(str(tgt_val))}",
                buttons=[[Button.inline("🛑 থামান", f"ue_stp:{u_prof_key}".encode())]],
            )
            exp_state["task"] = asyncio.create_task(
                run_user_export(
                    u_prof_key, u_acc_id, ue["source"], ue.get("source_title", ""),
                    tgt_val, str(tgt_val), event.chat_id, status_msg.id,
                )
            )
            return

    # 1c. Handle active Link Hunter prompt (DM or group command reply)
    if hunt_sender_key in pending_link_hunts:
        msg_links = extract_telegram_links_from_message(event.message)
        has_link_or_text = bool(raw_text or msg_links)
        if event.is_private or has_link_or_text:
            hst = pending_link_hunts[hunt_sender_key]
            h_prof_key = hst["prof_key"]
            if raw_text == "❌ বাতিল করুন":
                pending_link_hunts.pop(hunt_sender_key, None)
                await event.reply("❌ লিংক খোঁজা বাতিল করা হয়েছে।", buttons=Button.clear())
                await event.reply(get_main_menu_text(h_prof_key), buttons=get_main_menu_buttons(h_prof_key, event.is_private))
                return

            target_input = (
                msg_links[0][1]
                if msg_links
                else (raw_text if re.fullmatch(r"-?\d{5,20}", raw_text) else None)
            )
            if not target_input:
                await event.reply(
                    "⚠️ অনুগ্রহ করে একটি বৈধ টেলিগ্রাম গ্রুপ/চ্যানেলের লিংক পাঠান (যেমন: <code>https://t.me/+...</code> বা <code>@username</code>):",
                    buttons=[[Button.inline("❌ বাতিল করুন", f"hc:{h_prof_key}".encode())]],
                )
                return

            pending_link_hunts.pop(hunt_sender_key, None)
            hunt_state = get_active_hunt(h_prof_key)
            if hunt_state.get("running"):
                await event.reply(
                    "⚠️ ইতিমধ্যেই একটি লিংক খোঁজার কাজ চলছে!",
                    buttons=[[Button.inline("🛑 চলমান স্ক্যান থামান", f"hs:{h_prof_key}".encode())]],
                )
                return

            h_prof = get_profile(h_prof_key)
            h_acc_id = h_prof.get("active_account_id")
            status_msg = await event.reply(
                "🔍 <b>লিংক খোঁজা শুরু হচ্ছে...</b>",
                buttons=[[Button.inline("🛑 থামান", f"hs:{h_prof_key}".encode())]],
            )
            hunt_state["task"] = asyncio.create_task(
                run_link_hunter(h_prof_key, h_acc_id, target_input, event.chat_id, status_msg.id)
            )
            return

    # 2. Bot-side forwarding for Bot-Admin Source Channels/Groups (when Userbot isn't present or handles Bot DMs)
    if not event.is_private:
        canon_chat_id = to_canonical_id(event.chat_id)
        for prof_key, profile in list(app_state["profiles"].items()):
            if not profile.get("auto_forward_enabled", True):
                continue
            active_canons = {to_canonical_id(sid) for sid in profile.get("source_ids", [])}
            if canon_chat_id in active_canons and is_eligible_media(event.message, profile):
                # Prefer Userbot handler to avoid downloading >20MB / missing direct Cloud forward when Userbot is a member
                acc_id = profile.get("active_account_id")
                has_userbot_in_chat = False
                if acc_id and acc_id in user_clients:
                    uc_cache = dialog_caches.get(acc_id, {}).get("list", [])
                    if any(to_canonical_id(item["id"]) == canon_chat_id for item in uc_cache):
                        has_userbot_in_chat = True
                    else:
                        # Give concurrent Userbot listener / dialog cache warm-up a brief head start
                        await asyncio.sleep(0.6)
                        if (prof_key, canon_chat_id, event.message.id) in recent_dispatched:
                            has_userbot_in_chat = True
                        elif not uc_cache:
                            refreshed_items, _ = await scan_account_dialogs(acc_id, force_refresh=False)
                            if any(to_canonical_id(item["id"]) == canon_chat_id for item in refreshed_items):
                                has_userbot_in_chat = True
                if not has_userbot_in_chat:
                    s_titles = profile.get("source_titles", {})
                    s_title = s_titles.get(str(event.chat_id), s_titles.get(str(canon_chat_id), "Channel"))
                    enqueue_incoming_video(bot_client, event.message, event.chat_id, s_title, prof_key)
        return

    # 3. Direct Video uploaded to Bot DM -> distributes using bot_client as source_client!
    prof_key, acc_id = await resolve_profile_key_from_chat(event)
    profile = get_profile(prof_key)

    if is_eligible_media(event.message, profile):
        status_msg = await event.reply("🎬 ভিডিও সনাক্ত হয়েছে! সব টার্গেট গ্রুপে পাঠানো হচ্ছে...")
        res = await distribute_video(
            bot_client, event.message, event.chat_id, "Direct Bot Upload", prof_key, send_notification=False
        )
        if res:
            await safe_edit_by_id(event.chat_id, status_msg.id, f"✅ সফলভাবে <code>{len(res)}</code> টি টার্গেট গ্রুপে আপলোড সম্পন্ন হয়েছে!")
        else:
            await safe_edit_by_id(event.chat_id, status_msg.id, "⚠️ ভিডিও পাঠানো সম্ভব হয়নি (টার্গেট চেক করুন বা এটি ডুপ্লিকেট হতে পারে)।")
        return

    # 4. Pasted Group/Channel Link -> resolves (including private invite auto-join!) & adds cleanly
    if raw_text and ("t.me/" in raw_text or raw_text.startswith("@")):
        if not acc_id or acc_id not in user_clients:
            await event.reply(
                "⚠️ প্রাইভেট লিংক থেকে গ্রুপ যুক্ত করতে আপনার অ্যাকাউন্টটি কানেক্ট করুন:",
                buttons=[[Button.inline("📲 অ্যাকাউন্ট কানেক্ট করুন", f"login:{prof_key}".encode())]],
            )
            return

        uc = user_clients[acc_id]
        status_msg = await event.reply("🔍 লিংকটি যাচাই করা হচ্ছে...")
        try:
            inv_match = re.search(r"t\.me/(?:\+|joinchat/)([a-zA-Z0-9_-]+)", raw_text)
            entity = None
            if inv_match:
                invite_hash = inv_match.group(1)
                try:
                    updates = await uc(functions.messages.ImportChatInviteRequest(invite_hash))
                    if getattr(updates, "chats", None):
                        entity = updates.chats[0]
                except UserAlreadyParticipantError:
                    chk = await uc(functions.messages.CheckChatInviteRequest(invite_hash))
                    entity = getattr(chk, "chat", None)
            if entity is None:
                post_info = parse_telegram_link(raw_text)
                if post_info:
                    entity = await uc.get_entity(post_info["channel"])
                else:
                    clean = clean_chat_input(raw_text)
                    entity = await uc.get_entity(clean)

            if entity is None or isinstance(entity, types.User):
                raise ValueError("এটি কোনো গ্রুপ বা চ্যানেলের লিংক নয়!")

            peer_id = normalize_peer_id(entity)
            title = getattr(entity, "title", None) or getattr(entity, "username", str(peer_id))
            src_canons = {to_canonical_id(x) for x in profile["source_ids"]}

            if to_canonical_id(peer_id) not in src_canons:
                profile["source_ids"].append(peer_id)
                profile["source_titles"][str(peer_id)] = title
                save_state()

            await scan_account_dialogs(acc_id, force_refresh=True)
            await safe_edit_by_id(
                event.chat_id,
                status_msg.id,
                f"✅ <b>নতুন সোর্স গ্রুপ যুক্ত হয়েছে:</b> {h(title)} (<code>{peer_id}</code>)\n\n"
                f"📥 মোট সক্রিয় সোর্স: <code>{len(profile['source_ids'])}</code> টি\n"
                f"📤 মোট সক্রিয় টার্গেট: <code>{len(profile['target_ids'])}</code> টি",
                buttons=[
                    [Button.inline("🚀 সব ভিডিও সিঙ্ক করুন", f"sync:{prof_key}:0".encode())],
                    [Button.inline("🔙 মূল ড্যাশবোর্ড", f"home:{prof_key}".encode())],
                ],
            )
        except Exception as e:
            logger.error(f"Link resolve error: {e}")
            await safe_edit_by_id(
                event.chat_id,
                status_msg.id,
                f"❌ লিংকটি রিড করা যায়নি: <code>{h(e)}</code>",
                buttons=[[Button.inline("📥 সোর্স গ্রুপ ম্যানেজার খুলুন", f"src_pg:{prof_key}:0".encode())]],
            )

# ==================== CLEANUP & HEALTH SERVER ====================

async def pending_login_reaper():
    while True:
        await asyncio.sleep(60)
        now = time.monotonic()
        for uid in list(pending_logins.keys()):
            st = pending_logins.get(uid)
            if st and st.get("verifying"):
                continue
            if st and (now - st.get("created_at", now) > 300):
                try:
                    if st.get("client") is not None:
                        await st["client"].disconnect()
                except Exception:
                    pass
                pending_logins.pop(uid, None)
        for uid in list(pending_link_hunts.keys()):
            hst = pending_link_hunts.get(uid)
            if hst and (now - hst.get("created_at", now) > 600):
                pending_link_hunts.pop(uid, None)
        for uid in list(pending_user_exports.keys()):
            ust = pending_user_exports.get(uid)
            if ust and (now - ust.get("created_at", now) > 600):
                pending_user_exports.pop(uid, None)
        for uid in list(pending_filter_inputs.keys()):
            fst = pending_filter_inputs.get(uid)
            if fst and (now - fst.get("created_at", now) > 600):
                pending_filter_inputs.pop(uid, None)
        for uid in list(pending_backups.keys()):
            bst = pending_backups.get(uid)
            if bst and (now - bst.get("created_at", now) > 600):
                pending_backups.pop(uid, None)

async def handle_health(reader, writer):
    try:
        try:
            req = await asyncio.wait_for(reader.read(1024), timeout=2.0)
        except asyncio.TimeoutError:
            req = b"GET / HTTP/1.1\r\n"
        is_head = req.startswith(b"HEAD ")
        body = b'{"status": "ok", "app": "Telegram Multi-Account Forwarder"}'
        headers = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: application/json\r\n"
            b"Cache-Control: no-store\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n"
            b"Connection: close\r\n\r\n"
        )
        writer.write(headers if is_head else (headers + body))
        await writer.drain()
        writer.close()
        await writer.wait_closed()
    except Exception:
        pass

async def start_health_server():
    port = int(os.getenv("PORT", 8080))
    try:
        server = await asyncio.start_server(handle_health, "0.0.0.0", port)
        logger.info(f"🌐 Health server running on port {port}")
        async with server:
            await server.serve_forever()
    except Exception as e:
        logger.warning(f"Health server failed on port {port}: {e}")

# ==================== MAIN RUNNER ====================

async def main():
    cleanup_temp_dir()
    logger.info("=" * 60)
    logger.info("🚀 Telegram Multi-Account & Channel-Aware Forwarder Online")
    logger.info("=" * 60)

    asyncio.create_task(start_health_server())
    asyncio.create_task(video_forward_worker())
    asyncio.create_task(auto_join_worker())
    asyncio.create_task(maintenance_cleanup_worker())
    asyncio.create_task(pending_login_reaper())

    # 1. Start default owner account from SESSION_STRING if provided
    if SESSION_STRING:
        try:
            uid, client = await start_user_account(SESSION_STRING)
            asyncio.create_task(run_client_forever(client, f"User:{uid}"))
            asyncio.create_task(scan_account_dialogs(uid, force_refresh=False))
        except Exception as e:
            logger.error(f"Failed starting primary SESSION_STRING client: {e}")

    # 2. Start any additional saved user accounts from state
    for uid_str, acc in list(app_state.get("accounts", {}).items()):
        uid_int = int(uid_str)
        if uid_int not in user_clients and acc.get("session_string"):
            try:
                uid, client = await start_user_account(acc["session_string"], acc.get("phone", ""))
                asyncio.create_task(run_client_forever(client, f"User:{uid}"))
                asyncio.create_task(scan_account_dialogs(uid, force_refresh=False))
            except Exception as e:
                logger.warning(f"Saved account {uid_str} failed to connect: {e}")

    # 3. Start Bot Client (with auto-recovery if env BOT_SESSION_STRING is stale/duplicated)
    cfg_ok, cfg_err = validate_config()
    if not cfg_ok:
        raise RuntimeError(f"Configuration error: {cfg_err} (set BOT_TOKEN in Render Environment Variables)")
    try:
        await bot_client.start(bot_token=BOT_TOKEN)
    except (tl_errors.AuthKeyDuplicatedError, tl_errors.AuthKeyUnregisteredError) as e:
        await _recover_bot_session(bot_client, f"Saved bot session invalid ({type(e).__name__})")
    me_bot = await bot_client.get_me()
    global runtime_bot_username
    if getattr(me_bot, "username", None):
        runtime_bot_username = me_bot.username.strip().lstrip("@")
    logger.info(f"✅ Bot Client Online: @{me_bot.username} (ID: {me_bot.id})")
    logger.info(f"👥 Connected Accounts: {len(user_clients)} | 🤖 Bot Known Chats: {len(app_state.get('bot_known_chats', {}))}")
    logger.info("=" * 60)

    await run_client_forever(bot_client, f"Bot:@{me_bot.username}")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n🛑 Stopped.")
