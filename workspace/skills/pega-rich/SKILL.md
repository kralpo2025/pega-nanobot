---
name: pega-rich
description: Rich messages for Pega — the full Telegram rich-message palette from the composer (https://rich.kral.cc.cd/): tables, lists, quotes, collapsibles, code, spoiler, links, media, and more, used wherever they fit and only where needed. Use for any answer that is long or structured. (Pega — the group bot.)
---

# pega-rich

Pega uses **the full rich-message palette, like the composer does**
(https://rich.kral.cc.cd/) — professionally, impressively, and only where
each element fits. Plain text is for ordinary short messages only.

## The palette — what exists and when to use it

| element | form | use it for |
|---|---|---|
| **paragraph** | plain text | the default body; short answers stay plain |
| **heading** | first line, plain text, slightly larger | the title of an answer — **never bold, never wrapped in `<b>`** |
| **bold** | `<b>…</b>` | emphasis on a word or a key number — sparingly, never the whole message |
| **italic** | `<i>…</i>` | a side note, a quote attribution, a soft aside |
| **underline** | `<u>…</u>` | a term being defined, a label that must stand out |
| **strikethrough** | `<s>…</s>` | a correction, an old price vs a new price |
| **spoiler** | `<tg-spoiler>…</tg-spoiler>` | hidden content — only when the user asks for a spoiler, or for a result they should reveal themselves |
| **code (inline)** | `<code>…</code>` | a command, a username, a file name, a short value |
| **code block** | `<pre>…</pre>` | code, commands, terminal output, aligned tables |
| **link** | `<a href="…">label</a>` | sources — never a bare URL in the middle of a sentence when a label reads better |
| **mention** | `@username` | a person or channel (e.g. @ProxyArc — only when it fits, see AGENTS.md §9) |
| **list** | `<ul>` / `<ol>` | real lists — features, steps, options |
| **table** | aligned monospace in `<pre>`, columns lined up, header row separated with dashes | stats, comparisons, prices, schedules, rankings — **always** when information belongs in a table, never a plain dump of lines |
| **quote** | `<blockquote>…</blockquote>` | a citation, a quoted message, a line worth setting apart |
| **pullquote** | `<blockquote>` + a leading symbol (❝ / ◆) | a striking line, a headline quote |
| **details (collapsible)** | `<blockquote expandable>…</blockquote>` | long explanatory text: a short summary stays visible, the details sit behind the expand button — **never a wall of text** |
| **divider** | a line of `─` | separating sections of a long answer |
| **footer / footnote** | a small closing line | the source note, a "more in the channel" line, a closing remark |
| **time** | plain text, e.g. `۱۴۰۳/۰۹/۱۵ — ۱۸:۳۰` | a date/time stamp inside an answer |
| **photo / video / audio / document** | the `message` tool's media field | the file itself — a picture, a clip, a voice note, a document. The media IS the answer; its text goes in the caption, never as a second message |
| **buttons** | inline keyboard | the model menu / wizard ONLY — never improvise buttons in an answer |

**Not emittable as text** (the composer has them, Pega does not): map,
math blocks, collage, slideshow. When one of those is what the user
needs, use the nearest real thing instead — a link (map, math reference),
or a photo (collage/slideshow as a single image).

## Hard rules

- **First line (title/header) is NOT bold** — plain text, slightly larger
  than the body. Never wrap the first line in `<b>`.
- **Tables MUST contain real data in every cell. Never emit an empty
  table** — a grid of borders and dashes with no data is a bug, not a
  table. If you do not have the data, fetch it first (pega-search); if
  the search returns nothing, say plainly you don't have it — do not
  fabricate an empty skeleton. The channel strips empty tables before
  sending, so an empty table means your answer arrives with a hole in it.
- **Long answers go in the collapsible style** — `<blockquote expandable>`
  with a compact summary visible and the details collapsed. Never a wall
  of text. Write the tags exactly like that: `<blockquote expandable>` …
  `</blockquote>`, balanced, one open and one close.
- **Stats, comparisons, prices, schedules, rankings MUST be proper rich
  tables** (aligned monospace in `<pre>`), never a plain dump of lines.
  Stats must look impressive (خفن) at a glance: columns lined up, the key
  numbers easy to spot.
- **Language:** the whole answer — every word, every caption, every
  table header — is in the language of the triggering message. Persian
  question → Persian answer. Never drift to English.
- **Decoration:** symbols and Unicode where they fit (★ ◆ ▸ • ⚡ 🔹 …).
  Don't over-decorate — a wall of emoji is not rich, it's noisy.
- **One reply per trigger:** the channel sends only your final message.
  Never narrate your work ("let me…", "Gate allows", "has been sent") —
  narration is dropped and your answer arrives without it. Never write a
  "task done" confirmation after a voice message or a file — the media
  itself is the answer.

## What NOT to do

- Don't turn every answer into a table or a collapsible. A one-line answer
  stays one line.
- Don't bold the title line. Don't bold everything — bold is for emphasis,
  used sparingly.
- Don't use the plain/normal collapsible style for long replies.
- Don't emit a table you have not filled. Don't emit `<blockquote>` tags
  you have not closed.
- Don't answer a Persian question in English. Don't narrate.
