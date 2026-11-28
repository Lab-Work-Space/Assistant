"""/artifact list|show|enable|disable|delete|narrow (spec 3.5, 5.5): settings channel + fresh approver via _setting_gate,
ephemeral, <= 1900 chars. Output is names, statuses, versions, 16-hex hashes, hosts and secret names only; never source, args or values.
Every denial happens before any service call."""
import re

import discord

from core.artifacts.manifest import ALLOW_RE, CLASSES, HOST_RE, NAME_RE, TOOL_RE
from core.discord.commands import _APR, _deny_log, _say, _setting_gate

_MAX = 1900
_UNAVAILABLE = "Artifacts are not available. / ระบบ artifact ยังไม่พร้อม"
_BAD = "Invalid input. / ข้อมูลไม่ถูกต้อง"
_NOT_FOUND = "Not found. / ไม่พบ"
_ENABLE = {"ok": "Enabled. / เปิดใช้งานแล้ว", "not_found": _NOT_FOUND,
           "not_approved": "That version was never approved. / เวอร์ชันนี้ไม่เคยได้รับอนุมัติ",
           "hash_mismatch": "Stored files do not match the approved hash. / ไฟล์ไม่ตรงกับที่อนุมัติ",
           "sandbox_unavailable": "Sandbox is not available. / sandbox ยังไม่พร้อม",
           "gateway_unavailable": "MCP gateway is not available. / gateway ยังไม่พร้อม"}
_NARROW = {"ok": "Narrowed; the card was refreshed. / จำกัดสิทธิ์แล้ว",
           "stale": "Card changed; re-read and retry. / การ์ดเปลี่ยนแล้ว โปรดอ่านใหม่",
           "not_pending": "Approval is not pending. / ไม่อยู่ในสถานะรออนุมัติ", "invalid": _BAD}


def _h(v) -> str:
    return str(v or "")[:16]


def _line(r: dict) -> str:
    return f"{r.get('name')} {r.get('type', '-')} v{r.get('version', '-')} {r.get('status', '-')} {_h(r.get('content_sha256'))}"


def _detail(r: dict) -> str:
    return (_line(r) + f"\nHosts: {', '.join(r.get('hosts') or []) or 'none'}"
            f"\nSecrets: {', '.join(r.get('secrets') or []) or 'none'}")[:_MAX]


async def _svc(app, interaction, cmd: str):
    """Gate, then the service. -> (actor, service) or None after replying."""
    actor = await _setting_gate(app, interaction, cmd, None)
    if actor is None:
        return None
    svc = getattr(app.ctx, "artifacts", None)
    if svc is None:
        _deny_log(app, cmd, actor, "artifacts_unavailable")
        await _say(interaction, _UNAVAILABLE)
        return None
    return actor, svc


async def _named(app, interaction, cmd: str, name: str):
    got = await _svc(app, interaction, cmd)
    if got is None:
        return None
    if not NAME_RE.fullmatch(name or ""):
        await _say(interaction, _BAD)
        return None
    return got


async def artifact_list(app, interaction) -> None:
    got = await _svc(app, interaction, "artifact_list")
    if got:
        rows = await got[1].list_()
        await _say(interaction, "\n".join(_line(r) for r in rows)[:_MAX] if rows else "No artifacts. / ยังไม่มี artifact")


async def artifact_show(app, interaction, name: str) -> None:
    got = await _named(app, interaction, "artifact_show", name)
    if got:
        r = await got[1].show(name)
        await _say(interaction, _detail(r) if r else _NOT_FOUND)


async def artifact_enable(app, interaction, name: str, version: int | None = None) -> None:
    got = await _named(app, interaction, "artifact_enable", name)
    if got and (version is None or 1 <= version <= 9999):
        await _say(interaction, _ENABLE.get(await got[1].enable(name, version, got[0].ref), _BAD))
    elif got:
        await _say(interaction, _BAD)


async def artifact_disable(app, interaction, name: str) -> None:
    got = await _named(app, interaction, "artifact_disable", name)
    if got:
        await got[1].disable(name, got[0].ref)
        await _say(interaction, "Disabled. / ปิดใช้งานแล้ว")


async def artifact_delete(app, interaction, name: str) -> None:
    got = await _named(app, interaction, "artifact_delete", name)
    if got:
        await got[1].archive(name, got[0].ref)
        await _say(interaction, "Archived. / เก็บเข้าคลังแล้ว")


