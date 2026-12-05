"""Round-9 tests: Telegram inline mode (Vega-style, 2026-12-05).

Typing "@Pega_aiBot <question>" in ANY 1:1 chat surfaces an inline
result that answers right there; replying to Pega's message and typing
@Pega_aiBot again continues the conversation.

1. AUTHORIZATION — inline is for the main admin + designated admins
   only (the admin list, managed by add-admin/remove-admin). A stranger
   gets NOTHING: inline-gate says allowed=false and inline-answer
   returns no reply text at all, so the channel answers with an empty
   result list (silent, nothing leaks).
2. ANSWERING — a one-shot chat-completions call through the configured
   provider (same shape as the wizard's live test), NOT the agent loop.
   No model configured -> a short article telling the authorized user
   to add one with /pegamodel. Empty query -> a hint article.
3. RESULTS — the patched channel builds InlineQueryResultArticle lists
   (cache_time=0, is_personal=True) and answers the query; the handler
   itself is driven against a fake InlineQuery.
4. PATCH — the 4 round-9 anchor pairs apply cleanly (see test_patch.py).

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
        "patchmod_r9", REPO / "patches" / "patch_nanobot_0.4.2.py"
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

    def _seed(self, admins=True, model=True):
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
                    "key_enc": pega_ctl.encrypt_secret("sk-test"),
                }
            }
            state["active_model"] = "test"
        pega_ctl.save_state(state)

    def _run(self, func, args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(func(args), 0)
        return json.loads(buf.getvalue())


class InlineGateCase(_CtlCase):
    def test_main_admin_allowed(self):
        self._seed()
        out = self._run(
            pega_ctl.cmd_inline_gate,
            argparse.Namespace(user_id=str(MAIN_ADMIN_ID)),
        )
        self.assertEqual(out, {"allowed": True})

    def test_designated_admin_allowed(self):
        self._seed()
        out = self._run(
            pega_ctl.cmd_inline_gate,
            argparse.Namespace(user_id=str(DESIGNATED_ADMIN_ID)),
        )
        self.assertEqual(out, {"allowed": True})

    def test_stranger_denied(self):
        self._seed()
        out = self._run(
            pega_ctl.cmd_inline_gate,
            argparse.Namespace(user_id=str(STRANGER_ID)),
        )
        self.assertEqual(out, {"allowed": False})

    def test_removed_admin_denied(self):
        self._seed()
        state = pega_ctl.load_state()
        state["admins"] = [MAIN_ADMIN_ID]
        pega_ctl.save_state(state)
        out = self._run(
            pega_ctl.cmd_inline_gate,
            argparse.Namespace(user_id=str(DESIGNATED_ADMIN_ID)),
        )
        self.assertEqual(out, {"allowed": False})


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


class InlineAnswerCase(_CtlCase):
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

    def _answer(self, user_id, text):
        return self._run(
            pega_ctl.cmd_inline_answer,
            argparse.Namespace(user_id=str(user_id), text=text),
        )

    def test_stranger_gets_nothing_to_show(self):
        # No reply text at all — the channel answers with an empty list.
        self._seed()
        out = self._answer(STRANGER_ID, "سلام پگا")
        self.assertEqual(out["allowed"], False)
        self.assertEqual(out["error"], "not_allowed")
        self.assertNotIn("reply", out)
        self.assertNotIn("answer", out)
        self.assertEqual(_FakeClient.posts, [])

    def test_no_model_configured(self):
        self._seed(model=False)
        out = self._answer(MAIN_ADMIN_ID, "ساعت چنده؟")
        self.assertEqual(out["error"], "no_model")
        self.assertIn("/pegamodel", out["reply"])
        self.assertEqual(out["language"], "fa")

    def test_empty_query_is_a_hint(self):
        self._seed()
        out = self._answer(MAIN_ADMIN_ID, "   ")
        self.assertTrue(out.get("hint"))
        self.assertIn("@Pega_aiBot", out["reply"])
        self.assertEqual(_FakeClient.posts, [])

    def test_authorized_answer_via_provider(self):
        self._seed()
        out = self._answer(MAIN_ADMIN_ID, "ساعت چنده؟")
        self.assertTrue(out["ok"])
        self.assertTrue(out["allowed"])
        self.assertEqual(out["answer"], "سلام! جواب کوتاه.")
        self.assertEqual(out["language"], "fa")
        self.assertEqual(len(_FakeClient.posts), 1)
        req = _FakeClient.posts[0]
        self.assertEqual(
            req["url"], "https://example.invalid/v1/chat/completions"
        )
        self.assertEqual(req["headers"]["Authorization"], "Bearer sk-test")
        self.assertEqual(req["json"]["model"], "test-model")
        self.assertEqual(req["json"]["max_tokens"], 600)
        self.assertEqual(req["json"]["messages"][1]["content"], "ساعت چنده؟")
        self.assertIn("پگا", req["json"]["messages"][0]["content"])

    def test_provider_error_is_try_again(self):
        self._seed()
        _FakeClient.next_resp = (500, {"error": {"message": "boom"}})
        out = self._answer(DESIGNATED_ADMIN_ID, "سلام")
        self.assertEqual(out["error"], "provider_error")
        self.assertIn("دوباره", out["reply"])

    def test_empty_provider_content_is_try_again(self):
        self._seed()
        _FakeClient.next_resp = (
            200, {"choices": [{"message": {"content": None}}]}
        )
        out = self._answer(MAIN_ADMIN_ID, "سلام")
        self.assertEqual(out["error"], "provider_error")


class _FakeUser:
    def __init__(self, user_id):
        self.id = user_id


class _FakeInlineQuery:
    def __init__(self, user_id, query):
        self.id = "q1"
        self.from_user = _FakeUser(user_id)
        self.query = query
        self.answered = None

    async def answer(self, results, cache_time=None, is_personal=None,
                     **kwargs):
        self.answered = {
            "results": results,
            "cache_time": cache_time,
            "is_personal": is_personal,
        }


class InlineHandlerCase(unittest.TestCase):
    """Drive the round-9-patched telegram runtime with a fake InlineQuery."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._rt_path = Path(cls._tmp.name) / "runtime.py"
        shutil.copyfile(
            VENV_NANOBOT / "channels" / "telegram" / "runtime.py", cls._rt_path
        )
        patch = _load_patch()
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
        ):
            patch._apply(cls._rt_path, anchor, repl, what)
        spec = importlib.util.spec_from_file_location(
            "pega_patched_telegram_runtime_r9", cls._rt_path
        )
        assert spec is not None and spec.loader is not None
        cls.rt = importlib.util.module_from_spec(spec)
        # dataclasses (3.12) resolve cls.__module__ via sys.modules, so
        # the module must be registered before exec_module runs.
        sys.modules["pega_patched_telegram_runtime_r9"] = cls.rt
        spec.loader.exec_module(cls.rt)

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop("pega_patched_telegram_runtime_r9", None)
        cls._tmp.cleanup()

    def _channel(self, canned):
        channel = object.__new__(self.rt.TelegramChannel)
        channel.logger = logging.getLogger("pega_test_inline")

        async def fake_pega_run(argv, timeout=15.0):
            return canned

        channel._pega_run = fake_pega_run
        return channel

    def _drive(self, channel, user_id, query_text):
        query = _FakeInlineQuery(user_id, query_text)
        update = types.SimpleNamespace(inline_query=query)
        asyncio.run(channel._on_inline_query(update, None))
        return query

    def test_stranger_gets_empty_results(self):
        channel = self._channel({"ok": False, "allowed": False,
                                 "error": "not_allowed"})
        query = self._drive(channel, STRANGER_ID, "سلام")
        self.assertEqual(query.answered["results"], [])
        self.assertEqual(query.answered["cache_time"], 0)
        self.assertTrue(query.answered["is_personal"])

    def test_authorized_answer_becomes_an_article(self):
        channel = self._channel({
            "ok": True, "allowed": True,
            "answer": "سلام! جواب کوتاه.", "language": "fa",
        })
        query = self._drive(channel, MAIN_ADMIN_ID, "سلام")
        results = query.answered["results"]
        self.assertEqual(len(results), 1)
        article = results[0]
        self.assertEqual(article.id, "pega-answer")
        self.assertEqual(
            article.input_message_content.message_text, "سلام! جواب کوتاه."
        )
        self.assertEqual(query.answered["cache_time"], 0)
        self.assertTrue(query.answered["is_personal"])

    def test_empty_query_becomes_hint_article(self):
        channel = self._channel({
            "ok": True, "allowed": True, "hint": True,
            "reply": "سلام! سوالت رو بعد از @Pega_aiBot بنویس تا جواب بدم 👋",
            "language": "fa",
        })
        query = self._drive(channel, MAIN_ADMIN_ID, "")
        results = query.answered["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].id, "pega-hint")

    def test_no_model_becomes_note_article(self):
        channel = self._channel({
            "ok": False, "allowed": True, "error": "no_model",
            "reply": "هنوز مدلی تنظیم نشده — با /pegamodel اضافه کن.",
            "language": "fa",
        })
        query = self._drive(channel, MAIN_ADMIN_ID, "سلام")
        results = query.answered["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].id, "pega-note")
        self.assertIn("/pegamodel",
                      results[0].input_message_content.message_text)

    def test_pega_ctl_failure_is_silent(self):
        channel = self._channel(None)
        query = self._drive(channel, MAIN_ADMIN_ID, "سلام")
        self.assertEqual(query.answered["results"], [])

    def test_results_builder_is_pure(self):
        build = self.rt.TelegramChannel._pega_inline_results
        self.assertEqual(build(None, "x"), [])
        self.assertEqual(build({"allowed": False}, "x"), [])
        self.assertEqual(len(build({"allowed": True, "hint": True,
                                    "reply": "hi"}, "")), 1)


if __name__ == "__main__":
    unittest.main()
