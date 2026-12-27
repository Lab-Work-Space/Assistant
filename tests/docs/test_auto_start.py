"""T100-06: the two automatic starts (plan section 6, spec 11): the index job (as1) and the weekly refresh (as2)."""
import types

import pytest_asyncio

from core.docs import ext
from core.extensions import DISCORD_ONLY, EXTENSIONS, REQUIRED
from core.settings.service import SettingsService
from tests.docs._service_env import FOUNDER, GUIDE, URL, World, doc


@pytest_asyncio.fixture
async def w(tmp_path, monkeypatch):
    world = await World(tmp_path, monkeypatch).open()
    yield world
    await world.close()


BIG = doc(*[(f"S{i}", f"text number {i} " * 10) for i in range(450)])  # three add batches, many groups of four


class Killed(BaseException):
    pass


async def settle(w, seconds=31):
    await w.ticks()
    w.later(seconds=seconds)
    await w.ticks()


async def test_as1_off(w):
    sid = await w.propose()
    await w.approve(sid)
    await w.on("off")
    await w.ticks()
    assert await w.rows("parts") == 0 and w.provider.texts == [] and await w.live(sid) is None
    await w.on()
    w.web[URL] = BIG
    other = "https://docs.example.com/big.md"
    w.web[other] = BIG
    big = await w.propose(other)
    await w.approve(big)
    await w.svc._words()

    async def switch_off():
        await w.on("off")
    w.provider.hook = switch_off
    await w.svc._vectors()
    assert len(w.provider.texts) == 4 and await w.rows("vectors") == 4  # stops at the next group; the paid ones stay
    assert await w.ctx.db.fetchval("SELECT sum(spent_micro) FROM docs_versions") > 0
    w.provider.hook = None
    await w.on()
    await w.ticks()
    assert await w.rows("vectors") > 4


async def test_as1_off_between_done_and_live(w):
    """The words are written but the version is not live yet: switched off, it stays so."""
    sid = await w.propose()
    await w.approve(sid)
    real = w.svc._go_live

    async def not_yet(v):
        return None
    w.svc._go_live = not_yet
    await w.svc.tick()
    assert await w.rows("vers", "done=1") == 1
    w.svc._go_live = real
    await w.on("off")
    await w.ticks()
    assert await w.live(sid) is None
    await w.on()
    await w.ticks()
    assert await w.live(sid) is not None


async def test_as1_restart(w):
    """A restart in the middle of the words and in the middle of the vectors."""
    w.web[URL] = BIG
    sid = await w.propose()
    await w.approve(sid)
    real, batches = w.svc.index.add, []

    async def die(ver, parts):
        await real(ver, parts)
        batches.append(len(parts))
        if len(batches) == 2:
            raise Killed  # not an Exception: the process is gone, nothing is recorded
    w.svc.index.add = die
    try:
        await w.svc._words()
    except Killed:
        pass
    assert batches and await w.live(sid) is None and await w.rows("vers", "done=1") == 0
    await w.restart()
    await w.svc._words()
    assert await w.live(sid) is not None and await w.rows("parts") == 450
    await w.svc._vectors()  # one tick is bounded
    first = list(w.provider.texts)
    assert len(first) == 100 and w.svc.event.is_set()
    await w.restart()
    w.provider.texts.clear()
    await w.ticks(8)
    assert len(w.provider.texts) == 350 and not set(first) & set(w.provider.texts) and await w.rows("vectors") == 450


async def test_as1_restart_between_done_and_live(w):
    sid = await w.propose()
    await w.approve(sid)
    real = w.svc._go_live

    async def gone(v):
        raise OSError
    w.svc._go_live = gone
    await w.svc.tick()
    assert await w.rows("vers", "done=1") == 1 and await w.live(sid) is None
    w.svc._go_live = real
    await w.restart()
    w.later(hours=2)
    await w.ticks()
    assert await w.live(sid) is not None


async def test_as1_cost(w):
    w.ctx.budget.over = True
    sid = await w.add()
    assert await w.live(sid) is not None and (await w.found("apples")).hits and w.provider.texts == []
    assert await w.rows("docs_versions", "next_at IS NULL") == 1  # waits, never drops
    w.ctx.budget.over = False
    await w.ticks()
    assert len(w.provider.texts) == 4


async def test_as1_orphan(w):
    """Removed during the job: in the word step, and between the calls of a group."""
    w.web[URL] = BIG
    sid = await w.propose()
    await w.approve(sid)
    real = w.svc.index.add

    async def add(ver, parts):
        await real(ver, parts)
        await w.svc.remove(sid, FOUNDER)
    w.svc.index.add = add
    await w.svc._words()
    assert await w.rows("parts") == 200  # stopped before the next batch
    w.svc.index.add = real
    await settle(w)
    assert [await w.rows(t) for t in ("parts", "vers", "vectors")] == [0, 0, 0]
    sid = await w.propose()
    await w.approve(sid)
    await w.svc._words()

    async def remove():
        w.provider.hook = None
        await w.svc.remove(sid, FOUNDER)
    w.provider.hook = remove
    await w.svc._vectors()
    assert len(w.provider.texts) == 4 and await w.rows("vectors") == 0
    await settle(w)
    assert [await w.rows(t) for t in ("parts", "vers", "vectors")] == [0, 0, 0]


