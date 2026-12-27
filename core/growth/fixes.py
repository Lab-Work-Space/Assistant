"""TASK-099 (spec 3, 4, 5): FixService. Takes the log signals, groups them, settles the known ones by rule and has Phupha sort
the rest (status "new"). Spec 6: Tek states the cause of a fault, one code task fixes it, and its end is followed.
Spec 10: the fix is followed from its pull request to live and watched; a bad one stops fixing and is reverted once.
Everything it logs is a "fix.*" event, which on_signal drops."""
import asyncio
import json
import os
import posixpath
import re
import threading
import uuid
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from core.agents.untrusted import wrap_untrusted
from core.config import PROJECT_ROOT
from core.code import git as G
from core.functions.logs.masking import mask_secrets
from core.growth import fix_rules as R
from core.interfaces import AgentRequest
from core.projects.render import esc_card

SWITCH = "fixes.enabled"
TICK_S = 30
RETENTION_DAYS = 90
_NAMED = ("tool", "provider", "service")
_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
_PLACES = ("SELECT count(*) FROM fix_groups WHERE system=?1 AND event=?2 AND token NOT IN ('other','other.settled') "
           "AND (settled_by IS 'rule')=?3")
_FIND = "SELECT id, lines, site FROM fix_groups WHERE system=?1 AND event=?2 AND token=?3"

TRIAGE_HOUR_MAX = 6
FIX_DAY_MAX, ATTEMPTS_MAX, FOUNDER_OPEN_MAX = 5, 2, 2  # spec 11.1
WINDOW_S = 1800  # the slot stays held this long after a fix is deployed
NO_TRY_S = 1800  # wait after a refusal that is not about the fault
# spec 3: something holds the one fix slot against group ?1; ?2 is now minus WINDOW_S
SLOT_HELD = (
    "SELECT 1 FROM fix_groups g WHERE g.id != ?1 AND (g.status IN ('cause','building','review') OR (g.status='merged' AND NOT EXISTS "
    "(SELECT 1 FROM code_tasks c WHERE c.code=g.code AND c.deploy='manual_required')) OR (g.status='pr' AND EXISTS "
    "(SELECT 1 FROM fix_tasks t WHERE t.code=g.code AND t.founder=0))) "
    "UNION ALL SELECT 1 FROM fix_tasks WHERE deployed_at > ?2 "
    "UNION ALL SELECT 1 WHERE (SELECT count(*) FROM fix_groups g JOIN fix_tasks t ON t.code=g.code WHERE g.id != ?1 AND g.status='pr' AND t.founder=1) "
    f">= {FOUNDER_OPEN_MAX} LIMIT 1")
RECUR_S = 604800  # spec 10.2: the same key this long after the deploy is a recurrence
WATCH_TRIES = 5  # ticks in which one signal may fail to be judged, for example on a locked database
CI_ASK_S, LIVE_ASK_S = 120, 3600  # between two reads of the CI of an open fix PR; of a hand deploy
BUDGET_MICRO = 5_000_000
TRIES_MAX, WAITS = 3, (60, 300)  # spec 5.3: failed runs; a reply off the pattern gets one more run
EXCERPT_MAX = 16_000
_REPLY = re.compile(r"(fault|outside|setting|notice): ([^\r\n]{5,300})")
_CAUSE = re.compile(r"files: ([^\r\n]+)\r?\ncause: ([^\r\n]{10,300})")
_VERDICT = re.compile(r"(accept|return): ([^\r\n]{5,400})")  # spec 8.2; anything else is never an accept
# spec 8.2: role -> (persona, prompt, fix_tasks column); Qew first, then Anan
_REVIEWERS = {"qa": ("qin", "fix-review-qa.md", "qa"), "security": ("anan", "fix-review-security.md", "sec")}
DIFF_MAX = 60_000
MISSING_S = 86400  # a reviewer missing this long parks the group
_PATH = re.compile(r"[A-Za-z0-9_./-]{1,120}")
_VALUE = re.compile(r" [A-Za-z_]\w{0,30}=(\S+)")
_WORKER = "=== WORKER ==="  # fix-task.md: Tek's part above, the worker's part below
_OPEN = "พบข้อผิดพลาดใหม่ในระบบ FG-{id}: {system} {event} ({token}) เกิดแล้ว {hits} ครั้ง ทีม IT กำลังดูอยู่"
_SAID = {"fault": ("triage", "ภูผาตรวจแล้ว: เป็นข้อผิดพลาดของโค้ด {}"),
         "setting": ("setting", "ภูผาตรวจแล้ว: ต้องแก้ที่การตั้งค่า ไม่ใช่โค้ด สิ่งที่ต้องเปลี่ยน: {}")}
_PARKED = "FG-{id} พักไว้ให้ Founder ดู เหตุผล: {why} สั่งให้ลองใหม่ได้ด้วย /fix retry id:{id}"
_WHY = {"triage_failed": "เรียกโมเดลไม่สำเร็จ", "triage_unclear": "ผลตรวจไม่ชัดเจน",
        **dict.fromkeys(("no_cause", "cause_unclear", "cause_failed"), "หาสาเหตุไม่ได้"),
        "attempts_used": "แก้ครบ 2 ครั้งแล้วยังไม่สำเร็จ", "secret_found": "พบค่าที่เหมือนความลับในงาน ถ้าเป็นของจริงให้เปลี่ยนค่าทันที",
        "cancelled": "งานถูกยกเลิก", "rejected": "ผู้ตรวจไม่ผ่านสองครั้ง", "review_failed": "ตรวจงานไม่สำเร็จ",
        "diff_unreadable": "การแก้ใหญ่เกินกว่าจะตรวจได้", "pr_closed": "PR ถูกปิดโดยไม่ merge"}
_BACK = "ผู้ตรวจส่งงานกลับไปแก้: {}"
_PR = "เปิด PR #{n} แล้ว มีเทสต์ที่จับข้อผิดพลาดนี้ได้ และผ่านการตรวจของคิวกับอนันต์: {url}"
_FOUNDER = "PR #{n} รอ Founder ตรวจและ merge บน GitHub"
_AUTO = "PR #{n} จะ merge เองเมื่อ CI ผ่าน"
VERDICT_S, AUTO_S = 1800, 7200  # spec 9.4: how long after the push an automatic PR may stay without a verdict, or unmerged
_GUARDED_PR = "PR #{n} แตะส่วนที่คุ้มครองไว้ ต้องให้ Founder ตรวจและ merge: {url}"
_GUARDED = "FG-{id} ต้องแก้ในส่วนที่คุ้มครองไว้ ทีมจึงไม่แก้เอง สาเหตุที่พบ: {cause} ไฟล์: {files}"
_CAUSE_SAID = "เทคพบสาเหตุ: {} กำลังแก้ (ครั้งที่ {} จาก 2)"
_CODE_OFF = "พบข้อผิดพลาดที่ต้องแก้โค้ด แต่ code.enabled หรือ code.self_enabled ปิดอยู่ งานจึงรอ"
_NO_PERSONA = "{name} ไม่พร้อมทำงาน งานแก้ข้อผิดพลาดจึงรออยู่"
# spec 10.4: the first reason stays; a row that is missing is put back
_STOP = ("INSERT INTO fix_state (id, stopped, reason, group_id, actor) VALUES (1, 1, ?1, ?2, ?3) "
         "ON CONFLICT (id) DO UPDATE SET stopped=1, reason=excluded.reason, group_id=excluded.group_id, actor=excluded.actor, "
         f"at={_NOW} WHERE fix_state.stopped=0 RETURNING 1")
_RESUME = ("INSERT INTO fix_state (id, stopped, actor) VALUES (1, 0, ?1) "
           "ON CONFLICT (id) DO UPDATE SET stopped=0, reason=NULL, group_id=NULL, actor=excluded.actor, "
           f"at={_NOW} WHERE fix_state.stopped=1 RETURNING 1")
