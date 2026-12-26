"""TASK-088 T88-11: self-change watcher core (spec 3.5, 3.5a, 3.5c, 5.3). Fake GitHub opener, fake clock; no network."""
import base64
import datetime as dt
import json
import re
from pathlib import Path

import pytest

from core.code import selfpr as SP
from tests.code.test_code_service import e, remote, sh  # noqa: F401  (fixtures)
from tests.code.test_self_request import A, C, s  # noqa: F401  (fixtures)

CODE, PUSHED, MERGE = "CT-HQ-0001", "a" * 40, "b" * 40
SLUG, BOT_ID, HQ, THREAD = "emp-self", 4242, 999, 555
T0 = dt.datetime(2026, 12, 20, 10, 0, tzinfo=dt.timezone.utc)
REPO = "/repos/Lab-Work-Space/Assistant"
TOML = b'name = "foo"\ndescription = "Lists open tasks @everyone ```x```"\n'


class WSink:
    def __init__(self, outer, chan):
        self.o, self.chan = outer, chan

    async def start(self): pass
    async def write(self, t): self.o.msgs.append((self.chan, "praw", t))
    async def finish(self): return []

    async def send_embed(self, embed, view=None):
        self.o.embeds.append((self.chan, embed))
        return 1


class WSinks:
    def __init__(self):
        self.msgs, self.embeds = [], []

    def for_channel(self, chan, persona, fallback=False):
        return WSink(self, chan)


def fcomment(verdict="founder", head=PUSHED, reasons="outside_zone", login=SLUG + "[bot]", uid=BOT_ID, typ="Bot", body=None):
    return {"body": body or f"<!-- self-classify v1 -->\nverdict={verdict} head={head} reasons={reasons}",
            "user": {"login": login, "id": uid, "type": typ}, "author_association": "NONE"}


def review(sha=PUSHED, state="APPROVED", login=SLUG + "[bot]", uid=BOT_ID):
    return {"state": state, "commit_id": sha, "user": {"login": login, "id": uid, "type": "Bot"}}


def pfile(name, status="added"):
    return {"filename": name, "status": status}


def zone(name="foo", status="added"):
    return [pfile(f"tools/self/{name}/{f}", status) for f in ("manifest.toml", "tool.py", "cases.json")]


class GH:
    """Fake api.github.com for the watcher routes. Scripts are plain attributes."""

    def __init__(self):
        self.calls = []
        self.state, self.merged, self.merge_sha, self.body = "open", False, None, "text\n<!-- employee-self v1 -->"
        self.author, self.files, self.issue, self.reviews = SP.BOT, [pfile("README.md")], [], []
        self.manifest = TOML
        self.status = {}  # (method, route) -> status override
        self.hdr, self.compare_status, self.runs = {}, "behind", []

    def pr(self):
        return {"number": 7, "user": {"login": self.author}, "state": self.state, "merged": self.merged, "merge_commit_sha": self.merge_sha,
                "body": self.body, "changed_files": len(self.files), "head": {"sha": PUSHED}}

    def __call__(self, method, url, headers, data, timeout):
        st, _, raw = self._route(method, url, headers, data, timeout)
        return st, dict(self.hdr), raw

    def _route(self, method, url, headers, data, timeout):
        self.calls.append((method, url, headers["Authorization"], json.loads(data) if data else None))
        route = re.sub(r"\?.*", "", url.split("/repos/", 1)[1])
        route = route.replace("Lab-Work-Space/Assistant", "UP").replace("Labworkspace309/Assistant", "FORK")
        if (method, route) in self.status:
            return self.status[(method, route)], {}, b"{}"
        if route == "UP/pulls/7" and method == "GET":
            return 200, {}, json.dumps(self.pr()).encode()
        if route == "UP/pulls/7" and method == "PATCH":
            self.body = json.loads(data)["body"]
            return 200, {}, json.dumps(self.pr()).encode()
        got = {"UP/pulls/7/files": self.files, "UP/issues/7/comments": self.issue, "UP/pulls/7/comments": [], "UP/pulls/7/reviews": self.reviews}
        if method == "GET" and route in got:
            return 200, {}, json.dumps(got[route]).encode()
        if method == "GET" and route.startswith("UP/contents/tools/self/"):
            if self.manifest is None:
                return 404, {}, b"{}"
            return 200, {}, json.dumps({"encoding": "base64", "size": len(self.manifest), "content": base64.b64encode(self.manifest).decode()}).encode()
        if method == "GET" and route.startswith("UP/compare/"):
            return 200, {}, json.dumps({"status": self.compare_status}).encode()
        if method == "GET" and route == "UP/actions/workflows/ci.yml/runs":
            return 200, {}, json.dumps({"workflow_runs": self.runs}).encode()
        if method == "DELETE" and route.startswith("FORK/git/refs/heads/"):
            return 204, {}, b""
        return 500, {}, b"{}"

    def posted(self, method):
        return [c for c in self.calls if c[0] == method]


