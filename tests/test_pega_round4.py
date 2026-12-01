"""Round-4 tests: the kralop live-test bugs (2026-12-01 ~10:57-10:58 Tehran).

1. VERDICT LEAK — Pega posted "[No reply sent — gate verdict: leave.]" as a
   visible group message. Root causes fixed: the gate resolved both
   @usernames over the network on EVERY call (up to 2 sequential getChat
   calls inside the channel's 10 s gate timeout) and never persisted the
   numeric ids, so on a slow network it timed out and the channel fell
   through to the agent loop with an unvetted message; and nothing in the
   send path filtered internal text. Now the gate fast-paths on persisted
   numeric ids, the channel fails closed for groups, and send() sanitizes
   outbound text.
2. RAW ERROR DUMP — a provider server_error reached the chat as the raw
   dict. The sanitizer replaces it with a friendly Persian message.
3. REPLY BEHAVIOUR — answers must be real Telegram replies
   (replyToMessage) and a reply to one of Pega's own messages must be
   answered even without the name or a request marker.
4. RICH MESSAGES — config must enable them (the channel tries
   sendRichMessage first; verified by code inspection, no group break).
5. REACTIONS — varied by message content, never one fixed reaction.

Runs the real tools/pega_ctl.py in-process (temp state file + temp Fernet
key per test, tg_call stubbed — no network, no Telegram). The sanitizer is
loaded from the exact replacement text the patch deploys (AST-extracted),
so the test covers the deployed code, not a copy.

Run:  .venv/bin/python -m unittest discover -s tests -v
"""
import argparse
import ast
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

_TMP = tempfile.TemporaryDirectory()
os.environ["PEGA_STATE"] = str(Path(_TMP.name) / "pega_state.json")
os.environ["PEGA_FERNET_KEY"] = str(Path(_TMP.name) / ".pega_fernet.key")
sys.path.insert(0, str(REPO / "workspace" / "tools"))

import pega_ctl  # noqa: E402

KRALOP_ID = -100222
PROXY_ARC_ID = -100111
BOT = {"id": 9038765370, "username": "Pega_aiBot"}

FRIENDLY_FA = "⚠️ سرور مدل الان جواب نداد"


