#!/usr/bin/env python3
"""HizruAi - a private Telegram AI chatbot by Sumit Rawat.

Only the owner and users the owner approves for a limited time can use it.
Owner commands:
  /approve <user_id> <duration>   duration like 1h, 1d, 1w, 1m, 1y
  /revoke <user_id>
  /users                          approved + pending users
  /ping

Configuration comes from environment variables:
  BOT_TOKEN, OWNER_TELEGRAM_ID, AI_API_KEY, AI_MODEL, AI_BASE_URL
"""
from __future__ import annotations

import json
import os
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
        self.data: dict[str, Any] = {"offset": 0, "approved": {}, "pending": {}}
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


class AIBot:
    def __init__(self, api: TelegramAPI, state: State | None = None) -> None:
        self.api = api
        self.state = state or State()
        owner_env = os.getenv("OWNER_TELEGRAM_ID", "").strip()
        self.owner_id = int(owner_env) if owner_env.isdigit() else None
        self._history: dict[str, list[dict[str, str]]] = {}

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

    # ---------- Gemini ----------
    def ai_reply(self, text: str, chat_key: str,
                 learned_style: str = "") -> str | None:
        model = os.getenv("AI_MODEL", "").strip()
        if not model:
            return None
        base_url = os.getenv(
            "AI_BASE_URL",
            "https://generativelanguage.googleapis.com/v1beta/openai",
        ).rstrip("/")
        style_notes = ""
        try:
            style_notes = (Path(__file__).parent / "sumit-style.txt").read_text(
                encoding="utf-8")[:2000]
        except OSError:
            pass
        history = self._history.setdefault(chat_key, [])
        messages = [{
            "role": "system",
            "content": (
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
                + " Be direct, clear and "
                "practical. Use short paragraphs and simple lists when "
                "useful. Do not use markdown tables. Never claim to be human." "Never ask the sender what work they have or what they want: do not say 'kya kaam hai', 'bol kya kaam hai', 'kya chahiye', 'kaam bata', 'what do you want' or similar, and do not end replies by asking about work or help. Just reply directly to whatever they said." "Do not say 'bhai' again and again; use it rarely or not at all. If the sender abuses or swears at you, do not stay polite: abuse back heavier in Sumit's style, like 'bol madarchod', 'bol betichod', 'teri dadi ki chut me kala naag', 'teri bua ki bhosdi', 'teri mosi ki chut'. Use this heavy abuse only when the sender starts abusing first." "Make up more abuses in the same style yourself, mixing maa, behen, bua, mosi, dadi, nani, chachi, tai with new combinations every time, like 'teri nani ki chut me bichhu', 'teri chachi ki bhosdi me truck ghusa du', 'teri tai ki chut pe laat maru', 'teri maa ki chut me aag laga du', 'teri behen ki bhosdi faad du'. Do not repeat the same abuse again and again; keep inventing fresh ones in this style." "Every abuse must be different and unique: never repeat an abuse you already used in this conversation, and do not reuse the same pattern with just one word changed. Change the relative, the body part, the animal or object, and the action every single time so each abuse feels freshly invented."
            ),
        }]
        messages.extend(history[-10:])
        messages.append({"role": "user", "content": text})
        payload = {"model": model, "messages": messages,
                   "temperature": 0.7, "max_tokens": 1200}
        request = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            api_key = os.getenv("AI_API_KEY", "").strip()
            if api_key:
                request.add_header("Authorization", f"Bearer {api_key}")

            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *args, **kwargs):
                    raise RuntimeError("redirect refused")

            opener = urllib.request.build_opener(NoRedirect())
            with opener.open(request, timeout=60) as response:
                result = json.loads(response.read().decode("utf-8"))
            record_ai_usage("ai-bot", result.get("usage"))
            reply = result["choices"][0]["message"]["content"].strip()
            reply = re.sub(r"\bGemini\b", "HizruAi", reply, flags=re.IGNORECASE)
            reply = re.sub(r"\bGoogle AI\b", "HizruAi", reply, flags=re.IGNORECASE)
            if reply:
                history.append({"role": "user", "content": text})
                history.append({"role": "assistant", "content": reply})
                del history[:-12]
            return reply or None
        except Exception as exc:
            record_ai_usage("ai-bot", error=str(exc))
            print(f"AI reply failed: {exc}", file=sys.stderr)
            return None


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

    def defend_owner(self, text: str) -> str | None:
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

    # ---------- handlers ----------
    def send(self, chat_id: int, text: str,
             parse_mode: str | None = None) -> None:
        for i in range(0, len(text), 3900):
            payload = {"chat_id": chat_id, "text": text[i:i + 3900]}
            if parse_mode:
                payload["parse_mode"] = parse_mode
            self.api.call("sendMessage", payload)

    def handle_message(self, message: dict[str, Any]) -> None:
        chat_id = (message.get("chat") or {}).get("id")
        sender = message.get("from") or {}
        sender_id = sender.get("id")
        text = (message.get("text") or "").strip()
        if chat_id is None or sender_id is None:
            return
        is_owner = self.owner_id is not None and sender_id == self.owner_id

        if text.startswith("/ping") and self.is_approved(sender_id):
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


        if text.startswith("/usage") and self.is_approved(sender_id):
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
                      "(approx 1:30 PM IST).")
            return

        if is_owner and text.startswith("/approve"):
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

        if is_owner and (text == "/revoke" or text.startswith("/revoke ")
                         or text.startswith("/unapprove")):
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


        if is_owner and text.startswith("/gencode"):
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

        if is_owner and text.startswith("/revokecodes"):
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

        if is_owner and text.startswith("/codes"):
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

        if is_owner and text.startswith("/users"):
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

        if is_owner and text.startswith("/style"):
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

        if text.startswith("/new") and self.is_approved(sender_id):
            self._history.pop(str(chat_id), None)
            self.send(chat_id, "New chat started. What would you like to ask?")
            return



        if text.startswith("/mykey"):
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
            else:
                self.send(chat_id, "🚫 Key status: No active key.\n"
                                   "Redeem a code with /redeem <code> or get approval "
                                   "from @SumitRaWhat.")
            return

        if text.startswith("/redeem") or text.startswith("/redeeme"):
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

        if not self.is_approved(sender_id):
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

        if text.startswith("/start") or text.startswith("/help"):
            self.send(chat_id,
                      "I am HizruAi. Ask me anything in Hinglish or "
                      "English. Use /new to start a fresh chat.")
            return
        if not text:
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
        reply = (self.defend_owner(text) or self.lyrics_reply(text)
                 or self.ai_reply(text, str(chat_id),
                                  user_style_summary(user_style)))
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
                     "allowed_updates": ["message"]},
                    timeout=40)
                for update in updates:
                    self.state.offset = int(update["update_id"]) + 1
                    if "message" in update:
                        self.handle_message(update["message"])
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
                if key in {"OWNER_TELEGRAM_ID", "AI_MODEL", "AI_BASE_URL"}:
                    os.environ.setdefault(key, str(value))
        except (OSError, json.JSONDecodeError):
            pass
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    AIBot(TelegramAPI(token or None)).run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
