"""Discord side of the project cards (spec 9.12, 10.1 to 10.4): DiscordSurface, the `proj` button handler and its forms.
Model text goes through esc_card; nothing here logs card text; only the approver role can be pinged."""
import asyncio
import io
import json
import re
import secrets
import time
from collections import defaultdict
from decimal import Decimal, InvalidOperation

import discord

from core.approvals.service import is_owner
from core.discord import strings
from core.discord.approver import actor_from_interaction
from core.discord.buttons import build_view, make_custom_id
from core.discord.commands import _deny_log
from core.discord.embeds import build_embed
from core.functions.logs.masking import mask_secrets
from core.projects.lenses import LENSES
from core.projects.render import GATE, IN_LINE, code_lines, esc, esc_card, status_text, usd
from core.projects.rounds import CUT_NOTE, digest
from core.projects.runner import MAX_SERVED

FORMS = frozenset({"changes", "retry", "reject", "budget", "answer", "done"})
NONE = discord.AllowedMentions.none()
SAY_WAITS = (1.0, 4.0)
S, D, P = discord.ButtonStyle.success, discord.ButtonStyle.danger, discord.ButtonStyle.secondary
KEEP = ("Keep the old plan / ใช้แผนเดิม", "keep", P)
BTN = {"approve": [("Approve / อนุมัติ", "approve", S), ("Ask for changes / ขอแก้", "changes", P), ("Cancel / ยกเลิก", "cancel", D)],
       "report": [("Make report / สร้างรายงาน", "make", S), ("Cancel / ยกเลิก", "cancel", D)],
       "budget": [("Add budget / เพิ่มงบ", "budget", S), ("Cancel project / ยกเลิกโปรเจค", "cancel", D)],
       "stuck": [("Try again / ลองใหม่", "retry", S), ("Skip / ข้าม", "skip", P), ("Cancel project / ยกเลิกโปรเจค", "cancel", D)],
       "call": [("Approve / อนุมัติ", "approve", S), ("Reject / ไม่อนุมัติ", "reject", D)],
       "goal": [("Approve / อนุมัติ", "approve", S), ("Reject / ไม่อนุมัติ", "reject", D)],
       "owner": [("Done / เสร็จแล้ว", "done", S)], "question": [("Answer / ตอบ", "answer", S)],
       "unchecked": [("Try again / ลองใหม่", "again", S), ("Accept unchecked / รับงานโดยไม่ตรวจ", "accept", D)]}
TITLE = {"approve": "Report ready: {topic} (P-{id} v{n}) / รายงานพร้อมให้อ่าน",
         "report": "No report for this meeting (P-{id}) / การประชุมนี้ยังไม่มีรายงาน",
         "budget": "Budget used up (P-{id}) / งบหมดแล้ว", "stuck": "Stuck: T{num} {title} (P-{id}) / งานติดอยู่",
         "call": "Approve this action? T{num} (P-{id}) / อนุมัติการทำรายการนี้ไหม",
         "goal": "Code goal to read: T{num} (P-{id}) / โปรดอ่านเป้าหมายงานโค้ด",
         "owner": "Your step: T{num} {title} (P-{id}) / ขั้นตอนของคุณ", "question": "Question: T{num} {title} (P-{id}) / มีคำถาม",
         "unchecked": "Not checked: T{num} {title} (P-{id}) / ยังตรวจไม่ได้"}
SEARCH_OFF = ("Web search is off or blocked; the review of facts needs it. / "
              "ปิดหรือบล็อกการค้นเว็บอยู่ การตรวจข้อเท็จจริงต้องใช้")