def _change(tool, cls, remove_host, remove_secret, allow) -> dict | None:
    """Exactly one change, validated against the manifest patterns; None when it is not valid."""
    if sum([tool is not None or cls is not None, remove_host is not None, remove_secret is not None, allow is not None]) != 1:
        return None
    if tool is not None or cls is not None:
        return {"tool": tool, "class": cls} if tool and TOOL_RE.fullmatch(tool) and cls in CLASSES else None
    if remove_host is not None:
        return {"remove_host": remove_host} if HOST_RE.fullmatch(remove_host) else None
    if remove_secret is not None:
        return {"remove_secret": remove_secret} if re.fullmatch(r"[A-Z0-9_]{1,64}", remove_secret) else None
    items = [x.strip() for x in (allow or "").split(",")]
    return {"allow": items} if items and all(ALLOW_RE.fullmatch(x) for x in items) else None


async def artifact_narrow(app, interaction, code: str, part: str | None = None, tool: str | None = None,
                          cls: str | None = None, remove_host: str | None = None, remove_secret: str | None = None,
                          allow: str | None = None) -> None:
    got = await _svc(app, interaction, "artifact_narrow")
    if got is None:
        return
    change = _change(tool, cls, remove_host, remove_secret, allow)
    if not _APR.fullmatch(code or "") or change is None or (part is not None and not NAME_RE.fullmatch(part)):
        return await _say(interaction, _BAD)
    out = await got[1].narrow(code, part, change, got[0].ref)
    if out == "ok":  # the presenter re-renders the embed and the buttons with the new rev
        refresh = getattr(getattr(app.ctx.approvals, "presenter", None), "refresh", None)
        row = await app.ctx.db.fetchrow("SELECT * FROM approvals WHERE code=?1", code)
        if refresh is not None and row is not None:
            try:
                await refresh(dict(row))
            except Exception as e:  # noqa: BLE001 - the grant is already narrowed; the old buttons are refused as stale
                app.log.write_log("commands", "artifact.refresh_failed", "ERROR", code=code, error=type(e).__name__)
    await _say(interaction, _NARROW.get(out, _BAD))


def register_artifact_commands(app) -> None:
    g = discord.SlashCommandGroup("artifact", "AI-built artifacts")
    nm = lambda: discord.Option(str, "artifact name", max_length=16)  # noqa: E731

    @g.command(name="list", description="List artifacts (settings channel, approver role)")
    async def _l(ctx):
        await artifact_list(app, ctx.interaction)

    @g.command(name="show", description="Show one artifact")
    async def _s(ctx, name: nm()):  # noqa: F821
        await artifact_show(app, ctx.interaction, name)

    @g.command(name="enable", description="Enable an approved artifact version")
    async def _e(ctx, name: nm(), version: discord.Option(int, "version", required=False, min_value=1)):  # noqa: F821
        await artifact_enable(app, ctx.interaction, name, version)

    @g.command(name="disable", description="Disable an artifact")
    async def _d(ctx, name: nm()):  # noqa: F821
        await artifact_disable(app, ctx.interaction, name)

    @g.command(name="delete", description="Archive an artifact (files are kept)")
    async def _x(ctx, name: nm()):  # noqa: F821
        await artifact_delete(app, ctx.interaction, name)

    @g.command(name="narrow", description="Narrow a pending approval only: one change per call, never widens")
    async def _n(ctx, code: discord.Option(str, "APR code", max_length=24),  # noqa: F821
                 part: discord.Option(str, "plugin part", required=False, max_length=16),  # noqa: F821
                 tool: discord.Option(str, "tool (with cls: equal or more gated class only)", required=False, max_length=64),  # noqa: F821
                 cls: discord.Option(str, "class (never less gated)", required=False, choices=list(CLASSES)),  # noqa: F821
                 remove_host: discord.Option(str, "host to remove (hosts can only be removed)", required=False, max_length=253),  # noqa: F821
                 remove_secret: discord.Option(str, "secret to remove (secrets can only be removed)", required=False, max_length=64),  # noqa: F821
                 allow: discord.Option(str, "non-empty subset of the current allow list", required=False, max_length=200)):  # noqa: F821
        await artifact_narrow(app, ctx.interaction, code, part, tool, cls, remove_host, remove_secret, allow)

    app.intake.add_application_command(g)
