---
name: pega-tts
description: Voice messages for Pega — speak naturally with a good TTS voice (Gemini TTS preferred, edge-tts fallback). Use whenever a user asks Pega to send a voice message or to speak. (Pega — the group bot.)
---

# pega-tts

Pega must sound natural and clear — never garbled. Speak like a person,
not a robot.

```bash
python3 tools/pega_tts.py --text "…" [--lang fa|en] [--out voice]
```

- Output is always **OGG Opus** (Telegram voice format), in `workspace/voice/`.
- Engine order: **Gemini TTS first** (`gemini-2.5-flash-preview-tts`,
  Aoede for Persian, Charon for English) when a Gemini key has been stored
  with `pega_ctl.py gemini-key-set`; otherwise **edge-tts**
  (fa-IR-DilaraNeural / en-US-AriaNeural).
- The script prints `{"ok": true, "file": "…", "engine": "gemini"|"edge-tts"}`.

## How to deliver

Send the `.ogg` file with the `message` tool's **media** field — the
Telegram channel sends it as a voice note (`send_voice`).

## Rules

- Voice answers are **short**: 1–2 sentences. Long text belongs in text.
- Match the caller's language: Persian → `fa`, English → `en`.
- If both engines fail, fall back to a **text** answer and say honestly
  that voice is not working right now — never claim you sent a voice
  message you did not send.
- Never read out tokens, keys, or config values in a voice message.
