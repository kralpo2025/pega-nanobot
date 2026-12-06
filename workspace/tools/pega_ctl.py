#!/usr/bin/env python3
"""Pega control plane for the Nanobot version of Pega.

This is the deterministic brain *behind* the Nanobot agent. Nanobot's own
channel layer cannot express Pega's rules (per-chat allowlist, PV admin-only
control, name trigger, severity-based blacklist, on/off switch, model
management), so the agent calls this script through its `exec` tool on every
turn and follows the verdict it returns. The LLM only does the free-form
talking; every rule lives here, in code.

State lives in the Nanobot workspace (pega_state.json) and API keys are
Fernet-encrypted at rest (.pega_fernet.key, mode 600). Nothing secret is ever
printed: keys are masked in every output.

Usage (run from the workspace directory):
  python3 tools/pega_ctl.py gate --chat-id <id> --chat-type <private|group>
      --user-id <id> [--username <name>] [--message-id <n>]
      [--reply-to-bot] [--text -]   # message text on stdin when --text -
  python3 tools/pega_ctl.py status | memory | allow-group | ...
  python3 tools/pega_ctl.py model-add --name N --base-url U --api-key K --model-id M
  python3 tools/pega_ctl.py model-menu --user-id <id>   # /pegamodel menu
  python3 tools/pega_ctl.py wizard-step --user-id <id> --text "..."
  python3 tools/pega_ctl.py wizard-status --user-id <id>
Run `python3 tools/pega_ctl.py --help` for the full list.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths & constants
# ---------------------------------------------------------------------------

TOOLS_DIR = Path(__file__).resolve().parent
WORKSPACE = TOOLS_DIR.parent
STATE_PATH = Path(os.environ.get("PEGA_STATE", WORKSPACE / "pega_state.json"))
KEY_PATH = Path(os.environ.get("PEGA_FERNET_KEY", WORKSPACE / ".pega_fernet.key"))
CONFIG_PATH = Path(
    os.environ.get(
        "NANOBOT_CONFIG",
        Path.home() / ".nanobot" / "config.json",
    )
)
PENDING_PATH = WORKSPACE / "pending_config.json"

MAIN_ADMIN_ID = 7419222963  # Kral — the main admin; never blacklisted, ever.
MAIN_GROUP_NAME = "proxy_Arc"  # @proxy_Arc — the first allowed group.

TELEGRAM_API = "https://api.telegram.org"

# Severe insults only. Mild words (e.g. لعنتی، احمق، دیوونه) NEVER trigger the
# blacklist on their own — the spec is explicit about this.
SEVERE_INSULTS = [
    "مادر جنده",
    "مادرجنده",
    "جنده",
    "کیر",
    "کسکش",
    "کصکش",
    "حرومزاده",
    "حروم زاده",
    "بی ناموس",
    "بی‌ناموس",
    "بیناموس",
    "کون",
    "گاییدم",
    "میگایمت",
    "بگایید",
    "کس ننت",
    "کس مادرت",
    "مادرتو",
    "fuck you",
    "motherfucker",
    "son of a bitch",
]

# Words that mark a message as a request/task for Pega (after the name is
# stripped). Anything without these is treated as mere talk about Pega.
REQUEST_MARKERS = [
    "؟", "?",
    "بکن", "بده", "بگو", "بفرست", "بیار", "ببر", "بگیر", "بساز", "بنویس",
    "دانلود", "سرچ", "جستجو", "پیدا", "ترجمه", "خلاصه", "چک", "تست",
    "پخش", "پلی", "بفرست", "بذار", "بزن", "بخون", "بخوان", "توضیح",
    "چیه", "چیست", "چطور", "چجوری", "کجاست", "کیه", "چند",
    # Round 8 (2026-12-05): direct calls TO Pega ("پگا کجای" — where are
    # you) are questions addressed to it, not talk about it; without these
    # the gate only reacted and never answered.
    "کجای", "کجایی", "هستی", "خوبی", "چطوری", "چطوره", "سلام", "درود",
    "بیا", "نیستی", "می‌شنوی", "میشنوی", "گوش کن", "بیدار",
    "are you", "hello", "hey",
    "do", "tell", "send", "download", "search", "find", "make", "write",
    "translate", "summarize", "summary", "get", "bring", "check", "test",
    "play", "what", "who", "how", "where", "when", "why", "can you",
    "please", "help",
]

# Telegram reaction emoji pool. The picker rotates deterministically by
# message id, so the same message never gets a "fixed" reaction and the bot
# never answers everything with ❤️ or 👍.
REACTION_POOL = ["❤️", "👍", "👏", "🔥", "😂", "🤔", "🙏", "🎉", "👌", "💯", "🫡", "😅", "🤝", "✨"]

BLACKLIST_REPLY = (
    "شما وارد بلک لیست شدید و فقط ادمین اصلی میتواند شما را آزاد کند"
)
UNAUTHORIZED_REPLY = (
    "🔒 You are not authorized to use this bot. To get access, please request it from an admin.\n"
    "🔒 شما مجاز به استفاده از این ربات نیستید. برای دسترسی، از ادمین درخواست کنید."
)

MAX_GROUP_MEMORY = 200


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

def _default_state() -> dict:
    return {
        "enabled": True,
        "admins": [MAIN_ADMIN_ID],
        "allowed_groups": [],          # numeric chat ids
        "allowed_group_names": [MAIN_GROUP_NAME, "kralop"],  # @usernames to resolve (test group first, then the main group)
        "group_name_ids": {},          # username -> numeric id (resolved cache)
        "blacklist": {},               # user_id(str) -> {"reason": str, "ts": int}
        "unauthorized_sent": [],       # user ids that already got the one reply
        "models": {},                  # name -> {provider, base_url, model_id, key_enc}
        "active_model": None,          # preset name in nanobot config
        "gemini_key_enc": None,        # Gemini TTS key (Fernet), if set
        "wizard": {},                  # user_id(str) -> {kind, step, ...} flow state for menu/add/delete/edit
        "group_memory": {},            # chat_id(str) -> [{ts, user_id, username, text}]
        "group_topics": {},            # chat_id(str) -> {word: count}
        "bot": {},                     # cached getMe: {id, username}
        "guest_history": {},           # user_id(str) -> [{role, content}] last 8 turns (guest mode continuity)
    }


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            merged = _default_state()
            merged.update(data)
            return merged
        except (json.JSONDecodeError, OSError):
            pass
    return _default_state()


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_PATH)


# ---------------------------------------------------------------------------
# Encryption (Fernet, key file mode 600)
# ---------------------------------------------------------------------------

def _get_fernet():
    from cryptography.fernet import Fernet

    if not KEY_PATH.exists():
        KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
        KEY_PATH.write_bytes(Fernet.generate_key())
        try:
            os.chmod(KEY_PATH, 0o600)
        except OSError:
            pass
    return Fernet(KEY_PATH.read_bytes())


def encrypt_secret(value: str) -> str:
    return _get_fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(token: str) -> str:
    return _get_fernet().decrypt(token.encode("ascii")).decode("utf-8")


def mask_key(key: str) -> str:
    if len(key) <= 8:
        return "***"
    return f"{key[:3]}…{key[-4:]}"


# ---------------------------------------------------------------------------
# Telegram Bot API (httpx, token from BOT_TOKEN env only)
# ---------------------------------------------------------------------------

def _bot_token() -> str:
    token = os.environ.get("BOT_TOKEN", "")
    if not token:
        raise RuntimeError("BOT_TOKEN is not set in the environment")
    return token


def tg_call(method: str, params: dict | None = None, timeout: float = 15.0) -> dict:
    import httpx

    url = f"{TELEGRAM_API}/bot{_bot_token()}/{method}"
    with httpx.Client(timeout=timeout) as client:
        resp = client.post(url, json=params or {})
    try:
        data = resp.json()
    except ValueError:
        data = {"ok": False, "description": f"HTTP {resp.status_code} (non-JSON)"}
    return data


def tg_get_me(state: dict) -> dict:
    if state.get("bot", {}).get("username"):
        return state["bot"]
    try:
        data = tg_call("getMe")
        if data.get("ok"):
            result = data["result"]
            state["bot"] = {"id": result.get("id"), "username": result.get("username")}
            save_state(state)
            return state["bot"]
    except Exception:
        pass
    return state.get("bot", {})


def tg_react(chat_id: str, message_id: int, emoji: str) -> bool:
    try:
        data = tg_call(
            "setMessageReaction",
            {"chat_id": int(chat_id), "message_id": int(message_id),
             "reaction": [{"type": "emoji", "emoji": emoji}]},
        )
        return bool(data.get("ok"))
    except Exception:
        return False


def tg_leave(chat_id: str) -> bool:
    try:
        data = tg_call("leaveChat", {"chat_id": int(chat_id)})
        return bool(data.get("ok"))
    except Exception:
        return False


def tg_delete_message(chat_id: str, message_id: int) -> bool:
    try:
        data = tg_call(
            "deleteMessage",
            {"chat_id": int(chat_id), "message_id": int(message_id)},
        )
        return bool(data.get("ok"))
    except Exception:
        return False


def tg_resolve_group(username: str, state: dict) -> int | None:
    """Resolve @username to a numeric chat id via getChat; cache it."""
    cached = state.get("group_name_ids", {}).get(username)
    if cached:
        return int(cached)
    try:
        data = tg_call("getChat", {"chat_id": f"@{username}"})
        if data.get("ok"):
            chat_id = int(data["result"]["id"])
            state.setdefault("group_name_ids", {})[username] = chat_id
            save_state(state)
            return chat_id
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

_NAME_RE = re.compile(r"pega", re.IGNORECASE)
_FA_NAME = "پگا"


def detect_lang(text: str) -> str:
    """fa if the message is Persian (or uses پگا), else en."""
    if _FA_NAME in text or re.search(r"[\u0600-\u06FF]", text):
        return "fa"
    return "en"


def has_name_trigger(text: str, bot_username: str = "") -> bool:
    if _FA_NAME in text:
        return True
    if _NAME_RE.search(text):
        return True
    if bot_username and f"@{bot_username}".lower() in text.lower():
        return True
    return False


def strip_name(text: str) -> str:
    text = text.replace(_FA_NAME, " ")
    text = _NAME_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def looks_like_request(text: str) -> bool:
    stripped = strip_name(text)
    if not stripped:
        return True  # bare "Pega" / "پگا" is a call — answer it (greeting).
    lowered = stripped.lower()
    return any(marker in stripped or marker in lowered for marker in REQUEST_MARKERS)


def contains_severe_insult(text: str) -> str | None:
    lowered = text.lower()
    for insult in SEVERE_INSULTS:
        if insult in text or insult in lowered:
            return insult
    return None


def pick_reaction(text: str, message_id: int) -> str:
    """Varied reaction by message content; deterministic per message."""
    t = text
    if any(w in t for w in ("😂", "🤣", "خنده", "جوک", "خنده‌دار", "lol", "lmao")):
        return "😂"
    if any(w in t for w in ("مرسی", "ممنون", "تشکر", "thanks", "thank you", "thx")):
        return "🙏"
    # Round 8 (2026-12-05): a direct call gets a wave, not a random emoji —
    # someone asking where you are ("کجای") gets 👋, someone asking how
    # you are gets 😊. These rules run before the "؟" rule so "پگا کجای؟"
    # waves instead of wondering.
    if any(w in t for w in ("سلام", "درود", "کجای", "کجایی", "hello", "hi ", "hey", "صبح", "شب بخیر")):
        return "👋"
    if any(w in t for w in ("خوبی", "چطوری", "چطوره")):
        return "😊"
    if "؟" in t or "?" in t:
        return "🤔"
    if any(w in t for w in ("🎉", "مبارک", "تبریک", "congrats", "awesome", "عالیه", "فوق‌العاده")):
        return "🎉"
    if any(w in t for w in ("😢", "😭", "ناراحت", "غم", "sad", "sorry")):
        return "🫂"
    if any(w in t for w in ("🔥", "خفن", "fire", "cool", "دوست دارم", "love")):
        return "🔥"
    # Deterministic rotation over the pool so reactions vary message to message.
    digest = hashlib.sha256(f"{message_id}:{t}".encode("utf-8")).digest()
    return REACTION_POOL[digest[0] % len(REACTION_POOL)]


# ---------------------------------------------------------------------------
# Group memory (learning like a human)
# ---------------------------------------------------------------------------

_PERSIAN_STOP = set(
    "و در به از که این آن را با برای هست نیست می شود شده بود بوده کن کرد کنم کنیم "
    "تو من ما شما او ایشان چه چرا چون اگر ولی اما تا هم یا نه بله سلام خداحافظ".split()
)
_EN_STOP = set(
    "the and for are but not you all can had her was one our out day get has "
    "him his how man new now old see two way who did its let put say she too "
    "use that with this from have will would there what when where which while".split()
)


def log_group_message(state: dict, chat_id: str, user_id: int, username: str, text: str,
                      message_id: int = 0) -> None:
    mem = state.setdefault("group_memory", {}).setdefault(str(chat_id), [])
    # Dedup: the Telegram channel pre-runs the gate AND the agent runs it
    # again on the same turn — the same (chat, message_id) must be logged once.
    if message_id:
        for m in mem[-50:]:
            if m.get("message_id") == message_id:
                return
    mem.append(
        {"ts": int(time.time()), "user_id": user_id, "username": username or "",
         "text": text[:500], "message_id": message_id}
    )
    if len(mem) > MAX_GROUP_MEMORY:
        del mem[: len(mem) - MAX_GROUP_MEMORY]
    topics = state.setdefault("group_topics", {}).setdefault(str(chat_id), {})
    for word in re.findall(r"[\w\u0600-\u06FF]{4,}", text):
        w = word.lower()
        if w in _PERSIAN_STOP or w in _EN_STOP:
            continue
        topics[w] = topics.get(w, 0) + 1
    # keep the topic map small
    if len(topics) > 300:
        for w in sorted(topics, key=topics.get)[: len(topics) - 300]:
            del topics[w]


def recent_memory_text(state: dict, chat_id: str, n: int = 20) -> str:
    mem = state.get("group_memory", {}).get(str(chat_id), [])
    lines = []
    for m in mem[-n:]:
        who = m.get("username") or str(m.get("user_id"))
        lines.append(f"- {who}: {m.get('text', '')}")
    topics = state.get("group_topics", {}).get(str(chat_id), {})
    top = sorted(topics.items(), key=lambda kv: -kv[1])[:15]
    topic_line = ", ".join(f"{w}({c})" for w, c in top) if top else "(no topics yet)"
    return (
        f"Recent messages in this group ({len(mem)} stored, showing {min(n, len(mem))}):\n"
        + ("\n".join(lines) if lines else "(none yet)")
        + f"\nTop topics: {topic_line}"
    )


# ---------------------------------------------------------------------------
# Gate — the per-turn verdict the agent must follow
# ---------------------------------------------------------------------------

def cmd_gate(args: argparse.Namespace) -> int:
    state = load_state()
    text = ""
    if args.text == "-":
        text = sys.stdin.read()
    elif args.text:
        text = args.text
    chat_id = str(args.chat_id)
    user_id = int(args.user_id)
    chat_type = args.chat_type
    message_id = int(args.message_id or 0)

    # The bot's own username (for @mentions) — cached from getMe.
    bot = tg_get_me(state) if os.environ.get("BOT_TOKEN") else state.get("bot", {})
    bot_username = bot.get("username", "")

    def out(action: str, **kw) -> int:
        lang = detect_lang(text)
        payload = {"action": action, "language": lang}
        # PEGA round 11: the agent reads this JSON as the gate result and
        # still answered Persian questions in English — a bare "language"
        # key is too easy to ignore. Spell the rule out in words, in the
        # same payload, so it cannot drift: the answer (every word, every
        # caption, every confirmation) is IN the language of the
        # triggering message. Never narrate the gate itself ("Gate
        # allows", "Let me …") — the channel drops narration, but the
        # model must not produce it in the first place.
        if lang == "fa":
            payload["reply_in"] = (
                "Persian (فارسی) — answer IN PERSIAN: every word, every "
                "caption, every confirmation. Never answer a Persian "
                "message in English. Never narrate your work."
            )
        else:
            payload["reply_in"] = (
                "English — answer IN ENGLISH: every word, every caption, "
                "every confirmation. Never narrate your work."
            )
        payload.update(kw)
        print(json.dumps(payload, ensure_ascii=False))
        return 0

    # --- OFF switch: only the main admin's روشن in PV gets through. ---
    if not state.get("enabled", True):
        if (
            chat_type == "private"
            and user_id == MAIN_ADMIN_ID
            and text.strip() in ("روشن", "روشن کن", "on", "On")
        ):
            return out("allow", admin=True, reason="power-on by main admin")
        return out("off", reason="Pega is switched off")

    # --- Groups ------------------------------------------------------------
    if chat_type in ("group", "supergroup"):
        # Learn from every message first, even ones we will not answer.
        log_group_message(state, chat_id, user_id, args.username or "", text, message_id)
        save_state(state)

        # Allowlist: numeric id, or a @username resolved via getChat.
        # ROUND 4 (2026-12-01): the old code resolved BOTH @usernames over
        # the network on EVERY gate call (up to 2 sequential getChat calls
        # inside the channel's 10 s gate timeout) and never persisted the
        # numeric ids — so on a slow network the gate timed out, the
        # channel fell through to the agent loop, and kralop looked
        # unlisted ("leave"). Now: the fast path uses the numeric
        # allowlist + the cached resolutions with NO network call at all;
        # only an unknown chat pays the getChat cost, and a successful
        # resolution is persisted as a NUMERIC id in allowed_groups, so
        # the next call is instant even if the name cache is lost.
        allowed = set(int(x) for x in state.get("allowed_groups", []))
        for cached_id in state.get("group_name_ids", {}).values():
            try:
                allowed.add(int(cached_id))
            except (TypeError, ValueError):
                continue
        if int(chat_id) not in allowed:
            for name in state.get("allowed_group_names", []):
                resolved = tg_resolve_group(name, state) if os.environ.get("BOT_TOKEN") else None
                if resolved:
                    allowed.add(int(resolved))
                    persisted = [int(x) for x in state.get("allowed_groups", [])]
                    if int(resolved) not in persisted:
                        state.setdefault("allowed_groups", []).append(int(resolved))
                        save_state(state)
        if int(chat_id) not in allowed:
            return out("leave", reason="group is not in the allowlist")

        # Blacklist: severe-insult offenders get one fixed reply, then nothing.
        if str(user_id) in state.get("blacklist", {}):
            return out("deny_blacklisted", reply=BLACKLIST_REPLY,
                       reason="user is blacklisted")
        insult = contains_severe_insult(text)
        if insult and user_id != MAIN_ADMIN_ID:
            state.setdefault("blacklist", {})[str(user_id)] = {
                "reason": f"severe insult: {insult}", "ts": int(time.time())
            }
            save_state(state)
            return out("deny_blacklisted", reply=BLACKLIST_REPLY,
                       reason=f"severe insult ({insult})")

        # Name trigger?
        if not has_name_trigger(text, bot_username) and not args.reply_to_bot:
            return out("silent", reason="no name trigger")
        # ROUND 4 (2026-12-01): a reply to one of Pega's own messages is a
        # direct call — answer it even with no name trigger and no request
        # marker in the text. (Before, it fell into looks_like_request and
        # a plain reply like "ساعت چنده؟" only got a reaction, if that.)
        if args.reply_to_bot:
            return out("allow", reason="reply to Pega's message")
        if not looks_like_request(text):
            reaction = pick_reaction(text, message_id)
            return out("react_only", reaction=reaction,
                       reason="mere talk about Pega — react only")
        return out("allow", reason="name trigger + request")

    # --- Private chat: admin control channel only --------------------------
    if chat_type == "private":
        if user_id in [int(x) for x in state.get("admins", [])]:
            return out("allow", admin=True, reason="admin in PV")
        if str(user_id) not in state.get("unauthorized_sent", []):
            state.setdefault("unauthorized_sent", []).append(str(user_id))
            save_state(state)
            return out("deny_unauthorized", reply=UNAUTHORIZED_REPLY,
                       reason="not an admin (first contact)")
        return out("silent", reason="not an admin (already warned)")

    return out("silent", reason=f"unknown chat type {chat_type}")


# ---------------------------------------------------------------------------
# Admin / model / wizard commands
# ---------------------------------------------------------------------------

def _load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _write_pending(fragment: dict) -> None:
    """Stage a config change for start.sh's watcher (agent never writes
    config.json directly — it lives outside the workspace sandbox)."""
    existing: dict = {}
    if PENDING_PATH.exists():
        try:
            existing = json.loads(PENDING_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            existing = {}
    _deep_merge(existing, fragment)
    PENDING_PATH.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")


def _deep_merge(base: dict, fragment: dict) -> dict:
    for key, value in fragment.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value
    return base


def _live_test_chat_completions(base_url: str, api_key: str, model_id: str) -> tuple[bool, str]:
    """POST {base_url}/chat/completions. Returns (ok, detail). Reasoning
    models may return null content for tiny max_tokens, so a second try with
    a bigger budget is allowed before failing."""
    import httpx

    url = base_url.rstrip("/") + "/chat/completions"
    for max_tokens in (16, 256):
        try:
            with httpx.Client(timeout=25) as client:
                resp = client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": model_id,
                        "messages": [{"role": "user", "content": "ping"}],
                        "max_tokens": max_tokens,
                    },
                )
        except Exception as exc:  # noqa: BLE001 - report, don't crash
            return False, f"request failed: {exc}"
        if resp.status_code != 200:
            return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
        try:
            body = resp.json()
        except ValueError:
            return False, "live test returned non-JSON"
        choices = body.get("choices") or []
        if not choices:
            return False, "live test returned no choices"
        content = (choices[0].get("message") or {}).get("content")
        if content:
            return True, f"live test OK (model answered: {str(content)[:80]!r})"
        # null content with a 200 usually means a reasoning model with a
        # too-small budget — retry once with more tokens (loop does this).
    return True, "live test OK (HTTP 200, choices present, empty content — reasoning model)"


# ---------------------------------------------------------------------------
# Model menu / wizard helpers (PV admin flows — see pega-admin skill)
# ---------------------------------------------------------------------------

CANCEL_WORDS = {"لغو", "لغو کن", "cancel", "انصراف"}
RETRY_WORDS = {"retry", "دوباره", "تست", "تست دوباره", "تلاش دوباره", "try again"}
YES_WORDS = {"بله", "آره", "اره", "تایید", "تأیید", "yes", "y", "confirm", "ok", "اوکی"}
NO_WORDS = {"نه", "خیر", "no", "n"}

_NAME_RE2 = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def _is_cancel(text: str) -> bool:
    return text.strip().lower() in CANCEL_WORDS


def _parse_confirm(text: str) -> bool | None:
    t = text.strip().lower()
    if t in YES_WORDS:
        return True
    if t in NO_WORDS:
        return False
    return None


def _parse_model_pick(text: str, models: dict) -> str | None:
    """Pick a model by its menu number (1-based, sorted) or exact name."""
    names = sorted(models)
    t = text.strip()
    if t.isdigit():
        i = int(t) - 1
        if 0 <= i < len(names):
            return names[i]
        return None
    low = t.lower()
    for name in names:
        if name.lower() == low:
            return name
    return None


def _parse_menu_choice(text: str, models: dict) -> tuple[str, str | None] | None:
    """Menu reply -> (action, model_name). Actions: add/delete/edit/list/activate."""
    t = text.strip().lower()
    if t in ("اضافه", "اضافه کردن", "add", "add new", "new", "مدل جدید", "+"):
        return ("add", None)
    if t in ("لیست", "list", "نمایش", "show", "لیست مدل‌ها", "لیست مدلها"):
        return ("list", None)
    if t in ("حذف", "حذف کردن", "delete", "remove", "del", "حذف مدل"):
        return ("delete", None)
    if t in ("ویرایش", "ادیت", "edit", "تغییر", "ویرایش مدل"):
        return ("edit", None)
    pick = _parse_model_pick(text, models)
    if pick:
        return ("activate", pick)
    return None


def _parse_field_choice(text: str) -> str | None:
    t = text.strip().lower()
    if t in ("1", "اسم", "نام", "name"):
        return "name"
    if t in ("2", "آدرس", "آدرس پایه", "یوآرال", "url", "base url", "base_url", "لینک"):
        return "base_url"
    if t in ("3", "توکن", "token", "کلید", "key", "api key", "apikey"):
        return "token"
    if t in ("4", "مدل", "اسم مدل", "model", "model id", "model_id"):
        return "model_id"
    return None


def _menu_text(state: dict) -> str:
    models = state.get("models", {})
    lines = ["مدل‌های پگا:"]
    if not models:
        lines.append("هنوز مدلی اضافه نشده.")
    else:
        for i, name in enumerate(sorted(models), 1):
            m = models[name]
            mark = " ✅ فعال" if state.get("active_model") == name else ""
            lines.append(f"{i}. {name} — {m.get('model_id', '')}{mark}")
    lines += [
        "",
        "برای فعال کردن یک مدل، روی اسمش بزن یا اسم یا شماره‌ش رو بفرست.",
        "دکمه‌های پایین رو بزن: «اضافه» مدل جدید، «ویرایش» و «حذف» مدل‌های قبلی.",
    ]
    return "\n".join(lines)


def _model_pick_list(state: dict) -> str:
    models = state.get("models", {})
    if not models:
        return "هنوز مدلی اضافه نشده."
    lines = []
    for i, name in enumerate(sorted(models), 1):
        m = models[name]
        mark = " ✅ فعال" if state.get("active_model") == name else ""
        lines.append(f"{i}. {name} — {m.get('model_id', '')}{mark}")
    return "\n".join(lines)


def _stage_model(state: dict, name: str) -> None:
    """Stage providers/modelPresets (+active preset) for one model from state."""
    m = state["models"][name]
    fragment: dict = {
        "providers": {name: {"apiKey": decrypt_secret(m["key_enc"]), "apiBase": m["base_url"]}},
        "modelPresets": {
            name: {"model": m["model_id"], "provider": name, "maxTokens": 8192, "temperature": 0.7}
        },
    }
    if state.get("active_model") == name:
        fragment["agents"] = {"defaults": {"modelPreset": name}}
    _write_pending(fragment)


def _remove_model_entry(state: dict, name: str) -> tuple[bool, str | None]:
    """Delete a model from state; if it was active, fall back to another
    model (first alphabetically) or clear the active preset. Stages the
    removal + restart. Returns (was_active, fallback_name_or_None)."""
    del state["models"][name]
    was_active = state.get("active_model") == name
    fallback = None
    if was_active:
        remaining = sorted(state.get("models", {}))
        if remaining:
            fallback = remaining[0]
            state["active_model"] = fallback
        else:
            state["active_model"] = None
    save_state(state)
    _write_pending({"_remove_providers": [name], "_remove_presets": [name]})
    if fallback:
        _write_pending({"agents": {"defaults": {"modelPreset": fallback}}})
    _schedule_restart(delay_s=10)
    return was_active, fallback


def cmd_model_add(args: argparse.Namespace) -> int:
    state = load_state()
    ok, detail = _live_test_chat_completions(args.base_url, args.api_key, args.model_id)
    if not ok:
        print(json.dumps({"ok": False, "error": f"live test failed: {detail}"}, ensure_ascii=False))
        return 1
    state.setdefault("models", {})[args.name] = {
        "provider": args.name,
        "base_url": args.base_url.rstrip("/"),
        "model_id": args.model_id,
        "key_enc": encrypt_secret(args.api_key),
    }
    # A newly added model becomes the active one (same as the add wizard) —
    # otherwise the first model would sit saved but unused and the bot
    # would still have no working model.
    state["active_model"] = args.name
    save_state(state)
    _stage_model(state, args.name)
    _schedule_restart(delay_s=10)
    print(json.dumps(
        {"ok": True, "model": args.name, "detail": detail,
         "note": "staged; gateway restarts in ~10s to apply it"},
        ensure_ascii=False,
    ))
    return 0


def cmd_model_list(_args: argparse.Namespace) -> int:
    state = load_state()
    models = []
    for name, m in state.get("models", {}).items():
        models.append(
            {
                "name": name,
                "provider": m.get("provider", name),
                "base_url": m.get("base_url"),
                "model_id": m.get("model_id"),
                "key": mask_key(decrypt_secret(m["key_enc"])) if m.get("key_enc") else None,
                "active": state.get("active_model") == name,
            }
        )
    print(json.dumps(
        {"ok": True, "active_model": state.get("active_model"), "models": models},
        ensure_ascii=False,
    ))
    return 0


def cmd_model_set(args: argparse.Namespace) -> int:
    state = load_state()
    if args.name != "default" and args.name not in state.get("models", {}):
        print(json.dumps({"ok": False, "error": f"unknown model preset {args.name!r}"},
                         ensure_ascii=False))
        return 1
    state["active_model"] = None if args.name == "default" else args.name
    save_state(state)
    _write_pending({"agents": {"defaults": {"modelPreset": args.name}}})
    _schedule_restart(delay_s=10)
    print(json.dumps({"ok": True, "active_model": args.name,
                      "note": "staged; gateway restarts in ~10s to apply it"},
                     ensure_ascii=False))
    return 0


def cmd_model_token(args: argparse.Namespace) -> int:
    state = load_state()
    entry = state.get("models", {}).get(args.name)
    if not entry:
        print(json.dumps({"ok": False, "error": f"unknown model {args.name!r}"},
                         ensure_ascii=False))
        return 1
    ok, detail = _live_test_chat_completions(entry["base_url"], args.api_key, entry["model_id"])
    if not ok:
        print(json.dumps({"ok": False, "error": f"live test failed, old token kept: {detail}"},
                         ensure_ascii=False))
        return 1
    entry["key_enc"] = encrypt_secret(args.api_key)
    save_state(state)
    _write_pending({"providers": {args.name: {"apiKey": args.api_key}}})
    _schedule_restart(delay_s=10)
    print(json.dumps({"ok": True, "model": args.name, "detail": detail,
                      "note": "staged; gateway restarts in ~10s to apply it"},
                     ensure_ascii=False))
    return 0


def cmd_model_remove(args: argparse.Namespace) -> int:
    state = load_state()
    if args.name not in state.get("models", {}):
        print(json.dumps({"ok": False, "error": f"unknown model {args.name!r}"},
                         ensure_ascii=False))
        return 1
    was_active, fallback = _remove_model_entry(state, args.name)
    note = "staged; gateway restarts in ~10s to apply it"
    if was_active:
        note += (
            f" (was active; fell back to {fallback!r})" if fallback
            else " (was active; no models left, active cleared)"
        )
    print(json.dumps({"ok": True, "removed": args.name, "was_active": was_active,
                      "fallback": fallback, "note": note},
                     ensure_ascii=False))
    return 0


def cmd_model_edit(args: argparse.Namespace) -> int:
    """Direct (non-conversational) model edit for the /pegamodel command.
    Renames need no test; base_url / token / model_id changes are live-tested
    before saving and the old value is kept on failure."""
    state = load_state()
    entry = state.get("models", {}).get(args.name)
    if not entry:
        print(json.dumps({"ok": False, "error": f"unknown model {args.name!r}"},
                         ensure_ascii=False))
        return 1
    field = args.field
    value = (args.value or "").strip()
    if field == "name":
        new = value.lower()
        if not _NAME_RE2.fullmatch(new):
            print(json.dumps({"ok": False, "error": "invalid name — only a-z, 0-9, - and _"},
                             ensure_ascii=False))
            return 1
        if new == args.name:
            print(json.dumps({"ok": False, "error": "new name is the same as the current one"},
                             ensure_ascii=False))
            return 1
        if new in state.get("models", {}):
            print(json.dumps({"ok": False, "error": f"a model named {new!r} already exists"},
                             ensure_ascii=False))
            return 1
        state["models"][new] = state["models"].pop(args.name)
        if state.get("active_model") == args.name:
            state["active_model"] = new
        save_state(state)
        _write_pending({"_remove_providers": [args.name], "_remove_presets": [args.name]})
        _stage_model(state, new)
        _schedule_restart(delay_s=10)
        print(json.dumps({"ok": True, "renamed": [args.name, new],
                          "note": "staged; gateway restarts in ~10s to apply it"},
                         ensure_ascii=False))
        return 0
    if field == "base_url" and not re.match(r"^https?://", value):
        print(json.dumps({"ok": False, "error": "base URL must start with http:// or https://"},
                         ensure_ascii=False))
        return 1
    base_url = value if field == "base_url" else entry["base_url"]
    api_key = value if field == "token" else decrypt_secret(entry["key_enc"])
    model_id = value if field == "model_id" else entry["model_id"]
    ok, detail = _live_test_chat_completions(base_url, api_key, model_id)
    if not ok:
        print(json.dumps({"ok": False, "error": f"live test failed, old value kept: {detail}"},
                         ensure_ascii=False))
        return 1
    if field == "base_url":
        entry["base_url"] = value.rstrip("/")
    elif field == "token":
        entry["key_enc"] = encrypt_secret(value)
    else:
        entry["model_id"] = value
    save_state(state)
    _stage_model(state, args.name)
    _schedule_restart(delay_s=10)
    print(json.dumps({"ok": True, "model": args.name, "field": field, "detail": detail,
                      "note": "staged; gateway restarts in ~10s to apply it"},
                     ensure_ascii=False))
    return 0


_GROUP_REF_RE = re.compile(r"^(?:https?://)?(?:www\.)?t\.me/([A-Za-z0-9_]{5,})/?$")


def _parse_group_ref(ref: str) -> tuple[str, str | int]:
    """Parse a group reference from chat: t.me link, @username, bare username,
    or numeric chat id. Returns ("id", int) or ("username", str)."""
    t = (ref or "").strip()
    if re.fullmatch(r"-?\d+", t):
        return ("id", int(t))
    m = _GROUP_REF_RE.match(t)
    if m:
        return ("username", m.group(1))
    if t.startswith("@") and re.fullmatch(r"@[A-Za-z0-9_]{5,}", t):
        return ("username", t[1:])
    if re.fullmatch(r"[A-Za-z0-9_]{5,}", t):
        return ("username", t)
    raise ValueError(f"not a group link, @username, or numeric id: {ref!r}")


def cmd_allow_group_link(args: argparse.Namespace) -> int:
    """Allow a group by chatting: the admin sends a t.me link, @username, or
    numeric id in PV. Usernames are stored (the gate resolves them) and
    resolved to a numeric id right away when the Bot API is reachable."""
    state = load_state()
    try:
        kind, value = _parse_group_ref(args.link)
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    resolved = None
    if kind == "id":
        groups = state.setdefault("allowed_groups", [])
        if value not in groups:
            groups.append(value)
        resolved = value
    else:
        names = state.setdefault("allowed_group_names", [])
        if value not in names:
            names.append(value)
        resolved = tg_resolve_group(value, state) if os.environ.get("BOT_TOKEN") else None
        if resolved:
            groups = state.setdefault("allowed_groups", [])
            if resolved not in groups:
                groups.append(resolved)
    save_state(state)
    print(json.dumps({"ok": True, "ref": args.link, "kind": kind,
                      "resolved_chat_id": resolved,
                      "allowed_groups": state.get("allowed_groups", []),
                      "allowed_group_names": state.get("allowed_group_names", [])},
                     ensure_ascii=False))
    return 0


def cmd_unallow_group_link(args: argparse.Namespace) -> int:
    """Remove a group from the allowlist by chatting (link, @username, or id)."""
    state = load_state()
    try:
        kind, value = _parse_group_ref(args.link)
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    removed_id = None
    if kind == "id":
        groups = state.setdefault("allowed_groups", [])
        if value in groups:
            groups.remove(value)
            removed_id = value
    else:
        names = state.setdefault("allowed_group_names", [])
        if value in names:
            names.remove(value)
        cached = state.get("group_name_ids", {}).pop(value, None)
        if cached:
            groups = state.setdefault("allowed_groups", [])
            if int(cached) in groups:
                groups.remove(int(cached))
                removed_id = int(cached)
        elif os.environ.get("BOT_TOKEN"):
            resolved = tg_resolve_group(value, state)
            if resolved:
                groups = state.setdefault("allowed_groups", [])
                if resolved in groups:
                    groups.remove(resolved)
                    removed_id = resolved
    save_state(state)
    print(json.dumps({"ok": True, "ref": args.link, "kind": kind,
                      "removed_chat_id": removed_id,
                      "allowed_groups": state.get("allowed_groups", []),
                      "allowed_group_names": state.get("allowed_group_names", [])},
                     ensure_ascii=False))
    return 0


def cmd_gemini_key_set(args: argparse.Namespace) -> int:
    """Store the Gemini API key (used for Gemini TTS) after a live check."""
    import httpx

    state = load_state()
    try:
        with httpx.Client(timeout=20) as client:
            resp = client.get(
                "https://generativelanguage.googleapis.com/v1beta/models",
                params={"key": args.api_key},
            )
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"request failed: {exc}"}, ensure_ascii=False))
        return 1
    if resp.status_code != 200:
        print(json.dumps({"ok": False, "error": f"Gemini rejected the key: HTTP {resp.status_code}"},
                         ensure_ascii=False))
        return 1
    state["gemini_key_enc"] = encrypt_secret(args.api_key)
    save_state(state)
    print(json.dumps({"ok": True, "note": "Gemini key stored (encrypted); TTS will prefer Gemini"},
                     ensure_ascii=False))
    return 0


def _wizard_out(**kw) -> dict:
    """Build one wizard JSON result. It is NOT printed here — the caller
    (cmd_wizard_step / cmd_model_menu) prints it via _wizard_emit, which
    attaches the inline-keyboard buttons for the reply."""
    return dict(kw)


# -- Inline-keyboard buttons for the model menu / wizard -------------------
# The Telegram channel renders these as real InlineKeyboard buttons
# (config: channels.telegram.inlineKeyboards). The admin taps instead of
# typing — that is the whole point of round 3: the old slash-typed flow
# answered "فرمت درست نیست" and the wizard never started.

MENU_BUTTONS = [["اضافه", "لیست"], ["ویرایش", "حذف"], ["لغو"]]
CANCEL_BUTTONS = [["لغو"]]
CONFIRM_BUTTONS = [["بله"], ["لغو"]]
RETRY_BUTTONS = [["تست دوباره"], ["لغو"]]
FIELD_BUTTONS = [["اسم", "آدرس پایه"], ["توکن", "اسم مدل"], ["لغو"]]


def _model_buttons(state: dict) -> list[list[str]]:
    """One button per model (tap to pick it), plus لغو."""
    rows = [[name] for name in sorted(state.get("models", {}))]
    rows.append(["لغو"])
    return rows


def _menu_buttons(state: dict) -> list[list[str]]:
    """Menu buttons: tap a model name to activate it, or an action."""
    rows = [[name] for name in sorted(state.get("models", {}))]
    rows.extend([row[:] for row in MENU_BUTTONS])
    return rows


def _wizard_buttons(state: dict, uid: str, result: dict) -> list[list[str]]:
    """Buttons for one wizard-step reply, from the flow state after the
    step ran. Terminal replies (done/cancelled) go back to the menu."""
    if result.get("done") or result.get("cancelled"):
        return [row[:] for row in MENU_BUTTONS]
    wiz = state.get("wizard", {}).get(uid) or {}
    kind = wiz.get("kind")
    step = wiz.get("step", 0)
    if kind == "menu":
        return _menu_buttons(state)
    if kind == "add":
        if step == 5:
            return RETRY_BUTTONS if not result.get("run_test") else CANCEL_BUTTONS
        return CANCEL_BUTTONS
    if kind == "delete":
        if step == 1:
            return _model_buttons(state)
        return CONFIRM_BUTTONS
    if kind == "edit":
        if step == 1:
            return _model_buttons(state)
        if step == 2:
            return [row[:] for row in FIELD_BUTTONS]
        if step == 4:
            return RETRY_BUTTONS if not result.get("run_test") else CANCEL_BUTTONS
        return CANCEL_BUTTONS
    return [row[:] for row in MENU_BUTTONS]


def _wizard_emit(result: dict, state: dict, uid: str) -> int:
    """Attach buttons to one wizard result and print it as JSON."""
    result.setdefault("buttons", _wizard_buttons(state, uid, result))
    print(json.dumps(result, ensure_ascii=False))
    return 0


def _wizard_cancel(state: dict, uid: str) -> dict:
    state.get("wizard", {}).pop(uid, None)
    save_state(state)
    return _wizard_out(ok=True, done=True, cancelled=True, reply="لغو شد.")


def _wizard_add_prompt(step: int) -> str:
    prompts = {
        1: "قدم ۱ از ۴ — یه اسم برای مدل انتخاب کن (فقط حروف انگلیسی کوچیک، عدد، - و _؛ مثلاً mercury).",
        2: "قدم ۲ از ۴ — آدرس پایه API رو بفرست (مثلاً https://api.inceptionlabs.ai/v1).",
        3: "قدم ۳ از ۴ — توکن (API key) رو بفرست. پیامت رو بلافاصله بعد از خوندن پاک می‌کنم.",
        4: "قدم ۴ از ۴ — اسم مدل رو بفرست (مثلاً mercury-3).",
    }
    return prompts[step]


def _wizard_menu(state: dict, uid: str, wiz: dict, text: str) -> dict:
    models = state.get("models", {})
    if not text:
        return _wizard_out(ok=True, done=False, step=0, reply=_menu_text(state))
    choice = _parse_menu_choice(text, models)
    if choice is None:
        return _wizard_out(ok=True, done=False, step=0,
                           reply="نفهمیدم — از منو انتخاب کن:\n" + _menu_text(state))
    action, name = choice
    if action == "activate":
        state["active_model"] = name
        save_state(state)
        _write_pending({"agents": {"defaults": {"modelPreset": name}}})
        _schedule_restart(delay_s=10)
        state["wizard"].pop(uid, None)
        save_state(state)
        return _wizard_out(ok=True, done=True, model=name,
                           reply=f"مدل «{name}» فعال شد. گیت‌وی ~۱۰ ثانیه دیگه ری‌استارت می‌شه، یه لحظه صبر کن.")
    if action == "list":
        return _wizard_out(ok=True, done=False, step=0, reply=_menu_text(state))
    if action == "add":
        state["wizard"][uid] = {"kind": "add", "step": 1}
        save_state(state)
        return _wizard_out(ok=True, done=False, step=1, reply=_wizard_add_prompt(1))
    if not models:
        return _wizard_out(ok=True, done=False, step=0,
                           reply="هنوز مدلی نیست که حذف یا ویرایش بشه — اول با «اضافه» یه مدل اضافه کن.\n"
                           + _menu_text(state))
    kind = "delete" if action == "delete" else "edit"
    state["wizard"][uid] = {"kind": kind, "step": 1}
    save_state(state)
    verb = "حذف" if kind == "delete" else "ویرایش"
    return _wizard_out(ok=True, done=False, step=1,
                       reply=f"کدوم مدل رو {verb} کنم؟ اسم یا شماره‌ش رو بفرست:\n"
                       + _model_pick_list(state))


def _wizard_add(state: dict, uid: str, wiz: dict, text: str) -> dict:
    step = wiz["step"]
    if step == 1:
        if not text:
            return _wizard_out(ok=True, done=False, step=1, reply=_wizard_add_prompt(1))
        name = text.strip().lower()
        if not _NAME_RE2.fullmatch(name):
            return _wizard_out(ok=True, done=False, step=1,
                               reply="اسم معتبر نیست — فقط حروف انگلیسی کوچیک، عدد، - و _ مجازه. یه اسم دیگه بفرست.")
        if name in state.get("models", {}):
            return _wizard_out(ok=True, done=False, step=1,
                               reply=f"مدلی با اسم «{name}» از قبل هست — یه اسم دیگه بفرست، یا اول مدل قبلی رو حذف کن.")
        wiz["name"] = name
        wiz["step"] = 2
        save_state(state)
        return _wizard_out(ok=True, done=False, step=2, reply=_wizard_add_prompt(2))
    if step == 2:
        if not text:
            return _wizard_out(ok=True, done=False, step=2, reply=_wizard_add_prompt(2))
        if not re.match(r"^https?://", text):
            return _wizard_out(ok=True, done=False, step=2,
                               reply="این شبیه آدرس نیست — آدرس پایه رو با https:// بفرست.")
        wiz["base_url"] = text.rstrip("/")
        wiz["step"] = 3
        save_state(state)
        return _wizard_out(ok=True, done=False, step=3, reply=_wizard_add_prompt(3))
    if step == 3:
        if not text:
            return _wizard_out(ok=True, done=False, step=3, reply=_wizard_add_prompt(3))
        wiz["key_enc"] = encrypt_secret(text)
        wiz["step"] = 4
        save_state(state)
        return _wizard_out(ok=True, done=False, step=4, reply=_wizard_add_prompt(4),
                           delete_key_message=True)
    if step == 4:
        if not text:
            return _wizard_out(ok=True, done=False, step=4, reply=_wizard_add_prompt(4))
        wiz["model_id"] = text.strip()
        wiz["step"] = 5
        wiz["test_pending"] = True
        save_state(state)
        return _wizard_out(ok=True, done=False, step=5,
                           reply="دارم ارتباط رو تست می‌کنم، یه لحظه…", run_test=True)
    # step 5: live test
    return _wizard_add_test(state, uid, wiz, text)


def _wizard_add_test(state: dict, uid: str, wiz: dict, text: str) -> dict:
    if not wiz.get("test_pending"):
        # Retry state: "retry" re-tests; any other text is a new model id.
        t = (text or "").strip()
        if not t:
            return _wizard_out(ok=True, done=False, step=5,
                               reply="برای تست دوباره «retry» بفرست، برای تست با یه اسم مدل دیگه همون اسم رو بفرست، یا «لغو» برای انصراف.")
        if t.lower() in RETRY_WORDS:
            wiz["test_pending"] = True
            save_state(state)
            return _wizard_out(ok=True, done=False, step=5,
                               reply="دارم دوباره تست می‌کنم، یه لحظه…", run_test=True)
        wiz["model_id"] = t
        wiz["test_pending"] = True
        save_state(state)
        return _wizard_out(ok=True, done=False, step=5,
                           reply="دارم با اسم مدل جدید تست می‌کنم، یه لحظه…", run_test=True)
    wiz["test_pending"] = False
    ok, detail = _live_test_chat_completions(
        wiz["base_url"], decrypt_secret(wiz["key_enc"]), wiz["model_id"])
    if not ok:
        save_state(state)
        return _wizard_out(ok=True, done=False, step=5,
                           reply=f"تست وصل نشد: {detail}\nبرای تست دوباره «retry» بفرست، برای تست با یه اسم مدل دیگه همون اسم رو بفرست، یا «لغو» برای انصراف.")
    name = wiz["name"]
    state.setdefault("models", {})[name] = {
        "provider": name, "base_url": wiz["base_url"], "model_id": wiz["model_id"],
        "key_enc": wiz["key_enc"],
    }
    state["active_model"] = name
    del state["wizard"][uid]
    save_state(state)
    _stage_model(state, name)
    _schedule_restart(delay_s=10)
    return _wizard_out(ok=True, done=True, model=name, detail=detail,
                       reply=f"وصل شد — مدل «{wiz['model_id']}» با اسم «{name}» ذخیره و فعال شد. گیت‌وی ~۱۰ ثانیه دیگه ری‌استارت می‌شه، یه لحظه صبر کن.")


def _wizard_delete(state: dict, uid: str, wiz: dict, text: str) -> dict:
    if wiz["step"] == 1:
        if not text:
            return _wizard_out(ok=True, done=False, step=1,
                               reply="کدوم مدل رو حذف کنم؟ اسم یا شماره‌ش رو بفرست:\n"
                               + _model_pick_list(state))
        pick = _parse_model_pick(text, state.get("models", {}))
        if not pick:
            return _wizard_out(ok=True, done=False, step=1,
                               reply="این مدل رو پیدا نکردم — اسم یا شماره‌ش رو از لیست بفرست:\n"
                               + _model_pick_list(state))
        wiz["model"] = pick
        wiz["step"] = 2
        save_state(state)
        m = state["models"][pick]
        return _wizard_out(ok=True, done=False, step=2,
                           reply=f"مدل «{pick}» ({m.get('model_id', '')}) حذف بشه؟ برگشت‌ناپذیره. برای تایید «بله» و برای لغو «لغو» رو بفرست.")
    # step 2: confirm
    conf = _parse_confirm(text) if text else None
    if conf is None:
        return _wizard_out(ok=True, done=False, step=2,
                           reply="برای تایید «بله» و برای لغو «لغو» رو بفرست.")
    if not conf:
        state["wizard"].pop(uid, None)
        save_state(state)
        return _wizard_out(ok=True, done=True, cancelled=True, reply="حذف لغو شد.")
    name = wiz["model"]
    was_active, fallback = _remove_model_entry(state, name)
    state["wizard"].pop(uid, None)
    save_state(state)
    msg = f"مدل «{name}» حذف شد."
    if was_active:
        if fallback:
            msg += f" مدل فعال بود؛ «{fallback}» فعال شد."
        else:
            msg += " مدل فعال بود و مدل دیگه‌ای نموند؛ الان هیچ مدل فعالی نیست."
    msg += " گیت‌وی ~۱۰ ثانیه دیگه ری‌استارت می‌شه، یه لحظه صبر کن."
    return _wizard_out(ok=True, done=True, removed=name, was_active=was_active,
                       fallback=fallback, reply=msg)


_EDIT_FIELD_PROMPTS = {
    "name": "اسم جدید رو بفرست (فقط حروف انگلیسی کوچیک، عدد، - و _).",
    "base_url": "آدرس پایه جدید رو بفرست (مثلاً https://api.example.com/v1).",
    "token": "توکن جدید رو بفرست. پیامت رو بلافاصله بعد از خوندن پاک می‌کنم.",
    "model_id": "اسم مدل جدید رو بفرست (مثلاً mercury-3).",
}

_EDIT_FIELD_FA = {"name": "اسم", "base_url": "آدرس پایه", "token": "توکن", "model_id": "اسم مدل"}


def _wizard_edit(state: dict, uid: str, wiz: dict, text: str) -> dict:
    if wiz["step"] == 1:
        if not text:
            return _wizard_out(ok=True, done=False, step=1,
                               reply="کدوم مدل رو ویرایش کنم؟ اسم یا شماره‌ش رو بفرست:\n"
                               + _model_pick_list(state))
        pick = _parse_model_pick(text, state.get("models", {}))
        if not pick:
            return _wizard_out(ok=True, done=False, step=1,
                               reply="این مدل رو پیدا نکردم — اسم یا شماره‌ش رو از لیست بفرست:\n"
                               + _model_pick_list(state))
        wiz["model"] = pick
        wiz["step"] = 2
        save_state(state)
        return _wizard_out(ok=True, done=False, step=2,
                           reply="چی رو می‌خوای عوض کنی؟\n۱) اسم\n۲) آدرس پایه\n۳) توکن\n۴) اسم مدل\nشماره یا اسمش رو بفرست.")
    if wiz["step"] == 2:
        field = _parse_field_choice(text) if text else None
        if not field:
            return _wizard_out(ok=True, done=False, step=2,
                               reply="نفهمیدم — شماره یا اسم فیلد رو بفرست: ۱) اسم ۲) آدرس پایه ۳) توکن ۴) اسم مدل.")
        wiz["field"] = field
        wiz["step"] = 3
        save_state(state)
        return _wizard_out(ok=True, done=False, step=3, reply=_EDIT_FIELD_PROMPTS[field])
    if wiz["step"] == 3:
        return _wizard_edit_value(state, uid, wiz, text)
    # step 4: live test for base_url / token / model_id edits
    return _wizard_edit_test(state, uid, wiz, text)


def _wizard_edit_value(state: dict, uid: str, wiz: dict, text: str) -> dict:
    field = wiz["field"]
    if not text:
        return _wizard_out(ok=True, done=False, step=3, reply=_EDIT_FIELD_PROMPTS[field])
    if field == "name":
        new = text.strip().lower()
        if not _NAME_RE2.fullmatch(new):
            return _wizard_out(ok=True, done=False, step=3,
                               reply="اسم معتبر نیست — فقط حروف انگلیسی کوچیک، عدد، - و _ مجازه. یه اسم دیگه بفرست.")
        old = wiz["model"]
        if new == old:
            return _wizard_out(ok=True, done=False, step=3,
                               reply="این اسم همون اسم فعلیه — یه اسم دیگه بفرست.")
        if new in state.get("models", {}):
            return _wizard_out(ok=True, done=False, step=3,
                               reply=f"مدلی با اسم «{new}» از قبل هست — یه اسم دیگه بفرست.")
        entry = state["models"].pop(old)
        state["models"][new] = entry
        if state.get("active_model") == old:
            state["active_model"] = new
        save_state(state)
        _write_pending({"_remove_providers": [old], "_remove_presets": [old]})
        _stage_model(state, new)
        _schedule_restart(delay_s=10)
        state["wizard"].pop(uid, None)
        save_state(state)
        return _wizard_out(ok=True, done=True, renamed=[old, new],
                           reply=f"اسم مدل از «{old}» به «{new}» عوض شد. گیت‌وی ~۱۰ ثانیه دیگه ری‌استارت می‌شه، یه لحظه صبر کن.")
    if field == "base_url":
        if not re.match(r"^https?://", text):
            return _wizard_out(ok=True, done=False, step=3,
                               reply="این شبیه آدرس نیست — آدرس پایه رو با https:// بفرست.")
        wiz["new_value"] = text.rstrip("/")
    elif field == "token":
        wiz["new_key_enc"] = encrypt_secret(text)
        wiz["step"] = 4
        wiz["test_pending"] = True
        save_state(state)
        return _wizard_out(ok=True, done=False, step=4,
                           reply="دارم با توکن جدید تست می‌کنم، یه لحظه…",
                           run_test=True, delete_key_message=True)
    else:  # model_id
        wiz["new_value"] = text.strip()
    wiz["step"] = 4
    wiz["test_pending"] = True
    save_state(state)
    return _wizard_out(ok=True, done=False, step=4,
                       reply="دارم تست می‌کنم، یه لحظه…", run_test=True)


def _wizard_edit_test(state: dict, uid: str, wiz: dict, text: str) -> dict:
    field = wiz["field"]
    name = wiz["model"]
    entry = state["models"][name]
    if not wiz.get("test_pending"):
        # Retry state: "retry" re-tests; any other text is a new value.
        t = (text or "").strip()
        if not t:
            return _wizard_out(ok=True, done=False, step=4,
                               reply="برای تست دوباره «retry» بفرست، برای تست با یه مقدار جدید همون مقدار رو بفرست، یا «لغو» برای انصراف.")
        if t.lower() in RETRY_WORDS:
            wiz["test_pending"] = True
            save_state(state)
            return _wizard_out(ok=True, done=False, step=4,
                               reply="دارم دوباره تست می‌کنم، یه لحظه…", run_test=True)
        if field == "base_url":
            if not re.match(r"^https?://", t):
                return _wizard_out(ok=True, done=False, step=4,
                                   reply="این شبیه آدرس نیست — آدرس پایه رو با https:// بفرست.")
            wiz["new_value"] = t.rstrip("/")
        elif field == "token":
            wiz["new_key_enc"] = encrypt_secret(t)
        else:
            wiz["new_value"] = t
        wiz["test_pending"] = True
        save_state(state)
        out = {"ok": True, "done": False, "step": 4,
               "reply": "دارم با مقدار جدید تست می‌کنم، یه لحظه…", "run_test": True}
        if field == "token":
            out["delete_key_message"] = True
        return _wizard_out(**out)
    wiz["test_pending"] = False
    base_url = wiz["new_value"] if field == "base_url" else entry["base_url"]
    api_key = (decrypt_secret(wiz["new_key_enc"]) if field == "token"
               else decrypt_secret(entry["key_enc"]))
    model_id = wiz["new_value"] if field == "model_id" else entry["model_id"]
    ok, detail = _live_test_chat_completions(base_url, api_key, model_id)
    if not ok:
        save_state(state)
        return _wizard_out(ok=True, done=False, step=4,
                           reply=f"تست وصل نشد، مقدار قبلی سر جاش موند: {detail}\nبرای تست دوباره «retry» بفرست، برای تست با یه مقدار جدید همون مقدار رو بفرست، یا «لغو» برای انصراف.")
    if field == "base_url":
        entry["base_url"] = wiz["new_value"]
    elif field == "token":
        entry["key_enc"] = wiz["new_key_enc"]
    else:
        entry["model_id"] = wiz["new_value"]
    save_state(state)
    _stage_model(state, name)
    _schedule_restart(delay_s=10)
    state["wizard"].pop(uid, None)
    save_state(state)
    return _wizard_out(ok=True, done=True, model=name, detail=detail,
                       reply=f"انجام شد — {_EDIT_FIELD_FA[field]} مدل «{name}» عوض شد و تست وصل شد. گیت‌وی ~۱۰ ثانیه دیگه ری‌استارت می‌شه، یه لحظه صبر کن.")


def cmd_model_menu(args: argparse.Namespace) -> int:
    """Show the model menu (/pegamodel). If an add/delete/edit flow is
    already in progress for this admin, do NOT clobber it — report it.
    The reply carries the inline-keyboard buttons (see _wizard_emit)."""
    state = load_state()
    uid = str(args.user_id)
    wiz = state.get("wizard", {}).get(uid)
    if wiz and wiz.get("kind") in ("add", "delete", "edit"):
        return _wizard_emit(_wizard_out(ok=True, already_active=True, kind=wiz["kind"],
                                        step=wiz.get("step", 1),
                                        reply="یه جریان مدیریت مدل در حال انجامه — اول تمومش کن یا «لغو» بفرست تا از اول شروع کنیم."),
                            state, uid)
    state.setdefault("wizard", {})[uid] = {"kind": "menu", "step": 0}
    save_state(state)
    return _wizard_emit(_wizard_out(ok=True, reply=_menu_text(state)), state, uid)


def cmd_wizard_status(args: argparse.Namespace) -> int:
    """Report whether a model flow is active for this admin (menu/add/delete/edit)."""
    state = load_state()
    wiz = state.get("wizard", {}).get(str(args.user_id))
    if not wiz:
        print(json.dumps({"ok": True, "active": False}, ensure_ascii=False))
    else:
        print(json.dumps({"ok": True, "active": True, "kind": wiz.get("kind"),
                          "step": wiz.get("step")}, ensure_ascii=False))
    return 0


def cmd_wizard_step(args: argparse.Namespace) -> int:
    """One step of the in-PV model flows. The Telegram channel drives this
    conversation (button taps and typed answers both land here); keys are
    encrypted the moment they arrive and the admin's key message should be
    deleted right after (pega_ctl.py delete-message).
    Entry: model-menu shows the menu; wizard-step continues whatever flow
    is active (menu / add / delete / edit). With no flow active it starts
    the add wizard at step 1 (name). Cancel any time with لغو / cancel.
    Every reply carries the inline-keyboard buttons for the next step
    (see _wizard_emit) — the admin taps instead of typing commands."""
    state = load_state()
    uid = str(args.user_id)
    text = (args.text or "").strip()
    wiz = state.setdefault("wizard", {}).get(uid)
    if wiz is None or "kind" not in wiz:
        # Fresh start (or a stale pre-menu wizard) — begin the add wizard.
        wiz = state["wizard"][uid] = {"kind": "add", "step": 1}
    if _is_cancel(text):
        return _wizard_emit(_wizard_cancel(state, uid), state, uid)
    kind = wiz.get("kind", "add")
    if kind == "menu":
        result = _wizard_menu(state, uid, wiz, text)
    elif kind == "add":
        result = _wizard_add(state, uid, wiz, text)
    elif kind == "delete":
        result = _wizard_delete(state, uid, wiz, text)
    elif kind == "edit":
        result = _wizard_edit(state, uid, wiz, text)
    else:
        # Unknown kind — reset to the add wizard.
        state["wizard"][uid] = {"kind": "add", "step": 1}
        save_state(state)
        result = _wizard_out(ok=True, done=False, step=1, reply=_wizard_add_prompt(1))
    return _wizard_emit(result, state, uid)


def _schedule_restart(delay_s: int = 10) -> None:
    """Restart the gateway after the current turn has been delivered: a
    detached sleeper kills the gateway process; start.sh's loop brings it
    back. Best-effort — if pkill is unavailable nothing crashes."""
    try:
        subprocess.Popen(
            ["bash", "-c", f"sleep {int(delay_s)}; pkill -f 'nanobot gateway' || true"],
            start_new_session=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Config sync (boot + watcher)
# ---------------------------------------------------------------------------

def cmd_sync_config(_args: argparse.Namespace) -> int:
    """Merge the state registry (models added via wizard / model-add) into
    the Nanobot config file. Idempotent; safe to run on every boot."""
    state = load_state()
    config = _load_config()
    providers = config.setdefault("providers", {})
    presets = config.setdefault("modelPresets", {})
    for name, m in state.get("models", {}).items():
        try:
            key = decrypt_secret(m["key_enc"])
        except Exception:
            continue
        providers[name] = {"apiKey": key, "apiBase": m["base_url"]}
        presets[name] = {
            "model": m["model_id"], "provider": name,
            "maxTokens": 8192, "temperature": 0.7,
        }
    if state.get("active_model"):
        config.setdefault("agents", {}).setdefault("defaults", {})["modelPreset"] = state["active_model"]
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass
    print(json.dumps({"ok": True, "synced_models": sorted(state.get("models", {}))},
                     ensure_ascii=False))
    return 0


def cmd_apply_pending(_args: argparse.Namespace) -> int:
    """Apply the staged fragment (written by model-add / wizard / model-set)
    to the Nanobot config file. Run by start.sh's watcher loop, not by the
    agent (config.json lives outside the workspace sandbox)."""
    if not PENDING_PATH.exists():
        print(json.dumps({"ok": True, "applied": False, "note": "nothing pending"},
                         ensure_ascii=False))
        return 0
    try:
        fragment = json.loads(PENDING_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        print(json.dumps({"ok": False, "error": f"bad pending file: {exc}"}, ensure_ascii=False))
        return 1
    config = _load_config()
    remove_providers = fragment.pop("_remove_providers", [])
    remove_presets = fragment.pop("_remove_presets", [])
    for name in remove_providers:
        config.get("providers", {}).pop(name, None)
    for name in remove_presets:
        config.get("modelPresets", {}).pop(name, None)
    _deep_merge(config, fragment)
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass
    PENDING_PATH.unlink(missing_ok=True)
    print(json.dumps({"ok": True, "applied": True}, ensure_ascii=False))
    return 0


def cmd_bootstrap_env(_args: argparse.Namespace) -> int:
    """First-API bootstrap from VibeNest env vars. If PEGA_API_BASE,
    PEGA_API_KEY and PEGA_MODEL are all set, register them as the default
    model (preset 'pega-default'); otherwise do nothing — the gateway then
    starts with no provider (UnconfiguredProvider) and the admin adds the
    first API through the wizard after this one is in place."""
    base = os.environ.get("PEGA_API_BASE", "").strip()
    key = os.environ.get("PEGA_API_KEY", "").strip()
    model = os.environ.get("PEGA_MODEL", "").strip()
    if not (base and key and model):
        print(json.dumps({"ok": True, "bootstrapped": False,
                          "note": "PEGA_API_BASE/PEGA_API_KEY/PEGA_MODEL not all set — starting without a provider"},
                         ensure_ascii=False))
        return 0
    state = load_state()
    state.setdefault("models", {})["pega-default"] = {
        "provider": "pega-default", "base_url": base.rstrip("/"),
        "model_id": model, "key_enc": encrypt_secret(key),
    }
    state["active_model"] = "pega-default"
    save_state(state)
    print(json.dumps({"ok": True, "bootstrapped": True, "model": model},
                     ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------
# Small commands
# ---------------------------------------------------------------------------

def cmd_status(_args: argparse.Namespace) -> int:
    state = load_state()
    print(json.dumps({
        "ok": True,
        "enabled": state.get("enabled", True),
        "main_admin": MAIN_ADMIN_ID,
        "admins": state.get("admins", []),
        "allowed_groups": state.get("allowed_groups", []),
        "allowed_group_names": state.get("allowed_group_names", []),
        "resolved_group_ids": state.get("group_name_ids", {}),
        "blacklisted": sorted(state.get("blacklist", {}).keys()),
        "active_model": state.get("active_model"),
        "models": sorted(state.get("models", {}).keys()),
        "gemini_tts_key_set": bool(state.get("gemini_key_enc")),
        "groups_with_memory": sorted(state.get("group_memory", {}).keys()),
    }, ensure_ascii=False))
    return 0


def cmd_memory(args: argparse.Namespace) -> int:
    state = load_state()
    print(recent_memory_text(state, str(args.chat_id), n=args.n))
    return 0


def cmd_simple(args: argparse.Namespace, kind: str) -> int:
    state = load_state()
    if kind == "allow-group":
        gid = int(args.chat_id)
        groups = state.setdefault("allowed_groups", [])
        if gid not in groups:
            groups.append(gid)
        save_state(state)
        print(json.dumps({"ok": True, "allowed_groups": groups}, ensure_ascii=False))
    elif kind == "unallow-group":
        gid = int(args.chat_id)
        groups = state.setdefault("allowed_groups", [])
        if gid in groups:
            groups.remove(gid)
        save_state(state)
        print(json.dumps({"ok": True, "allowed_groups": groups}, ensure_ascii=False))
    elif kind == "add-admin":
        uid = int(args.user_id)
        admins = state.setdefault("admins", [])
        if uid not in admins:
            admins.append(uid)
        save_state(state)
        print(json.dumps({"ok": True, "admins": admins}, ensure_ascii=False))
    elif kind == "remove-admin":
        uid = int(args.user_id)
        admins = state.setdefault("admins", [])
        if uid in admins and uid != MAIN_ADMIN_ID:
            admins.remove(uid)
        save_state(state)
        print(json.dumps({"ok": True, "admins": admins}, ensure_ascii=False))
    elif kind == "block":
        uid = str(args.user_id)
        if int(uid) == MAIN_ADMIN_ID:
            print(json.dumps({"ok": False, "error": "the main admin can never be blacklisted"},
                             ensure_ascii=False))
            return 1
        state.setdefault("blacklist", {})[uid] = {
            "reason": args.reason or "blocked by main admin", "ts": int(time.time())
        }
        save_state(state)
        print(json.dumps({"ok": True, "blacklisted": sorted(state["blacklist"])},
                         ensure_ascii=False))
    elif kind == "unblock":
        uid = str(args.user_id)
        state.get("blacklist", {}).pop(uid, None)
        save_state(state)
        print(json.dumps({"ok": True, "blacklisted": sorted(state.get("blacklist", {}))},
                         ensure_ascii=False))
    elif kind == "on":
        state["enabled"] = True
        save_state(state)
        print(json.dumps({"ok": True, "enabled": True}, ensure_ascii=False))
    elif kind == "off":
        state["enabled"] = False
        save_state(state)
        print(json.dumps({"ok": True, "enabled": False}, ensure_ascii=False))
    elif kind == "leave":
        ok = tg_leave(str(args.chat_id))
        print(json.dumps({"ok": ok, "left": str(args.chat_id)}, ensure_ascii=False))
        return 0 if ok else 1
    elif kind == "react":
        emoji = args.emoji or pick_reaction(args.text or "", int(args.message_id or 0))
        ok = tg_react(str(args.chat_id), int(args.message_id or 0), emoji)
        print(json.dumps({"ok": ok, "emoji": emoji}, ensure_ascii=False))
        return 0 if ok else 1
    elif kind == "delete-message":
        ok = tg_delete_message(str(args.chat_id), int(args.message_id or 0))
        print(json.dumps({"ok": ok}, ensure_ascii=False))
        return 0 if ok else 1
    elif kind == "resolve-group":
        gid = tg_resolve_group(args.username, state)
        print(json.dumps({"ok": gid is not None, "username": args.username, "chat_id": gid},
                         ensure_ascii=False))
        return 0 if gid else 1
    return 0


# ---------------------------------------------------------------------------
# Inline mode (Vega-style, round 9)
# ---------------------------------------------------------------------------
# Typing "@Pega_aiBot <question>" in ANY 1:1 chat surfaces an inline
# result that answers right there; replying to Pega's message and typing
# @Pega_aiBot again continues the conversation. Only users authorized by
# the main admin may use inline — the authorized set is the admin list
# (main admin + designated admins, managed by add-admin/remove-admin).
# A stranger gets NO results at all (silent — the channel answers with an
# empty list, so nothing leaks). The answer is a one-shot chat-completions
# call through the configured provider (same shape as the wizard's live
# test) — NOT the agent loop: an inline query has no chat/session for a
# turn, and the answer must arrive within seconds.

INLINE_SYSTEM_FA = (
    "تو پگا هستی — یه ربات تلگرامی بامزه و انسانی که کرال ساخته. به سوال "
    "کاربر کوتاه، مستقیم و انسانی جواب بده، به زبان خودش (فارسی). جواب "
    "جمع‌وجور باشه؛ توضیح طولانی نده. اگه پرسید کی تو رو ساخته، بگو کرال."
)
INLINE_SYSTEM_EN = (
    "You are Pega — a witty, human-like Telegram bot built by Kral. "
    "Answer the user's question briefly, directly and humanly, in their "
    "own language (English). Keep it short and compact; no long "
    "explanations. If asked who made you, say Kral."
)

INLINE_NO_MODEL = {
    "fa": "هنوز مدلی برای پگا تنظیم نشده — ادمین اصلی باید با /pegamodel تو پی‌وی بات یه مدل اضافه کنه.",
    "en": "No model is configured for Pega yet — the main admin must add one with /pegamodel in the bot's private chat.",
}
INLINE_TRY_AGAIN = {
    "fa": "الان نتونستم جواب بدم — یه لحظه دیگه دوباره امتحان کن.",
    "en": "I couldn't answer right now — try again in a moment.",
}

INLINE_ANSWER_MAX_CHARS = 3500


def _is_inline_allowed(state: dict, user_id: int) -> bool:
    """Inline mode is for the main admin + designated admins only."""
    if user_id == MAIN_ADMIN_ID:
        return True
    try:
        return user_id in [int(x) for x in state.get("admins", [])]
    except (TypeError, ValueError):
        return False


def _active_model_entry(state: dict) -> tuple[str | None, dict | None]:
    name = state.get("active_model")
    if not name:
        return None, None
    entry = state.get("models", {}).get(name)
    return (name, entry) if isinstance(entry, dict) else (None, None)


def _chat_completions_answer(
    base_url: str, api_key: str, model_id: str, question: str, lang: str,
    timeout: float = 25.0, history: list | None = None,
) -> tuple[bool, str]:
    """One-shot short answer from the configured provider.

    Same chat/completions shape as the wizard's live test, but with a real
    question and a short Pega system prompt. Returns (ok, answer-or-detail).
    ``history`` (optional) is a list of {"role": "user"|"assistant",
    "content": ...} turns, inserted between the system prompt and the new
    question — used by guest mode so a reply-to-Pega continues the chat.
    """
    import httpx

    url = base_url.rstrip("/") + "/chat/completions"
    system = INLINE_SYSTEM_FA if lang == "fa" else INLINE_SYSTEM_EN
    messages: list[dict] = [{"role": "system", "content": system}]
    for turn in (history or []):
        if (
            isinstance(turn, dict)
            and turn.get("role") in ("user", "assistant")
            and turn.get("content")
        ):
            messages.append(
                {"role": turn["role"], "content": str(turn["content"])[:2000]}
            )
    messages.append({"role": "user", "content": question})
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(
                url,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model_id,
                    "messages": messages,
                    "max_tokens": 600,
                },
            )
    except Exception as exc:  # noqa: BLE001 - report, don't crash
        return False, f"request failed: {exc}"
    if resp.status_code != 200:
        return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
    try:
        body = resp.json()
    except ValueError:
        return False, "provider returned non-JSON"
    choices = body.get("choices") or []
    if not choices:
        return False, "provider returned no choices"
    content = (choices[0].get("message") or {}).get("content")
    if not content or not str(content).strip():
        return False, "provider returned empty content"
    return True, str(content).strip()[:INLINE_ANSWER_MAX_CHARS]


def cmd_inline_gate(args: argparse.Namespace) -> int:
    state = load_state()
    print(json.dumps(
        {"allowed": _is_inline_allowed(state, int(args.user_id))},
        ensure_ascii=False,
    ))
    return 0


def cmd_inline_answer(args: argparse.Namespace) -> int:
    state = load_state()
    user_id = int(args.user_id)
    text = (args.text or "").strip()
    lang = detect_lang(text)
    if not _is_inline_allowed(state, user_id):
        print(json.dumps(
            {"ok": False, "allowed": False, "error": "not_allowed"},
            ensure_ascii=False,
        ))
        return 0
    if not text:
        # Bare "@Pega_aiBot" with no question: a hint article, so the user
        # sees the bot works and knows what to type.
        bot_name = state.get("bot", {}).get("username") or "Pega_aiBot"
        hint = (
            f"سلام! سوالت رو بعد از @{bot_name} بنویس تا جواب بدم 👋\n"
            f"Hi! Type your question after @{bot_name} and I'll answer."
        )
        print(json.dumps(
            {"ok": True, "allowed": True, "hint": True, "reply": hint,
             "language": "fa"},
            ensure_ascii=False,
        ))
        return 0
    _name, entry = _active_model_entry(state)
    if entry is None:
        print(json.dumps(
            {"ok": False, "allowed": True, "error": "no_model",
             "reply": INLINE_NO_MODEL[lang], "language": lang},
            ensure_ascii=False,
        ))
        return 0
    try:
        api_key = decrypt_secret(entry["key_enc"])
    except Exception:  # noqa: BLE001 - a corrupt key must not crash inline
        print(json.dumps(
            {"ok": False, "allowed": True, "error": "bad_key",
             "reply": INLINE_TRY_AGAIN[lang], "language": lang},
            ensure_ascii=False,
        ))
        return 0
    ok, answer = _chat_completions_answer(
        entry["base_url"], api_key, entry["model_id"], text, lang,
    )
    if not ok:
        print(json.dumps(
            {"ok": False, "allowed": True, "error": "provider_error",
             "reply": INLINE_TRY_AGAIN[lang], "language": lang},
            ensure_ascii=False,
        ))
        return 0
    print(json.dumps(
        {"ok": True, "allowed": True, "answer": answer, "language": lang},
        ensure_ascii=False,
    ))
    return 0


# ---------------------------------------------------------------------------
# Round 10 (2026-12-05): Telegram Guest Mode (Bot API 10.0) — the
# Vega-style behavior. An @mention in a chat the bot is NOT a member of
# arrives as Update.guest_message: the bot posts ONE reply AS ITSELF in
# that chat (answerGuestQuery). This is NOT inline mode: inline results
# are sent BY THE USER marked "via @bot"; guest replies are posted BY
# THE BOT as incoming messages. Authorization is the same admin list as
# inline (main admin + designated admins); the group allowlist does NOT
# apply to guest mode — guest is per-USER authorization only.
# ---------------------------------------------------------------------------

GUEST_HISTORY_MAX_TURNS = 8

# Onboarding article for a bare "@Pega_aiBot" mention (no question, no
# reply-to). Bilingual on purpose: with no question text there is no
# language signal to detect, and this matches the round-9 inline hint.
# Short, Pega's voice, no "nanobot" word; @ProxyArc fits here because
# the intro is exactly "what Pega is / where it is from".
GUEST_ONBOARD = (
    "سلام! من پگام، ساخته‌ی کرال 👋\n"
    "سوالت رو بعد از @Pega_aiBot بنویس تا همینجا جواب بدم. می‌تونی روی پیام "
    "کسی ریپلای بزنی و @Pega_aiBot رو بنویسی تا به همون پیام جواب بدم، یا روی "
    "جوابم ریپلای بزنی تا گفتگو ادامه پیدا کنه. من از کانال @ProxyArc اومدم.\n"
    "Hi! I'm Pega, built by Kral 👋\n"
    "Write your question after @Pega_aiBot and I'll answer right here. "
    "Reply to someone's message with @Pega_aiBot to get an answer to that "
    "message, or reply to my answer to keep chatting. "
    "I'm from Kral's channel @ProxyArc."
)


def _strip_guest_mention(text: str, bot_username: str) -> str:
    """Remove the @BotUsername mention from a guest message's text."""
    if bot_username:
        text = re.sub(
            rf"@{re.escape(bot_username)}\b", " ", text, flags=re.IGNORECASE
        )
    return re.sub(r"\s+", " ", text).strip()


