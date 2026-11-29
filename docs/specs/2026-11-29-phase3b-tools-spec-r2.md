---
title: "Phase 3B — built-in tools, rounds 2–3 and security (spec, TASK-062)"
date: 2026-11-29
status: ready for Gate 1
design: docs/specs/2026-11-29-phase3b-tools-design.md §10 (owner decisions 2026-11-29)
round1: docs/specs/2026-11-29-phase3b-tools-spec.md
---

# Phase 3B — rounds 2–3 and security (spec)

Decisions applied by the main thread (owner: "use the recommendation"): every open question in §13 takes its bracketed recommended answer, except the items that need the owner (OQ-M3 ffmpeg source, OQ-S2 OSV disclosure, the R-B1 and R-M1 sign-offs, the `domains.toml` list), which are listed in §13 as owner items. All six new tools seed off.

## Contents
- 0. Code facts that bind this round
- 1. Module and file layout
- 2. Actors and boundaries
- 3. Shared framework edits
- 4. browser_chrome
- 5. compression
- 6. discord_music
- 7. analysis_security, security_code, security_site
- 8. Diagrams
- 9. Contracts
- 10. Security notes
- 11. Probes
- 12. Tests and invalidated assertions
- 13. Open questions and owner items
- 14. Book

## 0. Code facts that bind this round
- **F-R1.** `loader._check` refuses any SPEC key outside `{name, description, parameters, class, timeout_s, setting}` plus `needs_human_trigger` and `sandbox` (`bad_keys`). This round adds optional `slots` (§3.1).
- **F-R2.** The loader imports every `tool.py` at startup and the framework test asserts `failed == {}`. A `tool.py` must not import playwright, yt_dlp, bandit or any binary at module level; those imports happen only inside sandbox children. A missing install is a call-time token `not_installed:<what>`, never a startup ERROR.
- **F-R3.** Wrapper order: allowed, `tool_enabled`, backend, approver, class semaphore (`read` 4, `write` 2, `busy` after 10 s), then taint unless `untainted(name)`. UNTAINTED is only `respond` and `task_update` plus the `approval_` and `brainstorm_` prefixes (G2T061-04). Every new tool taints.
- **F-R4.** `tctx.urls` is built only for `human_message` triggers (G2T061-01); `svc.url_ok` enforces D8.
- **F-R5.** Public-mode `EgressProxy` accepts only `Proxy-Authorization: Bearer <token>`; its 407 has no `Proxy-Authenticate`; `MAX_TUNNELS = 16`; CONNECT only (absolute-form GET gets 405).
- **F-R6.** `build_profile` allows four mach services (`MACH_ALLOW`), refuses unfiltered allows other than fork, exec, sysctl-read and file-read-metadata, and refuses `iokit-open` and `appleevent-send`; `MACH_DENY` includes `com.apple.lsd*`, `com.apple.windowserver*`, `com.apple.xpc.launchd*`; no `mach-register`.
- **F-R7.** `runtime_reads(cmd)` returns `()` for binaries other than python/node, so a dynamically linked Homebrew binary cannot load its dylibs in the sandbox; only static or system-linked binaries work.
- **F-R8.** `MacosBackend._check_paths` refuses anything under or above `~/Library`; `PLAYWRIGHT_BROWSERS_PATH` must point to a project-owned dir.
- **F-R9.** `fetch_child.run` is GET-only, always writes `cfg["out"]`, follows redirects internally, returns `final_url, content_type, charset, bytes, redirects`, and fails on non-2xx (`http_error:NNN`); `net.fetch` hardcodes `out=R/dl/body`.
- **F-R10.** Voice: one `VoiceSession` per process; only the Praw intake client joins voice (`VoiceManager`; `ctx.voice_manager` exists only when `VOICE_ENABLED`). `VoiceSession.play` waits at most 300 s. TTS `Speaker._speak` calls `s.play(...)` without checking current playback. Opus loads through `discord.opus.load_opus` (`mgr.opus_ok`). No ffmpeg is used or installed.
- **F-R11.** py-cord 2.8.1 `FFmpegAudio._spawn_process` runs `subprocess.Popen(args, ...)` with no `env=` and outside any sandbox; it must not be used. `discord/oggparse.py` `OggStream.iter_packets` exists.
- **F-R12.** `ctx.sink.send_file(filename, data, content)` sanitizes the filename and passes `suppress_embeds=True` (precedent: image_generate).
- **F-R13.** `vision.describe(app, tctx, image, question)` does budget, paid tier and provider checks, then records purpose `vision`; Anthropic refuses images over 5 MiB and heic.
- **F-R14.** Anan is `dept: dev`; access is per department, so "Anan only" cannot be expressed without a framework change (OQ-S1).

## 1. Module and file layout
MOD-TOOLS / TASK-062. The builder checks the on-disk folder case first.

New:
- `tools/browser/chrome/tool.py`, `child.py` (Playwright sync API, sandbox only)
- `tools/compression/tool.py`, `child.py` (stdlib zipfile, tarfile)
- `tools/discord/music/tool.py`, `dl_child.py` (yt-dlp library), `ffmpeg_args.py` (constant argv builder)
- `core/voice/music.py`: `MusicPlayer` (queue, worker, `OggOpusSource`)
- `tools/analysis/security/chat.py` (`analysis_security`), `code.py` (`security_code`), `site.py` (`security_site`), `child.py` (no-network inspection), `rules.py` (secret patterns as data), `domains.toml` (owner allowlist)
- `core/tools_builtin/pins.py`: `verify(name) -> path | None`, cached per process by (inode, size, mtime)
- `constraints/tools.in`, `constraints/tools.lock` (hashes), `constraints/tools.toml` (binary pins)
- `scripts/tools-install.sh`
- `.gitignore`: `.venv-tools/`, `.tools/`, `music/*` except `music/.gitkeep`

Edits: loader.py, service.py, net.py, fetch_child.py, core/sandbox/{__init__,macos,proxy}.py, core/settings/service.py, tools/access.toml, core/voice/{session,tts,ext}.py, docs/helper/setup.md.

