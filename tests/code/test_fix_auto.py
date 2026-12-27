"""TASK-099 T99-23 (spec 9.2 to 9.4, 10.4, 13): the host side of the fix-auto tier: the switch `fixes.auto_merge`, the v2 markers, the strip
on stop or switch off, and what Discord says about an automatic pull request. Real SQLite, git, checks and CodeService; fake model, worker,
jobs and GitHub. The markers are matched against the classifier's own patterns."""
import asyncio
import errno
import importlib.util
import json
import re
import socket
import ssl
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.error import URLError

import aiohttp
import anyio
import discord
import httpx
import pytest
from mcp.shared.exceptions import McpError
from mcp.types import ErrorData

from core.code import selfpr as SP
from core.code.service import FixStart
from core.discord import commands as K
from core.functions.logs.logsystem import Frame, Log
from core.growth import fixes as FX
from core.interfaces import ProviderError
from core.mcp.host import HostError, LineTooLong
from core.settings.service import KEYS
from tests.code.test_code_service import e, remote, sh  # noqa: F401  (fixtures)
from tests.code.test_fix_review import OK, ROOT, TEK, proven, propose, pushed, reviews, steps
from tests.code.test_fix_task import CODE, FIXED, env as fix, writes  # noqa: F401  (fixture)
from tests.code.test_self_request import s  # noqa: F401  (fixtures)
from tests.discord.test_gap_commands import _t, ok, said, setup, w  # noqa: F401  (w is a fixture)
from tests.growth.test_fix_after_merge import (Gh, assert_reverted, bad, deployed, feed, gh, git, merge, pings, reverts, watch,
                                               went_live)

_spec = importlib.util.spec_from_file_location("_sc", ROOT / ".github" / "scripts" / "self_classify.py")
sc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sc)

AUTO, ON = "fixes.auto_merge", "fixes.enabled"


class Bodies(Gh):
    """GitHub that keeps the body of each pull request, so a strip is seen."""

    def __init__(self, env):
        super().__init__(env)
        self.bodies, self.armed, self.refuse_patch, self.on_create = {}, {}, False, None

    def __call__(self, method, url, headers, data, timeout):
        payload = json.loads(data) if data else {}
        num = re.search(r"/pulls/(\d+)$", url)
        if method == "PATCH" and num and "body" in payload:
            if self.refuse_patch:
                return 500, {}, b""
            self.bodies[int(num[1])] = payload["body"]
        if method == "POST" and url.endswith("/pulls"):
            self.bodies[len(self.prs) + 7] = payload["body"]
            if self.on_create:
                self.on_create()
        return super().__call__(method, url, headers, data, timeout)

    def _pr(self, branch, n, state="open"):
        return {**super()._pr(branch, n, state), "body": self.bodies.get(n, ""),
                "auto_merge": {"enabled_by": {"login": self.armed[n]}} if n in self.armed else None}


async def on(env):
    env.clock.t = datetime.now(timezone.utc)  # `activity_at` is the database's own time
    await env.set(ON, "on")
    await env.set(AUTO, "on")
    gh(env)
    h = env.svc.sp_opener = Bodies(env)
    return h


async def opened(env, auto=True):
    h = await on(env)
    if not auto:
        await env.set(AUTO, "off")
    await proven(env, OK, OK)
    await steps(env, 4)
    assert (await env.group())["status"] == "pr"
    return h


async def founder_flag(env):
    return (await env.db.fetchrow("SELECT founder FROM fix_tasks WHERE code=?1", CODE))["founder"]


def last(body):
    return body.rstrip().split("\n")[-1]


async def keys(env, like="1:%"):
    return [(p["key"], p["ping"]) for p in await env.posts(like)]


async def slot_held(env):
    return bool(await env.db.fetchval(FX.SLOT_HELD, 99, "9999"))


