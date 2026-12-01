---
title: "Security Gate 2 — TASK-072 voice own accounts"
date: 2026-12-01
verdict: CONDITIONAL_APPROVE
gate1: docs/security/2026-12-01-gate1-voice-own-accounts.md
spec: docs/specs/2026-12-01-voice-own-accounts-spec.md
---

# Security Gate 2 — TASK-072 (voice own accounts)

## Contents
- [1. Verdict](#1-verdict)
- [2. Gate 1 conditions](#2-gate-1-conditions)
- [3. New findings](#3-new-findings)
- [4. Fixed in this audit](#4-fixed-in-this-audit)
- [5. Checked, no finding](#5-checked-no-finding)
- [6. Missing context](#6-missing-context)

## 1. Verdict
**CONDITIONAL_APPROVE.** The code may be committed. Before go-live:
- G1T072-02 (live DAVE probe) is still open.
- G2T072-04 (the mute is lost on a restart) must be fixed or accepted by the owner.
- The G1T072-08 operations checklist must be completed.

Three small findings were fixed during this audit (§4). The audit scope was the uncommitted diff only: `core/voice/{talkers,session,tts,talk,ext,pycord_patch}.py`, `core/discord/{client,strings}.py`, `core/config.py` and `tools/discord/music/tool.py`.

## 2. Gate 1 conditions
| ID | Status | Evidence |
| :-- | :-- | :-- |
| G1T072-01 | MET | **Guard:** `pycord_patch._guard` wraps `VoiceClient.start_recording` (and adds `start_listening`). It raises `recording_not_allowed` unless `self.client.user.id == INTAKE_ID()`, and it fails closed when the intake id is None. `ext.setup_discord` sets `INTAKE_ID` before `apply()`. **No other receive path:** py-cord 2.8.1 creates `AudioReader` only inside `start_recording` (`discord/voice/client.py:759`), so the guard covers every receive path. **Recorder not imported:** no runtime module imports `tools/spikes/stt/recorder.py` (grep). **Tests:** `test_recording_guard_raises_for_a_persona_vc_and_passes_the_intake_vc` drives the real patched method. `test_consent_sink_receives_nothing_from_a_persona_vc` drives `_begin`. |
| G1T072-02 | OPEN (pre-live) | Live probe P-VO2 extension. This cannot be shown in code. |
| G1T072-03 (as §7a) | MET | **Resolve:** `VoiceManager.resolve_founder` matches the role by exact name and turns follow on only for exactly one match that is neither managed nor @everyone. Otherwise it sets `founder_role_id=None`, logs WARNING `voice.founder_role_missing\|invalid` and posts one admin line per state change. **When:** at startup and on `on_guild_role_create/update/delete`, where `ext.on_role` is registered ungated on the intake. **Check:** `is_founder` compares `r.id`. **Tests:** `test_bad_founder_role_turns_follow_off_with_an_admin_line`, `test_blank_role_name_is_off_and_a_same_named_role_with_another_id_is_no_founder`, `test_role_events_re_resolve_once`. |
| G1T072-04 | MET | `_follow` and `_follow_next` hold `_follow_lock` across `_move` (decide → stop → join). `_last_move` and `_moves` are set before the first await. `_schedule_next` allows only one pending task. Test: `test_two_founders_two_channels_concurrently_one_move`. |
| G1T072-05 | DECLINED by owner | The code matches the owner's choice. `stop()` mutes the channel on `command` or `disconnected` when a founder is present, and `_follow` clears the mute when no founder remains. The tool leave uses `"command"` (`tools/discord/music/tool.py:288`). Test: `test_mute_after_leave_and_after_disconnect_until_the_founder_leaves`. See G2T072-04. |
| G1T072-06 (as §7a) | MET | `strings.FOLLOW_EN` / `FOLLOW_TH` are part of `voice_talk_notice_text`. Test: `test_notice_names_the_auto_join_in_both_languages_and_fits`. The owner sign-off is in spec §7a. |
| G1T072-07 | MET | **(a)** `_move` enforces `FOLLOW_MAX_PER_HOUR=10`, skips with `reason=rate` and posts one admin line per hour. The startup scan goes through `_move`, so it counts toward the cap. **(b)** `Talkers.get` never evicts a link younger than `MIN_LINK_AGE_S=60` and returns `cap` instead. Tests: `test_rate_cap_pauses_follow_with_one_admin_line`, `test_cap_protects_young_links_and_evicts_the_least_recent_old_one`. |
| G1T072-08 | MET in code; ops partial | `Talkers.get` disconnects a link that is in another channel (`_drop` calls `vc.disconnect()`). Test: `test_link_moved_to_another_channel_is_disconnected`. The overwrite rule is at `docs/helper/setup.md:123`. Still missing: the rule "no Move/Mute/Deafen/Administrator", and the per-persona `permissions_for(me)` record in the go-live checklist. |

## 3. New findings
| ID | Sev | Scenario | Owner | Status |
| :-- | :-- | :-- | :-- | :-- |
| G2T072-01 | Low | `_move` checked target `x`, but `join()` uses the member's channel at join time. If the founder event was stale (queued behind the lock), or the founder moved while `stop("follow_move")` was draining STT, Praw joined the founder's new channel without the `follow_mute` check, and `follow_joined` logged the wrong channel. The allowlist was still enforced inside `join`. | security | Fixed |
| G2T072-02 | Low | `ext.startup` ran `resolve_founder` (which schedules `_follow_next`) before `recover()`. A follow session row could then be marked `failed` by `recover()`'s UPDATE, which breaks spec 3e "after recover()". | security | Fixed |
| G2T072-03 | Low | `Talkers.get`: py-cord's `connect` cleans up only on its own `TimeoutError`. Other errors, and the outer `wait_for` cancel, left the persona's `VoiceClient` registered: an untracked presence in the channel. Every later connect then failed with "Already connected", which is a 600 s cooldown loop. | security | Fixed |
| G2T072-04 | Medium | `follow_mute` lives only in memory. After `/voice leave` with a founder present, a restart clears it, and the startup `_follow_next` re-enters the channel the human just ended, with the founder still in it. That is outside the mute lifetime the owner chose. Notice and delay still run. | backend (or owner acceptance) | Open, pre-live |
| G2T072-05 | Low | An empty `FOUNDER_ROLE_NAME=` resolves to the default "Founder", so follow stays on. Spec §5 and Gate 1 treat empty as the kill switch. Only spaces turn follow off. `.env.example:43` and `setup.md:121` document this, but the spec does not. | sa / doc | Open |
| G2T072-06 | Info | A network voice drop of Praw is handled as `disconnected` and mutes the channel. This fails safe and is accepted. | — | Accepted |

## 4. Fixed in this audit
- `core/voice/session.py` `VoiceManager._move` (G2T072-01): skip with `reason=stale` when the member is no longer in `x`. After the stop, re-check that the member is still in `x` and that `x` is not muted; otherwise skip and call `_schedule_next()`.
- `core/voice/ext.py` `startup` (G2T072-02): `await mgr.recover()` now runs before `resolve_founder`.
- `core/voice/talkers.py` `Talkers.get` (G2T072-03): both except branches call `_quiet_disconnect(g.voice_client)`. `_quiet_disconnect` accepts None.
- Regression tests were added to `tests/voice/test_session.py`:
  - `test_follow_never_enters_a_muted_channel_when_the_founder_moves_during_the_stop`
  - `test_failed_talker_connect_disconnects_the_half_open_client`

  Both fail with the fixes reverted (2 failed) and pass with them.
- Run: `pytest tests/voice -q` → `264 passed in 7.23s`.

## 5. Checked, no finding
- **Notice before follow capture:** follow reuses `join` → `_capture_check` → `_capture_open`, so the notice, the delay and the consent_gap fail-closed path all run (`test_follow_posts_the_notice_and_waits_the_delay_before_capture`). Non-allowlisted targets are refused in `_move` and again in `join`.
- **Flapping:** follow is bounded by the 30 s gap, the 10/h cap and the single pending task. A failed join opens no session and triggers no stop, so it cannot loop.
- **Praw's own events:** Praw's disconnect event after a `follow_move` no longer matches the new session channel, so it causes no false `disconnected` stop.
- **Talker scope:** a talker is scoped to `s.voice_channel` at each `get()`. Praw moved by a human → `stop("disconnected")` → `close_all`. The stale session is re-checked after connect. `_speak` re-checks the session and music after `get()` (the Gate 1 note is resolved).
- **DAVE/patch:** `decrypt_rtp` runs only inside Praw's `AudioReader`. Talkers never create a reader. Bots are never in `allowed`. Correct attribution under epoch churn remains G1T072-02.
- **Transcript:** `talk.turn` names the answering persona, or Praw for a disabled persona.
- **Prompt injection:** no tool or model input names a channel. The music tool joins only the caller's channel, with `origin="tool"`.
- **Logs:** new events carry ids, reasons, counts and the exception class only.
- **Not applicable:** secrets, supply chain (no new dependency), native code and containers are unchanged.

## 6. Missing context
`<PROJECT_ROOT>/CLAUDE.md` and `.claude/rules/` are absent. The Project Book `00-INDEX.md` was not opened, because the brief named every input.
