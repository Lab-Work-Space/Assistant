"""JSON logger with secret masking (spec 5.4 as amended by 10.3, 10.9.5, 10.13.4)."""
import errno
import json
import logging
import os
import re
import stat
import sys
import threading
import traceback
from datetime import datetime, timezone
from typing import NamedTuple

from core.functions.logs import masking

LIBRARY_LOGGERS = ("httpx", "httpcore", "discord", "discord.gateway", "discord.http", "aiohttp", "mcp",
                   "google_genai")  # google_genai: per-call "AFC is enabled" INFO noise


class LogDirError(Exception):
    pass


def debug_bodies() -> bool:
    """Message-body logging is on only when the PROCESS env says LOG_LEVEL=DEBUG (re-read each call; RC-3)."""
    return os.environ.get("LOG_LEVEL") == "DEBUG"


def prepare_log_dir(path: str) -> str:
    """Create LOG_DIR 0700; refuse symlink, foreign owner or group/other access (10.9.5)."""
    if os.path.islink(path):
        raise LogDirError("log_dir_symlink")
    os.makedirs(path, mode=0o700, exist_ok=True)
    if os.path.islink(path):
        raise LogDirError("log_dir_symlink")
    st = os.stat(path)
    if st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise LogDirError("log_dir_insecure")
    return path


def _open_log(path: str) -> int:
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_nlink != 1:
        os.close(fd)
        raise LogDirError("log_file_insecure")
    return fd


# TASK-099 spec 4.1: what the fix service gets. Never message text.
VALUE_RE = re.compile(
    r"(?!.*[0-9]{7})(?:_?[A-Za-z][A-Za-z0-9_]{0,39}(?::[A-Za-z0-9_]{1,40})?|[0-9]{1,6}|CT-[A-Z]{2,4}-[0-9]{4,})")
_VALUE_FIELDS = frozenset("error reason code status kind exc_type event n tries count lens hook exit rc".split())
_NAME_FIELDS = frozenset(("tool", "provider", "service"))  # FixService.on_signal keeps only registered names
_NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_EVENT_RE = re.compile(r"[A-Za-z0-9_.]{1,64}")
_WORD_RE = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+")  # the first word of a log template, e.g. "gap.init_failed"
_RUN_RE = re.compile(r"[0-9a-f]{32}")
_ROOT = os.path.realpath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


class Frame(NamedTuple):
    file: str  # relative, e.g. "core/tasks/repo.py"
    func: str
    line: int


class Signal(NamedTuple):
    at: str  # UTC, milliseconds, "Z"
    system: str
    event: str
    level: str  # WARNING | ERROR | CRITICAL
    fields: dict  # name -> validated value
    frames: tuple  # Frame, innermost last, at most 3
    outside: bool = False  # the exception comes from another service or the network (`_outside`), so not from our code


def _value(name: str, v) -> str:
    rx = VALUE_RE if name in _VALUE_FIELDS else _NAME_RE if name in _NAME_FIELDS else None
    if rx is not None and v is not None:  # None is no value, not the token "None"
        s = str(v)
        if len(s) <= 100:  # nothing longer is kept; bounds the masking regexes
            s = masking.mask_log(s)
            if rx.fullmatch(s):
                return s
    return "<text>"


def _frames(tb) -> tuple:
    out = []
    for f, line in traceback.walk_tb(tb):
        rel = os.path.relpath(os.path.realpath(f.f_code.co_filename), _ROOT).replace(os.sep, "/")
        if rel.startswith(("core/", "tools/")) and not rel.startswith(("core/functions/", "core/db/")) and rel.endswith(".py"):
            out.append(Frame(rel, f.f_code.co_name, line))
    return tuple(out[-3:])


# Errors of another service or the network, by (first part of the module, class name) anywhere in the class's MRO; by name, so
# that logging imports none of these libraries. A class that is not here is ours.
_OUTSIDE = frozenset({
    ("core", "ProviderError"), ("core", "HostError"), ("core", "LineTooLong"),  # model and speech providers, MCP servers
    ("mcp", "McpError"), ("anyio", "ClosedResourceError"), ("anyio", "BrokenResourceError"), ("anyio", "EndOfStream"),
    ("anthropic", "APIError"), ("google", "APIError"),
    ("discord", "HTTPException"), ("discord", "ConnectionClosed"), ("discord", "GatewayNotFound"),
    ("httpx", "HTTPError"), ("aiohttp", "ClientError"), ("urllib", "URLError"),
    ("builtins", "ConnectionError"), ("builtins", "TimeoutError"), ("socket", "gaierror"), ("socket", "herror"), ("ssl", "SSLError")})
_NET_ERRNO = frozenset({errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL})  # a plain OSError


def _outside(e) -> bool:
    while isinstance(getattr(e, "original", None), BaseException):  # discord wraps the real error of a command
        e = e.original
    if isinstance(e, BaseExceptionGroup):
        return all(map(_outside, e.exceptions))
    if isinstance(e, OSError) and e.errno in _NET_ERRNO:
        return True
    return any((k.__module__.split(".")[0], k.__name__) in _OUTSIDE for k in type(e).__mro__)


