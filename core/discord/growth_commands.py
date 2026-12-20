"""Growth slash commands (spec §2 G): /lesson, /overlay, /hire, /fire, /move, /dept. Settings channel + fresh approver
check via _setting_gate; ephemeral replies via _say; logs carry fixed tokens / ids only (G033-11)."""
import asyncio
import re

import discord

from core.approvals.depts import DEPT_CODES
from core.discord.client import env_suffix
from core.discord.commands import _deny_log, _say, _setting_gate, _start
from core.discord.split import split_message
from core.functions.logs.masking import mask_secrets
from core.growth import GrowthError

_LSN = re.compile(r"^LSN-[A-Z]{2,4}-[0-9]{4,}$")
_DEPT = re.compile(r"^[A-Z]{2,4}$")
_PID = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
_UNAVAILABLE = "Growth is not available. / ระบบเติบโตยังไม่พร้อม"
_ERR = {
    "invalid_target": "Unknown persona or department. / ไม่พบพนักงานหรือแผนก",
    "not_found": "Not found. / ไม่พบ",
    "lesson_closed": "Lesson already closed. / บทเรียนนี้ปิดแล้ว",
    "version_not_found": "No such version. / ไม่พบเวอร์ชันนี้",
    "same_version": "Already active. / ใช้เวอร์ชันนี้อยู่แล้ว",
    "id_invalid": "Invalid id (a-z 0-9 _ -, 2-32). / รหัสไม่ถูกต้อง",
    "name_taken": "Name or alias already used. / ชื่อหรือชื่อเล่นซ้ำ",
    "role_invalid": "Invalid role text. / คำอธิบายบทบาทไม่ถูกต้อง",
    "dept_unknown": "Unknown department. / ไม่พบแผนก",
    "dept_hq_only": "HQ departments cannot be used here. / ใช้แผนก HQ ไม่ได้",
    "model_not_allowed": "Model is not in the configured list. / โมเดลไม่อยู่ในรายการ",
    "persona_unknown": "Unknown persona. / ไม่พบพนักงาน",
    "persona_protected": "This persona cannot be changed. / เปลี่ยนพนักงานคนนี้ไม่ได้",
    "already_fired": "Already disabled. / ถูกปิดใช้งานแล้ว",
    "head_invalid": "Cannot be head (needs its own bot, same dept). / เป็นหัวหน้าไม่ได้",
    "code_taken": "Department code already used. / รหัสแผนกซ้ำ",
    "dept_name_taken": "Department name already used. / ชื่อแผนกซ้ำ",
    "dept_name_invalid": "Invalid department name (1-64 printable chars). / ชื่อแผนกไม่ถูกต้อง",
    "same_dept": "Already in that department. / อยู่แผนกนี้อยู่แล้ว",
    "dept_partial": "Department added, but its approval channel or head was not set. Fix with /setting or /move. / เพิ่มแผนกแล้ว แต่ตั้งห้องหรือหัวหน้าไม่สำเร็จ",
    "channel_invalid": "Invalid approval channel. / ห้องอนุมัติไม่ถูกต้อง",
}
_ERR.update({  # TASK-087 /persona
    "not_owner": "Only the owner can change persona settings. / เฉพาะเจ้าของเท่านั้นที่ตั้งค่าพนักงานได้",
    "field_invalid": "Unknown field (name, model, effort, tools). / ไม่รู้จักช่องนี้",
    "model_invalid": "Model must be provider/id, e.g. anthropic/claude-sonnet-5-5. / รูปแบบโมเดลไม่ถูกต้อง",
    "model_unpriced": "This model has no price in the spend table. / โมเดลนี้ไม่มีราคาในตารางค่าใช้จ่าย",
    "provider_unconfigured": "That provider has no API key on this bot. / ผู้ให้บริการนี้ยังไม่ได้ตั้งค่า",
    "effort_invalid": "Effort must be low, medium or high. / ระดับต้องเป็น low, medium หรือ high",
    "tools_syntax": "Use +tool or -tool, space-separated (max 20). / ใช้ +ชื่อ หรือ -ชื่อ คั่นด้วยช่องว่าง (ไม่เกิน 20)",
    "tool_wildcard": "Wildcards (*) are not allowed. / ห้ามใช้ *",
    "tool_conflict": "The same tool is both added and removed. / เพิ่มและลบเครื่องมือเดียวกันพร้อมกันไม่ได้",
    "tool_unknown": "Unknown tool. / ไม่รู้จักเครื่องมือนี้",
    "tool_not_grantable": "That tool cannot be granted. See /persona view for the list. / ให้เครื่องมือนี้ไม่ได้ ดูรายการใน /persona view",
    "tool_not_persona": "That tool follows department access and switches; it can only be removed. / เครื่องมือนี้ควบคุมด้วยสิทธิ์แผนกและสวิตช์ ถอดได้อย่างเดียว",
    "tool_not_removable": "This tool cannot be removed. / ถอดเครื่องมือนี้ไม่ได้",
    "no_change": "Nothing changed. / ไม่มีอะไรเปลี่ยน",
    "nothing_to_reset": "No override to reset. / ไม่มีค่าที่ตั้งไว้ให้รีเซ็ต",
    "reload_failed": "Saved, but active only after a restart. / บันทึกแล้ว แต่มีผลหลังรีสตาร์ท",
})
_NOTE = {  # fixed tokens from StaffService -> reply text (G1T087-08)
    "alias_kept": " Old name kept as alias. / ชื่อเดิมใช้เรียกได้",
    "alias_dropped": " Old name too long to keep as alias. / ชื่อเดิมยาวเกินจะเก็บเป็นชื่อเล่น",
    "alias_common": " Old name is a common word, so it is not kept as alias. / ชื่อเดิมเป็นคำทั่วไป จึงไม่เก็บเป็นชื่อเล่น",
    "cards_to_hq": " Approval cards for this head go to HQ. / การ์ดอนุมัติจะส่งไป HQ",
    "paid": " This tool is paid and adds spend. / เครื่องมือนี้มีค่าใช้จ่าย",
}
for _k in ("id_taken", "id_reserved", "suffix_taken"):
    _ERR[_k] = "Id already used or reserved. / รหัสนี้ถูกใช้หรือสงวนไว้"
