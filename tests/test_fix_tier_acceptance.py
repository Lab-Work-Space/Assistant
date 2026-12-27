"""TASK-099 T99-24: acceptance of the fix-auto tier. The body the host really writes goes through the real classifier (`decide` and
`act`), over an api.github.com fake that answers from the same bare git remote. Real SQLite, git, checks, CodeService, Log, Engine
and Speaker; fake model, worker, jobs and GitHub."""
import base64
import re
import subprocess
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.agents import engine as engine_mod
from core.code import fix_checks as FC
from core.functions.logs.logsystem import Log
from core.interfaces import ProviderError
from core.voice.tts import Speaker
from tests.code.test_code_service import e, remote, sh  # noqa: F401  (fixtures)
from tests.code.test_fix_auto import AUTO, founder_flag, on, opened, sc
from tests.code.test_fix_review import OK, ROOT, proven, propose, steps
from tests.code.test_fix_task import CODE, env as fix  # noqa: F401  (fixture: the runner with the real CodeService)
from tests.code.test_self_request import s  # noqa: F401  (fixtures)
from tests.growth.test_fix_after_merge import OURS, bad, commit, deployed, feed, git, merge, pings, reverts, watch, went_live
from tests.test_agent_engine import Sink, make, req
from tests.test_self_classify import REPO, Fix, judge as judge_parts
from tests.test_self_workflows import _owners

SLUG = "labworkspace-self-merge"
MSG, SPLIT, CHANGELOG = "core/agents/messages.py", "core/discord/split.py", "CHANGELOG.md"
LOG_SRC = "import logging\n\nlog = logging.getLogger(__name__)\n\n\ndef warn():\n    log.warning('x')\n"
OLD_TEST = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_one(self):\n        self.assertTrue(1)\n"


def now():
    return datetime.now(timezone.utc)


