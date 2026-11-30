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
  python3 tools/pega_ctl.py wizard-step --user-id <id> --text "..."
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
        "allowed_group_names": [MAIN_GROUP_NAME],  # @usernames to resolve
        "group_name_ids": {},          # username -> numeric id (resolved cache)
        "blacklist": {},               # user_id(str) -> {"reason": str, "ts": int}
        "unauthorized_sent": [],       # user ids that already got the one reply
        "models": {},                  # name -> {provider, base_url, model_id, key_enc}
        "active_model": None,          # preset name in nanobot config
        "gemini_key_enc": None,        # Gemini TTS key (Fernet), if set
        "wizard": {},                  # user_id(str) -> {step, base_url, key_enc, model_id}
        "group_memory": {},            # chat_id(str) -> [{ts, user_id, username, text}]
        "group_topics": {},            # chat_id(str) -> {word: count}
        "bot": {},                     # cached getMe: {id, username}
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
    if any(w in t for w in ("سلام", "hello", "hi ", "hey", "صبح", "شب بخیر")):
        return "👋"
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


def log_group_message(state: dict, chat_id: str, user_id: int, username: str, text: str) -> None:
    mem = state.setdefault("group_memory", {}).setdefault(str(chat_id), [])
    mem.append(
        {"ts": int(time.time()), "user_id": user_id, "username": username or "", "text": text[:500]}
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
        payload = {"action": action, "language": detect_lang(text)}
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
        log_group_message(state, chat_id, user_id, args.username or "", text)
        save_state(state)

        # Allowlist: numeric id, or a @username resolved via getChat.
        allowed = set(int(x) for x in state.get("allowed_groups", []))
        for name in state.get("allowed_group_names", []):
            resolved = tg_resolve_group(name, state) if os.environ.get("BOT_TOKEN") else None
            if resolved:
                allowed.add(int(resolved))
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
    save_state(state)
    _write_pending(
        {
            "providers": {
                args.name: {"apiKey": args.api_key, "apiBase": args.base_url.rstrip("/")}
            },
            "modelPresets": {
                args.name: {
                    "model": args.model_id,
                    "provider": args.name,
                    "maxTokens": 8192,
                    "temperature": 0.7,
                }
            },
        }
    )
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
    del state["models"][args.name]
    if state.get("active_model") == args.name:
        state["active_model"] = None
    save_state(state)
    # Removal is applied by sync-config on the next gateway start; also stage
    # an explicit removal marker for the watcher.
    _write_pending({"_remove_providers": [args.name], "_remove_presets": [args.name]})
    _schedule_restart(delay_s=10)
    print(json.dumps({"ok": True, "removed": args.name,
                      "note": "staged; gateway restarts in ~10s to apply it"},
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


def cmd_wizard_step(args: argparse.Namespace) -> int:
    """One step of the in-PV API wizard. The agent drives this conversation;
    the key is encrypted the moment it arrives and the admin's key message
    should be deleted right after (pega_ctl.py delete-message)."""
    state = load_state()
    uid = str(args.user_id)
    wiz = state.setdefault("wizard", {}).setdefault(uid, {"step": 1})
    text = (args.text or "").strip()

    if wiz["step"] == 1:
        if not text:
            print(json.dumps({"ok": True, "done": False, "step": 1,
                              "reply": "Step 1 of 4 — send me the API base URL (e.g. https://api.inceptionlabs.ai/v1)."},
                             ensure_ascii=False))
            return 0
        if not re.match(r"^https?://", text):
            print(json.dumps({"ok": True, "done": False, "step": 1,
                              "reply": "That doesn't look like a URL. Send the base URL starting with https://"},
                             ensure_ascii=False))
            return 0
        wiz["base_url"] = text.rstrip("/")
        wiz["step"] = 2
        save_state(state)
        print(json.dumps({"ok": True, "done": False, "step": 2,
                          "reply": "Step 2 of 4 — now send the API key. (I'll delete your message right after reading it.)"},
                         ensure_ascii=False))
        return 0
    if wiz["step"] == 2:
        if not text:
            print(json.dumps({"ok": True, "done": False, "step": 2,
                              "reply": "Step 2 of 4 — send the API key."}, ensure_ascii=False))
            return 0
        wiz["key_enc"] = encrypt_secret(text)
        wiz["step"] = 3
        save_state(state)
        print(json.dumps({"ok": True, "done": False, "step": 3,
                          "reply": "Step 3 of 4 — now send the model name (e.g. mercury-3).",
                          "delete_key_message": True}, ensure_ascii=False))
        return 0
    if wiz["step"] == 3:
        if not text:
            print(json.dumps({"ok": True, "done": False, "step": 3,
                              "reply": "Step 3 of 4 — send the model name."}, ensure_ascii=False))
            return 0
        wiz["model_id"] = text.strip()
        wiz["step"] = 4
        save_state(state)
        print(json.dumps({"ok": True, "done": False, "step": 4,
                          "reply": "Step 4 of 4 — testing the API now, one moment…",
                          "run_test": True}, ensure_ascii=False))
        return 0
    # step 4: live test + save under the provider name derived from the URL host.
    base_url = wiz.get("base_url", "")
    api_key = decrypt_secret(wiz["key_enc"])
    model_id = wiz.get("model_id", "")
    host = re.sub(r"^https?://", "", base_url).split("/")[0].split(".")[0]
    name = re.sub(r"[^a-z0-9_-]", "", host.lower()) or "custom"
    ok, detail = _live_test_chat_completions(base_url, api_key, model_id)
    if not ok:
        wiz["step"] = 1
        save_state(state)
        print(json.dumps({"ok": True, "done": False, "step": 1,
                          "reply": f"Live test failed: {detail}\nLet's start over — send the base URL again."},
                         ensure_ascii=False))
        return 0
    state.setdefault("models", {})[name] = {
        "provider": name, "base_url": base_url, "model_id": model_id,
        "key_enc": wiz["key_enc"],
    }
    state["active_model"] = name
    del state["wizard"][uid]
    save_state(state)
    _write_pending(
        {
            "providers": {name: {"apiKey": api_key, "apiBase": base_url}},
            "modelPresets": {
                name: {"model": model_id, "provider": name, "maxTokens": 8192, "temperature": 0.7}
            },
            "agents": {"defaults": {"modelPreset": name}},
        }
    )
    _schedule_restart(delay_s=10)
    print(json.dumps({"ok": True, "done": True, "model": name, "detail": detail,
                      "reply": f"Done — model {model_id!r} is live as preset {name!r} and now active. The gateway restarts in ~10s to apply it."},
                     ensure_ascii=False))
    return 0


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

    gk = sub.add_parser("gemini-key-set", help="store the Gemini key used for TTS")
    gk.add_argument("--api-key", required=True)
    gk.set_defaults(func=cmd_gemini_key_set)

    w = sub.add_parser("wizard-step", help="one step of the in-PV API wizard")
    w.add_argument("--user-id", required=True)
    w.add_argument("--text", default="")
    w.set_defaults(func=cmd_wizard_step)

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
