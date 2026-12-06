"""Round-3 tests: the nanobot 0.4.2 patch (patches/patch_nanobot_0.4.2.py).

- Every anchor occurs exactly once in the installed (round-2-patched)
  .venv package — read-only checks, the .venv itself is never modified.
- The patch applies cleanly to COPIES of the installed package (the
  round-2 migration path the server deploy takes) AND to reconstructed
  pristine 0.4.2 copies (the fresh-install path), is idempotent on a
  second run, and leaves no duplicated helper definitions.
- data/config.json enables inline keyboards for the Telegram channel.

Run:  .venv/bin/python -m unittest discover -s tests -v
"""
import importlib.util
import json
import py_compile
import shutil
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
VENV_NANOBOT = REPO / ".venv" / "lib" / "python3.12" / "site-packages" / "nanobot"


def _load_patch():
    spec = importlib.util.spec_from_file_location(
        "patchmod", REPO / "patches" / "patch_nanobot_0.4.2.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PatchCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.P = _load_patch()

    def test_installed_version_is_expected(self):
        import nanobot

        self.assertEqual(nanobot.__version__, self.P.EXPECTED_VERSION)

    def test_all_anchors_occur_exactly_once(self):
        # Anchors are checked against RECONSTRUCTED PRISTINE 0.4.2 copies:
        # the .venv is round-2-patched, so the round-2 anchors that the
        # patch replaced no longer occur in it (count 0 there — expected).
        # The round-3 anchors are pristine text too, so they must also
        # occur exactly once in the .venv (round-2-patched) files — that is
        # what the server's migration path relies on.
        cases = [
            ("channels/telegram/runtime.py", self.P._RUNTIME_IMPORTS_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_BOT_COMMANDS_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_BUS_RE_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_DEDICATED_RE_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_START_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_HELP_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_FORWARD_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_PREGATE_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_CALLBACK_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_WIZARD_TEXT_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_SEND_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_HELPERS_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_SEND_SANITIZE_ANCHOR),
            ("providers/openai_compat_provider.py", self.P._OPENAI_COMPAT_ERROR_ANCHOR),
            ("providers/anthropic_provider.py", self.P._ANTHROPIC_ERROR_ANCHOR),
            ("providers/azure_openai_provider.py", self.P._AZURE_ERROR_ANCHOR),
            ("command/builtin.py", self.P._BUILTIN_IMPORT_ANCHOR),
            ("command/builtin.py", self.P._BUILTIN_REGISTER_ANCHOR),
            ("command/builtin.py", self.P._BUILTIN_SPEC_ANCHOR),
            ("command/builtin.py", self.P._BUILTIN_HELP_ANCHOR),
            ("command/builtin.py", self.P._BUILTIN_RESTART_ANCHOR),
            ("providers/unconfigured_provider.py", self.P._UNCONFIGURED_ANCHOR),
            ("utils/helpers.py", self.P._STATUS_ANCHOR),
            # Round 5: the watcher anchor is pristine text too.
            ("config/watcher.py", self.P._WATCHER_ANCHOR),
            # Round 8: the streaming-reply anchors are pristine text too
            # (no earlier step touched send_delta or the stream helpers).
            ("channels/telegram/runtime.py", self.P._RUNTIME_STREAM_REPLY_HEAD_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_LEGACY_STREAM_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_STREAM_INITIAL_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_STREAM_DRAFT_FALLBACK_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_STREAM_END_EXTRA_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_STREAM_RICH_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_STREAM_RICH_PERSIST_ANCHOR),
            # Round 9: the inline-mode anchors are pristine text too (no
            # earlier step touched the telegram imports, the _start_app
            # allowed_updates block, or the _on_callback_query def line).
            ("channels/telegram/runtime.py", self.P._RUNTIME_INLINE_TELEGRAM_IMPORT_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_INLINE_EXT_IMPORT_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_INLINE_HANDLERS_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_INLINE_METHODS_ANCHOR),
            # Round 10: the guest-mode register + methods anchors are
            # pristine text too (no earlier step touched the /start
            # handler line or the _on_callback_query def line). The two
            # allowed_updates anchors are POST-round-9 text, so they are
            # NOT checked here — the patch-apply tests below verify the
            # "guest_message" entries instead.
            ("channels/telegram/runtime.py", self.P._RUNTIME_GUEST_REGISTER_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_GUEST_METHODS_ANCHOR),
            # Round 11: the pristine anchors (no earlier step touched
            # send()'s head, the media loop, the converter, _strip_md_
            # block or the splitter tail). The helpers, send-route,
            # stream-delay, stream-end and legacy-tail anchors are
            # POST-round-4/8 text, so they are NOT checked here — the
            # patch-apply tests below verify the markers instead.
            ("channels/telegram/runtime.py", self.P._RUNTIME_R11_SEND_HEAD_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_R11_MEDIA_CAPTION_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_R11_BQ_CONVERTER_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_R11_BQ_RESTORE_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_R11_STRIP_MD_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_R11_SPLIT_MD_ANCHOR),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            base = self._copy_pkg(tmp)
            self._reverse_r2(base)
            for rel, anchor in cases:
                with self.subTest(anchor=anchor[:40]):
                    text = (base / rel).read_text(encoding="utf-8")
                    self.assertEqual(text.count(anchor), 1, f"pristine {rel}: anchor count != 1")
        for rel, anchor in (
            ("channels/telegram/runtime.py", self.P._RUNTIME_CALLBACK_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_WIZARD_TEXT_ANCHOR),
            ("channels/telegram/runtime.py", self.P._RUNTIME_HELPERS_ANCHOR),
        ):
            with self.subTest(anchor="venv " + anchor[:40]):
                text = (VENV_NANOBOT / rel).read_text(encoding="utf-8")
                self.assertEqual(text.count(anchor), 1, f"venv {rel}: anchor count != 1")

    def _reverse_r2(self, base):
        """Reverse round 2 on copies to reconstruct pristine 0.4.2."""
        P = self.P
        pairs = [
            (base / "channels/telegram/runtime.py", P._RUNTIME_IMPORTS_ANCHOR, P._RUNTIME_IMPORTS_REPLACEMENT),
            (base / "channels/telegram/runtime.py", P._RUNTIME_BOT_COMMANDS_ANCHOR, P._RUNTIME_BOT_COMMANDS_REPLACEMENT),
            (base / "channels/telegram/runtime.py", P._RUNTIME_BUS_RE_ANCHOR, P._RUNTIME_BUS_RE_REPLACEMENT),
            (base / "channels/telegram/runtime.py", P._RUNTIME_DEDICATED_RE_ANCHOR, P._RUNTIME_DEDICATED_RE_REPLACEMENT),
            (base / "channels/telegram/runtime.py", P._RUNTIME_START_ANCHOR, P._RUNTIME_START_REPLACEMENT),
            (base / "channels/telegram/runtime.py", P._RUNTIME_HELP_ANCHOR, P._RUNTIME_HELP_REPLACEMENT),
            (base / "channels/telegram/runtime.py", P._RUNTIME_FORWARD_ANCHOR, P._RUNTIME_FORWARD_REPLACEMENT),
            (base / "channels/telegram/runtime.py", P._RUNTIME_PREGATE_ANCHOR, P._RUNTIME_PREGATE_REPLACEMENT),
            (base / "channels/telegram/runtime.py", P._RUNTIME_SEND_ANCHOR, P._RUNTIME_SEND_REPLACEMENT),
            (base / "channels/telegram/runtime.py", P._RUNTIME_HELPERS_ANCHOR, P._RUNTIME_HELPERS_R2),
            (base / "command/builtin.py", P._BUILTIN_IMPORT_ANCHOR, P._BUILTIN_IMPORT_REPLACEMENT),
            (base / "command/builtin.py", P._BUILTIN_REGISTER_ANCHOR, P._BUILTIN_REGISTER_REPLACEMENT),
            (base / "command/builtin.py", P._BUILTIN_SPEC_ANCHOR, P._BUILTIN_SPEC_REPLACEMENT),
            (base / "command/builtin.py", P._BUILTIN_HELP_ANCHOR, P._BUILTIN_HELP_REPLACEMENT),
            (base / "command/builtin.py", P._BUILTIN_RESTART_ANCHOR, P._BUILTIN_RESTART_REPLACEMENT),
            (base / "providers/unconfigured_provider.py", P._UNCONFIGURED_ANCHOR, P._UNCONFIGURED_REPLACEMENT),
            (base / "utils/helpers.py", P._STATUS_ANCHOR, P._STATUS_REPLACEMENT),
        ]
        for path, anchor, repl in pairs:
            text = path.read_text(encoding="utf-8")
            self.assertIn(repl, text, f"reverse failed: {path.name}")
            self.assertEqual(text.count(repl), 1, f"reverse ambiguous: {path.name}")
            path.write_text(text.replace(repl, anchor, 1), encoding="utf-8")

    def test_round3_code_not_in_venv_yet(self):
        # The .venv is round-2-patched only; round-3 must NOT be applied to it
        # by the tests (the deploy applies the patch on the server).
        rt = (VENV_NANOBOT / "channels" / "telegram" / "runtime.py").read_text(encoding="utf-8")
        self.assertNotIn("_pega_handle_button", rt)
        self.assertNotIn("_pega_handle_wizard_text", rt)

    def _copy_pkg(self, dst):
        """Copy only the files the patch touches (plus the layout it needs)."""
        base = Path(dst) / "nanobot"
        for rel in (
            "channels/telegram/runtime.py",
            "command/builtin.py",
            "providers/unconfigured_provider.py",
            "providers/openai_compat_provider.py",
            "providers/anthropic_provider.py",
            "providers/azure_openai_provider.py",
            "utils/helpers.py",
            "config/watcher.py",
        ):
            src = VENV_NANOBOT / rel
            target = base / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
        return base

    def _run_patch(self, base):
        self.P._nanobot_dir = lambda: base
        return self.P.main()

    def _assert_patched_copy(self, base):
        rt = (base / "channels" / "telegram" / "runtime.py").read_text(encoding="utf-8")
        for marker in (
            "_pega_handle_button",
            "_pega_handle_wizard_text",
            "_pega_run_wizard",
            "_pega_wizard_status",
            "_pega_send_wizard_reply",
            # Round 4.
            "_pega_sanitize_outbound",
            "pega gate unavailable; dropping group message",
            "pega: dropping internal outbound text",
            "pega: replacing raw provider error in outbound text",
            # Round 8: streamed answers are real Telegram replies.
            "PEGA round 8",
            "reply_params: ReplyParameters | None = None,",
            "reply_parameters=reply_params,",
            # Round 9: Telegram inline mode (Vega-style).
            "PEGA round 9",
            "_on_inline_query",
            "_pega_inline_results",
            "InlineQueryHandler(self._on_inline_query)",
            '"inline_query"',
            # Round 10: Telegram Guest Mode (Bot API 10.0).
            "PEGA round 10",
            "_on_guest_message",
            "_pega_guest_result",
            "filters.UpdateType.GUEST_MESSAGE",
            '"guest_message"',
            'allowed_updates = ["message", "callback_query", "inline_query", "guest_message"]',
            'allowed_updates = ["message", "inline_query", "guest_message"]',
            # Round 11: one reply per trigger, real collapsibles.
            "PEGA round 11",
            "_pega_is_narration_or_confirmation",
            "_pega_strip_empty_tables",
            "_pega_balance_blockquotes",
            "_pega_turn_state",
            "_pega_flush_pending_texts",
            "_pega_media_caption",
            "pega: dropping progress event, never a chat message",
            "pega: holding message-tool text for turn end",
            "pega: dropping intermediate stream segment",
            "pega: dropping confirmation-only final text after media",
            "no Telegram message is created while the",
            '"<blockquote expandable>"',
        ):
            self.assertIn(marker, rt)
        # The guest handler must be registered FIRST — a guest update's
        # effective_message IS the guest message, so /start and the
        # general message handler would otherwise match it first.
        self.assertLess(
            rt.index("filters.UpdateType.GUEST_MESSAGE"),
            rt.index('filters.Regex(r"^/start'),
        )
        self.assertLess(
            rt.index("filters.UpdateType.GUEST_MESSAGE"),
            rt.index("self._on_message"),
        )
        for name in (
            "_pega_run", "_pega_gate_update", "_pega_react",
            "_pega_handle_button", "_pega_handle_wizard_text",
            "_pega_sanitize_outbound",
            "_on_inline_query", "_pega_inline_results",
            "_on_guest_message", "_pega_guest_result",
            # Round 11 helpers.
            "_pega_is_narration_or_confirmation", "_pega_strip_empty_tables",
            "_pega_balance_blockquotes", "_pega_turn_state",
            "_pega_flush_pending_texts", "_pega_media_caption",
        ):
            # "def NAME(" counts async defs too ("async def NAME(" contains
            # it); the trailing "(" keeps _pega_run apart from _pega_run_*.
            self.assertEqual(rt.count(f"def {name}("), 1, f"duplicated helper {name}")
        self.assertIn("timeout=25.0", rt)
        for rel in (
            "providers/openai_compat_provider.py",
            "providers/anthropic_provider.py",
            "providers/azure_openai_provider.py",
        ):
            text = (base / rel).read_text(encoding="utf-8")
            self.assertIn("_pega_err_msg", text)
            self.assertNotIn('msg = f"Error: {body_text.strip()[:500]}"', text)
            self.assertNotIn('msg = f"Error: {payload_text.strip()[:500]}"', text)
            self.assertNotIn('msg = f"Error: {body_text[:500]}"', text)
        handler = (base / "command" / "pega_commands.py").read_text(encoding="utf-8")
        self.assertIn("cmd_pegamodel", handler)
        # Round 6: the config watcher must poll with plain asyncio —
        # no watchfiles, no inotify. (The docstring mentions
        # force_polling/RustNotify when explaining round 5, so assert on
        # the code patterns, with the call paren / trailing comma.)
        watcher = (base / "config" / "watcher.py").read_text(encoding="utf-8")
        self.assertIn("_signature()", watcher)
        self.assertIn("await asyncio.sleep(1.0)", watcher)
        self.assertNotIn("awatch(", watcher)
        self.assertNotIn("force_polling=True,", watcher)
        self.assertNotIn("RustNotify(", watcher)
        for path in (
            base / "channels" / "telegram" / "runtime.py",
            base / "command" / "builtin.py",
            base / "command" / "pega_commands.py",
            base / "providers" / "unconfigured_provider.py",
            base / "providers" / "openai_compat_provider.py",
            base / "providers" / "anthropic_provider.py",
            base / "providers" / "azure_openai_provider.py",
            base / "utils" / "helpers.py",
            base / "config" / "watcher.py",
        ):
            py_compile.compile(str(path), doraise=True)

    def test_patch_applies_to_round2_migration_copies_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self._copy_pkg(tmp)
            self.assertEqual(self._run_patch(base), 0)
            self._assert_patched_copy(base)
            # Second run: everything "already applied", still RC 0.
            self.assertEqual(self._run_patch(base), 0)
            self._assert_patched_copy(base)

    def test_patch_applies_to_pristine_copies_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self._copy_pkg(tmp)
            # Reverse round 2 on the copies to reconstruct pristine 0.4.2.
            self._reverse_r2(base)
            for path in (
                base / "channels/telegram/runtime.py",
                base / "command/builtin.py",
                base / "providers/unconfigured_provider.py",
                base / "utils/helpers.py",
            ):
                self.assertNotIn("pega", path.read_text(encoding="utf-8").lower())
            self.assertEqual(self._run_patch(base), 0)
            self._assert_patched_copy(base)
            self.assertEqual(self._run_patch(base), 0)
            self._assert_patched_copy(base)

    def test_config_enables_inline_keyboards(self):
        config = json.loads((REPO / "data" / "config.json").read_text(encoding="utf-8"))
        tg = config["channels"]["telegram"]
        self.assertIs(tg.get("inlineKeyboards"), True)
        self.assertIs(tg.get("richMessages"), True)

    def test_handler_and_patch_compile(self):
        for path in (
            REPO / "patches" / "nanobot_pega_commands.py",
            REPO / "patches" / "patch_nanobot_0.4.2.py",
            REPO / "workspace" / "tools" / "pega_ctl.py",
        ):
            py_compile.compile(str(path), doraise=True)


if __name__ == "__main__":
    unittest.main()
