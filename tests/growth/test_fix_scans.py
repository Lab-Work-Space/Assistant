"""TASK-099 T99-13: source scans. No new log call carries a log value, a cause or project text; every new log event is in spec 17;
every PR 1 test name of spec 18 exists. What goes to GitHub is scanned on the live runs in test_fix_acceptance.py."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = (ROOT / "docs/specs/2026-12-27-fix-from-logs-spec.md").read_text(encoding="utf-8")
NEW = ["core/growth/fixes.py", "core/growth/fix_rules.py", "core/code/fix_checks.py", "core/code/proof_main.py",
       "core/discord/fix_commands.py", "core/discord/fix_notices.py"]
CHANGED = ["core/code/service.py", "core/code/git.py", "core/code/workspace.py", "core/code/selfpr.py", "core/jobs/kinds/code_task.py",
           "core/growth/gaps_ext.py"]
# spec 17: "Fields: ids, counts and tokens only". `key`: a host-made id. Limit: only the new files are scanned; the three log calls
# added to changed files (code.review_wait, command.failed, fix.init_failed) carry a code and a class name only (read by hand)
FIELDS = {"id", "code", "count", "status", "reason", "role", "error", "key"}
TEXT = re.compile(r"\b(cause|why|lines|reply|findings|text|sentence|goal|diff|fields|message|summary|body|said)\b")


def log_calls(source: str):
    """(event, {field: source of its value}) of every write_log, self._log and stdlib log call."""
    for n in ast.walk(ast.parse(source)):
        if not (isinstance(n, ast.Call) and isinstance(n.func, (ast.Attribute, ast.Name))):
            continue
        name = n.func.attr if isinstance(n.func, ast.Attribute) else n.func.id
        owner = getattr(getattr(n.func, "value", None), "id", None)
        extra = {}
        if name == "write_log" and len(n.args) >= 2:
            event = n.args[1]
        elif name == "_log" and (n.args or n.keywords):  # a wrapper may hold the event itself: self._log(error=...)
            event = n.args[0] if n.args else ast.Constant("<wrapper>")
        elif owner == "log" and name in ("debug", "info", "warning", "error", "exception") and n.args:
            event = n.args[0]
            extra = {f"arg{i}": ast.unparse(a) for i, a in enumerate(n.args[1:], 1)}
        else:
            continue
        literal = str(event.value).split()[0] if isinstance(event, ast.Constant) else "<computed>"
        yield literal, {**{k.arg or "**": ast.unparse(k.value) for k in n.keywords}, **extra}


def carried(source: str) -> list:
    """Log calls of the fix pipeline whose field is not an id, count or token, or reads project text."""
    return [(e, k, v) for e, f in log_calls(source) for k, v in f.items()
            if (k, v) != ("**", "f")  # the two `_log(**f)` wrappers passing on what their callers gave
            if k not in FIELDS and not k.startswith("arg") or TEXT.search(v) and not v.startswith(("len(", "type("))]


def spec_events() -> set:
    para = SPEC.split("**New log events**", 1)[1].split("\n", 1)[0]
    return {e for e in re.findall(r"`([a-z_.]+)`", para)}


def fix_events(source: str) -> set:
    return {e for e, _ in log_calls(source) if e.startswith("fix.") or e == "code.review_wait"}


def test_the_scan_sees_a_planted_log_call():
    bad = 'self._log("fix.planted", id=1, cause=g["cause"])\nself._log("fix.x", status=reply.text)'
    assert [c[:2] for c in carried(bad)] == [("fix.planted", "cause"), ("fix.x", "status")]
    assert fix_events(bad) - spec_events() == {"fix.planted", "fix.x"}
    assert [c[1] for c in carried('self._log(reply=r)\nlog.warning("fix.x %s", g["cause"])\nself._log(event, id=findings)')] \
        == ["reply", "arg1", "id"]


def test_no_new_log_call_carries_a_value_a_cause_or_project_text():
    found = {p: c for p in NEW if (c := carried((ROOT / p).read_text(encoding="utf-8")))}
    assert found == {}


def test_every_new_log_event_is_in_spec_17():
    assert {"fix.group_new", "fix.live", "fix.post_failed"} <= spec_events()
    got = set().union(*(fix_events((ROOT / p).read_text(encoding="utf-8")) for p in NEW + CHANGED))
    assert got - spec_events() == set()


# spec 1.6, 18.1 to 18.3, the rows of PR 1 (T99-03 to 13); PR 2 names (classifier, CI, CODEOWNERS, auto tier, revert merge) are left out
PR1 = """test_garbage_values_refused test_seq_never_reused test_triage_untainted_inputs test_unknown_tool_name_is_text
test_log_value_cannot_steer test_founder_followup_on_fix_row_refused test_proof_ignores_untracked_and_ignored_files
test_proof_tree_has_no_outside_link test_propose_opens_founder_pr test_propose_new_file_or_init_refused
test_other_protected_still_parked test_propose_never_auto test_log_value_in_diff_refused test_fix_refuses_silencing
test_coding_line_refused test_shape_allowlist test_plusplus_line_is_seen test_fix_task_cannot_touch_fix_commands
test_review_wait_is_not_busy test_second_rejection_cancels_the_row test_budget_wait_does_not_block_deploy
test_restart_in_review_ships_nothing test_review_wait_readers test_second_live_fix_recurs_while_stopped
test_founder_stop_still_reverts test_missing_state_row_is_stopped test_one_fix_at_a_time test_sixth_fix_of_day_waits
test_day_count_survives_restart test_second_attempt_then_parked test_budget_five_usd test_budget_inside_ceiling
test_switch_seeds_off_and_founder_only test_one_send_back_per_reviewer test_recurrence_seven_days_inside_and_outside
test_new_error_thirty_minutes_inside_and_outside test_triage_within_five_minutes test_triage_six_per_hour
test_two_founder_prs_block_the_next test_five_and_six_files test_200_and_201_lines test_fix_loop_stops
test_two_command_faults_two_groups test_provider_timeout_no_model_call test_ship_waits_for_both_accepts test_v1_marker_bytes
test_no_log_text_in_pr test_start_fix_only_from_fixes test_error_inventory test_source_pins
test_e2e_guarded_fault_waits_for_founder test_e2e_new_error_after_deploy_stops_and_reverts test_e2e_recurrence_stops_and_reverts
""".split() + [f"test_as{n}_{c}" for n in range(1, 7) for c in ("off", "restart", "cost", "orphan")]


def test_every_pr1_test_name_of_the_spec_exists():
    have = {m for p in (ROOT / "tests").rglob("test_*.py") for m in re.findall(r"def (test_\w+)\(", p.read_text(encoding="utf-8"))}
    assert [n for n in PR1 if n not in have] == []