async def test_as2_off(w):
    await w.add()
    await w.on("off")
    calls = len(w.calls)
    w.later(days=30)
    await w.ticks()
    assert len(w.calls) == calls


async def test_as2_restart(w):
    await w.add()
    calls = len(w.calls)
    w.later(days=30)
    await w.restart()
    await w.ticks()
    await w.restart()
    await w.ticks()
    assert len(w.calls) == calls + 1  # a missed month is one check


async def test_as2_cost(w):
    sid = await w.add()
    w.web[URL] = GUIDE.replace("apples", "kiwisk")
    w.ctx.budget.over = True
    w.later(days=8)
    await w.ticks()
    assert (await w.live(sid))["auto"] == 1 and len(w.provider.texts) == 4
    assert any("kiwisk" in h.extract for h in (await w.found("kiwisk")).hits)
    w.ctx.budget.over = False
    await w.ticks()
    assert len(w.provider.texts) == 5


async def test_as2_orphan(w):
    sid = await w.add()

    async def remove():
        w.net_hook = None
        await w.svc.remove(sid, FOUNDER)
    w.net_hook = remove
    w.web[URL] = GUIDE.replace("apples", "kiwisk")
    w.later(days=8)
    await w.ticks()
    assert await w.rows("docs_versions") == 0 and w.packages() == []
    other = await w.add()
    del w.web[URL]
    for days in (8, 1, 1, 1):
        w.later(days=days)
        await w.ticks()
    src = await w.source(other)
    assert src["fails"] == 3 and await w.live(other) is not None
    assert len([r for r in w.svc.surface.sent if r["place"] == "hq"]) == 1


# ---- wiring ---------------------------------------------------------------------------------------------------
def wired(w, surface="discord"):
    ran, kinds, started = [], [], []

    async def recover():
        ran.append(1)
    app = types.SimpleNamespace(router=types.SimpleNamespace(register=lambda kind, h: kinds.append(kind)))
    ctx = types.SimpleNamespace(**vars(w.ctx), docs=None, surface=surface, tools=types.SimpleNamespace(register=lambda spec: None),
                                approvals=types.SimpleNamespace(recover=recover), sinks=types.SimpleNamespace(app=app))
    return ctx, ran, kinds, recover


async def test_extension_wires_once_and_fails_soft(w, monkeypatch):
    assert EXTENSIONS.index("core.docs.ext") == EXTENSIONS.index("core.projects.ext") + 1
    assert "core.docs.ext" in DISCORD_ONLY and "core.docs.ext" not in REQUIRED
    ctx, ran, kinds, orig = wired(w)
    started = []

    async def start(self, surface):
        started.append(type(surface).__name__)
    monkeypatch.setattr("core.docs.service.DocsService.start", start)
    ext.init(ctx)
    wrapped = ctx.approvals.recover
    ext.init(ctx)
    assert ctx.docs is not None and ctx.approvals.recover is wrapped is not orig
    await wrapped()
    await wrapped()  # a reconnect
    assert ran == [1, 1] and started == ["DocsSurface"] and kinds == ["docs"]
    bad, _, _, orig = wired(w)
    monkeypatch.setattr("core.docs.service.DocsService.__init__", lambda self, ctx: 1 / 0)
    ext.init(bad)
    assert bad.docs is None and bad.approvals.recover is orig and w.log.events("docs.init_failed")[0][0] == "ERROR"


async def test_start_sweeps_and_runs(w):
    sid = await w.propose()
    (w.tmp / "data" / "docs" / "pkg" / "99.jsonl.gz").write_bytes(b"x")
    await w.svc.index.close()
    w.svc = w.service()
    surface = w.svc.surface
    await w.svc.start(surface)
    for _ in range(200):
        if surface.sent:
            break
        import asyncio
        await asyncio.sleep(0.01)
    await w.svc.stop()
    assert surface.sent and w.packages() == [f"{(await w.proposed(sid))['id']}.jsonl.gz"]


async def test_switch_is_seeded_off_and_founder_only(w):
    from core.discord.commands import OWNER_ON
    await w.ctx.db.execute("DELETE FROM settings WHERE key = 'docs.enabled'")
    st = SettingsService(w.ctx.db, w.ctx.config, w.log)
    assert await st.get("docs.enabled") == "off" and "docs.enabled" in OWNER_ON
    assert st.validate("docs.enabled", "ON") == "on"
