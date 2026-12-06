"""Round-8 tests: kralop live-test follow-ups (2026-12-05 ~16:35 Tehran).

1. REPLIES — streamed group answers must be real Telegram replies. Root
   cause: send() builds ReplyParameters from meta["message_id"], but the
   streaming path (send_delta) never did, so group answers arrived as
   plain messages with no reply-quote. Proven behaviorally: the patched
   runtime is loaded from a temp copy and driven with a fake Bot API —
   the first streamed message in a group carries
   reply_parameters.message_id == the trigger message id.
2. DIRECT CALLS — "پگا کجای" (where are you) is a question TO Pega and
   must be answered (allow), not merely reacted to; mere talk ABOUT Pega
   ("پگا خیلی خوبه") stays react_only.
3. REACTIONS — a direct call gets a fitting emoji (کجای → 👋, خوبی →
   😊) instead of a random pool emoji.
4. IDENTITY — AGENTS.md/SOUL.md: model questions deflect to "Kral made
   me, I belong to @ProxyArc"; @ProxyArc is mentioned only when it fits.

Runs the real tools/pega_ctl.py in-process (temp state file + temp Fernet
key per test, tg_call stubbed — no network, no Telegram).

Run:  .venv/bin/python -m unittest discover -s tests -v
"""
import argparse
import asyncio
import contextlib
import importlib.util
import io
import json
import logging
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

_TMP = tempfile.TemporaryDirectory()
os.environ["PEGA_STATE"] = str(Path(_TMP.name) / "pega_state.json")
os.environ["PEGA_FERNET_KEY"] = str(Path(_TMP.name) / ".pega_fernet.key")
sys.path.insert(0, str(REPO / "workspace" / "tools"))

import pega_ctl  # noqa: E402

VENV_NANOBOT = REPO / ".venv" / "lib" / "python3.12" / "site-packages" / "nanobot"

KRALOP_ID = -100222
BOT = {"id": 9038765370, "username": "Pega_aiBot"}