## 2. Actors and boundaries
- Callers are personas (§9.4; Praw has all). Music also requires a human in the bot's voice channel at call time.
- Untrusted: web servers and page JS (browser), media sites and yt-dlp extractor inputs (music), archive bytes (compression), chat URLs and files (security chat).
- Trusted fixed hosts: `dns.google` (DoH) and `api.osv.dev` (OSV, D3 exception, §7.2).
- All processes run as the owner's uid (R-0). New children: (e) browser child — venv python, Playwright node driver, chrome-headless-shell, public_web egress; (f) music download child — venv python with yt-dlp plus deno, public_web egress; (g) ffmpeg child, no network; (h) compression child, no network; (i) security child and bandit run, no network.
- The bot process parses only magic bytes (PNG/JPEG sniff, `OggS`/`OpusHead`), Ogg pages of ffmpeg output (pure-Python `oggparse`, named exception) and OSV JSON from a fixed host (named exception).

## 3. Shared framework edits
### 3.1 Loader and service
- `MODULES` adds `browser_chrome: tools/browser/chrome/tool.py`, `compression: tools/compression/tool.py`, `discord_music: tools/discord/music/tool.py`, `analysis_security: tools/analysis/security/chat.py`, `security_code: tools/analysis/security/code.py`, `security_site: tools/analysis/security/site.py`.
- Optional SPEC key `slots` (int 1..4): a per-tool semaphore acquired after the class semaphore, same 10 s `busy` rule. Browser 1, music 2, security_code 1. `_check` allowed set becomes `_KEYS | {"needs_human_trigger", "sandbox", "slots"}`; `slots: 0` gives `bad_slots`.

### 3.2 Proxy, public mode only
- `_authed` also accepts `Basic base64("tool:" + token)`, compared with `hmac.compare_digest` against the exact expected bytes; Bearer stays for fetch_child.
- 407 adds `Proxy-Authenticate: Basic realm="sandbox"`. A CONNECT with no Proxy-Authorization logs INFO `reason=auth_challenge` (Chromium always probes first); a wrong value logs WARNING `reason=auth`.
- New ctor kwarg `max_tunnels` (default 16) fed from SandboxSpec. Normal mode unchanged.

### 3.3 SandboxSpec
- New fields `tunnels: int = 16` and `rules: str = ""`. `rules` names a fixed rule set in macos.py, `EXTRA = {"chromium": {...}, "deno": {...}}`, each holding extra mach global names (checked by `check_mach`, so MACH_DENY still applies) and extra filtered SBPL allows (typed fields only, per §15 G062-01 and the Gate 1 addendum: `mach`, `register`, `lookup_re`, `reads`, `shm`; chromium = `register` and `lookup_re` of `^org\.chromium\.Chromium\.MachPortRendezvousServer\.[0-9]+$`; a broad regex such as `^org\.chromium\..*` is refused), passed to `build_profile(extra=...)`. Validation unchanged: no unfiltered allow, no iokit, no appleevent.
- Contents come only from probe P-BR1 / P-MU1 results and are a Gate 1 item. Unknown `rules` raises `ValueError("sandbox_spec_invalid")`.

### 3.4 Fetch
- `net.fetch(..., out_name="body", extra=None)`; `extra` whitelisted to `{"chain", "headers", "cert", "any_status"}`.
- fetch_child adds: `chain` = list of `{status, scheme, host}` per hop (no path or query); `headers` = list of names (values ≤ 512 chars; `Set-Cookie` returns attribute names only, never values); `cert` from `conn.sock` after the response = `getpeercert()` subject CN, issuer O/CN, notBefore, notAfter, ≤ 20 SAN DNS names, `version()`, `cipher()[0]`; `any_status` = a non-2xx returns ok with the status and no body error.
- `out` filename checked against `^[a-z0-9_.]{1,32}$`.

### 3.5 Pins and install (pattern: scripts/artifact-worker-install.sh)
- `constraints/tools.in`: exact pins `playwright==<v>`, `yt-dlp==<v>`, `yt-dlp-ejs==<v>`, `bandit==<v>`; lock with hashes, `--only-binary=:all:`.
- `constraints/tools.toml`: `[playwright] version`; `[chromium] revision`, `url.<plat>`, `sha256.<plat>` (chrome-headless-shell zip for that revision), `exe_sha256.<plat>`; `[ffmpeg] version`, `url.<plat>`, `sha256.<plat>` (static build, F-R7; source is OQ-M3); `[deno] version`, `url.<plat>`, `sha256.<plat>`.
- `scripts/tools-install.sh`: (1) venv `.venv-tools` with `pip install --require-hashes --only-binary=:all: --no-cache-dir -r constraints/tools.lock`; (2) check dist-info versions; (3) `curl --proto '=https' --tlsv1.2 -fL` each archive, check sha256, unzip into `.tools/ms-playwright/chromium_headless_shell-<rev>/`, `.tools/bin/ffmpeg`, `.tools/bin/deno`; (4) an empty pin prints the computed hash and exits non-zero until committed; (5) `ffmpeg -hide_banner -encoders` must list `libopus`.
- Runtime: `pins.verify(...)` at first call, never at startup: sha256 of the chromium exe, ffmpeg and deno, plus dist-info versions. Mismatch gives `not_installed:<name>`; ERROR `tools.pin_mismatch` only when the file exists but differs.
- Update policy: playwright/chromium bumped within 14 days of a Chrome stable release fixing an in-the-wild exploit, otherwise monthly. yt-dlp: pin plus a bump script, never `-U`, never auto-update; bump when `music_source_failed:extractor` appears (expected every 2–6 weeks for YouTube). Every bump is a reviewed commit plus an OSV or pip-audit run.

### 3.6 Settings
Append to `_TOOL_SEEDS`, all `"off"`: `tools.browser.enabled`, `tools.compression.enabled`, `tools.music.enabled`, `tools.security.enabled`, `tools.security_code.enabled`, `tools.security_site.enabled`. No migration (scope `tool` and purpose `vision` exist since 0008).