def _load_patch():
    spec = importlib.util.spec_from_file_location(
        "patchmod_r4", REPO / "patches" / "patch_nanobot_0.4.2.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_sanitizer(patch_mod):
    """Load _pega_sanitize_outbound from the exact text the patch deploys."""
    src = patch_mod._RUNTIME_SANITIZER_REPLACEMENT
    marker = "    @staticmethod\n    def _pega_sanitize_outbound"
    start = src.index(marker)
    method_src = textwrap.dedent(src[start:])
    tree = ast.parse(method_src)
    fn = tree.body[0]
    assert isinstance(fn, ast.FunctionDef) and fn.name == "_pega_sanitize_outbound"
    fn.decorator_list = []
    code = compile(ast.Module(body=[fn], type_ignores=[]), "<_pega_sanitize_outbound>", "exec")
    ns: dict = {}
    exec(code, ns)
    return ns["_pega_sanitize_outbound"]


class GateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        pega_ctl.STATE_PATH = base / "pega_state.json"
        pega_ctl.KEY_PATH = base / ".pega_fernet.key"
        self._old_token = os.environ.pop("BOT_TOKEN", None)
        self._old_tg_call = pega_ctl.tg_call
        self.calls: list[tuple[str, dict]] = []

    def tearDown(self):
        if self._old_token is not None:
            os.environ["BOT_TOKEN"] = self._old_token
        else:
            os.environ.pop("BOT_TOKEN", None)
        pega_ctl.tg_call = self._old_tg_call
        self.tmp.cleanup()

    def _stub_tg(self, chat_ids: dict[str, int]):
        def fake_tg_call(method, params=None, timeout=15.0):
            params = params or {}
            self.calls.append((method, dict(params)))
            if method == "getMe":
                return {"ok": True, "result": dict(BOT)}
            if method == "getChat":
                name = str(params.get("chat_id", "")).lstrip("@")
                if name in chat_ids:
                    return {"ok": True, "result": {"id": chat_ids[name]}}
                return {"ok": False, "description": "chat not found"}
            raise AssertionError(f"unexpected tg_call: {method} {params}")

        pega_ctl.tg_call = fake_tg_call

    def _seed_state(self, **overrides):
        state = pega_ctl._default_state()
        state["bot"] = dict(BOT)
        state.update(overrides)
        pega_ctl.save_state(state)
        return state

    def _gate(self, chat_id, text, user_id=123, reply_to_bot=False):
        args = argparse.Namespace(
            chat_id=str(chat_id), chat_type="supergroup", user_id=user_id,
            username="tester", message_id="7", reply_to_bot=reply_to_bot,
            text=text,
        )
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(pega_ctl.cmd_gate(args), 0)
        return json.loads(buf.getvalue())

    def test_kralop_cold_resolve_persists_numeric_ids(self):
        # Cold cache: no numeric ids, no name cache. Resolution must run
        # once over the network and then PERSIST the numeric ids.
        os.environ["BOT_TOKEN"] = "dummy"
        self._stub_tg({"proxy_Arc": PROXY_ARC_ID, "kralop": KRALOP_ID})
        self._seed_state(allowed_groups=[], group_name_ids={})
        verdict = self._gate(KRALOP_ID, "پگا ساعت تو ایران چنده؟")
        self.assertEqual(verdict["action"], "allow")
        self.assertEqual(len(self.calls), 2)  # one getChat per name
        saved = json.loads(pega_ctl.STATE_PATH.read_text(encoding="utf-8"))
        self.assertIn(KRALOP_ID, [int(x) for x in saved["allowed_groups"]])
        self.assertIn(PROXY_ARC_ID, [int(x) for x in saved["allowed_groups"]])
        self.assertEqual(saved["group_name_ids"].get("kralop"), KRALOP_ID)
        # Second call: fast path, no network at all.
        self.calls.clear()
        verdict = self._gate(KRALOP_ID, "پگا ساعت تو ایران چنده؟")
        self.assertEqual(verdict["action"], "allow")
        self.assertEqual(self.calls, [])

    def test_kralop_fast_path_needs_no_token_and_no_network(self):
        # Persisted numeric id alone is enough — even with no BOT_TOKEN.
        def _no_network(method, params=None, timeout=15.0):
            raise AssertionError(f"network call during fast path: {method}")

        pega_ctl.tg_call = _no_network
        self._seed_state(allowed_groups=[KRALOP_ID], group_name_ids={})
        verdict = self._gate(KRALOP_ID, "پگا ساعت تو ایران چنده؟")
        self.assertEqual(verdict["action"], "allow")

    def test_unknown_group_gets_leave_and_no_internal_text(self):
        os.environ["BOT_TOKEN"] = "dummy"
        self._stub_tg({"proxy_Arc": PROXY_ARC_ID, "kralop": KRALOP_ID})
        self._seed_state(allowed_groups=[KRALOP_ID], group_name_ids={})
        verdict = self._gate(-100999, "پگا سلام")
        self.assertEqual(verdict["action"], "leave")
        self.assertNotIn("reply", verdict)
        blob = json.dumps(verdict, ensure_ascii=False)
        self.assertNotIn("No reply sent", blob)
        self.assertNotIn("gate verdict", blob)

    def test_reply_to_bot_without_name_or_marker_allows(self):
        # "باشه" has no name trigger and no request marker.
        self._seed_state(allowed_groups=[KRALOP_ID], group_name_ids={})
        plain = self._gate(KRALOP_ID, "باشه", reply_to_bot=False)
        self.assertEqual(plain["action"], "silent")
        reply = self._gate(KRALOP_ID, "باشه", reply_to_bot=True)
        self.assertEqual(reply["action"], "allow")
        self.assertEqual(reply["reason"], "reply to Pega's message")

    def test_reply_to_bot_still_blacklisted(self):
        self._seed_state(
            allowed_groups=[KRALOP_ID], group_name_ids={},
            blacklist={"123": {"reason": "severe insult: x", "ts": 1}},
        )
        verdict = self._gate(KRALOP_ID, "باشه", reply_to_bot=True)
        self.assertEqual(verdict["action"], "deny_blacklisted")
        self.assertEqual(verdict["reply"], pega_ctl.BLACKLIST_REPLY)

    def test_screenshot_messages_behave(self):
        # The exact two messages from the user's screenshots, in kralop.
        self._seed_state(allowed_groups=[KRALOP_ID], group_name_ids={})
        time_q = self._gate(KRALOP_ID, "پگا ساعت تو ایران چنده؟")
        self.assertEqual(time_q["action"], "allow")
        # "چخبرا" has no request marker: mere talk -> react only, no answer.
        hey = self._gate(KRALOP_ID, "پگا چخبرا")
        self.assertEqual(hey["action"], "react_only")
        self.assertIn("reaction", hey)

    def test_no_verdict_payload_leaks_internal_text(self):
        self._seed_state(allowed_groups=[KRALOP_ID], group_name_ids={})
        for text, kwargs in (
            ("hello", {}),
            ("پگا چخبرا", {}),
            ("پگا", {}),
        ):
            verdict = self._gate(KRALOP_ID, text, **kwargs)
            blob = json.dumps(verdict, ensure_ascii=False)
            self.assertNotIn("No reply sent", blob)
            self.assertNotIn("gate verdict", blob)

    def test_reactions_vary_by_content(self):
        self.assertEqual(pega_ctl.pick_reaction("خیلی خنده‌دار بود 😂", 1), "😂")
        self.assertEqual(pega_ctl.pick_reaction("مرسی داداش", 2), "🙏")
        self.assertEqual(pega_ctl.pick_reaction("این چیه؟", 3), "🤔")
        self.assertEqual(pega_ctl.pick_reaction("تبریک میگم 🎉", 4), "🎉")
        # Same message id + text is deterministic; different messages vary.
        seen = {
            pega_ctl.pick_reaction("یه حرف معمولی", mid) for mid in range(20)
        }
        self.assertGreater(len(seen), 1)


class SanitizeCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # staticmethod(): a plain function stored as a class attribute
        # becomes a bound method, and self.sanitize(x) would pass self as
        # an extra argument ("takes 1 positional argument but 2 given").
        cls.sanitize = staticmethod(_load_sanitizer(_load_patch()))

    def test_verdict_leak_is_dropped(self):
        self.assertIsNone(self.sanitize("[No reply sent — gate verdict: leave.]"))
        self.assertIsNone(self.sanitize("[No reply sent — gate verdict: silent.]"))
        self.assertIsNone(self.sanitize("  [No reply sent — gate verdict: leave.]  "))

    def test_raw_provider_error_is_replaced_with_persian(self):
        raw = (
            "Error: {'message': 'The server had an error while processing "
            "your request.', 'type': 'server_error', 'param': None, "
            "'code': 'server_error'}"
        )
        out = self.sanitize(raw)
        self.assertIsNotNone(out)
        assert out is not None
        self.assertTrue(out.startswith(FRIENDLY_FA))
        self.assertNotIn("server_error", out)
        self.assertNotIn("{'message'", out)
        self.assertNotIn("param", out)

    def test_error_calling_llm_is_replaced(self):
        out = self.sanitize("Error calling LLM: The server had an error.")
        self.assertIsNotNone(out)
        assert out is not None
        self.assertTrue(out.startswith(FRIENDLY_FA))

    def test_default_error_message_is_replaced(self):
        out = self.sanitize("Sorry, I encountered an error calling the AI model.")
        self.assertIsNotNone(out)
        assert out is not None
        self.assertTrue(out.startswith(FRIENDLY_FA))

    def test_normal_text_passes_through_unchanged(self):
        for text in (
            "سلام، چطوری؟",
            "ساعت تو ایران ۱۱:۰۴ صبحه.",
            "Error handling is important.",  # "Error" mid-sentence is fine
        ):
            self.assertEqual(self.sanitize(text), text)

    def test_empty_is_dropped(self):
        self.assertIsNone(self.sanitize(""))
        self.assertIsNone(self.sanitize("   "))


class ConfigCase(unittest.TestCase):
    def test_channel_replies_rich_and_buttons(self):
        config = json.loads((REPO / "data" / "config.json").read_text(encoding="utf-8"))
        tg = config["channels"]["telegram"]
        # Round 4: answers must be real Telegram replies (runtime.py
        # send() only attaches reply_parameters when this is true).
        self.assertIs(tg.get("replyToMessage"), True)
        self.assertIs(tg.get("richMessages"), True)
        self.assertIs(tg.get("inlineKeyboards"), True)


class PatchMarkersCase(unittest.TestCase):
    def test_round4_code_not_in_venv_yet(self):
        # The .venv is round-2-patched only; round-4 must NOT be applied to
        # it by the tests (the deploy applies the patch on the server).
        venv_rt = (
            REPO / ".venv" / "lib" / "python3.12" / "site-packages"
            / "nanobot" / "channels" / "telegram" / "runtime.py"
        ).read_text(encoding="utf-8")
        for marker in (
            "_pega_sanitize_outbound",
            "pega gate unavailable; dropping group message",
            "timeout=25.0",
        ):
            self.assertNotIn(marker, venv_rt)
        for rel in (
            "providers/openai_compat_provider.py",
            "providers/anthropic_provider.py",
            "providers/azure_openai_provider.py",
        ):
            text = (
                REPO / ".venv" / "lib" / "python3.12" / "site-packages"
                / "nanobot" / rel
            ).read_text(encoding="utf-8")
            self.assertNotIn("_pega_err_msg", text)


if __name__ == "__main__":
    unittest.main()
