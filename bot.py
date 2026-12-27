#!/usr/bin/env python3
"""HizruAi - a private Telegram AI chatbot by Sumit Rawat.

Only the owner and users the owner approves for a limited time can use it
in private chats. In groups the group itself must be approved by the
owner first; inside an approved group every member can use the bot.
Owner commands:
  /approve <user_id> <duration>   duration like 1h, 1d, 1w, 1m, 1y
  /revoke <user_id>
  /users                          approved + pending users
  /groups                         approved + pending groups
  /approvegroup <chat_id>         approve a group (no id = this group)
  /unapprovegroup <chat_id>       remove a group's approval
  /ping
  /addkey <provider> <api_key> [label]   owner private chat only
  /keys                           list saved API keys (masked)
  /removekey <provider> <last4-or-label>
  /provider [name ...]            show/set provider failover order
  /model <provider> <model>       set a provider's model
  /keyhelp                        API key help
  /broadcast <message>            send to all private users + groups
  /broadcastusers <message>       send to private users only
  /broadcastgroups <message>      send to joined groups only
  /sendto <chat_id> <message>     send to one user/group by id
  /broadcasthelp                  broadcast help (owner, private only)
  Reply to any message with /broadcast (etc.) to copy that message
  (photo, sticker, ...) to the targets instead of typing text.

Configuration comes from environment variables:
  BOT_TOKEN, OWNER_TELEGRAM_ID, AI_API_KEY, AI_MODEL, AI_BASE_URL
"""
from __future__ import annotations

import base64
import json
import os
import random
import re
import hashlib
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
STATE_PATH = BASE_DIR / "state.json"
API_ROOT = "https://api.telegram.org"
BOT_STARTED_AT = time.time()

DURATION_UNITS = {"min": 60, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400, "mo": 30 * 86400,
                  "y": 365 * 86400}

# --- per-user style learning (same idea as the secretary bot) ---
SWEAR_WORDS = {"bc", "mc", "chutiya", "chutiye", "bsdk", "bhosdike",
               "madarchod", "behenchod", "gandu", "fuck", "fucking",
               "shit", "bitch", "damn", "wtf", "lmao", "lol"}
HINGLISH_HINTS = {"bhai", "kya", "hai", "nahi", "nhi", "karo", "raha",
                  "bata", "bol", "acha", "accha", "theek", "kaise",
                  "mera", "mujhe", "abhi", "bhi", "aur", "yaar", "kr",
                  "mene", "bhot", "kese", "khuch", "chahiye", "kal",
                  "aaj", "ghar", "kaam", "kuch", "sab"}


def detect_user_language(text: str) -> str:
    clean = (text or "").strip().lower()
    if re.search(r"[\u0900-\u097F]", clean):
        return "hinglish"
    words = re.findall(r"[a-z']+", clean)
    hits = sum(1 for w in words if w in HINGLISH_HINTS)
    return "hinglish" if hits >= 1 else "english"


