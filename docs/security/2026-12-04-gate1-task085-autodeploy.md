---
title: "Gate 1 - TASK-085 auto-deploy (Specification Handoff Brief)"
date: 2026-12-04
status: "CONDITIONAL_APPROVE (G1T085-01..08; 01 and 02 block)"
scope: "TASK-085 brief (scratchpad task085-brief.md), deploy/install.sh, deploy/employee.service, mcp/github/policy.toml, GitHub repo settings (read-only)"
---

# Gate 1 - TASK-085 auto-deploy

## Contents
- Verdict
- Findings (G1T085-01..08)
- Owner actions (GitHub and PAT)
- Probe evidence

## Verdict
CONDITIONAL_APPROVE. The pull-based design, invariant I1, the CI filter (path, event, branch, head_sha, repo), the TOCTOU re-check (`sha_moved`), the ancestry check and the held paths are sound. Two conditions block:
- G1T085-01 must be amended in the spec before Stage 5.
- G1T085-02 (owner actions) must be done before the first `systemctl enable --now employee-autodeploy.timer`.

## Findings

**G1T085-01 [High, blocking] Root runs pip on a pusher-controlled lock: a lock line overrides `--only-binary`, so build code runs as root.** (brief §3 step 8; same pattern in `deploy/install.sh` step 4, `"$VENV/bin/pip" install ... -r /opt/employee/app/constraints/requirements.lock`)
- Scenario: a pusher (T1) commits a `constraints/requirements.lock` whose first line is `--no-binary :all:`, followed by an sdist pinned with its own `--hash`. This path is not held, and CI can be made green (the build code can detect CI and do nothing there). The deployer runs `VENV.new/bin/pip install --only-binary=:all: --require-hashes -r STATE/requirements.lock` as root, and the sdist's build backend runs as root. That breaks I1 and T5.
- `--require-hashes` gives no protection against T1, because the hashes live in the same file the pusher controls. Other option lines open more paths: `-r /etc/employee/employee.env` (pip echoes unparsable lines, so secrets would land in journald), `-e <path>`, `--index-url`.
- Evidence: see the probe below. pip's `req_file.py` hands the CLI `finder.format_control` to the file parser.
- Spec amendment (replace step 8):
  1. Root runs `install -d -o employee -g employee -m 0755 VENV.new`.
  2. As employee (`runuser -u employee --`): `python3.13 -m venv VENV.new`, then pip install, then remove pip, then the L121 and L122 checks. This mirrors install.sh step 7b, where SearXNG pip runs as `searxng`.
  3. Root runs `chown -R -h root:root VENV.new && chmod -R go-w VENV.new`. It refuses (`venv_failed step=perms`) if `find VENV.new -perm /6000` prints anything.
  4. Only then does the swap happen.
- The running bot cannot race this step: its unit has `ProtectSystem=strict`, so `/opt` is read-only to it.
- Secondary check (not the control, global rule 25): before pip runs, refuse any lock line that starts with `-` other than the `--hash=` continuation lines, and any line that contains `@`, `://` or `/`.
- Never log pip output beyond its exit code and a 200-char tail.
- Fallback only if this fix is refused: hold `constraints/requirements.lock`. This contradicts the owner default for OQ-6.
- `rm -rf VENV.new` and `rm -rf VENV.prev` only on the absolute constants, with a prefix assert (global rule 20). Cap the bytes read by `git show T:constraints/requirements.lock` (256 KiB).
- install.sh: same flaw, but the owner reviews each SHA there by hand. Apply the same change at the next install.sh touch. Owner: devops.

**G1T085-02 [High, blocking, owner] The T1 mitigations the spec relies on do not exist.**
- Read-only checks on 2026-12-04 found:
  - `rulesets` is `[]`;
  - `branches/master/protection` returns 404 (not protected);
  - org `two_factor_requirement_enabled` is false;
  - the repo has 3 admin collaborators;
  - Actions has `allowed_actions: all` and `sha_pinning_required: false`.
- Scenario: one phished admin password (no 2FA) lets an attacker push to master. About 10 minutes later the code runs as `employee` and can read every secret in `/etc/employee/employee.env`. Today a human picks the deploy SHA; after this change, nobody does.
- Spec amendment:
  - §6 T1: change "org 2FA required; a master ruleset" to "PRE-ENABLE CONDITIONS (owner-signed in setup.md §8.2.2)".
  - Add a setup.md §8.2.2 checklist with the owner actions below. The first enable is refused until it is signed.
- Optional (Low): before each new T, the deployer calls `GET {API}/rules/branches/master`. That endpoint answers unauthenticated (HTTP 200 verified). The deployer refuses with `deploy.unprotected`, exit 1, unless both `non_fast_forward` and `deletion` rules are present. This makes 2 calls per T, at most 24 per hour, within the limit of 60.