class GitApi:
    """api.github.com for the classifier, answered from the bare remote and the host's fake GitHub `h` (bodies, branches, merges)."""

    def __init__(self, env, h):
        self.env, self.h, self.reviews, self.comments, self.gql, self.labels = env, h, {}, {}, [], []
        self.over = {}  # number -> fields laid over the pull request: one condition broken alone
        self.merged_at = now().isoformat()

    def files(self, a, b):
        """The entries of GET /pulls/{n}/files and of compare, with rename detection."""
        raw = git(self.env, "diff", "--raw", "-z", "-M", "--no-abbrev", a, b).split("\0")
        out, i = [], 0
        while i < len(raw) and raw[i]:
            _, _, old, new, st = raw[i].split()
            n = 2 if st[0] in "RC" else 1
            paths, i = raw[i + 1:i + 1 + n], i + 1 + n
            status = {"A": "added", "M": "modified", "D": "removed", "R": "renamed", "C": "copied", "T": "changed"}[st[0]]
            text = sh("--git-dir=" + self.env.remote, "diff", "-U3", "-M", a, b, "--", *paths)
            patch = text[text.index("\n@@") + 1:].rstrip("\n") if "\n@@" in text else None
            signs = [ln[:1] for ln in (patch or "").split("\n")]
            f = {"filename": paths[-1], "status": status, "sha": old if status == "removed" else new,
                 "additions": signs.count("+"), "deletions": signs.count("-"), "patch": patch}
            if status == "renamed":
                f["previous_filename"] = paths[0]
            out.append(f)
        return out

    def branch(self, n):
        return next(b for b, m in self.h.prs.items() if m == n)

    def pr(self, n):
        head = git(self.env, "rev-parse", self.branch(n))
        base = git(self.env, "rev-parse", "master")
        if n in self.h.merged:
            base = git(self.env, "rev-parse", self.h.merged[n] + "^")
        return {"number": n, "node_id": f"PR{n}", "user": {"login": sc.BOT}, "draft": False, "auto_merge": None,
                "changed_files": len(self.files(git(self.env, "merge-base", base, head), head)),
                "base": {"ref": "master", "sha": base},
                "head": {"sha": head, "ref": self.branch(n), "repo": {"full_name": sc.FORK}},
                "body": self.h.bodies[n], "merge_commit_sha": self.h.merged.get(n),
                "merged_at": self.merged_at if n in self.h.merged else None, **self.over.get(n, {})}

    def entries(self, sha):
        out = []
        for line in git(self.env, "ls-tree", "-l", sha).splitlines():
            meta, path = line.split("\t")
            mode, typ, oid, size = meta.split()
            out.append({"path": path, "mode": mode, "type": typ, "sha": oid, "size": None if size == "-" else int(size)})
        return out

    def __call__(self, method, path, body=None):
        path, _, query = path.partition("?")
        tail = path.removeprefix(f"repos/{REPO}").strip("/")
        page1 = "page=1" in query.split("&")
        if path == "graphql":
            self.gql.append("enable" if "enablePull" in body["query"] else "disable")
            return 200, {"data": {}}
        if not tail:
            return 200, {"allow_auto_merge": True}
        if m := re.fullmatch(r"pulls/(\d+)", tail):
            pr = self.pr(int(m[1]))
            if "enable" in self.gql and self.gql[-1] == "enable":
                pr["auto_merge"] = {"merge_method": "squash"}
            return 200, pr
        if m := re.fullmatch(r"pulls/(\d+)/files", tail):
            pr = self.pr(int(m[1]))
            base = git(self.env, "merge-base", pr["base"]["sha"], pr["head"]["sha"])
            return 200, self.files(base, pr["head"]["sha"]) if page1 else []
        if m := re.fullmatch(r"pulls/(\d+)/reviews", tail):
            got = self.reviews.setdefault(int(m[1]), [])
            if method == "POST":
                got.append({"id": len(got) + 1, "state": "APPROVED", "body": body["body"], "commit_id": body["commit_id"],
                            "user": {"login": sc.APP_LOGIN, "id": sc.APP_BOT_ID, "type": "Bot"}})
                return 200, got[-1]
            return 200, got if page1 else []
        if m := re.fullmatch(r"pulls/(\d+)/reviews/(\d+)/dismissals", tail):
            self.reviews[int(m[1])][int(m[2]) - 1]["state"] = "DISMISSED"
            return 200, {}
        if m := re.fullmatch(r"issues/(\d+)/labels(/.*)?", tail):
            self.labels.append((method, body))
            return 200, []
        if m := re.fullmatch(r"issues/(\d+)/comments", tail):
            got = self.comments.setdefault(int(m[1]), [])
            if method == "POST":
                got.append({"id": 1, "user": {"login": sc.APP_LOGIN}, "body": body["body"]})
                return 201, got[-1]
            return 200, got if page1 else []
        if re.fullmatch(r"issues/comments/\d+", tail):
            return 200, {}
        if tail.startswith("compare/"):
            a, b = tail[8:].split("...")
            mb = git(self.env, "merge-base", a, b)
            return 200, {"merge_base_commit": {"sha": mb}, "files": self.files(mb, b)}
        if tail.startswith("git/trees/"):
            return 200, {"tree": self.entries(tail[10:])}
        if tail.startswith("git/blobs/"):
            raw = subprocess.run(["git", "--git-dir=" + self.env.remote, "cat-file", "blob", tail[10:]], capture_output=True,
                                 check=True).stdout
            return 200, {"content": base64.b64encode(raw).decode()}
        if tail == "git/ref/heads/master":
            return 200, {"object": {"sha": git(self.env, "rev-parse", "master")}}
        if m := re.fullmatch(r"commits/([0-9a-f]{40})", tail):
            _, *parents = git(self.env, "rev-list", "--parents", "-n1", m[1]).split()
            return 200, {"parents": [{"sha": p} for p in parents], "files": self.files(parents[0], m[1])}
        if m := re.fullmatch(r"commits/([0-9a-f]{40})/pulls", tail):
            return 200, [self.pr(n) for n, sha in self.h.merged.items() if sha == m[1]] if page1 else []
        raise AssertionError((method, path))

    def judge(self, n=7):
        """What the job `decide` answers for this pull request."""
        pr, files, zt, mf, cs, facts = sc._fetch_decide(self, REPO, n)
        return sc.decide(pr, files, zt, mf, cs, True, facts)

    def act(self, n=7):
        """Both jobs of self-classify.yml, one after the other."""
        verdict, reasons = self.judge(n)
        env = {"REPO": REPO, "PR_NUMBER": str(n), "APP_SLUG": SLUG, "VERDICT": verdict, "HEAD": self.pr(n)["head"]["sha"],
               "REASONS": ",".join(reasons) or "none", "GITHUB_RUN_ATTEMPT": "1", "DECIDE_RESULT": "success"}
        assert sc.run_mode("act", env, self) == 0
        return verdict


