"""Runtime settings (spec R9, Gate 1 T031-07). Effective value = DB row -> config/constant seed.
Read from the DB on every call (no cache). Must not import core.discord: the channel resolver is injected."""
import re

from core.approvals.depts import CHANNEL_SEEDS, DEFAULT_HEADS, DEPT_CODES, DEPT_SLUGS, HQ_ONLY, code_of

_INT = re.compile(r"^[0-9]{1,12}$")
_SNOW = re.compile(r"^[0-9]{17,20}$")
THRESHOLD_DEFAULT = 10_000
_INTS = {"approval.hq_threshold_thb": (1, 100_000_000), "approval.ttl_h": (1, 168),
         "approval.rate_per_day": (1, 100), "approval.ai_daily_max": (0, 200),
         "growth.lessons_per_day": (0, 50), "growth.overlay_max_chars": (500, 6000),
         "mcp.calls_per_min": (1, 120), "mcp.writes_per_min": (1, 60),
         "artifact.build_timeout_s": (600, 3600), "artifact.worker_max_turns": (5, 200),
         "code.task_timeout_s": (900, 3600),
         "code.worker_max_turns": (5, 200), "code.workspace_max_mb": (50, 2000),
         "loop.repeat_max": (0, 8), "loop.human_gap_turns": (0, 10000), "loop.spend_10min_cents": (0, 1000000),  # TASK-067
         "spend.alert_cents": (0, 10_000_000),  # TASK-082: 0 = off
         "spend.daily_ceiling_cents": (0, 10_000_000),  # RT-B-06: 0 = no ceiling
         "growth.self_grow.hour": (0, 23),  # TASK-089
         "projects.default_budget_usd": (1, 1000)}  # TASK-094
_CODE_SEEDS = {"code.enabled": "off",
               "code.task_timeout_s": "2400", "code.worker_max_turns": "80", "code.workspace_max_mb": "1500"}  # this repo clone + worker venv went past 500 MB on the VPS
_SELF_SEEDS = {"code.self_enabled": "off", "tools.self.enabled": "off"}  # TASK-088: owner turns on after probes + Gate 2
_GROW_SEEDS = {"growth.self_grow.enabled": "off", "growth.self_grow.hour": "3"}  # TASK-089: only a Founder turns it on (command layer)
_FIX_SEEDS = {"fixes.enabled": "off", "fixes.auto_merge": "off"}  # TASK-099: only a Founder turns these on (command layer)
_DOCS_SEEDS = {"docs.enabled": "off", "docs.in_projects": "off"}  # TASK-100, 101: only a Founder turns these on (command layer)
_TOOL_SEEDS = {k: "off" for k in ("tools.link.enabled", "tools.pdf.enabled", "tools.docs.enabled", "tools.image.enabled",
                                        "tools.code.enabled", "tools.cmd.enabled",
                                        "tools.browser.enabled", "tools.compression.enabled", "tools.music.enabled", "tools.security.enabled",
                                        "tools.security_code.enabled", "tools.security_site.enabled",
                                        "tools.doc.enabled", "tools.search.enabled", "tools.calc.enabled",
                                        "tools.audio.enabled", "tools.screen.enabled", "tools.data.enabled",
                                        "tools.video.enabled", "tools.file.enabled", "tools.library.enabled")}  # Gate 1: all off until Gate 2
_ART_SEEDS = {"artifact.enabled": "on",
              "artifact.build_timeout_s": "1800", "artifact.worker_max_turns": "60"}
_LOOP_SEEDS = {"loop.repeat_max": "3", "loop.human_gap_turns": "0", "loop.spend_10min_cents": "1000"}
_PROJ_SEEDS = {"projects.enabled": "off", "projects.default_budget_usd": "20", "qa.lenses": "off", "staff.auto_hire": "off"}  # TASK-094, 098: only a Founder turns these on (command layer)
_REM_SEEDS = {"reminders.enabled": "off", "reminders.task_due": "on", "reminders.digest_channel": "none"}  # TASK-066
_SPEND_SEEDS = {"spend.report_channel": "admin", "spend.alert_cents": "2000",
                "spend.daily_ceiling_cents": "3000"}  # TASK-082, RT-B-06
