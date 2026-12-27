"""Daily spend summary + threshold alert from the bot's own usage_events (TASK-082 phase 1, spec 2026-12-03-spend-report).
Own asyncio loop, no model. Estimates, not a bill. Claim-before-send in budget_notices: at most one post per marker
(a crash between claim and send loses that post, accepted). A fully-down day is never backfilled (shortcut: no catch-up
beyond yesterday; upgrade if the bot is expected to be down for days). Running worker meters reach the DB only when the
job ends, so an alert can lag by a job's length (R-12)."""
import asyncio
import os
import unicodedata
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from core.budget import prices, repo
from core.discord.split import split_message
from core.interfaces import TargetError
from core.reminders.rules import defuse
from core.reminders.service import error_token

TICK_S, SUMMARY_HOUR, SEND_TIMEOUT_S, DELIVER_TIMEOUT_S = 60, 9, 15, 60
SETTLE_WAIT_S = 130  # a little over client.SETTLE_TIMEOUT_S (120)
GITHUB_TOKENS = ("MCP_GITHUB_TOKEN", "SELF_FORK_TOKEN", "SELF_PR_TOKEN")
SUMMARY_LEVEL, ALERT_LEVEL = "summary", "alert"


def usd(micro: int) -> str:
    return f"${Decimal(micro) / 1_000_000:.2f}"


def clean(s: str) -> str:
    """G1T082-03: untrusted agent_id/model -> capped, single-line, markdown/mention-defused display text."""
    t = "".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in str(s))  # G2T082-01: bidi/zero-width/format chars too
    return defuse(" ".join(t.split())[:64])


def _tok(n: int) -> str:
    return f"{n / 1e6:.1f}M" if n >= 1_000_000 else f"{n / 1e3:.1f}K" if n >= 1_000 else str(n)


def _model_key(m: str) -> str:
    return m.split("/", 1)[-1]


async def month_text(db, first, last, label: str) -> str:
    """Shared by the summary and `/budget month`: provider totals and top-5 agents for first..last."""
    prov = await repo.by_provider(db, first, last)
    ag = await repo.by_agent(db, first, last)
    total = sum(r["c"] for r in prov)
    top = " · ".join(f"{clean(r['agent_id'])} {usd(r['c'])}" for r in ag[:5])
    if len(ag) > 5:
        top += f" · others {usd(sum(r['c'] for r in ag[5:]))}"
    return (f"Month to date / ยอดเดือนนี้ {label} (to {last:%m-%d}): {usd(total)}\n"
            f"By provider / ตามผู้ให้บริการ: {' · '.join(f'{clean(r['provider'])} {usd(r['c'])}' for r in prov) or '-'}\n"
            f"Top agents / เอเจนต์ที่ใช้มากสุด: {top or '-'}")