def seed(env):
    """Files on master that the broken cases need. Before the fix task clones."""
    commit(env, {MSG: LOG_SRC, SPLIT: "a = 1\n", "core/provider/registry.py": "a = 1\n", "core/tasks/ports.py": "a = 1\n",
                 "core/voice/pcm.py": "a = 1\n", CHANGELOG: "# Log\n", "tests/test_old.py": OLD_TEST,
                 "core/code/service.py": "a = 1\n"})


async def built(env, n_seed=True):
    """The real host's open fix PR with the switch on, and the classifier's view of it."""
    if n_seed:
        seed(env)
    h = await opened(env)
    return h, GitApi(env, h)


def push_more(env, h, changes, n=7):
    """One more commit on the PR's branch (path -> text, None deletes); the marker's head follows, as a forger would do."""
    api = GitApi(env, h)
    branch = api.branch(n)
    old = git(env, "rev-parse", branch)
    work = str(Path(env.remote).parent / f"p{len(list(Path(env.remote).parent.glob('p*')))}")
    sh("clone", "-q", "-b", branch, env.remote, work)
    for rel, text in changes.items():
        path = Path(work, rel)
        if text is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    sh("add", "-A", cwd=work)
    sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "more", cwd=work)
    sh("push", "-q", "origin", branch, cwd=work)
    h.bodies[n] = h.bodies[n].replace(old, git(env, "rev-parse", branch))


def diff_of(env, h, n=7):
    return sh("--git-dir=" + env.remote, "diff", "-U3", "--no-color", "--no-renames", "master..." + GitApi(env, h).branch(n))


# ---- the host's real body through the real classifier
async def test_host_fix_body_is_auto_and_the_app_merges_it(fix):  # noqa: F811
    h, api = await built(fix)
    assert api.judge() == ("auto", [])
    assert api.act() == "auto" and api.gql == ["enable"]
    assert [(r["state"], r["body"]) for r in api.reviews[7]] == [("APPROVED", sc.AUTO_BODY)]


async def test_host_v1_body_waits_for_a_founder(fix):  # noqa: F811  (a fix PR of a host that has no v2: PR 1, or auto_merge off)
    seed(fix)
    h = await opened(fix, auto=False)
    api = GitApi(fix, h)
    assert api.judge() == ("founder", ["outside_zone"])
    assert api.act() == "founder" and api.gql == [] and api.reviews.get(7, []) == []


async def test_tainted_never_auto(fix):  # noqa: F811
    h = await on(fix)
    await proven(fix, OK, OK)
    await fix.db.execute("UPDATE code_tasks SET tainted=1")
    await steps(fix, 4)
    api = GitApi(fix, h)
    assert api.judge() == ("founder", ["tainted", "outside_zone"]) and api.act() == "founder" and api.gql == []


async def test_propose_never_auto(fix, tmp_path):  # noqa: F811  (G1T099-11)
    h = await on(fix)
    fix.engine.script = []
    await propose(fix, tmp_path)
    api = GitApi(fix, h)
    assert "employee-self v2 kind=fix" in h.bodies[7]  # the host does not decide the tier: the classifier does
    assert api.judge() == ("founder", ["fix_path"]) and api.act() == "founder" and api.gql == []