STILL_OPEN = "\nStill open / ที่ยังค้าง:\n"
ALL_IN_FILE = "\nAll findings are in the attached file. / ข้อที่พบทั้งหมดอยู่ในไฟล์แนบ"
DIGEST_SHOWN, BODY_MAX = 2500, 4000  # build_embed cuts at 4000 without a word
NO_WORK = "The meeting gave no work to do. / การประชุมนี้ไม่มีงานที่ต้องทำต่อ"
CODE_TITLE = "Code tasks publish on approval / งานโค้ดจะเผยแพร่เมื่ออนุมัติ"
CODE_TAIL = "งานโค้ดแต่ละงานจะ push branch และเผยแพร่ข้อความของงานใน pull request"
STUCK = {"no_progress": ("Three rounds without progress", "สามรอบแล้วไม่คืบหน้า"), "round_limit": ("12 rounds used", "ใช้ครบ 12 รอบแล้ว"),
         "returned_twice": ("The check returned it twice", "ถูกส่งกลับสองครั้ง"), "check_failed": ("The check gave no verdict", "ตรวจแล้วไม่ได้ผลตัดสิน"),
         "run_failed": ("The model service failed 8 times", "บริการโมเดลล้มเหลว 8 ครั้ง"),
         "rejected_twice": ("You rejected it twice", "คุณไม่อนุมัติสองครั้ง"),
         "call_unknown": ("It is not known if the call went out; look in the service", "ไม่รู้ว่ารายการถูกส่งไปหรือไม่ โปรดตรวจในบริการ"),
         "goal_rejected": ("The code goal was rejected", "เป้าหมายงานโค้ดไม่ผ่าน"),
         "goal_too_long": ("The task text and your notes are over 4000 characters; ask for a revised plan",
                           "ข้อความของงานรวมกับโน้ตของคุณยาวเกิน 4000 ตัวอักษร โปรดขอแก้แผน"),
         "code_refused": ("The code task could not start", "เริ่มงานโค้ดไม่ได้"), "code_failed": ("The code task failed", "งานโค้ดล้มเหลว"),
         "code_no_changes": ("The code task changed nothing", "งานโค้ดไม่ได้เปลี่ยนอะไร"),
         "code_cancelled": ("The code task was cancelled", "งานโค้ดถูกยกเลิก"),
         "code_missing": ("The code task record is gone", "ไม่พบข้อมูลงานโค้ด"),
         "pr_closed": ("The pull request was closed without a merge", "pull request ถูกปิดโดยไม่ merge"),
         "ci_red": ("Checks still fail after two fixes", "แก้สองครั้งแล้ว checks ยังไม่ผ่าน"),
         "persona_unavailable": ("No persona can do this now", "ไม่มีผู้รับงานที่พร้อม"),
         "lens_open": ("The reviewers still object after two reworks", "แก้สองครั้งแล้ว ผู้ตรวจยังไม่ผ่าน")}
T = {"ok": "Done. / เรียบร้อย", "not_owner": "Only founders can do this. / เฉพาะ Founder เท่านั้นที่ทำได้",
     "old_card": "This card is old or already decided. / การ์ดนี้เก่าแล้วหรือถูกตัดสินไปแล้ว",
     "unsent": "The service is not reachable. Nothing was sent; press again later. / ติดต่อบริการไม่ได้ ยังไม่ได้ส่งอะไร กดใหม่ภายหลัง",
     "unknown": "It is not known if this went out. Look in the service before you try again. / ไม่รู้ว่ารายการถูกส่งไปหรือไม่ โปรดตรวจในบริการก่อนลองใหม่",
     "plan_stale": "Finished tasks changed since this report. A new version is being written. / งานที่เสร็จเปลี่ยนไปหลังทำรายงาน กำลังเขียนเวอร์ชันใหม่",
     "bad_usd": "Budget must be 1 to 1000 USD. / งบต้องอยู่ระหว่าง 1 ถึง 1000 USD", "not_found": "No such project. / ไม่พบโปรเจคนี้",
     "revise_open": "A new version is open. Approve it or press Keep the old plan. / มีเวอร์ชันใหม่ค้างอยู่ ให้อนุมัติหรือกดใช้แผนเดิม",
     "empty": "Write an answer first. / ยังไม่ได้พิมพ์คำตอบ",
     "disabled": "Projects are not available. / ระบบโปรเจคยังไม่พร้อม"}