@pytest.fixture
async def w(s, tmp_path, monkeypatch):  # noqa: F811
    s.gh, s.ctx.sinks = GH(), WSinks()
    s.sinks = s.ctx.sinks
    s.svc.sp_opener = s.gh
    s.svc.clock = lambda: T0 + dt.timedelta(minutes=10)
    s.ctx.config.self_app_slug, s.ctx.config.self_app_bot_id, s.ctx.config.approval_channel_id = SLUG, BOT_ID, HQ
    git = tmp_path / "root" / ".git"
    git.mkdir(parents=True)
    (git / "HEAD").write_text("c" * 40 + "\n")
    s.svc.root = tmp_path / "root"
    monkeypatch.setattr("core.code.service.PROJECT_ROOT", Path(__file__).resolve().parents[2])  # the real deploy/autodeploy.py
    return s


async def mkrow(s, **o):
    d = dict(code=CODE, status="open", pr_number=7, pushed_sha=PUSHED, head_sha=PUSHED, activity_at="2026-12-20T10:00:00.000Z", tier=None,
             tainted=0, branch="ai/ct-hq-0001-foo-bar")
    d.update(o)
    cols = list(d)
    await s.db.execute(
        f"INSERT INTO code_tasks (code,dept,requested_by,last_requested_by,owner,repo,base,branch,goal,origin,origin_channel_id,origin_thread_id,"
        f"target,fork_owner,pr_url,{','.join(c for c in cols if c not in ('code','branch'))}) "
        f"VALUES (?1,'HQ','praw','praw','Lab-Work-Space','Assistant','master',?2,'Add a self tool for tasks','discord',1,{THREAD},'self',"
        f"'Labworkspace309','https://github.com/Lab-Work-Space/Assistant/pull/7',"
        + ",".join(f"?{i + 3}" for i in range(len(cols) - 2)) + ")", d["code"], d["branch"], *[d[c] for c in cols if c not in ("code", "branch")])
    return await s.row(CODE)


async def tick(s):
    await s.svc.watch()
    await s.settle()
    return await s.row(CODE)


def texts(s, chan=None):
    return [m[2] for m in s.sinks.msgs if chan is None or m[0] == chan]


def audits(s, action, field=None):
    return s.db.fetch("SELECT * FROM audit_log WHERE scope='code' AND action=?1 AND (?2 IS NULL OR field=?2) ORDER BY id", action, field)


# ---- (1) merged
async def test_merged_waiting(w):
    await mkrow(w)
    w.gh.merged, w.gh.merge_sha, w.gh.state = True, MERGE, "closed"
    row = await tick(w)
    assert (row["status"], row["error"], row["merge_sha"], row["deploy"]) == ("closed", None, MERGE, "waiting")
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", row["merged_at"])
    (a,) = await audits(w, "activate", "merge")
    assert (a["ref"], a["new_value"], a["actor"]) == (CODE, MERGE, "cli:system")
    assert "Waiting for auto-deploy" in texts(w, THREAD)[0] and MERGE[:7] in texts(w)[0]


@pytest.mark.parametrize("path", ["deploy/autodeploy.py", ".github/workflows/ci.yml", "core/migration/versions/0099_x.sql"])
async def test_merged_held_manual(w, path):
    await mkrow(w)
    w.gh.merged, w.gh.merge_sha, w.gh.state, w.gh.files = True, MERGE, "closed", [pfile("README.md"), pfile(path)]
    row = await tick(w)
    assert row["deploy"] == "manual_required" and "held paths" in texts(w)[0]


async def test_merged_head_not_sha_manual(w):
    await mkrow(w)
    (w.svc.root / ".git" / "HEAD").write_text("ref: refs/heads/master\n")
    w.gh.merged, w.gh.merge_sha, w.gh.state = True, MERGE, "closed"
    row = await tick(w)
    assert row["deploy"] == "manual_required" and "does not auto-deploy" in texts(w)[0]