_AUDIT_STOP = ("INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor) "
               "VALUES ('code','fix','set','fix.stopped','0','1','cli:system')")
_PARK_AS = {"recurred": "recurred", "new_error": "regressed", "rolled_back": "rolled_back", "ci_failed": "ci_failed", "not_live": "not_live"}
_REVERTED = "('recurred','regressed','rolled_back','ci_failed')"  # the park reasons of 10.4 that get a revert
_STOP_TH = {"recurred": "ข้อผิดพลาดเดิมกลับมาภายใน 7 วัน", "new_error": "มีข้อผิดพลาดใหม่ภายใน 30 นาทีหลังอัปเดต",
            "rolled_back": "ระบบย้อนเวอร์ชันหลังอัปเดต", "ci_failed": "CI บน master ไม่ผ่าน", "not_live": "แก้แล้วแต่ไม่ขึ้นระบบ"}
_STOPPED = "หยุดการแก้อัตโนมัติแล้ว เหตุผล: {why} (FG-{id}) เปิดใหม่ได้ด้วย /fix resume"
_STOPPED_ONLY = ("หยุดการแก้อัตโนมัติแล้ว เหตุผล: {why} (FG-{id}) ข้อผิดพลาดใหม่ไม่ได้ชี้ไปที่โค้ดของระบบ จึงไม่ได้ย้อนโค้ด "
                 "การแก้นี้ยังใช้งานอยู่ เปิดใหม่ได้ด้วย /fix resume")
_MERGED = "PR #{n} merge แล้ว รอระบบอัปเดต"
_MANUAL = "PR #{n} merge แล้ว แต่ต้องให้คนติดตั้งบนเซิร์ฟเวอร์เอง"
_LIVE = "FG-{id} แก้เสร็จและใช้งานจริงแล้ว: {cause} (PR #{n})"
_REVERT = "เปิด PR #{n} เพื่อย้อนการแก้ของ FG-{id} แล้ว: {url}"
_REVERT_FOUNDER = "PR #{n} ที่ย้อนการแก้ รอ Founder merge"
_REVERT_HAND = "ย้อนการแก้ของ FG-{id} เองไม่ได้ ({token}) โปรดย้อน commit {sha7} ด้วยมือ"
_CI_RED = "- the checks (CI) of the pull request fail. Find the cause and fix it. Do not weaken, skip or delete tests."
# the rows of one role in the current round: those after the last one that gave a result or parked the group
_ROUND = ("SELECT count(*) FROM fix_runs WHERE group_id=?1 AND role=?3 AND status=?2 AND rowid > COALESCE((SELECT max(rowid) "
          "FROM fix_runs WHERE group_id=?1 AND role=?3 AND (status='ok' OR error IN (?3 || '_failed', ?3 || '_unclear'))), 0)")


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def _shift(at: str, seconds: int) -> str:
    return _iso(datetime.strptime(at, "%Y-%m-%dT%H:%M:%S.%fZ") + timedelta(seconds=seconds))


def _source_lines(rel: str) -> list | None:
    """The lines of a .py file under core/ or tools/ of the running checkout; no link anywhere in its path."""
    if not rel.endswith(".py") or rel.split("/")[0] not in ("core", "tools") or posixpath.normpath(rel) != rel:
        return None
    path = os.path.join(os.path.realpath(PROJECT_ROOT), rel)
    if os.path.realpath(path) != path or not os.path.isfile(path):
        return None
    try:
        return Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None


def excerpts(site: list, event: str) -> str:
    """Spec 5.2: 15 lines each way of every frame; without frames, up to 3 places of the quoted event, 12 lines each way."""
    spots = [(f["file"], f["line"], 15) for f in site]
    if not site:
        quoted = (f'"{event}"', f"'{event}'")
        for p in sorted(Path(PROJECT_ROOT, "core").rglob("*.py")):
            rel = p.relative_to(PROJECT_ROOT).as_posix()
            spots += [(rel, n, 12) for n, line in enumerate(_source_lines(rel) or (), 1) if any(q in line for q in quoted)]
            if len(spots) >= 3:
                break
        del spots[3:]
    out = []
    for rel, n, around in spots:
        if lines := _source_lines(rel):
            lo, hi = max(1, n - around), min(len(lines), n + around)
            out.append(f"# {rel}:{lo}-{hi}\n" + "\n".join(lines[lo - 1:hi]))
    return "\n\n".join(out)[:EXCERPT_MAX]


def log_values(lines: list) -> list:
    """Spec 6.2 (G1T099-16): the field values of the stored lines that no line of a fix may copy."""
    return sorted({v for line in lines for v in _VALUE.findall(line) if len(v) >= 8 and v != "<text>"})


def cause_of(reply: str) -> tuple[list, str] | None:
    """Spec 6.1: (files, cause) of Tek's two lines; [] for "none"; None when the reply is off the pattern."""
    m = _CAUSE.fullmatch(reply.strip())
    if not m:
        return None
    files = [] if m[1].strip() == "none" else [p.strip() for p in m[1].split(",")]
    if len(files) > 4 or not all(_PATH.fullmatch(p) and os.path.isfile(os.path.join(PROJECT_ROOT, p)) for p in files):
        return None
    return files, m[2]


def _wrap(text: str, source: str) -> str:
    # the engine wraps the whole message again and escapes every "<": content keeps none, so only the host's edges read as edges
    return wrap_untrusted(re.sub("[<＜﹤]", "‹", re.sub("&(?=lt;)", "&amp;", text, flags=re.I)), source)


async def _post(tx, key: str, group_id, place: str, text: str, ping: bool = False) -> None:
    """One row of fix_posts (spec 15.1), sent by FixSurface; a key is posted once."""
    await tx.execute("INSERT INTO fix_posts (key, group_id, place, text, ping, nonce) VALUES (?1,?2,?3,?4,?5,?6) "
                     "ON CONFLICT (key) DO NOTHING", key, group_id, place, text[:1800], int(ping), uuid.uuid4().hex[:24])


async def revert_pending(tx, group_id) -> bool:
    """True while a bad fix of the group still owes its revert, so the group must stay parked (`_reverts` finds it by park_reason):
    until its revert PR exists, the merge turned out to be reverted already, or the "by hand" ping is written."""
    return bool(await tx.fetchval(
        "SELECT 1 FROM fix_groups g JOIN code_tasks c ON c.code=g.code JOIN fix_tasks bad ON bad.code=g.code "
        f"WHERE g.id=?1 AND g.status='parked' AND g.park_reason IN {_REVERTED} AND c.merge_sha IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM fix_posts p WHERE p.key = g.id || ':revert_hand:' || bad.seq) "
        "AND NOT EXISTS (SELECT 1 FROM fix_tasks t JOIN code_tasks r ON r.code=t.code WHERE t.reverts=c.merge_sha "
        "AND (t.state='done' OR r.pr_number IS NOT NULL))", group_id))


async def _strip(svc) -> None:
    """Spec 9.3: a stop reaches the open PRs at once."""
    if getattr(svc.ctx, "code", None) is None:
        return
    try:
        await svc.ctx.code.strip_fix_markers()
    except Exception as e:  # the stop stands; the watcher strips within 120 s
        svc._log("fix.tick_failed", "WARNING", error=type(e).__name__)