# ---- the switch
async def test_auto_merge_seeds_off_and_only_a_founder_turns_it_on(w):  # noqa: F811
    await setup(w)
    st = w.app.ctx.settings
    assert AUTO in KEYS and AUTO in K.OWNER_ON and await st.get(AUTO) == "off"
    w.pol.is_founder = lambda a: _t(False)
    i = ok(w)
    await K.setting_set(w.app, i, AUTO, " ON ")
    assert await st.get(AUTO) == "off" and w.log.rows[-1][1]["reason"] == "not_owner"
    w.pol.is_founder = lambda a: _t(True)
    await K.setting_set(w.app, ok(w), AUTO, "on")
    assert await st.get(AUTO) == "on"


# ---- the marker
async def test_switch_off_writes_the_v1_marker_and_a_founder_merges(fix):  # noqa: F811
    h = await opened(fix, auto=False)
    row, body = await fix.row(), h.bodies[7]
    assert "v2" not in body and last(body) == SP.marker(CODE, row["runs"], False, row["head_sha"])
    assert await founder_flag(fix) == 1 and [p for _, p in await keys(fix, "1:founder:%")] == [0]
    assert fix.payload()["fix"]["auto_open"] is False


async def test_v2_marker_after_both_accepts_is_what_the_classifier_reads(fix):  # noqa: F811
    h = await on(fix)
    await proven(fix, OK, OK)
    await fix.step()  # one accept
    assert h.bodies == {} and pushed(fix) == []
    await steps(fix, 3)
    row, (t,), body = await fix.row(), await fix.tasks(), h.bodies[7]
    m = sc.MARKER2_FIX.fullmatch(last(body))
    assert m and m.groups() == (CODE, str(row["runs"]), "clean", row["head_sha"], t["test_path"])
    assert body.count("employee-self") == 1 and row["branch"].startswith("ai/" + CODE.lower() + "-")
    assert fix.payload()["fix"]["auto_open"] is True
    assert t["founder"] == 0 and [k for k, _ in await keys(fix) if ":founder" in k or ":guarded" in k] == []
    assert await slot_held(fix)  # an automatic PR keeps the one slot until it is merged


async def test_tainted_run_keeps_the_v1_marker(fix):  # noqa: F811
    h = await on(fix)
    await proven(fix, OK, OK)
    await fix.db.execute("UPDATE code_tasks SET tainted=1")
    await steps(fix, 4)
    assert "v2" not in h.bodies[7] and "taint=tainted" in last(h.bodies[7]) and await founder_flag(fix) == 1


# ---- stop and switch off reach an open pull request (spec 9.3)
async def assert_stripped(env, h, n=7):
    assert "employee-self" not in h.bodies[n] and await founder_flag(env) == 1


async def test_stop_strips_the_open_pr(fix):  # noqa: F811
    h = await opened(fix)
    await fix.fx.stop("founder", None, "discord:1")
    await assert_stripped(fix, h)
    await fix.step()
    assert [p for _, p in await keys(fix, "1:founder:%")] == [0] and not await slot_held(fix)


async def test_switch_off_strips_on_the_next_watcher_tick_and_the_marker_never_returns(fix):  # noqa: F811
    h = await opened(fix)
    for key in (AUTO, ON):
        await fix.set(key, "off")
        await watch(fix)
        await assert_stripped(fix, h)
        await fix.set(key, "on")
    assert (await fix.group())["status"] == "pr"
    assert (await fix.svc.start_fix(TEK, {"task": CODE, "goal": "Fix FG-1 attempt 1\nCI is red"}, FixStart(1, True))).ok
    await fix.s.settle()
    fix.engine.script = [OK, OK]
    res = await fix.job(writes({"core/tasks/ports.py": FIXED + "# two\n"}))
    assert res["status"] == "committed", res
    await steps(fix, 4)
    assert len(reviews(fix)) == 4 and "employee-self v1 " in h.bodies[7] and "v2" not in h.bodies[7]


async def test_failed_strip_is_tried_again(fix):  # noqa: F811
    h = await opened(fix)
    h.refuse_patch = True
    await fix.fx.stop("founder", None, "discord:1")  # a GitHub fault never stops the stop
    assert "employee-self v2" in h.bodies[7] and await founder_flag(fix) == 1
    h.refuse_patch = False
    await watch(fix)
    await assert_stripped(fix, h)