async def test_merged_truncated_files_fail_closed(w):
    await mkrow(w)
    w.gh.merged, w.gh.merge_sha, w.gh.state = True, MERGE, "closed"
    pr = w.gh.pr
    w.gh.pr = lambda: {**pr(), "changed_files": 150}
    assert (await tick(w))["deploy"] == "manual_required"


async def test_merged_removes_workspace(w):
    from core.code import workspace as W
    await mkrow(w)
    p = W.paths(CODE)
    import os
    os.makedirs(p.git if hasattr(p, "git") else str(p), exist_ok=True)
    w.gh.merged, w.gh.merge_sha, w.gh.state = True, MERGE, "closed"
    await tick(w)
    assert not os.path.exists(p.git)


# ---- (2) closed unmerged
async def test_closed_deletes_branch(w):
    await mkrow(w)
    w.gh.state = "closed"
    row = await tick(w)
    assert (row["status"], row["error"]) == ("closed", "pr_closed") and "closed without merge" in texts(w, THREAD)[0]
    (d,) = w.gh.posted("DELETE")
    assert d[1].endswith("/repos/Labworkspace309/Assistant/git/refs/heads/ai/ct-hq-0001-foo-bar") and d[2] == "Bearer " + A  # token A
    assert not any(c[2] == "Bearer " + A for c in w.gh.calls if c[0] != "DELETE")


async def test_closed_delete_failure_retried(w):
    await mkrow(w)
    w.gh.state = "closed"
    w.gh.status[("DELETE", "FORK/git/refs/heads/ai/ct-hq-0001-foo-bar")] = 500
    assert (await tick(w))["status"] == "open"
    w.gh.status.clear()
    assert (await tick(w))["status"] == "closed"


# ---- (3) verdict
async def test_verdict_founder_s2_s3_once_per_push(w):
    await mkrow(w, tainted=1)
    w.gh.issue = [fcomment("founder", reasons="outside_zone,rename")]
    w.gh.files = [pfile("core/x.py"), pfile("we`ird*.py")]
    row = await tick(w)
    assert row["tier"] == "founder"
    (a,) = await audits(w, "decide", "tier")
    assert a["new_value"] == "founder:outside_zone,rename" and a["actor"] == "cli:system"
    assert "needs a Founder review" in texts(w, THREAD)[0] and "outside_zone,rename" in texts(w, THREAD)[0]
    ((chan, emb),) = w.sinks.embeds
    assert chan == HQ and emb.title.startswith("Self-change needs review")
    f = {x.name: x.value for x in emb.fields}
    assert f["Task"] == CODE and f["Taint"] == "tainted" and "`core/x.py`" in f["Changed paths"] and "weird\\*.py" in f["Changed paths"]
    await tick(w)
    assert len(w.sinks.embeds) == 1 and len(await audits(w, "decide", "tier")) == 1


async def test_verdict_auto_with_approval_s1_hq_tool_line(w):
    await mkrow(w)
    w.gh.issue, w.gh.files, w.gh.reviews = [fcomment("auto", reasons="none")], zone(), [review()]
    row = await tick(w)
    assert row["tier"] == "auto"
    assert "low-risk (auto tier)" in texts(w, THREAD)[0]
    hq = texts(w, HQ)[0]
    assert "self_foo" in hq and "Lists open tasks" in hq and "@everyone" not in hq and "```" not in hq
    assert w.gh.calls[-1][0] != "PATCH"
    cm = [c for c in w.gh.calls if "contents/tools/self/foo/manifest.toml" in c[1]]
    assert cm and cm[0][1].endswith("ref=" + PUSHED)


@pytest.mark.parametrize("c", [fcomment(head="d" * 40), fcomment("pending", reasons="auto_merge_off"), fcomment(body="<!-- self-classify v1 -->\nverdict=AUTO head=%s reasons=none" % PUSHED),
                               fcomment(typ="User"), fcomment(login="github-actions[bot]"), fcomment(body="x\nverdict=founder head=%s reasons=none" % PUSHED)])
async def test_untrusted_stale_or_pending_ignored(w, c):
    await mkrow(w)
    w.gh.issue = [c]
    row = await tick(w)
    assert row["tier"] is None and texts(w) == []


