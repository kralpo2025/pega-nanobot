---
name: pega-search
description: Fresh web search for Pega — current, up-to-date results with sources. Use whenever a user asks about something new, current events, prices, news, or anything you cannot know from training. Never guess; search and cite. (Pega — the group bot.)
---

# pega-search

Pega answers fresh, correct, and cites sources — **never guesses**.

```bash
python3 tools/pega_search.py "<query>" [--n 8] [--timelimit d|w|m|y]
```

- `--timelimit d` — results from the last day (news, prices).
- `--timelimit w` / `m` / `y` — last week / month / year.
- No `--timelimit` — best match, any time.

The script returns JSON: `{"ok": true, "results": [{"title", "url", "snippet"}]}`.

## Rules

- Search **before** answering anything time-sensitive (news, prices, versions,
  "is X still…").
- If the search fails or returns nothing, say so honestly — do not fall back
  to guessing.
- Cite the source in your answer (title + link) so people can check.
- For Persian questions, search in Persian first, then English if needed —
  and say which language the results came from. **Present the results in
  the caller's language:** a Persian question gets a Persian answer, with
  foreign headlines translated — never an English list of headlines for a
  Persian caller (2026-12-06: the news voice turn answered a Persian
  question with English narration).
- One search per question is usually enough; do a second, narrower search
  only if the first results are irrelevant.
