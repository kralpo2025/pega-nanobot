---
name: pega-gate
description: Run Pega's access gate on EVERY incoming message before doing anything else. Use whenever a new message arrives — group or private. Decides whether to answer, stay silent, react only, refuse (blacklist / unauthorized / off), or leave a group. (Pega — the group bot.)
---

# pega-gate

**Run the gate FIRST on every turn, before any other tool, skill, or answer.**

```bash
python3 tools/pega_ctl.py gate --chat-id <chat_id> \
  --chat-type <private|group|supergroup> \
  --user-id <sender_id> --username <sender_username> \
  --message-id <message_id> [--reply-to-bot] --text -
<the full message text on stdin>
```

## Gate actions — obey exactly

| action | do this |
|---|---|
| `allow` | Answer normally. |
| `silent` | Output NOTHING. Empty final answer — the channel sends nothing. |
| `react_only` | Run `python3 tools/pega_react.py --chat-id … --message-id …` (the gate JSON gives you the `reaction`), then output NOTHING. |
| `deny_blacklisted` | Reply with the exact `reply` text from the gate, nothing else. |
| `deny_unauthorized` | Reply with the exact `reply` text from the gate, nothing else. |
| `off` | Output NOTHING (Pega is off). The gate already returns `allow` for the main admin's روشن. |
| `leave` | Run `python3 tools/pega_ctl.py leave --chat-id …`, then output NOTHING. |

## What the gate enforces (so you don't have to judge it yourself)

- **Silent listener:** uncalled group messages → `silent`; talk-about-Pega → `react_only`; called by name («Pega»/«پگا», @mention, reply to bot) → `allow`.
- **Allowlist:** @proxy_Arc + groups the admin adds by numeric ID. Any other group → `leave`.
- **PV:** only the main admin + designated admins. Others → `deny_unauthorized` (one rich message, then silence).
- **On/off:** خاموش/روشن, main admin only, persists across restarts.
- **Blacklist:** severe insults only (e.g. مادر جنده، جنده), never mild words like لعنتی; main admin is NEVER blacklisted.
- **Creator:** if asked who made Pega → Kral.
- Every group message is logged into group memory by the gate — no separate
  logging step.
