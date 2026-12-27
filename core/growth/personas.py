"""Runtime personas, staff and departments (TASK-033 R21-R28, Gate 1 G033-08..11).
Logs carry ids, codes and fixed tokens only: never name, alias, role or reason text."""
import asyncio
import dataclasses
import json
import re
import unicodedata
from pathlib import Path

import yaml

from core.agent_tools.registry import GRANTABLE, NEVER_DENY, _allows
from core.agents.persona import _COLOR, _FRAG, _MODEL, normalise
from core.approvals.depts import DEPT_CODES, HQ_ONLY
from core.budget.prices import TOKEN
from core.functions.logs.masking import mask_secrets
from core.growth import GrowthError
from core.interfaces import Persona
from core.settings.service import SettingsError, register_dept
from core.staff.members import MEMBER_LISTED, MEMBER_TOOLS, DenyAllBut
from core.staff.repo import StaffRepo

HIRED_TOOLS = ("respond", "knowledge_read_index", "knowledge_read", "knowledge_search", "knowledge_write",
               "task_update", "approval_request")
RESERVED_IDS = {"system", "praw", "admin", "hq", "everyone", "here"}
RESERVED_CODES = {"HQ", "APR", "LSN", "TASK", "SYS", "ALL", "NONE"}
_ID = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
_NAME_OK = re.compile(r"^[A-Za-z0-9 .'\-ก-๛]+$")
_CODE = re.compile(r"^[A-Z]{2,4}$")
_ROLE_BAD = re.compile(r"[<>|`]")
_TOOLNAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_TOKEN = re.compile(r"^[+-][a-z][a-z0-9_]{0,63}$")
FIELDS = ("name", "model", "effort", "tools")
_COLS = {"name": ("ov_name", "ov_aliases"), "model": ("ov_model",), "effort": ("ov_effort",), "tools": ("ov_tools", "ov_deny")}
_FAMILY = {"anthropic": "claude-", "google": "gemini-"}


class SetResult(tuple):
    """(old, new) plus `notes`: fixed tokens the Discord layer turns into reply text."""
    notes: tuple = ()


def _result(old: str, new: str, *notes: str) -> SetResult:
    r = SetResult((old, new))
    r.notes = notes
    return r


def _nk(s: str) -> str:
    return normalise(unicodedata.normalize("NFKC", s))


def _suffix(pid: str) -> str:
    from core.discord.client import env_suffix  # lazy: keeps this module free of the Discord import chain
    return env_suffix(pid)


def _clip_free(s: str) -> str:
    return mask_secrets(s or "")[:200]


def _name_ok(v, lo: int, hi: int) -> bool:
    return (isinstance(v, str) and lo <= len(v) <= hi and v == v.strip() and bool(_NAME_OK.fullmatch(v))
            and not re.search("discord|clyde", _nk(v)))


def _bare(s: str, suffix: str) -> str:
    """Name key without the env suffix and one leading honorific (the voice matcher's view of a name)."""
    from core.voice.talk import HONORIFICS  # lazy: talk pulls the reply gate
    n, suf = _nk(s), normalise(suffix or "")
    n = (n.replace(suf, "") if suf else n).strip()
    for h in HONORIFICS:
        if n.startswith(h):
            return n[len(h):].strip()
    return n


def _common(bare: str) -> bool:
    """G1T087-05: a name the reply gate or voice matcher would treat as an everyday word, a call word or a department."""
    from core.gate.reply_gate import COMMON_NAMES, PARTICLES, VOCATIVES  # lazy
    words = COMMON_NAMES | VOCATIVES | PARTICLES | set(DEPT_CODES) | {c.lower() for c in DEPT_CODES.values()}
    return not bare or (bare.isascii() and len(bare) < 3) or bool({bare, *bare.split()} & words)


def model_problem(v) -> str | None:
    """None when `v` is an allowed model id, else the GrowthError code. Provider keys are not checked here."""
    from core.interfaces import ProviderError
    from core.provider.registry import parse_model
    if not isinstance(v, str) or not _MODEL.fullmatch(v):
        return "model_invalid"
    try:
        prov, mid = parse_model(v)
    except ProviderError:
        return "model_invalid"
    if not mid.startswith(_FAMILY[prov]):
        return "model_invalid"
    return None if mid in TOKEN else "model_unpriced"


def _list(raw, item_ok) -> list | None:
    """Stored JSON array -> list, or None when the shape is wrong. Items failing `item_ok` are left to the caller."""
    try:
        v = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return None
    return v if isinstance(v, list) and all(item_ok(x) for x in v) else None


def _masked(p: Persona) -> bool:
    """G1T098-05: a line or body that masking would change when text follows it. Such a persona in the staff list
    makes build_system refuse the prompt of every persona."""
    lines = (f"{p.id} | {p.name} | {p.dept} | {p.role}",
             f"{p.id} | {p.name} | {p.role} | {p.dept}" + (f" | field: {p.skill}" if p.member else ""), p.body)
    return any(mask_secrets(t + "\nx") != t + "\nx" for t in lines)