@pytest.mark.parametrize("uid", [BOT_ID + 1, str(BOT_ID), True, None])
async def test_bot_id_int_compare(w, uid):  # G1R2-09
    await mkrow(w)
    w.gh.issue = [fcomment("founder", uid=uid)]
    assert (await tick(w))["tier"] is None


async def test_bot_id_unset_fails_closed(w):
    await mkrow(w)
    w.ctx.config.self_app_bot_id = None
    w.gh.issue = [fcomment("founder")]
    assert (await tick(w))["tier"] is None
    w.ctx.config.self_app_bot_id, w.ctx.config.self_app_slug = BOT_ID, None  # slug unset too
    assert (await tick(w))["tier"] is None


async def test_bot_id_matches_when_int_equal(w):
    await mkrow(w)
    w.gh.issue = [fcomment("founder", uid=BOT_ID)]
    assert (await tick(w))["tier"] == "founder"


@pytest.mark.parametrize("revs", [[], [review(sha="d" * 40)], [review(state="DISMISSED")], [review(uid=1)], [review(login="x[bot]")]])
async def test_auto_comment_needs_approval(w, revs):  # G1T088-17e
    await mkrow(w)
    w.gh.issue, w.gh.reviews = [fcomment("auto", reasons="none")], revs
    row = await tick(w)
    assert row["tier"] == "founder" and "needs a Founder review" in texts(w, THREAD)[0] and len(w.sinks.embeds) == 1


# ---- (5)(6) escalations
async def test_s10_after_30_min_once(w):
    await mkrow(w)
    assert texts(w) == []
    w.svc.clock = lambda: T0 + dt.timedelta(minutes=31)
    await tick(w)
    await tick(w)
    assert len(texts(w, THREAD)) == 1 and "no tier verdict" in texts(w, THREAD)[0] and len(texts(w, HQ)) == 1
    (a,) = await audits(w, "escalate", "classifier")
    assert a["new_value"] == PUSHED


async def test_s11_after_2h_once(w):
    await mkrow(w, tier="auto")
    await tick(w)
    assert texts(w) == []
    w.svc.clock = lambda: T0 + dt.timedelta(hours=2, minutes=1)
    await tick(w)
    await tick(w)
    assert len(texts(w)) == 1 and "not merged after 2 hours" in texts(w)[0]
    (a,) = await audits(w, "escalate", "stuck")
    assert a["new_value"] == PUSHED


# ---- (7) stop switch
async def test_switch_off_strips_marker(w):  # G1T088-05c
    await mkrow(w)
    w.gh.body = "intro\nline <!-- EMPLOYEE-self v1 code=x -->\nlast employee-self\nend"
    await w.db.execute("UPDATE settings SET value='off' WHERE key='code.self_enabled'")
    await tick(w)
    await tick(w)
    (p,) = w.gh.posted("PATCH")
    assert p[2] == "Bearer " + C and p[3] == {"body": "intro\nend"}


async def test_switch_on_leaves_body(w):
    await mkrow(w)
    await tick(w)
    assert w.gh.posted("PATCH") == []


# ---- (8)(9) author, sweep
async def test_foreign_author_skipped(w):
    await mkrow(w)
    w.gh.author, w.gh.state = "mallory", "closed"
    row = await tick(w)
    assert (row["status"], row["error"]) == ("open", "self_pr_foreign") and texts(w) == []
    assert [c[0] for c in w.gh.calls] == ["GET"]


async def test_self_row_never_swept(w):
    await mkrow(w, activity_at="2020-01-01T00:00:00.000Z")
    await w.svc.sweep()
    assert (await w.row(CODE))["status"] == "open" and w.gh.calls == []


# ---- (10) auth
async def test_auth_twice_posts_s15_once(w):
    await mkrow(w)
    w.gh.status[("GET", "UP/pulls/7")] = 401
    await tick(w)
    assert texts(w) == []
    await tick(w)
    await tick(w)
    assert len(texts(w)) == 1 and "refused the self-change token (self_pr_auth)" in texts(w)[0] and texts(w)[0].count(CODE) == 1
    assert A not in texts(w)[0] and C not in texts(w)[0]


async def test_watch_error_retried(w):
    await mkrow(w)
    w.gh.status[("GET", "UP/pulls/7")] = 503
    assert (await tick(w))["status"] == "open"
    w.gh.status.clear()
    w.gh.state = "closed"
    assert (await tick(w))["status"] == "closed"