for _k in ("name_invalid", "alias_invalid"):
    _ERR[_k] = "Invalid name or alias. / ชื่อหรือชื่อเล่นไม่ถูกต้อง"
for _k in ("code_invalid", "code_reserved"):
    _ERR[_k] = "Code must be 2-4 capital letters, not reserved. / รหัสแผนกไม่ถูกต้อง"
for _k in ("template_invalid", "growth_unavailable"):
    _ERR[_k] = _UNAVAILABLE


def _target(raw: str) -> tuple[str, str] | None:
    t = (raw or "").strip()
    if _DEPT.fullmatch(t.upper()) and t == t.upper():
        return ("dept", t) if t in DEPT_CODES.values() else None
    return ("persona", t) if _PID.fullmatch(t) else None


async def _run(app, interaction, cmd: str, svc: str, call, ok):
    """Gate, resolve the service (None -> growth_unavailable), run `call(service, who)`, map GrowthError.
    `who` is the Actor for the staff service (hire/fire/move/dept: it reads actor.ref itself) and the ref string for
    lessons and overlays. `ok(result)` builds the success line."""
    actor = await _setting_gate(app, interaction, cmd, None)
    if actor is None:
        return
    g = getattr(app.ctx, "growth", None)
    s = getattr(g, svc, None) if g is not None else None
    if s is None:
        _deny_log(app, cmd, actor, "growth_unavailable")
        return await _say(interaction, _UNAVAILABLE)
    try:
        res = await call(s, actor if svc == "staff" else actor.ref)
    except GrowthError as e:
        _deny_log(app, cmd, actor, e.code)
        return await _say(interaction, _ERR.get(e.code, _UNAVAILABLE))
    except Exception as e:  # G1T087-07: never an unhandled error at the boundary; no exception text in logs
        app.log.write_log("commands", "command.failed", "ERROR", kind=cmd, exc_type=type(e).__name__)
        return await _say(interaction, _UNAVAILABLE)
    await _say(interaction, ok(res))


async def _bad(app, interaction, cmd: str, reason: str, line: str):
    actor = await _setting_gate(app, interaction, cmd, None)
    if actor is not None:
        _deny_log(app, cmd, actor, reason)
        await _say(interaction, line)


def _lesson_row(r) -> str:
    st = r["status"] + (f" ({r['card_status']})" if r["status"] == "pending" and r.get("card_status") else "")
    return f"{r['code']} | {st} | {r['scope_kind']}:{r['scope_id']} | {r['category']} | {r['body'][:60]}"


async def lesson_list(app, interaction, target: str | None = None) -> None:
    tg = None
    if target and target.strip():
        tg = _target(target[:32])
        if tg is None:
            return await _bad(app, interaction, "lesson_list", "invalid_target", _ERR["invalid_target"])
    await _run(app, interaction, "lesson_list", "lessons", lambda s, a: s.list(tg, 20),
               lambda rows: "\n".join(_lesson_row(r) for r in rows[:20]) or "No lessons. / ไม่มีบทเรียน")


