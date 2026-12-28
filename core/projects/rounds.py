"""One round or check of a project task, the settling of its step, and the owner's answer (spec 6.1 to 6.8, 9.9).
The step is read from the project_runs row, never from the reply. Nothing here logs project text: ids, states and tokens only."""
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.agent_tools.project import round_tools
from core.agents.untrusted import wrap_untrusted
from core.docs.work import work_hint
from core.functions.logs.masking import mask_secrets
from core.interfaces import AgentRequest
from core.projects import notes
from core.projects.lenses import LENSES, task_block
from core.projects.plan import hidden
from core.projects.render import esc, esc_card, esc_model
from core.projects.repo import NOW, _Abort
from core.projects.report import NOT_STARTED, TRANSIENT
from core.projects.toolbuild import LATE
from core.projects.service import FAILS_MAX, ROUNDS_MAX, RETURNS_MAX, STALE_MAX
from core.staff.members import can_work
from core.staff.remove import takeover
from core.tasks.brainstorm import PROJECT_ROOT
from core.tools_builtin.service import clean_text

EACH, ALL = 12000, 40000


def _txt(s, n: int) -> str:
    return clean_text(hidden(s or "")).strip()[:n]


LENS_ROOM, CUT_NOTE = 3800, "[shortened; the full list follows]"  # 4.8


def must_fix(rows: list[dict]) -> list[tuple[str, list[dict]]]:
    """(lens, its must-fix findings) of one pass, only the lenses that have some."""
    out = ((r["lens"], [f for f in r["findings"] if f["level"] == "must_fix"]) for r in rows)
    return [(k, fs) for k, fs in out if fs]


