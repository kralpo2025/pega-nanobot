# Pega — Nanobot version

A **second, separate** Pega built on [Nanobot](https://github.com/HKUDS/nanobot)
(nanobot-ai 0.4.2) — the same framework as the user's existing
@KRALAegisbot. This is the test bot that races the standalone
python-telegram-bot version (in `~/workspace/pega-bot/`, deploying to
Botkeep). Same name, same spec. **Only one of the two may run live at a
time** — both share the same bot token, and two pollers get Telegram 409
conflicts.

**Build only.** Nothing here has been deployed, run live, or pushed.

## Files

```
pega-nanobot/
├── Dockerfile                 # python:3.13-slim, nanobot 0.4.2, ffmpeg, skill deps + PEGA patch
├── .dockerignore              # keeps .venv, state, keys and downloads out of the image
├── start.sh                   # entrypoint: sync-config, bootstrap-env, watcher, gateway loop
├── patches/                   # PEGA patch for nanobot 0.4.2 (see "The Nanobot patch")
│   ├── patch_nanobot_0.4.2.py # anchored patch script (fails loudly on wrong version/anchor)
│   └── nanobot_pega_commands.py # /pegamodel handler, installed into the package by the patch
├── requirements.txt           # skill deps (ddgs, edge-tts, yt-dlp, httpx, cryptography)
├── .env.example               # BOT_TOKEN (+ optional first-API bootstrap vars)
├── .gitignore                 # state files, keys, downloads, voice, .env
├── data/
│   └── config.json            # Nanobot config: NO providers, token ${BOT_TOKEN}
└── workspace/                 # Nanobot workspace (copied into ~/.nanobot/workspace)
    ├── SOUL.md                # Pega persona (creator = Kral, human-like, bilingual)
    ├── USER.md                # about Kral
    ├── AGENTS.md              # gate-first operating rules, never reveal keys
    ├── MEMORY.md              # seed long-term memory
    ├── skills/                # 9 SKILL.md instruction files
    │   ├── pega-gate/         # run the gate FIRST on every message
    │   ├── pega-admin/        # /pegamodel menu, API wizard, model add/edit/delete, on/off, admins, blacklist
    │   ├── pega-memory/       # group memory before answering
    │   ├── pega-react/        # varied reactions
    │   ├── pega-search/       # fresh web search
    │   ├── pega-media/        # Instagram / Spotify downloads
    │   ├── pega-github/       # repo review + opinion
    │   ├── pega-tts/          # voice messages (Gemini TTS → edge-tts)
    │   └── pega-rich/         # rich messages: tables, collapsibles, formatting
    └── tools/                 # Python helpers the agent calls via exec
        ├── pega_ctl.py        # the control plane: gate, state, wizard, models, memory
        ├── pega_react.py      # varied reactions via Bot API
        ├── pega_search.py     # DuckDuckGo search
        ├── pega_media.py      # yt-dlp downloads (2 GB cap)
        ├── pega_github.py     # GitHub API facts
        └── pega_tts.py        # Gemini TTS → edge-tts → OGG Opus voice notes
```

## How it works

Nanobot's Telegram channel is configured with `groupPolicy: "open"` and
`allowFrom: ["*"]`, so **every** group message reaches the agent — and the
agent decides what to do by running the deterministic gate first
(`pega-gate` skill → `tools/pega_ctl.py gate`). The gate:

- lets called-by-name messages through (`allow`),
- stays silent for uncalled messages (`silent` — Nanobot sends nothing for
  an empty agent answer),
- reacts only (varied emoji) to talk-about-Pega (`react_only`),
- refuses blacklisted / unauthorized users with the exact spec texts,
- leaves non-allowlisted groups (`leave`),
- enforces خاموش/روشن (persists in `pega_state.json`).

All state lives in `workspace/pega_state.json`; API keys are
Fernet-encrypted (key file `.pega_fernet.key`, mode 600). Model/provider
changes are staged to `pending_config.json`; `start.sh`'s watcher applies
them and restarts the gateway. The bot token is read from the `BOT_TOKEN`
environment variable **only** — it appears in no file.

**The gateway itself is patched** (`patches/patch_nanobot_0.4.2.py`,
applied at Docker image-build time, anchored to nanobot 0.4.2 — it fails
the build loudly if the version or any anchor differs). The patch:
- registers a real `/pegamodel` command, so model management — **including
  the first model** — works in PV chat with the admin's own key
  (`/pegamodel add <name> <base_url> <token> <model_id>`);
- runs the gate **in the Telegram channel, before the agent loop** — silent
  messages never reach the model, deny/leave verdicts are answered there;
- scrubs the word "nanobot" from every built-in string the bot can send
  (/start, /help, the no-model error, /status);
- forwards only `/model` and `/pegamodel` to the loop, so no other
  built-in command can ever reach a user;
- disables the channel's auto-👀 reaction (`reactEmoji: ""`), so only the
  gate's deliberate, varied reactions are sent.

## Spec coverage (item by item)

| Spec item | Covered | How |
|---|---|---|
| Name trigger Pega/پگا, either language, answer in the called language | ✅ | Gate + SOUL.md; bare name, @mention, reply-to-bot all count |
| Silent listener, learns from group chats | ✅ | Gate logs every group message (topics per day + interactions); pega-memory reads it before answering |
| Allowlist: @proxy_Arc + @kralop (test first); more groups by chatting (link / @username / numeric ID in PV) | ✅ | Gate resolves names via getChat; `allow-group-link --link …` / `unallow-group-link --link …` |
| Leave any other group automatically | ✅ (code-enforced) | Channel pre-gate runs `pega_ctl.py gate` + `leave` before the agent loop; agent still gates every turn |
| PV admin-only (main admin + designated admins by numeric ID) | ✅ | Gate enforces everywhere — /start and /help are gated in the channel too (patched) |
| No API at first, commands only | ✅ | Config ships with zero providers; first model added in-chat (see below) |
| Step-by-step API wizard (name → base URL → key → model → live test) | ✅ | `pega-admin` skill + `wizard-step`; key encrypted on arrival, key message deleted. The wizard runs through the **channel**, not the agent loop, so it works from the FIRST model — the admin taps the menu's real buttons (اضافه / لیست / ویرایش / حذف / لغو) and answers step by step; `/pegamodel add …` still works as a one-shot form |
| `/pegamodel` menu: list models (active marked), add / delete / edit | ✅ | Real registered command (patched) — works from the first model; menu comes with **real inline-keyboard buttons** (config `inlineKeyboards: true`); taps + typed answers are routed by the channel to `wizard-step`; delete confirms + active falls back; edits live-tested; cancel with لغو; single-command `add` / `edit` / `token` / `set` / `remove` / `list` kept |
| Identity: the word "nanobot" never in any bot message (PV or groups) | ✅ | Patch rewrites /start, /help, no-model text, /status; SOUL.md + AGENTS.md forbid the word in agent replies; remaining "nanobot" strings in the package are code comments, import paths, and the CLI module name — never sent to users |
| Silence in groups: no work reports, no «انجام شد», no narration | ✅ | Channel pre-gate drops silent messages before the agent loop; `sendToolHints: false`, `reactEmoji: ""`; AGENTS.md §7 + SOUL.md |
| Rich messages (tables, collapsibles, all capabilities where they fit; first line plain, not bold) | ✅ | `richMessages: true` in config + pega-rich skill |
| `/model` PV-only (add / list / set active / change token / remove) | ✅ | `model-*` commands via the menu, natural language + the real `/pegamodel` command; built-in /model only lists/switches |
| On/off خاموش/روشن, main admin only, PV only, persists | ✅ | Gate + state file; only روشن answered while off |
| Severity-based blacklist (severe insults only; main admin never blacklisted; unblock by numeric ID in PV) | ✅ (partially agent-judged) | Gate has the severe list + admin exemption; "Pega itself judges abuse" is a SOUL/AGENTS instruction to call `block` when it senses misuse |
| Creator identity = Kral | ✅ | SOUL.md + gate's creator answer |
| Voice messages, good TTS (Gemini preferred, else edge-tts) | ✅ | pega-tts skill + `pega_tts.py` (Gemini `gemini-2.5-flash-preview-tts` Aoede/Charon → edge-tts, OGG Opus) |
| Human-like personality, witty/serious, heavy comebacks to teasing | ✅ | SOUL.md persona |
| Varied reactions, never one fixed emoji | ✅ | `pick_reaction` content map + deterministic rotation; gate picks, `pega_react.py` sends |
| Instagram / Spotify download | ✅ | `pega_media.py` (yt-dlp, 2 GB cap) |
| Fresh web search, no guessing | ✅ | `pega_search.py` (DuckDuckGo, timelimit) |
| GitHub review + opinion | ✅ | `pega_github.py` facts + agent opinion |
| App opinions | ✅ | Search first, then opinion (SOUL/AGENTS) |

## The Nanobot patch (round 2, 2026-11-30)

Nanobot 0.4.2 cannot do three things the spec requires, so the build
patches the installed package at image-build time. The patch lives in
`patches/` and is applied by the Dockerfile (`COPY patches/` +
`RUN python3 /tmp/pega-patches/patch_nanobot_0.4.2.py`, after the pip
install). It is **version-pinned and anchor-checked**: it refuses to run
unless `nanobot.__version__ == "0.4.2"`, and every replacement is keyed
to an exact source anchor — a missing or duplicated anchor fails the
build loudly instead of silently half-patching. Re-running it is a
no-op (idempotent).

What it changes (18 anchored replacements + 1 new module):

| Area | Change |
|---|---|
| `command/pega_commands.py` (new) | `cmd_pegamodel` — the real `/pegamodel` command: menu, `add <name> <base_url> <token> <model_id>`, `set`, `token`, `remove`, `edit <name> <field> <value>`, `list`, `help`. PV-only, admin-only (checked via `pega_ctl.py gate`); group calls get an empty reply. Deletes the admin's message after any step that carried a token. Runs `pega_ctl.py` as a subprocess (venv python), 90 s timeout for live tests. |
| `channels/telegram/runtime.py` | Channel pre-gate: every update runs `pega_ctl.py gate` before the agent loop (silent/off dropped, deny/leave answered, `react_only` reacted). `_on_start`/`_on_help` gated + Pega's own texts. Bus regex forwards only `/model` and `/pegamodel`; the dedicated hyphenated-command regex is neutralized. `BOT_COMMANDS` advertises only start / pegamodel / model / help. `send()` keeps the agent's deliberate reactions when `reactEmoji` is empty. |
| `command/builtin.py` | Registers `/pegamodel` (exact + prefix) and its spec; help header → "Pega commands:"; "Restart nanobot" → "Restart the bot". |
| `providers/unconfigured_provider.py` | No-model text → "Pega has no model yet — the main admin can add one with /pegamodel in private chat." |
| `utils/helpers.py` | /status header → "🐾 Pega". |
| `data/config.json` | `reactEmoji: ""` (kills the channel's auto-👀 on every message; `_add_reaction` no-ops on empty). `sendToolHints` was already false. |
| `start.sh` | Exports `PEGA_WORKSPACE` + `NANOBOT_CONFIG` so the patched channel finds `pega_ctl.py` and the gateway config. |

**Why a patch at all (the investigation):** commands bypass the LLM —
`agent/loop.py` dispatches `is_priority` / `is_dispatchable_command`
before the agent turn, which is why the built-in `/model` completed
with `outcome=command` on the live gateway with zero providers. But
there is **no supported extension point** for custom commands:
`AgentLoop.__init__` hardcodes `register_core_commands` +
`install_goal` as the only assembly, the config schema has no
custom-commands section, and plugins are MCP servers only. The
Telegram channel also hard-filters slash commands (only
new/compact/stop/restart/status/dream/goal/cancel_goal/trigger/pairing/
model/skill reach the bus). So a real first-model command requires
patching the channel regex + the router registration — which is what
this patch does. The alternative (admin opens the gateway web UI once)
was rejected by the user, so it is not offered as a path.

**What the patch does NOT change:** the polling loop (one poller per
token, unchanged), the agent loop, the model/provider system, or any
skill. If nanobot is upgraded, the patch must be re-anchored to the new
version — it will refuse to apply rather than break silently.

## Honest gaps (do not claim these work)

1. **GAP-1 — FIXED (2026-11-30): the first model CAN now be added in
   chat.** The patch registers a real `/pegamodel` command, and built-in
   commands run even with no provider configured (verified live: the
   built-in `/model` completed with `outcome=command` on the Botkeep
   gateway with zero providers; and in the installed 0.4.2,
   `agent/loop.py` dispatches commands before the agent turn, while
   `providers/unconfigured_provider.py` only blocks chat turns). The
   admin adds the first model himself in PV:
   `/pegamodel add <name> <base_url> <token> <model_id>` → live test →
   staged to `pending_config.json` → start.sh's watcher applies it and
   restarts the gateway (~10 s). No env vars, no web UI, no key ever
   leaves his own chat. The env-var bootstrap (`PEGA_API_BASE` /
   `PEGA_API_KEY` / `PEGA_MODEL`) still exists as a fallback. **FIXED
   (2026-12-01, round 3):** the step-by-step wizard no longer runs
   through the agent loop at all — `/pegamodel` shows a real
   inline-keyboard menu (اضافه / لیست / ویرایش / حذف / لغو); the patched
   channel routes button taps and the wizard's typed answers straight to
   `wizard-step`, so the wizard works with NO provider configured (this
   is how the first model is added by tapping, not typing). The old
   failure — bare `/pegamodel add` answering «فرمت درست نیست» and the
   wizard never starting — is fixed at the root: partial commands now
   START the wizard instead of erroring.
2. **GAP-2 — built-in `/model` still only lists/switches presets.**
   Nanobot's `/model` cannot add a model or change a token. The build
   works around it with the real `/pegamodel` command (now registered,
   not an unknown command) plus the menu and natural-language management.
3. **GAP-3 — FIXED (2026-11-30): /start and /help are gated in the
   channel.** The patch gates `_on_start` and `_on_help` through
   `pega_ctl.py gate`: groups get nothing, unauthorized PV users get the
   single "not authorized" rich message, admins get Pega's own greeting
   and help text. Verified in the patched package: no "nanobot" in
   either string.
4. **GAP-4 — FIXED (2026-11-30): the gate is now code-enforced in the
   channel.** The patched Telegram channel runs `pega_ctl.py gate` on
   every update before the agent loop (silent/off dropped, deny/leave
   answered, `react_only` reacted to). The agent still runs the gate
   first on every turn as well — two layers, same verdicts, deduped
   logging by (chat_id, message_id).
5. **Redeploy wipes wizard-added providers and state.**
   `pega_state.json` and `.pega_fernet.key` live in the container
   filesystem. A VibeNest redeploy (or a new attempt) loses every
   wizard-added API/model and the group memory unless the files are backed
   up first. The *first* API survives via env vars (GAP-1 bootstrap).
6. **GAP-6 — FIXED (2026-11-30): silent group messages no longer cost an
   LLM call.** The channel pre-gate drops `silent` verdicts before the
   agent loop runs, so uncalled messages in allowed groups never reach
   the model. (Only `allow` verdicts start a turn.)
7. **RAM is tight on the free tier.**
   Nanobot alone is ~100 MB; with the Python helpers, ffmpeg, and the
   Telegram channel the container sits close to VibeNest's 256 MB free
   limit. If it OOMs, the fix is a bigger plan, not a code change.
8. **Voice-in is not configured.**
   Nanobot's Telegram channel can transcribe incoming voice messages, but
   only via a `transcriptionProvider` (default groq) with its own key.
   The spec does not require voice-in; it is left out deliberately.
   (Voice-out via TTS works — see pega-tts.)
9. **The LLM itself could, in theory, write the word "nanobot".**
   Code cannot censor generated text. The mitigation is instruction-level
   only: SOUL.md and AGENTS.md §8 forbid the word, and every built-in
   string the gateway can emit has been patched. If it ever slips out in
   a generated reply, that is a prompt-following failure, not a leak from
   any fixed string.
10. **The Docker image is unbuilt.**
    No Docker daemon exists on this VM, so the Dockerfile (including the
    new `RUN python3 /tmp/pega-patches/patch_nanobot_0.4.2.py` step) is
    reviewed but unbuilt. The patch itself was applied and verified
    against the same nanobot 0.4.2 in the local `.venv` (see below), but
    build the image once on a machine with Docker before the first
    deploy.

## Deploy to VibeNest (exact steps)

1. Push this folder to a **new GitHub repo** (e.g. `kralpo2025/pega-nanobot`).
   Check first: `git status` must show no `pega_state.json`,
   `.pega_fernet.key`, `pending_config.json`, `.env`, or `downloads/`/`voice/`
   files. **Never push a real token or key.**
2. VibeNest → New Project → link the repo.
3. Environment variables (project settings):
   - `BOT_TOKEN` = the Pega bot token (required).
   - `PORT` = `18790`.
   - First API (optional now — the admin can add it in PV chat with
     `/pegamodel add …` instead): `PEGA_API_BASE`, `PEGA_API_KEY`,
     `PEGA_MODEL`. Delete them after the first boot if you prefer the
     in-chat route to manage APIs from then on.
   - Optional: `GITHUB_TOKEN` for a higher GitHub rate limit.
4. Internal port: **18790**. Deploy.
5. Wait for the container to report Running. The gateway log should show
   the Telegram channel starting (polling).
6. In Telegram, message the bot in PV (main admin only) and add the first
   model with `/pegamodel add <name> <base_url> <token> <model_id>` (your
   own key — nobody else ever sees it), or use the env bootstrap from
   step 3. Then test in a **test group first** — not @proxy_Arc —
   before adding it to the main group.
7. **Rotate the Pega bot token via @BotFather afterwards** — the token was
   pasted in chat during setup and counts as exposed.
8. **Only one Pega runs live.** Stop the standalone Botkeep version
   (or this one) before starting the other — two pollers = Telegram 409.

## Verification done (build time, no live token)

Run from a scratch state in /tmp with no `BOT_TOKEN` set (except where
noted). Full smoke suite: **64 checks, 64 passed** (`/tmp/pega_smoke_test.py`
— kept outside the repo; re-run it after any change to `pega_ctl.py`).

**Model menu + new wizard (2026-11-30 edit): 101 checks, 101 passed**
(`/tmp/pega_menu_smoke_test.py` — kept outside the repo; fake local
`/chat/completions` server, temp state file, no real keys, no deploy).
- **Menu:** empty state offers add only; with models it lists them with
  the active one marked ✅; activate by number or name; gibberish
  re-shows the menu; `model-menu` never clobbers an in-progress flow
  (`already_active`); `wizard-status` tracks the active flow.
- **Add wizard order verified:** name → base URL → key (with
  `delete_key_message`) → model id → live test; invalid name/URL
  rejected in place; on success the model is saved **and set active**.
- **Failure paths:** unreachable base URL and HTTP 401 both refuse the
  save and report the real error; `retry` re-tests, a new model id
  re-tests with it, `لغو` cancels — nothing is saved on failure.
- **Delete:** pick → confirm («بله»); «نه» aborts; deleting the active
  model falls back to another model (CLI: beta → alpha) or clears the
  active preset when none is left, and the reply says so.
- **Edit:** rename (keeps active state, renames provider/preset);
  model-id / token / base-URL edits are live-tested before saving and
  the old value is kept on failure; token retry with a new value works;
  duplicate names rejected; cancel works mid-flow.
- **Secrets:** no plaintext key in the state file at any point; keys
  masked (`sk-…1111`) in `model-list`.
- **Gate preserved:** uncalled group message → silent; mere talk →
  react_only; name + request → allow; `/pegamodel` in a group is never
  `allow`; PV main admin → allow; PV stranger → deny_unauthorized.
**Round 3 — real buttons for the model menu (2026-12-01 edit): 33 checks, 33 passed**
(`tests/` in the repo — stdlib unittest, run with
`.venv/bin/python -m unittest discover -s tests -v`; temp state/key,
stubbed live test and restart, no network, no deploy).
- **Wizard with buttons (`test_pega_ctl_wizard.py`, 17 checks):** menu
  carries the real buttons (اضافه / لیست / ویرایش / حذف / لغو, plus one
  button per model); tapping «اضافه» starts the add wizard at step 1;
  full add flow name → base URL → token → model → live test → saved AND
  active, key encrypted, key message flagged for deletion; invalid
  name/URL rejected in place; live-test failure offers «تست دوباره» and
  retry succeeds; «لغو» cancels mid-wizard; delete asks then confirms
  («بله»); edit token through the field buttons; activate by tapping a
  model name.
- **Handler (`test_pega_commands.py`, 9 checks):** bare `/pegamodel add`
  and `/pegamodel اضافه` START the wizard (the old «فرمت درست نیست» is
  gone — the regression test); full wizard through the handler with the
  token message deleted; one-shot `add` still works and now also
  activates the model; non-admin denied; group command ignored.
- **Patch (`test_patch.py`, 7 checks):** all 19 anchors occur exactly
  once in pristine 0.4.2; the patch applies cleanly to round-2-migration
  copies AND to pristine copies, is idempotent on a second run, leaves
  no duplicated helpers, and the fresh and migration results converge
  to identical files; `config.json` has `inlineKeyboards: true`.
- **Bugs the tests caught and fixed:** (1) the «تست دوباره» button
  label was not in `RETRY_WORDS`, so tapping it was misread as a new
  model id — added to the set; (2) one-shot `model-add` saved the model
  but never activated it (the first model would sit unused) — it now
  sets `active_model` and stages via `_stage_model`, like the wizard.
- **Note:** the earlier smoke suites (64 + 101 + 73 checks) lived in
  `/tmp` and were wiped between sessions; the `tests/` suite above is
  the in-repo replacement for the areas round 3 touched.
**Round 4 — kralop live-test bugs (2026-12-01 edit): 16 checks, 16 passed**
(`tests/test_pega_round4.py`, 16 checks; `tests/test_patch.py` extended
for the new patch steps. Full suite: 49 checks, 49 passed.)
The user live-tested in the test group kralop and found five bugs:
- **VERDICT LEAK (fixed):** Pega posted `"[No reply sent — gate verdict: leave.]"`
  as a visible group message. Root cause: the gate resolved both
  allowlisted names over the network on EVERY call (up to 2 sequential
  `getChat` calls inside the channel's 10 s gate timeout) and never
  persisted the numeric ids, so on a slow network it timed out and the
  channel fell through to the agent loop, which "answered" with a
  bracketed status note — and nothing in the send path filtered
  internal text. Fixes: (1) `pega_ctl.py` `cmd_gate` fast-paths on
  persisted numeric ids (`allowed_groups` + `group_name_ids`) with NO
  network call; an unknown chat pays ONE `getChat` per name and a
  successful resolution is persisted as a numeric id in
  `allowed_groups`. (2) The patch's pre-gate now FAILS CLOSED for
  groups: if the gate subprocess fails, the message is dropped silently
  and logged — PV still falls through. Gate timeout 10 s → 25 s.
  (3) New `_pega_sanitize_outbound` in `send()`: any outbound text
  starting with `[No reply sent` / containing `gate verdict` is
  dropped (never posted); raw provider errors are replaced with the
  Persian «⚠️ سرور مدل الان جواب نداد — یه خطای موقتی پیش اومد. یه
  لحظه دیگه دوباره امتحان کن.» (raw error logged server-side only).
  (4) The three providers' `_handle_error` no longer stringify the
  whole error body (`openai_compat_provider.py`, `anthropic_provider.py`,
  `azure_openai_provider.py` now extract only the human `message`).
- **REPLY BEHAVIOUR (fixed):** `data/config.json`
  `"replyToMessage": false` → `true` — answers are now real Telegram
  replies (the channel only attaches `reply_parameters` when this is
  true). A reply to one of Pega's own messages now returns `allow`
  outright in the gate, bypassing the name-trigger and request-marker
  checks (blacklist still wins over it).
- **RICH MESSAGES (verified, no fix needed):** `richMessages: true`;
  the channel tries Bot API `sendRichMessage` first for all
  non-blockquote content, identical in groups and PV, with
  `reply_parameters` support; fallback is plain HTML.
- **REACTIONS (verified, no fix needed):** the reaction path
  (`setMessageReaction`, content-based `pick_reaction`, deterministic
  rotation over the pool) is sound; it was dead only because the
  pre-gate failed. Fixing the pre-gate restores it.
- **Patch idempotency fix:** the round-4 steps consume earlier steps'
  replacements (fail-closed rewrites the pre-gate block; the timeout
  step rewrites the helpers block), so a second patch run failed with
  "anchor not found". `_apply` now takes `also_applied` — later
  revisions' replacement texts that already contain a step's change —
  and the pre-gate/helpers steps pass theirs. The patch is idempotent
  again on both the migration and pristine paths.
- **Tests (`test_pega_round4.py`):** kralop cold-resolves via stubbed
  `tg_call` and persists numeric ids, then allows on a second call with
  no token and no network; unknown group → `leave` with no internal
  text in the payload; reply-to-bot with no name/marker → `allow`;
  blacklisted reply-to-bot → `deny_blacklisted`; the exact two
  screenshot messages behave (`پگا ساعت تو ایران چنده؟` → allow,
  `پگا چخبرا` → `react_only`); reactions vary by content; the
  sanitizer (AST-extracted from the exact text the patch deploys)
  drops verdict text, replaces raw dict errors with the Persian
  message, passes normal text unchanged; config has
  `replyToMessage` / `richMessages` / `inlineKeyboards` all true.
**Round 2 — self-service first model, channel pre-gate, identity scrub,
allowlist by chatting, silence (2026-11-30 edit): 73 checks, 73 passed**
(`/tmp/pega_round2_smoke_test.py` — kept outside the repo; fake local
`/chat/completions` server, temp state/config, no real keys, no deploy).
- **Patch:** re-run is a clean no-op (all "already applied"); `_apply`
  fails loudly on a missing anchor and on a duplicated anchor;
  `cmd_pegamodel` imports from the patched package; py_compile clean on
  all patched files.
- **Router + channel:** `/pegamodel` dispatchable (exact + args) and in
  the router specs; `/model` still dispatchable; the channel forwards
  ONLY `/pegamodel` and `/model` (11 other built-ins verified dropped);
  dedicated hyphenated regex matches nothing; `BOT_COMMANDS` is
  start/pegamodel/model/help only; help header "Pega commands:";
  status first line "🐾 Pega"; no-model text is Pega's and names
  `/pegamodel`.
- **Identity scrub:** every bot-reply fixture (no-model text, help,
  status, deny_unauthorized, deny_blacklisted, model menu, /pegamodel
  usage) contains no "nanobot"; the patched runtime.py has no
  user-facing "nanobot" string left (only comments/imports/module
  paths).
- **model-edit CLI:** rename (no test, keeps active); token / model_id /
  base_url live-tested, old value kept on failure (401 and closed-port
  both verified); unknown field rejected; unknown model rejected.
- **First-model chain:** fresh empty state → `model-add` stages
  `pending_config.json` with the provider → `model-set` stages the
  active preset → `apply-pending` writes provider + preset + active
  into config.json and removes the pending file → `sync-config`
  idempotent; `model-list` shows it active.
- **Allowlist by chatting:** t.me link, @username, and numeric ID all
  add; invalid refs rejected; allowed group + name call → allow,
  uncalled → silent, non-allowed → leave; remove by link/ID restores
  `leave`.
- **Gate dedup:** same (chat_id, message_id) twice → 1 memory entry;
  a different message_id → 2 entries.
- **`/pegamodel` handler (fake CommandContext):** menu, add (wrong arg
  count → format error; full form → saved), list, set, token, edit
  (model_id ok; bad field → format error), remove, help, unknown verb
  → usage; non-admin → "not authorized" reply; group call → empty
  reply (nothing sent).
- **Silence:** config loads via Nanobot's real loader with
  `reactEmoji: ""` and `sendToolHints: false`; silent gate verdict
  carries no reply text; channel `send()` still guards empty content.
- **Round-1 regression re-run after round 2: 101 passed, 0 failed**
  (`/tmp/pega_menu_smoke_test.py`).
- Note: direct `model-add` does not change the active preset (the
  wizard does); use `model-set` after a direct add.

- `py_compile` clean on all 6 Python files; **pyflakes clean** (no unused
  imports, no dead code).
- **Gate (31 checks):** uncalled group message → silent; talk-about-Pega →
  react_only with a varied reaction; FA/EN name trigger + question/task →
  allow (mid-sentence trigger too); mild insult (لعنتی) → allow, NOT
  blacklisted; severe insult → deny_blacklisted with the exact spec text,
  stays denied, unblock restores; main admin swearing → allow (never
  blacklisted); non-allowlisted group → leave; PV main admin → allow; PV
  stranger → deny_unauthorized once (exact spec rich text), then silent;
  off → group calls denied, only main admin's روشن in PV gets through,
  non-admin روشن denied; on restores.
- **Fernet:** encrypt/decrypt roundtrip; `mask_key` hides the middle;
  wizard key stored encrypted (plaintext absent from the state file);
  `pick_reaction` varies by message id (greetings always 👋 by design).
- **Wizard validation:** step 1 rejects a non-URL, accepts a base URL;
  step 2 sets the `delete_key_message` flag; step 3 advances to the live
  test step.
- **Model failure path:** `model-add` against an unreachable base URL is
  refused cleanly and nothing is saved; `model-list` stays empty.
- **`sync-config` / `bootstrap-env`** are clean no-ops with no env vars
  and no models; no `pending_config.json` is created.
- **Config (Nanobot's real loader):** `data/config.json` loads;
  `groupPolicy` open, `allowFrom` `["*"]`, `richMessages` true, gateway
  port 18790, bot name Pega; `resolve_config_env_vars` turns
  `${BOT_TOKEN}` into the env value; a missing `BOT_TOKEN` raises
  `ConfigLoadError` (startup guard); all provider slots empty; no model
  presets — the intended first-boot state.
- **All 9 SKILL.md files** parse with Nanobot's real
  `parse_skill_metadata` (name + description present).
- **Search, live:** `pega_search.py "Tehran weather"` returned real
  results end-to-end from this VM (ddgs `lite` backend). Fallback chain
  is ddgs (lite → html → auto) → DuckDuckGo HTML scrape → Bing HTML
  scrape; the Bing scrape was verified live separately (10 results).
  Note: DuckDuckGo serves a "confirm you're human" challenge page to
  this VM's datacenter IP, so the DDG HTML scrape returns nothing here —
  the Bing fallback exists for exactly that case.
- **GitHub, live:** `pega_github.py HKUDS/nanobot` returned real API
  data (50,443 stars, MIT, 2,843 files, README + recent commits).
- **TTS transport:** the Gemini endpoint answers from this VM (a fake
  key gets a clean HTTP 400 "API key not valid"), so the Gemini path in
  `pega_tts.py` is transport-verified; only real audio bytes await a
  real key. ffmpeg WAV → OGG Opus conversion verified with a generated
  test tone (valid OGG output). edge-tts itself could NOT be tested
  from this VM — the egress proxy refuses CONNECT to
  `speech.platform.bing.com` (see "Still untested").
- **Media:** `pega_media.py` invokes yt-dlp correctly and returns
  structured `{"ok": false, …}` errors instead of crashing; a missing
  yt-dlp binary is reported cleanly. A live download could NOT be
  completed from this VM — the egress proxy MITMs youtube.com and
  soundhelix.com with a self-signed cert, so yt-dlp refuses the TLS
  connection (see "Still untested"). `--no-check-certificates` was
  deliberately NOT added.
- **Telegram helpers:** `tg_react` / `tg_leave` / `tg_delete_message`
  return `False` gracefully with no token instead of crashing.
- **`nanobot gateway --help`** confirms the flags `start.sh` uses
  (`--config`, `--workspace`, `--port`).
- **Secrets grep:** no bot id, no `sk-` key, no `BOT_TOKEN` value in any
  file. `grep -r "BOT_TOKEN" --include="*.py" --include="*.json" --include="*.md" .`
  returns only `${BOT_TOKEN}` references and documentation.
- **`sh -n start.sh` passes.** No state/key/pycache files are left in
  the workspace after the test run.

## Still untested (needs the live deploy)

- Real Telegram polling (needs the token + a live container).
- The in-chat wizard end-to-end against a real provider.
- Gateway restart after a model change (watcher + pkill path).
- Voice note delivery (Gemini TTS + `send_voice`) in a real chat, and
  edge-tts as the fallback — edge-tts is untestable from this VM
  (egress proxy refuses `speech.platform.bing.com`).
- Reaction delivery via `setMessageReaction` in a real group.
- A real yt-dlp download (Instagram / Spotify / YouTube) — blocked
  from this VM by the egress proxy's TLS interception; expected to
  work on VibeNest's network.
- VibeNest RAM behaviour under load (256 MB free tier).
- The Docker image build itself — no Docker daemon exists on this VM,
  so the Dockerfile is reviewed but unbuilt. Build it once on a
  machine with Docker (`docker build -t pega-nanobot .`) before the
  first VibeNest deploy if you want that check done.