def _code(raw) -> str | None:
    c = (raw or "").strip().upper()
    return c if len(c) <= 24 and _LSN.fullmatch(c) else None


async def lesson_show(app, interaction, code: str) -> None:
    c = _code(code)
    if c is None:
        return await _bad(app, interaction, "lesson_show", "not_found", _ERR["not_found"])

    async def call(s, _a):
        r = await s.get(c)
        if r is None:
            raise GrowthError("not_found")
        return r
    await _run(app, interaction, "lesson_show", "lessons", call, lambda r: (
        f"{r['code']} | {r['status']} | {r['scope_kind']}:{r['scope_id']} | {r['category']}\n"
        f"By: {r['proposed_by']} | Task: {r.get('task_code') or '-'} | Created: {r['created_at']}\n{r['body']}"))


async def lesson_delete(app, interaction, code: str, reason: str | None = None) -> None:
    c = _code(code)
    if c is None:
        return await _bad(app, interaction, "lesson_delete", "not_found", _ERR["not_found"])
    await _run(app, interaction, "lesson_delete", "lessons", lambda s, a: s.delete(c, a, (reason or "")[:200]),
               lambda _r: f"{c} deleted. / ลบแล้ว")


async def overlay_history(app, interaction, target: str) -> None:
    tg = _target(target[:32] if target else "")
    if tg is None:
        return await _bad(app, interaction, "overlay_history", "invalid_target", _ERR["invalid_target"])

    def fmt(rows) -> str:
        return "\n".join(f"v{r['version']} | {r['created_at']} | {r['reason']} | {len(r.get('lesson_ids') or [])} | "
                         f"{r.get('chars', len(r.get('body') or ''))}{' | *active' if r.get('active') else ''}"
                         for r in rows[:15]) or "No versions. / ไม่มีเวอร์ชัน"
    await _run(app, interaction, "overlay_history", "overlays", lambda s, a: s.history(*tg, 15), fmt)


async def overlay_rollback(app, interaction, target: str, version: int) -> None:
    tg = _target(target[:32] if target else "")
    if tg is None:
        return await _bad(app, interaction, "overlay_rollback", "invalid_target", _ERR["invalid_target"])
    if not isinstance(version, int) or isinstance(version, bool) or not 0 <= version <= 1000000:
        return await _bad(app, interaction, "overlay_rollback", "version_not_found", _ERR["version_not_found"])
    await _run(app, interaction, "overlay_rollback", "overlays", lambda s, a: s.rollback(*tg, version, a),
               lambda r: f"{tg[1]}: v{r[0]} -> v{r[1]}. / ย้อนเวอร์ชันแล้ว")


async def hire(app, interaction, id: str, name: str, aliases: str, role: str, dept: str, model: str) -> None:  # noqa: A002
    pid = (id or "")[:32]
    await _run(app, interaction, "hire", "staff",
               lambda s, a: s.hire(pid=pid, name=(name or "")[:80], aliases=(aliases or "")[:400], role=(role or "")[:300],
                                   dept=(dept or "")[:32], model=(model or "")[:80], actor=a),
               lambda p: f"Hired {pid} ({p.name}) in {DEPT_CODES.get(p.dept, p.dept.upper())}. Speaks via Praw until "
                         f"DISCORD_BOT_TOKEN_{env_suffix(pid)} is set. / จ้างแล้ว")


async def fire(app, interaction, persona: str, reason: str | None = None) -> None:
    pid = (persona or "")[:32]
    await _run(app, interaction, "fire", "staff", lambda s, a: s.fire(pid, (reason or "")[:200], a),
               lambda _r: f"{pid} disabled. / ปิดใช้งานแล้ว")


async def move(app, interaction, persona: str, dept: str, head: bool = False) -> None:
    pid = (persona or "")[:32]
    await _run(app, interaction, "move", "staff", lambda s, a: s.move(pid, (dept or "")[:32], bool(head), a),
               lambda r: f"{pid}: {r[0]} -> {r[1]}. / ย้ายแล้ว")


async def dept_add(app, interaction, code: str, name: str, head: str | None = None, approval_channel: str | None = None) -> None:
    c = (code or "")[:4]
    await _run(app, interaction, "dept_add", "staff",
               lambda s, a: s.add_dept(c, (name or "")[:64], (head or "")[:32] or None, (approval_channel or "")[:20] or None, a),
               lambda _r: f"Department {c} added. / เพิ่มแผนกแล้ว")


