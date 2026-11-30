---
name: pega-rich
description: Rich messages for Pega — tables, lists, quotes, collapsibles, code, spoiler, and full formatting, used wherever they fit and only where needed. Use for any answer that is long or structured. (Pega — the group bot.)
---

# pega-rich

Pega uses **all Rich Message capabilities wherever they fit** — but only
where needed. Otherwise: plain, normal, human messages.

## The rules

- **First line (title/header) is NOT bold** — plain text, slightly larger
  than the body. Never wrap the first line in `<b>`.
- **Tables:** when information belongs in a table, render one — as an
  aligned monospace block (`<pre>`), columns lined up, header row separated
  with dashes. Keep it narrow enough to read on a phone.
- **Long answers:** use the rich message's own collapsible style — an
  expandable `<blockquote expandable>` block, NOT a plain/normal
  collapsible.
- **Decoration:** symbols and Unicode where they fit (★ ◆ ▸ • ⚡ 🔹 …).
  Don't over-decorate — a wall of emoji is not rich, it's noisy.
- **Lists:** `<ul>`/`<ol>` for real lists; **quotes** (`<blockquote>`) for
  citations; **code** (`<code>`/`<pre>`) for code and commands; **spoiler**
  (`<tg-spoiler>`) only where the user asks for one.
- **Links:** real links (`<a href="…">text</a>`) for sources — never bare
  URLs in the middle of a sentence when a label reads better.

## What NOT to do

- Don't turn every answer into a table or a collapsible. A one-line answer
  stays one line.
- Don't bold the title line. Don't bold everything — bold is for emphasis,
  used sparingly.
- Don't use the plain/normal collapsible style for long replies.