async def weekly_text(db, monday, tz) -> str:
    """TASK-091: the week before `monday`: spend, own tools shipped, gaps, what is stuck. Counts, codes and slugs only, never gap text. "" = nothing."""
    first, last = monday - timedelta(days=7), monday - timedelta(days=1)
    a, b = (datetime(d.year, d.month, d.day, tzinfo=tz).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z") for d in (first, monday))
    ag = await repo.by_agent(db, first, last)
    before = sum(r["c"] for r in await repo.by_agent(db, first - timedelta(days=7), first - timedelta(days=1)))
    merged = await db.fetch("SELECT c.pr_number n, g.slug s FROM code_tasks c LEFT JOIN gap_groups g ON g.code=c.code"
                            " WHERE c.target='self' AND c.merged_at>=?1 AND c.merged_at<?2 ORDER BY c.merged_at", a, b)
    failed = await db.fetch("SELECT code, error e FROM code_tasks WHERE status='failed' AND error IS NOT 'review_wait' AND updated_at>=?1 AND updated_at<?2 ORDER BY code", a, b)
    gaps = await db.fetchval("SELECT COUNT(*) FROM gaps WHERE created_at>=?1 AND created_at<?2", a, b)
    stuck = await db.fetch("SELECT id, slug, status s FROM gap_groups WHERE status IN ('open','parked','failed') ORDER BY id")
    if not (ag or merged or failed or gaps):
        return ""

    def some(rows, fmt, n=5):
        return (" · ".join(map(fmt, rows[:n])) + (f" (+{len(rows) - n})" if len(rows) > n else "")) or "-"
    return "\n".join([
        f"**Weekly summary / สรุปประจำสัปดาห์** {first:%m-%d} – {last:%m-%d}",
        f"Spend / ค่าใช้จ่าย: {usd(sum(r['c'] for r in ag))} (week before / สัปดาห์ก่อน {usd(before)})",
        f"Top agents / เอเจนต์ที่ใช้มากสุด: {some(ag, lambda r: f'{clean(r['agent_id'])} {usd(r['c'])}')}",
        f"Own changes shipped / สิ่งที่บอทสร้างเองและขึ้นระบบ: {some(merged, lambda r: f'#{r['n']} {clean(r['s'] or '')}'.strip())}",
        f"New gaps / สิ่งที่ยังทำไม่ได้ (ใหม่): {gaps}",
        f"Waiting / รอจัดการ: {some(stuck, lambda r: f'GG-{r['id']} {clean(r['slug'])} ({r['s']})')}",
        f"Failed code tasks / งานโค้ดที่ล้มเหลว: {some(failed, lambda r: clean(r['code']))}"])


def token_lines(environ, opener=None) -> list[str]:
    """Blocking. One line per GitHub token that expires within 14 days or is refused. Names and days only, never a value.
    /rate_limit costs no quota. A network error says nothing about the token, so it gives no line."""
    from core.code import selfpr as SP  # lazy: the budget package must not pull in the code package at import
    out = []
    for name in GITHUB_TOKENS:
        if not environ.get(name):
            continue
        try:
            status, headers, _ = (opener or SP.urllib_opener)(
                "GET", SP.API + "/rate_limit", {"Authorization": "Bearer " + environ[name], "User-Agent": "employee"}, None, 15)
        except Exception:
            continue
        days = SP.expiry_days(headers, datetime.now(timezone.utc))
        if status == 401:
            out.append(f"- {name}: refused by GitHub, expired or revoked / GitHub ปฏิเสธแล้ว (หมดอายุหรือถูกยกเลิก)")
        elif days is not None and days <= SP.EXPIRY_DAYS:
            out.append(f"- {name}: expires in {max(days, 0)} days / จะหมดอายุใน {max(days, 0)} วัน")
    return out


class SpendReport:
    def __init__(self, ctx, clock=None):
        self.ctx, self.app, self.clock = ctx, None, clock or (lambda: datetime.now(timezone.utc))
        self._task, self._started = None, False

    def _log(self, event: str, level: str = "INFO", **f) -> None:
        self.ctx.log.write_log("spend", event, level, **f)

    # -- loop --------------------------------------------------------------------------------------------
    async def run(self) -> None:
        await self.app.ready.wait()
        settled = getattr(self.app, "_all_settled", None)
        if settled is not None:  # System's #bot-log channel exists only after every client settled (else admin lines go to the file log)
            try:
                await asyncio.wait_for(settled.wait(), SETTLE_WAIT_S)
            except asyncio.TimeoutError:
                pass
        while True:
            self._beat()
            try:
                await self.tick(self.clock())
            except Exception as e:
                self._log("spend.tick_failed", "ERROR", error=type(e).__name__)
            await asyncio.sleep(TICK_S)

    def _beat(self) -> None:
        """TASK-091: deploy/watch.py reports the bot as hung when this file goes stale (the only always-on 60 s loop). systemd only."""
        d, intake = os.environ.get("RUNTIME_DIRECTORY"), self.app.intake
        ws = getattr(intake, "ws", None)  # is_ready() stays true after a gateway drop (G2T091-09)
        if d and intake.is_ready() and not intake.is_closed() and ws is not None and ws.open:
            try:
                with open(os.path.join(d, "heartbeat"), "w"):
                    pass
            except OSError:
                pass

    def start(self) -> None:
        if not self._started:
            self._started = True
            self._task = asyncio.get_running_loop().create_task(self.run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def tick(self, now: datetime) -> None:
        intake = self.app.intake
        if intake.is_closed() or not intake.is_ready() or await self.ctx.settings.get("spend.report_channel") == "none":
            return
        local = now.astimezone(ZoneInfo(self.ctx.config.app_timezone))
        today = local.date()
        if local.hour >= SUMMARY_HOUR:
            d = today - timedelta(days=1)
            if await repo.claim(self.ctx.db, "_spend", d, SUMMARY_LEVEL):
                try:  # claim stays on any failure; the alert below must still run
                    if not await repo.by_model(self.ctx.db, d):  # TASK-086: no usage rows, no post; the claim stays
                        self._log("spend.summary_skipped", day=d.isoformat())
                    else:
                        text, total = await self.summary(d)
                        if tgt := await self.deliver(text):
                            self._log("spend.summary_sent", day=d.isoformat(), total_micro=total, target=tgt)
                except Exception as e:
                    self._log("spend.tick_failed", "ERROR", error=type(e).__name__)
            if any(os.environ.get(n) for n in GITHUB_TOKENS) and await repo.claim(self.ctx.db, "_tokens", today, SUMMARY_LEVEL):
                try:  # the self-change check sees two of the tokens, and only while a self PR is open
                    if lines := await asyncio.to_thread(token_lines, os.environ):
                        await self.deliver("\n".join(["**GitHub tokens to renew / token GitHub ที่ต้องต่ออายุ**", *lines]))
                        self._log("tokens.expiring", "WARNING", count=len(lines))
                except Exception as e:
                    self._log("spend.tick_failed", "ERROR", error=type(e).__name__)
        monday = today - timedelta(days=today.weekday())
        if (today > monday or local.hour >= SUMMARY_HOUR) and await repo.claim(self.ctx.db, "_weekly", monday, SUMMARY_LEVEL):
            try:  # same rule as the daily post: claim first, so at most one per week
                text = await weekly_text(self.ctx.db, monday, local.tzinfo)
                if text and await self.deliver(text):
                    self._log("spend.weekly_sent", week=monday.isoformat())
            except Exception as e:
                self._log("spend.tick_failed", "ERROR", error=type(e).__name__)
        limit = await self.ctx.settings._int("spend.alert_cents")
        cap = await self.ctx.settings._int("spend.daily_ceiling_cents")
        if limit <= 0 and cap <= 0:
            return
        spent = await repo.day_total(self.ctx.db, today)
        if limit > 0 and spent >= limit * 10_000 and await repo.claim(self.ctx.db, f"_spend:{limit}", today, ALERT_LEVEL):
            text = (f"**Spend alert / แจ้งเตือนค่าใช้จ่าย** {today}: today {usd(spent)} ≥ limit {usd(limit * 10_000)} "
                    f"({self.ctx.config.app_timezone}). Estimate, not a bill. / วันนี้ใช้ไปเกินเกณฑ์แล้ว (ประมาณการ)")
            if await self.deliver(text):
                self._log("spend.alert_sent", day=today.isoformat(), limit_cents=limit, total_micro=spent)
        if cap > 0 and spent >= cap * 10_000 and await repo.claim(self.ctx.db, f"_spend_ceiling:{cap}", today, ALERT_LEVEL):
            text = (f"**Daily spend ceiling / เพดานค่าใช้จ่ายรายวัน** {today}: today {usd(spent)} ≥ ceiling {usd(cap * 10_000)}. "
                    f"New requests from non-Founders are refused until tomorrow. / ผู้ใช้ที่ไม่ใช่ Founder ถูกปฏิเสธคำขอใหม่จนถึงพรุ่งนี้")
            if await self.deliver(text):
                self._log("spend.ceiling_notice_sent", day=today.isoformat(), limit_cents=cap, total_micro=spent)

    # -- content -----------------------------------------------------------------------------------------
    async def summary(self, d) -> tuple[str, int]:
        db = self.ctx.db
        rows = await repo.by_model(db, d)
        mtd = await month_text(db, d.replace(day=1), d, f"{d:%Y-%m}")
        mtd = mtd.split("\n", 1)[0]  # the summary shows only the month line
        total = sum(r["c"] for r in rows)
        head = f"**Spend {d} / ค่าใช้จ่าย {d}** · {usd(total)}"
        if not rows:
            return f"{head.replace(' · ' + usd(0), ' · $0.00 (no usage / ไม่มีการใช้งาน)')}\n{mtd}", 0
        prov: dict[str, int] = {}
        models: dict[str, list[int]] = {}
        for r in rows:
            prov[r["provider"]] = prov.get(r["provider"], 0) + r["c"]
            m = models.setdefault(_model_key(r["model"]), [0] * 5)
            for i, k in enumerate("c i o r w".split()):
                m[i] += r[k]
        saving, unknown = 0, False
        for k, (_, _, _, rd, wr) in models.items():
            (pin, _), known = prices.token_price(k)
            if not known:
                unknown = True
                continue
            cr, cw = prices.cache_price(k)
            saving += (rd * (pin - cr) - wr * (cw - pin)) // 1_000_000
        order = sorted(models.items(), key=lambda kv: -kv[1][0])
        lines = [f"- {clean(k) if k else '(unknown)'} {usd(v[0])} · in {_tok(v[1])} · out {_tok(v[2])} · cache read {_tok(v[3])}"
                 f" · write {_tok(v[4])}" for k, v in order[:8]]
        if len(order) > 8:
            lines[-1] += f"   (+{len(order) - 8} more)"
        ag = await repo.by_agent(db, d, d)
        top = " · ".join(f"{clean(r['agent_id'])} {usd(r['c'])}" for r in ag[:5])
        if len(ag) > 5:
            top += f" · others {usd(sum(r['c'] for r in ag[5:]))}"
        sv = f"{'-' if saving < 0 else ''}{usd(abs(saving))}"
        text = "\n".join([
            head,
            "By provider / ตามผู้ให้บริการ: " + " · ".join(f"{clean(p)} {usd(c)}" for p, c in sorted(prov.items(), key=lambda x: -x[1])),
            "By model / ตามโมเดล:", *lines,
            f"Top agents / เอเจนต์ที่ใช้มากสุด: {top}",
            f"Images / รูปภาพ: {await repo.image_units(db, d)}",
            f"Cache saving / ประหยัดจากแคช: ~{sv}" + (" (excl. unknown models)" if unknown else "") + " (estimate, today's prices)",
            mtd,
            "Estimate from the bot's usage records, not a bill. / ประมาณการจากบันทึกของบอท ไม่ใช่ใบแจ้งหนี้"])
        return text, total

    # -- delivery ----------------------------------------------------------------------------------------
    async def deliver(self, text: str) -> str | None:
        """'admin' | 'channel' on success, None when lost. Never raises (the claim is already taken)."""
        try:
            return await asyncio.wait_for(self._deliver(text), DELIVER_TIMEOUT_S)
        except Exception as e:  # incl. timeout (G1T082-06)
            self._log("spend.post_failed", "WARNING", error=error_token(e)[0])
            return None

    async def _admin(self, text: str) -> str:
        for part in split_message(text):
            await self.app._admin_line(part)
        return "admin"

    async def _deliver(self, text: str) -> str | None:
        key = "spend.report_channel"
        try:  # G1T082-05: same validator as /setting; stale or invalid -> admin, never raise
            target = self.ctx.settings.validate(key, await self.ctx.settings.get(key))
        except Exception:
            self._log("spend.post_failed", "WARNING", error="target_not_allowed")
            return await self._admin(text)
        if target == "none":
            return None
        if target == "admin":
            return await self._admin(text)
        try:
            ch = await self._channel(int(target))
            await self._check(ch)
            sink = self.ctx.sinks.for_channel(ch, self.ctx.personas.get(self.ctx.config.intake_persona))
            for part in split_message(text):
                await asyncio.wait_for(sink.send_notice(part, ()), SEND_TIMEOUT_S)
            return "channel"
        except Exception as e:
            self._log("spend.post_failed", "WARNING", error=error_token(e)[0])
            return await self._admin(text)

    async def _channel(self, cid: int):
        intake = self.app.intake
        return intake.get_channel(cid) or await intake.fetch_channel(cid)

    async def _check(self, ch) -> None:
        cfg = self.ctx.config
        ids = {ch.id, getattr(ch, "parent_id", None)} - {None}
        base = getattr(ch, "parent", None) or ch  # G1T082-04: threads inherit the parent's visibility
        dr = getattr(ch.guild, "default_role", None)
        if (getattr(ch.guild, "id", None) != cfg.discord_guild_id
                or {cfg.approval_channel_id, cfg.admin_notify_channel_id, getattr(cfg, "settings_channel_id", None)} & ids
                or not self.app.gate.channel_ok(ch)
                or dr is None or base.permissions_for(dr).view_channel):  # fail closed when visibility is unknown
            raise TargetError("target_not_allowed")
