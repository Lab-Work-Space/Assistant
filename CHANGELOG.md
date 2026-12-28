# Changelog

All notable changes. Versions are git tags; full release notes are on the GitHub Releases page of the repository.

## Contents
- [Unreleased](#unreleased) — self-change and self-grow (TASK-088, TASK-089; off), red-team fixes, persona settings from Discord (TASK-087), file library (TASK-083, off), dedicated-host VPS move (TASK-084), Founder role as owner and /restart, daily spend summary and alert
- [0.9.0](#090) — voice talk, web search, Linux sandbox, Praw manages work, design study, prompt caching and tool catalog, Gemini cache, image edits and code files
- [0.8.0](#080) — Phase 3C rounds A and C: images, documents, search, calc, audio, screen capture, data
- [0.7.0](#070) — built-in tools (Phase 3B)
- [0.6.0](#060) — code tasks (Phase 3A) and secret scrubbing
- [0.5.1](#051) — live smoke fixes
- [0.5.0](#050) — self-built artifacts (Phase 2B)
- [0.4.1](#041) — MCP audit fixes
- [0.4.0](#040) — company tools via MCP (Phase 2A)
- [0.3.2](#032) — real model prices, tier2 failure test
- [0.3.1](#031) — growth hardening
- [0.3.0](#030) — growth system
- [0.2.0](#020) — AI team on Discord
- [0.1.0](#010) — core engine

## Unreleased
- **Fix: private text keeps its mark on cards and drafts (G2T100-14 to 19).** A reply to a bot's card or file (also in an approval channel), and a draft written after a private read, keep the limits of a private read; new drafts no longer show their title in the file name.
- **Newest Claude models.** Personas on Opus 5.5 and Sonnet 5.5 now use Opus 5.6 and Sonnet 5.6 at the same price, also as their cheap model. New staff, quality lenses and the image fallback use Sonnet 5.6. Haiku 5.5 and Gemini 3.8 Flash stay: they are the newest of their line. The code worker moves to Opus 5.6 too.
- **The document library in meetings and projects (TASK-101; switch `docs.in_projects`, off by default).** Meeting turns, project rounds and QA lens runs can search and read public documents, with a cap on calls in each run. Approval reviews still get none.
- **Fix: a company tool stopped while it starts is closed properly.** Stopping the bot or removing a tool at that moment left four open streams behind, which also made a test fail now and then.
- **Heads ask HR for staff (TASK-098, part 2; switch `staff.auto_hire`, off by default).** After a meeting or in chat, a head asks HR for a specialist. HR writes a profile; the host checks it and makes a member, then posts a notice with a Remove button for a Founder. Limits: 3 members per department, 12 in the company, 3 new a day. Members with no work for 30 days are listed once a month. Owner guide: `docs/helper/setup.md` 13.s.
- **The IT team can merge its own small fix (TASK-099, part 2; off).** A second switch on GitHub (`FIX_AUTO`) must be on too, a fix may not reach new things, a fix test may not touch files or the network, and a stopped pull request that stays armed is closed. Every file still has a Founder as owner, so nothing merges by itself yet.
- **Document library (TASK-100; switch `docs.enabled`, off by default).** The personas can search and read approved documents, such as the OWASP cheat sheets and the Claude docs, and name the source. Search uses words, meaning and several phrasings of the question; a table of contents shows what a document holds. Anybody proposes a page or a file with `/docs add` or in chat; only a Founder approves, on a card. A document from a private room is found only there, and what was read from it does not leave that room through another tool. Migration 0021; needs a manual install. Guide: `docs/helper/setup.md` 13.r.
- **Open files of the fix tier (TASK-099).** Five small code files, the changelog and the tests of automatic fixes no longer have a Founder as code owner, so a fix that touches only them can merge by itself while `FIX_AUTO` and `fixes.auto_merge` are on.
- **A permitted change is no longer a warning.** #bot-log shows it as `NOTICE`: a changed setting, a hired or moved persona, a restart, a decided approval. Refused acts and faults stay `WARNING` or `ERROR`.
- **The IT team fixes faults from the logs (TASK-099, part 1; off).** The bot groups its own warnings and errors, finds the cause, writes a fix with a test, has two reviews done, and opens a pull request. A Founder merges it. A fix that goes bad stops the work and gets a pull request that undoes it. Founders use `/fix`. Needs migration 0020.
- **Fix: one status card for each project.** Two updates at the same moment no longer post it twice.
- **Fix: the secret scan of a change** also reads added lines that start with `++`, and file names.
- **Fix: "In line behind other projects" shows only when it is true.** A task about to start no longer says it.
- **Fix: checklists in documents show ☐ and ☑** instead of `[ ]` and `[x]`.
- **Fix: a result document holds only the result.** The maker's words to the checker go in a note that the checker reads and the document does not show.
- **Fix: the box of an open project card comes back** when someone closes it by mistake.
- **Fix: headings in project documents.** Headings and rules written by a persona are shown as such, no longer as `##` and `---`. They stay under the chapters of the report, so none can pass as one.
- **A question to the founder is answered part by part.** The Answer form shows the whole question and one box for each part, (ก), (ข) or 1., 2., up to four. The question card keeps its line breaks.
- **Fix: finished answers are not lost.** A network error while posting to Discord keeps the text. An empty, blocked or unfinished model answer is an error, not a success, and a cut one says so. A message or notice whose reply was lost is not posted twice. The first word of a model may take five times the idle limit, at most a third of the run. Permanent provider errors are not retried and refused calls are not billed. Typing stops after every kind of failure.
- **Fix: meetings, tasks and voice notes survive one failed run.** The closing summary gets a second try, and without one the last notes are posted. One failed history read no longer ends a meeting. A task whose run failed is open again and says so in its thread; a message there starts it again with its title and description. A voice transcript is saved also when its summary fails.
- **Fix: a project forgets nothing between runs.** The checker's points stay with the maker until the work is accepted, and the stuck card shows them. Try again after a check that gave no verdict checks the finished work instead of doing it again. Questions and the founder's answers go together to the maker, the checker and the reviewers; the founder's words also reach dependent tasks, the closing report and a new plan version. The maker is told what became of each approved call. The founder's own step has an optional field for what came out of it.
- **Fix: project money and versions.** Add budget is refused while a new version is open (the money was lost). A plan that only drops tasks can be approved. Keep the old plan clears the report's failures. A budget named in the meeting can lower the first budget; the card says where it came from.
- **Fix: a project says when the meeting has no summary**, in the report run and on the approval card.
- **Fix: project notices are tried three times**, and one that was not posted is sent again later.
- **Fix: project documents.** A link written by a model shows its address again, `&amp;` and backslashes no longer show, addresses end before the punctuation or Thai text around them, columns past the 60th are kept, and a Word file that Google refuses goes in as plain Markdown.
- **Fix: a refused link says what to do next.** `analysis_link` refused PDF and Office links without naming the tool that reads them, so sources were dropped.
- **Fix: the checker and the QA reviewers see the founder's answers.** Only the maker got them, so a check could return work twice for something the founder had already answered. The planner is told not to write a criterion the team cannot check.
- **Fix: project documents in Google Docs really use Angsana New.** Google turned the font into Arial when the document came as HTML; it now goes in as a Word file, which keeps the font.
- **Fix: a connection lost in the middle of a Claude answer is retried once.** The raw network error was not recognised, so the answer was dropped and, in a meeting, the closing summary was lost.
- **Document font.** Word files and project documents in Google Docs use Angsana New: Head 1 20 bold, Head 2 18 bold, Head 3, Head 4 and body 16. PDF files do the same when the owner has put the licensed font files on the server; otherwise they use Sarabun as before. `doc_create` accepts heading level 4.
- **QA lenses (TASK-098 Part B; switch `qa.lenses`, off by default).** After the check, a work task goes through reviews of facts and sources, figures and money, security, privacy and law, and the user's view. All findings go back to the maker together, at most 2 times, then the task is stuck. Reviews use the project budget. The facts review needs `tools.search.enabled`. Migration 0019 (with the staff tables) is a held path, applied by hand. Owner guide: `docs/helper/setup.md` 13.u.
- **Autonomous projects (TASK-094; switch `projects.enabled`, off by default).** After a brainstorm the bot writes a report with ten chapters and sends a card. After a Founder approves, the team works in rounds until the project ends: several tasks at once, a check by a second persona, cards for outside steps, questions and budget. One Discord thread for each project. Owner guide: `docs/helper/setup.md` 13.v.
- **A project builds the tool it misses (TASK-096).** A round can ask for a missing tool. The bot writes it, tests it, merges it when it is exactly one tool under `tools/self/`, and the task goes on by itself. Limits: 2 open builds, 3 a day, 2 for each task.
- **Notices are not lost in rooms a persona cannot open (TASK-097).** Code, gap, approval and company-tool messages to their own origin room go out through Praw with the persona's name. Rooms that a person or the model chooses still need the persona's own access.
- **Tool names are not given twice (TASK-097).** Retention keeps the newest gap group. `code.pr_opened` is logged as INFO.
- **Brainstorms continue in the same thread.** `brainstorm_start` inside a closed brainstorm or huddle thread opens it again: the team starts from its last summary, and the participants can change. A new subject still gets a new thread when started from a channel.
- **Ops watcher (TASK-091).** `employee-watch.timer` posts to the admin channel when the bot is down, hung or restarting, a backup fails or goes stale, or an auto-deploy fails; and when it recovers. It runs outside the bot (setup 8.5b).
- **Weekly summary (TASK-091).** From Monday 09:00 the bot posts last week's spend, own tools shipped, new gaps, waiting gap groups and failed code tasks to `spend.report_channel`.
- **Gap reports for hand work (TASK-091).** Personas also record a gap when they did by hand what a small tool should do exactly.
- **Low findings (TASK-091).** Only a Founder can change or reset `spend.daily_ceiling_cents` (G2T090-08). Log lines mask email addresses and valid Thai national IDs; tool results and Discord text do not (G2T090-06). The off-host backup unit sees only the backup folder and the Google credentials (G2T090-07).
- **Red-team Low fixes (TASK-090).** Reminders refuse a 21st active reminder per owner (`too_many_active`, RT-B-07); log masking also covers Discord tokens starting with `O`, `sk-`/`sk-proj-` keys, JWTs, AWS `AKIA` key ids and URL basic-auth passwords (RT-B-08; Thai ID and email are not masked); the unit sets `MemorySwapMax=0` (RT-B-09).
- **Daily spend ceiling (RT-B-06).** `spend.daily_ceiling_cents` (default $30, 0 = off, owner-settable with `/setting`): once today's estimated spend reaches it, new human requests from non-Founders get a short bilingual refusal until the next local day; Founders and agent turns are unaffected. One log event (`spend.ceiling_hit`) and one notice in the spend report channel per day.
- **Off-host backup (B6, TASK-090c).** A daily timer `employee-backup-offsite.timer` encrypts the newest DB and knowledge backups with gpg (AES256, passphrase `BACKUP_PASSPHRASE`) and uploads them to Google Drive, keeping the last 14 of each; see `docs/helper/setup.md` 8.5a.
- **Self-change and self-grow (TASK-088, TASK-089; all switches off).** The bot can change its own code through a pull request from its fork (`code.self_enabled`, migration 0016), and it can grow from recorded capability gaps (`growth.self_grow.enabled`, migration 0017; `/gap list`, `build`, `ungroup`, `dismiss`; `gap_report` for every persona; daily run at `growth.self_grow.hour`). `tools.self.enabled` allows Founder-named self tools under `tools/self/<name>/`. Only a Founder can turn these on. Migrations 0016 and 0017 are held paths, applied by hand on the VPS in that order, and the unit file and code ship together. Owner setup: `docs/helper/setup.md` §12.8.
- **Red-team fixes (2026-12-22).** A run that read outside content refuses MCP writes with `tainted_run`; ClickUp `updateTask` stays allowed when the human named the task id (RT-B-02). Artifact builds are capped at 3 per requester per day, which reverses the TASK-067 "no daily cap" note (RT-B-03). With `APPROVER_ROLE_ID` unset, `APPROVER_ROLE_NAME` must match exactly one role (RT-B-04). One MCP line over 4 MiB ends the session (RT-B-10). Praw lesson cards need the owner to approve (RT-A-08). Gap rows are capped at 200 per day with a human id, 50 per day without one, and 10 per person per day (RT-A-06). Grow rows cannot change authority or sandbox paths (RT-A-01). Setting values are checked after truncation (RT-A-02). Untrusted text escapes every less-than sign (RT-A-04). Gap builds avoid trusted tool names (RT-A-05).
- **Operations.** `JOB_MAX_CONCURRENCY` defaults to `1`. The bot refuses to start when it is 2 and `MemoryMax=2600M` (`bounds:MEMORY_MAX`).
- **Persona settings from Discord (TASK-087).** Owner-only `/persona view|set|reset` changes a persona's name, model, effort and tools from the next run, with no restart. Overrides live in new `ov_*` columns (migration 0015); reset returns to the file or hired value. `-tool` blocks any tool for one persona through a deny list enforced at every offer path and at call time (`tool_denied`); `+tool` grants only the allowlisted `GRANTABLE` tools. Models must be priced and from a configured provider; names are checked against other names, voice forms and common words. Also fixes `/hire`, `/fire`, `/move` and `/dept add`, which passed a string where the staff service reads `actor.ref`. Persona bots need the Change Nickname permission for the server nickname. Praw is editable too: migration 0015 keeps reserved ids out of hired rows only.
- **Brainstorm Forbidden diagnosis (TASK-086).** `brainstorm_start` and `/huddle` check Discord permissions (Praw: create public threads and send; owner: send and embed; others: view and send in threads) before inserting the row and refuse with `missing_permission` naming the persona and permission; `brainstorm.aborted` and `task.failed` now log `step` and `persona`.
- **No empty spend summary (TASK-086).** A day with no usage rows is claimed but nothing is posted (`spend.summary_skipped`); the spend alert and `/budget` are unchanged.
- **Node 24.24.0 (G2T084-03).** The Linux Node pin in `constraints/tools.toml` moves from 24.23.0 to the 24.x security release 24.24.0 (SHASUMS256.txt.asc verified against the pinned release keys). Held path: auto-deploy skips it; run `scripts/node-install.sh` as root on the VPS, then `systemctl restart employee`.
- **Auto-deploy from GitHub master (TASK-085, timer enabled on the VPS 2026-12-04).** `deploy/autodeploy.py` plus a systemd timer (5 min) deploy a `master` commit only when its `ci.yml` run passed; migrations, `deploy/**`, `.github/**` and other held paths stay manual; busy bot defers; failed health rolls back; kill switch `PAUSE`. New CI workflow `.github/workflows/ci.yml` (Ubuntu, pinned actions). `mcp/github/policy.toml` blocks every write tool for repo `assistant` (G1T085-03). One Linux skip in `tests/code/test_workspace.py`. Install and pre-enable checklist: setup.md 8.2.2.
- **Founder role as owner and /restart (TASK-081).** Owner-only features (screen_capture, its approval) accept any member of `FOUNDER_ROLE_NAME` (unique, unmanaged, Administrator) besides the optional `OWNER_DISCORD_USER_ID`. Founders can `/restart confirm:restart` (once per 5 min, audited, exit 75 so launchd/systemd relaunch; refused while the loop breaker is paused).
- **Daily spend summary and alert (TASK-082).** After 09:00 the bot posts yesterday's spend (by provider, model, agents, images, cache saving, month to date) to `spend.report_channel`, and alerts once a day when today's spend reaches `spend.alert_cents` (default $20). `/budget month` added; `/budget view` and `/budget month` are approver-only. Migration 0013.
- **Analysis of many images (`1584c74`).** `analysis_image` reads several attachments and chat-history images in one call.
- **Anthropic stream fix (`1df90c4`).** The stream survives silent adaptive thinking instead of timing out.
- **File library (TASK-083, `4f39b42`).** Category folders, Drive copy and document templates through the `file_library` tool; migration 0014 (`library_categories`, `library_files`). Switch `tools.library.enabled` seeds `off`; Drive roots `library.drive_general` and `library.drive_founder` seed `none` until the owner sets folder ids. Template part names are compared case-insensitively (G2T083-01).
- **Dedicated-host VPS (TASK-084).** `deploy/install.sh --dedicated-host` runs the bot on its own Debian 13 host. The sshd drop-in sets `PermitRootLogin no` (`f000c3c`). `MemoryMax` is 2600M to pass the bot's memory bound check (`bc5a17d`). `ProtectHostname` and `RestrictSUIDSGID` are removed from the unit because bwrap 0.12 fails with them (`ae7267d`).
- **Node 22.13 minimum for MCP servers (`d673669`).** Node below 22.13 is not given the permission-model flag, and MCP servers that need it fail closed. The Node 20 fallback is removed.
- **Linux build pins (`7003768`).** `constraints/tools.toml` and the GitHub MCP binary pin `linux-x86_64`.
- **MCP dump and Google login read the env file (`5d38f97`).** `python -m core.mcp dump` and `google-auth` read `EMP_ENV_FILE`, the same file as the bot.
- **Drive tool pins (`d763f5a`).** Five Google Drive tools are re-pinned from a live VPS dump (P-FL0).

## 0.9.0
- **Images and files (TASK-080).** `image_generate` can edit a picture the human attached or replied to (Google provider and paid tier only; billed as one image). New built-in `file_send` posts SVG, HTML, CSS, JS, TS, Python, JSON, CSV, Markdown, TXT, XML or YAML as one attachment; SVG must pass a namespace-aware XML allowlist. New prompt fragment `images-and-files` (Praw, Nicha, Somo, Pim). Switch `tools.file.enabled` (seeded off). `AGENT_MAX_OUTPUT_TOKENS=8192` recommended so whole files fit in one call.
- **Explicit Gemini context cache (TASK-079).** The stable prompt prefix is cached with `cachedContent` (10 min TTL, single-flight, at most 8 live caches); repeated messages bill at the cached rate. Falls back silently to the plain request.
- **Prompt caching and tool catalog (TASK-078).** Anthropic `cache_control` on the stable prefix; rarely used built-in tools are listed in a catalog and loaded with `tool_use`. Usage records cache read/write tokens (migration 0012).
- **Design study (TASK-077).** `browser_chrome` action `design` (layout, style tokens, motion) and `analysis_video` (scene keyframes plus transcript).
- **Praw manages work (TASK-076).** Edit and cancel bot tasks, reminders and ClickUp tasks.
- **Linux sandbox (TASK-075).** bubblewrap backend for the VPS.
- **Fixes.** Image generation sends the bare model id (it returned 404); the Google SDK's per-call INFO line is no longer logged.
- **Web search MCP (TASK-074).** Personas search the open web through a self-hosted SearXNG (no paid API): new MCP server `search` with a read-only `web_search` tool for every persona; result links can then be read with `analysis_link`. Queries with detected secrets or hidden control characters are refused, results are untrusted and taint the run, nothing about queries is logged. Works on macOS now; the VPS needs the Linux sandbox (TASK-075). SearXNG on 127.0.0.1:18888, systemd unit installed but not started.
- **Voice reliability.** Praw no longer follows founders by default (`VOICE_FOUNDER_FOLLOW`) and can join a room she is told; Gemini outages no longer stop listening or lose replies; replies start sooner (pipelined speech, short answers, fast model).
- **Voice: one person, one account (TASK-072).**
  - A persona that answers in voice joins with its own bot account and speaks with its own voice (`voice:` in the persona file); up to `VOICE_MAX_PERSONA_LINKS` accounts at once, leaving after `VOICE_PERSONA_IDLE_MIN` minutes without speaking. If an account cannot join, Praw speaks with that persona's voice.
  - Only Praw records: a runtime guard refuses recording on any other account.
  - Praw follows members with the Discord role `FOUNDER_ROLE_NAME` (default "Founder") into allowlisted voice channels, with the consent notice before any capture; follow is off when no role or several roles have that name.
  - Voice transcripts name the persona that actually answered. Voice talk writes a transcript file instead of posting 🎙️ lines; silent chunks never reach STT; voice turns are answered by voice only.
- **Brainstorm memory (TASK-071).** Brainstorms and huddles stop going in circles.
  - Each turn sees the speaker's own earlier messages and a board (agreed, still debated, open questions, who proposed what) that a cheap model updates after every round; the board also feeds the summary.
  - A persona with nothing new passes (`brainstorm_pass`) and posts nothing; a round where everyone passes closes with the owner's summary.
  - The owner is asked every 2 rounds whether the topic is covered. A repeat trip also closes with a summary.
  - Turn text now appears when the turn ends instead of streaming.
- **Personas start brainstorms and tasks before reading files**, so they are no longer refused as `tainted_run`.
- **Voice talk (TASK-070).** AI personas in a voice channel listen and answer by voice.
  - The bot starts listening when it joins, after the consent notice, opt-out button and notice delay.
  - Speech that starts with a persona name (Thai or English, with น้อง/พี่/คุณ) is posted as `🎙️ name: text`; the persona answers in the voice text chat and speaks the answer.
  - Role words never trigger; common-word Thai names need an honorific or the English name. Saying only a name and pausing makes the next utterance within 8 s count.
  - Anything else is discarded right after transcription. No audio is stored; no transcript text goes to logs.
  - Replies are text only while music plays. Voice turns go through the loop breaker.
  - Meeting notes can start and stop on top of talk with one capture.
- **Music and voice fixes.** davey pinned to 0.1.7, because davey 0.2 left the DAVE voice encryption not ready and audio was dropped. Music searches retry once with "song" when YouTube returns nothing. Play replies say whether the song really started. `/music queue` is public with an Up next list. Failures log a safe reason.
- **Reminders and appointments (TASK-066).**
  - Any persona can set reminders from plain Thai or English, one-off or recurring (daily, weekdays, weekly, monthly).
  - Commands: `/remind list` and `/remind cancel`.
  - Daily notes for tasks due today, tomorrow or already overdue; an optional morning digest.
  - Mentions only of people tagged in the message; never @everyone or roles. Seeded off (`reminders.enabled`).
  - The owner signed off residuals R-R1 and R-R6.
- **No budgets or count caps (TASK-067).** Usage is still recorded and `/budget view` shows spend.
  - Removed: spending levels, per-job cost caps, and per-day or count caps (builds, code tasks, MCP calls per day, brainstorm turns, task follow-ups, web search per hour and per day).
  - A loop breaker pauses agent turns instead:
    - on repetition;
    - optionally on a no-human streak;
    - on spend above `loop.spend_10min_cents` (default $10 per 10 minutes, including live worker jobs, which it cancels).
  - A human message or `/loop resume` continues. Every security limit is kept.
- **Music for everyone (TASK-069).** `tools.music.enabled` is on; the owner accepted R-M1.
  - `/music play song:` takes a YouTube search term or a link.
  - deno runs player JavaScript without JIT.
  - Needs `VOICE_ENABLED=true`.
- **Department huddles (TASK-068).**
  - `/huddle start topic: extra: extra2:` in a department's 💬-general channel opens a thread where that department's AI personas, plus named personas from other departments, take turns in view of everyone. People can join the conversation in the thread.
  - Turns use a fixed read-only tool set; no approvals, tasks or MCP calls are possible from inside a huddle.
  - There is no turn cap. A huddle ends when the head calls `brainstorm_end`, someone runs `/huddle end`, or the loop breaker stops it.
  - One huddle per channel at a time. Channels are mapped with `dept.channel.<code>`.
- **Fixes.** `/setting view` splits long lists.
- **Quality.** 3453 tests pass, 0 warnings. Gate 1 and Gate 2 passed with conditions, all fixed. Stage 6 passed.

## 0.8.0
Phase 3C rounds A and C (TASK-063, TASK-065). All new switches are seeded off.
- **Every image can be read.**
  - GIF, BMP, TIFF and oversized photos are converted in the sandbox (first frame, size capped) before the vision call.
  - HEIC goes straight to paid-tier Gemini. The Claude fallback and AVIF are refused with a hint to send JPEG or PNG.
  - `analysis_pdf ocr=true` reads up to 3 scanned pages per call.
  - `analysis_docs media=list|m<i>` lists and reads images inside Word, PowerPoint and Excel files.
  - `analysis_image preview=p1..p3` reads Discord link-preview images, from Discord's proxy hosts only.
- **`doc_create`.** Creates docx, xlsx, pptx and Thai PDF files and posts them to chat.
  - Office files are written by a sandboxed stdlib writer: no formulas, macros or external links, and the bytes are deterministic.
  - PDFs use pinned fpdf2 and uharfbuzz with the Sarabun fonts.
  - Text is masked before rendering.
- **`web_search`.** Google Search through Gemini grounding (paid tier only).
  - Google redirect links are resolved by one pinned request; only checked origin URLs are shown and can then be opened with `analysis_link`.
  - Caps: 5 per run, 30 per agent per hour, 200 per day.
  - Cost is recorded under the new budget purpose `search` (migration 0009).
- **`calc`.** Exact decimal arithmetic, VAT add and remove, withholding tax at 1/2/3/5%, discount chains and compound interest, rounded half-up to the satang. No code is executed; calc does not taint a run.
- **Security.**
  - Gate 1 passed with conditions G063-01..09.
  - Gate 2 passed with conditions; G2T063-01..03 are fixed.
  - Before enabling:
    - Discord preview hosts (P-IM4 or owner acceptance)
    - owner acknowledgement of HEIC (with EXIF/GPS) going to Gemini
    - opening the Office samples in Word, Excel and PowerPoint (P-DC1)
    - a live Google grounding probe (P-WS2) and owner sign-off on the Google grounding terms (OR-1) and on queries going to Google (R-A1)
- **Quality.** 3333 tests pass, 18 skipped, 0 warnings on dd13a8e (round A alone: 3118). Tester mutation check: 38 of 39 mutants killed; the remaining one is equivalent.
- **Round C (TASK-065).**
  - `analysis_audio` transcribes audio attachments up to 15 minutes, Thai and English. Audio is converted in the sandbox (format and codec whitelists, 900 s cap), sent to paid-tier Gemini in 5-minute chunks, and billed as stt seconds.
  - `screen_capture` captures the Mac's screen.
    - Only the owner (`OWNER_DISCORD_USER_ID`, holding the approver role) may ask, in an allowlisted channel, from a run that is not tainted.
    - Every capture needs an HQ card. Anyone may reject; only the owner may approve.
    - The capture happens after approval and the image is posted to the requesting channel.
    - The optional description is Gemini-only. Migration 0010 adds the approval kind.
  - `data_analyze` analyses CSV, TSV and Excel files.
    - Exact decimals, Thai digits and baht amounts.
    - Dates from Excel and from text, including BE years and Thai month names, grouped by day, week, month, quarter or year.
    - Operations: filter, group, pivot, sort and describe.
    - Optional xlsx export through doc_create.
  - `/setting view` now splits long lists instead of cutting them at 2000 characters.
  - Gate 1 passed with conditions G065-01..11. Gate 2 passed with conditions; G2T065-01..05 are fixed. ffmpeg 9.1 was checked against current advisories.
  - Company docs search was dropped by the owner, who keeps the existing knowledge tools.
- **Deferred to the VPS phase:**
  - worker uid split, then browser, music and cmd
  - `diagram` and charts
  - web-page screenshots with description
  - YouTube captions
  - a Linux HEIC path

## 0.7.0
- **Built-in tools (Phase 3B).** Trusted tools in `tools/`, offered by department from `tools/access.toml`. Every step that touches untrusted bytes runs in the macOS sandbox with time, size and memory caps, and output returns to the model wrapped as untrusted (taint set).
  - Round 1: `analysis_link`, `analysis_pdf` (vendored pypdf 7.2.0), `analysis_docs`, `analysis_image` and `analysis_code`. `cmd` is built but stays off until the worker uid split.
  - Round 2: `browser_chrome` (headless Chromium via Playwright: read text or screenshot a public https page) and `compression` (zip, unzip and tar with zip-slip, symlink, member-count and size-bomb guards). File names are UTF-8: Thai names survive create and extract (zip sets the UTF-8 flag, tar.gz uses PAX), zips without the UTF-8 flag are read as UTF-8 and then as Thai Windows cp874, and extracted text drops a UTF-8 BOM.
  - Round 3: `discord_music` plays company files, chat attachments and links (yt-dlp, including YouTube) in a voice channel. Requests stack in a queue (20 tracks, 5 per person; the reply says how many are ahead). `/music skip | stop | queue | volume`; volume is 0–150% and changes the playing track right away. Owner decision: internal listening only.
  - `analysis_security` (chat links and files), `security_code` (secrets, OSV dependency lookups, bandit) and `security_site` (passive headers, TLS and DNS checks on owner-allowlisted domains only).
- **Reading links.**
  - Agents see Discord's link previews (site, title, description) as untrusted text. When a message has a link but no preview yet, it is fetched once more after 1.5 s.
  - A Cloudflare bot check is reported as `blocked_by_bot_check` and is never solved or bypassed.
  - A page that is only scripts tells the agent to say so and ask for a screenshot or the text.
  - `analysis_link` also reads attached `.html`, `.txt`, `.md`, `.csv`, `.json` and `.xml` files. `raw=true` returns the source code, for HTML exported from a design tool whose content is built by scripts.
- **Fetch safety.** A public-web proxy mode with a per-proxy token (Bearer or Basic) allows public unicast IPv4 only; the connected peer is re-checked after every redirect. URLs count only when they come from human messages.
- **Sandbox.** The typed rule set (`mach`, `register`, `lookup_re`, `reads`, `shm`) replaces raw profile text. `.tools` and `.venv-tools` are refused as write paths.
- **Pinned installer.** `scripts/tools-install.sh` with `constraints/tools.{in,lock,toml}`:
  - Pinned versions: Playwright 1.65.2 with chrome-headless-shell 1255, yt-dlp 2026.11.23 with yt-dlp-ejs 0.8.0, deno 2.9.8, static ffmpeg 9.1 and bandit 1.9.4.
  - Every download is checked against a sha256 pin. ffmpeg and deno are checked for an exact codesign TeamIdentifier, and Chromium for an ad-hoc signature.
- **Fixes.**
  - A clear name call (for example "พราว…") now beats the active conversation and the task-thread owner.
  - `analysis_image` falls back to Claude vision when the Gemini paid tier is unconfirmed or Gemini answers rate_limited, unavailable or timeout.
  - MCP results keep embedded resource text.
  - Agents always reply after max tool rounds.
  - A killed git or ps child is always reaped.
- **Quality.** Tests run with `filterwarnings=error`: 2736 passed, 0 warnings. The startup log is clean.
- **Migration 0008.** Built-in tool settings and counters.
- **Status.**
  - All new tool seeds are `off`.
  - The owner enables `compression` and the security tools. `security_site` needs company domains in `tools/analysis/security/domains.toml`.
  - `browser_chrome`, `discord_music` and `cmd` stay off until the worker uid split (R-B1, R-M1). They also need a CVE check of the bundled binaries first.
  - Security Gate 2 passed with conditions. G2T062-01 to -07 are closed.

## 0.6.0
- **Code tasks (Phase 3A).** Praw and the Dev team (Tek, Bank, Fon, Qin, Dew, Anan) can call `code_task` on a company GitHub repo. A sandboxed Agent SDK worker edits the code and runs the tests, the host commits as the persona (`<name> (AI)`, the bot's noreply email), pushes an `ai/ct-…` branch and opens a pull request. Follow-ups (`task=CT-…`) continue on the same PR and read review comments from members and collaborators only. Humans always merge.
- **Safety.** The GitHub token never enters the sandbox: clone and push run in the bot with a 0600 credential file. Push is limited to `ai/*` branches, never forced, never the default branch. Host post-checks run on the staged index: no CI files or local actions, no gitlinks, no symlinks out of the tree, no oversized files, no secrets. Untracked build output (`__pycache__`, `node_modules`, …) never enters a commit.
- **Sandbox hardening (also covers 2B).** Write roots are children-only, so a sandboxed process cannot rename or replace a granted folder; host git runs on a worktree the sandbox cannot reach; workspaces are deleted fd-safely. The read set follows the interpreter's real `sys.path`, so venv and pip work inside the sandbox.
- **Secret scrubbing (both phases).** On macOS any same-uid process can read another's exec-time environment. Launchers now pass only `EMP_ENV_FILE` and the bot loads it in-process; job secrets travel on stdin; every spawn passes an explicit `env`; `dev-discord.sh` starts the bot with `env -i`. Owner-accepted residual: third-party MCP servers still receive their own token in their environment.
- **GitHub policy.** `merge_pull_request`, `push_files`, `create_or_update_file` and `delete_file` now need an HQ card.
- **Agents always answer** (from 0.5.1) and **`/code list | show | cancel`** (settings channel, approver).
- **New settings.** `code.enabled` (seeds `off`), `code.tasks_per_day` (5 per department), `code.task_cap_cents` (300), `code.task_timeout_s` (2400), `code.worker_max_turns` (80), `code.workspace_max_mb` (500). Env `CODE_COMMIT_EMAIL`.
- **Migration 0007.** Adds `code_tasks`, the `code` counter kind, audit scope `code`, action `push` and usage purpose `code_task`.
- **Status.**
  - Security Gate 1 rejected the first spec (same-uid procargs), then passed with conditions after the scrubbing remedy. Gate 2 failed once (root-swap race), then passed with conditions; G2T060-01 to -05 are fixed.
  - Tests: 2115 passed. Live smoke on `Lab-Work-Space/ai-sandbox`: new task → PR, follow-up from a review comment, merge attempt → HQ card (PR stays open), cancel.
  - Owner setup and the pre-enable checklist: `docs/helper/setup.md` §12. The org is on the free plan, so private repos have no rulesets; the DEV repo scope is limited to `ai-sandbox`.

## 0.5.1
- **Agents always answer.** When every round calls a tool, the agent gets one more round without tools to write its reply. Before, a run that hit the limit did the work but sent nothing. `AGENT_MAX_TOOL_ROUNDS` now defaults to 8 (was 5).
- **More Google tools.** 16 Google tools that were refused at registration are now offered: names such as `file_name`, `source_format` and `direction` are allowed, and `manage_event` drops `attachments` and `conference_uri`. `insert_doc_image` stays off (it fetches an outside URL).
- **MCP start-up.** A server now gets 60 s to initialise (was 30 s); ClickUp needed more on its first sandboxed start.
- **Live smoke, all of Phase 2.** Reads and writes on ClickUp, Google, GitHub and Hostinger (a VPS restart), the irreversible card's approve and reject paths, and refusal of the settings and payment classes, all through Praw on Discord.
- **Cleanup.** Removed the empty `mcp/calender` and `mcp/discord` folders.

## 0.5.0
- **Self-built artifacts (Phase 2B).** Agents can ask for a skill, a tool, an MCP server or a plugin (a bundle of those parts). An Agent SDK worker builds it inside a sandbox. Nothing runs until a human approves the exact build on an HQ card.
- **Build sandbox (macOS).** The worker and each sandboxed child run under `sandbox-exec` with a deny-default profile. Egress goes through a CONNECT allowlist proxy. The model key stays outside the sandbox: a forwarder swaps in the key on the way out. The bundled Agent SDK CLI is sha256-pinned, and the worker venv is hash-pinned (`scripts/artifact-worker-install.sh`).
- **Linux is not supported yet.** Builds are refused there (`sandbox_unavailable`) until the Linux unit is built.
- **Checks and approval card.** Static checks and an OSV advisory lookup run before the card. The `artifact_enable` card shows the hash, hosts, secret names and allow-list. Approval enables only that hash; a changed file is disabled.
- **`/artifact` commands.** `list`, `show`, `enable`, `disable`, `delete` and `narrow`. `narrow` changes a pending card only, and it never widens access.
- **Agent tools.** `artifact_request` asks for a build. `skill_use` reads an approved skill as advisory text and grants no tools. Praw and department heads can use both.
- **Phase 2A servers under the sandbox.** The four company MCP servers now start inside the same sandbox, without `.env.local`.
- **New settings.**
  - `artifact.enabled` (default `on`).
  - `artifact.builds_per_day` (default 3 per department; failed builds count).
  - `artifact.build_cap_cents` (default 200, the cost cap per build).
  - `artifact.build_timeout_s` (default 1800).
  - `artifact.worker_max_turns` (default 60).
- **Worker env.** `ARTIFACT_WORKER_MODEL` (default `claude-opus-5-5`), `ARTIFACT_WORKER_ANTHROPIC_KEY` (a separate key; it falls back to `ANTHROPIC_API_KEY` when unset) and `ARTIFACT_WORKER_VENV`.
- **Migration 0006.** Adds the `artifacts` and `artifact_versions` tables and the `artifact` code kind.
- **Status.**
  - Security Gate 1 was a CONDITIONAL_APPROVE with conditions G050-01 to G050-17. Gate 2 was PASS_WITH_CONDITIONS. G2-01 to G2-07 are fixed (closure in `docs/security/2026-11-25-gate2-task050.md` §9); G2-08 and G2-09 (Info) stay open.
  - Full suite: 1828 passed, 1 skipped, no xfails.
  - Phase 2A live: Hostinger, GitHub, ClickUp and Google are installed, tool hashes pinned and read calls tested through Praw. ClickUp overrides `@modelcontextprotocol/sdk` to 1.32.2; one high remains (zod 3.x memory exhaustion, no 3.x fix), contained by the sandbox. Google is live too: `pysocks` is added to its lock (httplib2 ignores the proxy without it), and `python -m core.mcp google-auth` now drives the sign-in and waits for the credentials.
  - Live smoke through Discord: a skill, a tool and an MCP server were built on the real API in the real sandbox, approved on HQ cards, enabled, and called by Praw (`skill_use`, the tool and the MCP tool through the gateway).
  - Worker prompt fixes from the live run: a Python MCP server must ship `requirements.lock` (empty when it uses only the standard library), and the plugin prompt now carries each part's layout and keeps tests inside the parts.
  - Docs: `docs/helper/setup.md` §11, `docs/helper/local-dev.md` and `docs/development/architecture.md` §11.

## 0.4.1
- **Audit for cut-off writes.** A write that runs past its time budget is now audited as `tool_timeout` instead of being lost.
- **Daily cap.** The MCP daily cap counts only the last 24 hours. Before, it kept old counts after a restart.
- **Install script.** `scripts/mcp-install.sh` now:
  - removes the download on every exit;
  - checks the new binary hash before it replaces the old binary;
  - has its temp folder git-ignored.
- **Approved cards after a restart.** Pending approved cards now run in parallel, and a card that is too old to run logs `mcp.replay_stale`.
- **Service names next to Thai text.** A service name typed directly next to Thai text, for example "เช็คgithubหน่อย", now loads that service's tools.
- **Lean.**
  - A tool that fails to register is no longer retried on every offer.
  - The ClickUp scope cache is capped.
  - Three unused fields and one unused method are removed.

## 0.4.0
- **Company tools (Phase 2A).** Agents can reach ClickUp, GitHub, Google Calendar, Drive, Docs and Sheets (no Gmail), and Hostinger (VPS only), through pinned MCP servers behind one policy gateway. Praw has every service. Department heads have their own department's services and write only inside their scopes. Irreversible actions need an approval card for humans at HQ.
- **Gateway rules.** Tools default to blocked. Unknown or changed tools are blocked until classified. `settings` and `payment` classes are always refused. Every non-read call and every refusal is audited with a hash of its args, and the results come back as untrusted text.
- **`/mcp status`** shows each service's state, tool counts, restarts and calls in 24 hours (approver role, settings channel).
- **New settings.** `mcp.enabled` is the kill switch (default `on`). `mcp.calls_per_min`, `mcp.writes_per_min` and `mcp.calls_per_day` set the rate limits.
- **Install.** `scripts/mcp-install.sh` installs the pinned servers and checks each download against its sha256 pin.
- **Migration 0005.** Adds the `mcp_irreversible` approval kind and the `mcp` audit scope.
- **Docs.** Owner setup in `docs/helper/setup.md` §10, MCP sections in `docs/helper/local-dev.md` and `docs/development/architecture.md` §10.
- **Status.**
  - Security Gate 1 and Gate 2 were both conditionally approved, and the Gate 2 code findings are fixed.
  - MCP ships **disabled in practice**: every tool hash is PENDING, so nothing can be called until the owner installs the servers, fills the hashes and adds tokens.
  - Enabling MCP on production also needs the hashed lock regenerated (G2T040-03).

## 0.3.2
- **Budget price table.** It now uses verified prices instead of placeholders:
  - Claude Opus 5.5: $4 / $20 per 1M tokens (input / output).
  - Claude Sonnet 5.5: $2 / $10.
  - Claude Haiku 5.5: $0.10 / $0.50.
  - Gemini 3.1 Flash-Lite: $0.25 / $1.50.
  - Gemini 3.8 Flash: $1.50 / $7.50. This is the list price from 2027-01-01; the 2026 promo is half that, so budgets never under-count.
  - Gemini image: $0.067 per 1K image.
- **New test.** The reply-gate tier2 now has a test for a provider error or timeout: the gate stays silent and logs `gate.tier2_failed`.
- **Docs.** The test report has a re-check addendum, and this changelog was added.

## 0.3.1
- **`/dept add` reports partial setup.** When the department row is created but the channel or head step fails afterwards, the command replies `dept_partial`.
- **More G1 keyword forms.** G1 routing now also matches irregular and prefixed keyword forms.
- **Log hardening.** A log field built from an exception code is now converted to text before it is cut to length.
- **Security.** The Gate 2 re-check passed.

## 0.3.0
- **Lessons.** When a task finishes, the persona proposes reviewed lessons, coded `LSN-<DEPT>-NNNN`. Fixed G1 rules route each lesson to the department head or to the humans at HQ.
- **Versioned overlays.** Approved lessons go into a versioned secondary prompt for each persona and each department. It is appended last as untrusted data, and it can be rolled back. Main prompts are never written.
- **Staff commands.** `/hire`, `/fire`, `/move` and `/dept add`. Personas live in a runtime store and are hot-reloaded.
- **Lesson and overlay commands.** `/lesson` and `/overlay`.
- **New settings.** `growth.lessons_per_day` and `growth.overlay_max_chars`.
- **Migration 0004.**
- **Fixes from live testing:**
  - Task threads open in the tasks channel when the assignee cannot see the origin channel.
  - Thread creation now works on py-cord 2.8.
  - Gemini returned empty answers; `complete()` now floors the output-token limit at 256.
  - The classifier and the reply-gate tier2 now use Flash-Lite.
  - The classifier's money rule now follows `value_thb`.
  - A deadlock in overlay rebuild is fixed.

## 0.2.0
- **Discord bots.** 20 persona bots, plus a System log bot that posts to `#bot-log`.
- **Approvals.**
  - Department and HQ approvals.
  - Task and approval codes.
  - Edit and soft-cancel.
  - Audit log.
- **Runtime settings.** Changed in the settings channel with `/setting`.
- **`/task` and `/approval` commands.**
- **Typing indicator** shown while a persona replies.

## 0.1.0
- **Core.** Engine, tools, knowledge store, budgets, job runner and CLI harness.
- **Storage and deploy.** SQLite, with a native systemd deploy.