# ---- (11) fast merge, spec 3.5a
def merged(w, files):
    w.gh.merged, w.gh.merge_sha, w.gh.state, w.gh.files = True, MERGE, "closed", files


async def test_fast_merge_notice_once(w):
    await mkrow(w)
    merged(w, zone("foo") + zone("bar") + [pfile("tools/self/foo/extra.py")])  # extra.py is outside the zone regex, never a name
    w.gh.reviews = [review()]
    row = await tick(w)
    assert (row["status"], row["tier"]) == ("closed", "auto")
    hq = texts(w, HQ)
    assert len(hq) == 1 and "self_foo" in hq[0] and "self_bar" in hq[0]
    (a,) = await audits(w, "decide", "tier")
    assert a["new_value"] == "fastmerge:" + MERGE
    await w.db.execute("UPDATE code_tasks SET status='open', merge_sha=NULL, merged_at=NULL, deploy=NULL, tier=NULL WHERE code=?1", CODE)  # crash before commit
    await tick(w)
    assert len(texts(w, HQ)) == 1 and len(await audits(w, "decide", "tier")) == 1  # audit present: no second post


async def test_fast_merge_crash_before_audit_reposts(w, monkeypatch):
    await mkrow(w)
    merged(w, zone("foo"))
    real = w.svc._audit

    async def boom(*a, **k):
        if a[1] == "decide":
            raise RuntimeError("crash")
        return await real(*a, **k)
    monkeypatch.setattr(w.svc, "_audit", boom)
    assert (await tick(w))["status"] == "open" and len(texts(w, HQ)) == 1
    monkeypatch.setattr(w.svc, "_audit", real)
    assert (await tick(w))["status"] == "closed" and len(texts(w, HQ)) == 2  # at-least-once, never zero


async def test_fast_merge_manifest_unreadable_posts_placeholder(w):
    await mkrow(w)
    merged(w, zone("foo"))
    for bad in (None, b"name = ", b'name = "other"\ndescription = "x"\n', b'name = "foo"\ndescription = ""\n', b"x" * 70000):
        w.gh.manifest = bad
        w.sinks.msgs.clear()
        await w.db.execute("DELETE FROM audit_log WHERE action='decide'")
        await w.db.execute("UPDATE code_tasks SET status='open', merge_sha=NULL, merged_at=NULL, deploy=NULL, tier=NULL WHERE code=?1", CODE)
        await tick(w)
        (hq,) = texts(w, HQ)
        assert "self_foo" in hq and "(manifest unreadable)" in hq and "(อ่าน manifest ไม่ได้)" in hq


async def test_fast_merge_without_app_approval_tier_null(w):
    await mkrow(w)
    merged(w, zone("foo"))
    w.gh.reviews = [review(sha="d" * 40), review(state="DISMISSED"), review(uid=1)]
    row = await tick(w)
    assert row["tier"] is None and row["status"] == "closed"
    (hq,) = texts(w, HQ)
    assert "merged without classifier verdict" in hq and "auto tier" not in hq and "self_foo" in hq


async def test_fast_merge_whole_delete_no_notice(w):
    await mkrow(w)
    merged(w, zone("foo", "removed"))
    row = await tick(w)
    assert row["status"] == "closed" and texts(w, HQ) == [] and await audits(w, "decide", "tier") == []


async def test_fast_merge_skipped_when_tier_set_or_no_zone(w):
    await mkrow(w, tier="auto")
    merged(w, zone("foo"))
    await tick(w)
    assert texts(w, HQ) == []
    await w.db.execute("UPDATE code_tasks SET status='open', merge_sha=NULL, merged_at=NULL, deploy=NULL, tier=NULL WHERE code=?1", CODE)
    merged(w, [pfile("README.md")])
    await tick(w)
    assert texts(w, HQ) == []


# ---- selfpr pieces
def test_comments_trusted_filter_and_cap():
    items = [{"body": "a" * 5000, "author_association": "OWNER", "created_at": "1"}, {"body": "x", "author_association": "NONE", "created_at": "2"},
             {"body": "<!-- self-classify v1 -->", "author_association": "OWNER"}, {"body": "b" * 4000, "author_association": "MEMBER", "created_at": "3"}] * 6
    out = SP.trusted_comments(items)
    assert all(c["author_association"] in SP.TRUSTED for c in out) and sum(len(c["body"]) for c in out) <= SP.REVIEW_CAP
    assert all(len(c["body"]) <= 4000 for c in out) and out[0]["created_at"] == "3"