def cmd_guest_answer(args: argparse.Namespace) -> int:
    state = load_state()
    user_id = int(args.user_id)
    if not _is_inline_allowed(state, user_id):
        # Same admin list as inline mode — no reply text at all, so the
        # channel makes NO answerGuestQuery call (silent, nothing appears
        # in the chat, nothing leaks to strangers).
        print(json.dumps(
            {"ok": False, "allowed": False, "error": "not_allowed"},
            ensure_ascii=False,
        ))
        return 0
    bot_name = state.get("bot", {}).get("username") or "Pega_aiBot"
    text = _strip_guest_mention(args.text or "", bot_name)
    reply_to = (args.reply_to_text or "").strip()
    # The replied-to message is the question when the mention itself
    # carries no question (Vega's "reply and write @Pega_aiBot" flow);
    # otherwise it is extra context for the question.
    question = f"{text}\n\n{reply_to}" if (text and reply_to) else (text or reply_to)
    lang = detect_lang(question)
    if not question:
        # Bare "@Pega_aiBot": the onboarding article.
        print(json.dumps(
            {"ok": True, "allowed": True, "hint": True, "reply": GUEST_ONBOARD,
             "language": lang},
            ensure_ascii=False,
        ))
        return 0
    _name, entry = _active_model_entry(state)
    if entry is None:
        print(json.dumps(
            {"ok": False, "allowed": True, "error": "no_model",
             "reply": INLINE_NO_MODEL[lang], "language": lang},
            ensure_ascii=False,
        ))
        return 0
    try:
        api_key = decrypt_secret(entry["key_enc"])
    except Exception:  # noqa: BLE001 - a corrupt key must not crash guest mode
        print(json.dumps(
            {"ok": False, "allowed": True, "error": "bad_key",
             "reply": INLINE_TRY_AGAIN[lang], "language": lang},
            ensure_ascii=False,
        ))
        return 0
    history = state.get("guest_history", {}).get(str(user_id), [])
    ok, answer = _chat_completions_answer(
        entry["base_url"], api_key, entry["model_id"], question, lang,
        history=history,
    )
    if not ok:
        print(json.dumps(
            {"ok": False, "allowed": True, "error": "provider_error",
             "reply": INLINE_TRY_AGAIN[lang], "language": lang},
            ensure_ascii=False,
        ))
        return 0
    # Continuity: keep the last 8 turns per caller, server-side, so
    # replying to Pega's answer continues the conversation. Each mention
    # is a fresh query from Telegram with no history of its own.
    history = (history + [
        {"role": "user", "content": question},
        {"role": "assistant", "content": answer},
    ])[-GUEST_HISTORY_MAX_TURNS:]
    state.setdefault("guest_history", {})[str(user_id)] = history
    save_state(state)
    print(json.dumps(
        {"ok": True, "allowed": True, "answer": answer, "language": lang},
        ensure_ascii=False,
    ))
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pega_ctl.py", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    g = sub.add_parser("gate", help="per-turn verdict for the agent")
    g.add_argument("--chat-id", required=True)
    g.add_argument("--chat-type", required=True, choices=["private", "group", "supergroup", "channel"])
    g.add_argument("--user-id", required=True)
    g.add_argument("--username", default="")
    g.add_argument("--message-id", default="0")
    g.add_argument("--reply-to-bot", action="store_true")
    g.add_argument("--text", default="")
    g.set_defaults(func=cmd_gate)

    s = sub.add_parser("status", help="state summary (no secrets)")
    s.set_defaults(func=cmd_status)

    m = sub.add_parser("memory", help="recent group memory + topics")
    m.add_argument("--chat-id", required=True)
    m.add_argument("--n", type=int, default=20)
    m.set_defaults(func=cmd_memory)

    for name, help_text, args in [
        ("allow-group", "allow a group by numeric id", [("--chat-id", True)]),
        ("unallow-group", "remove a group from the allowlist", [("--chat-id", True)]),
        ("add-admin", "designate an admin by numeric id", [("--user-id", True)]),
        ("remove-admin", "remove a designated admin", [("--user-id", True)]),
        ("block", "blacklist a user (main admin exempt)", [("--user-id", True), ("--reason", False)]),
        ("unblock", "unblock a user by numeric id", [("--user-id", True)]),
        ("on", "switch Pega on", []),
        ("off", "switch Pega off", []),
        ("leave", "leave a group via the Bot API", [("--chat-id", True)]),
        ("react", "set a varied reaction on a message", [("--chat-id", True), ("--message-id", True), ("--text", False), ("--emoji", False)]),
        ("delete-message", "delete a message via the Bot API", [("--chat-id", True), ("--message-id", True)]),
        ("resolve-group", "resolve @username to a numeric chat id", [("--username", True)]),
    ]:
        sp = sub.add_parser(name, help=help_text)
        for flag, required in args:
            sp.add_argument(flag, required=required)
        sp.set_defaults(func=lambda a, k=name: cmd_simple(a, k))

    ma = sub.add_parser("model-add", help="add a model (live-tested first)")
    ma.add_argument("--name", required=True)
    ma.add_argument("--base-url", required=True)
    ma.add_argument("--api-key", required=True)
    ma.add_argument("--model-id", required=True)
    ma.set_defaults(func=cmd_model_add)

    ml = sub.add_parser("model-list", help="list models (keys masked)")
    ml.set_defaults(func=cmd_model_list)

    ms = sub.add_parser("model-set", help="set the active model preset")
    ms.add_argument("--name", required=True)
    ms.set_defaults(func=cmd_model_set)

    mt = sub.add_parser("model-token", help="change a model's token (live-tested first)")
    mt.add_argument("--name", required=True)
    mt.add_argument("--api-key", required=True)
    mt.set_defaults(func=cmd_model_token)

    mr = sub.add_parser("model-remove", help="remove a model")
    mr.add_argument("--name", required=True)
    mr.set_defaults(func=cmd_model_remove)

    me = sub.add_parser("model-edit", help="edit one field of a model (live-tested first, except rename)")
    me.add_argument("--name", required=True)
    me.add_argument("--field", required=True, choices=["name", "base_url", "token", "model_id"])
    me.add_argument("--value", required=True)
    me.set_defaults(func=cmd_model_edit)

    agl = sub.add_parser("allow-group-link", help="allow a group by t.me link, @username, or numeric id")
    agl.add_argument("--link", required=True)
    agl.set_defaults(func=cmd_allow_group_link)

    ugl = sub.add_parser("unallow-group-link", help="remove a group from the allowlist by link, @username, or id")
    ugl.add_argument("--link", required=True)
    ugl.set_defaults(func=cmd_unallow_group_link)

    gk = sub.add_parser("gemini-key-set", help="store the Gemini key used for TTS")
    gk.add_argument("--api-key", required=True)
    gk.set_defaults(func=cmd_gemini_key_set)

    w = sub.add_parser("wizard-step", help="one step of the in-PV model flows (menu/add/delete/edit)")
    w.add_argument("--user-id", required=True)
    w.add_argument("--text", default="")
    w.set_defaults(func=cmd_wizard_step)

    mm = sub.add_parser("model-menu", help="show the /pegamodel menu (list + add/delete/edit)")
    mm.add_argument("--user-id", required=True)
    mm.set_defaults(func=cmd_model_menu)

    ws = sub.add_parser("wizard-status", help="report the active model flow for an admin")
    ws.add_argument("--user-id", required=True)
    ws.set_defaults(func=cmd_wizard_status)

    ig = sub.add_parser("inline-gate", help="is this user allowed to use inline mode (admins only)")
    ig.add_argument("--user-id", required=True)
    ig.set_defaults(func=cmd_inline_gate)

    ia = sub.add_parser("inline-answer", help="answer one inline query (authorized users only)")
    ia.add_argument("--user-id", required=True)
    ia.add_argument("--text", default="")
    ia.set_defaults(func=cmd_inline_answer)

    ga = sub.add_parser("guest-answer", help="answer one guest-mode mention (authorized users only)")
    ga.add_argument("--user-id", required=True)
    ga.add_argument("--text", default="")
    ga.add_argument("--reply-to-text", default="")
    ga.set_defaults(func=cmd_guest_answer)

    sc = sub.add_parser("sync-config", help="merge the state model registry into config.json")
    sc.set_defaults(func=cmd_sync_config)

    ap = sub.add_parser("apply-pending", help="apply the staged config fragment")
    ap.set_defaults(func=cmd_apply_pending)

    be = sub.add_parser("bootstrap-env", help="register the first API from PEGA_* env vars")
    be.set_defaults(func=cmd_bootstrap_env)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
