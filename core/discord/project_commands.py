"""/project list|show|revise|pause|resume|cancel (spec 9.12), Founder only. Every handler: origin check, defer, T19 when
ctx.projects is None, is_owner, only then the project. Answers are ephemeral, at most 2000 characters; model text is esc_card'd."""
import discord

from core.approvals.service import is_owner
from core.discord.commands import _deny_log, _start
from core.discord.project_cards import T, T7, _usd, cancel_project
from core.functions.logs.masking import mask_secrets
from core.projects.render import esc_card, status_text

LIVE = "status NOT IN ('finished','cancelled')"
T17 = "Not possible while P-{id} is {status}. / ทำไม่ได้ในสถานะ {status}"
T18 = "No projects. / ไม่มีโปรเจค"
OPEN_PR = "Open pull requests stay open: / pull request ที่เปิดไว้ยังเปิดอยู่:"
Id = lambda: discord.Option(int, "project number", min_value=1, max_value=2**31 - 1)  # noqa: E731


async def _say(interaction, text: str) -> None:
    await interaction.followup.send(mask_secrets(text)[:2000], ephemeral=True, suppress_embeds=True)  # G2T094-11: a topic can hold a URL


async def _gate(app, interaction, cmd: str):
    """-> (actor, Projects) or None after one reply. Defers first: nothing below may pass Discord's 3 s window."""
    actor = await _start(app, interaction, cmd)
    if actor is None:
        return None
    await interaction.response.defer(ephemeral=True)
    px = getattr(app.ctx, "projects", None)
    if px is None:
        _deny_log(app, cmd, actor, "projects_unavailable")
        await _say(interaction, T["disabled"])
        return None
    if not await is_owner(app.cfg, app.ctx.approver_policy, actor):
        _deny_log(app, cmd, actor, "not_owner")
        await _say(interaction, T["not_owner"])
        return None
    return actor, px


async def _token(px, tok: str, pid: int) -> str:
    if tok == "bad_state":
        p = await px.repo.get(pid)
        return T17.format(id=pid, status=p["status"] if p else "?")
    return T.get(tok) or T["not_found"]


async def _after(px, pid: int) -> None:
    px.wake()
    if px.surface is not None:
        await px.surface.status(pid)  # best effort inside the surface


async def project_list(app, interaction) -> None:
    got = await _gate(app, interaction, "project_list")
    if got:
        db = got[1].ctx.db
        rows = [*await db.fetch(f"SELECT id, topic, status FROM projects WHERE {LIVE} ORDER BY id"),
                *await db.fetch("SELECT id, topic, status FROM projects WHERE status IN ('finished','cancelled') ORDER BY id DESC LIMIT 10")]
        await _say(interaction, "\n".join(f"P-{r['id']} {r['status']} {esc_card(r['topic'], 80)}" for r in rows) or T18)


async def project_show(app, interaction, pid: int) -> None:
    got = await _gate(app, interaction, "project_show")
    if got:
        px = got[1]
        p = await px.repo.get(pid)
        if not p:
            return await _say(interaction, T["not_found"])
        await _say(interaction, status_text(p, await px.repo.tasks(pid, p.get("version")), await px.cost.spent(pid), None))


async def project_revise(app, interaction, pid: int, what: str, usd: str | None = None) -> None:
    got = await _gate(app, interaction, "project_revise")
    if got:
        actor, px = got
        tok = await px.report.revise(pid, actor.ref, what, _usd(usd))
        if tok == "ok":
            await _after(px, pid)
        await _say(interaction, await _token(px, tok, pid))


async def _simple(app, interaction, cmd: str, pid: int, fn) -> None:
    got = await _gate(app, interaction, cmd)
    if got:
        tok = await fn(got[1].repo, pid, got[0].ref)
        if tok == "ok":
            await _after(got[1], pid)
        await _say(interaction, await _token(got[1], tok, pid))


async def project_pause(app, interaction, pid: int) -> None:
    await _simple(app, interaction, "project_pause", pid, lambda r, i, by: r.pause(i, by))


async def project_resume(app, interaction, pid: int) -> None:
    await _simple(app, interaction, "project_resume", pid, lambda r, i, by: r.resume(i, by))


async def project_cancel(app, interaction, pid: int) -> None:
    got = await _gate(app, interaction, "project_cancel")
    if got:
        actor, px = got
        prs = await cancel_project(px, pid, actor.ref)
        if prs is None:
            return await _say(interaction, await _token(px, "bad_state" if await px.repo.get(pid) else "not_found", pid))
        await _say(interaction, "\n".join([T7.format(id=pid), *([OPEN_PR, *prs] if prs else [])]))


def register_project_commands(app) -> None:
    g = discord.SlashCommandGroup("project", "Autonomous projects (founders only)")

    @g.command(name="list", description="List live projects and the last 10 closed")
    async def _l(ctx):
        await project_list(app, ctx.interaction)

    @g.command(name="show", description="Show a project")
    async def _s(ctx, id: Id()):  # noqa: F821
        await project_show(app, ctx.interaction, id)

    @g.command(name="revise", description="Pause a project and ask for a new plan")
    async def _r(ctx, id: Id(), what: discord.Option(str, "what to change", min_length=1, max_length=2000),  # noqa: F821
                 usd: discord.Option(str, "budget in USD", required=False, max_length=12) = None):  # noqa: F821
        await project_revise(app, ctx.interaction, id, what, usd)

    for name, fn, d in (("pause", project_pause, "Pause a project"), ("resume", project_resume, "Resume a paused project"),
                        ("cancel", project_cancel, "Cancel a project")):
        def mk(fn):
            async def h(ctx, id: Id()):  # noqa: F821
                await fn(app, ctx.interaction, id)
            return h
        g.command(name=name, description=d)(mk(fn))
    app.intake.add_application_command(g)