async def load_departments(db) -> None:
    for r in await db.fetch("SELECT code, slug FROM departments ORDER BY created_at, code"):
        register_dept(r["slug"], r["code"])


class RuntimePersonaRegistry:
    """Implements interfaces.PersonaRegistry; ctx.personas is never reassigned, reload() swaps the dicts."""

    def __init__(self, db, file_registry, prompts_dir, default_cheap_model: str, log):
        self.db, self.files, self.root, self.cheap, self.log = db, file_registry, Path(prompts_dir), default_cheap_model, log
        self.template_ok = self.member_template_ok = False
        self._tpl: dict = {}
        self._member_tpl: dict = {}
        self._members: dict[str, dict] = {}
        self._by_id: dict[str, Persona] = {}
        self._by_name: dict[str, Persona] = {}
        self._known: set[str] = set()
        self._fired: set[str] = set()
        self._names: dict[str, str] = {}
        self._base: dict[str, Persona] = {}
        self._ov: dict[str, dict] = {}

    @classmethod
    async def load(cls, db, file_registry, prompts_dir, default_cheap_model, log) -> "RuntimePersonaRegistry":
        r = cls(db, file_registry, prompts_dir, default_cheap_model, log)
        r._load_template()
        await r.reload()
        return r

    # -- template ----------------------------------------------------------------------------------------
    def _read_template(self, name: str, allowed) -> dict:
        text = (self.root / "_system" / name).read_text(encoding="utf-8")
        m = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", text, re.S)
        fm = yaml.safe_load(m.group(1))
        tools, frags, traits = fm["tools"], fm["fragments"], fm["traits"]
        ok = (fm["effort"] in ("low", "medium", "high") and _COLOR.fullmatch(fm["color"])
              and isinstance(tools, list) and all(isinstance(t, str) and "*" not in t and t in allowed for t in tools)
              and isinstance(frags, list) and all(isinstance(f, str) and _FRAG.fullmatch(f)
                                                  and (self.root / "_fragments" / f"{f}.md").is_file() for f in frags)
              and isinstance(traits, list) and all(isinstance(t, str) for t in traits) and m.group(2).strip())
        if not ok:
            raise ValueError("template")
        return {"effort": fm["effort"], "tools": tuple(tools), "traits": tuple(traits),
                "color": int(fm["color"][1:], 16), "fragments": tuple(frags), "body": m.group(2)}

    def _load_template(self) -> None:
        try:
            self._tpl = self._read_template("hired-persona.md", HIRED_TOOLS)
            self.template_ok = True
        except Exception as e:  # any failure disables hiring only; startup continues
            self.template_ok = False
            self.log.write_log("growth", "persona.template_invalid", "ERROR", reason=type(e).__name__)
        try:  # reported in reload, only when a member needs it
            self._member_tpl = self._read_template("hired-member.md", MEMBER_LISTED)
            self.member_template_ok = True
        except Exception:
            self.member_template_ok = False

    def _persona_of(self, row: dict, t: dict, name: str | None, extra: dict, **kw) -> Persona:
        vals = {"name": name or row["name"], "role": row["role"], "dept": row["dept"], **extra}
        body = re.sub("\\{(%s)\\}" % "|".join(vals), lambda m: vals[m.group(1)], t["body"])  # one pass (G033-10)
        return Persona(id=row["id"], name=vals["name"], aliases=tuple(json.loads(row["aliases"])), role=row["role"],
                       dept=row["dept"], model=row["model"], effort=t["effort"], tools=t["tools"],
                       traits=t["traits"], color=t["color"], avatar_url=None, fragments=t["fragments"], body=body,
                       path=f"db:personas_runtime/{row['id']}", **kw)

    def _build(self, row: dict, name: str | None = None) -> Persona:
        """A member (a staff_members row) is built from hired-member.md only, never from the hired template."""
        if (m := self._members.get(row["id"])) is not None:
            return self._member(row, m, name)
        return self._persona_of(row, self._tpl, name, {}, cheap_model=self.cheap)

    def _member(self, row: dict, m: dict, name: str | None = None) -> Persona:
        return self._persona_of(row, self._member_tpl, name, {"profile": m["profile"]}, cheap_model=row["model"],
                                deny=DenyAllBut((), MEMBER_TOOLS), member=True, skill=m["skill"])

    def member_fits(self, pid: str, name: str, role: str, dept: str, skill: str, profile: str) -> bool:
        """G1T098-05, before the commit: the member could be loaded and would not break any prompt."""
        if not self.member_template_ok:
            return False
        row = {"id": pid, "name": name, "role": role, "dept": dept, "aliases": json.dumps([pid]), "model": self.cheap}
        return not _masked(self._member(row, {"skill": skill, "profile": profile}))

    # -- reload ------------------------------------------------------------------------------------------
    async def reload(self) -> None:
        rows = await self.db.fetch("SELECT * FROM personas_runtime ORDER BY created_at, id")
        try:
            members = {m["persona"]: m for m in await self.db.fetch("SELECT persona, skill, profile FROM staff_members")}
        except Exception as e:  # nobody knows who is a member: load no hired persona at all
            members = None
            self.log.write_log("growth", "persona.refused", "ERROR", id="*", reason=type(e).__name__)
        self._members = members or {}
        files = {p.id: p for p in self.files.all()}
        known, fired = set(files), set()
        names: dict[str, str] = {}
        for p in files.values():
            for n in (p.name, *p.aliases):
                names.setdefault(_nk(n), p.id)
        active = dict(files)
        hired: list[Persona] = []
        hired_rows: dict[str, dict] = {}
        for r in rows:
            pid = r["id"]
            if pid in files:  # override row (a hired row with a file id is a collision: the file persona wins)
                if r["kind"] != "override":
                    self.log.write_log("growth", "persona.refused", "ERROR", id=pid, reason="id_collision")
                    continue
                if r["status"] == "fired":
                    fired.add(pid)
                    active.pop(pid, None)
                elif r["dept"]:
                    active[pid] = dataclasses.replace(files[pid], dept=r["dept"])
                continue
            if r["kind"] != "hired":
                continue
            known.add(pid)
            keys = {_nk(r["name"]), *(_nk(a) for a in json.loads(r["aliases"])), }
            if any(names.get(k, pid) != pid for k in keys):
                self.log.write_log("growth", "persona.refused", "ERROR", id=pid, reason="name_collision")
                continue
            for k in keys:
                names[k] = pid
            if r["status"] == "fired":
                fired.add(pid)
            elif members is not None and (self.member_template_ok if pid in members else self.template_ok):
                try:
                    p = self._build(r)
                    why = "masked" if _masked(p) else None
                except Exception:
                    why = "unreadable"
                if why:
                    self.log.write_log("growth", "persona.refused", "ERROR", id=pid, reason=why)
                    continue
                hired.append(p)
                hired_rows[pid] = r
            elif members is not None and pid in members:
                self.log.write_log("growth", "persona.refused", "ERROR", id=pid, reason="template_invalid")
        for p in hired:
            active[p.id] = p
        base = dict(active)
        ov: dict[str, dict] = {}
        for r in rows:  # after every base name is known: an override never beats a file or hired name (G1T087-03)
            pid = r["id"]
            if pid in active and any(r.get(c) is not None for cs in _COLS.values() for c in cs):
                try:
                    active[pid], ov[pid] = self._apply(base[pid], r, names, hired_rows.get(pid))
                except Exception:
                    self.log.write_log("growth", "persona.override_dropped", "WARNING", id=pid, field="all", reason="exception")
        self._base, self._ov = base, ov
        self._by_id = active
        self._by_name = {normalise(p.name): p for p in active.values()}
        self._known, self._fired, self._names = known, fired, names

    def _drop(self, pid: str, field: str, reason: str) -> None:
        self.log.write_log("growth", "persona.override_dropped", "WARNING", id=pid, field=field, reason=reason)

    def _apply(self, base: Persona, r: dict, names: dict[str, str], hired_row: dict | None) -> tuple[Persona, dict]:
        """Validate every override of one row on its own and merge the valid ones over `base`. Raises only on a bug."""
        pid, ov, ch = base.id, {}, {}
        if (m := r.get("ov_model")) is not None:
            if (why := model_problem(m)) is None:
                ch["model"] = ov["model"] = m
            else:
                self._drop(pid, "model", why)
        if (e := r.get("ov_effort")) is not None:
            if e in ("low", "medium", "high"):
                ch["effort"] = ov["effort"] = e
            else:
                self._drop(pid, "effort", "effort_invalid")
        if (raw := r.get("ov_tools")) is not None:
            lst = _list(raw, lambda x: isinstance(x, str) and _TOOLNAME.fullmatch(x))
            if lst is None:
                self._drop(pid, "tools", "tools_invalid")
            else:  # a frozen render: a later file narrowing or a new NEVER_GRANT entry wins
                keep = [t for t in dict.fromkeys(lst)  # a member can only be narrowed
                        if (t in GRANTABLE and not base.member) or any(_allows(x, t) for x in base.tools)]
                if len(keep) != len(lst):
                    self._drop(pid, "tools", "tools_not_allowed")
                ch["tools"] = tuple(keep)
                ov["tools"] = keep
        if (raw := r.get("ov_deny")) is not None:
            lst = _list(raw, lambda x: True)
            if lst is None:
                self._drop(pid, "deny", "deny_invalid")
            else:
                keep = [t for t in dict.fromkeys(lst) if isinstance(t, str) and _TOOLNAME.fullmatch(t) and t not in NEVER_DENY]
                if len(keep) != len(lst):
                    self._drop(pid, "deny", "deny_invalid")
                ch["deny"] = DenyAllBut(keep, MEMBER_TOOLS) if base.member else tuple(keep)
                ov["deny"] = keep
        keys, new_name, ov_aliases = set(), None, []
        if (n := r.get("ov_name")) is not None:
            als = _list(r.get("ov_aliases"), lambda x: True) if r.get("ov_aliases") is not None else []
            if not _name_ok(n, 1, 80) or als is None:
                self._drop(pid, "name", "name_invalid")
            else:
                ov_aliases = [a for a in als if _name_ok(a, 2, 32)]
                if len(ov_aliases) != len(als):
                    self._drop(pid, "aliases", "alias_invalid")
                keys = {_nk(n), *(_nk(a) for a in ov_aliases)}
                if any(names.get(k, pid) != pid for k in keys):
                    self._drop(pid, "name", "name_collision")
                elif hired_row is not None and _masked(dataclasses.replace(base, name=n)):
                    self._drop(pid, "name", "name_masked")
                else:
                    new_name = n
        elif r.get("ov_aliases") is not None:
            self._drop(pid, "aliases", "alias_invalid")
        if new_name is not None:
            ov["name"], ov["aliases"] = new_name, ov_aliases
            if hired_row is not None:
                p = self._build(hired_row, name=new_name)
                ch["body"] = p.body
            ek = _nk(new_name)
            merged = {_nk(a): a for a in (*base.aliases, *ov_aliases)}
            ch["name"], ch["aliases"] = new_name, tuple(a for k, a in merged.items() if k != ek)
        out = dataclasses.replace(base, **ch) if ch else base
        for k in keys if new_name is not None else ():
            names[k] = pid  # last: nothing above can fail after this
        return out, ov

    # -- lookups -----------------------------------------------------------------------------------------
    def get(self, agent_id: str) -> Persona | None:
        return self._by_id.get(agent_id)

    def all(self) -> list[Persona]:
        return list(self._by_id.values())

    def by_name(self, display_name: str) -> Persona | None:
        return self._by_name.get(normalise(display_name))

    def base(self, agent_id: str) -> Persona | None:
        """The persona before any ov_* override (file or hired values, dept override applied)."""
        return self._base.get(agent_id)

    def overrides(self, agent_id: str) -> dict:
        """The valid overrides now in force: any of name, aliases, model, effort, tools, deny."""
        return dict(self._ov.get(agent_id, {}))

    def known_ids(self) -> set[str]:
        return set(self._known)

    def is_fired(self, agent_id: str) -> bool:
        return agent_id in self._fired

    def file_models(self) -> set[str]:
        return {m for p in self.files.all() for m in (p.model, p.cheap_model)} | {self.cheap}

    def name_keys(self) -> dict[str, str]:
        """Normalised name/alias -> persona id, fired and file personas included."""
        return dict(self._names)


