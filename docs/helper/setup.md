---
title: "Setup — environment names, local CLI and native VPS deploy"
doc_id: "DOC-HLP-001"
version: 2.4.0
status: "Draft"
last_updated: 2026-12-28
author: DevOps Agent
referenced_plan: "docs/plans/2026-11-23-phase1-plan.md"
---

# Setup — environment names, local CLI and native VPS deploy

## Contents

- 1. Before you start — L71
- 2. Secrets (environment only) — L77
- 3. Process-only flag (CLI dev mode) — L89
- 4. Required configuration (spec §5.7) — L102
- 4.1 Runtime settings (TASK-031) — L137
- 4.2 Reply streaming (STREAM_MODE) — L158
- 5. Retention settings (spec §10.0) — L161
- 6. Startup checks you will hit — L168
  - 6.1 Live-test fixes you may hit (TASK-033 era) — L179
- 7. Local run (CLI) — L182
- 8. Native VPS deploy (spec §11.11, §11.18) — L198
  - 8.1 Accounts (owner checklist, spec §11.18.2) — L202
  - 8.2 Deploy or upgrade — L224
  - 8.2.2 Auto-deploy from GitHub (TASK-085) — L261
  - 8.3 Editing the env file — L296
  - 8.4 Weekly dependency scan (dev account) — L312
  - 8.5 Restore a backup (spec §11.18.3) — L324
  - 8.6 Restore the knowledge directory (spec §11.19.9) — L369
  - 8.7 Restoring a Hostinger backup (spec §11.19.10) — L385
- 9. Checks for a new environment — L395
- 10. Company tools (Phase 2A, MCP) — L401
  - 10.1 Install the pinned servers — L405
  - 10.2 Env names (names only) — L419
  - 10.3 Least privilege per service — L432
  - 10.4 Google login (one time) — L439
  - 10.5 Fill tool hashes into policy.toml — L450
  - 10.6 Department scopes (`mcp/access.toml`, OWN-05) — L461
  - 10.7 Status and kill switch — L470
  - 10.8 Rate limits — L475
  - 10.9 Web search (SearXNG, TASK-074) — L488
- 11. Self-built artifacts (Phase 2B, v0.5.0) — L500
  - 11.1 Install the worker — L504
  - 11.2 Env names (names only) — L517
  - 11.3 Settings — L528
  - 11.4 Approve and manage artifacts — L539
  - 11.5 Known limits — L549
- 12. Code tasks (Phase 3) — L555
  - 12.1 Pre-enable checklist — L559
  - 12.2 Env names (names only) — L590
  - 12.3 Settings and limits — L601
  - 12.4 Usage: who starts a task, the pull request and merge — L614
  - 12.5 Turn it off — L627
  - 12.6 Accepted residuals — L633
  - 12.7 Self-change prerequisites and probes (TASK-088) — L646
- 13. Round 2-3 tools (Phase 3B) — L799
  - 13.y Reminders and appointments (TASK-066) — L825
  - 13.z Loop breaker (TASK-067) — L841
  - 13.v Autonomous projects (TASK-094) — L879
  - 13.u QA lenses (TASK-098) — L1010
  - 13.s Head staff: HR makes members (TASK-098, part 2) — L1188
- 14. Related documents — L1402

> Status (v0.2.0 release candidate): the owner pivoted to SQLite and a native systemd service on the Hostinger VPS (spec §11, `docs/specs/2026-11-23-phase1-spec-s11-sqlite-vps.md`). There is no Docker, Compose or Postgres. Deploy files live in `deploy/`. The Discord layer (one client per persona, System log bot, approvals routing) is built in code. It is not live on the VPS; the service is enabled only at B1-ENABLE.

This document lists environment variable **names only**. Values are never written in the repository, in docs, in the Book or in chat. Keep your real values in `.env.local` at the project root (dev) or in `/etc/employee/employee.env` (VPS). On the Mac the same `.env.local` also holds the Discord tokens and ids (`.env.discord.local` is retired); `dev-local.sh` unsets them before the CLI starts ([local-dev.md](local-dev.md)). Git ignores `.env.local` (`tests/test_ignore_files.py`).

## 1. Before you start

- Owner decisions and Slice order: `docs/plans/2026-11-23-phase1-plan.md`. Slice A (core, CLI) is built first. Slice B (Discord) waits for the owner's Discord setup.
- Architecture: `docs/development/architecture.md`.
- Target host: Debian 13 (trixie), KVM 1 (1 vCPU, 4 GB RAM), Python 3.13 from Debian's `python3.13` (spec §11.19). Dev machines on 3.12 still work. Dependencies in `pyproject.toml`, hashed locks in `constraints/` (`requirements.lock` runtime, `dev.lock` runtime + test + audit).

## 2. Secrets (environment only)

These three names are secrets. The bot never prints them, never passes them to a model and never writes them to logs (spec §5.7, §10.3, §11.9).

| Name | Used by | Notes |
| :-- | :-- | :-- |
| `DISCORD_BOT_TOKEN_<ID>` | Discord bot token, one per persona (Slice B1) | `<ID>` is the persona id in upper case, e.g. `DISCORD_BOT_TOKEN_PRAW`. Each token is its own Discord application (spec §12.10). Must be **unset** for CLI dev mode. A plain `DISCORD_BOT_TOKEN` is refused (`use_per_persona_tokens`); two personas sharing one token are refused (`token_shared`). The full persona list is in [discord-apps.md](discord-apps.md). `DISCORD_BOT_TOKEN_SYSTEM` is the optional log bot (spec §12.14, not a persona); its app id is `DISCORD_APP_ID_SYSTEM`. |
| `ANTHROPIC_API_KEY` | Anthropic provider | At least 12 characters. Must be a workspace-scoped key (`sk-ant-api03-...`). A key not scoped to a workspace is rejected with "must include the anthropic-workspace-id header". |
| `GOOGLE_API_TOKEN` | Google provider, image, and preferably STT/TTS | At least 12 characters. |

Path variables `DATABASE_PATH`, `KNOWLEDGE_DIR`, `LOG_DIR`, `VOICE_TMP_DIR` are set by the systemd unit (or the dev shell), never in the env file. `/etc/employee/employee.env` must not contain them or `EMP_CLI_DEV`; `install.sh` and the unit's start guard refuse such a file (spec §11.11.2, §11.18.6).

## 3. Process-only flag (CLI dev mode)

| Name | Value that enables CLI dev mode | Rule |
| :-- | :-- | :-- |
| `EMP_CLI_DEV` | `1` | Set in the **process environment** only (see the subshell command in section 7). Never put it in `.env.local` (both scripts set or refuse it) or the VPS env file. The bot never stores it as a config field and reads it only through `os.environ` (spec §10.0, §10.7.6). |

The CLI refuses to start (exit code 2) in these cases (spec §10.7.6, §10.14, §10.15):
- `EMP_CLI_DEV` is not `1` in the process environment: `cli_dev_disabled`.
- Any `DISCORD_BOT_TOKEN*` name (plain or `DISCORD_BOT_TOKEN_<ID>`) is set to a non-empty value in the process environment: `cli_dev_disabled`.
- `.env.local` contains a line that sets `EMP_CLI_DEV`: `cli_flag_in_env_file`.

`Config.load` never writes to `os.environ` (spec §10.17 RC-3). An env file that sets `LOG_LEVEL` does not change the process environment.

## 4. Required configuration (spec §5.7)

These names are required by spec §5.7. Which of them the CLI requires is not stated in spec §10; `DISCORD_GUILD_ID` in particular is used by the Discord layer, and the CLI uses `guild_id=0` (spec §10.15). Treat the CLI requirement as **open** until the sa role confirms it.

| Name | Notes |
| :-- | :-- |
| `DISCORD_GUILD_ID` | Discord server id. |
| `DISCORD_APP_ID_<ID>` | Application id of each persona with a token; required for every `DISCORD_BOT_TOKEN_<ID>` (`app_id_mismatch:<id>` if the client logs in as another app). Same suffix rule as the token. |
| `CHANNEL_ALLOWLIST` | Comma-separated channel or category ids the bot may read and answer in. Empty is refused in `coexist` (`allowlist_empty`). Every id must be a digit snowflake (`invalid:CHANNEL_ALLOWLIST`). |
| `ROLLOUT_MODE` | `coexist` (default, bot runs beside the old bot) or `full`. Any other value is refused (`invalid:ROLLOUT_MODE`). |
| `PERSONA_NAME_SUFFIX` | Display-name suffix for persona bots during `coexist`, e.g. `(ใหม่)`. Empty uses the built-in coexist suffix; whitespace only is refused (`bounds:PERSONA_NAME_SUFFIX`). The reply gate strips it before name matching. |
| `INTAKE_PERSONA` | Persona id of the one intake client (the only client with message-content intents). Default `praw`. |
| `DISCORD_MAX_CLIENTS` | Hard cap on persona clients. Default 25; bounds 1..100 (`bounds:DISCORD_MAX_CLIENTS`); more tokens than the cap is refused (`too_many_clients`). |
| `APPROVAL_CHANNEL_ID` | Channel for approval embeds. Must be inside `CHANNEL_ALLOWLIST` (`channel_not_allowlisted`). |
| `ADMIN_NOTIFY_CHANNEL_ID` | #bot-log: where System posts admin notices and forwarded logs (spec §12.14). Praw never reads or writes there, so it is not allowlisted. Must differ from `APPROVAL_CHANNEL_ID` and `TASKS_CHANNEL_ID` (`admin_channel_shared`). |
| `SETTINGS_CHANNEL_ID` | Optional. The ⚙️-setting channel where approver-role humans run `/setting view|set|reset`. Must be inside `CHANNEL_ALLOWLIST` (`settings_channel_invalid` otherwise) and must differ from `ADMIN_NOTIFY_CHANNEL_ID` (`admin_channel_shared`). While unset, `/setting` replies "not configured". |
| `TASKS_CHANNEL_ID` | Channel for task threads. Must be inside `CHANNEL_ALLOWLIST` (`channel_not_allowlisted`). |
| `APPROVER_ROLE_ID` or `APPROVER_ROLE_NAME` | One of the two. `APPROVER_ROLE_NAME` defaults to `AI-Admin` (spec §5.7). The bot refuses a role id equal to the guild id or a managed role (`approver_role_invalid`). |
| `DEFAULT_CHEAP_MODEL` | Model id for cheap calls. Model ids are never hard-coded. |
| `REPLY_TIER2_MODEL` | Model id for the tier-2 reply classifier. |
| `IMAGE_MODEL` | Image model id. |
| `TTS_MODEL` | Text-to-speech model id. |
| `TTS_VOICE` | Text-to-speech voice name. |
| `STT_PROVIDER` | Speech-to-text provider. Value to be set by the Slice B build (TASK-016). |
| `STT_MODEL` | Speech-to-text model id. |
| `VOICE_FOUNDER_FOLLOW` | Voice only. Default `false`: Praw joins voice only when called (`/voice join`, the music tool join) or told which room (`channel`). `true` turns on following members with `FOUNDER_ROLE_NAME`. |
| `FOUNDER_ROLE_NAME` | Default `Founder`. Also the owner role (screen_capture, `/restart`; needs Administrator). For voice: Praw follows members holding this role into allowlisted voice channels. The name must match exactly one role that is neither managed nor `@everyone`; zero or several matches turn follow off and post an admin line. An empty env value means the default; a blank (spaces only) value turns follow off. |
| `VOICE_PERSONA_IDLE_MIN` | Voice only. Default `10`, range 1..120. Minutes a persona stays in the voice channel after it last spoke. |
| `VOICE_MAX_PERSONA_LINKS` | Voice only. Default `4`, range 0..19. Personas that speak with their own Discord account at once (a link younger than 60 s is never evicted). `0` makes every reply speak through Praw. Give each persona role Connect and Speak as overwrites on the allowlisted voice channels only. |
| `GEMINI_PAID_TIER_CONFIRMED` | Voice only. Default `false`. With `STT_PROVIDER=gemini`, live recording and STT refuse (`paid_tier_not_confirmed`) until you set `true` after confirming billing is active on the Google Cloud project (free tier lets Google use audio to improve products; spec §12.12.23). |

The defaults for all other settings (agent limits, timeouts, budgets, voice, job runner, paths) are in spec §5.7. Do not copy them here; check that table when you change a value.

- `/huddle end` while the loop breaker has paused the huddle closes it at once without a summary; otherwise the head summarises after the current turn. During a global pause the huddle aborts silently (no closed embed). In a mapped department channel only the department head persona may start a brainstorm through `brainstorm_start`.

### 4.1 Runtime settings (TASK-031)
`.env` keeps fixed values and secrets. Tunables live in the database and change in the ⚙️-setting channel (`/setting view [key]`, `/setting set key value`, `/setting reset key`; approver role only; every change is audited and logged). Effective value = database row, else the seed below.