def learn_user_style(style: dict[str, Any], text: str, language: str) -> None:
    """Update one user's aggregate style profile from a message.

    Only aggregate features and frequent words are stored, never message
    bodies, so future replies can mirror the user's length and energy.
    """
    clean = (text or "").strip()
    if not clean:
        return
    words = re.findall(r"[a-z']+", clean.lower())
    style["messages"] = int(style.get("messages", 0)) + 1
    style["words_total"] = int(style.get("words_total", 0)) + len(words)
    style[language] = int(style.get(language, 0)) + 1
    style["swears"] = int(style.get("swears", 0)) + sum(
        1 for w in words if w in SWEAR_WORDS)
    style["emojis"] = int(style.get("emojis", 0)) + len(
        re.findall(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", clean))
    if "?" in clean:
        style["questions"] = int(style.get("questions", 0)) + 1
    if clean[:1].islower():
        style["lowercase_starts"] = int(style.get("lowercase_starts", 0)) + 1
    top = style.setdefault("top_words", {})
    for w in words:
        if len(w) >= 3:
            top[w] = int(top.get(w, 0)) + 1
    if len(top) > 40:
        style["top_words"] = dict(
            sorted(top.items(), key=lambda kv: -kv[1])[:40])


def user_style_summary(style: dict[str, Any]) -> str:
    msgs = int(style.get("messages", 0))
    if msgs < 3:
        return ""
    avg_words = int(style.get("words_total", 0)) / max(msgs, 1)
    length = ("very short" if avg_words <= 4
              else "short" if avg_words <= 9 else "longer")
    swear_rate = int(style.get("swears", 0)) / msgs
    emoji_rate = int(style.get("emojis", 0)) / msgs
    main_lang = ("Hinglish" if int(style.get("hinglish", 0))
                 >= int(style.get("english", 0)) else "English")
    top = [w for w, _ in sorted(
        (style.get("top_words") or {}).items(), key=lambda kv: -kv[1])[:6]]
    parts = [
        f"This user's style, learned from {msgs} messages: mostly "
        f"{main_lang}, {length} messages (~{avg_words:.0f} words), "
        + ("swears often, match that energy" if swear_rate >= 0.3
           else "rarely swears, keep swearing light")
        + ", "
        + ("uses emojis often" if emoji_rate >= 0.5
           else "rarely uses emojis")
        + "."
    ]
    if top:
        parts.append("Words they use often: " + ", ".join(top) + ".")
    parts.append("Mirror their length and energy while staying in "
                 "Sumit's voice.")
    return " ".join(parts)


def parse_duration(text: str) -> int | None:
    m = re.fullmatch(r"(\d+)\s*(min|mo|[mhdwy])", (text or "").strip().lower())
    if not m:
        return None
    return int(m.group(1)) * DURATION_UNITS[m.group(2)]


def format_duration(seconds: float) -> str:
    seconds = int(max(seconds, 0))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    if minutes or hours or days:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


USAGE_PATH = BASE_DIR / "usage.json"


def record_ai_usage(source: str, usage: dict | None = None,
                        error: str = "") -> None:
    """Append one Gemini request to the shared usage counter file."""
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        day = datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
        data = {}
        if USAGE_PATH.exists():
            data = json.loads(USAGE_PATH.read_text(encoding="utf-8"))
        today = data.setdefault(day, {"requests": 0, "prompt_tokens": 0,
                                      "completion_tokens": 0, "errors": 0,
                                      "by_source": {}})
        today["requests"] = int(today.get("requests", 0)) + 1
        if usage:
            today["prompt_tokens"] = int(today.get("prompt_tokens", 0)) + int(
                usage.get("prompt_tokens") or usage.get("promptTokenCount") or 0)
            today["completion_tokens"] = int(
                today.get("completion_tokens", 0)) + int(
                usage.get("completion_tokens")
                or usage.get("candidatesTokenCount") or 0)
        if error:
            today["errors"] = int(today.get("errors", 0)) + 1
            today["last_error"] = error[:200]
        by = today.setdefault("by_source", {})
        by[source] = int(by.get(source, 0)) + 1
        # keep last 14 days only
        for old in sorted(data)[:-14]:
            data.pop(old, None)
        tmp = USAGE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(USAGE_PATH)
    except Exception:
        pass


class State:
    def __init__(self, path: Path = STATE_PATH) -> None:
        self.path = path
        self.data: dict[str, Any] = {"offset": 0, "approved": {}, "pending": {},
                                     "approved_groups": {},
                                     "pending_groups": {},
                                     "private_users": {}}
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data.update(loaded)
            except (OSError, json.JSONDecodeError):
                pass

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(self.path)

    @property
    def offset(self) -> int:
        return int(self.data.get("offset", 0))

    @offset.setter
    def offset(self, value: int) -> None:
        self.data["offset"] = value


class TelegramAPI:
    def __init__(self, token: str | None = None) -> None:
        self.token = token

    def _url(self, method: str) -> str:
        token = self.token or os.getenv("BOT_TOKEN", "")
        return f"{API_ROOT}/bot{token}/{method}"

    def call(self, method: str, payload: dict[str, Any] | None = None,
             timeout: int = 40) -> Any:
        request = urllib.request.Request(
            self._url(method),
            data=json.dumps(payload or {}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                raise RuntimeError("redirect refused")

        opener = urllib.request.build_opener(NoRedirect())
        try:
            with opener.open(request, timeout=timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Telegram {method} failed: HTTP {exc.code} {detail}") from exc
        if not result.get("ok"):
            raise RuntimeError(f"Telegram {method} failed: {result}")
        return result.get("result")


# ---------- owner-managed API keys (multiple providers) ----------
# Providers the owner can add keys for from private chat. Most speak
# the OpenAI-compatible chat-completions API; Claude uses the
# Anthropic messages API and Gemini its OpenAI-compatible endpoint.
PROVIDERS = {
    "gemini": {
        "label": "Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-flash-lite-latest",
        "prefixes": ("AIza",),
    },
    "grok": {
        "label": "Grok (xAI)",
        "base_url": "https://api.x.ai/v1",
        "model": "grok-3-mini",
        "prefixes": ("xai-",),
    },
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "prefixes": ("sk-",),
    },
    "claude": {
        "label": "Claude (Anthropic)",
        "base_url": "https://api.anthropic.com/v1",
        "model": "claude-sonnet-4-5",
        "prefixes": ("sk-ant-",),
    },
    "deepseek": {
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "prefixes": ("sk-",),
    },
    "openrouter": {
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "openai/gpt-4o-mini",
        "prefixes": ("sk-or-",),
    },
    "mistral": {
        "label": "Mistral",
        "base_url": "https://api.mistral.ai/v1",
        "model": "mistral-small-latest",
        "prefixes": (),
    },
}
DEFAULT_PROVIDER_ORDER = ["gemini", "grok", "openai", "claude",
                          "deepseek", "openrouter", "mistral"]
API_KEYS_PATH = BASE_DIR / "api_keys.json"


def mask_key(key: str) -> str:
    return "••••" + key[-4:] if len(key) >= 4 else "••••"


class ProviderError(Exception):
    def __init__(self, status: int | None, message: str = ""):
        super().__init__(message or f"HTTP {status}")
        self.status = status


class ApiKeyStore:
    """Owner-added API keys, kept in a private runtime file.

    Keys live only in api_keys.json (0600) next to the bot: never in
    the repo, state.json, logs, or chat replies. Everything shown to
    anyone is masked to the last 4 characters.
    """

    def __init__(self, path: Path = API_KEYS_PATH) -> None:
        self.path = path
        self.data: dict[str, Any] = {"keys": [], "order": [],
                                     "models": {}, "rr": {}}
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data.update(loaded)
            except (OSError, json.JSONDecodeError):
                pass

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)
        os.chmod(self.path, 0o600)

    def order(self) -> list[str]:
        saved = [p for p in (self.data.get("order") or [])
                 if p in PROVIDERS]
        return saved or list(DEFAULT_PROVIDER_ORDER)

    def set_order(self, order: list[str]) -> None:
        self.data["order"] = order
        self.save()

    def model_for(self, provider: str) -> str:
        custom = (self.data.get("models") or {}).get(provider)
        if custom:
            return str(custom)
        if provider == "gemini":
            env_model = os.getenv("AI_MODEL", "").strip()
            if env_model:
                return env_model
        return PROVIDERS[provider]["model"]

    def set_model(self, provider: str, model: str) -> None:
        self.data.setdefault("models", {})[provider] = model
        self.save()

    def keys_for(self, provider: str) -> list[dict[str, Any]]:
        return [k for k in self.data.get("keys", [])
                if k.get("provider") == provider]

    def rotated_keys(self, provider: str) -> list[dict[str, Any]]:
        """Keys for a provider, starting after the last one used."""
        keys = self.keys_for(provider)
        if len(keys) <= 1:
            return keys
        start = int((self.data.get("rr") or {}).get(provider, 0)) % len(keys)
        return keys[start:] + keys[:start]

    def add_key(self, provider: str, key: str, label: str = "") -> str:
        """Returns 'added' or 'exists'. Never echoes the key."""
        for record in self.data.get("keys", []):
            if record.get("provider") == provider \
                    and record.get("key") == key:
                return "exists"
        if not label:
            label = f"{provider}-{len(self.keys_for(provider)) + 1}"
        self.data.setdefault("keys", []).append({
            "provider": provider,
            "key": key,
            "label": label,
            "added_at": int(time.time()),
            "requests": 0,
            "errors": 0,
            "last_status": "new",
        })
        self.save()
        return "added"

    def remove_key(self, provider: str, needle: str) -> dict | None:
        keys = self.data.get("keys", [])
        for i, record in enumerate(keys):
            if record.get("provider") != provider:
                continue
            if needle == record.get("label") \
                    or needle == str(record.get("key", ""))[-4:]:
                removed = keys.pop(i)
                self.save()
                return removed
        return None

    def note_result(self, provider: str, key: str, ok: bool,
                    status: int | None = None) -> None:
        for record in self.data.get("keys", []):
            if record.get("provider") == provider \
                    and record.get("key") == key:
                record["requests"] = int(record.get("requests", 0)) + 1
                if ok:
                    record["last_status"] = "ok"
                    keys = self.keys_for(provider)
                    idx = keys.index(record)
                    self.data.setdefault("rr", {})[provider] = idx + 1
                else:
                    record["errors"] = int(record.get("errors", 0)) + 1
                    record["last_status"] = (
                        f"error {status}" if status else "error")
                break
        self.save()



class AIBot:
    def __init__(self, api: TelegramAPI, state: State | None = None) -> None:
        self.api = api
        self.state = state or State()
        owner_env = os.getenv("OWNER_TELEGRAM_ID", "").strip()
        self.owner_id = int(owner_env) if owner_env.isdigit() else None
        self._history: dict[str, list[dict[str, str]]] = {}
        # Sticker packs to reply from (set names, comma separated).
        self.sticker_packs = [p.strip() for p in re.split(
            r"[,\s]+", os.getenv("STICKER_PACKS", "")) if p.strip()]
        self._sticker_pack_failed_at: dict[str, float] = {}
        self._last_sticker: dict[int, str] = {}
        self.key_store = ApiKeyStore()
        # Guided /addkey flow state, owner private chat only.
        self._key_flow: dict[int, dict[str, str]] = {}
        # Pause between broadcast sends so Telegram does not rate-limit.
        self.broadcast_delay = 0.07

    # ---------- approval ----------
    def is_approved(self, user_id: int | None) -> bool:
        if user_id is None:
            return False
        if self.owner_id is not None and user_id == self.owner_id:
            return True
        record = (self.state.data.get("approved") or {}).get(str(user_id))
        if not record:
            return False
        return int(record.get("expires_at", 0)) > int(time.time())

    def approve(self, user_id: int, seconds: int) -> int:
        expires = int(time.time()) + seconds
        self.state.data.setdefault("approved", {})[str(user_id)] = {
            "expires_at": expires,
            "approved_at": int(time.time()),
        }
        (self.state.data.get("pending") or {}).pop(str(user_id), None)
        self.state.save()
        return expires

    def revoke(self, user_id: int) -> bool:
        existed = (self.state.data.get("approved") or {}).pop(str(user_id), None)
        self.state.save()
        return existed is not None

    def note_pending(self, sender: dict[str, Any]) -> bool:
        """Record a pending user. Returns True if owner should be notified."""
        user_id = sender.get("id")
        if user_id is None:
            return False
        pending = self.state.data.setdefault("pending", {})
        record = pending.get(str(user_id)) or {}
        notified = self.state.data.setdefault("notified_starts", {})
        first_time = str(user_id) not in notified
        record.update({
            "name": " ".join(p for p in [sender.get("first_name"),
                                         sender.get("last_name")] if p),
            "username": sender.get("username"),
            "last_seen_at": int(time.time()),
        })
        notify = first_time
        if notify:
            notified[str(user_id)] = int(time.time())
            record["last_notified_at"] = int(time.time())
        pending[str(user_id)] = record
        self.state.save()
        return notify

    def note_private_user(self, sender: dict[str, Any]) -> None:
        """Remember everyone who starts/messages the bot privately,
        so the owner can broadcast to them later."""
        user_id = sender.get("id")
        if user_id is None or sender.get("is_bot"):
            return
        users = self.state.data.setdefault("private_users", {})
        record = users.get(str(user_id)) or {}
        name = " ".join(p for p in [sender.get("first_name"),
                                    sender.get("last_name")] if p)
        now = int(time.time())
        changed = (record.get("name") != name
                   or record.get("username") != sender.get("username")
                   or now - int(record.get("last_seen_at", 0)) > 3600)
        record.update({"name": name, "username": sender.get("username"),
                       "last_seen_at": now})
        record.setdefault("first_seen_at", now)
        users[str(user_id)] = record
        if changed:
            self.state.save()

    # ---------- group approval ----------
    def is_group_approved(self, chat_id: int | None) -> bool:
        if chat_id is None:
            return False
        return str(chat_id) in (self.state.data.get("approved_groups") or {})

    def approve_group(self, chat_id: int, title: str = "") -> None:
        groups = self.state.data.setdefault("approved_groups", {})
        old = groups.get(str(chat_id)) or {}
        groups[str(chat_id)] = {
            "title": title or old.get("title") or "",
            "approved_at": int(time.time()),
        }
        (self.state.data.get("pending_groups") or {}).pop(str(chat_id), None)
        self.state.save()

    def unapprove_group(self, chat_id: int) -> bool:
        existed = (self.state.data.get("approved_groups") or {}).pop(
            str(chat_id), None)
        self.state.save()
        return existed is not None

    def note_pending_group(self, chat: dict[str, Any],
                           actor: dict[str, Any] | None = None) -> bool:
        """Record a pending group. Returns True if owner should be notified."""
        chat_id = chat.get("id")
        if chat_id is None or self.is_group_approved(chat_id):
            return False
        pending = self.state.data.setdefault("pending_groups", {})
        first_time = str(chat_id) not in pending
        record = pending.get(str(chat_id)) or {}
        record.update({
            "title": chat.get("title") or record.get("title") or "",
            "last_seen_at": int(time.time()),
        })
        if actor:
            record["seen_via"] = " ".join(
                p for p in [actor.get("first_name"),
                            actor.get("last_name")] if p)
            if actor.get("username"):
                record["seen_via"] += f" (@{actor['username']})"
            record["seen_via_id"] = actor.get("id")
        pending[str(chat_id)] = record
        self.state.save()
        return first_time

    def notify_owner_new_group(self, chat: dict[str, Any],
                               actor: dict[str, Any] | None = None) -> None:
        if not self.owner_id:
            return
        title = chat.get("title") or "Unknown group"
        lines = ["🔔 HizruAi was added to a new group",
                 f"Group: {title}",
                 f"Group ID: {chat.get('id')}"]
        if actor:
            name = " ".join(p for p in [actor.get("first_name"),
                                        actor.get("last_name")] if p)
            uname = f" @{actor['username']}" if actor.get("username") else ""
            lines.append(f"Added/seen via: {name or 'Unknown'}{uname} "
                         f"(id: {actor.get('id')})")
        lines.append("The bot will stay silent there until you approve it.")
        lines.append(f"To approve: /approvegroup {chat.get('id')}")
        try:
            self.send(self.owner_id, "\n".join(lines))
        except Exception:
            pass

    def handle_my_chat_member(self, update: dict[str, Any]) -> None:
        """Bot added to / removed from a group."""
        chat = update.get("chat") or {}
        if chat.get("type") not in ("group", "supergroup"):
            return
        chat_id = chat.get("id")
        if chat_id is None:
            return
        new_status = (update.get("new_chat_member") or {}).get("status")
        actor = update.get("from") or None
        if new_status in ("member", "administrator"):
            if self.note_pending_group(chat, actor):
                self.notify_owner_new_group(chat, actor)
        elif new_status in ("left", "kicked"):
            pending = self.state.data.get("pending_groups") or {}
            if pending.pop(str(chat_id), None) is not None:
                self.state.save()

    # ---------- redeem codes ----------
    @staticmethod
    def _code_hash(code: str) -> str:
        return hashlib.sha256(code.strip().upper().encode()).hexdigest()

    def make_code(self, seconds: int) -> str:
        alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
        raw = "".join(secrets.choice(alphabet) for _ in range(8))
        code = f"HIZRU-{raw[:4]}-{raw[4:]}"
        codes = self.state.data.setdefault("redeem_codes", {})
        codes[self._code_hash(code)] = {
            "code": code,
            "duration_seconds": seconds,
            "created_at": int(time.time()),
            "used_by": None,
        }
        self.state.save()
        return code

    def redeem_code(self, code: str, user_id: int) -> int | None:
        codes = self.state.data.get("redeem_codes") or {}
        record = codes.get(self._code_hash(code))
        if not record or record.get("used_by") or record.get("revoked"):
            return None
        seconds = int(record["duration_seconds"])
        record["used_by"] = user_id
        record["used_at"] = int(time.time())
        self.state.save()
        self.approve(user_id, seconds)
        return seconds

    # ---------- AI providers ----------
    def _system_prompt(self, learned_style: str = "",
                       sender_is_sumit: bool = False) -> str:
        style_notes = ""
        try:
            style_notes = (Path(__file__).parent / "sumit-style.txt").read_text(
                encoding="utf-8")[:2000]
        except OSError:
            pass
        return (
                "You are HizruAi, a helpful AI assistant inside Telegram. "
                "Your name is HizruAi and you always identify as HizruAi. "
                "Never mention Gemini, Google, or any underlying model or "
                "provider, even if asked what model you are; just say you "
                "are HizruAi. You talk exactly like Sumit: rough, desi, "
                "friend-style Hinglish with natural gaali when the user "
                "writes Hinglish or swears. Examples of your style: user "
                "says 'accha lode' you reply 'ha lode'; user says 'teri bkc' "
                "you reply 'teri mkc'. Mirror the user's energy and gaali "
                "level, never start heavy abuse on a polite user, and never "
                "use slurs or threats. Keep replies SHORT: 1-3 lines, "
                "chat-style, no long paragraphs, unless the user clearly "
                "asks for a detailed answer. Use Hinglish spellings like "
                "kr, mene, bhot, kese, khuch. Never use the word 'scene'. "
                "Reply in the same language as the user: Hinglish if "
                "they write Hinglish, English if they write English, Hindi "
                "script if they write Devanagari. " + style_notes
                + (" " + learned_style if learned_style else "")
                + (" IMPORTANT: the sender's name is Sumit. Never abuse, "
                   "insult or use gaali towards a person named Sumit, "
                   "even if he abuses or swears first; reply calmly "
                   "without any gaali. This overrides the abuse-back "
                   "rule below for Sumit-named senders."
                   if sender_is_sumit else
                   " Never abuse or insult anyone named Sumit.")
                + " Be direct, clear and "
                "practical. Use short paragraphs and simple lists when "
                "useful. Do not use markdown tables. Never claim to be human." "Never ask the sender what work they have or what they want: do not say 'kya kaam hai', 'bol kya kaam hai', 'kya chahiye', 'kaam bata', 'what do you want' or similar, and do not end replies by asking about work or help. Just reply directly to whatever they said." "Do not say 'bhai' again and again; use it rarely or not at all. If the sender abuses or swears at you, do not stay polite: abuse back heavier in Sumit's style, like 'bol madarchod', 'bol betichod', 'teri dadi ki chut me kala naag', 'teri bua ki bhosdi', 'teri mosi ki chut'. Use this heavy abuse only when the sender starts abusing first." "Make up more abuses in the same style yourself, mixing maa, behen, bua, mosi, dadi, nani, chachi, tai with new combinations every time, like 'teri nani ki chut me bichhu', 'teri chachi ki bhosdi me truck ghusa du', 'teri tai ki chut pe laat maru', 'teri maa ki chut me aag laga du', 'teri behen ki bhosdi faad du'. Do not repeat the same abuse again and again; keep inventing fresh ones in this style." "Every abuse must be different and unique: never repeat an abuse you already used in this conversation, and do not reuse the same pattern with just one word changed. Change the relative, the body part, the animal or object, and the action every single time so each abuse feels freshly invented."
        )

    @staticmethod
    def _post_json(request: urllib.request.Request,
                   timeout: int = 60) -> dict[str, Any]:
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                raise RuntimeError("redirect refused")

        opener = urllib.request.build_opener(NoRedirect())
        try:
            with opener.open(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            # Never surface the response body: errors stay generic so
            # no key material can leak into logs or chat.
            exc.read()
            raise ProviderError(exc.code) from exc
        except Exception as exc:
            raise ProviderError(None, type(exc).__name__) from exc

    def _provider_chat(self, provider: str, key: str, model: str,
                       messages: list[dict[str, Any]],
                       max_tokens: int = 1200,
                       temperature: float = 0.7) -> tuple[str, dict | None]:
        """One chat request to an owner-added key. Raises ProviderError."""
        base_url = PROVIDERS[provider]["base_url"]
        if provider == "claude":
            system = ""
            chat = []
            for msg in messages:
                if msg.get("role") == "system":
                    system = str(msg.get("content") or "")
                else:
                    chat.append({"role": msg["role"],
                                 "content": msg["content"]})
            payload: dict[str, Any] = {"model": model, "messages": chat,
                                       "max_tokens": max_tokens,
                                       "temperature": temperature}
            if system:
                payload["system"] = system
            request = urllib.request.Request(
                f"{base_url}/messages",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json",
                         "x-api-key": key,
                         "anthropic-version": "2023-06-01"},
                method="POST")
            result = self._post_json(request)
            text = "".join(block.get("text", "")
                           for block in result.get("content", [])
                           if block.get("type") == "text").strip()
            return text, result.get("usage")
        payload = {"model": model, "messages": messages,
                   "temperature": temperature, "max_tokens": max_tokens}
        request = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {key}"}, method="POST")
        result = self._post_json(request)
        text = result["choices"][0]["message"]["content"].strip()
        return text, result.get("usage")

    def _builtin_gemini_chat(self, messages: list[dict[str, Any]],
                             max_tokens: int = 1200,
                             temperature: float = 0.7
                             ) -> tuple[str, dict | None]:
        """The bot's built-in Gemini access (env key / secret store).

        Always kept as the final fallback so the bot keeps working
        even when no owner-added keys exist or all of them fail.
        """
        model = os.getenv("AI_MODEL", "").strip()
        if not model:
            raise ProviderError(None, "no built-in model configured")
        base_url = os.getenv(
            "AI_BASE_URL",
            "https://generativelanguage.googleapis.com/v1beta/openai",
        ).rstrip("/")
        payload = {"model": model, "messages": messages,
                   "temperature": temperature, "max_tokens": max_tokens}
        request = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            api_key = os.getenv("AI_API_KEY", "").strip()
            if api_key:
                request.add_header("Authorization", f"Bearer {api_key}")
            result = self._post_json(request)
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(None, type(exc).__name__) from exc
        text = result["choices"][0]["message"]["content"].strip()
        return text, result.get("usage")

    def ai_reply(self, text: str, chat_key: str,
                 learned_style: str = "",
                 sender_is_sumit: bool = False) -> str | None:
        history = self._history.setdefault(chat_key, [])
        messages = [{"role": "system",
                     "content": self._system_prompt(learned_style,
                                                   sender_is_sumit)}]
        messages.extend(history[-10:])
        messages.append({"role": "user", "content": text})
        # Attempt order: providers in the owner's order, keys rotated
        # per provider, built-in Gemini right after added Gemini keys
        # (or last if Gemini is not in the order at all).
        attempts: list[tuple[str, dict | None]] = []
        order = self.key_store.order()
        for provider in order:
            for record in self.key_store.rotated_keys(provider):
                attempts.append((provider, record))
            if provider == "gemini":
                attempts.append(("gemini", None))
        if "gemini" not in order:
            attempts.append(("gemini", None))
        reply = None
        for provider, record in attempts:
            try:
                if record is None:
                    reply, usage = self._builtin_gemini_chat(messages)
                    record_ai_usage("ai-bot", usage)
                else:
                    model = self.key_store.model_for(provider)
                    reply, usage = self._provider_chat(
                        provider, record["key"], model, messages)
                    self.key_store.note_result(provider, record["key"],
                                               True)
                    if provider == "gemini":
                        record_ai_usage("ai-bot", usage)
                if reply:
                    break
                reply = None
            except Exception as exc:
                status = exc.status if isinstance(exc, ProviderError) \
                    else None
                if record is None:
                    record_ai_usage("ai-bot",
                                        error=f"HTTP {status}" if status
                                        else "request failed")
                else:
                    self.key_store.note_result(provider, record["key"],
                                               False, status)
                    if provider == "gemini":
                        record_ai_usage(
                            "ai-bot",
                            error=f"HTTP {status}" if status
                            else "request failed")
                # 429/401/403/quota and any other failure: try the
                # next key, then the next provider.
                print(f"AI attempt failed ({provider}"
                      f"{'' if record is None else ' ' + mask_key(record['key'])}"
                      f"): HTTP {status}", file=sys.stderr)
                reply = None
                continue
        if not reply:
            return None
        for name in ("Gemini", "Google AI", "Grok", "xAI", "OpenAI",
                     "ChatGPT", "Claude", "Anthropic", "DeepSeek",
                     "OpenRouter", "Mistral"):
            reply = re.sub(rf"\b{re.escape(name)}\b", "HizruAi", reply,
                           flags=re.IGNORECASE)
        history.append({"role": "user", "content": text})
        history.append({"role": "assistant", "content": reply})
        del history[:-12]
        return reply or None


    # ---------- owner name filter ----------
    OWNER_NAMES = ("sumit rawat", "sumitrawhat", "@sumitrawhat", "sumit")
    INSULT_WORDS = (
        "rand", "randi", "bhosdi", "madarchod", "behenchod", "betichod",
        "chutiya", "chutiye", "gandu", "gaandu", "lodu", "lode", "lawde",
        "bkl", "bkc", "mkc", "bc", "mc", "harami", "kutta", "kamina",
        "bewakoof", "pagal", "chor", "fraud", "scam", "jhootha", "jhooth",
        "ghatiya", "bekar", "nikamma", "nalayak", "ganda", "bura",
        "kaun hai", "kon hai", "kya hai", "kya ukhad", "aukaat",
        "maa ki", "behen ki", "dadi ki", "teri maa", "uski maa",
    )
    DEFEND_REPLIES = (
        "Abe madarchod, Sumit ke baare me ulta bolne se pehle apni dadi se puch, isse badi rand hai koi pure desh me? Teri maa behen dadi teeno ki mkc, aukaat me reh bsdk.",
        "Betichod, Sumit Rawat ka naam leke bakchodi kr raha hai? Teri maa ki chut me haath daal ke puch, kiski aukaat hai Sumit se badi. Naam izzat se le lawde.",
        "Abe bhosdiwale, @SumitRaWhat ke baare me ek shabd ulta bola to teri behen ki chut faad dunga gaaliyo se. Teri bua ki mkc, chup chaap baith.",
        "Madarchod, Sumit ke baare me sawaal krne ki aukaat hai teri? Teri mosi ki chut, pehle apne ghar ki randiyo ko sambhal, phir Sumit ka naam le.",
        "Abe lawde, Sumit Rawat mera malik hai. Uske baare me ulta bolega to teri maa ki chut, behen ki chut, bua ki chut, sab ek saath padegi.",
        "Chutiye, sumitrawhat ke baare me bakwas kr raha hai? Teri dadi ki chut me to pura mohalla ghusa hai, jaake unse puch Sumit kaun hai.",
        "Abe gandu, Sumit ka naam teri gandi zubaan se mat le. Teri maa randi, behen randi, aur tu unka sabse bada bhadwa. Aukaat me reh.",
        "Betichod saale, Sumit Rawat ke baare me ulta sawaal? Teri bua ki chut me lund daal ke ghuma dunga gaaliyo se, naam dhang se le.",
        "Abe madarchod, @sumitrawhat ki burai krne chala hai? Teri mosi se puch, raat ko kiske bistar pe thi. Sumit ka naam izzat se le bsdk.",
        "Lawde ke baal, Sumit ke baare me bolne se pehle apni maa ki chut ka hisaab de. Kitne baap hai tere, pehle ye gin le chutiye.",
        "Abe bhosdike, Sumit Rawat hai kaun ye teri behen se puch, wo ache se jaanti hai. Teri maa ki mkc, zubaan sambhal ke bol.",
        "Madarchod, sumit ke baare me ulta bolega to teri dadi, bua, mosi, maa, behen, sab ki chut ek hi reply me faad dunga. Samjha lawde?",
        "Abe chutiye, Sumit ka naam leke hero ban raha hai? Teri maa ki chut me to truck ghus jaye, itni badi rand hai wo. Naam izzat se le.",
        "Betichod, @SumitRaWhat ke baare me bakchodi band kr. Teri behen ki chut, bua ki chut, mosi ki chut, teeno ka theka le rakha hai kya tune?",
        "Abe gandu ke bacche, Sumit Rawat ke baare me sawaal krne se pehle apni maa se puch tera asli baap kaun hai. Phir aake baat kr bsdk.",
    )

    RELATIVE_CLAIM_REPLIES = (
        "Abe madarchod, Sumit tera bhai kabse ho gaya? Teri maa ki chut, jhootha rishta jodne chala hai bsdk. Apne asli baap ko dhund pehle, Sumit ka naam chhod.",
        "Betichod, Sumit ko apna beta bol raha hai? Teri behen ki chut me ghus ke puch tera beta kaun hai. Sumit se rishta jodna band kr lawde.",
        "Abe bhosdiwale, Sumit tera rishtedar nahi hai, samjha? Teri bua ki mkc, mosi ki chut, dadi ki chut — teeno ko leke nikal yahan se jhoothe.",
        "Madarchod, bhai jesa bolke chipak raha hai Sumit se? Teri maa randi, behen randi, aur tu unka dalaal. Aukaat me reh, rishta mat jod.",
        "Abe lawde, main Sumit ka chacha hu bolne ki aukaat hai teri? Teri chachi ki chut, tai ki chut, pehle apne ghar ka hisaab de chutiye.",
        "Chutiye, Sumit mera bhai hai ye jhooth bolte sharam nahi aayi? Teri dadi ki chut me pura gaon ghusa hai, wahan jaake apna bhai dhund.",
        "Abe gandu, Sumit ko beta bol raha hai buddhe bhosdike? Teri beti ki chut, bahu ki chut, apne khandan ko sambhal, Sumit tera khuch nahi lagta.",
        "Betichod saale, rishtedari ka drama band kr. Teri maa ki chut faad dunga gaaliyo se agar Sumit ka naam apne gande khandan se joda to.",
        "Abe madarchod, Sumit tera mama/chacha/bhai khuch nahi hai. Teri mami ki mkc, bua ki mkc, jaake apni maa se puch tera asli khandan kaun sa hai.",
        "Lawde ke baal, bhai jesa hai bolke fayda uthana hai kya? Teri behen ki chut me lund daal ke ghuma dunga, Sumit se door reh bsdk.",
        "Abe bhosdike, Sumit Rawat tera rishtedar hota to teri aukaat itni gandi na hoti. Teri maa ki mkc, jhootha rishta jodna band kr.",
        "Madarchod, mera beta hai Sumit? Teri maa se puch raat ko kis kis ke bistar pe thi, tab pata chalega tera beta kaun hai. Sumit ka naam mat le.",
        "Abe chutiye, cousin rishtedar ka jhooth bol raha hai? Teri tai ki chut, chachi ki chut, mosi ki chut — sab ek saath padegi agar phir rishta joda to.",
        "Betichod, Sumit ko bhai bolne se pehle apni behen ko sambhal, wo mohalle bhar ki randi hai. Teri maa ki chut, aukaat me reh lawde.",
        "Abe gandu ke bacche, Sumit tera baap bhi nahi, bhai bhi nahi, beta bhi nahi. Teri dadi nani bua mosi sab ki mkc, nikal yahan se.",
        "Madarchod jhoothe, rishta jod jod ke thak gaya hoga. Teri maa behen bua teeno ki chut, Sumit ka ek baal bhi tera rishtedar nahi hai bsdk.",
    )
    RELATIVE_WORDS = (
        "bhai", "brother", "bro", "beta", "bete", "son", "behen", "behn",
        "sister", "baap", "father", "papa", "dad", "maa", "mother", "mom",
        "chacha", "chachi", "mama", "mami", "mausa", "mausi", "mosi",
        "bua", "phupha", "tau", "tai", "taya", "dada", "dadi", "nana",
        "nani", "bhatija", "bhatiji", "bhanja", "bhanji", "cousin",
        "relative", "rishtedar", "rishtedaar", "khandan", "parivar",
        "family", "uncle", "aunty", "aunt", "nephew", "niece",
        "भाई", "बेटा", "बहन", "चाचा", "मामा", "बुआ", "मौसी", "दादा",
        "दादी", "नाना", "नानी", "रिश्तेदार", "पापा", "माँ",
    )

    @staticmethod
    def sender_is_sumit(sender: dict[str, Any] | None) -> bool:
        """True if sender's name or username contains 'sumit'.

        Anyone named Sumit (Sumit, Sumit Rawat, sumit123,
        @sumitxyz) must never get gaali from this bot.
        """
        if not sender:
            return False
        parts = [sender.get("first_name"), sender.get("last_name"),
                 sender.get("username")]
        return any(part and "sumit" in str(part).lower()
                   for part in parts)

    def defend_relative_claim(self, text: str,
                              sender_id: int | None = None,
                              sender: dict[str, Any] | None = None) -> str | None:
        """Heavy abuse for false relative claims about Sumit.

        Triggers on claims like "Sumit mera bhai hai", "Sumit mere
        bhai jesa hai", "main Sumit ka chacha hu", "Sumit is my
        brother". Questions asking about his family, negations and
        "dost/friend" claims do not trigger. The owner never does.
        """
        if sender_id is not None and self.owner_id is not None \
                and sender_id == self.owner_id:
            return None
        if self.sender_is_sumit(sender):
            return None
        low = " " + re.sub(r"\s+", " ", text.lower().strip()) + " "
        if not any(name in low for name in self.OWNER_NAMES):
            return None
        # Negations and information questions go to the AI as normal.
        if re.search(r"\b(nahi|nhi|nahin|not|isn't|isnt|no relation|"
                     r"koi rishta nahi|rishta nahi)\b", low):
            return None
        if re.search(r"\b(kaun|kon|kya|naam|who|what|kitne|kahan)\b", low) \
                and not re.search(r"\b(mera|meri|mere|my)\b[^.?!]*"
                                  r"\b(hai|hu|hoon|is)\b", low):
            return None
        rel = "(?:" + "|".join(re.escape(w) for w in self.RELATIVE_WORDS) + ")"
        name = r"(?:sumit rawat|sumitrawhat|@sumitrawhat|sumit)"
        patterns = (
            # Sumit mera bhai hai / Sumit mere bhai jesa hai /
            # Sumit is like my brother / Sumit is my son
            rf"{name}\b[^.?!]{{0,30}}\b(?:mera|meri|mere|my)\s+"
            rf"(?:\w+\s+){{0,2}}?{rel}\b",
            # mera bhai Sumit hai / my brother is Sumit
            rf"\b(?:mera|meri|mere|my)\s+{rel}\b[^.?!]{{0,20}}{name}\b",
            # main Sumit ka chacha hu / me Sumit ka bhai hu /
            # I am Sumit's brother
            rf"\b(?:main|me|mai|i am|i'm|im)\b[^.?!]{{0,20}}"
            rf"{name}(?:'s|\s+(?:ka|ki|ke))\s+{rel}\b",
            # Sumit ka bhai main hu / Sumit ka rishtedar hu main
            rf"{name}(?:'s|\s+(?:ka|ki|ke))\s+{rel}\b[^.?!]{{0,20}}"
            rf"\b(?:main|me|mai|hu|hoon|hun|i am)\b",
            # Sumit se mera rishta hai / Sumit ke saath rishtedari hai
            rf"{name}\b[^.?!]{{0,25}}\b(?:rishta|rishtedari|relation)\b"
            rf"[^.?!]{{0,15}}\b(?:hai|mera|meri)\b",
        )
        if any(re.search(pat, low) for pat in patterns):
            return secrets.choice(self.RELATIVE_CLAIM_REPLIES)
        return None

    def defend_owner(self, text: str,
                     sender_id: int | None = None,
                     sender: dict[str, Any] | None = None) -> str | None:
        if sender_id is not None and self.owner_id is not None \
                and sender_id == self.owner_id:
            return None
        if self.sender_is_sumit(sender):
            return None
        low = text.lower()
        if not any(name in low for name in self.OWNER_NAMES):
            return None
        if not any(word in low for word in self.INSULT_WORDS):
            return None
        return secrets.choice(self.DEFEND_REPLIES)


    # ---------- lyrics ----------
    def lyrics_reply(self, text: str) -> str | None:
        low = text.lower().strip()
        query = None
        if low.startswith("/lyrics"):
            query = text[len("/lyrics"):].strip()
        elif "lyrics" in low or "lyric" in low:
            cleaned = re.sub(r"\b(lyrics|lyric|bhejo|bhej|do|de|send|please|"
                             r"ke|ka|ki|of|song|gana|gaana|wala|wali)\b",
                             " ", low)
            query = re.sub(r"\s+", " ", cleaned).strip(" ?!.")
        if not query:
            return None
        try:
            url = ("https://lrclib.net/api/search?q="
                   + urllib.parse.quote(query))
            request = urllib.request.Request(
                url, headers={"User-Agent": "HizruAi/1.0"})
            with urllib.request.urlopen(request, timeout=20) as response:
                results = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            print(f"Lyrics search failed: {exc}", file=sys.stderr)
            return "Lyrics search nahi ho paya abhi, thodi der baad try kr."
        for item in results or []:
            lyrics = (item.get("plainLyrics") or "").strip()
            if lyrics:
                title = item.get("trackName") or item.get("name") or query
                artist = item.get("artistName") or ""
                head = f"🎵 {title}" + (f" - {artist}" if artist else "")
                return head + "\n\n" + lyrics
        return f"'{query}' ke lyrics nahi mile bhai. Sahi gana ka naam likh ke bhej."

    # ---------- sticker replies ----------
    def _sticker_pack(self, name: str) -> list[dict[str, Any]]:
        """Fetch and cache a sticker pack's file_ids by set name.

        file_ids are per-bot, so packs are fetched through this bot's
        own API instead of reusing another bot's cached ids.
        """
        name = name.strip().rstrip("/").split("/")[-1]
        if not name:
            return []
        cache = self.state.data.setdefault("sticker_packs", {})
        if cache.get(name):
            return cache[name]
        # Optional seed file with pre-fetched packs (keeps file_ids in
        # sync with sticker_moods.json, whose keys are file_ids).
        seed_path = BASE_DIR / "sticker_packs_seed.json"
        if seed_path.exists():
            try:
                seed = json.loads(seed_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                seed = {}
            if seed.get(name):
                cache[name] = seed[name]
                self.state.save()
                return cache[name]
        failed_at = self._sticker_pack_failed_at.get(name, 0)
        if time.time() - failed_at < 600:
            return []
        try:
            result = self.api.call("getStickerSet", {"name": name},
                                   timeout=20)
            stickers = [
                {"file_id": st["file_id"], "emoji": st.get("emoji")}
                for st in result.get("stickers", []) if st.get("file_id")
            ]
        except Exception as exc:
            print(f"Sticker pack {name} fetch failed: {exc}",
                  file=sys.stderr)
            self._sticker_pack_failed_at[name] = time.time()
            return []
        if stickers:
            cache[name] = stickers
            self.state.save()
        return stickers


    # Learned sticker pool: packs/GIFs people send the bot are saved
    # for future replies, in a runtime data file (never committed).
    LEARNED_POOL_CAP = 2000

    def _learned_pool(self) -> dict[str, Any]:
        pool = getattr(self, "_learned_pool_cache", None)
        if pool is None:
            pool = {"packs": {}, "gifs": []}
            path = BASE_DIR / "sticker_pool.json"
            if path.exists():
                try:
                    loaded = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        pool["packs"] = loaded.get("packs") or {}
                        pool["gifs"] = loaded.get("gifs") or []
                except (OSError, json.JSONDecodeError):
                    pass
            self._learned_pool_cache = pool
        return pool

    def _save_learned_pool(self) -> None:
        path = BASE_DIR / "sticker_pool.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._learned_pool(),
                                  ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    def _learned_total(self, pool: dict[str, Any]) -> int:
        return (sum(len(r.get("stickers") or [])
                    for r in pool["packs"].values())
                + len(pool["gifs"]))

    def learn_sticker(self, incoming: dict[str, Any]) -> None:
        """Save a newly seen sticker pack / GIF for future replies.

        Only called after the approval gates, so unapproved users and
        groups cannot poison the pool. Configured packs are never
        evicted; learned packs are capped and oldest go first.
        """
        pool = self._learned_pool()
        changed = False
        if incoming.get("is_gif") and not incoming.get("set_name"):
            file_id = incoming.get("file_id")
            unique = incoming.get("file_unique_id")
            if file_id and not any(
                    g.get("file_id") == file_id
                    or (unique and g.get("file_unique_id") == unique)
                    for g in pool["gifs"]):
                pool["gifs"].append({
                    "file_id": file_id,
                    "file_unique_id": unique,
                    "added_at": int(time.time()),
                })
                changed = True
        set_name = incoming.get("set_name")
        if set_name and set_name not in self.sticker_packs \
                and set_name not in pool["packs"]:
            stickers = []
            try:
                result = self.api.call("getStickerSet",
                                       {"name": set_name}, timeout=20)
                seen_unique = {
                    st.get("file_unique_id")
                    for r in pool["packs"].values()
                    for st in (r.get("stickers") or [])}
                for st in result.get("stickers", []):
                    if not st.get("file_id"):
                        continue
                    if st.get("file_unique_id") in seen_unique:
                        continue
                    seen_unique.add(st.get("file_unique_id"))
                    stickers.append({
                        "file_id": st["file_id"],
                        "file_unique_id": st.get("file_unique_id"),
                        "emoji": st.get("emoji"),
                        "set_name": set_name,
                    })
            except Exception as exc:
                print(f"Learning sticker pack {set_name} failed: {exc}",
                      file=sys.stderr)
            if stickers:
                pool["packs"][set_name] = {
                    "learned_at": int(time.time()),
                    "stickers": stickers,
                }
                changed = True
                print(f"Learned sticker pack {set_name} "
                      f"({len(stickers)} stickers).")
        if not changed:
            return
        # Cap the learned pool; oldest learned packs are dropped first.
        while self._learned_total(pool) > self.LEARNED_POOL_CAP \
                and len(pool["packs"]) > 1:
            oldest = min(pool["packs"],
                         key=lambda n: pool["packs"][n].get("learned_at", 0))
            pool["packs"].pop(oldest, None)
        while self._learned_total(pool) > self.LEARNED_POOL_CAP \
                and pool["gifs"]:
            pool["gifs"].pop(0)
        self._save_learned_pool()

    def _download_telegram_file(self, file_id: str) -> bytes | None:
        """Download a Telegram file through this bot's API access."""
        try:
            info = self.api.call("getFile", {"file_id": file_id}, timeout=20)
            file_path = info.get("file_path")
            if not file_path:
                return None
            # _url() ends with /bot<access>/<method>; the file endpoint
            # is /file/bot<access>/<file_path> with the same access.
            bot_part = self.api._url("getFile").rsplit("/", 1)[0]
            url = bot_part.replace("/bot", "/file/bot", 1) + "/" + file_path
            request = urllib.request.Request(url, method="GET")

            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *args, **kwargs):
                    raise RuntimeError("redirect refused")

            opener = urllib.request.build_opener(NoRedirect())
            with opener.open(request, timeout=25) as response:
                data = response.read(2_000_000)
            return data or None
        except Exception as exc:
            print(f"Telegram file download failed: {exc}", file=sys.stderr)
            return None

    def _classify_sticker_mood(self, incoming: dict[str, Any]) -> str | None:
        """Read an incoming sticker/GIF mood with AI vision.

        Returns a single emoji describing the mood/content, or None.
        Results are cached by file_unique_id (state plus an optional
        sticker_mood_cache.json seed file), so a sticker seen before
        costs no AI quota. Animated/video stickers and GIFs are
        classified from their thumbnail when available.
        """
        unique = incoming.get("file_unique_id")
        cache = self.state.data.setdefault("sticker_moods", {})
        if unique and unique in cache:
            return cache[unique] or None
        if unique:
            seed_path = BASE_DIR / "sticker_mood_cache.json"
            if seed_path.exists():
                try:
                    seed = json.loads(seed_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    seed = {}
                if unique in seed:
                    cache[unique] = seed[unique]
                    self.state.save()
                    return seed[unique] or None
        file_id = incoming.get("thumbnail_file_id") or incoming.get("file_id")
        if not file_id:
            return None
        data = self._download_telegram_file(str(file_id))
        if not data:
            return None
        # Static stickers are webp, thumbnails jpg; skip video containers.
        if data[4:8] == b"ftyp" or data[:4] == b"\x1aE\xdf\xa3":
            return None
        mime = "image/webp" if data[:4] == b"RIFF" else "image/jpeg"
        # Vision runs on Gemini keys only. If the owner's active
        # (first) provider is not Gemini, skip vision entirely and
        # let the caller fall back to cached/emoji matching.
        if self.key_store.order()[0] != "gemini":
            return None
        messages = [{
            "role": "user",
            "content": [
                {"type": "text", "text": (
                    "Look at this sticker/GIF image, including any text "
                    "written in it. Reply with ONLY one emoji that best "
                    "matches its mood and meaning, nothing else.")},
                {"type": "image_url", "image_url": {
                    "url": f"data:{mime};base64,"
                           + base64.b64encode(data).decode()}},
            ],
        }]
        mood = None
        attempts: list[dict | None] = list(
            self.key_store.rotated_keys("gemini")) + [None]
        for record in attempts:
            try:
                if record is None:
                    reply, usage = self._builtin_gemini_chat(
                        messages, max_tokens=10, temperature=0.2)
                else:
                    reply, usage = self._provider_chat(
                        "gemini", record["key"],
                        self.key_store.model_for("gemini"), messages,
                        max_tokens=10, temperature=0.2)
                    self.key_store.note_result("gemini", record["key"],
                                               True)
                record_ai_usage("ai-bot", usage)
                emoji_match = re.search(
                    r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", reply)
                mood = emoji_match.group(0) if emoji_match else None
                break
            except Exception as exc:
                status = exc.status if isinstance(exc, ProviderError) \
                    else None
                if record is not None:
                    self.key_store.note_result("gemini", record["key"],
                                               False, status)
                record_ai_usage(
                    "ai-bot",
                    error=f"HTTP {status}" if status else "request failed")
                print(f"Sticker mood classification failed: HTTP {status}",
                      file=sys.stderr)
                mood = None
        if unique:
            cache[unique] = mood or ""
            if len(cache) > 500:
                for old_key in list(cache)[:100]:
                    cache.pop(old_key, None)
            self.state.save()
        return mood

    def _pick_sticker(self, incoming: dict[str, Any],
                      chat_id: int) -> str | None:
        pools = []
        for pack in self.sticker_packs:
            stickers = self._sticker_pack(pack)
            if stickers:
                pools.append(stickers)
        for record in self._learned_pool()["packs"].values():
            stickers = record.get("stickers") or []
            if stickers:
                pools.append(stickers)
        if not pools and incoming.get("set_name"):
            stickers = self._sticker_pack(str(incoming["set_name"]))
            if stickers:
                pools.append(stickers)
        if not pools:
            return incoming.get("file_id")
        # Merge packs and dedupe so near-identical packs do not
        # double-weight the same stickers.
        merged: dict[str, dict[str, Any]] = {}
        for stickers in pools:
            for st in stickers:
                merged.setdefault(st["file_id"], st)
        pool = list(merged.values())
        last = (self._last_sticker.get(chat_id)
                or (self.state.data.get("last_sticker") or {}).get(
                    str(chat_id)))
        mood = self._classify_sticker_mood(incoming)
        wanted = mood or incoming.get("emoji")
        if mood:
            print(f"Sticker mood detected: {mood}")
        # Pre-scanned moods for the reply pool (file_id -> "emoji words").
        moods = {}
        moods_path = BASE_DIR / "sticker_moods.json"
        if moods_path.exists():
            try:
                moods = json.loads(moods_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                moods = {}
        same_emoji = [st for st in pool
                      if wanted and (
                          (moods.get(st["file_id"]) or "").startswith(wanted)
                          or st.get("emoji") == wanted)
                      and st["file_id"] != incoming.get("file_id")
                      and st["file_id"] != last]
        others = [st for st in pool
                  if st["file_id"] != incoming.get("file_id")
                  and st["file_id"] != last]
        choices = same_emoji or others or pool
        return random.choice(choices)["file_id"]

    def _remember_sticker(self, chat_id: int, file_id: str) -> None:
        self._last_sticker[chat_id] = file_id
        self.state.data.setdefault("last_sticker", {})[str(chat_id)] = file_id
        self.state.save()

    def send_sticker_reply(self, chat_id: int,
                           message: dict[str, Any],
                           incoming: dict[str, Any]) -> None:
        """Answer a sticker/GIF with a sticker, tagged to it.

        Mood classification is cached, so repeat stickers cost no
        AI quota; only a never-seen sticker may use one vision call.
        """
        try:
            self.api.call("sendChatAction",
                          {"chat_id": chat_id, "action": "choose_sticker"},
                          timeout=10)
            time.sleep(random.uniform(0.8, 1.8))
        except Exception:
            pass
        # A GIF sometimes gets a saved GIF back; otherwise a sticker,
        # mood-matched like the secretary bot.
        gifs = self._learned_pool()["gifs"]
        if incoming.get("is_gif") and gifs and random.random() < 0.5:
            gif = random.choice(gifs)
            if gif.get("file_id") != incoming.get("file_id"):
                payload = {"chat_id": chat_id,
                           "animation": gif["file_id"]}
                if message.get("message_id"):
                    payload["reply_to_message_id"] = message["message_id"]
                    payload["allow_sending_without_reply"] = True
                try:
                    self.api.call("sendAnimation", payload)
                    return
                except Exception:
                    pass
        file_id = self._pick_sticker(incoming, chat_id)
        candidates = [file_id]
        if incoming.get("file_id") and incoming["file_id"] != file_id:
            candidates.append(incoming["file_id"])
        for candidate in candidates:
            if not candidate:
                continue
            payload: dict[str, Any] = {"chat_id": chat_id,
                                       "sticker": candidate}
            if message.get("message_id"):
                payload["reply_to_message_id"] = message["message_id"]
                payload["allow_sending_without_reply"] = True
            try:
                self.api.call("sendSticker", payload)
                self._remember_sticker(chat_id, candidate)
                return
            except Exception:
                if "reply_to_message_id" in payload:
                    payload.pop("reply_to_message_id", None)
                    payload.pop("allow_sending_without_reply", None)
                    try:
                        self.api.call("sendSticker", payload)
                        self._remember_sticker(chat_id, candidate)
                        return
                    except Exception:
                        pass
        # Last fallback: a short text reply in the bot's usual style.
        self.send(chat_id, "ha lode")

    # ---------- owner API key commands (private chat only) ----------
    KEY_COMMANDS = ("/addkey", "/keys", "/removekey", "/provider",
                    "/model", "/keyhelp")

    def _key_help_text(self) -> str:
        providers = ", ".join(PROVIDERS)
        return (
            "🔑 API keys (owner only, private chat only)\n"
            f"Providers: {providers}\n\n"
            "/addkey <provider> <api_key> [label] - add a key\n"
            "/addkey - guided step-by-step add\n"
            "/keys - list saved keys (masked, last 4 only)\n"
            "/removekey <provider> <last4-or-label> - remove a key\n"
            "/provider - show failover order and models\n"
            "/provider grok gemini - set failover order\n"
            "/model <provider> <model> - set a provider's model\n"
            "/model <provider> reset - back to the default model\n\n"
            "Multiple keys per provider are fine: the bot rotates "
            "between them and fails over to the next key/provider on "
            "rate-limit or auth errors. The built-in Gemini access "
            "always stays as the final fallback.\n"
            "Add 'test' at the end of /addkey to test the key with one "
            "tiny request (uses a little quota); without it the key is "
            "only format-checked.\n"
            "⚠️ Keys are stored only on this server in a private file "
            "and are never shown again. Telegram bots cannot delete "
            "your messages in private chat, so please delete your "
            "/addkey message yourself after adding a key.")

    def _add_key_and_report(self, chat_id: int, provider: str, key: str,
                            label: str = "", test: bool = False) -> None:
        result = self.key_store.add_key(provider, key, label)
        record = next((r for r in self.key_store.keys_for(provider)
                       if r.get("key") == key), {})
        lines = []
        if result == "exists":
            lines.append(f"ℹ️ That {PROVIDERS[provider]['label']} key "
                         f"({mask_key(key)}) is already saved as "
                         f"'{record.get('label')}'.")
        else:
            lines.append(f"✅ {PROVIDERS[provider]['label']} key saved: "
                         f"{mask_key(key)} (label: {record.get('label')})")
            prefixes = PROVIDERS[provider]["prefixes"]
            if prefixes and not key.startswith(prefixes):
                lines.append("Note: the key format looks unusual for "
                             "this provider, but it was saved as given.")
            count = len(self.key_store.keys_for(provider))
            lines.append(f"{PROVIDERS[provider]['label']} keys now: "
                         f"{count}. Provider order: "
                         + " → ".join(self.key_store.order()))
        if test:
            try:
                self._provider_chat(
                    provider, key, self.key_store.model_for(provider),
                    [{"role": "user", "content": "hi"}],
                    max_tokens=1, temperature=0)
                self.key_store.note_result(provider, key, True)
                lines.append("🧪 Test request: OK, the key works.")
            except Exception as exc:
                status = exc.status if isinstance(exc, ProviderError) \
                    else None
                self.key_store.note_result(provider, key, False, status)
                lines.append(f"🧪 Test request failed"
                             f"{f' (HTTP {status})' if status else ''}. "
                             "The key is saved; check it is correct and "
                             "has quota.")
        lines.append("Please delete your message containing the key.")
        self.send(chat_id, "\n".join(lines))

    def handle_key_commands(self, chat_id: int, sender_id: int, text: str,
                            cmd: str, is_owner: bool,
                            is_group: bool) -> bool:
        """Owner-only API key management. Returns True if handled."""
        flow = self._key_flow.get(sender_id)
        if cmd not in self.KEY_COMMANDS and not flow:
            return False
        if is_group:
            return True  # stay silent in groups, reveal nothing
        if not is_owner:
            self._key_flow.pop(sender_id, None)
            self.send(chat_id, "This command is only for the bot owner.")
            return True
        # Guided flow steps (plain text replies from the owner).
        if flow and cmd not in self.KEY_COMMANDS:
            if text.strip().lower() in ("/cancel", "cancel"):
                self._key_flow.pop(sender_id, None)
                self.send(chat_id, "Cancelled. No key was added.")
                return True
            if flow.get("step") == "provider":
                provider = text.strip().lower()
                if provider not in PROVIDERS:
                    self.send(chat_id, "Unknown provider. Send one of: "
                                       + ", ".join(PROVIDERS)
                                       + "\nOr send cancel.")
                    return True
                flow["provider"] = provider
                flow["step"] = "key"
                self.send(chat_id,
                          f"Send the {PROVIDERS[provider]['label']} API "
                          "key now. You can add a label after it, and "
                          "'test' at the end to test it.\n"
                          "Format: <api_key> [label] [test]")
                return True
            if flow.get("step") == "key":
                provider = flow["provider"]
                self._key_flow.pop(sender_id, None)
                parts = text.split()
                test = bool(parts and parts[-1].lower() == "test")
                if test:
                    parts = parts[:-1]
                if not parts or len(parts[0]) < 10:
                    self.send(chat_id, "That does not look like an API "
                                       "key. Nothing was saved. "
                                       "Run /addkey to try again.")
                    return True
                self._add_key_and_report(
                    chat_id, provider, parts[0],
                    " ".join(parts[1:]), test)
                return True
        self._key_flow.pop(sender_id, None)
        parts = text.split()
        if cmd == "/keyhelp":
            self.send(chat_id, self._key_help_text())
        elif cmd == "/addkey":
            if len(parts) == 1:
                self._key_flow[sender_id] = {"step": "provider"}
                self.send(chat_id,
                          "Which provider is the key for? Send one of:\n"
                          + ", ".join(PROVIDERS)
                          + "\nOr send cancel.")
                return True
            test = bool(len(parts) >= 4 and parts[-1].lower() == "test")
            if test:
                parts = parts[:-1]
            if len(parts) < 3:
                self.send(chat_id, "Format: /addkey <provider> <api_key> "
                                   "[label] [test]\nProviders: "
                                   + ", ".join(PROVIDERS))
                return True
            provider = parts[1].lower()
            if provider not in PROVIDERS:
                self.send(chat_id, "Unknown provider. Use one of: "
                                   + ", ".join(PROVIDERS))
                return True
            if len(parts[2]) < 10:
                self.send(chat_id, "That does not look like an API key. "
                                   "Nothing was saved.")
                return True
            self._add_key_and_report(chat_id, provider, parts[2],
                                     " ".join(parts[3:]), test)
        elif cmd == "/keys":
            from datetime import datetime
            from zoneinfo import ZoneInfo
            lines = ["🔑 Saved API keys (masked)"]
            any_keys = False
            for provider in self.key_store.order():
                records = self.key_store.keys_for(provider)
                if not records:
                    continue
                any_keys = True
                lines.append(f"\n{PROVIDERS[provider]['label']} "
                             f"(model: {self.key_store.model_for(provider)})")
                for r in records:
                    added = datetime.fromtimestamp(
                        int(r.get("added_at", 0)),
                        ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y")
                    lines.append(
                        f"- `{r.get('label')}` {mask_key(str(r.get('key', '')))}"
                        f" · {r.get('last_status', 'new')}"
                        f" · {int(r.get('requests', 0))} req"
                        f" · {int(r.get('errors', 0))} err"
                        f" · added {added}")
            if not any_keys:
                lines.append("\nNo keys saved yet. Add one with /addkey.")
            lines.append("\nBuilt-in Gemini access: active "
                         "(final fallback)")
            lines.append("Provider order: "
                         + " → ".join(self.key_store.order()))
            self.send(chat_id, "\n".join(lines), parse_mode="Markdown")
        elif cmd == "/removekey":
            if len(parts) < 3:
                self.send(chat_id, "Format: /removekey <provider> "
                                   "<last4-or-label>\nSee /keys for "
                                   "labels.")
                return True
            provider = parts[1].lower()
            if provider not in PROVIDERS:
                self.send(chat_id, "Unknown provider. Use one of: "
                                   + ", ".join(PROVIDERS))
                return True
            removed = self.key_store.remove_key(provider, parts[2])
            if removed:
                self.send(chat_id,
                          f"🗑️ Removed {PROVIDERS[provider]['label']} key "
                          f"{mask_key(str(removed.get('key', '')))} "
                          f"(label: {removed.get('label')}).")
            else:
                self.send(chat_id, "No matching key found. Check /keys "
                                   "for the label or last 4 characters.")
        elif cmd == "/provider":
            if len(parts) == 1:
                lines = ["Provider failover order:"]
                for i, provider in enumerate(self.key_store.order(), 1):
                    count = len(self.key_store.keys_for(provider))
                    extra = (" + built-in fallback"
                             if provider == "gemini" else "")
                    lines.append(
                        f"{i}. {provider} ({PROVIDERS[provider]['label']})"
                        f" - {count} key(s){extra}, model: "
                        f"{self.key_store.model_for(provider)}")
                lines.append("\nSet order: /provider grok gemini openai")
                self.send(chat_id, "\n".join(lines))
                return True
            wanted = [p.lower().strip(",") for p in parts[1:]]
            invalid = [p for p in wanted if p not in PROVIDERS]
            if invalid:
                self.send(chat_id, "Unknown provider(s): "
                                   + ", ".join(invalid)
                                   + "\nUse: " + ", ".join(PROVIDERS))
                return True
            order = list(dict.fromkeys(wanted))
            order += [p for p in DEFAULT_PROVIDER_ORDER
                      if p not in order]
            self.key_store.set_order(order)
            self.send(chat_id, "✅ Provider order set: "
                               + " → ".join(order)
                               + "\n(Providers you did not name stay "
                                 "after, in default order.)")
        elif cmd == "/model":
            if len(parts) == 1:
                lines = ["Models:"]
                for provider in self.key_store.order():
                    lines.append(f"- {provider}: "
                                 f"{self.key_store.model_for(provider)}")
                lines.append("\nSet: /model <provider> <model>")
                self.send(chat_id, "\n".join(lines))
                return True
            if len(parts) < 3:
                self.send(chat_id, "Format: /model <provider> <model>")
                return True
            provider = parts[1].lower()
            if provider not in PROVIDERS:
                self.send(chat_id, "Unknown provider. Use one of: "
                                   + ", ".join(PROVIDERS))
                return True
            if parts[2].lower() == "reset":
                (self.key_store.data.get("models") or {}).pop(provider,
                                                               None)
                self.key_store.save()
                self.send(chat_id,
                          f"✅ {provider} model reset to "
                          f"{self.key_store.model_for(provider)}.")
            else:
                self.key_store.set_model(provider, parts[2])
                self.send(chat_id, f"✅ {provider} model set to "
                                   f"{parts[2]}.")
        return True

    # ---------- owner broadcast (private chat only) ----------
    BROADCAST_COMMANDS = ("/broadcast", "/broadcastusers",
                          "/broadcastgroups", "/sendto",
                          "/broadcasthelp")

    def broadcast_targets(self, kind: str) -> list[int]:
        """Chat ids for a broadcast: 'users', 'groups' or 'all'.

        Private users are everyone known to have started/messaged the
        bot (tracked in private_users, plus older approved/pending
        records from before that tracking existed), owner excluded.
        Groups are every group the bot is known to have joined
        (approved + pending), de-duplicated.
        """
        targets: list[int] = []
        if kind in ("users", "all"):
            known: set[int] = set()
            for key in ("private_users", "approved", "pending",
                        "notified_starts"):
                for uid in (self.state.data.get(key) or {}):
                    try:
                        known.add(int(uid))
                    except (TypeError, ValueError):
                        pass
            targets += sorted(uid for uid in known
                              if uid > 0 and uid != self.owner_id)
        if kind in ("groups", "all"):
            known_g: set[int] = set()
            for key in ("approved_groups", "pending_groups"):
                for gid in (self.state.data.get(key) or {}):
                    try:
                        known_g.add(int(gid))
                    except (TypeError, ValueError):
                        pass
            targets += sorted(known_g)
        return list(dict.fromkeys(targets))

    def _broadcast_help_text(self) -> str:
        users = len(self.broadcast_targets("users"))
        groups = len(self.broadcast_targets("groups"))
        return (
            "📣 Broadcast (owner only, private chat only)\n"
            f"Known targets right now: {users} private user(s), "
            f"{groups} group(s).\n\n"
            "/broadcast <message> - send to all private users + groups\n"
            "/broadcastusers <message> - private users only\n"
            "/broadcastgroups <message> - joined groups only\n"
            "/sendto <chat_id> <message> - one user/group by id "
            "(group ids are negative, see /groups)\n"
            "/broadcasthelp - this help\n\n"
            "Tip: reply to any message (photo, sticker, video, ...) "
            "with /broadcast, /broadcastusers, /broadcastgroups or "
            "/sendto <chat_id> and that message will be copied to the "
            "targets.\n"
            "You are not included in broadcasts; use /sendto with your "
            "own id if you want a copy. Blocked users/groups are "
            "skipped and counted as failed.")

    def _deliver_broadcast(self, targets: list[int],
                           text: str = "",
                           copy_from: tuple[int, int] | None = None
                           ) -> tuple[int, list[int]]:
        """Send/copy to every target. Returns (sent, failed_ids)."""
        sent = 0
        failed: list[int] = []
        for index, target in enumerate(targets):
            if index and self.broadcast_delay:
                time.sleep(self.broadcast_delay)
            try:
                if copy_from is not None:
                    self.api.call("copyMessage", {
                        "chat_id": target,
                        "from_chat_id": copy_from[0],
                        "message_id": copy_from[1]})
                else:
                    for i in range(0, len(text), 3900):
                        self.api.call("sendMessage", {
                            "chat_id": target,
                            "text": text[i:i + 3900]})
                sent += 1
            except Exception:
                # Blocked the bot, deactivated, bot removed from the
                # group, etc. Count it and keep going.
                failed.append(target)
        return sent, failed

    def handle_broadcast_commands(self, chat_id: int, sender_id: int,
                                  text: str, cmd: str, is_owner: bool,
                                  is_group: bool,
                                  message: dict[str, Any]) -> bool:
        """Owner-only broadcast. Returns True if handled."""
        if cmd not in self.BROADCAST_COMMANDS:
            return False
        if is_group:
            return True  # stay silent in groups, reveal nothing
        if not is_owner:
            self.send(chat_id, "This command is only for the bot owner.")
            return True
        if cmd == "/broadcasthelp":
            self.send(chat_id, self._broadcast_help_text())
            return True
        # Everything after the command token is the message text
        # (newlines kept).
        rest = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
        reply = message.get("reply_to_message") or {}
        copy_from = None
        if reply.get("message_id") is not None:
            copy_from = (chat_id, int(reply["message_id"]))
        if cmd == "/sendto":
            parts = rest.split(None, 1)
            target = None
            if parts:
                try:
                    target = int(parts[0])
                except ValueError:
                    target = None
            if target is None:
                self.send(chat_id, "Format: /sendto <chat_id> <message>\n"
                                   "User ids are positive, group ids "
                                   "negative (see /users and /groups). "
                                   "Or reply to a message with "
                                   "/sendto <chat_id> to copy it.")
                return True
            body = parts[1].strip() if len(parts) > 1 else ""
            targets = [target]
            label = f"chat {target}"
        else:
            kind = {"/broadcast": "all",
                    "/broadcastusers": "users",
                    "/broadcastgroups": "groups"}[cmd]
            body = rest
            targets = self.broadcast_targets(kind)
            label = {"all": "all private users + groups",
                     "users": "private users",
                     "groups": "groups"}[kind]
        if not body and copy_from is None:
            self.send(chat_id, f"Format: {cmd} <message>\n"
                               "Or reply to a message with "
                               f"{cmd} to copy it.\n\n"
                               + self._broadcast_help_text())
            return True
        if not targets:
            self.send(chat_id, f"No {label} known yet, nothing sent.")
            return True
        # Typed text wins; with no text, copy the replied message.
        sent, failed = self._deliver_broadcast(
            targets, text=body,
            copy_from=None if body else copy_from)
        lines = [f"📣 Broadcast to {label} done.",
                 f"Targets: {len(targets)}",
                 f"Sent: {sent}",
                 f"Failed: {len(failed)}"]
        if failed:
            shown = ", ".join(str(f) for f in failed[:10])
            extra = f" (+{len(failed) - 10} more)" if len(failed) > 10 else ""
            lines.append(f"Failed chat ids: {shown}{extra} "
                         "(blocked/removed/deactivated)")
        self.send(chat_id, "\n".join(lines))
        return True

    # ---------- handlers ----------
    def send(self, chat_id: int, text: str,
             parse_mode: str | None = None,
             reply_to: int | None = None) -> None:
        # Tag the message being answered so the reply shows quoted
        # under it (important in busy groups). Only the first chunk
        # carries the tag; if the original was deleted and Telegram
        # rejects the reply, resend that chunk without the tag.
        if reply_to is None:
            current = getattr(self, "_reply_context", None)
            if current and current[0] == chat_id:
                reply_to = current[1]
        for i in range(0, len(text), 3900):
            payload = {"chat_id": chat_id, "text": text[i:i + 3900]}
            if parse_mode:
                payload["parse_mode"] = parse_mode
            if reply_to and i == 0:
                payload["reply_to_message_id"] = reply_to
                payload["allow_sending_without_reply"] = True
            try:
                self.api.call("sendMessage", payload)
            except Exception:
                if "reply_to_message_id" not in payload:
                    raise
                payload.pop("reply_to_message_id", None)
                payload.pop("allow_sending_without_reply", None)
                self.api.call("sendMessage", payload)

    def handle_message(self, message: dict[str, Any]) -> None:
        chat_id = (message.get("chat") or {}).get("id")
        sender = message.get("from") or {}
        sender_id = sender.get("id")
        # A captioned sticker/GIF is treated as a text message.
        text = (message.get("text") or message.get("caption") or "").strip()
        sticker = message.get("sticker") or {}
        animation = message.get("animation") or {}
        incoming_sticker: dict[str, Any] | None = None
        if sticker.get("file_id"):
            thumb = sticker.get("thumbnail") or sticker.get("thumb") or {}
            incoming_sticker = {
                "file_id": sticker["file_id"],
                "file_unique_id": sticker.get("file_unique_id"),
                "set_name": sticker.get("set_name"),
                "emoji": sticker.get("emoji"),
                "is_gif": False,
                "thumbnail_file_id": thumb.get("file_id"),
            }
        elif animation.get("file_id"):
            thumb = animation.get("thumbnail") or animation.get("thumb") or {}
            incoming_sticker = {
                "file_id": animation["file_id"],
                "file_unique_id": animation.get("file_unique_id"),
                "set_name": None,
                "emoji": None,
                "is_gif": True,
                "thumbnail_file_id": thumb.get("file_id"),
            }
        if chat_id is None or sender_id is None:
            return
        is_owner = self.owner_id is not None and sender_id == self.owner_id
        self._reply_context = (chat_id, message.get("message_id"))
        chat = message.get("chat") or {}
        is_group = chat.get("type") in ("group", "supergroup")
        group_approved = is_group and self.is_group_approved(chat_id)
        # First token, without any @BotName suffix Telegram adds in groups.
        cmd = text.split()[0].split("@")[0].lower() if text else ""
        # Inside an approved group every member can use the bot; in
        # private chats the per-user approval decides as before.
        has_access = group_approved or self.is_approved(sender_id)
        if not is_group:
            self.note_private_user(sender)

        # Owner group commands work everywhere, even in a group that is
        # not approved yet (that is how the owner approves it in place).
        if is_owner and cmd == "/groups":
            lines = ["Approved groups:"]
            approved_g = self.state.data.get("approved_groups") or {}
            if approved_g:
                for gid, r in approved_g.items():
                    lines.append(f"- {r.get('title') or 'Unknown group'} "
                                 f"(id: {gid})")
            else:
                lines.append("- none")
            lines.append("\nPending groups (waiting for approval):")
            pending_g = self.state.data.get("pending_groups") or {}
            if pending_g:
                for gid, r in pending_g.items():
                    lines.append(f"- {r.get('title') or 'Unknown group'} "
                                 f"(id: {gid})")
                    lines.append(f"  Approve: /approvegroup {gid}")
            else:
                lines.append("- none")
            self.send(chat_id, "\n".join(lines))
            return

        if is_owner and cmd in ("/approvegroup", "/unapprovegroup"):
            parts = text.split()
            target = None
            if len(parts) >= 2:
                try:
                    target = int(parts[1])
                except ValueError:
                    target = None
            elif is_group:
                target = chat_id
            if target is None:
                self.send(chat_id, f"Format: {cmd} <chat_id>"
                                   + ("" if is_group else
                                      " (or run it inside the group)"))
                return
            if cmd == "/approvegroup":
                title = chat.get("title") if target == chat_id else ""
                if not title:
                    known = (self.state.data.get("pending_groups") or {}).get(
                        str(target)) or {}
                    title = known.get("title") or ""
                self.approve_group(target, title or "")
                self.send(chat_id, f"✅ Group approved: "
                                   f"{title or target} (id: {target}). "
                                   "Everyone in that group can now use "
                                   "HizruAi.")
                if target != chat_id:
                    try:
                        self.send(target, "✅ This group has been approved "
                                          "by the admin. Everyone here can "
                                          "now use HizruAi.")
                    except Exception:
                        pass
            else:
                done = self.unapprove_group(target)
                self.send(chat_id,
                          f"{'🚫 Group approval removed' if done else 'This group was not approved'}: {target}")
                if done and target != chat_id:
                    try:
                        self.send(target, "🚫 This group's approval has "
                                          "been removed by the admin. "
                                          "HizruAi will stay silent here.")
                    except Exception:
                        pass
            return

        # Owner API key commands: private chat only, silent in groups.
        if self.handle_key_commands(chat_id, sender_id, text, cmd,
                                    is_owner, is_group):
            return

        # Owner broadcast commands: private chat only, silent in groups.
        if self.handle_broadcast_commands(chat_id, sender_id, text, cmd,
                                          is_owner, is_group, message):
            return

        # Unapproved group: stay completely silent there (no refusal
        # spam), just tell the owner once so they can approve it.
        if is_group and not group_approved:
            if self.note_pending_group(chat, sender):
                self.notify_owner_new_group(chat, sender)
            return

        if cmd == "/ping" and has_access:
            started = time.time()
            try:
                self.api.call("getMe", timeout=15)
                ping = f"{int((time.time() - started) * 1000)} ms"
            except Exception:
                ping = "API is slow right now"
            self.send(chat_id,
                      f"🏓 Pong! Ping: {ping}\n"
                      f"🤖 Bot uptime: {format_duration(time.time() - BOT_STARTED_AT)}")
            return


        if cmd == "/usage" and has_access:
            from datetime import datetime
            from zoneinfo import ZoneInfo
            day = datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
            data = {}
            if USAGE_PATH.exists():
                try:
                    data = json.loads(USAGE_PATH.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    data = {}
            today = data.get(day) or {}
            requests = int(today.get("requests", 0))
            daily_limit = int(os.getenv("GEMINI_DAILY_LIMIT", "500"))
            by = today.get("by_source") or {}
            by_text = ", ".join(f"{k}: {v}" for k, v in sorted(by.items())) or "none"
            extra = ""
            if is_owner and not is_group:
                key_lines = []
                for provider in self.key_store.order():
                    for r in self.key_store.keys_for(provider):
                        key_lines.append(
                            f"- {provider} `{r.get('label')}` "
                            f"{mask_key(str(r.get('key', '')))}: "
                            f"{int(r.get('requests', 0))} req, "
                            f"{int(r.get('errors', 0))} err, "
                            f"{r.get('last_status', 'new')}")
                extra = ("\n\n🔑 Owner API keys (all-time):\n"
                         + ("\n".join(key_lines) if key_lines
                            else "- none saved, built-in Gemini only")
                         + "\nProvider order: "
                         + " → ".join(self.key_store.order()))
            self.send(chat_id,
                      f"📊 HizruAi usage (today, Pacific date {day})\n"
                      f"Requests: {requests} / ~{daily_limit} (approx free limit)\n"
                      f"Remaining approx: {max(daily_limit - requests, 0)}\n"
                      f"Prompt tokens: {int(today.get('prompt_tokens', 0)):,}\n"
                      f"Reply tokens: {int(today.get('completion_tokens', 0)):,}\n"
                      f"Errors: {int(today.get('errors', 0))}\n"
                      f"By source: {by_text}\n"
                      "Model: HizruAi\n"
                      "Note: this is the count from our bots. The exact limit is "
                      "shown on the AI Studio rate-limit page, and it resets at "
                      "midnight Pacific "
                      "(approx 1:30 PM IST)." + extra,
                      parse_mode="Markdown" if extra else None)
            return

        if is_owner and cmd == "/approve":
            parts = text.split()
            if len(parts) != 3 or not parts[1].isdigit() or not parse_duration(parts[2]):
                self.send(chat_id, "Format: /approve <user_id> <duration>\n"
                                   "Duration: 10m (minutes), 1h, 1d, 1w, 1mo (month), 1y")
                return
            user_id, seconds = int(parts[1]), parse_duration(parts[2])
            self.approve(user_id, seconds)
            self.send(chat_id, f"✅ User {user_id} approved for "
                               f"{format_duration(seconds)}.")
            try:
                self.send(user_id, "✅ You have been approved to use this bot. "
                                   "Send a message and the AI will reply.")
            except Exception:
                pass
            return

        if is_owner and cmd in ("/revoke", "/unapprove"):
            parts = text.split()
            if len(parts) != 2 or not parts[1].isdigit():
                self.send(chat_id, "Format: /unapprove <user_id>")
                return
            done = self.revoke(int(parts[1]))
            self.send(chat_id, f"{'✅ Unapproved' if done else 'This user was not in the approved list'}: {parts[1]}")
            if done:
                try:
                    self.send(int(parts[1]),
                              "Sorry, your approval has been removed by the "
                              "admin. Please get permission/approval from "
                              "@SumitRaWhat to use this bot again.")
                except Exception:
                    pass
            return


        if is_owner and cmd == "/gencode":
            parts = text.split()
            if len(parts) < 2 or not parse_duration(parts[1]):
                self.send(chat_id, "Format: /gencode <duration> [count]\n"
                                   "Example: /gencode 1d 5  (5 codes of 1 day)\n"
                                   "Duration: 10m (minutes), 1h, 1d, 1w, 1mo (month), 1y")
                return
            seconds = parse_duration(parts[1])
            count = 1
            if len(parts) >= 3 and parts[2].isdigit():
                count = max(1, min(int(parts[2]), 50))
            codes = [self.make_code(seconds) for _ in range(count)]
            self.send(chat_id,
                      f"🎟️ {count} redeem code(s) for {format_duration(seconds)}:\n"
                      + "\n".join(f"`/redeem {c}`" for c in codes),
                      parse_mode="Markdown")
            return

        if is_owner and cmd == "/revokecodes":
            codes = self.state.data.get("redeem_codes") or {}
            count = 0
            for record in codes.values():
                if not record.get("used_by") and not record.get("revoked"):
                    record["revoked"] = True
                    record["revoked_at"] = int(time.time())
                    count += 1
            self.state.save()
            self.send(chat_id, f"🚫 Revoked {count} unused code(s). "
                               "They can no longer be redeemed.")
            return

        if is_owner and cmd == "/codes":
            codes = self.state.data.get("redeem_codes") or {}
            unused = [r for r in codes.values() if not r.get("used_by") and not r.get("revoked")]
            used = [r for r in codes.values() if r.get("used_by")]
            lines = [f"🎟️ Redeem codes: {len(unused)} unused, {len(used)} used"]
            for r in unused[:50]:
                dur = format_duration(int(r["duration_seconds"]))
                if r.get("code"):
                    lines.append(f"`/redeem {r['code']}` ({dur})")
                else:
                    lines.append(f"- {dur} code (created before code listing)")
            if not unused:
                lines.append("- no unused codes")
            self.send(chat_id, "\n".join(lines), parse_mode="Markdown")
            return

        if is_owner and cmd == "/users":
            now = int(time.time())
            lines = ["Approved users:"]
            approved = self.state.data.get("approved") or {}
            active = [(uid, r) for uid, r in approved.items()
                      if int(r.get("expires_at", 0)) > now]
            if active:
                for uid, r in active:
                    lines.append(f"- {uid} (remaining: {format_duration(int(r['expires_at']) - now)})")
            else:
                lines.append("- none")
            lines.append("\nPending (waiting for approval):")
            pending = self.state.data.get("pending") or {}
            if pending:
                for uid, r in pending.items():
                    uname = f" @{r['username']}" if r.get("username") else ""
                    lines.append(f"- {r.get('name') or 'Unknown'}{uname} id: {uid}")
            else:
                lines.append("- none")
            self.send(chat_id, "\n".join(lines))
            return

        if is_owner and cmd == "/stickers":
            pool = self._learned_pool()
            configured = sum(len(self._sticker_pack(pack))
                             for pack in self.sticker_packs)
            learned_stickers = sum(
                len(r.get("stickers") or [])
                for r in pool["packs"].values())
            lines = [
                "🎨 Sticker pool",
                f"Configured packs: {len(self.sticker_packs)} "
                f"({configured} stickers)",
                f"Learned packs: {len(pool['packs'])} "
                f"({learned_stickers} stickers)",
                f"Saved GIFs: {len(pool['gifs'])}",
                f"Total: {configured + learned_stickers + len(pool['gifs'])}",
                f"Learned pool cap: {self.LEARNED_POOL_CAP}",
            ]
            if pool["packs"]:
                lines.append("\nLearned packs:")
                for name, record in pool["packs"].items():
                    lines.append(
                        f"- {name} ({len(record.get('stickers') or [])})")
            self.send(chat_id, "\n".join(lines))
            return

        if is_owner and cmd == "/style":
            lines = []
            for uid, st in (self.state.data.get("user_styles") or {}).items():
                if st.get("messages"):
                    lang = ("hinglish" if int(st.get("hinglish", 0))
                            >= int(st.get("english", 0)) else "english")
                    lines.append(
                        f"User {uid}: {lang}, {st['messages']} messages "
                        f"learned, swears {st.get('swears', 0)}")
            self.send(chat_id, "\n".join(lines)
                      or "No user style learned yet.")
            return

        if cmd == "/new" and has_access:
            self._history.pop(str(chat_id), None)
            self.send(chat_id, "New chat started. What would you like to ask?")
            return



        if cmd == "/mykey":
            if sender_id == self.owner_id:
                self.send(chat_id, "👑 You are the admin. Permanent access, no key needed.")
                return
            record = (self.state.data.get("approved") or {}).get(str(sender_id))
            now = int(time.time())
            if record and int(record.get("expires_at", 0)) > now:
                expires = int(record["expires_at"])
                from datetime import datetime
                from zoneinfo import ZoneInfo
                when = datetime.fromtimestamp(
                    expires, ZoneInfo("Asia/Kolkata")).strftime(
                    "%d %b %Y, %I:%M %p IST")
                self.send(chat_id,
                          f"✅ Key status: Active\n"
                          f"Remaining: {format_duration(expires - now)}\n"
                          f"Expires: {when}")
            elif record:
                self.send(chat_id, "⏰ Key status: Expired.\n"
                                   "Get a new redeem code or approval from @SumitRaWhat.")
            elif group_approved:
                self.send(chat_id, "✅ No personal key, but this group is "
                                   "approved, so you can use HizruAi here.")
            else:
                self.send(chat_id, "🚫 Key status: No active key.\n"
                                   "Redeem a code with /redeem <code> or get approval "
                                   "from @SumitRaWhat.")
            return

        if cmd in ("/redeem", "/redeeme"):
            parts = text.split()
            if len(parts) != 2:
                self.send(chat_id, "Format: /redeem <code>")
                return
            seconds = self.redeem_code(parts[1], sender_id)
            if seconds:
                self.send(chat_id,
                          f"✅ Code redeemed! You can use this bot for "
                          f"{format_duration(seconds)}. Send a message to start.")
                if self.owner_id and sender_id != self.owner_id:
                    name = " ".join(p for p in [sender.get("first_name"),
                                                sender.get("last_name")] if p)
                    uname = f" @{sender['username']}" if sender.get("username") else ""
                    try:
                        from datetime import datetime
                        from zoneinfo import ZoneInfo
                        expiry = datetime.fromtimestamp(
                            int(time.time()) + seconds,
                            ZoneInfo("Asia/Kolkata")).strftime(
                            "%d %b %Y, %I:%M %p IST")
                        self.send(self.owner_id,
                                  f"🎟️ Key redeemed\n"
                                  f"Name: {name or 'Unknown'}\n"
                                  f"Username: {uname.strip() or 'none'}\n"
                                  f"User ID: {sender_id}\n"
                                  f"Duration: {format_duration(seconds)}\n"
                                  f"Expires: {expiry}")
                    except Exception:
                        pass
            else:
                self.send(chat_id, "❌ Invalid or already used code.")
            return

        if not has_access:
            expired = str(sender_id) in (self.state.data.get("approved") or {})
            notify = self.note_pending(sender)
            if expired:
                self.send(chat_id, "Sorry, your approval has expired. "
                                   "Please get permission/approval again from "
                                   "@SumitRaWhat, then you will be able to "
                                   "use this bot.")
            else:
                self.send(chat_id, "Sorry, you are not approved to use this "
                                   "bot. Please get permission/approval from "
                                   "@SumitRaWhat, then you will be able to "
                                   "use this bot.")
            if notify and self.owner_id:
                name = " ".join(p for p in [sender.get("first_name"),
                                            sender.get("last_name")] if p)
                uname = f" @{sender['username']}" if sender.get("username") else ""
                try:
                    self.send(self.owner_id,
                              f"🔔 New user started the bot\n"
                              f"Name: {name or 'Unknown'}\n"
                              f"Username: {uname.strip() or 'none'}\n"
                              f"User ID: {sender_id}\n"
                              f"To approve: /approve {sender_id} 1d")
                except Exception:
                    pass
            return

        if cmd in ("/start", "/help"):
            help_text = (
                "I am HizruAi. Ask me anything in Hinglish or English.\n"
                "Commands: /new fresh chat, /ping, /usage, /mykey, "
                "/redeem <code>, /lyrics <song>.\n"
                "In groups I only work where the admin has approved "
                "the group; then every member can use me there.")
            if is_owner:
                help_text += (
                    "\nAdmin: /approve <id> <duration>, /unapprove <id>, "
                    "/users, /gencode <duration> [count], /codes, "
                    "/revokecodes, /style, /stickers, /groups, "
                    "/approvegroup [chat_id], /unapprovegroup [chat_id]."
                    + ("\nAPI keys (private chat): /addkey, /keys, "
                       "/removekey, /provider, /model, /keyhelp."
                       "\nBroadcast (private chat): /broadcast, "
                       "/broadcastusers, /broadcastgroups, /sendto, "
                       "/broadcasthelp."
                       if not is_group else ""))
            self.send(chat_id, help_text)
            return
        if incoming_sticker:
            # Approved user/group only (gates above): save any new
            # pack/GIF for future replies.
            self.learn_sticker(incoming_sticker)
        if not text:
            # Sticker/GIF with no caption: answer with a sticker.
            # Access was already checked above, so unapproved users
            # and unapproved groups never reach this point.
            if incoming_sticker:
                self.send_sticker_reply(chat_id, message, incoming_sticker)
            return
        # Learn this user's talking style from every message so future
        # replies mirror their length, language and energy.
        styles = self.state.data.setdefault("user_styles", {})
        user_style = styles.setdefault(str(sender_id), {})
        learn_user_style(user_style, text, detect_user_language(text))
        self.state.save()
        try:
            self.api.call("sendChatAction",
                          {"chat_id": chat_id, "action": "typing"}, timeout=10)
        except Exception:
            pass
        reply = (self.defend_relative_claim(text, sender_id, sender)
                 or self.defend_owner(text, sender_id, sender)
                 or self.lyrics_reply(text)
                 or self.ai_reply(text, str(chat_id),
                                  user_style_summary(user_style),
                                  self.sender_is_sumit(sender)))
        self.send(chat_id, reply or "The AI is not responding right now, please try again in a bit.")

    def run_forever(self) -> None:
        user_cmds = [
            {"command": c, "description": d} for c, d in [
                ("start", "Start HizruAi"), ("help", "Show help"),
                ("mykey", "Check your key status and remaining time"),
                ("redeem", "Redeem a code: /redeem <code>"),
                ("new", "Start a fresh chat"),
                ("ping", "Check bot ping and uptime"),
                ("usage", "Check AI usage"),
                ("lyrics", "Song lyrics: /lyrics <song name>")]]
        try:
            self.api.call("setMyCommands", {"commands": user_cmds})
            if self.owner_id:
                admin = user_cmds + [
                    {"command": c, "description": d} for c, d in [
                        ("approve", "Approve user: /approve <id> <duration>"),
                        ("unapprove", "Remove approval: /unapprove <id>"),
                        ("gencode", "Generate redeem codes: /gencode <duration> [count]"),
                        ("codes", "List redeem code status"),
                        ("revokecodes", "Revoke all unused redeem codes"),
                        ("users", "List approved and pending users"),
                        ("groups", "List approved and pending groups"),
                        ("approvegroup", "Approve a group: /approvegroup [chat_id]"),
                        ("unapprovegroup", "Remove group approval: /unapprovegroup [chat_id]"),
                        ("addkey", "Add API key: /addkey <provider> <key>"),
                        ("keys", "List saved API keys (masked)"),
                        ("removekey", "Remove API key: /removekey <provider> <last4>"),
                        ("provider", "Show/set provider failover order"),
                        ("model", "Show/set provider model"),
                        ("keyhelp", "API key help"),
                        ("broadcast", "Broadcast to users+groups: /broadcast <msg>"),
                        ("broadcastusers", "Broadcast to private users only"),
                        ("broadcastgroups", "Broadcast to joined groups only"),
                        ("sendto", "Send to one chat: /sendto <chat_id> <msg>"),
                        ("broadcasthelp", "Broadcast help"),
                        ("stickers", "Sticker pool stats"),
                        ("style", "Learned user styles")]]
                self.api.call("setMyCommands", {"commands": admin, "scope": {
                    "type": "chat", "chat_id": self.owner_id}})
        except Exception as exc:
            print(f"setMyCommands failed: {exc}", file=sys.stderr)
        me = self.api.call("getMe")
        print(f"AI bot @{me.get('username')} started. Owner: {self.owner_id}")
        while True:
            try:
                updates = self.api.call(
                    "getUpdates",
                    {"offset": self.state.offset, "timeout": 30,
                     "allowed_updates": ["message", "my_chat_member"]},
                    timeout=40)
                for update in updates:
                    self.state.offset = int(update["update_id"]) + 1
                    if "message" in update:
                        self.handle_message(update["message"])
                    if "my_chat_member" in update:
                        self.handle_my_chat_member(update["my_chat_member"])
                    self.state.save()
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                print(f"Polling error: {exc}", file=sys.stderr)
                time.sleep(5)


def main() -> int:
    settings_path = BASE_DIR / "runtime-settings.json"
    if settings_path.exists():
        try:
            for key, value in json.loads(settings_path.read_text()).items():
                if key in {"OWNER_TELEGRAM_ID", "AI_MODEL", "AI_BASE_URL",
                           "STICKER_PACKS"}:
                    os.environ.setdefault(key, str(value))
        except (OSError, json.JSONDecodeError):
            pass
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    AIBot(TelegramAPI(token or None)).run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
