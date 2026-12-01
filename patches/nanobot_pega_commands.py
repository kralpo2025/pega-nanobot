"""Pega's own slash commands for Nanobot.

Installed into the nanobot package by ``patches/patch_nanobot_0.4.2.py`` and
registered in ``nanobot/command/builtin.py::register_core_commands`` as
``/pegamodel`` (exact + prefix).

Why this exists: Nanobot's command router dispatches slash commands WITHOUT
calling the LLM, so ``/pegamodel`` works even before any AI provider exists —
that is the only in-chat path for the FIRST model (see GAP-1 in the README).
The Telegram channel only forwards commands listed in its own regex, so the
patch also adds ``pegamodel`` there; without both halves the command is
silently dropped by the channel.

Round 3 (2026-12-01): the model menu is REAL TELEGRAM BUTTONS, not typed
slash commands. ``/pegamodel`` shows an inline keyboard (اضافه / لیست /
ویرایش / حذف / لغو); taps and the wizard's typed answers are routed by the
patched Telegram channel straight to ``tools/pega_ctl.py wizard-step``
(the channel handles them — the agent loop never sees them, so the wizard
works even with NO model configured). This handler only owns the
``/pegamodel`` entry point itself:

* no args → the menu, with buttons;
* a bare verb (``/pegamodel add``, ``/pegamodel اضافه``, ...) → the wizard,
  which asks step by step (name → base URL → token → model name → live
  test). The old code answered "فرمت درست نیست" here and the wizard never
  started — that is the bug this round fixes, at the root: partial commands
  now START the wizard instead of erroring;
* a complete one-shot command (``/pegamodel add <name> <base_url> <token>
  <model_id>`` etc.) still works, for compatibility.

All state and secrets live in ``tools/pega_ctl.py``; this module only shells
out to it (``sys.executable`` — the venv python running the gateway) and
formats the JSON it returns. It never sees a key except as a command argument
it immediately hands to ``pega_ctl`` (which encrypts it); after any step that
carried a token, the admin's command message is deleted via the Bot API.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any

from nanobot.bus.events import OutboundMessage
from nanobot.command.router import CommandContext

_USAGE = (
    "مدل‌های پگا — با دکمه‌ها مدیریت کن:\n"
    "/pegamodel — نمایش منو با دکمه‌ها (اضافه / لیست / ویرایش / حذف / لغو)\n"
    "روی «اضافه» بزن، بعد قدم‌به‌قدم اسم، آدرس پایه، توکن و اسم مدل رو بفرست؛ "
    "آخرش خودش تست می‌کنه و وصل می‌شه.\n"
    "«ویرایش» و «حذف» هم با دکمه‌ها کار می‌کنن."
)

# Same menu buttons as tools/pega_ctl.py MENU_BUTTONS — kept in sync by hand
# (the handler only needs them for one-shot replies; the wizard itself
# returns its buttons in its JSON).
MENU_BUTTONS = [["اضافه", "لیست"], ["ویرایش", "حذف"], ["لغو"]]

# One-shot verbs that still work with complete arguments.
_ONESHOT_FIELDS = ("name", "base_url", "token", "model_id")


def _pega_ctl_path() -> Path | None:
    workspace = os.environ.get("PEGA_WORKSPACE", "")
    if not workspace:
        return None
    path = Path(workspace) / "tools" / "pega_ctl.py"
    return path if path.exists() else None


async def _run_pega_ctl(argv: list[str], timeout: float = 90.0) -> dict[str, Any]:
    """Run one pega_ctl.py subcommand; return its parsed JSON output."""
    ctl = _pega_ctl_path()
    if ctl is None:
        return {"ok": False, "error": "PEGA_WORKSPACE is not set or pega_ctl.py is missing"}
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(ctl), *argv,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        return {"ok": False, "error": "pega_ctl timed out"}
    except Exception as exc:  # noqa: BLE001 - report, don't crash the turn
        return {"ok": False, "error": f"pega_ctl failed to run: {exc}"}
    try:
        data = json.loads(out.decode("utf-8"))
        if isinstance(data, dict):
            return data
    except (ValueError, UnicodeDecodeError):
        pass
    detail = (err.decode("utf-8", "replace") or out.decode("utf-8", "replace"))[:300]
    return {"ok": False, "error": f"pega_ctl returned non-JSON output: {detail}"}


async def _gate(chat_id: str, user_id: str, username: str, message_id: int,
                text: str) -> dict[str, Any] | None:
    """Ask pega_ctl for the per-turn verdict (PV admin gate). None = unavailable."""
    result = await _run_pega_ctl([
        "gate", "--chat-id", chat_id, "--chat-type", "private",
        "--user-id", user_id, "--username", username or "",
        "--message-id", str(message_id), "--text", text,
    ], timeout=15.0)
    if "action" not in result:
        return None
    return result


def _out(ctx: CommandContext, content: str,
         buttons: list[list[str]] | None = None) -> OutboundMessage:
    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content=content,
        buttons=buttons or [],
        metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
    )


async def _show_menu(ctx: CommandContext, user_id: str) -> OutboundMessage:
    """Run model-menu and return its reply, with the menu buttons."""
    result = await _run_pega_ctl(["model-menu", "--user-id", user_id])
    if "reply" not in result:
        return _out(ctx, "منو در دسترس نیست.")
    return _out(ctx, result["reply"], buttons=result.get("buttons") or MENU_BUTTONS)


async def _wizard_reply(ctx: CommandContext, user_id: str, chat_id: str,
                        message_id: int, text: str) -> OutboundMessage:
    """Drive one wizard step for the admin and return its reply (with its
    buttons). This is the fix for the round-3 bug: a bare or partial
    ``/pegamodel add`` (or a Persian word like «اضافه») STARTS the wizard
    instead of answering "فرمت درست نیست".

    A fresh wizard-step call with no flow active would swallow ``text`` as
    the new model's name, so a menu flow is opened first when none is
    active. The live-test protocol is followed (a ``run_test`` result means
    call wizard-step again with empty text and use that outcome).
    """
    status = await _run_pega_ctl(["wizard-status", "--user-id", user_id], timeout=15.0)
    if not (status or {}).get("active"):
        await _run_pega_ctl(["model-menu", "--user-id", user_id], timeout=15.0)
    result = await _run_pega_ctl(
        ["wizard-step", "--user-id", user_id, "--text", text], timeout=90.0)
    if "reply" not in result:
        return _out(ctx, "مدیریت مدل الان در دسترس نیست — یه لحظه دیگه دوباره امتحان کن.")
    if result.get("delete_key_message") and message_id:
        await _run_pega_ctl([
            "delete-message", "--chat-id", chat_id, "--message-id", str(message_id),
        ], timeout=15.0)
    if result.get("run_test"):
        again = await _run_pega_ctl(
            ["wizard-step", "--user-id", user_id, "--text", ""], timeout=90.0)
        if again is not None and "reply" in again:
            result = again
    return _out(ctx, result["reply"], buttons=result.get("buttons"))


async def cmd_pegamodel(ctx: CommandContext) -> OutboundMessage:
    """Handle /pegamodel in private chat. Runs without any LLM, so it works
    before the first model exists. Admin-only (gated by pega_ctl)."""
    meta = dict(ctx.msg.metadata or {})
    chat_id = str(ctx.msg.chat_id)
    message_id = int(meta.get("message_id") or 0)
    # Defense in depth: the Telegram channel already drops group commands,
    # but never run model management outside private chat.
    if meta.get("is_group"):
        return _out(ctx, "")

    sender = str(ctx.msg.sender_id or "")
    user_id = str(meta.get("user_id") or sender.split("|", 1)[0])
    username = str(meta.get("username") or (sender.split("|", 1)[1] if "|" in sender else ""))

    raw_args = (ctx.args or "").strip()
    full_text = f"/pegamodel {raw_args}".strip()

    verdict = await _gate(chat_id, user_id, username, message_id, full_text)
    if verdict is None:
        return _out(ctx, "مدیریت مدل الان در دسترس نیست — کنترل پگا اجرا نشد. یه لحظه دیگه دوباره امتحان کن.")
    if verdict.get("action") != "allow":
        reply = verdict.get("reply") if verdict.get("action") in (
            "deny_unauthorized", "deny_blacklisted") else ""
        return _out(ctx, reply or "")

    try:
        parts = shlex.split(raw_args)
    except ValueError:
        parts = raw_args.split()
    if not parts:
        return await _show_menu(ctx, user_id)

    verb = parts[0].lower()

    async def _delete_command_message() -> None:
        if message_id:
            await _run_pega_ctl([
                "delete-message", "--chat-id", chat_id, "--message-id", str(message_id),
            ], timeout=15.0)

    # Complete one-shot forms (kept for compatibility). Anything partial
    # falls through to the wizard below — never "فرمت درست نیست".
    if verb == "list":
        return await _show_menu(ctx, user_id)

    if verb == "add" and len(parts) == 5:
        _, name, base_url, token, model_id = parts
        result = await _run_pega_ctl([
            "model-add", "--name", name, "--base-url", base_url,
            "--api-key", token, "--model-id", model_id,
        ])
        # The command message itself carries the token — delete it either way.
        await _delete_command_message()
        if not result.get("ok"):
            return _out(ctx, f"اضافه نشد: {result.get('error', 'unknown')}")
        return _out(ctx, f"وصل شد — مدل «{model_id}» با اسم «{name}» ذخیره شد. "
                         f"گیت‌وی ~۱۰ ثانیه دیگه ری‌استارت می‌شه، یه لحظه صبر کن.",
                    buttons=MENU_BUTTONS)

    if verb == "set" and len(parts) == 2:
        result = await _run_pega_ctl(["model-set", "--name", parts[1]])
        if not result.get("ok"):
            return _out(ctx, f"فعال نشد: {result.get('error', 'unknown')}")
        return _out(ctx, f"مدل «{parts[1]}» فعال شد. گیت‌وی ~۱۰ ثانیه دیگه ری‌استارت می‌شه، یه لحظه صبر کن.",
                    buttons=MENU_BUTTONS)

    if verb == "token" and len(parts) == 3:
        _, name, new_token = parts
        result = await _run_pega_ctl(["model-token", "--name", name, "--api-key", new_token])
        await _delete_command_message()
        if not result.get("ok"):
            return _out(ctx, f"توکن عوض نشد: {result.get('error', 'unknown')}")
        return _out(ctx, f"توکن مدل «{name}» عوض شد و تست وصل شد. "
                         f"گیت‌وی ~۱۰ ثانیه دیگه ری‌استارت می‌شه، یه لحظه صبر کن.",
                    buttons=MENU_BUTTONS)

    if verb == "remove" and len(parts) == 2:
        result = await _run_pega_ctl(["model-remove", "--name", parts[1]])
        if not result.get("ok"):
            return _out(ctx, f"حذف نشد: {result.get('error', 'unknown')}")
        msg = f"مدل «{parts[1]}» حذف شد."
        if result.get("was_active"):
            if result.get("fallback"):
                msg += f" مدل فعال بود؛ «{result['fallback']}» فعال شد."
            else:
                msg += " مدل فعال بود و مدل دیگه‌ای نموند؛ الان هیچ مدل فعالی نیست."
        return _out(ctx, msg + " گیت‌وی ~۱۰ ثانیه دیگه ری‌استارت می‌شه، یه لحظه صبر کن.",
                    buttons=MENU_BUTTONS)

    if verb == "edit" and len(parts) >= 4 and parts[2] in _ONESHOT_FIELDS:
        _, name, field, *value_parts = parts
        value = " ".join(value_parts)
        result = await _run_pega_ctl([
            "model-edit", "--name", name, "--field", field, "--value", value,
        ])
        if field == "token":
            await _delete_command_message()
        if not result.get("ok"):
            return _out(ctx, f"ویرایش نشد: {result.get('error', 'unknown')}")
        if field == "name":
            return _out(ctx, f"اسم مدل از «{name}» به «{result['renamed'][1]}» عوض شد. "
                             f"گیت‌وی ~۱۰ ثانیه دیگه ری‌استارت می‌شه، یه لحظه صبر کن.",
                        buttons=MENU_BUTTONS)
        return _out(ctx, f"انجام شد — {field} مدل «{name}» عوض شد و تست وصل شد. "
                         f"گیت‌وی ~۱۰ ثانیه دیگه ری‌استارت می‌شه، یه لحظه صبر کن.",
                    buttons=MENU_BUTTONS)

    if verb == "help":
        return _out(ctx, _USAGE, buttons=MENU_BUTTONS)

    # Bare / partial / Persian-word commands ("add", "اضافه", "حذف", ...)
    # start (or continue) the button wizard instead of erroring.
    return await _wizard_reply(ctx, user_id, chat_id, message_id, raw_args)
