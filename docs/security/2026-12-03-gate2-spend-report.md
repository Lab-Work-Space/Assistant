---
title: "Security Gate 2 — TASK-082 daily spend summary and alert (phase 1)"
date: 2026-12-03
status: approved
verdict: APPROVED
spec: docs/specs/2026-12-03-spend-report-spec.md
gate1: docs/security/2026-12-03-gate1-spend-report.md
---

# Security Gate 2 — TASK-082 spend report

## Contents
1 Verdict · 2 Domain results · 3 Gate 1 conditions · 4 Findings · 5 Tests and probes · 6 Residuals · 7 Missing context and audited files

## 1 Verdict
**APPROVED.** The code meets G1T082-01..08, and the tests cover them. One Low finding (G2T082-01) and one test gap (G2T082-02) are recommended but do not block. This audit was read-only on product code.

## 2 Domain results
| Domain | Result |
| :--- | :--- |
| AuthZ | PASS. `/budget view` and `/budget month` both go through `_budget_actor`, which runs the origin check and then a fresh `is_approver`. It fails closed and logs `budget.command_refused` |
| Injection (SQL) | PASS. All five aggregates are parameterised and never select `ref` or content |
| Output injection | PASS. Display names go through `clean()`, which caps the length, strips Cc characters and newlines, and applies `defuse()`. Low gap: G2T082-01 |
| Data exposure | PASS. The target is re-validated on every use, and @everyone must lack `view_channel` (for threads, the parent's permission is checked). The admin target goes to the System line only |
| Availability | PASS. The claim is made before the send. `deliver` runs inside one `wait_for(..., 60)` and never raises |
| Log privacy | PASS. Logs carry codes and numbers only |
| Secrets, prompt, native memory, supply chain, containers | N/A |

## 3 Gate 1 conditions
- **01 MET.** `0013_spend_report.sql` keeps `PRIMARY KEY (agent_id, day, level)`, `STRICT`, and the `day` and `sent_at` CHECKs byte-identical to 0001. Only the `level` list grew. `test_0013_spend_report` checks that a duplicate claim returns None, that the pre-0013 row survives, and that 'bogus' and an invalid date are rejected.
- **02 MET.** `notifier._approver` is shared, and `_loop_actor` now uses it with its own log code. `test_budget_view_and_month_approver_only` covers a non-approver, a component interaction and the wrong guild, for both commands.
- **03 MET.** `report.clean` is `defuse(_CTRL.sub(" ", s).strip()[:64])`, and it is applied to agent_id, model and provider in both the summary and `month_text`. Tested in T-9 and in the discord_budget test (`\[x](https://e.x)`, `@everyone`, 200 characters).
- **04 MET.** `SpendReport._check` raises when `base.permissions_for(dr).view_channel`, with `base = ch.parent or ch`. Unknown visibility also fails closed. My probe confirmed: public, approval, admin, settings, a thread under admin, and a thread under a public parent are all refused. For a thread whose parent is not cached, py-cord 2.8.1 `Thread.permissions_for` raises `ClientException`, and `_deliver` catches it and falls back to admin.
- **05 MET (in intent).** The stored value is re-validated in `_deliver`, after the claim rather than before it. Any exception falls back to admin and logs `target_not_allowed`, so nothing raises after the claim. Covered by `test_g1t082_05_invalid_stored_value_falls_back_to_admin`.
- **06 MET.** `deliver` wraps `_deliver`, including the admin fallback, in `asyncio.wait_for(..., DELIVER_TIMEOUT_S=60)`. Covered by `test_g1t082_06_deliver_bounded`.
- **07 MET.** `budget_month` uses `_say`, which masks, caps at 2000 characters and replies ephemerally. The text holds only `month_text` output.
- **08 MET.** Grepping `spend.report_channel|spend.alert_cents|SPEND_` finds no writer outside `SettingsService` and no env override. Covered by `test_g1t082_08_set_is_audited`.

## 4 Findings

### G2T082-01 [Low] `clean()` keeps Unicode format and invisible characters
`_CTRL = r"[\x00-\x1f\x7f-\x9f  ]+"` lets Cf characters through. My probe: `clean("a‮b")`, `clean("a​b")` and `clean("x﻿y")` all come back unchanged. A bidi override can visually reorder a model or agent name in a financial post (global rule 10). The sources are internal (persona ids and the provider's model string), so this is Low.
- Fix (`core/budget/report.py`, add `import unicodedata`):
```python
def clean(s: str) -> str:
    t = "".join(" " if c != " " and unicodedata.category(c)[0] in "CZ" else c for c in str(s))
    return defuse(" ".join(t.split())[:64])
```
  Drop `_CTRL`. Thai combining marks are category M, so they are kept.
- Test: in T-9, `clean("a‮b​c d")` contains none of those characters.
- Owner: backend.

### G2T082-02 [Info, test gap] Barred ids and threads are not covered by tests
T-7 covers not_found, wrong guild, a public channel, `channel_ok` False and Forbidden. It does not cover a target whose id or `parent_id` equals the approval, admin or settings channel, or a thread under a public parent. The code behaves correctly (my probe above). Add these cases to `test_t7_fallbacks_claim_stays`. Owner: tester.

## 5 Tests and probes
- The targeted run (same command as the TASK-081 report) gave 118 passed in 18.03 s.
- I probed `clean()` with masked links, mentions, headings, code, spoilers, 200 characters, U+202E, U+200B, U+2028 and U+FEFF.
- I probed `_check` with eight channel shapes.
- No live Discord command was run.

## 6 Residuals
- The figures are estimates, not the bill (P-SP5).
- An alert can lag by up to one job's length (R-12).
- An approver can still choose a private channel with broad membership. That choice is the approver's and is audited.
- A crash between the claim and the send loses that post (accepted).
- Bare URLs in a name stay clickable in the admin line. The sources are internal.

## 7 Missing context and audited files
Missing: `<PROJECT_ROOT>/CLAUDE.md` and `<PROJECT_ROOT>/.claude/rules/`.

md5 of each audited file, taken when the review ended:
```
e7f51abd160a97da620ec0d18daba603 core/budget/report.py
66ac98ced3134591c3bbf30829ece06d core/budget/repo.py
0e6565f1f12238656c2cb21e2a71745a core/budget/ext.py
60d698fc42165779c1956b6e6c7fe515 core/discord/notifier.py
af006b45299a9044af0d79c028844e13 core/settings/service.py
6e2e013c5c766b9fe81dc2a368617737 core/__main__.py
a31acaa560a647b4a52b76da001cd83a core/interfaces.py
225a88f0d0af9fa076e2395866edbdfb core/migration/versions/0013_spend_report.sql
6269a207a5bcc40fbda037ebd2df5280 core/migration/tests/test_migration.py
9495065139b6e6e8f6d9c6b532ecbe2c tests/test_spend_report.py
409c1f4ffd5418398e109614c8e0cc9f tests/test_discord_budget.py
```

## Post-audit fix (main thread, 2026-12-03)
- G2T082-01 fixed: `clean()` replaces every Unicode category C/Z character with a space, collapses whitespace, then caps at 64 and defuses. Test `test_g2t082_01_clean_drops_format_and_separator_chars`.

## Live probes (main thread, 2026-12-03)
- Startup after 09:00: summary for 2026-12-02 posted once to admin (`spend.summary_sent`).
- P-SP3 PASS: `spend.report_channel` set to the Founder room via /setting (audited).
- P-SP1 PASS: `spend.alert_cents=1` → one alert in the Founder room within 60 s (`spend.alert_sent`), no repeat; reset to 2000.
- P-SP4 PASS: `/budget month` in the Founder room (approver) showed month to date by provider and top agents.
- P-SP2 restart-no-repost covered by the later restarts (no second summary for 2026-12-02); P-SP5 billing comparison recorded in the TASK-079 Gate 2 note.