def _signal(system, message, level: str, fields: dict, exc, rec) -> Signal:
    tb = getattr(exc, "__traceback__", None) or (rec and rec.exc_info and rec.exc_info[2]) or sys.exc_info()[2]
    err = exc or (rec and rec.exc_info and rec.exc_info[1]) or sys.exc_info()[1]
    if rec is not None and rec.name.startswith(("core.", "tools.")):  # our own loggers all arrive as "lib.log"
        word = str(rec.msg).split(None, 1)[:1]  # the template, never the filled-in text
        message = word[0] if word and _WORD_RE.fullmatch(word[0]) else rec.funcName
    event = masking.mask_secrets(str(message))
    kept = {k: _value(k, v) for k, v in fields.items() if k != "run"}
    run = str(fields.get("run", ""))
    if _RUN_RE.fullmatch(run):
        kept["run"] = run
    return Signal(datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                  masking.mask_secrets(str(system)), event if _EVENT_RE.fullmatch(event) else "other", level, kept, _frames(tb),
                  _outside(err))


class Log:
    """NOTICE: a permitted act that worked (a setting changed, a persona hired). People see it in #bot-log; it is never a fault."""

    def __init__(self, log_file: str, stdout: bool = True):
        self.log_file, self.stdout = log_file, stdout  # stdout=False: file only (CLI); True stays default for containers
        self._lock = threading.RLock()  # a garbage collection inside write_log can log again on the same thread
        self.tap = None  # 12.14.4: (level, rendered line) hook for the System forwarder; set only by core/__main__
        self.signal = None  # TASK-089: (system, event) hook for GapService, ERROR and CRITICAL only; separate from tap
        self.fix = None  # TASK-099: (Signal) hook for FixService, WARNING and above
        self._fd = _open_log(log_file)  # startup may fail; writes never raise

    def _render(self, system: str, message: str, level: str, fields: dict) -> str:
        def failure() -> str:
            return json.dumps({"event": "log.masking_failure", "system": masking.mask_secrets(str(system))})
        try:
            rec = {"ts": datetime.now(timezone.utc).isoformat(), "level": str(level),
                   "system": masking.mask_secrets(str(system)), "event": masking.mask_secrets(str(message)),
                   "fields": masking.mask_obj(fields, masking.mask_log)}
            line = json.dumps(rec, ensure_ascii=True)
            if any(v in line for v in masking.exact_values()):
                return failure()
            json.loads(line)
            return line
        except Exception:
            return failure()

    def write_log(self, system: str, message: str, level: str = "INFO", *, _exc=None, _rec=None, **fields) -> None:
        """_exc and _rec only give the hook the place of the fault; they are never rendered."""
        try:
            line = self._render(system, message, level, fields)
            data = (line + "\n").encode()
            with self._lock:
                if self.stdout:
                    sys.stdout.write(data.decode())
                    sys.stdout.flush()
                if self._fd is not None:
                    os.write(self._fd, data)
        except Exception:
            return
        tap, lv = self.tap, str(level).upper()  # S1214-03: after _lock is released, tap read once
        if tap and lv in ("NOTICE", "WARNING", "ERROR", "CRITICAL"):
            try:
                tap(lv, line)
            except Exception:
                pass
        sig = self.signal
        if sig is not None and lv in ("ERROR", "CRITICAL"):
            try:
                sig(str(system), str(message))
            except Exception:
                pass
        fix = self.fix
        if fix is not None and lv in ("WARNING", "ERROR", "CRITICAL"):
            try:
                fix(_signal(system, message, lv, fields, _exc, _rec))
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None


class MaskingHandler(logging.Handler):
    """Routes library/root log records through Log with the same masking. No traceback text, type only."""

    def __init__(self, log: Log):
        super().__init__()
        self.log = log

    def emit(self, record: logging.LogRecord) -> None:
        try:
            args = record.args
            if isinstance(args, (dict, tuple)):
                args = masking.mask_obj(args)
            msg = masking.mask_secrets(str(record.msg))
            try:
                text = msg % args if args else msg
            except Exception:
                text = msg
            fields = {"msg": text}
            if record.exc_info and record.exc_info[0]:
                fields["exc_type"] = record.exc_info[0].__name__
            self.log.write_log(record.name, "lib.log", record.levelname, _rec=record, **fields)
        except Exception:
            pass


def install_logging(log: Log, level: str = "INFO") -> MaskingHandler:
    """Startup step 2: masking handler on the root logger, library loggers pinned to WARNING."""
    root = logging.getLogger()
    for h in list(root.handlers):
        if isinstance(h, MaskingHandler):
            root.removeHandler(h)
    h = MaskingHandler(log)
    root.addHandler(h)
    root.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    for n in LIBRARY_LOGGERS:
        logging.getLogger(n).setLevel(logging.WARNING)
    for n in ("discord.voice.gateway", "discord.voice.state"):  # DAVE handshake trace; everything else stays at WARNING
        lg = logging.getLogger(n)
        lg.setLevel(logging.DEBUG)
        if not any(isinstance(f, _DaveOnly) for f in lg.filters):
            lg.addFilter(_DaveOnly())
    return h


class _DaveOnly(logging.Filter):
    """Below WARNING, pass only DAVE handshake templates. Other voice debug lines dump whole frames (voice token, secret key)."""
    SAFE = ("Voice websocket binary frame received", "Sending voice websocket binary frame", "Received MLS External Sender",
            "Applied MLS External Sender", "Processed MLS", "An exception occurred while processing a MLS", "Preparing for DAVE epoch",
            "Executing DAVE transition", "Preparing to upgrade to a DAVE", "Upgrading to DAVE", "Upgraded voice session",
            "Sending DAVE transition ready")

    def filter(self, r: logging.LogRecord) -> bool:
        return r.levelno >= logging.WARNING or (isinstance(r.msg, str) and r.msg.startswith(self.SAFE))
