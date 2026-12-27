# Local dev on a Mac

Run the agents from a terminal (the CLI, no Discord), or run the Discord bot on the Mac. Data lives outside the repo in `~/.local/share/employee-dev` (mode 0700; override with `EMP_DEV_DIR`).

## Contents
- [Prerequisites](#prerequisites)
- [Run](#run)
- [Commands](#commands)
- [Reset](#reset)
- [Cost](#cost)
- [Run the Discord bot on the Mac](#run-the-discord-bot-on-the-mac)
  - [Env names](#env-names)
  - [Slash commands and System log bot](#slash-commands-and-system-log-bot)
  - [Logs](#logs)
  - [Troubleshooting](#troubleshooting)
- [Company tools (MCP) on the Mac](#company-tools-mcp-on-the-mac)
  - [Run with MCP](#run-with-mcp)
  - [Proxy](#proxy)
  - [Fake server and tests](#fake-server-and-tests)
  - [Web search (SearXNG)](#web-search-searxng)
- [Self-built artifacts on the Mac](#self-built-artifacts-on-the-mac)
  - [Run a build](#run-a-build)
  - [Tests](#tests)

## Prerequisites
- `.venv` in the repo root with the project installed (`python3 -m venv .venv && .venv/bin/pip install -e .`).
- Voice (Discord bot on the Mac): `brew install opus` (libopus; no ffmpeg needed).
- Real mode only: `.env.local` in the repo root with `ANTHROPIC_API_KEY`, `GOOGLE_API_TOKEN` and the model/channel vars from `.env.example`. It is the single local env file for both scripts and may also hold the Discord tokens; `dev-local.sh` unsets every `DISCORD_BOT_TOKEN*` and `DISCORD_APP_ID_*` before starting the CLI. It must not set `EMP_CLI_DEV`. Empty lines (`NAME=`) from the template are fine.
- `ANTHROPIC_API_KEY` must be a workspace-scoped key (`sk-ant-api03-...`). See [setup.md §2](setup.md#2-secrets-environment-only).

## Run
- `scripts/dev-local.sh --fake` - fake providers, no keys, no cost. Replies start with `[fake]`.
- `scripts/dev-local.sh` - real providers (keys from `.env.local`, never printed).
- Extra args pass through, e.g. `scripts/dev-local.sh --fake --script my.txt`.

The script migrates the DB, seeds `knowledge/` from the repo on first run, then starts `python -m core.cli --as admin`.

## Commands
| Command | What it does |
|---|---|
| plain text | chat with the current agent |
| `/agent <id\|name>` | switch persona |
| `/as admin\|user` | switch identity (only admin can approve) |
| `/delegate <agent> <title>` | ask the current agent to create a task for `<agent>` |
| `/brainstorm "<topic>" <id> <id> [turns]` | multi-agent discussion |
| `/thread <n>` / `/main` | enter a task/brainstorm thread / go back |
| `/approvals`, `/approve [id]`, `/reject [id]` | list or decide approvals (default: last) |
| `/budget set <agent> <usd>` | set a daily limit |
| `/jobs`, `/cancel <id>` | list or cancel jobs |
| `/wait-idle [s]` | wait for background work |
| `/quit` | exit |

Fake-mode triggers: a message containing `NEEDAPPROVAL` raises an approval, `KNOWQ` reads knowledge (try "alpha"), `IMAGEQ` generates a fake image.

## Reset
Stop the CLI, then `rm -rf ~/.local/share/employee-dev` (all dev chats, approvals, knowledge edits, and the Discord run's DB and logs).

## Cost
Real mode calls paid APIs on every message and delegation; keep budgets low with `/budget set`.

## Run the Discord bot on the Mac
Needs the owner setup in [discord-apps.md](discord-apps.md) first. The script is `scripts/dev-discord.sh`. Single-instance rule: stop the VPS service before starting here, and the reverse.

### Env names
- Put the tokens and ids in `.env.local` in the repo root (the same file as the CLI run; `.env.discord.local` is retired; override with `EMP_DISCORD_ENV_FILE`): `chmod 600`, owned by you, a regular file (a symlink is refused). It holds `DISCORD_BOT_TOKEN_<PERSONA>` and `DISCORD_APP_ID_<PERSONA>` per persona, `DISCORD_GUILD_ID`, `CHANNEL_ALLOWLIST`, `TASKS_CHANNEL_ID`, `ADMIN_NOTIFY_CHANNEL_ID`, `APPROVAL_CHANNEL_ID`, the approver role, model and provider keys. `dev-discord.sh` refuses a non-empty `EMP_CLI_DEV`, `DATABASE_PATH`, `KNOWLEDGE_DIR`, `LOG_DIR`, `VOICE_TMP_DIR` or plain `DISCORD_BOT_TOKEN` in the file (empty values are fine). Names only: see `.env.example`.
- Optional: `DISCORD_BOT_TOKEN_SYSTEM` and `DISCORD_APP_ID_SYSTEM` for the System log bot. Without them the log lines go to the log file only.
- Optional: `SETTINGS_CHANNEL_ID` for the ⚙️-setting channel, and `STREAM_MODE` (`typing` by default, or `edit`; see [setup.md §4.2](setup.md#42-reply-streaming-stream_mode)).
- The file must not set `EMP_CLI_DEV`, `DATABASE_PATH`, `KNOWLEDGE_DIR`, `LOG_DIR` or `VOICE_TMP_DIR` (the script owns them; data goes to `~/.local/share/employee-dev/discord/`), and `CHANNEL_ALLOWLIST` must not be empty.
- `scripts/dev-discord.sh` migrates the DB and runs `python -m core`. It never prints the file.

### Slash commands and System log bot
- `/task show|edit|cancel`, `/approval show|cancel` and `/setting view|set|reset` are registered by the intake app (Praw). `/setting` works only in `SETTINGS_CHANNEL_ID`, for approver-role humans. Approval routing: [setup.md §4.1](setup.md#41-runtime-settings-task-031).
- Once all clients are up (or after 120 s), System posts `online: <host> <git describe> clients=<up>/<total>` in #bot-log (`ADMIN_NOTIFY_CHANNEL_ID`), then one `persona_disabled:<id>` line per disabled persona. Two `online` lines without a stop in between mean two instances.
- System forwards WARNING and above from the log to #bot-log, and NOTICE: a permitted act that worked, such as a changed setting. NOTICE needs no action.

### Logs
- JSON lines: `~/.local/share/employee-dev/discord/logs/app.jsonl`. The bot never writes secret values to it.

### Troubleshooting
- Startup refusals print a code only (for example `allowlist_empty`, `channel_not_allowlisted`, `allowlist_unresolved`, `app_id_mismatch:<persona>`, `token_shared`, `use_per_persona_tokens`, `cli_flag_in_discord_mode`, `settings_channel_invalid`, `admin_channel_shared`).
- `/setting` replies "not configured" while `SETTINGS_CHANNEL_ID` is unset.
- An Anthropic error "must include the anthropic-workspace-id header" means the key is not workspace-scoped. Replace it with a workspace key (`sk-ant-api03-...`).

## Company tools (MCP) on the Mac
Owner setup (installing the pinned servers, token names, hashes, scopes, kill switch and rate limits) is in [setup.md §10](setup.md#10-company-tools-phase-2a-mcp). This section covers running it on the Mac.

### Run with MCP
- Install the servers once with `scripts/mcp-install.sh`, and put the `MCP_*` names in `.env.local`.
- The servers start with the bot (`scripts/dev-discord.sh`). There is no flag: `mcp.enabled` (default `on`) is the switch. A server without its names shows `not_configured` in `/mcp status`.

### Proxy
- Each server gets a fresh environment (`core/mcp/host.py`, `prepare`): `PATH`, `HOME`, `SHELL`, `LANG`, `USER`, `LOGNAME`, its fixed values and its own `MCP_*` names. Proxy variables from your shell are not passed to the servers, and the host has no setting to pass them on.
- The ClickUp scope lookup (`core/mcp/scope.py`) runs in the bot process with `urllib`, so it follows the shell's proxy settings.
- The team's test reports run pytest with `no_proxy='*'` (see [the growth test report](../test-reports/2026-11-24-task033-growth.md)). Do the same for the MCP tests.

### Fake server and tests
- `tests/fixtures/fake_mcp_server.py` is a FastMCP stdio server. Usage: `fake_mcp_server.py --log FILE [--variant extra|desc|schema]`. Each received call is appended to `FILE` as one JSON line `{tool, args, env_keys}`.
- The MCP tests use the fake server, so they need no network and no tokens:

```sh
no_proxy='*' PYTHONPATH=. .venv/bin/pytest -q tests/test_mcp_*.py tests/test_migration_0005.py
```

- The test files are `tests/test_mcp_policy.py`, `test_mcp_host.py`, `test_mcp_gateway.py`, `test_mcp_replay.py`, `test_mcp_commands.py`, `test_mcp_configs.py`, `test_mcp_masking.py` and `test_mcp_settings.py`.

### Web search (SearXNG)
The `search` MCP service needs SearXNG on `127.0.0.1:18888` (not 8888, which Jupyter uses). Install outside the repo, once (hashed wheels only, SearXNG runs from the pinned checkout):

```sh
SX=~/.local/share/employee-dev/searxng; PIN=$(cat deploy/searxng/PIN)
git clone --no-checkout https://github.com/searxng/searxng "$SX/src"
git -C "$SX/src" checkout --detach "$PIN" && test "$(git -C "$SX/src" rev-parse HEAD)" = "$PIN"
python3 -m venv "$SX/venv" && "$SX/venv/bin/pip" install --require-hashes --only-binary=:all: -r deploy/searxng/requirements.lock
scripts/mcp-install.sh search
```

Before the first start, scan both venvs with a fresh DB (`grype db update`, then `grype dir:"$SX/venv"` and `grype dir:mcp/search/.venv`) plus a positive control (a known-bad pin such as `jinja2==2.10` is reported). An unpatched HIGH or CRITICAL blocks enabling search.

Start (needs a secret of at least 32 characters; without `SEARXNG_SECRET` SearXNG refuses to start; output goes to /dev/null because it would show queries):

```sh
SEC="$(openssl rand -hex 32)"  # never start with an empty secret: SearXNG accepts "" and its image-proxy HMAC becomes forgeable
[ "${#SEC}" -ge 32 ] && cd "$SX/src" && SEARXNG_SETTINGS_PATH="<repo>/deploy/searxng/settings.yml" SEARXNG_SECRET="$SEC" PYTHONPATH="$PWD" "$SX/venv/bin/python" -m searx.webapp >/dev/null 2>&1 &
curl -s 'http://127.0.0.1:18888/search?q=test&format=json' | head -c 200   # health
pkill -f searx.webapp                                                       # stop
```

Replace `<repo>` with the repo path. Then start the bot as usual (`mcp.enabled` on). On the Mac, a browser page using DNS rebinding or another local user can search through this instance (nothing is stored). The search tests use a fake SearXNG and need no instance: `tests/test_mcp_search_server.py`, `tests/test_mcp_search_gateway.py`, `tests/test_install_searxng.py`.

## Self-built artifacts on the Mac
Owner setup (worker install, env names, settings, cost cap) is in [setup.md §11](setup.md#11-self-built-artifacts-phase-2b-v050). The build runs only on macOS, inside `sandbox-exec`. This section covers running it here.

### Run a build
- Install the worker once with `scripts/artifact-worker-install.sh`. Until then, builds are refused.
- Start the bot with `scripts/dev-discord.sh`. Ask Praw or a head for an artifact, then check the card in the HQ approvals channel.
- Use a small `artifact.build_cap_cents` (for example 50) on the dev bot. A live build spends real tokens, and a failed build is still charged.
- Commands run in the settings channel as an approver: `/artifact list`, `show`, `enable`, `disable`, `delete` and `narrow`.

### Tests
- The sandbox and artifact tests use the real `sandbox-exec` on the Mac, and no network or model key. Run them with `no_proxy='*'`, as the test reports do:

```sh
no_proxy='*' PYTHONPATH=. .venv/bin/pytest -q tests/sandbox tests/artifacts tests/test_artifact_*.py tests/test_mcp_host_sandbox.py tests/test_migration_0006.py
```

- `tests/artifacts/test_task050_acceptance.py` marks the known defects with strict xfail. A test that starts passing fails the run until its marker is removed. The Gate 2 report §6 says the DEFECT-2 marker must be removed now. Defects are listed in `docs/test-reports/2026-11-25-task050-phase2b.md`.
- Live smoke (skill, tool, MCP and plugin through Discord) is a separate manual run, plan §3.5. It needs the worker installed and a human to decide each card.
