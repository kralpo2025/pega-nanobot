---
name: pega-react
description: Varied Telegram message reactions for Pega — pick a reaction that fits the message's content and context, never one fixed reaction. Use when people talk about Pega without calling it, and whenever a reaction fits better than a reply. (Pega — the group bot.)
---

# pega-react

Reactions must **vary by message content** — never one fixed reaction, never
always ❤️ or always 👍.

## The rule

The gate already decides `react_only` and picks the reaction for talk-about-
Pega messages — call the helper and then stay silent:

```bash
python3 tools/pega_react.py --chat-id <chat_id> --message-id <message_id> [--text "<text>"]
```

## How reactions are chosen

`pega_react.py` (via `pega_ctl.pick_reaction`) maps content to an emoji:

- greeting / سلام / hi → 👋
- thanks → 🙏
- joke / funny → 😂
- question → 🤔
- celebration / good news → 🎉
- sad / bad news → 😢
- love / great / awesome → ❤️
- praise for Pega → 🔥
- agreement → 👍
- anything else → a deterministic rotation by message id, so the same
  message always gets the same reaction, but consecutive messages differ:
  👍 🔥 ❤️ 🙏 👏 😂 🤔 👀

## Also use reactions when

- A call is not really a task and a short reaction says it better than words.
- The group is having fun and a reaction keeps the flow going.

Never react to your own messages. Never react in private chat with
unauthorized users (they get the one "not authorized" message, nothing more).