async def test_host_body_of_a_stop_at_the_moment_of_opening(fix):  # noqa: F811  (G1T099-15)
    import asyncio
    h = await on(fix)
    await proven(fix, OK, OK)
    loop = asyncio.get_running_loop()
    h.on_create = lambda: asyncio.run_coroutine_threadsafe(fix.fx.stop("founder", None, "discord:1"), loop).result(30)
    await steps(fix, 4)
    api = GitApi(fix, h)
    created = h.opened()[0]["body"]
    assert "employee-self v2" in created  # the window of spec 9.3: created with the marker, stripped right after
    assert api.judge() == ("founder", ["marker_missing", "outside_zone"]) and api.act() == "founder" and api.gql == []


async def test_host_revert_body_is_auto_only_after_an_app_approval(fix):  # noqa: F811
    h, api = await built(fix)
    assert api.act() == "auto"  # the approval the revert needs is the one the real `act` wrote
    msha = await merge(fix, h)
    await deployed(fix, h, msha)
    await feed(fix, "add.failed")
    await bad(fix)
    (t,) = await reverts(fix)
    assert "employee-self v2 kind=revert" in h.bodies[8], dict(t)
    assert api.judge(8) == ("auto", [])
    assert api.act(8) == "auto"
    api.reviews[7][0]["user"]["login"] = "lw-praw[bot]"
    assert api.judge(8) == ("founder", ["revert_origin"])
    api.reviews[7] = []
    assert api.judge(8) == ("founder", ["revert_origin"])


# ---- AS-7: the automatic merge as a start (plan section 8)
async def test_as7_off(fix):  # noqa: F811
    h, api = await built(fix)
    assert api.act() == "auto"
    await fix.set(AUTO, "off")
    await watch(fix)
    assert api.judge() == ("founder", ["marker_missing", "outside_zone"])
    assert api.act() == "founder" and api.gql == ["enable", "disable"] and api.reviews[7][0]["state"] == "DISMISSED"


@pytest.mark.parametrize("sql", ["SELECT 1", "DELETE FROM fix_state"])
async def test_as7_restart(fix, sql):  # noqa: F811
    h, api = await built(fix)
    if sql == "SELECT 1":
        await fix.fx.stop("founder", None, "discord:1")
    else:
        await fix.db.execute(sql)
    fix.fx = fix.service()
    await watch(fix)
    assert "employee-self" not in h.bodies[7] and await founder_flag(fix) == 1


async def test_as7_cost(fix):  # noqa: F811
    h, api = await built(fix)
    calls = len(fix.engine.reqs)
    api.act()
    await fix.fx.stop("founder", None, "discord:1")
    await steps(fix, 2)
    assert len(fix.engine.reqs) == calls


async def test_as7_orphan(fix):  # noqa: F811
    h, api = await built(fix)
    head = api.pr(7)["head"]["sha"]
    h.bodies[7] = h.bodies[7].replace(head, "b" * 40)
    assert api.judge() == ("pending", ["marker_stale"])
    assert api.act() == "pending" and api.gql == []


# ---- one D-5 condition broken alone, on the real host PR
def body_swap(old, new):
    def change(env, h, api):
        assert old in h.bodies[7]
        h.bodies[7] = h.bodies[7].replace(old, new)
    return change


def over(**kw):
    return lambda env, h, api: api.over.update({7: kw})


def more(changes):
    return lambda env, h, api: push_more(env, h, changes)


def drop_test(env, h, api):
    push_more(env, h, {"tests/fixes/test_fg1_1.py": None})


