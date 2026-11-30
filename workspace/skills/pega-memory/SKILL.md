---
name: pega-memory
description: Group memory for Pega — read what a group has been talking about before answering, so answers are grounded in the group's own conversations. Use in groups before replying, and to answer "what were we talking about" questions. (Pega — the group bot.)
---

# pega-memory

Pega learns like a human: it reads every message in allowed groups from the
moment it is added and remembers the topics.

## How memory works

- The gate (`pega-gate`) logs every group message into
  `workspace/pega_state.json` automatically — you do not log anything.
- Messages that mention Pega («Pega»/«پگا», @mention, reply to bot) are kept
  as **interactions**; other messages are summarised as topics per day.

## Before you answer in a group

Read the recent memory first:

```bash
python3 tools/pega_ctl.py memory --chat-id <chat_id> --n 20
```

The output gives you: recent topics per day (counts + up to 5 keywords each)
and the last interactions (who called Pega and what they asked). Use it to
ground your answer — refer back to what the group actually discussed, call
people by name where you know them, and never guess facts about the group.

## Rules

- Memory is local to the container (`pega_state.json`) and never leaves it.
- Never print a raw log dump to a user. Summarise topics, don't expose other
  users' messages verbatim unless the answer needs a direct quote.
- If memory is empty for a group, say you have just arrived and are still
  learning — don't invent history.