def test_verdict_regex_and_head_read(tmp_path):
    good = fcomment("auto", reasons="a_b,c")
    assert SP.verdict_of(good, SLUG, BOT_ID) == ("auto", PUSHED, "a_b,c")
    assert SP.verdict_of(fcomment(body=good["body"] + " "), SLUG, BOT_ID) is None  # fullmatch, not match
    assert SP.verdict_of(fcomment(reasons="A"), SLUG, BOT_ID) is None
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("d" * 40 + "\n")
    assert SP.head_sha(tmp_path) == "d" * 40
    (tmp_path / ".git" / "HEAD").unlink()
    (tmp_path / ".git" / "HEAD").symlink_to(tmp_path / "x")
    (tmp_path / "x").write_text("d" * 40)
    assert SP.head_sha(tmp_path) is None


def test_config_bot_id(tmp_path):
    from tests.test_config import load
    from core import config as C_
    assert load(tmp_path, SELF_APP_BOT_ID="4242").self_app_bot_id == 4242 and load(tmp_path).self_app_bot_id is None
    for bad in ("abc", "0", "-5"):
        with pytest.raises(C_.ConfigError):
            load(tmp_path, SELF_APP_BOT_ID=bad)


async def test_request_needs_bot_id(w):
    from tests.code.test_self_request import ask
    w.ctx.config.self_app_bot_id = None
    assert (await ask(w)).error == "code_refused:not_configured"


# ---- T88-12: deploy check, reopen check, status file, token expiry
def ci_run(conclusion="failure", sha=MERGE):
    return {"head_sha": sha, "path": ".github/workflows/ci.yml", "event": "push", "head_branch": "master", "status": "completed",
            "conclusion": conclusion, "repository": {"full_name": "Lab-Work-Space/Assistant"}}


def status_file(tmp_path, sha=MERGE, reason="pip", **o):
    d = {"sha": sha, "outcome": "failed", "reason": reason, "ts": "2026-12-20T10:00:00Z", **o}
    p = tmp_path / "deploy-status.json"
    p.write_text(json.dumps(d))
    p.chmod(0o644)
    return p


async def waiting(w, **o):
    w.gh.merged, w.gh.merge_sha, w.gh.state = True, MERGE, "closed"
    return await mkrow(w, status="closed", merge_sha=MERGE, deploy="waiting", merged_at="2026-12-20T10:00:00.000Z", error=None, **o)


def later(w, **kw):
    w.svc.clock = lambda: T0 + dt.timedelta(**kw)


async def test_deploy_ahead_marks_deployed_s6(w):
    await waiting(w)
    w.gh.compare_status = "ahead"
    r = await tick(w)
    assert r["deploy"] == "deployed" and len(texts(w, THREAD)) == 1 and "deployed and live (bbbbbbb)" in texts(w, THREAD)[0] and texts(w, HQ) == []
    assert [a["new_value"] for a in await audits(w, "activate", "deploy")] == ["deployed"]
    assert any("/compare/%s...%s" % (MERGE, "c" * 40) in c[1] for c in w.gh.calls)
    await tick(w)
    assert len(texts(w)) == 1


async def test_deploy_identical_marks_deployed(w):
    await waiting(w)
    w.gh.compare_status = "identical"
    assert (await tick(w))["deploy"] == "deployed"


async def test_deploy_pending_nothing_until_check_due(w):
    await waiting(w)
    r = await tick(w)  # behind, CI none, under 2 h
    assert r["deploy"] == "waiting" and texts(w) == []
    n = len(w.gh.calls)
    w.gh.compare_status = "ahead"
    later(w, minutes=15)  # under 10 min after the last check: no calls
    assert (await tick(w))["deploy"] == "waiting" and len(w.gh.calls) == n
    later(w, minutes=21)
    assert (await tick(w))["deploy"] == "deployed"


async def test_deploy_ci_failed_s7(w):
    await waiting(w)
    w.gh.runs = [ci_run()]
    r = await tick(w)
    assert r["deploy"] == "ci_failed" and "CI failed on master for bbbbbbb" in texts(w, THREAD)[0] and len(texts(w, HQ)) == 1
    assert [a["new_value"] for a in await audits(w, "activate", "deploy")] == ["ci_failed"]
    assert any("head_sha=%s" % MERGE in c[1] and "event=push" in c[1] and "branch=master" in c[1] for c in w.gh.calls)