## 4. browser_chrome (read, everyone, timeout_s 100, slots 1)
### 4.1 Flow
1. Common pre-conditions; `url_ok` (D8, human_message only).
2. `http://` upgraded to `https://` (provenance checked on the original). If https fails: `https_only` with the hint "try analysis_link".
3. `pins.verify("browser")`. 4. `rundir(work=True)`.
5. Child: venv python `-I -B child.py`, stdin `{url, action, wait_ms, full_page, offset, max_chars, token, out_dir}`. Correction (2026-11-30): the proxy port comes from `HTTPS_PROXY` (set by the sandbox wrapper), not stdin; stdin `port` is only a fallback (`child.py:58`).
6. SandboxSpec: `label="tool.browser"`, `public_web=True`, `proxy_token=token`, `tunnels=32`, `rules="chromium"`, `cpu_s=60`, `fsize_mb=64`, `nofile=2048`; read = `runtime_reads(venv python)` + tool_dir + `.tools/ms-playwright/<rev>` + `/Library/Fonts`; write = rd.writes.
7. Env exactly: `PATH=/usr/bin:/bin`, `HOME=R/home`, `TMPDIR=R/tmp`, `LANG=C.UTF-8`, `PYTHONDONTWRITEBYTECODE=1`, `PLAYWRIGHT_BROWSERS_PATH=<.tools/ms-playwright>`, `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1`. No proxy vars; the child passes the proxy explicitly.
8. Wall timeout 85 s; RSS watchdog `rss_mb=1536` on the process group.

### 4.2 Child (Playwright sync API)
- `chromium.launch(headless=True, proxy={"server":"http://127.0.0.1:<port>","username":"tool","password":token}, chromium_sandbox=<P-BR2, default False>, downloads_path=R/tmp, args=ARGS, env=<same explicit env>)`. Expected (`assumed`, P-BR3): the token travels only over the driver pipe and CDP, never argv.
- `ARGS` (PASTE VERBATIM): `["--proxy-bypass-list=<-loopback>", "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1", "--disable-gpu", "--mute-audio", "--no-first-run", "--disable-extensions", "--disable-sync", "--disable-background-networking", "--disable-component-update", "--disable-breakpad", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp", "--js-flags=--jitless"]`
- `new_context(accept_downloads=False, service_workers="block", permissions=[], geolocation=None, java_script_enabled=True, viewport={"width":1280,"height":800}, locale="th-TH", ignore_https_errors=False, bypass_csp=False)`.
- `context.route("**/*", h)` aborts every request whose scheme is not https, data or blob; every popup (`context.on("page")`) is closed at once.
- `goto(url, wait_until="domcontentloaded", timeout=30000)`, then `wait_for_load_state("networkidle", timeout=5000)` (timeouts ignored), then `wait_ms` (default 1500, max 10000).
- `read`: `inner_text("body")` capped at 2,000,000 chars, sliced `[offset, offset+max_chars)`; plus title, final_url and ≤ 50 absolute https links.
- `screenshot`: PNG of the viewport, or with `full_page` a clip to `min(scrollHeight, 8000)`, to `R/work/shot.png`; over 8 MiB retake as JPEG q70; still over gives `screenshot_too_large`; with `describe=true` and > 5 MiB also write JPEG q60 `shot_v.jpg`.
- Stdout one JSON line `{ok, status, final_url, title, text, total, end, links, shot}` or `{ok:false, error}`. Tokens: `nav_timeout`, `nav_failed`, `https_only`, `screenshot_too_large`, `browser_crashed`.

### 4.3 Host
- `final_url` and links pass `check_url` and join `tctx.urls` (as analysis_link).
- Screenshot: `read_under(R/work, ("shot.png"|"shot.jpg",), 8 MiB+1, binary=True)`, `vision.sniff` must give png or jpeg; `mid = await tctx.sink.send_file("screenshot.png"|".jpg", data, content="")` (the page title is never put in a Discord message).
- `describe=true`: `vision.describe(app, tctx, data_v, question)`.
- Result: `wrap_untrusted("title: …\nurl: …\n---\n<text or 'screenshot posted to chat'>\n[description …]", "web_page")`, `data={"message_id": mid}`.

### 4.4 Chromium sandbox decision
- Chromium's macOS sandbox is Seatbelt applied by each child via `sandbox_init`; under `sandbox-exec` every Chromium process already has our profile; nested Seatbelt is expected to fail (`assumed`); Playwright's default is already `chromium_sandbox=False`. The outer SBPL is the single boundary: network only to localhost:proxy, writes only R, reads only the read set.
- P-BR2 tries `chromium_sandbox=True`; if renderers start and pages load, ship True.
- Use chrome-headless-shell (no windowserver/AppKit, fewer mach services).
- If P-BR1 needs `iokit-open`, any MACH_DENY service or an unfiltered allow, the browser is not shipped and returns to Gate 1 (OQ-B2).

## 5. compression (read, everyone, timeout_s 90)
### 5.1 Actions
- `list`: exactly one of url, attachment, or workspace+path (an archive in a `<CODE>.wt`; workspace needs analysis_code access).
- `extract`: same sources plus `member`. A text member (valid UTF-8, no NUL in the first 8 KiB) is returned as text; otherwise posted with `send_file(basename(member))`, ≤ 8 MiB.
- `create`: `attachments` (1–10 ids, each ≤ 25 MiB, total ≤ 64 MiB) or workspace+path (read-only); `format` zip (default) or tar.gz; posted with `send_file("archive.zip"|".tar.gz")`, ≤ 8 MiB else `too_large`. Attachments fetched into `R/dl/a1..` with `out_name`.

### 5.2 Formats
Read: zip, tar, tar.gz/tgz, tar.bz2, tar.xz by magic (`PK\x03\x04`, gzip `1f8b`, `BZh`, `fd377a585a00`, `ustar` at 257). 7z, rar and others give `unsupported_type`.