@pytest.mark.parametrize("reasons,change", [
    pytest.param(["not_bot_fork"], over(user={"login": "somebody"}), id="author"),
    pytest.param(["draft"], over(draft=True), id="draft"),
    pytest.param(["base_not_master"], None, id="base"),
    pytest.param(["tainted"], body_swap("taint=clean", "taint=tainted"), id="tainted"),
    pytest.param(["marker_invalid", "fix_files"], body_swap("qa=accept", "qa=return"), id="qa_review"),
    pytest.param(["marker_invalid", "fix_files"], body_swap(" sec=accept", ""), id="security_review"),
    pytest.param(["fix_test_missing"], drop_test, id="no_test_added"),
    pytest.param(["fix_status", "fix_path"], more({"tests/test_old.py": None}), id="test_deleted"),
    pytest.param(["fix_path"], more({"tests/test_old.py": OLD_TEST + "# x\n"}), id="test_edited"),
    pytest.param(["fix_log_removed"], more({MSG: LOG_SRC.replace("warning", "info")}), id="log_level_lowered"),
    pytest.param(["fix_log_removed"], more({MSG: LOG_SRC.replace("    log.warning('x')\n", "    return None\n")}), id="log_removed"),
    pytest.param(["fix_path"], more({"core/code/service.py": "a = 2\n"}), id="guarded_path"),
])
async def test_one_condition_broken_alone(fix, reasons, change):  # noqa: F811
    h, api = await built(fix)
    assert api.judge() == ("auto", [])
    if change is None:
        api.over[7] = {"base": {"ref": "dev", "sha": api.pr(7)["base"]["sha"]}}
    else:
        change(fix, h, api)
    assert api.judge() == ("founder", reasons)


async def test_one_condition_auto_merge_off_is_only_pending(fix):  # noqa: F811
    h, api = await built(fix)
    pr, files, zt, mf, cs, facts = sc._fetch_decide(api, REPO, 7)
    assert sc.decide(pr, files, zt, mf, cs, False, facts) == ("pending", ["auto_merge_off"])


async def test_five_and_six_files_host_and_classifier_agree(fix):  # noqa: F811
    h, api = await built(fix)  # two files: the test and core/tasks/repo.py
    push_more(fix, h, {SPLIT: "a = 2\n", "core/provider/registry.py": "a = 2\n", "core/tasks/ports.py": "a = 2\n"})
    assert api.judge() == ("auto", []) and FC.size_check(diff_of(fix, h)) is None
    push_more(fix, h, {"core/voice/pcm.py": "a = 2\n"})
    assert api.judge() == ("founder", ["fix_files"]) and FC.size_check(diff_of(fix, h)) == "fix_too_large"


async def test_200_and_201_lines_host_and_classifier_agree(fix):  # noqa: F811
    h, api = await built(fix)
    used = sum(f["additions"] + f["deletions"] for f in sc._fetch_decide(api, REPO, 7)[1])
    push_more(fix, h, {CHANGELOG: "# Log\n" + "- a\n" * (200 - used)})
    assert api.judge() == ("auto", []) and FC.size_check(diff_of(fix, h)) is None
    push_more(fix, h, {CHANGELOG: "# Log\n" + "- a\n" * (201 - used)})
    assert api.judge() == ("founder", ["fix_lines"]) and FC.size_check(diff_of(fix, h)) == "fix_too_large"


# ---- the guarded list of design D-5, entry by entry, with a rename into it and out of it
GUARDED = (".github/", "deploy/", "core/migration/", "core/approvals/", "core/sandbox/", "core/code/", "core/growth/", "core/selftools/",
           "core/artifacts/", "core/settings/", "core/config", "core/budget/", "core/gate/", "core/mcp/", "core/db/",
           "core/functions/logs/", "core/interfaces.py", "core/extensions.py", "core/agent_tools/registry.py",
           "core/discord/approver.py", "core/discord/allowlist.py", "core/discord/buttons.py", "core/discord/client.py", "mcp/",
           "constraints/", "pyproject.toml", "prompts/", "conftest.py", "tests/", "tools/")


def tracked():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return [p for p in out.split("\0") if p]