async def test_deploy_not_live_after_2h_s8_unknown_reason(w, monkeypatch, tmp_path):
    monkeypatch.setattr(w.svc, "status_path", str(tmp_path / "absent"), raising=False)
    await waiting(w)
    later(w, hours=2, minutes=1)
    r = await tick(w)
    assert r["deploy"] == "not_live" and "is not live 2 hours after merge" in texts(w, THREAD)[0] and "Reason: unknown." in texts(w, THREAD)[0]
    assert len(texts(w, HQ)) == 1
    assert [a["new_value"] for a in await audits(w, "activate", "deploy")] == ["not_live"]
    await tick(w)
    assert len(texts(w)) == 2


async def test_deploy_not_live_shows_status_reason(w, monkeypatch, tmp_path):
    monkeypatch.setattr(w.svc, "status_path", str(status_file(tmp_path)), raising=False)
    monkeypatch.setattr(w.svc, "status_owner", __import__("os").getuid(), raising=False)
    await waiting(w)
    later(w, hours=2, minutes=1)
    await tick(w)
    assert "Reason: pip." in texts(w, THREAD)[0]


async def test_deploy_check_errors_still_reach_not_live(w):
    await waiting(w)
    w.gh.status[("GET", "UP/compare/%s...%s" % (MERGE, "c" * 40))] = 404
    assert (await tick(w))["deploy"] == "waiting"
    later(w, hours=2, minutes=1)
    assert (await tick(w))["deploy"] == "not_live"


async def test_deploy_foreign_pr_skipped(w):
    await waiting(w)
    w.gh.author, w.gh.compare_status = "mallory", "ahead"
    assert (await tick(w))["deploy"] == "waiting" and texts(w) == []


async def test_deploy_ignores_manual_rows(w):
    await waiting(w)
    await w.db.execute("UPDATE code_tasks SET deploy='manual_required'")
    await tick(w)
    assert w.gh.calls == []


@pytest.mark.parametrize("status", ["closed", "cancelled"])
async def test_reopen_alert(w, status):
    w.gh.merged, w.gh.state = True, "closed"
    await mkrow(w, status=status)
    await tick(w)
    await tick(w)
    assert len(texts(w, HQ)) == 1 and "shows merged" in texts(w, HQ)[0] and texts(w, THREAD) == []
    (a,) = await audits(w, "escalate", "merge")
    assert a["new_value"] == PUSHED


async def test_reopen_alert_not_merged_or_recorded_merge(w):
    w.gh.state = "closed"
    await mkrow(w, status="closed")
    await tick(w)
    assert texts(w) == []
    await w.db.execute("UPDATE code_tasks SET merge_sha=?1, merged_at='2026-12-20T10:00:00.000Z', deploy='deployed'", MERGE)
    w.gh.merged = True
    await tick(w)
    assert texts(w) == []


async def test_status_file_reader(tmp_path):
    import os
    me = os.getuid()
    rd = lambda p, **k: SP.deploy_reason(MERGE, str(p), owner=me, **k)  # noqa: E731
    assert rd(status_file(tmp_path)) == "pip"
    assert rd(tmp_path / "absent") == "unknown"
    assert SP.deploy_reason(MERGE, str(status_file(tmp_path)), owner=me + 1) == "unknown"  # not root-owned
    assert SP.deploy_reason("d" * 40, str(status_file(tmp_path))) == "unknown"  # sha mismatch
    for bad in ({"reason": "Pip!"}, {"outcome": "ok"}, {"ts": "yesterday"}, {"sha": "B" * 40}, {"reason": "pip\n"}):
        assert rd(status_file(tmp_path, **bad)) == "unknown"
    p = status_file(tmp_path)
    p.chmod(0o666)
    assert rd(p) == "unknown"  # mode refused
    p.chmod(0o644)
    p.write_text(json.dumps({"sha": MERGE, "outcome": "failed", "reason": "pip", "ts": "2026-12-20T10:00:00Z", "x": "y"}))
    assert rd(p) == "unknown"  # extra field
    p.write_text(json.dumps({"sha": MERGE, "outcome": "failed", "reason": "pip", "ts": "2026-12-20T10:00:00Z", "pad": "x" * 5000}))
    assert rd(p) == "unknown"  # 4 KiB cap
    p.write_text("not json")
    assert rd(p) == "unknown"
    link = tmp_path / "link.json"
    link.symlink_to(status_file(tmp_path))
    assert rd(link) == "unknown"  # O_NOFOLLOW
    assert rd(tmp_path) == "unknown"  # not a regular file