### 5.3 Child
- `label="tool.compress"`, no network, read = runtime_reads(base_python) + tool_dir + (R/dl or `<CODE>.wt`), write = rd.writes, `cpu_s=40`, `fsize_mb=72`, `nofile=64`, RSS 1 GiB, wall 60 s.
- Guards (constants): `MAX_MEMBERS=10000`, `MAX_NAME=1024`, `MAX_TOTAL_REAL=512 MiB`, `MAX_MEMBER_REAL=64 MiB`, `RATIO=200` (after 256 KiB per member); real bytes counted on every read, `file_size` never trusted.
- Name refusals: absolute path, drive letter, backslash, NUL, any `..` or empty part, or a normalized path outside the root → flagged `unsafe_path` in a listing; extract gives `bad_member`.
- Symlinks (tar `issym`, zip `external_attr>>16` S_IFLNK), hardlinks, device/fifo/char members are flagged and never read; extract gives `bad_member`. setuid/setgid/sticky ignored. Encrypted zip members flagged `encrypted`; extract gives `encrypted_member`. Duplicate names flagged. Nested archives flagged `archive`, never opened (depth 0).
- Nothing is written except the requested member or the created archive in `R/work`. No `extract`/`extractall`; reads use `ZipFile.open` and `TarFile.extractfile` streams.
- Create: `os.walk(followlinks=False)`, skip symlinks and non-regular files (counted), skip `.git`; ≤ 5000 files and 64 MiB input; zip members `external_attr = 0o644<<16`, date 1980-01-01; tar `TarInfo` uid/gid 0, mode 0644, no names; output ≤ 8 MiB else `too_large`.
- Output: listing ≤ 2000 lines `type size path [flags]` plus summary `members, total_real, flags`, wrapped `file_text`; host reads outputs with `read_under(R/work, (name,), cap, binary=True)`.

## 6. discord_music (read, everyone, timeout_s 30, slots 2)
### 6.1 Gates (after the common ones)
- `ctx.voice_manager` present else `voice_disabled`; `opus_ok` else `opus_not_loaded`.
- `tctx.trigger == "human_message"` and `human_user_id` set, else `not_in_voice`.
- `member = guild.get_member(human_user_id)` with `member.voice.channel`; session None → `mgr.join(member)` (reuses allowlist and channel checks), or session in the same channel; otherwise `voice_busy`.
- `session.recording` gives `recording_active`.
- Everyone in that voice channel may play, skip, stop and queue (owner).

### 6.2 Actions
- `play`: one of `url` (D8; any yt-dlp site), `attachment` (≤ 25 MiB), or `file` (rel_path rules, ≤ 256 chars, extension in `.mp3 .m4a .aac .ogg .opus .flac .wav .webm`, under `MUSIC_DIR = PROJECT_ROOT/music`, lstat regular). The handler validates, builds `QueueItem(id, kind, ref, requester_id)` and returns `queued #n` at once (never waits for a download). Queue max 20, per requester 5, else `queue_full`.
- `skip`: `vc.stop()`. `stop`: clear queue, stop, cancel a prepare. `queue`: now playing and queue (titles untrusted). `list_files`: ≤ 200 names from MUSIC_DIR. No volume control.

### 6.3 MusicPlayer (core/voice/music.py, `mgr.music`, one per process)
- One worker task preparing at most 1 item ahead. Prepare: (1) `with run.rundir() as rd`; (2) url → download child; attachment → `net.fetch(ref.url, allow_hosts=DISCORD_CDN, max_redirects=0)`; file → read via the sandbox read set; (3) ffmpeg child; (4) `read_under(rd.dl, ("out.ogg",), 32 MiB+1, binary=True)` must start with `OggS` and contain `OpusHead` in the first page; (5) bytes kept in memory, rundir deleted at once.
- Play: `vc.play(OggOpusSource(data), after=…)`; the source uses `oggparse.OggStream(BytesIO).iter_packets()`, skips `OpusHead`/`OpusTags` packets (P-MU3), `is_opus()` True. Wait up to `duration + 30 s`, never the 300 s `VoiceSession.play`.
- Status: Praw posts in the voice channel's text chat "Now playing #n: <title>" and fixed failure texts; title is untrusted: `mask_secrets`, `discord.utils.escape_markdown`, newlines folded, ≤ 100 chars; `allowed_mentions=NONE`, `suppress_embeds=True`.
- Leave after 5 min idle when music made the join and nothing records; stop when no human remains. `VoiceManager.stop()` and leave clear music state. TTS: `Speaker._speak` returns early with INFO `tts.skipped reason=music` while `mgr.music.playing`.

### 6.4 Download child (`dl_child.py`)
- venv python `-I -B`; stdin `{url, token, out_dir, max_s, max_bytes}` (correction 2026-11-30: no `port` on stdin; the port comes from `HTTPS_PROXY`, set by the sandbox wrapper, `dl_child.py:31`).
- `YoutubeDL({"format":"bestaudio/best", "noplaylist":True, "max_filesize":100 MiB, "match_filter": duration ≤ max_s and not is_live, "outtmpl":"R/dl/src.%(ext)s", "restrictfilenames":True, "proxy":f"http://tool:{token}@127.0.0.1:{port}", "ignoreconfig":True, "cookiefile":None, "noprogress":True, "quiet":True, "socket_timeout":20, "retries":2, "postprocessors":[], "js_runtimes":{"deno":{"path":".tools/bin/deno"}}})` (option names `assumed`, P-MU1); the proxy URL with the token exists in-process only.
- Stdout `{ok, title[:200], duration, extractor, ext}` or `{ok:false, error}`; tokens `music_source_failed:extractor|unavailable|too_long|too_large|live|playlist|geo`.
- `label="tool.music.dl"`, `public_web=True`, `proxy_token`, `rules="deno"`, `cpu_s=90`, `fsize_mb=110`, `nofile=256`, wall 120 s, RSS 1 GiB.

