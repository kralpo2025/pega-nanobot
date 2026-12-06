#!/usr/bin/env python3
"""Apply Pega's patches to the installed nanobot-ai 0.4.2 package.

Why a patch at all: nanobot 0.4.2 has NO supported extension point for what
Pega needs, proven by reading the installed package:

* ``AgentLoop`` builds its ``CommandRouter`` fresh and only calls
  ``register_core_commands``; ``builtin_assembly`` (the only hook) is
  hardcoded to ``install_goal`` at all three entry points
  (``cli/agent.py``, ``cli/gateway_runtime.py``, ``nanobot.py``). There is
  no config section for custom commands and plugins are MCP-servers only.
* The Telegram channel hard-filters slash commands
  (``TELEGRAM_BUS_SLASH_COMMAND_RE``); ``/pegamodel`` matches no handler
  and is silently dropped — it never even reaches the agent turn.
* The command router itself runs BEFORE the LLM, so a registered slash
  command works with no provider configured (proven live: built-in
  ``/model`` completed with ``outcome=command`` while the gateway had no
  model). That is the only in-chat path for the FIRST model.
* Group answers are streamed, and the streaming path never builds
  ReplyParameters — so answers arrive as plain messages with no
  reply-quote even though config.reply_to_message is true (round 8).

So the patch does six things, all in nanobot's own mechanisms:

1. Registers ``/pegamodel`` in the command router (via a handler module
   shipped next to this script) and lets the Telegram channel forward it.
2. Runs Pega's deterministic gate (``tools/pega_ctl.py``) in the Telegram
   channel BEFORE the agent loop — group allowlist, PV admin rule, on/off
   and silence become code, not agent instructions. The agent still runs
   the gate itself as defense in depth.
3. Scrubs the word "nanobot" from every message the bot can send
   (/start, /help, the no-model error, /status, help header).
4. Makes the gateway's config watcher poll the config file with plain
   asyncio (round 6): on shared-host containers the per-user inotify
   instance limit is exhausted, so watchfiles' RustNotify raises at
   startup and the gateway crash-loops. watchfiles 1.3.0 builds its
   RustNotify watcher even with force_polling=True — round 5 tried
   that and it did not help (proven live on VibeNest) — so only a
   watcher that never touches inotify works.
5. Telegram inline mode (round 9, Vega-style): nanobot has no
   InlineQueryHandler at all, so the channel registers one and
   "inline_query" joins allowed_updates; the handler answers via
   pega_ctl inline-answer (admin-only, silent for strangers).
6. One reply per trigger (round 11): no Telegram message is created
   while a stream is running, intermediate stream segments (tool-call
   narration such as "Let me pull concrete headlines.") are discarded,
   only the final segment creates exactly one message; send() drops
   progress events, holds message-tool texts and sends media with its
   text as caption; narration/confirmation patterns and empty tables
   are stripped channel-side; <blockquote expandable> survives the
   converter, the splitter and the legacy tail as real HTML.

Run from the Dockerfile AFTER ``pip install nanobot-ai==0.4.2`` (and
re-runnable locally against a venv). Version-pinned and anchor-checked:
every replacement requires its exact anchor text; a missing anchor fails
loudly instead of silently skipping. Re-running is a no-op (idempotent).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

EXPECTED_VERSION = "0.4.2"

# ---------------------------------------------------------------------------
# Replacement helpers
# ---------------------------------------------------------------------------

def _apply(
    path: Path,
    anchor: str,
    replacement: str,
    what: str,
    legacy_replacement: str | None = None,
    also_applied: tuple[str, ...] = (),
) -> str:
    """Replace anchor with replacement in path. Idempotent; fails loudly.

    legacy_replacement: an earlier revision's replacement text. If the anchor
    is gone but the legacy replacement is present, migrate it to the current
    replacement instead of failing.

    also_applied: later revisions' replacement texts that already contain
    this step's change (a later step rewrote this step's replacement in
    place). If any of them is present, this step is done — do not touch it.
    Without this, a later step that consumes an earlier step's replacement
    makes the earlier step fail on the next run (neither its replacement nor
    its anchor is in the file any more).
    """
    text = path.read_text(encoding="utf-8")
    if replacement in text or any(t in text for t in also_applied):
        return f"already applied: {what}"
    if legacy_replacement is not None and legacy_replacement in text:
        path.write_text(text.replace(legacy_replacement, replacement, 1), encoding="utf-8")
        return f"migrated: {what}"
    if anchor not in text:
        raise SystemExit(
            f"PATCH FAILED: anchor not found for {what} in {path}\n"
            f"Anchor was:\n{anchor}\n"
            f"The installed nanobot version probably differs from "
            f"{EXPECTED_VERSION} — do not deploy without re-checking the patch."
        )
    if text.count(anchor) != 1:
        raise SystemExit(
            f"PATCH FAILED: anchor for {what} occurs {text.count(anchor)} times "
            f"in {path} (expected exactly 1)."
        )
    path.write_text(text.replace(anchor, replacement, 1), encoding="utf-8")
    return f"patched: {what}"


# ---------------------------------------------------------------------------
# Patch content: telegram channel
# ---------------------------------------------------------------------------

_RUNTIME_IMPORTS_ANCHOR = """import asyncio
import re
import time
import unicodedata"""

_RUNTIME_IMPORTS_REPLACEMENT = """import asyncio
import json
import os
import re
import subprocess
import sys
import time
import unicodedata"""

_RUNTIME_BOT_COMMANDS_ANCHOR = """    BOT_COMMANDS: list[BotCommand] = [
        BotCommand("start", "Start the bot"),
        BotCommand("new", "Start a new conversation"),
        BotCommand("compact", "Compact this chat's context"),
        BotCommand("stop", "Stop the current task"),
        BotCommand("restart", "Restart the bot"),
        BotCommand("status", "Show bot status"),
        BotCommand("goal", "Start a sustained objective (long-running task)"),
        BotCommand("cancel_goal", "Cancel the current goal"),
        BotCommand("trigger", "Create a named local trigger"),
        BotCommand("pairing", "Manage DM pairing (approve/deny/list)"),
        BotCommand("model", "Switch runtime model preset"),
        BotCommand("skill", "List enabled skills"),
        BotCommand("dream", "Run Dream memory consolidation now"),
        BotCommand("dream_log", "Show the latest Dream memory change"),
        BotCommand("dream_restore", "Restore Dream memory to an earlier version"),
        BotCommand("dream_prompt", "Tell Dream how to organize memory"),
        BotCommand("evaluator_prompt", "Customize the heartbeat evaluator prompt"),
        BotCommand("help", "Show available commands"),
    ]"""

_RUNTIME_BOT_COMMANDS_REPLACEMENT = """    # PEGA: only Pega's own commands are advertised. Nanobot's built-in
    # commands (dream, goal, status, ...) are not part of Pega's spec and
    # are not forwarded from Telegram anymore (see the regexes below).
    BOT_COMMANDS: list[BotCommand] = [
        BotCommand("start", "Start the bot"),
        BotCommand("pegamodel", "Manage AI models"),
        BotCommand("model", "Show the current model"),
        BotCommand("help", "Show available commands"),
    ]"""

_RUNTIME_BUS_RE_ANCHOR = """    TELEGRAM_BUS_SLASH_COMMAND_RE = re.compile(
        rf"^/(?:new|compact|stop|restart|status|dream|goal|cancel_goal|trigger|pairing|model|skill"
        rf"|{_command_alternation(_TELEGRAM_COMMAND_ALIASES)}"
        rf"|{_command_alternation(_TELEGRAM_BUS_CANONICAL_COMMANDS)})(?:@\\w+)?(?:\\s+[\\s\\S]*)?$"
    )"""

_RUNTIME_BUS_RE_REPLACEMENT = """    # PEGA: only Pega's own commands reach the loop. Every other nanobot
    # built-in command matches no handler and is dropped by the channel.
    TELEGRAM_BUS_SLASH_COMMAND_RE = re.compile(
        r"^/(?:model|pegamodel)(?:@\\w+)?(?:\\s+[\\s\\S]*)?$"
    )"""

_RUNTIME_DEDICATED_RE_ANCHOR = """    # Canonical spellings that need their own handler because Telegram tracks
    # the command entity by its first token.
    TELEGRAM_DEDICATED_COMMAND_RE = re.compile(
        rf"^/(?:{_command_alternation(_TELEGRAM_DEDICATED_CANONICAL_COMMANDS)})"
        rf"(?:@\\w+)?(?:\\s+[\\s\\S]*)?$"
    )"""

_RUNTIME_DEDICATED_RE_REPLACEMENT = """    # PEGA: nanobot's hyphenated built-in commands are not forwarded from
    # Telegram at all — only /model and /pegamodel reach the loop.
    TELEGRAM_DEDICATED_COMMAND_RE = re.compile(r"(?!x)x")"""

_RUNTIME_START_ANCHOR = """        user = update.effective_user
        sender_id = self._sender_id(user)
        if not self.is_allowed(sender_id):
            await self._send_pairing_code_if_private(sender_id, update.message, user)
            return
        await update.message.reply_text(
            f"👋 Hi {user.first_name}! I'm nanobot.\\n\\n"
            "Send me a message and I'll respond!\\n"
            "Type /help to see available commands."
        )"""

_RUNTIME_START_REPLACEMENT = """        # PEGA: /start is answered by Pega, never by the old greeting.
        # Groups get nothing; in private chat only admins get the greeting,
        # everyone else gets the single "not authorized" message (from the
        # gate). If the gate cannot run, fail closed — say nothing.
        if update.message.chat.type != "private":
            return
        user = update.effective_user
        sender_id = self._sender_id(user)
        if not self.is_allowed(sender_id):
            await self._send_pairing_code_if_private(sender_id, update.message, user)
            return
        verdict = await self._pega_gate_update(update.message, user, "/start")
        if verdict is None:
            return
        action = verdict.get("action")
        if action == "allow":
            await update.message.reply_text(
                f"👋 Hi {user.first_name}! I'm Pega 🐾\\n\\n"
                "Send me a message and I'll respond!\\n"
                "In groups, call me by name — Pega or پگا.\\n"
                "Type /help to see available commands."
            )
        elif action in ("deny_unauthorized", "deny_blacklisted") and verdict.get("reply"):
            await update.message.reply_text(str(verdict["reply"]))"""

# Earlier revision of the replacement above (identical except one comment
# mentioned the old name). Lets _apply migrate an already-patched tree.
_RUNTIME_START_LEGACY_REPLACEMENT = _RUNTIME_START_REPLACEMENT.replace(
    "never by the old greeting.", "never by nanobot's greeting."
)

_RUNTIME_HELP_ANCHOR = """        user = update.effective_user
        sender_id = self._sender_id(user)
        if not self.is_allowed(sender_id):
            await self._send_pairing_code_if_private(sender_id, update.message, user)
            return
        await update.message.reply_text(_telegram_command_text(build_help_text()))"""

_RUNTIME_HELP_REPLACEMENT = """        # PEGA: same gating as /start; the help text is Pega's own, never
        # nanobot's command list.
        if update.message.chat.type != "private":
            return
        user = update.effective_user
        sender_id = self._sender_id(user)
        if not self.is_allowed(sender_id):
            await self._send_pairing_code_if_private(sender_id, update.message, user)
            return
        verdict = await self._pega_gate_update(update.message, user, "/help")
        if verdict is None:
            return
        action = verdict.get("action")
        if action == "allow":
            await update.message.reply_text(
                "Pega commands:\\n"
                "/pegamodel — manage AI models (list, add, delete, edit)\\n"
                "/model — show the current model\\n\\n"
                "In groups, call me by name: Pega or پگا."
            )
        elif action in ("deny_unauthorized", "deny_blacklisted") and verdict.get("reply"):
            await update.message.reply_text(str(verdict["reply"]))"""

_RUNTIME_FORWARD_ANCHOR = """        content = self._normalize_telegram_command(content)

        await self._handle_message(
            sender_id=sender_id,
            chat_id=str(message.chat_id),
            content=content,
            metadata=self._build_message_metadata(message, user),
            session_key=self._derive_topic_session_key(message),
            is_dm=message.chat.type == "private",
        )"""

_RUNTIME_FORWARD_REPLACEMENT = """        content = self._normalize_telegram_command(content)

        # PEGA: admin commands never run in groups, and in private chat only
        # admins may run them. The gate decides; anything else is dropped
        # here (a stranger's command never reaches the loop). If the gate
        # cannot run, fall through — the /pegamodel handler gates again
        # itself, and /model's output names no framework.
        if message.chat.type != "private":
            return
        _pega_verdict = await self._pega_gate_update(message, user, content)
        if _pega_verdict is not None:
            _pega_action = _pega_verdict.get("action")
            if _pega_action != "allow":
                if _pega_action in ("deny_blacklisted", "deny_unauthorized") and _pega_verdict.get("reply"):
                    with suppress(Exception):
                        await message.reply_text(str(_pega_verdict["reply"]))
                return

        await self._handle_message(
            sender_id=sender_id,
            chat_id=str(message.chat_id),
            content=content,
            metadata=self._build_message_metadata(message, user),
            session_key=self._derive_topic_session_key(message),
            is_dm=message.chat.type == "private",
        )"""

_RUNTIME_PREGATE_ANCHOR = """        if message.location:
            lat = message.location.latitude
            lon = message.location.longitude
            content_parts.append(f"[location: {lat}, {lon}]")

        current_media_paths, current_media_parts = await self._download_message_media(
            message, add_failure_content=True
        )"""

_RUNTIME_PREGATE_REPLACEMENT = """        if message.location:
            lat = message.location.latitude
            lon = message.location.longitude
            content_parts.append(f"[location: {lat}, {lon}]")

        # PEGA: code-enforced gate, before any download / typing / reaction.
        # Silent verdicts are dropped here — no LLM call is spent and nothing
        # leaks into the chat. The agent still runs the gate itself on every
        # turn (defense in depth); logging dedups by message id in
        # pega_ctl.py, so a message is never logged twice. A photo that
        # belongs to an album the gate already allowed skips the gate.
        _pega_media_group = getattr(message, "media_group_id", None)
        _pega_in_album = bool(
            _pega_media_group
            and f"{chat_id}:{_pega_media_group}" in self._media_group_buffers
        )
        if not _pega_in_album:
            _pega_verdict = await self._pega_gate_update(
                message, user,
                "\\n".join(content_parts) if content_parts else "[empty message]",
            )
            if _pega_verdict is not None:
                _pega_action = _pega_verdict.get("action")
                if _pega_action in ("silent", "off"):
                    return
                if _pega_action == "react_only":
                    await self._pega_react(
                        str(chat_id), message.message_id,
                        str(_pega_verdict.get("reaction") or "👍"),
                    )
                    return
                if _pega_action in ("deny_blacklisted", "deny_unauthorized"):
                    if _pega_verdict.get("reply"):
                        with suppress(Exception):
                            await message.reply_text(str(_pega_verdict["reply"]))
                    return
                if _pega_action == "leave":
                    await self._pega_run(["leave", "--chat-id", str(chat_id)])
                    return
                # "allow" falls through to the normal flow below.

        current_media_paths, current_media_parts = await self._download_message_media(
            message, add_failure_content=True
        )"""

_RUNTIME_SEND_ANCHOR = """        if progress_event is None:
            self._stop_typing(msg.chat_id)
            if reply_to_message_id := msg.metadata.get("message_id"):
                with suppress(ValueError):
                    await self._remove_reaction(msg.chat_id, int(reply_to_message_id))"""

_RUNTIME_SEND_REPLACEMENT = """        if progress_event is None:
            self._stop_typing(msg.chat_id)
            # PEGA: the auto "seen" reaction is disabled (react_emoji is ""),
            # so there is nothing to clear — removing here would wipe a
            # reaction the agent deliberately set on the same message.
            if self.config.react_emoji and (reply_to_message_id := msg.metadata.get("message_id")):
                with suppress(ValueError):
                    await self._remove_reaction(msg.chat_id, int(reply_to_message_id))"""

# --- Round 3 (2026-12-01): button taps go through the gate + the model
# wizard. BEFORE this, a tap on an inline button fell straight into
# _handle_message — the gate never ran for callbacks (a tap bypassed the
# PV admin rule entirely), and the menu's own taps ("اضافه" ...) reached
# the agent loop, which needs a model to run, so nothing happened.
# Now a tap in private chat is gated, then routed to Pega's own
# _pega_handle_button when it is a menu action or a wizard is active;
# anything else falls through to _handle_message unchanged.
_RUNTIME_CALLBACK_ANCHOR = '''        button_label = query.data or ""
        await query.answer()
        if isinstance(query_message, Message):
            with suppress(Exception):
                await query_message.edit_reply_markup(reply_markup=None)
        self.logger.debug("Inline button tap from {}: {}", sender_id, button_label)
        self._start_typing(str(chat_id))
'''
_RUNTIME_CALLBACK_REPLACEMENT = '''        button_label = query.data or ""
        await query.answer()
        if isinstance(query_message, Message):
            with suppress(Exception):
                await query_message.edit_reply_markup(reply_markup=None)
        self.logger.debug("Inline button tap from {}: {}", sender_id, button_label)
        # PEGA: button taps in private chat go through the gate first, then
        # through Pega's own model-menu wizard when the tap is a menu action
        # or a wizard is already active. Anything the wizard does not
        # consume falls through to the agent loop unchanged.
        if query_message is not None and query_message.chat.type == "private":
            _pega_verdict = await self._pega_gate_update(query_message, user, button_label)
            if _pega_verdict is not None:
                _pega_action = _pega_verdict.get("action")
                if _pega_action in ("deny_blacklisted", "deny_unauthorized"):
                    if _pega_verdict.get("reply"):
                        with suppress(Exception):
                            await query_message.reply_text(str(_pega_verdict["reply"]))
                    return
                if _pega_action in ("silent", "off", "leave"):
                    return
                # "allow" (admin in PV) — maybe a menu/wizard tap.
                try:
                    if await self._pega_handle_button(query_message, user, button_label):
                        return
                except Exception as exc:  # noqa: BLE001 - fall through to the loop
                    self.logger.debug("pega button handling failed: {}", exc)
        self._start_typing(str(chat_id))
'''

# --- Round 3 (2026-12-01): plain-text answers to an active model wizard
# are handled in the channel, not the agent loop. The loop cannot run them:
# with no model configured it only returns the fixed "no model" text, and
# the wizard is exactly how the FIRST model gets added — so before this,
# every typed answer died in the loop and the add wizard never progressed
# past its first prompt. Commands (starting with "/") are NOT intercepted;
# they still go to the router (that's how /pegamodel reaches its handler).
# Placement note: this sits AFTER the message text is built (``content``),
# anchored on pristine code — deliberately NOT inside the pre-gate block,
# so the pre-gate replacement still matches verbatim on a second run and
# the patch stays idempotent. The gate has already run by this point, so
# a denied message never reaches here; the check passes the raw
# ``message.text`` (not ``content``, which may carry a reply tag).
_RUNTIME_WIZARD_TEXT_ANCHOR = '''        content = "\\n".join(content_parts) if content_parts else "[empty message]"

        self.logger.debug("message from {}: {}...", sender_id, content[:50])
'''
_RUNTIME_WIZARD_TEXT_REPLACEMENT = '''        content = "\\n".join(content_parts) if content_parts else "[empty message]"

        # PEGA: plain-text answers to an active model wizard (PV admin) are
        # handled here, in the channel — the agent loop cannot run them,
        # because it needs a model, and the wizard is how the FIRST model
        # gets added. Commands (starting with "/") still go to the router;
        # anything the wizard does not consume falls through to the normal flow.
        if (
            message.chat.type == "private"
            and (message.text or "")
            and not (message.text or "").startswith("/")
        ):
            try:
                if await self._pega_handle_wizard_text(message, user, message.text or ""):
                    return
            except Exception as exc:  # noqa: BLE001 - fall through to the loop
                self.logger.debug("pega wizard handling failed: {}", exc)

        self.logger.debug("message from {}: {}...", sender_id, content[:50])
'''

_RUNTIME_HELPERS_ANCHOR = """    async def _add_reaction(self, chat_id: str, message_id: int, emoji: str) -> None:
        if not self._app or not emoji:
            return
        try:
            await self._app.bot.set_message_reaction(
                chat_id=int(chat_id),
                message_id=message_id,
                reaction=[ReactionTypeEmoji(emoji=emoji)],
            )
        except Exception as e:
            self.logger.debug("reaction failed: {}", e)"""

_RUNTIME_HELPERS_R2 = _RUNTIME_HELPERS_ANCHOR + '''

    # -- PEGA: code-enforced gate (tools/pega_ctl.py) -------------------------
    # The channel runs Pega's deterministic gate before the agent loop sees
    # a message. This is what makes the allowlist, the PV admin rule, the
    # on/off switch and the silence rule code — not instructions the agent
    # might skip. A gate failure never crashes ingress: it returns None and
    # the caller falls back to the old behavior (the agent's own gate is the
    # backstop).

    def _pega_ctl_path(self) -> Path | None:
        workspace = os.environ.get("PEGA_WORKSPACE", "")
        if not workspace:
            return None
        path = Path(workspace) / "tools" / "pega_ctl.py"
        return path if path.exists() else None

    async def _pega_run(self, argv: list[str], timeout: float = 15.0) -> dict[str, Any] | None:
        """Run one pega_ctl.py subcommand; parsed JSON or None on any failure."""
        ctl = self._pega_ctl_path()
        if ctl is None:
            return None
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, str(ctl), *argv,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            data = json.loads(out.decode("utf-8"))
            return data if isinstance(data, dict) else None
        except Exception as exc:  # noqa: BLE001 - gate failure must never crash ingress
            self.logger.debug("pega_ctl failed: {}", exc)
            return None

    async def _pega_gate_update(
        self, message: Message, user: User, text: str,
    ) -> dict[str, Any] | None:
        """Run the gate for one incoming Telegram message."""
        bot_id, _ = await self._ensure_bot_identity()
        reply = getattr(message, "reply_to_message", None)
        reply_to_bot = bool(
            bot_id and reply and getattr(reply, "from_user", None)
            and reply.from_user.id == bot_id
        )
        argv = [
            "gate",
            "--chat-id", str(message.chat_id),
            "--chat-type", str(message.chat.type),
            "--user-id", str(user.id),
            "--username", user.username or "",
            "--message-id", str(message.message_id),
            "--text", text,
        ]
        if reply_to_bot:
            argv.append("--reply-to-bot")
        result = await self._pega_run(argv, timeout=10.0)
        if result is None or "action" not in result:
            return None
        return result

    async def _pega_react(self, chat_id: str, message_id: int, emoji: str) -> None:
        await self._pega_run([
            "react", "--chat-id", chat_id, "--message-id", str(message_id),
            "--emoji", emoji,
        ])'''

# Round 3 (2026-12-01): the model-menu wizard helpers, appended to the
# round-2 block. main() passes the round-2 block as legacy_replacement, so
# a round-2 install migrates cleanly (no duplicated helpers); a fresh
# install gets the whole block at once.
_RUNTIME_HELPERS_REPLACEMENT = _RUNTIME_HELPERS_R2 + '''

    # -- PEGA (round 3): model-menu wizard over real Telegram buttons ------
    # /pegamodel shows an inline keyboard (اضافه / لیست / ویرایش / حذف /
    # لغو); taps and the wizard's typed answers are handled HERE, in the
    # channel, because the agent loop cannot run before a model exists —
    # the wizard is how the FIRST model gets added. The wizard state
    # machine itself lives in tools/pega_ctl.py (wizard-step); this code
    # only routes updates to it and sends its replies (with buttons).

    async def _pega_wizard_status(self, user_id: int) -> dict[str, Any] | None:
        result = await self._pega_run(
            ["wizard-status", "--user-id", str(user_id)], timeout=10.0
        )
        if result is None or "active" not in result:
            return None
        return result

    async def _pega_wizard_call(self, user_id: int, text: str) -> dict[str, Any] | None:
        """One wizard-step call; None when pega_ctl is unavailable."""
        result = await self._pega_run(
            ["wizard-step", "--user-id", str(user_id), "--text", text],
            timeout=90.0,
        )
        if result is None or "reply" not in result:
            return None
        return result

    async def _pega_send_wizard_reply(
        self, chat_id: str, result: dict[str, Any], reply_to_message_id: int | None = None,
    ) -> None:
        """Send one wizard-step result as a Telegram message, with its buttons."""
        buttons = result.get("buttons") or []
        clean: list[list[str]] = [
            [str(label) for label in row] for row in buttons if row
        ]
        metadata: dict[str, Any] = {"render_as": "text"}
        if reply_to_message_id:
            metadata["message_id"] = reply_to_message_id
        msg = OutboundMessage(
            channel="telegram",
            chat_id=str(chat_id),
            content=str(result.get("reply") or ""),
            buttons=clean,
            metadata=metadata,
        )
        with suppress(Exception):
            await self.send(msg)

    async def _pega_run_wizard(
        self, chat_id: str, user_id: int, user_message_id: int, text: str,
    ) -> dict[str, Any] | None:
        """Run one wizard step for an admin and send every reply it
        produces (including the live-test outcome). Returns the final
        result dict, or None when pega_ctl is unavailable."""
        result = await self._pega_wizard_call(user_id, text)
        if result is None:
            return None
        if result.get("delete_key_message") and user_message_id:
            await self._pega_run([
                "delete-message", "--chat-id", str(chat_id),
                "--message-id", str(user_message_id),
            ])
        if result.get("run_test"):
            # Show the "testing…" line first, then run the test and send the outcome.
            await self._pega_send_wizard_reply(chat_id, result, user_message_id)
            again = await self._pega_wizard_call(user_id, "")
            if again is None:
                return result
            result = again
        await self._pega_send_wizard_reply(chat_id, result, user_message_id)
        return result

    async def _pega_handle_button(
        self, query_message: Message, user: User, label: str,
    ) -> bool:
        """Handle one inline-button tap in PV. Returns True when the tap
        was consumed (menu/wizard traffic); False to fall through to the
        agent loop (e.g. buttons from the agent's own rich messages)."""
        user_id = int(user.id)
        chat_id = str(query_message.chat.id)
        label = (label or "").strip()
        if not label:
            return False
        status = await self._pega_wizard_status(user_id)
        if status is None:
            return False
        menu_labels = {"اضافه", "لیست", "ویرایش", "حذف", "لغو"}
        if not status.get("active"):
            if label == "لغو":
                return True  # nothing to cancel; the tap is answered already
            if label not in menu_labels:
                # A stale menu's model button, or some other keyboard?
                # Only consume it when the label is one of Pega's models.
                listed = await self._pega_run(["model-list"], timeout=15.0)
                names = {str(m.get("name", "")) for m in (listed or {}).get("models", [])}
                if label not in names:
                    return False
            # Fresh tap on a menu button: open the menu first so the wizard
            # has a flow to continue (wizard-step alone would swallow the
            # label as the new model's name).
            await self._pega_run(
                ["model-menu", "--user-id", str(user_id)], timeout=15.0
            )
        result = await self._pega_run_wizard(chat_id, user_id, 0, label)
        return result is not None

    async def _pega_handle_wizard_text(
        self, message: Message, user: User, text: str,
    ) -> bool:
        """Handle one plain-text PV message while a model wizard is active.
        Returns True when consumed (do not forward to the agent loop)."""
        status = await self._pega_wizard_status(int(user.id))
        if status is None or not status.get("active"):
            return False
        result = await self._pega_run_wizard(
            str(message.chat_id), int(user.id), message.message_id, text
        )
        return result is not None'''

# ---------------------------------------------------------------------------
# Patch content: command registration / help / status / no-model text
# ---------------------------------------------------------------------------

_BUILTIN_IMPORT_ANCHOR = "from nanobot.command.router import CommandContext, CommandRouter"

_BUILTIN_IMPORT_REPLACEMENT = """try:
    from nanobot.command.pega_commands import cmd_pegamodel  # PEGA: /pegamodel
except ImportError:  # pragma: no cover - patch module missing, gateway must still start
    cmd_pegamodel = None  # type: ignore[assignment]
from nanobot.command.router import CommandContext, CommandRouter"""

_BUILTIN_REGISTER_ANCHOR = """    router.exact("/model", cmd_model)
    router.prefix("/model ", cmd_model)"""

_BUILTIN_REGISTER_REPLACEMENT = """    router.exact("/model", cmd_model)
    router.prefix("/model ", cmd_model)
    if cmd_pegamodel is not None:  # PEGA: model management, incl. the first model
        router.exact("/pegamodel", cmd_pegamodel)
        router.prefix("/pegamodel ", cmd_pegamodel)"""

_BUILTIN_SPEC_ANCHOR = """    BuiltinCommandSpec(
        "/model",
        "Switch model preset",
        "Show or switch the active model preset.",
        "brain",
        "[preset]",
        accepts_args=True,
    ),"""

_BUILTIN_SPEC_REPLACEMENT = _BUILTIN_SPEC_ANCHOR + """
    BuiltinCommandSpec(
        "/pegamodel",
        "Manage models",
        "List, add, delete or edit Pega's AI models.",
        "brain",
        "[add|list|set|token|edit|remove ...]",
        accepts_args=True,
    ),"""

_BUILTIN_HELP_ANCHOR = '    lines = ["🐈 nanobot commands:"]'

_BUILTIN_HELP_REPLACEMENT = '    lines = ["Pega commands:"]'

_BUILTIN_RESTART_ANCHOR = '        "Restart nanobot",'

_BUILTIN_RESTART_REPLACEMENT = '        "Restart the bot",'

_UNCONFIGURED_ANCHOR = """            content=(
                "Nanobot needs a model before it can chat. Open Settings → Models "
                "to configure a provider and model, then send your message again."
            ),"""

_UNCONFIGURED_REPLACEMENT = """            content=(
                "Pega has no model yet — the main admin can add one with "
                "/pegamodel in private chat."
            ),"""

_STATUS_ANCHOR = r'        f"\U0001f408 nanobot v{version}",'  # raw: source holds the \U escape, not the literal emoji

_STATUS_REPLACEMENT = '        f"🐾 Pega",'


# ---------------------------------------------------------------------------
# Round 4 (2026-12-01) — live-test bugs from the kralop group
# ---------------------------------------------------------------------------
# 1. VERDICT LEAK: Pega posted "[No reply sent — gate verdict: leave.]"
#    as a visible group message. Root cause, three links:
#    (a) the gate resolved both @usernames over the network on EVERY call
#        (up to 2 sequential getChat calls inside the channel's 10 s gate
#        timeout) and never persisted the numeric ids — on a slow network
#        the gate timed out and the channel fell through to the agent
#        loop with an unvetted message;
#    (b) the agent, told to "output NOTHING" for a leave verdict, emitted
#        a bracketed status note instead — an LLM cannot output literally
#        nothing — and the channel sends any non-empty final text;
#    (c) nothing in the send path filtered internal text.
#    Fix at every link: the gate fast-paths on persisted numeric ids
#    (pega_ctl.py), the channel fails CLOSED for groups when the gate
#    cannot run, the gate timeout is 25 s, and send() sanitizes outbound
#    text (verdict notes dropped, raw provider errors replaced).
# 2. RAW ERROR DUMP: a provider server_error reached the chat as the raw
#    dict ("Error: {'message': ..., 'type': 'server_error', ...}") —
#    openai_compat/anthropic/azure _handle_error stringify the raw error
#    body (a dict) into the LLM response content, and the runner sends
#    that content as the final message. Fix at the source (keep only the
#    human message) and in send() (friendly Persian replacement).
# 3. REPLIES: data/config.json had "replyToMessage": false, so answers
#    were never sent as Telegram replies; and a reply to one of Pega's
#    own messages without a request marker only earned a reaction.
#    Config is now true, and the gate allows replies to the bot outright.

_RUNTIME_GATE_FAILCLOSED_ANCHOR = """                if _pega_action == "leave":
                    await self._pega_run(["leave", "--chat-id", str(chat_id)])
                    return
                # "allow" falls through to the normal flow below."""

_RUNTIME_GATE_FAILCLOSED_REPLACEMENT = """                if _pega_action == "leave":
                    await self._pega_run(["leave", "--chat-id", str(chat_id)])
                    return
                # "allow" falls through to the normal flow below.
            elif message.chat.type in ("group", "supergroup"):
                # PEGA round 4: the gate is the only enforcement the agent
                # cannot skip — if it cannot run (timeout, crash, missing
                # pega_ctl), an unvetted group message must NEVER reach the
                # agent loop: the agent may answer it, or leak the verdict
                # as a chat message ("[No reply sent — gate verdict:
                # leave.]"). So a group message with no verdict is dropped
                # silently instead of falling through. Private chat still
                # falls through — the agent's own gate is the backstop
                # there, and /pegamodel handles an unavailable gate itself.
                self.logger.debug(
                    "pega gate unavailable; dropping group message {}", message.message_id
                )
                return"""

_RUNTIME_GATE_TIMEOUT_ANCHOR = """        result = await self._pega_run(argv, timeout=10.0)
        if result is None or "action" not in result:
            return None
        return result"""

_RUNTIME_GATE_TIMEOUT_REPLACEMENT = """        # PEGA round 4: the gate may need two getChat round-trips on a cold
        # cache; 10 s was short enough to time out on a slow network, and a
        # timeout let the message fall through to the agent loop unvetted.
        result = await self._pega_run(argv, timeout=25.0)
        if result is None or "action" not in result:
            return None
        return result"""

_RUNTIME_SANITIZER_ANCHOR = """        result = await self._pega_run_wizard(
            str(message.chat_id), int(user.id), message.message_id, text
        )
        return result is not None"""

_RUNTIME_SANITIZER_REPLACEMENT = """        result = await self._pega_run_wizard(
            str(message.chat_id), int(user.id), message.message_id, text
        )
        return result is not None

    # -- PEGA round 4: outbound sanitizer ----------------------------------
    # The agent is instructed to output NOTHING for silent/leave verdicts,
    # but an LLM cannot output literally nothing — it emits a bracketed
    # status note instead ("[No reply sent — gate verdict: leave.]"), and
    # the channel sends any non-empty final text. Likewise a provider
    # error reaches the chat as the raw error dict ("Error: {'message':
    # ..., 'type': 'server_error', ...}"). Both are caught HERE, in the
    # channel's send(), so no instruction the agent skips can leak them
    # again. The raw text is only logged server-side (see the send hook).
    @staticmethod
    def _pega_sanitize_outbound(content: str) -> str | None:
        # Return the text safe to send, or None to send nothing at all.
        text = (content or "").strip()
        if not text:
            return None
        lowered = text.lower()
        # Internal gate verdicts / status notes — never a chat message.
        if text.startswith("[No reply sent") or "gate verdict" in lowered:
            return None
        # Raw provider errors — replace with a friendly Persian message.
        if text.startswith("Error:") or text.startswith("Error calling LLM"):
            return (
                "⚠️ سرور مدل الان جواب نداد — یه خطای موقتی پیش اومد. "
                "یه لحظه دیگه دوباره امتحان کن."
            )
        if text == "Sorry, I encountered an error calling the AI model.":
            return (
                "⚠️ سرور مدل الان جواب نداد — یه خطای موقتی پیش اومد. "
                "یه لحظه دیگه دوباره امتحان کن."
            )
        return content"""

_RUNTIME_SEND_SANITIZE_ANCHOR = """        if msg.content and msg.content != "[empty message]":
            render_as_blockquote = bool(progress_event and progress_event.tool_hint)
            buttons = cast(list[list[str]], getattr(msg, "buttons", None) or [])
            reply_markup = self._build_keyboard(buttons) if buttons else None
            text = msg.content"""

_RUNTIME_SEND_SANITIZE_REPLACEMENT = """        if msg.content and msg.content != "[empty message]":
            # PEGA round 4: internal text (gate verdicts, raw provider
            # errors) never reaches a chat — see _pega_sanitize_outbound.
            _pega_content = self._pega_sanitize_outbound(msg.content)
            if _pega_content is None:
                self.logger.warning(
                    "pega: dropping internal outbound text: {}", (msg.content or "")[:300]
                )
                return
            if _pega_content != msg.content:
                self.logger.warning(
                    "pega: replacing raw provider error in outbound text: {}",
                    (msg.content or "")[:300],
                )
            render_as_blockquote = bool(progress_event and progress_event.tool_hint)
            buttons = cast(list[list[str]], getattr(msg, "buttons", None) or [])
            reply_markup = self._build_keyboard(buttons) if buttons else None
            text = _pega_content"""

# ---------------------------------------------------------------------------
# Round 8 (2026-12-05) — streamed answers are not Telegram replies
# ---------------------------------------------------------------------------
# Live test in kralop (2026-12-05 ~16:35): the user wrote "پگا جواب بده
# کارت دارم" and Pega answered "بله کرال، اینجام! بگو چه خبره" as a plain
# message with NO reply-quote of his message. Root cause, proven by
# reading the installed package: send() builds ReplyParameters from
# msg.metadata["message_id"] when config.reply_to_message is true, and
# the inbound metadata DOES carry message_id (runtime.py
# _build_message_metadata) — but group answers are STREAMED (config
# streaming: true), and the streaming path (send_delta) never builds
# ReplyParameters at all. Rich drafts are private-only, so a group
# answer is created by _start_legacy_stream, which called send_message
# with no reply_parameters; every later chunk only edits that message,
# so the answer can never become a reply. The same gap covers the
# rich persist (_try_send_stream_rich) in private chats.
# Fix: build reply_params once in send_delta and thread it through
# every place the stream creates a message (legacy stream start,
# stream-end extras, rich persist). The non-streaming send() is
# untouched — it already replies correctly.

_RUNTIME_STREAM_REPLY_HEAD_ANCHOR = """        \"\"\"Stream a rich draft in private chats, then persist the final message.\"\"\"
        app = await self._wait_for_app()
        if app is None:
            return
        meta = metadata or {}
        int_chat_id = int(chat_id)"""

_RUNTIME_STREAM_REPLY_HEAD_REPLACEMENT = """        \"\"\"Stream a rich draft in private chats, then persist the final message.\"\"\"
        app = await self._wait_for_app()
        if app is None:
            return
        meta = metadata or {}
        int_chat_id = int(chat_id)
        # PEGA round 8: streamed answers must reply to the trigger message.
        # send() builds ReplyParameters from meta["message_id"], but this
        # streaming path never did — so group answers arrived as plain
        # messages with no reply-quote. Build it once here; the legacy
        # stream start, the stream-end extras and the rich persist below
        # all use it.
        reply_params = None
        if self.config.reply_to_message and meta.get("message_id"):
            reply_params = ReplyParameters(
                message_id=int(meta["message_id"]),
                allow_sending_without_reply=True,
            )"""

_RUNTIME_LEGACY_STREAM_ANCHOR = """    async def _start_legacy_stream(
        self,
        chat_id: int,
        buf: "_StreamBuf",
        thread_kwargs: dict[str, int],
    ) -> None:
        app = self._require_app()
        chunks = _split_telegram_markdown_html_chunks(buf.text, TELEGRAM_HTML_MAX_LEN)
        for index, (markdown, _) in enumerate(chunks[:-1]):
            await self._send_text(chat_id, markdown, thread_kwargs=thread_kwargs)
            buf.text = "\\n".join(markdown for markdown, _ in chunks[index + 1:])
        tail = chunks[-1][0]
        sent = await self._call_with_retry(
            app.bot.send_message,
            chat_id=chat_id,
            text=_strip_md_block(tail),
            **thread_kwargs,
        )
        buf.text = tail
        buf.message_id = sent.message_id
        buf.draft_id = None"""

_RUNTIME_LEGACY_STREAM_REPLACEMENT = """    async def _start_legacy_stream(
        self,
        chat_id: int,
        buf: "_StreamBuf",
        thread_kwargs: dict[str, int],
        reply_params: ReplyParameters | None = None,
    ) -> None:
        # PEGA round 8: the first streamed message must reply to the
        # trigger message like send() does — this is where a group answer
        # is created (rich drafts are private-only), and the old code
        # sent it with no reply_parameters at all.
        app = self._require_app()
        chunks = _split_telegram_markdown_html_chunks(buf.text, TELEGRAM_HTML_MAX_LEN)
        for index, (markdown, _) in enumerate(chunks[:-1]):
            await self._send_text(chat_id, markdown, reply_params, thread_kwargs=thread_kwargs)
            buf.text = "\\n".join(markdown for markdown, _ in chunks[index + 1:])
        tail = chunks[-1][0]
        sent = await self._call_with_retry(
            app.bot.send_message,
            chat_id=chat_id,
            text=_strip_md_block(tail),
            reply_parameters=reply_params,
            **thread_kwargs,
        )
        buf.text = tail
        buf.message_id = sent.message_id
        buf.draft_id = None"""

_RUNTIME_STREAM_INITIAL_ANCHOR = """                if buf.draft_id is None:
                    await self._start_legacy_stream(
                        int_chat_id, buf, stream_thread_kwargs,
                    )
                buf.last_edit = now"""

_RUNTIME_STREAM_INITIAL_REPLACEMENT = """                if buf.draft_id is None:
                    await self._start_legacy_stream(
                        int_chat_id, buf, stream_thread_kwargs, reply_params,
                    )
                buf.last_edit = now"""

_RUNTIME_STREAM_DRAFT_FALLBACK_ANCHOR = """                    await self._start_legacy_stream(
                        int_chat_id, buf, stream_thread_kwargs,
                    )
                    buf.last_edit = now
                    return"""

_RUNTIME_STREAM_DRAFT_FALLBACK_REPLACEMENT = """                    await self._start_legacy_stream(
                        int_chat_id, buf, stream_thread_kwargs, reply_params,
                    )
                    buf.last_edit = now
                    return"""

_RUNTIME_STREAM_END_EXTRA_ANCHOR = """            for extra_html_chunk in extra_html_chunks:
                try:
                    await self._call_with_retry(
                        app.bot.send_message,
                        chat_id=int_chat_id, text=extra_html_chunk,
                        parse_mode="HTML",
                        **thread_kwargs,
                    )
                except Exception:
                    await self._send_text(
                        int_chat_id,
                        extra_html_chunk,
                        thread_kwargs=thread_kwargs,
                    )"""

_RUNTIME_STREAM_END_EXTRA_REPLACEMENT = """            for extra_html_chunk in extra_html_chunks:
                try:
                    await self._call_with_retry(
                        app.bot.send_message,
                        chat_id=int_chat_id, text=extra_html_chunk,
                        parse_mode="HTML",
                        reply_parameters=reply_params,
                        **thread_kwargs,
                    )
                except Exception:
                    await self._send_text(
                        int_chat_id,
                        extra_html_chunk,
                        reply_params,
                        thread_kwargs=thread_kwargs,
                    )"""

_RUNTIME_STREAM_RICH_ANCHOR = """    async def _try_send_stream_rich(
        self,
        chat_id: int,
        content: str,
        thread_kwargs: dict[str, int],
    ) -> bool:
        \"\"\"Persist one completed rich stream chunk.

        ``False`` means Telegram rejected rich formatting before delivery and the
        caller may use the legacy path. A timeout is treated as an ambiguous
        success: retrying this non-idempotent method could duplicate a message
        that Telegram already stored.
        \"\"\"
        app = self._require_app()
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "rich_message": self._rich_message_payload(content),
            **thread_kwargs,
        }"""

_RUNTIME_STREAM_RICH_REPLACEMENT = """    async def _try_send_stream_rich(
        self,
        chat_id: int,
        content: str,
        thread_kwargs: dict[str, int],
        reply_params: ReplyParameters | None = None,
    ) -> bool:
        \"\"\"Persist one completed rich stream chunk.

        ``False`` means Telegram rejected rich formatting before delivery and the
        caller may use the legacy path. A timeout is treated as an ambiguous
        success: retrying this non-idempotent method could duplicate a message
        that Telegram already stored.
        \"\"\"
        app = self._require_app()
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "rich_message": self._rich_message_payload(content),
            **thread_kwargs,
        }
        if reply_params is not None:
            # PEGA round 8: sendRichMessage uses reply_parameters
            # (object), not reply_to_message_id — same shape as
            # _try_send_rich.
            if hasattr(reply_params, "message_id"):
                payload["reply_parameters"] = {
                    "message_id": cast(ReplyParameters, reply_params).message_id,
                    "allow_sending_without_reply": True,
                }
            else:
                payload["reply_parameters"] = reply_params"""

_RUNTIME_STREAM_RICH_PERSIST_ANCHOR = """                for index, rich_chunk in enumerate(rich_chunks):
                    if self._rich_streaming_enabled() and await self._try_send_stream_rich(
                        int_chat_id, rich_chunk, thread_kwargs,
                    ):"""

_RUNTIME_STREAM_RICH_PERSIST_REPLACEMENT = """                for index, rich_chunk in enumerate(rich_chunks):
                    if self._rich_streaming_enabled() and await self._try_send_stream_rich(
                        int_chat_id, rich_chunk, thread_kwargs, reply_params,
                    ):"""

# Round 9 (2026-12-05): Telegram inline mode (Vega-style). Nanobot 0.4.2
# has NO inline-query support (no InlineQuery/inline_query/answer_inline
# anywhere in channels/telegram/ or agent/) — so the channel gets an
# InlineQueryHandler, "inline_query" joins allowed_updates (otherwise the
# updater never delivers inline queries), and the handler answers via
# pega_ctl inline-answer (admin-only, silent for strangers).
_RUNTIME_INLINE_TELEGRAM_IMPORT_ANCHOR = """from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    MessageEntity,
    ReactionTypeEmoji,
    ReplyParameters,
    Update,
    User,
)"""

_RUNTIME_INLINE_TELEGRAM_IMPORT_REPLACEMENT = """from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    InputTextMessageContent,
    Message,
    MessageEntity,
    ReactionTypeEmoji,
    ReplyParameters,
    Update,
    User,
)"""

_RUNTIME_INLINE_EXT_IMPORT_ANCHOR = """from telegram.ext import Application, CallbackQueryHandler, ContextTypes, MessageHandler, filters"""

_RUNTIME_INLINE_EXT_IMPORT_REPLACEMENT = """from telegram.ext import Application, CallbackQueryHandler, ContextTypes, InlineQueryHandler, MessageHandler, filters"""

_RUNTIME_INLINE_HANDLERS_ANCHOR = """        if self.config.inline_keyboards:
            self._app.add_handler(CallbackQueryHandler(self._on_callback_query))
            allowed_updates = ["message", "callback_query"]
            self.logger.debug("inline keyboards enabled")
        else:
            allowed_updates = ["message"]"""

_RUNTIME_INLINE_HANDLERS_REPLACEMENT = """        if self.config.inline_keyboards:
            self._app.add_handler(CallbackQueryHandler(self._on_callback_query))
            allowed_updates = ["message", "callback_query", "inline_query"]
            self.logger.debug("inline keyboards enabled")
        else:
            allowed_updates = ["message", "inline_query"]

        # PEGA round 9: Telegram inline mode (Vega-style). Registered
        # unconditionally — the handler itself authorizes via pega_ctl,
        # and if the owner never enables inline in @BotFather, Telegram
        # simply never delivers inline queries.
        self._app.add_handler(InlineQueryHandler(self._on_inline_query))"""

_RUNTIME_INLINE_METHODS_ANCHOR = """    async def _on_callback_query(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:"""

_RUNTIME_INLINE_METHODS_REPLACEMENT = """    # -- PEGA (round 9): Telegram inline mode (Vega-style) -----------------
    # Typing "@Pega_aiBot <question>" in ANY 1:1 chat surfaces an inline
    # result that answers right there. Authorization is the admin list
    # (main admin + designated admins) via pega_ctl inline-answer; a
    # stranger gets NO results at all (silent — no "not authorized" card,
    # so nothing leaks). The answer is a one-shot chat-completions call
    # through the configured provider (pega_ctl), NOT the agent loop —
    # inline queries have no chat/session for a turn, and the answer must
    # arrive within seconds. Inline mode itself must be enabled by the
    # owner in @BotFather (/setinline); without it Telegram never
    # delivers inline queries.

    async def _on_inline_query(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = getattr(update, "inline_query", None)
        if query is None or query.from_user is None:
            return
        user_id = int(query.from_user.id)
        text = (query.query or "").strip()
        result = await self._pega_run(
            ["inline-answer", "--user-id", str(user_id), "--text", text],
            timeout=40.0,
        )
        results = self._pega_inline_results(result, text)
        try:
            await query.answer(results, cache_time=0, is_personal=True)
        except Exception as exc:  # noqa: BLE001 - inline answer must never crash ingress
            self.logger.debug("inline answer failed: {}", exc)

    @staticmethod
    def _pega_inline_results(result: dict[str, Any] | None, text: str) -> list:
        \"\"\"Build the InlineQueryResultArticle list for an inline-answer verdict.\"\"\"
        if result is None or not result.get("allowed", False):
            # pega_ctl unavailable OR unauthorized user: NO results (silent).
            return []
        if result.get("hint"):
            body = str(result.get("reply") or "")
            return [InlineQueryResultArticle(
                id="pega-hint",
                title="پگا — سوال بپرس",
                description="Ask Pega anything",
                input_message_content=InputTextMessageContent(body),
            )]
        if result.get("ok") and result.get("answer"):
            answer = str(result["answer"])[:3500]
            title = (answer.split("\\n", 1)[0].strip() or "پگا")[:60]
            return [InlineQueryResultArticle(
                id="pega-answer",
                title=title,
                description=answer[:100],
                input_message_content=InputTextMessageContent(answer),
            )]
        # no_model / provider_error / bad_key: one short article with the
        # (authorized-only) explanation pega_ctl already prepared.
        body = str(result.get("reply") or "")
        if not body:
            body = "الان نتونستم جواب بدم — یه لحظه دیگه دوباره امتحان کن."
        return [InlineQueryResultArticle(
            id="pega-note",
            title="پگا",
            description=body[:100],
            input_message_content=InputTextMessageContent(body),
        )]

    async def _on_callback_query(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:"""

_OPENAI_COMPAT_ERROR_ANCHOR = """        msg = f"Error: {body_text.strip()[:500]}" if body_text.strip() else f"Error calling LLM: {e}\""""

_OPENAI_COMPAT_ERROR_REPLACEMENT = """        # PEGA round 4: never dump the raw provider error body into the
        # chat — for the OpenAI SDK it is a dict, and str() of it is a
        # Python repr ("Error: {'message': ..., 'type': 'server_error',
        # ...}"). Keep only the human message; the channel replaces
        # provider errors with a friendly Persian message before sending.
        _pega_err_msg = None
        if isinstance(body, dict):
            _pega_err_obj = body.get("error")
            if isinstance(_pega_err_obj, dict):
                _pega_err_msg = _pega_err_obj.get("message")
            elif isinstance(_pega_err_obj, str):
                _pega_err_msg = _pega_err_obj
            _pega_err_msg = _pega_err_msg or body.get("message")
        elif isinstance(body, str):
            _pega_err_msg = body.strip()
        msg = f"Error calling LLM: {_pega_err_msg}" if _pega_err_msg else f"Error calling LLM: {e}\""""

_ANTHROPIC_ERROR_ANCHOR = """        msg = f"Error: {payload_text.strip()[:500]}" if payload_text.strip() else f"Error calling LLM: {e}\""""

_ANTHROPIC_ERROR_REPLACEMENT = """        # PEGA round 4: never dump the raw provider error body into the
        # chat — it may be a dict, and str() of it is a Python repr
        # ("Error: {'message': ..., 'type': 'server_error', ...}").
        # Keep only the human message; the channel replaces provider
        # errors with a friendly Persian message before sending.
        _pega_err_msg = None
        if isinstance(payload, dict):
            _pega_err_obj = payload.get("error")
            if isinstance(_pega_err_obj, dict):
                _pega_err_msg = _pega_err_obj.get("message")
            elif isinstance(_pega_err_obj, str):
                _pega_err_msg = _pega_err_obj
            _pega_err_msg = _pega_err_msg or payload.get("message")
        elif isinstance(payload, str):
            _pega_err_msg = payload.strip()
        msg = f"Error calling LLM: {_pega_err_msg}" if _pega_err_msg else f"Error calling LLM: {e}\""""

_AZURE_ERROR_ANCHOR = """        msg = f"Error: {body_text[:500]}" if body_text else f"Error calling Azure OpenAI: {e}\""""

_AZURE_ERROR_REPLACEMENT = """        # PEGA round 4: never dump the raw provider error body into the
        # chat — it may be a dict, and str() of it is a Python repr
        # ("Error: {'message': ..., 'type': 'server_error', ...}").
        # Keep only the human message; the channel replaces provider
        # errors with a friendly Persian message before sending.
        _pega_err_msg = None
        if isinstance(body, dict):
            _pega_err_obj = body.get("error")
            if isinstance(_pega_err_obj, dict):
                _pega_err_msg = _pega_err_obj.get("message")
            elif isinstance(_pega_err_obj, str):
                _pega_err_msg = _pega_err_obj
            _pega_err_msg = _pega_err_msg or body.get("message")
        elif isinstance(body, str):
            _pega_err_msg = body.strip()
        msg = f"Error calling Azure OpenAI: {_pega_err_msg}" if _pega_err_msg else f"Error calling Azure OpenAI: {e}\""""

# ---------------------------------------------------------------------------
# Round 10 (2026-12-05): Telegram Guest Mode (Bot API 10.0, May 2026) —
# the Vega-style behavior the user asked for. An @mention in a chat the
# bot is NOT a member of arrives as Update.guest_message: the bot posts
# ONE reply AS ITSELF in that chat (answerGuestQuery). This is NOT inline
# mode: inline results are sent BY THE USER marked "via @bot"; guest
# replies are posted BY THE BOT as incoming messages. Nanobot 0.4.2 has
# NO guest-message support (no guest_message anywhere in
# channels/telegram/ or agent/) — same situation as round-9 inline
# queries. So the channel gets a MessageHandler on
# filters.UpdateType.GUEST_MESSAGE, "guest_message" joins
# allowed_updates (otherwise the updater never delivers guest
# messages), and the handler answers via pega_ctl guest-answer
# (admin-only, silent for strangers — NO answerGuestQuery call at all).
#
# Ordering matters: the handler is registered FIRST, before /start and
# before the general message handler. Update.effective_message of a
# guest update IS the guest message, so filters.TEXT (and the ^/start
# regex, if the mention follows a command) would match it and the
# normal handlers would try to answer a chat the bot cannot send to.
# Handlers in group 0 are checked in registration order and the first
# match blocks the rest, so first registration guarantees the guest
# handler owns every guest update. The answer goes through
# Message.answer_guest_query (PTB 22.8 shortcut) — never sendMessage:
# there is no usable chat_id, the bot is not a member.
# Guest Mode itself must be enabled by the owner in @BotFather (bot
# settings Mini App -> Guest Mode ON); without it Telegram never
# delivers guest messages.
# ---------------------------------------------------------------------------

_RUNTIME_GUEST_REGISTER_ANCHOR = """        # Add command handlers (using Regex to support @username suffixes before bot initialization)
        self._app.add_handler(MessageHandler(filters.Regex(r"^/start(?:@\\w+)?$"), self._on_start))"""

_RUNTIME_GUEST_REGISTER_REPLACEMENT = """        # PEGA round 10: Guest Mode (Bot API 10.0). Registered FIRST —
        # a guest update's effective_message IS the guest message, so
        # filters.TEXT and the ^/start regex would otherwise match it
        # and the normal handlers would try to answer a chat the bot
        # cannot send to. First match in group 0 blocks the rest.
        self._app.add_handler(MessageHandler(
            filters.UpdateType.GUEST_MESSAGE, self._on_guest_message
        ))

        # Add command handlers (using Regex to support @username suffixes before bot initialization)
        self._app.add_handler(MessageHandler(filters.Regex(r"^/start(?:@\\w+)?$"), self._on_start))"""

# NB: these two anchors are POST-round-9 text (round 9's handlers
# replacement wrote the "inline_query" entries). They are applied after
# the round-9 steps in main(), so they match by then.
_RUNTIME_GUEST_ALLOWED_KEYBOARDS_ANCHOR = """            allowed_updates = ["message", "callback_query", "inline_query"]"""

_RUNTIME_GUEST_ALLOWED_KEYBOARDS_REPLACEMENT = """            allowed_updates = ["message", "callback_query", "inline_query", "guest_message"]"""

_RUNTIME_GUEST_ALLOWED_NOKEYBOARDS_ANCHOR = """            allowed_updates = ["message", "inline_query"]"""

_RUNTIME_GUEST_ALLOWED_NOKEYBOARDS_REPLACEMENT = """            allowed_updates = ["message", "inline_query", "guest_message"]"""

_RUNTIME_GUEST_METHODS_ANCHOR = """    async def _on_callback_query(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:"""

_RUNTIME_GUEST_METHODS_REPLACEMENT = """    # -- PEGA (round 10): Telegram Guest Mode (Bot API 10.0) --------------
    # An @mention in a chat the bot is NOT a member of arrives as
    # Update.guest_message: one message, one reply, posted AS the bot.
    # Authorization is the admin list (main admin + designated admins)
    # via pega_ctl guest-answer; a stranger gets NO answerGuestQuery call
    # at all (silent — nothing appears in the chat). The answer is a
    # one-shot chat-completions call through the configured provider
    # (pega_ctl), NOT the agent loop — a guest query has no chat/session
    # for a turn, and continuity comes from the per-caller history
    # pega_ctl keeps in state. Guest Mode itself must be enabled by the
    # owner in @BotFather (bot settings Mini App -> Guest Mode ON);
    # without it Telegram never delivers guest messages.

    async def _on_guest_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = getattr(update, "guest_message", None)
        if msg is None or getattr(msg, "from_user", None) is None:
            return
        if not getattr(msg, "guest_query_id", None):
            return
        user_id = int(msg.from_user.id)
        text = (getattr(msg, "text", None) or "").strip()
        reply_to = getattr(msg, "reply_to_message", None)
        reply_to_text = ""
        if reply_to is not None:
            reply_to_text = (getattr(reply_to, "text", None) or "").strip()
        argv = ["guest-answer", "--user-id", str(user_id), "--text", text]
        if reply_to_text:
            argv += ["--reply-to-text", reply_to_text]
        result = await self._pega_run(argv, timeout=40.0)
        if result is None or not result.get("allowed", False):
            # pega_ctl unavailable OR unauthorized user: NO answerGuestQuery
            # call at all — nothing appears in the chat.
            return
        article = self._pega_guest_result(result)
        if article is None:
            return
        try:
            # Message.answer_guest_query (PTB 22.8 shortcut) posts the
            # single result AS the bot. Never sendMessage: the bot is
            # not a member of the guest chat and has no usable chat_id.
            await msg.answer_guest_query(article)
        except Exception as exc:  # noqa: BLE001 - guest answer must never crash ingress
            self.logger.debug("guest answer failed: {}", exc)

    @staticmethod
    def _pega_guest_result(result: dict[str, Any] | None) -> Any | None:
        \"\"\"Build the single InlineQueryResultArticle for a guest-answer verdict.\"\"\"
        if result is None or not result.get("allowed", False):
            # pega_ctl unavailable OR unauthorized user: no article.
            return None
        if result.get("hint"):
            body = str(result.get("reply") or "")
            return InlineQueryResultArticle(
                id="pega-guest-hint",
                title="پگا — سلام!",
                description="Ask Pega anything",
                input_message_content=InputTextMessageContent(body),
            )
        if result.get("ok") and result.get("answer"):
            answer = str(result["answer"])[:3500]
            title = (answer.split("\\n", 1)[0].strip() or "پگا")[:60]
            return InlineQueryResultArticle(
                id="pega-guest-answer",
                title=title,
                description=answer[:100],
                input_message_content=InputTextMessageContent(answer),
            )
        # no_model / provider_error / bad_key: one short article with the
        # (authorized-only) explanation pega_ctl already prepared.
        body = str(result.get("reply") or "")
        if not body:
            body = "الان نتونستم جواب بدم — یه لحظه دیگه دوباره امتحان کن."
        return InlineQueryResultArticle(
            id="pega-guest-note",
            title="پگا",
            description=body[:100],
            input_message_content=InputTextMessageContent(body),
        )

    async def _on_callback_query(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:"""


# ---------------------------------------------------------------------------
# Round 6 (2026-12-04) — VibeNest gateway crash-loop, round 5 did NOT fix it
# ---------------------------------------------------------------------------
# VibeNest Attempt 6179 (revision d11e5ab, the round-5 fix): the gateway
# STILL crash-loops every ~18 s with the identical error —
#   _rust_notify.WatchfilesRustInternalError: Error creating recommended
#   watcher: Too many open files (os error 24)
# The traceback proves force_polling=True reaches RustNotify, yet the
# Rust watcher is still constructed and still fails: watchfiles 1.3.0's
# awatch() ALWAYS builds a RustNotify watcher (main.py line ~257) and
# passes force_polling into it — the flag only changes how the Rust
# watcher behaves AFTER construction, it never skips the inotify
# creation that fails. So polling via watchfiles cannot fix this.
# Fix: replace watch_config_file with plain-asyncio mtime polling that
# never imports or touches watchfiles/inotify at all. 1 s polling is
# plenty fast for a config file, and Pega restarts the gateway itself
# whenever a model change lands (pega_ctl stages it in
# pending_config.json), so nothing depends on the watcher firing.
# The same failure would hit Wispbyte (shared host), so this fix covers
# both deploys.

_WATCHER_ANCHOR = """async def watch_config_file(config_path: Path, on_change: Callable[[], None]) -> None:
    \"\"\"Notify ``on_change`` after the configured file changes.\"\"\"
    target = config_path.resolve(strict=False)

    def is_config_file(_change: Change, changed_path: str) -> bool:
        return Path(changed_path).resolve(strict=False) == target

    async for _changes in awatch(
        target.parent,
        watch_filter=is_config_file,
        recursive=False,
    ):
        on_change()"""

# The whole round-5-patched function, as the legacy text: if the patch
# runs on an install that already has the round-5 force_polling change,
# migrate the whole function instead of failing on the missing anchor.
_WATCHER_R5_FUNCTION = """async def watch_config_file(config_path: Path, on_change: Callable[[], None]) -> None:
    \"\"\"Notify ``on_change`` after the configured file changes.\"\"\"
    target = config_path.resolve(strict=False)

    def is_config_file(_change: Change, changed_path: str) -> bool:
        return Path(changed_path).resolve(strict=False) == target

    async for _changes in awatch(
        target.parent,
        watch_filter=is_config_file,
        recursive=False,
        # PEGA round 5: shared-host containers exhaust the per-user
        # inotify instance limit, so RustNotify raises
        # WatchfilesRustInternalError "Too many open files (os error 24)"
        # and the gateway crash-loops. Polling needs no inotify FDs.
        force_polling=True,
    ):
        on_change()"""

_WATCHER_REPLACEMENT = """async def watch_config_file(config_path: Path, on_change: Callable[[], None]) -> None:
    \"\"\"Notify ``on_change`` after the configured file changes.

    PEGA round 6: plain-asyncio mtime polling — no watchfiles, no
    inotify. Shared-host containers (VibeNest, Wispbyte) exhaust the
    per-user inotify instance limit, so watchfiles' RustNotify raises
    WatchfilesRustInternalError "Too many open files (os error 24)" at
    gateway startup and the gateway crash-loops. watchfiles 1.3.0 builds
    its RustNotify watcher even with force_polling=True (round 5 proved
    that live on VibeNest), so only a watcher that never touches inotify
    works. 1 s polling is plenty fast for a config file, and Pega
    restarts the gateway itself whenever a model change lands.
    \"\"\"
    import asyncio

    target = config_path.resolve(strict=False)

    def _signature() -> tuple[float, int] | None:
        try:
            st = target.stat()
        except OSError:
            return None
        return (st.st_mtime, st.st_size)

    last = _signature()
    while True:
        await asyncio.sleep(1.0)
        now = _signature()
        if now != last:
            last = now
            on_change()"""

# ---------------------------------------------------------------------------
# Round 11 (2026-12-06) — one reply per trigger, Persian that stays Persian,
# real tables, real collapsibles, full rich palette
# ---------------------------------------------------------------------------
# Live test in kralop (2026-12-06 ~15:50): the user asked «پگا تو ویس
# اخرین اخبار ایران و جهان رو بگو» and Pega posted 8–9 separate reply
# messages for that ONE question: "Gate allows. Let me get the latest
# news." / "Let me pull concrete headlines." / "Let me grab concrete
# recent headlines from a couple of sources." / "I have enough current
# news. Let me generate the voice message." / the 00:30 voice / a caption
# / "The voice message with today's Iran & world news has been sent to
# the group." Only the voice was needed. Four more defects in the same
# test: the narration was in ENGLISH although he asked in Persian (and
# the Persian TTS was wrong); rich tables came out as EMPTY <pre> grids
# (borders only, no data); a long story was sent as plain long text, and
# a later attempt showed the literal strings "<blockquote expandable>"
# and "</blockquote>" VISIBLE in the message; and the rich palette was
# barely used.
#
# Root causes, each proven by reading the installed package:
#
# 1. THE 8–9 MESSAGES. The agent's text streams via AgentProgressHook
#    .on_stream -> StreamDeltaEvent -> TelegramChannel.send_delta. At
#    each tool-call boundary runner.py:553 calls hook.on_stream_end
#    (context, resuming=True); at the terminal response runner.py:830
#    calls it with resuming=should_continue. manager.py _send_stream_
#    event forwards resuming/merge_next to send_delta — but send_delta's
#    resuming parameter was UNUSED in its body. At every stream end with
#    merge_next=False, send_delta finalized the buffer (edited/created
#    the message) and popped it, so the NEXT text segment started a
#    brand-new _StreamBuf -> _start_legacy_stream created a NEW Telegram
#    message. Each "Let me…" narration segment (text before a tool call)
#    therefore became its own reply. The voice + caption + "has been
#    sent" confirmation are message-tool calls: MessageTool.execute sends
#    one OutboundMessage per call via bus.publish_outbound -> send();
#    and send() sends media FIRST (send_voice) and then msg.content as a
#    SEPARATE message — so one message-tool call with media+content
#    produces TWO Telegram messages. ProgressEvents (the "Let me…"
#    thoughts) also reach send() as visible text.
#    Fix (channel-side, not prompt-only): no Telegram message is created
#    while a stream is running; at an intermediate stream end
#    (resuming=True) the segment is DISCARDED; only the final end
#    (resuming=False) creates exactly ONE message. send() drops every
#    ProgressEvent; message-tool texts are HELD in a per-chat pending
#    buffer and only sent (the last one) if the turn ends with no final
#    streamed message; media-bearing message-tool calls send the media
#    with the text as caption and never a second text message; wizard
#    replies (render_as == "text") go through unchanged. Narration and
#    confirmation patterns ("Gate allows", "Let me …", "has been sent",
#    "فرستاده شد", "ارسال شد", "انجام شد") are dropped by a helper the
#    LLM cannot bypass.
#
# 2. ENGLISH + BROKEN PERSIAN. The gate already returns
#    {"language": "fa"} but the agent reads that JSON as a gate result
#    and ignores the bare key; the narration still came out English.
#    pega_ctl now also returns a "reply_in" sentence spelling the rule
#    out in words. The TTS path (pega_tts.py) picked its voice from the
#    --lang flag, which followed the turn's (English) language — so a
#    Persian question answered in English got an English voice. The TTS
#    now auto-detects the script of the text itself (Persian chars ->
#    fa-IR-DilaraNeural / Gemini Aoede), regardless of the flag.
#
# 3. EMPTY TABLES. The model emitted <pre> skeletons with only borders
#    because it had no data (no search call, or nothing returned) and
#    fabricated an empty grid. Fix: the pega-rich skill forbids empty
#    tables (fetch data first or say plainly you don't have it), and a
#    channel-side validator (_pega_strip_empty_tables) removes any
#    table with no letters/digits at all before sending.
#
# 4. VISIBLE <blockquote> TAGS. _markdown_to_telegram_html strips
#    markdown ">" quotes to plain text and then _escape_telegram_html
#    escapes ALL < and > — a model-emitted <blockquote expandable>
#    becomes visible literal "&lt;blockquote expandable&gt;". And
#    _start_legacy_stream's tail is sent as send_message(text=
#    _strip_md_block(tail)) with NO parse_mode, so the tags arrive
#    literally. Fix: the converter parks <blockquote> tags before
#    escaping and restores them as real HTML after formatting;
#    _strip_md_block strips them in the plain fallback; _split_telegram
#    _markdown never splits inside a blockquote (close at the cut,
#    reopen in the next chunk, mirroring the fenced-code logic); the
#    legacy tail is sent as HTML with a plain fallback on BadRequest;
#    unbalanced tags are closed by _pega_balance_blockquotes.
#
# 5. FULL PALETTE. workspace/skills/pega-rich/SKILL.md is rewritten to
#    the composer site's (https://rich.kral.cc.cd/) full capability set
#    with concrete when-to-use rules.

_RUNTIME_R11_HELPERS_ANCHOR = """        return content

    async def _remove_reaction(self, chat_id: str, message_id: int) -> None:"""

_RUNTIME_R11_HELPERS_REPLACEMENT = """        return content

    # -- PEGA round 11: one reply per trigger ------------------------------
    # The agent narrates its work ("Gate allows. Let me get the latest
    # news.", "Let me pull concrete headlines.", "The voice message has
    # been sent to the group.") and every narration segment becomes its
    # own Telegram message, because the streaming path finalizes a new
    # message at each tool-call boundary and the `message` tool sends one
    # message per call. These helpers are the channel-side guarantee:
    # intermediate text is dropped, empty tables are stripped, and a
    # delivery confirmation is never a second message. An LLM slip
    # cannot bypass them — they run in send()/send_delta, not in a
    # prompt.
    _PEGA_NARRATION_RES = (
        re.compile(r"gate allows", re.IGNORECASE),
        re.compile(r"\\blet me\\b", re.IGNORECASE),
    )
    _PEGA_CONFIRMATION_RES = (
        re.compile(r"has been sent", re.IGNORECASE),
        re.compile(r"\\bwas sent\\b", re.IGNORECASE),
        re.compile(r"فرستاده شد|ارسال شد|انجام شد|فرستادم"),
    )

    @staticmethod
    def _pega_is_narration_or_confirmation(text: str) -> bool:
        \"\"\"True when the whole text is work narration, not an answer.

        "Let me pull concrete headlines." / "Gate allows. Let me get the
        latest news." / "The voice message … has been sent to the group."
        are all narration/confirmation — the user asked for the result,
        not a running commentary. Only short texts count: a real answer
        is longer than 300 chars, or never matches these patterns.
        \"\"\"
        clean = (text or "").strip()
        if not clean or len(clean) > 300:
            return False
        return any(
            rx.search(clean)
            for rx in (
                TelegramChannel._PEGA_NARRATION_RES
                + TelegramChannel._PEGA_CONFIRMATION_RES
            )
        )

    @staticmethod
    def _pega_strip_empty_tables(content: str) -> str:
        \"\"\"Drop tables that carry no data — an empty grid is never sent.

        A table is empty when it has no letters or digits at all: only
        borders, dashes and spaces (the model emits bare <pre> grids or
        markdown |---|---| skeletons when it has no data). A table WITH
        data is left untouched.
        \"\"\"
        if not content:
            return content
        word = re.compile(r"[\\w\\u0600-\\u06FF]")

        def _has_data(block: str) -> bool:
            return word.search(block) is not None

        def _pre_sub(m: re.Match[str]) -> str:
            return m.group(0) if _has_data(m.group(1)) else ""

        content = re.sub(r"<pre>(.*?)</pre>", _pre_sub, content, flags=re.DOTALL)

        def _fence_sub(m: re.Match[str]) -> str:
            return m.group(0) if _has_data(m.group(1)) else ""

        content = re.sub(r"```[^\\n]*\\n(.*?)```", _fence_sub, content, flags=re.DOTALL)

        lines = content.split("\\n")
        out: list[str] = []
        i = 0
        while i < len(lines):
            if re.match(r"^\\s*\\|.*\\|\\s*$", lines[i]):
                j = i
                run: list[str] = []
                while j < len(lines) and re.match(r"^\\s*\\|.*\\|\\s*$", lines[j]):
                    run.append(lines[j])
                    j += 1
                if _has_data("\\n".join(run)):
                    out.extend(run)
                i = j
            else:
                out.append(lines[i])
                i += 1
        content = "\\n".join(out)
        content = re.sub(r"\\n{3,}", "\\n\\n", content)
        # Removing a table must not leave a dangling blank line where
        # the table was.
        return content.strip()

    @staticmethod
    def _pega_balance_blockquotes(content: str) -> str:
        \"\"\"Balance <blockquote> tags the model left open.

        An unclosed tag makes the whole send fail HTML parsing, and the
        plain fallback then shows the tags as literal text. Append the
        missing closers; strip stray closers with no opener.
        \"\"\"
        if not content:
            return content
        opens = len(re.findall(r"<blockquote( expandable)?>", content))
        closes = content.count("</blockquote>")
        if opens > closes:
            content = content.rstrip() + "</blockquote>" * (opens - closes)
        elif closes > opens:
            for _ in range(closes - opens):
                idx = content.rfind("</blockquote>")
                content = content[:idx] + content[idx + len("</blockquote>"):]
        return content

    def _pega_turn_state(self, chat_id: str) -> dict[str, Any]:
        \"\"\"Per-chat turn state: media delivered + held message-tool texts.

        A turn's message-tool calls are held here until the streamed
        final message arrives; if no final message comes, the last held
        text is the safety net so the turn is never silent.
        \"\"\"
        turns = getattr(self, "_pega_turns", None)
        if turns is None:
            turns = self._pega_turns = {}
        state = turns.get(chat_id)
        if state is None:
            state = turns[chat_id] = {"media_sent": False, "pending_texts": []}
        return state

    async def _pega_flush_pending_texts(
        self,
        chat_id: int,
        reply_params: ReplyParameters | None,
        thread_kwargs: dict[str, int] | None,
    ) -> bool:
        \"\"\"Send the last held message-tool text, if any is a real answer.

        Called at turn end when no final streamed message was sent, so a
        turn never vanishes. Narration/confirmation texts are skipped.
        \"\"\"
        turn = self._pega_turn_state(str(chat_id))
        pending = turn.get("pending_texts") or []
        turn["pending_texts"] = []
        for text in reversed(pending):
            if self._pega_is_narration_or_confirmation(text):
                continue
            await self._send_text(
                chat_id, text, reply_params, thread_kwargs=thread_kwargs,
            )
            return True
        return False

    @staticmethod
    def _pega_media_caption(content: str) -> str | None:
        \"\"\"Turn a message-tool text into a media caption (HTML, <=1024).

        Returns None when the text is narration/confirmation (a caption
        that only says the file was sent is noise), empty, or becomes
        empty after stripping empty tables. The caption is the media's
        only text — never a second message.
        \"\"\"
        text = (content or "").strip()
        if not text or TelegramChannel._pega_is_narration_or_confirmation(text):
            return None
        text = TelegramChannel._pega_strip_empty_tables(text)
        text = TelegramChannel._pega_balance_blockquotes(text)
        if not text.strip():
            return None
        if len(text) > 900:
            text = text[:900].rsplit(" ", 1)[0] + "…"
        html = _markdown_to_telegram_html(text)
        if len(html) > 1024:
            html = _escape_telegram_html(text[:900])
        return html or None

    async def _remove_reaction(self, chat_id: str, message_id: int) -> None:"""

# E1: send() — ProgressEvents (thoughts / "Let me …" narration) are never
# chat messages. The manager already drops tool hints (sendToolHints is
# false), but a thought/reasoning ProgressEvent still reaches send() as
# visible text.
_RUNTIME_R11_SEND_HEAD_ANCHOR = """        progress_event = msg.event if isinstance(msg.event, ProgressEvent) else None

        if progress_event is None:"""

_RUNTIME_R11_SEND_HEAD_REPLACEMENT = """        progress_event = msg.event if isinstance(msg.event, ProgressEvent) else None

        # PEGA round 11: progress/thought events are never chat messages.
        # The manager already drops tool hints (sendToolHints is false),
        # but a thought/reasoning ProgressEvent still reaches send() as
        # visible text — drop it at this last exit.
        if progress_event is not None:
            self.logger.debug("pega: dropping progress event, never a chat message")
            return

        if progress_event is None:"""

# E2: send() — message-tool calls are HELD, not sent. A message-tool
# text-only call is intermediate narration in the agent's turn (the real
# answer comes as the final streamed message); a media call's text
# becomes the media caption (E3) and nothing more. Wizard/system
# replies (render_as == "text") go through unchanged.
_RUNTIME_R11_SEND_ROUTE_ANCHOR = """            if _pega_content is None:
                self.logger.warning(
                    "pega: dropping internal outbound text: {}", (msg.content or "")[:300]
                )
                return"""

_RUNTIME_R11_SEND_ROUTE_REPLACEMENT = """            if _pega_content is None:
                self.logger.warning(
                    "pega: dropping internal outbound text: {}", (msg.content or "")[:300]
                )
                return
            # PEGA round 11: one reply per trigger. A `message`-tool call
            # is not the answer — the answer is the final streamed
            # message. Hold text-only calls in the per-chat pending
            # buffer; they are dropped when the final message arrives,
            # and only the last one is sent if the turn ends with no
            # final message (see _pega_flush_pending_texts). A media
            # call's text already went out as the media caption (below),
            # so there is nothing more to send. Wizard/system replies
            # (render_as == "text") are NOT message-tool calls and pass
            # through unchanged.
            if msg.metadata.get("render_as") != "text":
                if msg.media:
                    self._pega_turn_state(str(chat_id))["media_sent"] = True
                else:
                    self._pega_turn_state(str(chat_id))["pending_texts"].append(_pega_content)
                    self.logger.debug("pega: holding message-tool text for turn end")
                return"""

# E3: send() — a message-tool media send carries its text as the media
# caption, not as a second message. (The old code sent the media, then
# fell through to the content block and sent the text separately.)
_RUNTIME_R11_MEDIA_CAPTION_ANCHOR = """                media_bytes = Path(media_path).read_bytes()
                filename = Path(media_path).name
                send_kwargs = {param: media_bytes, "filename": filename}
                await self._call_with_retry(
                    sender,
                    chat_id=chat_id,
                    reply_parameters=reply_params,
                    **thread_kwargs,
                    **extra,
                    **send_kwargs,
                )"""

_RUNTIME_R11_MEDIA_CAPTION_REPLACEMENT = """                media_bytes = Path(media_path).read_bytes()
                filename = Path(media_path).name
                send_kwargs = {param: media_bytes, "filename": filename}
                # PEGA round 11: a message-tool media send carries its
                # text as the media caption, not as a second message.
                # Wizard/system replies (render_as == "text") never have
                # media, so this only fires for agent tool sends.
                _pega_caption = None
                if msg.metadata.get("render_as") != "text" and msg.content:
                    _pega_caption = self._pega_media_caption(msg.content)
                if _pega_caption:
                    send_kwargs["caption"] = _pega_caption
                    send_kwargs["parse_mode"] = "HTML"
                try:
                    await self._call_with_retry(
                        sender,
                        chat_id=chat_id,
                        reply_parameters=reply_params,
                        **thread_kwargs,
                        **extra,
                        **send_kwargs,
                    )
                except BadRequest:
                    # A bad caption (e.g. an unbalanced tag) must not
                    # fail the media itself — resend without a caption.
                    send_kwargs.pop("caption", None)
                    send_kwargs.pop("parse_mode", None)
                    await self._call_with_retry(
                        sender,
                        chat_id=chat_id,
                        reply_parameters=reply_params,
                        **thread_kwargs,
                        **extra,
                        **send_kwargs,
                    )"""

# D: send_delta — delay creation: no Telegram message is created while
# the stream is still running. The old code created (and edited) a live
# message on the first delta, so every intermediate segment became a
# visible message.
_RUNTIME_R11_STREAM_DELAY_ANCHOR = """        if buf.message_id is None and buf.draft_id is None:
            try:
                if rich_draft_allowed and len(buf.text) <= TELEGRAM_RICH_MAX_LEN:
                    buf.draft_id = self._new_rich_draft_id()
                    if not await self._try_send_rich_draft(
                        int_chat_id,
                        buf.draft_id,
                        buf.text,
                        stream_thread_kwargs,
                    ):
                        buf.draft_id = None
                if buf.draft_id is None:
                    await self._start_legacy_stream(
                        int_chat_id, buf, stream_thread_kwargs, reply_params,
                    )
                buf.last_edit = now
            except Exception as e:
                self.logger.warning("Stream initial send failed: {}", e)
                raise"""

_RUNTIME_R11_STREAM_DELAY_REPLACEMENT = """        if buf.message_id is None and buf.draft_id is None:
            # PEGA round 11: no Telegram message is created while the
            # stream is still running. The old code created (and edited)
            # a live message on the first delta — so every intermediate
            # segment (work narration before a tool call) became a
            # visible message. The text only becomes a message at the
            # final stream end (below). Just keep the buffer.
            # (The overflow flush in the else branch is now unreachable:
            # no message/draft ever exists mid-stream, so a long answer
            # accumulates in the buffer and is chunked at stream end.)
            buf.last_edit = now"""

# S: send_delta — stream end: intermediate segments are discarded, the
# final segment creates exactly ONE message. This replaces the whole
# post-round-8 stream-end block (rich persist + HTML edit finalization).
_RUNTIME_R11_STREAM_END_ANCHOR = """        if stream_end:
            buf = self._stream_bufs.get(chat_id)
            if not buf or not buf.text or (buf.message_id is None and buf.draft_id is None):
                return
            if stream_id is not None and buf.stream_id is not None and buf.stream_id != stream_id:
                return
            self._stop_typing(chat_id)
            if reply_to_message_id := meta.get("message_id"):
                with suppress(ValueError):
                    await self._remove_reaction(chat_id, int(reply_to_message_id))
            thread_kwargs: dict[str, int] = {}
            if message_thread_id := meta.get("message_thread_id"):
                thread_kwargs["message_thread_id"] = message_thread_id
            raw_text = buf.text

            if buf.draft_id is not None:
                rich_chunks = _split_telegram_markdown(raw_text, TELEGRAM_RICH_MAX_LEN)
                for index, rich_chunk in enumerate(rich_chunks):
                    if self._rich_streaming_enabled() and await self._try_send_stream_rich(
                        int_chat_id, rich_chunk, thread_kwargs, reply_params,
                    ):
                        buf.text = "\\n".join(rich_chunks[index + 1:])
                        continue
                    legacy_chunks = [
                        chunk
                        for remaining in rich_chunks[index:]
                        for chunk in _split_telegram_markdown(remaining, TELEGRAM_MAX_MESSAGE_LEN)
                    ]
                    for legacy_index, legacy_chunk in enumerate(legacy_chunks):
                        await self._send_text(
                            int_chat_id, legacy_chunk, thread_kwargs=thread_kwargs,
                        )
                        buf.text = "\\n".join(legacy_chunks[legacy_index + 1:])
                    break
                self._stream_bufs.pop(chat_id, None)
                return

            # Group chats and streams that rejected drafts keep the established
            # HTML/plain finalization path. Native rich drafts are private-only.
            html_chunks = _split_telegram_markdown_html(raw_text, TELEGRAM_HTML_MAX_LEN)
            primary_html = html_chunks[0]
            extra_html_chunks = html_chunks[1:]
            try:
                await self._call_with_retry(
                    app.bot.edit_message_text,
                    chat_id=int_chat_id, message_id=buf.message_id,
                    text=primary_html, parse_mode="HTML",
                )
            except BadRequest as e:
                if self._is_not_modified_error(e):
                    self.logger.debug("Final stream edit already applied for {}", chat_id)
                    self._stream_bufs.pop(chat_id, None)
                    return
                self.logger.debug("Final stream edit failed (HTML), trying plain: {}", e)
                primary_plain = (
                    split_message(raw_text, TELEGRAM_MAX_MESSAGE_LEN)[0]
                    if len(raw_text) > TELEGRAM_MAX_MESSAGE_LEN
                    else raw_text
                )
                try:
                    await self._call_with_retry(
                        app.bot.edit_message_text,
                        chat_id=int_chat_id, message_id=buf.message_id,
                        text=primary_plain,
                    )
                except Exception as e2:
                    if self._is_not_modified_error(e2):
                        self.logger.debug("Final stream plain edit already applied for {}", chat_id)
                    else:
                        self.logger.warning("Final stream edit failed: {}", e2)
                        raise
            for extra_html_chunk in extra_html_chunks:
                try:
                    await self._call_with_retry(
                        app.bot.send_message,
                        chat_id=int_chat_id, text=extra_html_chunk,
                        parse_mode="HTML",
                        reply_parameters=reply_params,
                        **thread_kwargs,
                    )
                except Exception:
                    await self._send_text(
                        int_chat_id,
                        extra_html_chunk,
                        reply_params,
                        thread_kwargs=thread_kwargs,
                    )
            self._stream_bufs.pop(chat_id, None)
            return"""

_RUNTIME_R11_STREAM_END_REPLACEMENT = """        if stream_end:
            # PEGA round 11: one reply per trigger. The old code finalized
            # the buffered segment into a message at EVERY stream end
            # with merge_next=False — and the runner calls on_stream_end
            # with resuming=True at each tool-call boundary (runner.py:
            # 553), so every "Let me…" narration segment before a tool
            # call became its own visible reply (8–9 messages for one
            # question). Now an intermediate end (resuming=True) DISCARDs
            # the segment (it is work narration, never an answer); only
            # the FINAL end (resuming=False) creates exactly one message.
            # Known limitation: the terminal response can also arrive
            # with resuming=True when injected follow-up messages exist
            # (runner.py:830) — that segment is discarded too; the
            # follow-up turn produces the answer. Rare for Pega.
            buf = self._stream_bufs.get(chat_id)
            if stream_id is not None and buf is not None and buf.stream_id is not None and buf.stream_id != stream_id:
                return
            self._stop_typing(chat_id)
            if reply_to_message_id := meta.get("message_id"):
                with suppress(ValueError):
                    await self._remove_reaction(chat_id, int(reply_to_message_id))
            thread_kwargs: dict[str, int] = {}
            if message_thread_id := meta.get("message_thread_id"):
                thread_kwargs["message_thread_id"] = message_thread_id
            raw_text = buf.text if buf else ""
            turn = self._pega_turn_state(chat_id)
            self._stream_bufs.pop(chat_id, None)
            if resuming:
                # Intermediate segment (tool-call boundary): narration
                # only. Discard it — the agent's real answer comes later.
                self.logger.debug("pega: dropping intermediate stream segment ({} chars)", len(raw_text))
                return
            # Final segment: the turn ends here.
            raw_text = self._pega_strip_empty_tables(raw_text)
            raw_text = self._pega_balance_blockquotes(raw_text)
            if turn.get("media_sent") and self._pega_is_narration_or_confirmation(raw_text):
                # The media IS the answer (e.g. the voice message); a
                # "has been sent" confirmation would be a second message.
                getattr(self, "_pega_turns", {}).pop(chat_id, None)
                self.logger.debug("pega: dropping confirmation-only final text after media")
                return
            if not raw_text.strip():
                # Nothing left after stripping — fall back to any held
                # message-tool text so the turn is not silent. The flush
                # reads the turn state, so the pop must come AFTER it.
                await self._pega_flush_pending_texts(int_chat_id, reply_params, thread_kwargs)
                getattr(self, "_pega_turns", {}).pop(chat_id, None)
                return
            # The final message exists: held message-tool texts are
            # intermediate narration and are discarded with the turn.
            getattr(self, "_pega_turns", {}).pop(chat_id, None)
            if self._rich_streaming_enabled() and meta.get("is_group") is False:
                # Private chats: persist via sendRichMessage (native rich
                # rendering), as before — but now creating the message
                # instead of editing a live draft.
                rich_chunks = _split_telegram_markdown(raw_text, TELEGRAM_RICH_MAX_LEN)
                for index, rich_chunk in enumerate(rich_chunks):
                    if await self._try_send_stream_rich(
                        int_chat_id, rich_chunk, thread_kwargs, reply_params,
                    ):
                        continue
                    legacy_chunks = [
                        chunk
                        for remaining in rich_chunks[index:]
                        for chunk in _split_telegram_markdown(remaining, TELEGRAM_MAX_MESSAGE_LEN)
                    ]
                    for legacy_chunk in legacy_chunks:
                        await self._send_text(
                            int_chat_id, legacy_chunk, reply_params, thread_kwargs=thread_kwargs,
                        )
                    break
                return
            # Group chats: create ONE message with the final text (the
            # buffer was never made visible while streaming, so there is
            # nothing to edit — send fresh). Only the first chunk carries
            # reply_parameters (round 8 invariant: the answer quotes the
            # trigger message).
            html_chunks = _split_telegram_markdown_html(raw_text, TELEGRAM_HTML_MAX_LEN)
            for index, html_chunk in enumerate(html_chunks):
                try:
                    await self._call_with_retry(
                        app.bot.send_message,
                        chat_id=int_chat_id, text=html_chunk,
                        parse_mode="HTML",
                        reply_parameters=reply_params if index == 0 else None,
                        **thread_kwargs,
                    )
                except Exception:
                    await self._send_text(
                        int_chat_id,
                        html_chunk,
                        reply_params if index == 0 else None,
                        thread_kwargs=thread_kwargs,
                    )
            return"""

# T: _start_legacy_stream tail — the tail chunk is sent as HTML (so a
# <blockquote expandable> renders as a real collapsible quote), with a
# plain-text fallback on BadRequest. The old code sent it with NO
# parse_mode, so the tags arrived as literal text.
_RUNTIME_R11_LEGACY_TAIL_ANCHOR = """        tail = chunks[-1][0]
        sent = await self._call_with_retry(
            app.bot.send_message,
            chat_id=chat_id,
            text=_strip_md_block(tail),
            reply_parameters=reply_params,
            **thread_kwargs,
        )"""

_RUNTIME_R11_LEGACY_TAIL_REPLACEMENT = """        tail = chunks[-1][0]
        # PEGA round 11: send the tail as HTML so a <blockquote
        # expandable> renders as a real collapsible quote; the old code
        # sent it with NO parse_mode, so the tags arrived as literal
        # text. Plain fallback on BadRequest (e.g. an unbalanced tag the
        # converter could not save).
        try:
            sent = await self._call_with_retry(
                app.bot.send_message,
                chat_id=chat_id,
                text=_markdown_to_telegram_html(tail),
                parse_mode="HTML",
                reply_parameters=reply_params,
                **thread_kwargs,
            )
        except BadRequest:
            sent = await self._call_with_retry(
                app.bot.send_message,
                chat_id=chat_id,
                text=_strip_md_block(tail),
                reply_parameters=reply_params,
                **thread_kwargs,
            )"""

# F1/F2: _markdown_to_telegram_html — park <blockquote> tags before
# escaping (escaping would turn them into visible "&lt;blockquote…&gt;")
# and restore them as real HTML after formatting; the inner text still
# goes through the normal bold/italic/link passes.
_RUNTIME_R11_BQ_CONVERTER_ANCHOR = """    text = re.sub(r'^>\\s*(.*)$', r'\\1', text, flags=re.MULTILINE)

    text = _escape_telegram_html(text)"""

_RUNTIME_R11_BQ_CONVERTER_REPLACEMENT = """    text = re.sub(r'^>\\s*(.*)$', r'\\1', text, flags=re.MULTILINE)

    # PEGA round 11: <blockquote> written by the model is real Telegram
    # HTML, not literal text. Park the tags before escaping (escaping
    # would turn them into visible "&lt;blockquote…&gt;") — the inner
    # text still goes through the normal formatting passes below.
    text = text.replace("<blockquote expandable>", "\\x00BQO\\x00")
    text = text.replace("<blockquote>", "\\x00BQP\\x00")
    text = text.replace("</blockquote>", "\\x00BQC\\x00")

    text = _escape_telegram_html(text)"""

_RUNTIME_R11_BQ_RESTORE_ANCHOR = """    text = text.replace('⟪B⟫', '<b>').replace('⟪/B⟫', '</b>')

    return text"""

_RUNTIME_R11_BQ_RESTORE_REPLACEMENT = """    text = text.replace('⟪B⟫', '<b>').replace('⟪/B⟫', '</b>')

    # PEGA round 11: restore the parked blockquote tags as real HTML.
    text = text.replace("\\x00BQO\\x00", "<blockquote expandable>")
    text = text.replace("\\x00BQP\\x00", "<blockquote>")
    text = text.replace("\\x00BQC\\x00", "</blockquote>")

    return text"""

# F2: _strip_md_block — strip blockquote tags in the plain-text fallback,
# otherwise they leak as literal "<blockquote expandable>" text.
_RUNTIME_R11_STRIP_MD_ANCHOR = """def _strip_md_block(text: str) -> str:
    text = _replace_fenced_code(text, lambda code: code)
    text = re.sub(r'^#{1,6}\\s+(.+)$', r'\\1', text, flags=re.MULTILINE)
    text = re.sub(r'^>\\s*(.*)$', r'\\1', text, flags=re.MULTILINE)"""

_RUNTIME_R11_STRIP_MD_REPLACEMENT = """def _strip_md_block(text: str) -> str:
    text = _replace_fenced_code(text, lambda code: code)
    text = re.sub(r'^#{1,6}\\s+(.+)$', r'\\1', text, flags=re.MULTILINE)
    text = re.sub(r'^>\\s*(.*)$', r'\\1', text, flags=re.MULTILINE)
    # PEGA round 11: strip blockquote tags in the plain-text fallback —
    # otherwise they leak as literal "<blockquote expandable>" text.
    text = re.sub(r"</?blockquote( expandable)?>", "", text)"""

# F3: _split_telegram_markdown — never split inside a <blockquote>:
# close it at the cut and reopen it in the next chunk, so every chunk
# is balanced HTML (mirrors the existing fenced-code logic above it).
_RUNTIME_R11_SPLIT_MD_ANCHOR = """        chunks.append(content[:pos])
        content = content[pos:].lstrip()
    return chunks"""

_RUNTIME_R11_SPLIT_MD_REPLACEMENT = """        # PEGA round 11: never split inside an HTML tag, and never split
        # inside a <blockquote> — close it at the cut and reopen it in
        # the next chunk, so every chunk is balanced HTML. A tag that
        # straddles the cut is invisible to find()/rfind() with end=pos
        # (they only match substrings fully contained before pos), so
        # the checks below never bound the search by pos — they search
        # from the opening tag forward and compare the found start
        # against pos instead. Three blockquote cases: (1) the cut is
        # inside the opening tag; (2) the cut is inside the closing
        # tag; (3) the cut is in the body with the tag open.
        # Never split inside ANY tag: if the cut lands between a "<"
        # and its ">", push it to just after the ">". (A bare "<" is
        # escaped to &lt; before it reaches here, so a raw "<" is a tag
        # start; the 30-char cap keeps a literal "<" from dragging the
        # cut far away — "<blockquote expandable>" is 23 chars.)
        _lt = content.rfind("<", 0, pos)
        if _lt >= 0 and content.find(">", _lt, pos) < 0:
            _gt = content.find(">", _lt)
            if 0 < _gt - _lt <= 30:
                pos = _gt + 1
        _bq_start = content.rfind("<blockquote", 0, pos)
        if _bq_start >= 0:
            _bq_tag_end = content.find(">", _bq_start, pos)
            _bq_closed = content.find("</blockquote>", _bq_start, pos)
            if _bq_closed < 0:
                # Case 1: the cut landed inside the opening tag itself
                # (its ">" is at or beyond pos — pos can be the space
                # inside "<blockquote expandable>"). Push the cut to
                # just after the tag's ">".
                if _bq_tag_end < 0:
                    _bq_tag_end = content.find(">", _bq_start)
                    if _bq_tag_end < 0:
                        # No ">" anywhere after the tag start — a bare
                        # "<blockquote" with no closing bracket. Malformed
                        # input; fall through to the normal cut.
                        pass
                    else:
                        pos = _bq_tag_end + 1
                if _bq_tag_end >= 0:
                    _bq_tag = (
                        "<blockquote expandable>"
                        if content[_bq_start:_bq_tag_end + 1].startswith("<blockquote expandable")
                        else "<blockquote>"
                    )
                    # The reopened tag (+ newline) is re-added to the
                    # remainder, so the cut must consume MORE than that
                    # — otherwise the remainder is no shorter and the
                    # loop rebuilds the identical content forever. Push
                    # a too-early cut forward past the tag.
                    if pos <= len(_bq_tag) + 1:
                        pos = max(max_len, len(_bq_tag) + 2)
                    # Case 2: the closing tag may straddle the
                    # (possibly pushed) cut. Find the FIRST close after
                    # the opening tag (unbounded — a bound search cannot
                    # see a straddling tag). If it starts before pos it
                    # must extend beyond pos (a complete close before
                    # pos would already have made _bq_closed >= 0), so
                    # extend the cut to just after it and take the
                    # normal cut: the chunk is already balanced, and
                    # closing/reopening here would slice the tag in half.
                    _close_start = content.find("</blockquote", _bq_start)
                    if _close_start >= 0 and _close_start < pos and _close_start + len("</blockquote>") > pos:
                        pos = _close_start + len("</blockquote>")
                    else:
                        _bq_closed = content.find("</blockquote>", _bq_start, pos)
                        if _bq_closed < 0:
                            # Case 3: cut inside the body, tag still open.
                            chunks.append(content[:pos] + "\\n</blockquote>")
                            content = f"{_bq_tag}\\n{content[pos:].lstrip()}"
                            continue

        chunks.append(content[:pos])
        content = content[pos:].lstrip()
    return chunks"""


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def _nanobot_dir() -> Path:
    import nanobot

    version = getattr(nanobot, "__version__", None)
    if version != EXPECTED_VERSION:
        raise SystemExit(
            f"PATCH FAILED: installed nanobot version is {version!r}, "
            f"expected {EXPECTED_VERSION!r}. Refusing to patch."
        )
    return Path(nanobot.__file__).resolve().parent


def main() -> int:
    base = _nanobot_dir()
    here = Path(__file__).resolve().parent
    results: list[str] = []

    # 1. Install the /pegamodel handler module next to builtin.py.
    handler_src = here / "nanobot_pega_commands.py"
    handler_dst = base / "command" / "pega_commands.py"
    if not handler_src.exists():
        raise SystemExit(f"PATCH FAILED: handler module missing: {handler_src}")
    if not handler_dst.exists() or handler_dst.read_bytes() != handler_src.read_bytes():
        handler_dst.write_bytes(handler_src.read_bytes())
        results.append(f"installed: {handler_dst}")
    else:
        results.append(f"already installed: {handler_dst}")

    # 2. Telegram channel patches.
    rt = base / "channels" / "telegram" / "runtime.py"
    results.append(_apply(rt, _RUNTIME_IMPORTS_ANCHOR, _RUNTIME_IMPORTS_REPLACEMENT, "telegram imports (json/os/subprocess/sys)"))
    results.append(_apply(rt, _RUNTIME_BOT_COMMANDS_ANCHOR, _RUNTIME_BOT_COMMANDS_REPLACEMENT, "BOT_COMMANDS -> Pega only"))
    results.append(_apply(rt, _RUNTIME_BUS_RE_ANCHOR, _RUNTIME_BUS_RE_REPLACEMENT, "bus command regex -> model|pegamodel only"))
    results.append(_apply(rt, _RUNTIME_DEDICATED_RE_ANCHOR, _RUNTIME_DEDICATED_RE_REPLACEMENT, "dedicated command regex neutralized"))
    results.append(_apply(rt, _RUNTIME_START_ANCHOR, _RUNTIME_START_REPLACEMENT, "_on_start gated + Pega greeting", legacy_replacement=_RUNTIME_START_LEGACY_REPLACEMENT))
    results.append(_apply(rt, _RUNTIME_HELP_ANCHOR, _RUNTIME_HELP_REPLACEMENT, "_on_help gated + Pega help"))
    results.append(_apply(rt, _RUNTIME_FORWARD_ANCHOR, _RUNTIME_FORWARD_REPLACEMENT, "_process_forward_command gated"))
    results.append(_apply(rt, _RUNTIME_PREGATE_ANCHOR, _RUNTIME_PREGATE_REPLACEMENT, "_process_message_update pre-gate", also_applied=(_RUNTIME_GATE_FAILCLOSED_REPLACEMENT,)))
    results.append(_apply(rt, _RUNTIME_CALLBACK_ANCHOR, _RUNTIME_CALLBACK_REPLACEMENT, "_on_callback_query gated + wizard buttons"))
    results.append(_apply(rt, _RUNTIME_WIZARD_TEXT_ANCHOR, _RUNTIME_WIZARD_TEXT_REPLACEMENT, "_process_message_update wizard-text interception"))
    results.append(_apply(rt, _RUNTIME_SEND_ANCHOR, _RUNTIME_SEND_REPLACEMENT, "send(): keep agent reactions"))
    results.append(_apply(rt, _RUNTIME_HELPERS_ANCHOR, _RUNTIME_HELPERS_REPLACEMENT, "pega gate helpers", legacy_replacement=_RUNTIME_HELPERS_R2, also_applied=(_RUNTIME_GATE_TIMEOUT_REPLACEMENT,)))
    # Round 4: fail-closed pre-gate, longer gate timeout, outbound sanitizer.
    results.append(_apply(rt, _RUNTIME_GATE_FAILCLOSED_ANCHOR, _RUNTIME_GATE_FAILCLOSED_REPLACEMENT, "pre-gate fail-closed for groups"))
    results.append(_apply(rt, _RUNTIME_GATE_TIMEOUT_ANCHOR, _RUNTIME_GATE_TIMEOUT_REPLACEMENT, "gate timeout 10s -> 25s"))
    results.append(_apply(rt, _RUNTIME_SANITIZER_ANCHOR, _RUNTIME_SANITIZER_REPLACEMENT, "Pega outbound sanitizer"))
    results.append(_apply(rt, _RUNTIME_SEND_SANITIZE_ANCHOR, _RUNTIME_SEND_SANITIZE_REPLACEMENT, "send(): sanitize outbound text", also_applied=(_RUNTIME_R11_SEND_ROUTE_REPLACEMENT,)))
    # Round 8: streamed answers must be real Telegram replies (the stream
    # path never built ReplyParameters, so group answers had no quote).
    results.append(_apply(rt, _RUNTIME_STREAM_REPLY_HEAD_ANCHOR, _RUNTIME_STREAM_REPLY_HEAD_REPLACEMENT, "send_delta: build reply_params from trigger message"))
    results.append(_apply(rt, _RUNTIME_LEGACY_STREAM_ANCHOR, _RUNTIME_LEGACY_STREAM_REPLACEMENT, "legacy stream start replies to trigger", also_applied=(_RUNTIME_R11_LEGACY_TAIL_REPLACEMENT,)))
    results.append(_apply(rt, _RUNTIME_STREAM_INITIAL_ANCHOR, _RUNTIME_STREAM_INITIAL_REPLACEMENT, "stream initial send passes reply_params", also_applied=(_RUNTIME_R11_STREAM_DELAY_REPLACEMENT,)))
    results.append(_apply(rt, _RUNTIME_STREAM_DRAFT_FALLBACK_ANCHOR, _RUNTIME_STREAM_DRAFT_FALLBACK_REPLACEMENT, "stream draft fallback passes reply_params"))
    results.append(_apply(rt, _RUNTIME_STREAM_END_EXTRA_ANCHOR, _RUNTIME_STREAM_END_EXTRA_REPLACEMENT, "stream-end extra chunks pass reply_params", also_applied=(_RUNTIME_R11_STREAM_END_REPLACEMENT,)))
    results.append(_apply(rt, _RUNTIME_STREAM_RICH_ANCHOR, _RUNTIME_STREAM_RICH_REPLACEMENT, "stream rich persist accepts reply_params"))
    results.append(_apply(rt, _RUNTIME_STREAM_RICH_PERSIST_ANCHOR, _RUNTIME_STREAM_RICH_PERSIST_REPLACEMENT, "stream-end rich persist passes reply_params", also_applied=(_RUNTIME_R11_STREAM_END_REPLACEMENT,)))
    # Round 9: Telegram inline mode (Vega-style) — nanobot has no
    # InlineQueryHandler at all, so the channel gets one, "inline_query"
    # joins allowed_updates, and the handler answers via pega_ctl.
    results.append(_apply(rt, _RUNTIME_INLINE_TELEGRAM_IMPORT_ANCHOR, _RUNTIME_INLINE_TELEGRAM_IMPORT_REPLACEMENT, "telegram imports + InlineQueryResultArticle/InputTextMessageContent"))
    results.append(_apply(rt, _RUNTIME_INLINE_EXT_IMPORT_ANCHOR, _RUNTIME_INLINE_EXT_IMPORT_REPLACEMENT, "telegram.ext imports + InlineQueryHandler"))
    results.append(_apply(rt, _RUNTIME_INLINE_HANDLERS_ANCHOR, _RUNTIME_INLINE_HANDLERS_REPLACEMENT, "inline query handler registered + allowed_updates", also_applied=(_RUNTIME_GUEST_ALLOWED_KEYBOARDS_REPLACEMENT, _RUNTIME_GUEST_ALLOWED_NOKEYBOARDS_REPLACEMENT)))
    results.append(_apply(rt, _RUNTIME_INLINE_METHODS_ANCHOR, _RUNTIME_INLINE_METHODS_REPLACEMENT, "inline mode handlers (_on_inline_query + _pega_inline_results)", also_applied=(_RUNTIME_GUEST_METHODS_REPLACEMENT,)))
    # Round 10: Telegram Guest Mode (Bot API 10.0) — @mentions in chats
    # the bot is NOT a member of arrive as Update.guest_message. The
    # handler is registered FIRST (a guest update's effective_message IS
    # the guest message, so the normal handlers would match it), and
    # "guest_message" joins allowed_updates (post-round-9 text).
    results.append(_apply(rt, _RUNTIME_GUEST_REGISTER_ANCHOR, _RUNTIME_GUEST_REGISTER_REPLACEMENT, "guest handler registered first"))
    results.append(_apply(rt, _RUNTIME_GUEST_ALLOWED_KEYBOARDS_ANCHOR, _RUNTIME_GUEST_ALLOWED_KEYBOARDS_REPLACEMENT, "allowed_updates + guest_message (keyboards)"))
    results.append(_apply(rt, _RUNTIME_GUEST_ALLOWED_NOKEYBOARDS_ANCHOR, _RUNTIME_GUEST_ALLOWED_NOKEYBOARDS_REPLACEMENT, "allowed_updates + guest_message (no keyboards)"))
    results.append(_apply(rt, _RUNTIME_GUEST_METHODS_ANCHOR, _RUNTIME_GUEST_METHODS_REPLACEMENT, "guest mode handlers (_on_guest_message + _pega_guest_result)"))
    # Round 11: one reply per trigger. No Telegram message is created
    # while a stream is running; intermediate stream segments (tool-call
    # narration) are discarded; only the final segment creates exactly
    # one message. send() drops progress events, holds message-tool
    # texts (flushed only if the turn ends with no final message) and
    # sends media with its text as caption. Narration/confirmation
    # ("Gate allows", "Let me …", "has been sent") and empty tables are
    # stripped channel-side; <blockquote expandable> survives the
    # converter, the splitter and the legacy tail as real HTML.
    results.append(_apply(rt, _RUNTIME_R11_HELPERS_ANCHOR, _RUNTIME_R11_HELPERS_REPLACEMENT, "pega round-11 helpers (narration/confirmation, empty tables, turn state)"))
    results.append(_apply(rt, _RUNTIME_R11_SEND_HEAD_ANCHOR, _RUNTIME_R11_SEND_HEAD_REPLACEMENT, "send(): drop progress events"))
    results.append(_apply(rt, _RUNTIME_R11_SEND_ROUTE_ANCHOR, _RUNTIME_R11_SEND_ROUTE_REPLACEMENT, "send(): hold message-tool texts, media caption only"))
    results.append(_apply(rt, _RUNTIME_R11_MEDIA_CAPTION_ANCHOR, _RUNTIME_R11_MEDIA_CAPTION_REPLACEMENT, "send(): media carries text as caption"))
    results.append(_apply(rt, _RUNTIME_R11_STREAM_DELAY_ANCHOR, _RUNTIME_R11_STREAM_DELAY_REPLACEMENT, "send_delta: no message while streaming"))
    results.append(_apply(rt, _RUNTIME_R11_STREAM_END_ANCHOR, _RUNTIME_R11_STREAM_END_REPLACEMENT, "send_delta: discard intermediate segments, one final message"))
    results.append(_apply(rt, _RUNTIME_R11_LEGACY_TAIL_ANCHOR, _RUNTIME_R11_LEGACY_TAIL_REPLACEMENT, "legacy stream tail sent as HTML"))
    results.append(_apply(rt, _RUNTIME_R11_BQ_CONVERTER_ANCHOR, _RUNTIME_R11_BQ_CONVERTER_REPLACEMENT, "converter: park blockquote tags before escaping"))
    results.append(_apply(rt, _RUNTIME_R11_BQ_RESTORE_ANCHOR, _RUNTIME_R11_BQ_RESTORE_REPLACEMENT, "converter: restore blockquote tags as HTML"))
    results.append(_apply(rt, _RUNTIME_R11_STRIP_MD_ANCHOR, _RUNTIME_R11_STRIP_MD_REPLACEMENT, "plain fallback: strip blockquote tags"))
    results.append(_apply(rt, _RUNTIME_R11_SPLIT_MD_ANCHOR, _RUNTIME_R11_SPLIT_MD_REPLACEMENT, "splitter: never split inside a blockquote"))

    # 3. Command registration + help + status.
    bi = base / "command" / "builtin.py"
    results.append(_apply(bi, _BUILTIN_IMPORT_ANCHOR, _BUILTIN_IMPORT_REPLACEMENT, "builtin imports cmd_pegamodel"))
    results.append(_apply(bi, _BUILTIN_REGISTER_ANCHOR, _BUILTIN_REGISTER_REPLACEMENT, "register /pegamodel"))
    results.append(_apply(bi, _BUILTIN_SPEC_ANCHOR, _BUILTIN_SPEC_REPLACEMENT, "/pegamodel spec"))
    results.append(_apply(bi, _BUILTIN_HELP_ANCHOR, _BUILTIN_HELP_REPLACEMENT, "help header"))
    results.append(_apply(bi, _BUILTIN_RESTART_ANCHOR, _BUILTIN_RESTART_REPLACEMENT, "restart spec title"))

    # 4. No-model error text.
    up = base / "providers" / "unconfigured_provider.py"
    results.append(_apply(up, _UNCONFIGURED_ANCHOR, _UNCONFIGURED_REPLACEMENT, "unconfigured provider text"))

    # 4b. Provider error bodies are never dumped raw (round 4).
    oc = base / "providers" / "openai_compat_provider.py"
    results.append(_apply(oc, _OPENAI_COMPAT_ERROR_ANCHOR, _OPENAI_COMPAT_ERROR_REPLACEMENT, "openai_compat _handle_error: no raw body dump"))
    an = base / "providers" / "anthropic_provider.py"
    results.append(_apply(an, _ANTHROPIC_ERROR_ANCHOR, _ANTHROPIC_ERROR_REPLACEMENT, "anthropic _handle_error: no raw body dump"))
    az = base / "providers" / "azure_openai_provider.py"
    results.append(_apply(az, _AZURE_ERROR_ANCHOR, _AZURE_ERROR_REPLACEMENT, "azure _handle_error: no raw body dump"))

    # 4c. Config watcher: pure-asyncio mtime polling, no inotify (round 6).
    wc = base / "config" / "watcher.py"
    results.append(_apply(wc, _WATCHER_ANCHOR, _WATCHER_REPLACEMENT, "config watcher: pure-asyncio mtime polling (no inotify)", legacy_replacement=_WATCHER_R5_FUNCTION))

    # 5. /status header.
    hp = base / "utils" / "helpers.py"
    results.append(_apply(hp, _STATUS_ANCHOR, _STATUS_REPLACEMENT, "status header"))

    # 6. Compile-check everything patched.
    for path in (rt, bi, up, hp, handler_dst, oc, an, az, wc):
        subprocess.run(
            [sys.executable, "-m", "py_compile", str(path)],
            check=True, capture_output=True,
        )
    results.append("py_compile clean on all patched files")

    print("\n".join(results))
    print(f"nanobot {EXPECTED_VERSION} at {base}: patch complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
