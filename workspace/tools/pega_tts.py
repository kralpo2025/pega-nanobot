#!/usr/bin/env python3
"""Voice messages for Pega (Nanobot version).

Prefers Gemini TTS (gemini-2.5-flash-preview-tts, Aoede for Persian,
Charon for English) when a Gemini key has been stored with
`pega_ctl.py gemini-key-set`; otherwise falls back to edge-tts
(fa-IR-DilaraNeural / en-US-AriaNeural).

Output is always OGG Opus (Telegram voice format) via ffmpeg, written to
the workspace voice/ directory. Prints {"ok": true, "file": "...",
"engine": "gemini"|"edge-tts"} — the agent attaches the file with the
`message` tool's media field, which the Telegram channel sends as a voice
note (send_voice).

Usage:
  python3 tools/pega_tts.py --text "سلام! چطوری؟" [--lang fa] [--out voice]
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import struct
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

VOICES = {"fa": ("Aoede", "fa-IR-DilaraNeural"), "en": ("Charon", "en-US-AriaNeural")}
GEMINI_MODEL = "gemini-2.5-flash-preview-tts"


def detect_text_lang(text: str, fallback: str = "fa") -> str:
    """Language of the text itself (Persian/Arabic script -> fa).

    The caller passes --lang from the turn's language, but a turn can
    drift (a Persian question answered in English, or an English script
    written for a Persian voice). The script of the actual text is the
    truth: Persian chars -> a Persian voice, Latin letters -> an English
    voice. A Persian voice reading English sounds broken, and vice
    versa — this is what the user reported (2026-12-06: "فارسی رو درست
    نمیتونه حرف بزنه"). Text with neither script falls back to the
    caller's --lang.
    """
    if re.search(r"[\u0600-\u06FF]", text or ""):
        return "fa"
    if re.search(r"[A-Za-z]", text or ""):
        return "en"
    return fallback


def _gemini_key() -> str | None:
    """Read the stored Gemini key from pega state (decrypted in-process)."""
    try:
        import pega_ctl

        state = pega_ctl.load_state()
        enc = state.get("gemini_key_enc")
        return pega_ctl.decrypt_secret(enc) if enc else None
    except Exception:
        return None


def _write_wav_pcm16(path: Path, pcm: bytes, sample_rate: int = 24000) -> None:
    with open(path, "wb") as fh:
        fh.write(b"RIFF")
        fh.write(struct.pack("<I", 36 + len(pcm)))
        fh.write(b"WAVEfmt ")
        fh.write(struct.pack("<IHHIIHH", 16, 1, 1, sample_rate, sample_rate * 2, 2, 16))
        fh.write(b"data")
        fh.write(struct.pack("<I", len(pcm)))
        fh.write(pcm)


def _to_ogg_opus(src: Path, dst: Path) -> bool:
    proc = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(src),
         "-c:a", "libopus", "-b:a", "64k", str(dst)],
        capture_output=True, text=True, timeout=120,
    )
    return proc.returncode == 0 and dst.exists() and dst.stat().st_size > 0


def _gemini_tts(text: str, lang: str, out_dir: Path) -> Path | None:
    import httpx

    key = _gemini_key()
    if not key:
        return None
    voice, _ = VOICES.get(lang, VOICES["fa"])
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent"
    )
    payload = {
        "contents": [{"parts": [{"text": text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
        },
    }
    try:
        with httpx.Client(timeout=60) as client:
            resp = client.post(url, params={"key": key}, json=payload)
        if resp.status_code != 200:
            return None
        body = resp.json()
        parts = body["candidates"][0]["content"]["parts"]
        audio_b64 = next(p["inlineData"]["data"] for p in parts if "inlineData" in p)
    except Exception:
        return None
    wav_path = out_dir / "gemini_tmp.wav"
    _write_wav_pcm16(wav_path, base64.b64decode(audio_b64))
    ogg_path = out_dir / "voice.ogg"
    if _to_ogg_opus(wav_path, ogg_path):
        wav_path.unlink(missing_ok=True)
        return ogg_path
    return None


def _edge_tts(text: str, lang: str, out_dir: Path) -> Path | None:
    try:
        import edge_tts
    except ImportError:
        return None
    _, voice = VOICES.get(lang, VOICES["fa"])
    mp3_path = out_dir / "edge_tmp.mp3"
    ogg_path = out_dir / "voice.ogg"
    try:
        import asyncio

        async def _run() -> None:
            communicate = edge_tts.Communicate(text, voice)
            await communicate.save(str(mp3_path))

        asyncio.run(_run())
    except Exception:
        return None
    # edge-tts can leave a 0-byte file when its endpoint is unreachable;
    # never feed an empty file to ffmpeg.
    if not mp3_path.exists() or mp3_path.stat().st_size == 0:
        mp3_path.unlink(missing_ok=True)
        return None
    if _to_ogg_opus(mp3_path, ogg_path):
        mp3_path.unlink(missing_ok=True)
        return ogg_path
    return None


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--text", required=True)
    p.add_argument("--lang", default="fa", choices=["fa", "en"])
    p.add_argument("--out", default="voice")
    args = p.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    # PEGA round 11: the voice follows the TEXT's script, not the
    # caller's --lang — a Persian script read by an English voice (or
    # vice versa) is what sounded broken to the user.
    lang = detect_text_lang(args.text, args.lang)

    result = _gemini_tts(args.text, lang, out_dir)
    engine = "gemini"
    if result is None:
        result = _edge_tts(args.text, lang, out_dir)
        engine = "edge-tts"
    if result is None:
        print(json.dumps({"ok": False, "error": "both Gemini TTS and edge-tts failed"},
                         ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, "file": str(result), "engine": engine}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