_LIB_SEEDS = {"library.drive_general": "none", "library.drive_founder": "none"}  # TASK-083: Drive root folder ids
_DRIVE_ID = re.compile(r"^[A-Za-z0-9_-]{10,128}$")
_CODES = tuple(DEPT_CODES[s].lower() for s in DEPT_SLUGS)
# a list: register_dept extends it in place, so every importer sees new departments (TASK-033 R21)
KEYS = [*_INTS, "approval.ai_enabled", "mcp.enabled", "artifact.enabled", "code.enabled", *_SELF_SEEDS, "growth.self_grow.enabled", "projects.enabled", "qa.lenses", "staff.auto_hire", *_FIX_SEEDS, *_DOCS_SEEDS, *_TOOL_SEEDS, *_REM_SEEDS, "spend.report_channel", *_LIB_SEEDS, *(f"approval.channel.{c}" for c in _CODES), *(f"approval.head.{c}" for c in _CODES),
        *(f"dept.channel.{c}" for c in _CODES)]  # dept.channel: TASK-068 huddle chat channel


def register_dept(slug: str, code: str) -> None:
    """Idempotent; mutates DEPT_CODES, DEPT_SLUGS and KEYS in place."""
    DEPT_CODES[slug] = code
    if slug not in DEPT_SLUGS:
        DEPT_SLUGS.append(slug)
    for k in (f"approval.channel.{code.lower()}", f"approval.head.{code.lower()}", f"dept.channel.{code.lower()}"):
        if k not in KEYS:
            KEYS.append(k)