| Key | Values | Seed |
| :-- | :-- | :-- |
| `approval.hq_threshold_thb` | 1..100,000,000 (commas allowed); a value at or above it goes to HQ | 10,000 |
| `approval.ttl_h` | 1..168 hours, new approvals only | `APPROVAL_TTL_H` (24) |
| `approval.rate_per_day` | 1..100 requests per requester per day | 10 |
| `approval.ai_enabled` | `on` / `off` (off = every request goes to HQ) | on |
| `approval.ai_daily_max` | 0..200 AI decisions per head per day | 20 |
| `approval.channel.<code>` | `hq` or a channel id inside the allowlist (not the settings or #bot-log channel). Codes: fin hr mkt sal ops it leg prc sup dat dsn prd dev | Finance, HR, Marketing, Sales, Operations, R&D (`prd`) and Software House (`dev`) channels; every other code `hq` |
| `approval.head.<code>` | `none` or the id of an enabled persona of that department | account mali, hr fahsai, marketing somo, sales bass, operations ploy, it phupha, legal thara, procurement pat, support sai, data kawin, design nicha, product pim, dev tek |
| `growth.lessons_per_day` | 0..50 lessons per persona per day; 0 switches learning off | 3 |
| `growth.overlay_max_chars` | 500..6000 characters of lessons in each prompt overlay | 3000 |

Approval routing: a request below `approval.hq_threshold_thb` goes to its department's AI head; a request at or above it goes to HQ, where a human with the AI-Admin role decides. Codes: tasks `DEV-0001`, approvals `APR-FIN-0007`. Discord commands: `/task show|edit|cancel`, `/approval show|cancel`, and `/setting view|set|reset`. `/setting` works only in `SETTINGS_CHANNEL_ID`, not in its threads. Spec: `docs/specs/2026-11-24-approvals-routing-spec.md`.

`APPROVAL_CHANNEL_ID` stays the HQ approvals channel and the fallback when a department channel is unset, unresolved or not allowlisted. `APPROVAL_TTL_H` is now only the seed for `approval.ttl_h`. Migrations 0002 (`approvals_routing`), 0003 (`audit_decide`) and 0004 (`growth`) run at the next start: stop the service first (`python -m core.migration` takes a pre-migration backup). Pending department approvals are reviewed again by their head after a restart.

Growth (v0.3.0): approved lessons reach the agents through a secondary prompt block (the overlay). `growth.lessons_per_day` caps new lesson proposals per persona per day, and `growth.overlay_max_chars` caps the overlay size; both change in ⚙️ setting with `/setting set`. Migration 0004 (`growth`) adds the `lessons`, `overlay_versions`, `overlay_active`, `departments` and `personas_runtime` tables, and rebuilds `audit_log` and `code_counters` to widen their CHECK lists. Hiring and departments are described in [discord-apps.md](discord-apps.md#hired-personas-growth-v03).

### 4.2 Reply streaming (STREAM_MODE)
`STREAM_MODE` is optional and defaults to `typing`. `typing` shows the Discord typing indicator, renews it every 8 s, then sends one final message. `edit` posts a placeholder message and then edits it live. Any other value is refused (`bounds:STREAM_MODE`). Set it in `.env.local` or the VPS env file (names only in [`.env.example`](../../.env.example)).

## 5. Retention settings (spec §10.0)

| Name | Default | Bounds |
| :-- | :-- | :-- |
| `KNOWLEDGE_MEETINGS_RETENTION_DAYS` | 90 | 1..3650 |
| `TASKS_RETENTION_DAYS` | 180 | 1..3650 |

## 6. Startup checks you will hit

Config refuses to start with these codes (spec §10.14). Each code is the message printed on a non-zero exit.

- `secret_too_short:<NAME>`: a set API secret is shorter than 12 characters.
- `db_path_invalid`, `schema_not_head`, `bounds:MEMORY_MAX`: database path, migration state and the unit memory bound (spec §11.9).
- `voice_tmp_dir_invalid`: `VOICE_TMP_DIR` is relative, is `/`, is inside the project or knowledge folder, or is a symlink (Slice B).
- `budget_guard_missing`, `approver_role_invalid`, `cli_flag_in_discord_mode`: see spec §10.14.

Empty environment values count as unset (spec §10.3.2).

### 6.1 Live-test fixes you may hit (TASK-033 era)
- A task ordered in the HQ lounge, when the assignee cannot see the lounge, opens its thread in the 📋-tasks channel (`TASKS_CHANNEL_ID`) instead. Code: `core/tasks/service.py` `TaskService.create` (lines 40 to 43). If a thread is missing from the lounge, look in 📋-tasks first.

## 7. Local run (CLI)

Run the CLI in a **subshell** so secrets never stay in your login shell (spec §11.18.2):

```text
bash scripts/dev-local.sh [--fake] [--script FILE]   # sources .env.local, unsets every DISCORD_* token, sets EMP_CLI_DEV=1
```

Leave every `DISCORD_BOT_TOKEN*` unset. To run the Discord bot on the Mac instead, see [local-dev.md](local-dev.md). Dev venv: `python3.13 -m venv .venv && .venv/bin/pip install --require-hashes -r constraints/dev.lock`. No unhashed `pip install`.

- Default identity is `--as user`, default agent is `DEFAULT_AGENT_ID` (`praw` by default).
- Commands: `/agent`, `/as`, `/approvals`, `/approve`, `/reject`, `/jobs`, `/cancel`, `/brainstorm`, `/wait-idle`, `/quit` (spec §10.15).
- Script mode: `#` lines are comments; `/expect <regex>` checks printed output. Exit codes: 0 all passed, 1 failed expectation or agent failure, 2 startup refusal.
- Approvals in the CLI use `cli:admin` only. `cli:user` gets `not_approver`.
- The CLI refuses to run as the service user `employee` (spec §11.18.11).

## 8. Native VPS deploy (spec §11.11, §11.18)

Debian 13 only (`install.sh` refuses any other release: `host_not_debian13`). Bot memory cap `MemoryMax=2600M` with `MemorySwapMax=0` (512 MB baseline + `JOB_MAX_CONCURRENCY` 1 x 1024 MB + 2 self-tool cgroup leaves x 256 MB = 2048 MB, checked by `core.config` at every start, self switch on or off; `JOB_MAX_CONCURRENCY=2` needs 3072 MB and fails start under 2600M) or a smaller cap with `CPUQuota=60%`, `TasksMax=100`, `Nice=5` (shared host); `JOB_MAX_CONCURRENCY` defaults to 1 (1 vCPU, spec §11.19.6). Layout: code in `/opt/employee/app` (root-owned git checkout), venv in `/opt/employee/venv`, secrets in `/etc/employee/employee.env` (root:employee, 0640; the bot reads it in-process, G060-01), data in `/var/lib/employee`, logs in `/var/log/employee`. The service runs as the unprivileged user `employee` under systemd hardening. The bot needs no inbound port. **Shared host is the default** (spec §11.20, VM 1754227: other services run there; admin account `lw`): `install.sh --shared-host` never touches ufw, sshd, unattended-upgrades, reboot policy or needrestart, prints `skip:<step> shared-host` for each, and exits 1 `host_config_changed` if ufw, `sshd -T`, `/etc/apt/apt.conf.d/` or the Docker container list differ from the pre-install snapshot (`/var/lib/employee-install/pre/`). Use `--dedicated-host` only on a host that runs just this app. `install.sh --plan` prints the commands it would run. The code default for `JOB_MEMORY_LIMIT_MB` is 1024, so on the shared host add to `/etc/employee/employee.env`: `JOB_MAX_CONCURRENCY=1` and `JOB_MEMORY_LIMIT_MB=512` (bot baseline 512 + 512 + 2 x 256 self-tool leaves = 1536 MB, so a shared-host cap must be at least `1536M`; `1G` now fails start with `bounds:MEMORY_MAX`).

### 8.1 Accounts (owner checklist, spec §11.18.2)

Three separate roles. Keep one root or admin SSH session open throughout. On the shared host the admin account is `lw` (existing, full sudo, root SSH disabled); steps 0 to 5 below are not applicable on the shared host.
- **Admin account** (`<admin>`): in group `sudo`, SSH key only. Runs deploys and edits the env file.
- **Dev account** (`<dev>`): runs the CLI and tests. In none of the groups sudo, admin, lxd, docker, adm, systemd-journal, employee.
- **Service user** `employee`: created by `install.sh`; no password, no shell.

Steps, in order:
0. Owner step 0 (spec §11.19.3), as root over the existing root SSH key, before anything else. A minimal Debian 13 image may lack `git` and `sudo`: (Not applicable on the shared host: install.sh installs git itself.)
   ```sh
   apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends git sudo ca-certificates
   timedatectl show -p Timezone --value   # must print Etc/UTC, UTC or Asia/Bangkok; otherwise: timedatectl set-timezone Etc/UTC
   ```
   Timezone note: `install.sh` never changes the host timezone. On UTC the auto-reboot is 21:30 (04:30 Bangkok); a zone such as `Asia/Kolkata` makes it refuse (`reboot_tz_unknown`), so set `Etc/UTC` here. The backup timer names `Asia/Bangkok` itself and fires at 03:30 Bangkok on any host zone. (Not applicable on the shared host.)
1. As root: `adduser <admin>`, `usermod -aG sudo <admin>`, put your public key in `/home/<admin>/.ssh/authorized_keys` (0600, owned by `<admin>`). (Not applicable on the shared host.)
2. From a **new** terminal prove `ssh <admin>@<vps>` and `sudo -v` work. Do not continue until they do. (Not applicable on the shared host.)
3. Drop the dev account's privileges, as admin: `for g in sudo admin lxd docker adm systemd-journal employee; do getent group "$g" >/dev/null && gpasswd -d <dev> "$g" 2>/dev/null; done`, then `rm -f /run/sudo/ts/<dev>` and `loginctl terminate-user <dev>`. (Not applicable on the shared host.)
4. Verify: `id -nG <dev> | tr ' ' '\n' | grep -Exq 'sudo|admin|lxd|docker|adm|systemd-journal|employee'` exits 1, and `runuser -u <dev> -- sudo -n true` fails. (Not applicable on the shared host.)
5. Deploy (8.2). Then check `sshd -T | grep -Ei '^(passwordauthentication|kbdinteractiveauthentication|permitrootlogin) '` prints `no`, `no`, `without-password`. Test a new login before closing the old session. (Not applicable on the shared host.)
6. (Removed: Debian has no Ubuntu Pro; spec §11.19.4.) Patch coverage is Debian-Security via unattended upgrades plus the mandatory weekly dpkg scan (8.4).
7. As dev: `loginctl enable-linger <dev>` (the weekly audit timer needs it). On the shared host the timer runs as `lw`: `loginctl enable-linger lw`.

### 8.2 Deploy or upgrade

As root, pin the commit first, then run the script with the same 40-hex SHA (the script never checks out code itself):

```text
git -C /opt/employee/app fetch origin && git -C /opt/employee/app checkout --detach <sha>
/opt/employee/app/deploy/install.sh <sha>
```

First install: clone the repository to `/opt/employee/app` before the commands above. The script is idempotent: it verifies the SHA and a clean tree, installs packages and the service user, rebuilds the venv from the hashed lock, seeds knowledge as `employee`, installs units and logrotate, sets unattended upgrades, then the firewall (ufw: default deny, one `limit` rule for the sshd port from `sshd -T`, not the OpenSSH profile) and sshd (key-only; refuses if no authorized key exists, if any sshd config has a `Match` block (`sshd_match_block`), or if sshd listens on more than one port (`sshd_multiple_ports`)). The venv checks (including loading `libopus.so.0` for voice; no ffmpeg) run as `employee`; if the host has swap, a `MemorySwapMax=0` drop-in is written for the bot and backup units. In shared-host mode (default) the unattended-upgrades, firewall and sshd parts are skipped and only `python3.13 python3.13-venv sqlite3 git ca-certificates tzdata libopus0` are installed (no `libpam-systemd`; `lw`'s audit timer needs it already present). `apt-get` runs with `--no-upgrade` (installed host packages are never upgraded) and `-o DPkg::Lock::Timeout=600` (waits up to 10 minutes for unattended-upgrades, then refuses; never kills). Snapshots of ufw, `sshd -T`, `/etc/apt/apt.conf.d/` and Docker containers go to `/var/lib/employee-install/` (root 0700, refused if it is a symlink; never under `/var/log/employee` or `/var/lib/employee`). An EXIT trap re-snapshots after any exit, success or failure, and prints `host_config_changed:<which>` on a difference (exit code 1, or the original failure code). It also prints report-only `report:services_changed` and `report:packages_changed` with the diff of running services and `dpkg-query` versions; these never fail the run.

Kernel reboots: `AUTO_REBOOT` at the top of `deploy/install.sh` defaults to `true` (owner decision, spec OQ-7): after unattended upgrades the host reboots at 04:30 Asia/Bangkok (21:30 if the host clock is UTC; any other timezone makes the script refuse). Run `AUTO_REBOOT=false deploy/install.sh <sha>` to opt out and reboot by hand when `/var/run/reboot-required` exists. Not applicable on the shared host: the host keeps `Automatic-Reboot "false"`; reboot by hand when `/var/run/reboot-required` exists.

The backup timer is enabled only once `/var/lib/employee/employee.db` exists; the service unit is enabled only once `core/__main__.py` exists.

### 8.2.1 Live VPS notes (TASK-084, 2026-12-04)

- The bot runs on a dedicated host (`--dedicated-host`); the Mac LaunchAgent is disabled.
- Ops login is `empops` (SSH key, passwordless sudo). Root SSH is off, and sshd allows only `lw` and `empops`. ufw rate-limits port 22, so reuse one SSH connection (ControlMaster).
- The VPS can `git fetch` from GitHub over HTTPS without credentials (verified 2026-12-04: it reaches `github.com` and `api.github.com`; the repo `Lab-Work-Space/Assistant` is public). The git bundle flow remains a fallback for a host without GitHub access: `git bundle create u.bundle <old>..HEAD`, copy it over, then `sudo git -c safe.directory=/opt/employee/app fetch u.bundle HEAD:refs/heads/upd && sudo git -c safe.directory=/opt/employee/app merge --ff-only upd`, then `systemctl restart employee`. Auto-deploy from `master` (TASK-085) runs on the VPS (timer enabled 2026-12-04): see 8.2.2.
- The unit drops `ProtectHostname` and `RestrictSUIDSGID` because each one breaks bwrap 0.12 (G2T084-01/02). Probe the full `[Service]` block before adding any hardening.
- `/usr/local` holds Node 24 (step 1b) and git 2.56.1. The git is built from the kernel.org tarball after checking Junio Hamano's signature, because Debian's 2.47.3 is below the code-tool floor (12.1).
  Rebuild (for example on a new host; build deps `build-essential libcurl4-openssl-dev libexpat1-dev libssl-dev zlib1g-dev` stay installed):
  ```text
  curl -fsSLO https://www.kernel.org/pub/software/scm/git/git-<ver>.tar.xz
  curl -fsSLO https://www.kernel.org/pub/software/scm/git/git-<ver>.tar.sign
  gpg --recv-keys 96E07AF25771955980DAD10020D04E5A713660A7   # Junio C Hamano
  xz -dc git-<ver>.tar.xz > git-<ver>.tar && gpg --verify git-<ver>.tar.sign git-<ver>.tar
  tar xf git-<ver>.tar && cd git-<ver>
  make -j2 prefix=/usr/local NO_TCLTK=1 NO_GETTEXT=1 NO_PERL=1 NO_PYTHON=1 NO_RUST=1 all
  sudo make prefix=/usr/local NO_TCLTK=1 NO_GETTEXT=1 NO_PERL=1 NO_PYTHON=1 NO_RUST=1 install
  ```
  `NO_RUST=1` is needed (no cargo on the host). Then `sudo systemctl restart employee`; the log must not show `code.git_unsupported`.
- To re-pin MCP tool hashes on the host, run as `employee` with `EMP_ENV_FILE=/etc/employee/employee.env DATABASE_PATH=/var/lib/employee/employee.db /opt/employee/venv/bin/python -m core.mcp dump <svc>`.
- `/etc/fstab` bind-mounts `/var/lib/employee` onto itself with `bind,nosuid,nodev,nofail` (G2T084-01), so a setuid or setgid file written there has no effect. bwrap binds keep these flags. A new host needs the same line: `/var/lib/employee /var/lib/employee none bind,nosuid,nodev,nofail 0 0`.
- No screen capture on Linux. The worker venv (`scripts/artifact-worker-install.sh`, run as root in `/opt/employee/app` with `PYTHON=python3.13`) is needed for code tasks and artifact builds.

### 8.2.2 Auto-deploy from GitHub (TASK-085)

A root timer on the VPS polls `master` every 5 minutes and deploys a commit only when its GitHub Actions run (`ci.yml`, tests on Linux) passed. Spec: `docs/specs/2026-12-04-autodeploy-spec.md`; Gate 1: `docs/security/2026-12-04-gate1-task085-autodeploy.md`; Gate 2: `docs/security/2026-12-04-gate2-task085-autodeploy.md`. Status: the timer is enabled on the VPS since 2026-12-04 (results below). It is a one-time manual install; the deployer never changes units, the env file, or held paths.

**Pre-enable checklist (G1T085-02). Do not enable the timer until the owner has signed every line.** Without these, one phished admin login can push to `master` and run code as `employee` (all bot secrets) within about 10 minutes. CI green is a quality gate, not a security gate.
- [ ] GitHub organisation: require 2FA for all members. (Owner decision 2026-12-04: not required; accepted risk.)
- [x] Ruleset on `master`, empty bypass list: restrict deletions and block force pushes (required); require a pull request and the status check `test` from `ci.yml` (recommended).
- [x] Actions settings: require actions pinned to a full-length commit SHA; allow GitHub-owned actions only; require approval for all external contributors.
- [ ] `MCP_GITHUB_TOKEN` (fine-grained) does not list the repository `Assistant`. The policy also blocks every GitHub write tool for repo `assistant` (G1T085-03), but the token is the second wall.
- [ ] Only the needed admin collaborators remain on the repository.
- [ ] Probe P-AD0 passed (below), and the first `ci.yml` run on `master` is green (P-AD3).

Install (as root, from a commit you have reviewed; the installed copy, not the checkout, is what root runs):
```text
install -o root -g root -m 0755 /opt/employee/app/deploy/autodeploy.py /usr/local/sbin/employee-autodeploy
install -o root -g root -m 0644 /opt/employee/app/deploy/employee-autodeploy.service /opt/employee/app/deploy/employee-autodeploy.timer /etc/systemd/system/
systemctl daemon-reload && systemd-analyze verify /etc/systemd/system/employee-autodeploy.service /etc/systemd/system/employee-autodeploy.timer
```
P-AD0 (hardening probe, global rule 30): run each check below under the unit's directives, then `systemctl start employee-autodeploy.service` once with a newer green commit on `master` (or `--fail-health` below), and confirm in `journalctl -u employee-autodeploy` that every step worked. If any directive breaks one of them, remove that directive and record it here. Then `systemctl enable --now employee-autodeploy.timer`.
- [x] `systemd-run --uid=employee --pipe --wait --collect --quiet -- id` prints the `employee` uid (the deployer also passes `--gid=employee`; check that too). VPS 2026-12-04: uid=994(employee) gid=985(employee).
- [x] git fetch over HTTPS from the repo URL as root.
- [x] Venv build as `employee` in `/opt/employee/venv.new` and the pip step (`pip install --no-cache-dir --only-binary=:all: --require-hashes`), then the import checks.
- [x] `systemctl reset-failed`, `systemctl stop` and `systemctl start employee.service`.
- [x] PAUSE re-arm (G2T085-10a): `touch` PAUSE, wait two intervals, `rm` it, then `systemctl list-timers` shows the timer armed.
- [x] `/var/log/employee-deploy/deploy.jsonl` is written and `/var/lib/employee-deploy/state.json` is mode 0600. VPS 2026-12-04: state.json 0600 after the first no-op tick (Result=success under the unit hardening).

VPS 2026-12-04 results: ruleset `master-protection` (no deletion, no force push, pull request, status check `test`, empty bypass list). Rollback probe P-AD2 rolled back 94c2db9 to df6c42e in about 70 s (`reason=forced`). Deploys through the unit: 94c2db9, 42bcb72, 6ed2bdb (about 70 s each; the venv is rebuilt only when `constraints/requirements.lock` changes, here only on the first deploy). PAUSE: two ticks skipped (`unmet condition`), timer re-armed after `rm`. Timer enabled 2026-12-04. Actions settings done 2026-12-04 (GitHub-owned actions only, full-SHA pinning required, approval for all external contributors). Org 2FA: owner decision 2026-12-04, not required (the official admin account has no 2FA); accepted risk, the ruleset and Actions settings still apply.

- **Held paths (manual deploy, alert `manual_required`):** `deploy/**`, `.github/**`, `core/migration/versions/**`, `scripts/*install*.sh`, `constraints/tools.*`, `constraints/artifact-worker.*`, and `mcp/**` except `mcp/*/policy.toml` and `mcp/access.toml`. After you deploy them by hand (8.2), the deployer adopts the new HEAD.
- **Kill switch:** `touch /var/lib/employee-deploy/PAUSE` pauses; `rm` it to resume. Hard stop: `systemctl disable --now employee-autodeploy.timer`. Two rollbacks in a row, or a failed rollback, write `PAUSE` itself.
- **Manual deploy while the timer runs:** take the same lock: `flock /var/lib/employee-deploy/deploy.lock <your install.sh command>`. The lock is in the root-only state directory (not `/run/lock`).
- **Logs:** `journalctl -u employee-autodeploy`, `/var/log/employee-deploy/deploy.jsonl`, `/var/lib/employee-deploy/history.jsonl` (one line per start, success, rollback). `systemctl --failed` shows the unit after a refusal or rollback. A venv step that fails (for example PyPI down) marks that commit bad; to retry, remove its SHA from `bad_shas` in `/var/lib/employee-deploy/state.json`.
- **Not auto-deployed:** the deployer itself (re-run the `install` line above after a change to `deploy/autodeploy.py`; the log says `deployer_stale`), units, env file, Node, git, MCP installs, migrations. It waits while any job or code task runs, or while a meeting (brainstorm) is active: open, with model spend in the last 10 minutes; a meeting alone blocks a deploy for 2 h at most. It never forces a restart. When the bot stops, it first refuses new questions with a "restarting" message and lets replies in progress finish for up to 40 s.
- **Rollback test (P-AD2):** `/usr/local/sbin/employee-autodeploy --once --fail-health` with a newer green commit; it must roll back and report `rolled_back reason=forced`. The test marks the target SHA bad and adds 1 to `consecutive_rollbacks`; afterwards remove that SHA from `bad_shas` in `state.json` and reset the counter (or the next rollback pauses the deployer).

### 8.3 Editing the env file

Only from the admin account, leaving no editor residue. Either paste the whole file:

```text
sudo install -o root -g employee -m 0640 /dev/stdin /etc/employee/employee.env
```

(paste, then Ctrl-D), or:

```text
SUDO_EDITOR="vim -n -i NONE -c 'set nobackup nowritebackup noundofile'" sudoedit /etc/employee/employee.env
```

Then `sudo systemctl restart employee`. The unit refuses to start if the file sets a forbidden name.

### 8.4 Weekly dependency scan (dev account)

`deploy/user/employee-audit.{service,timer}` run `pip-audit` (from `constraints/dev.lock`) and grype weekly, Monday 05:00 Asia/Bangkok. Install as the dev user:

```text
install -m 0644 deploy/user/employee-audit.* ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now employee-audit.timer
```

The unit also scans the host's installed Debian packages (a copy of `/var/lib/dpkg/status`, `--distro debian:13 --only-fixed`, fails on high); this scan is mandatory (spec §11.19.4, G2S11-02).

grype is a pinned release tarball; verify with `sha256sum -c deploy/grype.sha256` before extracting to `~/.local/bin/grype`. Failures are read manually with `systemctl --user --failed` for now; a Discord alert comes in Slice B (spec OQ-8).

### 8.5 Restore a backup (spec §11.18.3)

Run as root from the admin account. Restore is a CLI that runs all-or-nothing as the service user, and it keeps every current `voice_optouts` row (a user who opted back in after the backup stays opted out; that is the safe direction).

```sh
cd /opt/employee/app   # python -m imports `core` from the cwd; never run these from another directory
systemctl stop employee.service employee-backup.timer employee-backup.service
runuser -u employee -- env DATABASE_PATH=/var/lib/employee/employee.db /opt/employee/venv/bin/python -m core.db.backup restore <backup-name> [--allow-optout-gap]
runuser -u employee -- env DATABASE_PATH=/var/lib/employee/employee.db /opt/employee/venv/bin/python -m core.migration.retention_main
systemctl start employee.service employee-backup.timer
```

- `<backup-name>` is a file name under `/var/lib/employee/backups/` (for example `daily-20261124T033012345678Z.db`), never a path.
- The `retention_main` line is the one-shot retention sweep (spec OQ-6): exit 0 is ok, exit 2 is failure. Do not start the service if it fails.
- If the current DB is unreadable, the restore refuses unless you pass `--allow-optout-gap` (owner decision, spec OQ-9). With the flag it restores anyway and writes the marker `/var/lib/employee/consent_gap`.

#### 8.5a Off-host copy on Google Drive (TASK-090c)

`employee-backup-offsite.timer` (daily 03:55 Bangkok, after the local backup) encrypts the newest `daily-*.db` and `knowledge-*.tar.gz` with `gpg` (symmetric AES256) and uploads them to Drive with the Google account signed in by `python -m core.mcp google-auth`. It keeps the newest 14 files of each kind that it created.

1. Add to `/etc/employee/employee.env`: `BACKUP_PASSPHRASE=<16+ random characters>`. Optional: `BACKUP_DRIVE_FOLDER_ID=<folder id>`; if unset, the job finds or creates a folder `employee-backups` in the account root and logs its id (`journalctl -u employee-backup-offsite`).
2. Store the same passphrase offline (password manager or paper). Without it a restore after losing the VPS is impossible.
3. Check: `systemctl start employee-backup-offsite.service; journalctl -u employee-backup-offsite -n 20`. Exit 2 prints a code only (`passphrase_missing_or_short`, `no_credentials`, `credentials_ambiguous` (more than one signed-in account), `token_refresh_failed`, `drive_http_<status>`, `gpg_failed`).
4. Restore: download `employee-daily-<ts>.db.gpg` from Drive, then `gpg -d employee-daily-<ts>.db.gpg > daily-<ts>.db` (enter the passphrase), put it in `/var/lib/employee/backups/` and follow 8.5. Same for `employee-knowledge-<ts>.tar.gz.gpg`.
- While `consent_gap` exists, voice must re-ask consent from everyone at the next recording. Clearing it is a manual owner step, done only after consent has been re-collected: `runuser -u employee -- rm /var/lib/employee/consent_gap`.
- Privacy notice: backups are kept locally for 14 days, Hostinger snapshots have their own retention, and snapshots also capture `/var/lib/employee/knowledge` (transcripts). Data is stored in Mumbai, India (spec §11.19.11).

#### 8.5b Ops watcher (TASK-091)

`employee-watch.timer` (every 5 min) runs `deploy/watch.py` with the system Python, outside the bot, and posts to `ADMIN_NOTIFY_CHANNEL_ID` as the System bot. No new secret, except the optional `WATCH_PING_URL` below.

| Alert | Condition |
| :--- | :--- |
| bot not running | `employee.service` not active on 2 checks in a row (a normal deploy stays silent) |
| bot not responding | active for 10 min and `/run/employee/heartbeat` older than 10 min |
| bot restarting | 3 or more restarts within about an hour (a slow crash loop counts; `/restart` counts too) |
| local backup | last run failed, or newest `daily-*.db` older than 26 h |
| off-host backup | last run failed (for example no `BACKUP_PASSPHRASE`) |
| auto-deploy | failing on 2 checks in a row (shows `manual_required`), build failed and commit skipped, rolled back, or paused |

- One post per change, plus one when it recovers. State: `/var/lib/employee-watch/state.json`. A failed post is retried on the next tick.
- Test the channel: `systemd-run --wait --pipe -p User=employee /usr/bin/python3.13 -I -S /opt/employee/app/deploy/watch.py --test`.
- Before planned work: `systemctl stop employee-watch.timer`; start it again afterwards.
- Limit: it runs on the same VPS, so it cannot report a dead host or network. For that, create a check at an outside "heartbeat" monitor (period 5 min, grace 10 min) and add its address to `/etc/employee/employee.env`: `WATCH_PING_URL=https://...`. Each tick then sends one GET to it, and the monitor alerts when the GETs stop. Treat the address as a secret. Check: `journalctl -u employee-watch -n 5` shows no `watch_ping_failed`.

### 8.6 Restore the knowledge directory (spec §11.19.9)

Each daily backup also writes `knowledge-<UTC stamp>.tar.gz` (0600) next to the DB backups; the newest 14 are kept, none older than 14 days. Run as root from the admin account; every write happens as `employee`:

```sh
K='<knowledge backup file name, e.g. knowledge-20261124T033012345678Z.tar.gz>'
case "$K" in ''|*/*) echo bad_backup_name >&2; exit 1;; esac
systemctl stop employee.service employee-backup.timer employee-backup.service
cd /opt/employee/app && umask 077
runuser -u employee -- env DATABASE_PATH=/var/lib/employee/employee.db KNOWLEDGE_DIR=/var/lib/employee/knowledge \
  /opt/employee/venv/bin/python -m core.db.backup restore-knowledge "$K"
systemctl start employee.service employee-backup.timer
```

- A restore brings back knowledge entries erased after the archive date. Re-apply those erasures before restarting (spec OQ-13).

### 8.7 Restoring a Hostinger backup (spec §11.19.10)

Hostinger's weekly whole-disk copies include the DB, local backups, knowledge and `/etc/employee/employee.env` (secrets in plaintext). Their retention and region are unknown (OQ-11), so erased data can persist there beyond the 14-day bound. Rotate the three API secrets if such a copy may be exposed.

A Hostinger restore rolls back the whole disk, including `voice_optouts`. Before starting `employee.service`: if the pre-restore host was readable, export its `voice_optouts` first and re-apply them with 8.5; otherwise create the consent-gap marker:

```sh
runuser -u employee -- sh -c 'umask 077; date -u +%Y-%m-%dT%H:%M:%S.000Z > /var/lib/employee/consent_gap'
```

## 9. Checks for a new environment

- No secret value appears in the repository, in logs or in chat. Only names are documented.
- `.env.local` is ignored by git (`tests/test_ignore_files.py`) and no `.env*` file exists under `/opt/employee` (spec §11.18.10).
- Discord tokens are only `DISCORD_BOT_TOKEN_<ID>`, one per persona with its `DISCORD_APP_ID_<ID>`. The plain `DISCORD_BOT_TOKEN` is refused (`use_per_persona_tokens`, spec §12.10). Any other spelling is a defect.

## 10. Company tools (Phase 2A, MCP)

Phase 2A connects ClickUp, GitHub, Google Workspace (Calendar, Drive, Docs, Sheets; no Gmail) and Hostinger through the MCP policy gateway. This section names env variables only. The owner enters every token in `.env.local` (mode 0600). Never paste a token into the repo, a ticket or chat. Owner tasks OWN-01 to OWN-06 are in `docs/plans/2026-11-24-phase2a-plan.md`. The Gate 1 conditions (G040-01 to G040-14) are in `docs/specs/2026-11-24-phase2a-integrations-spec.md`; Gate 2 must pass before release.

### 10.1 Install the pinned servers

Run from the repo root:

```sh
scripts/mcp-install.sh                 # all five services
scripts/mcp-install.sh github clickup  # or any of: github clickup google hostinger search
```

- Needs Python 3.11 or newer (set `PYTHON=/path/to/python3.11` to choose one), `curl`, and `npm` for ClickUp and Hostinger. On Linux, Node (>= 22.13, with npm) comes from `deploy/install.sh` step 1b (`scripts/node-install.sh`, pinned and GPG-verified in `constraints/tools.toml` `[node]`); Debian's Node 20 is not used.
- GitHub's release tarball must match the sha256 pinned in `mcp/github/server.toml`; a mismatch aborts. ClickUp and Hostinger install with `npm ci --ignore-scripts` from their lockfiles, which must match the pinned integrity. Google installs with pip from `requirements.lock`, hash-checked. The script never uses npx, uvx or `@latest`, and installs nothing globally.
- GitHub: if `gh` is installed, the release attestation is verified. If not, the script prints that the attestation was NOT verified, and Gate 2 must verify it.
- Installs go into `mcp/<svc>/` (`bin/`, `node_modules/`, `.venv/`). Run the script again after any pin change.

### 10.2 Env names (names only)

| Service | Env names in `.env.local` | Note |
| :--- | :--- | :--- |
| GitHub | `MCP_GITHUB_TOKEN` | Fine-grained PAT, see 10.3 |
| ClickUp | `MCP_CLICKUP_API_KEY`, `MCP_CLICKUP_TEAM_ID` | API key and team id |
| Google | `MCP_GOOGLE_OAUTH_CLIENT_ID`, `MCP_GOOGLE_OAUTH_CLIENT_SECRET`, `MCP_GOOGLE_USER_EMAIL` | OAuth client, and the dedicated AI account's email |
| Hostinger | `MCP_HOSTINGER_API_TOKEN` | VPS token, see 10.3 |

- The fixed values in each `server.toml` (`GITHUB_TOOLSETS`, `CLICKUP_MCP_MODE`, and the Google paths) are not env names to fill in.
- A server with a missing name is `not_configured`. The bot still starts.
- Each server gets a fresh environment: `PATH`, `HOME`, `SHELL`, `LANG`, `USER`, `LOGNAME`, its fixed values and its own names only.

### 10.3 Least privilege per service

- **GitHub (OWN-01, OQ-1).** Fine-grained PAT with the company organisation as resource owner only, and an expiry of 90 days or less. Grant Contents, Issues and Pull requests read and write, Administration read and write, Actions read, and Metadata read. Do not grant Workflows, Secrets, Webhooks, Members or organisation admin. OQ-1 overrides the "no admin" wording of OWN-01. The central account is an organisation member, never an owner. Repo settings stay `settings` and the gateway refuses them. The server starts with `--lockdown-mode`. If the installed binary rejects that flag, the host marks GitHub `not_configured`.
- **ClickUp (OWN-02, OQ-4).** The central user must be a Member, not Admin or Owner, because the token inherits the user's role. Invite that user only to the agreed spaces. The chosen server has no delete tools for now.
- **Google (OWN-03, OQ-2, D7).** One dedicated Google account for the AI, with 2-step verification on and no admin role. Share only the agreed Drive folders and the agreed calendars with that account. Consent covers Calendar, Drive, Docs and Sheets only, plus openid and email. Gmail is not in scope.
- **Hostinger (OWN-04, OQ-3).** VPS only. Create the token with the smallest scope the panel offers, and note whether billing can be excluded. If it cannot, the gateway's `payment` class is the only block. Never set `API_BASE_URL` or `API_HEADERS`; the host refuses both.

### 10.4 Google login (one time)

```sh
.venv/bin/python -m core.mcp google-auth
```

- The command runs the Google server's login with the same environment the host uses. Sign in with the dedicated AI account and approve the consent screen.
- The server opens the Google sign-in page in your browser and the command waits up to 15 minutes for the saved credentials (callback on `localhost:8000`).
- While the OAuth app is in Testing mode, add the AI account under Google Auth Platform → Audience → Test users first, or Google answers `403 access_denied`. Testing-mode tokens expire after 7 days, so the login repeats weekly until the app is published. Publish it first (Audience → Publish app), then sign in again: an existing sign-in keeps its 7-day limit. When the sign-in dies, the Google tools and the off-host backup (8.5a, `token_refresh_failed`) both stop; the ops watcher reports the backup. To renew it: the command skips the login while a credentials file exists, so run it where the folder is empty (for example the owner's Mac), move the one JSON file to `/var/lib/employee/mcp/google/credentials/` (owner `employee`, 0600, replacing the old file), delete the local copy and restart the bot.
- Tokens are stored in `<data_dir>/mcp/google/credentials`. `<data_dir>` is the folder that holds `DATABASE_PATH`, or `data/` in the repo when it is unset. The command sets the directory to 0700 and each file to 0600. The host refuses to start Google when the owner or the permissions are wrong (`creds_perms`).

### 10.5 Fill tool hashes into policy.toml

Each `mcp/<svc>/policy.toml` gives every tool a class and a `tool_sha256`. An empty hash keeps the tool blocked.

1. Run `.venv/bin/python -m core.mcp dump <svc>` for one of `github`, `clickup`, `google`, `hostinger` or `search`. The server must be installed (10.1) and its names set (10.2). The output has one line per live tool: the server's tool name, the registered name (`mcp_<svc>_<name>`) and the sha256. It prints names and hashes only.
2. Review the tool's class in `policy.toml`. Then copy the sha256 into that tool's `tool_sha256`. Do not add new tool entries: a tool missing from the file stays blocked.
3. Restart the bot. Policies load at startup.
4. Check the result with `/mcp status`.

A tool whose schema or description changes after a server update becomes `changed` and stays blocked until its hash is updated again. The host logs `mcp.tool_changed` and `mcp.tool_unclassified`, and System forwards them to `#bot-log`. A tool whose hash was never filled in is also blocked, and is logged at INFO as `mcp.tool_unpinned`.

### 10.6 Department scopes (`mcp/access.toml`, OWN-05)

- `[services.<svc>] depts` lists the department codes whose head may use that service. Starting map: GitHub DEV and PRD; Hostinger IT; ClickUp and Google all 13 departments in the file.
- A head is allowed only while the setting `approval.head.<code>` names that persona, so `/move`, `/fire` and `/hire` change access. Praw is allowed by id. Team members have no direct access.
- `[scopes.<CODE>]` lists the write targets: `github_repos` (`owner/repo-glob`, owner literal, glob without `/`, for example `acme/dev-*`), `clickup_spaces`, `google_calendars` (never `primary`), `google_folders` and `hostinger_vms` (digits). An empty list means no write for that head on that service.
- Reads are company-wide. Scope limits only writes and deletes. Praw is not scope-checked.
- `github_default_owner` is the owner used for repo create and fork. Empty means heads cannot create or fork repos.
- Every scope list is empty today, so heads have no writes until OWN-05 is filled in.

### 10.7 Status and kill switch

- `/mcp status` (settings channel, approver role) prints one line per service: state, active and blocked tools, restarts, calls in the last 24 h, and unclassified tool names. It never prints env values, tokens or args. States: `running`, `starting`, `down`, `stopped`, `disabled`, `not_configured`.
- Kill switch: `/setting set mcp.enabled off` (settings channel). Every MCP call is then refused with `mcp_disabled`, and approved calls are refused at replay. Turn it back on with `on`. The default is `on`.

### 10.8 Rate limits

| Setting | Default | Range | Counts |
| :--- | :--- | :--- | :--- |
| `mcp.calls_per_min` | 20 | 1 to 120 | calls per persona per service, per minute |
| `mcp.writes_per_min` | 6 | 1 to 60 | write and delete calls per persona per service, per minute |
| `mcp.calls_per_day` | 500 | 10 to 5000 | calls per persona, over the last 24 h |

- Set them in the settings channel, for example `/setting set mcp.calls_per_min 30`.
- Per server, `rate_per_min` in `mcp/<svc>/server.toml` caps all personas together: GitHub 60, ClickUp 30, Google 60, Hostinger 20, Search 10.
- Fixed in code, not a setting: 40 calls per agent run. Refused attempts count toward every limit.
- After a `rate_limited` refusal, further refusals for that persona within the same minute are logged but not audited.

### 10.9 Web search (SearXNG, TASK-074)

The `search` service gives every persona one read tool, `web_search`, answered by a self-hosted SearXNG on `127.0.0.1:18888`. There is no key and no paid API. Page text is read with the existing `analysis_link` tool (needs `tools.link.enabled=on`). Spec: `docs/specs/2026-12-01-search-mcp-spec.md`; Gate 1: `docs/security/2026-12-01-gate1-search-mcp.md`.

1. Sign-off before enabling: queries reach Google, Bing, DuckDuckGo and Brave from the host IP (R-S1). Detected secrets are refused. Company data, names and other PII in a query are not.
2. Install the MCP venv: `scripts/mcp-install.sh search` (hashed wheels only). Pin the tool: `.venv/bin/python -m core.mcp dump search`, compare the hash with `mcp/search/policy.toml`, restart the bot.
3. Mac: run SearXNG as in [local-dev.md](local-dev.md#web-search-searxng).
4. VPS: `deploy/install.sh` step 7b installs `/opt/searxng` (commit from `deploy/searxng/PIN`, checked with `git rev-parse HEAD`), a venv from `deploy/searxng/requirements.lock`, `/etc/searxng/settings.yml` and `/etc/searxng/searxng.env` (`SEARXNG_SECRET`, 0640 root:searxng, generated once; an empty or short secret aborts) and `searxng.service`. The unit is installed, not started. Scan both venvs (`mcp/search/.venv` and `/opt/searxng/venv`) with grype, including the positive control; an unpatched HIGH or CRITICAL blocks enabling. Then `systemctl enable --now searxng`. On Linux the MCP stays `not_configured: sandbox_unavailable` until TASK-075 (Linux sandbox) lands.
5. Limits: `rate_per_min = 10` in `mcp/search/server.toml` counts all personas together, so one persona can use the minute for everyone. Per persona, `mcp.calls_per_min` applies; 40 calls per run.
6. Re-pinning SearXNG: new full SHA in `PIN`, regenerate `requirements.lock`, scan, Gate 2.
7. Wikipedia is not enabled: its engine needs `general.contact_url`, which goes into its User-Agent. Add your own contact in `deploy/searxng/settings.yml` and the engine to `keep_only` if you want it.

## 11. Self-built artifacts (Phase 2B, v0.5.0)

Agents can ask for a skill, a tool, an MCP server or a plugin. An Agent SDK worker builds it inside the macOS sandbox, and a human approves it on an HQ card before anything runs. This section names env variables and settings only. Owner tasks and the test plan are in `docs/plans/2026-11-25-phase2b-plan.md`. The Gate 1 and Gate 2 reports are in `docs/security/2026-11-25-gate1-task050.md` and `docs/security/2026-11-25-gate2-task050.md`.

### 11.1 Install the worker

Run from the repo root:

```sh
scripts/artifact-worker-install.sh
```

- Needs Python 3.11 or newer (set `PYTHON=/path/to/python3.11` to choose one). It creates the worker venv and installs `constraints/artifact-worker.lock` with `--require-hashes`.
- The venv must hold `claude-agent-sdk` 0.2.188, and its bundled CLI must match the sha256 pinned in `constraints/artifact-worker.toml`.
- Only `darwin_arm64` has a pin today. The other platforms have empty pins, so they fail closed (`worker_pin_mismatch`). When a platform has no pin, the script prints the computed value and stops. Review the CLI, then commit that value to the TOML file.
- The build job refuses to start on anything but macOS (`sandbox_unavailable`).

### 11.2 Env names (names only)

| Name | Default | Note |
| :--- | :--- | :--- |
| `ARTIFACT_WORKER_ANTHROPIC_KEY` | falls back to `ANTHROPIC_API_KEY` | Use a separate workspace key for builds, so build spend stays apart (OWN-01) |
| `ARTIFACT_WORKER_MODEL` | `claude-opus-5-6` | Model id for the worker. Its price comes from the budget table |
| `ARTIFACT_WORKER_VENV` | `<repo>/.venv-artifact-worker` | Path of the worker venv |

- An artifact that needs a secret reads it through a name of the form `ART_<NAME>_<KEY>` in `.env.local`. The card shows the name only. A value equal to a core secret (`MCP_*`, `DISCORD_BOT_TOKEN*`, `ANTHROPIC_API_KEY`, `ARTIFACT_WORKER_ANTHROPIC_KEY`) is refused (`secret_reuse`).
- The sandboxed worker never sees the model key. A local forwarder adds it to each model request.

### 11.3 Settings

| Setting | Default | Range | Meaning |
| :--- | :--- | :--- | :--- |
| `artifact.enabled` | `on` | `on` or `off` | Switch for the artifact feature |
| `artifact.build_timeout_s` | 1800 | 600 to 3600 | Wall-clock limit for one build |
| `artifact.worker_max_turns` | 60 | 5 to 200 | Agent turns for one build |

- Set them in the settings channel, for example `/setting set artifact.build_timeout_s 1800`.
- There are no per-build or per-day cost caps. Spend is metered under the purpose `artifact_build` and watched by the loop breaker (section 13.z). The model proxy rejects a request with `max_tokens` above 128000 and more than 60 requests per minute.

### 11.4 Approve and manage artifacts

- Each finished build posts an `artifact_enable` card to HQ approvals. The card shows the hash, the hosts, the secret names and the allow-list. Only humans decide. An agent cannot.
- `/artifact narrow` changes a pending card only, one change per call. It can remove a host, a secret, or a role from the allow-list, or move a tool to a more gated class. It never widens access. A stale card is refused.
- Run the `/artifact` commands in the settings channel as an approver:
  - `/artifact list` and `/artifact show` read the state.
  - `/artifact enable` and `/artifact disable` change an approved artifact.
  - `/artifact delete` archives it and keeps the files.
- An artifact that changes on disk is disabled (`artifact.changed`).

### 11.5 Known limits

- Linux sandbox (TASK-075): a bubblewrap backend is built and stays off until the VPS probe log passes. `deploy/install.sh` installs `bubblewrap` and `procps` (its `PKGS` line); deploy the VPS with `--dedicated-host` (owner decision S2). Run the probe list in `docs/security/2026-12-01-gate2-linux-sandbox.md` §6 before enabling. Until then builds and code artifacts are refused (`sandbox_unavailable`).
- ClickUp is on since v0.5.0: `@modelcontextprotocol/sdk` is overridden to 1.32.2, and one high advisory remains (zod 3.x memory exhaustion, no 3.x fix), contained by the sandbox. Set `enabled = false` in `mcp/clickup/server.toml` to turn it off.
- Open Gate 2 finding G2-01: a sandboxed MCP child can outlive close or disable. Read the Gate 2 report §5 before you enable an MCP artifact.

## 12. Code tasks (Phase 3)

A DEV persona can ask for a change to a company GitHub repo. A sandboxed worker edits a shallow clone and runs the tests. The bot commits the change to an `ai/ct-…` branch and opens a pull request. A human reviews and merges it. The feature ships **off** (`code.enabled` seeds `off`). Turn it on only after §12.1 is signed. Spec: `docs/specs/2026-11-29-phase3-code-spec.md`. Gates: `docs/security/2026-11-29-gate1-task060.md` and `docs/security/2026-11-29-gate2-task060.md`. This section names env variables and settings only.

### 12.1 Pre-enable checklist

Do not set `code.enabled` to `on` until every line is signed. Lines marked *required* come from the security gates. A *recommended* line may stay unsigned only with a reason written beside it.

| # | Check (owner signs each line) | How to verify | Sign-off |
| :--- | :--- | :--- | :--- |
| 1 | *Required.* Git is at or above the floor. | `git --version`. Accepted: 2.50.2, 2.51.3, 2.52.1, 2.53.1, 2.54.1, 2.55.1, 2.56.1, or a later series. Below 2.50 is refused (`not_configured`). Gate 2 saw 2.56.1 locally. | Checked 2026-12-24: 2.56.1 on the VPS |
| 2 | *Required.* Worker venv installed. | Run `scripts/artifact-worker-install.sh` from the repo root (§11.1). Shared with 2B. Build and code tasks run on macOS and on Linux (bwrap sandbox, TASK-075); the Linux pin was added 2026-12-04 (TASK-084). | Checked 2026-12-24 |
| 3 | *Required.* `CODE_COMMIT_EMAIL` set in `.env.local`. | Use the noreply address of the GitHub account that owns `MCP_GITHUB_TOKEN` (spec §0). It is not a secret. Empty gives `not_configured`. | Checked 2026-12-24 |
| 4 | *Required.* `mcp/access.toml` scope set. | `github_default_owner = "Lab-Work-Space"` and `[scopes.DEV]` with `github_repos = []` (owner 2026-12-24: the `ai-sandbox` repo is gone, so the DEV head can write to no repo; the free plan has no rulesets on private repos, so add a repo only after line 5 holds for it). Praw is not limited by this scope. Check `/mcp status` shows GitHub running. | Checked 2026-12-24: `[]` live |
| 5 | *Required.* Org ruleset protects the default branch of every in-scope repo (OQ-9). | In the org rules settings, block direct pushes and deletion of the default branch for every repo that code tasks can reach. Until this exists, R-6 applies. | **Not met for two private repos; risk accepted** by the owner, 2026-12-24 (note below) |
| 6 | *Required.* Org default `GITHUB_TOKEN` permission is read-only (G060-03). | Check the org Actions settings. | Checked 2026-12-24 |
| 7 | *Required.* Per repo: secrets used by `push` or `pull_request` workflows are moved to environments with required reviewers, or the repo stays out of real use (G060-03; clears R-2). | `branches-ignore: ['ai/**']` on `push` does not cover `pull_request`. Check each repo that has workflows using secrets. | Checked 2026-12-24: no secrets in `push` or `pull_request` workflows (note below) |
| 8 | *Recommended.* Fine-grained `MCP_GITHUB_TOKEN` with an expiry, limited to the repos in use (C-3). | Under R-0 any same-uid process can read the PAT from the github MCP server's environment, so a short expiry and a narrow repo list limit the damage. | Checked 2026-12-24: fine-grained, expires 2027-03-22 |
| 9 | *Required.* One `-m core` process runs, started after the latest release. | `pgrep -af 'python.*-m core'` prints one line. Gate 2 closed C-2 with one instance. | Checked 2026-12-24: one process |
| 10 | *Required.* No leftover sandboxed process from earlier runs. | Use `pgrep -af` on the worker venv and MCP paths. Stop any leftover before enabling (Gate 2 G2T060-03). | Checked 2026-12-24: none |
| 11 | *Required.* P-CT6 run and recorded. | github-mcp-server results match the code: `create_pull_request` returns the number and `html_url`; `pull_request_read` accepts `get`, `get_review_comments` and `get_comments`; `list_pull_requests` honours the `head` filter. Record the run in a test report. | Checked 2026-12-24: run in the live smoke of 2026-11-29 (`docs/plans/2026-11-29-phase3a-dod.md`); the `head` filter was not recorded separately |
| 12 | *Required.* P-CT7 canary run and recorded. | A canary repo with a `CLAUDE.md` and a `.claude/settings.json` hook: neither reaches the worker (`setting_sources=[]`). Record the run in a test report. Run on the VPS 2026-12-24: PASS (`docs/test-reports/2026-12-24-p-ct7-canary.md`). | Checked 2026-12-24: PASS |
| 13 | *Required.* Settings and limits read. | `/setting view` shows the values in §12.3. `code.enabled` stays `off` until this line is signed. | Owner / 2026-12-24 |
| 14 | *Required.* Off switch understood. | §12.5. | Owner / 2026-12-24 |
| 15 | *Required.* Residuals R-0 to R-6 and G060-11 read and accepted. | §12.6. | Owner / 2026-12-24 |

Notes on the 2026-12-24 sign-off:

- The owner accepted lines 13 to 15 directly. Lines marked "Checked" were verified on the VPS and on GitHub by the assistant; the owner signs them by merging the PR that added this note.
- Line 5: `Lab-Work-Space/Assistant` has the ruleset. `MCP_GITHUB_TOKEN` can also write to two private repos, where the free plan has no rulesets. The owner keeps both and accepts R-6 for them. To close it, remove them from the token or move to a plan with rulesets.
- Line 7: only this repo has workflows. `self-classify.yml` runs on `pull_request_target` and reads the merge app's key from the environment `self-merge`, which is limited to `master` and has no required reviewers.
- `code.enabled` has been `on` since 2026-11-29, before this sign-off.

After every line is signed, run `/setting set code.enabled on` in the settings channel.

### 12.2 Env names (names only)

| Name | Note |
| :--- | :--- |
| `MCP_GITHUB_TOKEN` | The GitHub PAT (§10.2). The host uses it for git and for the GitHub MCP server. The job never receives it. |
| `CODE_COMMIT_EMAIL` | Commit author email. Not a secret. Empty gives `not_configured`. |
| `ARTIFACT_WORKER_ANTHROPIC_KEY` | Falls back to `ANTHROPIC_API_KEY`. Shared with 2B (§11.2). |
| `ARTIFACT_WORKER_MODEL`, `ARTIFACT_WORKER_VENV` | Shared with 2B (§11.2). The worker pin file is the same. |

- The job receives its secrets on stdin, not in its environment (spec §0.1).

### 12.3 Settings and limits

| Setting | Default | Range | Meaning |
| :--- | :--- | :--- | :--- |
| `code.enabled` | `off` | `on` or `off` | Master switch. Checked when the tool is called; `off` refuses with `code_disabled` |
| `code.task_timeout_s` | 2400 | 900 to 3600 | Wall-clock limit for one run |
| `code.worker_max_turns` | 80 | 5 to 200 | Agent turns for one run |
| `code.workspace_max_mb` | 1500 | 50 to 2000 | Workspace size limit (500 was too small for the Assistant repo plus the worker venv, VPS 2026-12-04) |

- Set them in the settings channel, for example `/setting set code.task_timeout_s 2400`.
- There is no cost cap per run. The daily ceiling `spend.daily_ceiling_cents` (section 13) only refuses new requests from non-Founder humans; it does not stop a running code task, and it does not apply to Founders or to tasks the bot starts itself. Spend is metered under the purpose `code_task`, charged to the requester and watched by the loop breaker (section 13.z).
- Fixed limits, not settings: files ≤ 300, ≤ 1 MiB each, ≤ 5 MiB in total (spec §6). Clone concurrency is 2.

### 12.4 Usage: who starts a task, the pull request and merge

- **Who can start a task:** the DEV personas Tek (`tek`), Bank (`bank`), Fon (`fon`), Qin (`qin`), Dew (`dew`) and Anan (`anan`). Praw (`praw`) is exempt from the department check. Any other persona gets `not_allowed`.
- **Start:** in a Discord thread, ask a DEV persona for a change. Name the repo (a name under the default owner, never `owner/repo`) and the goal (10 to 4000 characters). The persona calls `code_task`.
- **Follow-up:** ask the persona to continue by task id `CT-<DEPT>-NNNN`. The call carries `task=CT-…` and no repo or base. The default goal is "Address the latest pull request review comments." A follow-up works on a task that is `open`, `failed` or `swept`. A task that is `cloning`, `running` or `shipping` is busy. A task that is `closed` or `cancelled` is closed.
- **The pull request:** title `[AI] <title>`, branch `ai/ct-<dept>-<NNNN>-<slug>`, the requested base, not a draft. The body holds the marker `<!-- code-task: CT-… -->`, a Summary marked "written by the AI worker, unverified", the Goal, Tests marked "reported by the worker", a "Needs human attention" list and the footer "A human must review and merge; the AI cannot merge." The thread gets `CT-…: PR #n <url>` and the worker-reported test result.
- **Commands** (settings channel, approver only, ephemeral replies):
  - `/code list` shows the newest 20 tasks.
  - `/code show CT-…` shows the status and errors. It never shows the goal or the summary.
  - `/code cancel CT-…` works in `cloning`, `running`, `open`, `failed` and `swept`. It is refused while `shipping`. The PR is left for humans.
- **Merge:** a human merges on GitHub. `merge_pull_request` is irreversible, so an agent request to merge becomes an HQ approval card, and nothing merges without a human decision. The code task flow never merges.
- Worker text is untrusted. Read the diff yourself. Tests are reported by the worker and the host does not verify them.

### 12.5 Turn it off

- Run `/setting set code.enabled off` in the settings channel. New `code_task` calls are refused with `code_disabled`, and the tool is no longer offered.
- The switch does not stop running tasks. Stop one with `/code cancel CT-…`.
- To cut all GitHub access at once, set `mcp.enabled` to `off` (§10.7).

### 12.6 Accepted residuals

Owner-accepted or carried, from spec §6 and the Gate 1 report §7.5.

- **R-0** (owner-accepted, §0.1): secrets in the exec env of third-party MCP children (github, clickup, hostinger, google) and of artifact children are readable by any same-uid process. For code tasks this includes the push PAT (C-3). The job does not receive the PAT, but a compromised job could read it. The uid split is the upgrade path (VPS phase).
- **R-1:** human PR review is the gate against malicious code.
- **R-2:** `push` and `pull_request` workflows run worker-changed code with repo secrets until §12.1 line 7 is done.
- **R-3:** private repo source is readable in the sandbox. An install script can `npm publish` through CONNECT to `registry.npmjs.org`.
- **R-4:** process listing and metadata leaks.
- **R-5:** `setsid` survivors keep write access to the children of `src`, `home` and `tmp`. They cannot rename or replace those directories. Host git runs on the parked `<CODE>.wt`, which no sandbox can write (G2T060-01). Between jobs `src` is back under their reach, so line 10 (stop leftovers) still matters.
- **R-6:** until an org ruleset exists (§12.1 line 5), the host refspec rules and the four irreversible GitHub tools are the only default-branch protection. Accepted by the owner on 2026-12-24 for the two private repos the token reaches (§12.1 notes).
- **G060-11**: accepted for `["*"]`, then narrowed by the owner to `["ai-sandbox"]`, and to `[]` on 2026-12-24 (§12.1 line 4). Setting `["*"]` again re-opens org-wide DEV writes.

### 12.7 Self-change prerequisites and probes (TASK-088)

The bot can change its own code (`target:"self"`): a fork `Labworkspace309/Assistant`, a PR into `Lab-Work-Space/Assistant`, a classifier workflow and a merge under Founder and CODEOWNERS control. Both switches seed `off` (`code.self_enabled` for self tasks, `tools.self.enabled` for self tools); on the live VPS both are `on` since 2026-12-22 after the sign-off below. Spec: `docs/specs/2026-12-20-self-change-spec.md` (§3.9, §5.3, §5.6, §5.6b). Plan: `docs/plans/2026-12-20-task088-self-change-plan.md` (§5, §6). Gate 1: `docs/security/2026-12-20-gate1-task088-self-change.md`. Self tools and the self worker run on Linux only; on macOS a self task gives `not_configured` and a self tool gives `sandbox_unavailable`. On a new install, do not set either switch to `on` until every step below is done and probes P-SC1..P-SC12 pass. Names only; never write a token value anywhere.

#### O-1 Fork, tokens, account hygiene

1. Fork `Lab-Work-Space/Assistant` to `Labworkspace309/Assistant`. Settings: Actions disabled, no collaborators, no deploy keys (G1T088-13).
2. Create three **fine-grained** tokens (each starts with `github_pat_`; give each an expiry):
   - Token A `SELF_FORK_TOKEN`: repository `Labworkspace309/Assistant` only, Contents read and write. No Workflows permission (a fork push that touches a workflow is refused by design).
   - Token C `SELF_PR_TOKEN`: created while logged in as `Labworkspace309`, so the PR author is the bot. Pull requests read and write, Contents read, on `Lab-Work-Space/Assistant`.
   - Token B `MCP_GITHUB_TOKEN`: the existing github MCP token (§10.2). With `code.self_enabled` on it must also be a `github_pat_` token.
3. Put A and C in `.env.local` (dev) and `/etc/employee/employee.env` (VPS). Check on **both** the dev Mac and the VPS: each token works, and a classic PAT gives 401 (the VPS token was never checked). Anything not starting with `github_pat_` gives `not_configured`.
4. Account hygiene for `Labworkspace309`, on GitHub and on every host: list and remove SSH keys, other PATs, OAuth and App authorisations, and `gh` CLI logins (`gh auth status` on each host).

#### O-2 GitHub App, environment, event policy

5. Create a GitHub App and install it on `Lab-Work-Space/Assistant` only. It must not be a ruleset bypass actor (G1R2-06).
6. Environment `self-merge` on the upstream repo: deployment branches `master` only. Secrets `SELF_APP_CLIENT_ID` and `SELF_APP_PRIVATE_KEY` live here and nowhere else. Only job `act` of `self-classify.yml` uses it. `master` must be the default branch.
7. Set `SELF_APP_SLUG` (the App slug) and `SELF_APP_BOT_ID` in the bot env (not secrets). `SELF_APP_BOT_ID` is the numeric `id` returned by `GET /users/<slug>%5Bbot%5D`. It is not the App id, the client id or the installation id. A wrong value silently makes every PR a founder PR; unset or invalid gives `not_configured` (G1R2-09).
8. Actions event policy (G1R2-04): the repo is public, so GitHub blocks `pull_request_target` unless a policy allows it. Allow `pull_request_target` **only** for the file `.github/workflows/self-classify.yml`. No actor allowlist (it would drop a Founder's `edited` run and its undo). Without the policy the classifier never runs and PRs wait. Removing the policy is not a stop: a PR already approved with auto-merge on still merges.

#### O-3 Account role and ruleset

9. `Labworkspace309` is a repo collaborator with **triage**, not write; org role `member`; the organisation's base permission is Read; no team grants it write, maintain or admin (P-SC3 proves this). GitHub uses the highest permission an account has. Until the steps of "Before automatic merge of fixes" below are done, the account may still have write; no file may lose its CODEOWNERS owner while it does.
10. `.github/CODEOWNERS` (T88-32, a Founder PR) is on `master` (G1T088-04).
11. Ruleset `master-protection`: 1 required approval; dismiss stale approvals on new push; require approval of the last push; `require_code_owner_review: true`; required status check `test` **pinned to the GitHub Actions integration**, not "any source" (G1T088-13; P-SC11 proves it). Keep the job name `test` in `ci.yml`.
12. Bypass actor with `bypass_mode: pull_request`, added **only after P-SC3 passes**. Admins then cannot push to master, force-push or delete it (G1T088-14).

#### Before automatic merge of fixes (TASK-099)

`fixes.auto_merge` is `off` and the repository variable `FIX_AUTO` is unset or `off`. The classifier answers `auto` for a fix only while `FIX_AUTO` is exactly `on`, and no fix merges by itself while its files still have a Founder owner. Do these in order (spec `docs/specs/2026-12-27-fix-from-logs-spec.md` 12.4).

Before the last change (the CODEOWNERS lines without owner) is merged:

0. The main branch of TASK-099 part 2 is merged and installed by hand: without it neither `FIX_AUTO` nor the rules exist. Then create `FIX_AUTO` as a repository variable with the value `off` (Settings, Secrets and variables, Actions, Variables). While it is unset, an organisation variable of the same name would count. Whoever has write can probably change it, so it is a real switch only after step 1.
1. Organisation: set the base permission from Write to **Read**. First give explicit write to people who need it on other repositories.
2. Set the bot account to **Triage** on this repository. It is a member, not an owner, and in no team with write. Then probe A-11: token C opens a PR from the fork, edits its body and closes it. If it fails, stop.
3. Remove every App with write on contents or pull requests here except the classifier App: uninstall it and delete its private keys in the App's settings. Deleting a key file alone is not enough.
4. Read back and record all accounts and teams with their effective role, and all installed Apps with their permissions. Only the two Founders and the classifier App have write.
5. Read back the ruleset: 1 approval, code-owner review, stale approvals dismissed, approval of the last push, check `test` pinned to GitHub Actions, no App in the bypass list.

Then merge the last change and deploy it by hand (`.github/` is a held path). Before `FIX_AUTO` and `fixes.auto_merge` go on:

6. `codeowners/errors` is empty; P-SC3b steps 1, 2, 5 and 6 pass with the new file.
7. One real fix has gone through a Founder's merge and is live. Probes A-2 and A-4 are recorded.
8. Probe A-7 with a throwaway PR: arm it, remove the marker while CI runs, note how long GitHub needs to disarm it, and check that `auto_merge.enabled_by` names the App while it is armed (the bot closes a stripped PR by that field). Repeat with a push after the approval. Neither may merge.
9. Check that findings G2T099B-10 and 11 (`docs/security/2026-12-27-gate2-task099-pr2.md`) are closed in the installed code. Set `FIX_AUTO` to `on`, then `/setting set fixes.auto_merge on`.

To stop: set `FIX_AUTO` to anything else (it does not reach a PR that is already armed) and `fixes.auto_merge` off (the bot strips the marker, and closes a PR that stays armed).

A test of an automatic fix is written by a model and read by nobody. On a Mac, run the suite with `--ignore=tests/fixes`.

#### O-4 Repo settings and labels

13. Repo setting `allow_auto_merge` on. The classifier reads it in `act`; not exactly `true` or missing means off and every open PR waits.
14. Labels `self:auto` and `self:founder` exist.

#### O-5 Linux host

15. A Linux host with bwrap (the VPS or the CI runner), with the self-tool code deployed. `ci.yml` already installs bwrap 0.12.0 and runs `pytest -rs`, so no `ci.yml` change is needed: P-SC9 only needs a CI run to show the sandbox core test is passed and not skipped. If it shows as skipped, fix `ci.yml` (a held path, manual deploy) then.

#### O-6 Manual VPS deploy of held paths

Auto-deploy holds `deploy/`, `.github/`, `core/migration/versions/` and `mcp/**` (plan §5). Self-change touches these: `core/migration/versions/0016_self_change.sql`, `.github/scripts/self_classify.py`, `.github/workflows/self-classify.yml`, `.github/CODEOWNERS`, `deploy/autodeploy.py`, `deploy/install.sh`. After the human merge, deploy by hand as in §8.2 (the restart runs the migration; rollback is the pre-deploy DB backup). Ship all held paths first, then the code PR, so new code never meets the old schema.

Deploy status file (T88-34, read by the watcher): `/var/lib/employee-deploy-status/deploy-status.json`, written by the deployer. The directory is root-owned 0755 and the file is 0644; the bot only reads it. Fields are fixed tokens: `sha`, `outcome` (`deployed`, `rolled_back`, `paused`, `failed`), `reason`, `ts`. A missing file gives reason `unknown`. `install.sh` does not create the directory; the deployer (root) creates it on its first status write, so it appears after the first deploy event.

#### Emergency stops

Three stops, each leaves a clean auto PR unmerged (P-SC10). The Actions-approval setting is **not** a stop, because it does not govern App approvals.

1. Turn `allow_auto_merge` off on the repo (the classifier then gives `pending`).
2. Disable the `self-classify` workflow.
3. Suspend the App installation.

Also: `/setting set code.self_enabled off` strips the marker from every open self PR (the next classifier run gives founder plus undo). `/setting set tools.self.enabled off` removes every `self_*` tool from the offer and refuses calls already offered. Revoke tokens A and C on GitHub to cut host access (HQ message S15). Undo of a control (event policy, bypass actor, role, CODEOWNERS) is in spec §3.8; set `code.self_enabled` off before reducing any of them.

#### Probes (run before Gate 2)

| Probe | What it proves |
| :--- | :--- |
| P-SC1 (run first) | Token C opens a PR with head `Labworkspace309:<branch>` at the triage role. Fine-grained PATs may fail here; a failure stops the feature (no fallback approved). |
| P-SC2 | End to end on a throwaway self tool: an App approval counts, auto-merge fires after `test`, the push run on master passes, auto-deploy ships it. Re-run after P-SC3b. |
| P-SC3 | `collaborators/Labworkspace309/permission` has `role_name` `triage` (documented, not probed); role `member`; ruleset read-back shows `bypass_mode: pull_request` and no App in the bypass list; tokens A, B, C cannot merge, approve, push master or edit the ruleset. |
| P-SC3b | CODEOWNERS works (six steps): `codeowners/errors` is empty; a `core/` fork PR approved by the account stays BLOCKED until a Founder approves; a zone-only PR is mergeable (documented residual); App approval still satisfies the rule on a bot PR; a rename `core/a.py` to `tools/self/x/tool.py` stays BLOCKED; a PR editing `.github/CODEOWNERS` needs a Founder. If step 1, 2, 4, 5 or 6 fails the control is absent and the feature stays off. |
| P-SC3c | Token C gets 403 on merge and cannot enable auto-merge. |
| P-SC4 | A PR that edits `self-classify.yml` is judged by master's copy and gets `self:founder`. |
| P-SC5 | Linux only: a planted env value is not read by a self tool (procargs canary); stress (3 GB allocate, 100 x 16 MB writes, fork loop, and the combined cases of G2T088-02: fork to the nproc cap with each child allocating up to RLIMIT_AS, and each child filling `memfd_create` files to fsize x nofile, run while both job slots are busy) leaves the bot healthy and the data disk unchanged. Gate 2 Re-check 2 (§11.4 of the TASK-088 Gate 2 report) adds the cgroup steps, run as the unit user under the deployed full unit. On macOS it asserts the refusal. |
| P-SC6 | Token A reads the public upstream; a depth-1 push to an unsynced fork works or fails cleanly; `merge-upstream` works or fails cleanly. |
| P-SC7 | From the VPS the unauthenticated runs API and token C `compare` work within rate limits. |
| P-SC8 | The App dismisses its own review and disables auto-merge; labels, comments and approvals work with the App token; the `self-merge` branch policy admits `pull_request_target`; fork-PR `ci.yml` runs without manual approval; `enablePullRequestAutoMerge` accepts `expectedHeadOid`. Re-check 2: the event-policy read-back shows only `self-classify.yml`, a bot PR gets a run, a second `pull_request_target` workflow is blocked; a forced `decide` failure dismisses an App approval; re-running `act` alone adds no approval. |
| P-SC9 | CI bwrap is available, so the core test fails rather than skips. |
| P-SC10 | Each of the three stops leaves a clean auto PR unmerged, including `allow_auto_merge` missing from `GET /repos`; the field is present for the App token; with the event policy removed an unapproved auto PR gets no run. Record the exact clean-status error text as the test fixture. |
| P-SC11 | A `test` check created in the fork does not satisfy the upstream ruleset. |
| P-SC12 | After the fork branch is deleted, the closed PR cannot be reopened. |

#### Open security notes (Gate 1 Re-check 2)

- Re-running only `act` is not a way to approve: it runs the undo when `GITHUB_RUN_ATTEMPT` is not `1`. Recovery is a new PR event, never a re-run (G1R2-02).
- A write holder (the `Labworkspace309` web session too, for as long as it has write) can still merge PRs whose rules pass, enable auto-merge, edit foreign PR bodies and push non-master branches (residual, not detected; spec §3.9). An approval by that account counts only on zone-only PRs (`tools/self/*/{manifest.toml,tool.py,cases.json}`).
- GitHub behaviour on `pull_request_target` in public repos, the event policy and environment rules comes from changelog pages read by a summariser. Treat it as unproven until P-SC8 (a)-(c) and P-SC10 pass.
- Without the event policy the classifier never runs; with it removed, an already approved PR with auto-merge on still merges. Use the three stops.

**Signed by the owner 2026-12-23** (recorded from the owner's chat confirmation; the repo holds no signature). Accepted, not run:
1. P-SC3b step 2, Founder half: a Founder approval that unblocks a bot `core/` PR.
2. P-SC8 forced classifier `decide` failure on GitHub (covered by unit tests).
3. P-SC10 removal of the event policy.

Also accepted on 2026-12-23: residual G-4. Two colluding staff, or one person with two Discord accounts, can corroborate a gap and get a non-Founder gap's tool auto-merged. Keeping guild membership clean is the owner's job. Evidence: `docs/test-reports/2026-12-23-task088-089-live-probes.md`.

### 12.8 Self-change and self-grow (TASK-088, TASK-089; released 2026-12-23 on master `0805b02`, switches on)

Owner steps for the two self features. Current state (2026-12-23): released and deployed (master `0805b02`); `code.enabled`, `tools.self.enabled`, `code.self_enabled` and `growth.self_grow.enabled` are **on**. Only a Founder sets a switch (Founder role, or `OWNER_DISCORD_USER_ID`). Off and reset stay with the approver.

Emergency stop, in the settings channel: `/setting set code.self_enabled off` and `/setting set growth.self_grow.enabled off` (also `/setting set tools.self.enabled off`). Stopping `code.self_enabled` strips the marker from open self PRs; see §12.7 "Emergency stops".

| Switch | Seed | What it turns on |
| :--- | :--- | :--- |
| `code.self_enabled` | `off` | The self target for code tasks: the bot changes its own code and opens a pull request from its fork (TASK-088). |
| `growth.self_grow.enabled` | `off` | The daily grow run that builds fixes and tools from recorded gaps (TASK-089). |
| `tools.self.enabled` | `off` | Self-built tools under `tools/self/<name>/` (Founder-named). |

`growth.self_grow.hour` (seed `3`) sets the local hour of the daily grow run. It logs `growth.self_grow.started`, `.done` and `.skipped`.

**Gap commands and tool.** `/gap list` shows capability gaps (any member in their department channel, or a Founder). `/gap build`, `/gap ungroup` and `/gap dismiss` are Founder only. `/gap build` is two steps: the bot attaches the goal as `goal.txt` with a confirm code, the Founder reads it, then runs `/gap build id:<id> confirm:<code>`. `gap_report` is the agent tool that records a gap. Every persona has it, and it is untainted.

**Caps (code constants).** Gaps: 10 per person per day; 200 per day for gap rows with a human id; 50 per day for rows without one (`core/growth/gaps.py:19-20`). Self target: 3 open self tasks and 10 per day (`core/code/service.py:52`). A refusal returns `gap_rate`, `self_limit_open` or `self_limit_day`.

**Release order (held paths; manual VPS deploy, autodeploy does not run them).**
1. Take a DB backup.
2. Run `/opt/employee/venv/bin/python -m core.migration` by hand. Migration 0016 (TASK-088) applies first, then 0017 (TASK-089). Both must apply before any code that uses them runs.
3. Install the unit file `deploy/employee.service` and the code together, then restart.
4. Both switches are on since 2026-12-23 (owner decision after G-1 and G-2 below were met). To stop, use the emergency stop lines in §12.8.

Rollback is forward-only: restore the pre-deploy backup (`docs/specs/2026-12-20-self-change-spec.md` §5.2, `docs/specs/2026-12-21-self-grow-spec.md` §5.2).

**Concurrency and memory.** `JOB_MAX_CONCURRENCY` defaults to `1`. The unit sets `MemoryMax=2600M`. The bot refuses to start (`bounds:MEMORY_MAX`) when `512 + JOB_MAX_CONCURRENCY x JOB_MEMORY_LIMIT_MB + 2 x 256` MiB is above `MemoryMax`. With `2` and the default 1024 MB per job that is 3072 MiB, so the bot refuses to start. Keep `1` unless MemoryMax is raised (owner decision 2026-12-21). The check only runs under a cgroup v2 memory limit (`core/config.py:191-200`).

**Owner prerequisites.** O-1..O-6 in §12.7 are unchanged. Two more apply to the self-grow switch:
- G-1: TASK-088 O-1..O-6 are done and TASK-088 is released, including the VPS deploy of 0016.
- G-2: the manual VPS deploy of 0017 is done before the switch is turned on.
- Status 2026-12-23: G-1 and G-2 are met (0017 deployed at `3ad191a` on 2026-12-22; released `0805b02` on 2026-12-23).

Source: `docs/plans/2026-12-21-task089-self-grow-plan.md` §9.

**User-visible changes from the red-team fixes.**
- **Tainted runs refuse MCP writes.** A run that read outside content (a web page, an attachment, ClickUp, Drive or Docs content, MCP results) can call only read tools through MCP. Other calls return `tainted_run`. Ask again in a new message. Exception: ClickUp `updateTask` is allowed when the task id is in the human's own message (`core/mcp/gateway.py:307-315`).
- **Artifact builds: 3 per requester per day** (counting every row, success or not). This reverses the TASK-067 "no daily cap" note (`core/artifacts/service.py:34`).
- **Approver role name.** With `APPROVER_ROLE_ID` unset, `APPROVER_ROLE_NAME` (default `AI-Admin`) must match exactly one role on the server. Otherwise the bot refuses intake with `approver_role_invalid`. Set `APPROVER_ROLE_ID` to avoid the name rule.
- **MCP line cap.** One line over 4 MiB ends the MCP session and kills the child process (`core/mcp/host.py:50-52`). The restart behaviour after that was not traced in this run.
- **Praw lesson cards are owner-only.** Only the owner approves or rejects them (`core/approvals/service.py:339-342`). `screen_capture` cards are owner-only too.
- **Gap caps:** 200 per day with a human id, 50 per day without one, 10 per person per day.

## 13. Round 2-3 tools (Phase 3B)

Browser, music and security tools need pinned downloads that are not in the main venv. Run from the repo root (macOS arm64 only):

```sh
scripts/tools-install.sh   # idempotent; PYTHON=/path/to/python3.11+ to choose one
```

- Creates `.venv-tools/` (`pip install --require-hashes --only-binary=:all: --no-cache-dir` from `constraints/tools.lock`: playwright, yt-dlp, yt-dlp-ejs, bandit, fpdf2, pillow, fonttools, uharfbuzz) and `.tools/` (chrome-headless-shell revision from `constraints/tools.toml`, static ffmpeg, deno). Both are git-ignored and chmod go-w; no sandbox write set may include them.
- Each archive's sha256 is checked before unpacking; an empty pin prints the computed hash and exits non-zero. chromium (pinned `none`, ad-hoc signed), ffmpeg and deno must pass `codesign --verify --strict` and an exact `TeamIdentifier=` match with the pinned `signer_team`; ffmpeg may link only `/usr/lib` and `/System` and must list `libopus`.
- The chromium revision must equal `browsers.json` inside the pinned Playwright wheel; the script aborts otherwise. Bumps (Playwright, yt-dlp, deno, ffmpeg) are reviewed commits plus a pip-audit or OSV run. Playwright bundles its own Node driver (v26.13.1 at Playwright 1.65.2) with a separate CVE stream: check Node CVEs at every Playwright bump; never `yt-dlp -U`.
- Music files for `discord_music file` go in `music/` (git-ignored).
- Music (`tools.music.enabled`) was enabled on 2026-11-30 with the owner accepting R-M1 (download and transcode children run as the bot's uid until the VPS uid split). It also needs `VOICE_ENABLED=true` in `.env.local`, otherwise every call answers `voice_disabled`. `/music play song:` takes a name (YouTube search) or a link; deno runs player JS with `--jitless`.
- Probe results: `docs/test-reports/2026-11-29-task062-probes.md`.
- `doc_create` (TASK-063): `.docx`, `.xlsx` and `.pptx` need only the stdlib; PDF needs the four packages above in `.venv-tools` (`not_installed:fpdf2` otherwise) and the committed Sarabun fonts in `tools/doc/create/fonts/` (SIL OFL, sha256 asserted by a test). The package pins carry an OSV check at each bump; probes in `docs/test-reports/2026-11-30-task063-probes.md`. Open the OOXML samples in Word, Excel and PowerPoint once (P-DC1) before enabling `tools.doc.enabled`.
  - **Font (owner, 2026-12-27):** Angsana New; title and Head 1 20 bold, Head 2 18 bold, Head 3, Head 4 and body 16. Word files name the font, so the reader's computer needs it (Windows and Office have it). Project documents in Google Docs use the same font and sizes.
  - **PDF:** the font file must be on the server. Angsana New is licensed by Microsoft: **never commit it to this repository.** The owner puts `angsa.ttf` and `angsab.ttf` in `/usr/local/share/fonts/employee/` (owner root, mode 0644). No restart is needed. Without both files a PDF uses Sarabun with the old sizes. To go back, remove the files.

### 13.x screen_capture (TASK-065, owner only)

- Owner = every member of the role named by `FOUNDER_ROLE_NAME` (default `Founder`; the role must be unique, unmanaged and have Administrator), plus the optional `OWNER_DISCORD_USER_ID` in `.env.local` (a Discord user id; not a /setting key). Neither resolvable: the tool refuses (`owner_not_configured`) and nobody can approve a card. Owners also get `/restart` (confirm, once per 5 min; the bot exits 75 and the supervisor relaunches it). Whoever can assign the Founder role is effectively an owner (check who holds Manage Roles or Administrator above it). Any founder can capture the bot host's screen. A second role with the same name turns owner rights off for everyone until one is renamed. `/restart` is refused while the loop breaker has paused the bot (resume it first).
- The owner must also hold the `APPROVER_ROLE_ID` role: the tool wrapper and `decide` both check the role before the owner id. Other approvers can reject a screen card but not approve it.
- Grant Screen Recording (System Settings > Privacy & Security > Screen & System Audio Recording) to the app that launches the bot: Terminal or iTerm for `scripts/dev-discord.sh`, the python binary under launchd. That grant covers every process that app starts; a dedicated launcher app is better. Revoke it in the same pane.
- A capture denied by TCC may return the wallpaper and menu bar, not a black image, so the blank check (`len(png) * 50 < w * h`) is not a denial detector until probe P-SC2 calibrates it.
- A request is refused when the run is tainted, in a DM, or in a channel outside the allowlist. Anything on screen is posted unmasked; the owner approves the act, not the content. Enable `tools.screen.enabled` last (after probes P-SC1 and P-SC2).

### 13.y Reminders and appointments (TASK-066)

Spec: `docs/specs/2026-11-30-reminders-spec.md`. Gate 1: `docs/security/2026-11-30-gate1-task066.md`. A reminder only posts a message at its time; no model runs at delivery. Any persona can set one through the `reminder` tool (natural language), and `/remind list` and `/remind cancel code:RM-n` work in the guild.

| Setting | Seed | Meaning |
| :--- | :--- | :--- |
| `reminders.enabled` | `off` | Master kill switch. Off: the tool is not offered and the scheduler delivers nothing (rows stay `active`; rows more than 24 h late become missed or are skipped when it is turned on again). |
| `reminders.task_due` | `on` | Task due notes (09:00-20:59 Asia/Bangkok, once per task per day). Effective only while `reminders.enabled` is `on`. |
| `reminders.digest_channel` | `none` | Channel for the 08:00-11:59 digest. Text is listed only for reminders set in that exact channel; other channels and threads are counted, DMs are never listed. Not `hq`, not the approval, settings or admin channel. |

- Enable order (after Gate 2): `/setting set reminders.enabled on`. Then set `reminders.digest_channel` when you pick a channel.
- There are no per-person or per-day caps (owner decision 2026-11-30). Sign-off needed at enable: R-R1 (ping harassment: a member can create many recurring reminders that ping up to 5 members their message mentioned; those members cannot cancel them) and R-R6 (a run that is tainted makes at most one reminder and cannot mention anyone).
- Remedies for R-R1: an approver runs `/remind cancel code:RM-n` with the code shown in each post (the owner then gets one DM), or `/setting set reminders.enabled off` stops all delivery.
- In a channel where another human spoke recently the run is tainted, so a reminder with mentions is refused; ask again in a quiet context or set a self-only reminder. A link in the reminder text must be one the human wrote in their own message (a private or local address is refused).
- Delivery is at-least-once: a crash or a timeout after Discord accepted the post can send it once more. Rows closed for more than 90 days and marks older than 35 days are purged daily.

## 13.z Loop breaker (TASK-067)

The loop breaker replaces the old spend and count caps. It only watches agent-to-agent turns (`brainstorm_turn`, `task_assigned`). A human message is never blocked by it.

| Setting | Default | Range | Meaning |
| :--- | :--- | :--- | :--- |
| `loop.repeat_max` | 3 | 0, or 2 to 8 | R1: pause a thread or channel when this many agent replies in a row are near-duplicates. 0 is off. 1 is refused |
| `loop.human_gap_turns` | 0 | 0 to 10000 | R2: pause after this many agent turns with no human message. 0 is off |
| `loop.spend_10min_cents` | 1000 | 0 to 1000000 | R3: pause everything when spend in the last 10 minutes reaches this many cents. 0 is off |

- `spend.daily_ceiling_cents` (default 3000 = $30, 0 to 10000000, 0 is off; separate from the loop breaker): when today's estimated spend (local day, same figures as the daily spend report) reaches it, new requests from non-Founder humans are refused with a short English/Thai reply until the next day. Founders and agent turns are not affected. One notice goes to `spend.report_channel` per day.
- **GitHub token warning:** each day after 09:00 the bot asks GitHub for the expiry of `MCP_GITHUB_TOKEN`, `SELF_FORK_TOKEN` and `SELF_PR_TOKEN`, and posts to the spend report channel when one expires within 14 days or is refused. `spend.report_channel = none` turns this off too.
- R1 and R2 pause one thread or channel. Post a text message there to continue.
- R3 is a global pause. Agent turns wait, and an approver gets a notice in the System channel. Running worker jobs (`artifact_build`, `code_task`) are cancelled at the trip.
- Worker jobs that were queued at the trip, or that start while the pause is on, are cancelled when they start. The System channel is told once. Request them again after the pause is cleared.
- `task_assigned` runs refused during a pause are not replayed, and the thread shows nothing. Assign the task again after the pause is cleared.
- `/loop status` (approver role) shows the global pause, paused scopes and spend in the last 10 minutes.
- `/loop resume` (approver role) clears every pause and forgives the spend counted so far. R3 then counts only new spend from that moment, so it does not trip again on the same past spend. If new spend reaches the threshold within 10 minutes, it trips again.
- The state is in memory. A restart clears every pause and the 10-minute window.

## 13.w Department huddles (TASK-068)

AI personas of one department talk to each other in a thread under the department's chat channel (`💬-<dept>-general`). Everyone can read it. There is no turn cap.

Owner deployment steps (nothing works until both are done):
1. Add every `💬-*-general` channel id (hr, finance, marketing, sales, it, ops, plus dev and product) to `CHANNEL_ALLOWLIST`, then restart. A thread is only created under an allowlisted channel.
2. In the settings channel, map each department: `/setting set key:dept.channel.<code> value:<channel id>` (codes: `hr`, `fin`, `mkt`, `sal`, `ops`, `it`, `dev`, `prd`, and so on). The default is `none`. The value must be allowlisted, must not be `hq`, the approval, settings or admin channel, any `approval.channel.*` value, or a channel already mapped to another department. These ✅ approval channels are not the chat channels.

Usage:
- `/huddle start topic:<text> [extra:<persona id>] [extra2:<persona id>]`, run in the mapped department channel (not in a thread). Anyone in the channel can start. The roster is the department head first, the other enabled members of the department, then the named extras (Praw only if you name `praw`). Six at most. If the extras do not fit you get `too_many_participants`. A one-person department needs an `extra` from another department, otherwise `invalid_participants`.
- One open huddle per department channel (`huddle_open` shows a link to it).
- A department head persona can start one with `brainstorm_start` and `dept` (its own department, from an untainted run only). `participants` then names the extra agents.
- Humans can write in the thread. Their text is read by the personas on their next turn and does not start a reply by itself. Mention a persona (or reply to its message) to get a direct answer.
- Stop: the head persona calls `brainstorm_end` (summary follows), or anyone runs `/huddle end` in the thread. Two errors in a row abort it. `/huddle end` also ends an ordinary brainstorm thread, never a task thread.
- Continue: in the closed thread, mention a persona and ask it to go on (`brainstorm_start` in that thread). The discussion restarts there from the last summary, with the same participants or a new full list. In a mapped department channel only the head can do it, and only when no other huddle is open there. The closed embed adds up the turns and tokens of all sessions in the thread. A thread that is still running is refused (`huddle_open`). `/huddle start` always makes a new thread.
- Loop breaker (13.z) applies. If a repeat or spend pause is not cleared within 1 hour, the huddle closes (with a summary for a thread pause, without one for the global pause). After a restart, open huddles are closed as `restart`.
- Cost: no cap. R2 stays 0 (off), so a quiet huddle runs until someone ends it or R1 or R3 trips. R3 at the default allows roughly 60 USD per hour. The closed embed shows the tokens used.

## 13.v Autonomous projects (TASK-094)

Status: installed on the VPS on 2026-12-25 and switched on by the owner. In a new install it is **off** by default, and only a Founder can turn it on. Read this section before you install. This section is the owner guide; there is no separate `projects.md`.

Specs and gates: `docs/specs/2026-12-24-autonomous-projects-spec.md` (details and contracts), `docs/specs/2026-12-24-autonomous-projects-design.md` (design), `docs/plans/2026-12-24-autonomous-projects-plan.md` (live test plan, section 12), `docs/security/2026-12-24-gate1-task094-projects.md` and `docs/security/2026-12-24-gate2-task094-projects.md`.

### What it does

- After a brainstorm ends, the bot writes a project report with ten chapters. It is saved as a file and, when Drive is set up, as a Google Doc.
- The report comes to the Founders as an approval card. Nothing starts before a Founder approves.
- After approval, each task runs in rounds. A round is one AI run with the tools that are allowed. A second AI persona checks each result.
- Steps that only a person can do, outside steps and questions go to a Founder as cards.
- A code task makes a pull request. A human merges it. The bot never merges, except for its own small tools (next point).
- When a task misses a tool, the bot builds it without a click (owner decision 2026-12-25). It opens a code task, tests the tool and makes a pull request. The app merges it only when it changes exactly one folder under `tools/self/`. After the deploy the task goes on by itself. In the rehearsal of 2026-12-26 this took 31 minutes. The tool runs in the sandbox, without network and secrets. Limits: 2 open builds, 3 a day, 2 for each task. After 6 hours the task goes on without the tool.

### Install (one time, in this order)

1. **Back up.** Run `systemctl start employee-backup.service`. Check that a new `daily-*.db` file is in `/var/lib/employee/backups/`.
2. **Install by hand, under the deploy lock.** Migration `core/migration/versions/0018_projects.sql` is a held path. Auto-deploy stops the whole commit range and reports `manual_required`, so nothing from that range is deployed. Pin the commit as in 8.2, then take the lock as in 8.2.2:
   ```text
   git -C /opt/employee/app fetch origin && git -C /opt/employee/app checkout --detach <sha>
   flock /var/lib/employee-deploy/deploy.lock /opt/employee/app/deploy/install.sh <sha>
   ```
   The install stops and starts the bot. The bot applies migration 0018 when it starts.
3. **Check the schema is at 18.** The bot refuses to start when the database and the code do not match (`schema_not_head`). To see the number:
   ```text
   sqlite3 /var/lib/employee/employee.db "SELECT MAX(version) FROM schema_version;"
   ```
   The answer must be `18`. If it is not, leave the switch off and read `journalctl -u employee`.
4. **Set the Drive root (for Google Docs).** Set `library.drive_founder` to the folder id in the settings channel, and sign in to Google as in 10.4. With `none`, no Google Doc is made. The report file is still attached to the card.
5. **Turn the switch on.** A Founder runs this in the settings channel: `/setting set key:projects.enabled value:on`. Anyone else is refused.

### Settings

| Setting | Default | Range | Meaning |
| :--- | :--- | :--- | :--- |
| `projects.enabled` | `off` | `on` or `off` | Master switch. Only a Founder can turn it on. Off: nothing new starts (see "Stop everything"). |
| `projects.default_budget_usd` | `20` | 1 to 1000 USD | Budget of the first version of a new project. A Founder can set a new budget on each card. |
| `spend.daily_ceiling_cents` | `3000` ($30) | 0 to 10000000 cents; 0 is off | Daily ceiling for all AI spend, shared with the rest of the bot. Only a Founder can change it. See "Limits". |
| `library.drive_founder` | `none` | a Drive folder id, or `none` | Root folder for project Google Docs. `none`: no Google Doc. |

### Commands (Founders only)

| Command | What it does |
| :--- | :--- |
| `/project list` | Live projects, and the last 10 closed. |
| `/project show <id>` | Status, spent amount, tasks, and what the project waits for. |
| `/project revise <id> <what> [usd]` | Pause the project and ask for a new plan. |
| `/project pause <id>` | Start nothing new. Runs in progress finish. |
| `/project resume <id>` | Continue a paused project. |
| `/project cancel <id>` | Stop everything. Documents and open pull requests stay. |

Other people get a refusal.

### Cards and what to press

| Card | When it appears | Buttons | What to do |
| :--- | :--- | :--- | :--- |
| Report ready | A new report version is ready | Approve, Ask for changes, Cancel (a revise also has Keep the old plan) | Read the attached file. **Approve** starts the work. **Ask for changes** writes a new version; you can give a new budget. **Keep the old plan** goes back to the old version. |
| No report for this meeting | The meeting ended early, or the report failed | Make report, Cancel | **Make report** tries again. You can also continue the meeting so that it closes normally. |
| Budget used up | The project reached 100 % of its budget | Add budget, Cancel project | **Add budget** adds 1 to 1000 USD. No new round starts before that. |
| Stuck | A task stopped. The card gives the reason and the last note. | Try again, Skip, Cancel project | **Try again** runs the task again, with an optional hint. **Skip** skips the task and every task that depends on it. |
| Approve this action? | A task wants one change in a company system | Approve, Reject | Read `args.json`. It holds the exact call. **Approve** makes that one call, as Praw. **Reject** gives the task one more round; a second reject stops it. |
| Code goal to read | A code task uses results of earlier tasks | Approve, Reject | Read `goal.txt`. It leaves the team when it is pushed. **Approve** starts the code task. **Reject** stops it. |
| Your step | Only a person can do this step | Done | Do the step, then press **Done**. |
| Question | A task needs an answer | Answer | Press **Answer** and write the reply. |

- A card that was decided does nothing when pressed again.
- The Google Doc is a copy that others can edit. Edits in it have no effect. Use **Ask for changes** or `/project revise`.

### Limits

- **Rounds:** 12 rounds for each task. At 12, the task is stuck (`round_limit`).
- **No progress:** three rounds in a row without progress make the task stuck (`no_progress`).
- **Checks:** a check that sends a task back twice makes it stuck.
- **Failures:** eight failed runs make the task stuck (`run_failed`). A report gets three tries.
- **Rejects:** two rejects of outside steps make the task stuck.
- **Outside steps:** 20 call cards at most for each project.
- **Code tasks:** after red checks, two follow-ups at most. Then the task is stuck. Only one code task runs at a time for each project, and only one for each repository across live projects.
- **Plan size:** 20 tasks at most for each plan.
- **Budget:** at 80 % the bot posts one notice. At 100 % it posts the budget card, and no new round starts. Reports and the closing run are not stopped by the budget.
- **Daily ceiling:** projects may use the whole daily ceiling. Then requests from people who are not Founders are refused until the next day.
- **Two projects:** two active projects are served at once. Others show "In line behind other projects". A project that only waits for people does not take a place.
- **Three runs:** up to three AI runs at once, across all projects. The number is lower if `AGENT_MAX_CONCURRENCY` is lower.
- **Load:** when spend in the last 10 minutes is high, new starts wait. The loop breaker's global pause (13.z) also stops new project starts.
- **Logs:** the logs hold ids, states and counts only. No project text.

### Stop everything

- **One project, for now:** `/project pause <id>`. Runs in progress finish. None start. `/project resume <id>` continues it.
- **One project, for good:** `/project cancel <id>`. Runs stop, code jobs stop, and the open cards close. Documents and open pull requests stay.
- **All projects:** `/setting set key:projects.enabled value:off`. Nothing new starts. Runs in progress finish and are saved. The state is kept. Turning the switch on again continues the work.

### Rollback

Use this only if the feature must go. Stop the bot first.

1. Run `systemctl stop employee.service`, then `systemctl start employee-backup.service`. Check the new backup.
2. Run the SQL of the spec, section 2.2, on a copy of the database first. It drops the index `usage_ref_idx` and the five project tables, removes the `projects.*` settings and removes migration row 18. Check the copy, then run it on the live database.
3. In the same step, deploy a commit whose head migration is 0017 (as in step 2 of the install). The code and the database must match. Otherwise the bot refuses to start (`schema_not_head`).

Or restore the backup from step 1 instead of running the SQL (8.5).

### Live test (L-1 to L-12)

Before the test: the install is done, the switch is on, and the test Drive folder and test channel are ready. The owner agrees the folder, the channel and a small budget (about $2) in chat, not in this file. The tester runs the steps and the owner reads the cards. Copy this table into the test report and write the results there. Do not fill in the table here.

| ID | Step | Expected result | Result |
| :--- | :--- | :--- | :--- |
| L-1 | Switch on. Run a small brainstorm (for example a one-page how-to with 3 tasks: one research with a web page, one write-up, one that depends on both) and let it close by itself. **Also measure the AI cost of one report:** read `spent` in `/project show` after the report is ready. The report is the only run so far. | Summary, then the report and card appear with no extra command. The Google Doc has ten chapters. Chapters 4 to 6 match the card. Nothing has started. Write the AI cost of one report in the result. | |
| L-2 | Press Ask for changes with a new budget of $1 | New version, new card. The old card's buttons do nothing. | |
| L-3 | A non-Founder presses Approve | Refused. No state change. | |
| L-4 | A Founder presses Approve twice quickly | One approval. Tasks start. The status card appears and is edited in place. | |
| L-5 | Watch the independent tasks | The two independent tasks run at the same time. The third starts only after both. | |
| L-6 | Restart the bot (`/restart`) while a round runs | After the restart the project continues from its last note. No duplicate result. | |
| L-7 | Add a task whose criterion cannot be met (or lower the budget to a few cents) | The task becomes stuck with a reason and three buttons, or the 100 % notice comes with Add budget and Cancel. No new round starts past the limit. | |
| L-8 | Outside step: a task that proposes a write to a test company system | Card with the full arguments. Only that task waits; the others go on. Approve makes exactly that call as Praw. The audit names the asking persona. A reject gives one more round. | |
| L-9 | `/project pause`, then `/project resume`, then `/project show` | Running rounds finish. None start while paused. Resume continues. Show lists tasks, cost and what waits. | |
| L-10 | `/project revise` with new words | The project pauses. A new version and card appear. Done tasks keep their results. Keep the old plan resumes the project unchanged. | |
| L-11 | A code task on a test repository (only if the owner agrees) | The pull request opens. The task is `waiting_owner` until a human merges. Red checks get at most two follow-ups. | |
| L-12 | `/project cancel` during a round | Rounds stop. A running code job stops. Documents and pull requests stay. | |

### Known limits

- **Spending can pass the budget.** A run in progress is never cut. So the project can go past its budget by the runs that are going: up to three runs and one code job.
- **A hard crash can leave no report.** If the bot crashes between the end of the meeting summary and the report, no report and no card are made. Fix: continue the meeting in its thread and let it close normally.
- **Search queries may carry company facts.** Unattended searches can send company facts in their query to a search provider. They never send personal data or secrets. The owner accepted this.
- **Call cards do not expire.** A call card can still be approved while its project is active. Read `args.json` before you approve.
- **A claimed call can still go out** if the project is cancelled in the same moment.
- **Gate 2 is `APPROVED`** after the re-check of 2026-12-24. All findings are fixed. No live call to Discord, Google or GitHub was part of it; the live test below covers that.

## 13.u QA lenses (TASK-098)

The switch is **off** after the install, and only a Founder can turn it on. Read this section before you install. This section is the owner guide for the lenses. The project guide is 13.v.

Specs and gates: `docs/specs/2026-12-26-head-staff-and-qa-spec.md` (section 4 lenses, section 5 cost, section 7 switches), `docs/plans/2026-12-26-head-staff-and-qa-plan.md` (live test, section 12.1), `docs/security/2026-12-26-gate1-task098-staff-qa.md` and `docs/security/2026-12-26-gate2-task098-qa-lenses.md`.

### What it does

- A work task first passes the normal check. With `qa.lenses` on, it then goes through the QA lenses. Each lens is one model run. It reads the result against its own checklist.
- There are four lenses:
  - **Facts and sources:** every work task.
  - **The user's view:** every work task.
  - **Figures and money:** when the task text has numbers or money words.
  - **Security, privacy and law:** when the task text has personal data, customers, contracts, passwords, access or law words.
- The findings of all lenses go back to the maker together, in one list.
- A task goes back at most 2 times. If the reviewers still object after that, the task becomes stuck.
- The reviews use the project budget. They share the 3 runs at once with the rest of the project work. Lens runs go first inside a project.

### The switch

| Setting | Default | Meaning |
| :--- | :--- | :--- |
| `qa.lenses` | `off` | Turns the lenses on. Only a Founder can turn it on. Anyone with the approver role can turn it off. |
| `tools.search.enabled` | `off` | Web search. The facts review needs it. Without it, work tasks stop at "Not checked". Set it up as in 10.9. |

Turn on, in the settings channel:

```text
/setting set key:tools.search.enabled value:on
/setting set key:qa.lenses value:on
```

Turn off:

```text
/setting set key:qa.lenses value:off
```

A pass that is already open finishes, with its retries. If it sends the task back, the task is checked once, as before. With the switch off, a task that passes its check ends as before, and no review line is shown.

### Install (one time, after 13.v)

Migration 0019 is a held path. Auto-deploy does not run it. Install it by hand, as in 13.v. The database must be at schema 18 first (13.v step 3).

1. **Back up.** Run `systemctl start employee-backup.service`. Check that a new `daily-*.db` file is in `/var/lib/employee/backups/`.
2. **Install by hand, under the deploy lock.** Pin the commit whose head migration is 0019, as in 8.2. Then take the lock as in 8.2.2:
   ```text
   git -C /opt/employee/app fetch origin && git -C /opt/employee/app checkout --detach <sha>
   flock /var/lib/employee-deploy/deploy.lock /opt/employee/app/deploy/install.sh <sha>
   ```
   The bot applies migration 0019 when it starts.
3. **Check the schema is at 19.** The answer must be `19`:
   ```text
   sqlite3 /var/lib/employee/employee.db "SELECT MAX(version) FROM schema_version;"
   ```
   If it is not, leave the switches off and read `journalctl -u employee`.
4. **Switches.** Leave `qa.lenses` off until the live test starts. Then turn on the two settings as in "The switch".
5. **After the deploy.** Migration 0019 also adds the tables for staff made by HR. The lenses do not use them. Section 13.s covers them. The Gate 2 security note has a one-time read-only query for the lesson keyword fix. Read its section 9 and run the query once.

### Cards and what to press

| Card | When it appears | Buttons | What to do |
| :--- | :--- | :--- | :--- |
| Not checked | A review failed 3 times. Or web search is off. | Try again / ลองใหม่; Accept unchecked / รับงานโดยไม่ตรวจ | The title is `Not checked: T{num} {title} (P-{id}) / ยังตรวจไม่ได้`. The body names the reviews that did not run. If search is off, it says `Web search is off or blocked; the review of facts needs it.` **Try again** runs those reviews again. **Accept unchecked** accepts the result without them. The result report lists it as "Accepted without a review". |
| Stuck | The reviewers still object after two reworks | Try again / ลองใหม่; Skip / ข้าม; Cancel project / ยกเลิกโปรเจค | The reason is `The reviewers still object after two reworks / แก้สองครั้งแล้ว ผู้ตรวจยังไม่ผ่าน`. The card lists the open items. **Try again** resets the rework count. |

When the work goes back, the thread shows: `T{num}: reviewers found {n} points to fix ({names}); it goes back once with all of them.`

- A card that was decided does nothing when pressed again.

### Cost

- The report (chapter 6) shows `Reviews of the results: {low} to {high} for one pass; a rework adds another pass`. Without enough data it shows `Reviews of the results: no estimate yet`.
- The approval card shows `Reviews: {low} to {high} per pass.` or `Reviews: no estimate yet.`
- Low is the work tasks times facts and the user's view. High is the work tasks times all four lenses.
- A range appears only after at least 3 good runs of each lens, over all projects. Until then the text is "no estimate yet".
- Lens runs count in the project's spent amount in `/project show`.

### Limits

- **Reviewers are models.** A reviewer can miss a mistake.
- **A hostile result can still persuade a reviewer.** The reviewers have no write tool. One reviewer that obeys cannot finish a task while another objects. If all of them are persuaded, the task can pass.
- **The facts review opens only** its own search results and the web addresses that the runs of this task, or of the tasks it needs, had already seen.
- **Web search must be on.** Without it, work tasks stop at "Not checked".
- **The budget still applies.** At 100 % of the project budget no new lens starts. A run in progress is not cut.
- **Shared runs.** Lenses and other project work share up to 3 runs at once. With one free run, the reviews run one after the other.
- **No range yet.** The cost range shows only after 3 good runs of each lens.

### Rollback

Use this only if the feature must go. Stop the bot first.

1. Run `systemctl stop employee.service`, then `systemctl start employee-backup.service`. Check the new backup.
2. Run the SQL of the spec, section 2.2, on a copy of the database first. Check the copy, then run it on the live database. It:
   - deletes the lens and staff run rows, so the shown spend drops by their cost;
   - sets a task that waits on a "Not checked" card back to `reviewing`, where it is checked once as before;
   - sets members made by HR to `fired`;
   - drops the lens and staff tables, removes the three lens columns, deletes the settings `qa.lenses` and `staff.auto_hire`, and removes migration row 19.
3. In the same step, deploy a commit whose head migration is 0018, as in 13.v step 2. Otherwise the bot refuses to start (`schema_not_head`).

Or restore the backup from step 1 instead of running the SQL (8.5).

### Live test

Plan section 12.1 has the steps QL-0 to QL-7. Copy that table into the test report and write the results there. Do not fill in the table here. The owner agrees the test channel in chat, not in this file.

## 13.t Fixes from the logs (TASK-099, part 1)

The switch `fixes.enabled` is **off** after the install, and only a Founder can turn it on. In part 1 a Founder merges every pull request of a fix, also the one that undoes a fix. Automatic merging comes in part 2.

Specs and gates: `docs/specs/2026-12-27-fix-from-logs-spec.md`, `docs/plans/2026-12-27-fix-from-logs-plan.md` (live test, section 12.1), `docs/security/2026-12-27-gate2-task099-pr1.md` and `docs/test-reports/2026-12-27-task099-pr1.md`.

### What it does

1. The bot reads its own WARNING, ERROR and CRITICAL log lines and puts equal ones in one group (`FG-1`, `FG-2`). Known harmless lines are settled by rule, without a model run.
2. Phupha sorts the rest: a fault in our code, an outside service, a setting, or a notice.
3. Tek states the cause of a fault. One code task then writes the fix and a test. The host checks the change, and that the test fails without the fix and passes with it.
4. Qew (quality) and Anan (security) read the change. Both must accept it.
5. The bot opens a pull request. A Founder reads and merges it. Auto-deploy installs it.
6. The bot watches the fix: 7 days for the same fault, 30 minutes for a new error. If either comes, it stops all fixing, tells the Founders, and opens a pull request that undoes the fix.

### The switch and the commands

```text
/setting set key:fixes.enabled value:on
/setting set key:fixes.enabled value:off
```

`code.enabled` and `code.self_enabled` must be on as well (12.8). Without them a fault waits.

| Command (Founders only) | What it does |
| :--- | :--- |
| `/fix status` | Switch, stop, fixes and spend of today, and the open groups |
| `/fix stop` | Stops fixing at once; works while the switch is off too |
| `/fix resume` | Allows fixing again after a stop |
| `/fix retry` | Looks at a parked or settled group again |
| `/fix dismiss` | Closes a group. For a merged or live fix this also ends its watch |

While a bad fix is being undone, `retry` and `dismiss` say so and change nothing.

### When a Founder is pinged

| Message | What to do |
| :--- | :--- |
| The pull request touches a guarded part | Read it with care: it changes a file outside the short open list. Merge it or close it |
| Fixing was stopped, with a reason | Read the group's thread. Merge the pull request that undoes the fix. Then `/fix resume` |
| The fix cannot be undone by the bot | Undo the named commit by hand |
| The team does not fix this itself | The cause is in a guarded file or two tries failed. A person fixes it |

### Limits

- One fix at a time, 5 fixes a day, 2 tries for each group, 6 sorting runs an hour, 5 USD a day inside the global ceiling.
- A fix changes at most 5 files and 200 lines, only Python files under `core/` and the changelog. It may not remove or lower a log line, or hide an error.
- **Reviewers are models, like the author.** Read the change before you merge it.
- An event with ten kinds of error counts further kinds together. A new kind in such an event does not stop fixing.
- One refused request of a user within 30 minutes after a fix is installed can look like a new error. Fixing then stops and a pull request to undo the fix is opened. Close it if the fix is good, then `/fix resume`.

### Install (one time, after 13.u)

Migration 0020 is a held path. Auto-deploy does not run it. The database must be at schema 19 first.

1. **Back up.** Run `systemctl start employee-backup.service`. Check that a new `daily-*.db` file is in `/var/lib/employee/backups/`.
2. **Install by hand, under the deploy lock,** as in 13.u step 2, with the commit whose head migration is 0020. The bot applies the migration when it starts.
3. **Check the schema is at 20:**
   ```text
   sqlite3 /var/lib/employee/employee.db "SELECT MAX(version) FROM schema_version;"
   ```
4. **Before the switch:** the open probes of section 7 of the Gate 2 note must have passed.
5. **Turn the switch on, then restart the bot once,** before the first fix. The restart records errors that happen at every start. Without it, such an error looks new after the first fix is installed, and that fix is undone.

### Rollback

Use this only if the feature must go. Turning the switch off is enough to stop it.

1. Run `systemctl stop employee.service`, then `systemctl start employee-backup.service`. Check the new backup.
2. Run the SQL of the spec, section 2.2, on a copy of the database first, then on the live one.
3. In the same step, deploy a commit whose head migration is 0019. Otherwise the bot refuses to start (`schema_not_head`).

## 13.s Head staff: HR makes members (TASK-098, part 2)

A head can ask HR for a new specialist. HR writes a profile. The host checks it, then makes the member. The approvals channel gets a notice, with a Remove button for a Founder. Spec: `docs/specs/2026-12-26-head-staff-and-qa-spec.md`, section 6 and section 7.

Install: the staff tables come with migration 0019, as in 13.u. The switch `staff.auto_hire` stays off until a Founder turns it on.

### What it does

- A member is a persona that HR made. It has no bot of its own. Its posts show its name in front.
- A request starts in one of two ways:
  - **After a meeting.** The heads who took part in the meeting are asked when a project version is made. That is the first report of a closed meeting, Make report, `/project revise`, or a second meeting in the thread. Ask for changes does not ask.
  - **In chat.** Anybody can ask a head, HR (`fahsai`) or Praw in chat. The persona answers at once that HR is working on it. The answer comes in the same chat.
- A head asks only for its own department. HR and Praw must name the department.
- If somebody already has the skill, HR says so and nobody new is made.

### The switches

| Setting | Default | Meaning |
| :--- | :--- | :--- |
| `staff.auto_hire` | `off` | Turns asking and HR on. Only a Founder can turn it on. An approver can turn it off. |
| `projects.enabled` | `off` | The meeting path also needs this on. The project switch is in 13.v. |

Turn on, in the settings channel (a Founder):

```text
/setting set key:staff.auto_hire value:on
```

Turn off:

```text
/setting set key:staff.auto_hire value:off
```

What turning it off does:

- No new asks. No HR work starts. Open requests end.
- Existing members keep working. Their notices are still sent. Remove works.
- So the switch does **not** stop members. To stop one member, press Remove or use `/fire`.

### What HR writes and what the host decides

HR writes the member's name, role, expertise, how it works, what good work looks like, mistakes to look for, and what it hands back. HR does not see the meeting, the chat, the web, files or knowledge.

The host decides. It checks, in this order, and the first failure is the answer:

1. The switch is on.
2. The department exists. It is not HQ and not Praw's.
3. The department has a head that can work. The asker is that head, or HR or Praw.
4. Each text has its length.
5. The text check (below).
6. The skill is not already covered by a member or persona in the department.
7. The name is valid and not in use. The name has 3 to 40 characters.
8. The limits (below).

The text check refuses:

- links, email addresses, @mentions and markup such as code or headings;
- secrets and hidden characters;
- personal numbers: 9 or more digits, with or without spaces or dashes, also Thai digits;
- words about approval, permissions, spending limits, admin rights, tools, or ignoring rules.

Each refusal names the field. HR tries again, up to 3 tries in all. If the model service fails, the request waits 60 seconds, then 300 seconds, and three failures end it.

### Limits

| Limit | Value | Refusal code |
| :--- | :--- | :--- |
| Members per department | 3 | `dept_full` |
| Members in the company | 12 | `company_full` |
| New members per day (app timezone) | 3. A removed member still counts for its day. | `day_full` |
| Open chat requests in the company | 3 | `busy` |
| Chat: same department and skill, request still open | refused | `already_asked` |
| Tries for one profile | 3 | `profile_refused` |
| Time for one request | 24 hours, then it ends | `dropped` |

Field lengths, in characters: skill 3 to 80; why and first job 10 to 300; role 5 to 100; expertise 20 to 500; how it works 50 to 900; good work 20 to 450; mistakes 20 to 450; hand back 10 to 300. The whole profile is at most 3000.

### The notice and Remove

The notice in the approvals channel shows the name, the id, the department, who asked, the source (`chat` or the project id), the skill, the reason and the first job. It shows a mark when the request came after reading outside text such as web pages, files or a meeting. The full profile is attached as `{id}.md`.

The member already exists when the notice comes. Nobody approves it first. Read the profile. Press **Remove / นำออก** to take the member away.

- **Who may press it:** only a Founder. Anybody else gets "Only founders can do this."
- **Form:** a reason is optional, up to 200 characters. The submit removes the member.
- **A second press** says "This member is already gone."
- **What Remove does:** the member stops answering and taking work. Its open work goes to the head of its department, if that head can work. Otherwise it goes to Praw. Finished results stay. A run that is already running ends normally.
- **Remove works with the switch off.**

`/fire` does the same. It is allowed to an approver who uses the settings channel. Remove needs a Founder.

### Members without work

- Once each calendar month, the bot posts the members with no work for 30 days or more. The last work is the newest run of the member. If it has no run, the day it was made counts.
- The post has a Remove button for each listed member. Nothing is removed by itself.
- The post comes also when the switch is off.

### What a member cannot do

A member can:

- answer in chat, and take part in project rounds;
- read and write the knowledge area;
- update its own tasks;
- search the web, read links, PDF, Office and image files, analyse data, and calculate.

A member cannot:

- ask for approvals, make tasks, or start brainstorms;
- use company tools (MCP), code tasks, or make its own tools;
- make documents or images;
- ask HR for staff, or write profiles;
- add a lesson;
- propose a project step or ask for a new tool, or give an outside call step in a plan;
- become a head of a department;
- get a tool through `/persona set tools`. Adding a name there has no effect. It can only remove tools.

New members use the model `anthropic/claude-sonnet-5-6`. An owner can change it with `/persona set`.

### What is kept, and for how long

The retention time is `TASKS_RETENTION_DAYS`. The default is 180 days (see section 5).

- An open request keeps its skill, its reason, its first job and the id of the asker. When it ends, its row is deleted after the retention time.
- A member keeps its name, role, department, profile and tools. After the retention time, the asker's id and the texts "why" and "first job" are replaced with `(cleared after retention)`.
- Idle and answer notices that are sent or closed are deleted after the retention time. Hired notices stay, because the Remove button needs them.
- The audit log keeps the HR rows: request, refusal, hire and removal. This sweep does not delete them. A chat request is logged with the Discord id of the person who asked.
- Logs hold ids, codes and counts only.

### Go back to the version before (PR 1)

Use this only to go back from the code of PR 2 (staff) to the code of PR 1 (lenses). Stop the bot first.

1. Run `systemctl stop employee.service`, then `systemctl start employee-backup.service`. Check the new backup.
2. Copy the database. Run this line on the copy first, then on the live database:

   ```sql
   UPDATE personas_runtime SET status='fired', updated_by='cli:rollback' WHERE id IN (SELECT persona FROM staff_members);
   ```

   This marks every member made by HR as `fired`. The older code then does not load them. Without it, the older code builds them from the wrong template, which has the approval tool.
3. Deploy the PR 1 commit and start the bot, as in 13.u step 3.

This line does not move open work. Check the open tasks of the members before you go back. To remove the staff tables too, use the full rollback SQL in 13.u. Use it only to remove the whole feature.

### Live test

Plan section 12.2 has the live test steps. Write the results in the test report. Do not fill in the table here.

## 13.r Document library (TASK-100)

The switch `docs.enabled` is **off** after the install. Spec: `docs/specs/2026-12-27-docs-rag-spec.md`. Gates: `docs/security/2026-12-27-gate1-task100.md` and `docs/security/2026-12-27-gate2-docs-rag.md` (section 2 lists what must be done before the switch goes on).

### Use it

| Command | Who | What it does |
| :--- | :--- | :--- |
| `/docs add` | anybody | Proposes **one** of: `link` (one https page), `file`, `library` (a saved file, F00042) or `collection` (`owasp`, `claude`). A persona can propose one too when it is asked. |
| `/docs list` | anybody | The documents that this room may see. |
| `/docs remove`, `/docs refresh` | Founder | Removes a document; checks it again now. |
| `/docs test` | Founder | Runs the fixed question set. `full` needs 40 of 44 in the first five results. |

- A proposal makes a card in the approval channel. Only a Founder can press it. The card pings nobody.
- At most 5 proposals for a person each day, and 20 open cards.
- A web source is checked again each week. When more than half of it changed, the old copy stays in use and a new card asks.
- A document that was proposed in a private room is found only there. After a persona read it, that room cannot make tasks, reminders, pictures or public notes for a while (about 30 minutes after the last answer). The limits come back when a person replies to a bot's embed or file there, or when a persona opens or finds a draft written after such a read. In a DM and in an approval channel a reply to a bot's embed or file does this while any private document is in the library. Other rooms are otherwise not affected. After `/docs remove` of a private document, replies to old answers are not limited any more: delete the persona's old embeds and files in that room. In the thread of a meeting or a project the personas find public documents only, because its text goes on into reports and tasks.

### First use

1. Check that `spend.daily_ceiling_cents` is above 0 and that the paid Google tier is confirmed.
2. With the switch still off, a Founder runs `/docs add collection:owasp` and `/docs add collection:claude`, and approves both cards.
3. Wait until `/docs list` shows all vectors. Both together cost about 1.25 USD once and take about two hours. A build stops at 80 percent of the daily ceiling and goes on the next day.
4. Run `/docs test mode:full`. Turn the switch on only when it says `PASS`: `/setting set key:docs.enabled value:on` in the settings channel.

### In meetings and projects (TASK-101)

A second switch, `docs.in_projects`, is **off** after the install. With both switches on, meeting turns, project rounds and QA lens runs can search and read public documents (at most 2 library calls in a meeting turn, 5 in a round or a lens run). They never see private documents and cannot propose one. Their search phrasings go to Google, also from a meeting in a private room and without a person asking. The host refuses e-mail addresses, phone numbers, ID numbers and secrets, but not names, amounts, card numbers, dotted or foreign phone numbers or Thai digits. Approval reviews never get the library. Only a Founder turns it on: `/setting set key:docs.in_projects value:on`. Measure the cost of a few real rounds first.

Licences: the OWASP cheat sheets are CC BY-SA 4.0, so a text that copies parts of them must name the source and keep the licence. No licence is recorded for the Claude documentation: use short quotes with the address.

### What a search sends to Google

- When a persona searches the library, or a Founder runs `/docs test full`, its search questions go to Google to make vectors, **also the questions asked in private rooms**. Secrets are masked first.
- No question is sent when the room sees no document with vectors, after a words-only document was read in that room, or without the paid tier (`gemini_paid_tier_confirmed`).
- A document approved with "Approve with vectors", and every public document, is sent to Google as a whole.

### After a restore of the database

A backup can bring back a document that was removed or refused since; a web page would then be fetched and searched again.

1. Before you start the bot, turn the switch off in the restored database: `sqlite3 /var/lib/employee/employee.db "DELETE FROM settings WHERE key = 'docs.enabled';"`
2. Start the bot. In the approval channel run `/docs list` and compare it with what should be there.
3. `/docs remove id:<n>` for each document that should be gone.
4. Turn the switch on again.

### Going back to the version before

The version before **does not start** on a database at schema 21 (`schema_ahead`), so the SQL runs first.

1. Run `systemctl stop employee.service`, then `systemctl start employee-backup.service`. Check the new backup.
2. Run this SQL (spec 2.2) on a copy of the database first, then on the live one:
   ```sql
   BEGIN IMMEDIATE;
   DROP TABLE docs_posts;
   DROP TABLE docs_versions;
   DROP TABLE docs_sources;
   DELETE FROM settings WHERE key = 'docs.enabled';
   DELETE FROM schema_version WHERE version = 21;
   COMMIT;
   ```
3. Delete `/var/lib/employee/docs/`. Keep `<KNOWLEDGE_DIR>/.docs/` until the owner agrees to lose the uploads.
4. Deploy a commit whose head migration is 0020.

## 14. Related documents

- Architecture: `docs/development/architecture.md`
- Phase 2B spec and plan: `docs/specs/2026-11-25-phase2b-self-built-spec.md`, `docs/plans/2026-11-25-phase2b-plan.md`
- Persona format: `docs/development/persona-format.md`
- Knowledge format: `docs/development/knowledge-format.md`
- Full spec: `docs/specs/2026-11-23-phase1-spec.md` (§5.7 defaults, §10 overrides)
- Discord applications (owner guide, persona ids and env names): `docs/helper/discord-apps.md`
- Local dev on a Mac, including the Discord bot: `docs/helper/local-dev.md`
- Phase 3 code tasks spec and plan: `docs/specs/2026-11-29-phase3-code-spec.md`, `docs/plans/2026-11-29-phase3-plan.md`