# -- TASK-087: /persona view|set|reset (owner only; the service checks the owner, origin is checked here) ----------------
def _source(app, pid: str) -> str:
    files = getattr(app.ctx.personas, "files", None)
    return "hired" if files is not None and files.get(pid) is None else "file"


async def _persona(app, interaction, cmd: str, call, ok, after=None) -> None:
    actor = await _start(app, interaction, cmd)
    if actor is None:
        return
    g = getattr(app.ctx, "growth", None)
    s = getattr(g, "staff", None) if g is not None else None
    if s is None:
        _deny_log(app, cmd, actor, "growth_unavailable")
        return await _say(interaction, _UNAVAILABLE)
    try:
        res = await call(s, actor)
    except GrowthError as e:
        _deny_log(app, cmd, actor, e.code)
        return await _say(interaction, _ERR.get(e.code, _UNAVAILABLE))
    except Exception as e:
        app.log.write_log("commands", "command.failed", "ERROR", kind=cmd, exc_type=type(e).__name__)
        return await _say(interaction, _UNAVAILABLE)
    parts = split_message(mask_secrets(ok(res))) or [""]
    await _say(interaction, parts[0])
    for p in parts[1:]:
        await interaction.followup.send(p, ephemeral=True)
    if after is not None:
        asyncio.ensure_future(_guard(after, res))  # best effort, after the reply


async def _none() -> None:
    return None


async def _guard(after, res) -> None:
    try:
        await after(res)
    except Exception:  # never fatal; _nick logs its own outcome
        pass


async def _nick(app, pid: str, name: str) -> None:
    """Server nickname for the persona's own bot. Never fatal: every outcome is a log line."""
    reason = None
    try:
        bot = app.client_for(pid)
        g = bot.get_guild(app.cfg.discord_guild_id) if bot is not None else None
        if g is None:
            reason = "no_bot"
        elif len(name) > 32:
            reason = "too_long"
        else:
            await asyncio.wait_for(g.me.edit(nick=name), 10)
    except discord.Forbidden:
        reason = "forbidden"
    except Exception:  # HTTPException, timeout or anything else
        reason = "http"
    if reason is None:
        app.log.write_log("growth", "persona.nick", "INFO", id=pid, ok=True)
    else:
        app.log.write_log("growth", "persona.nick", "WARNING", id=pid, ok=False, reason=reason)


def _view_text(v: dict) -> str:
    b, e, ov = v["base"], v["effective"], v["override"] or {}
    src = v["source"]
    lines = [f"{v['id']} · {src} · dept {v['dept']}"]
    for f, key in (("name", "name"), ("model", "model"), ("effort", "effort")):
        lines.append(f"{f}: {e[f]}  [override; {src}: {b[f]}]" if key in ov else f"{f}: {e[f]}  [{src}]")
    if ov.get("aliases"):
        lines.append("aliases kept: " + ", ".join(ov["aliases"]))
    tools_ov = "tools" in ov or "deny" in ov
    lines.append(f"tools: {', '.join(e['tools']) or '-'}" + (f"  [override; {src}: {', '.join(b['tools']) or '-'}]" if tools_ov else f"  [{src}]"))
    lines.append(f"blocked: {', '.join(v['deny']) or '-'}")
    if "approval_decide" in v["deny"]:
        lines.append("Cards for this persona as a department head go to HQ. / การ์ดที่เป็นหัวหน้าแผนกจะส่งไป HQ")
    lines.append(f"grantable: {', '.join(v['grantable'])}")
    lines.append("Applies from the next run; running work keeps its settings. / มีผลตั้งแต่งานถัดไป")
    return "\n".join(lines)


async def persona_view(app, interaction, persona: str) -> None:
    pid = (persona or "")[:32]
    await _persona(app, interaction, "persona_view", lambda s, a: s.persona_view(pid, a), _view_text)


async def persona_set(app, interaction, persona: str, field: str, value: str) -> None:
    pid, field, value = (persona or "")[:32], (field or "")[:16], (value or "").strip()[:400]

    def ok(r) -> str:
        text = f"{pid} {field}: {r[0]} -> {r[1]}. Applies from the next run. / มีผลตั้งแต่งานถัดไป"
        for n in r.notes:
            text += f" Paid model: ${n[6:].replace('/', ' in / $')} out per 1M tokens. / โมเดลนี้มีค่าใช้จ่าย" if n.startswith("price:") else _NOTE.get(n, "")
        if field == "name":
            text += " Server nickname updates if the bot has permission. / ชื่อในเซิร์ฟเวอร์จะเปลี่ยนถ้าบอทมีสิทธิ์"
        return text
    await _persona(app, interaction, "persona_set", lambda s, a: s.persona_set(pid, field, value, a), ok,
                   (lambda _r: _nick(app, pid, value)) if field == "name" else None)


