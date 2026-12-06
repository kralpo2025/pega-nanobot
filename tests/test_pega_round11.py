"""Round-11 tests: one reply per trigger, Persian that stays Persian,
real tables, real collapsibles, full rich palette (2026-12-06).

Live test in kralop (2026-12-06 ~15:50): one question («پگا تو ویس
اخرین اخبار ایران و جهان رو بگو») produced 8–9 separate reply messages
("Gate allows. Let me get the latest news." / "Let me pull concrete
headlines." / "Let me grab concrete recent headlines…" / "I have enough
current news. Let me generate the voice message." / the voice / a caption
/ "The voice message … has been sent to the group."). Only the voice was
needed. The same test showed: English narration for a Persian question,
empty <pre> tables (borders only, no data), a long story sent as plain
long text with literal "<blockquote expandable>" tags visible, and a
barely-used rich palette.

The tests drive the FULLY patched telegram runtime (the patch's main()
runs on a temp copy of the installed package) with a fake Bot API.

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
import signal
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
import pega_tts  # noqa: E402
from nanobot.bus.events import OutboundMessage  # noqa: E402
from nanobot.bus.outbound_events import ProgressEvent  # noqa: E402

VENV_NANOBOT = REPO / ".venv" / "lib" / "python3.12" / "site-packages" / "nanobot"

KRALOP_ID = -100222
BOT = {"id": 9038765370, "username": "Pega_aiBot"}


def _load_patch():
    spec = importlib.util.spec_from_file_location(
        "patchmod_r11", REPO / "patches" / "patch_nanobot_0.4.2.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeMessage:
    def __init__(self, message_id):
        self.message_id = message_id


class _FakeBot:
    """Records Bot API calls; send_* return rising message ids."""

    def __init__(self):
        self.sent = []       # send_message calls (text messages)
        self.edited = []     # edit_message_text calls
        self.voice = []      # send_voice calls
        self.photos = []     # send_photo calls
        self.media = []      # send_video/send_audio/send_document calls
        self.api_calls = []  # do_api_request calls (sendRichMessage*)
        self._next_id = 1000

    async def send_message(self, chat_id, text, parse_mode=None,
                           reply_parameters=None, reply_markup=None, **kwargs):
        self._next_id += 1
        self.sent.append({
            "chat_id": chat_id, "text": text, "message_id": self._next_id,
            "parse_mode": parse_mode, "reply_parameters": reply_parameters,
        })
        return _FakeMessage(self._next_id)

    async def send_voice(self, chat_id, voice, filename=None, caption=None,
                         parse_mode=None, reply_parameters=None, **kwargs):
        self._next_id += 1
        self.voice.append({
            "chat_id": chat_id, "message_id": self._next_id,
            "caption": caption, "parse_mode": parse_mode,
            "reply_parameters": reply_parameters,
        })
        return _FakeMessage(self._next_id)

    async def send_photo(self, chat_id, photo, filename=None, caption=None,
                         parse_mode=None, reply_parameters=None, **kwargs):
        self._next_id += 1
        self.photos.append({
            "chat_id": chat_id, "message_id": self._next_id,
            "caption": caption, "parse_mode": parse_mode,
        })
        return _FakeMessage(self._next_id)

    async def send_video(self, chat_id, video, filename=None, caption=None,
                         parse_mode=None, reply_parameters=None, **kwargs):
        self._next_id += 1
        self.media.append({
            "kind": "video", "chat_id": chat_id, "message_id": self._next_id,
            "caption": caption, "parse_mode": parse_mode,
        })
        return _FakeMessage(self._next_id)

    async def send_audio(self, chat_id, audio, filename=None, caption=None,
                         parse_mode=None, reply_parameters=None, **kwargs):
        self._next_id += 1
        self.media.append({
            "kind": "audio", "chat_id": chat_id, "message_id": self._next_id,
            "caption": caption, "parse_mode": parse_mode,
        })
        return _FakeMessage(self._next_id)

    async def send_document(self, chat_id, document, filename=None, caption=None,
                            parse_mode=None, reply_parameters=None, **kwargs):
        self._next_id += 1
        self.media.append({
            "kind": "document", "chat_id": chat_id, "message_id": self._next_id,
            "caption": caption, "parse_mode": parse_mode,
        })
        return _FakeMessage(self._next_id)

    async def send_chat_action(self, chat_id, action, **kwargs):
        return True

    async def set_message_reaction(self, chat_id, message_id, reaction=None, **kwargs):
        return True

    async def edit_message_text(self, chat_id, message_id, text,
                                parse_mode=None, **kwargs):
        self.edited.append({
            "chat_id": chat_id, "message_id": message_id, "text": text,
            "parse_mode": parse_mode,
        })
        return _FakeMessage(message_id)

    async def do_api_request(self, method, api_kwargs=None, **kwargs):
        self.api_calls.append({"method": method, "api_kwargs": api_kwargs or {}})
        return True


def _patched_runtime():
    """Apply the full patch to a temp copy and load its telegram runtime."""
    tmp = tempfile.TemporaryDirectory()
    base = Path(tmp.name) / "nanobot"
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
        dst = base / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    patch = _load_patch()
    patch._nanobot_dir = lambda: base
    assert patch.main() == 0
    rt_path = base / "channels" / "telegram" / "runtime.py"
    spec = importlib.util.spec_from_file_location(
        "pega_r11_telegram_runtime", rt_path
    )
    assert spec is not None and spec.loader is not None
    rt = importlib.util.module_from_spec(spec)
    sys.modules["pega_r11_telegram_runtime"] = rt
    spec.loader.exec_module(rt)
    return rt, tmp


class _ChannelMixin:
    def _channel(self, rt, bot, reply_to_message=True, rich_disabled=False):
        channel = object.__new__(rt.TelegramChannel)
        channel.config = rt.TelegramConfig(
            enabled=True, token="dummy",
            reply_to_message=reply_to_message,
            rich_messages=True, streaming=True,
            react_emoji="",
        )
        channel._app = types.SimpleNamespace(bot=bot)
        channel._app_ready = asyncio.Event()
        channel._app_ready.set()
        channel._stream_bufs = {}
        channel._typing_tasks = {}
        channel._message_threads = {}
        channel._rich_send_disabled = rich_disabled
        channel._running = True
        channel.logger = logging.getLogger("pega_test_round11")
        return channel

    def _voice_file(self, tmp):
        path = Path(tmp.name) / "news.ogg"
        path.write_bytes(b"OggS" + b"\x00" * 64)
        return str(path)


class SilenceCase(unittest.TestCase, _ChannelMixin):
    """One reply per trigger: no narration, no progress, no confirmations."""

    @classmethod
    def setUpClass(cls):
        cls.rt, cls._tmp = _patched_runtime()

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop("pega_r11_telegram_runtime", None)
        cls._tmp.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_news_voice_turn_sends_exactly_one_message(self):
        # The kralop replay (2026-12-06): "پگا تو ویس اخرین اخبار ایران
        # و جهان رو بگو" — 4 narration segments, a voice call, a
        # confirmation call, and a final streamed confirmation. The user
        # sees exactly ONE message: the voice (with its caption).
        bot = _FakeBot()
        channel = self._channel(self.rt, bot, rich_disabled=True)
        meta = {"message_id": 91, "is_group": True}
        chat = "-100222"
        narration = [
            "Gate allows. Let me get the latest news.",
            "Let me pull concrete headlines.",
            "Let me grab concrete recent headlines from a couple of sources.",
            "I have enough current news. Let me generate the voice message.",
        ]
        for segment in narration:
            asyncio.run(channel.send_delta(chat, segment, meta, stream_id="s1"))
            self.assertEqual(len(bot.sent) + len(bot.voice), 0,
                             f"intermediate segment leaked: {segment!r}")
            asyncio.run(channel.send_delta(
                chat, "", meta, stream_id="s1", stream_end=True, resuming=True,
            ))
            self.assertEqual(len(bot.sent) + len(bot.voice), 0,
                             f"intermediate stream end leaked: {segment!r}")
        # The voice call (message tool, media + text).
        voice_path = self._voice_file(self.tmp)
        asyncio.run(channel.send(OutboundMessage(
            channel="telegram", chat_id=chat,
            content="🎙️ ویس خبرهای امروز ایران و جهان",
            media=[voice_path],
            metadata={"message_id": 91},
        )))
        self.assertEqual(len(bot.voice), 1, "the voice message must be sent")
        self.assertEqual(len(bot.sent), 0, "media text must be a caption, not a message")
        self.assertIn("ویس خبرهای امروز", bot.voice[0]["caption"] or "")
        self.assertEqual(bot.voice[0]["parse_mode"], "HTML")
        # The "task done" confirmation call.
        asyncio.run(channel.send(OutboundMessage(
            channel="telegram", chat_id=chat,
            content="The voice message with today's Iran & world news has been sent to the group. 🎙️",
            metadata={"message_id": 91},
        )))
        self.assertEqual(len(bot.sent), 0, "confirmation must be held, not sent")
        # The final streamed segment (the same confirmation, streamed).
        asyncio.run(channel.send_delta(
            chat, "The voice message with today's Iran & world news has been sent to the group. 🎙️",
            meta, stream_id="s1",
        ))
        asyncio.run(channel.send_delta(
            chat, "", meta, stream_id="s1", stream_end=True, resuming=False,
        ))
        self.assertEqual(len(bot.voice), 1, "exactly one message total: the voice")
        self.assertEqual(len(bot.sent), 0, "no confirmation message after the voice")
        self.assertEqual(len(bot.edited), 0)

    def test_intermediate_segments_discarded_group(self):
        # Three "Let me…" segments before the tool calls, then the real
        # answer: exactly one message, quoting the trigger.
        bot = _FakeBot()
        channel = self._channel(self.rt, bot, rich_disabled=True)
        meta = {"message_id": 55, "is_group": True}
        chat = "-100222"
        for segment in ("Let me check that.", "Let me search for it.",
                        "I have the answer now."):
            asyncio.run(channel.send_delta(chat, segment, meta, stream_id="s1"))
            asyncio.run(channel.send_delta(
                chat, "", meta, stream_id="s1", stream_end=True, resuming=True,
            ))
        self.assertEqual(len(bot.sent), 0)
        asyncio.run(channel.send_delta(chat, "این جواب نهایی است.", meta, stream_id="s1"))
        asyncio.run(channel.send_delta(
            chat, "", meta, stream_id="s1", stream_end=True, resuming=False,
        ))
        self.assertEqual(len(bot.sent), 1)
        self.assertEqual(bot.sent[0]["reply_parameters"].message_id, 55)
        self.assertNotIn("Let me", bot.sent[0]["text"])

    def test_no_english_work_report_in_group_turn(self):
        # A Persian trigger must get a Persian answer and no English
        # work-report anywhere in the turn.
        bot = _FakeBot()
        channel = self._channel(self.rt, bot, rich_disabled=True)
        meta = {"message_id": 55, "is_group": True}
        chat = "-100222"
        asyncio.run(channel.send_delta(
            chat, "Gate allows. Let me get the latest news.", meta, stream_id="s1"))
        asyncio.run(channel.send_delta(
            chat, "", meta, stream_id="s1", stream_end=True, resuming=True))
        asyncio.run(channel.send_delta(
            chat, "خبرهای امروز: دلار بالا رفت.", meta, stream_id="s1"))
        asyncio.run(channel.send_delta(
            chat, "", meta, stream_id="s1", stream_end=True, resuming=False))
        self.assertEqual(len(bot.sent), 1)
        text = bot.sent[0]["text"]
        self.assertNotIn("Gate allows", text)
        self.assertNotIn("Let me", text)
        self.assertNotIn("has been sent", text)
        self.assertIn("خبرهای امروز", text)

    def test_progress_event_never_sent(self):
        # A ProgressEvent (a thought / "Let me…" narration) reaching
        # send() must not become a chat message.
        bot = _FakeBot()
        channel = self._channel(self.rt, bot, rich_disabled=True)
        asyncio.run(channel.send(OutboundMessage(
            channel="telegram", chat_id="-100222",
            content="Let me pull concrete headlines.",
            event=ProgressEvent(content="Let me pull concrete headlines."),
            metadata={"message_id": 55},
        )))
        self.assertEqual(len(bot.sent), 0)
        self.assertEqual(len(bot.api_calls), 0)

    def test_wizard_reply_still_sent(self):
        # Wizard/system replies (render_as == "text") are NOT
        # message-tool calls and must still go through.
        bot = _FakeBot()
        channel = self._channel(self.rt, bot, rich_disabled=True)
        asyncio.run(channel.send(OutboundMessage(
            channel="telegram", chat_id="7419222963",
            content="مدل با موفقیت اضافه شد.",
            metadata={"render_as": "text", "message_id": 12},
        )))
        self.assertEqual(len(bot.sent), 1)
        self.assertIn("مدل با موفقیت اضافه شد", bot.sent[0]["text"])

    def test_message_tool_text_only_held_then_flushed(self):
        # A turn with ONLY message-tool texts and no final streamed
        # message must not vanish: the last held text is the safety net.
        bot = _FakeBot()
        channel = self._channel(self.rt, bot, rich_disabled=True)
        meta = {"message_id": 55, "is_group": True}
        chat = "-100222"
        asyncio.run(channel.send(OutboundMessage(
            channel="telegram", chat_id=chat,
            content="این جواب اصلی است.",
            metadata={"message_id": 55},
        )))
        self.assertEqual(len(bot.sent), 0, "held until turn end")
        # Turn ends with no streamed text at all.
        asyncio.run(channel.send_delta(
            chat, "", meta, stream_id="s1", stream_end=True, resuming=False,
        ))
        self.assertEqual(len(bot.sent), 1)
        self.assertIn("این جواب اصلی است", bot.sent[0]["text"])

    def test_message_tool_text_dropped_when_final_answer_exists(self):
        # A held message-tool text is intermediate narration once the
        # final streamed answer exists — it must not become a 2nd message.
        bot = _FakeBot()
        channel = self._channel(self.rt, bot, rich_disabled=True)
        meta = {"message_id": 55, "is_group": True}
        chat = "-100222"
        asyncio.run(channel.send(OutboundMessage(
            channel="telegram", chat_id=chat,
            content="Let me generate the voice message.",
            metadata={"message_id": 55},
        )))
        asyncio.run(channel.send_delta(chat, "جواب نهایی اینجاست.", meta, stream_id="s1"))
        asyncio.run(channel.send_delta(
            chat, "", meta, stream_id="s1", stream_end=True, resuming=False,
        ))
        self.assertEqual(len(bot.sent), 1)
        self.assertIn("جواب نهایی اینجاست", bot.sent[0]["text"])
        self.assertNotIn("Let me", bot.sent[0]["text"])

    def test_narration_and_confirmation_detection(self):
        is_bad = self.rt.TelegramChannel._pega_is_narration_or_confirmation
        for text in (
            "Gate allows. Let me get the latest news.",
            "Let me pull concrete headlines.",
            "The voice message with today's Iran & world news has been sent to the group. 🎙️",
            "فرستاده شد ✅",
            "انجام شد",
        ):
            self.assertTrue(is_bad(text), f"should be narration/confirmation: {text!r}")
        for text in (
            "بله کرال، اینجام! بگو چه خبره",
            "🎙️ ویس خبرهای امروز ایران و جهان",
            "خبرهای امروز: دلار بالا رفت و طلا گران شد.",
        ):
            self.assertFalse(is_bad(text), f"should be a real answer: {text!r}")


class BlockquoteCase(unittest.TestCase, _ChannelMixin):
    """Long text renders as a real expandable blockquote — no visible tags."""

    @classmethod
    def setUpClass(cls):
        cls.rt, cls._tmp = _patched_runtime()

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop("pega_r11_telegram_runtime", None)
        cls._tmp.cleanup()

    def test_converter_keeps_expandable_blockquote(self):
        html = self.rt._markdown_to_telegram_html(
            "<blockquote expandable>قصه طولانی…</blockquote>"
        )
        self.assertIn("<blockquote expandable>", html)
        self.assertIn("</blockquote>", html)
        self.assertNotIn("&lt;blockquote", html)
        self.assertNotIn("blockquote expandable&gt;", html)

    def test_converter_formats_inside_blockquote(self):
        html = self.rt._markdown_to_telegram_html(
            "<blockquote expandable>این **مهم** است.</blockquote>"
        )
        self.assertIn("<blockquote expandable>", html)
        self.assertIn("<b>مهم</b>", html)
        self.assertNotIn("&lt;blockquote", html)

    def test_strip_md_block_removes_blockquote_tags(self):
        plain = self.rt._strip_md_block(
            "<blockquote expandable>متن داستان</blockquote>"
        )
        self.assertEqual(plain, "متن داستان")
        self.assertNotIn("blockquote", plain)

    def test_splitter_never_splits_inside_blockquote(self):
        body = "متن " * 200
        text = f"خلاصه کوتاه.\n\n<blockquote expandable>{body}</blockquote>\n\nپایان."
        chunks = self.rt._split_telegram_markdown(text, 400)
        self.assertGreater(len(chunks), 1, "test text must actually split")
        for chunk in chunks:
            opens = chunk.count("<blockquote")
            closes = chunk.count("</blockquote>")
            self.assertEqual(opens, closes, f"unbalanced chunk: {chunk[:80]!r}")
            self.assertNotIn("<blockquote expand", chunk.replace("<blockquote expandable>", ""))
        joined = "".join(chunks)
        self.assertIn("خلاصه کوتاه.", joined)
        self.assertIn("پایان.", joined)

    def test_splitter_adversarial_fuzz(self):
        """Every cut position, every tag position: chunks stay balanced.

        Regression for the close-tag straddle (a cut inside "</blockquote>"
        left a partial "</bl" + a duplicate full close) and the opening-tag
        straddle (a cut 1–3 chars into "<blockquote" split the tag across
        chunks, so the close ended up alone). A 5 s alarm per split fails
        the test instead of hanging the suite if the loop ever regresses.
        A lone close with no open is malformed input — the splitter never
        receives it (_pega_balance_blockquotes strips stray closers
        upstream) — so the fuzz only uses well-formed texts.
        """

        def _hang(signum, frame):
            raise TimeoutError("splitter hung")

        signal.signal(signal.SIGALRM, _hang)
        texts = []
        for n in (50, 200, 800, 3000):
            body = "متن " * (n // 4)
            texts.append(f"خلاصه.\n\n<blockquote expandable>{body}</blockquote>\n\nپایان.")
            texts.append(f"<blockquote>{body}</blockquote>")
            texts.append(f"قبل\n<blockquote expandable>{body}</blockquote>بعد")
            texts.append(f"متن کوتاه <blockquote expandable>{body}</blockquote> دنباله " + "x " * 500)
        for pad in range(0, 30):
            texts.append("a " * pad + "<blockquote expandable>" + "متن " * 100 + "</blockquote> پایان")
            texts.append("b " * pad + "<blockquote>" + "متن " * 100 + "</blockquote>" + " " * 3 + "پایان")
            texts.append("<blockquote>" + "x" * 50 + "</blockquote>" + " y" * 200)
        # Opening tag starting near a max_len boundary, no space before it.
        for lead in (50, 53, 55, 57, 59, 60, 61, 90):
            texts.append("x" * lead + "<blockquote expandable>" + "متن " * 100 + "</blockquote> پایان")
            texts.append("y" * lead + " " + "<blockquote>" + "متن " * 80 + "</blockquote>")
        try:
            for max_len in (60, 100, 400, 4096):
                for text in texts:
                    signal.alarm(5)
                    chunks = self.rt._split_telegram_markdown(text, max_len)
                    signal.alarm(0)
                    for chunk in chunks:
                        self.assertEqual(
                            chunk.count("<blockquote"), chunk.count("</blockquote>"),
                            f"unbalanced chunk at max_len={max_len}: {chunk[:80]!r}",
                        )
                        self.assertNotIn(
                            "<blockquote expand",
                            chunk.replace("<blockquote expandable>", ""),
                        )
                        self.assertNotIn("</blockquot", chunk.replace("</blockquote>", ""))
                        self.assertNotIn(
                            "<blockquot",
                            chunk.replace("<blockquote expandable>", "").replace("<blockquote>", ""),
                        )
        finally:
            signal.alarm(0)

    def test_streamed_long_answer_with_blockquote_is_html(self):
        # A long streamed answer with an expandable blockquote arrives
        # as ONE message, sent with HTML parse mode, tags rendered.
        bot = _FakeBot()
        channel = self._channel(self.rt, bot, rich_disabled=True)
        meta = {"message_id": 55, "is_group": True}
        chat = "-100222"
        story = (
            "خلاصه: قصه‌ای کوتاه.\n\n"
            "<blockquote expandable>"
            + "روزی روزگاری در شهری دور… " * 40
            + "</blockquote>"
        )
        asyncio.run(channel.send_delta(chat, story, meta, stream_id="s1"))
        self.assertEqual(len(bot.sent), 0, "nothing sent while streaming")
        asyncio.run(channel.send_delta(
            chat, "", meta, stream_id="s1", stream_end=True, resuming=False,
        ))
        self.assertEqual(len(bot.sent), 1)
        sent = bot.sent[0]
        self.assertEqual(sent["parse_mode"], "HTML")
        self.assertIn("<blockquote expandable>", sent["text"])
        self.assertIn("</blockquote>", sent["text"])
        self.assertNotIn("&lt;blockquote", sent["text"])
        self.assertEqual(sent["reply_parameters"].message_id, 55)

    def test_legacy_tail_sent_as_html(self):
        # _start_legacy_stream's tail used to go out with NO parse_mode,
        # so the tags arrived literally. Now it is HTML.
        bot = _FakeBot()
        channel = self._channel(self.rt, bot, rich_disabled=True)
        buf = self.rt._StreamBuf(stream_id="s9")
        buf.text = "<blockquote expandable>قصه کوتاه.</blockquote>"
        asyncio.run(channel._start_legacy_stream(-100222, buf, {}))
        self.assertEqual(len(bot.sent), 1)
        sent = bot.sent[0]
        self.assertEqual(sent["parse_mode"], "HTML")
        self.assertIn("<blockquote expandable>", sent["text"])
        self.assertNotIn("&lt;blockquote", sent["text"])

    def test_balance_blockquotes_closes_unclosed(self):
        balance = self.rt.TelegramChannel._pega_balance_blockquotes
        self.assertEqual(
            balance("<blockquote expandable>متن"),
            "<blockquote expandable>متن</blockquote>",
        )
        self.assertEqual(balance("متن</blockquote>"), "متن")
        self.assertEqual(
            balance("<blockquote>الف</blockquote>"), "<blockquote>الف</blockquote>"
        )


class EmptyTableCase(unittest.TestCase, _ChannelMixin):
    """A table MUST contain real data — never an empty skeleton."""

    @classmethod
    def setUpClass(cls):
        cls.rt, cls._tmp = _patched_runtime()

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop("pega_r11_telegram_runtime", None)
        cls._tmp.cleanup()

    def test_empty_pre_table_stripped(self):
        strip = self.rt.TelegramChannel._pega_strip_empty_tables
        empty = "<pre>┌───┬───┐\n│   │   │\n├───┼───┤\n│   │   │\n└───┴───┘</pre>"
        self.assertEqual(strip(empty + "\nمتن بعد"), "متن بعد")
        self.assertEqual(strip("<pre>───────\n───────</pre>"), "")

    def test_empty_markdown_table_stripped(self):
        strip = self.rt.TelegramChannel._pega_strip_empty_tables
        empty = "|---|---|---|\n|---|---|---|\n|   |   |   |"
        self.assertEqual(strip(empty), "")
        self.assertEqual(strip("متن\n\n" + empty + "\n\nبعد"), "متن\n\nبعد")

    def test_table_with_data_kept(self):
        strip = self.rt.TelegramChannel._pega_strip_empty_tables
        table = "<pre>طلا      قیمت\n──────────────\nسکه      ۹۰٬۰۰۰٬۰۰۰</pre>"
        self.assertEqual(strip(table), table)
        md = "| ارز | قیمت |\n|---|---|\n| دلار | ۳٬۰۰۰٬۰۰۰ |"
        self.assertEqual(strip(md), md)

    def test_streamed_empty_table_never_sent(self):
        # An answer that is ONLY an empty table is stripped to nothing —
        # and nothing is sent (the skill must fetch data or say so).
        bot = _FakeBot()
        channel = self._channel(self.rt, bot, rich_disabled=True)
        meta = {"message_id": 77, "is_group": False}
        chat = "7419222963"
        asyncio.run(channel.send_delta(
            chat, "<pre>┌───┬───┐\n│   │   │\n└───┴───┘</pre>",
            meta, stream_id="s1",
        ))
        asyncio.run(channel.send_delta(
            chat, "", meta, stream_id="s1", stream_end=True, resuming=False,
        ))
        self.assertEqual(len(bot.sent), 0)
        self.assertEqual(
            [c for c in bot.api_calls if c["method"] == "sendRichMessage"], []
        )


class LanguageCase(unittest.TestCase):
    """Persian in → Persian out; Persian text → a Persian voice."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        pega_ctl.STATE_PATH = base / "pega_state.json"
        pega_ctl.KEY_PATH = base / ".pega_fernet.key"
        self._old_token = os.environ.get("BOT_TOKEN")
        os.environ["BOT_TOKEN"] = "dummy"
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

    def test_gate_payload_spells_out_persian(self):
        self._seed()
        payload = self._gate(KRALOP_ID, "پگا تو ویس اخرین اخبار ایران و جهان رو بگو")
        self.assertEqual(payload["language"], "fa")
        self.assertIn("IN PERSIAN", payload["reply_in"])
        self.assertIn("فارسی", payload["reply_in"])

    def test_gate_payload_spells_out_english(self):
        self._seed()
        payload = self._gate(KRALOP_ID, "Pega tell me the latest news")
        self.assertEqual(payload["language"], "en")
        self.assertIn("IN ENGLISH", payload["reply_in"])

    def test_tts_detects_persian_script(self):
        self.assertEqual(pega_tts.detect_text_lang("سلام، امروز هوا خوب است"), "fa")
        # Persian script wins even if the caller thought it was English.
        self.assertEqual(
            pega_tts.detect_text_lang("سلام، امروز هوا خوب است", "en"), "fa"
        )

    def test_tts_detects_english_script(self):
        self.assertEqual(pega_tts.detect_text_lang("Hello, how are you?"), "en")
        self.assertEqual(
            pega_tts.detect_text_lang("Hello, how are you?", "fa"), "en"
        )

    def test_tts_falls_back_to_caller_lang(self):
        self.assertEqual(pega_tts.detect_text_lang("12345", "en"), "en")
        self.assertEqual(pega_tts.detect_text_lang("", "fa"), "fa")

    def test_soul_and_agents_state_language_rule(self):
        soul = (REPO / "workspace" / "SOUL.md").read_text(encoding="utf-8")
        self.assertIn("HARD RULE", soul)
        self.assertIn("reply_in", soul)
        agents = (REPO / "workspace" / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("HARD RULE", agents)
        self.assertIn("One reply per trigger", agents)
        self.assertIn("narrate the gate", agents)

    def test_rich_skill_forbids_empty_tables_and_names_palette(self):
        skill = (REPO / "workspace" / "skills" / "pega-rich" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("Never emit an empty", skill)
        self.assertIn("<blockquote expandable>", skill)
        self.assertIn("<tg-spoiler>", skill)
        self.assertIn("https://rich.kral.cc.cd/", skill)
        self.assertIn("Not emittable as text", skill)

    def test_dockerfile_arg_is_round11_and_smoke_test_intact(self):
        dockerfile = (REPO / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("ARG PEGA_BUILD=round11-20261206", dockerfile)
        self.assertIn("pega_ctl.py", dockerfile)
        self.assertIn('"action": "allow"', dockerfile)


if __name__ == "__main__":
    unittest.main()