class SettingsError(Exception):
    """code: unknown_key | invalid_value"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class SettingsService:
    def __init__(self, db, config, log, personas=None):
        self.db, self.cfg, self.log, self.personas = db, config, log, personas
        self.channel_ok = None   # injected by the Discord layer: (channel_id) -> bool; None = refuse every channel
        self.is_disabled = lambda pid: False  # injected: persona client disabled

    # -- seeds / reads -----------------------------------------------------------------------------------
    def seed(self, key: str) -> str:
        if key == "approval.ttl_h":
            return str(getattr(self.cfg, "approval_ttl_h", 24))
        if key == "approval.hq_threshold_thb":
            return str(THRESHOLD_DEFAULT)
        if key == "approval.rate_per_day":
            return "10"
        if key == "approval.ai_daily_max":
            return "20"
        if key == "approval.ai_enabled":
            return "on"
        if key == "mcp.enabled":
            return "on"
        if key == "mcp.calls_per_min":
            return "20"
        if key == "mcp.writes_per_min":
            return "6"
        if key in _LOOP_SEEDS:
            return _LOOP_SEEDS[key]
        if key in _PROJ_SEEDS:
            return _PROJ_SEEDS[key]
        if key in _ART_SEEDS:
            return _ART_SEEDS[key]
        if key in _CODE_SEEDS:
            return _CODE_SEEDS[key]
        if key in _GROW_SEEDS:
            return _GROW_SEEDS[key]
        if key in _FIX_SEEDS:
            return _FIX_SEEDS[key]
        if key in _DOCS_SEEDS:
            return _DOCS_SEEDS[key]
        if key in _TOOL_SEEDS:
            return _TOOL_SEEDS[key]
        if key in _SELF_SEEDS:
            return _SELF_SEEDS[key]
        if key in _REM_SEEDS:
            return _REM_SEEDS[key]
        if key in _SPEND_SEEDS:
            return _SPEND_SEEDS[key]
        if key in _LIB_SEEDS:
            return _LIB_SEEDS[key]
        if key == "growth.lessons_per_day":
            return "3"
        if key == "growth.overlay_max_chars":
            return "3000"
        if key.startswith("dept.channel."):  # G068-02: never falls through to DEFAULT_HEADS
            return "none"
        code = key.rsplit(".", 1)[1]
        slug = next(s for s in DEPT_SLUGS if DEPT_CODES[s].lower() == code)
        if key.startswith("approval.channel."):
            return str(CHANNEL_SEEDS.get(slug, "hq"))
        return DEFAULT_HEADS.get(slug, "none")

    async def get(self, key: str) -> str:
        if key not in KEYS:
            raise SettingsError("unknown_key")
        v = await self.db.fetchval("SELECT value FROM settings WHERE key=?1", key)
        return v if v is not None else self.seed(key)

    async def _int(self, key: str) -> int:
        try:
            return int(await self.get(key))
        except ValueError:
            return int(self.seed(key))

    async def threshold(self) -> int: return await self._int("approval.hq_threshold_thb")
    async def ttl_h(self) -> int: return await self._int("approval.ttl_h")
    async def rate_per_day(self) -> int: return await self._int("approval.rate_per_day")
    async def ai_daily_max(self) -> int: return await self._int("approval.ai_daily_max")
    async def lessons_per_day(self) -> int: return await self._int("growth.lessons_per_day")
    async def overlay_max_chars(self) -> int: return await self._int("growth.overlay_max_chars")
    async def ai_enabled(self) -> bool: return await self.get("approval.ai_enabled") == "on"
    async def mcp_enabled(self) -> bool: return await self.get("mcp.enabled") == "on"
    async def artifact_enabled(self) -> bool: return await self.get("artifact.enabled") == "on"
    async def artifact_int(self, key: str) -> int: return await self._int(key)
    async def code_enabled(self) -> bool: return await self.get("code.enabled") == "on"
    async def code_int(self, key: str) -> int: return await self._int(key)
    async def tool_enabled(self, key: str) -> bool: return await self.get(key) == "on"
    async def self_enabled(self, key: str) -> bool: return await self.get(key) == "on"

    async def approval_channel(self, code: str) -> str:
        """'hq' or a snowflake text. Unknown code -> hq."""
        k = f"approval.channel.{code.lower()}"
        return await self.get(k) if k in KEYS else "hq"

    async def head(self, code: str) -> str | None:
        k = f"approval.head.{code.lower()}"
        v = await self.get(k) if k in KEYS else "none"
        return None if v == "none" else v

    # -- validation --------------------------------------------------------------------------------------
    def validate_channel(self, raw: str) -> str:
        """'hq' or an allowlisted snowflake that is neither the settings nor the admin channel."""
        raw = (raw or "").strip()
        if raw.lower() == "hq":
            return "hq"
        if not _SNOW.fullmatch(raw):
            raise SettingsError("invalid_value")
        cid = int(raw)
        if cid in (getattr(self.cfg, "settings_channel_id", None), self.cfg.admin_notify_channel_id) \
                or self.channel_ok is None or not self.channel_ok(cid):
            raise SettingsError("invalid_value")
        return str(cid)

    def validate(self, key: str, raw: str) -> str:
        if key not in KEYS:
            raise SettingsError("unknown_key")
        raw = (raw or "").strip()
        bad = SettingsError("invalid_value")
        if key in _INTS:
            s = raw.replace(",", "")
            lo, hi = _INTS[key]
            if not _INT.fullmatch(s) or not lo <= int(s) <= hi or (key == "loop.repeat_max" and int(s) == 1):  # G067-04
                raise bad
            return str(int(s))
        if key in ("approval.ai_enabled", "mcp.enabled", "artifact.enabled", "code.enabled", "reminders.enabled", "reminders.task_due", "growth.self_grow.enabled", "projects.enabled", "qa.lenses", "staff.auto_hire", *_FIX_SEEDS, *_DOCS_SEEDS, *_SELF_SEEDS, *_TOOL_SEEDS):
            if raw.lower() not in ("on", "off"):
                raise bad
            return raw.lower()
        if key == "reminders.digest_channel":
            low = raw.lower()
            if low == "none":
                return "none"
            if low == "hq" or (raw.isdigit() and int(raw) == self.cfg.approval_channel_id):
                raise bad
            return self.validate_channel(raw)
        if key in _LIB_SEEDS:  # TASK-083: a Drive folder id, never model-written
            if raw.lower() == "none":
                return "none"
            if not _DRIVE_ID.fullmatch(raw):
                raise bad
            return raw
        if key == "spend.report_channel":  # TASK-082: 'admin' goes to the System line, never a persona
            low = raw.lower()
            if low in ("admin", "none"):
                return low
            if low == "hq" or (raw.isdigit() and int(raw) == self.cfg.approval_channel_id):
                raise bad
            return self.validate_channel(raw)
        if key.startswith("dept.channel."):  # G068-02; uniqueness and approval-value checks are async, in set()
            if raw.lower() == "none":
                return "none"
            if raw.lower() == "hq" or (raw.isdigit() and int(raw) in self._reserved()):
                raise bad
            return self.validate_channel(raw)
        code = key.rsplit(".", 1)[1]
        if key.startswith("approval.channel."):
            return self.validate_channel(raw)
        if raw.lower() == "none":
            return "none"
        p = self.personas.get(raw) if self.personas is not None else None
        if p is None or code_of(p.dept) != code.upper() or p.dept in HQ_ONLY or self.is_disabled(p.id) \
                or getattr(p, "member", False):  # TASK-098: a member is never a head
            raise bad
        return p.id

    def _reserved(self) -> tuple:
        c = self.cfg
        return (c.approval_channel_id, getattr(c, "settings_channel_id", None), c.admin_notify_channel_id)

    async def _clash(self, key: str, val: str) -> bool:
        """A dept.channel value may not equal any approval.channel.* or another dept.channel.* value, and an
        approval.channel value may not equal a dept.channel.* value (both directions, G068-02)."""
        pre = ("approval.channel.", "dept.channel.") if key.startswith("dept.channel.") else ("dept.channel.",)
        return any([k != key and k.startswith(pre) and await self.get(k) == val for k in KEYS])

    async def dept_channel(self, code: str) -> int | None:
        """Mapped chat channel of a department, re-checked at use; None when unmapped or no longer valid (fail closed)."""
        key = f"dept.channel.{code.lower()}"
        try:
            v = await self.get(key) if key in KEYS else "none"
            if v == "none" or v != self.validate(key, v) or await self._clash(key, v):
                return None
            return int(v)
        except SettingsError:
            return None

    async def dept_for_channel(self, cid: int) -> str | None:
        """Department code whose mapped channel is exactly cid (threads never match); None when none or ambiguous."""
        hits = [k.rsplit(".", 1)[1] for k in KEYS if k.startswith("dept.channel.") and await self.get(k) == str(cid)]
        return hits[0].upper() if len(hits) == 1 and await self.dept_channel(hits[0]) == cid else None

    # -- writes ------------------------------------------------------------------------------------------
    async def set(self, key: str, raw: str, actor_ref: str) -> tuple[str, str]:
        val = self.validate(key, raw)
        if key.startswith(("dept.channel.", "approval.channel.")) and val not in ("none", "hq") and await self._clash(key, val):
            raise SettingsError("invalid_value")  # shortcut: check-then-write is not atomic, fine for an approver-only command
        if key in _LIB_SEEDS and val != "none" and val == await self.get(next(k for k in _LIB_SEEDS if k != key)):
            raise SettingsError("invalid_value")  # G1T083-06b: General and Founder roots must differ
        async with self.db.transaction() as tx:
            old = await tx.fetchval("SELECT value FROM settings WHERE key=?1", key)
            await tx.execute(
                "INSERT INTO settings (key, value, updated_by) VALUES (?1,?2,?3) ON CONFLICT(key) DO UPDATE SET "
                "value=excluded.value, updated_by=excluded.updated_by, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')",
                key, val, actor_ref)
            await tx.execute("INSERT INTO audit_log (scope, ref, action, old_value, new_value, actor) "
                             "VALUES ('setting', ?1, 'set', ?2, ?3, ?4)", key, old, val, actor_ref)
        self.log.write_log("settings", "settings.changed", "NOTICE", id=key, by=actor_ref, status="set")
        return old if old is not None else self.seed(key), val

    async def reset(self, key: str, actor_ref: str) -> str:
        if key not in KEYS:
            raise SettingsError("unknown_key")
        async with self.db.transaction() as tx:
            old = await tx.fetchval("SELECT value FROM settings WHERE key=?1", key)
            await tx.execute("DELETE FROM settings WHERE key=?1", key)
            await tx.execute("INSERT INTO audit_log (scope, ref, action, old_value, new_value, actor) "
                             "VALUES ('setting', ?1, 'reset', ?2, ?3, ?4)", key, old, self.seed(key), actor_ref)
        self.log.write_log("settings", "settings.changed", "NOTICE", id=key, by=actor_ref, status="reset")
        return self.seed(key)

    async def view(self, key: str | None = None) -> list[tuple[str, str, str]]:
        """(key, effective value, 'db'|'default')."""
        keys = KEYS if key is None else (key,)
        if key is not None and key not in KEYS:
            raise SettingsError("unknown_key")
        rows = {r["key"]: r["value"] for r in await self.db.fetch("SELECT key, value FROM settings")}
        return [(k, rows.get(k, self.seed(k)), "db" if k in rows else "default") for k in keys]