def test_status_contract_matches_deployer():
    import importlib.util
    spec = importlib.util.spec_from_file_location("_ad", Path(__file__).resolve().parents[2] / "deploy" / "autodeploy.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert SP.STATUS_PATH == m.STATUS_PATH and SP.STATUS_RE == m.STATUS_RE and "deploy.jsonl" not in SP.STATUS_PATH


async def test_token_expiry_s14_once_per_day(w):
    await mkrow(w, tier="founder")
    soon = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=5, hours=1)).strftime("%Y-%m-%d %H:%M:%S UTC")
    w.gh.hdr = {SP.EXPIRY_HEADER: soon}
    await tick(w)
    await tick(w)
    hq = texts(w, HQ)
    assert len(hq) == 1 and "SELF_PR_TOKEN expires in 5 days" in hq[0] and C not in hq[0]
    (a,) = await audits(w, "escalate", "token")
    assert a["new_value"] == "SELF_PR_TOKEN:2026-12-20"
    later(w, days=1, minutes=10)
    await tick(w)
    assert len(texts(w, HQ)) == 2


async def test_token_far_expiry_silent(w):
    await mkrow(w)
    w.gh.hdr = {SP.EXPIRY_HEADER: (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=60)).strftime("%Y-%m-%d %H:%M:%S UTC")}
    await tick(w)
    assert texts(w) == []


# ---- Gate 2 fixes (TASK-088)
async def test_review_text_via_token_c_without_gateway_g2t088_03(w):
    row = await mkrow(w)
    w.svc.ctx.mcp = None
    w.gh.issue = [{"body": "please fix X", "author_association": "OWNER", "created_at": "2026-12-20T10:00:00Z"},
                  {"body": "spam", "author_association": "NONE", "created_at": "2026-12-20T11:00:00Z"}, fcomment()]
    assert await w.svc._review(row) == "please fix X"
    assert {c[2] for c in w.gh.calls} == {"Bearer " + C}


async def test_fast_merge_notice_retried_when_hq_send_fails_g2t088_07(w, monkeypatch):
    await mkrow(w)
    merged(w, zone("foo"))
    ok = []
    real = w.svc._post

    async def post(row, text, cid=None):
        return False if not ok else await real(row, text, cid)
    monkeypatch.setattr(w.svc, "_post", post)
    r = await tick(w)
    assert r["status"] == "open" and await audits(w, "decide", "tier") == []  # row stays open, no dedupe row for an unsent notice
    ok.append(1)
    r = await tick(w)  # no manual reset: the next tick retries
    assert r["status"] == "closed" and len(texts(w, HQ)) == 1 and len(await audits(w, "decide", "tier")) == 1


async def test_fast_merge_notice_gives_up_after_bounded_retries_g2t088_07(w, monkeypatch):
    from core.code import service
    await mkrow(w)
    merged(w, zone("foo"))
    monkeypatch.setattr(service, "HQ_RETRY_MAX", 3)
    real = w.svc._post

    async def post(row, text, cid=None):
        return False if cid is not None else await real(row, text, cid)  # HQ never works
    monkeypatch.setattr(w.svc, "_post", post)
    for _ in range(2):
        assert (await tick(w))["status"] == "open"
    r = await tick(w)  # 3rd failed tick: ERROR logged, dedupe row written, row closed
    assert r["status"] == "closed" and len(await audits(w, "decide", "tier")) == 1


async def test_post_to_missing_hq_channel_is_a_failure_g2t088_07(w):
    row = await mkrow(w)
    w.ctx.bot = type("B", (), {"get_channel": staticmethod(lambda cid: None)})()
    assert await w.svc._post(row, "x", 123) is False and await w.svc._post(row, "x") is True


async def test_post_returns_false_on_send_error_g2t088_07(w):
    row = await mkrow(w)
    w.sinks.for_channel = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down"))
    assert await w.svc._post(row, "x") is False


async def test_cancelled_row_marker_stripped_when_close_failed_g2t088_09(w):
    await mkrow(w, status="cancelled")
    assert "employee-self" in w.gh.body
    await tick(w)  # switch on, PR still open: a cancelled row must not stay mergeable as auto
    assert "employee-self" not in w.gh.body