def digest(rows: list[dict]) -> str:
    """4.8: every finding keeps its place and its problem in at most 4000 characters."""
    found = must_fix(rows)
    lines, cut = [f"Reviewers found {sum(len(fs) for _, fs in found)} points to fix."], False
    for lens, fs in found:
        lines.append(LENSES[lens][0])
        room = LENS_ROOM // len(found) // len(fs)
        for f in fs:
            place, problem, how = (" ".join(f[k].split()) for k in ("place", "problem", "how"))
            line = f"- {place}: {problem} (checked: {how})"
            if len(line) > room:
                cut, line = True, f"- {place}: {problem}…"
                if len(line) > room:
                    if len(place) > room // 3:
                        place = place[:room // 3 - 1] + "…"
                    line = f"- {place}: {problem}"
                    if len(line) > room:
                        line = line[:room - 1] + "…"
            lines.append(line)
    return "\n".join(lines + ([CUT_NOTE] if cut else []))


def _at(secs: int) -> str:
    d = datetime.now(timezone.utc) + timedelta(seconds=secs)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


class Rounds:
    def __init__(self, px):
        self.px, self.busy = px, set()

    # ---- one run ----------------------------------------------------------------------------------------------
    async def run(self, tid: int, kind: str) -> None:
        px = self.px
        if tid in self.busy or kind not in ("round", "check"):
            return
        self.busy.add(tid)
        try:
            await self._run(tid, kind)
        except Exception as e:
            px.log("project.tick_failed", "ERROR", task=tid, error=type(e).__name__)
        finally:
            self.busy.discard(tid)

    async def _run(self, tid: int, kind: str) -> None:
        px, repo, ctx = self.px, self.px.repo, self.px.ctx
        t = await repo.task(tid)
        p = await repo.get(t["project_id"]) if t else None
        want = "ready" if kind == "round" else "reviewing"
        if not p or p["status"] != "active" or t["kind"] != "work" or t["version"] != p["version"] or t["status"] != want:
            return
        if kind == "check" and t["lens_open"]:  # `reviewing` for a QA pass, not for a check
            return
        moved = 0  # TASK-098 6.7: a plan approved after a removal still names the member
        for i in (t["maker"], t["checker"]):
            if i and ctx.personas.get(i) is None:
                moved += (await takeover(ctx, i))[0]
        if moved:
            px.wake()  # the next tick picks the run with the new names
            return
        if await px.cost.can_start(p, kind):
            return
        who = self._who(p, t, kind)
        if who is None:  # no persona can do it; a maker never checks its own work
            async with ctx.db.transaction() as tx:
                if await repo.move(tx, tid, (want,), "stuck", reason="persona_unavailable"):
                    await repo.add_card(tx, p["id"], "stuck", tid=tid, version=t["version"])
            px.log("project.stuck", "WARNING", project=p["id"], task=tid, reason="persona_unavailable")
            px.wake()
            return
        run_id = uuid.uuid4().hex
        req = await self._request(p, t, kind, who, run_id)
        if not await repo.begin_run(run_id, p["id"], kind, tid):
            return
        async with ctx.db.transaction() as tx:
            if await tx.fetchval("SELECT status FROM project_runs WHERE ref=?1", run_id) != "running":
                return  # a removal cut it since begin_run (G2T098A-09)
            if kind == "round" and not await repo.move(tx, tid, ("ready",), "running"):
                await repo.end_run(tx, run_id, "cut")  # paused, cancelled or replaced meanwhile
                return
        px.log("project.round" if kind == "round" else "project.check", project=p["id"], task=tid, n=t["rounds"] + 1)
        err, text = None, ""
        try:
            res = await ctx.engine.run(req)
            err, text = (None, res.text or "") if res.ok else (res.error or "run_failed", res.text or "")
            if err == "run_timeout" and (kind == "check" or not text.strip() and not res.tool_calls):
                err = "provider_timeout"  # nothing came out: a slow service. A maker that was busy with tools used a round
        except Exception as e:
            err = "exception"
            px.log("project.state", "ERROR", project=p["id"], task=tid, error=type(e).__name__)
        await self.settle(run_id, err, text)

    def _who(self, p: dict, t: dict, kind: str) -> str | None:
        ctx = self.px.ctx
        names = (t["maker"], "praw") if kind == "round" else (t["checker"], "praw", p["owner_agent"])
        for i in names:
            if i and (kind == "round" or i != t["maker"]) and can_work(self.px.ctx, i):
                return i
        return None

    async def _request(self, p: dict, t: dict, kind: str, who: str, run_id: str) -> AgentRequest:
        ctx, thread = self.px.ctx, p["thread_id"]
        root = Path(ctx.config.prompts_dir)
        prompt = ((root if root.is_absolute() else PROJECT_ROOT / root) / "_system"
                  / ("project-round.md" if kind == "round" else "project-check.md")).read_text(encoding="utf-8")
        # only Founder-approved or Founder-written text goes here (6.4); the model's own question never does
        block = task_block(t)
        if kind == "round":
            text = await self._round_text(p, t)
            human = (t["title"], t["what"], t["done_when"], t["owner_words"] or "")
            tools = await round_tools(ctx, ctx.personas.get(who), f"{t['title']}\n{t['what']}\n{t['done_when']}")
            prompt = f"{prompt}\n\n{hint}" if (hint := work_hint(tools, "project_task")) else prompt
        else:
            link = f"\nLinks: {t['result_link']}" if t["result_link"] else ""
            text = wrap_untrusted(f"{t['result_title'] or ''}\n{(t['result_text'] or '')[:20000]}{link}", "project")
            if asked := await self.px.repo.asked(t["id"]):  # the maker's own words: wrapped, never in the trusted block (G1T094-02)
                text += "\n\n" + wrap_untrusted(asked, "project")
            if said := _txt(await self.px.repo.done_note(t["id"]), 4000):
                text += "\n\n" + wrap_untrusted(f"The maker's note to you, not part of the result:\n{said}", "project")
            human, tools = (), ("project_step",)
        return AgentRequest(
            agent_id=who, trigger="project_task", guild_id=p["guild_id"], channel_id=thread, thread_id=thread,
            human_user_id=None, text=text, origin=ctx.surface, human_actor=None, context=[], sink=ctx.sinks.null(),
            human_context=human, tools_override=tools, system_extra=f"{prompt}\n\n{block}", start_tainted=True,
            max_output_tokens=24000 if kind == "round" else 4096, run_id=run_id, timeout_s=420, last_tool="project_step")

    async def _round_text(self, p: dict, t: dict) -> str:
        pieces = [f"Topic: {p['topic']}"]
        found = must_fix(await self.px.repo.lens_rows(t["id"], t["lens_pass"])) if t["lens_pass"] else []
        back = await self.px.repo.last_return(t["id"])
        for label, v in (("Your last note", t["note"]), ("Feedback", t["feedback"]),
                         ("What the check asked for when it returned your result", back if back != t["feedback"] else None),
                         ("Your last result, not accepted yet", t["result_text"]),
                         ("Findings of the reviewers", "\n".join(f"- {LENSES[k][0]} | {f['place']}: {f['problem']} (checked: {f['how']})"
                                                                 for k, fs in found for f in fs))):
            if v:
                pieces.append(f"{label}:\n{v}")
        pieces += [x for x in (await self.px.repo.asked(t["id"]), await self.px.repo.calls(t["id"])) if x]
        if self.px.toolbuild and (tools := await self.px.toolbuild.known(p["thread_id"])):
            pieces.append(f"Tools built for this project:\n{tools}")
        left, needs = ALL, set(json.loads(t["deps"]))
        for d in (x for x in await self.px.repo.tasks(p["id"]) if x["num"] in needs):  # ordered by num: the newest are cut first
            body = d["result_text"] or ""
            take = body[:min(EACH, max(left, 0))]
            left -= len(take)
            pieces.append(f"T{d['num']} {d['title']} ({d['result_link'] or '-'})\n{take}{chr(10) + '[cut]' if len(take) < len(body) else ''}"
                          + (f"\nThe founder said about T{d['num']}:\n{d['owner_words']}" if d["owner_words"] else ""))
        return f"Round {t['rounds'] + 1} of {ROUNDS_MAX}. Tool turns in this round: {self.px.ctx.config.agent_max_tool_rounds}\n\n" + "\n\n".join(wrap_untrusted(x, "project") for x in pieces)

    # ---- 6.6: settle ------------------------------------------------------------------------------------------
    async def settle(self, run_id: str, error: str | None, text: str) -> None:
        px, repo, db = self.px, self.px.repo, self.px.ctx.db
        r = await repo.run(run_id)
        if r and r["kind"] == "lens":  # restart and `_lost` come here too
            return await px.lensflow.settle(run_id, error)
        if not r or r["status"] != "running" or r["kind"] not in ("round", "check") or r["task_id"] is None:
            return
        t = await repo.task(r["task_id"])
        p = await repo.get(t["project_id"]) if t else None
        if not p:
            return
        kind, step = r["kind"], r["step"]
        if step is None and error not in NOT_STARTED and error not in TRANSIENT and kind == "round":
            step = {"action": "continue", "note": _txt(text, 2000)}  # ended without the call: counts as continue
        a = step["action"] if step else None
        want = "running" if kind == "round" else "reviewing"
        takes = lambda t: t["status"] == want and not (kind == "check" and t["lens_open"])  # no check counts during a pass
        extra = lenses = None  # work that needs the network goes before the transaction, and only when the task can still take it
        if takes(t) and a == "propose":
            try:
                extra = await px.outside.propose(t, step)
            except Exception as e:
                px.log("project.state", "ERROR", project=p["id"], task=t["id"], error=type(e).__name__)
                extra = (None, "propose_failed")
        elif takes(t) and a == "need_tool":
            try:
                extra = await px.toolbuild.ask(t, step)
            except Exception as e:
                px.log("project.state", "ERROR", project=p["id"], task=t["id"], error=type(e).__name__)
                extra = (None, "it cannot be built now")
        elif takes(t) and a == "accept":
            # an unreadable switch raises: the run stays `running` and `_lost` settles it again, it is never read as off
            if await px.ctx.settings.get("qa.lenses") == "on":
                lenses = await px.lensflow.next_lenses(t)
            else:
                extra = await self._document(p, t)
        status = "ok" if step else "cut" if error in NOT_STARTED else "failed" if error in TRANSIENT else "ok"
        async with db.transaction() as tx:
            if not await repo.end_run(tx, run_id, status):
                return  # another caller won
            t = await tx.fetchrow("SELECT * FROM project_tasks WHERE id=?1", t["id"])
            tag = await self._apply(tx, t, kind, step, error, extra, lenses) if t and takes(t) else None
        if tag:
            px.log("project.state", project=p["id"], task=t["id"], effect=tag)
        if tag == "note" and (note := _txt(step.get("note") or step.get("why"), 500)):
            await self._say(p, t, f"T{t['num']} R{t['rounds'] + 1}: {esc_card(note, 1500)}")
        elif tag == "tool":
            await self._say(p, t, f"T{t['num']}: a tool is missing; I build it now and go on when it is ready. / "
                                  f"T{t['num']}: ขาดเครื่องมือ กำลังสร้างเอง เสร็จแล้วจะทำงานนี้ต่อ")
        else:
            await self._announce(p, t, tag, extra)
        try:
            await px.cost.notices(p["id"])
        except Exception as e:
            px.log("project.tick_failed", "ERROR", project=p["id"], error=type(e).__name__)
        px.wake()

    # ---- an accepted result: also the close of a QA pass (lensflow) ----------------------------------------------
    async def _document(self, p: dict, t: dict) -> tuple:
        name = f"P-{p['id']} T{t['num']} {t['title']}.md"
        md = mask_secrets(f"# {esc(t['result_title'] or t['title'])}\n\n{esc_model(t['result_text'] or '', 2)}\n")
        return name, md, await self.px.docs.save(p, name, md)

    async def _finish(self, tx, t: dict, extra: tuple, **c) -> str | None:
        """The owner step, or done and promote."""
        repo, tid, link = self.px.repo, t["id"], extra[2]
        if t["step_kind"] == "owner":
            if not await repo.move(tx, tid, ("reviewing",), "waiting_owner", result_link=link, **c):
                return None
            await repo.add_card(tx, t["project_id"], "owner", tid=tid, version=t["version"],
                                payload={"step": t["step_what"], "link": link})
            return "owner"
        if not await repo.move(tx, tid, ("reviewing",), "done", result_link=link, **c):
            return None
        await repo.promote(tx, t["project_id"], t["version"])
        return "done"

    async def _announce(self, p: dict, t: dict, tag: str | None, extra) -> None:
        if tag == "done":
            name, md, link = extra
            words = f"T{t['num']} done: {esc_card(t['title'], 180)} {link or name} / T{t['num']} เสร็จแล้ว: {esc_card(t['title'], 180)} {link or name}"
            await self._say(p, t, words, None if link else (name, md))
        elif tag == "owner" and not extra[2]:  # G2T094-10: Drive is down, the owner still needs the text
            await self._say(p, t, f"T{t['num']}: the prepared document / เอกสารที่เตรียมไว้", extra[:2])

    async def _apply(self, tx, t: dict, kind: str, step: dict | None, err: str | None, extra, lenses=None) -> str | None:
        repo, tid, frm = self.px.repo, t["id"], (("running",) if kind == "round" else ("reviewing",))
        stick = lambda reason, **c: self._stick(tx, t, frm, reason, **c)
        if step is None:
            if err in NOT_STARTED:
                return "cut" if kind == "check" or await repo.move(tx, tid, frm, "ready") else None
            if err in TRANSIENT:
                fails = t["fails"] + 1
                if fails >= FAILS_MAX:
                    return "stuck" if await stick("run_failed", fails=fails, next_at=None) else None
                at = _at(min(60 * 2 ** (fails - 1), 900))
                if kind == "round":
                    return "failed" if await repo.move(tx, tid, frm, "ready", fails=fails, next_at=at) else None
                await tx.execute(f"UPDATE project_tasks SET fails=?2, next_at=?3, updated_at={NOW} WHERE id=?1", tid, fails, at)
                return "failed"
            stale = t["stale"] + 1  # a check without a verdict
            if stale >= STALE_MAX:
                return "stuck" if await stick("check_failed", stale=stale) else None
            await tx.execute(f"UPDATE project_tasks SET stale=?2, updated_at={NOW} WHERE id=?1", tid, stale)
            return "failed"
        a, rounds = step["action"], t["rounds"] + 1
        c = dict(fails=0, next_at=None)
        if kind == "check":
            c["stale"] = 0
            if a == "accept":
                if lenses:
                    return "lenses" if await repo.open_pass(tx, tid, lenses) else None
                return await self._finish(tx, t, extra, **c)
            returns = t["returns"] + 1
            c.update(returns=returns, feedback=_txt(step["note"], 4000))
            if returns >= RETURNS_MAX:
                return "stuck" if await stick("returned_twice", **c) else None
            if t["rounds"] >= ROUNDS_MAX:
                return "stuck" if await stick("round_limit", **c) else None
            return "returned" if await repo.move(tx, tid, frm, "ready", **c) else None
        c.update(rounds=rounds, feedback=None)
        if a == "done":
            return "reviewing" if await repo.move(tx, tid, frm, "reviewing", stale=0, result_title=_txt(step.get("title"), 200) or t["title"],
                                                  result_text=_txt(step["result"], 20000) or "-", **c) else None
        if a == "need_owner":
            if not await repo.move(tx, tid, frm, "waiting_owner", stale=0, note=_txt(step.get("note"), 4000) or t["note"], **c):
                return None
            await repo.add_card(tx, t["project_id"], "question", tid=tid, version=t["version"],
                                payload={"question": _txt(step["question"], 1500)})
            return "asked"
        if a == "propose" and extra[0]:
            if not await repo.move(tx, tid, frm, "waiting_owner", stale=0, **c):
                return None
            await repo.add_card(tx, t["project_id"], "call", tid=tid, version=t["version"], payload=extra[0])
            return "called"
        if a == "need_tool" and extra[0] and rounds < ROUNDS_MAX:
            c.update(note=_txt(step["note"], 4000), stale=0, next_at=extra[0], reason="tool", feedback=LATE)
            return "tool" if await repo.move(tx, tid, frm, "ready", **c) else None
        if a == "need_tool":
            c["feedback"] = _txt(f"No tool: {extra[1] or 'no round is left'}. {LATE}", 4000)
        if a == "propose":
            c["feedback"] = _txt(extra[1], 4000)  # the refusal; `why` is the note (6.6)
        note = _txt(step.get("note") or step.get("why"), 4000)
        c.update(note=note or t["note"], stale=notes.next_stale(t["stale"], t["note"], note))
        reason = "no_progress" if c["stale"] >= STALE_MAX else "round_limit" if rounds >= ROUNDS_MAX else None
        if reason:
            return "stuck" if await stick(reason, **c) else None
        return "note" if await repo.move(tx, tid, frm, "ready", **c) else None

    async def _stick(self, tx, t: dict, frm: tuple, reason: str, **cols) -> dict | None:
        """The one place a limit becomes `stuck`: the move and its single card are one transaction."""
        row = await self.px.repo.move(tx, t["id"], frm, "stuck", reason=reason, **cols)
        if row:
            await self.px.repo.add_card(tx, t["project_id"], "stuck", tid=t["id"], version=t["version"])
            self.px.log("project.stuck", "WARNING", project=t["project_id"], task=t["id"], reason=reason)
        return row

    async def _say(self, p: dict, t: dict, text: str, file: tuple | None = None) -> None:
        s = self.px.surface
        try:
            if file:
                await s.say_file(p["thread_id"], file[0], file[1].encode("utf-8"), text)
            else:
                await s.say(p["thread_id"], mask_secrets(text))
        except Exception as e:
            self.px.log("project.post_failed", "WARNING", project=p["id"], error=type(e).__name__)

    # ---- 6.8: the owner's answer ------------------------------------------------------------------------------
    async def answer(self, cid: str, by: str, text: str) -> str:
        """Only the Founder's words go to owner_words; the model's question stays in feedback, wrapped on the next round (G1T094-02)."""
        px, repo = self.px, self.px.repo
        words = clean_text(hidden(text or "")).strip()[:2000]
        if not words:
            return "empty"
        try:
            async with px.ctx.db.transaction() as tx:
                c = await tx.fetchrow(
                    f"UPDATE project_cards SET status='done', outcome='answered', decided_by=?2, decided_at={NOW},"
                    " payload=json_set(payload, '$.answer', ?3) WHERE id=?1 AND kind='question' AND status='open' RETURNING *", cid, by, words)
                if not c:
                    return "old_card"
                t = await tx.fetchrow("SELECT * FROM project_tasks WHERE id=?1", c["task_id"])
                cols = dict(feedback=_txt(f"You asked the owner: {c['payload'].get('question', '')}", 4000),
                            owner_words=words, stale=0, fails=0, next_at=None)
                if t["rounds"] >= ROUNDS_MAX:
                    row = await self._stick(tx, t, ("waiting_owner",), "round_limit", **cols)
                else:
                    row = await repo.move(tx, t["id"], ("waiting_owner",), "ready", **cols)
                if not row:
                    raise _Abort("bad_state")
        except _Abort as a:
            return a.token
        px.wake()
        return "ok"