### 6.5 ffmpeg child (no network)
- argv (PASTE VERBATIM): `[FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file", "-format_whitelist", "mov,mp4,m4a,3gp,matroska,webm,ogg,mp3,wav,flac,aac", "-codec_whitelist", "mp3,mp3float,aac,aac_fixed,opus,libopus,vorbis,flac,alac,pcm_s16le,pcm_s24le,pcm_f32le", "-i", IN, "-t", str(MAX_S), "-vn", "-sn", "-dn", "-map_metadata", "-1", "-ac", "2", "-ar", "48000", "-c:a", "libopus", "-b:a", "128k", "-application", "audio", "-fs", str(32<<20), "-f", "ogg", OUT]`
- `label="tool.music.ff"`, read = (`.tools/bin/ffmpeg`, IN dir), write = rd.writes, `cpu_s=120`, wall 100 s, RSS 1 GiB, `fsize_mb=34`. Only the exit code is used; stderr dropped; failure gives `music_transcode_failed`.

### 6.6 Caps
`MAX_S=900` (longer attachments/files truncated by `-t`, note "truncated"); download ≤ 100 MiB; output ≤ 32 MiB; ≤ 2 prepared items in memory.

### 6.7 Slash commands
`/music skip|stop|queue` on the intake client, registered in `core/voice/ext.register` when voice is enabled; same in-channel and `tools.music.enabled` checks; ephemeral; no model. `play` stays agent-only (D8 and attachments).

## 7. Security tools (three registry tools, OQ-S1)
### 7.1 analysis_security (read, everyone, timeout_s 90): url or attachment
- URL, host side lexical: `xn--` labels; mixed scripts per label; lookalike (skeleton or edit distance ≤ 2) against a constant `BRANDS` list plus `domains.toml`; registrable domain via a small two-level suffix set (co.th, in.th, ac.th, go.th, or.th, co.uk, com.au, …) — `shortcut: no full PSL; upgrade if false positives`.
- Fetch: `net.fetch(..., max_redirects=5, max_bytes=512 KiB, extra={"chain":True,"cert":True,"any_status":True})` → hop hosts, cross-domain redirect count, TLS issuer, cert age (notBefore < 30 days is a signal), SAN mismatch.
- RDAP domain age: `https://rdap.org/domain/<registrable>`, max_redirects 3, built by code from the provenance-checked host only; < 90 days is a signal.
- Child kind `html_signals`: counts of password inputs, form actions to another host, meta refresh, `eval(`/`atob(`/`unescape(`, iframes.
- File signals (child kind `file_signals`, no execution): magic vs extension (filename untrusted, comparison only); executables `MZ`, ELF, Mach-O incl. fat, `#!`, `.lnk`, script extensions .js/.vbs/.ps1/.bat/.hta/.scr; OOXML `vbaProject.bin`, macro-enabled content types (docm/xlsm/pptm), `TargetMode="External"` rels, `DDEAUTO`/`DDE` fields; OLE `D0CF11E0` CFB names `_VBA_PROJECT`, `Macros`, `VBA`; PDF keyword counts `/JavaScript /JS /OpenAction /AA /Launch /EmbeddedFile`; archives with the §5.3 flags. Guard code is copied into `tools/analysis/security/child.py` (no cross-folder import).
- Output `verdict: no_signals|suspicious|dangerous` plus `severity rule detail` lines plus "signals, not proof", wrapped `security_report`.

### 7.2 security_code (read, DEV and IT, timeout_s 120, slots 1): `check` = secrets | deps | static; source workspace (`<CODE>.wt`) + optional `path`, or `repo` (deps only)
- secrets: child walks ≤ 5000 files, ≤ 1 MiB each, ≤ 50 MiB total, binaries skipped, with `rules.py` (the `masking._REGEXES` set copied as data, plus AWS `AKIA[0-9A-Z]{16}`, Slack `xox[abpr]-`, a private-key header, `(password|secret|token|api_key)\s*[:=]\s*['"][^'"]{8,}`). Finding = `relpath:line rule` — **the matched text is never output** (the hash prefix is dropped, R-S3); host still applies `mask_secrets`; ≤ 200 findings.
- deps: child parses `requirements*.txt` (`==`), `poetry.lock`, `uv.lock`, `Pipfile.lock`, `package-lock.json` v2/v3 into ≤ 2000 `(ecosystem, name, version)`; others listed `unsupported_lock`. Host POSTs `https://api.osv.dev/v1/querybatch` (aiohttp, `trust_env=False`, 20 s, response ≤ 4 MiB, ≤ 2 batches of 1000), then ≤ 50 `GET /v1/vulns/{id}` (ids `^[A-Z0-9-]{3,40}$`). Named D3 exception; package names and versions go to OSV (owner item OQ-S2). GitHub mode: `ctx.mcp.handle(tctx,"github","get_file_contents",{owner,repo,path})` for lock files at the repo root only (≤ 6 calls, ≤ 1 MiB each) → rundir file → same child; the gateway heads-only rule applies.
- static: `bandit -r <tree> -f json -q -x .git,node_modules,.venv` with the tools venv python in a no-network child (`cpu_s=100`, wall 110 s, RSS 1 GiB); host maps JSON to ≤ 200 `relpath:line test_id severity confidence`, dropping code snippets. Python only.

### 7.3 security_site (read, DEV and IT, timeout_s 120): `domain`
- Must equal or be a subdomain of an entry in `tools/analysis/security/domains.toml` (PASTE: `domains = []` and `dkim_selectors = ["google","selector1","selector2","default","k1","mail"]`; unknown keys refused; empty list means every call gives `domain_not_allowed`). D8 does not apply: the host builds every URL.
- Checks: `https://<domain>/` with `extra={headers:[strict-transport-security, content-security-policy, x-frame-options, x-content-type-options, referrer-policy, permissions-policy, set-cookie, server], cert:True, chain:True, any_status:True}`, max_bytes 64 KiB; `http://<domain>/` max_redirects 0, `any_status` (redirects to https?); DoH `https://dns.google/resolve?name=<n>&type=TXT|CAA` (`allow_hosts=("dns.google",)`, accept `application/dns-json`) for SPF (apex), DMARC (`_dmarc`), DKIM (`<sel>._domainkey`) and CAA, JSON parsed in the child (kind `dns`). DoH concurrency 4. Ports 80/443 only, path `/` only, no active probing. Report grades each item present/missing/weak, wrapped `security_report`.

