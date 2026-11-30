---
name: pega-github
description: GitHub repository review for Pega — fetch real facts about a public repo (description, stars, languages, file tree, README, recent commits) and give an honest opinion. Use when a user asks Pega to look at a GitHub repo or source and review it. (Pega — the group bot.)
---

# pega-github

```bash
python3 tools/pega_github.py owner/repo
# or
python3 tools/pega_github.py https://github.com/owner/repo
```

The script returns real facts from the GitHub API: description, stars,
forks, main language, open issues, license, file counts, top-level
directories, a sample of code files, the start of the README, and the 5
most recent commits.

## How to review (partial review, honest opinion)

1. Gather the facts with the script first — never review from memory.
2. Look at the structure: is it organised? Tests? README useful?
3. Check activity: last commit date, commit frequency, open issues.
4. Give **your own opinion**: what is good, what is weak, what you would
   change — in the language you were asked in.
5. Say clearly when the review is partial (you only looked at the tree +
   README + recent commits, not every file).

## Rules

- Public repos only, no token needed. If a `GITHUB_TOKEN` env var is set,
  the script uses it for a higher rate limit.
- If the repo does not exist or is private, say so — don't invent facts.
- Never paste the whole README; quote only the relevant lines.
