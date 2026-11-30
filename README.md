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
├── Dockerfile                 # python:3.13-slim, nanobot 0.4.2, ffmpeg, skill deps
├── .dockerignore              # keeps .venv, state, keys and downloads out of the image
├── start.sh                   # entrypoint: sync-config, bootstrap-env, watcher, gateway loop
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
    │   ├── pega-admin/        # API wizard, /model-style models, on/off, admins, blacklist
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

## Spec coverage (item by item)

| Spec item | Covered | How |
|---|---|---|
| Name trigger Pega/پگا, either language, answer in the called language | ✅ | Gate + SOUL.md; bare name, @mention, reply-to-bot all count |
| Silent listener, learns from group chats | ✅ | Gate logs every group message (topics per day + interactions); pega-memory reads it before answering |
| Allowlist: @proxy_Arc first; 2nd group later by numeric ID in PV | ✅ | Gate resolves @proxy_Arc via getChat; `allow-group --chat-id <n>` |
| Leave any other group automatically | ✅ | Gate returns `leave`; agent runs `pega_ctl.py leave` |
| PV admin-only (main admin + designated admins by numeric ID) | ✅ (gap 3) | Gate enforces; built-in /start & /help are the exception |
| No API at first, commands only | ✅ | Config ships with zero providers; UnconfiguredProvider |
| Step-by-step API wizard (base URL → key → model → live test) | ✅ (gap 1) | `pega-admin` skill + `wizard-step`; key encrypted on arrival, key message deleted |
| Rich messages (tables, collapsibles, all capabilities where they fit; first line plain, not bold) | ✅ | `richMessages: true` in config + pega-rich skill |
| `/model` PV-only (add / list / set active / change token / remove) | ✅ (gap 2) | `model-*` commands via natural language + `/pegamodel`; built-in /model only lists/switches |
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

## Honest gaps (do not claim these work)

1. **GAP-1 — the first API cannot be added through the in-chat wizard.**
   With no provider configured Nanobot's gateway returns a fixed
   "Nanobot needs a model before it can chat" text for every turn — no tool
   calls, no wizard. The first API must be added **once** via VibeNest env
   vars (`PEGA_API_BASE` / `PEGA_API_KEY` / `PEGA_MODEL`) + redeploy;
   `start.sh`'s `bootstrap-env` turns them into a provider + preset. After
   that, all further API/model management works in PV chat.
2. **GAP-2 — built-in `/model` collides with the spec's `/model`.**
   Nanobot's `/model` lists presets and switches between them; it cannot
   add a model or change a token, and it hijacks the literal
   `/model add …` form. The build works around it with natural-language
   model management and the `/pegamodel …` form.
3. **GAP-3 — built-in /start and /help answer anyone.**
   Nanobot's hardcoded handlers reply with its own text before the agent
   layer sees the message, so an unauthorized user in PV gets a Nanobot
   reply to `/start`/`/help` instead of Pega's single "not authorized"
   rich message. Every other message is gated correctly.
4. **Gate enforcement is agent-instruction, not code.**
   The gate is a deterministic script, but *calling* it depends on the
   agent following `AGENTS.md`/`pega-gate` on every turn. A model that
   skips the gate would answer when it should stay silent. The standalone
   version enforces the same rules in code; this one cannot, by Nanobot's
   architecture.
5. **Redeploy wipes wizard-added providers and state.**
   `pega_state.json` and `.pega_fernet.key` live in the container
   filesystem. A VibeNest redeploy (or a new attempt) loses every
   wizard-added API/model and the group memory unless the files are backed
   up first. The *first* API survives via env vars (GAP-1 bootstrap).
6. **One LLM call per group message.**
   With `groupPolicy: "open"` every message in an allowed group reaches
   the agent (and costs one model call) even when the verdict is silence.
   In a busy group this burns API quota. There is no Nanobot mode that
   filters by name before the agent runs.
7. **RAM is tight on the free tier.**
   Nanobot alone is ~100 MB; with the Python helpers, ffmpeg, and the
   Telegram channel the container sits close to VibeNest's 256 MB free
   limit. If it OOMs, the fix is a bigger plan, not a code change.
8. **Voice-in is not configured.**
   Nanobot's Telegram channel can transcribe incoming voice messages, but
   only via a `transcriptionProvider` (default groq) with its own key.
   The spec does not require voice-in; it is left out deliberately.
   (Voice-out via TTS works — see pega-tts.)

## Deploy to VibeNest (exact steps)

1. Push this folder to a **new GitHub repo** (e.g. `kralpo2025/pega-nanobot`).
   Check first: `git status` must show no `pega_state.json`,
   `.pega_fernet.key`, `pending_config.json`, `.env`, or `downloads/`/`voice/`
   files. **Never push a real token or key.**
2. VibeNest → New Project → link the repo.
3. Environment variables (project settings):
   - `BOT_TOKEN` = the Pega bot token (required).
   - `PORT` = `18790`.
   - For the first API only (GAP-1): `PEGA_API_BASE`, `PEGA_API_KEY`,
     `PEGA_MODEL` — delete them after the first boot if you prefer the
     wizard to manage APIs from then on.
   - Optional: `GITHUB_TOKEN` for a higher GitHub rate limit.
4. Internal port: **18790**. Deploy.
5. Wait for the container to report Running. The gateway log should show
   the Telegram channel starting (polling).
6. In Telegram, message the bot in PV (main admin only) and run the API
   wizard (or `/pegamodel` / natural language) to add the AI API if the
   env bootstrap was not used. Then test in a **test group first** —
   not @proxy_Arc — before adding it to the main group.
7. **Rotate the Pega bot token via @BotFather afterwards** — the token was
   pasted in chat during setup and counts as exposed.
8. **Only one Pega runs live.** Stop the standalone Botkeep version
   (or this one) before starting the other — two pollers = Telegram 409.

## Verification done (build time, no live token)

Run from a scratch state in /tmp with no `BOT_TOKEN` set (except where
noted). Full smoke suite: **64 checks, 64 passed** (`/tmp/pega_smoke_test.py`
— kept outside the repo; re-run it after any change to `pega_ctl.py`).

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
