#!/usr/bin/env python3
"""Varied Telegram reactions for Pega (Nanobot version).

Picks a reaction emoji from the message content (greeting / thanks / joke /
question / celebration / ...) and otherwise rotates deterministically by
message id — never one fixed reaction, never always ❤️ or always 👍.

Usage:
  python3 tools/pega_react.py --chat-id <id> --message-id <n> --text "..."
  python3 tools/pega_react.py --chat-id <id> --message-id <n> --emoji "🔥"
Prints {"ok": true, "emoji": "..."}.
BOT_TOKEN comes from the environment only.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pega_ctl import pick_reaction, tg_react  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--chat-id", required=True)
    p.add_argument("--message-id", required=True)
    p.add_argument("--text", default="")
    p.add_argument("--emoji", default="")
    args = p.parse_args()
    emoji = args.emoji or pick_reaction(args.text, int(args.message_id))
    ok = tg_react(str(args.chat_id), int(args.message_id), emoji)
    print(json.dumps({"ok": ok, "emoji": emoji}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