## 8. Diagrams
```mermaid
sequenceDiagram
    participant P as Persona run
    participant H as Bot host
    participant X as EgressProxy (public, token)
    participant C as Browser child (sandbox)
    participant W as Web
    participant D as Discord
    P->>H: browser_chrome {url, action}
    H->>H: allowed, enabled, backend, url_ok, pins.verify
    H->>X: start (tunnels=32, token)
    H->>C: spawn, stdin {url, token, action}
    C->>X: CONNECT host:443 (no auth)
    X-->>C: 407 Proxy-Authenticate Basic
    C->>X: CONNECT + Basic tool:token
    X->>X: resolve IPv4, addr_ok, pin, peername check
    X->>W: TCP to pinned IP
    C-->>H: JSON {text|shot}
    H->>H: read_under shot, sniff png/jpeg
    H->>D: sink.send_file(screenshot)
    H-->>P: wrap_untrusted(text), taint
```

```mermaid
flowchart TD
    Call["discord_music play"] --> G1{"voice_manager and opus_ok"}
    G1 -- no --> E1["voice_disabled / opus_not_loaded"]
    G1 -- yes --> G2{"human_message and member in bot channel or bot idle"}
    G2 -- no --> E2["not_in_voice / voice_busy"]
    G2 -- yes --> G3{"recording?"}
    G3 -- yes --> E3["recording_active"]
    G3 -- no --> Q["validate source, enqueue, return queued #n"]
    Q --> Wk["MusicPlayer worker"]
    Wk --> Dl["download child (yt-dlp, public proxy) or attachment fetch"]
    Dl --> Ff["ffmpeg child (no network), Ogg Opus 48k"]
    Ff --> Rd["read_under out.ogg, OggS + OpusHead"]
    Rd --> Pl["vc.play(OggOpusSource)"]
    Pl --> Nx{"queue empty?"}
    Nx -- no --> Wk
    Nx -- yes --> Idle["idle 5 min then leave"]
```

## 9. Contracts
### 9.1 Schemas (all `type: object`, `additionalProperties: false`, no oneOf; common source properties from round-1 §5.3)
- browser_chrome: `url` (required), `action` enum [read, screenshot] default read, `wait_ms` int 0..10000, `full_page` bool, `describe` bool, `question` string ≤ 500, `offset`, `max_chars`.
- compression: `action` (required) enum [list, extract, create], url, attachment, workspace, path, `member` string 1..1024, `attachments` array 1..10 uniqueItems, `format` enum [zip, tar.gz], offset, max_chars.
- discord_music: `action` (required) enum [play, skip, stop, queue, list_files], url, attachment, `file` string 1..256.
- analysis_security: url, attachment, max_chars.
- security_code: `check` (required) enum [secrets, deps, static], workspace, path, `repo`, max_chars.
- security_site: `domain` (required) pattern `^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$`, max_chars.
Descriptions ≤ 300 chars and name the source rule.

### 9.2 Error tokens (all match `^[a-z_]{1,40}(:[a-z0-9_]{1,40})?$`)
- Common: `not_installed:browser|ffmpeg|deno|ytdlp|bandit`.
- browser: `https_only`, `nav_timeout`, `nav_failed`, `browser_crashed`, `screenshot_too_large`, `browser_failed:memory`.
- compression: `bad_member`, `encrypted_member`, `zip_bomb`, `too_many_members`, `member_not_found`, `unsupported_type`, `too_large`.
- music: `voice_disabled`, `opus_not_loaded`, `not_in_voice`, `voice_busy`, `recording_active`, `queue_full`, `bad_music_file`, `music_source_failed:extractor|unavailable|too_long|too_large|live|playlist|geo`, `music_transcode_failed`, `nothing_playing`.
- security: `domain_not_allowed`, `osv_failed`, `unsupported_lock`, `no_lock_found`, `scan_timeout`, `github_scan_unsupported`.
- Proxy `X-Reason`: `auth_challenge` (INFO).

### 9.3 Enable order
compression and analysis_security after Gate 2; browser after Gate 2 and owner sign-off of R-B1; music after Gate 2 and sign-off of R-M1; security_code and security_site after Gate 2 and sign-off of the OSV disclosure.

### 9.4 tools/access.toml (PASTE VERBATIM)
```toml
[tools.browser_chrome]
depts = ["*"]
[tools.compression]
depts = ["*"]
[tools.discord_music]
depts = ["*"]
[tools.analysis_security]
depts = ["*"]
[tools.security_code]
depts = ["DEV", "IT"]
[tools.security_site]
depts = ["DEV", "IT"]
```

### 9.5 Logs (`write_log("tools", …)`; never URL paths, titles, filenames, member names or secrets)
`tools.browser`: ms, action, status, bytes_shot, error. `tools.compress`: action, members, real_bytes, flags_n, error. `tools.music`: action, source_kind, host, requester_id, queue_len, error. `tools.security`: tool, check, findings_n, error. No DB audit rows (all class read).

### 9.6 Migration
None.