T7 = "P-{id} is cancelled. Documents and open pull requests stay. / ยกเลิก P-{id} แล้ว เอกสารและ pull request ที่เปิดไว้ยังอยู่"
# action -> (title, [(label, long, required, max)])
FORM = {"changes": ("Ask for changes / ขอแก้", [("What to change / สิ่งที่ต้องแก้", True, True, 2000), ("Budget in USD / งบ (USD)", False, False, 12)]),
        "retry": ("Try again / ลองใหม่", [("Hint (optional) / คำแนะนำ (ไม่บังคับ)", True, False, 1000)]),
        "reject": ("Reject / ไม่อนุมัติ", [("Reason (optional) / เหตุผล (ไม่บังคับ)", True, False, 500)]),
        "budget": ("Add budget / เพิ่มงบ", [("USD to add / จำนวนที่เพิ่ม (USD)", False, True, 12)]),
        "answer": ("Answer / ตอบ", [("Your answer / คำตอบ", True, True, 2000)]),
        "done": ("Done / เสร็จแล้ว", [("What came out (optional) / ผลที่ได้", True, False, 2000)])}


HINT_NOTE = "For a code task this can appear in the pull request / งานโค้ด: ข้อความนี้อาจแสดงใน pull request"


_PART = re.compile(r"^[ \t]*\(?([ก-ฮ]|[A-Za-z]|\d{1,2})[).][ \t]+", re.M)
NO_ANSWER = "(no answer / ไม่ได้ตอบ)"


def _parts(question: str) -> list[tuple[str, str]]:
    """The parts (ก), (ข) or 1., 2. of a question as (mark, text). [] when it is one question.
    shortcut: a form holds the question and 4 boxes, so 5 parts and more get one box."""
    m = list(_PART.finditer(question))
    marks = [x[1] for x in m]
    if not 2 <= len(m) <= 4 or len(set(marks)) < len(marks):
        return []
    ends = [x.start() for x in m[1:]] + [len(question)]
    return [(x[1], " ".join(question[x.end():e].split())) for x, e in zip(m, ends)]


def _usd(s: str | None) -> int | None:
    """None when empty; -1 when not a number (the services answer bad_usd for anything outside 1 to 1000 USD)."""
    s = (s or "").strip().lstrip("$")
    if not s:
        return None
    try:
        d = Decimal(s)
    except InvalidOperation:
        return -1
    return int(d * 1_000_000) if d.is_finite() and 0 < d <= 1_000_000 else -1  # bounded first: 1e999999 is a number too


def _open_lines(digest: str, room: int) -> tuple[str, bool]:
    """(the digest escaped line by line and cut to `room`, whether anything was cut here)."""
    out: list[str] = []
    for line in digest.split("\n"):
        e = esc_card(line, BODY_MAX * 2)
        if len(e) + 1 > room:
            if room > 2:
                out.append(esc_card(line, room - 1))
            return "\n".join(out), True
        out.append(e)
        room -= len(e) + 1
    return "\n".join(out), False


def _findings_md(rows: list[dict]) -> bytes:
    """Every finding of one pass. Model text: one line per field, masked before the escaping (which would split a key),
    then Markdown escaped, so a masked link shows its address."""
    out = ["# Findings of the reviewers / ข้อที่ผู้ตรวจพบ"]
    for r in rows:
        out += ["", f"## {' / '.join(LENSES[r['lens']])}"]
        for f in r["findings"]:
            place, problem, how = (esc(mask_secrets(" ".join(f[k].split()))) for k in ("place", "problem", "how"))
            out.append(f"- [{f['level']}] {place}: {problem} (checked: {how})")
    return ("\n".join(out) + "\n").encode("utf-8")