async def test_switch_off_reaches_a_rework_that_is_running(fix):  # noqa: F811
    h = await opened(fix)
    assert (await fix.svc.start_fix(TEK, {"task": CODE, "goal": "Fix FG-1 attempt 1\nCI is red"}, FixStart(1, True))).ok
    await fix.s.settle()
    assert (await fix.row())["status"] in ("cloning", "running")
    await fix.set(AUTO, "off")
    await watch(fix)
    await assert_stripped(fix, h)


async def test_stop_during_ship_strips(fix):  # noqa: F811  (G1T099-15)
    h = await on(fix)
    await proven(fix, OK, OK)
    loop = asyncio.get_running_loop()
    # the opener runs in a thread: the whole stop happens while the PR is being created, when no row has its number yet
    h.on_create = lambda: asyncio.run_coroutine_threadsafe(fix.fx.stop("founder", None, "discord:1"), loop).result(30)
    await steps(fix, 4)
    assert (await fix.row())["status"] == "open"
    await assert_stripped(fix, h)


# ---- what Discord says about an automatic pull request (spec 9.4)
async def age(env, seconds, tier=None):
    await env.db.execute("UPDATE code_tasks SET tier=?1, activity_at=?2", tier, FX._iso(env.clock.t - timedelta(seconds=seconds)))
    await env.step()


async def test_auto_verdict_is_posted_once_and_given_up_after_two_hours(fix):  # noqa: F811
    await opened(fix)
    await age(fix, 1700)
    assert [k for k, _ in await keys(fix) if ":auto" in k or ":founder" in k] == []
    await age(fix, 3000, "auto")
    await age(fix, 3000, "auto")
    assert [p["text"] for p in await fix.posts("1:auto:%")] == ["PR #7 จะ merge เองเมื่อ CI ผ่าน"] and await founder_flag(fix) == 0
    await age(fix, 7300, "auto")
    assert await keys(fix, "1:founder:%") == [("1:founder:1", 0)] and await founder_flag(fix) == 1 and not await slot_held(fix)


async def test_no_verdict_after_thirty_minutes_waits_for_a_founder(fix):  # noqa: F811
    await opened(fix)
    await age(fix, 1900)
    await age(fix, 1900)
    assert await keys(fix, "1:founder:%") == [("1:founder:1", 0)] and await founder_flag(fix) == 1
    assert await keys(fix, "1:guarded_pr:%") == []


async def test_founder_verdict_is_posted(fix):  # noqa: F811
    await opened(fix)
    await age(fix, 10, "founder")
    assert await keys(fix, "1:founder:%") == [("1:founder:1", 0)] and await founder_flag(fix) == 1


async def test_messages_py_alone_pings_nobody(fix, tmp_path):  # noqa: F811  (spec 7.1 rule 5: it is in OPEN, so not founder tier)
    gh(fix)
    fix.engine.script = []
    await propose(fix, tmp_path, "core/agents/messages.py")
    assert await keys(fix, "1:guarded_pr:%") == [] and await keys(fix, "1:founder:%") == [("1:founder:1", 0)]


# ---- a marker stands only on a fix that no Founder has (G2T099B-04)
@pytest.mark.parametrize("seconds,tier", [(7300, "auto"), (1900, None)])
async def test_a_given_up_pr_loses_its_marker(fix, seconds, tier):  # noqa: F811
    h = await opened(fix)
    await age(fix, seconds, tier)
    assert await founder_flag(fix) == 1 and "employee-self v2" in h.bodies[7]
    await watch(fix)
    await assert_stripped(fix, h)


async def test_a_marker_put_back_or_on_an_ordinary_task_is_stripped(fix):  # noqa: F811
    h = await opened(fix)
    body = h.bodies[7]
    await fix.db.execute("UPDATE fix_tasks SET founder=1 WHERE code=?1", CODE)
    await watch(fix)
    assert "employee-self" not in h.bodies[7]
    await fix.db.execute("DELETE FROM fix_tasks")
    h.bodies[7] = body
    await watch(fix)
    assert "employee-self" not in h.bodies[7]