**G1T085-03 [Medium] The bot's own GitHub PAT can now deploy code.** (`mcp/github/policy.toml` `push_files`, `create_or_update_file`, `merge_pull_request` are class `irreversible`, so they need an approval card (`core/mcp/gateway.py`); setup.md §12.1 line 4 says Praw is not limited by `access.toml` scope)
- Scenario: a prompt-injected Praw asks for `push_files`, or for `merge_pull_request` on a PR that was already reviewed, on `Lab-Work-Space/Assistant` master. The owner approves what looks like a GitHub write. The bot's new code is then live about 10 minutes later. T6 assumes code-task PRs, but code tasks refuse on Linux, so the live path is MCP.
- Spec amendment (§6 T6):
  - Add a `[[tools.<t>.rules]]` entry to every write, irreversible or delete tool in `mcp/github/policy.toml`, with `when = { arg = "repo", equals = "assistant" }` and `class = "blocked"`. Use whatever matcher the loader supports; `contains` is casefolded.
  - Add an AT that proves the rule refuses.
  - Owner action: the PAT repo list excludes Assistant.

**G1T085-04 [Medium] Root parses files that `employee` can write.** (brief §3 step 7 `sqlite3 -readonly` as root; step 10 reads `app.jsonl` as root)
- Scenario 1: a compromised bot crafts `employee.db` to exploit an `sqlite3` CLI parser bug, which then runs as root.
- Scenario 2: it replaces `app.jsonl` with a FIFO or a symlink, which hangs or misleads the root deployer.
- Scenario 3: it writes a `startup.refused` `code` field containing control characters, which then lands in root's logs and history.
- Amendment:
  - Run the busy query as employee: `runuser -u employee -- sqlite3 -init /dev/null -readonly ...` (or stdlib sqlite3 with a `file:...?mode=ro` URI).
  - Open `app.jsonl` (and `.1`) with `O_RDONLY|O_NOFOLLOW|O_NONBLOCK`, then `fstat`. Require a regular file owned by employee with `st_nlink==1` (global rule 17). Read at most the last 4 MiB.
  - Accept `code` only if it matches `^[a-z0-9_.]{1,64}$`; otherwise use `refused:invalid`.

**G1T085-05 [Low] A held path can be missed through renames or quoted names.** (brief §3 step 6 `git diff --name-only HEAD T`)
- Scenario: `git mv core/migration/versions/0041_x.py core/x.py` lists only `core/x.py` (rename detection), so the hold is skipped. A new file with a non-ASCII name under `core/migration/versions/` is printed as `"core/...\303..."`, quoted under `core.quotePath`, and does not match the pattern.
- Amendment: use `git -c core.quotePath=false diff --no-renames -z --name-only HEAD T`, split on NUL, and add both cases to AT-6. Log the paths as JSON strings only.

**G1T085-06 [Low] Do not pass `-c safe.directory` to root git; neutralise repo-level executables.** (brief §3 constants)
- Scenario: `/opt/employee/app` is root-owned today (install.sh L45). Suppose a later operator `chown`s it, for example for `empops`. Another uid could then set `core.fsmonitor` or `core.hooksPath` in `.git/config`, and `git status` in P4 would run it as root. `safe.directory` turns off git's only guard against this.
- Amendment:
  - Drop `-c safe.directory`. The root unit does not need it (brief LEARNINGS), and git's ownership refusal then fails closed.
  - Always pass `-c core.hooksPath=/dev/null -c core.fsmonitor=false -c submodule.recurse=false -c protocol.allow=never -c protocol.https.allow=always`, and set `GIT_TERMINAL_PROMPT=0`.
  - P4 first checks that `APP`, `APP/.git` and `APP/.git/config` are owned by root and not group- or world-writable, and refuses with `deploy.tree_owner` otherwise.

**G1T085-07 [Low] Any local uid can hold the lock in `/run/lock` (1777).**
- Scenario: another local uid (`lw`, `searxng`) creates and flocks `/run/lock/employee-deploy.lock`. Every tick then exits 0 silently, so deploys stop with no alert.
- Amendment: use `/var/lib/employee-deploy/deploy.lock` (root 0700) in the deployer and in the manual-deploy `flock` wrapper.

**G1T085-08 [Info] Strip the webhook from this build.**
- The owner default for OQ-4 is "not in this build".
- Delete the webhook text from §5 and §6, along with "OQ-4 webhook excepted" and the mask note. The deployer then reads no secret at all, which lets the spec state that as an invariant.

## Owner actions (GitHub and PAT; read-only checks done, no setting changed)
1. Organisation: require 2FA for all members (currently off).
2. Repo ruleset on `master`, with an empty bypass list:
   - required: restrict deletions and block force pushes;
   - recommended: require a pull request, and require the status check `test` from `ci.yml`.
3. Actions settings: turn on "Require actions to be pinned to a full-length commit SHA", set allowed actions to GitHub-owned only, and require approval for all external contributors (currently first-time contributors only).
4. Fine-grained `MCP_GITHUB_TOKEN`: the repository list must not include `Assistant`. I could not see the token, so this is unverified.
5. Review the 3 admin collaborators and keep only the ones needed.

## Probe evidence (G1T085-01)
- Setup: local only, offline (`--no-index --find-links`), pip 26.1.2, Python 3.14, macOS. Scratch venv; no network.
- Lock `--no-binary :all:` plus `evilpkg==1.0 --hash=sha256:<sdist>`, with CLI `--only-binary=:all: --require-hashes`: the in-tree build backend ran and wrote MARKER ("build code ran").
- Control without the first line: "No matching distribution found", no MARKER.
- Not tested: the pip that Debian's `python3.13-venv` bundles. The fix does not depend on the pip version.