# ---- surface ---------------------------------------------------------------------------------------------------
class DiscordSurface:
    def __init__(self, app):
        self.app, self._down = app, 0.0
        self._status = defaultdict(asyncio.Lock)  # per project

    @property
    def px(self):
        return self.app.ctx.projects

    async def _chan(self, cid: int):
        a = self.app
        ch = a.intake.get_channel(int(cid)) or await a.intake.fetch_channel(int(cid))
        if ch is None or not a.gate.channel_ok(ch):
            raise RuntimeError("channel_not_allowed")
        return ch

    def _ping(self, text: str, mention: bool) -> dict:
        rid = self.app.gate.approver_role_id
        if not mention or rid is None:
            return dict(content=mask_secrets(text)[:2000], allowed_mentions=NONE)
        return dict(content=f"<@&{rid}> {mask_secrets(text)}"[:2000],
                    allowed_mentions=discord.AllowedMentions(roles=[discord.Object(id=rid)], users=False, everyone=False, replied_user=False))

    async def _build(self, c: dict, p: dict, t: dict | None):
        """(embeds, [(label, action, style)], (name, bytes) | None). Any failure here means the card is not posted."""
        px, k, pl = self.px, c["kind"], c.get("payload") or {}
        num, tt = (t["num"], esc_card(t["title"], 180)) if t else (0, "")
        revise = p["status"] == "paused" and p.get("pause_reason") in ("revise", "revise_held")
        title = TITLE[k].format(topic=esc_card(p["topic"], 120), id=p["id"], n=c.get("version"), num=num, title=tt)
        btns, file, embeds = list(BTN[k]), None, []
        if k == "approve":
            v = await px.repo.version(p["id"], c["version"])
            plan = json.loads(v["plan"])
            tasks = plan["tasks"]
            outside = sum(1 for x in tasks if x.get("outside") or x.get("kind") == "code")
            link = v.get("doc_link")
            body = (f"{len(tasks)} tasks, budget {usd(v['budget_micro'])}. Outside steps: {outside}. Nothing starts before you approve. "
                    f"The attached file is what runs. " + (f"The Drive document is a copy that others can edit: {link}. " if link else "")
                    + f"Version {v['n']}, code {v['plan_sha256'][:12]}. / {len(tasks)} งาน งบ {usd(v['budget_micro'])} "
                    f"ขั้นตอนที่ออกนอกทีม: {outside} จะยังไม่เริ่มงานจนกว่าคุณอนุมัติ ไฟล์ที่แนบคือสิ่งที่จะถูกทำจริง "
                    + (f"เอกสารใน Drive เป็นสำเนาที่คนอื่นแก้ได้: {link} " if link else "") + f"เวอร์ชัน {v['n']} รหัส {v['plan_sha256'][:12]}")
            if plan.get("budget_named"):
                body += "\nThe budget was named in the meeting. / งบนี้มาจากที่พูดในประชุม"
            if await px.report.no_summary(p["thread_id"]):
                body += ("\nThe meeting has no closing summary; the plan comes from the messages. Read it with care. / "
                         "ประชุมนี้ไม่มีสรุปปิดท้าย แผนจึงมาจากข้อความในประชุม โปรดอ่านให้ละเอียด")
            if not tasks and not plan.get("carried"):  # with finished tasks, approving means: drop the rest and close
                body, btns = NO_WORK, btns[1:]
            elif line := await px.cost.review_text(tasks):
                body += " " + line
            lines = code_lines(tasks)
            if lines:
                embeds.append(build_embed(CODE_TITLE, "\n".join([*lines, CODE_TAIL])))
            file = await px.report.file(p["id"], c["version"])
        elif k == "report":
            body = (f"The meeting ended early or the report could not be written ({esc_card(str(pl.get('token') or ''), 40)}). / "
                    f"การประชุมจบก่อนเวลาหรือเขียนรายงานไม่สำเร็จ ({esc_card(str(pl.get('token') or ''), 40)})")
        elif k == "budget":
            s, b = usd(await px.cost.spent(p["id"])), usd(p["budget_micro"])
            body = f"Spent {s} of {b}. No new round starts. / ใช้ไป {s} จาก {b} จะไม่เริ่มรอบใหม่"
        elif k == "stuck":
            en, th = STUCK.get(t.get("reason"), (esc_card(str(t.get("reason") or ""), 60),) * 2)
            found = t.get("feedback") or ""
            lens = t.get("reason") in ("lens_open", "round_limit") and bool(t.get("lens_pass"))
            rows = await px.repo.lens_rows(t["id"], t["lens_pass"]) if lens else []
            lens = lens and (t["reason"] == "lens_open" or found == digest(rows))  # G2T098-02: a checker's note may only look like the reviewers' digest
            note = esc_card(t.get("note") or "", 500 if lens else 1500)  # the open findings need the room
            body = f"{en}. Last note: {note or '-'}. / {th} บันทึกล่าสุด: {note or '-'}"
            if found and not lens and t.get("reason") in ("returned_twice", "round_limit", "call_unknown", "code_refused", "code_failed"):
                body += f"\nWhat is missing, as the team wrote it / สิ่งที่ยังขาดตามที่ทีมเขียน: {esc_card(found, min(1500, BODY_MAX - len(body) - 100))}"
            if lens:
                shown, cut = _open_lines(found, min(DIGEST_SHOWN, BODY_MAX - len(body) - len(STILL_OPEN) - len(ALL_IN_FILE)))
                body += STILL_OPEN + shown
                if cut or found.endswith(CUT_NOTE) or any(f["level"] != "must_fix" for r in rows for f in r["findings"]):
                    body += ALL_IN_FILE
                    file = ("findings.md", _findings_md(rows))
        elif k == "call":
            sv, tl, cl = esc_card(pl["service"], 60), esc_card(pl["tool"], 100), esc_card(pl["cls"], 30)
            ak, sh = esc_card(pl["asker"], 60), str(pl["args_sha256"])[:12]
            body = (f"{ak} asks for {sv}.{tl} ({cl}). Praw will make exactly the call in args.json. Code {sh}. This request was written "
                    f"after reading outside content; check the arguments. / {ak} ขอเรียก {sv}.{tl} ({cl}) Praw จะเรียกตาม args.json "
                    f"ทุกตัวอักษร รหัส {sh} คำขอนี้เขียนหลังอ่านข้อมูลภายนอก โปรดตรวจค่าที่ส่ง")
            if not pl.get("planned", True):
                body += "\nNot in the approved plan. / ไม่มีในแผนที่อนุมัติ"
            body += f"\nReason written by the model, not checked / เหตุผลที่โมเดลเขียนเอง ยังไม่ได้ตรวจ: {esc_card(pl.get('why') or '', 2000)}"
            file = ("args.json", json.dumps(pl["args"], indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8"))
        elif k == "goal":
            rp = esc_card(t.get("repo") or "", 100)
            body = (f"The goal includes results of earlier tasks and leaves the team when pushed to {rp}. Read goal.txt. / "
                    f"เป้าหมายนี้มีผลงานก่อนหน้ารวมอยู่ และจะออกนอกทีมเมื่อส่งขึ้น {rp} โปรดอ่าน goal.txt")
            file = ("goal.txt", pl["goal"].encode("utf-8"))
        elif k == "owner":
            st, link = esc_card(t.get("step_what") or "", 600), pl.get("link") or t.get("result_link") or ""
            body = (f"{st}. Prepared: {esc_card(link, 400)}. Press Done when you have done it. / "
                    f"{st} เตรียมไว้แล้ว: {esc_card(link, 400)} กดเสร็จแล้วเมื่อทำเรียบร้อย")
        elif k == "unchecked":
            en, th = (", ".join(LENSES[x][i] for x in pl["lenses"]) for i in (0, 1))
            body = (f"The work passed the first check, but these reviews could not run after 3 tries: {en}. "
                    f"Try again, or accept the result without them. / งานผ่านการตรวจแรกแล้ว แต่การตรวจด้านนี้ทำไม่สำเร็จหลังลอง 3 ครั้ง: "
                    f"{th} จะลองใหม่หรือรับงานโดยไม่ตรวจก็ได้" + (f"\n{SEARCH_OFF}" if pl.get("search_off") else ""))
        else:  # question
            body = _open_lines(str(pl.get("question") or ""), 3000)[0]
        if revise and k in ("approve", "report"):
            btns.append(KEEP)
        if file is not None and not file[1]:
            raise ValueError("empty_file")
        return [build_embed(title, body), *embeds], btns, file

    async def post_card(self, card: dict) -> int:
        px = self.px
        p = await px.repo.get(card["project_id"])
        t = await px.repo.task(card["task_id"]) if card.get("task_id") else None
        ch = await self._chan(p["thread_id"])
        embeds, btns, file = await self._build(card, p, t)
        kw = self._ping("", True)
        kw["content"] = kw["content"].strip() or None
        kw.update(nonce=str(card["id"]).replace("-", "")[:25], enforce_nonce=True)  # the next tick posts again after a lost reply
        if btns:
            kw["view"] = build_view([(lb, make_custom_id("proj", act, card["id"]), None, st) for lb, act, st in btns])
        if file:
            kw["file"] = discord.File(io.BytesIO(file[1]), filename=file[0])
        return (await ch.send(embeds=embeds, **kw)).id

    async def close_card(self, card: dict) -> None:
        """Best effort. The row given is from before the database closed it: read it again for the outcome."""
        try:
            c = await self.px.repo.card(card["id"]) or card
            if not c.get("message_id"):
                return
            p = await self.px.repo.get(c["project_id"])
            by = c.get("decided_by") or ""
            who = f" by <@{by.split(':', 1)[1]}>" if by.startswith("discord:") else ""
            m = (await self._chan(p["thread_id"])).get_partial_message(c["message_id"])
            await m.edit(content=f"{c.get('outcome') or c['status']}{who}", view=None, allowed_mentions=NONE)
        except Exception as e:  # noqa: BLE001
            self.app.log.write_log("projects", "project.card_close_failed", "WARNING", card=card.get("id"), error=type(e).__name__)

    async def status(self, project_id: int) -> None:
        async with self._status[project_id]:  # a click and the runner ask at once: without this each posts its own first message
            await self._status_now(project_id)

    async def _status_now(self, project_id: int) -> None:
        px = self.px
        try:
            p = await px.repo.get(project_id)
            if not p:
                return
            tasks = await px.repo.tasks(project_id, p.get("version"))
            gate = await px.cost.can_start(p, "round") if p["status"] == "active" else None
            wait = GATE.get(gate, gate) if gate else None
            ready = [x for x in tasks if x["status"] == "ready"]
            if not gate and p["status"] == "active" and ready and not any(x["status"] == "running" for x in tasks):
                others = await px.ctx.db.fetchval("SELECT count(*) FROM projects WHERE status='active' AND id<>?1", project_id)
                # a code task can also stand behind another one's open pull request; any other ready task is about to start
                wait = IN_LINE if others >= MAX_SERVED or any(x["kind"] == "code" for x in ready) else None
            e = build_embed(f"P-{p['id']}", status_text(p, tasks, await px.cost.spent(project_id), wait))
            ch = await self._chan(p["thread_id"])
            if p.get("status_message_id"):
                try:
                    await ch.get_partial_message(p["status_message_id"]).edit(embed=e, allowed_mentions=NONE)
                    return
                except discord.NotFound:
                    pass
            m = await ch.send(embed=e, allowed_mentions=NONE)
            await px.ctx.db.execute("UPDATE projects SET status_message_id=?2 WHERE id=?1", project_id, m.id)
        except Exception as e:  # noqa: BLE001
            self.app.log.write_log("projects", "project.status_failed", "WARNING", project=project_id, error=type(e).__name__)

    async def _send(self, thread_id: int, make) -> bool | None:
        """Three tries: a notice is said once, so one lost connection must not swallow it.
        False: not posted, the caller may try later. None: this room cannot be reached."""
        nonce = secrets.token_hex(12)  # a lost reply must not post the notice twice
        for wait in (*(SAY_WAITS if time.monotonic() >= self._down else ()), None):  # during an outage: one try, no waiting
            try:
                await (await self._chan(thread_id)).send(**make(), nonce=nonce, enforce_nonce=True)
                return True
            except Exception as e:  # noqa: BLE001
                self.app.log.write_log("projects", "project.say_failed", "WARNING", thread=thread_id, error=type(e).__name__)
                if isinstance(e, (discord.Forbidden, discord.NotFound, RuntimeError)):
                    return None  # no access: trying again changes nothing
                if wait is None:
                    self._down = time.monotonic() + 300
                    return False
                await asyncio.sleep(wait)

    async def say(self, thread_id: int, text: str, mention: bool = False) -> bool:
        return await self._send(thread_id, lambda: dict(suppress_embeds=True, **self._ping(text, mention)))  # G2T094-01: no link preview, the note is model text

    async def say_file(self, thread_id: int, name: str, data: bytes, text: str) -> bool:
        return await self._send(thread_id, lambda: dict(file=discord.File(io.BytesIO(data), filename=name), suppress_embeds=True,
                                                        **self._ping(text, False)))


# ---- clicks ----------------------------------------------------------------------------------------------------
async def cancel_project(px, pid: int, by: str) -> list[str] | None:
    """The one way to cancel (button and /project cancel): runs, code jobs and open cards end. None: not possible now;
    else the pull requests that stay open."""
    open_cards = await px.ctx.db.fetch("SELECT * FROM project_cards WHERE project_id=?1 AND status='open' AND message_id IS NOT NULL", pid)
    codes = await px.repo.cancel(pid, by)
    if codes is None:
        return None
    px.runner.stop_project(pid)
    if codes:
        await px.codewatch.cancel(codes)
    if px.surface:
        for oc in open_cards:
            await px.surface.close_card(oc)
        await px.surface.say((await px.repo.get(pid))["thread_id"], T7.format(id=pid))
        await px.surface.status(pid)
    px.wake()
    return [f"T{t['num']} {t['pr_url']}" for t in await px.repo.tasks(pid) if t["pr_url"] and t["status"] != "done"]


async def _cancel(px, c, by, *_):
    return "bad_state" if await cancel_project(px, c["project_id"], by) is None else "ok"


async def _approve(px, c, by, *_):
    tok = (await px.repo.approve(c["id"], by))[0]
    if tok == "ok" and (codes := await px.repo.orphan_code()):  # G2T094-02: code jobs of the version this one replaces
        await px.codewatch.cancel(codes)
    return tok


async def _keep(px, c, by, *_):
    return await px.report.keep(c["project_id"], by)


_ACTIONS = {
    ("approve", "approve"): _approve, ("approve", "cancel"): _cancel, ("approve", "keep"): _keep,
    ("approve", "changes"): lambda px, c, by, w, u: px.report.change(c["id"], by, w or "", _usd(u)),
    ("report", "make"): lambda px, c, by, *_: px.report.make(c["id"], by), ("report", "cancel"): _cancel, ("report", "keep"): _keep,
    ("budget", "budget"): lambda px, c, by, u, *_: px.cost.add_budget(c["id"], by, _usd(u) if _usd(u) is not None else -1),
    ("budget", "cancel"): _cancel,
    ("stuck", "retry"): lambda px, c, by, h, *_: px.repo.retry(c["id"], by, h or ""),
    ("stuck", "skip"): lambda px, c, by, *_: px.repo.skip(c["id"], by), ("stuck", "cancel"): _cancel,
    ("call", "approve"): lambda px, c, by, *_: px.outside.approve(c["id"], by),
    ("call", "reject"): lambda px, c, by, r, *_: px.outside.reject(c["id"], by, r or ""),
    ("goal", "approve"): lambda px, c, by, *_: px.codewatch.goal_decide(c["id"], by, True),
    ("goal", "reject"): lambda px, c, by, r, *_: px.codewatch.goal_decide(c["id"], by, False, r or ""),
    ("owner", "done"): lambda px, c, by, w, *_: px.outside.owner_done(c["id"], by, w or ""),
    ("question", "answer"): lambda px, c, by, a, *_: px.rounds.answer(c["id"], by, a or ""),
    ("unchecked", "again"): lambda px, c, by, *_: px.repo.again(c["id"], by),
    ("unchecked", "accept"): lambda px, c, by, *_: px.repo.waive(c["id"], by),
}


async def _text(px, tok: str, c: dict) -> str:
    if tok == "bad_state":
        p = await px.repo.get(c["project_id"])
        return f"Not possible while P-{c['project_id']} is {p['status'] if p else '?'}. / ทำไม่ได้ในสถานะ {p['status'] if p else '?'}"
    return T.get(tok) or strings.INTERNAL_ERROR


async def _run(app, interaction, action: str, cid: str, f1=None, f2=None) -> None:
    """Every click and every form submit passes here: actor, then is_owner now, then the service. Answers ephemerally."""
    async def say(text):
        await interaction.followup.send(text, ephemeral=True, allowed_mentions=NONE)
    actor = actor_from_interaction(app, interaction)
    if actor is None or not await is_owner(app.cfg, app.ctx.approver_policy, actor):
        _deny_log(app, f"project_{action}", actor, "origin" if actor is None else "not_owner")
        return await say(T["not_owner"])
    px = getattr(app.ctx, "projects", None)
    if px is None:
        return await say(T["disabled"])
    c = await px.repo.card(cid)
    fn = _ACTIONS.get((c["kind"], action)) if c and c["status"] == "open" else None  # G2T094-05: a decided card does nothing
    if fn is None:
        return await say(T["old_card"])
    tok = await fn(px, c, actor.ref, f1, f2)
    if tok in ("ok", "unknown"):  # both decided the card
        px.wake()
        if px.surface and action != "cancel":
            await px.surface.close_card(c)
            await px.surface.status(c["project_id"])
    elif tok not in T and tok != "bad_state":
        app.log.write_log("projects", "project.unknown_token", "WARNING", kind=c["kind"], action=action)
    await say(await _text(px, tok, c))


class _Form(discord.ui.Modal):
    """The hint of a code task becomes part of its goal, which the pull request shows (G2T094-07)."""
    def __init__(self, app, action: str, cid: str):
        title, fields = FORM[action]
        super().__init__(title=title[:45])
        self.app, self.action, self.cid = app, action, cid
        for label, long, req, mx in fields:
            self.add_item(discord.ui.InputText(label=label[:45], style=discord.InputTextStyle.paragraph if long else discord.InputTextStyle.short,
                                               required=req, max_length=mx, placeholder=HINT_NOTE if action in ("retry", "reject") else None))

    async def callback(self, interaction):
        await _submit(self.app, interaction, self.action, self.cid, *[ch.value or "" for ch in self.children])


class _AnswerForm(discord.ui.DesignerModal):
    """The whole question on top, then one box for each of its parts. Only the marks go with the founder's words, never the
    question: the answer is trusted text (G1T094-02)."""
    def __init__(self, app, cid: str, question: str):
        super().__init__(discord.ui.TextDisplay(_open_lines(question, 3500)[0]), title=FORM["answer"][0])
        self.app, self.cid, self.boxes = app, cid, []
        parts = _parts(question)
        room = 2000 // len(parts) - 35 if parts else 2000  # rounds.answer keeps 2000 in all
        for mark, text in parts or [(None, None)]:
            box = discord.ui.InputText(style=discord.InputTextStyle.paragraph, required=not parts, max_length=room)
            self.boxes.append((mark, box))
            self.add_item(discord.ui.Label(f"({mark})" if mark else FORM["answer"][1][0][0], box,
                                           description=mask_secrets(text)[:95] or None if mark else None))

    async def callback(self, interaction):
        got = [(mark, (box.value or "").strip()) for mark, box in self.boxes]
        text = "\n".join(f"({m}) {v or NO_ANSWER}" if m else v for m, v in got) if any(v for _, v in got) else ""
        await _submit(self.app, interaction, "answer", self.cid, text)


async def _submit(app, interaction, action: str, cid: str, *values) -> None:
    await interaction.response.defer(ephemeral=True)
    try:
        await _run(app, interaction, action, cid, *values)
    except Exception as e:  # noqa: BLE001
        app.log.write_log("projects", "project.form_failed", "ERROR", action=action, error=type(e).__name__)
        try:
            await interaction.followup.send(strings.INTERNAL_ERROR, ephemeral=True)
        except Exception:  # noqa: BLE001
            pass


def make_unhide(app):
    """Anyone with Manage Messages can close the box of a card with one wrong click, and then nobody sees what the buttons
    decide. An open card shows its box again."""
    async def on_edit(ev) -> None:
        if not int((ev.data or {}).get("flags") or 0) & 4:  # SUPPRESS_EMBEDS
            return
        c = await app.ctx.projects.repo.open_card_at(ev.message_id)
        if c:
            p = await app.ctx.projects.repo.get(c["project_id"])
            ch = await app.ctx.projects.surface._chan(p["thread_id"])
            await ch.get_partial_message(ev.message_id).edit(suppress=False, allowed_mentions=NONE)
    return on_edit


def make_project_handler(app):
    async def handler(interaction, action: str, cid: str) -> None:
        if action in FORMS:  # not deferred (spec X6); the submit is the check that counts
            px = getattr(app.ctx, "projects", None)
            c = await px.repo.card(cid) if px and action == "answer" else None
            q = str((c["payload"] or {}).get("question") or "").strip() if c else ""
            await interaction.response.send_modal(_AnswerForm(app, cid, q) if q else _Form(app, action, cid))
        else:
            await _run(app, interaction, action, cid)
    return handler