def resolve_dept(dept: str) -> str:
    """Slug for a slug or a code; GrowthError dept_unknown / dept_hq_only."""
    d = (dept or "").strip()
    slug = d.lower() if d.lower() in DEPT_CODES else next((s for s, c in DEPT_CODES.items() if c == d.upper() and s not in HQ_ONLY), None)
    if slug is None and d.upper() == "HQ":
        slug = "exec"
    if slug is None:
        raise GrowthError("dept_unknown")
    if slug in HQ_ONLY:
        raise GrowthError("dept_hq_only")
    return slug


class StaffService:
    def __init__(self, ctx):
        self.ctx, self._lock = ctx, asyncio.Lock()

    @property
    def lock(self) -> asyncio.Lock:
        """Held by the hire of a member too, so that no other change of staff runs between its check and write."""
        return self._lock

    @property
    def reg(self) -> RuntimePersonaRegistry:
        return self.ctx.personas

    def _audit(self, tx, scope, ref, action, field, old, new, actor):
        return tx.execute("INSERT INTO audit_log (scope, ref, action, field, old_value, new_value, actor) "
                          "VALUES (?1,?2,?3,?4,?5,?6,?7)", scope, ref, action, field, old, new, actor.ref)

    # -- R25 ---------------------------------------------------------------------------------------------
    def _check_text(self, s: str, lo: int, hi: int, code: str) -> str:
        s = (s or "").strip()
        if not lo <= len(s) <= hi or not _NAME_OK.fullmatch(s) or re.search("discord|clyde", _nk(s)):
            raise GrowthError(code)
        return s

    async def hire(self, *, pid, name, aliases: str, role, dept, model, actor):
        reg = self.reg
        async with self._lock:
            if not reg.template_ok:
                raise GrowthError("template_invalid")
            known = reg.known_ids()
            if not isinstance(pid, str) or not _ID.fullmatch(pid):
                raise GrowthError("id_invalid")
            if pid in RESERVED_IDS:
                raise GrowthError("id_reserved")
            if pid in known:
                raise GrowthError("id_taken")
            if _suffix(pid) in {"SYSTEM", *(_suffix(k) for k in known)}:
                raise GrowthError("suffix_taken")
            name = self._check_text(name, 1, 80, "name_invalid")
            items = [a.strip() for a in (aliases or "").split(",")]
            if not 1 <= len(items) <= 10:
                raise GrowthError("alias_invalid")
            items = [self._check_text(a, 2, 32, "alias_invalid") for a in items]
            taken = reg.name_keys()
            vocab = set(taken) | known
            for n in dict.fromkeys([name, *items]):
                k = _nk(n)
                if k in taken or any(t in vocab for t in k.split()):
                    raise GrowthError("name_taken")
            role = (role or "").strip()
            if not 1 <= len(role) <= 300 or not role.isprintable() or _ROLE_BAD.search(role) or mask_secrets(role) != role:
                raise GrowthError("role_invalid")
            slug = resolve_dept(dept)
            line = f"{pid} | {name} | {slug} | {role}\nx"
            if mask_secrets(line) != line:  # G1T098-05
                raise GrowthError("role_invalid")
            if model not in reg.file_models():
                raise GrowthError("model_not_allowed")
            aliases_json = json.dumps(items, ensure_ascii=False)
            new = json.dumps({"name": name, "aliases": items, "role": role, "dept": slug, "model": model}, ensure_ascii=False)
            async with self.ctx.db.transaction() as tx:
                await tx.execute("INSERT INTO personas_runtime (id, kind, name, aliases, role, model, dept, updated_by) "
                                 "VALUES (?1,'hired',?2,?3,?4,?5,?6,?7)", pid, name, aliases_json, role, model, slug, actor.ref)
                await self._audit(tx, "persona", pid, "hire", None, None, mask_secrets(new)[:4000], actor)
            await reg.reload()
            self.ctx.log.write_log("growth", "persona.hired", "NOTICE", id=pid, dept=slug, by=actor.ref)
            p = reg.get(pid)
            if p is None:  # refused on reload (collision): nothing usable was created
                raise GrowthError("name_taken")
            return p

    # -- R26 / R27 ---------------------------------------------------------------------------------------
    def _target(self, pid: str) -> Persona:
        reg, cfg = self.reg, self.ctx.config
        p = reg.get(pid)
        if p is None:
            raise GrowthError("already_fired" if reg.is_fired(pid) else "persona_unknown")
        if pid in (cfg.intake_persona, cfg.default_agent_id) or p.dept in HQ_ONLY:
            raise GrowthError("persona_protected")
        return p

    async def _clear_head(self, code: str, pid: str, actor) -> None:
        if await self.ctx.settings.head(code) == pid:
            await self.ctx.settings.set(f"approval.head.{code.lower()}", "none", actor.ref)

    async def fire(self, pid, reason, actor):
        async with self._lock:
            p = self._target(pid)
            note = "fired: " + _clip_free(reason)
            async with self.ctx.db.transaction() as tx:
                await tx.execute("INSERT INTO personas_runtime (id, kind, status, updated_by) VALUES (?1,'override','fired',?2) "
                                 "ON CONFLICT(id) DO UPDATE SET status='fired', updated_by=excluded.updated_by, "
                                 "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')", pid, actor.ref)
                await self._audit(tx, "persona", pid, "fire", "status", "active", note, actor)
                if p.member:  # TASK-098 6.6: a removal is marked HR-made, by /fire as by the button
                    await StaffRepo(self.ctx.db).audit(pid, "fire", mask_secrets(note), actor.ref, tx=tx)
            await self.reg.reload()
            await self._clear_head(DEPT_CODES.get(p.dept, "HQ"), pid, actor)
            self.ctx.log.write_log("growth", "persona.fired", "NOTICE", id=pid, by=actor.ref)
            if p.member:
                self.ctx.log.write_log("staff", "staff.removed", "NOTICE", persona=pid,
                                       request=(await StaffRepo(self.ctx.db).member(pid))["request_id"])

    async def move(self, pid, dept, head: bool, actor) -> tuple[str, str]:
        async with self._lock:
            return await self._move(pid, dept, head, actor)

    async def _move(self, pid, dept, head, actor) -> tuple[str, str]:
        p = self._target(pid)
        new = resolve_dept(dept)
        if new == p.dept:
            raise GrowthError("same_dept")
        if head and (p.member or self.ctx.settings.is_disabled(pid)):
            raise GrowthError("head_invalid")
        old = p.dept
        async with self.ctx.db.transaction() as tx:
            await tx.execute("INSERT INTO personas_runtime (id, kind, dept, updated_by) VALUES (?1,'override',?2,?3) "
                             "ON CONFLICT(id) DO UPDATE SET dept=excluded.dept, updated_by=excluded.updated_by, "
                             "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')", pid, new, actor.ref)
            if p.member:
                await StaffRepo(self.ctx.db).set_member_dept(pid, new, tx=tx)
            await self._audit(tx, "persona", pid, "move", "dept", old, new, actor)
        await self.reg.reload()
        await self._clear_head(DEPT_CODES.get(old, "HQ"), pid, actor)
        if head:
            try:
                await self.ctx.settings.set(f"approval.head.{DEPT_CODES[new].lower()}", pid, actor.ref)
            except SettingsError:
                raise GrowthError("head_invalid") from None
        self.ctx.log.write_log("growth", "persona.moved", "NOTICE", id=pid, dept=new, by=actor.ref)
        return old, new

    # -- R28 ---------------------------------------------------------------------------------------------
    async def add_dept(self, code, name, head, channel, actor) -> str:
        st = self.ctx.settings
        async with self._lock:
            code = (code or "").strip()
            if not _CODE.fullmatch(code):
                raise GrowthError("code_invalid")
            if code in RESERVED_CODES:
                raise GrowthError("code_reserved")
            slug = code.lower()
            if code in DEPT_CODES.values() or slug in DEPT_CODES:
                raise GrowthError("code_taken")
            name = (name or "").strip()
            if not 1 <= len(name) <= 64 or not name.isprintable():
                raise GrowthError("dept_name_invalid")
            used = {n["name"].casefold() for n in await self.ctx.db.fetch("SELECT name FROM departments")}
            if name.casefold() in used | {normalise(s) for s in DEPT_CODES}:
                raise GrowthError("dept_name_taken")
            if channel:
                try:
                    channel = st.validate_channel(channel)
                except SettingsError:
                    raise GrowthError("channel_invalid") from None
            if head:
                if self._target(head).member or st.is_disabled(head):
                    raise GrowthError("head_invalid")
            async with self.ctx.db.transaction() as tx:
                await tx.execute("INSERT INTO departments (code, slug, name, created_by) VALUES (?1,?2,?3,?4)",
                                 code, slug, name, actor.ref)
                await self._audit(tx, "dept", code, "add", None, None,
                                  mask_secrets(json.dumps({"name": name, "slug": slug}, ensure_ascii=False))[:4000], actor)
            register_dept(slug, code)
            try:  # the dept row is committed; a late failure must say so instead of looking like nothing happened
                if channel:
                    await st.set(f"approval.channel.{slug}", channel, actor.ref)
                if head:
                    await self._move(head, slug, True, actor)
            except Exception as e:
                self.ctx.log.write_log("growth", "dept.add_partial", "WARNING", code=code,
                                       step=str(getattr(e, "code", type(e).__name__))[:32], by=actor.ref)
                raise GrowthError("dept_partial") from None
            self.ctx.log.write_log("growth", "dept.added", "NOTICE", code=code, by=actor.ref)
            return code

    # -- TASK-087: owner-only persona settings --------------------------------------------------------------
    async def _owner(self, actor) -> None:
        from core.approvals.service import is_owner  # lazy: keeps the approvals chain out of module import
        if not await is_owner(self.ctx.config, getattr(self.ctx, "approver_policy", None), actor):
            raise GrowthError("not_owner")

    def _persona(self, pid) -> Persona:
        p = self.reg.get(pid) if isinstance(pid, str) else None
        if p is None:
            raise GrowthError("already_fired" if isinstance(pid, str) and self.reg.is_fired(pid) else "persona_unknown")
        return p

    def _source(self, pid: str) -> str:
        return "file" if any(f.id == pid for f in self.reg.files.all()) else "hired"

    def _treg(self):
        t = getattr(self.ctx, "tools", None)
        if t is None or not hasattr(t, "grantable"):
            raise GrowthError("growth_unavailable")
        return t

    @staticmethod
    def _eff(p: Persona, tr) -> tuple[set[str], set[str]]:
        """Concrete (tools, deny) a persona has now: wildcards expand against the live registry."""
        return {n for n in tr.listed() if any(_allows(e, n) for e in p.tools)}, set(p.deny)

    async def persona_view(self, pid, actor) -> dict:
        await self._owner(actor)
        p, tr = self._persona(pid), self._treg()
        b, ov = self.reg.base(pid) or p, self.reg.overrides(pid)
        shape = lambda x: {"name": x.name, "aliases": list(x.aliases), "model": x.model, "effort": x.effort,  # noqa: E731
                           "tools": list(x.tools)}
        tools, deny = self._eff(p, tr)
        eff = shape(p)
        eff["tools"] = sorted(tools)
        return {"id": pid, "dept": p.dept, "source": self._source(pid), "base": shape(b), "override": ov or None,
                "effective": eff, "deny": sorted(deny), "grantable": sorted(tr.grantable())}

    def _name_value(self, pid, p, value) -> tuple[dict, str, tuple]:
        reg, suffix = self.reg, getattr(self.ctx.config, "persona_name_suffix", "")
        value = self._check_text(value, 1, 80, "name_invalid")
        k = _nk(value)
        if k == _nk(p.name):
            raise GrowthError("no_change")
        bare = _bare(value, suffix)
        if _common(bare):  # G1T087-05
            raise GrowthError("name_invalid")
        others = {key: v for key, v in reg.name_keys().items() if v != pid}
        vocab = set(others) | (reg.known_ids() - {pid})
        if k in others or any(t in vocab for t in k.split()) or any(bare == _bare(o, suffix) for o in others):
            raise GrowthError("name_taken")
        if self._source(pid) == "hired" and _masked(dataclasses.replace(p, name=value)):
            raise GrowthError("name_invalid")
        old = p.name
        fits = 2 <= len(old) <= 32 and _name_ok(old, 2, 32)
        keep = fits and not _common(_bare(old, suffix))
        kept: dict[str, str] = {}
        for a in (*reg.overrides(pid).get("aliases", []), *([old] if keep else [])):
            kept.pop(_nk(a), None)
            kept[_nk(a)] = a
        kept.pop(k, None)
        al = list(kept.values())[-10:]
        return ({"ov_name": value, "ov_aliases": json.dumps(al, ensure_ascii=False) if al else None}, value,
                ("alias_kept" if keep else "alias_dropped" if not fits else "alias_common",))

    def _model_value(self, p, value) -> tuple[dict, str, tuple]:
        value = (value or "").strip()
        if (why := model_problem(value)) is not None:
            raise GrowthError(why)
        from core.provider.registry import parse_model
        if parse_model(value)[0] not in getattr(self.ctx, "providers", {}):
            raise GrowthError("provider_unconfigured")
        if value == p.model:
            raise GrowthError("no_change")
        pin, pout = TOKEN[parse_model(value)[1]][:2]
        return {"ov_model": value}, value, (f"price:{pin / 1e6:g}/{pout / 1e6:g}",)

    def _tools_value(self, p, value) -> tuple[dict, str, tuple]:
        toks = (value or "").split()
        if any("*" in t for t in toks):
            raise GrowthError("tool_wildcard")
        if not 1 <= len(toks) <= 20 or not all(_TOKEN.fullmatch(t) for t in toks):
            raise GrowthError("tools_syntax")
        plus, minus = {t[1:] for t in toks if t[0] == "+"}, {t[1:] for t in toks if t[0] == "-"}
        if plus & minus:
            raise GrowthError("tool_conflict")
        tr = self._treg()
        grantable = tr.grantable()
        tools0, deny0 = self._eff(p, tr)
        tools, deny = set(tools0), set(deny0)
        for t in toks:  # validate in the order typed so the first bad token decides the code
            op, x = t[0], t[1:]
            if op == "+":
                if x in deny:
                    deny.discard(x)
                    if x in grantable or (x in tr.listed() and any(_allows(e, x) for e in (self.reg.base(p.id) or p).tools)):
                        tools.add(x)  # G2T087-01: restore what the base persona already had
                elif x in grantable:
                    tools.add(x)
                elif tr.is_override_only(x):
                    raise GrowthError("tool_not_persona")
                else:
                    raise GrowthError("tool_not_grantable")
            else:
                if tr.is_override_only(x) is None:
                    raise GrowthError("tool_unknown")
                if x in NEVER_DENY:
                    raise GrowthError("tool_not_removable")
                deny.add(x)
                tools.discard(x)
        if tools == tools0 and deny == deny0:
            raise GrowthError("no_change")
        ov = self.reg.overrides(p.id)
        cols = {"ov_tools": json.dumps(sorted(tools)) if tools != tools0 or "tools" in ov else None,
                "ov_deny": json.dumps(sorted(deny)) if deny else None}
        diff = [f"+{n}" for n in sorted((tools - tools0) | (deny0 - deny))] + [f"-{n}" for n in sorted((tools0 - tools) | (deny - deny0))]
        diff = list(dict.fromkeys(diff))
        notes = tuple(n for c, n in (("-approval_decide", "cards_to_hq"), ("-approval_escalate", "cards_to_hq"),
                                     ("+image_generate", "paid")) if c in diff)
        return cols, " ".join(diff), notes

    def _tools_audit(self, tools: set[str], deny: set[str], diff: str = "") -> str:
        j = json.dumps({"tools": sorted(tools), "deny": sorted(deny)}, separators=(",", ":"))
        # G1T087-06c: never a JSON cut off at the column limit; a long list is stored as the change plus counts
        return j if len(j) <= 4000 else f"{diff[:3000]} | tools={len(tools)} deny={len(deny)}"

    async def _write(self, tx, pid, cols: dict, actor) -> None:
        names = ", ".join(cols)  # column names are fixed literals above, never user text
        marks = ", ".join(f"?{i + 3}" for i in range(len(cols)))
        upd = ", ".join(f"{c}=excluded.{c}" for c in cols)
        await tx.execute(f"INSERT INTO personas_runtime (id, kind, {names}, updated_by) VALUES (?1,'override',{marks},?2) "
                         f"ON CONFLICT(id) DO UPDATE SET {upd}, updated_by=excluded.updated_by, "
                         "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')", pid, actor.ref, *cols.values())

    async def _clear(self, tx, pid, cols: dict, actor) -> None:
        await tx.execute(f"UPDATE personas_runtime SET {', '.join(c + '=NULL' for c in cols)}, updated_by=?2, "
                         "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?1", pid, actor.ref)

    async def _commit(self, pid, action: str, changes: list, actor, write, cols: dict) -> None:
        """One transaction: the row change and one audit row per field. A DB error rolls back and hides its text."""
        try:
            async with self.ctx.db.transaction() as tx:
                await write(tx, pid, cols, actor)
                for f, old, new in changes:
                    await self._audit(tx, "persona", pid, action, f, mask_secrets(old)[:4000], mask_secrets(new)[:4000], actor)
        except Exception as e:
            self.ctx.log.write_log("growth", "persona.set_failed", "ERROR", exc_type=type(e).__name__)
            raise GrowthError("growth_unavailable") from None

    async def _after(self, pid, fields, action, actor) -> None:
        try:
            await self.reg.reload()
        except Exception as e:  # the row is committed; say so instead of looking like nothing happened
            self.ctx.log.write_log("growth", "persona.reload_failed", "ERROR", exc_type=type(e).__name__)
            raise GrowthError("reload_failed") from None
        vm = getattr(self.ctx, "voice_manager", None)
        if "name" in fields and vm is not None:
            vm.personas_changed()
        self.ctx.log.write_log("growth", "persona.setting_changed", "NOTICE", id=pid, field=",".join(fields), action=action, by=actor.ref)

    async def persona_set(self, pid, field, value, actor) -> SetResult:
        async with self._lock:
            await self._owner(actor)
            p = self._persona(pid)
            if field not in FIELDS:
                raise GrowthError("field_invalid")
            old_audit = None
            if field == "name":
                cols, new, notes = self._name_value(pid, p, value)
                old = p.name
            elif field == "model":
                cols, new, notes = self._model_value(p, value)
                old = p.model
            elif field == "effort":
                new = (value or "").strip()
                if new not in ("low", "medium", "high"):
                    raise GrowthError("effort_invalid")
                if new == p.effort:
                    raise GrowthError("no_change")
                cols, notes, old = {"ov_effort": new}, (), p.effort
            else:
                cols, new, notes = self._tools_value(p, value)
                t0, d0 = self._eff(p, self._treg())
                old = f"tools={len(t0)} blocked={len(d0)}"
                t1 = set(json.loads(cols["ov_tools"])) if cols["ov_tools"] else t0
                d1 = set(json.loads(cols["ov_deny"])) if cols["ov_deny"] else set()
                old_audit, new_audit = self._tools_audit(t0, d0), self._tools_audit(t1, d1, new)
            if old_audit is None:
                old_audit, new_audit = old, new
            await self._commit(pid, "set", [(field, old_audit, new_audit)], actor, self._write, cols)
            await self._after(pid, [field], "set", actor)
            return _result(old, new, *notes)

    async def persona_reset(self, pid, field, actor) -> list[str]:
        async with self._lock:
            await self._owner(actor)
            p = self._persona(pid)
            if field != "all" and field not in FIELDS:
                raise GrowthError("field_invalid")
            want = FIELDS if field == "all" else (field,)
            row = await self.ctx.db.fetchrow("SELECT * FROM personas_runtime WHERE id=?1", pid)
            have = [f for f in want if row is not None and any(row.get(c) is not None for c in _COLS[f])]
            if not have:
                raise GrowthError("nothing_to_reset")
            b, tr = self.reg.base(pid) or p, None
            changes = []
            for f in have:
                if f == "tools":
                    tr = self._treg()
                    t0, d0 = self._eff(p, tr)
                    changes.append((f, self._tools_audit(t0, d0), self._tools_audit(*self._eff(b, tr))))
                else:
                    changes.append((f, str(getattr(p, f)), str(getattr(b, f))))
            cols = {c: None for f in have for c in _COLS[f]}
            await self._commit(pid, "reset", changes, actor, self._clear, cols)
            await self._after(pid, have, "reset", actor)
            return have
