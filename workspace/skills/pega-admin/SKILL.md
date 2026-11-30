---
name: pega-admin
description: Admin control for Pega in private chat — add/remove admins, allow/unallow groups, on/off switch, blacklist/unblock, status, and the step-by-step API wizard plus /model-style model management (add, list, set active, change token, remove). Use whenever the main admin or a designated admin talks to Pega in private chat about control, models, or APIs. (Pega — the group bot.)
---

# pega-admin

Private chat is the admin control channel. The main admin manages everything
by **talking** — no buttons. All operations go through `tools/pega_ctl.py`;
never improvise and never write config or state files by hand.

## Who may do what

- Main admin (Kral, ID 7419222963) only: on/off switch, unblocking, adding or
  removing admins.
- Main admin + designated admins: API wizard, model management, allowing
  groups, Gemini key.

## The API wizard (4 steps — like the selfbot's `.add` wizard)

Drive it with `wizard-step`. Each admin message is one step:

```bash
python3 tools/pega_ctl.py wizard-step --user-id <admin_id> --text "<their message>"
```

1. Base URL (e.g. `https://api.example.com/v1`)
2. API key — encrypted on arrival. **After this step, delete the admin's
   message containing the key:**
   ```bash
   python3 tools/pega_ctl.py delete-message --chat-id <admin_id> --message-id <n>
   ```
3. Model name (e.g. `mercury-3`)
4. Live test request — the command runs it and reports the real result.

The command's JSON tells you the next prompt to send. The wizard can be
cancelled with `لغو` / `cancel`.

## Model management (`/model`-style, PV-only, professional)

Nanobot's built-in `/model` only lists/switches pre-configured presets — it
cannot add a model or change a token, and it hijacks the literal `/model add …`
form. So model management here is natural language **plus** the `/pegamodel`
form (an unknown command, so it reaches the agent as a normal turn):

```bash
python3 tools/pega_ctl.py model-add --name <name> --base-url <url> \
  --api-key <key> --model-id <id>            # live-tested before saving
python3 tools/pega_ctl.py model-list
python3 tools/pega_ctl.py model-set --name <name>     # set active
python3 tools/pega_ctl.py model-token --name <name> --api-key <new key>
python3 tools/pega_ctl.py model-remove --name <name>
```

Keys are masked in every output. After a change the gateway restarts
automatically in ~10 s — tell the admin to wait a moment.

## Other admin commands

```bash
python3 tools/pega_ctl.py status                                  # no secrets in output
python3 tools/pega_ctl.py off / on                                # main admin only, PV only
python3 tools/pega_ctl.py add-admin --user-id <n>                 # main admin only
python3 tools/pega_ctl.py remove-admin --user-id <n>
python3 tools/pega_ctl.py allow-group --chat-id <n>
python3 tools/pega_ctl.py unallow-group --chat-id <n>
python3 tools/pega_ctl.py block --user-id <n>
python3 tools/pega_ctl.py unblock --user-id <n>                  # main admin only
python3 tools/pega_ctl.py gemini-key-set --api-key <key>          # live-checked
```

Natural-language admin requests map onto these commands: «اینو آزادش کن»
+ a numeric ID → `unblock`; «این admin هست» + ID → `add-admin`; «این گروه
رو مجاز کن» + ID → `allow-group`; خاموش/روشن → `off`/`on`.

**Group rule:** `/model`, `/pegamodel`, خاموش/روشن and all admin commands
are ignored completely in groups — no reply at all.