# ---- a stop does not depend on a second workflow run (G2T099B-05)
def closes(h):
    return [c for c in h.calls if c[0] == "PATCH" and c[2] == {"state": "closed"}]


async def test_a_stripped_pr_that_stays_armed_is_closed_one_tick_later(fix):  # noqa: F811
    h = await opened(fix)
    h.armed[7] = fix.svc._app()[0] + "[bot]"
    await watch(fix)  # the marker stands: an armed merge is what was asked for
    await fix.fx.stop("founder", None, "discord:1")
    await assert_stripped(fix, h)
    assert closes(h) == []
    await watch(fix)
    assert len(closes(h)) == 1


@pytest.mark.parametrize("who", [None, "a-founder", "other-app[bot]"])
async def test_a_stripped_pr_that_the_app_did_not_arm_stays_open(fix, who):  # noqa: F811
    h = await opened(fix)
    if who:
        h.armed[7] = who
    await fix.fx.stop("founder", None, "discord:1")
    await watch(fix)
    await watch(fix)
    assert closes(h) == []


# ---- the revert (spec 10.4, 13)
async def test_revert_with_the_switch_on_has_the_revert_marker_and_a_stop_keeps_it(fix):  # noqa: F811
    h = await on(fix)
    await proven(fix, OK, OK)
    await steps(fix, 4)
    msha = await merge(fix, h)
    await deployed(fix, h, msha)
    await feed(fix, "add.failed")  # recurrence: stops and reverts
    await bad(fix)
    (t,) = await reverts(fix)
    row, body = await fix.row(t["code"]), h.bodies[8]
    m = sc.MARKER2_REVERT.fullmatch(last(body))
    assert m and m.groups() == (t["code"], row["head_sha"], msha)
    assert row["branch"].startswith("ai/" + t["code"].lower() + "-") and body.count("employee-self") == 1
    assert "It waits for a Founder." not in body
    await watch(fix)
    assert "employee-self v2" in h.bodies[8]  # stopped by now: a revert still merges by itself
    assert await fix.posts("1:revert_founder:%") == [] and len(await fix.posts("1:revert:%")) == 1
    await fix.db.execute("UPDATE code_tasks SET tier='auto', activity_at=?2 WHERE code=?1", t["code"], FX._iso(fix.clock.t))
    await fix.step()
    assert [p["text"] for p in await fix.posts("1:auto:2")] == ["PR #8 จะ merge เองเมื่อ CI ผ่าน"]
    await fix.set(AUTO, "off")
    await watch(fix)
    await fix.step()
    assert "employee-self" not in h.bodies[8] and len(await fix.posts("1:revert_founder:%")) == 1


# ---- a new error with no frame of ours: stop and ping, no revert (owner, 2026-12-27, G2T099-08)
ONLY = ("หยุดการแก้อัตโนมัติแล้ว เหตุผล: มีข้อผิดพลาดใหม่ภายใน 30 นาทีหลังอัปเดต (FG-1) ข้อผิดพลาดใหม่ไม่ได้ชี้ไปที่โค้ดของระบบ "
        "จึงไม่ได้ย้อนโค้ด การแก้นี้ยังใช้งานอยู่ เปิดใหม่ได้ด้วย /fix resume")
OURS = (Frame("core/tasks/ports.py", "add", 2),)


async def refused(env, **kw):
    """The measured case: a provider refuses one request of a user."""
    await feed(env, "agent.run_failed", system="agents", error="bad_request", agent="praw", **kw)


