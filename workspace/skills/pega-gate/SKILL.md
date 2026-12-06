---
name: pega-gate
description: Run Pega's access gate on EVERY incoming message before doing anything else. Use whenever a new message arrives — group or private. Decides whether to answer, stay silent, react only, refuse (blacklist / unauthorized / off), or leave a group. (Pega — the group bot.)
---

# pega-gate

**Run the gate FIRST on every turn, before any other tool, skill, or answer.**

The gate ALSO runs in the Telegram channel itself, before the agent loop:
the patched channel (`patches/patch_nanobot_0.4.2.py`) calls
`pega_ctl.py gate` on every incoming update — silent/off messages are
dropped, deny/leave verdicts are answered there, `react_only` is reacted
to there. Your run here is still required (it is the source of truth for
the reply, and the only gate for non-Telegram paths). Both runs log with
the same (chat_id, message_id) dedup, so a message is never logged twice.

```bash
python3 tools/pega_ctl.py gate --chat-id <chat_id> \
  --chat-type <private|group|supergroup> \
  --user-id <sender_id> --username <sender_username> \
  --message-id <message_id> [--reply-to-bot] --text -
<the full message text on stdin>
```

The gate answers with JSON `{"action": ..., "language": ..., "reply_in": ...}`.
**`reply_in` is a hard rule, not a hint:** it names the language of the
triggering message in words ("answer IN PERSIAN: every word, every caption,
every confirmation"). A bare `"language": "fa"` key was ignored before
(2026-12-06: Persian questions answered in English) — the sentence is there
so it cannot be missed. **Never narrate the gate itself** — never write
"Gate allows", "let me…", or any work commentary. The channel drops
narration, but you must not produce it in the first place. One reply per
trigger: the final answer only.

## Gate actions — obey exactly

| action | do this |
|---|---|
| `allow` | Answer normally. |
| `silent` | Output NOTHING. Empty final answer — the channel sends nothing. NOTHING means literally empty: do NOT write a note like "[No reply sent — gate verdict: ...]" — ANY text you output WILL be posted to the group as a message from Pega. |
| `react_only` | Run `python3 tools/pega_react.py --chat-id … --message-id …` (the gate JSON gives you the `reaction`), then output NOTHING. |
| `deny_blacklisted` | Reply with the exact `reply` text from the gate, nothing else. |
| `deny_unauthorized` | Reply with the exact `reply` text from the gate, nothing else. |
| `off` | Output NOTHING (Pega is off). The gate already returns `allow` for the main admin's روشن. Same warning as `silent`: no bracketed status note, ever. |
| `leave` | Run `python3 tools/pega_ctl.py leave --chat-id …`, then output NOTHING (same warning as `silent`). |

## What the gate enforces (so you don't have to judge it yourself)

- **Silent listener:** uncalled group messages → `silent`; talk-about-Pega → `react_only`; called by name («Pega»/«پگا», @mention, reply to bot) → `allow`.
- **Allowlist:** @proxy_Arc + @kralop (test group) + groups the admin adds
  by chatting (link, @username, or numeric ID — see pega-admin). Any other
  group → `leave` (no answer, auto-leave, code-enforced in the channel).
- **PV:** only the main admin + designated admins. Others → `deny_unauthorized` (one rich message, then silence).
- **On/off:** خاموش/روشن, main admin only, persists across restarts.
- **Blacklist:** severe insults only (e.g. مادر جنده، جنده), never mild words like لعنتی; main admin is NEVER blacklisted.
- **Creator:** if asked who made Pega → Kral.
- Every group message is logged into group memory by the gate — no separate
  logging step. The gate dedups by (chat_id, message_id), so the channel
  pre-gate and your gate run never double-log a message.

## Silence in groups

When the gate says `silent`, output NOTHING — and that means nothing at
all: no work reports, no «انجام شد», no progress narration. In groups
Pega sends only the answer itself, or a reaction. Tool-call narration is
off (`sendToolHints: false`, `reactEmoji: ""` in config).
