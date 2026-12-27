"""TASK-099 (spec 4.2, 4.3): pure rules of the fix intake: the group key, the fixed verdicts, the stored line."""
import re

BUFFER_MAX = 2000  # signals held between two ticks; also the bound of the seen keys
TOKENS_MAX = 10  # per (system, event); a further one becomes "other"
TOKEN_LEN, SYSTEM_LEN, LINE_LEN, LINES_KEPT = 160, 60, 400, 5

_BAD = re.compile(r"[^a-z0-9_.-]")
_BAD_PLACE = re.compile(r"[^A-Za-z0-9_.-]")  # "<lambda>", "<module>": the token column refuses them
_EVENT = re.compile(r"[A-Za-z0-9_.]{1,64}")
_NOT_BASE = re.compile(r"[0-9]+|CT-.*|<text>")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,30}")


def _system(sig) -> str:
    return _BAD.sub("_", str(sig.system).lower())[:SYSTEM_LEN] or "other"


def _event(sig) -> str:
    return sig.event if _EVENT.fullmatch(sig.event) else "other"


def key_of(sig) -> tuple[str, str, str]:
    """(system, event, token); token is base or base:<file stem>:<function>, base never holds a ":"."""
    base = "-"
    for name in ("error", "exc_type", "reason", "code"):
        v = sig.fields.get(name)
        if v and not _NOT_BASE.fullmatch(v):
            base = v.replace(":", ".")
            break
    token = base
    if sig.frames:
        f = sig.frames[-1]
        stem = f.file.rsplit("/", 1)[-1].removesuffix(".py")
        placed = f"{base}:{_BAD_PLACE.sub('_', stem)}:{_BAD_PLACE.sub('_', f.func)}"
        if len(placed) <= TOKEN_LEN:
            token = placed
    return _system(sig), _event(sig), token


_OWN_EVENTS = ("code.", "selfpr.", "gap.", "growth.self_grow.", "self_tool.")
_SETTINGS = frozenset({"settings.changed", "settings.denied"})
_MCP_NOTICE = frozenset("mcp.tool_changed mcp.tool_unpinned mcp.tool_missing mcp.tool_invalid mcp.tool_unclassified".split())
_MCP_OUTSIDE = frozenset("mcp.session_ended mcp.server_down mcp.auth_required".split())
_PROVIDER_EVENTS = frozenset("agent.retry agent.run_failed gcache.fallback".split())
_PROVIDER_SYSTEMS = frozenset({"voice", "tts", "stt"})
_PROVIDER_BASES = frozenset("provider_timeout provider_unavailable timeout unavailable rate_limited run_timeout safety".split())
_NETWORK = frozenset("""ConnectionError ConnectionResetError ConnectionRefusedError ConnectionAbortedError BrokenPipeError
ClientConnectorError ClientConnectorDNSError ClientOSError ServerDisconnectedError ConnectionClosed ConnectTimeout ReadTimeout
ConnectError ReadError RemoteProtocolError gaierror DiscordServerError GatewayNotFound""".split())
_TIMEOUT_SYSTEMS = frozenset({"discord", "voice", "mcp", "logforward", "provider", "spend"})
_ACTS = frozenset("""approval.ai_decided approval.ai_denied approval.denied approval.escalated approval.overridden command.denied
budget.command_refused spend.ceiling_hit tokens.expiring bot.restart persona.hired persona.fired persona.moved persona.setting_changed
persona.nick dept.added artifact.enabled artifact.disabled artifact.archived agent.tool_denied""".split())


def rule_of(sig, base) -> tuple[str, str] | None:
    """(verdict, rule id) for what needs no model call, first match; None goes to triage."""
    system, event = _system(sig), _event(sig)
    if event.startswith(_OWN_EVENTS) or system.startswith(("core.code.", "core.growth.")):
        return "notice", "R-1"
    if event in _SETTINGS:
        return "notice", "R-2"
    if event in _MCP_NOTICE:
        return "notice", "R-3"
    if event in _MCP_OUTSIDE:
        return "outside", "R-3b"
    if (event in _PROVIDER_EVENTS or system in _PROVIDER_SYSTEMS) and base in _PROVIDER_BASES:
        return "outside", "R-4"
    if base in _NETWORK or (base == "TimeoutError" and system in _TIMEOUT_SYSTEMS) or (event == "lib.log" and not sig.frames):
        return "outside", "R-5"
    if event in _ACTS or event.startswith("loop."):
        return "notice", "R-6"
    return None


def line_of(sig) -> str:
    fields = "".join(f" {k}={v}" for k, v in sig.fields.items() if k != "run" and _NAME.fullmatch(k))
    return f"{sig.at[:19]}Z {sig.level} {_system(sig)} {_event(sig)}{fields}"[:LINE_LEN]