async def test_new_error_without_our_frame_stops_and_pings_and_reverts_nothing(fix):  # noqa: F811
    h, msha = await went_live(fix)
    await refused(fix)
    await bad(fix)
    st = await fix.db.fetchrow("SELECT * FROM fix_state")
    assert (st["stopped"], st["reason"], st["group_id"]) == (1, "new_error", 1)
    assert (await fix.group())["status"] == "live" and await reverts(fix) == [] and len(h.opened()) == 1
    assert [(p["key"], p["place"], p["ping"], p["text"]) for p in await fix.posts("1:stopped%")] == [("1:stopped.new:1", "hq", 1, ONLY)]


async def test_new_error_with_our_frame_after_one_without_still_reverts_and_pings(fix):  # noqa: F811
    h, msha = await went_live(fix)
    await refused(fix)
    await feed(fix, "other.failed", frames=OURS)
    await bad(fix)
    assert (await fix.group())["park_reason"] == "regressed" and await pings(fix) == ["1:stopped.new:1", "1:stopped:1"]
    await assert_reverted(fix, h, msha)


async def test_start_up_error_without_our_frame_does_not_revert(fix):  # noqa: F811
    h = gh(fix)
    await proven(fix, OK, OK)
    await steps(fix, 4)
    msha = await merge(fix, h)
    await feed(fix, "boot.failed")
    await deployed(fix, h, msha)
    await bad(fix)
    assert (await fix.group())["status"] == "live" and await reverts(fix) == []
    assert [k for k in await pings(fix) if "stopped" in k] == ["1:stopped.new:1"]


# ---- T99-24 DEFECT-001: a fault that ends in another service or the network is not from our code, whoever's `except` logs it
def _discord(status):
    return discord.HTTPException(SimpleNamespace(status=status, reason="x"), "x")


class Wrapped(Exception):
    """As discord's ApplicationCommandInvokeError."""

    def __init__(self, original):
        super().__init__("wrapped")
        self.original = original


OUTSIDE = [ProviderError("timeout"), _discord(500), discord.ConnectionClosed(SimpleNamespace(close_code=1006), shard_id=None),
           ConnectionResetError(), TimeoutError(), socket.gaierror(), OSError(errno.ENETUNREACH, "x"), ssl.SSLError(), URLError("x"),
           httpx.ConnectError("x"), aiohttp.ClientError(), McpError(ErrorData(code=1, message="x")), HostError("service_error"),
           LineTooLong("x"), anyio.ClosedResourceError(), ExceptionGroup("g", [ConnectionError(), TimeoutError()]),
           Wrapped(_discord(503))]
OUR_OWN = [KeyError("x"), ValueError(), FileNotFoundError(), OSError(), RuntimeError(), discord.ClientException(), Wrapped(KeyError("x")),
           ExceptionGroup("g", [ConnectionError(), KeyError("x")])]


@pytest.mark.parametrize("boom,outside", [(x, True) for x in OUTSIDE] + [(x, False) for x in OUR_OWN], ids=repr)
def test_the_log_says_which_errors_are_from_outside(tmp_path, boom, outside):
    log, seen = Log(str(tmp_path / "bot.log"), stdout=False), []
    log.fix = seen.append
    try:
        raise boom
    except BaseException as e:
        log.write_log("discord", "command.failed", "ERROR", exc_type=type(e).__name__)
    log.write_log("discord", "command.failed", "ERROR", _exc=boom)  # logged after the block, as `on_cmd_error` does
    assert [s.outside for s in seen] == [outside, outside]


# ---- T99-24 DEFECT-002: one ping each time fixing stops
async def test_one_ping_per_stop_also_after_a_resume_and_a_restart(fix):  # noqa: F811
    await went_live(fix)
    await feed(fix, "first.failed")
    await bad(fix)
    fix.fx = fix.service()
    await feed(fix, "first.failed")
    await bad(fix)
    assert [p["ping"] for p in await fix.posts("1:stopped%")] == [1]
    await asyncio.sleep(0.01)  # the key holds the time of the stop, in milliseconds
    assert await fix.fx.resume("discord:1")
    await feed(fix, "second.failed")
    await bad(fix)
    posts = await fix.posts("1:stopped%")
    assert [p["ping"] for p in posts] == [1, 1] and posts[1]["key"].startswith("1:stopped.new:1:")