def under(entry):
    return next(p for p in tracked() if p == entry or p.startswith(entry) and (entry.endswith("/") or entry == "core/config"))


@pytest.mark.parametrize("entry", GUARDED)
def test_fix_tier_guarded_entry(entry):
    path = entry if entry == "conftest.py" else under(entry)
    modified = judge_parts(*Fix(paths={path: ("a = 1\n", "a = 2\n")}).parts())
    assert modified == ("founder", ["fix_path"])
    for new, old in ((path, SPLIT), ("core/voice/pcm.py", path)):  # renamed into the entry, and out of it
        pr, files, facts = Fix(paths={new: ("a = 1\n", "a = 2\n")}).parts()
        i = next(i for i, f in enumerate(files) if f["filename"] == new)
        files[i].update(status="renamed", previous_filename=old)
        facts["compare"][i] = (new, "renamed", files[i]["sha"])
        v, r = judge_parts(pr, files, facts)
        assert v == "founder" and "fix_status" in r, (new, old, r)
        assert FC.fix_path(old, "D", None, True)  # the host reads a rename as a delete and an add: the delete is refused
    assert FC.fix_path(path, "M", None, True) is None if path.startswith(FC.PROPOSE) else FC.fix_path(path, "M", None, True)


def test_open_lists_agree_on_every_tracked_file():
    """Classifier, CODEOWNERS and the host's list, over every tracked file and a few names a fix could create."""
    rules = [(ln.split()[0], ln.split()[1:]) for ln in (ROOT / ".github" / "CODEOWNERS").read_text().splitlines()
             if ln.strip() and not ln.startswith("#")]
    probes = ["tests/fixes/test_fg1_1.py", "tests/fixes/test_fg999999999_99.py", "tests/fixes/conftest.py", "tests/fixes/__init__.py",
              "tests/fixes/a/test_fg1_1.py", "core/discord/split_2.py", "core/discord/__init__.py", "docs/CHANGELOG.md"]
    paths = tracked() + probes
    assert len(paths) > 500 and FC.OPEN == sc.OPEN
    wrong = []
    for path in paths:
        is_test = bool(sc.FIX_TEST_RE.fullmatch(path))
        classifier = path in sc.LISTED or is_test  # the safe direction: unowned implies open; an open file may have an owner
        codeowners = _owners(rules, path) == [] and not sc.ZONE_RE.fullmatch(path)
        host = path in FC.OPEN or path == CHANGELOG or is_test
        if classifier != host or codeowners and not classifier:
            wrong.append((path, classifier, codeowners, host))
        if classifier:
            assert FC.fix_path(path, "A" if is_test else "M", path if is_test else None, True) is None, path
    assert wrong == []


# ---- the end to end runs of spec 18.3 that need the tier
async def test_e2e_open_file_fault_auto_merges_and_goes_live(fix):  # noqa: F811
    h, api = await built(fix)
    assert api.act() == "auto"
    msha = await merge(fix, h)
    await deployed(fix, h, msha)
    assert (await fix.group())["status"] == "live" and await founder_flag(fix) == 0
    assert await pings(fix) == [] and await reverts(fix) == []


async def test_e2e_guarded_fault_waits_for_founder_with_auto_on(fix, tmp_path):  # noqa: F811
    h = await on(fix)
    fix.engine.script = []
    await propose(fix, tmp_path)
    api = GitApi(fix, h)
    assert api.act() == "founder" and api.gql == []
    await fix.db.execute("UPDATE code_tasks SET tier='founder'")  # what the watcher reads from the classifier's comment
    await steps(fix, 2)
    assert await pings(fix) == ["1:guarded_pr:1"] and await founder_flag(fix) == 1


# ---- a new fault that is not from our code must not revert (owner, 2026-12-27)
async def live_now(env):
    env.clock.t = now() - timedelta(seconds=5)  # real signals carry the real time
    h, msha = await went_live(env)
    return h


