import json
import threading
import urllib.parse

MIN_SECRET_LEN = 12
_lock = threading.Lock()
_exact: tuple[str, ...] = ()


def _forms(v: str) -> set[str]:
    return {v, urllib.parse.quote(v, safe=""), json.dumps(v)[1:-1]}


def set_exact(values) -> None:
    """Called once by Config.load with DISCORD_BOT_TOKEN, ANTHROPIC_API_KEY, GOOGLE_API_TOKEN."""
    global _exact
    out: set[str] = set()
    for v in values:
        if v and len(v) >= MIN_SECRET_LEN:
            out |= _forms(v)
    with _lock:
        _exact = tuple(sorted(out, key=len, reverse=True))


def add_exact(v: str) -> None:
    """Runtime secrets, e.g. cached webhook tokens (G1-13)."""
    global _exact
    if v and len(v) >= MIN_SECRET_LEN:
        with _lock:
            _exact = tuple(sorted(set(_exact) | _forms(v), key=len, reverse=True))


def exact_values() -> tuple[str, ...]:
    return _exact


# ---- regexes and masking (spec 5.4 as amended by 10.3.4) ----
import re

_REGEXES = (
    (re.compile(r"[MNO][A-Za-z\d_-]{23,25}\.[A-Za-z\d_-]{6}\.[A-Za-z\d_-]{27,}"), "***"),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}"), "***"),
    # RT-B-08: OpenAI-style keys, JWTs, AWS key ids, URL basic auth (password only); (?<=\\[nrt]): JSON-escaped text (G2T090-04)
    (re.compile(r"(?:\b|(?<=\\[nrt]))sk-(?:proj-)?[A-Za-z0-9_-]{20,}"), "***"),
    (re.compile(r"(?:(?<![\w-])|(?<=\\[nrt]))eyJ[\w-]{5,}\.eyJ[\w-]{5,}\.[\w-]+"), "***"),  # lookbehind, not \b: "eyJ-"*n was quadratic
    (re.compile(r"(?:\b|(?<=\\[nrt]))AKIA[0-9A-Z]{16}\b"), "***"),
    (re.compile(r"(\b[a-z][a-z0-9+.-]{1,20}://[^:/@\s]{0,100}:)[^@\s/]{1,200}@", re.I), r"\1***@"),
    (re.compile(r"AIza[0-9A-Za-z_-]{35}"), "***"),
    (re.compile(r"discord(?:app)?\.com/api/webhooks/\d+/[A-Za-z0-9_-]+"), "***"),
    (re.compile(r"(postgres(?:ql)?(?:\+\w+)?://[^:/\s]+:)[^@\s]+@"), r"\1***@"),
    (re.compile(r"(?i)\bBearer\s+[^\s*][^\s]*"), "Bearer ***"),
    (re.compile(r"(?im)^([^\S\n]*(?:x-api-key|x-goog-api-key|authorization)\s*[:=]\s*)\S.*$"), r"\1***"),  # not \s: "\n"*n was quadratic
    (re.compile(r"ya29\.[\w-]+"), "***"),
    (re.compile(r"/webhooks/\d+/[\w-]{60,}"), "/webhooks/***"),
    # TASK-040 MCP tokens (spec 3.8); Hostinger has no known shape, so exact-value only
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}"), "***"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{22,}"), "***"),
    (re.compile(r"pk_[0-9]+_[A-Z0-9]{20,}"), "***"),
    (re.compile(r"GOCSPX-[A-Za-z0-9_-]{20,}"), "***"),
    (re.compile(r"1//[0-9A-Za-z_-]{30,}"), "***"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "***"),
)
_KEY = re.compile(r"(?i)(^|[_-])(token|secret|password|passwd|api[_-]?key|authorization|cookies?)$")


def mask_secrets(s: str) -> str:
    for v in _exact:
        s = s.replace(v, "***")
    for rx, rep in _REGEXES:
        s = rx.sub(rep, s)
    return s


# G2T090-06, log lines only (tool results and Discord text need real addresses). Lookbehind + possessive: linear on long runs.
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]++@[\w-]++(?:\.[\w-]++)+")
_THAI_ID = re.compile(r"(?<!\d)\d[- ]?\d{4}[- ]?\d{5}[- ]?\d{2}[- ]?\d(?!\d)")  # spaces: as printed on the card


def _thai_id(m) -> str:
    """The check digit keeps most 13-digit numbers that are not an ID (ms timestamps) readable."""
    d = [int(c) for c in m.group(0) if c not in "- "]
    return "<id>" if (11 - sum(x * (13 - i) for i, x in enumerate(d[:12])) % 11) % 10 == d[12] else m.group(0)


def mask_log(s: str) -> str:
    return _THAI_ID.sub(_thai_id, _EMAIL.sub("<email>", mask_secrets(s)))


def mask_obj(o, f=mask_secrets):
    """Recursive: key-name masking (any value type) plus string masking with f; tuples/lists/dicts kept in shape."""
    if isinstance(o, str):
        return f(o)
    if isinstance(o, (int, float, bool)) or o is None:
        return o
    if isinstance(o, dict):
        return {k: ("***" if isinstance(k, str) and _KEY.search(k) else mask_obj(v, f)) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return type(o)(mask_obj(v, f) for v in o) if type(o) in (list, tuple) else [mask_obj(v, f) for v in o]
    return f(str(o))