## 10. Security notes (Gate 1)
- **Chromium:** largest surface so far. Boundary: outer SBPL (no network except the per-call token proxy; writes R only), `--no-sandbox` unless P-BR2 passes, jitless, short-lived process, killpg, RSS cap, pin plus 14-day bump policy. **R-B1** (renderer exploit + R-0 → MCP tokens exfiltrated through page requests): owner sign-off before enabling; the uid split fixes it. `--host-resolver-rules` stops Chromium resolving names; libinfo mach remains (P-BR4). WebRTC UDP blocked by profile. Setsid survivors meet the token on later public proxies. The screenshot reaches humans only; the model gets text unless `describe`.
- **yt-dlp:** pinned extractor code parses arbitrary HTML/JSON; YouTube player JS runs in deno in the sandbox (deno's deny-by-default adds a layer). **R-M1** (JS engine exploit + R-0 with public egress): owner sign-off. Token only in the options dict (P-MU1). ToS/copyright accepted by the owner.
- **ffmpeg:** C demuxers with a CVE history; no network, whitelisted protocol/formats/codecs, `-t`/`-fs`, CPU/RSS caps, static pinned binary, output re-parsed by pure-Python oggparse. **R-M2** (exploit + R-0 can only leak via an Ogg file played to humans and an exit code): accept.
- **Compression:** stdlib parsers with C zlib/bz2/lzma. **R-C1** (exploit + R-0 could write tokens into a posted archive or member; binaries are not masked): accept as R-T1 class. Zip-slip impossible (only `R/work/<fixed name>` is written).
- **Security tools:** chat mode bounded by D8, site mode by the allowlist, 80/443 via proxy, no scanning. **R-S1** RDAP/DoH reveal looked-up domains to rdap.org/registries and Google DNS: accept. **R-S2** OSV disclosure: owner item. **R-S3** secret hash prefixes dropped. Every report is untrusted and taints.
- Never logged: proxy token, page text, titles, member names, attachment names, `question`, secret matches, dependency lists, URL paths.
- R-0 interplay: all new children run as the owner's uid; R-B1, R-M1, R-M2, R-C1 are R-0 consequences closed by the uid split (VPS phase). Linux has no backend: every tool refuses there.

## 11. Probes (all `assumed` until run)
- **P-BR1 (gating):** chrome-headless-shell under the generated profile: minimal extra mach names, mach-register names, file reads, shm. Any need for iokit, MACH_DENY or an unfiltered allow stops the browser.
- P-BR2: `chromium_sandbox=True` inside sandbox-exec.
- P-BR3: no token in `ps -axww` or env of chromium/node/python; Chromium answers the 407 with Basic `tool:<token>`.
- P-BR4: page JS fetch to 127.0.0.1:<other>, a LAN IP, http, and WebRTC STUN all fail; no local DNS by Chromium.
- P-BR5: service workers blocked; no download files; `file://`/`chrome://` aborted; popups closed.
- P-BR6: peak tunnels (≤ 32), peak RSS, launch latency, nofile need, jitless compatibility.
- P-MU1: yt-dlp sends Basic on CONNECT; YouTube n-challenge works with deno under the `deno` rule set; exact `js_runtimes` option name; generic extractor works.
- P-MU2: static ffmpeg runs with `runtime_reads()==()`, honours the whitelists as input options; libopus present.
- P-MU3: OggOpusSource plays through py-cord 2.8.1 with DAVE active; header packets skipped or not; libopus present on the Mac.
- P-MU4: TTS skip during music gives no ERROR; leave-when-empty works.
- P-CO1: tar.xz bomb CPU; zip symlink `external_attr`; lying `file_size`.
- P-SE1: DoH JSON via fetch child; rdap.org hops ≤ 3; `getpeercert()` after `set_tunnel`.
- P-SE2: bandit in the no-network profile.
- P-SE3: OSV querybatch shape and limits.

## 12. Tests and invalidated assertions
New: loader `slots`; proxy Basic/Bearer/wrong/missing (407 with `Proxy-Authenticate`; INFO vs WARNING); `max_tunnels`; macos `rules` (unknown refused; chromium set passes validators); fetch child `chain`/`headers`/`cert`/`any_status`/`out_name`; pins verify; browser host path with a fake child; compression fixtures (zip-slip, absolute, symlink, hardlink, device, encrypted, ratio bomb, 10001 members, nested flagged, create skips symlinks, 8 MiB cap); music gates, queue caps, OggOpusSource fixture, TTS skip, stop, idle leave; security (no secret text in findings, lock parsers, fake OSV server, allowlist, DoH parse, file signals docm/OLE/MZ-as-pdf/PDF JS); "every registered tool taints" extended; the `env=` grep covers new files.

Invalidated (old → new): `tests/tools_builtin/test_tb_framework.py` `len(_TOOL_SEEDS) == 6` → `== 12`; `test_loader_registers_six_stubs_with_expected_flags` → `…_registers_all_tools…` (holds only with F-R2 lazy imports); `tests/acceptance_tools/test_policy.py` indexes `REAL_ACCESS[n]` for every MODULES name, so access rows land in the same commit as MODULES entries; comment "Praw gets all six" → "all".

Quality bar (owner): no new pytest warnings and no startup log lines when the tools are off or not installed; no playwright, yt_dlp or bandit import in the bot or test process.

## 13. Open questions
Main-thread answers (recommendations): OQ-B1 jitless yes; OQ-B2 if P-BR1 needs IOKit or a denied mach service, do not ship browser and return to Gate 1; OQ-B3 `describe` default false; OQ-C1 nested archives depth 0; OQ-M1 refuse music while recording; OQ-M2 `PROJECT_ROOT/music/` gitignored except .gitkeep; OQ-M4 no volume command; OQ-M5 deno pinned, yt-dlp exact pin with hashes and a reviewed bump script, no self-update; OQ-M6 skip TTS during music (INFO); OQ-M7 15 min per track, 20 queued, 5 per requester; OQ-M8 `/music skip|stop|queue`, play via the agent; OQ-S1 three registry tools, code and site to DEV and IT; OQ-S3 bandit only; OQ-S4 GitHub repo mode deps only; OQ-S5 RDAP age in chat mode yes.

Owner items (before enabling the named tool):
- **OQ-M3:** static ffmpeg source for macOS arm64 (a signed static build; sha256 pinned in tools.toml). Homebrew ffmpeg does not work (F-R7).
- **OQ-S2:** online OSV (package names and versions sent to Google's OSV API) vs offline DB.
- **R-B1** (browser) and **R-M1** (music) sign-offs.
- **domains.toml:** company domains allowed for `security_site`.

## 14. Book
modules/tools-and-extensions.md, modules/core.md (voice music, proxy Basic, SandboxSpec fields), operations.md (tools-install.sh, pins, six settings, enable order, update policy), architecture.md (Phase 3B status). data.md unchanged.

## 15. Owner answers and Gate 1 response (2026-11-29)

Owner:
- **OQ-M3:** the main thread picks a trustworthy static ffmpeg build that meets G062-05 (independent hash source, codesign/TeamIdentifier where available, `otool -L` shows only /usr/lib and /System), pinned in `constraints/tools.toml`.
- **OQ-S2:** online OSV is allowed (package names and versions only).
- **R-B1 / R-M1:** browser_chrome and discord_music are **built but stay off** until the worker uid split (VPS phase), like cmd.

Gate 1 (`docs/security/2026-11-29-gate1-task062.md`, CONDITIONAL_APPROVE). Binding conditions, applied over the sections above:
- **G062-01 (High):** `SandboxSpec.rules` / EXTRA is typed only — `mach` literals (check_mach), `register` anchored exact regexes, `reads` (checked by _check_paths), optional `shm` prefix — rendered only in the MACH and READ slots before the deny block; assert no `(allow` after DENY; refuse network-, file-write, process-info, signal, user-preference, iokit, nvram and system- operations. Add dnssd, mDNSResponder, `com.apple.audio.*`, `com.apple.cmio*` to MACH_DENY. The 13 P1 candidates are refusal tests. `wrap` validates the same extra in both build_profile calls; `run.child` passes proxy_token, tunnels and rules through. EXTRA chromium/deno contents and P-BR1/P-MU1 denial logs return to security as a Gate 1 addendum before merge.
- **G062-02:** tar via seek mode `tarfile.open(fileobj=Counted(...), mode="r:")`, never `r|`; total cap by position in read and seek; ratio at stream level; zip entries pre-counted from EOCD; same code in the analysis_security child with one shared fixture test (pax and GNU longname header bombs, RSS asserted).
- **G062-03:** escape C0, C1, DEL and Cf characters in names and flag `unsafe_name`; duplicates compared after NFC + casefold, extract of a duplicate gives `bad_member`; applies to compression listings, security_code and bandit relpaths, list_files.
- **G062-04:** compression `create` is limited to attachments (no workspace source), so unmasked `.env`/keys cannot be posted.
- **G062-05:** supply chain as in the OQ-M3 answer, plus the chromium revision must match the browsers.json of the pinned Playwright wheel, Playwright's bundled Node is in the update policy and SBOM, and `.tools`/`.venv-tools` are never in a write set.
- **G062-06:** cert read after an explicit `connect()` (getresponse may close the socket); net.fetch `cap=8192`; new fields type/length-checked and masked; `any_status` returns a 3xx at `max_redirects=0`; out regex `^[a-z0-9_][a-z0-9_.]{0,31}$`; chain hosts never enter tctx.urls; security_site uses urls=None.
- **G062-07:** RDAP JSON parsed in a child; security_site allowlist matches at a label boundary only; domains.toml refuses single-label and public-suffix entries.
- **G062-08:** bandit with a fixed `--ini` and `--ignore-nosec`, never emit issue_text; OSV `allow_redirects=False`, streamed 4 MiB cap, name/version regexes, drop entries matching a secret rule, OSV text wrapped untrusted, references never added to tctx.urls, regex check on `repo`.
- **G062-09:** dl_child output shape-checked, host finds `src.*` itself, fixed tokens, stderr dropped; yt-dlp `cachedir=False`, `DENO_NO_UPDATE_CHECK=1`; `file` source opened O_NOFOLLOW with realpath, regular, nlink 1, read set holds the file literal only; worker re-checks `recording` and `vc.is_playing()` before every play; TTS checks `music.playing` before synthesis and again before play; grep test forbids FFmpeg*Audio.
- **G062-10:** proxy compares exactly `Bearer <token>` or `Basic base64("tool:" + token)` as bytes; `Proxy-Authenticate` only in public mode; INFO `auth_challenge` only when the header is absent, WARNING when present but wrong; never log the header value or host; tests for non-ASCII values and a lowercase scheme.
- Residuals: R-M2 extended (exploited ffmpeg controls Opus packets to listeners); R-C1 accept; R-S1 accept; new **R-062-1**: SBPL `sysctl-name` deny does not block KERN_PROCARGS2, so R-0 cannot be narrowed in the profile — only the uid split fixes it.

## 16. Probe results applied (2026-11-29, docs/test-reports/2026-11-29-task062-probes.md)
- browser: `ARGS` adds `"--in-process-gpu"` (without it `page.screenshot` times out); `chromium_sandbox=False` (True crashes the target). Proposed typed set `chromium = {register: (r"^org\.chromium\.Chromium\.MachPortRendezvousServer\.[0-9]+$",), lookup_re: (same,), reads: (), shm: ""}` — needs a new typed `lookup_re` field and a `[0-9]+` final token in `_REG_RE`; pending the Gate 1 addendum.
- music download child: `deno` set stays empty; the child runs with `cwd=R/tmp`, `DENO_DIR=R/tmp/deno`, `DENO_NO_UPDATE_CHECK=1`, `SSL_CERT_FILE=<certifi bundle>` with that file in the read set; `js_runtimes={"deno":{"path":"<abs .tools/bin/deno>"}}` confirmed; never run yt-dlp verbose (it prints the proxy URL with the token).
- ffmpeg child ships as specified (rules "").
- **G062-11 (Gate 1 addendum):** music download child: `SSL_CERT_FILE` is the single cacert.pem literal (CA_BUNDLE) passed through _check_paths; cwd=R/tmp; DENO_DIR=R/tmp/deno inside the write set; .tools never in a write set; DENO_NO_UPDATE_CHECK=1; yt-dlp `verbose=False`, `quiet`, `no_warnings`, muted logger, `ignoreconfig=True`; no option from user input; stderr dropped; exception text only feeds the fixed-token classifier; a test asserts `verbose` is False. Browser ARGS are exactly the §4.2 list plus `"--in-process-gpu"` (no `--single-process`). Residual **R-B2**: a compromised browser can squat another same-user unbranded Chromium's rendezvous name (covered by R-B1; closed by the uid split).