def _load_patch():
    spec = importlib.util.spec_from_file_location(
        "patchmod_r8", REPO / "patches" / "patch_nanobot_0.4.2.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class GateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        pega_ctl.STATE_PATH = base / "pega_state.json"
        pega_ctl.KEY_PATH = base / ".pega_fernet.key"
        self._old_token = os.environ.pop("BOT_TOKEN", None)
        self._old_tg_call = pega_ctl.tg_call

    def tearDown(self):
        if self._old_token is not None:
            os.environ["BOT_TOKEN"] = self._old_token
        else:
            os.environ.pop("BOT_TOKEN", None)
        pega_ctl.tg_call = self._old_tg_call
        self.tmp.cleanup()

    def _gate(self, chat_id, text, user_id=123):
        args = argparse.Namespace(
            chat_id=str(chat_id), chat_type="supergroup", user_id=user_id,
            username="tester", message_id="7", reply_to_bot=False,
            text=text,
        )
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(pega_ctl.cmd_gate(args), 0)
        return json.loads(buf.getvalue())

    def _seed(self):
        state = pega_ctl._default_state()
        state["bot"] = dict(BOT)
        state["allowed_groups"] = [KRALOP_ID]
        state["group_name_ids"] = {}
        pega_ctl.save_state(state)

    def test_direct_call_where_are_you_is_answered(self):
        # The live bug: "پگا کجای" only earned a reaction, never an answer.
        self._seed()
        for text in ("پگا کجای", "پگا کجایی؟", "پگا هستی؟", "پگا خوبی؟",
                     "پگا چطوری", "پگا سلام", "پگا بیا اینجا", "پگا بیداری؟"):
            with self.subTest(text=text):
                self.assertEqual(self._gate(KRALOP_ID, text)["action"], "allow")

    def test_mere_talk_about_pega_stays_react_only(self):
        self._seed()
        for text in ("پگا خیلی خوبه", "پگا چخبرا", "دیدی پگا چی گفت"):
            with self.subTest(text=text):
                verdict = self._gate(KRALOP_ID, text)
                self.assertEqual(verdict["action"], "react_only")
                self.assertIn("reaction", verdict)

    def test_bare_name_still_answered(self):
        self._seed()
        self.assertEqual(self._gate(KRALOP_ID, "پگا")["action"], "allow")


class ReactionCase(unittest.TestCase):
    def test_direct_call_reactions_fit(self):
        self.assertEqual(pega_ctl.pick_reaction("پگا کجای", 1), "👋")
        self.assertEqual(pega_ctl.pick_reaction("پگا کجایی؟", 2), "👋")
        self.assertEqual(pega_ctl.pick_reaction("پگا خوبی؟", 3), "😊")
        self.assertEqual(pega_ctl.pick_reaction("پگا چطوری", 4), "😊")
        self.assertEqual(pega_ctl.pick_reaction("سلام پگا", 5), "👋")

    def test_existing_reaction_rules_unchanged(self):
        self.assertEqual(pega_ctl.pick_reaction("خیلی خنده‌دار بود 😂", 1), "😂")
        self.assertEqual(pega_ctl.pick_reaction("مرسی داداش", 2), "🙏")
        self.assertEqual(pega_ctl.pick_reaction("این چیه؟", 3), "🤔")
        self.assertEqual(pega_ctl.pick_reaction("تبریک میگم 🎉", 4), "🎉")

    def test_generic_talk_still_varies(self):
        seen = {pega_ctl.pick_reaction("یه حرف معمولی", mid) for mid in range(20)}
        self.assertGreater(len(seen), 1)


class IdentityCase(unittest.TestCase):
    def test_agents_and_soul_state_model_deflection_and_proxyarc(self):
        agents = (REPO / "workspace" / "AGENTS.md").read_text(encoding="utf-8")
        soul = (REPO / "workspace" / "SOUL.md").read_text(encoding="utf-8")
        for text in (agents, soul):
            self.assertIn("@ProxyArc", text)
            # Model questions must deflect to Kral + @ProxyArc, never a
            # model/provider name in the instruction text itself.
            self.assertIn("Kral made me", text)
        self.assertIn("never reveal a model name", agents.lower())
        self.assertIn("only when it fits", agents)
        self.assertIn("only when it fits", soul)


class _FakeMessage:
    def __init__(self, message_id):
        self.message_id = message_id


class _FakeBot:
    """Records Bot API calls; send_message returns rising message ids."""

    def __init__(self):
        self.sent = []
        self.edited = []
        self.api_calls = []
        self._next_id = 1000

    async def send_message(self, chat_id, text, parse_mode=None,
                           reply_parameters=None, reply_markup=None, **kwargs):
        self._next_id += 1
        self.sent.append({
            "chat_id": chat_id, "text": text, "message_id": self._next_id,
            "reply_parameters": reply_parameters,
        })
        return _FakeMessage(self._next_id)

    async def set_message_reaction(self, chat_id, message_id, reaction=None, **kwargs):
        return True

    async def edit_message_text(self, chat_id, message_id, text,
                                parse_mode=None, **kwargs):
        self.edited.append({
            "chat_id": chat_id, "message_id": message_id, "text": text,
        })
        return _FakeMessage(message_id)

    async def do_api_request(self, method, api_kwargs=None, **kwargs):
        self.api_calls.append({"method": method, "api_kwargs": api_kwargs or {}})
        return True


class StreamReplyCase(unittest.TestCase):
    """Drive the round-8-patched telegram runtime with a fake Bot API.

    Round 11 changed the TIMING (not the invariant): nothing is sent
    while streaming — the first streamed message is created only at the
    final stream end — but it still carries reply_parameters quoting the
    trigger message (message_id 55 in groups, 77 in PV). The setup
    therefore also applies the round-4 sanitizer (the round-11 helpers
    anchor on it) and the round-11 delay/end pairs.
    """

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._rt_path = Path(cls._tmp.name) / "runtime.py"
        shutil.copyfile(
            VENV_NANOBOT / "channels" / "telegram" / "runtime.py", cls._rt_path
        )
        patch = _load_patch()
        # The .venv copy is round-2-patched: migrate its gate helpers to
        # the current text first — the round-4 sanitizer anchors on the
        # helpers' _pega_run_wizard tail, which the round-2 text lacks.
        patch._apply(cls._rt_path, patch._RUNTIME_HELPERS_ANCHOR,
                     patch._RUNTIME_HELPERS_REPLACEMENT, "pega gate helpers",
                     legacy_replacement=patch._RUNTIME_HELPERS_R2)
        for anchor, repl, what in (
            # Round 4 sanitizer (round-11 helpers anchor on its tail).
            (patch._RUNTIME_SANITIZER_ANCHOR,
             patch._RUNTIME_SANITIZER_REPLACEMENT,
             "Pega outbound sanitizer"),
            (patch._RUNTIME_STREAM_REPLY_HEAD_ANCHOR,
             patch._RUNTIME_STREAM_REPLY_HEAD_REPLACEMENT,
             "send_delta: build reply_params"),
            (patch._RUNTIME_LEGACY_STREAM_ANCHOR,
             patch._RUNTIME_LEGACY_STREAM_REPLACEMENT,
             "legacy stream replies"),
            (patch._RUNTIME_STREAM_INITIAL_ANCHOR,
             patch._RUNTIME_STREAM_INITIAL_REPLACEMENT,
             "stream initial send"),
            (patch._RUNTIME_STREAM_DRAFT_FALLBACK_ANCHOR,
             patch._RUNTIME_STREAM_DRAFT_FALLBACK_REPLACEMENT,
             "stream draft fallback"),
            (patch._RUNTIME_STREAM_END_EXTRA_ANCHOR,
             patch._RUNTIME_STREAM_END_EXTRA_REPLACEMENT,
             "stream-end extra chunks"),
            (patch._RUNTIME_STREAM_RICH_ANCHOR,
             patch._RUNTIME_STREAM_RICH_REPLACEMENT,
             "stream rich persist"),
            (patch._RUNTIME_STREAM_RICH_PERSIST_ANCHOR,
             patch._RUNTIME_STREAM_RICH_PERSIST_REPLACEMENT,
             "stream-end rich persist"),
            # Round 11: delay creation + one final message.
            (patch._RUNTIME_R11_HELPERS_ANCHOR,
             patch._RUNTIME_R11_HELPERS_REPLACEMENT,
             "round-11 helpers"),
            (patch._RUNTIME_R11_STREAM_DELAY_ANCHOR,
             patch._RUNTIME_R11_STREAM_DELAY_REPLACEMENT,
             "send_delta: no message while streaming"),
            (patch._RUNTIME_R11_STREAM_END_ANCHOR,
             patch._RUNTIME_R11_STREAM_END_REPLACEMENT,
             "send_delta: one final message"),
        ):
            patch._apply(cls._rt_path, anchor, repl, what)
        spec = importlib.util.spec_from_file_location(
            "pega_patched_telegram_runtime", cls._rt_path
        )
        assert spec is not None and spec.loader is not None
        cls.rt = importlib.util.module_from_spec(spec)
        # dataclasses (3.12) resolve cls.__module__ via sys.modules, so
        # the module must be registered before exec_module runs.
        sys.modules["pega_patched_telegram_runtime"] = cls.rt
        spec.loader.exec_module(cls.rt)

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop("pega_patched_telegram_runtime", None)
        cls._tmp.cleanup()

    def _channel(self, reply_to_message=True):
        bot = _FakeBot()
        channel = object.__new__(self.rt.TelegramChannel)
        channel.config = self.rt.TelegramConfig(
            enabled=True, token="dummy",
            reply_to_message=reply_to_message,
            rich_messages=True, streaming=True,
        )
        channel._app = types.SimpleNamespace(bot=bot)
        channel._app_ready = asyncio.Event()
        channel._app_ready.set()
        channel._stream_bufs = {}
        channel._typing_tasks = {}
        channel._message_threads = {}
        channel._rich_send_disabled = False
        channel._running = True
        channel.logger = logging.getLogger("pega_test_stream_reply")
        return channel, bot

    def test_group_streamed_answer_is_a_reply(self):
        # The live bug: "پگا جواب بده کارت دارم" was answered as a plain
        # message. The first streamed message must quote the trigger.
        # Round 11: nothing is sent while streaming — the message is
        # created only at the final stream end, and it still quotes the
        # trigger (the round-8 invariant, new timing).
        channel, bot = self._channel(reply_to_message=True)
        meta = {"message_id": 55, "is_group": True}
        asyncio.run(channel.send_delta(
            "-100222", "بله کرال، اینجام! بگو چه خبره", meta, stream_id="s1",
        ))
        self.assertEqual(len(bot.sent), 0, "round 11: nothing sent while streaming")
        self.assertEqual(len(bot.edited), 0)
        # Stream end creates exactly one message (no edit — nothing
        # existed to edit).
        asyncio.run(channel.send_delta(
            "-100222", "", meta, stream_id="s1", stream_end=True,
        ))
        self.assertEqual(len(bot.sent), 1)
        params = bot.sent[0]["reply_parameters"]
        self.assertIsNotNone(params, "streamed group answer has no reply_parameters")
        self.assertEqual(params.message_id, 55)
        self.assertEqual(len(bot.edited), 0)

    def test_group_stream_without_reply_config_sends_no_reply(self):
        channel, bot = self._channel(reply_to_message=False)
        meta = {"message_id": 55, "is_group": True}
        asyncio.run(channel.send_delta(
            "-100222", "بله کرال، اینجام! بگو چه خبره", meta, stream_id="s1",
        ))
        self.assertEqual(len(bot.sent), 0, "round 11: nothing sent while streaming")
        asyncio.run(channel.send_delta(
            "-100222", "", meta, stream_id="s1", stream_end=True,
        ))
        self.assertEqual(len(bot.sent), 1)
        self.assertIsNone(bot.sent[0]["reply_parameters"])

    def test_private_rich_stream_persist_is_a_reply(self):
        # Private chats stream via rich drafts; the persisted rich message
        # must quote the trigger too. Round 11: no draft is created while
        # streaming — the rich message is persisted only at stream end.
        channel, bot = self._channel(reply_to_message=True)
        meta = {"message_id": 77, "is_group": False}
        asyncio.run(channel.send_delta(
            "7419222963", "سلام کرال!", meta, stream_id="s2",
        ))
        self.assertEqual(
            [c for c in bot.api_calls if c["method"] == "sendRichMessageDraft"],
            [], "round 11: no rich draft while streaming",
        )
        asyncio.run(channel.send_delta(
            "7419222963", "", meta, stream_id="s2", stream_end=True,
        ))
        rich = [c for c in bot.api_calls if c["method"] == "sendRichMessage"]
        self.assertEqual(len(rich), 1)
        params = rich[0]["api_kwargs"].get("reply_parameters")
        self.assertIsNotNone(params, "persisted rich message has no reply_parameters")
        self.assertEqual(params["message_id"], 77)


if __name__ == "__main__":
    unittest.main()
