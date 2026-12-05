"""Round-10 tests: Telegram Guest Mode (Bot API 10.0, 2026-12-05).

The Vega-style behavior: an @mention in a chat the bot is NOT a member
of arrives as Update.guest_message, and the bot posts ONE reply AS
ITSELF in that chat (answerGuestQuery). This is NOT inline mode: inline
results are sent BY THE USER marked "via @bot"; guest replies are
posted BY THE BOT as incoming messages.

1. AUTHORIZATION — guest mode is for the main admin + designated admins
   only (the admin list, managed by add-admin/remove-admin). The group
   allowlist does NOT apply. A stranger gets NOTHING: guest-answer
   returns no reply text at all, and the channel makes NO
   answerGuestQuery call (silent, nothing appears in the chat).
2. ANSWERING — a one-shot chat-completions call through the configured
   provider (same shape as round-9 inline-answer), NOT the agent loop.
   The @Pega_aiBot mention is stripped from the text; a replied-to
   message is the question when the mention carries none (Vega's
   "reply and write @Pega_aiBot" flow), otherwise extra context. No
   model configured -> a short article telling the authorized user to
   add one with /pegamodel. Bare mention -> the onboarding article.
3. CONTINUITY — turns are kept server-side, keyed by the caller user
   id, last 8 turns in state (guest_history), and sent back to the
   provider on the next query.
4. REPLY MECHANICS — exactly ONE answerGuestQuery call with a single
   InlineQueryResultArticle; sendMessage is never used (there is no
   usable chat_id — the bot is not a member).
5. PATCH — the 4 round-10 anchor pairs apply cleanly after the round-9
   pairs (see test_patch.py).

Runs the real tools/pega_ctl.py in-process (temp state file + temp Fernet
key per test, httpx stubbed — no network, no Telegram).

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

from telegram import InlineQueryResultArticle

REPO = Path(__file__).resolve().parent.parent

_TMP = tempfile.TemporaryDirectory()
os.environ["PEGA_STATE"] = str(Path(_TMP.name) / "pega_state.json")
os.environ["PEGA_FERNET_KEY"] = str(Path(_TMP.name) / ".pega_fernet.key")
sys.path.insert(0, str(REPO / "workspace" / "tools"))

import pega_ctl  # noqa: E402

VENV_NANOBOT = REPO / ".venv" / "lib" / "python3.12" / "site-packages" / "nanobot"

MAIN_ADMIN_ID = pega_ctl.MAIN_ADMIN_ID  # 7419222963
DESIGNATED_ADMIN_ID = 555001
STRANGER_ID = 999002


def _load_patch():
    spec = importlib.util.spec_from_file_location(
        "patchmod_r10", REPO / "patches" / "patch_nanobot_0.4.2.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _CtlCase(unittest.TestCase):
    """pega_ctl in-process with a scratch state file (no network)."""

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

    def _seed(self, admins=True, model=True, bad_key=False):
        state = pega_ctl._default_state()
        state["bot"] = {"id": 9038765370, "username": "Pega_aiBot"}
        if admins:
            state["admins"] = [MAIN_ADMIN_ID, DESIGNATED_ADMIN_ID]
        if model:
            state["models"] = {
                "test": {
                    "provider": "test",
                    "base_url": "https://example.invalid/v1",
                    "model_id": "test-model",
                    "key_enc": (
                        "not-a-fernet-key" if bad_key
                        else pega_ctl.encrypt_secret("sk-test")
                    ),
                }
            }
            state["active_model"] = "test"
        pega_ctl.save_state(state)

    def _run(self, func, args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(func(args), 0)
        return json.loads(buf.getvalue())


class _FakeResp:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body if body is not None else {
            "choices": [{"message": {"content": "سلام! جواب کوتاه."}}]
        }
        self.text = json.dumps(self._body, ensure_ascii=False)

    def json(self):
        return self._body


class _FakeClient:
    """httpx.Client stand-in; the next response is set per test."""

    next_resp = (200, None)
    posts = []

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, headers=None, json=None):
        _FakeClient.posts.append(
            {"url": url, "headers": headers, "json": json}
        )
        status, body = _FakeClient.next_resp
        return _FakeResp(status, body)


class GuestAnswerCase(_CtlCase):
    def setUp(self):
        super().setUp()
        import httpx

        self._real_client = httpx.Client
        httpx.Client = _FakeClient
        _FakeClient.posts = []
        _FakeClient.next_resp = (200, None)

    def tearDown(self):
        import httpx

        httpx.Client = self._real_client
        super().tearDown()

    def _answer(self, user_id, text, reply_to_text=""):
        return self._run(
            pega_ctl.cmd_guest_answer,
            argparse.Namespace(
                user_id=str(user_id), text=text, reply_to_text=reply_to_text
            ),
        )

    def test_stranger_gets_nothing_to_show(self):
        # No reply text at all — the channel makes NO answerGuestQuery call.
        self._seed()
        out = self._answer(STRANGER_ID, "@Pega_aiBot سلام پگا")
        self.assertEqual(out["allowed"], False)
        self.assertEqual(out["error"], "not_allowed")
        self.assertNotIn("reply", out)
        self.assertNotIn("answer", out)
        self.assertEqual(_FakeClient.posts, [])

    def test_designated_admin_allowed(self):
        self._seed()
        out = self._answer(DESIGNATED_ADMIN_ID, "@Pega_aiBot سلام")
        self.assertTrue(out["ok"])
        self.assertTrue(out["allowed"])
        self.assertEqual(out["answer"], "سلام! جواب کوتاه.")

    def test_removed_admin_denied(self):
        self._seed()
        state = pega_ctl.load_state()
        state["admins"] = [MAIN_ADMIN_ID]
        pega_ctl.save_state(state)
        out = self._answer(DESIGNATED_ADMIN_ID, "@Pega_aiBot سلام")
        self.assertEqual(out["allowed"], False)
        self.assertEqual(_FakeClient.posts, [])

    def test_mention_is_stripped_from_question(self):
        self._seed()
        out = self._answer(MAIN_ADMIN_ID, "@Pega_aiBot ساعت چنده؟")
        self.assertTrue(out["ok"])
        req = _FakeClient.posts[0]
        self.assertEqual(req["json"]["messages"][1]["content"], "ساعت چنده؟")
        self.assertNotIn("@Pega_aiBot", req["json"]["messages"][1]["content"])

    def test_mention_stripped_case_insensitively(self):
        self._seed()
        self._answer(MAIN_ADMIN_ID, "ساعت چنده؟ @pega_aibot")
        req = _FakeClient.posts[0]
        self.assertEqual(req["json"]["messages"][1]["content"], "ساعت چنده؟")

    def test_bare_mention_is_onboarding(self):
        self._seed()
        out = self._answer(MAIN_ADMIN_ID, "@Pega_aiBot")
        self.assertTrue(out.get("hint"))
        self.assertIn("@Pega_aiBot", out["reply"])
        self.assertIn("@ProxyArc", out["reply"])
        self.assertNotIn("nanobot", out["reply"].lower())
        self.assertEqual(_FakeClient.posts, [])

    def test_empty_text_is_onboarding(self):
        self._seed()
        out = self._answer(MAIN_ADMIN_ID, "   ")
        self.assertTrue(out.get("hint"))
        self.assertEqual(_FakeClient.posts, [])

    def test_reply_to_message_is_the_question(self):
        # Vega's "reply and write @Pega_aiBot" flow: the mention carries
        # no question, the replied-to message is the question.
        self._seed()
        out = self._answer(MAIN_ADMIN_ID, "@Pega_aiBot", "این فیلم خوبه؟")
        self.assertTrue(out["ok"])
        req = _FakeClient.posts[0]
        self.assertEqual(req["json"]["messages"][1]["content"], "این فیلم خوبه؟")

    def test_reply_to_is_context_when_question_present(self):
        self._seed()
        out = self._answer(
            MAIN_ADMIN_ID, "@Pega_aiBot کمکش کن", "این فیلم خوبه؟"
        )
        self.assertTrue(out["ok"])
        content = _FakeClient.posts[0]["json"]["messages"][1]["content"]
        self.assertIn("کمکش کن", content)
        self.assertIn("این فیلم خوبه؟", content)

    def test_no_model_configured(self):
        self._seed(model=False)
        out = self._answer(MAIN_ADMIN_ID, "@Pega_aiBot ساعت چنده؟")
        self.assertEqual(out["error"], "no_model")
        self.assertIn("/pegamodel", out["reply"])
        self.assertEqual(out["language"], "fa")

    def test_bad_key_is_try_again(self):
        self._seed(bad_key=True)
        out = self._answer(MAIN_ADMIN_ID, "@Pega_aiBot سلام")
        self.assertEqual(out["error"], "bad_key")
        self.assertIn("دوباره", out["reply"])

    def test_provider_error_is_try_again(self):
        self._seed()
        _FakeClient.next_resp = (500, {"error": {"message": "boom"}})
        out = self._answer(DESIGNATED_ADMIN_ID, "@Pega_aiBot سلام")
        self.assertEqual(out["error"], "provider_error")
        self.assertIn("دوباره", out["reply"])

    def test_empty_provider_content_is_try_again(self):
        self._seed()
        _FakeClient.next_resp = (
            200, {"choices": [{"message": {"content": None}}]}
        )
        out = self._answer(MAIN_ADMIN_ID, "@Pega_aiBot سلام")
        self.assertEqual(out["error"], "provider_error")

    def test_history_is_stored_and_replayed(self):
        self._seed()
        self._answer(MAIN_ADMIN_ID, "@Pega_aiBot سوال اول")
        state = pega_ctl.load_state()
        history = state["guest_history"][str(MAIN_ADMIN_ID)]
        self.assertEqual(history, [
            {"role": "user", "content": "سوال اول"},
            {"role": "assistant", "content": "سلام! جواب کوتاه."},
        ])
        # Second query: the provider sees [system, user, assistant, user].
        self._answer(MAIN_ADMIN_ID, "@Pega_aiBot سوال دوم")
        messages = _FakeClient.posts[1]["json"]["messages"]
        self.assertEqual(len(messages), 4)
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[1], {"role": "user", "content": "سوال اول"})
        self.assertEqual(
            messages[2], {"role": "assistant", "content": "سلام! جواب کوتاه."}
        )
        self.assertEqual(messages[3], {"role": "user", "content": "سوال دوم"})

    def test_history_is_capped_at_eight_turns(self):
        self._seed()
        state = pega_ctl.load_state()
        state["guest_history"] = {str(MAIN_ADMIN_ID): [
            {"role": "user", "content": f"q{i}"} if i % 2 == 0
            else {"role": "assistant", "content": f"a{i}"}
            for i in range(8)
        ]}
        pega_ctl.save_state(state)
        self._answer(MAIN_ADMIN_ID, "@Pega_aiBot سوال تازه")
        history = pega_ctl.load_state()["guest_history"][str(MAIN_ADMIN_ID)]
        self.assertEqual(len(history), 8)
        self.assertEqual(history[-2], {"role": "user", "content": "سوال تازه"})
        self.assertEqual(
            history[-1], {"role": "assistant", "content": "سلام! جواب کوتاه."}
        )

    def test_history_is_per_caller(self):
        self._seed()
        self._answer(MAIN_ADMIN_ID, "@Pega_aiBot سوال اول")
        self._answer(DESIGNATED_ADMIN_ID, "@Pega_aiBot سلام")
        # The designated admin's provider call carries NO history.
        messages = _FakeClient.posts[1]["json"]["messages"]
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[1]["content"], "سلام")


class _FakeUser:
    def __init__(self, user_id):
        self.id = user_id


class _FakeGuestMessage:
    """A guest Message stand-in: only what _on_guest_message touches."""

    def __init__(self, user_id, text, guest_query_id="gq1", reply_to_text=None):
        self.from_user = _FakeUser(user_id)
        self.text = text
        self.guest_query_id = guest_query_id
        self.reply_to_message = (
            types.SimpleNamespace(text=reply_to_text)
            if reply_to_text is not None else None
        )
        self.answered = []       # answer_guest_query calls (articles)
        self.sent = []           # sendMessage-style calls — must stay empty

    async def answer_guest_query(self, result, **kwargs):
        self.answered.append(result)

    async def send_message(self, *args, **kwargs):
        # Tripwire: the guest handler must NEVER send to the guest chat.
        self.sent.append((args, kwargs))


class GuestHandlerCase(unittest.TestCase):
    """Drive the round-9+round-10-patched telegram runtime with a fake
    guest Message."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._rt_path = Path(cls._tmp.name) / "runtime.py"
        shutil.copyfile(
            VENV_NANOBOT / "channels" / "telegram" / "runtime.py", cls._rt_path
        )
        patch = _load_patch()
        # Round 9 first (the round-10 allowed_updates anchors match the
        # post-round-9 text), then round 10 — same order as main().
        for anchor, repl, what in (
            (patch._RUNTIME_INLINE_TELEGRAM_IMPORT_ANCHOR,
             patch._RUNTIME_INLINE_TELEGRAM_IMPORT_REPLACEMENT,
             "telegram imports + inline types"),
            (patch._RUNTIME_INLINE_EXT_IMPORT_ANCHOR,
             patch._RUNTIME_INLINE_EXT_IMPORT_REPLACEMENT,
             "telegram.ext imports + InlineQueryHandler"),
            (patch._RUNTIME_INLINE_HANDLERS_ANCHOR,
             patch._RUNTIME_INLINE_HANDLERS_REPLACEMENT,
             "inline handler registered + allowed_updates"),
            (patch._RUNTIME_INLINE_METHODS_ANCHOR,
             patch._RUNTIME_INLINE_METHODS_REPLACEMENT,
             "inline mode handlers"),
            (patch._RUNTIME_GUEST_REGISTER_ANCHOR,
             patch._RUNTIME_GUEST_REGISTER_REPLACEMENT,
             "guest handler registered first"),
            (patch._RUNTIME_GUEST_ALLOWED_KEYBOARDS_ANCHOR,
             patch._RUNTIME_GUEST_ALLOWED_KEYBOARDS_REPLACEMENT,
             "allowed_updates + guest_message (keyboards)"),
            (patch._RUNTIME_GUEST_ALLOWED_NOKEYBOARDS_ANCHOR,
             patch._RUNTIME_GUEST_ALLOWED_NOKEYBOARDS_REPLACEMENT,
             "allowed_updates + guest_message (no keyboards)"),
            (patch._RUNTIME_GUEST_METHODS_ANCHOR,
             patch._RUNTIME_GUEST_METHODS_REPLACEMENT,
             "guest mode handlers"),
        ):
            patch._apply(cls._rt_path, anchor, repl, what)
        spec = importlib.util.spec_from_file_location(
            "pega_patched_telegram_runtime_r10", cls._rt_path
        )
        assert spec is not None and spec.loader is not None
        cls.rt = importlib.util.module_from_spec(spec)
        # dataclasses (3.12) resolve cls.__module__ via sys.modules, so
        # the module must be registered before exec_module runs.
        sys.modules["pega_patched_telegram_runtime_r10"] = cls.rt
        spec.loader.exec_module(cls.rt)

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop("pega_patched_telegram_runtime_r10", None)
        cls._tmp.cleanup()

    def _channel(self, canned):
        channel = object.__new__(self.rt.TelegramChannel)
        channel.logger = logging.getLogger("pega_test_guest")

        async def fake_pega_run(argv, timeout=15.0):
            return canned

        channel._pega_run = fake_pega_run
        return channel

    def _drive(self, channel, msg):
        update = types.SimpleNamespace(guest_message=msg)
        asyncio.run(channel._on_guest_message(update, None))
        return msg

    def test_stranger_gets_no_answer_call(self):
        channel = self._channel({"ok": False, "allowed": False,
                                 "error": "not_allowed"})
        msg = self._drive(
            channel, _FakeGuestMessage(STRANGER_ID, "@Pega_aiBot سلام")
        )
        self.assertEqual(msg.answered, [])
        self.assertEqual(msg.sent, [])

    def test_authorized_answer_is_one_article_via_guest_query(self):
        channel = self._channel({
            "ok": True, "allowed": True,
            "answer": "سلام! جواب کوتاه.", "language": "fa",
        })
        msg = self._drive(
            channel, _FakeGuestMessage(MAIN_ADMIN_ID, "@Pega_aiBot سلام")
        )
        self.assertEqual(len(msg.answered), 1)
        article = msg.answered[0]
        # Exactly ONE result, not a list — answerGuestQuery takes one.
        self.assertIsInstance(article, InlineQueryResultArticle)
        self.assertEqual(article.id, "pega-guest-answer")
        self.assertEqual(
            article.input_message_content.message_text, "سلام! جواب کوتاه."
        )
        self.assertEqual(msg.sent, [])

    def test_bare_mention_becomes_hint_article(self):
        channel = self._channel({
            "ok": True, "allowed": True, "hint": True,
            "reply": "سلام! من پگام، ساخته‌ی کرال 👋",
            "language": "fa",
        })
        msg = self._drive(
            channel, _FakeGuestMessage(MAIN_ADMIN_ID, "@Pega_aiBot")
        )
        self.assertEqual(len(msg.answered), 1)
        self.assertEqual(msg.answered[0].id, "pega-guest-hint")
        self.assertEqual(msg.sent, [])

    def test_no_model_becomes_note_article(self):
        channel = self._channel({
            "ok": False, "allowed": True, "error": "no_model",
            "reply": "هنوز مدلی تنظیم نشده — با /pegamodel اضافه کن.",
            "language": "fa",
        })
        msg = self._drive(
            channel, _FakeGuestMessage(MAIN_ADMIN_ID, "@Pega_aiBot سلام")
        )
        self.assertEqual(len(msg.answered), 1)
        self.assertEqual(msg.answered[0].id, "pega-guest-note")
        self.assertIn("/pegamodel",
                      msg.answered[0].input_message_content.message_text)
        self.assertEqual(msg.sent, [])

    def test_pega_ctl_failure_is_silent(self):
        channel = self._channel(None)
        msg = self._drive(
            channel, _FakeGuestMessage(MAIN_ADMIN_ID, "@Pega_aiBot سلام")
        )
        self.assertEqual(msg.answered, [])
        self.assertEqual(msg.sent, [])

    def test_reply_to_text_reaches_pega_ctl(self):
        seen = {}

        async def spy(argv, timeout=15.0):
            seen["argv"] = argv
            return {"ok": True, "allowed": True, "answer": "باشه.",
                    "language": "fa"}

        channel = object.__new__(self.rt.TelegramChannel)
        channel.logger = logging.getLogger("pega_test_guest")
        channel._pega_run = spy
        msg = _FakeGuestMessage(
            MAIN_ADMIN_ID, "@Pega_aiBot کمکش کن", reply_to_text="این فیلم خوبه؟"
        )
        self._drive(channel, msg)
        self.assertIn("--reply-to-text", seen["argv"])
        self.assertIn("این فیلم خوبه؟", seen["argv"])
        self.assertEqual(len(msg.answered), 1)

    def test_results_builder_is_pure(self):
        build = self.rt.TelegramChannel._pega_guest_result
        self.assertIsNone(build(None))
        self.assertIsNone(build({"allowed": False}))
        self.assertEqual(build({"allowed": True, "hint": True,
                                "reply": "hi"}).id, "pega-guest-hint")
        self.assertEqual(build({"allowed": True, "ok": True,
                                "answer": "سلام"}).id, "pega-guest-answer")
        self.assertEqual(build({"allowed": True, "ok": False,
                                "reply": "x"}).id, "pega-guest-note")

    def test_guest_handler_is_registered_before_start(self):
        # The guest handler must own every guest update before /start
        # or the general message handler can match it (a guest update's
        # effective_message IS the guest message).
        text = self._rt_path.read_text(encoding="utf-8")
        guest = text.index("filters.UpdateType.GUEST_MESSAGE")
        start = text.index('filters.Regex(r"^/start')
        general = text.index("self._on_message")
        self.assertLess(guest, start)
        self.assertLess(guest, general)


if __name__ == "__main__":
    unittest.main()