async def persona_reset(app, interaction, persona: str, field: str) -> None:
    pid, field = (persona or "")[:32], (field or "")[:16]
    await _persona(app, interaction, "persona_reset", lambda s, a: s.persona_reset(pid, field, a),
                   lambda fs: f"{pid}: {', '.join(fs)} back to the {_source(app, pid)} value. / กลับเป็นค่าเดิมแล้ว",
                   lambda fs: _nick(app, pid, app.ctx.personas.get(pid).name) if "name" in fs else _none())


def register_growth_commands(app) -> None:
    S = lambda d, n=32, **k: discord.Option(str, d, max_length=n, **k)  # noqa: E731
    lsn, ovl, dpt = (discord.SlashCommandGroup(n, d) for n, d in (("lesson", "Growth lessons"), ("overlay", "Prompt overlays"),
                                                                    ("dept", "Departments")))

    singles = []

    def _cmd(**kw):
        return lambda f: singles.append(discord.slash_command(**kw)(f)) or f

    @lsn.command(name="list", description="List lessons (settings channel, approver role)")
    async def _ll(ctx, target: S("persona id or department code", required=False) = None):  # noqa: F821
        await lesson_list(app, ctx.interaction, target)

    @lsn.command(name="show", description="Show a lesson")
    async def _ls(ctx, code: S("lesson code", 24)):  # noqa: F821
        await lesson_show(app, ctx.interaction, code)

    @lsn.command(name="delete", description="Delete a lesson")
    async def _ld(ctx, code: S("lesson code", 24), reason: S("reason", 200, required=False) = None):  # noqa: F821
        await lesson_delete(app, ctx.interaction, code, reason)

    @ovl.command(name="history", description="Overlay versions (15 newest)")
    async def _oh(ctx, target: S("persona id or department code")):  # noqa: F821
        await overlay_history(app, ctx.interaction, target)

    @ovl.command(name="rollback", description="Activate an older overlay version (0 = empty)")
    async def _or(ctx, target: S("persona id or department code"),  # noqa: F821
                  version: discord.Option(int, "version", min_value=0, max_value=1000000)):  # noqa: F821
        await overlay_rollback(app, ctx.interaction, target, version)

    @_cmd(name="hire", description="Hire a persona")
    async def _h(ctx, id: S("persona id"), name: S("display name", 80), aliases: S("comma-separated aliases", 400),  # noqa: F821
                 role: S("role description", 300), dept: S("department"), model: S("model", 80)):  # noqa: F821
        await hire(app, ctx.interaction, id, name, aliases, role, dept, model)

    @_cmd(name="fire", description="Disable a persona (soft)")
    async def _f(ctx, persona: S("persona id"), reason: S("reason", 200, required=False) = None):  # noqa: F821
        await fire(app, ctx.interaction, persona, reason)

    @_cmd(name="move", description="Move a persona to another department")
    async def _m(ctx, persona: S("persona id"), dept: S("department"),  # noqa: F821
                 head: discord.Option(bool, "make head", required=False, default=False) = False):  # noqa: F821
        await move(app, ctx.interaction, persona, dept, head)

    @dpt.command(name="add", description="Add a department")
    async def _da(ctx, code: S("2-4 capital letters", 4), name: S("name", 64), head: S("head persona", required=False) = None,  # noqa: F821
                  approval_channel: S("approval channel id or hq", 20, required=False) = None):  # noqa: F821
        await dept_add(app, ctx.interaction, code, name, head, approval_channel)

    prs = discord.SlashCommandGroup("persona", "Persona settings (owner only)")
    fields = ["name", "model", "effort", "tools"]

    @prs.command(name="view", description="Show a persona's settings")
    async def _pv(ctx, persona: S("persona id")):  # noqa: F821
        await persona_view(app, ctx.interaction, persona)

    @prs.command(name="set", description="Change name, model, effort or tools (+tool / -tool)")
    async def _ps(ctx, persona: S("persona id"), field: discord.Option(str, "field", choices=fields),  # noqa: F821
                  value: S("new value", 400)):  # noqa: F821
        await persona_set(app, ctx.interaction, persona, field, value)

    @prs.command(name="reset", description="Back to the file or hired value")
    async def _pr(ctx, persona: S("persona id"), field: discord.Option(str, "field", choices=[*fields, "all"])):  # noqa: F821
        await persona_reset(app, ctx.interaction, persona, field)

    for g in (lsn, ovl, dpt, prs, *singles):
        app.intake.add_application_command(g)