def real_log(env, tmp_path):
    log = Log(str(tmp_path / "bot.log"), stdout=False)
    seen = []

    def hook(sig):
        seen.append(sig)
        env.fx.on_signal(sig)
    log.fix = hook
    return log, seen


async def stopped(env):
    return await env.db.fetchval("SELECT stopped FROM fix_state WHERE id=1")


@pytest.mark.parametrize("code,stops", [("timeout", 0), ("rate_limited", 0), ("bad_request", 1)])
async def test_provider_error_in_an_agent_run_reverts_nothing(fix, tmp_path, monkeypatch, code, stops):  # noqa: F811
    await live_now(fix)
    monkeypatch.setattr(engine_mod, "RETRY_S", 0)
    log, seen = real_log(fix, tmp_path)
    boom = ProviderError(code, retryable=code != "bad_request")
    eng, ctx, _, _ = make([[boom], [boom]])
    ctx.log = log
    res = await eng.run(req(Sink()))
    assert not res.ok
    await bad(fix)
    assert [x.frames for x in seen if x.event == "agent.run_failed"] == [()]  # logged after the except block
    assert (await stopped(fix) or 0) == stops and await reverts(fix) == [] and (await fix.group())["status"] == "live"


@pytest.mark.parametrize("code", ["timeout", "rate_limited", "bad_request"])
async def test_provider_error_in_speech_reverts_nothing(fix, tmp_path, code):  # noqa: F811  (DEFECT-001)
    await live_now(fix)
    log, seen = real_log(fix, tmp_path)

    class Tts:
        async def synthesize_speech(self, **kw):
            raise ProviderError(code)

    ctx = SimpleNamespace(log=log, config=SimpleNamespace(tts_model="google/tts", tts_voice="Kore", tts_max_chars=500),
                          providers={"google": Tts()}, personas=SimpleNamespace(get=lambda i: None), budget=None)
    mgr = SimpleNamespace(session=SimpleNamespace(connected=lambda: True, voice_channel=None),
                          music=SimpleNamespace(playing=False))
    speaker = Speaker(ctx, mgr)
    speaker.queue = deque([("praw", "สวัสดีค่ะ", None)])
    await speaker._run()
    await bad(fix)
    (sig,) = [x for x in seen if x.event == "tts.failed"]
    assert sig.fields["error"] == "ProviderError" and sig.frames  # the catching frame is ours
    assert await stopped(fix) == 1
    assert (await fix.group())["status"] == "live" and await reverts(fix) == [], (sig.fields, sig.frames)


# ---- after /fix resume
async def test_second_frameless_error_after_resume_pings_again(fix):  # noqa: F811  (DEFECT-002)
    await live_now(fix)
    for event, want in (("first.failed", [1]), ("second.failed", [1, 1])):
        await feed(fix, event, at=now())
        await bad(fix)
        assert await stopped(fix) == 1
        assert [p["ping"] for p in await fix.posts("1:stopped%")] == want, event  # one ping per time fixing stops
        assert await fix.fx.resume("discord:1")


async def test_a_later_framed_error_after_a_frameless_stop_still_pings(fix):  # noqa: F811
    await live_now(fix)
    await feed(fix, "first.failed", at=now())
    await bad(fix)
    await fix.fx.resume("discord:1")
    await feed(fix, "second.failed", at=now(), frames=OURS)
    await bad(fix)
    assert [p["ping"] for p in await fix.posts("1:stopped%")] == [1, 1] and len(await reverts(fix)) == 1


async def test_second_stop_after_a_revert_and_resume_pings_again(fix):  # noqa: F811  (DEFECT-002, the parked-group branch)
    await live_now(fix)
    await feed(fix, "first.failed", at=now(), frames=OURS)
    await bad(fix)
    await fix.fx.resume("discord:1")
    await feed(fix, "second.failed", at=now(), frames=OURS)
    await bad(fix)
    assert await stopped(fix) == 1 and [p["ping"] for p in await fix.posts("1:stopped%")] == [1, 1]