class FixService:
    def __init__(self, ctx):
        self.ctx = ctx
        self.own_runs: set = set()  # run ids of this service's own model runs; their log lines are not signals
        self._buf: deque = deque(maxlen=R.BUFFER_MAX)  # shortcut: up to one tick of counts is lost on a crash, store at once if counts ever matter
        self._seen: OrderedDict = OrderedDict()
        self._lock, self._tick_lock = threading.RLock(), asyncio.Lock()  # RLock: a collection inside the lock can log an error
        self._wake = asyncio.Event()
        self._loop = self._task = None
        self.surface = self._posting = None  # FixSurface, set by register_fix_commands
        self._busy: set = set()  # model runs in progress: one at a time, beside the tick
        self.now = lambda: datetime.now(timezone.utc)
        self.started = self.now()  # the start of this process: deployed_at of what it finds running (spec X-6)
        # key -> first time seen by this process; the same for keys that were a new fault then. A fix is marked live some time
        # after the start, and its windows are judged again from these (start-up errors)
        self._first: dict = {}
        self._new: dict = {}
        self._again: list = []  # (signal, try): the watch failed on it
        self._asked: dict = {}  # group id -> not before (reads of CI and of a hand deploy)
        self._refused: dict = {}  # merge sha -> (count, token) of revert refusals that left no row

    def _log(self, event, level="INFO", **f):
        self.ctx.log.write_log("fixes", event, level, **f)

    # ---- the hook (any thread: never blocks, never raises, never logs)
    def on_signal(self, sig) -> None:
        try:
            if sig.event.startswith("fix.") or sig.fields.get("run") in self.own_runs:
                return
            fields = {k: "<text>" if k in _NAMED and v != "<text>" and not self._registered(k, v) else v
                      for k, v in sig.fields.items() if k != "run"}
            sig = sig._replace(fields=fields)
            key = R.key_of(sig)
            with self._lock:
                self._buf.append(sig)
                fresh = key not in self._seen
                if fresh:
                    self._seen[key] = None
                    if len(self._seen) > R.BUFFER_MAX:
                        self._seen.popitem(last=False)
            if fresh and self._loop is not None:
                self._loop.call_soon_threadsafe(self._wake.set)
        except Exception:
            pass

    def _registered(self, name, value) -> bool:
        """Spec 4.1: a model or another server chooses these names, so only one known to this process is kept."""
        ctx = self.ctx
        if name == "tool":
            return ctx.tools is not None and value in ctx.tools._tools and value not in getattr(ctx.mcp, "_specs", ())
        if name == "provider":
            return value in ctx.providers or value == getattr(ctx.config, "stt_provider", None)
        return ctx.mcp is not None and ctx.mcp.host.config(value) is not None

    # ---- the runner
    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        if self._task is None:  # first start of the process: a run still "running" died with the last one and uses no try
            await self.ctx.db.execute("UPDATE fix_runs SET status='cut' WHERE status='running'")
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._run())

    async def _run(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log("fix.tick_failed", "WARNING", error=type(e).__name__)
            if self.surface is not None and (self._posting is None or self._posting.done()):
                self._posting = asyncio.ensure_future(self.surface.drain())  # not awaited: no state waits for a post
            try:
                await asyncio.wait_for(self._wake.wait(), TICK_S)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def tick(self) -> None:
        async with self._tick_lock:
            with self._lock:
                signals = list(self._buf)
                self._buf.clear()
            # the watch of spec 10.2 reads `signals` here, before intake, whether the switch is on or off
            todo, self._again, signals = self._again + [(s, 1) for s in sorted(signals, key=lambda s: s.at)], [], []
            for s, n in todo:
                try:
                    await self._watch(s)
                except Exception as e:  # "fix." events are no signals: the watch cannot stop fixing by failing
                    self._log("fix.tick_failed", "WARNING", error=type(e).__name__)
                    if n < WATCH_TRIES:  # judged again next tick; intake waits, because its row would make a new error look known
                        self._again.append((s, n + 1))
                        continue
                signals.append(s)
            if signals and await self.ctx.settings.self_enabled(SWITCH):
                await self._intake(signals)
            await self._follow()
            for step in (self._reverts, self._review, self._drop_waiting, self._fix):
                try:
                    await step()
                except Exception as e:  # a fix that cannot go on never stops triage
                    self._log("fix.tick_failed", "WARNING", error=type(e).__name__)
            await self._triage()

    async def _intake(self, signals) -> None:
        keys: dict = {}
        for s in signals:
            keys.setdefault(R.key_of(s), []).append(s)
        for (system, event, token), group in keys.items():
            try:
                await self._store(system, event, token, group)
            except Exception as e:  # one refused row never drops the others
                self._log("fix.tick_failed", "WARNING", error=type(e).__name__)

    async def _store(self, system, event, token, group) -> None:
        first = group[0]
        base = token.partition(":")[0]
        rule = R.rule_of(first, base)
        if rule:
            token = base  # a settled group does not split by place
        frames = next((s.frames for s in reversed(group) if s.frames), ())
        site = json.dumps([{"file": f.file[:160], "func": f.func[:80], "line": f.line} for f in frames])
        lines = [R.line_of(s) for s in group[-R.LINES_KEPT:]]
        start, last = min(s.at for s in group), max(s.at for s in group)
        new_id = None
        async with self.ctx.db.transaction() as tx:
            row = await tx.fetchrow(_FIND, system, event, token)
            # rule-settled rows have their own cap and overflow row: they must neither use up the places of real faults nor swallow them
            if row is None and await tx.fetchval(_PLACES, system, event, int(bool(rule))) >= R.TOKENS_MAX:
                token = "other.settled" if rule else "other"
                row = await tx.fetchrow(_FIND, system, event, token)
            if row is None:
                new_id = await tx.fetchval(
                    "INSERT INTO fix_groups (system, event, token, level, status, verdict, settled_by, reason, hits, site, lines, "
                    "first_at, last_at) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13) RETURNING id",
                    system, event, token, first.level, "settled" if rule else "new", rule and rule[0], "rule" if rule else None,
                    f"rule {rule[1]}" if rule else None, len(group), site, json.dumps(lines), start, last)
            else:
                await tx.execute(
                    f"UPDATE fix_groups SET hits=hits+?2, last_at=max(last_at, ?3), lines=?4, site=?5, updated_at={_NOW} WHERE id=?1",
                    row["id"], len(group), last, json.dumps((json.loads(row["lines"]) + lines)[-R.LINES_KEPT:]),
                    site if frames else row["site"])
        if new_id is not None:
            self._log("fix.group_new", id=new_id, count=len(group))

    # ---- stop and resume (spec 10.4)
    async def stop(self, reason, group_id, actor="cli:system") -> bool:
        """True when this call set the flag."""
        first = bool(await self.ctx.db.fetchval(_STOP, reason, group_id, actor))
        if first:
            self._log("fix.stopped", id=group_id, reason=reason)
        await _strip(self)  # also on a second press: it tries a failed strip again
        return first

    async def resume(self, actor) -> bool:
        """True when it cleared the flag or put back a missing row. Only a Founder's /fix resume calls this."""
        done = bool(await self.ctx.db.fetchval(_RESUME, actor))
        if done:
            self._log("fix.resumed")
        return done

    # ---- the watch (spec 10.2)
    async def _watch(self, s) -> None:
        """Before intake and also while the switch is off. Judged by the signal's own time, so a restart changes nothing."""
        key = R.key_of(s)
        rule = R.rule_of(s, key[2].partition(":")[0])
        find = ("SELECT g.id, g.status, t.deployed_at FROM fix_groups g LEFT JOIN fix_tasks t ON t.code=g.code "
                "WHERE g.system=?1 AND g.event=?2 AND g.token=?3")
        g = await self.ctx.db.fetchrow(find, *key)
        if g is None and rule is None and await self.ctx.db.fetchval(_PLACES, *key[:2], 0) >= R.TOKENS_MAX:
            over = await self.ctx.db.fetchrow(find, *key[:2], "other")  # where `_store` counts this token
            if over is not None:
                key, g = (*key[:2], "other"), over
        if len(self._first) < R.BUFFER_MAX:
            self._first.setdefault(key, s.at)
        if g is not None:
            if g["status"] != "live" or not g["deployed_at"] or s.at < g["deployed_at"]:
                return
            if s.at <= _shift(g["deployed_at"], RECUR_S):
                return await self._bad_fix(g["id"], "recurred")
            await self.ctx.db.execute(  # seen again after 7 days: a fault like any new one
                f"UPDATE fix_groups SET status='new', attempts=0, cause=NULL, verdict=NULL, settled_by=NULL, reason=NULL, next_at=NULL, "
                f"updated_at={_NOW} WHERE id=?1 AND status='live'", g["id"])
        elif s.level != "WARNING" and key not in self._new and rule is None:
            ours = bool(s.frames) and not s.outside
            await self._new_error(s.at, ours)
            if len(self._new) < R.BUFFER_MAX:  # after the stop: a failed one is tried again
                self._new[key] = (s.at, ours)

    async def _new_error(self, at, ours) -> None:
        """A new fault within 30 minutes of a deploy stops fixing; the newest live fix of that window is the bad one.
        It is reverted only when the fault comes from our code: a frame of ours and no outside error (owner, 2026-12-27, G2T099-08)."""
        lo = _shift(at, -WINDOW_S)
        gid = await self.ctx.db.fetchval(
            "SELECT g.id FROM fix_groups g JOIN fix_tasks t ON t.code=g.code WHERE g.status='live' AND t.deployed_at BETWEEN ?1 AND ?2 "
            "ORDER BY t.deployed_at DESC, g.id DESC LIMIT 1", lo, at)
        if gid is not None:
            return await self._bad_fix(gid, "new_error", ours)
        gid = await self.ctx.db.fetchval(
            "SELECT group_id FROM fix_tasks WHERE deployed_at BETWEEN ?1 AND ?2 ORDER BY deployed_at DESC LIMIT 1", lo, at)
        if gid is not None:  # its fix already counts as bad: stop and ping only
            await self._bad_fix(gid, "new_error", ours)

    async def _bad_fix(self, group_id, reason, revert=True) -> None:
        """Stop, park and ping in one transaction, so a restart loses none of them; `_reverts` starts the revert from the rows.
        `revert=False`: stop and ping only, the group stays as it is, under its own notice key so a later real one is still told.
        Every call that sets the stop flag pings, also for a group that is already parked or was told before (then once per stop)."""
        async with self.ctx.db.transaction() as tx:
            first = await tx.fetchval(_STOP, reason, group_id, "cli:system")
            if first:
                await tx.execute(_AUDIT_STOP)
            if revert:
                g = await tx.fetchrow(
                    f"UPDATE fix_groups SET status='parked', park_reason=?2, next_at=NULL, updated_at={_NOW} "
                    "WHERE id=?1 AND status IN ('live','merged') RETURNING code", group_id, _PARK_AS[reason])
            else:
                g = await tx.fetchrow("SELECT code FROM fix_groups WHERE id=?1 AND status IN ('live','merged')", group_id)
            if g is not None or first:
                seq = await tx.fetchval("SELECT t.seq FROM fix_groups g JOIN fix_tasks t ON t.code=g.code WHERE g.id=?1", group_id)
                # "nothing was reverted" is said only of a fix that is still in use
                kind, text = ("stopped.new", _STOPPED_ONLY) if g is not None and not revert else ("stopped", _STOPPED)
                key = f"{group_id}:{kind}:{seq}"
                if first and await tx.fetchval("SELECT 1 FROM fix_posts WHERE key=?1", key):  # told at an earlier stop
                    key += ":" + await tx.fetchval("SELECT at FROM fix_state WHERE id=1")
                await _post(tx, key, group_id, "hq", text.format(why=_STOP_TH[reason], id=group_id), True)
        if first:
            self._log("fix.stopped", id=group_id, reason=reason)
        if g is not None and revert:
            self._log("fix.parked", id=group_id, reason=_PARK_AS[reason])
        await _strip(self)

    # ---- before every model run (spec 5.4, 11.3)
    async def spent_micro(self) -> int:
        return await self.ctx.db.fetchval(
            "SELECT COALESCE(SUM(u.cost_micro_usd), 0) FROM usage_events u WHERE u.day = ?1 AND "
            "(substr(u.ref, 1, 32) IN (SELECT run_id FROM fix_runs) OR u.ref IN (SELECT code FROM fix_tasks))",
            self.ctx.budget._day().isoformat())

    async def can_run(self, persona_id) -> str | None:
        """None, or why nothing may start now. The group waits and is looked at again next tick."""
        from core.code.service import fix_stopped  # lazy: the code service imports half the bot

        ctx = self.ctx
        if not await ctx.settings.self_enabled(SWITCH):
            return "switch_off"
        if await fix_stopped(ctx.db):
            return "stopped"
        if await self.spent_micro() >= BUDGET_MICRO:
            return "budget"
        if await ctx.budget.over_ceiling():
            return "ceiling"
        if getattr(getattr(ctx, "loopguard", None), "global_rule", None) is not None:
            return "loop_paused"
        persona = ctx.personas.get(persona_id)
        if persona is None or ctx.settings.is_disabled(persona_id):
            async with ctx.db.transaction() as tx:  # one ping per persona and day
                await _post(tx, f"persona:{persona_id}:{ctx.budget._day().isoformat()}", None, "hq",
                            _NO_PERSONA.format(name=persona.name if persona else persona_id), True)
            return "persona_missing"
        return None

    async def _request(self, role, persona_id, prompt_file, text, run_id) -> AgentRequest:
        ctx, cfg = self.ctx, self.ctx.config
        prompt = (PROJECT_ROOT / cfg.prompts_dir / "_system" / prompt_file).read_text(encoding="utf-8").split("\n" + _WORKER)[0]
        return AgentRequest(
            agent_id=persona_id, model=ctx.personas.get(persona_id).model, trigger="log_fix", guild_id=cfg.discord_guild_id,
            channel_id=cfg.approval_channel_id, thread_id=None, human_user_id=None, human_actor=None, origin=ctx.surface,
            text=text, context=[], sink=ctx.sinks.null(), tools_override=(), system_extra=prompt, start_tainted=False,
            max_output_tokens=1024, timeout_s=300, run_id=run_id)

    # ---- triage (spec 5)
    async def _triage(self) -> None:
        if any(not t.done() for t in self._busy):
            return
        db, now = self.ctx.db, self.now()
        g = await db.fetchrow("SELECT * FROM fix_groups WHERE status='new' AND (next_at IS NULL OR next_at<=?1) "
                              "ORDER BY first_at, id LIMIT 1", _iso(now))
        if g is None or await db.fetchval("SELECT count(*) FROM fix_runs WHERE role='triage' AND started_at>?1",
                                          _iso(now - timedelta(hours=1))) >= TRIAGE_HOUR_MAX:
            return
        if await self.can_run("phupha"):
            return
        await self._spawn_run("triage", g)

    async def _spawn_run(self, role, g, task=None) -> None:
        """`task` ({base_sha, head_sha}) is the commit a review reads."""
        run_id = uuid.uuid4().hex
        await self.ctx.db.execute("INSERT INTO fix_runs (run_id, group_id, role, started_at, code, head) VALUES (?1,?2,?3,?4,?5,?6)",
                                  run_id, g["id"], role, _iso(self.now()), task and g["code"], task and task["head_sha"])
        g = {**dict(g), **dict(task or {})}
        self.own_runs.add(run_id)
        task = asyncio.create_task(self._model_run(role, run_id, g))
        self._busy.add(task)
        task.add_done_callback(self._busy.discard)

    async def _model_run(self, role, run_id, g) -> None:
        try:
            try:
                head = (f"system: {g['system']}\nevent: {g['event']}\nlevel: {g['level']}\ntoken: {g['token']}\n"
                        f"count: {g['hits']}\n")
                if role == "cause" and g["attempts"]:  # spec 6.4: the next attempt learns how the last one ended
                    last = await self.ctx.db.fetchval("SELECT error FROM code_tasks WHERE code=?1", g["code"])
                    head += f"previous attempt failed: {last}\n"
                code = await asyncio.to_thread(excerpts, json.loads(g["site"]), g["event"])
                text = _wrap(head + "\n".join(json.loads(g["lines"])), "log") + "\n" + _wrap(code, "code")
                who, prompt = ("phupha", "fix-triage.md") if role == "triage" else ("tek", "fix-task.md")
                error = None
                if role in _REVIEWERS:  # the lines, the code and the diff: never Tek's cause, the worker's words or the other verdict
                    who, prompt, _ = _REVIEWERS[role]
                    diff = await G.range_patch(g["code"], g["base_sha"], g["head_sha"])
                    if len(diff) > DIFF_MAX or "\nBinary files " in diff:
                        error, reply = "diff_unreadable", ""
                    elif not diff:
                        error, reply = "diff_empty", ""
                    else:
                        text += "\n" + _wrap(diff, "diff")
                if error is None:
                    res = await self.ctx.engine.run(await self._request(role, who, prompt, text, run_id))
                    error, reply = None if res.ok else res.error or "run_failed", res.text
            except Exception as e:
                error, reply = type(e).__name__, ""
            if await self._settle(role, run_id, g["id"], error, reply):
                self._wake.set()  # the next step does not wait for the tick
        except Exception as e:
            self._log("fix.run_failed", "WARNING", id=g["id"], error=type(e).__name__)

    async def _settle(self, role, run_id, gid, error, reply) -> bool:
        """Ends the run row and moves the group, in one transaction. False: cut, no try used."""
        review = role in _REVIEWERS
        m = (None if error else _REPLY.fullmatch(reply.strip()) if role == "triage"
             else _VERDICT.fullmatch(reply.strip()) if review else cause_of(reply))
        status = "cut" if error in ("restarting", "loop_paused") else "failed" if error else "ok" if m else "bad_reply"
        parked = None
        async with self.ctx.db.transaction() as tx:
            if not await tx.fetchval("UPDATE fix_runs SET status=?2, error=?3 WHERE run_id=?1 AND status='running' RETURNING 1",
                                     run_id, status, error and error[:60]) or status == "cut":
                return False
            g = await tx.fetchrow("SELECT * FROM fix_groups WHERE id=?1 AND status=?2", gid,
                                  "new" if role == "triage" else "review" if review else "cause")
            if g is None:  # dismissed meanwhile: the result is dropped
                return True
            if not m:
                tries = await tx.fetchval(_ROUND, gid, status, role)
                if error == "diff_unreadable" or tries >= (TRIES_MAX if error else 2):
                    parked = f"{role}_failed" if error else f"{role}_unclear"
                    await tx.execute("UPDATE fix_runs SET error=?2 WHERE run_id=?1", run_id, parked)  # ends the round of _ROUND
                    if review:
                        parked = "diff_unreadable" if error == "diff_unreadable" else "review_failed"
                    await self._park(tx, g, parked)
                elif error:
                    await tx.execute(f"UPDATE fix_groups SET next_at=?2, updated_at={_NOW} WHERE id=?1",
                                     gid, _iso(self.now() + timedelta(seconds=WAITS[tries - 1])))
            elif role == "triage":
                verdict, why = m[1], mask_secrets(m[2])
                n = await tx.fetchval("SELECT count(*) FROM fix_runs WHERE group_id=?1", gid)
                await tx.execute(
                    f"UPDATE fix_groups SET status=?2, verdict=?3, settled_by=?4, reason=?5, next_at=NULL, updated_at={_NOW} "
                    "WHERE id=?1", gid, "fault" if verdict == "fault" else "settled", verdict,
                    None if verdict == "fault" else "triage", why[:400])
                if verdict in _SAID:
                    key, said = _SAID[verdict]
                    await _post(tx, f"{gid}:open", gid, "open", _OPEN.format(**g))
                    await _post(tx, f"{gid}:{key}:{n}", gid, "thread", said.format(esc_card(why, 600)))
            elif review:  # compare-and-set on the reviewed head (spec 8.2): a newer commit drops the verdict
                col, why = _REVIEWERS[role][2], mask_secrets(m[2])
                await tx.execute(f"UPDATE fix_groups SET next_at=NULL, updated_at={_NOW} WHERE id=?1", gid)
                await tx.execute(
                    f"UPDATE fix_tasks SET {col}=?3, findings=CASE ?3 WHEN 'return' THEN substr(COALESCE(findings || char(10), '') || ?4, "
                    "1, 1000) ELSE findings END WHERE code=?1 AND review_head=(SELECT head FROM fix_runs WHERE run_id=?2)",
                    g["code"], run_id, m[1], why)
            else:
                parked = await self._judge(tx, g, *m)
        if error:
            self._log("fix.run_failed", "WARNING", id=gid, error=error)
        if m and role == "triage":
            self._log("fix.triaged", id=gid, status=m[1])
        elif m and review:
            self._log("fix.reviewed", id=gid, role=role, status=m[1])
        elif parked:
            self._log("fix.parked", id=gid, reason=parked)
        return True

    async def _judge(self, tx, g, files, cause) -> str | None:
        """Spec 6.1: the host judges every file Tek named before a task exists. The park reason, or None."""
        from core.code.fix_checks import fix_path

        cause = mask_secrets(cause)[:400]
        await tx.execute(f"UPDATE fix_groups SET cause=?2, next_at=NULL, updated_at={_NOW} WHERE id=?1", g["id"], cause)
        if not files:
            await self._park(tx, g, "no_cause")
            return "no_cause"
        if any(fix_path(p, "M", None, False) for p in files):
            await self._park(tx, g, "guarded", _GUARDED.format(id=g["id"], cause=esc_card(cause, 400), files=esc_card(", ".join(files), 500)))
            return "guarded"
        return None

    async def _park(self, tx, g, reason, text=None) -> None:
        """Parked with its Founder ping (spec 15.2)."""
        n = await tx.fetchval("SELECT count(*) FROM fix_runs WHERE group_id=?1", g["id"])
        await tx.execute(f"UPDATE fix_groups SET status='parked', park_reason=?2, next_at=NULL, updated_at={_NOW} WHERE id=?1",
                         g["id"], reason)
        await _post(tx, f"{g['id']}:open", g["id"], "open", _OPEN.format(**g))
        await _post(tx, f"{g['id']}:parked:{n}", g["id"], "thread", text or _PARKED.format(id=g["id"], why=_WHY[reason]), True)

    # ---- the fix (spec 6)
    async def _fix(self) -> None:
        """One step of the one fix: fault to cause, Tek's run, or the start of its code task."""
        ctx, db, now = self.ctx, self.ctx.db, self.now()
        if getattr(ctx, "code", None) is None:
            return
        g = await db.fetchrow("SELECT * FROM fix_groups WHERE status IN ('cause','fault') ORDER BY status='fault', first_at, id LIMIT 1")
        if g is None or (g["next_at"] or "") > _iso(now):
            return
        if g["status"] == "fault" and await db.fetchval(SLOT_HELD, g["id"], _iso(now - timedelta(seconds=WINDOW_S))):
            return
        cause = g["cause"] if g["status"] == "cause" else None  # a fault has Tek look again, also after /fix retry
        if not cause:
            day = now.astimezone(ZoneInfo(ctx.config.app_timezone)).date().isoformat()
            if any(not t.done() for t in self._busy) \
                    or await db.fetchval("SELECT count(*) FROM fix_tasks WHERE kind='fix' AND day=?1", day) >= FIX_DAY_MAX:
                return
        if await self.can_run("tek"):
            return
        if not (await ctx.settings.code_enabled() and await ctx.settings.self_enabled("code.self_enabled")):
            return await self._code_off()  # spec 11.2: triage only
        if g["status"] == "fault":
            await db.execute(f"UPDATE fix_groups SET status='cause', cause=NULL, next_at=NULL, updated_at={_NOW} "
                             "WHERE id=?1 AND status='fault'", g["id"])
        if cause:
            await self._start(g)
        else:
            await self._spawn_run("cause", g)

    async def _code_off(self) -> None:
        async with self.ctx.db.transaction() as tx:  # one notice a day, no ping
            await _post(tx, f"code_off:{self.ctx.budget._day().isoformat()}", None, "hq", _CODE_OFF)

    def _gctx(self, g):
        from core.code.service import GrowCtx  # lazy: the code service imports half the bot

        return GrowCtx(self.ctx.personas.get("tek"), "log_fix", None, "discord", None, self.ctx.config.approval_channel_id, g["thread_id"], False)

    def _goal(self, g, findings=None) -> str:
        """Host-built (spec 6.2). The first words name the public branch; the rest never leaves the host.
        `findings` marks a rework, which keeps its attempt number."""
        head = (f"Fix FG-{g['id']} attempt {g['attempts'] + (findings is None)}\nsystem: {g['system']}\nevent: {g['event']}\n"
                f"token: {g['token']}\ncause: {g['cause']}\n" + (f"review findings to fix:\n{findings}\n" if findings else "") + "log lines:\n")
        return (head + "\n".join(json.loads(g["lines"])))[:4000]

    async def _start(self, g) -> None:
        from core.code.service import FixStart  # lazy: the code service imports half the bot

        ctx = self.ctx
        if await ctx.db.fetchval("SELECT max(seq) FROM fix_tasks WHERE group_id=?1", g["id"]) == 99:  # no test file name is left
            async with ctx.db.transaction() as tx:
                await self._park(tx, g, "attempts_used")
            return
        res = await ctx.code.start_fix(self._gctx(g), {"target": "self", "goal": self._goal(g)}, FixStart(g["id"]))
        if res.ok:
            self._log("fix.started", id=g["id"], code=res.data["code"])
            return
        if res.error in ("code_refused:code_disabled", "code_refused:self_disabled"):
            await self._code_off()
        # no refusal is about the fault: the group waits and no attempt is used
        await ctx.db.execute(f"UPDATE fix_groups SET next_at=?2, updated_at={_NOW} WHERE id=?1 AND status='cause'",
                             g["id"], _iso(self.now() + timedelta(seconds=NO_TRY_S)))

    # ---- the reviews and the one rework (spec 8)
    async def _review(self) -> None:
        """One step for every group whose proven commit waits: the next missing verdict, then ship or send back."""
        db = self.ctx.db
        if getattr(self.ctx, "code", None) is None or any(not t.done() for t in self._busy):
            return
        for g in await db.fetch(
                "SELECT g.* FROM fix_groups g JOIN code_tasks c ON c.code=g.code WHERE g.status='review' AND c.status='failed' "
                "AND c.error='review_wait' AND (g.next_at IS NULL OR g.next_at<=?1) ORDER BY g.id", _iso(self.now())):
            # spec 8.2: a new commit voids both verdicts
            await db.execute("UPDATE fix_tasks SET review_head=c.head_sha, qa=NULL, sec=NULL, findings=NULL FROM code_tasks c "
                             "WHERE fix_tasks.code=?1 AND c.code=?1 AND fix_tasks.review_head IS NOT c.head_sha", g["code"])
            t = await db.fetchrow("SELECT t.*, c.head_sha FROM fix_tasks t JOIN code_tasks c ON c.code=t.code WHERE t.code=?1", g["code"])
            role = next((r for r, (_, _, col) in _REVIEWERS.items() if t[col] is None), None)
            if role is None:
                await self._verdicts(g, t)
            elif await self._reviewer_ready(g, role, t["head_sha"]):
                return await self._spawn_run(role, g, {"base_sha": t["base_sha"], "head_sha": t["head_sha"]})

    async def _reviewer_ready(self, g, role, head) -> bool:
        db, gid, code = self.ctx.db, g["id"], g["code"]
        why = await self.can_run(_REVIEWERS[role][0])
        mine = "group_id=?1 AND role=?2 AND code=?3 AND status='cut' AND error='persona_missing'"
        if why is None:
            await db.execute(f"DELETE FROM fix_runs WHERE {mine}", gid, role, code)  # back again: the day starts anew
            return True
        if why != "persona_missing":
            return False
        since = await db.fetchval(f"SELECT min(started_at) FROM fix_runs WHERE {mine}", gid, role, code)
        if since is None:  # a "cut" row uses no try; it only records since when
            await db.execute("INSERT INTO fix_runs (run_id, group_id, role, status, error, started_at, code, head) "
                             "VALUES (?1,?2,?3,'cut','persona_missing',?4,?5,?6)", uuid.uuid4().hex, gid, role, _iso(self.now()), code, head)
        elif since <= _iso(self.now() - timedelta(seconds=MISSING_S)):
            await self._park_review(g, "review_failed")
        return False

    async def _park_review(self, g, reason) -> None:
        """Out of review; `_drop_waiting` cancels the code task."""
        async with self.ctx.db.transaction() as tx:
            if not await tx.fetchval("SELECT 1 FROM fix_groups WHERE id=?1 AND status='review' AND code=?2", g["id"], g["code"]):
                return
            await self._park(tx, g, reason)
        self._log("fix.parked", id=g["id"], reason=reason)

    async def _verdicts(self, g, t) -> None:
        """Both runs are finished (spec 8.3): ship, or one rework with every finding, or park."""
        ctx = self.ctx
        back = [col for _, _, col in _REVIEWERS.values() if t[col] == "return"]
        if not back:
            await ctx.code.ship_fix(g["code"])  # refused while off or stopped: the group waits
            return
        if any(t[col + "_back"] for col in back):
            return await self._park_review(g, "rejected")
        if await self.can_run("tek"):
            return
        if not (await ctx.settings.code_enabled() and await ctx.settings.self_enabled("code.self_enabled")):
            return await self._code_off()
        from core.code.service import FixStart  # lazy, as above

        res = await ctx.code.start_fix(self._gctx(g), {"task": g["code"], "goal": self._goal(g, t["findings"] or "")},
                                       FixStart(g["id"], follow=True))
        if not res.ok:
            await ctx.db.execute(f"UPDATE fix_groups SET next_at=?2, updated_at={_NOW} WHERE id=?1 AND status='review'",
                                 g["id"], _iso(self.now() + timedelta(seconds=NO_TRY_S)))
            return
        async with ctx.db.transaction() as tx:
            n = await tx.fetchval("SELECT count(*) FROM fix_runs WHERE group_id=?1", g["id"])
            await _post(tx, f"{g['id']}:back:{n}", g["id"], "thread", _BACK.format(esc_card(t["findings"] or "", 900)))
        self._log("fix.started", id=g["id"], code=g["code"])

    async def _drop_waiting(self) -> None:
        """Every park out of review cancels the code task (spec 8.3): a waiting row that no group holds would count as open forever."""
        if getattr(self.ctx, "code", None) is None:
            return
        for r in await self.ctx.db.fetch(
                "SELECT c.code FROM code_tasks c JOIN fix_tasks t ON t.code=c.code AND t.kind='fix' WHERE ((c.status='failed' AND "
                "c.error='review_wait') OR (c.status='open' AND t.state='failed')) AND NOT EXISTS (SELECT 1 FROM fix_groups g WHERE g.code=c.code AND g.status IN "
                "('building','review','pr','merged'))"):
            await self.ctx.code.cancel(r["code"], "cli:system")  # also closes the PR of an earlier round

    async def _pr_opened(self, g, row) -> None:
        """The code task is open: the group goes to `pr` (spec 8.1, 9.4). `founder` is already set when `_ship` wrote the v1 marker;
        otherwise the classifier's verdict is followed by `_verdict`."""
        gid, said = g["id"], {"n": row["pr_number"], "url": row["pr_url"]}
        t = await self.ctx.db.fetchrow("SELECT founder, seq, test_path FROM fix_tasks WHERE code=?1", g["code"])
        ping = t["founder"] and await self._guarded(g["code"], t["test_path"])
        async with self.ctx.db.transaction() as tx:
            if not await tx.fetchval(f"UPDATE fix_groups SET status='pr', next_at=NULL, updated_at={_NOW} "
                                     "WHERE id=?1 AND status='review' AND code=?2 RETURNING 1", gid, g["code"]):
                return
            await _post(tx, f"{gid}:pr:{t['seq']}", gid, "thread", _PR.format(**said))  # once per fix, also after a rework
            if t["founder"]:
                key, text = ("guarded_pr", _GUARDED_PR) if ping else ("founder", _FOUNDER)
                await _post(tx, f"{gid}:{key}:{t['seq']}", gid, "thread", text.format(**said), ping)

    async def _guarded(self, code, test) -> bool:
        """Spec 9.4: any path outside OPEN but the test and CHANGELOG.md calls a Founder; unreadable paths do too."""
        from core.code.fix_checks import OPEN

        try:
            paths = await self.ctx.code.fix_paths(code)
        except Exception:
            return True
        return any(p not in OPEN and p not in (test, "CHANGELOG.md") for p in paths)

    def _given_up(self, t) -> bool:
        """Spec 9.4: a Founder has this PR now: told so by the classifier or the host, or the automatic way took too long."""
        limit = AUTO_S if t["tier"] == "auto" else VERDICT_S
        return bool(t["founder"]) or t["tier"] == "founder" or (t["activity_at"] or "") < _iso(self.now() - timedelta(seconds=limit))

    async def _verdict(self, g, row) -> None:
        """An open fix PR: post `auto` once, or hand it to a Founder (one post per fix)."""
        db, gid = self.ctx.db, g["id"]
        t = await db.fetchrow("SELECT t.founder, t.seq, t.test_path, c.tier, c.activity_at FROM fix_tasks t "
                              "JOIN code_tasks c ON c.code=t.code WHERE t.code=?1", g["code"])
        said, seq = {"n": row["pr_number"], "url": row["pr_url"]}, t["seq"]
        if not self._given_up(t):
            if t["tier"] == "auto":
                async with db.transaction() as tx:
                    await _post(tx, f"{gid}:auto:{seq}", gid, "thread", _AUTO.format(**said))
            return
        if await db.fetchval("SELECT 1 FROM fix_posts WHERE key IN (?1, ?2)", f"{gid}:founder:{seq}", f"{gid}:guarded_pr:{seq}"):
            return
        ping = t["tier"] == "founder" and await self._guarded(g["code"], t["test_path"])  # a timeout is posted without a ping
        async with db.transaction() as tx:
            await tx.execute("UPDATE fix_tasks SET founder=1 WHERE code=?1", g["code"])
            key, text = ("guarded_pr", _GUARDED_PR) if ping else ("founder", _FOUNDER)
            await _post(tx, f"{gid}:{key}:{seq}", gid, "thread", text.format(**said), ping)

    # ---- the end of a code task (spec 6.4)
    async def _follow(self) -> None:
        for g in await self.ctx.db.fetch("SELECT * FROM fix_groups WHERE status IN ('building','review','pr','merged') ORDER BY id"):
            try:
                await self._follow_one(g)
            except Exception as e:  # one group never stops the others
                self._log("fix.tick_failed", "WARNING", error=type(e).__name__)

    async def _follow_one(self, g) -> None:
        db, gid, code = self.ctx.db, g["id"], g["code"]
        row = await db.fetchrow("SELECT status, error, pr_number, pr_url, merge_sha, deploy FROM code_tasks WHERE code=?1", code)
        if g["status"] == "merged":
            return await self._deploying(g, row)
        if g["status"] == "building":  # once per task, also after a restart: the key is the test's number
            seq = await db.fetchval("SELECT seq FROM fix_tasks WHERE code=?1", code)
            async with db.transaction() as tx:
                await _post(tx, f"{gid}:cause:{seq}", gid, "thread", _CAUSE_SAID.format(esc_card(g["cause"] or "", 400), g["attempts"]))
        if row and row["merge_sha"]:  # also spec 8.3: a Founder merged the PR of an earlier round meanwhile
            return await self._to_merged(g, row)
        if row and row["status"] == "open" and g["status"] == "review":
            return await self._pr_opened(g, row)
        if row and row["status"] == "open" and g["status"] == "pr":
            await self._verdict(g, row)
            return await self._ci(g)
        gone = bool(row) and row["status"] == "closed" and row["error"] in ("task_closed", "pr_closed")  # branch or PR gone
        if row and not gone and (row["status"] in ("cloning", "running", "shipping", "open")
                                 or row["status"] in ("closed", "swept") and row["pr_number"]):  # a PR: its own states, not this table
            return
        token = None if row is None or row["status"] != "failed" else row["error"] or "internal_error"
        where = "WHERE id=?1 AND status=?2 AND code=?3"
        if token == "review_wait":  # not a failure: ready for the reviews
            await db.execute(f"UPDATE fix_groups SET status='review', next_at=NULL, updated_at={_NOW} {where}", gid, "building", code)
            return
        parked = None
        async with db.transaction() as tx:
            if not await tx.fetchval(f"SELECT 1 FROM fix_groups {where}", gid, g["status"], code):
                return
            await tx.execute("UPDATE fix_tasks SET state='failed' WHERE code=?1", code)
            if token is None:
                parked, text = "pr_closed" if gone else "cancelled", None
            elif token in ("protected_path", "fix_path_refused"):
                parked, text = "guarded", _GUARDED.format(id=gid, cause=esc_card(g["cause"] or "", 400), files="-")
            elif token == "secret_found" or g["attempts"] >= ATTEMPTS_MAX:
                parked, text = "secret_found" if token == "secret_found" else "attempts_used", None
            else:
                await tx.execute(f"UPDATE fix_groups SET status='cause', cause=NULL, next_at=NULL, updated_at={_NOW} WHERE id=?1", gid)
                self._wake.set()
            if parked:
                await self._park(tx, g, parked, text)
        if parked:
            self._log("fix.parked", id=gid, reason=parked)
        # spec 8.3, 9.4: a failed task leaves review cancelled, and the PR of an earlier round never stays open
        if token and (parked and g["status"] == "review" or row["pr_number"]) and getattr(self.ctx, "code", None):
            await self.ctx.code.cancel(code, "cli:system")

    # ---- after the pull request (spec 9.4, 10.1, 10.3)
    async def _to_merged(self, g, row) -> None:
        gid, code = g["id"], g["code"]
        key, text = ("manual", _MANUAL) if row["deploy"] == "manual_required" else ("merged", _MERGED)
        async with self.ctx.db.transaction() as tx:
            if not await tx.fetchval(f"UPDATE fix_groups SET status='merged', next_at=NULL, updated_at={_NOW} "
                                     "WHERE id=?1 AND status=?2 AND code=?3 RETURNING 1", gid, g["status"], code):
                return
            seq = await tx.fetchval("SELECT seq FROM fix_tasks WHERE code=?1", code)
            await _post(tx, f"{gid}:{key}:{seq}", gid, "thread", text.format(n=row["pr_number"]))

    async def _ci(self, g) -> None:
        """Red CI on the open PR: one rework; red again: the attempt is used and the PR is closed."""
        ctx, db, gid, code, now = self.ctx, self.ctx.db, g["id"], g["code"], self.now()
        if getattr(ctx, "code", None) is None or (gid in self._asked and now < self._asked[gid]):
            return
        self._asked[gid] = now + timedelta(seconds=CI_ASK_S)
        if await ctx.code.grow_ci(code) != "failed":
            return
        if not await db.fetchval("SELECT ci_back FROM fix_tasks WHERE code=?1", code):
            if await db.fetchval(SLOT_HELD, gid, _iso(now - timedelta(seconds=WINDOW_S))) or await self.can_run("tek"):
                return
            if not (await ctx.settings.code_enabled() and await ctx.settings.self_enabled("code.self_enabled")):
                return await self._code_off()
            from core.code.service import FixStart  # lazy, as above

            res = await ctx.code.start_fix(self._gctx(g), {"task": code, "goal": self._goal(g, _CI_RED)}, FixStart(gid, follow=True))
            if res.ok:
                self._log("fix.started", id=gid, code=code)
            return
        parked = None
        async with db.transaction() as tx:
            if not await tx.fetchval("SELECT 1 FROM fix_groups WHERE id=?1 AND status='pr' AND code=?2", gid, code):
                return
            await tx.execute("UPDATE fix_tasks SET state='failed' WHERE code=?1", code)
            await tx.execute("UPDATE code_tasks SET error='ci_failed' WHERE code=?1", code)  # what the next cause run is told
            if g["attempts"] >= ATTEMPTS_MAX:
                parked = "attempts_used"
                await self._park(tx, g, parked)
            else:
                await tx.execute(f"UPDATE fix_groups SET status='cause', cause=NULL, next_at=NULL, updated_at={_NOW} WHERE id=?1", gid)
                self._wake.set()
        if parked:
            self._log("fix.parked", id=gid, reason=parked)
        await ctx.code.cancel(code, "cli:system")  # closes the PR; `_drop_waiting` repeats this after a restart

    async def _deploying(self, g, row) -> None:
        """A merged fix: live only when this process runs the merge commit."""
        code_svc, gid = getattr(self.ctx, "code", None), g["id"]
        if code_svc is None or not row or not row["merge_sha"]:
            return
        if await code_svc.rolled_back(row["merge_sha"]):
            return await self._bad_fix(gid, "rolled_back")
        if row["deploy"] in ("ci_failed", "not_live"):
            return await self._bad_fix(gid, row["deploy"])
        if row["deploy"] == "manual_required":
            if gid in self._asked and self.now() < self._asked[gid]:
                return
            self._asked[gid] = self.now() + timedelta(seconds=LIVE_ASK_S)
            if not await code_svc.is_live(g["code"]):
                return
        elif row["deploy"] != "deployed":
            return
        await self._live(g, row)

    async def _live(self, g, row) -> None:
        gid, dep = g["id"], _iso(self.started)
        async with self.ctx.db.transaction() as tx:
            if not await tx.fetchval(f"UPDATE fix_groups SET status='live', next_at=NULL, updated_at={_NOW} "
                                     "WHERE id=?1 AND status='merged' AND code=?2 RETURNING 1", gid, g["code"]):
                return
            seq = await tx.fetchval("UPDATE fix_tasks SET state='done', deployed_at=?2 WHERE code=?1 RETURNING seq", g["code"], dep)
            text = _LIVE.format(id=gid, cause=esc_card(g["cause"] or "", 400), n=row["pr_number"])
            await _post(tx, f"{gid}:live:{seq}", gid, "thread", text)
            await _post(tx, f"{gid}:live.hq:{seq}", gid, "hq", text)
        self._log("fix.live", id=gid, code=g["code"])
        # what this process logged before the fix was marked live
        at = self._first.get((g["system"], g["event"], g["token"]))
        if at and dep <= at <= _shift(dep, RECUR_S):
            await self._bad_fix(gid, "recurred")
        elif hits := [ours for at, ours in self._new.values() if dep <= at <= _shift(dep, WINDOW_S)]:
            await self._bad_fix(gid, "new_error", any(hits))

    # ---- the revert (spec 10.4): driven by the rows, so the first start, the one retry and a restart are one path
    async def _reverts(self) -> None:
        if getattr(self.ctx, "code", None) is None:
            return
        for g in await self.ctx.db.fetch(
                "SELECT g.id, g.code, c.merge_sha FROM fix_groups g JOIN code_tasks c ON c.code=g.code "
                f"WHERE g.status='parked' AND g.park_reason IN {_REVERTED} AND c.merge_sha IS NOT NULL ORDER BY g.id"):
            try:
                await self._revert(g)
            except Exception as e:  # one group never stops the others
                self._log("fix.tick_failed", "WARNING", error=type(e).__name__)

    async def _revert(self, g) -> None:
        db, gid, sha = self.ctx.db, g["id"], g["merge_sha"]
        await db.execute("UPDATE fix_tasks SET state='failed' WHERE reverts=?1 AND state='open' AND code IN "
                         "(SELECT code FROM code_tasks WHERE status IN ('failed','cancelled') AND pr_number IS NULL)", sha)
        rows = await db.fetch("SELECT t.code, t.state, t.founder, c.status, c.error, c.pr_number, c.pr_url, c.tier, c.activity_at FROM fix_tasks t "
                              "JOIN code_tasks c ON c.code=t.code WHERE t.reverts=?1 ORDER BY t.seq", sha)
        seq = await db.fetchval("SELECT seq FROM fix_tasks WHERE code=?1", g["code"])  # of the bad fix
        made = next((r for r in rows if r["state"] != "failed"), None)
        if made:
            if made["state"] == "open" and made["pr_number"]:
                said = {"n": made["pr_number"], "url": made["pr_url"], "id": gid}
                async with db.transaction() as tx:
                    await tx.execute("UPDATE fix_tasks SET state='done' WHERE code=?1", made["code"])
                    await _post(tx, f"{gid}:revert:{seq}", gid, "thread", _REVERT.format(**said))
                    if made["founder"]:
                        await _post(tx, f"{gid}:revert_founder:{seq}", gid, "thread", _REVERT_FOUNDER.format(**said))
                self._log("fix.reverted", id=gid, code=made["code"])
            elif made["state"] == "done" and made["status"] == "open":  # spec 13: it may merge itself; say who has it
                said = {"n": made["pr_number"]}
                async with db.transaction() as tx:
                    if self._given_up(made):
                        await tx.execute("UPDATE fix_tasks SET founder=1 WHERE code=?1", made["code"])
                        await _post(tx, f"{gid}:revert_founder:{seq}", gid, "thread", _REVERT_FOUNDER.format(**said))
                    elif made["tier"] == "auto":
                        rseq = await tx.fetchval("SELECT seq FROM fix_tasks WHERE code=?1", made["code"])
                        await _post(tx, f"{gid}:auto:{rseq}", gid, "thread", _AUTO.format(**said))
            return
        hand = f"{gid}:revert_hand:{seq}"
        if await db.fetchval("SELECT 1 FROM fix_posts WHERE key=?1", hand):
            return
        failed = [r["error"] for r in rows if r["error"] != "interrupted"]  # a restart mid-way uses no try
        refused, why = self._refused.get(sha, (0, None))
        if len(failed) + refused >= 2:
            token = why or failed[-1] or "cancelled"
            async with db.transaction() as tx:
                await _post(tx, hand, gid, "hq", _REVERT_HAND.format(id=gid, token=token, sha7=sha[:7]), True)
            return
        res = await self.ctx.code.start_revert(gid, sha)
        if res not in ("ok", "already_reverted") and len(rows) == await db.fetchval("SELECT count(*) FROM fix_tasks WHERE reverts=?1", sha):
            self._refused[sha] = (refused + 1, res)

    # ---- retention (spec 2.3)
    async def sweep(self) -> None:
        cut = f"strftime('%Y-%m-%dT%H:%M:%fZ','now','-{RETENTION_DAYS} days')"
        async with self.ctx.db.transaction() as tx:
            # the newest group stays: its id is part of a test file name
            await tx.execute(f"DELETE FROM fix_groups WHERE status IN ('settled','live','dismissed') AND last_at < {cut} "
                             "AND id < (SELECT max(id) FROM fix_groups)")
            # a revert_hand row is also the mark that no revert is tried any more
            await tx.execute(f"DELETE FROM fix_posts WHERE status IN ('sent','gone') AND created_at < {cut} AND key NOT LIKE '%:revert_hand:%'")
